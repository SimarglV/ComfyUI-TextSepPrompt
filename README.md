# TextSepPrompt

A single ComfyUI node that turns the split "TextSepPromt" workflow (Location / Dress /
Pose / Base / LoRA / Style / Negative / Camera / Image reference) into one
consistency-aware prompt composer. It also ships a saved-prompt library and a
metadata-aware image saver.

## Why

The original workflow concatenated all fields and fed them to an LLM enhancer. A style
word accidentally typed into a non-style field (for example "in gothic style" inside
"Pose/Action") could fight the chosen `Style preset` and produce a wrong image.

This node labels every field with its role and injects a consistency contract into the
system prompt: `STYLE` is the single authoritative source for visual style; style or
medium words found inside the other fields are treated as content hints and re-expressed
in the chosen style, never as a style override.

## What it does

1. Reads styles from `styles.csv` (same format as `Load Styles CSV`), shows a `style_preset`
   combo, and supports a manual `style_override`.
2. Assembles a role-tagged instruction and runs the selected backend.
3. Prepends `lora_triggers` verbatim to the result (they are never rewritten).
4. Outputs `positive`, `negative` (style negative + user negative, gated by `use_negative`),
   `structured_prompt` (the instruction sent to the model), character/content/monetization
   metadata and `used_preset_tags`.

## Gated fields

Every content field is behind a `use_*` toggle. The field is hidden in the UI until its
toggle is enabled, and a disabled field is ignored when composing the prompt:

- `use_location`, `use_lighting`, `use_character`, `use_dress`, `use_pose`, `use_emotion`,
  `use_camera`, `use_lora`, `use_style`, `use_negative`, `use_system_prompt`.

This is handled by `web/text_sep_prompt.js`. The `clip` input and per-field reference
image sockets are optional and activate by being connected.

### Field roles

| Field | What it describes |
|---|---|
| `location` | the place's geometry/layout |
| `lighting` | light, mood, atmosphere |
| `character` | the person's appearance (face, body, hair) |
| `dress` | clothing and equipment |
| `pose` | pose/action |
| `base_prompt` | extra base prompt (always active) |
| `emotion` | facial expression and mood |
| `camera` | camera angle / framing |

## Preset picker

The custom widget manages preset libraries per field (`presets.json` + user presets in
`custom_presets.json`). It supports:

- enable/disable presets per field (`preset_state`);
- add/edit/delete presets;
- tag filters and manual tag editing (`preset_tags.json`);
- status tiers `T1`/`T2`/`T3` for `character`, `location`, `dress` (`status_tiers.json`);
- character monetization tier `Free`/`Plus`/`Star` stored on the character preset;
- `Randomize` with per-batch content levels (`random_content_mix`), optional
  `partner_scene`, and tag-aware compatibility.

Tags are given by the LLM only for content fields. `style` and `negative` are
intentionally excluded from auto-tagging.

## Preset metadata

Semantic preset data is stored in `data/preset_meta.json` and edited per preset with the
**⚙** button in the preset picker. The backend validates and sanitizes metadata on save.

- **dress**: `level` (`dressed/lingerie/edge/nude/explicit/sex`), `undressed`
- **pose**: `level`, `partner`, `solo`, `pov`, `explicit_act`, `hands_occupied`, `needs_full_body`, `needs` (`bed/bath/seat/table/window/wall/mirror/floor`)
- **location**: `crowd`, `provides` (same surface values)
- **camera**: `pov`, `framing` (`closeup/medium/full-body`), `selfie`, `over_shoulder`
- **emotion**: `negative`, `passionate`, `morphing`

`Randomize` uses only this metadata plus tags — no text regexes. Single-scene composition
also prefers metadata when dress/pose come from selected presets; the text classifier
remains only as a fallback for free-form text and unplanned batch input.

