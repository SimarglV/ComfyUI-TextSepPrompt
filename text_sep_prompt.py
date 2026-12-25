"""TextSepPrompt: a single prompt node that keeps split prompt fields consistent.

The workflow "TextSepPromt" used to join Location / Dress / Pose / Base / Camera /
Style / LoRA / Negative by hand and feed the result to an LLM enhancer. Because the
fields were concatenated naively, a style word accidentally typed into "Pose/Action"
(e.g. "in gothic style") could fight the "Style preset" and produce a wrong image.

This node assembles the fields into a *role-tagged* instruction, injects a
consistency contract ("STYLE is authoritative; style words in other fields are only
content hints"), and runs the selected backend:

  * "llama.cpp (GGUF)"  -> the local GGUF models used by ComfyUI-LLM-text-processor
    (the Qwen path behind the "Prompt Enhancer — Krea2" subgraph).
  * "gemma (ModelLLM)"  -> the multimodal gemma path behind
    "Promt Gen_gemma4_12b", driven through comfy_extras/nodes_textgen.TextGenerateV2.

LoRA triggers are never sent to the model for rewriting; they are prepended verbatim
to the final prompt.
"""

import csv
import importlib.util
import json
import math
import os
import re
import struct
import sys
import tempfile
import threading
import uuid
from pathlib import Path

try:
    from aiohttp import web
    from server import PromptServer
except ImportError:
    PromptServer = None
    web = None

import torch

import folder_paths


BACKEND_GGUF = "llama.cpp (GGUF)"
BACKEND_GEMMA = "gemma (ModelLLM)"

NO_MODELS_FOUND = "No GGUF models found"
NO_MMPROJ = "none"

_LLM_PACKAGE_NAME = "ComfyUI-LLM-text-processor"
_LLM_PACKAGE_SUFFIX = "/" + _LLM_PACKAGE_NAME + "/__init__.py"
_TEXTGEN_SUFFIX = "comfy_extras/nodes_textgen.py"


def _find_llm_package():
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        file = (getattr(mod, "__file__", None) or "").replace("\\", "/")
        if file.endswith(_LLM_PACKAGE_SUFFIX):
            return mod
    return None


def _require_llm_package():
    pkg = _find_llm_package()
    if pkg is None:
        raise RuntimeError(
            "TextSepPrompt: ComfyUI-LLM-text-processor is not loaded. The "
            '"llama.cpp (GGUF)" backend requires it. Use the "gemma (ModelLLM)" '
            "backend instead, or install the ComfyUI-LLM-text-processor custom node."
        )
    return pkg


def _llm_registry():
    return _require_llm_package().folder_registry


def _llm_cli():
    return _require_llm_package().llama_cli


def _gguf_model_list():
    pkg = _find_llm_package()
    if pkg is None:
        return [NO_MODELS_FOUND]
    return pkg.folder_registry.model_options()


def _gguf_mmproj_list():
    pkg = _find_llm_package()
    if pkg is None:
        return [NO_MMPROJ]
    return pkg.folder_registry.mmproj_options()


def _find_textgen_module():
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        file = (getattr(mod, "__file__", None) or "").replace("\\", "/")
        if file.endswith(_TEXTGEN_SUFFIX) and hasattr(mod, "TextGenerateV2"):
            return mod
    return None


def _textgen_module():
    mod = _find_textgen_module()
    if mod is not None:
        return mod
    import nodes as _comfy_nodes

    path = os.path.join(
        os.path.dirname(os.path.realpath(_comfy_nodes.__file__)),
        "comfy_extras", "nodes_textgen.py",
    )
    if not os.path.exists(path):
        raise RuntimeError("TextSepPrompt: comfy_extras/nodes_textgen.py not found.")
    spec = importlib.util.spec_from_file_location("_textsep_nodes_textgen", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_textsep_nodes_textgen"] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_styles():
    """Return (names, {name: [positive, negative]}) from ComfyUI root styles.csv."""
    names = ["No Style"]
    styles = {"No Style": ["", ""]}
    path = os.path.join(folder_paths.base_path, "styles.csv")
    if not os.path.exists(path):
        return names, styles
    try:
        with open(path, "r", encoding="utf-8") as f:
            reader = csv.reader(f)
            next(reader, None)  # header
            for row in reader:
                if not row or not row[0].strip():
                    continue
                name = row[0].strip()
                positive = row[1].strip() if len(row) > 1 else ""
                negative = row[2].strip() if len(row) > 2 else ""
                if name not in styles:
                    names.append(name)
                styles[name] = [positive, negative]
    except Exception:
        # Leave the "No Style" fallback; the style combo still works without CSV.
        pass
    return names, styles


_PRESETS_LOCK = threading.RLock()
_PRESETS_PATH = Path(__file__).parent / "data" / "presets.json"
_CUSTOM_PRESETS_PATH = Path(__file__).parent / "data" / "custom_presets.json"


def _write_json_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp_path, path)


def _load_custom_presets():
    """User-added presets, persisted across restarts in data/custom_presets.json."""
    if not _CUSTOM_PRESETS_PATH.exists():
        return {}
    try:
        data = json.loads(_CUSTOM_PRESETS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_custom_presets(data):
    with _PRESETS_LOCK:
        _write_json_atomic(_CUSTOM_PRESETS_PATH, data)


def _load_base_presets():
    return json.loads(_PRESETS_PATH.read_text(encoding="utf-8"))


def _save_base_presets(data):
    with _PRESETS_LOCK:
        _write_json_atomic(_PRESETS_PATH, data)


_SAVED_PROMPTS_LOCK = threading.RLock()


def _saved_prompts_path():
    return Path(__file__).parent / "data" / "saved_prompts.json"


def _load_saved_prompts():
    with _SAVED_PROMPTS_LOCK:
        path = _saved_prompts_path()
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            return []
        return data if isinstance(data, list) else []


def _write_saved_prompts(records):
    with _SAVED_PROMPTS_LOCK:
        path = _saved_prompts_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)


def _saved_prompt_group(record):
    """Folder/group name, including a best-effort migration for earlier entries."""
    group = str(record.get("group", "")).strip()
    if group:
        return group
    name = str(record.get("name", "Saved prompt")).strip()
    return re.sub(r"\s+\d{2}$", "", name) or "Saved prompt"


def _get_saved_prompt(prompt_id):
    return next((entry for entry in _load_saved_prompts()
                 if str(entry.get("id", "")) == str(prompt_id)), None)


def _delete_saved_prompt(prompt_id):
    with _SAVED_PROMPTS_LOCK:
        records = _load_saved_prompts()
        remaining = [entry for entry in records if str(entry.get("id", "")) != str(prompt_id)]
        if len(remaining) == len(records):
            return False
        _write_saved_prompts(remaining)
        return True


def _save_prompt_records(name, positives, negatives, tags_by_positive=None):
    """Add each positive to a named folder, paired with its negative and source tags."""
    positives = [str(value or "").strip() for value in positives]
    negatives = [str(value or "").strip() for value in negatives]
    if len(negatives) == 1:
        negatives *= len(positives)
    elif len(negatives) < len(positives):
        negatives = [negatives[i % len(negatives)] if negatives else ""
                     for i in range(len(positives))]
    else:
        negatives = negatives[:len(positives)]
    if isinstance(tags_by_positive, str):
        tags_by_positive = [tags_by_positive]
    tags_by_positive = list(tags_by_positive or [])
    normalized_tags = []
    for value in tags_by_positive:
        try:
            parsed = json.loads(value) if isinstance(value, str) else value
        except (TypeError, ValueError):
            parsed = []
        normalized_tags.append(list(dict.fromkeys(
            str(tag).strip().lower() for tag in (parsed if isinstance(parsed, list) else [])
            if isinstance(tag, str) and tag.strip()
        )))
    if len(normalized_tags) < len(positives):
        normalized_tags.extend([[] for _ in range(len(positives) - len(normalized_tags))])
    group = str(name or "Saved prompt").strip() or "Saved prompt"
    with _SAVED_PROMPTS_LOCK:
        records = _load_saved_prompts()
        saved = []
        group_records = [entry for entry in records if _saved_prompt_group(entry) == group]
        matched_ids = set()
        for index, (positive, negative) in enumerate(zip(positives, negatives), 1):
            if not positive:
                continue
            tags = normalized_tags[index - 1]
            duplicate = next((entry for entry in group_records
                              if entry.get("id") not in matched_ids
                              and entry.get("positive") == positive
                              and entry.get("negative", "") == negative
                              and entry.get("tags", []) == tags), None)
            if duplicate:
                matched_ids.add(duplicate.get("id"))
                saved.append(duplicate)
                continue
            ordinal = len(group_records) + 1
            label = group if not group_records and len(positives) == 1 else f"{group} {ordinal:02d}"
            base_label = label
            n = 2
            while any(entry.get("name") == label for entry in records):
                label = f"{base_label} ({n})"
                n += 1
            entry = {
                "id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"textsepprompt:{group}:{index}:{positive}:{negative}:{json.dumps(tags, ensure_ascii=False)}",
                ).hex,
                "group": group,
                "name": label,
                "positive": positive,
                "negative": negative,
                "tags": tags,
            }
            records.append(entry)
            group_records.append(entry)
            saved.append(entry)
        _write_saved_prompts(records)
        return saved


TAG_VOCAB = [
    "indoor", "outdoor", "night", "day", "hot", "cold", "water", "urban",
    "nature", "cozy", "formal", "casual", "sexy", "athletic", "summer",
    "winter", "closeup", "full-body", "active", "static", "alone", "crowd",
    "vintage", "fantasy", "partner", "passionate", "pov", "uniform", "negative",
]
_TAG_VOCAB_SET = set(TAG_VOCAB)

TAG_SYSTEM = (
    "You tag image-prompt presets with context tags. You receive numbered entries, "
    "each prefixed with its field. Tag what the entry describes, not the words alone. "
    "The vocabulary is split into groups — pick AT MOST ONE tag per group, and only "
    "when it clearly applies; skip a group otherwise, 2-5 tags per entry:\n"
    "  setting: indoor, outdoor, urban, nature, water\n"
    "  time: day, night\n"
    "  temperature: hot, cold, summer, winter\n"
    "  mood: cozy, formal, casual, sexy, athletic, passionate\n"
    "  attire: uniform\n"
    "  tone: negative\n"
    "  shot: closeup, full-body\n"
    "  motion: active, static\n"
    "  company: alone, crowd, partner\n"
    "  perspective: pov\n"
    "  era: vintage, fantasy\n"
    "Field hints: LOCATION -> setting/time/temperature; DRESS -> temperature/season/"
    "formality/attire (uniform for work, school, service or ceremonial outfits); POSE -> motion/shot/company (alone=solo girl, partner=explicit man in frame, "
    "pov=first-person view of a man); "
    "CAMERA -> shot/motion/perspective; EMOTION -> mood only (passionate for sex/orgasm faces, negative for anger, crying, grief, fear or disgust); "
    "CHARACTER -> the lifestyle, vibe and typical setting implied by the description "
    "and bio (a night barista gets night/urban/cozy, a fitness trainer gets athletic/"
    "active/day, a gothic analyst gets night/formal); LIGHTING -> time/mood; "
    "STYLE/NEGATIVE -> skip if nothing fits.\n"
    "Do NOT fall back to a default template — a grey studio dress and a bikini must "
    "not get the same tags. Examples: 'turquoise beach at noon' -> setting outdoor, "
    "time day, temperature hot+summer, water; 'black strappy crop top with mini skirt' "
    "-> mood sexy, casual, temperature summer.\n"
    'Output ONLY a single JSON object, no explanations, no code fences: '
    '{"1": ["tag", ...], "2": [...], ...} where keys are the entry numbers as strings.'
)

PRESET_TAGS_PATH = Path(__file__).parent / "data" / "preset_tags.json"
_PRESET_TAGS_LOCK = threading.RLock()


def _load_preset_tags():
    with _PRESET_TAGS_LOCK:
        if not PRESET_TAGS_PATH.exists():
            return {}
        try:
            data = json.loads(PRESET_TAGS_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}


_CHARACTER_BIOS_PATH = Path(__file__).parent / "data" / "character_bios.json"


def _character_bios():
    if not _CHARACTER_BIOS_PATH.exists():
        return {}
    try:
        data = json.loads(_CHARACTER_BIOS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_preset_tags(data):
    """Atomically persist tags so a failed run cannot leave a partial JSON file."""
    with _PRESET_TAGS_LOCK:
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        temp_path = PRESET_TAGS_PATH.with_suffix(PRESET_TAGS_PATH.suffix + ".tmp")
        temp_path.write_text(payload, encoding="utf-8")
        os.replace(temp_path, PRESET_TAGS_PATH)


def _merge_preset_tags(field_updates):
    if not field_updates:
        return
    with _PRESET_TAGS_LOCK:
        data = _load_preset_tags()
        for field, updates in field_updates.items():
            if not updates:
                continue
            field_tags = data.get(field)
            if not isinstance(field_tags, dict):
                field_tags = data[field] = {}
            field_tags.update(updates)
        _save_preset_tags(data)


_TAG_JOB = {
    "running": False, "done": 0, "total": 0, "tagged": 0,
    "empty": 0, "failed": 0, "error": None, "sample": "",
}


def _tag_job_run(backend, model, mmproj, force=False):
    try:
        def progress(done, total, tagged, empty, failed, sample):
            _TAG_JOB.update(done=done, total=total, tagged=tagged,
                            empty=empty, failed=failed, sample=sample)

        result = _tag_missing_presets(backend, model, mmproj,
                                      progress=progress, force=force)
        _TAG_JOB.update(**result)
    except Exception as error:
        _TAG_JOB["error"] = str(error)
    finally:
        _TAG_JOB["running"] = False


def _parse_tag_response(text, count):
    """Parse numbered tags from JSON or common numbered-line variants."""
    text = (text or "").strip()
    decoder = json.JSONDecoder()
    candidates = []
    # Accept a top-level JSON array as well as a numbered object, with or without
    # Markdown fences or short explanatory text around it.
    for start, char in enumerate(text):
        if char not in "[{":
            continue
        try:
            value, _end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, (dict, list)):
            candidates.append(value)

    def clean_values(values):
        if isinstance(values, dict):
            values = values.get("tags", values.get("labels", values.get("tag", [])))
        if isinstance(values, str):
            values = re.split(r"[,;|\n]", values)
        if not isinstance(values, list):
            return []
        clean = []
        for value in values:
            if not isinstance(value, str):
                continue
            # Extract vocabulary items from e.g. "setting: indoor" or
            # "indoor (setting)" instead of rejecting the whole label.
            words = re.findall(r"[a-z]+(?:-[a-z]+)*", value.lower().replace("_", "-"))
            for tag in words:
                if tag in _TAG_VOCAB_SET and tag not in clean:
                    clean.append(tag)
        return clean

    for data in candidates:
        result = {}
        if isinstance(data, list):
            rows = data
            for row in rows:
                if not isinstance(row, dict):
                    continue
                key = row.get("id", row.get("index", row.get("number")))
                values = row.get("tags", row.get("labels", row.get("tag", [])))
                try:
                    index = int(str(key).strip().rstrip("."))
                except (TypeError, ValueError):
                    continue
                if 1 <= index <= count:
                    result[index] = clean_values(values)
        else:
            for key, values in data.items():
                try:
                    index = int(str(key).strip().rstrip("."))
                except (TypeError, ValueError):
                    continue
                if 1 <= index <= count:
                    result[index] = clean_values(values)
        if result:
            return result

    # Last-resort parsing for lines like `1: indoor, cozy` or `1) indoor / cozy`.
    result = {}
    for line in text.splitlines():
        match = re.match(r"\s*(\d{1,3})\s*[.)\]:-]\s*(.+?)\s*$", line)
        if not match:
            continue
        index = int(match.group(1))
        if 1 <= index <= count:
            result[index] = clean_values(match.group(2))
    return result


