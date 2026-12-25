import { app } from "../../scripts/app.js";

const NODE = "TextSepPrompt";
const PRESET_LIBRARY_URL = "/textsepprompt/presets";
const SAVED_PROMPTS_URL = "/textsepprompt/library";
const PICKER_HEIGHT = 430;
const CONTENT_MIX = [
  ["dressed", "Одетая"],
  ["lingerie", "Бельё"],
  ["nude", "Нюд"],
  ["explicit", "Откровенно"],
  ["sex", "Секс"],
];
const DEFAULT_CONTENT_MIX = { dressed: 20, lingerie: 20, nude: 20, explicit: 20, sex: 20 };
const CONTENT_LEVEL = { dressed: 0, lingerie: 1, edge: 1.5, nude: 2, explicit: 3, sex: 4 };
const META_LEVELS = ["dressed", "lingerie", "edge", "nude", "explicit", "sex"];
const META_SURFACES = ["bed", "bath", "seat", "table", "window", "wall", "mirror", "floor"];
const META_FRAMINGS = ["closeup", "medium", "full-body"];
const META_SCHEMA = {
  dress: {
    levels: true,
    bools: [["undressed", "Undressed / fully nude"]],
    lists: [],
  },
  pose: {
    levels: true,
    bools: [
      ["partner", "Partner pose"],
      ["solo", "Solo only"],
      ["pov", "POV pose"],
      ["explicit_act", "Explicit act"],
      ["hands_occupied", "Both hands occupied"],
      ["needs_full_body", "Needs full-body framing"],
    ],
    lists: [["needs", "Required surfaces", META_SURFACES]],
  },
  location: {
    levels: false,
    bools: [["crowd", "Crowd / people present"]],
    lists: [["provides", "Provided surfaces", META_SURFACES]],
  },
  camera: {
    levels: false,
    bools: [
      ["pov", "POV camera"],
      ["selfie", "Selfie / phone camera"],
      ["over_shoulder", "Over-the-shoulder framing"],
    ],
    lists: [],
    framing: true,
  },
  emotion: {
    levels: false,
    bools: [
      ["negative", "Negative emotion"],
      ["passionate", "Passionate / erotic"],
      ["morphing", "Face-morphing expression"],
    ],
    lists: [],
  },
};

let presetLibrary = null;
let presetLibraryPromise = null;
let outfitOwners = {};
let statusTiers = {};
let presetMeta = {};
const TIER_FIELDS = new Set(["character", "location", "dress"]);
const TAG_SKIP_FIELDS = new Set(["style", "negative"]);
function tierOf(field, name) {
  const value = Number(statusTiers?.[field]?.[name]);
  return value === 1 || value === 2 || value === 3 ? value : 0;
}
function savedPromptGroup(entry) {
  const explicit = String(entry?.group || "").trim();
  if (explicit) return explicit;
  return String(entry?.name || "Saved prompt").trim().replace(/\s+\d{2}$/, "") || "Saved prompt";
}

function loadSavedPromptLibrary() {
  return fetch(SAVED_PROMPTS_URL, { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`saved prompt library request failed (${response.status})`);
      return response.json();
    })
    .then((payload) => Array.isArray(payload.prompts) ? payload.prompts : [])
    .catch((error) => {
      console.error("[TextSepPrompt] saved prompt library", error);
      return [];
    });
}

function loadPresetLibrary() {
  if (!presetLibraryPromise) {
    presetLibraryPromise = fetch(PRESET_LIBRARY_URL, { cache: "no-store" })
      .then((response) => {
        if (!response.ok) throw new Error(`presets request failed (${response.status})`);
        return response.json();
      })
      .then((payload) => {
        if (!payload.fields) throw new Error(payload.error || "invalid presets response");
        presetLibrary = payload.fields;
        outfitOwners = payload.owners || {};
        statusTiers = payload.tiers || {};
        presetMeta = payload.meta || {};
        return presetLibrary;
      })
      .catch((error) => {
        presetLibraryPromise = null;
        console.error("[TextSepPrompt]", error);
        return {};
      });
  }
  return presetLibraryPromise;
}

const FIELD_LABELS = {
  location: "Location",
  lighting: "Lighting",
  character: "Character",
  dress: "Dress",
  pose: "Pose / Action",
  emotion: "Emotion",
  camera: "Camera / Framing",
  style: "Style",
  negative: "Negative",
};

// Toggle widget -> field widgets that should be shown only when the toggle is on.
const LIBRARY_MANAGED_WIDGETS = [
  "backend", "model", "mmproj", "base_prompt", "reference_priority",
  "use_location", "location", "use_lighting", "lighting", "use_character", "character",
  "use_dress", "dress", "use_pose", "pose", "batch_mode", "partner_scene", "max_batches",
  "use_camera", "camera", "camera_weight", "use_emotion", "emotion", "use_lora", "lora_triggers",
  "use_style", "style_preset", "style_override", "use_negative", "negative_prompt", "llm_negative",
  "use_system_prompt", "system_prompt", "seed", "max_length", "temperature", "top_p", "top_k",
  "thinking", "repeat_penalty", "ctx_size", "timeout_seconds", "character_value",
  "location_image", "lighting_image", "character_image", "dress_image", "pose_image",
  "pose_keypoints", "base_image",
];

const VISIBILITY = {
  use_location: ["location"],
  use_lighting: ["lighting"],
  use_character: ["character"],
  use_dress: ["dress"],
  use_pose: ["pose"],
  use_emotion: ["emotion"],
  batch_mode: ["max_batches"],
  use_camera: ["camera"],
  use_lora: ["lora_triggers"],
  use_style: ["style_preset", "style_override"],
  use_negative: ["negative_prompt", "llm_negative"],
  use_system_prompt: ["system_prompt"],
};

function isVueNodesMode() {
  return Boolean(globalThis.LiteGraph?.vueNodesMode);
}

function setOption(widget, key, value) {
  widget.options ||= {};
  if (value === undefined) delete widget.options[key];
  else widget.options[key] = value;
  if (widget._state?.options) {
    if (value === undefined) delete widget._state.options[key];
    else widget._state.options[key] = value;
  }
}

function hideWidget(widget) {
  if (!widget || widget.__tspHidden) return;
  widget.__tspHidden = true;
  widget.__tspOrigComputeSize = widget.computeSize;
  widget.__tspOrigType = widget.type;
  widget.__tspOrigHidden = widget.hidden;
  widget.__tspOrigComputedHeight = widget.computedHeight;

  widget.hidden = true;
  widget.type = "hidden";
  widget.computeSize = () => [0, -4];
  widget.computedHeight = 0;
  if (widget.inputEl) widget.inputEl.style.display = "none";
  if (widget.element) widget.element.style.display = "none";
  setOption(widget, "hidden", true);
  if (widget._state) {
    widget._state.hidden = true;
    widget._state.type = "hidden";
    widget._state.computedHeight = 0;
  }
}

function showWidget(widget) {
  if (!widget || !widget.__tspHidden) return;
  widget.__tspHidden = false;
  widget.hidden = widget.__tspOrigHidden ?? false;
  widget.type = widget.__tspOrigType || "combo";
  widget.computeSize = widget.__tspOrigComputeSize;
  widget.computedHeight = widget.__tspOrigComputedHeight;
  if (widget.inputEl) widget.inputEl.style.display = "";
  if (widget.element) widget.element.style.display = "";
  setOption(widget, "hidden", undefined);
  if (widget._state) {
    widget._state.hidden = widget.hidden;
    widget._state.type = widget.type;
    widget._state.computedHeight = widget.computedHeight;
  }
}

function refreshWidgets(node) {
  if (!Array.isArray(node?.widgets)) return;
  const widgets = [...node.widgets];
  try {
    if (isVueNodesMode()) node.widgets = [];
    node.widgets = widgets;
  } catch {
    /* widgets may be read-only in some frontends */
  }
}

function syncWidgetVisibility(node) {
  if (!node?.widgets) return;
  const libraryMode = !!widgetByName(node, "library_mode")?.value;
  for (const name of LIBRARY_MANAGED_WIDGETS) {
    const widget = widgetByName(node, name);
    if (!widget) continue;
    if (libraryMode) hideWidget(widget);
    else showWidget(widget);
  }
  const libraryModeWidget = widgetByName(node, "library_mode");
  if (libraryModeWidget) hideWidget(libraryModeWidget);
  const libraryIdWidget = widgetByName(node, "library_prompt_id");
  if (libraryIdWidget) hideWidget(libraryIdWidget);
  if (!libraryMode) for (const [toggleName, fieldNames] of Object.entries(VISIBILITY)) {
    const toggle = node.widgets.find((w) => w.name === toggleName);
    const on = !!toggle?.value;
    for (const fieldName of fieldNames) {
      const field = node.widgets.find((w) => w.name === fieldName);
      if (!field) continue;
      if (on) showWidget(field);
      else hideWidget(field);
    }
  }
  refreshWidgets(node);
  node._widgetSlotsDirty = true;
  node.setDirtyCanvas?.(true, true);
  try {
    const size = node.computeSize?.();
    if (Array.isArray(size) && size.length >= 2 && Number.isFinite(size[1])) {
      node.setSize?.([node.size?.[0] ?? size[0], size[1]]);
    }
  } catch {
    /* size recompute is best-effort */
  }
}

function widgetByName(node, name) {
  return node?.widgets?.find((w) => w.name === name);
}

function contentMixPlan(count, mix) {
  const entries = CONTENT_MIX.map(([key]) => [key, Number(mix[key]) || 0]);
  const total = entries.reduce((sum, [, value]) => sum + value, 0);
  if (total !== 100) return null;
  const rows = entries.map(([key, value]) => {
    const exact = count * value / 100;
    return { key, count: Math.floor(exact), remainder: exact - Math.floor(exact) };
  });
  let left = count - rows.reduce((sum, row) => sum + row.count, 0);
  rows.sort((a, b) => b.remainder - a.remainder);
  for (let i = 0; i < left; i++) rows[i % rows.length].count += 1;
  const plan = [];
  for (const row of rows) for (let i = 0; i < row.count; i++) plan.push(row.key);
  for (let i = plan.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [plan[i], plan[j]] = [plan[j], plan[i]];
  }
  return plan;
}

