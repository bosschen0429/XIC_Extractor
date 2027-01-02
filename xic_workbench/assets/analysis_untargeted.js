import { deltaMassEditor, ionProblem, newIon, showIonProblem } from "./analysis_delta_mass.js";
import { refreshFolder, sampleMetadata } from "./analysis_samples.js";
import { bindSettingsSave, blockedStart, markUnfinished, dirty } from "./analysis_setup.js";
import { methodPicture } from "./method_picture.js";
import { methodCondition, operator, operatorChoice, operatorNote } from "./workspace_condition.js";
import {
  analysis,
  setImporting,
  setMethod,
  state,
  updateUntargetedSettings,
} from "./analysis_state.js";
import {
  $,
  act,
  bindAction,
  bindJobButton,
  api,
  bindListUpload,
  button,
  done,
  el,
  field,
  focusField,
  isBusy,
  latestOnly,
  lock,
  pathFields,
  readListFile,
  pickPath,
  shareRawDir,
  bindDraft,
} from "./analysis_ui.js";

let methodDraft = null;
let editorSession = null;
let lastMethod, methodTop = 0;
const newMethodLoad = latestOnly();
const newIstdRead = latestOnly();
const methodInput = key => [...$("u-preset").querySelectorAll("input")].find(input => input.value === key);
const chosenMethod = () => $("u-preset").querySelector("input:checked");
export function chooseMethod(key) {
  methodInput(key).checked = true;
}
export function addMethodChoice({ key, title, note, evidence }) {
  const choice = el("label", undefined, "method-choice");
  const input = el("input");
  input.type = "radio";
  input.name = "u-preset";
  input.value = key;
  input.dataset.analysisIdle = "";
  const pictures = el("span", undefined, "method-pictures");
  pictures.append(...[...new Set(evidence)].flatMap(methodPicture));
  const name = el("strong", title), detail = el("small", note);
  choice.dataset.hint = [title, note].filter(Boolean).join("\n");
  choice.append(input, pictures, name, detail);
  methodInput(key)?.closest("label").remove();
  $("method-new").before(choice);
}
function tuningOverrides() {
  const overrides = {};
  for (const control of state.method?.tuning_controls || []) {
    const input = $(`tune-${control.key}`);
    if (
      ["rt_min", "rt_max"].includes(control.key) &&
      (!$("u-rt-crop").checked || input.value.trim() === "")
    )
      continue;
    if (input.closest(".field")?.hidden) continue;
    overrides[control.key] =
      input.type === "number" ? Number(input.value) / (control.scale ?? 1) : input.value;
  }
  return overrides;
}
function applyTuning(draft) {
  delete draft.overrides.rt_min;
  delete draft.overrides.rt_max;
  const tuning = tuningOverrides();
  if (draft.tags.some(isPattern)) {
    for (const key of ["rt_min", "rt_max"])
      if (key in tuning) draft.overrides[key] = tuning[key];
    return draft;
  }
  for (const group of state.config.evidence_methods) {
    if (!draft.tags.some(t => t.strategy === group.strategy))
      for (const p of group.parameters) delete tuning[p.key];
  }
  Object.assign(draft.overrides, tuning);
  return draft;
}
function methodSnapshot() {
  return applyTuning(structuredClone(state.method.draft));
}
function untargetedValues() {
  const values = {
    preset: state.method?.key || chosenMethod()?.value,
    sequence_source: $("sequence-source").value,
  };
  for (const [key] of pathFields) values[key] = $(`u-${key}`).value;
  values.targets_csv = state.method?.uses_istd ? $("u-targets_csv").value : "";
  if (state.method) values.preset_snapshot = methodSnapshot();
  return values;
}
async function saveUntargeted() {
  const receipt = await api("/api/untargeted/save", untargetedValues());
  return receipt.message;
}
export async function loadMethod(
  preset,
  { overrides = {}, choice = preset, imported = false } = {},
) {
  const signal = newMethodLoad();
  let data;
  try {
    data = await api("/api/method", { preset }, signal);
  } catch (error) {
    if (state.method && !signal.aborted) chooseMethod(state.method.key);
    throw error;
  }
  await applyMethodDetails(
    imported ? { ...data, path: preset } : data,
    choice,
    overrides,
  );
}
async function applyMethodDetails(data, preset, overrides = {}) {
  const previousDraft = state.method?.path;
  if (previousDraft && previousDraft !== preset) methodInput(previousDraft)?.closest("label").remove();
  setMethod(data, preset);
  if (data.path || !methodInput(preset))
    addMethodChoice({
      key: preset, title: data.preset.name, note: "自訂",
      evidence: data.draft.tags.filter(t => t.enabled !== false).map(t => t.strategy),
    });
  chooseMethod(preset);
  const tuning = $("method-tuning");
  tuning.replaceChildren();
  const cropFields = el("div", undefined, "settings-grid span-all");
  cropFields.id = "method-rt-crop-fields";
  let hasCrop = false;
  for (const control of data.tuning_controls) {
    const value = Object.hasOwn(overrides, control.key)
      ? overrides[control.key]
      : data.effective_values[control.key];
    const node = field(control, control.scale ? value * control.scale : value, "tune-");
    if (["rt_min", "rt_max"].includes(control.key)) {
      hasCrop ||= value !== null && value !== undefined && value !== "";
      const input = node.querySelector("input");
      input.dataset.rtBound = "true";
      input.placeholder =
        control.key === "rt_min"
          ? "RAW 採集起點（自動）"
          : "RAW 採集終點（自動）";
      cropFields.append(node);
    } else {
      node.classList.toggle("in-card", state.config.evidence_methods.some(m => m.parameters.some(p => p.key === control.key)));
      tuning.append(node);
    }
  }
  const cropLabel = el("label", undefined, "field checkbox span-all");
  const crop = el("input");
  crop.type = "checkbox";
  crop.id = "u-rt-crop";
  crop.dataset.analysisIdle = "";
  crop.checked = hasCrop;
  cropLabel.append(crop, el("span", "限制分析 RT 範圍"));
  cropFields.hidden = !hasCrop;
  crop.addEventListener("change", () => {
    cropFields.hidden = !crop.checked;
    lock();
  });
  if (cropFields.childElementCount)
    tuning.append(cropLabel, cropFields);
  lock();
  updateMethodPreview();
  if (state.booted) await act(reloadIstd);
}
function updateMethodPreview() {
  if (!state.method) return;
  const preview = state.method.preview;
  const named = chosenMethod()?.closest("label").textContent || "";
  const [only, ...others] = preview.specificity.observations.flatMap(({ targets }) => targets);
  const chips = others.length || !named.includes(String(only.value))
    ? methodCondition([preview.specificity]) : [];
  const crop = $("u-rt-crop")?.checked;
  const lower = crop ? $("tune-rt_min")?.value.trim() : "";
  const upper = crop ? $("tune-rt_max")?.value.trim() : "";
  if (lower || upper) {
    const range = button(`RT ${lower || "RAW 起點"}–${upper || "RAW 終點"} min`, () => {
      openMethodEditor(methodSnapshot());
      editorSession.fromRange = true;
      $("method-tuning-card").open = true;
      $("tune-rt_min").focus();
    }, "chip", "edit");
    range.dataset.analysisIdle = "";
    range.disabled = isBusy();
    range.dataset.hint = "調整 RT 範圍";
    chips.push(range);
  }
  $("method-preview").replaceChildren(...chips);
  markUnfinished("untargeted");
}