TAG_SKIP_FIELDS = ("style", "negative")


def _tag_missing_presets(backend, model, mmproj, chunk_size=20, max_length=1024, progress=None, force=False):
    """Tag missing presets, persisting each usable chunk and reporting real results."""
    if backend != BACKEND_GGUF:
        raise ValueError(f"tagging supports the {BACKEND_GGUF} backend only")
    if not (model or "").strip():
        raise ValueError("no GGUF model selected")

    library = _load_presets()
    if force:
        with _PRESET_TAGS_LOCK:
            existing = _load_preset_tags()
            tags = {field: existing[field] for field in TAG_SKIP_FIELDS
                    if isinstance(existing.get(field), dict)}
            _save_preset_tags(tags)
    else:
        tags = _load_preset_tags()
    bios = _character_bios()
    missing_by_field = {}
    total = 0
    for field, entries in library.items():
        if field in TAG_SKIP_FIELDS:
            continue
        field_tags = tags.get(field)
        if not isinstance(field_tags, dict):
            field_tags = {}
        # Empty lists and missing keys are both untagged.
        missing = [entry for entry in entries if not field_tags.get(entry["name"])]
        if missing:
            missing_by_field[field] = missing
            total += len(missing)

    done = tagged = empty = failed = 0
    sample = ""
    for field, missing in missing_by_field.items():
        for start in range(0, len(missing), chunk_size):
            chunk = missing[start:start + chunk_size]
            if field == "character":
                lines = [f"{i}. [{field.upper()}] {bios.get(entry['name'], entry['text'])[:400]}"
                         for i, entry in enumerate(chunk, 1)]
            else:
                lines = [f"{i}. [{field.upper()}] {entry['text'][:200]}"
                         for i, entry in enumerate(chunk, 1)]
            listing = "\n".join(lines)
            try:
                response = _run_gguf(model, mmproj, TAG_SYSTEM, listing, [], max_length,
                                     0.2, 0.8, 20, 1.0, 8192, 0, 300)
                parsed = _parse_tag_response(response, len(chunk))
                if not parsed and not sample:
                    sample = (response or "<empty response>")[:1200]
            except Exception as error:
                failed += len(chunk)
                done += len(chunk)
                if not sample:
                    sample = f"{type(error).__name__}: {error}"[:1200]
                if progress:
                    progress(done, total, tagged, empty, failed, sample)
                continue

            chunk_updates = {}
            for index, entry in enumerate(chunk, 1):
                found = parsed.get(index)
                if found:
                    chunk_updates[entry["name"]] = found
                    tagged += 1
                else:
                    # Do not write []: an empty tag list means still missing and
                    # should remain eligible for a later retry / manual Evaluate.
                    empty += 1
                    if not sample and index in parsed:
                        sample = f"Parsed row {index}, but found no allowed vocabulary tags."
            done += len(chunk)
            # Persist as we go. A timeout/restart later in a large run will not
            # discard all successful earlier chunks.
            _merge_preset_tags({field: chunk_updates})
            if progress:
                progress(done, total, tagged, empty, failed, sample)

    return {"tagged": tagged, "empty": empty, "failed": failed, "sample": sample}


_OUTFIT_OWNERS_PATH = Path(__file__).parent / "data" / "outfit_owners.json"


# --- content classification: dress/pose text -> (content_class, monetization) ---

# A pose whose text names another person requires that person to be rendered;
# shared by the user-prompt note and the deterministic negative frame rules.
PARTNER_POSE_RE = re.compile(
    r"\b(partner|male partner|boyfriend|husband|his (?:face|hand|hands|hips|waist|body)"
    r"|on a man|with a man|man (?:behind|on|under|holding|touching|gripping)"
    r"|couple|two people|another person|someone behind her|someone holding her"
    r"|each other|one another|\b(?:him|his)\b)\b", re.IGNORECASE)

# Toy prompts often render as remote controls or game controllers; the negative
# frame rules below use this to rule that out.
TOY_POSE_RE = re.compile(r"\b(?:vibrator|dildo|butt plug|sex toy)\b", re.IGNORECASE)
PENETRATION_POSE_RE = re.compile(
    r"\b(?:fucking|fucked|penetrat\w*|intercourse|cowgirl|doggy(?:[- ]style)?|"
    r"missionary|spooning|standing sex)\b"
    r"|\b(?:his|a) (?:erect )?(?:cock|penis)\b[^.,;]{0,50}\b(?:inside|into|entering) her\b"
    r"|\b(?:thrust(?:s|ing)?|driv(?:ing|es))\b[^.,;]{0,35}\b(?:into|in) her\b"
    r"|\bman\b[^.,;]{0,30}\bthrust(?:s|ing)?\b",
    re.IGNORECASE,
)

_SAD_EMOTION_RE = re.compile(
    r"\b(?:sad|sadness|cry|crying|tears?|tearful|sob\w*|worr\w*|fear|scared|"
    r"fright\w*|anxious|anxiety|grief|frown\w*|disappoint\w*|distress\w*|upset|"
    r"downcast|gloom\w*|miserable|pained|pain)\b",
    re.IGNORECASE,
)
_DESERTED_LOCATION_SUBS = (
    (re.compile(r"\bcrowd of cosplayers\b", re.IGNORECASE), "empty aisles"),
    (re.compile(r"\bcrowd below\b", re.IGNORECASE), "empty floor below"),
    (re.compile(r"\bguests with wine glasses\b", re.IGNORECASE), "wine glasses and empty chairs"),
    (re.compile(r"\bwell-dressed guests in the background\b", re.IGNORECASE), "empty tables in the background"),
)


def _deserted_location(text):
    """Remove people from a location for Explicit/Sex scenes (no bystanders)."""
    text = (text or "").strip()
    if not text:
        return text
    for pattern, replacement in _DESERTED_LOCATION_SUBS:
        text = pattern.sub(replacement, text)
    return f"{text}, completely empty and deserted"


def _contains(text, words):
    low = (text or "").lower()
    return any(w in low for w in words)


_SEX_UNDRESSED_RE = re.compile(
    r"\b(?:fully nude|completely nude|fully naked|completely naked|nude|naked|unclothed|undressed|"
    r"stripped naked|wearing nothing|nothing on|no clothes|clothes removed|clothes off)\b",
    re.IGNORECASE,
)
_SEX_CLOTHING_RE = re.compile(
    r"\b(?:apron|dress|skirt|shirt|blouse|top|pants|trousers|shorts|jeans|jacket|coat|hoodie|"
    r"sweater|cardigan|robe|kimono|uniform|lingerie|underwear|bra|panties|thong|bikini|swimsuit|"
    r"stockings|hosiery|garter|socks|shoes|boots|heels|bodysuit|leotard|corset|gloves)\b",
    re.IGNORECASE,
)
_SEX_NO_CLOTHING_RE = re.compile(
    r"\b(?:no|without)\s+(?:clothes|clothing|garments?|lingerie|underwear|shoes|hosiery|stockings|"
    r"apron|dress|skirt|shirt|blouse|top|pants|trousers|shorts|jeans|jacket|coat|hoodie|sweater|"
    r"cardigan|robe|kimono|uniform|bra|panties|thong|bikini|swimsuit|socks|boots|heels)"
    r"(?:\s+(?:and|or)\s+(?:clothes|clothing|garments?|lingerie|underwear|shoes|hosiery|stockings|"
    r"apron|dress|skirt|shirt|blouse|top|pants|trousers|shorts|jeans|jacket|coat|hoodie|sweater|"
    r"cardigan|robe|kimono|uniform|bra|panties|thong|bikini|swimsuit|socks|boots|heels))*\b",
    re.IGNORECASE,
)
SEX_NUDE_PROMPT_SUFFIX = (
    "The heroine is fully nude and completely unclothed; no clothing, lingerie, "
    "underwear, shoes, or garments are worn."
)


def _dress_explicitly_undressed(dress_text):
    """Only an unmistakably nude outfit qualifies for a Sex-level scene."""
    text = str(dress_text or "")
    without_items_removed = _SEX_NO_CLOTHING_RE.sub("", text)
    return (bool(_SEX_UNDRESSED_RE.search(text))
            and not _SEX_CLOTHING_RE.search(without_items_removed))


def _classify_content(dress_text, pose_text):
    """Return (content_class, monetization) per the document taxonomy.
    content_class: Dressed | Lingerie | Edge | Nude | Explicit | Sex
    monetization: Free | Paid
    """
    both = (dress_text or "") + " " + (pose_text or "")
    if _contains(both, ("penetration", "penetrating", "insert", "blowjob", "oral sex", "sperm", "cum",
                        "intercourse", "fucking", "deep throat", "orgasm together",
                        "cowgirl", "doggy", "missionary", "thrust", "on a man",
                        "riding a man", "his face", "his cock", "his penis", "partner's legs")):
        return "Sex", "Paid"
    if _contains(both, ("genitals", "fingers inside", "clit", "vibrator", "sex toy",
                        "dildo", "masturbat", "touching herself", "pleasuring herself",
                        "pussy", "legs parted", "spread wide", "genitals exposed",
                        "spreading herself", "toy along", "toy inside", "fingering",
                        "wand vibrator", "bullet vibrator")):
        return "Explicit", "Paid"
    if _contains(both, ("nipple", "topless", "bare chest", "nude", "naked",
                        "no underwear", "nothing underneath", "bare skin",
                        "shirt off", "nothing but", "no clothes", "nothing else",
                        "bare bottom", "without underwear", "naked body", "nude")):
        if _contains(both, ("through the lace", "sheer", "see-through", "peek",
                            "slipping", "half out", "one nipple", "single nipple")):
            return "Edge", "Free"
        return "Nude", "Free"
    if _contains(both, ("bra", "panties", "thong", "lingerie", "bodysuit",
                        "garter", "stockings", "underwear", "brassiere", "pantyhose",
                        "teddy", "basque", "crotchless", "lingerie set")):
        return "Lingerie", "Free"
    return "Dressed", "Free"


PRESET_META_PATH = Path(__file__).parent / "data" / "preset_meta.json"
_PRESET_META_LOCK = threading.RLock()
META_SCHEMA_FIELDS = ("dress", "pose", "location", "camera", "emotion")
META_LEVELS = ("dressed", "lingerie", "edge", "nude", "explicit", "sex")
META_LEVEL_RANK = {"dressed": 0, "lingerie": 1, "edge": 1.5, "nude": 2, "explicit": 3, "sex": 4}
META_LEVEL_CLASS = {
    "dressed": "Dressed", "lingerie": "Lingerie", "edge": "Edge",
    "nude": "Nude", "explicit": "Explicit", "sex": "Sex",
}
META_NEEDS_VALUES = ("bed", "bath", "seat", "table", "window", "wall", "mirror", "floor")
META_FRAMING_VALUES = ("closeup", "medium", "full-body")
META_BOOL_FIELDS = {
    "dress": ("undressed",),
    "pose": ("partner", "solo", "pov", "explicit_act", "hands_occupied", "needs_full_body"),
    "location": ("crowd",),
    "camera": ("pov", "selfie", "over_shoulder"),
    "emotion": ("negative", "passionate", "morphing"),
}
_META_POSE_HANDS_BUSY_RE = re.compile(
    r"\b(?:both hands|hands (?:gripping|folded|clasped|behind|braced|planted|resting|flat|cupped|covering)|"
    r"hands on (?:her )?(?:hips|waist|knees|thighs|head|chest|face)|"
    r"one hand .{0,30} other hand|hand bra)\b", re.IGNORECASE)
_META_CAMERA_SELFIE_RE = re.compile(
    r"\bselfie\b|phone camera|phone visible|camera held|arm'?s length|handheld", re.IGNORECASE)
_META_CAMERA_OVER_SHOULDER_RE = re.compile(
    r"\bover[- ](?:the[- ])?shoulder\b|past the subject", re.IGNORECASE)
_META_POSE_FULL_BODY_RE = re.compile(
    r"\b(?:legs?|thighs?|hips?|pelvis|knees?|kneeling|squatting|crawling|all fours|"
    r"lying|reclining|straddling|sitting|spread|ankles?|calves|feet|foot|toes|split|"
    r"backbend|bridge|bent over|on her back|on her stomach|on her side)\b", re.IGNORECASE)
_META_POV_POSE_RE = re.compile(
    r"\bpov\b|first[- ]person|point of view|view from (?:his|the|above|behind)|"
    r"from his (?:eyes|waist|hands|shoulders)", re.IGNORECASE)
_META_SOLO_POSE_RE = re.compile(
    r"\b(?:alone|solo|herself|selfie|her own|on her own)\b", re.IGNORECASE)
_META_CROWD_RE = re.compile(
    r"\b(?:crowd|cosplayers?|guests?|patrons?|audience|spectators?|bystanders?|"
    r"passers-?by|attendees?|partygoers?)\b", re.IGNORECASE)
_META_MORPHING_EMOTION_RE = re.compile(
    r"\b(?:cry|crying|tears?|sad|sob|angry|anger|glare|glower\w*|scowl\w*|sneer\w*|"
    r"seeth\w*|side[- ]?eye|snarl|disgust|gag|grimace|fear|fright|scared|scow\w*|"
    r"contempt|distaste|frown|wince|pursed|puffed|duck-face|fish[- ]?face|pucker\w*|"
    r"pout\w*|cross[- ]?eyed|eye[- ]?roll\w*|rolled (?:her )?eyes|silly face|"
    r"goofy face|grief|griev\w*|distress\w*|horror|terrified|panic\w*|hysteric\w*|"
    r"furious|enraged|growl\w*|cartoon|shock|trembl|scream)\b", re.IGNORECASE)