function parsePresetState(value) {
  try {
    const parsed = typeof value === "string" ? JSON.parse(value || "{}") : value;
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function isPresetStateValue(value) {
  const parsed = parsePresetState(value);
  return Object.values(parsed).every((field) => field && typeof field === "object" && !Array.isArray(field));
}

function injectPresetStyles() {
  if (document.getElementById("textsepprompt-preset-style")) return;
  const style = document.createElement("style");
  style.id = "textsepprompt-preset-style";
  style.textContent = `
.tsp-presets { box-sizing:border-box; display:flex; flex-direction:column; width:100%; min-width:0; height:100%; overflow:hidden; color:var(--input-text,#ddd); font:12px sans-serif; }
.tsp-preset-toolbar { flex:none; display:flex; align-items:center; flex-wrap:wrap; gap:7px; padding-bottom:5px; }
.tsp-mode-switch { flex:none; display:flex; gap:5px; padding-bottom:5px; }
.tsp-mode-switch button { border:1px solid #626d76; border-radius:4px; background:#242b30; color:#d9e1e7; padding:4px 10px; cursor:pointer; }
.tsp-mode-switch button.active { border-color:#4d9d6b; background:#173322; color:#a9efbd; }
.tsp-library-scroll { flex:1 1 auto; min-height:0; overflow:auto; padding-right:3px; }
.tsp-library-row { display:flex; align-items:flex-start; gap:7px; padding:6px; border:1px solid #344553; border-radius:4px; margin:3px 0; background:#171d22; cursor:pointer; }
.tsp-library-row.selected { border-color:#4d9d6b; background:#173322; }
.tsp-library-row input { flex:none; margin-top:2px; }
.tsp-library-copy { min-width:0; display:flex; flex-direction:column; gap:4px; }
.tsp-library-name { color:#d6e7f5; font-weight:700; }
.tsp-library-text { color:#9cbed4; overflow-wrap:anywhere; white-space:pre-wrap; }
.tsp-library-empty { color:#8998a5; padding:8px; }
.tsp-library-folder { display:flex; align-items:center; gap:9px; width:100%; box-sizing:border-box; border:1px solid #344553; border-radius:5px; background:#171d22; color:#d6e7f5; padding:10px; margin:4px 0; cursor:pointer; text-align:left; }
.tsp-library-folder:hover { border-color:#4d9d6b; background:#1b2921; }
.tsp-library-folder-icon { font-size:20px; }
.tsp-library-folder-name { font-weight:700; }
.tsp-library-folder-count { margin-left:auto; color:#9aa7b1; }
.tsp-library-back { margin-right:auto; }
.tsp-library-delete { flex:none; border:1px solid #8e4d4d; border-radius:4px; background:#382323; color:#ffc0c0; padding:3px 8px; cursor:pointer; }
.tsp-library-tag-filter { display:flex; align-items:center; flex-wrap:wrap; gap:4px; padding:5px 6px; border-bottom:1px solid #29343d; }
.tsp-library-filter-label { color:#9aa7b1; margin-right:3px; }
.tsp-library-tags { display:flex; flex-wrap:wrap; gap:4px; color:#9aa7b1; font-size:10px; }
.tsp-library-tag { border:1px solid #465766; border-radius:10px; background:#202a31; color:#b8d2e3; padding:1px 6px; font-size:10px; cursor:pointer; }
.tsp-library-tag.on { border-color:#4d9d6b; background:#173322; color:#a9efbd; }
.tsp-content-mix { flex:none; display:none; flex-wrap:wrap; align-items:center; gap:5px; padding:5px 6px; margin-bottom:5px; border:1px solid #344553; border-radius:4px; background:#171d22; }
.tsp-content-mix.visible { display:flex; }
.tsp-content-mix-title { width:100%; color:#d6e7f5; font-weight:700; }
.tsp-content-mix-partner { width:100%; display:flex; align-items:flex-start; gap:5px; color:#d9e1e7; font-size:10px; }
.tsp-content-mix-partner input { flex:none; margin:1px 0 0; }
.tsp-content-mix-item { display:flex; align-items:center; gap:3px; color:#b9d4e8; font-size:10px; }
.tsp-content-mix-item input { width:42px; box-sizing:border-box; background:#101519; border:1px solid #4a5d6c; border-radius:3px; color:#e4edf4; padding:2px 3px; }
.tsp-content-mix-total { color:#a9efbd; font-weight:700; }
.tsp-content-mix-total.invalid { color:#ff9c9c; }
.tsp-content-mix-note { width:100%; color:#8998a5; font-size:10px; }
.tsp-preset-clear { border:1px solid #626d76; border-radius:4px; background:#242b30; color:#d9e1e7; padding:3px 8px; cursor:pointer; }
.tsp-preset-badge { margin-left:auto; border-radius:10px; background:#2b3946; padding:3px 8px; font-size:11px; white-space:nowrap; }
.tsp-preset-scroll { flex:1 1 auto; min-height:0; overflow:auto; padding-right:3px; }
.tsp-preset-field { border:1px solid #344553; border-radius:4px; margin:3px 0; background:#171d22; }
.tsp-preset-field > summary { display:flex; align-items:center; gap:7px; cursor:pointer; padding:4px 7px; font-weight:600; color:#d6e7f5; text-transform:uppercase; letter-spacing:.04em; }
.tsp-preset-field[data-has-selection="true"] { border-color:#4d9d6b; }
.tsp-preset-field[data-has-selection="true"] > summary { color:#a9efbd; }
.tsp-preset-count { margin-left:auto; border:1px solid #4d9d6b; border-radius:9px; background:#173322; color:#a9efbd; padding:1px 6px; font-size:10px; font-weight:700; }
.tsp-preset-row { display:flex; align-items:center; gap:7px; padding:3px 7px 3px 9px; border-top:1px solid #29343d; min-width:0; }
.tsp-preset-row label { flex:none; min-width:150px; max-width:170px; overflow-wrap:anywhere; cursor:pointer; }
.tsp-preset-value { flex:none; border-radius:8px; padding:1px 6px; font-size:10px; font-weight:700; letter-spacing:.04em; text-transform:uppercase; }
.tsp-preset-value[data-value="Star"] { background:#3a2b12; border:1px solid #d9a520; color:#ffd97a; }
.tsp-preset-value[data-value="Plus"] { background:#173322; border:1px solid #4d9d6b; color:#a9efbd; }
.tsp-preset-value[data-value="Free"] { background:#242b30; border:1px solid #626d76; color:#9aa7b1; }
.tsp-preset-tier { flex:none; border-radius:8px; padding:1px 6px; font-size:10px; font-weight:700; letter-spacing:.04em; border:1px solid #626d76; background:#242b30; color:#9aa7b1; cursor:pointer; }
.tsp-preset-tier[data-tier="1"] { border-color:#8b6f47; background:#2e2619; color:#e8c690; }
.tsp-preset-tier[data-tier="2"] { border-color:#4d7d9d; background:#172b38; color:#a9d6ef; }
.tsp-preset-tier[data-tier="3"] { border-color:#d9a520; background:#3a2b12; color:#ffd97a; }
.tsp-preset-tier-label { color:#9aa7b1; font-size:10px; }
.tsp-preset-text { min-width:0; color:#9cbed4; line-height:16px; overflow-wrap:anywhere; white-space:normal; }
.tsp-preset-row:not(.enabled) .tsp-preset-text { color:#62717c; }
.tsp-preset-actions { flex:none; display:flex; gap:4px; margin-left:auto; }
.tsp-preset-action { border:1px solid #4a5d6c; background:#242b30; color:#9cbed4; border-radius:3px; padding:1px 6px; cursor:pointer; font:11px sans-serif; }
.tsp-preset-action:hover { border-color:#4d9d6b; color:#a9efbd; }
.tsp-preset-action.danger:hover { border-color:#8e4d4d; color:#ffc0c0; }
.tsp-preset-edit { display:flex; flex-direction:column; gap:6px; }
.tsp-preset-edit label { color:#9aa7b1; font-size:11px; }
.tsp-preset-edit input, .tsp-preset-edit textarea { width:100%; box-sizing:border-box; background:#101519; border:1px solid #4a5d6c; color:inherit; border-radius:3px; padding:4px 5px; font:12px sans-serif; }
.tsp-preset-edit select { width:100%; box-sizing:border-box; background:#101519; border:1px solid #4a5d6c; color:inherit; border-radius:3px; padding:4px 5px; font:12px sans-serif; }
.tsp-preset-edit label input[type="checkbox"] { width:auto; margin-right:4px; }
.tsp-preset-edit .tsp-tag-chips label { display:inline-flex; align-items:center; gap:3px; color:#9cbed4; font-size:11px; cursor:pointer; }
.tsp-preset-edit textarea { min-height:90px; resize:vertical; }
.tsp-preset-row.tsp-tag-match { background:#12301e; box-shadow:inset 2px 0 0 #4d9d6b; }
.tsp-preset-row.tsp-tag-miss { opacity:.5; }
.tsp-preset-row.tsp-tag-none { opacity:.75; }
.tsp-tag-editor { position:fixed; inset:0; background:rgba(0,0,0,.55); z-index:10000; display:flex; align-items:center; justify-content:center; }
.tsp-tag-box { background:#1b232a; border:1px solid #4a5d6c; border-radius:6px; padding:10px; width:420px; max-width:92vw; max-height:70vh; overflow:auto; font:12px sans-serif; color:#d9e1e7; }
.tsp-tag-box h4 { margin:0 0 6px; font-size:12px; color:#d6e7f5; }
.tsp-tag-chips { display:flex; flex-wrap:wrap; gap:4px; margin:8px 0; }
.tsp-tag-chip { border:1px solid #4a5d6c; background:#242b30; color:#9cbed4; border-radius:10px; padding:2px 8px; cursor:pointer; font:11px sans-serif; }
.tsp-tag-chip.on { background:#173322; border-color:#4d9d6b; color:#a9efbd; }
.tsp-tag-free { width:100%; box-sizing:border-box; background:#101519; border:1px solid #4a5d6c; color:inherit; border-radius:3px; padding:3px 5px; margin-bottom:8px; }
.tsp-tag-actions { display:flex; gap:6px; justify-content:flex-end; }
.tsp-tag-actions button { border:1px solid #4d9d6b; border-radius:3px; background:#173322; color:#a9efbd; padding:3px 10px; cursor:pointer; }
.tsp-tag-actions button.cancel { border-color:#626d76; background:#242b30; color:#d9e1e7; }
.tsp-preset-add { display:flex; gap:5px; padding:4px 7px; border-top:1px solid #29343d; }
.tsp-preset-add input { flex:1 1 0; min-width:0; box-sizing:border-box; background:#101519; border:1px solid #4a5d6c; color:inherit; border-radius:3px; padding:2px 4px; }
.tsp-preset-add button { flex:none; border:1px solid #4d9d6b; border-radius:3px; background:#173322; color:#a9efbd; padding:2px 8px; cursor:pointer; }
.tsp-preset-add button:disabled { opacity:.5; cursor:default; }
.tsp-preset-filter { display:flex; flex-wrap:wrap; gap:4px; padding:4px 7px; border-top:1px solid #29343d; }
.tsp-preset-filter .tsp-tag-chip.on { background:#173322; border-color:#4d9d6b; color:#a9efbd; }
.tsp-preset-filter .tsp-tag-clear { border:1px solid #626d76; background:#242b30; color:#d9e1e7; border-radius:8px; padding:1px 7px; font-size:10px; cursor:pointer; }
.tsp-batchmap { box-sizing:border-box; display:flex; flex-direction:column; width:100%; min-width:0; height:100%; overflow:hidden; color:var(--input-text,#ddd); font:12px sans-serif; }
.tsp-batchmap-head { flex:none; padding:0 4px 4px; color:#8897a4; font-size:10px; text-transform:uppercase; letter-spacing:.05em; }
.tsp-batchmap-scroll { flex:1 1 auto; min-height:0; overflow:auto; padding-right:3px; }
.tsp-batchmap-row { display:flex; align-items:flex-start; gap:7px; padding:3px 4px; border-top:1px solid #29343d; min-width:0; }
.tsp-batchmap-row:first-child { border-top:0; }
.tsp-batchmap-badge { flex:none; border:1px solid #5794c7; border-radius:4px; background:#18334c; color:#d9efff; padding:1px 6px; font-size:10px; font-weight:700; white-space:nowrap; }
.tsp-batchmap-items { min-width:0; line-height:16px; overflow-wrap:anywhere; white-space:normal; color:#b9d4e8; }
.tsp-batchmap-field { color:#d6e7f5; font-weight:600; }
`;
  document.head.appendChild(style);
}

const BATCH_FIELDS = [
  ["location", "Location"],
  ["lighting", "Lighting"],
  ["dress", "Dress"],
  ["pose", "Pose / Action"],
  ["emotion", "Emotion"],
  ["camera", "Camera / Framing"],
];

function splitLines(text) {
  return String(text || "").split("\n").map((s) => s.trim()).filter(Boolean);
}

const BATCH_PREFIX_RE = /^\s*\d+\)\s*/;
const MAP_HEIGHT = 150;

// Number the field lines as "N) text" so each line visibly maps to a batch.
// Empty lines stay empty; numbering counts only non-empty lines.
function renumberBatchField(widget, on) {
  const value = String(widget.value ?? "");
  let index = 0;
  const next = value.split("\n").map((raw) => {
    const bare = raw.replace(BATCH_PREFIX_RE, "");
    if (!bare.trim()) return "";
    index += 1;
    return on ? `${index}) ${bare.trim()}` : bare;
  }).join("\n");
  if (next === value) return;
  const el = widget.inputEl || widget.element?.querySelector?.("textarea");
  const caret = el?.selectionStart;
  widget.value = next;
  widget.callback?.(next);
  if (el && Number.isFinite(caret)) {
    const shift = next.length - value.length;
    const pos = Math.max(0, caret + (next.length > value.length ? shift : 0));
    el.selectionStart = el.selectionEnd = Math.min(pos, next.length);
  }
}

function renumberBatchFields(node, on) {
  for (const [name] of BATCH_FIELDS) {
    const w = widgetByName(node, name);
    if (w) renumberBatchField(w, on);
  }
}

function installBatchMap() {
  if (this.tspBatchMapInstalled) return;
  this.tspBatchMapInstalled = true;
  const container = document.createElement("div");
  container.className = "tsp-batchmap";
  const head = document.createElement("div");
  head.className = "tsp-batchmap-head";
  head.textContent = "Batch map";
  const scroll = document.createElement("div");
  scroll.className = "tsp-batchmap-scroll";
  container.append(head, scroll);
  this.addDOMWidget("batch_map", "custom", container, {
    serialize: false,
    hideOnZoom: false,
    getHeight: () => this._tspBatchMapHeight ?? 0,
  });

  const update = () => {
    const modeOn = !!widgetByName(this, "batch_mode")?.value;
    if (!modeOn) {
      container.style.display = "none";
      this._tspBatchMapHeight = 0;
      this.setDirtyCanvas?.(true, true);
      return;
    }
    container.style.display = "";
    const presetState = parsePresetState(widgetByName(this, "preset_state")?.value);
    const enabled = BATCH_FIELDS
      .filter(([name]) => !!widgetByName(this, `use_${name}`)?.value)
      .map(([name, label]) => {
        const chosen = presetState[name] && typeof presetState[name] === "object" ? presetState[name] : {};
        const presetLines = (presetLibrary?.[name] || [])
          .filter((entry) => chosen[entry.name])
          .map((entry) => `★ ${entry.text}`);
        return { label, lines: [...splitLines(widgetByName(this, name)?.value), ...presetLines] };
      });
    const cap = Math.max(1, Number(widgetByName(this, "max_batches")?.value) || 1);
    const count = Math.min(Math.max(...enabled.map((f) => f.lines.length), 1), cap);
    const rows = [];
    for (let i = 0; i < count; i++) {
      const row = document.createElement("div");
      row.className = "tsp-batchmap-row";
      const badge = document.createElement("span");
      badge.className = "tsp-batchmap-badge";
      badge.textContent = `Batch ${i + 1}`;
      const items = document.createElement("span");
      items.className = "tsp-batchmap-items";
      const parts = enabled.map(({ label, lines }) => {
        const line = lines[i % Math.max(lines.length, 1)] || "(empty)";
        return `<span class="tsp-batchmap-field">${label}</span>: ${escapeHtml(line.replace(BATCH_PREFIX_RE, ""))}`;
      });
      items.innerHTML = parts.join(" &middot; ") || "<i>no batch fields enabled</i>";
      row.append(badge, items);
      rows.push(row);
    }
    scroll.replaceChildren(...rows);
    this._tspBatchMapHeight = MAP_HEIGHT;
    this.setDirtyCanvas?.(true, true);
  };

  this._tspUpdateBatchMap = update;

  for (const [name] of BATCH_FIELDS) {
    const w = widgetByName(this, name);
    if (!w || w.__tspMapHooked) continue;
    w.__tspMapHooked = true;
    const callback = w.callback;
    let timer = 0;
    w.callback = (...args) => {
      const result = callback?.apply(w, args);
      this._tspClearContentLevels?.();
      this._tspUpdateBatchMap?.();
      if (widgetByName(this, "batch_mode")?.value) {
        clearTimeout(timer);
        timer = setTimeout(() => renumberBatchField(w, true), 400);
      }
      return result;
    };
  }
  for (const name of [...BATCH_FIELDS.map(([f]) => `use_${f}`), "batch_mode", "max_batches", "partner_scene"]) {
    const w = widgetByName(this, name);
    if (!w || w.__tspMapHooked) continue;
    w.__tspMapHooked = true;
    const callback = w.callback;
    w.callback = (...args) => {
      const result = callback?.apply(w, args);
      if (name === "batch_mode") renumberBatchFields(this, !!w.value);
      this._tspClearContentLevels?.();
      this._tspUpdateBatchMap?.();
      this._tspUpdateContentMix?.();
      return result;
    };
  }

  update();
  loadPresetLibrary().then(() => update());
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

// Walk the graph upstream from the clip input, collecting LoRA loaders.
function collectLoraLoaders(node) {
  const graph = node.graph || app.graph;
  if (!graph) return [];
  const visited = new Set();
  const found = [];
  const walk = (n, depth) => {
    if (!n || visited.has(n.id) || depth > 16) return;
    visited.add(n.id);
    const loraWidget = (n.widgets || []).find((w) => w.name === "lora_name");
    if (loraWidget && n !== node) {
      const strength = (n.widgets || []).find((w) => w.name === "strength_model")?.value;
      found.push({ name: String(loraWidget.value), strength });
    }
    for (const input of n.inputs || []) {
      if (input.link == null) continue;
      const link = graph.links[input.link];
      if (!link) continue;
      walk(graph.getNodeById(link.origin_id), depth + 1);
    }
  };
  const clipInput = (node.inputs || []).find((i) => i.name === "lora_clip");
  if (clipInput && clipInput.link != null) {
    const link = graph.links[clipInput.link];
    if (link) walk(graph.getNodeById(link.origin_id), 0);
  }
  return found;
}

function updateLoraState(node) {
  const widget = widgetByName(node, "lora_state");
  if (!widget) return;
  const next = JSON.stringify(collectLoraLoaders(node));
  if (widget.value === next) return;
  widget.value = next;
  node.properties = node.properties || {};
  node.properties.lora_state = next;
}

function restoreNamedWidgetValues(node, serialized) {
  const named = serialized?.widgets_values_named;
  const hasNamed = named && typeof named === "object" && !Array.isArray(named);
  const properties = serialized?.properties || node.properties || {};
  if (hasNamed) {
    for (const widget of node.widgets || []) {
      if (!widget?.name || !Object.prototype.hasOwnProperty.call(named, widget.name)) continue;
      if (widget.name === "preset_state" && !isPresetStateValue(named.preset_state)) continue;
      widget.value = named[widget.name];
    }
  }

  // Preset selections also live in node.properties. Prefer that backup whenever
  // the name-keyed field is missing or malformed, rather than allowing a shifted
  // positional array such as "[]" to erase the user's selected presets.
  const presetWidget = widgetByName(node, "preset_state");
  if (presetWidget && !isPresetStateValue(presetWidget.value)) {
    const backup = properties.preset_state;
    presetWidget.value = isPresetStateValue(backup) ? backup : "{}";
  } else if (presetWidget && !hasNamed && isPresetStateValue(properties.preset_state)) {
    presetWidget.value = properties.preset_state;
  }

  for (const name of ["random_content_mix", "lora_state", "library_mode", "library_prompt_id"]) {
    const widget = widgetByName(node, name);
    if (widget && !(hasNamed && Object.prototype.hasOwnProperty.call(named, name))
        && Object.prototype.hasOwnProperty.call(properties, name)) {
      widget.value = properties[name];
    }
  }
}

function installPresetPicker() {
  if (this.tspPresetPickerInstalled) return;
  this.tspPresetPickerInstalled = true;
  injectPresetStyles();
  const stateWidget = widgetByName(this, "preset_state");
  if (stateWidget && !isPresetStateValue(stateWidget.value)) {
    const backup = this.properties?.preset_state;
    stateWidget.value = isPresetStateValue(backup) ? backup : "{}";
  }
  if (stateWidget) hideWidget(stateWidget);
  const partnerWidget = widgetByName(this, "partner_scene");
  if (partnerWidget) hideWidget(partnerWidget);
  const contentMixWidget = widgetByName(this, "random_content_mix");
  if (contentMixWidget) hideWidget(contentMixWidget);
  const contentLevelsWidget = widgetByName(this, "random_content_levels");
  if (contentLevelsWidget) hideWidget(contentLevelsWidget);
  this._tspClearContentLevels = () => {
    if (this._tspRandomizing) return;
    const widget = widgetByName(this, "random_content_levels");
    if (!widget || widget.value === "[]") return;
    widget.value = "[]";
    this.properties = this.properties || {};
    this.properties.random_content_levels = "[]";
    this.setDirtyCanvas?.(true, true);
  };
  const state = parsePresetState(stateWidget?.value);
  const expanded = new Set();
  const tagFilter = {};
  const tierFilter = {};
  let evaluateBtn = null;
  const mixPanel = document.createElement("div");
  mixPanel.className = "tsp-content-mix";
  const partnerRow = document.createElement("label");
  partnerRow.className = "tsp-content-mix-partner";
  partnerRow.title = "Не меняет проценты категорий. Выключено — только героиня; строки уровня «Секс» автоматически понижаются до «Откровенно» (соло). Включено — допускается ровно один взрослый мужчина в подходящих позах.";
  const partnerToggle = document.createElement("input");
  partnerToggle.type = "checkbox";
  partnerToggle.checked = !!partnerWidget?.value;
  const partnerLabel = document.createElement("span");
  partnerLabel.textContent = "Разрешить одного взрослого мужчину-партнёра, только если он явно нужен выбранной позе";
  partnerRow.append(partnerToggle, partnerLabel);
  mixPanel.appendChild(partnerRow);
  partnerToggle.addEventListener("change", () => {
    if (partnerWidget) {
      partnerWidget.value = partnerToggle.checked;
      partnerWidget.callback?.(partnerWidget.value);
    }
    this.properties = this.properties || {};
    this.properties.partner_scene = partnerToggle.checked;
    this.setDirtyCanvas?.(true, true);
  });
  const mixTitle = document.createElement("div");
  mixTitle.className = "tsp-content-mix-title";
  mixTitle.textContent = "Randomize — процентный состав батча";
  mixPanel.appendChild(mixTitle);
  const mixInputs = {};
  for (const [key, label] of CONTENT_MIX) {
    const item = document.createElement("label");
    item.className = "tsp-content-mix-item";
    const text = document.createElement("span");
    text.textContent = label;
    const input = document.createElement("input");
    input.type = "number";
    input.min = "0";
    input.max = "100";
    input.step = "1";
    input.value = String(DEFAULT_CONTENT_MIX[key]);
    input.title = `${label}, %`;
    mixInputs[key] = input;
    item.append(text, input);
    mixPanel.appendChild(item);
  }
  const mixTotal = document.createElement("span");
  mixTotal.className = "tsp-content-mix-total";
  mixPanel.appendChild(mixTotal);
  const mixNote = document.createElement("div");
  mixNote.className = "tsp-content-mix-note";
  mixNote.textContent = "Сумма должна быть 100%. Включение партнёра — независимый выбор и может повысить фактическую откровенность отдельных строк.";
  mixPanel.appendChild(mixNote);
  const container = document.createElement("div");
  container.className = "tsp-presets";
  container.textContent = "Loading presets…";
  this.addDOMWidget("preset_picker", "custom", container, {
    serialize: false,
    hideOnZoom: false,
    getHeight: () => PICKER_HEIGHT,
  });

  let uiMode = widgetByName(this, "library_mode")?.value ? "library" : "preset";
  let savedPrompts = [];
  let libraryFolder = null;
  const activeLibraryTagFilters = new Set();
  const libraryIdWidget = widgetByName(this, "library_prompt_id");
  const libraryModeWidget = widgetByName(this, "library_mode");

  const sync = () => {
    if (libraryModeWidget) libraryModeWidget.value = uiMode === "library";
    syncWidgetVisibility(this);
    if (stateWidget) stateWidget.value = JSON.stringify(state);
    this.properties = this.properties || {};
    this.properties.preset_state = stateWidget?.value || "{}";
    this.properties.library_mode = uiMode === "library";
    this.properties.library_prompt_id = libraryIdWidget?.value || "";
    if (widgetByName(this, "batch_mode")?.value) this._tspClearContentLevels?.();
    this._tspUpdateBatchMap?.();
    this.setDirtyCanvas?.(true, true);
  };

  let fields = null;
  let tagData = null;
  let tagVocab = [];
  const readMix = () => {
    let saved = {};
    try { saved = JSON.parse(contentMixWidget?.value || "{}"); } catch { saved = {}; }
    return Object.fromEntries(CONTENT_MIX.map(([key]) => {
      const raw = mixInputs[key]?.value ?? saved[key] ?? DEFAULT_CONTENT_MIX[key];
      const value = Number(raw);
      return [key, Number.isFinite(value) ? Math.max(0, Math.min(100, Math.round(value))) : 0];
    }));
  };
  const saveMix = () => {
    const values = readMix();
    const total = Object.values(values).reduce((sum, value) => sum + value, 0);
    if (contentMixWidget) contentMixWidget.value = JSON.stringify(values);
    mixTotal.textContent = `Итого: ${total}%`;
    mixTotal.classList.toggle("invalid", total !== 100);
    this.properties = this.properties || {};
    this.properties.random_content_mix = contentMixWidget?.value || JSON.stringify(values);
    this.setDirtyCanvas?.(true, true);
  };
  try {
    const savedMix = JSON.parse(contentMixWidget?.value || "{}");
    for (const [key] of CONTENT_MIX) {
      if (Number.isFinite(Number(savedMix[key]))) mixInputs[key].value = String(savedMix[key]);
    }
  } catch { /* use equal defaults */ }
  for (const input of Object.values(mixInputs)) {
    input.addEventListener("input", saveMix);
    input.addEventListener("change", saveMix);
  }
  saveMix();

  const loadTags = () => fetch("/textsepprompt/tags", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error(`tags request failed (${response.status})`);
      return response.json();
    })
    .then((payload) => {
      tagData = payload.tags || {};
      tagVocab = payload.vocab || [];
      render();
    })
    .catch(() => { tagData = tagData || {}; });

  const TAG_GROUPS = {
    setting: ["indoor", "outdoor", "urban", "nature", "water"],
    temperature: ["hot", "cold", "summer", "winter"],
    time: ["day", "night"],
    mood: ["cozy", "formal", "casual", "sexy", "athletic", "passionate"],
    attire: ["uniform"],
    tone: ["negative"],
    shot: ["closeup", "full-body"],
    motion: ["active", "static"],
    company: ["alone", "crowd", "partner"],
    perspective: ["pov"],
    era: ["vintage", "fantasy"],
  };
  const groupConflicts = (aTags, bTags) => {
    let count = 0;
    for (const members of Object.values(TAG_GROUPS)) {
      const aHit = members.find((tag) => aTags.has(tag));
      const bHit = members.find((tag) => bTags.includes(tag));
      if (aHit && bHit && aHit !== bHit) count += 1;
    }
    return count;
  };

  const updateContentMixVisibility = () => {
    const visible = !!widgetByName(this, "batch_mode")?.value;
    mixPanel.classList.toggle("visible", visible);
    this.setDirtyCanvas?.(true, true);
  };
  this._tspUpdateContentMix = updateContentMixVisibility;

  const randomizeScene = () => {
    if (!fields) return;
    const batchMode = !!widgetByName(this, "batch_mode")?.value;
    const partnerEnabled = !!partnerWidget?.value;
    updateContentMixVisibility();
    const chosenIn = (field) => {
      const chosen = state[field] && typeof state[field] === "object" ? state[field] : {};
      return (fields[field] || []).filter((entry) => chosen[entry.name]);
    };
    const tagsOf = (field, name) => tagData?.[field]?.[name] || [];
    let character = null;
    let tierCharacter = null;
    const metaCache = new Map();
    const entryMeta = (field, entry) => {
      const key = `${field}\u0000${entry.name}`;
      const cached = metaCache.get(key);
      if (cached) return cached;
      const raw = presetMeta?.[field]?.[entry.name] || {};
      const meta = {
        tags: tagsOf(field, entry.name),
        level: typeof raw.level === "string" ? raw.level : "dressed",
        undressed: !!raw.undressed,
        partner: !!raw.partner,
        solo: !!raw.solo,
        pov: !!raw.pov,
        explicitAct: !!raw.explicit_act,
        handsOccupied: !!raw.hands_occupied,
        needsFullBody: !!raw.needs_full_body,
        selfie: !!raw.selfie,
        overShoulder: !!raw.over_shoulder,
        needs: Array.isArray(raw.needs) ? raw.needs : [],
        crowd: !!raw.crowd,
        provides: new Set(["floor", ...(Array.isArray(raw.provides) ? raw.provides : [])]),
        framing: typeof raw.framing === "string" ? raw.framing : "medium",
        negative: !!raw.negative,
        passionate: !!raw.passionate,
        morphing: !!raw.morphing,
      };
      metaCache.set(key, meta);
      return meta;
    };
    const ownedBy = (field, ignoreOwner) => {
      if (ignoreOwner || !character || field === "emotion") return null;
      const owned = outfitOwners[field]?.[character.name];
      return owned && owned.length ? new Set(owned) : null;
    };
    const tierOverflow = (field, entry) => {
      if (!tierCharacter || (field !== "location" && field !== "dress")) return 0;
      const characterTier = tierOf("character", tierCharacter.name);
      if (!characterTier) return 0;
      const presetTier = tierOf(field, entry.name);
      return presetTier > characterTier ? presetTier - characterTier : 0;
    };
    const poseLocationCompatible = (poseEntry, locationEntry) => {
      if (!locationEntry) return true;
      const poseMeta = entryMeta("pose", poseEntry);
      const locMeta = entryMeta("location", locationEntry);
      if (poseMeta.needs.some((need) => !locMeta.provides.has(need))) return false;
      const poseTags = poseMeta.tags;
      const locTags = locMeta.tags;
      const indoor = locTags.includes("indoor");
      const outdoor = locTags.includes("outdoor");
      if (indoor && !outdoor && poseTags.includes("outdoor")) return false;
      if (outdoor && !indoor && poseTags.includes("indoor")) return false;
      return true;
    };
    const getRows = (field, sceneTags, vetoTags, exclude = new Set(), opts = {}) => {
      let entries = (fields[field] || []).filter((entry) => !exclude.has(entry.name));
      const activeTags = tagFilter[field];
      if (activeTags?.size) {
        entries = entries.filter((entry) =>
          tagsOf(field, entry.name).some((tag) => activeTags.has(tag)));
      }
      const owned = ownedBy(field, !!opts.ignoreOwner);
      if (owned) {
        const ownedEntries = entries.filter((entry) => owned.has(entry.name));
        if (ownedEntries.length) entries = ownedEntries;
        else if (!activeTags?.size) entries = [];
      }
      if (field === "dress" && opts.ignoreOwner) {
        const ownedElsewhere = new Set(
          Object.entries(outfitOwners.dress || {})
            .filter(([owner]) => owner !== character.name)
            .flatMap(([, names]) => Array.isArray(names) ? names : []),
        );
        const remaining = entries.filter((entry) => !ownedElsewhere.has(entry.name));
        if (remaining.length > 1) entries = remaining;
      }
      if (field === "emotion") {
        const sexual = sceneTags.has("passionate");
        entries = entries.filter((entry) => {
          const emo = entryMeta("emotion", entry);
          if (sexual) return !emo.negative && !emo.morphing;
          return !emo.morphing && !emo.passionate;
        });
      }
      if (field === "pose") {
        if (!partnerEnabled) {
          entries = entries.filter((entry) => !entryMeta("pose", entry).partner);
        }
        if (opts.locationEntry) {
          entries = entries.filter((entry) => poseLocationCompatible(entry, opts.locationEntry));
        }
      }
      if (field === "camera") {
        if (opts.pov !== undefined) {
          entries = entries.filter((entry) =>
            entryMeta("camera", entry).pov === !!opts.pov);
        }
        if (opts.handsOccupied) {
          entries = entries.filter((entry) => !entryMeta("camera", entry).selfie);
        }
        if (opts.needsFullBody) {
          entries = entries.filter((entry) => entryMeta("camera", entry).framing !== "closeup");
        }
      }
      let rows = entries.map((entry) => {
        const meta = entryMeta(field, entry);
        const tags = meta.tags;
        const conflicts = groupConflicts(vetoTags, tags);
        const overlap = tags.filter((tag) => sceneTags.has(tag)).length;
        const tier = tierOverflow(field, entry);
        return {
          entry, meta, tags, conflicts, overlap, tier,
          score: overlap - 3 * conflicts - 3 * tier,
        };
      }).sort((a, b) => b.score - a.score);
      if (!opts.includeUntagged) {
        const tagged = rows.filter((row) => row.tags.length);
        if (tagged.length) rows = tagged;
      }
      return rows;
    };
    const pickWeighted = (items) => {
      if (!items.length) return null;
      const best = Math.max(...items.map((item) => item.score));
      const eligible = items.filter((item) => item.score >= best - 3);
      const min = Math.min(...eligible.map((item) => item.score));
      const weights = eligible.map((item) => Math.max(1, item.score - min + 1));
      const total = weights.reduce((sum, value) => sum + value, 0);
      let rollValue = Math.random() * total;
      for (let i = 0; i < eligible.length; i += 1) {
        rollValue -= weights[i];
        if (rollValue <= 0) return eligible[i];
      }
      return eligible[eligible.length - 1];
    };
    const roll = (field, sceneTags, vetoTags, exclude = new Set(), opts = {}) => {
      const row = pickWeighted(getRows(field, sceneTags, vetoTags, exclude, opts));
      return row ? row.entry : null;
    };
    const pickContentPair = (target, sceneTags, vetoTags, locationEntry,
                             excludeDress = new Set(), excludePose = new Set(), ignoreOwner = false) => {
      const targetRank = CONTENT_LEVEL[target];
      if (targetRank === undefined) return null;
      if (target === "sex" && !partnerEnabled) return null;
      const dressRows = getRows("dress", sceneTags, vetoTags, excludeDress, { locationEntry, ignoreOwner })
        .filter((row) => {
          const level = CONTENT_LEVEL[row.meta.level];
          if (level === undefined || level > targetRank) return false;
          if (targetRank >= CONTENT_LEVEL.explicit && level < CONTENT_LEVEL.lingerie) return false;
          if (target === "sex" && !row.meta.undressed) return false;
          return true;
        });
      const poseRows = getRows("pose", sceneTags, vetoTags, excludePose, { locationEntry, ignoreOwner })
        .filter((row) => {
          const meta = row.meta;
          const level = CONTENT_LEVEL[meta.level];
          if (level === undefined) return false;
          if (target === "sex") {
            return partnerEnabled && meta.partner && !meta.solo && level === CONTENT_LEVEL.sex;
          }
          if (target === "explicit") {
            return level === CONTENT_LEVEL.explicit && !meta.partner && meta.explicitAct;
          }
          if (target === "nude") {
            if (level > targetRank) return false;
            return !meta.partner || (partnerEnabled && !meta.solo);
          }
          if (level !== targetRank) return false;
          return !meta.partner || (partnerEnabled && !meta.solo);
        });
      if (!dressRows.length || !poseRows.length) return null;
      const topDresses = dressRows.slice(0, 16);
      const topPoses = poseRows.slice(0, 16);
      const pairs = [];
      for (const dressRow of topDresses) {
        const dressRank = CONTENT_LEVEL[dressRow.meta.level];
        for (const poseRow of topPoses) {
          const poseRank = CONTENT_LEVEL[poseRow.meta.level];
          if (Math.max(dressRank, poseRank) !== targetRank) continue;
          const crossConflicts = groupConflicts(new Set(dressRow.tags), poseRow.tags);
          const score = dressRow.score + poseRow.score - 3 * crossConflicts;
          pairs.push({
            dress: dressRow.entry,
            pose: poseRow.entry,
            dressTags: dressRow.tags,
            poseTags: poseRow.tags,
            dressMeta: dressRow.meta,
            poseMeta: poseRow.meta,
            score,
          });
        }
      }
      if (!pairs.length) return null;
      return pickWeighted(pairs);
    };
    const buildScene = (target, excludeByField = {}, opts = {}) => {
      const baseSceneTags = new Set(tagsOf("character", character.name));
      const baseVetoTags = new Set();
      const targetRank = CONTENT_LEVEL[target];
      const crowdExcluded = targetRank >= CONTENT_LEVEL.explicit
        ? new Set((fields.location || [])
          .filter((entry) => entryMeta("location", entry).crowd)
          .map((entry) => entry.name))
        : new Set();
      const locationExclude = new Set([...(excludeByField.location || []), ...crowdExcluded]);
      let locationRows = getRows("location", baseSceneTags, baseVetoTags, locationExclude, {
        ignoreOwner: opts.ignoreLocationOwner,
      }).slice(0, 6);
      if (!locationRows.length) {
        locationRows = getRows("location", baseSceneTags, baseVetoTags, locationExclude, {
          ignoreOwner: true,
        }).slice(0, 6);
      }
      const locationChoices = locationRows.length
        ? locationRows
        : [{ entry: null, tags: [], meta: { provides: new Set(["floor"]) }, score: 0 }];
      const combos = [];
      for (const locationRow of locationChoices) {
        const locTags = locationRow.tags || [];
        const lineTags = new Set([...baseSceneTags, ...locTags]);
        const lineVeto = new Set([...baseVetoTags, ...locTags]);
        const pair = pickContentPair(
          target, lineTags, lineVeto, locationRow.entry,
          excludeByField.dress || new Set(), excludeByField.pose || new Set(), false,
        ) || pickContentPair(
          target, lineTags, lineVeto, locationRow.entry,
          excludeByField.dress || new Set(), excludeByField.pose || new Set(), true,
        );
        if (!pair) continue;
        const finalTags = new Set([...lineTags, ...pair.dressTags, ...pair.poseTags]);
        const finalVeto = new Set([...lineVeto, ...pair.dressTags, ...pair.poseTags]);
        if (pair.poseMeta.pov) finalTags.add("pov");
        else finalTags.delete("pov");
        combos.push({
          location: locationRow.entry,
          pair,
          sceneTags: finalTags,
          vetoTags: finalVeto,
          score: (locationRow.score || 0) + pair.score,
        });
        if (combos.length >= 2) break;
      }
      if (!combos.length) return null;
      const scene = pickWeighted(combos);
      const camera = roll("camera", scene.sceneTags, scene.vetoTags, excludeByField.camera || new Set(), {
        pov: scene.pair.poseMeta.pov,
        handsOccupied: scene.pair.poseMeta.handsOccupied,
        needsFullBody: target === "explicit" || target === "sex"
          || scene.pair.poseMeta.needsFullBody,
      });
      if (camera) {
        for (const tag of tagsOf("camera", camera.name)) scene.sceneTags.add(tag);
        for (const tag of tagsOf("camera", camera.name)) scene.vetoTags.add(tag);
      }
      if (target !== "dressed") scene.sceneTags.add("passionate");
      const emotion = roll("emotion", scene.sceneTags, scene.vetoTags, excludeByField.emotion || new Set());
      return { ...scene, camera, emotion };
    };

    const existingCharacter = chosenIn("character")[0];
    if (batchMode && !existingCharacter) {
      alert("TextSepPrompt: select a character first — every batch shares it.");
      return;
    }
    if (existingCharacter) {
      character = existingCharacter;
    } else {
      const characterRow = pickWeighted(getRows("character", new Set(), new Set(), new Set()));
      character = characterRow ? characterRow.entry : null;
    }
    if (!character) {
      alert("TextSepPrompt: no character presets to randomize from.");
      return;
    }
    tierCharacter = character;

    // Full batch fill: write exactly max_batches coherent scenes. Character,
    // lighting, style and negative keep their current values; repeats are
    // allowed; 10% of locations ignore the ownership binding for variety.
    if (batchMode) {
      const count = Math.max(1, Math.min(9999, Number(widgetByName(this, "max_batches")?.value) || 1));
      const mix = readMix();
      const mixTotalValue = Object.values(mix).reduce((sum, value) => sum + value, 0);
      if (mixTotalValue !== 100) {
        mixPanel.classList.add("visible");
        alert(`TextSepPrompt: content mix totals ${mixTotalValue}%. Set the percentages to exactly 100%.`);
        mixInputs.dressed?.focus();
        return;
      }
      const plan = contentMixPlan(count, mix);
      const fieldsRoll = ["location", "dress", "pose", "emotion", "camera"];
      const lines = Object.fromEntries(fieldsRoll.map((f) => [f, []]));
      const levelsWidget = widgetByName(this, "random_content_levels");
      const pickedLevels = [];
      for (let i = 0; i < count; i += 1) {
        const target = plan[i] === "sex" && !partnerEnabled ? "explicit" : plan[i];
        const scene = buildScene(target, {}, { ignoreLocationOwner: Math.random() < 0.1 });
        if (!scene) {
          mixPanel.classList.add("visible");
          alert(`TextSepPrompt: no logically compatible scene found for «${target}». Batch values were not changed; add tagged presets or adjust the mix.`);
          return;
        }
        lines.location.push(scene.location ? scene.location.text : "");
        lines.dress.push(scene.pair.dress.text);
        lines.pose.push(scene.pair.pose.text);
        lines.camera.push(scene.camera ? scene.camera.text : "");
        lines.emotion.push(scene.emotion ? scene.emotion.text : "");
        pickedLevels.push(target);
      }
      this._tspRandomizing = true;
      try {
        if (levelsWidget) levelsWidget.value = JSON.stringify(pickedLevels);
        if (partnerWidget) partnerWidget.value = !!partnerEnabled;
        for (const field of fieldsRoll) {
          const w = widgetByName(this, field);
          if (w) {
            w.value = lines[field].join("\n");
            renumberBatchField(w, true);
          }
          // widget lines are now the source of truth for the batch
          state[field] = {};
        }
        this._tspUpdateBatchMap?.();
        sync();
      } finally {
        this._tspRandomizing = false;
      }
      render();
      return;
    }

    // Single-scene Randomize: avoid repeating the currently selected presets,
    // choose a content level according to the same mix weights and build one
    // coherent location + outfit + pose + camera + emotion scene.
    const exclude = Object.fromEntries(["location", "dress", "pose", "emotion", "camera"]
      .map((field) => [field, new Set(chosenIn(field).map((entry) => entry.name))]));
    const mix = readMix();
    const targetKeys = ["dressed", "lingerie", "nude", "explicit", "sex"]
      .filter((key) => key !== "sex" || partnerEnabled);
    let targets = targetKeys.map((key) => ({
      key,
      weight: Math.max(0, Number(mix[key]) || 0),
    }));
    if (!targets.some((target) => target.weight > 0)) {
      targets = targetKeys.map((key) => ({ key, weight: 1 }));
    }
    let scene = null;
    while (targets.length && !scene) {
      const total = targets.reduce((sum, target) => sum + target.weight, 0);
      let rollValue = Math.random() * total;
      let index = 0;
      for (let i = 0; i < targets.length; i += 1) {
        rollValue -= targets[i].weight;
        if (rollValue <= 0) { index = i; break; }
      }
      const [chosenTarget] = targets.splice(index, 1);
      scene = buildScene(chosenTarget.key, exclude);
    }
    if (!scene) {
      alert("TextSepPrompt: every compatible preset is already used — nothing to add.");
      return;
    }
    let added = false;
    if (character !== existingCharacter) {
      state.character = { [character.name]: true };
      expanded.add("character");
      added = true;
    }
    const picked = {
      location: scene.location,
      dress: scene.pair.dress,
      pose: scene.pair.pose,
      camera: scene.camera,
      emotion: scene.emotion,
    };
    for (const [field, entry] of Object.entries(picked)) {
      if (!entry) continue;
      state[field] = { [entry.name]: true };
      expanded.add(field);
      added = true;
    }
    if (!added) {
      alert("TextSepPrompt: every compatible preset is already used — nothing to add.");
      return;
    }
    sync();
    render();
  };

  const openTagEditor = (field, entry) => {
    const overlay = document.createElement("div");
    overlay.className = "tsp-tag-editor";
    const box = document.createElement("div");
    box.className = "tsp-tag-box";
    const title = document.createElement("h4");
    title.textContent = `Tags — ${entry.name}`;
    const chips = document.createElement("div");
    chips.className = "tsp-tag-chips";
    const selected = new Set(tagData?.[field]?.[entry.name] || []);
    const chipButton = (tag) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "tsp-tag-chip" + (selected.has(tag) ? " on" : "");
      chip.textContent = tag;
      chip.onclick = () => {
        if (selected.has(tag)) { selected.delete(tag); chip.classList.remove("on"); }
        else { selected.add(tag); chip.classList.add("on"); }
      };
      return chip;
    };
    for (const tag of tagVocab) chips.appendChild(chipButton(tag));
    const free = document.createElement("input");
    free.className = "tsp-tag-free";
    free.placeholder = "custom tag, Enter to add";
    free.onkeydown = (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      const tag = free.value.trim().toLowerCase();
      if (tag && !selected.has(tag)) { selected.add(tag); chips.appendChild(chipButton(tag)); }
      free.value = "";
    };
    const actions = document.createElement("div");
    actions.className = "tsp-tag-actions";
    const cancel = document.createElement("button");
    cancel.className = "cancel";
    cancel.type = "button";
    cancel.textContent = "Cancel";
    cancel.onclick = () => overlay.remove();
    const save = document.createElement("button");
    save.type = "button";
    save.textContent = "Save";
    save.onclick = async () => {
      try {
        const response = await fetch("/textsepprompt/tags/set", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ field, name: entry.name, tags: [...selected] }),
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || "save failed");
        tagData = tagData || {};
        (tagData[field] = tagData[field] || {})[entry.name] = payload.tags;
        render();
        overlay.remove();
      } catch (error) {
        alert(`TextSepPrompt: ${error.message}`);
      }
    };
    actions.append(cancel, save);
    box.append(title, chips, free, actions);
    overlay.appendChild(box);
    overlay.onclick = (event) => { if (event.target === overlay) overlay.remove(); };
    document.body.appendChild(overlay);
  };

  const updateOwnerReferences = (field, oldName, newName) => {
    const owners = outfitOwners?.[field];
    if (!owners || typeof owners !== "object") return;
    for (const names of Object.values(owners)) {
      if (!Array.isArray(names)) continue;
      for (let index = 0; index < names.length; index += 1) {
        if (names[index] !== oldName) continue;
        if (newName) names[index] = newName;
        else { names.splice(index, 1); index -= 1; }
      }
    }
  };

  const updateTierReferences = (field, oldName, newName) => {
    const fieldTiers = statusTiers?.[field];
    if (!fieldTiers || typeof fieldTiers !== "object") return;
    if (!Object.prototype.hasOwnProperty.call(fieldTiers, oldName)) return;
    if (newName) fieldTiers[newName] = fieldTiers[oldName];
    delete fieldTiers[oldName];
  };

  const updateMetaReferences = (field, oldName, newName) => {
    const fieldMeta = presetMeta?.[field];
    if (!fieldMeta || typeof fieldMeta !== "object") return;
    if (!Object.prototype.hasOwnProperty.call(fieldMeta, oldName)) return;
    if (newName) fieldMeta[newName] = fieldMeta[oldName];
    delete fieldMeta[oldName];
  };

  const openPresetEditor = (field, entry) => {
    const overlay = document.createElement("div");
    overlay.className = "tsp-tag-editor";
    const box = document.createElement("div");
    box.className = "tsp-tag-box";
    const title = document.createElement("h4");
    title.textContent = `Edit preset — ${entry.name}`;
    const form = document.createElement("div");
    form.className = "tsp-preset-edit";
    const nameLabel = document.createElement("label");
    nameLabel.textContent = "Name";
    const nameInput = document.createElement("input");
    nameInput.value = entry.name;
    const textLabel = document.createElement("label");
    textLabel.textContent = "Text";
    const textInput = document.createElement("textarea");
    textInput.value = entry.text;
    form.append(nameLabel, nameInput, textLabel, textInput);
    const actions = document.createElement("div");
    actions.className = "tsp-tag-actions";
    const cancel = document.createElement("button");
    cancel.className = "cancel";
    cancel.type = "button";
    cancel.textContent = "Cancel";
    cancel.onclick = () => overlay.remove();
    const save = document.createElement("button");
    save.type = "button";
    save.textContent = "Save";
    save.onclick = async () => {
      const newName = nameInput.value.trim();
      const text = textInput.value.trim();
      if (!newName || !text) return;
      save.disabled = true;
      try {
        const response = await fetch(`${PRESET_LIBRARY_URL}/update`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ field, name: entry.name, new_name: newName, text }),
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || "update failed");
        const oldName = entry.name;
        const chosen = state[field];
        if (oldName !== payload.name && chosen && typeof chosen === "object"
            && Object.prototype.hasOwnProperty.call(chosen, oldName)) {
          chosen[payload.name] = chosen[oldName];
          delete chosen[oldName];
        }
        const fieldTags = tagData?.[field];
        if (oldName !== payload.name && fieldTags
            && Object.prototype.hasOwnProperty.call(fieldTags, oldName)) {
          fieldTags[payload.name] = fieldTags[oldName];
          delete fieldTags[oldName];
        }
        if (oldName !== payload.name) {
          updateOwnerReferences(field, oldName, payload.name);
          updateTierReferences(field, oldName, payload.name);
          updateMetaReferences(field, oldName, payload.name);
        }
        presetMeta = presetMeta || {};
        presetMeta[field] = presetMeta[field] || {};
        if (payload.meta && Object.keys(payload.meta).length) {
          presetMeta[field][payload.name] = payload.meta;
        } else {
          delete presetMeta[field][payload.name];
        }
        entry.name = payload.name;
        entry.text = payload.text;
        sync();
        render();
        overlay.remove();
      } catch (error) {
        alert(`TextSepPrompt: ${error.message}`);
      } finally {
        save.disabled = false;
      }
    };
    actions.append(cancel, save);
    box.append(title, form, actions);
    overlay.appendChild(box);
    overlay.onclick = (event) => { if (event.target === overlay) overlay.remove(); };
    document.body.appendChild(overlay);
    nameInput.focus();
  };

  const metaSummary = (field, entry) => {
    if (!META_SCHEMA[field]) return "";
    const meta = presetMeta?.[field]?.[entry.name] || {};
    const parts = [];
    if (META_SCHEMA[field].levels && meta.level) parts.push(meta.level);
    if (field === "dress" && meta.undressed) parts.push("undressed");
    if (field === "pose") {
      if (meta.partner) parts.push("partner");
      if (meta.solo) parts.push("solo");
      if (meta.pov) parts.push("pov");
      if (meta.explicit_act) parts.push("explicit act");
      if (Array.isArray(meta.needs) && meta.needs.length) parts.push(`needs: ${meta.needs.join("/")}`);
    }
    if (field === "location") {
      if (meta.crowd) parts.push("crowd");
      if (Array.isArray(meta.provides) && meta.provides.length) parts.push(`provides: ${meta.provides.join("/")}`);
    }
    if (field === "camera") {
      if (meta.pov) parts.push("pov");
      if (meta.framing) parts.push(meta.framing);
    }
    if (field === "emotion") {
      if (meta.negative) parts.push("negative");
      if (meta.passionate) parts.push("passionate");
      if (meta.morphing) parts.push("morphing");
    }
    return parts.join(" · ");
  };

  const openMetaEditor = (field, entry) => {
    const schema = META_SCHEMA[field];
    if (!schema) return;
    const current = presetMeta?.[field]?.[entry.name] || {};
    const overlay = document.createElement("div");
    overlay.className = "tsp-tag-editor";
    const box = document.createElement("div");
    box.className = "tsp-tag-box";
    const title = document.createElement("h4");
    title.textContent = `Metadata — ${entry.name}`;
    const form = document.createElement("div");
    form.className = "tsp-preset-edit";
    let levelSelect = null;
    let framingSelect = null;
    const boolInputs = {};
    const listInputs = {};
    if (schema.levels) {
      const label = document.createElement("label");
      label.textContent = "Content level";
      levelSelect = document.createElement("select");
      for (const level of META_LEVELS) {
        const option = document.createElement("option");
        option.value = level;
        option.textContent = level;
        levelSelect.appendChild(option);
      }
      levelSelect.value = current.level || "dressed";
      form.append(label, levelSelect);
    }
    if (schema.framing) {
      const label = document.createElement("label");
      label.textContent = "Framing";
      framingSelect = document.createElement("select");
      for (const framing of META_FRAMINGS) {
        const option = document.createElement("option");
        option.value = framing;
        option.textContent = framing;
        framingSelect.appendChild(option);
      }
      framingSelect.value = current.framing || "medium";
      form.append(label, framingSelect);
    }
    for (const [key, text] of schema.bools || []) {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = !!current[key];
      boolInputs[key] = input;
      label.append(input, document.createTextNode(` ${text}`));
      form.appendChild(label);
    }
    for (const [key, titleText, values] of schema.lists || []) {
      const label = document.createElement("label");
      label.textContent = titleText;
      form.appendChild(label);
      const wrap = document.createElement("div");
      wrap.className = "tsp-tag-chips";
      const selected = new Set(Array.isArray(current[key]) ? current[key] : []);
      const inputs = {};
      for (const value of values) {
        const chip = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = selected.has(value);
        inputs[value] = input;
        chip.append(input, document.createTextNode(` ${value}`));
        wrap.appendChild(chip);
      }
      listInputs[key] = inputs;
      form.appendChild(wrap);
    }
    const actions = document.createElement("div");
    actions.className = "tsp-tag-actions";
    const cancel = document.createElement("button");
    cancel.className = "cancel";
    cancel.type = "button";
    cancel.textContent = "Cancel";
    cancel.onclick = () => overlay.remove();
    const save = document.createElement("button");
    save.type = "button";
    save.textContent = "Save";
    save.onclick = async () => {
      const meta = {};
      if (levelSelect) meta.level = levelSelect.value;
      if (framingSelect) meta.framing = framingSelect.value;
      for (const [key, input] of Object.entries(boolInputs)) meta[key] = input.checked;
      for (const [key, inputs] of Object.entries(listInputs)) {
        meta[key] = Object.entries(inputs).filter(([, input]) => input.checked).map(([value]) => value);
      }
      save.disabled = true;
      try {
        const response = await fetch("/textsepprompt/meta/set", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ field, name: entry.name, meta }),
        });
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error || "metadata update failed");
        presetMeta = presetMeta || {};
        presetMeta[field] = presetMeta[field] || {};
        presetMeta[field][entry.name] = payload.meta || meta;
        render();
        overlay.remove();
      } catch (error) {
        alert(`TextSepPrompt: ${error.message}`);
      } finally {
        save.disabled = false;
      }
    };
    actions.append(cancel, save);
    box.append(title, form, actions);
    overlay.appendChild(box);
    overlay.onclick = (event) => { if (event.target === overlay) overlay.remove(); };
    document.body.appendChild(overlay);
  };

  const evaluateTags = async () => {
    const button = evaluateBtn;
    if (!button) return;
    const missing = fields
      ? Object.entries(fields).reduce((sum, [field, presets]) => (
        TAG_SKIP_FIELDS.has(field) ? sum : sum
          + presets.filter((entry) => !(tagData?.[field]?.[entry.name]?.length)).length), 0)
      : 0;
    const force = missing === 0;
    if (force && !confirm("All presets are already tagged. Re-tag everything from scratch?")) return;
    button.disabled = true;
    button.textContent = force ? "Re-tagging…" : "Evaluating…";
    try {
      const response = await fetch("/textsepprompt/tags", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          backend: widgetByName(this, "backend")?.value,
          model: widgetByName(this, "model")?.value,
          mmproj: widgetByName(this, "mmproj")?.value,
          force,
        }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "evaluation failed");
      if (force) tagData = {};
    } catch (error) {
      button.disabled = false;
      button.textContent = "Evaluate tags";
      alert(`TextSepPrompt: ${error.message}`);
      return;
    }
    const poll = async () => {
      try {
        const response = await fetch("/textsepprompt/tags", { cache: "no-store" });
        const payload = await response.json();
        if (payload.job?.running) {
          const job = payload.job;
          button.textContent = job.total
            ? `Tagging ${job.done}/${job.total} · ${job.tagged || 0} tagged · ${job.empty || 0} empty`
            : "Tagging…";
          setTimeout(poll, 2000);
          return;
        }
        tagData = payload.tags || {};
        if (payload.job?.error) alert(`TextSepPrompt: ${payload.job.error}`);
        else if (payload.job && (payload.job.empty || payload.job.failed)) {
          const sample = payload.job.sample ? `\n\nFirst response sample:\n${payload.job.sample}` : "";
          alert(`TextSepPrompt: tagging finished — ${payload.job.tagged || 0} tagged, ${payload.job.empty || 0} empty responses, ${payload.job.failed || 0} failed. Empty/failed items remain eligible for retry.${sample}`);
        }
        render();
        if (evaluateBtn) { evaluateBtn.disabled = false; evaluateBtn.textContent = "Evaluate tags"; }
      } catch (error) {
        alert(`TextSepPrompt: ${error.message}`);
        if (evaluateBtn) { evaluateBtn.disabled = false; evaluateBtn.textContent = "Evaluate tags"; }
      }
    };
    setTimeout(poll, 1500);
  };

  const render = () => {
    if (!fields) return;
    container.replaceChildren();
    const modeSwitch = document.createElement("div");
    modeSwitch.className = "tsp-mode-switch";
    const presetModeButton = document.createElement("button");
    presetModeButton.type = "button";
    presetModeButton.textContent = "Preset Mode";
    presetModeButton.classList.toggle("active", uiMode === "preset");
    presetModeButton.onclick = () => { uiMode = "preset"; sync(); render(); };
    const libraryModeButton = document.createElement("button");
    libraryModeButton.type = "button";
    libraryModeButton.textContent = "Library Mode";
    libraryModeButton.classList.toggle("active", uiMode === "library");
    libraryModeButton.onclick = () => { uiMode = "library"; sync(); render(); };
    modeSwitch.append(presetModeButton, libraryModeButton);

    if (uiMode === "library") {
      const toolbar = document.createElement("div");
      toolbar.className = "tsp-preset-toolbar";
      const status = document.createElement("span");
      status.className = "tsp-library-empty";
      const refresh = document.createElement("button");
      refresh.type = "button";
      refresh.className = "tsp-preset-clear";
      refresh.textContent = "Refresh library";
      refresh.onclick = () => loadSavedPromptLibrary().then((items) => { savedPrompts = items; render(); });
      toolbar.append(status, refresh);
      const list = document.createElement("div");
      list.className = "tsp-library-scroll";

      const groups = [...new Set(savedPrompts.map(savedPromptGroup))]
        .sort((a, b) => a.localeCompare(b, undefined, { sensitivity: "base" }));
      if (libraryFolder === null) {
        status.textContent = `${groups.length} folder(s) in the prompt library.`;
        if (!groups.length) {
          const empty = document.createElement("div");
          empty.className = "tsp-library-empty";
          empty.textContent = "The library is empty. Connect Positive and Negative to Save Promt and run it first.";
          list.appendChild(empty);
        }
        for (const group of groups) {
          const folderEntries = savedPrompts.filter((entry) => savedPromptGroup(entry) === group);
          const card = document.createElement("button");
          card.type = "button";
          card.className = "tsp-library-folder";
          const icon = document.createElement("span");
          icon.className = "tsp-library-folder-icon";
          icon.textContent = "📁";
          const label = document.createElement("span");
          label.className = "tsp-library-folder-name";
          label.textContent = group;
          const count = document.createElement("span");
          count.className = "tsp-library-folder-count";
          count.textContent = `${folderEntries.length} prompt(s)`;
          card.append(icon, label, count);
          card.onclick = () => { libraryFolder = group; render(); };
          list.appendChild(card);
        }
        container.append(modeSwitch, toolbar, list);
        this.setDirtyCanvas?.(true, true);
        return;
      }

      const folderEntries = savedPrompts.filter((entry) => savedPromptGroup(entry) === libraryFolder);
      const availableTags = [...new Set(folderEntries.flatMap((entry) =>
        Array.isArray(entry.tags) ? entry.tags : []))].sort((a, b) => a.localeCompare(b));
      const entries = activeLibraryTagFilters.size
        ? folderEntries.filter((entry) => (Array.isArray(entry.tags) ? entry.tags : [])
          .some((tag) => activeLibraryTagFilters.has(tag)))
        : folderEntries;
      status.textContent = `${libraryFolder} · ${entries.length}/${folderEntries.length} prompt(s)`;
      const back = document.createElement("button");
      back.type = "button";
      back.className = "tsp-preset-clear tsp-library-back";
      back.textContent = "← Back to folders";
      back.onclick = () => { libraryFolder = null; render(); };
      toolbar.prepend(back);
      if (availableTags.length) {
        const filterBar = document.createElement("div");
        filterBar.className = "tsp-library-tag-filter";
        const filterLabel = document.createElement("span");
        filterLabel.className = "tsp-library-filter-label";
        filterLabel.textContent = "Filter tags:";
        filterBar.appendChild(filterLabel);
        for (const tag of availableTags) {
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = `tsp-library-tag${activeLibraryTagFilters.has(tag) ? " on" : ""}`;
          chip.textContent = tag;
          chip.onclick = () => {
            if (activeLibraryTagFilters.has(tag)) activeLibraryTagFilters.delete(tag);
            else activeLibraryTagFilters.add(tag);
            render();
          };
          filterBar.appendChild(chip);
        }
        if (activeLibraryTagFilters.size) {
          const clearFilters = document.createElement("button");
          clearFilters.type = "button";
          clearFilters.className = "tsp-tag-clear";
          clearFilters.textContent = "clear";
          clearFilters.onclick = () => { activeLibraryTagFilters.clear(); render(); };
          filterBar.appendChild(clearFilters);
        }
        list.appendChild(filterBar);
      }
      const selectedId = String(libraryIdWidget?.value || "");
      if (!entries.length) {
        const empty = document.createElement("div");
        empty.className = "tsp-library-empty";
        empty.textContent = "This folder is empty.";
        list.appendChild(empty);
      }
      for (const entry of entries) {
        const row = document.createElement("div");
        row.className = `tsp-library-row${entry.id === selectedId ? " selected" : ""}`;
        const radio = document.createElement("input");
        radio.type = "radio";
        radio.name = `tsp-library-${this.id}`;
        radio.checked = entry.id === selectedId;
        radio.onchange = () => {
          if (libraryIdWidget) libraryIdWidget.value = entry.id;
          if (libraryModeWidget) libraryModeWidget.value = true;
          this.properties = this.properties || {};
          this.properties.library_mode = true;
          this.properties.library_prompt_id = entry.id;
          sync();
          render();
        };
        const copy = document.createElement("span");
        copy.className = "tsp-library-copy";
        const title = document.createElement("span");
        title.className = "tsp-library-name";
        title.textContent = entry.name || "Saved prompt";
        const positive = document.createElement("span");
        positive.className = "tsp-library-text";
        positive.textContent = `Positive: ${entry.positive || ""}`;
        const negative = document.createElement("span");
        negative.className = "tsp-library-text";
        negative.textContent = `Negative: ${entry.negative || "(empty)"}`;
        const tagList = Array.isArray(entry.tags) ? entry.tags : [];
        const tags = document.createElement("span");
        tags.className = "tsp-library-tags";
        if (tagList.length) {
          tags.textContent = "Tags: ";
          for (const tag of tagList) {
            const chip = document.createElement("button");
            chip.type = "button";
            chip.className = `tsp-library-tag${activeLibraryTagFilters.has(tag) ? " on" : ""}`;
            chip.textContent = tag;
            chip.onclick = (event) => {
              event.preventDefault();
              event.stopPropagation();
              if (activeLibraryTagFilters.has(tag)) activeLibraryTagFilters.delete(tag);
              else activeLibraryTagFilters.add(tag);
              render();
            };
            tags.appendChild(chip);
          }
        } else {
          tags.textContent = "Tags: (none stored)";
        }
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "tsp-library-delete";
        remove.textContent = "Delete";
        remove.onclick = async (event) => {
          event.preventDefault();
          event.stopPropagation();
          if (!confirm(`Delete prompt «${entry.name}» from folder «${libraryFolder}»?`)) return;
          try {
            const response = await fetch(`${SAVED_PROMPTS_URL}/delete`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ id: entry.id }),
            });
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.error || "delete failed");
            if (String(libraryIdWidget?.value || "") === entry.id) {
              if (libraryIdWidget) libraryIdWidget.value = "";
              this.properties = this.properties || {};
              this.properties.library_mode = true;
              this.properties.library_prompt_id = "";
            }
            savedPrompts = savedPrompts.filter((item) => item.id !== entry.id);
            render();
          } catch (error) {
            alert(`TextSepPrompt: ${error.message}`);
          }
        };
        copy.append(title, positive, negative, tags);
        row.append(radio, copy, remove);
        list.appendChild(row);
      }
      container.append(modeSwitch, toolbar, list);
      this.setDirtyCanvas?.(true, true);
      return;
    }

    const toolbar = document.createElement("div");
    toolbar.className = "tsp-preset-toolbar";
    const clear = document.createElement("button");
    clear.className = "tsp-preset-clear";
    clear.type = "button";
    clear.textContent = "Deselect All";
    clear.onclick = () => {
      for (const chosen of Object.values(state)) {
        if (chosen && typeof chosen === "object") {
          for (const name of Object.keys(chosen)) chosen[name] = false;
        }
      }
      sync();
      render();
    };
    const total = Object.values(state).reduce(
      (sum, chosen) => sum + (chosen && typeof chosen === "object"
        ? Object.values(chosen).filter(Boolean).length : 0), 0);
    const badge = document.createElement("span");
    badge.className = "tsp-preset-badge";
    badge.textContent = `✓ ${total} selected`;
    const evaluate = document.createElement("button");
    evaluate.className = "tsp-preset-clear";
    evaluate.type = "button";
    evaluate.textContent = "Evaluate tags";
    evaluate.title = "Tag all content presets without tags through the LLM; style and negative are excluded.";
    evaluate.onclick = () => evaluateTags();
    evaluateBtn = evaluate;
    const randomize = document.createElement("button");
    randomize.className = "tsp-preset-clear";
    randomize.type = "button";
    randomize.textContent = "🎲 Randomize";
    randomize.title = "Build coherent tag-aware scenes (location + dress + pose + camera + emotion). In batch mode fills max_batches rows according to the content mix.";
    randomize.onclick = randomizeScene;
    toolbar.append(clear, badge, evaluate, randomize);
    mixPanel.classList.toggle("visible", !!widgetByName(this, "batch_mode")?.value);

    const scroll = document.createElement("div");
    scroll.className = "tsp-preset-scroll";
    const selectedTags = new Set();
    if (tagData) {
      for (const [field, presets] of Object.entries(fields)) {
        const chosen = state[field] && typeof state[field] === "object" ? state[field] : {};
        for (const entry of presets) {
          if (!chosen[entry.name]) continue;
          for (const tag of tagData[field]?.[entry.name] || []) selectedTags.add(tag);
        }
      }
    }
    for (const [field, presets] of Object.entries(fields)) {
      if (!Array.isArray(presets) || !presets.length) continue;
      const chosen = state[field] && typeof state[field] === "object" ? state[field] : {};
      const selected = presets.filter((entry) => chosen[entry.name]).length;
      const details = document.createElement("details");
      details.className = "tsp-preset-field";
      details.dataset.hasSelection = String(selected > 0);
      details.open = expanded.has(field);
      details.ontoggle = () => { details.open ? expanded.add(field) : expanded.delete(field); };
      const summary = document.createElement("summary");
      const label = document.createElement("span");
      label.textContent = FIELD_LABELS[field] || field;
      summary.appendChild(label);
      if (selected) {
        const count = document.createElement("span");
        count.className = "tsp-preset-count";
        count.textContent = `✓ ${selected}`;
        summary.appendChild(count);
      }
      details.appendChild(summary);
      const fieldTags = [...new Set(presets.flatMap((e) => tagData?.[field]?.[e.name] || []))].sort();
      if (fieldTags.length) {
        const bar = document.createElement("div");
        bar.className = "tsp-preset-filter";
        for (const tag of fieldTags) {
          const chip = document.createElement("button");
          chip.type = "button";
          const on = tagFilter[field]?.has(tag);
          chip.className = "tsp-tag-chip" + (on ? " on" : "");
          chip.textContent = tag;
          chip.onclick = () => {
            const set = tagFilter[field] || (tagFilter[field] = new Set());
            if (set.has(tag)) set.delete(tag); else set.add(tag);
            if (!set.size) delete tagFilter[field];
            render();
          };
          bar.appendChild(chip);
        }
        if (tagFilter[field]?.size) {
          const clr = document.createElement("button");
          clr.type = "button";
          clr.className = "tsp-tag-clear";
          clr.textContent = "clear";
          clr.onclick = () => { delete tagFilter[field]; render(); };
          bar.appendChild(clr);
        }
        details.appendChild(bar);
      }
      if (TIER_FIELDS.has(field)) {
        const keysPresent = new Set(presets.map((e) => String(tierOf(field, e.name) || "0")));
        const bar = document.createElement("div");
        bar.className = "tsp-preset-filter";
        const tierLabel = document.createElement("span");
        tierLabel.className = "tsp-preset-tier-label";
        tierLabel.textContent = "Tier:";
        bar.appendChild(tierLabel);
        for (const key of ["1", "2", "3", "0"]) {
          if (!keysPresent.has(key)) continue;
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = "tsp-tag-chip" + (tierFilter[field]?.has(key) ? " on" : "");
          chip.textContent = key === "0" ? "?" : `T${key}`;
          chip.title = key === "0" ? "No tier assigned (neutral)" : `Tier ${key}`;
          chip.onclick = () => {
            const set = tierFilter[field] || (tierFilter[field] = new Set());
            if (set.has(key)) set.delete(key); else set.add(key);
            if (!set.size) delete tierFilter[field];
            render();
          };
          bar.appendChild(chip);
        }
        if (tierFilter[field]?.size) {
          const clr = document.createElement("button");
          clr.type = "button";
          clr.className = "tsp-tag-clear";
          clr.textContent = "clear";
          clr.onclick = () => { delete tierFilter[field]; render(); };
          bar.appendChild(clr);
        }
        details.appendChild(bar);
      }
      const shown = presets.filter((e) => {
        if (tagFilter[field]?.size
            && !(tagData?.[field]?.[e.name] || []).some((t) => tagFilter[field].has(t))) return false;
        if (tierFilter[field]?.size
            && !tierFilter[field].has(String(tierOf(field, e.name) || "0"))) return false;
        return true;
      });
      const addRow = document.createElement("div");
      addRow.className = "tsp-preset-add";
      const nameInput = document.createElement("input");
      nameInput.placeholder = "Preset name";
      const textInput = document.createElement("input");
      textInput.placeholder = "Preset text ({a|b|c} allowed)";
      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.textContent = "+ Add";
      const submit = async () => {
        const name = nameInput.value.trim();
        const text = textInput.value.trim();
        if (!name || !text) return;
        addBtn.disabled = true;
        try {
          const response = await fetch(PRESET_LIBRARY_URL, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ field, name, text }),
          });
          const payload = await response.json();
          if (!response.ok) throw new Error(payload.error || "add failed");
          presets.push({ name: payload.name, text });
          presetMeta = presetMeta || {};
          presetMeta[field] = presetMeta[field] || {};
          if (payload.meta && Object.keys(payload.meta).length) {
            presetMeta[field][payload.name] = payload.meta;
          }
          nameInput.value = "";
          textInput.value = "";
          sync();
          render();
        } catch (error) {
          alert(`TextSepPrompt: ${error.message}`);
        } finally {
          addBtn.disabled = false;
        }
      };
      addBtn.onclick = submit;
      for (const input of [nameInput, textInput]) {
        input.onkeydown = (event) => {
          if (event.key === "Enter") { event.preventDefault(); submit(); }
          event.stopPropagation();
        };
      }
      addRow.append(nameInput, textInput, addBtn);
      details.appendChild(addRow);
      for (const entry of shown) {
        const row = document.createElement("div");
        row.className = `tsp-preset-row${chosen[entry.name] ? " enabled" : ""}`;
        const tags = tagData?.[field]?.[entry.name] || [];
        if (selectedTags.size && tags.length) {
          const shared = tags.filter((tag) => selectedTags.has(tag));
          row.classList.add(shared.length ? "tsp-tag-match" : "tsp-tag-miss");
        } else if (selectedTags.size) {
          row.classList.add("tsp-tag-none");
        }
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.checked = !!chosen[entry.name];
        checkbox.onchange = () => {
          state[field] = { ...chosen, [entry.name]: checkbox.checked };
          sync();
          render();
        };
        const name = document.createElement("label");
        name.textContent = entry.name;
        const metaInfo = metaSummary(field, entry);
        name.title = [entry.text, tags.length ? `tags: ${tags.join(", ")}` : "tags: (none)",
                      metaInfo ? `meta: ${metaInfo}` : ""].filter(Boolean).join("\n\n");
        if (field === "character") {
          const badge = document.createElement("span");
          const charValue = entry.value || "Free";
          badge.className = "tsp-preset-value";
          badge.dataset.value = charValue;
          badge.textContent = charValue;
          badge.title = `Monetization tier: ${charValue} — click to switch Free → Plus → Star`;
          badge.style.cursor = "pointer";
          badge.onclick = async (event) => {
            event.preventDefault();
            event.stopPropagation();
            const order = ["Free", "Plus", "Star"];
            const next = order[(order.indexOf(charValue) + 1) % order.length];
            try {
              const response = await fetch("/textsepprompt/value/set", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ name: entry.name, value: next }),
              });
              const payload = await response.json();
              if (!response.ok) throw new Error(payload.error || "value update failed");
              entry.value = payload.value;
              render();
            } catch (error) {
              alert(`TextSepPrompt: ${error.message}`);
            }
          };
          row.append(badge);
        }
        let tierBadge = null;
        if (TIER_FIELDS.has(field)) {
          const tier = tierOf(field, entry.name);
          tierBadge = document.createElement("span");
          tierBadge.className = "tsp-preset-tier";
          tierBadge.dataset.tier = String(tier);
          tierBadge.textContent = tier ? `T${tier}` : "T?";
          tierBadge.title = "Status tier: click to cycle T? → T1 → T2 → T3 → T?";
          tierBadge.onclick = async (event) => {
            event.preventDefault();
            event.stopPropagation();
            const next = tier >= 3 ? null : tier + 1;
            try {
              const response = await fetch("/textsepprompt/tiers/set", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ field, name: entry.name, tier: next }),
              });
              const payload = await response.json();
              if (!response.ok) throw new Error(payload.error || "tier update failed");
              const fieldTiers = statusTiers[field] || (statusTiers[field] = {});
              if (payload.tier) fieldTiers[entry.name] = payload.tier;
              else delete fieldTiers[entry.name];
              render();
            } catch (error) {
              alert(`TextSepPrompt: ${error.message}`);
            }
          };
        }
        const text = document.createElement("span");
        text.className = "tsp-preset-text";
        text.textContent = entry.text.length > 160 ? entry.text.slice(0, 160).trimEnd() + "…" : entry.text;
        if (tags.length) text.title = `tags: ${tags.join(", ")} — click to edit tags`;
        else text.title = "no tags yet — click to add tags manually";
        text.style.cursor = "pointer";
        text.onclick = () => openTagEditor(field, entry);
        const actions = document.createElement("span");
        actions.className = "tsp-preset-actions";
        const edit = document.createElement("button");
        edit.type = "button";
        edit.className = "tsp-preset-action";
        edit.textContent = "✎";
        edit.title = "Edit preset name and text";
        edit.onclick = (event) => {
          event.preventDefault();
          event.stopPropagation();
          openPresetEditor(field, entry);
        };
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "tsp-preset-action danger";
        remove.textContent = "✕";
        remove.title = "Delete preset";
        remove.onclick = async (event) => {
          event.preventDefault();
          event.stopPropagation();
          if (!confirm(`Delete preset «${entry.name}»?`)) return;
          remove.disabled = true;
          try {
            const response = await fetch(`${PRESET_LIBRARY_URL}/delete`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ field, name: entry.name }),
            });
            const payload = await response.json();
            if (!response.ok) throw new Error(payload.error || "delete failed");
            const index = presets.indexOf(entry);
            if (index >= 0) presets.splice(index, 1);
            if (tagData?.[field]) delete tagData[field][entry.name];
            if (state[field] && typeof state[field] === "object") delete state[field][entry.name];
            updateOwnerReferences(field, entry.name, null);
            updateTierReferences(field, entry.name, null);
            updateMetaReferences(field, entry.name, null);
            sync();
            render();
          } catch (error) {
            remove.disabled = false;
            alert(`TextSepPrompt: ${error.message}`);
          }
        };
        let metaBtn = null;
        if (META_SCHEMA[field]) {
          metaBtn = document.createElement("button");
          metaBtn.type = "button";
          metaBtn.className = "tsp-preset-action";
          metaBtn.textContent = "⚙";
          metaBtn.title = `Edit metadata${metaInfo ? `: ${metaInfo}` : ""}`;
          metaBtn.onclick = (event) => {
            event.preventDefault();
            event.stopPropagation();
            openMetaEditor(field, entry);
          };
        }
        actions.append(edit, remove);
        if (metaBtn) actions.insertBefore(metaBtn, edit);
        row.append(checkbox, name, text, actions);
        if (tierBadge) row.insertBefore(tierBadge, text);
        details.appendChild(row);
      }
      scroll.appendChild(details);
    }
    container.append(modeSwitch, toolbar, mixPanel, scroll);
    this.setDirtyCanvas?.(true, true);
  };

  loadPresetLibrary()
    .then((loaded) => {
      fields = loaded || {};
      if (stateWidget && !isPresetStateValue(stateWidget.value)) {
        stateWidget.value = isPresetStateValue(this.properties?.preset_state)
          ? this.properties.preset_state : "{}";
        state = parsePresetState(stateWidget.value);
      }
      return loadSavedPromptLibrary().then((items) => {
        savedPrompts = items;
        render();
        loadTags();
      });
    })
    .catch((error) => {
      container.textContent = `Presets unavailable: ${error.message}`;
      console.error("[TextSepPrompt]", error);
    });
}