const GROUP_THRESHOLDS = [
  ["mz_tolerance_ppm", "m/z 容差（ppm）"],
  ["min_coelution", "最低共沖提重疊度"],
];
const GROUP_ONLY_KEYS = new Set([
  "method_label",
  "ms2_combine_mode",
  "positions",
  "charges",
  ...GROUP_THRESHOLDS.map(([key]) => key),
]);
const DEFAULT_GROUP_OVERRIDES = {
  mz_tolerance_ppm: 5,
  min_coelution: 0.83,
  charges: [1],
  positions: [],
};
let methodAdvancedOpen = false;
const patternMethods = () => state.config.evidence_methods.filter(m => m.subject === "ion_group");
const isPattern = tag => patternMethods().some(m => m.strategy === tag.strategy);
function defaultPattern(def) {
  return { name: def.kind, pattern_id: def.strategy, strategy: def.strategy };
}
function parameterSettings(def, overrides) {
  return {...def, values: Object.fromEntries(def.parameters.map(p => [p.key, overrides[p.key] ?? p.default]))};
}
function editorFromDraft(draft) {
  const overrides = draft.overrides || {};
  const groupTag = draft.tags.find(isPattern);
  const groups = state.config.evidence_methods.filter(m => m.subject === "peak").map(def => {
    const tags = draft.tags.filter(t => t.strategy === def.strategy && t.enabled !== false);
    const defaults = def.defaults.length ? structuredClone(def.defaults) : [{name: "", [def.field]: null}];
    const activation = tags[0]?.activation ?? overrides[def.activationOption] ??
      (draft === NEW_METHOD ? def.newSource : def.defaultSource);
    return {...parameterSettings(def, overrides), on: tags.length > 0, activation,
      mode: overrides[def.combineOption] ?? "union",
      entries: tags.length ? tags.map(t => ({...t})) : defaults};
  });
  const editor = {
    source: draft,
    name: draft.name,
    combine: (groupTag ? overrides.ms2_combine_mode : draft.combine_mode) === "union" ? "any" : "all",
    groups,
    groupOn: Boolean(groupTag),
    quantifier: overrides.quantifier ?? "reference",
    groupTag: groupTag ? {...groupTag} : defaultPattern(patternMethods()[0]),
    base: null,
    ions: [],
    charges: [1],
    thresholds: {},
  };
  editor.pattern = parameterSettings(patternMethods().find(m => m.strategy === editor.groupTag.strategy), overrides);
  if (groupTag) loadIonGroup(editor, overrides);
  return editor;
}
function loadIonGroup(editor, overrides) {
  const positions = [...(overrides.positions || [])].sort(
    (a, b) => a.delta_da - b.delta_da,
  );
  const [base, ...rest] = positions;
  editor.base = base
    ? { ...base }
    : { label: "base", delta_da: 0, ratio_min: 1, ratio_max: 1 };
  editor.ions = rest.map((position) => ({
    label: position.label,
    offset_mz: position.delta_da,
    ratio_min: position.ratio_min,
    ratio_max: position.ratio_max,
  }));
  editor.charges =
    Array.isArray(overrides.charges) && overrides.charges.length
      ? [...overrides.charges]
      : [1];
  editor.thresholds = Object.fromEntries(
    GROUP_THRESHOLDS.map(([key]) => [key, overrides[key] ?? null]),
  );
}
function editorTags(editor) {
  return [
    ...(editor.groupOn
      ? [
          {
            enabled: true,
            strategy: editor.groupTag.strategy,
            name: editor.groupTag.name,
            pattern_id: editor.groupTag.pattern_id,
          },
        ]
      : []),
    ...enabledGroups(editor).flatMap(group =>
      group.entries.map(entry => ({
        enabled: true,
        strategy: group.strategy,
        name: entry.name,
        [group.field]: entry[group.field],
        ...(!group.activationOption ? {activation: group.activation} : {}),
      })),
    ),
  ];
}
function editorDraft(editor) {
  const source = editor.source;
  const tags = editorTags(editor);
  let overrides;
  if (editor.groupOn) {
    const ions = [...editor.ions].sort((a, b) => a.offset_mz - b.offset_mz);
    const kept = Object.fromEntries(
      Object.entries(source.overrides || {}).filter(([key]) =>
        state.config.shared_ms2_fields.includes(key) || ["mass_recalibration", "method_label", "rt_min", "rt_max"].includes(key)),
    );
    const hadGroup = source.tags.some(isPattern);
    overrides = {
      ...(hadGroup ? {} : { mass_recalibration: "easy_ic_restore" }),
      ...kept,
      ...editor.pattern.values,
      charges: [...editor.charges].sort((a, b) => a - b),
      ...(editor.pattern.massOffsets ? {positions: [
        {
          label: editor.base.label,
          delta_da: 0.0,
          ratio_min: editor.base.ratio_min,
          ratio_max: editor.base.ratio_max,
        },
        ...ions.map((ion) => ({
          label: ion.label,
          delta_da: ion.offset_mz,
          ratio_min: ion.ratio_min,
          ratio_max: ion.ratio_max,
        })),
      ]} : {}),
      ...Object.fromEntries(
        Object.entries(editor.thresholds).filter(([, value]) => value !== null),
      ),
    };
  } else {
    overrides = Object.fromEntries(
      Object.entries(source.overrides || {}).filter(
        ([key]) =>
          !GROUP_ONLY_KEYS.has(key) &&
          !patternMethods().some(m => m.parameters.some(p => p.key === key)) &&
          !editor.groups.some(g => g.activationOption === key || g.combineOption === key || g.parameters.some(p => p.key === key)),
      ),
    );
  }
  if (editor.quantifier === "reference") delete overrides.quantifier;
  else overrides.quantifier = editor.quantifier;
  const active = enabledGroups(editor);
  if (editor.groupOn && tags.length > 2)
    overrides.ms2_combine_mode = editor.combine === "any" ? "union" : "intersection";
  for (const group of active) {
    if (group.activationOption && group.activation !== "any")
      overrides[group.activationOption] = group.activation;
    Object.assign(overrides, group.values);
    if (group.combineOption && active.length > 1 && group.entries.length > 1)
      overrides[group.combineOption] = group.mode;
  }
  return {
    name: editor.name,
    description: source.description || "Workbench 建立的方法",
    tags,
    combine_mode:
      tags.length < 2
        ? "single"
        : !editor.groupOn && ((active.length === 1 && active[0].alternatives) || editor.combine === "any")
          ? "union"
          : "intersection",
    overrides,
    alignment_overrides: source.alignment_overrides || {},
    source: source.source || "workbench:draft",
  };
}
function editorError(editor) {
  if (!editor.name.trim()) {
    $("method-name").focus();
    return "請輸入方法名稱。";
  }
  const active = enabledGroups(editor);
  if (!active.length && !editor.groupOn) return "請至少啟用一個條件。";
  for (const group of active) {
    const body = $(`method-${group.kind.toLowerCase()}-body`);
    if (!group.entries.length) {
      body.querySelector(".target-add").focus();
      return `請至少新增一個${group.title}。`;
    }
    for (const [index, entry] of group.entries.entries()) {
      const needsName = !entry.name.trim();
      if (!needsName && entry[group.field] > 0) continue;
      const chip = body.querySelectorAll(".target-entry")[index];
      chip.querySelector(needsName ? ".target-name" : "input[type=number]").focus();
      const item = `第 ${index + 1} 個${group.title}`;
      return needsName ? `請填寫${item}的名稱。` : `請為${item}輸入大於 0 的數值（${group.unit}）。`;
    }
  }
  for (const group of editor.groupOn ? [...active, editor.pattern] : active) {
    for (const p of group.parameters) {
      const v = group.values[p.key];
      if (!Number.isFinite(v) || v <= p.minimum || (p.maximum != null && v > p.maximum)) {
        const field = $("method-" + p.key);
        const limits = field?.closest("details");
        if (limits) limits.open = true;
        field?.focus();
        return p.label + " 需大於 " + p.minimum * p.scale + (p.maximum == null ? "" : " 且不超過 " + p.maximum * p.scale) + "。";
      }
    }
  }
  if (editor.groupOn) {
    const label = patternMethods().find(m => m.strategy === editor.groupTag.strategy).kind;
    if (!editor.charges.length) {
      $("method-dm-settings").querySelector(".method-charge-option input").focus();
      return label + "：請至少選擇一個搜尋電荷。";
    }
    if (!editor.pattern.massOffsets) return "";
    if (!editor.ions.length) {
      $("method-dm-body").querySelector("details").open = true;
      $("method-dm-body").querySelector(".delta-add").focus();
      return label + "：請至少加入一個伴隨離子。";
    }
  }
  return "";
}
const NEW_METHOD = {
  name: "新方法",
  description: "",
  combine_mode: "single",
  get tags() {
    const def = state.config.evidence_methods.find(m => m.initial);
    return [{ enabled: true, strategy: def.strategy, ...def.defaults[0] }];
  },
  overrides: {},
};
const enabledGroups = editor => editor.groups.filter(group => group.on);
function renderEvidence() {
  const active = enabledGroups(methodDraft);
  const [first, ...rest] = methodDraft.groups.map(renderIonCard);
  const join = el("div", undefined, "method-join");
  if (active.length > 1)
    join.append(operatorChoice("method-combine", "MS2 條件的關係", methodDraft.combine,
      mode => (methodDraft.combine = mode)));
  $("method-evidence").replaceChildren(first, join, ...rest);
  const group = $("method-group-join");
  group.hidden = !(methodDraft.groupOn && active.length);
  group.replaceChildren(operator("all"), "其中至少一個離子要符合上面的 MS2 條件");
}
const soleGroup = () => enabledGroups(methodDraft).length < 2;
function entriesMode(group) {
  if (group.alternatives) return "any";
  return soleGroup() ? methodDraft.combine : group.mode === "union" ? "any" : "all";
}
function entriesChoice(group) {
  if (group.entries.length < 2 || group.alternatives || !(soleGroup() || group.combineOption)) return [];
  const id = "method-" + group.kind.toLowerCase() + "Mode";
  return [operatorChoice(id, "多個 " + group.kind + " 條件的關係", entriesMode(group), mode => {
    if (soleGroup()) methodDraft.combine = mode;
    else group.mode = mode === "any" ? "union" : "intersection";
    renderMethodEditor();
    $(id).querySelector(":checked").focus();
  })];
}
function settingField(label, control, kind = "") {
  const field = el("label", label.replace(kind + " ", ""), "evidence-setting");
  control.setAttribute("aria-label", label);
  field.append(control);
  return field;
}
function methodSelect(label, key, options, model = methodDraft, property = key, kind = "") {
  const select = el("select");
  select.id = "method-" + key;
  for (const [value, text] of options) select.add(new Option(text, value));
  select.value = model[property];
  select.onchange = () => {
    model[property] = select.value;
  };
  return settingField(label, select, kind);
}
function parameterInput(group, p) {
  const input = el("input");
  input.type = "number";
  input.step = "any";
  input.id = "method-" + p.key;
  const tuned = !methodDraft.groupOn && p.advanced && $("tune-" + p.key);
  if (tuned) {
    input.min = tuned.min;
    input.max = tuned.max;
    input.required = true;
  }
  input.value = tuned ? tuned.value : group.values[p.key] * p.scale;
  input.oninput = () => {
    if (tuned) tuned.value = input.value;
    else group.values[p.key] = input.valueAsNumber / p.scale;
  };
  return settingField(p.label, input, group.kind);
}
function massChoices(group, values) {
  const { entries, field, unit } = group;
  const row = el("div", undefined, "mass-choices");
  row.setAttribute("role", "group");
  row.setAttribute("aria-label", "常用" + group.title);
  row.append(el("span", group.kind === "NL" ? "丟失質量 · Da" : "碎片位置 · m/z", "subtle"));
  const track = el("div", undefined, "mass-track");
  const start = values[0][field], span = values.at(-1)[field] - start;
  for (const [index, item] of values.entries()) {
    const mass = item[field];
    const match = () => entries.findIndex(entry => Number(entry[field]) === mass);
    const pick = button("", () => {
      const existing = match();
      if (existing >= 0) {
        group.removed ??= new Map();
        group.removed.set(mass, { entry: entries[existing], existing });
        entries.splice(existing, 1);
      } else {
        const old = group.removed?.get(mass);
        const entry = old?.entry || group.defaults.find(d => d[field] === mass) || item;
        entries.splice(old?.existing ?? entries.length, 0, { ...entry });
      }
      renderMethodEditor();
      $(`method-${group.kind.toLowerCase()}-body`).previousElementSibling
        .querySelectorAll("button")[index].focus({ preventScroll: true });
    });
    pick.style.left = (span ? (mass - start) / span * 100 : 50) + "%";
    pick.append(el("strong", item.name), el("span", String(Number(mass.toFixed(6)))));
    pick.dataset.hint = `點選以加入或移除 ${item.name} · ${mass} ${unit}`;
    pick.setAttribute("aria-pressed", String(match() >= 0));
    track.append(pick);
  }
  row.append(track);
  return row;
}