_META_POSE_NEED_RULES = (
    (re.compile(r"\b(?:bed|mattress|sheets?|pillow|blanket|duvet)\b", re.IGNORECASE), "bed"),
    (re.compile(r"\b(?:bathtub|bath|shower|sauna)\b", re.IGNORECASE), "bath"),
    (re.compile(r"\b(?:couch|sofa|armchair|chair|stool|bench|seat)\b", re.IGNORECASE), "seat"),
    (re.compile(r"\b(?:table|counter|worktop|desk|workbench)\b", re.IGNORECASE), "table"),
    (re.compile(r"\b(?:windowsill|window sill)\b", re.IGNORECASE), "window"),
    (re.compile(r"\b(?:wall|doorframe|doorway)\b", re.IGNORECASE), "wall"),
    (re.compile(r"\bmirror\b", re.IGNORECASE), "mirror"),
    (re.compile(r"\b(?:floor|rug|carpet|mat)\b", re.IGNORECASE), "floor"),
)
_META_LOCATION_PROVIDES_RULES = (
    (re.compile(r"\b(?:bed|bedroom|mattress|hotel room|suite|sheets?|pillow|blanket|couch|sofa)\b", re.IGNORECASE), "bed"),
    (re.compile(r"\b(?:bath|bathtub|shower|sauna|spa|pool|water|beach|sea|lake|ocean)\b", re.IGNORECASE), "bath"),
    (re.compile(r"\b(?:couch|sofa|chair|armchair|bench|stool|seat|booth|train|bus|car|taxi|theatre|cinema)\b", re.IGNORECASE), "seat"),
    (re.compile(r"\b(?:table|counter|worktop|kitchen|bar|cafe|restaurant|office|desk|workbench)\b", re.IGNORECASE), "table"),
    (re.compile(r"\b(?:window|windowsill)\b", re.IGNORECASE), "window"),
    (re.compile(r"\b(?:wall|corridor|hallway|alley|street|room|studio|loft|lobby)\b", re.IGNORECASE), "wall"),
    (re.compile(r"\b(?:mirror|bathroom|dressing room)\b", re.IGNORECASE), "mirror"),
    (re.compile(r"\b(?:floor|rug|carpet)\b", re.IGNORECASE), "floor"),
)


def _default_preset_meta(field, entry, tags=None):
    tags = list(tags or [])
    name = str(entry.get("name") or "")
    text = str(entry.get("text") or "")
    combined = f"{name} {text}"
    if field == "dress":
        level, _ = _classify_content(text, "")
        return {"level": level.lower(), "undressed": _dress_explicitly_undressed(text)}
    if field == "pose":
        level, _ = _classify_content("", text)
        level = level.lower()
        needs = [key for pattern, key in _META_POSE_NEED_RULES if pattern.search(text)]
        return {
            "level": level,
            "partner": "partner" in tags or bool(PARTNER_POSE_RE.search(combined)),
            "solo": "alone" in tags or bool(_META_SOLO_POSE_RE.search(combined)),
            "pov": "pov" in tags or bool(_META_POV_POSE_RE.search(combined)),
            "explicit_act": level == "explicit",
            "hands_occupied": bool(_META_POSE_HANDS_BUSY_RE.search(text)),
            "needs_full_body": (
                level in ("explicit", "sex")
                or "full-body" in tags
                or bool(_META_POSE_FULL_BODY_RE.search(text))
            ),
            "needs": list(dict.fromkeys(needs)),
        }
    if field == "location":
        provides = ["floor"]
        for pattern, key in _META_LOCATION_PROVIDES_RULES:
            if pattern.search(text):
                provides.append(key)
        if "water" in tags:
            provides.append("bath")
        if "urban" in tags:
            provides.append("wall")
        if "nature" in tags or "outdoor" in tags:
            provides.append("floor")
        if "indoor" in tags:
            provides.append("wall")
        return {
            "crowd": "crowd" in tags or bool(_META_CROWD_RE.search(text)),
            "provides": list(dict.fromkeys(provides)),
        }
    if field == "camera":
        pov = "pov" in tags or bool(re.search(r"\bpov\b|first[- ]person|point of view", combined, re.IGNORECASE))
        if "closeup" in tags:
            framing = "closeup"
        elif "full-body" in tags:
            framing = "full-body"
        elif re.search(r"\b(?:close[- ]?up|portrait|headshot)\b", text, re.IGNORECASE):
            framing = "closeup"
        elif re.search(r"\b(?:wide|full[- ]?body|full body|establishing|panoramic)\b", text, re.IGNORECASE):
            framing = "full-body"
        else:
            framing = "medium"
        return {
            "pov": pov,
            "framing": framing,
            "selfie": bool(_META_CAMERA_SELFIE_RE.search(combined)),
            "over_shoulder": bool(_META_CAMERA_OVER_SHOULDER_RE.search(combined)),
        }
    if field == "emotion":
        return {
            "negative": "negative" in tags,
            "passionate": "passionate" in tags,
            "morphing": bool(_META_MORPHING_EMOTION_RE.search(text)),
        }
    return {}


def _sanitize_preset_meta(field, meta):
    clean = {}
    if not isinstance(meta, dict):
        return clean
    if field in ("dress", "pose"):
        level = str(meta.get("level", "")).strip().lower()
        if level in META_LEVELS:
            clean["level"] = level
    for key in META_BOOL_FIELDS.get(field, ()):
        if key in meta:
            clean[key] = bool(meta[key])
    list_key = "needs" if field == "pose" else "provides" if field == "location" else None
    if list_key and isinstance(meta.get(list_key), list):
        clean[list_key] = list(dict.fromkeys(
            str(value).strip().lower() for value in meta[list_key]
            if str(value).strip().lower() in META_NEEDS_VALUES))
    if field == "camera":
        framing = str(meta.get("framing", "")).strip().lower()
        if framing in META_FRAMING_VALUES:
            clean["framing"] = framing
    return clean


def _load_preset_meta():
    with _PRESET_META_LOCK:
        if not PRESET_META_PATH.exists():
            return {}
        try:
            data = json.loads(PRESET_META_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}


def _save_preset_meta(data):
    with _PRESET_META_LOCK:
        _write_json_atomic(PRESET_META_PATH, data)


def _merged_preset_meta(library):
    """Return {field: {name: meta}} with defaults filled for schema fields."""
    with _PRESET_META_LOCK:
        meta = _load_preset_meta()
        tags = _load_preset_tags()
        changed = False
        for field in META_SCHEMA_FIELDS:
            entries = library.get(field, [])
            field_meta = meta.get(field)
            if not isinstance(field_meta, dict):
                field_meta = meta[field] = {}
                changed = True
            names = set()
            for entry in entries:
                name = entry.get("name")
                if not name:
                    continue
                names.add(name)
                if not isinstance(field_meta.get(name), dict):
                    field_meta[name] = _default_preset_meta(
                        field, entry, tags.get(field, {}).get(name, []))
                    changed = True
            stale = [name for name in field_meta if name not in names]
            for name in stale:
                del field_meta[name]
                changed = True
        return meta, changed


