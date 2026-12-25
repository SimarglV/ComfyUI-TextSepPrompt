# TextSepPrompt

A single ComfyUI node that turns the split "TextSepPromt" workflow (Location / Dress /
Pose / Base / LoRA / Style / Negative / Camera / Image reference) into one
consistency-aware prompt composer.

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
   and `structured_prompt` (the instruction sent to the model, for debugging).

## Gated fields

Every field except `base_prompt` is behind a `use_*` toggle. The field is hidden in the UI
until its toggle is enabled, and a disabled field is ignored when composing the prompt:

- `use_location`, `use_lighting`, `use_character`, `use_dress`, `use_pose`, `use_camera`,
  `use_lora`, `use_style`, `use_negative`, `use_system_prompt`.

This is handled by the `web/text_sep_prompt.js` frontend extension. The `clip` input and the
per-field reference images below are optional sockets (they activate by being connected).

### Field roles

| Field | What it describes |
|---|---|
| `location` | the place's geometry/layout |
| `lighting` | light, mood, atmosphere |
| `character` | the person's appearance (face, body, hair) |
| `dress` | clothing and equipment |
| `pose` | pose/action |
| `base_prompt` | extra base prompt (always active) |
| `camera` | camera angle / framing |

### Text vs reference image priority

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
the result in the chosen `STYLE`. So a realistic castle reference + an anime pose reference
+ a 3D character reference still yield a single coherent prompt in the selected style.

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
   text description (orientation, arm/leg direction and bend, sitting/standing) and merges it
   into the pose text, without relying on the VL model's interpretation.

Both work with the `use_pose` toggle.

## Batch poses

Enable `pose_batch` and write one pose per line in the `pose` field. The node emits one
prompt per line (capped by `max_poses`, empty lines skipped), so the downstream graph runs
once per pose — the same as the old `POSE - batch` (`easy promptLine`) node. A list node
such as `easy promptLine` connected to `pose` also batches, exactly as before.

## Backends

- **llama.cpp (GGUF)** — reuses `ComfyUI-LLM-text-processor` (the Qwen path behind
  "Prompt Enhancer — Krea2"). Uses the `model` / `mmproj` combos from `models/LLM`.
- **gemma (ModelLLM)** — reuses `comfy_extras/nodes_textgen.TextGenerateV2` (the generic
  multimodal path, matching the gemma model behind "Promt Gen_gemma4_12b"). Supports
  multiple reference images and a custom `system_prompt`. Requires the `clip` (ModelLLM)
  input to be connected.

`system_prompt` is optional; the consistency rules are always appended to it.

## Install

Copy the `TextSepPrompt` folder into `custom_nodes/`, then restart ComfyUI. The node
appears under **TextSepPrompt → Text Sep Prompt (Consistent)**.