app.registerExtension({
  name: "TextSepPrompt.visibility",
  beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== NODE) return;

    const onNodeCreated = nodeType.prototype.onNodeCreated;
    nodeType.prototype.onNodeCreated = function () {
      const r = onNodeCreated?.apply(this, arguments);
      setTimeout(() => {
        installPresetPicker.call(this);
        installBatchMap.call(this);
        const loraWidget = widgetByName(this, "lora_state");
        if (loraWidget) hideWidget(loraWidget);
        updateLoraState(this);
        if (widgetByName(this, "batch_mode")?.value) renumberBatchFields(this, true);
        syncWidgetVisibility(this);
      }, 0);
      return r;
    };

    const onConfigure = nodeType.prototype.onConfigure;
    nodeType.prototype.onConfigure = function (serialized) {
      const r = onConfigure?.apply(this, arguments);
      // ComfyUI's positional widgets_values shifts when INPUT_TYPES changes.
      // Prefer the name-keyed snapshot (and legacy properties fallback) before
      // the preset picker captures its state or execution reads the widgets.
      restoreNamedWidgetValues(this, serialized);
      setTimeout(() => {
        installPresetPicker.call(this);
        installBatchMap.call(this);
        const loraWidget = widgetByName(this, "lora_state");
        if (loraWidget) hideWidget(loraWidget);
        updateLoraState(this);
        if (widgetByName(this, "batch_mode")?.value) renumberBatchFields(this, true);
        syncWidgetVisibility(this);
      }, 0);
      return r;
    };

    const onConnectionsChange = nodeType.prototype.onConnectionsChange;
    nodeType.prototype.onConnectionsChange = function (...args) {
      const r = onConnectionsChange?.apply(this, args);
      updateLoraState(this);
      return r;
    };

    const loadedGraphNode = nodeType.prototype.loadedGraphNode;
    nodeType.prototype.loadedGraphNode = function () {
      const r = loadedGraphNode?.apply(this, arguments);
      installPresetPicker.call(this);
      installBatchMap.call(this);
      return r;
    };

    const onWidgetChanged = nodeType.prototype.onWidgetChanged;
    nodeType.prototype.onWidgetChanged = function (name, value, oldValue, widget) {
      const r = onWidgetChanged?.apply(this, arguments);
      if (Object.prototype.hasOwnProperty.call(VISIBILITY, name) || name === "library_mode") {
        syncWidgetVisibility(this);
      }
      if (BATCH_FIELDS.some(([field]) => name === field || name === `use_${field}`)
          || name === "batch_mode" || name === "max_batches" || name === "partner_scene") {
        this._tspClearContentLevels?.();
        this._tspUpdateBatchMap?.();
        this._tspUpdateContentMix?.();
        if (Object.prototype.hasOwnProperty.call(VISIBILITY, name)) {
          // Toggling a use_* switch changes which fields participate in the map.
          setTimeout(() => this._tspUpdateBatchMap?.(), 0);
        }
      }
      return r;
    };
  },
});