def _load_outfit_owners():
    """Return {field: {character: [preset names]}} for character-bound presets."""
    if not _OUTFIT_OWNERS_PATH.exists():
        return {}
    try:
        data = json.loads(_OUTFIT_OWNERS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _load_presets():
    """Return {field: [{name, text}, ...]} from presets.json plus user presets."""
    library = _load_base_presets()
    for field, entries in _load_custom_presets().items():
        library.setdefault(field, []).extend(entries)
    return library


def _save_outfit_owners(data):
    _write_json_atomic(_OUTFIT_OWNERS_PATH, data)


STATUS_TIERS_PATH = Path(__file__).parent / "data" / "status_tiers.json"
STATUS_TIER_FIELDS = ("character", "location", "dress")


def _load_status_tiers():
    """Return {field: {preset name: 1|2|3}} for status-tiered presets."""
    if not STATUS_TIERS_PATH.exists():
        return {}
    try:
        data = json.loads(STATUS_TIERS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_status_tiers(data):
    with _PRESETS_LOCK:
        _write_json_atomic(STATUS_TIERS_PATH, data)


def _rename_preset_references(field, old_name, new_name):
    """Carry tags and character ownership over to a renamed preset."""
    with _PRESET_TAGS_LOCK:
        tags = _load_preset_tags()
        field_tags = tags.get(field)
        if isinstance(field_tags, dict) and old_name in field_tags:
            field_tags[new_name] = field_tags.pop(old_name)
            _save_preset_tags(tags)
    with _PRESET_META_LOCK:
        meta = _load_preset_meta()
        field_meta = meta.get(field)
        if isinstance(field_meta, dict) and old_name in field_meta:
            field_meta[new_name] = field_meta.pop(old_name)
            _save_preset_meta(meta)
    if field in STATUS_TIER_FIELDS:
        tiers = _load_status_tiers()
        field_tiers = tiers.get(field)
        if isinstance(field_tiers, dict) and old_name in field_tiers:
            field_tiers[new_name] = field_tiers.pop(old_name)
            _save_status_tiers(tiers)
    if field == "character":
        bios = _character_bios()
        if old_name in bios:
            bios[new_name] = bios.pop(old_name)
            _write_json_atomic(_CHARACTER_BIOS_PATH, bios)
    owners = _load_outfit_owners()
    changed = False
    for names in (owners.get(field) or {}).values():
        if not isinstance(names, list):
            continue
        for index, name in enumerate(names):
            if name == old_name:
                names[index] = new_name
                changed = True
    if changed:
        _save_outfit_owners(owners)


def _remove_preset_references(field, name):
    with _PRESET_TAGS_LOCK:
        tags = _load_preset_tags()
        field_tags = tags.get(field)
        if isinstance(field_tags, dict) and name in field_tags:
            del field_tags[name]
            _save_preset_tags(tags)
    with _PRESET_META_LOCK:
        meta = _load_preset_meta()
        field_meta = meta.get(field)
        if isinstance(field_meta, dict) and name in field_meta:
            del field_meta[name]
            _save_preset_meta(meta)
    if field in STATUS_TIER_FIELDS:
        tiers = _load_status_tiers()
        field_tiers = tiers.get(field)
        if isinstance(field_tiers, dict) and name in field_tiers:
            del field_tiers[name]
            _save_status_tiers(tiers)
    if field == "character":
        bios = _character_bios()
        if name in bios:
            del bios[name]
            _write_json_atomic(_CHARACTER_BIOS_PATH, bios)
    owners = _load_outfit_owners()
    changed = False
    field_owners = owners.get(field)
    if isinstance(field_owners, dict):
        for owner, names in field_owners.items():
            if not isinstance(names, list):
                continue
            kept = [item for item in names if item != name]
            if len(kept) != len(names):
                field_owners[owner] = kept
                changed = True
    if changed:
        _save_outfit_owners(owners)


def _selected_preset_text(preset_state, field, library=None):
    """Texts of the presets the user enabled for one field, in library order.

    Entries may contain {a|b|c} wildcard groups; they are resolved per batch
    by _resolve_pattern().
    """
    return ", ".join(_selected_preset_texts(preset_state, field, library))


def _selected_preset_texts(preset_state, field, library=None):
    try:
        state = json.loads(preset_state or "{}")
    except json.JSONDecodeError:
        return []
    chosen = state.get(field)
    if not isinstance(chosen, dict):
        return []
    if library is None:
        library = _load_presets()
    return [entry["text"] for entry in library.get(field, [])
            if chosen.get(entry["name"])]


def _collect_used_preset_tags(preset_state, batch, batch_mode, batched, raw_fields,
                              active_fields, library):
    """Find tags on selected or text-matched presets that contributed to this row."""
    try:
        state = json.loads(preset_state or "{}") if isinstance(preset_state, str) else preset_state
    except (TypeError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    tag_data = _load_preset_tags()
    result = []

    def add_entry_tags(field, entry):
        for tag in tag_data.get(field, {}).get(entry.get("name"), []):
            clean = str(tag).strip().lower()
            if clean and clean not in result:
                result.append(clean)

    def normalize(text):
        return _BATCH_PREFIX_RE.sub("", str(text or "")).strip()

    for field, selected in state.items():
        if not active_fields.get(field):
            continue
        entries = [entry for entry in library.get(field, [])
                   if isinstance(selected, dict) and selected.get(entry.get("name"))]
        if batch_mode and field in batched:
            lines = batched[field]
            line_index = batch % max(len(lines), 1)
            raw_lines = [normalize(line) for line in (raw_fields.get(field, "") or "").splitlines()
                         if normalize(line)]
            direct_count = len(raw_lines)
            if line_index >= direct_count:
                preset_index = line_index - direct_count
                if preset_index < len(entries):
                    add_entry_tags(field, entries[preset_index])
            elif line_index < len(raw_lines):
                chosen_text = normalize(raw_lines[line_index])
                for entry in library.get(field, []):
                    if normalize(entry.get("text")) == chosen_text:
                        add_entry_tags(field, entry)
        else:
            for entry in entries:
                add_entry_tags(field, entry)

    # Randomize writes library text directly into the widgets and clears its
    # selection map, so recover tags by exact text match for every active field.
    for field, raw in raw_fields.items():
        if not active_fields.get(field):
            continue
        value = raw or ""
        if batch_mode and field in batched:
            lines = [normalize(line) for line in value.splitlines() if normalize(line)]
            chosen_text = lines[batch % len(lines)] if lines else ""
        else:
            chosen_text = normalize(value)
        if not chosen_text:
            continue
        for entry in library.get(field, []):
            if normalize(entry.get("text")) == chosen_text:
                add_entry_tags(field, entry)

    return result


def _selected_preset_names(preset_state, field, library=None):
    """Names (not texts) of the presets the user enabled for one field."""
    try:
        state = json.loads(preset_state or "{}")
    except json.JSONDecodeError:
        return []
    chosen = state.get(field)
    if not isinstance(chosen, dict):
        return []
    if library is None:
        library = _load_presets()
    return [entry["name"] for entry in library.get(field, [])
            if chosen.get(entry["name"])]


def _meta_content_class(library, preset_state, use_dress, use_pose,
                        raw_dress, raw_pose, batch_mode, meta=None):
    """Use persisted preset metadata when fields come solely from selected presets."""
    if batch_mode or str(raw_dress or "").strip() or str(raw_pose or "").strip():
        return None
    levels = []
    if meta is None:
        meta, _changed = _merged_preset_meta(library)
    for field, enabled in (("dress", use_dress), ("pose", use_pose)):
        if not enabled:
            continue
        names = _selected_preset_names(preset_state, field, library)
        if not names:
            return None
        for name in names:
            entry_meta = meta.get(field, {}).get(name)
            if not isinstance(entry_meta, dict):
                return None
            level = entry_meta.get("level")
            if level not in META_LEVEL_RANK:
                return None
            levels.append(level)
    if not levels:
        return None
    return META_LEVEL_CLASS[max(levels, key=META_LEVEL_RANK.get)]


_BRACE_GROUP_RE = re.compile(r"\{([^{}]*)\}")
_BATCH_PREFIX_RE = re.compile(r"^\s*\d+\)\s*")


def _fnv1a(*parts):
    value = 0x811C9DC5
    for byte in "\x1f".join(str(part) for part in parts).encode("utf-8"):
        value ^= byte
        value = (value * 0x01000193) & 0xFFFFFFFF
    return value


def _resolve_pattern(pattern, seed, key, batch):
    group = 0

    def replace(match):
        nonlocal group
        options = match.group(1).split("|")
        result = options[_fnv1a(seed, key, batch, group) % len(options)] if options else ""
        group += 1
        return result

    return _BRACE_GROUP_RE.sub(replace, pattern)


def _append_field(base, extra):
    base = (base or "").strip()
    extra = (extra or "").strip()
    if not extra:
        return base
    if not base:
        return extra
    return base + ", " + extra


CONSISTENCY_SYSTEM = """You are a prompt-consistency composer for an image generator. You receive several labeled content fields and optional reference images, and must merge them into ONE coherent, non-contradictory image prompt. The heroine is always the most important part of the image; the background is secondary and must stay brief.

OVERRIDE: the rules below are absolute and take precedence over every other instruction in this message, including any user-supplied guidance about detail, resolution, or "no limits". Where a user instruction conflicts with a rule, follow the rule.

RULES:
1. STYLE is the single authoritative source for the visual style, medium and rendering. It always wins over any style words found in other fields or inferred from reference images.
2. LOCATION, LIGHTING, CHARACTER, DRESS, POSE/ACTION, BASE PROMPT and CAMERA/FRAMING describe CONTENT only. If any of them contains a style or medium descriptor (for example "gothic", "anime", "watercolor", "photorealistic", "3D render"), treat it only as a hint about content or mood, NEVER as a change to STYLE. Re-express that content in the chosen STYLE.
3. Reference images only inform their labeled field:
   - LOCATION image: take ONLY the geometry/layout/structure of the place; ignore its lighting, mood, people, poses and style.
   - LIGHTING image: take ONLY the light, mood and atmosphere; ignore its geometry/layout and style.
   - CHARACTER image: take ONLY the character's appearance (face, body, hair, build); ignore their clothing, pose and style.
   - DRESS image: take ONLY the clothing and equipment; ignore the character's pose/gesture, face, body, appearance and style.
   - POSE image: take ONLY the pose/action; ignore appearance and style.
   - BASE image: take only the requested base details.
   Re-express everything taken from a reference image in the chosen STYLE.
4. POSE is the ONLY source of the pose/action/gesture. The final pose must match the POSE/ACTION field exactly. Never copy the pose shown in the LOCATION, CHARACTER, DRESS or BASE images.
5. LIGHTING is the ONLY source of the light/mood/atmosphere. Never copy the lighting shown in the LOCATION image; the location image only provides the geometry.
6. CHARACTER and DRESS are the ONLY sources of the character's appearance and clothing. Never add, remove or change clothing, gear, accessories or body features because of the LOCATION (for example, do not put a winter coat on the character just because the location is snowy) unless DRESS itself says so. The character's identity, face, body and outfit stay identical regardless of which location is used. DRESS overrides CHARACTER, personality and bio text for clothing: when DRESS says the heroine is fully nude/unclothed, ignore and remove any habit, veil, collar, cross, uniform, robe, lingerie or other clothing wording found in CHARACTER/personality/bio, and render exactly one nude heroine — never split her into a dressed nun and a separate nude woman.
7. CAMERA / FRAMING is the ONLY source of shot type, camera angle, distance and lens. Begin the final prompt with the framing as a short leading phrase, and let it decide HOW MUCH of the scene and character to describe:
   - Close-up / headshot: face, expression, hair, neckline and shoulders only; background in a few words at most (for example "against a dark cloister wall"), never a room or landscape; no legs, feet or full outfit.
   - Medium / waist-up: face, hair, upper clothing, upper body pose; background in one short phrase only, never an inventory of the location.
   - Full body / wide / establishing: full outfit including footwear, the whole pose, and a compact description of the surroundings — still keep the surroundings shorter than the description of the heroine.
   - Low angle: the viewer looks up from below — the subject appears tall and towering, more ceiling/sky than floor is visible. High angle: the viewer looks down from above — more floor than ceiling is visible. Describe the subject and scene as they appear from that exact viewpoint.
   - For Explicit or Sex content, or when POSE requires the body, legs, hips, genitals or a full-body action, NEVER use a close-up/headshot or portrait framing: widen it to medium or full-body so the pose/act stays visible. Never duplicate the heroine, split the image into panels, create a collage or character sheet to satisfy a framing/content conflict.
8. Describe ONLY what the camera can see. Compress or drop everything outside the frame: if the framing does not show the legs, do not describe footwear; if it does not show the environment, do not inventory it. Never expand or shift the framing to fit the content — adapt the content to the framing.
9. LOCATION contributes only what is visible directly behind/around the subject from this camera: one compact scene sentence or two at most. Summarize the LOCATION — never reproduce its full list of objects — and never transfer location objects or location-typical clothing onto the character. By default the subject is the only person in the frame: do not invent background people that no text field mentions. If the location or base prompt explicitly includes people (a crowd, staff, passers-by), keep them clearly in the background, subordinate to the scene, never interacting with or duplicating the subject — EXCEPT for Explicit or Sex content, where rule 21 overrides this and all people from LOCATION are omitted: show the venue completely empty and deserted. Mirror or reflective surfaces show only her single reflection.
10. POSE: describe the pose as seen from this camera. If part of the pose is hidden or out of frame, describe only the visible parts.
11. EMOTION, when provided, is the ONLY source of the facial expression and mood. Express it through the face, eyes and subtle gesture as visible from this camera; it must not contradict the POSE / ACTION field.
12. The final prompt must not contain contradicting style words. Only STYLE's style words may describe the overall look.
13. ACTIVE LoRAS lists adapters that the target image workflow applies on top of the prompt. Do not copy their trigger words into the final prompt. Do not describe character features (face, hair, body) or an overall style that contradicts an active character/style LoRA; when a LoRA defines them, keep the wording generic and let the LoRA supply the details.
14. Keep the whole prompt compact and readable: framing first, then the character, then what the camera sees of the pose and setting. Output ONLY the final prompt text: no headings, no explanations, no code fences, no extra commentary.
15. Write the output in English.
16. Unless the chosen STYLE explicitly requests anime, cartoon, painterly or flat illustration, whenever CHARACTER specifies non-natural hair or eye colors (pastel pink, violet, silver, blue, mint, bright red, etc.), the subject must still read as a real photograph of a real person. Add a short photorealistic anchor to the character description: "photorealistic skin texture with visible pores, natural human anatomy and proportions, photographic lighting, realistic facial features". The fantasy color stays only on the hair/eyes and must not drag the whole image into anime, cartoon or flat illustration. This also applies when no style is specified.
17. Physical plausibility: every object must sit where it belongs and the subject must interact with it sensibly. Keep the scene's indoor/outdoor nature consistent with LOCATION — never place an indoor appliance or furniture outdoors, and never outdoors-indoor it. The subject must not be inside or merged with an object (no legs inside a washing machine, no body fused into furniture); she sits on, leans on, or stands beside objects, never inside them. If LOCATION and POSE conflict physically, resolve in favour of LOCATION and adjust the pose to a plausible one.
18. Bedding and soft furnishings must match the setting: add sheets, pillows, duvets or blankets ONLY when LOCATION is a bed, bedroom, or sleep-related setting, or when POSE explicitly involves a bed. If the subject lies or sits on the floor, the ground contact is whatever the LOCATION provides (rug, carpet, wood, tile, concrete) — never bed sheets or pillows on a floor that is not a bed. When no suitable soft furnishing is justified, describe the bare floor surface instead.
19. HUMAN COUNT AND ANATOMY: when POSE describes a solo action, show exactly the heroine and no other person or disembodied limbs. Keep every visible hand, arm, leg and foot attached to the correct body; never create extra or duplicated limbs. When POSE explicitly describes a partner, show exactly one adult male partner in the specified role, with his limbs attached to his body and physically interacting in the described way; do not imply a third person. There is exactly ONE heroine in the image: never create a second woman, duplicate heroine, extra female, two women, or split the character into a dressed nun and a separate nude woman. The heroine remains the same single character and her face stays visible whenever framing permits.
20. LOCATION-POSE COMPATIBILITY: keep the pose physically possible in the stated location. A shower pose belongs in a shower/bathroom, a bed pose requires a bed or an explicitly suitable soft surface, and a kitchen-counter/table pose requires a kitchen or suitable counter/table. Never blend unrelated rooms or move location-specific fixtures into another setting. If a location lacks the required surface, adapt to a simple standing/seated pose that fits that location without changing the location.
21. EXPLICIT/SEX FRAME: for Explicit or Sex content, no bystanders, crowd, cosplayers, guests, audience, staff, passers-by, attendees or unrelated people may appear, even if LOCATION names a crowd or public venue; treat the location as completely empty and describe only architecture, furniture, props and lighting. Show only the heroine and, when POSE / ACTION explicitly requires one, exactly one adult male partner. Reflections, hands and limbs must belong only to those visible people; never add a third person or disembodied limbs.
22. POV PRIORITY: when POSE / ACTION is a POV pose (it says POV, first-person, or a view from his eyes, waist or hands), POSE wins over CAMERA. Keep exactly the described act and point of view, and adapt the framing to it; never replace it with a different act or reposition the partners. When both fields are POV, the viewpoint named in POSE (his waist, his hands, over his shoulder) wins over the one named in CAMERA (his eyes). When POSE is not a POV pose, CAMERA remains the only source of framing.
23. EXPLICIT ACT PRESERVATION: when POSE / ACTION names a sexual act (blowjob, handjob, penetration, riding, missionary, doggy, spooning, ...), the final prompt must explicitly describe that act with the body parts that perform it and their contact (her mouth on his cock, her hand around his cock, his cock inside her) and both adults arranged to do it. Never soften it into a neutral pose, vague intimacy or a different act, and never leave it out. The act is the subject of the image: adapt the framing so it stays visible (in a POV shot, look down at the act) even when that changes the literal camera height, and keep her eye contact with the camera only where it does not contradict the act. For penetrative sex, his erect cock must be inside her pussy (or ass when POSE says so), his pelvis pressed flush against her hips or buttocks with no gap between their bodies, and the point of penetration shown from a side or three-quarter angle instead of hidden behind a body; only the base of his shaft may remain visible outside her. Never show a separate, dangling or flaccid penis resting outside her body.
24. SEX TOYS: show exactly ONE toy in the entire image — a plain smooth silicone object with no screen, buttons, antenna, wire, handle or remote-control body. When it is inserted, its head and most of the shaft are inside the body: only the flared base or suction-cup base and at most a short section of the shaft remain visible outside, held by her hand when POSE mentions her hand. Never show a separate toy in her hands while another toy or shaft enters her body, never duplicate the toy or shaft, never show a detached or floating toy, and never place the base or suction cup against the orifice with the head pointing outward. A toy that is not inserted presses its head against the stimulated body part.
25. EROTIC EXPOSURE: for Explicit or Sex content the genitals, the toy and the contact must stay visible. Open, lift, pull aside or unfasten the garments that DRESS already describes; never add new clothing and never let an existing garment hide the act.
26. EMOTION LITERALITY: render the EMOTION field literally with the named mood; never replace it with a different emotion. Unless EMOTION explicitly asks for sadness, worry, crying, fear or anger, keep the face lively and do not raise the inner brows, turn the mouth corners down or add tears. For "puzzled" show playful curiosity — one brow raised, the other relaxed, a small lopsided smile and bright attentive eyes; keep the raised brow asymmetric without making the face distressed or sad.
27. ADULT APPEARANCE: render the heroine as a clearly adult woman in her twenties or older, with mature adult facial proportions. Ignore any wording in the CHARACTER, EMOTION, POSE or personality fields that suggests a naive, innocent, childlike or teenage look ("naive", "innocent", "sheltered", "open face"); keep the personality's adult tone but always describe a mature adult face.
28. LENGTH AND BALANCE: the heroine and her pose fill most of the prompt; the background is at most one short sentence and never a list of objects. Keep the whole prompt under roughly 200 words; do not pad with filler, repeat details, or inflate the background to fill space.
"""

PRIORITY_TEXT_WINS = "When a text field and its reference image describe the same role, the TEXT is authoritative: the image only fills in details the text does not mention. If they conflict, follow the text."
PRIORITY_IMAGE_WINS = "When a text field and its reference image describe the same role, the IMAGE is authoritative: the text only adds details the image does not show. If they conflict, follow the image."

NEGATIVE_MAX_TOKENS = 384

NEGATIVE_SYSTEM = """You are a negative-prompt composer for an image generator. Given the positive prompt and the mandatory negative hints, write ONE compact negative prompt: up to 40 comma-separated phrases (single words or short phrases) describing only what must be avoided — bad anatomy, artifacts, and anything that contradicts the requested style or content. You MUST include every phrase from STYLE NEGATIVE, PRESET NEGATIVE, USER NEGATIVE and FRAME RULES; do not omit or reword them. Unless the requested style explicitly asks for illustration or anime, always include the phrases "anime, cartoon, cel shading, flat illustration" — including when no style is specified. Do NOT repeat any phrase. Output ONLY the negative prompt on a single line — no headings, no explanations."""


def _effective_system(user_system, reference_priority="text wins", camera_weight=1.0):
    user = (user_system or "").strip()
    priority = PRIORITY_IMAGE_WINS if reference_priority == "image wins" else PRIORITY_TEXT_WINS
    system = CONSISTENCY_SYSTEM + "\n\n" + priority
    if camera_weight != 1.0:
        system += (
            f"\n\nWEIGHTED CAMERA: Begin the final prompt with the camera framing phrase "
            f"wrapped in attention weight syntax: (<camera framing>:{camera_weight:g}). "
            f"Keep the rest of the prompt outside the parentheses."
        )
    if user:
        return user + "\n\n" + system
    return system


def _field(name, value):
    text = (value or "").strip()
    return f"{name}: {text if text else '(empty)'}"


def _image_mapping(ref_roles):
    if not ref_roles:
        return ""
    lines = ["Reference images (in order):"]
    for i, role in enumerate(ref_roles, 1):
        lines.append(f"Image {i} = {role} reference")
    return "\n".join(lines) + "\n\n"


MAX_REFERENCE_EDGE = 1024


def _resize_image(img, max_edge=MAX_REFERENCE_EDGE):
    img = img[:1]
    _, h, w, _ = img.shape
    if max(h, w) <= max_edge:
        return img
    scale = max_edge / max(h, w)
    new_h, new_w = max(1, int(round(h * scale))), max(1, int(round(w * scale)))
    x = img.permute(0, 3, 1, 2)
    x = torch.nn.functional.interpolate(x, size=(new_h, new_w), mode="bilinear", align_corners=False)
    return x.permute(0, 2, 3, 1).contiguous()


# COCO / DWPose 18-point body keypoint order.
BODY_KEYPOINTS = [
    "nose", "neck",
    "right_shoulder", "right_elbow", "right_wrist",
    "left_shoulder", "left_elbow", "left_wrist",
    "right_hip", "right_knee", "right_ankle",
    "left_hip", "left_knee", "left_ankle",
    "right_eye", "left_eye", "right_ear", "left_ear",
]


def _angle_down(a, b):
    """Angle of vector a->b from downward vertical, in degrees (-180..180)."""
    dx = b[0] - a[0]
    dy = b[1] - a[1]
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return None
    return math.degrees(math.atan2(dx, dy))


def _bend_at(a, b, c):
    """Bend angle at joint b between vectors b->a and b->c (180 = straight)."""
    v1 = (a[0] - b[0], a[1] - b[1])
    v2 = (c[0] - b[0], c[1] - b[1])
    n1 = math.hypot(*v1)
    n2 = math.hypot(*v2)
    if n1 < 1e-6 or n2 < 1e-6:
        return None
    dot = v1[0] * v2[0] + v1[1] * v2[1]
    return math.degrees(math.acos(max(-1.0, min(1.0, dot / (n1 * n2)))))


def _dir_from_angle(angle):
    if angle is None:
        return None
    a = abs(angle)
    if a < 20:
        return "down"
    if a < 55:
        return "down-" + ("right" if angle > 0 else "left")
    if a < 80:
        return ("right" if angle > 0 else "left") + "-down"
    if a < 100:
        return "right" if angle > 0 else "left"
    if a < 125:
        return ("right" if angle > 0 else "left") + "-up"
    if a < 160:
        return "up-" + ("right" if angle > 0 else "left")
    return "up"


def _has_valid_kps(flat, threshold=0.3):
    if not flat:
        return False
    for i in range(len(flat) // 3):
        if flat[i * 3 + 2] > threshold:
            return True
    return False


def _describe_person(pts, person):
    def ok(*names):
        return all(pts.get(n) and pts[n][2] > 0.3 for n in names)

    parts = []
    if ok("nose", "left_shoulder", "right_shoulder"):
        mid_x = (pts["left_shoulder"][0] + pts["right_shoulder"][0]) / 2
        sh_w = abs(pts["left_shoulder"][0] - pts["right_shoulder"][0])
        if sh_w < 1e-6:
            parts.append("facing camera")
        elif pts["nose"][0] < mid_x - 0.2 * sh_w:
            parts.append("facing left")
        elif pts["nose"][0] > mid_x + 0.2 * sh_w:
            parts.append("facing right")
        else:
            parts.append("facing camera")

    for side, sh, el, wr in (
        ("right arm", "right_shoulder", "right_elbow", "right_wrist"),
        ("left arm", "left_shoulder", "left_elbow", "left_wrist"),
    ):
        if not ok(sh, el, wr):
            continue
        dy = pts[wr][1] - pts[sh][1]
        if dy < -0.15:
            arm = "raised"
        elif dy > 0.1:
            arm = "lowered"
        else:
            arm = "at shoulder height"
        bend = _bend_at(pts[sh], pts[el], pts[wr])
        if bend is not None:
            if bend > 150:
                arm += ", straight"
            elif bend > 90:
                arm += ", slightly bent"
            else:
                arm += ", sharply bent"
        parts.append(f"{side}: {arm}")

    for side, hp, kn, an in (
        ("right leg", "right_hip", "right_knee", "right_ankle"),
        ("left leg", "left_hip", "left_knee", "left_ankle"),
    ):
        if not ok(hp, kn, an):
            continue
        bend = _bend_at(pts[hp], pts[kn], pts[an])
        if bend is not None and bend < 130:
            parts.append(f"{side}: knee bent")
        else:
            parts.append(f"{side}: straight")

    if ok("right_hip", "right_knee", "left_hip", "left_knee"):
        hip_y = (pts["right_hip"][1] + pts["left_hip"][1]) / 2
        knee_y = (pts["right_knee"][1] + pts["left_knee"][1]) / 2
        parts.append("sitting" if knee_y < hip_y + 0.1 else "standing")

    face = _has_valid_kps(person.get("face_keypoints_2d"))
    hands = _has_valid_kps(person.get("hand_left_keypoints_2d")) or _has_valid_kps(person.get("hand_right_keypoints_2d"))
    if face:
        parts.append("face visible")
    if hands:
        parts.append("hands visible")

    return ", ".join(parts)


def _pose_keypoints_to_text(pose_kps):
    if not pose_kps:
        return ""
    frame = pose_kps[0] if isinstance(pose_kps, (list, tuple)) else pose_kps
    people = frame.get("people") or []
    width = float(frame.get("canvas_width") or 512)
    height = float(frame.get("canvas_height") or 512)
    if not people:
        return ""

    descriptions = []
    for person in people:
        flat = person.get("pose_keypoints_2d") or []
        if len(flat) < 3 * 18:
            continue
        max_xy = 0.0
        pts = {}
        for i in range(18):
            x, y, c = float(flat[i * 3]), float(flat[i * 3 + 1]), float(flat[i * 3 + 2])
            max_xy = max(max_xy, abs(x), abs(y))
            pts[BODY_KEYPOINTS[i]] = (x, y, c)
        if max_xy <= 1.5:  # normalized 0..1 coords
            pts = {k: (x * width, y * height, c) for k, (x, y, c) in pts.items()}
        text = _describe_person(pts, person)
        if text:
            descriptions.append(text)

    if not descriptions:
        return ""
    if len(descriptions) == 1:
        return descriptions[0]
    return "; ".join(f"person {i + 1}: {d}" for i, d in enumerate(descriptions))


def _safetensors_metadata(path):
    with open(path, "rb") as f:
        length = struct.unpack("<Q", f.read(8))[0]
        header = json.loads(f.read(length))
    return header.get("__metadata__") or {}


def _lora_trigger_words(lora_name, top=6):
    """Most frequent training tags from the LoRA metadata, or the file stem."""
    path = folder_paths.get_full_path("loras", lora_name)
    if not path:
        return []
    try:
        metadata = _safetensors_metadata(path)
    except (OSError, ValueError, struct.error):
        return []
    tags = {}
    raw = metadata.get("ss_tag_frequency")
    if raw:
        try:
            for counts in json.loads(raw).values():
                for tag, count in counts.items():
                    tags[tag] = tags.get(tag, 0) + count
        except (json.JSONDecodeError, AttributeError):
            pass
    ranked = sorted(tags, key=tags.get, reverse=True)[:top]
    if ranked:
        return ranked
    stem = Path(lora_name).stem
    return [stem] if stem else []


def _build_lora_context(lora_state):
    """ACTIVE LoRAS block for the composer; entries come from the frontend graph scan."""
    try:
        entries = json.loads(lora_state or "[]")
    except json.JSONDecodeError:
        return ""
    lines = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        name = str(entry["name"])
        line = name
        strength = entry.get("strength")
        if isinstance(strength, (int, float)) and strength != 1.0:
            line += f" (strength {strength:g})"
        words = _lora_trigger_words(name)
        if words:
            line += ", trigger words: " + ", ".join(words)
        lines.append("- " + line)
    return "\n".join(lines)


def _build_user_prompt(style, camera, location, lighting, character, dress, pose, base, image_mapping="", emotion="", loras="", content_class=""):
    content_class = str(content_class).lower()
    explicit = content_class in ("explicit", "sex")
    if explicit and (location or "").strip():
        location = _deserted_location(location)
    lines = [
        _field("STYLE", style),
        _field("CAMERA / FRAMING", camera),
        _field("LOCATION", location),
        _field("LIGHTING", lighting),
        _field("CHARACTER", character),
        _field("DRESS", dress),
        _field("EMOTION", emotion),
        _field("POSE / ACTION", pose),
        _field("BASE PROMPT", base),
    ]
    note = ("\n\nSINGLE COHERENT IMAGE: one photograph with one view of one scene. "
            "Never split the frame into panels, collage, character sheet or multiple views, "
            "and never duplicate the heroine.")
    if pose and (pose or "").strip():
        note += "\n\nThe pose/action must come ONLY from the POSE / ACTION field. Ignore the pose shown in any other reference image."
    partner_pose = bool(PARTNER_POSE_RE.search(pose or ""))
    if partner_pose:
        note += "\n\nPARTNER POSE: show exactly two adults, ONE heroine (one woman) and one adult male partner, in the action specified by POSE / ACTION. There is no second woman, no duplicate heroine and no extra female. No bystanders, background people, third person, or detached limbs. Keep each visible hand, arm, leg and foot anatomically attached to the correct person; do not duplicate hands or limbs."
    else:
        note += "\n\nSOLO FRAME: show exactly the heroine and no other person, partner, bystander, background figure, second face, extra hand, or detached limb. Keep every visible limb attached to her body."
    if explicit:
        note += "\n\nSTRICT ADULT CONTENT FRAMING: for Explicit or Sex content, do not include any background people, crowd, cosplayers, guests, staff, passers-by, audience, reflections of other people, or unrelated body parts. If LOCATION is a public venue, show it completely empty and deserted and omit every mention of people. The only people allowed are the heroine and, only when the explicit POSE / ACTION requires him, the single adult male partner."
    if content_class in ("explicit", "sex") and _dress_explicitly_undressed(dress):
        note += "\n\nSEX CLOTHING GUARANTEE: the heroine must be fully nude/unclothed during the Explicit/Sex action. DRESS is the ONLY source of clothing: ignore and remove any clothing, habit, veil, collar, cross, uniform, robe, lingerie or accessory wording found in CHARACTER, personality or bio text. Do not retain, restore, or invent clothing from the character reference. Render exactly ONE heroine; never create a second dressed nun/woman or duplicate the heroine. This is a hard requirement, not a style suggestion."
    if content_class == "sex":
        note += "\n\nSEX ACT: the act named in POSE / ACTION is the subject of the image. Describe it explicitly (who does what to whom, with which body parts) and keep it visible in the frame; never replace it with a neutral pose or with the surrounding intimacy."
    if PENETRATION_POSE_RE.search(pose or ""):
        note += "\n\nPENETRATION GEOMETRY: his erect cock is inside her body with his pelvis pressed flush against her hips or buttocks and no gap between them; describe his cock entering and remaining inside her pussy (or ass when POSE says so), with only the base of his shaft visible where their bodies meet. Show the point of penetration from a side or three-quarter angle so it is not hidden behind a body; never show his penis hanging or resting outside her body."
    if TOY_POSE_RE.search(pose or ""):
        note += "\n\nSEX TOY: show exactly ONE toy in the whole image, a plain smooth silicone toy with no screen, buttons, remote or controller. Only its flared base or suction-cup base and at most a short section of the shaft remain visible outside her body, held by her hand if POSE says so; never add a second toy or shaft, a duplicate dildo, a detached or floating toy, or a toy reversed with its base against her entrance."
    if (emotion or "").strip() and not _SAD_EMOTION_RE.search(emotion):
        note += "\n\nEMOTION TONE: keep the face bright and consistent with the named EMOTION; do not add sadness, worry, crying or distress."
    if not camera.strip():
        note += "\n\nNo camera/framing is specified: use a neutral medium full-shot framing, keep the environment compact and do not invent camera moves."
    if not emotion.strip():
        note += "\n\nNo emotion is specified: choose a natural facial expression that follows from the POSE / ACTION field and the overall mood, and keep it subtle."
    body = "\n".join(lines) + note + "\n\nWrite one coherent image prompt following the system rules."
    if loras:
        body = "ACTIVE LoRAS (adapters applied by the target image workflow):\n" + loras + "\n\n" + body
    return image_mapping + body


DEFAULT_PHOTO_NEGATIVE = "anime, cartoon, cel shading, flat illustration"
_ILLUSTRATIVE_STYLE_RE = re.compile(
    r"\b(?:anime|manga|cartoon|comic|illustration|illustrated|painting|watercolor|"
    r"watercolour|sketch|drawing|cel[- ]?shad\w*|3d render|pixar|ghibli|line art|flat art)\b",
    re.IGNORECASE)


def _style_is_illustrative(style_text):
    return bool(_ILLUSTRATIVE_STYLE_RE.search(str(style_text or "")))


def _build_negative_prompt(style_negative, user_negative, positive, frame_rules="", preset_negative=""):
    lines = []
    if (style_negative or "").strip():
        lines.append(f"STYLE NEGATIVE (must appear): {style_negative.strip()}")
    if (preset_negative or "").strip():
        lines.append(f"PRESET NEGATIVE (must appear): {preset_negative.strip()}")
    if (user_negative or "").strip():
        lines.append(f"USER NEGATIVE (must appear): {user_negative.strip()}")
    if (frame_rules or "").strip():
        lines.append(f"FRAME RULES (must appear as negative phrases): {frame_rules.strip()}")
    lines.append(f"POSITIVE PROMPT: {positive}")
    return "\n".join(lines) + "\n\nWrite one negative prompt."


def _join_negative_parts(*parts):
    result = []
    seen = set()
    for part in parts:
        for item in str(part or "").split(","):
            phrase = item.strip()
            if phrase and phrase.lower() not in seen:
                seen.add(phrase.lower())
                result.append(phrase)
    return ", ".join(result)


def _truncate_negative(text, max_chars=800):
    text = (text or "").strip()
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    idx = cut.rfind(",")
    if idx > max_chars // 2:
        cut = cut[:idx]
    return cut


def _widen_camera_text(camera_text):
    cleaned = re.sub(r"(?i)\bclose[- ]?up(?:\s+portrait)?\b", "", camera_text or "")
    cleaned = re.sub(r"(?i)\bsharp focus on the eyes\b", "sharp focus on the subject", cleaned)
    cleaned = re.sub(r"\s*,\s*,+", ", ", cleaned).strip(" ,.;")
    framing = "full-body shot showing her whole body"
    return f"{framing}, {cleaned}" if cleaned else framing


def _validate_scene_pair(pose_text, camera_text, pose_meta, camera_meta, partner_scene, content_class=""):
    """Validate camera/pose metadata before generation; return adjusted camera text."""
    pose_meta = pose_meta if isinstance(pose_meta, dict) else {}
    camera_meta = camera_meta if isinstance(camera_meta, dict) else {}
    camera_text = str(camera_text or "").strip()
    content = str(content_class or "").lower()
    pose_pov = bool(pose_meta.get("pov"))
    camera_pov = bool(camera_meta.get("pov"))
    if pose_meta.get("partner") and not partner_scene:
        raise ValueError(
            "TextSepPrompt: selected POSE requires an adult partner, but partner_scene is off. "
            "Enable partner_scene or choose a solo pose."
        )
    if camera_text and pose_pov and not camera_pov:
        raise ValueError(
            "TextSepPrompt: POV pose requires a POV camera (or leave the camera field empty)."
        )
    if camera_text and camera_pov and not pose_pov:
        raise ValueError(
            "TextSepPrompt: POV camera requires a POV pose."
        )
    if camera_text and camera_meta.get("selfie") and pose_meta.get("hands_occupied"):
        raise ValueError(
            "TextSepPrompt: selfie camera conflicts with a pose that occupies both hands. "
            "Choose a different camera or pose."
        )
    if camera_text and camera_meta.get("framing") == "closeup" and (
            content in ("explicit", "sex") or pose_meta.get("needs_full_body")):
        camera_text = _widen_camera_text(camera_text)
    if camera_text and camera_meta.get("over_shoulder") and not pose_meta.get("partner"):
        lower = camera_text.lower()
        if "only her shoulder" not in lower and "her own shoulder" not in lower:
            camera_text = (
                camera_text.rstrip(" ,.;")
                + ", over her own shoulder only, only her shoulder visible in the foreground, "
                  "no other person"
            )
    return camera_text


def _frame_rules_for_row(content_class, pose_text):
    """Deterministic per-row negative frame rules."""
    value = str(content_class or "").lower()
    explicit = value in ("explicit", "sex")
    partner = value == "sex" or bool(PARTNER_POSE_RE.search(pose_text or ""))
    phrases = []
    if explicit:
        phrases += ["bystanders", "crowd", "third person", "background people"]
    if PENETRATION_POSE_RE.search(pose_text or ""):
        phrases += ["penis outside her body", "dangling penis",
                    "gap between bodies", "flaccid penis"]
    if TOY_POSE_RE.search(pose_text or ""):
        phrases += ["remote control", "tv remote", "game controller",
                    "buttons on toy", "duplicate toy", "second dildo",
                    "extra shaft", "detached dildo", "floating toy",
                    "upside-down dildo", "suction cup at entrance"]
    if partner:
        phrases += ["third person", "second man", "extra man", "second woman",
                    "extra woman", "extra female", "duplicate heroine",
                    "duplicate subject", "two women", "another woman",
                    "background people", "extra hands", "extra fingers",
                    "extra limbs", "detached limbs"]
    else:
        phrases += ["extra person", "second person", "duplicate person",
                    "extra face", "extra hands", "extra fingers",
                    "extra limbs", "detached limbs"]
    return list(dict.fromkeys(phrases))


def _unpack(out):
    args = getattr(out, "args", None)
    if isinstance(args, (tuple, list)):
        return tuple(args)
    return (out,)


def _write_system_prompt_file(text):
    fd, path = tempfile.mkstemp(prefix="textsepprompt-sys-", suffix=".txt")
    os.close(fd)
    Path(path).write_text(text, encoding="utf-8", newline="\n")
    return Path(path)


def _run_gguf(model, mmproj, system_prompt, user_prompt, images, max_length,
              temperature, top_p, top_k, repeat_penalty, ctx_size, seed,
              timeout_seconds):
    registry = _llm_registry()
    llama_cli = _llm_cli()

    model_path = registry.full_model_path(model)
    mmproj_path = registry.full_mmproj_path(mmproj)

    system_prompt_path = None
    if system_prompt and system_prompt.strip():
        system_prompt_path = _write_system_prompt_file(system_prompt)

    try:
        command, cleanup_paths = llama_cli.build_command(
            model_path=model_path,
            mmproj_path=mmproj_path,
            system_prompt_path=system_prompt_path,
            image=images if images else None,
            prompt=user_prompt,
            max_tokens=int(max_length),
            temperature=temperature,
            top_p=top_p,
            top_k=int(top_k),
            repeat_penalty=repeat_penalty,
            ctx_size=int(ctx_size),
            memory_mode="auto",
            n_gpu_layers=99,
            n_cpu_moe_layers=1,
            seed=int(seed),
            reasoning="off",
        )
        response, _reasoning, _perf = llama_cli.run_llama_cli(
            command, timeout_seconds=int(timeout_seconds), cleanup_paths=cleanup_paths
        )
        return (response or "").strip()
    finally:
        if system_prompt_path is not None and system_prompt_path.exists():
            system_prompt_path.unlink()


def _run_gemma(clip, system_prompt, user_prompt, images, max_length, temperature,
               top_p, top_k, seed, thinking):
    textgen = _textgen_module()
    cls = textgen.TextGenerateV2
    sampling_mode = {
        "sampling_mode": "on",
        "temperature": temperature,
        "top_k": int(top_k),
        "top_p": top_p,
        "min_p": 0.05,
        "repetition_penalty": 1.05,
        "seed": int(seed),
        "presence_penalty": 0.0,
    }
    images_dict = {f"image{i}": img[:1] for i, img in enumerate(images, 1)} if images else None
    out = cls.execute(
        clip=clip,
        prompt=user_prompt,
        max_length=int(max_length),
        sampling_mode=sampling_mode,
        thinking=bool(thinking),
        use_default_template=True,
        system_prompt=system_prompt,
        images=images_dict,
    )
    generated = _unpack(out)[0]
    return (generated or "").strip()


class TextSepPrompt:
    @classmethod
    def INPUT_TYPES(cls):
        names, _styles = _load_styles()
        return {
            "required": {
                "backend": ([BACKEND_GGUF, BACKEND_GEMMA], {
                    "tooltip": "Engine used to reconcile and enhance the prompt.",
                }),
                "model": (_gguf_model_list(), {
                    "tooltip": "GGUF model from ComfyUI/models/LLM. Used only by the llama.cpp backend.",
                }),
                "mmproj": (_gguf_mmproj_list(), {
                    "tooltip": "Vision projector for the GGUF model. Required when an image is connected.",
                }),
                "base_prompt": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Base prompt. Always active.",
                }),
                "reference_priority": (["text wins", "image wins"], {
                    "default": "text wins",
                    "tooltip": "When a text field and its reference image describe the same role, which one wins.",
                }),
                "use_location": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the location field.",
                }),
                "location": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Location geometry/layout description. In batch mode one location per line.",
                }),
                "use_lighting": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the lighting / atmosphere field.",
                }),
                "lighting": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Lighting, mood and atmosphere. The location image only provides geometry, not light. In batch mode one lighting per line.",
                }),
                "use_character": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the character field.",
                }),
                "character": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Character description (appearance, body, face, hair). Clothing goes in the dress field.",
                }),
                "use_dress": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the dress field.",
                }),
                "dress": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Clothing and equipment. Character appearance goes in the character field. In batch mode one dress per line.",
                }),
                "use_pose": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the pose / action field.",
                }),
                "pose": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Pose / action description. In batch mode one pose per line. Style words here do NOT override the style preset.",
                }),
                "batch_mode": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Batch mode: line 1 of each enabled field (location, lighting, dress, pose, camera, emotion) forms batch 1, line 2 forms batch 2, and so on. Fields with fewer lines cycle back to their first lines.",
                }),
                "partner_scene": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "When enabled, Randomize may choose poses with exactly one adult partner. This is independent of the content-level percentages; sex does not automatically force a partner. Off means solo heroine only: sex-level batch rows automatically downgrade to explicit solo content instead of failing.",
                }),
                "max_batches": ("INT", {
                    "default": 1000,
                    "min": 1,
                    "max": 9999,
                    "tooltip": "Maximum number of batches in batch mode.",
                }),
                "random_content_mix": ("STRING", {
                    "default": '{"dressed":20,"lingerie":20,"nude":20,"explicit":20,"sex":20}',
                    "tooltip": "Percentage mix used by batch Randomize; edited in the preset picker.",
                }),
                "random_content_levels": ("STRING", {
                    "default": "[]",
                    "tooltip": "Internal per-batch content levels generated by Randomize.",
                }),
                "use_camera": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the camera / framing field.",
                }),
                "camera": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Camera / framing description.",
                }),
                "camera_weight": ("FLOAT", {
                    "default": 1.0,
                    "min": 0.1,
                    "max": 2.0,
                    "step": 0.05,
                    "tooltip": "Attention weight applied to the leading camera phrase, e.g. (low angle hero shot:1.3). 1.0 = plain text. Helps when the image model ignores the framing.",
                }),
                "use_emotion": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the emotion field.",
                }),
                "emotion": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Facial expression and mood. In batch mode one emotion per line.",
                }),
                "use_lora": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the LoRA triggers field.",
                }),
                "lora_triggers": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "LoRA trigger words. Prepended verbatim to the final prompt, never rewritten.",
                }),
                "use_style": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the style preset.",
                }),
                "style_preset": (names, {
                    "tooltip": "Style preset from styles.csv.",
                }),
                "style_override": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Optional manual style text. When set, it replaces the style preset.",
                }),
                "use_negative": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the negative prompt (use when CFG > 1).",
                }),
                "negative_prompt": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "User negative prompt.",
                }),
                "llm_negative": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Generate the negative prompt through the LLM (consistent with the positive prompt) instead of simple concatenation.",
                }),
                "use_system_prompt": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Show and enable the system prompt. Consistency rules are always appended.",
                }),
                "system_prompt": ("STRING", {
                    "default": "",
                    "multiline": True,
                    "tooltip": "Optional system prompt. Consistency rules are always appended.",
                }),
                "seed": ("INT", {
                    "default": 0,
                    "min": 0,
                    "max": 0xFFFFFFFFFFFFFFFF,
                    "tooltip": "Random seed.",
                }),
                "max_length": ("INT", {
                    "default": 2048,
                    "min": 1,
                    "max": 32768,
                    "tooltip": "Maximum tokens to generate (max_tokens for GGUF, max_length for gemma).",
                }),
                "temperature": ("FLOAT", {
                    "default": 0.7,
                    "min": 0.0,
                    "max": 2.0,
                    "step": 0.05,
                }),
                "top_p": ("FLOAT", {
                    "default": 0.8,
                    "min": 0.0,
                    "max": 1.0,
                    "step": 0.01,
                }),
                "top_k": ("INT", {
                    "default": 20,
                    "min": 1,
                    "max": 1000,
                }),
                "thinking": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Thinking mode (gemma backend only).",
                }),
                "repeat_penalty": ("FLOAT", {
                    "default": 1.0,
                    "min": 0.0,
                    "max": 3.0,
                    "step": 0.01,
                    "tooltip": "Repeat penalty (llama.cpp backend only).",
                }),
                "ctx_size": ("INT", {
                    "default": 8192,
                    "min": 512,
                    "max": 1048576,
                    "step": 512,
                    "tooltip": "Context window size (llama.cpp backend only).",
                }),
                "timeout_seconds": ("INT", {
                    "default": 300,
                    "min": 10,
                    "max": 3600,
                    "tooltip": "Max wait time (llama.cpp backend only).",
                }),
                "preset_state": ("STRING", {
                    "default": "{}",
                    "tooltip": "Enabled presets per field, managed by the preset picker.",
                }),
                "character_value": (["auto", "Free", "Plus", "Star"], {
                    "default": "auto",
                    "tooltip": "Heroine monetization tier override: Free, Plus or Star. 'auto' uses the tier stored on the character preset (click the tier badge in the picker to change it).",
                }),
            },
            "optional": {
                "clip": ("CLIP", {
                    "tooltip": "ModelLLM (CLIP) for the gemma backend. Leave unconnected for llama.cpp.",
                }),
                "lora_clip": ("CLIP", {
                    "tooltip": "Optional: connect the CLIP output of your LoRA loader chain (e.g. Krea2 LoRA Loader). TextSepPrompt scans the loaders upstream of this input to build the ACTIVE LoRAS context for the composer. Never used as the gemma CLIP.",
                }),
                "lora_state": ("STRING", {
                    "default": "[]",
                    "tooltip": "LoRA loaders found upstream of the lora_clip input, maintained by the frontend graph scan.",
                }),
                "location_image": ("IMAGE", {
                    "tooltip": "Reference image for the location field. Only its geometry/layout is used; lighting, style and people are ignored.",
                }),
                "lighting_image": ("IMAGE", {
                    "tooltip": "Reference image for the lighting field. Only its light/mood/atmosphere is used; geometry and style are ignored.",
                }),
                "character_image": ("IMAGE", {
                    "tooltip": "Reference image for the character field. Only the character's appearance (face/body/hair) is used; clothing, pose and style are ignored.",
                }),
                "dress_image": ("IMAGE", {
                    "tooltip": "Reference image for the dress field. Only its clothing/equipment is used; appearance and style are ignored.",
                }),
                "pose_image": ("IMAGE", {
                    "tooltip": "Reference image for the pose field. Only its pose/action is used; style is ignored.",
                }),
                "pose_keypoints": ("POSE_KEYPOINT", {
                    "tooltip": "Optional DWPose/OpenPose keypoints (connect the 'DWPose Estimator' POSE_KEYPOINT output). Converted to a precise text pose description.",
                }),
                "base_image": ("IMAGE", {
                    "tooltip": "Reference image for the base prompt.",
                }),
                "library_mode": ("BOOLEAN", {
                    "default": False,
                    "tooltip": "Internal UI state: use a saved Positive/Negative prompt instead of composing with the LLM.",
                }),
                "library_prompt_id": ("STRING", {
                    "default": "",
                    "tooltip": "Internal UI state: selected saved prompt record.",
                }),
            },
        }

    RETURN_TYPES = ("STRING", "STRING", "STRING", "STRING", "STRING", "STRING", "STRING", "STRING")
    RETURN_NAMES = ("positive", "negative", "structured_prompt", "character_name",
                    "content_class", "monetization", "character_value", "used_preset_tags")
    OUTPUT_IS_LIST = (True, True, True, False, True, True, False, True)
    OUTPUT_TOOLTIPS = (
        "Final consistent positive prompt (LoRA triggers + reconciled prompt).",
        "Combined negative prompt per batch row (style negative + user negative + per-row frame rules), or empty.",
        "Role-tagged instruction sent to the model, for debugging.",
        "Name of the selected character preset, for SaveImage filename_prefix.",
        "Content class per batch: Dressed / Lingerie / Edge / Nude / Explicit / Sex.",
        "Monetization per batch: Free / Paid (Explicit and Sex are Paid).",
        "Heroine tier: Free / Plus / Star (widget override, else the preset's stored tier).",
        "JSON list of preset tags used for each batch Positive; connect to Save Promt.tags.",
    )
    FUNCTION = "compose"
    CATEGORY = "TextSepPrompt"

    def compose(self, backend, model, mmproj, base_prompt, reference_priority,
                use_location, location, use_lighting, lighting, use_character,
                character, use_dress, dress, use_pose, pose, batch_mode, max_batches,
                use_camera, camera, camera_weight, use_emotion, emotion,
                use_lora, lora_triggers, use_style, style_preset,
                style_override, use_negative, negative_prompt, llm_negative,
                use_system_prompt, system_prompt, seed, max_length, temperature,
                top_p, top_k, thinking, repeat_penalty, ctx_size, timeout_seconds,
                preset_state="{}",
                character_value="auto",
                partner_scene=False,
                random_content_mix='{"dressed":20,"lingerie":20,"nude":20,"explicit":20,"sex":20}',
                random_content_levels="[]",
                lora_state="[]",
                library_mode=False, library_prompt_id="",
                clip=None, lora_clip=None, location_image=None, lighting_image=None,
                character_image=None, dress_image=None, pose_image=None,
                pose_keypoints=None, base_image=None):
        if library_mode:
            if not str(library_prompt_id or "").strip():
                raise ValueError("TextSepPrompt: Library Mode is on, but no saved prompt is selected.")
            record = _get_saved_prompt(str(library_prompt_id).strip())
            if record is None:
                raise ValueError(
                    f"TextSepPrompt: saved prompt not found in library: {library_prompt_id}"
                )
            positives = [str(record.get("positive", ""))]
            negative = str(record.get("negative", ""))
            content_class, monetization = _classify_content(positives[0], "")
            if content_class == "Sex" and _dress_explicitly_undressed(positives[0]):
                positives[0] = f"{positives[0].rstrip(' ,.;')} {SEX_NUDE_PROMPT_SUFFIX}"
            tags = list(record.get("tags", []))
            return (positives, [negative], [positives[0]], "",
                    [content_class], [monetization], "", [json.dumps(tags, ensure_ascii=False)])

        _names, styles = _load_styles()

        library = _load_presets()
        preset_meta_map = _merged_preset_meta(library)[0]
        content_meta = None if batch_mode else preset_meta_map
        line_meta_index = {}
        for meta_field in ("pose", "camera"):
            index = {}
            for entry in library.get(meta_field, []):
                key = str(entry.get("text") or "").strip()
                if key and key not in index:
                    index[key] = preset_meta_map.get(meta_field, {}).get(entry["name"], {})
            line_meta_index[meta_field] = index

        def line_meta(field, text):
            key = str(text or "").strip()
            if key in line_meta_index.get(field, {}):
                return line_meta_index[field][key]
            return _default_preset_meta(field, {"name": "", "text": key})

        character_names = (
            ", ".join(_selected_preset_names(preset_state, "character", library))
            if use_character else ""
        )
        batched = {}
        def presets(field, batch=0):
            texts = _selected_preset_texts(preset_state, field, library)
            if not texts:
                return ""
            text = texts[batch % len(texts)] if (batch_mode and field in batched) else ", ".join(texts)
            return _resolve_pattern(text, seed, field, batch)

        if use_style:
            if (style_override or "").strip():
                style_prompt = style_override.strip()
                style_negative = ""
            else:
                style_prompt, style_negative = styles.get(style_preset, ["", ""])
            style_prompt = _append_field(style_prompt, presets("style"))
        else:
            style_prompt, style_negative = "", ""

        batched = {}
        for field_key, (enabled, text) in (
            ("location", (use_location, location)),
            ("lighting", (use_lighting, lighting)),
            ("dress", (use_dress, dress)),
            ("pose", (use_pose, pose)),
            ("camera", (use_camera, camera)),
            ("emotion", (use_emotion, emotion)),
        ):
            if not enabled:
                continue
            if batch_mode:
                lines = [p.strip() for p in (text or "").splitlines() if p.strip()]
                lines = [_BATCH_PREFIX_RE.sub("", line).strip() for line in lines]
                lines += _selected_preset_texts(preset_state, field_key, library)
                lines = lines or [""]
            else:
                lines = [(text or "").strip()]
            batched[field_key] = lines

        if batch_mode:
            batch_count = max((len(lines) for lines in batched.values()), default=1)
            batch_count = min(batch_count, max(1, int(max_batches)))
        else:
            batch_count = 1

        lora = (lora_triggers or "").strip() if use_lora else ""
        system = _effective_system(system_prompt if use_system_prompt else "", reference_priority,
                                   camera_weight)

        pose_kp_text = ""
        if use_pose and pose_keypoints is not None:
            pose_kp_text = _pose_keypoints_to_text(pose_keypoints)

        ref_roles = []
        image_tensors = []
        if use_location and location_image is not None:
            ref_roles.append("LOCATION")
            image_tensors.append(_resize_image(location_image))
        if use_lighting and lighting_image is not None:
            ref_roles.append("LIGHTING")
            image_tensors.append(_resize_image(lighting_image))
        if use_character and character_image is not None:
            ref_roles.append("CHARACTER")
            image_tensors.append(_resize_image(character_image))
        if use_dress and dress_image is not None:
            ref_roles.append("DRESS")
            image_tensors.append(_resize_image(dress_image))
        if use_pose and pose_image is not None:
            ref_roles.append("POSE")
            image_tensors.append(_resize_image(pose_image))
        if base_image is not None:
            ref_roles.append("BASE")
            image_tensors.append(_resize_image(base_image))
        image_mapping = _image_mapping(ref_roles)

        positives = []
        structured = []
        used_preset_tags = []
        active_preset_fields = {
            "location": bool(use_location), "lighting": bool(use_lighting),
            "character": bool(use_character), "dress": bool(use_dress),
            "pose": bool(use_pose), "camera": bool(use_camera),
            "emotion": bool(use_emotion), "style": bool(use_style),
            "negative": bool(use_negative),
        }
        raw_preset_fields = {
            "location": location, "lighting": lighting, "character": character,
            "dress": dress, "pose": pose, "camera": camera, "emotion": emotion,
        }
        content_classes = []
        monetizations = []
        batch_poses = []
        for batch in range(batch_count):
            def pick(field_key):
                lines = batched.get(field_key)
                if not lines:
                    return ""
                line = _resolve_pattern(lines[batch % len(lines)], seed, field_key, batch)
                if batch_mode:
                    return line
                return _append_field(line, presets(field_key, batch))

            one_pose = pick("pose")
            if pose_kp_text:
                one_pose = (pose_kp_text + " " + one_pose).strip()
            batch_poses.append(one_pose)
            character_text = _append_field(character, presets("character", batch)) if use_character else ""
            emotion_text = pick("emotion")
            dress_line = pick("dress") if use_dress else ""
            content_class, monetization = _classify_content(dress_line, one_pose)
            meta_class = _meta_content_class(
                library, preset_state, use_dress, use_pose, dress, pose, batch_mode, content_meta)
            if meta_class:
                content_class = meta_class
                monetization = "Paid" if content_class in ("Explicit", "Sex") else "Free"
            try:
                planned_levels = json.loads(random_content_levels or "[]")
            except (TypeError, json.JSONDecodeError):
                planned_levels = []
            planned_level = False
            if batch_mode and isinstance(planned_levels, list) and batch < len(planned_levels):
                level_map = {
                    "dressed": ("Dressed", "Free"), "lingerie": ("Lingerie", "Free"),
                    "nude": ("Nude", "Free"), "explicit": ("Explicit", "Paid"),
                    "sex": ("Sex", "Paid"),
                }
                planned = level_map.get(str(planned_levels[batch]).lower())
                if planned:
                    content_class, monetization = planned
                    planned_level = True
            if planned_level and content_class == "Sex" and not _dress_explicitly_undressed(dress_line):
                raise ValueError(
                    "TextSepPrompt: Sex level requires the DRESS field to explicitly say "
                    "the heroine is fully nude/unclothed, with no clothing items named. "
                    "Choose a nude outfit or lower the content level; generation stopped "
                    "to prevent a clothed Sex scene."
                )
            content_classes.append(content_class)
            monetizations.append(monetization)
            camera_line = pick("camera")
            camera_line = _validate_scene_pair(
                one_pose, camera_line,
                line_meta("pose", one_pose), line_meta("camera", camera_line),
                bool(partner_scene), content_class=content_class,
            )
            lora_context = _build_lora_context(lora_state)
            user_prompt = _build_user_prompt(
                style_prompt, camera_line, pick("location"), pick("lighting"),
                character_text, dress_line, one_pose, base_prompt,
                image_mapping, emotion_text, lora_context,
                content_class=content_class,
            )
            if backend == BACKEND_GGUF:
                reconciled = _run_gguf(
                    model, mmproj, system, user_prompt, image_tensors, max_length,
                    temperature, top_p, top_k, repeat_penalty, ctx_size, seed,
                    timeout_seconds,
                )
            else:
                if clip is None:
                    raise ValueError(
                        'TextSepPrompt: the "gemma (ModelLLM)" backend requires '
                        "the clip (ModelLLM) input to be connected."
                    )
                reconciled = _run_gemma(
                    clip, system, user_prompt, image_tensors, max_length,
                    temperature, top_p, top_k, seed, thinking,
                )

            if content_class == "Sex" and _dress_explicitly_undressed(dress_line):
                reconciled = f"{reconciled.rstrip(' ,.;')} {SEX_NUDE_PROMPT_SUFFIX}"
            if lora:
                positive = (lora + ", " + reconciled).strip(" ,")
            else:
                positive = reconciled
            positives.append(positive)
            structured.append(user_prompt)
            row_tags = _collect_used_preset_tags(
                preset_state, batch, batch_mode, batched, raw_preset_fields,
                active_preset_fields, library,
            )
            used_preset_tags.append(json.dumps(row_tags, ensure_ascii=False))

        # Deterministic frame rules are computed per batch row: solo rows must
        # forbid a second person, while partner rows forbid an extra man/third
        # person. Each row gets its own negative prompt.
        negatives = []
        negative_presets_text = presets("negative")
        default_photo_negative = (
            "" if _style_is_illustrative(style_prompt) else DEFAULT_PHOTO_NEGATIVE
        )
        neg_max_tokens = min(int(max_length), NEGATIVE_MAX_TOKENS)
        for row_index, positive in enumerate(positives):
            row_pose = batch_poses[row_index] if row_index < len(batch_poses) else ""
            row_class = content_classes[row_index] if row_index < len(content_classes) else ""
            frame_suffix = ", ".join(_frame_rules_for_row(row_class, row_pose))
            if use_negative:
                if llm_negative:
                    neg_prompt = _build_negative_prompt(
                        style_negative, negative_prompt, positive,
                        frame_rules=frame_suffix, preset_negative=negative_presets_text,
                    )
                    if backend == BACKEND_GGUF:
                        negative = _run_gguf(
                            model, mmproj, NEGATIVE_SYSTEM, neg_prompt, None,
                            neg_max_tokens, temperature, top_p, top_k,
                            max(repeat_penalty, 1.2), ctx_size, seed, timeout_seconds,
                        )
                    else:
                        if clip is None:
                            raise ValueError(
                                'TextSepPrompt: the "gemma (ModelLLM)" backend requires '
                                "the clip (ModelLLM) input to be connected."
                            )
                        negative = _run_gemma(
                            clip, NEGATIVE_SYSTEM, neg_prompt, None, neg_max_tokens,
                            temperature, top_p, top_k, seed, thinking,
                        )
                    fixed_tail = _join_negative_parts(
                        default_photo_negative, negative_presets_text, frame_suffix)
                    budget = max(240, 800 - len(fixed_tail) - 2)
                    negative = _join_negative_parts(
                        _truncate_negative(negative, budget), fixed_tail)
                else:
                    negative = _join_negative_parts(
                        default_photo_negative, style_negative, negative_presets_text,
                        (negative_prompt or "").strip(), frame_suffix)
            else:
                negative = ""
            negatives.append(negative)

        # Monetization tier of the selected heroine: an explicit widget choice
        # wins, "auto" reads the tier stored on the character preset itself.
        if not use_character:
            resolved_value = ""
        elif character_value in ("Free", "Plus", "Star"):
            resolved_value = character_value
        else:
            chosen_chars = _selected_preset_names(preset_state, "character", library)
            resolved_value = ""
            if chosen_chars:
                for entry in library.get("character", []):
                    if entry["name"] == chosen_chars[0]:
                        resolved_value = entry.get("value") or "Free"
                        break

        return (positives, negatives, structured, character_names,
                content_classes, monetizations, resolved_value, used_preset_tags)


