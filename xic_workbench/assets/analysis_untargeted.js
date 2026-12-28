import { deltaMassEditor, ionsError } from "./analysis_delta_mass.js";
import { refreshFolder, sampleMetadata } from "./analysis_samples.js";
import { blockedStart, markUnfinished, dirty } from "./analysis_setup.js";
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
} from "./analysis_ui.js";

const BASE_IONS = [
  ["A", 136.06177163562],
  ["T", 127.0502038937],
  ["C", 112.05053824633],
  ["G", 152.05668625519],
];
const DEFAULT_LOSS = { name: "DNA_dR", neutral_loss_da: 116.0474 };
let methodDraft = null;
let editorBaseline = null;
let editorSession = null;
const newMethodLoad = latestOnly();
const newIstdRead = latestOnly();
function tuningOverrides() {
  const overrides = {};
  for (const control of state.method?.tuning_controls || []) {
    const input = $(`tune-${control.key}`);
    if (
      ["rt_min", "rt_max"].includes(control.key) &&
      (!$("u-rt-crop").checked || input.value.trim() === "")
    )
      continue;
    overrides[control.key] =
      input.type === "number" ? Number(input.value) : input.value;
  }
  return overrides;
}
function applyTuning(draft) {
  delete draft.overrides.rt_min;
  delete draft.overrides.rt_max;
  Object.assign(draft.overrides, tuningOverrides());
  return draft;
}
function methodSnapshot() {
  return applyTuning(structuredClone(state.method.draft));
}
function untargetedValues() {
  const values = {
    preset: state.method?.key || $("u-preset").value,
    sequence_source: $("sequence-source").value,
  };
  for (const [key] of pathFields) values[key] = $(`u-${key}`).value;
  values.targets_csv = state.method?.uses_istd ? $("u-targets_csv").value : "";
  if (state.method) values.preset_snapshot = methodSnapshot();
  return values;
}
export async function saveUntargeted(quiet = false) {
  await api("/api/untargeted/save", untargetedValues());
  dirty("untargeted", false);
  if (!quiet) done("批次設定已保存。");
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
    if (state.method && !signal.aborted) $("u-preset").value = state.method.key;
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
  if (previousDraft && previousDraft !== preset) {
    for (const item of [...$("u-preset").options])
      if (item.value === previousDraft) item.remove();
  }
  setMethod(data, preset);
  let option = [...$("u-preset").options].find((item) => item.value === preset);
  if (!option) {
    option = el("option", data.preset.name);
    option.value = preset;
    $("u-preset").append(option);
  }
  if (data.path) option.textContent = data.preset.name;
  $("u-preset").value = preset;
  const tuning = $("method-tuning");
  tuning.replaceChildren();
  const cropFields = el("div", undefined, "settings-grid span-all");
  cropFields.id = "method-rt-crop-fields";
  let hasCrop = false;
  for (const control of data.tuning_controls) {
    const value = Object.hasOwn(overrides, control.key)
      ? overrides[control.key]
      : data.effective_values[control.key];
    const node = field(control, value, "tune-");
    if (["rt_min", "rt_max"].includes(control.key)) {
      hasCrop ||= value !== null && value !== undefined && value !== "";
      const input = node.querySelector("input");
      input.dataset.rtBound = "true";
      input.placeholder =
        control.key === "rt_min"
          ? "RAW 採集起點（自動）"
          : "RAW 採集終點（自動）";
      cropFields.append(node);
    } else tuning.append(node);
  }
  const cropLabel = el("label", undefined, "field checkbox span-all");
  const crop = el("input");
  crop.type = "checkbox";
  crop.id = "u-rt-crop";
  crop.dataset.analysisIdle = "";
  crop.checked = hasCrop;
  cropLabel.append(crop, el("span", "限制分析 RT 範圍（選用）"));
  const cropNote = el(
    "p",
    "預設分析完整採集範圍；任一端留空沿用該 RAW 的起點／終點。",
    "settings-notice span-all",
  );
  cropFields.hidden = cropNote.hidden = !hasCrop;
  crop.addEventListener("change", () => {
    cropFields.hidden = cropNote.hidden = !crop.checked;
    lock();
  });
  if (cropFields.childElementCount)
    tuning.append(cropLabel, cropNote, cropFields);
  lock();
  updateMethodPreview();
  if (state.booted) await act(reloadIstd);
}
function updateMethodPreview() {
  if (!state.method) return;
  const preview = state.method.preview;
  const named = $("u-preset").selectedOptions[0]?.textContent || "";
  const chips = preview.tags
    .filter((tag) => !named.includes(String(tag.neutral_loss_da)))
    .map((tag) =>
      el("span", `NL ${tag.name} ${tag.neutral_loss_da} Da`, "chip accent"),
    );
  if (preview.tags.length && preview.nl_activation)
    chips.push(
      el(
        "span",
        "NL · " +
          (preview.nl_activation === "any"
            ? "全部來源"
            : preview.nl_activation),
        "chip",
      ),
    );
  if (preview.products?.length)
    chips.push(
      el(
        "span",
        "PI · " +
          preview.pi_activation +
          " · " +
          preview.products.map((t) => t.name).join(" / "),
        "chip accent",
      ),
    );
  if (preview.delta_mass_companions !== undefined)
    chips.push(
      el(
        "span",
        `Delta Mass 基準＋${preview.delta_mass_companions} 個伴隨離子`,
        "chip accent",
      ),
    );
  if (preview.combine_mode !== "single" && preview.tags.length)
    chips.push(
      el(
        "span",
        preview.combine_mode === "union"
          ? "聯集 · 任一符合"
          : "交集 · 全部符合",
        "chip",
      ),
    );
  const crop = $("u-rt-crop")?.checked;
  const lower = crop ? $("tune-rt_min")?.value.trim() : "";
  const upper = crop ? $("tune-rt_max")?.value.trim() : "";
  if (lower || upper)
    chips.push(
      el(
        "span",
        `RT ${lower || "RAW 起點"}–${upper || "RAW 終點"} min`,
        "chip",
      ),
    );
  $("method-preview").replaceChildren(...chips);
  markUnfinished("untargeted");
}