function knownMasses(group) {
  const field = group.field;
  const values = group.suggestions
    ? Array.from($(group.suggestions).options, item => ({ name: item.label, [field]: Number(item.value) }))
    : [...group.defaults];
  return values.sort((a, b) => a[field] - b[field]);
}

function renderIonCard(group) {
  const {kind, title, unit, entries, field: key} = group;
  const card = el("section", undefined, "evidence-card");
  const toggle = el("label", undefined, "evidence-toggle");
  const input = el("input");
  input.type = "checkbox";
  input.id = "method-" + kind.toLowerCase() + "-on";
  input.checked = group.on;
  input.onchange = () => {
    const active = enabledGroups(methodDraft);
    const other = active.find(g => g !== group && g.combineOption);
    if (other?.entries.length > 1) {
      if (input.checked && active.length === 1)
        other.mode = methodDraft.combine === "any" ? "union" : "intersection";
      if (!input.checked && active.length === 2)
        methodDraft.combine = other.mode === "union" ? "any" : "all";
    }
    group.on = input.checked;
    renderMethodEditor();
    $(input.id).focus();
  };
  toggle.append(input, ...methodPicture(group.strategy), el("strong", kind === title ? title : kind + " " + title));
  if (group.hint) toggle.append(el("span", group.hint, "subtle"));
  const head = el("div", undefined, "evidence-head");
  head.append(toggle);
  card.append(head);
  card.classList.toggle("is-off", !group.on);
  if (!group.on) return card;
  const settings = el("div", undefined, "evidence-settings");
  const options = [["CID", "CID"], ["HCD", "HCD"], ["CID+HCD", "CID + HCD"]];
  if (group.allowUnmarked) options.push(["any", "全部"]);
  head.append(methodSelect(kind + " 來源", kind.toLowerCase() + "Activation", options, group, "activation", kind));
  const details = el("details", undefined, "mass-limits");
  const summary = el("summary");
  details.id = "method-" + kind.toLowerCase() + "-limits";
  details.open = Boolean(group.openLimits);
  details.ontoggle = () => { if (details.isConnected) group.openLimits = details.open; };
  settings.append(...group.parameters.map(p => parameterInput(group, p)));
  const describe = () => {
    const custom = group.parameters.some(p => settings.querySelector(`#method-${p.key}`).valueAsNumber !== p.default * p.scale);
    summary.textContent = "容差與強度" + (custom ? " · 已自訂" : "");
  };
  settings.oninput = describe;
  details.append(summary, settings);
  const presets = knownMasses(group);
  if (presets.length) {
    head.append(details);
    card.append(massChoices(group, presets));
  } else head.append(settings);
  const targets = el("div", undefined, "evidence-targets");
  targets.id = "method-" + kind.toLowerCase() + "-body";
  const custom = entries.some(entry =>
    !presets.some(item => item[key] === entry[key]) || !entry.name.trim());
  const editing = group.editEntries || custom || !presets.length;
  entries.forEach((entry, index) => {
    const term = el("span", undefined, "target-term");
    const chip = el("span", undefined, "target-entry");
    const name = el("input", undefined, "target-name");
    name.value = entry.name;
    name.placeholder = "名稱";
    const item = `第 ${index + 1} 個${title}`;
    name.setAttribute("aria-label", `${item}的名稱`);
    name.oninput = () => (entry.name = name.value);
    const value = el("input");
    value.type = "number";
    value.step = "any";
    value.value = entry[key] == null ? "" : Number(entry[key].toPrecision(9));
    if (group.suggestions) value.setAttribute("list", group.suggestions);
    value.setAttribute("aria-label", `${item}（${unit}）`);
    value.oninput = () => {
      entry[key] = Number(value.value);
      if (presets.length) card.querySelector(".mass-choices").replaceWith(massChoices(group, presets));
    };
    const remove = button("", () => {
      entries.splice(index, 1);
      renderMethodEditor();
      const body = $(targets.id);
      const left = body.querySelectorAll(".target-entry .icon-button");
      (left[Math.min(index, left.length - 1)] ?? body.querySelector(".target-add")).focus();
    }, "icon-button", "x");
    remove.setAttribute("aria-label", `移除${item}`);
    chip.append(name, value, el("span", unit, "subtle"), remove);
    if (index) term.append(operator(entriesMode(group)));
    term.append(chip);
    term.hidden = !editing;
    targets.append(term);
  });
  const add = button("＋ " + title, () => {
    group.editEntries = true;
    entries.push({ name: "", [key]: null });
    renderMethodEditor();
    $(targets.id).querySelector(".target-term:last-of-type input").focus();
  });
  add.classList.add("target-add");
  if (presets.length && !custom && entries.length) {
    const edit = button(editing ? "收起數值" : "編輯名稱與數值", () => {
      group.editEntries = !editing;
      renderMethodEditor();
      $(targets.id).querySelector(".mass-edit").focus();
    }, "text-button mass-edit");
    targets.append(edit);
  }
  targets.append(add, ...entriesChoice(group));
  if (entries.length > 1 && !editing && group.alternatives)
    targets.append(el("span", "任一符合即可", "subtle"));
  card.append(targets);
  describe();
  return card;
}
function renderQuantification() {
  const draft = methodDraft;
  const options = [["reference", draft.groupOn ? "基準離子" : "單一離子"]];
  if (draft.groupOn && draft.pattern.massOffsets) {
    if (draft.quantifier === draft.base.label) draft.quantifier = "reference";
    draft.ions.forEach((ion, i) => {
      if (ion.label && ion.offset_mz !== null)
        options.push([ion.label, `伴隨 ${i + 1}（Δ ${formatMassDelta(ion.offset_mz)} Da）`]);
    });
  }
  if (draft.groupOn && !draft.pattern.massOffsets) {
    const reference = draft.pattern.reference;
    if (reference && reference !== "reference") options[0][1] += "（" + reference + "）";
    if (draft.quantifier === reference) draft.quantifier = "reference";
    for (const label of draft.pattern.members)
      if (label !== reference) options.push([label, label]);
  }
  options.push(["none", "只檢閱，不定量"]);
  if (!options.some(([key]) => key === draft.quantifier))
    options.push([draft.quantifier, draft.quantifier + "（已移除，請重選）"]);
  const field = methodSelect("定量離子", "quantifier", options);
  if (draft.groupOn && draft.pattern.massOffsets)
    field.querySelector("select").addEventListener("change", () => {
      renderGroupCard();
      $("method-quantifier").focus({ preventScroll: true });
    });
  $("method-quantification").replaceChildren(field);
}
function renderGroupCard() {
  renderQuantification();
  const body = $("method-dm-body"), settings = $("method-dm-settings");
  $("method-dm-card").classList.toggle("is-off", !methodDraft.groupOn);
  $("method-dm-picture").replaceChildren(...methodPicture(methodDraft.pattern.strategy));
  $("method-dm-on").parentElement.querySelector("strong").textContent = methodDraft.pattern.kind;
  body.hidden = !methodDraft.groupOn;
  if (!methodDraft.groupOn) {
    settings.replaceChildren();
    return body.replaceChildren();
  }
  const chargeRow = el("div", undefined, "method-charge-row");
  chargeRow.append(el("span", "搜尋電荷", "subtle"));
  const knownCharges = [...new Set([1, 2, 3, ...methodDraft.charges])].sort(
    (a, b) => a - b,
  );
  for (const charge of knownCharges) {
    const label = el("label", undefined, "method-charge-option");
    const input = el("input");
    input.type = "checkbox";
    input.value = charge;
    input.checked = methodDraft.charges.includes(charge);
    input.disabled = input.checked && methodDraft.charges.length === 1;
    input.setAttribute("aria-label", `搜尋電荷 ${charge}+`);
    input.onchange = () => {
      if (input.checked) {
        if (!methodDraft.charges.includes(charge))
          methodDraft.charges = [...methodDraft.charges, charge].sort(
            (a, b) => a - b,
          );
      } else {
        methodDraft.charges = methodDraft.charges.filter((z) => z !== charge);
      }
      renderGroupCard();
      settings.querySelector(`.method-charge-option input[value="${charge}"]`)?.focus({ preventScroll: true });
    };
    label.append(input, `${charge}+`);
    chargeRow.append(label);
  }
  const advanced = el("details", undefined, "method-advanced");
  advanced.open = methodAdvancedOpen || (methodDraft.pattern.massOffsets && !methodDraft.ions.length);
  advanced.addEventListener("toggle", () => {
    if (advanced.isConnected) methodAdvancedOpen = advanced.open;
  });
  advanced.append(el("summary", methodDraft.pattern.massOffsets ? "查看或調整方法條件" : "調整容差與共沖提門檻"));
  const grid = el("div", undefined, "method-advanced-grid");
  for (const [key, text] of GROUP_THRESHOLDS) {
    const label = el("label", text);
    const input = el("input");
    input.type = "number";
    input.step = "any";
    input.value = methodDraft.thresholds[key] ?? "";
    input.oninput = () => {
      methodDraft.thresholds[key] =
        input.value === "" ? null : Number(input.value);
    };
    label.append(input);
    grid.append(label);
  }
  advanced.append(grid);
  const editor = methodDraft.pattern.massOffsets ? [deltaMassEditor({
    ions: methodDraft.ions,
    base: "伴隨離子相對於最輕離子（基準）的質量差與強度比",
    baseMz: null,
    charges: methodDraft.charges,
    allowNegative: false,
    showShape: false,
    ratioRequired: true,
    details: advanced,
    quantifier: () => methodDraft.quantifier,
    renameQuantifier: label => { methodDraft.quantifier = label; },
    selectIon: (key, charge) => {
      methodDraft.quantifier = key;
      renderGroupCard();
      body.querySelector(`[aria-label^="${charge}+ "][aria-pressed=true]`)?.focus({ preventScroll: true });
    },
    onChange: renderQuantification,
  })] : [advanced];

  const patterns = patternMethods();
  const selector = patterns.length > 1 ? [
    methodSelect("MS1 方法", "pattern", patterns.map(m => [m.strategy, m.kind]), methodDraft.groupTag, "strategy")
  ] : [];
  if (selector.length) {
    const select = selector[0].querySelector("select");
    select.onchange = () => {
      methodDraft.pattern = parameterSettings(patterns.find(m => m.strategy === select.value), {});
      methodDraft.groupTag = defaultPattern(methodDraft.pattern);
      loadIonGroup(methodDraft, DEFAULT_GROUP_OVERRIDES);
      renderMethodEditor();
      $("method-pattern").focus();
    };
  }
  const parameters = methodDraft.pattern.parameters.map(p => parameterInput(methodDraft.pattern, p));
  settings.replaceChildren(...selector, ...parameters, chargeRow);
  body.replaceChildren(...editor, el("p", "離子組矩陣僅供檢閱，無法整理或做統計。", "subtle group-limit"));
}
const tuningInputs = () => [...$("method-tuning").querySelectorAll("input")];
function restoreTuning(saved) {
  for (const [input, value, checked] of saved) {
    input.value = value;
    input.checked = checked;
  }
  if ($("u-rt-crop")) $("u-rt-crop").dispatchEvent(new Event("change"));
  else lock();
}
function renderMethodEditor() {
  $("method-name").value = methodDraft.name;
  $("method-dm-on").checked = methodDraft.groupOn;
  $("method-error").hidden = true;
  $("method-tuning-card").hidden = !tuningInputs().length;
  for (const field of $("method-tuning").querySelectorAll(":scope > .field"))
    if (!field.querySelector("#u-rt-crop")) field.hidden = methodDraft.groupOn;
  renderEvidence();
  for (const group of methodDraft.groups) {
    for (const key of [...group.advancedFields, ...group.parameters.filter(p => p.advanced).map(p => p.key)]) {
      const field = $("tune-" + key)?.closest(".field");
      if (field) field.hidden = methodDraft.groupOn || !group.on;
    }
  }
  const product = $("tune-product_mz_tolerance_ppm")?.closest(".field");
  if (product) product.hidden = methodDraft.groupOn || !enabledGroups(methodDraft).some(g => g.compareProducts);
  renderGroupCard();
}
function openMethodEditor(draft) {
  const resume = draft !== NEW_METHOD && lastMethod === state.method;
  methodDraft = editorFromDraft(draft);
  if (!resume) {
    methodAdvancedOpen = false;
    methodTop = 0;
    $("method-tuning-card").open = Boolean($("u-rt-crop")?.checked);
  }
  renderMethodEditor();
  editorSession = {
    baseline: JSON.stringify(editorDraft(methodDraft)),
    method: draft === NEW_METHOD ? null : state.method,
    tuning: tuningInputs().map((input) => [input, input.value, input.checked]),
    applied: false,
  };
  $("method-editor").showModal();
  $("method-editor").querySelector(".dialog-body").scrollTop = methodTop;
}
function closeApplied(resume = true) {
  editorSession.applied = true;
  editorSession.method = resume ? state.method : null;
  $("method-editor").close();
  if (resume) done("方法已套用到這批。下次也要用，請按「儲存為預設」。");
}
async function saveMethod(apply) {
  $("method-error").hidden = true;
  methodDraft.name = $("method-name").value;
  const invalid = $("method-evidence").querySelector("input:invalid");
  if (invalid) {
    const limits = invalid.closest("details");
    if (limits) limits.open = true;
    invalid.reportValidity();
    return;
  }
  if (!$("method-tuning-card").hidden && !tuningInputs().every((input) => input.checkValidity())) {
    $("method-tuning-card").open = true;
    tuningInputs().every((input) => input.reportValidity());
    return;
  }
  const problem = editorError(methodDraft);
  if (problem) {
    $("method-error").hidden = false;
    $("method-error").textContent = problem;
    $("method-error").scrollIntoView({ block: "nearest" });
    return;
  }
  if (methodDraft.groupOn && methodDraft.pattern.massOffsets) {
    const issue = ionProblem(methodDraft.ions, { allowNegative: false, charges: methodDraft.charges });
    if (issue) return showIonProblem($("method-dm-body").querySelector(".delta-editor"), issue, true);
  }
  const draft = editorDraft(methodDraft);
  const signal = apply ? newMethodLoad() : undefined;
  if (apply && state.method) chooseMethod(state.method.key);
  if (apply && editorSession.method && JSON.stringify(draft) === editorSession.baseline) {
    updateMethodPreview();
    dirty("untargeted");
    closeApplied();
    return;
  }
  applyTuning(draft);
  const path = apply
    ? null
    : await pickPath(
        "save-method",
        `${state.config.config_dir}/my-method.toml`,
      );
  if (!apply && !path) return;
  try {
    if (apply) {
      const result = await api("/api/method", { draft }, signal);
      await applyMethodDetails(result, result.path);
      dirty("untargeted");
      closeApplied();
    } else {
      const result = await api("/api/method/save", { draft, path });
      done(`方法檔已另存：${result.path}`);
    }
  } catch (error) {
    if (signal?.aborted) return;
    $("method-error").hidden = false;
    $("method-error").textContent = error.message;
    $("method-error").scrollIntoView({ block: "nearest" });
  }
}
let importedIstd;
function renderIstd({selection, message = ""}) {
  const path = $("u-targets_csv").value;
  const example = path === state.config.targets_example;
  $("istd-use-example").hidden = example;
  $("istd-import-status").className = "";
  $("istd-import-status").textContent = message;
  $("istd-list-tools").hidden = !selection;
  const preview = $("istd-preview");
  preview.replaceChildren();
  const summary = $("istd-summary");
  if (!selection) {
    summary.textContent = "";
    return;
  }
  summary.textContent = [
    example ? "內建範例" : importedIstd?.path === path && importedIstd.name,
    `${selection.targets.length} 個適用`,
    selection.method_skipped.length && `${selection.method_skipped.length} 個不適用此方法`,
    !selection.targets.length && "本次不使用 ISTD 參考",
  ].filter(Boolean).join(" · ");
  summary.dataset.hint = selection.skipped_count ? `略過 ${selection.skipped_count} 個一般目標` : "";
  const table = el("table");
  const head = el("tr");
  head.append(
    el("th", "ISTD 名稱"),
    el("th", "m/z", "num"),
    el("th", "預期 RT (min)", "num"),
    el("th", "特異性 (NL / PI)"),
    el("th", "使用狀態"),
  );
  table.append(head);
  for (const [targets, status] of [
    [selection.targets, "適用"],
    [selection.method_skipped, "不適用此方法（略過）"],
  ]) {
    for (const target of targets) {
      const row = el("tr");
      row.append(
        el("td", target.label),
        el("td", target.mz, "num"),
        el("td", target.expected_rt_min, "num"),
        el("td", target.specificity),
        el("td", status),
      );
      table.append(row);
    }
  }
  preview.append(table);
}
export async function reloadIstd() {
  const method = state.method;
  const path = $("u-targets_csv").value;
  $("istd-setup").hidden = !method?.uses_istd;
  if (!method?.uses_istd) return;
  const signal = newIstdRead();
  const current = () =>
    !signal.aborted &&
    state.method === method &&
    $("u-targets_csv").value === path;
  renderIstd({message: "正在讀取清單…"});
  try {
    const result = await api(
      "/api/istd",
      { path, preset_snapshot: method.draft },
      signal,
    );
    if (current()) renderIstd(result);
  } catch (error) {
    if (!current()) return;
    $("istd-import-status").textContent = "無法讀取 ISTD 清單。請修正檔案，或清空路徑以停用 ISTD。";
    $("istd-import-status").className = "error";
    throw error;
  }
}
async function importIstdFiles(files) {
  if (isBusy() || !state.method?.uses_istd) return;
  const message = $("istd-import-status");
  message.className = "";
  try {
    setImporting(true);
    lock();
    message.textContent = "正在讀取檔案…";
    const upload = await readListFile(files);
    const result = await api("/api/istd/upload", {
      ...upload,
      preset_snapshot: state.method.draft,
    });
    $("u-targets_csv").value = result.path;
    importedIstd = {path: result.path, name: upload.name};
    renderIstd(result);
    dirty("untargeted");
    done("已匯入 ISTD 清單。按「儲存為預設」或「開始分析」後套用。");
  } catch (error) {
    message.textContent = error.message;
    message.className = "error";
  } finally {
    setImporting(false);
    lock();
  }
}
export function bindUntargeted() {
  $("untargeted-form").addEventListener("input", () => dirty("untargeted"));

  bindJobButton($("untargeted-start"), async () => {
    if (blockedStart("untargeted")) return;
    await refreshFolder("untargeted");
    return analysis.start("untargeted", untargetedValues());
  });

  bindSettingsSave($("untargeted-save"), "untargeted", saveUntargeted, () => dirty("untargeted", false));

  bindListUpload("istd", importIstdFiles, $("istd-path-field"));

  $("u-preset").onchange = () =>
    act(async () => {
      await loadMethod(chosenMethod().value);
      dirty("untargeted");
    });
  $("method-edit").onclick = () => openMethodEditor(state.method ? methodSnapshot() : NEW_METHOD);
  $("method-editor").querySelector(".dialog-body").onscroll = event => {
    if ($("method-editor").open) methodTop = event.target.scrollTop;
  };
  bindDraft($("method-editor"), {
    title: "捨棄方法修改？",
    message: "方法與進階設定會回到開啟時的設定。",
    dirty: () => JSON.stringify(editorDraft(methodDraft)) !== editorSession.baseline ||
      editorSession.tuning.some(([input, value, checked]) => input.value !== value || input.checked !== checked),
    primary: () => $("method-apply"),
  });
  $("method-editor").addEventListener("close", () => {
    lastMethod = editorSession?.method;
    if (editorSession && !editorSession.applied)
      restoreTuning(editorSession.tuning);
    if (editorSession?.fromRange)
      ($("method-preview").querySelector("button") || $("method-edit")).focus({ preventScroll: true });
    editorSession = null;
  });
  $("method-new").onclick = () => openMethodEditor(NEW_METHOD);
  $("method-editor").addEventListener("input", () => { $("method-error").hidden = true; });
  $("method-name").oninput = () => (methodDraft.name = $("method-name").value);
  $("method-dm-on").onchange = () => {
    methodDraft.groupOn = $("method-dm-on").checked;
    if (methodDraft.groupOn && !methodDraft.base)
      loadIonGroup(methodDraft, DEFAULT_GROUP_OVERRIDES);
    const start = methodDraft.groupOn && methodDraft.pattern.massOffsets && !methodDraft.ions.length;
    if (start) {
      methodAdvancedOpen = true;
      methodDraft.ions.push(newIon(null));
    }
    renderMethodEditor();
    if (start) $("method-dm-body").querySelector(".delta-ion-table input").focus();
  };
  bindAction($("method-save-as"), () => saveMethod(false));
  bindAction($("method-apply"), () => saveMethod(true));
  $("method-import").onclick = () =>
    act(async () => {
      const path = await pickPath("preset");
      if (path) {
        await loadMethod(path, { imported: true });
        dirty("untargeted");
        closeApplied(false);
      }
    });

  $("u-targets_csv").addEventListener("change", () => act(reloadIstd));
  $("istd-use-example").onclick = () => {
    $("u-targets_csv").value = state.config.targets_example;
    dirty("untargeted");
    act(reloadIstd);
  };
  let sampleRawDir = $("u-raw_dir").value;
  $("untargeted-new").onclick = () => {
    shareRawDir("u-raw_dir", "");
    $("sequence-source").value = "";
    $("untargeted-result").hidden = true;
    dirty("untargeted");
    focusField("u-raw_dir");
  };
  $("u-raw_dir").addEventListener("input", () => {
    const nextRawDir = $("u-raw_dir").value;
    if (nextRawDir === sampleRawDir) return;
    sampleRawDir = nextRawDir;
    $("sequence-source").value = "";
    updateUntargetedSettings({ sequence_source: "" });
    sampleMetadata.clear("untargeted");
    dirty("untargeted");
    shareRawDir("t-data_dir", nextRawDir);
  });
  $("sequence-source").addEventListener("change", () => dirty("untargeted"));
}