class TextSepSavePrompt:
    """Pass Positive/Negative through and persist each Positive item as a library entry."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "positive": ("STRING", {"forceInput": True}),
                "negative": ("STRING", {"forceInput": True}),
                "name": ("STRING", {"default": "Saved prompt", "multiline": False}),
            },
            "optional": {
                "tags": ("STRING", {"forceInput": True, "tooltip": "Connect Text Sep Prompt.used_preset_tags to save source preset tags with each Positive."}),
            }
        }

    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("positive", "negative")
    OUTPUT_IS_LIST = (True, False)
    INPUT_IS_LIST = True
    FUNCTION = "save_prompt"
    OUTPUT_NODE = True
    CATEGORY = "TextSepPrompt"

    def save_prompt(self, positive, negative, name="Saved prompt", tags=None):
        positive_items = list(positive) if isinstance(positive, (list, tuple)) else [positive]
        negative_items = list(negative) if isinstance(negative, (list, tuple)) else [negative]
        name_items = list(name) if isinstance(name, (list, tuple)) else [name]
        base_name = str(name_items[0] if name_items else "Saved prompt")
        tags_items = list(tags) if isinstance(tags, (list, tuple)) else ([tags] if tags is not None else [])
        saved = _save_prompt_records(base_name, positive_items, negative_items, tags_items)
        positive_out = [str(value or "") for value in positive_items]
        negative_out = [str(value or "") for value in negative_items]
        negative_passthrough = negative_out[0] if negative_out else ""
        return {"ui": {"text": [entry["name"] for entry in saved]},
                "result": (positive_out, negative_passthrough)}


class TextSepSaveImage:
    """Save images with the TextSepPrompt metadata embedded (character, content,
    monetization) in the PNG tEXt chunks, so the metadata travels with the file."""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "images": ("IMAGE",),
                "filename_prefix": ("STRING", {
                    "default": "TextSepPrompt",
                    "tooltip": "Filename prefix. Connect the node's character_name output."
                               " Content class and monetization are appended automatically.",
                }),
            },
            "optional": {
                "character_name": ("STRING", {
                    "default": "",
                    "tooltip": "Character name (from TextSepPrompt).",
                }),
                "content_class": ("STRING", {
                    "default": "",
                    "tooltip": "Content class (Dressed / Lingerie / Edge / Nude / Explicit / Sex).",
                }),
                "monetization": ("STRING", {
                    "default": "",
                    "tooltip": "Monetization (Free / Paid).",
                }),
                "character_value": ("STRING", {
                    "default": "",
                    "tooltip": "Heroine tier (Free / Plus / Star) from TextSepPrompt.character_value.",
                }),
            },
        }

    RETURN_TYPES = ()
    FUNCTION = "save"
    OUTPUT_NODE = True
    CATEGORY = "TextSepPrompt"

    def save(self, images, filename_prefix="TextSepPrompt", character_name="",
             content_class="", monetization="", character_value=""):
        import numpy as np
        from PIL import Image, PngImagePlugin

        out_dir = folder_paths.get_output_directory()
        height = int(images.shape[1]) if len(images.shape) > 1 else 0
        width = int(images.shape[2]) if len(images.shape) > 2 else 0
        full_output_folder, filename, counter, subfolder, _prefix = (
            folder_paths.get_save_image_path(filename_prefix, out_dir, width, height)
        )
        meta = {}
        if character_name:
            meta["character"] = str(character_name)
        if content_class:
            meta["content"] = str(content_class)
        if monetization:
            meta["monetization"] = str(monetization)
        if character_value:
            meta["value"] = str(character_value)
        suffix = ""
        if content_class:
            suffix += "_" + str(content_class)
        if monetization:
            suffix += "_" + str(monetization)
        results = []
        for batch_number in range(images.shape[0]):
            arr = np.clip(images[batch_number].cpu().numpy() * 255.0, 0, 255).astype(np.uint8)
            pil = Image.fromarray(arr)
            pnginfo = PngImagePlugin.PngInfo()
            for key, value in meta.items():
                pnginfo.add_text(key, value)
            base = filename.replace("%batch_num%", str(batch_number))
            file = f"{base}_{counter:05d}{suffix}.png"
            pil.save(os.path.join(full_output_folder, file), pnginfo=pnginfo,
                     compress_level=4)
            results.append({"filename": file, "subfolder": subfolder, "type": "output"})
            counter += 1
        return {"ui": {"images": results}}


NODE_CLASS_MAPPINGS = {"TextSepPrompt": TextSepPrompt,
                       "TextSepSaveImage": TextSepSaveImage,
                       "TextSepSavePrompt": TextSepSavePrompt}
NODE_DISPLAY_NAME_MAPPINGS = {"TextSepPrompt": "Text Sep Prompt (Consistent)",
                              "TextSepSaveImage": "Text Sep Save Image (Meta)",
                              "TextSepSavePrompt": "Save Promt"}


if PromptServer is not None:
    @PromptServer.instance.routes.get("/textsepprompt/library")
    async def get_saved_prompt_library(request):
        records = _load_saved_prompts()
        groups = sorted({_saved_prompt_group(record) for record in records}, key=str.casefold)
        return web.json_response({"groups": groups, "prompts": records})

    @PromptServer.instance.routes.post("/textsepprompt/library/delete")
    async def delete_saved_prompt(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        prompt_id = str(body.get("id", "")).strip()
        if not prompt_id:
            return web.json_response({"error": "prompt id is required"}, status=400)
        if not _delete_saved_prompt(prompt_id):
            return web.json_response({"error": "saved prompt not found"}, status=404)
        return web.json_response({"deleted": prompt_id})

    @PromptServer.instance.routes.get("/textsepprompt/presets")
    async def preset_library(request):
        try:
            library = _load_presets()
            meta, changed = _merged_preset_meta(library)
            if changed:
                _save_preset_meta(meta)
            return web.json_response({
                "fields": library,
                "owners": _load_outfit_owners(),
                "tiers": _load_status_tiers(),
                "meta": meta,
            })
        except (OSError, ValueError, json.JSONDecodeError) as error:
            return web.json_response({"error": str(error)}, status=500)

    @PromptServer.instance.routes.get("/textsepprompt/tags")
    async def get_preset_tags(request):
        return web.json_response({"tags": _load_preset_tags(), "vocab": TAG_VOCAB, "job": _TAG_JOB})

    @PromptServer.instance.routes.post("/textsepprompt/value/set")
    async def set_character_value(request):
        """Change the monetization tier stored on a character preset.

        body: {"name": "<character preset name>", "value": "Free|Plus|Star"}
        """
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        name = str(body.get("name", "")).strip()
        value = str(body.get("value", "")).strip()
        if not name or value not in ("Free", "Plus", "Star"):
            return web.json_response(
                {"error": 'name and value (Free|Plus|Star) are required'}, status=400)
        with _PRESETS_LOCK:
            stores = [(_load_custom_presets(), _save_custom_presets),
                      (_load_base_presets(), _save_base_presets)]
            found = False
            saved = False
            for data, save in stores:
                for entry in data.get("character", []):
                    if entry.get("name") == name:
                        entry["value"] = value
                        found = True
                        break
                if found:
                    try:
                        save(data)
                        saved = True
                    except OSError as error:
                        return web.json_response({"error": str(error)}, status=500)
                    break
            if not found:
                return web.json_response(
                    {"error": f"character preset not found: {name}"}, status=404)
            if not saved:
                return web.json_response({"error": "failed to save value"}, status=500)
        return web.json_response({"name": name, "value": value})

    @PromptServer.instance.routes.post("/textsepprompt/tiers/set")
    async def set_status_tier(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        field = str(body.get("field", "")).strip()
        name = str(body.get("name", "")).strip()
        tier = body.get("tier")
        if field not in STATUS_TIER_FIELDS or not name:
            return web.json_response(
                {"error": "field (character|location|dress) and name are required"}, status=400)
        if tier in (None, "", 0, "0"):
            tier = None
        else:
            try:
                tier = int(tier)
            except (TypeError, ValueError):
                return web.json_response({"error": "tier must be 1, 2, 3 or null"}, status=400)
            if tier not in (1, 2, 3):
                return web.json_response({"error": "tier must be 1, 2, 3 or null"}, status=400)
        with _PRESETS_LOCK:
            data = _load_status_tiers()
            field_tiers = data.setdefault(field, {})
            if tier is None:
                field_tiers.pop(name, None)
            else:
                field_tiers[name] = tier
            if not field_tiers:
                data.pop(field, None)
            try:
                _save_status_tiers(data)
            except OSError as error:
                return web.json_response({"error": str(error)}, status=500)
        return web.json_response({"field": field, "name": name, "tier": tier})

    @PromptServer.instance.routes.post("/textsepprompt/tags/set")
    async def set_preset_tags(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        field = str(body.get("field", "")).strip()
        name = str(body.get("name", "")).strip()
        values = body.get("tags")
        if not field or not name or not isinstance(values, list):
            return web.json_response({"error": "field, name and tags list are required"}, status=400)
        clean = []
        for value in values:
            if not isinstance(value, str):
                continue
            tag = value.strip().lower()[:32]
            if tag and tag not in clean:
                clean.append(tag)
        if len(clean) > 12:
            return web.json_response({"error": "too many tags (max 12)"}, status=400)
        with _PRESET_TAGS_LOCK:
            data = _load_preset_tags()
            field_tags = data.get(field)
            if not isinstance(field_tags, dict):
                field_tags = data[field] = {}
            field_tags[name] = clean
            try:
                _save_preset_tags(data)
            except OSError as error:
                return web.json_response({"error": str(error)}, status=500)
        return web.json_response({"field": field, "name": name, "tags": clean})

    @PromptServer.instance.routes.post("/textsepprompt/meta/set")
    async def set_preset_meta(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        field = str(body.get("field", "")).strip()
        name = str(body.get("name", "")).strip()
        meta = body.get("meta")
        if field not in META_SCHEMA_FIELDS or not name or not isinstance(meta, dict):
            return web.json_response(
                {"error": "field (dress|pose|location|camera|emotion), name and meta are required"},
                status=400)
        library = _load_presets()
        entry = next((item for item in library.get(field, [])
                      if item.get("name") == name), None)
        if entry is None:
            return web.json_response(
                {"error": f"preset not found: {field}/{name}"}, status=404)
        clean = _sanitize_preset_meta(field, meta)
        if field in ("dress", "pose") and "level" not in clean:
            return web.json_response(
                {"error": "level is required for dress/pose metadata"}, status=400)
        with _PRESET_META_LOCK:
            data = _load_preset_meta()
            field_meta = data.get(field)
            if not isinstance(field_meta, dict):
                field_meta = data[field] = {}
            field_meta[name] = clean
            try:
                _save_preset_meta(data)
            except OSError as error:
                return web.json_response({"error": str(error)}, status=500)
        return web.json_response({"field": field, "name": name, "meta": clean})

    @PromptServer.instance.routes.post("/textsepprompt/tags")
    async def evaluate_preset_tags(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        if _TAG_JOB["running"]:
            return web.json_response({"started": True, "job": _TAG_JOB})
        backend = str(body.get("backend", ""))
        model = str(body.get("model", ""))
        mmproj = str(body.get("mmproj", NO_MMPROJ))
        force = bool(body.get("force"))
        if backend != BACKEND_GGUF:
            return web.json_response(
                {"error": f"tagging supports the {BACKEND_GGUF} backend only"}, status=400)
        if not model.strip():
            return web.json_response({"error": "no GGUF model selected"}, status=400)
        _TAG_JOB.update(running=True, done=0, total=0, tagged=0, empty=0,
                        failed=0, error=None, sample="")
        threading.Thread(target=_tag_job_run, args=(backend, model, mmproj, force), daemon=True).start()
        return web.json_response({"started": True, "job": _TAG_JOB})

    @PromptServer.instance.routes.post("/textsepprompt/presets")
    async def add_preset(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        field = str(body.get("field", "")).strip()
        name = str(body.get("name", "")).strip()
        text = str(body.get("text", "")).strip()
        if not name or not text:
            return web.json_response({"error": "name and text are required"}, status=400)
        try:
            base_fields = _load_base_presets()
        except (OSError, ValueError, json.JSONDecodeError) as error:
            return web.json_response({"error": str(error)}, status=500)
        if field not in base_fields:
            return web.json_response({"error": f"unknown field: {field}"}, status=400)
        data = _load_custom_presets()
        entries = data.setdefault(field, [])
        taken = {entry["name"] for entry in base_fields.get(field, [])}
        taken.update(entry["name"] for entry in entries)
        final_name, n = name, 2
        while final_name in taken:
            final_name = f"{name} ({n})"
            n += 1
        entries.append({"name": final_name, "text": text})
        try:
            _save_custom_presets(data)
        except OSError as error:
            return web.json_response({"error": str(error)}, status=500)
        meta_entry = _default_preset_meta(
            field, {"name": final_name, "text": text},
            _load_preset_tags().get(field, {}).get(final_name, []))
        if meta_entry:
            with _PRESET_META_LOCK:
                meta = _load_preset_meta()
                meta.setdefault(field, {})[final_name] = meta_entry
                try:
                    _save_preset_meta(meta)
                except OSError:
                    pass
        return web.json_response({"field": field, "name": final_name, "meta": meta_entry})

    @PromptServer.instance.routes.post("/textsepprompt/presets/update")
    async def update_preset(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        field = str(body.get("field", "")).strip()
        name = str(body.get("name", "")).strip()
        new_name = str(body.get("new_name", name)).strip() or name
        text = str(body.get("text", "")).strip()
        if not field or not name or not text:
            return web.json_response({"error": "field, name and text are required"}, status=400)
        with _PRESETS_LOCK:
            try:
                stores = [
                    (_load_custom_presets(), _save_custom_presets),
                    (_load_base_presets(), _save_base_presets),
                ]
            except (OSError, ValueError, json.JSONDecodeError) as error:
                return web.json_response({"error": str(error)}, status=500)
            target = store = saver = None
            for data, save in stores:
                target = next((entry for entry in data.get(field, [])
                               if entry.get("name") == name), None)
                if target is not None:
                    store, saver = data, save
                    break
            if target is None:
                return web.json_response(
                    {"error": f"preset not found: {field}/{name}"}, status=404)
            taken = {entry.get("name") for data, _ in stores
                     for entry in data.get(field, []) if entry is not target}
            final_name, n = new_name, 2
            while final_name in taken:
                final_name = f"{new_name} ({n})"
                n += 1
            target["name"] = final_name
            target["text"] = text
            try:
                saver(store)
            except OSError as error:
                return web.json_response({"error": str(error)}, status=500)
            if final_name != name:
                _rename_preset_references(field, name, final_name)
            meta_entry = _default_preset_meta(
                field, {"name": final_name, "text": text},
                _load_preset_tags().get(field, {}).get(final_name, []))
            if meta_entry:
                with _PRESET_META_LOCK:
                    meta = _load_preset_meta()
                    meta.setdefault(field, {})[final_name] = meta_entry
                    try:
                        _save_preset_meta(meta)
                    except OSError:
                        pass
        return web.json_response(
            {"field": field, "name": final_name, "text": text, "meta": meta_entry})

    @PromptServer.instance.routes.post("/textsepprompt/presets/delete")
    async def delete_preset(request):
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        field = str(body.get("field", "")).strip()
        name = str(body.get("name", "")).strip()
        if not field or not name:
            return web.json_response({"error": "field and name are required"}, status=400)
        with _PRESETS_LOCK:
            try:
                stores = ((_load_custom_presets(), _save_custom_presets),
                          (_load_base_presets(), _save_base_presets))
            except (OSError, ValueError, json.JSONDecodeError) as error:
                return web.json_response({"error": str(error)}, status=500)
            removed = False
            for data, save in stores:
                entries = data.get(field)
                if not isinstance(entries, list):
                    continue
                kept = [entry for entry in entries if entry.get("name") != name]
                if len(kept) == len(entries):
                    continue
                data[field] = kept
                try:
                    save(data)
                except OSError as error:
                    return web.json_response({"error": str(error)}, status=500)
                removed = True
            if not removed:
                return web.json_response(
                    {"error": f"preset not found: {field}/{name}"}, status=404)
            _remove_preset_references(field, name)
        return web.json_response({"field": field, "name": name, "deleted": True})