const DM_THRESHOLDS = [
  ["mz_tolerance_ppm", "m/z 容差（ppm）"],
  ["min_coelution", "最低共沖提重疊度"],
];
const DELTA_MASS_ONLY_KEYS = new Set([
  "method_label",
  "positions",
  "charges",
  ...DM_THRESHOLDS.map(([key]) => key),
]);
const DEFAULT_DM_OVERRIDES = {
  mz_tolerance_ppm: 5,
  min_coelution: 0.83,
  charges: [1],
  positions: [],
};
let methodAdvancedOpen = false;
function editorFromDraft(draft) {
  const overrides = draft.overrides || {};
  const dmTag = draft.tags.find((tag) => tag.strategy === "delta_mass");
  const losses = draft.tags
    .filter((tag) => tag.strategy === "neutral_loss" && tag.enabled !== false)
    .map((tag) => ({ name: tag.name, neutral_loss_da: tag.neutral_loss_da }));
  const products = draft.tags.filter(
    (t) => t.strategy === "product_ion" && t.enabled !== false,
  );
  const editor = {
    source: draft,
    name: draft.name,
    combine: draft.combine_mode === "union" ? "any" : "all",
    nlOn: losses.length > 0,
    nlActivation:
      overrides.nl_activation ?? (draft === NEW_METHOD ? "CID+HCD" : "any"),
    nlMode:
      overrides.nl_combine_mode ??
      (losses.length > 1 ? draft.combine_mode : "union"),
    piOn: products.length > 0,
    products: products.length
      ? products.map((t) => ({ ...t }))
      : BASE_IONS.map(([name, product_mz]) => ({ name, product_mz })),
    piActivation: overrides.pi_activation ?? "HCD",
    piPpm: overrides.pi_tolerance_ppm ?? 5,
    piRatio: overrides.pi_min_intensity_ratio ?? 0.05,
    losses: losses.length ? losses : [{ ...DEFAULT_LOSS }],
    dmOn: Boolean(dmTag),
    dmTag: dmTag || { name: "Delta Mass", pattern_id: "delta_mass" },
    base: null,
    ions: [],
    charges: [1],
    thresholds: {},
  };
  if (dmTag) loadDeltaMass(editor, overrides);
  return editor;
}
function loadDeltaMass(editor, overrides) {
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
    DM_THRESHOLDS.map(([key]) => [key, overrides[key] ?? null]),
  );
}
function editorTags(editor) {
  return [
    ...(editor.dmOn
      ? [
          {
            enabled: true,
            strategy: "delta_mass",
            name: editor.dmTag.name,
            pattern_id: editor.dmTag.pattern_id,
          },
        ]
      : []),
    ...(editor.piOn
      ? editor.products.map(({ name, product_mz }) => ({
          enabled: true,
          strategy: "product_ion",
          name,
          product_mz,
        }))
      : []),
    ...(editor.nlOn
      ? editor.losses.map((loss) => ({
          enabled: true,
          strategy: "neutral_loss",
          name: loss.name,
          neutral_loss_da: loss.neutral_loss_da,
        }))
      : []),
  ];
}
function editorDraft(editor) {
  const source = editor.source;
  const tags = editorTags(editor);
  let overrides;
  if (editor.dmOn) {
    const ions = [...editor.ions].sort((a, b) => a.offset_mz - b.offset_mz);
    const kept = Object.fromEntries(
      ["mass_recalibration", "method_label"]
        .filter((key) => source.overrides?.[key] !== undefined)
        .map((key) => [key, source.overrides[key]]),
    );
    const hadDeltaMass = source.tags.some(
      (tag) => tag.strategy === "delta_mass",
    );
    overrides = {
      ...(hadDeltaMass ? {} : { mass_recalibration: "easy_ic_restore" }),
      ...kept,
      charges: [...editor.charges].sort((a, b) => a - b),
      positions: [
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
      ],
      ...Object.fromEntries(
        Object.entries(editor.thresholds).filter(([, value]) => value !== null),
      ),
    };
  } else {
    overrides = Object.fromEntries(
      Object.entries(source.overrides || {}).filter(
        ([key]) =>
          !DELTA_MASS_ONLY_KEYS.has(key) &&
          !key.startsWith("pi_") &&
          !["nl_combine_mode", "nl_activation"].includes(key),
      ),
    );
  }
  if (!editor.dmOn && editor.nlOn && editor.nlActivation !== "any")
    overrides.nl_activation = editor.nlActivation;
  if (editor.piOn) {
    Object.assign(overrides, {
      pi_activation: editor.piActivation,
      pi_tolerance_ppm: editor.piPpm,
      pi_min_intensity_ratio: editor.piRatio,
    });
    if (editor.nlOn && editor.losses.length > 1)
      overrides.nl_combine_mode = editor.nlMode;
  }
  return {
    name: editor.name,
    description: source.description || "Workbench 建立的方法",
    tags,
    combine_mode:
      tags.length < 2
        ? "single"
        : (editor.piOn && !editor.nlOn) || editor.combine === "any"
          ? "union"
          : "intersection",
    overrides,
    alignment_overrides: source.alignment_overrides || {},
    source: source.source || "workbench:draft",
  };
}
function editorError(editor) {
  if (!editor.name.trim()) return "請輸入方法名稱。";
  if (!editor.nlOn && !editor.piOn && !editor.dmOn)
    return "請至少啟用 NL、PI 或 Delta Mass。";
  if (editor.piOn) {
    if (
      !editor.products.length ||
      editor.products.some((t) => !t.name.trim() || !(t.product_mz > 0))
    )
      return "請為每個 PI 輸入名稱和大於 0 的 m/z。";
    if (!(editor.piPpm > 0 && editor.piRatio > 0 && editor.piRatio <= 1))
      return "PI 容差需大於 0，最低相對強度需大於 0 且不超過 100%。";
  }
  if (editor.nlOn) {
    if (!editor.losses.length) return "NL：請至少加入一個中性丟失。";
    if (editor.dmOn && editor.losses.length > 1)
      return "NL：搭配 Delta Mass 時只能用一個中性丟失，請移除其他列。";
    for (const loss of editor.losses)
      if (!loss.name.trim() || !(loss.neutral_loss_da > 0))
        return "NL：每個中性丟失須有名稱與大於 0 的 Da。";
  }
  if (editor.dmOn) {
    if (!editor.ions.length) return "Delta Mass：請至少加入一個伴隨離子。";
    const problem = ionsError(editor.ions, {
      allowNegative: false,
      charges: editor.charges,
    });
    if (problem) return `Delta Mass：${problem}`;
    if (!editor.charges.length) return "Delta Mass：請至少選擇一個搜尋電荷。";
  }
  return "";
}
const NEW_METHOD = {
  name: "新方法",
  description: "",
  combine_mode: "single",
  tags: [{ enabled: true, strategy: "neutral_loss", ...DEFAULT_LOSS }],
  overrides: {},
};
const bothEvidence = () => methodDraft.dmOn && methodDraft.nlOn;
function renderCombine() {
  const both = bothEvidence();
  if (both) methodDraft.combine = "all";
  $("method-combine-field").hidden =
    both ||
    !(methodDraft.nlOn && (methodDraft.piOn || methodDraft.losses.length > 1));
  $("method-combine-fixed").hidden = !both;
  $("method-combine").value = methodDraft.combine;
}
function methodSelect(label, key, options) {
  const field = el("label", label, "field");
  const select = el("select");
  select.id = "method-" + key;
  for (const [value, text] of options) select.add(new Option(text, value));
  select.value = methodDraft[key];
  select.onchange = () => {
    methodDraft[key] = select.value;
  };
  field.append(select);
  return field;
}
function piNumber(label, key, scale) {
  const field = el("label", label, "field");
  const input = el("input");
  input.type = "number";
  input.step = "any";
  input.value = methodDraft[key] * scale;
  input.oninput = () => {
    methodDraft[key] = Number(input.value) / scale;
  };
  field.append(input);
  return field;
}
function renderIonCard(pi) {
  const body = $(pi ? "method-pi-body" : "method-cid-body");
  body.hidden = pi ? !methodDraft.piOn : !methodDraft.nlOn;
  if (body.hidden) return body.replaceChildren();
  const entries = pi ? methodDraft.products : methodDraft.losses;
  const key = pi ? "product_mz" : "neutral_loss_da";
  const title = pi ? "產物離子" : "中性丟失";
  const controls = el("div", undefined, "settings-grid");
  const options = [
    ["CID", "CID"],
    ["HCD", "HCD"],
    ["CID+HCD", "CID + HCD"],
  ];
  if (!pi) options.push(["any", "全部來源（含未標記）"]);
  if (!methodDraft.dmOn)
    controls.append(
      methodSelect(
        pi ? "PI 來源" : "NL 來源",
        pi ? "piActivation" : "nlActivation",
        options,
      ),
    );
  if (pi)
    controls.append(
      piNumber("PI 容差 (ppm)", "piPpm", 1),
      piNumber("最低相對強度 (%)", "piRatio", 100),
    );
  else if (methodDraft.piOn && entries.length > 1)
    controls.append(
      methodSelect("多個 NL 條件", "nlMode", [
        ["union", "任一符合"],
        ["intersection", "全部符合"],
      ]),
    );
  const table = el("table", undefined, "method-ion-table");
  const head = el("tr");
  for (const [text, cls] of [
    ["名稱", ""],
    [pi ? "產物離子（m/z）" : "中性丟失（Da）", "num"],
    ["", ""],
  ])
    head.append(el("th", text, cls));
  table.append(head);
  entries.forEach((loss, index) => {
    const row = el("tr");
    const name = el("input");
    name.value = loss.name;
    name.setAttribute("aria-label", `${title}名稱（第 ${index + 1} 列）`);
    name.oninput = () => (loss.name = name.value);
    const value = el("input");
    value.type = "number";
    value.step = "any";
    value.value = loss[key] ?? "";
    if (!pi) value.setAttribute("list", "cid-nl-losses");
    value.setAttribute(
      "aria-label",
      `${title} ${pi ? "m/z" : "Da"}（第 ${index + 1} 列）`,
    );
    value.oninput = () => (loss[key] = Number(value.value));
    const remove = button(
      "",
      () => {
        entries.splice(index, 1);
        renderMethodEditor();
      },
      "icon-button",
      "x",
    );
    remove.setAttribute("aria-label", `移除第 ${index + 1} 個${title}`);
    for (const [node, cls] of [
      [name, ""],
      [value, "num"],
      [remove, ""],
    ]) {
      const td = el("td", undefined, cls);
      td.append(node);
      row.append(td);
    }
    table.append(row);
  });
  const add = button("＋ " + title, () => {
    entries.push({ name: "", [key]: null });
    renderMethodEditor();
  });
  body.replaceChildren(
    controls,
    table,
    bothEvidence() && entries.length
      ? el("p", "搭配 Delta Mass 時只能用一個${title}。", "subtle")
      : add,
  );
}
function renderDeltaCard() {
  const body = $("method-dm-body");
  body.hidden = !methodDraft.dmOn;
  if (!methodDraft.dmOn) return body.replaceChildren();
  const chargeRow = el("div", undefined, "method-charge-row");
  chargeRow.append(el("span", "搜尋電荷", "subtle"));
  const knownCharges = [...new Set([1, 2, 3, ...methodDraft.charges])].sort(
    (a, b) => a - b,
  );
  for (const charge of knownCharges) {
    const label = el("label", undefined, "method-charge-option");
    const input = el("input");
    input.type = "checkbox";
    input.checked = methodDraft.charges.includes(charge);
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
      renderDeltaCard();
    };
    label.append(input, `${charge}+`);
    chargeRow.append(label);
  }
  const editor = deltaMassEditor({
    ions: methodDraft.ions,
    base: "基準＝最輕的離子（Δ 0）",
    baseMz: null,
    charges: methodDraft.charges,
    allowNegative: false,
    showShape: false,
    ratioRequired: true,
  });
  const advanced = el("details", undefined, "method-advanced");
  advanced.open = methodAdvancedOpen;
  advanced.addEventListener("toggle", () => {
    methodAdvancedOpen = advanced.open;
  });
  advanced.append(el("summary", "進階：容差與共沖提門檻"));
  const grid = el("div", undefined, "method-advanced-grid");
  for (const [key, text] of DM_THRESHOLDS) {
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
  body.replaceChildren(chargeRow, editor, advanced);
}
const tuningInputs = () => [...$("method-tuning").querySelectorAll("input")];
function restoreTuning(saved) {
  for (const [input, value, checked] of saved) {
    input.value = value;
    input.checked = checked;
  }
  const crop = $("method-rt-crop-fields");
  if (crop) crop.hidden = !$("u-rt-crop").checked;
  lock();
}
function renderMethodEditor() {
  $("method-name").value = methodDraft.name;
  $("method-cid-on").checked = methodDraft.nlOn;
  $("method-dm-on").checked = methodDraft.dmOn;
  $("method-error").hidden = true;
  $("method-tuning-card").hidden = methodDraft.dmOn || !tuningInputs().length;
  renderCombine();
  $("method-pi-on").checked = methodDraft.piOn;
  $("method-pi-on").disabled = methodDraft.dmOn;
  $("method-dm-on").disabled = methodDraft.piOn;
  renderIonCard(false);
  renderIonCard(true);
  for (const key of [
    "nl_tolerance_ppm",
    "nl_min_intensity_ratio",
    "product_search_ppm",
    "product_mz_tolerance_ppm",
  ]) {
    const field = $("tune-" + key)?.closest(".field");
    if (field) field.hidden = !methodDraft.nlOn;
  }
  renderDeltaCard();
}
function editMethodDraft(draft) {
  methodDraft = editorFromDraft(draft);
  methodAdvancedOpen = false;
  renderMethodEditor();
}
function openMethodEditor() {
  editMethodDraft(state.method ? methodSnapshot() : NEW_METHOD);
  editorBaseline = state.method
    ? JSON.stringify(editorDraft(methodDraft))
    : null;
  editorSession = {
    tuning: tuningInputs().map((input) => [input, input.value, input.checked]),
    applied: false,
  };
  $("method-editor").showModal();
}
function closeApplied() {
  editorSession.applied = true;
  $("method-editor").close();
}
async function saveMethod(apply) {
  methodDraft.name = $("method-name").value;
  if (
    !$("method-tuning-card").hidden &&
    !tuningInputs().every((input) => input.reportValidity())
  )
    return;
  const problem = editorError(methodDraft);
  if (problem) {
    $("method-error").hidden = false;
    $("method-error").textContent = problem;
    return;
  }
  const draft = editorDraft(methodDraft);
  const signal = apply ? newMethodLoad() : undefined;
  if (apply && state.method) $("u-preset").value = state.method.key;
  if (apply && JSON.stringify(draft) === editorBaseline) {
    updateMethodPreview();
    dirty("untargeted");
    closeApplied();
    done("方法已套用至本批次，尚未保存。");
    return;
  }
  if (!methodDraft.dmOn) applyTuning(draft);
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
      done("方法已套用至本批次，尚未保存。");
    } else {
      const result = await api("/api/method/save", { draft, path });
      done(`方法檔已另存：${result.path}`);
    }
  } catch (error) {
    if (signal?.aborted) return;
    $("method-error").hidden = false;
    $("method-error").textContent = error.message;
  }
}
function syncIstdExampleButton() {
  const button = $("istd-use-example");
  if (!button || !state.config) return;
  button.hidden = $("u-targets_csv").value === state.config.targets_example;
}
function renderIstd(result) {
  syncIstdExampleButton();
  const selection = result.selection;
  $("istd-summary").textContent = !selection
    ? result.message || ""
    : `${$("u-targets_csv").value === state.config.targets_example ? "內建範例清單：" : ""}${selection.targets.length} 個適用 ISTD；${selection.method_skipped.length} 個不適用此方法；略過 ${selection.skipped_count} 個一般目標。${selection.targets.length ? "" : "本次不使用 ISTD 參考。"}`;
  const preview = $("istd-preview");
  preview.replaceChildren();
  $("istd-list-tools").hidden = !selection;
  if (!selection) return;
  const table = el("table");
  const head = el("tr");
  for (const label of [
    "ISTD 名稱",
    "NL 中性丟失（Da）",
    "m/z",
    "預期 RT (min)",
    "本方法使用狀態",
  ])
    head.append(el("th", label));
  table.append(head);
  for (const [targets, status] of [
    [selection.targets, "適用"],
    [selection.method_skipped, "不適用此方法（略過）"],
  ]) {
    for (const target of targets) {
      const row = el("tr");
      for (const value of [
        target.label,
        target.neutral_loss_da,
        target.mz,
        target.expected_rt_min,
        status,
      ])
        row.append(el("td", String(value ?? "")));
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
  syncIstdExampleButton();
  const signal = newIstdRead();
  const current = () =>
    !signal.aborted &&
    state.method === method &&
    $("u-targets_csv").value === path;
  $("istd-preview").replaceChildren();
  $("istd-summary").textContent = "正在讀取清單…";
  try {
    const result = await api(
      "/api/istd",
      { path, preset_snapshot: method.draft },
      signal,
    );
    if (current()) renderIstd(result);
  } catch (error) {
    if (!current()) return;
    $("istd-summary").textContent =
      "清單無法載入；請修正檔案，或清空路徑停用。";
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
    renderIstd(result);
    dirty("untargeted");
    message.textContent = `已匯入 ${upload.name}；儲存或開始分析後套用。`;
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

  $("untargeted-save").onclick = () => act(() => saveUntargeted());

  bindListUpload("istd", importIstdFiles, $("istd-path-field"));

  $("u-preset").onchange = () =>
    act(async () => {
      await loadMethod($("u-preset").value);
      dirty("untargeted");
    });
  $("method-edit").onclick = openMethodEditor;
  $("method-editor").addEventListener("close", () => {
    if (editorSession && !editorSession.applied)
      restoreTuning(editorSession.tuning);
    editorSession = null;
  });
  $("method-new").onclick = () => editMethodDraft(NEW_METHOD);
  $("method-name").oninput = () => (methodDraft.name = $("method-name").value);
  $("method-combine").onchange = () =>
    (methodDraft.combine = $("method-combine").value);
  $("method-cid-on").onchange = () => {
    methodDraft.nlOn = $("method-cid-on").checked;
    renderMethodEditor();
  };
  $("method-pi-on").onchange = () => {
    if (methodDraft.losses.length > 1) {
      if ($("method-pi-on").checked)
        methodDraft.nlMode =
          methodDraft.combine === "any" ? "union" : "intersection";
      else methodDraft.combine = methodDraft.nlMode === "union" ? "any" : "all";
    }
    methodDraft.piOn = $("method-pi-on").checked;
    renderMethodEditor();
  };
  $("method-dm-on").onchange = () => {
    methodDraft.dmOn = $("method-dm-on").checked;
    if (methodDraft.dmOn && !methodDraft.base)
      loadDeltaMass(methodDraft, DEFAULT_DM_OVERRIDES);
    renderMethodEditor();
  };
  $("method-save-as").onclick = () => act(() => saveMethod(false));
  $("method-apply").onclick = () => act(() => saveMethod(true));
  $("method-import").onclick = () =>
    act(async () => {
      const path = await pickPath("preset");
      if (path) {
        await loadMethod(path, { imported: true });
        dirty("untargeted");
        closeApplied();
      }
    });

  $("u-targets_csv").addEventListener("change", () => act(reloadIstd));
  $("istd-use-example").onclick = () => {
    $("u-targets_csv").value = state.config.targets_example;
    $("istd-import-status").textContent = "";
    dirty("untargeted");
    act(reloadIstd);
  };
  let sampleRawDir = $("u-raw_dir").value;
  $("untargeted-new").onclick = () => {
    $("u-raw_dir").value = "";
    sampleRawDir = "";
    shareRawDir("t-data_dir", "");
    $("sequence-source").value = "";
    sampleMetadata.clear("untargeted");
    $("untargeted-result").hidden = true;
    dirty("untargeted");
    focusField("u-raw_dir");
    done("新批次沿用方法、ISTD 與結果存放位置；請選擇 RAW 資料夾。");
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