Before generation, camera/pose metadata is validated: POV camera/pose mismatches, selfie
cameras with a both-hands-occupied pose, and partner poses with `partner_scene` off raise
a clear error; solo over-the-shoulder cameras are clarified with an explicit "her own
shoulder only, no other person" clause. A `close-up` camera is widened to a full-body
shot when the content is Explicit/Sex or the pose needs a full-body view. Selected
negative presets are sent to the LLM negative generator and appended deterministically to
each row's negative prompt. In the non-LLM negative mode, `anime, cartoon, cel shading,
flat illustration` is always added unless the chosen style is illustrative (anime, comic,
painting, watercolor, 3D render, etc.).

### Randomize
`Randomize` builds a coherent scene from preset tags and hard semantic constraints, then samples among the best-weighted valid candidates:

- target content level comes from `random_content_mix` in batch mode or a weighted random level in single mode;
- content-level compatibility is enforced between dress and pose; `sex` requires an undressed dress and a partner pose, `explicit` is solo, lower levels keep partner poses out unless `partner_scene` is enabled;
- `Explicit`/`Sex` scenes exclude crowded locations;
- pose surface needs (`bed`, `floor`, `wall`, `mirror`, `shower`, `seat`, `table`...) are matched against the selected location's provided surfaces;
- POV poses pair with POV cameras, POV/non-POV mismatches are avoided;
- emotions respect the scene context: morphing/sad/cartoon expressions are excluded from neutral scenes, negative expressions are excluded from sexual scenes, passionate expressions are kept for erotic scenes;
- tags are used for soft scoring (`overlap - 3 * conflict - tier penalty`) and conflicting presets are pushed out of the choice pool;
- character-owned presets and status tiers are preferred, with controlled fallback to the full tagged library when a narrow pool has no valid scene.

In batch mode each press fills `max_batches` lines according to `random_content_mix` and stores the internal plan in `random_content_levels`. The plan is cleared when batch fields or batch settings are edited manually.

## Batch mode

Enable `batch_mode` and write one value per line in each enabled field. The node emits one
prompt per line; fields with fewer lines cycle back to their first lines. `max_batches`
caps the number of output rows. Widget lines are numbered automatically in batch mode.

## Library Mode

Turn on `Library Mode` in the picker to reuse a saved Positive/Negative prompt instead of
composing through the LLM. Saved prompts are written by the `Save Promt` node
(`TextSepSavePrompt`) into `data/saved_prompts.json`, grouped by name, and can be filtered
by source tags and deleted from the library UI.

## Save Image (Meta)

`Text Sep Save Image (Meta)` (`TextSepSaveImage`) saves incoming images to the output
folder with the standard `filename_prefix` behaviour, appends
`_<ContentClass>_<Monetization>` to the filename, and embeds metadata (`character`,
`content`, `monetization`, `value`) into the PNG text chunks. Non-Latin-1 values are
written as `iTXt` by Pillow.

## Text vs reference image priority

`reference_priority` selects who wins when a text field and its reference image disagree on
the same role:

- **text wins** (default) — the text is authoritative; the image only fills gaps.
- **image wins** — the image is authoritative; the text only adds what the image doesn't show.

## Per-field reference images

Each content field has its own optional reference image socket:

- `location_image` — only the geometry/layout is taken; lighting, style and people are ignored.
- `lighting_image` — only the light/mood/atmosphere is taken; geometry and style are ignored.
- `character_image` — only the character's appearance (face/body/hair) is taken; clothing, pose
  and style are ignored.
- `dress_image` — only the clothing/equipment is taken; appearance and style are ignored.
- `pose_image` — only the pose/action is taken; style is ignored.
- `base_image` — reference for the base prompt.

A reference image is used only while its field is enabled. The images are passed to the
model in order with a role label ("Image 1 = LOCATION reference", ...), and the consistency
contract tells the model to read each image strictly for its own role, always re-expressing
the result in the chosen `STYLE`.

Reference images are downscaled to 1024 on the longer edge before being sent to the model
(the same as the `ResizeImagesByLongerEdge` step in the original "Prompt Enhancer" subgraph),
which keeps llama.cpp's multimodal (mmproj) path within its working input size.

## Pose extraction (DWPose)

For precise pose transfer there are two options, both fed into the `pose` role:

1. **Skeleton image** — connect the `IMAGE` output of the `DWPose Estimator`
   (`comfyui_controlnet_aux`) to `pose_image`. The VL model reads a clean stick figure
   instead of the raw photo (no style/clothing/background noise).
2. **Keypoints (deterministic)** — connect the `POSE_KEYPOINT` output of `DWPose Estimator`
   to `pose_keypoints`. The node converts the 18 body + face + hand keypoints into a precise
   text description and merges it into the pose text.

Both work with the `use_pose` toggle.

## Backends

- **llama.cpp (GGUF)** — reuses `ComfyUI-LLM-text-processor` (the Qwen path behind
  "Prompt Enhancer — Krea2"). Uses the `model` / `mmproj` combos from `models/LLM`.
  Required for auto-tagging via **Evaluate tags**.
- **gemma (ModelLLM)** — reuses `comfy_extras/nodes_textgen.TextGenerateV2` (the generic
  multimodal path, matching the gemma model behind "Promt Gen_gemma4_12b"). Supports
  multiple reference images and a custom `system_prompt`. Requires the `clip` (ModelLLM)
  input to be connected.

`system_prompt` is optional; the consistency rules are always appended to it.

## Outputs

| Output | Description |
|---|---|
| `positive` | final consistent positive prompt (LoRA triggers + reconciled prompt), per batch |
| `negative` | combined negative prompt per batch row (style negative + user negative + per-row frame rules), or empty |
| `structured_prompt` | role-tagged instruction sent to the model, for debugging |
| `character_name` | selected character preset name |
| `content_class` | `Dressed` / `Lingerie` / `Edge` / `Nude` / `Explicit` / `Sex` per batch |
| `monetization` | `Free` / `Paid` per batch |
| `character_value` | heroine tier: `Free` / `Plus` / `Star` |
| `used_preset_tags` | JSON list of preset tags used per batch positive |

## Install

Copy the `TextSepPrompt` folder into `custom_nodes/`, then restart ComfyUI. The nodes
appear under **TextSepPrompt**:

- `Text Sep Prompt (Consistent)`
- `Text Sep Save Image (Meta)`
- `Save Promt`

The `data/` folder must contain `presets.json`, `custom_presets.json`,
`preset_tags.json`, `preset_meta.json`, `character_bios.json`, `outfit_owners.json` and
`status_tiers.json`. `data/saved_prompts.json` is created automatically on first save;
`data/refs/` is an optional legacy asset folder not referenced by the current code.
