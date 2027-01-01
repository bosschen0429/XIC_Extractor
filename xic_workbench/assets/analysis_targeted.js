import {
  refreshFolder,
  renderConflicts,
  sampleMetadata,
  samplePages,
} from "./analysis_samples.js";
import {
  deltaMassEditor,
  formatOffsets,
  ionProblem,
  showIonProblem,
  ionName,
  ionsForOffsets,
  parseOffsets,
} from "./analysis_delta_mass.js";
import { createRowSelection } from "./analysis_row_selection.js";
import { bindSettingsSave, blockedStart, markUnfinished, dirty } from "./analysis_setup.js";
import {
  addTarget,
  analysis,
  removeTarget,
  setImporting,
  setTargets,
  state,
  updateConfig,
  updateTarget,
  updateTargetedSettings,
} from "./analysis_state.js";
import {
  $,
  OUTPUT_LABEL,
  act,
  bindAction,
  bindJobButton,
  api,
  bindListUpload,
  button,
  done,
  el,
  focusField,
  isBusy,
  isTemplatePath,
  lock,
  pathField,
  readListFile,
  pickPath,
  shareRawDir,
  bindDraft,
} from "./analysis_ui.js";

let pendingTargetImport = null;

export function dirtyTargeted(value = true) {
  $("targeted-warnings").classList.add("reserved");
  dirty("targeted", value);
  renderConflicts("targeted");
}
export function settingsValues() {
  const values = { ...state.config.settings };
  for (const spec of state.config.targeted_form.settings) {
    const input = $(`t-${spec.key}`);
    if (!input) continue;
    if (spec.kind === "checkbox") values[spec.key] = String(input.checked);
    else
      values[spec.key] =
        input.value ||
        (isTemplatePath(String(spec.default ?? "")) ? spec.default : "");
  }
  return values;
}
export function renderSettings(values) {
  const data = $("targeted-data");
  const outputDir =
    $("t-output_dir")?.value ?? state.config.targeted_output_dir;
  data.replaceChildren();
  for (const spec of state.config.targeted_form.settings) {
    if (
      spec.kind === "readonly" ||
      spec.key === "signal_processing_method" ||
      spec.key === "count_no_ms2_as_detected"
    )
      continue;
    if (!["folder", "file"].includes(spec.kind)) {
      continue;
    }
    if (spec.key === "injection_order_source") {
      const value = String(values[spec.key] || "");
      $(samplePages.targeted.sequence).value = isTemplatePath(value)
        ? ""
        : value;
      continue;
    }
    pathField(
      data,
      spec.key,
      spec.label,
      spec.browse || spec.kind,
      values[spec.key],
      "t-",
      spec.help,
    );
  }
  $("targeted-output").replaceChildren();
  pathField(
    $("targeted-output"),
    "output_dir",
    OUTPUT_LABEL,
    "folder",
    outputDir,
    "t-",
  );
  const warnings = el("div", undefined, "settings-warnings");
  warnings.id = "targeted-warnings";
  warnings.append(
    ...(state.config.targeted_warnings || []).map((warning) =>
      el("p", warning, "settings-warning"),
    ),
  );
  data.append(warnings);
  markUnfinished("targeted");
  $("t-data_dir").dataset.batchPath = values.data_dir || "";
  lock();
}
async function previewTargetFiles(files) {
  if (isBusy()) return;
  const message = $("target-import-status");
  message.textContent = "";
  message.className = "";
  pendingTargetImport = null;
  try {
    setImporting(true);
    lock();
    message.textContent = "正在讀取檔案…";
    const upload = await readListFile(files);
    const result = await api("/api/targets/upload", upload);
    pendingTargetImport = result;
    const istdCount = result.targets.filter(
      (row) => row.role === "istd",
    ).length;
    $("target-import-summary").textContent =
      `${upload.name} · ${result.targets.length} 個目標（ISTD ${istdCount} 個）`;
    $("target-import-confirm").textContent = state.targets.length
      ? "取代目前清單"
      : "匯入清單";
    const body = $("target-import-rows");
    body.replaceChildren();
    for (const row of result.targets) {
      const tr = document.createElement("tr");
      tr.append(
        el("td", row.label),
        el("td", row.mz, "num"),
        el("td", row.expected_rt_min, "num"),
        el("td", row.role === "istd" ? "ISTD" : "分析物"),
        el("td", row.istd_pair || "—"),
        el("td", specificityLabel(row)),
      );
      body.append(tr);
    }
    message.textContent = "";
    $("target-import-preview").showModal();
  } catch (error) {
    message.textContent = error.message;
    message.className = "error";
  } finally {
    setImporting(false);
    lock();
  }
}
async function saveTargeted() {
  const settings = settingsValues();
  const output_dir = $("t-output_dir").value;
  const receipt = await api("/api/targeted/save", {
    settings,
    ...targetedListValues(),
    output_dir,
  });
  updateConfig({ settings: receipt.settings, targeted_output_dir: output_dir });
  return receipt.message;
}
const isIstd = (row) => row.role === "istd";
let deltaSettings;
const offsetHint = "Δm/z 以逗號分隔，如 +1.0021, -2.0157。";
function offsetValues(text, existing = []) {
  const offsets = parseOffsets(text);
  return offsets
    ? { ions: ionsForOffsets(offsets, existing), offsetDraft: null }
    : { ions: existing, offsetDraft: text };
}
function targetDraft({ delta_mass_mz, ...fields }, details) {
  return {
    ...fields,
    ...(details ? { ions: details } : offsetValues(delta_mass_mz)),
    get delta_mass_mz() {
      return this.offsetDraft ?? formatOffsets(this.ions);
    },
  };
}
export function loadTargets({ targets, delta_mass }) {
  deltaSettings = {
    ...state.config.targeted_specificity.delta_mass_settings,
    ...delta_mass?.settings,
  };
  const details = delta_mass?.ions ?? {};
  const rows = targets.map(row =>
    targetDraft(row, Object.hasOwn(details, row.label) ? details[row.label] : undefined));
  const standards = uniqueNames(rows.filter(isIstd));
  for (const row of rows) {
    const name = row.istd_pair?.trim();
    row.istd_pair = name ? standards.get(name) ?? name : null;
  }
  setTargets(rows);
  const used = bulkFields.filter(([, key]) => rows.some(row => row[key]));
  specificity = used.length > 1 ? "mixed" : used[0]?.[1] || "ms1";
}
export function specificityLabel(row) {
  const loss = String(row.cid_nl_loss_da || "").trim();
  const product = String(row.product_mz || "").trim();
  const delta = parseOffsets(row.delta_mass_mz)?.map(ionName).join(", ") ?? row.delta_mass_mz;
  const parts = [];
  if (loss) parts.push(`CID-NL ${loss}`);
  if (product) parts.push(`PI ${product}`);
  if (delta) parts.push(`Delta Mass ${delta}`);
  return parts.join(" ＋ ") || "MS1 only";
}
let specificity = "mixed";
const active = (key, mode = specificity) => mode === "mixed" || mode === key;
function activeTarget({ ions, offsetDraft, istd_pair, ...target }) {
  target.istd_pair = istd_pair?.label?.trim() ?? istd_pair ?? "";
  for (const [, key] of bulkFields)
    if (!active(key)) target[key] = "";
  return target;
}
function targetedListValues() {
  const problem = targetListError();
  if (problem) throw new Error(problem.message);
  const targets = state.targets.map(activeTarget);
  const rows = active("delta_mass_mz") ? state.targets.filter(row => row.ions.length) : [];
  if (!rows.length) return { targets };
  const ions = Object.fromEntries(rows.map(row => [row.label.trim(), row.ions]));
  return { targets, delta_mass: { settings: deltaSettings, ions } };
}
const TARGETS_SHOWN = 4;
export function targetCount() {
  const istd = state.targets.filter(isIstd).length;
  $("target-total").textContent = `${state.targets.length} 個目標 · ${istd} 個 ISTD`;
  $("target-count").textContent = state.targets.length
    ? `${state.targets.length} 個，${istd} 個 ISTD`
    : "";
  $("target-start").hidden = Boolean(state.targets.length);
  $("target-edit-label").textContent = state.targets.length
    ? "編輯清單"
    : "新增目標";
  renderTargetPreview();
  markUnfinished("targeted");
}
function renderTargetPreview() {
  const preview = $("target-preview");
  preview.hidden = !state.targets.length;
  if (!state.targets.length) {
    preview.replaceChildren();
    return;
  }
  const table = el("table");
  const head = el("tr");
  for (const [label, cls] of [
    ["名稱", ""],
    ["m/z", "num"],
    ["預期 RT (min)", "num"],
    ["特異性", ""],
    ["配對 ISTD", ""],
  ])
    head.append(el("th", label, cls));
  const thead = el("thead");
  thead.append(head);
  const body = el("tbody");
  const labels = window.XicUI.distinctLabels(state.targets.map(row => row.label).filter(Boolean));
  for (const [index, row] of state.targets.slice(0, TARGETS_SHOWN).map(activeTarget).entries()) {
    const tr = el("tr");
    const name = el("td");
    const edit = button(labels.get(row.label) || "（未命名）", () => openTargetEditor(index), "text-button");
    edit.dataset.analysisIdle = "";
    edit.setAttribute("aria-label", `編輯 ${row.label || "未命名目標"}`);
    if (row.label && edit.textContent !== row.label) name.dataset.hint = row.label;
    name.append(edit);
    tr.onclick = event => {
      if (!event.target.closest("button")) edit.click();
    };
    if (isIstd(row)) name.append(" ", el("span", "ISTD", "istd-flag"));
    const pair = el("td", labels.get(row.istd_pair) || row.istd_pair || "—");
    if (row.istd_pair && pair.textContent !== row.istd_pair) pair.dataset.hint = row.istd_pair;
    tr.append(
      name,
      el("td", row.mz || "—", "num"),
      el("td", row.expected_rt_min || "—", "num"),
      el("td", specificityLabel(row)),
      pair,
    );
    body.append(tr);
  }
  const more = state.targets.length - TARGETS_SHOWN;
  if (more > 0) {
    const cell = el("td", undefined, "target-more");
    cell.colSpan = head.childElementCount;
    const show = button(`查看其餘 ${more} 個目標`, () => openTargetEditor(TARGETS_SHOWN), "text-button");
    show.dataset.analysisIdle = "";
    cell.append(show);
    cell.onclick = event => {
      if (event.target === cell) show.click();
    };
    body.insertRow().append(cell);
  }
  table.append(thead, body);
  const scroll = el("div", undefined, "table-scroll");
  scroll.append(table);
  preview.replaceChildren(scroll);
}

const selection = createRowSelection({
  box: () => $("target-table"),
  rowSelector: "tr[data-target]",
  startSelector: "td.target-handle",
  keyOf: (tr) => state.targets[Number(tr.dataset.target)],
  order: () => visibleTargets(),
  onChange: () => renderSelection(),
  onEscape: () => {
    if (!expandedRow) {
      if (selection.keys.size || !$("target-filter").value) return false;
      $("target-filter").value = "";
      $("target-filter").oninput();
      $("target-filter").focus();
      return true;
    }
    const index = state.targets.indexOf(expandedRow);
    expandedRow = null;
    renderTargets();
    $("target-rows").querySelector(`tr[data-target="${index}"] .target-delta-cell`)?.focus();
    return true;
  },
});
let expandedRow = null;
function visibleTargets() {
  const filter = $("target-filter").value.trim().toLowerCase();
  if (!filter) return state.targets;
  return state.targets.filter(draft => {
    const row = activeTarget(draft);
    return [row.label, row.istd_pair, row.mz, specificityLabel(row)]
      .join(" ").toLowerCase().includes(filter);
  });
}
function renderSelection() {
  const rows = $("target-rows").querySelectorAll("tr[data-target]");
  const count = selection.keys.size;
  const all = $("target-all");
  all.disabled = !rows.length;
  all.checked = count > 0 && count === rows.length;
  all.indeterminate = count > 0 && !all.checked;
  $("target-selection").textContent = count ? `已選 ${count} 個目標`
    : $("target-filter").value.trim() ? `符合 ${rows.length} / ${state.targets.length} 個目標` : "";
  $("target-release").hidden = !count;
  $("target-bulk").hidden = !count || specificity === "ms1";
  $("target-pair").hidden = count > 0 || !$("target-pair").textContent;
  $("target-inactive").hidden = !$("target-inactive").textContent;
  if (count) {
    for (const [id, key] of bulkFields) {
      const field = $(id);
      field.parentElement.hidden = !active(key);
      const values = new Set(Array.from(selection.keys, row => row[key] || ""));
      field.placeholder = values.size > 1 ? "各列不同" : "未設定";
      field.value = field.defaultValue = values.size === 1 ? [...values][0] : "";
    }
  }
  previewBulk();
  for (const tr of rows)
    tr.classList.toggle(
      "selected",
      selection.keys.has(state.targets[Number(tr.dataset.target)]),
    );
}
const specificityColumns = {
  cid_nl_loss_da: ["cid_nl_loss_da", "NL 中性丟失（Da）", "num", "NL (Da)", "cid-nl-losses"],
  product_mz: ["product_mz", "PI 產物離子（m/z）", "num", "PI (m/z)", "target-product-ions"],
  delta_mass_mz: ["delta_mass_mz", "Delta Mass Δm/z", "num", "Δm/z"],
  mixed: ["mixed", "特異性"],
};
function renderTargets() {
  const targetColumns = [
    ["label", "名稱"],
    ["mz", "m/z", "num"],
    ["expected_rt_min", "預期 RT（min）", "num", "RT (min)"],
    ...(specificity === "ms1" ? [] : [specificityColumns[specificity]]),
    ["role", "ISTD", "target-role"],
    ["pairing", "配對 ISTD"],
  ];
  const paused = [];
  for (const option of $("target-specificity").querySelectorAll("button")) {
    const key = option.dataset.field;
    option.setAttribute("aria-pressed", String(key === specificity));
    if (!active(key) && state.targets.some(row => row[key])) paused.push(option.textContent);
  }
  $("target-inactive").textContent = paused.length
    ? `${paused.join("、")} 不會儲存，切回可還原。` : "";
  $("target-delta-advanced").hidden = !active("delta_mass_mz");
  const head = el("tr");
  const select = el("th", undefined, "target-handle");
  const all = el("input");
  all.id = "target-all";
  all.type = "checkbox";
  all.dataset.hint = "全選目前顯示的目標";
  all.setAttribute("aria-label", all.dataset.hint);
  all.onchange = () => {
    selection.clear();
    if (all.checked) selection.set(visible);
    renderSelection();
  };
  select.append(all);
  select.onclick = event => {
    if (event.target === select) all.click();
  };
  head.append(select);
  for (const [key, label, cls, short] of targetColumns) {
    const th = el("th", short || label, cls);
    th.dataset.column = key;
    if (short) th.dataset.hint = short === "Δm/z" ? "多個 Δm/z 用逗號分隔" : label;
    if (key === "role") th.dataset.hint = "勾選內標所在的列";
    head.append(th);
  }
  head.append(el("th", ""));
  $("target-head").replaceChildren(head);
  const body = $("target-rows");
  const focused = body.contains(document.activeElement)
    ? document.activeElement.getAttribute("aria-label")
    : null;
  body.replaceChildren();
  const visible = visibleTargets();
  const standards = state.targets.filter(isIstd);
  showPairingAction(visible);
  if (!visible.includes(expandedRow)) expandedRow = null;
  selection.retain(new Set(visible));
  if (!visible.length && $("target-filter").value.trim()) {
    const empty = el("td", "沒有符合的目標，請修改或清除搜尋。", "subtle");
    empty.colSpan = targetColumns.length + 2;
    body.insertRow().append(empty);
  }
  for (const row of visible) {
    const index = state.targets.indexOf(row);
    const tr = el("tr");
    tr.dataset.target = String(index);
    const handle = el("td", String(index + 1), "target-handle");
    handle.dataset.hint = "點選、拖曳框選；Ctrl 加選、Shift 連選、上下鍵移動";
    tr.append(handle);
    for (const [key, label, cls, , list] of targetColumns) {
      const td = el("td", undefined, cls);
      const where = `${label}（第 ${index + 1} 列）`;
      if (key === "mixed") {
        td.append(detailButton(row, index));
      } else if (key === "role") {
        const control = el("label");
        control.append(standardCheckbox(row, where, visible));
        td.append(control);
      } else if (key === "pairing") {
        if (!isIstd(row) && standards.length) td.append(pairingSelect(row, where, standards));
      } else {
        const input = el("input");
        input.setAttribute("aria-label", where);
        input.value = row[key] || "";
        input.placeholder = key === "label" ? "目標名稱" : "—";
        if (key !== "label") input.inputMode = "decimal";
        if (list) input.setAttribute("list", list);
        if (key === specificity) {
          input.className = "specificity-value";
          input.onkeydown = advanceValue;
          input.onpaste = pasteValues;
        }
        if (key === "delta_mass_mz") {
          input.inputMode = "text";
          input.onchange = () => {
            updateTarget(row, offsetValues(input.value.trim(), row.ions));
            recordEdit(input);
            if (row.offsetDraft != null) {
              input.setAttribute("aria-invalid", "true");
              return editorError(offsetHint);
            }
            input.value = row.delta_mass_mz;
            input.removeAttribute("aria-invalid");
            if (expandedRow === row) renderExpanded(tr, row);
            targetCount();
          };
        }
        input.addEventListener("input", () => {
          $("target-editor-error").hidden = true;
          if (key === "delta_mass_mz") {
            recordEdit(input);
            return;
          }
          updateTarget(row, { [key]: key === "label" ? input.value : input.value.trim() });
          recordEdit(input);
          if (key === "label" && isIstd(row)) {
            const name = row.label.trim();
            const position = standards.indexOf(row) + 1;
            for (const menu of body.querySelectorAll("tr[data-target] select")) {
              const option = menu.options[position];
              option.textContent = option.value = name;
              option.disabled = !name;
            }
          }
          if (key === "label") showPairingAction(visible);
          if ((key === "mz" || key === "label") && expandedRow === row) renderExpanded(tr, row);
          targetCount();
        });
        td.append(input);
        if (key === "delta_mass_mz") {
          td.classList.add("target-offset");
          td.append(detailButton(row, index));
        }
      }
      tr.append(td);
    }
    const td = el("td");
    const remove = button(
      "",
      () => {
        clearPairs(row);
        removeTarget(index);
        if (expandedRow === row) expandedRow = null;
        recordEdit();
        renderTargets();
      },
      "icon-button",
      "x",
    );
    remove.dataset.hint = `刪除第 ${index + 1} 列`;
    remove.setAttribute("aria-label", remove.dataset.hint);
    td.append(remove);
    tr.append(td);
    body.append(tr);
    if (expandedRow === row) renderExpanded(tr, row);
  }
  if (focused)
    (body.querySelector(`[aria-label="${CSS.escape(focused)}"]`) ?? $("target-table"))
      .focus({ preventScroll: true });
  renderSelection();
  targetCount();
}
function pasteValues(event) {
  const text = event.clipboardData.getData("text/plain");
  if (!/[\r\n\t]/.test(text)) return;
  event.preventDefault();
  const values = text.replace(/\r\n?/g, "\n").replace(/\n$/, "").split("\n");
  const fields = [...$("target-rows").querySelectorAll(".specificity-value")];
  const start = fields.indexOf(event.target);
  if (text.includes("\t")) return editorError("未貼上。一次請只複製一欄數值。");
  if (values.length > fields.length - start)
    return editorError(`未貼上。複製了 ${values.length} 列，從這裡只能貼上 ${fields.length - start} 列。請縮小範圍。`);
  const rows = fields.slice(start, start + values.length).map(field =>
    state.targets[field.closest("tr").dataset.target]);
  applyValues(rows, i => ({ [specificity]: values[i].trim() }), "未貼上", `已貼上 ${rows.length} 列。`);
}
function advanceValue(event) {
  if (event.key !== "Enter" || event.isComposing || event.ctrlKey || event.metaKey) return;
  event.preventDefault();
  const fields = [...$("target-rows").querySelectorAll(".specificity-value")];
  const next = fields[fields.indexOf(event.target) + (event.shiftKey ? -1 : 1)];
  next?.focus();
  next?.select();
}
function detailButton(row, index) {
  const mixed = specificity === "mixed";
  const open = button(mixed ? specificityLabel(row) : "…", () => {
    expandedRow = expandedRow === row ? null : row;
    renderTargets();
    $("target-rows").querySelector(".target-delta-row")?.scrollIntoView({ block: "nearest" });
  }, "target-delta-cell");
  open.setAttribute("aria-label", `編輯${mixed ? "特異性" : " Delta Mass Δm/z"}（第 ${index + 1} 列）`);
  open.setAttribute("aria-expanded", String(expandedRow === row));
  open.dataset.hint = mixed ? specificityLabel(row) : "編輯伴隨離子、強度比與峰形";
  return open;
}
function clearPairs(standard) {
  const linked = state.targets.filter(row => row.istd_pair === standard);
  for (const row of linked) updateTarget(row, { istd_pair: null });
  if (linked.length) done(`已解除 ${linked.length} 個目標的 ISTD 配對。`);
}
const isotopeTag = /^(?:d\d+|13C\d*|15N\d*|\[(?:13C\d*|15N\d*)(?:,(?:13C\d*|15N\d*))*\])[-_ ]|[-_ ]d\d+$/i;
function uniqueNames(rows) {
  const byName = new Map();
  for (const row of rows) {
    const name = row.label.trim();
    if (name) byName.set(name, byName.has(name) ? null : row);
  }
  return byName;
}
function namePairs(visible) {
  const byName = uniqueNames(state.targets);
  const matches = new Map();
  for (const [name, standard] of byName) {
    if (!standard || standard.istd_pair) continue;
    const base = name.replace(isotopeTag, "");
    if (base === name) continue;
    const target = byName.get(base);
    if (!target || isIstd(target) || target.istd_pair) continue;
    matches.set(target, matches.has(target) ? null : standard);
  }
  const shown = new Set(visible);
  const standards = new Set(matches.values());
  return [...matches].filter(([target, standard]) =>
    shown.has(target) && shown.has(standard) && !standards.has(target) && !matches.has(standard),
  );
}
function pairTargets(pairs) {
  for (const [target, standard] of pairs) {
    updateTarget(standard, { role: "istd" });
    updateTarget(target, { istd_pair: standard });
  }
  recordEdit();
  renderTargets();
  if (pairs.length === 1) done(`已配對 ${pairs[0][0].label} 與 ${pairs[0][1].label}。`);
  else if (pairs.length) done(`已配對 ${pairs.length} 組 ISTD。`);
}
function showPairingAction(visible) {
  const action = $("target-pair");
  const pairs = namePairs(visible);
  action.hidden = !pairs.length || selection.keys.size > 0;
  action.textContent = pairs.length ? `依名稱配對 ${pairs.length} 組` : "";
  const preview = pairs.slice(0, 6).map(([target, standard]) =>
    `${target.label} → ${standard.label}`);
  if (pairs.length > preview.length) preview.push(`另有 ${pairs.length - preview.length} 組`);
  action.dataset.hint = preview.join("、");
  action.onclick = () => pairTargets(pairs);
}
function standardCheckbox(row, where, visible) {
  const input = el("input");
  input.type = "checkbox";
  input.checked = isIstd(row);
  input.setAttribute("aria-label", where);
  input.onchange = () => {
    if (!input.checked) clearPairs(row);
    updateTarget(row, { role: input.checked ? "istd" : "analyte", istd_pair: null });
    pairTargets(input.checked ? namePairs(visible).filter(([, standard]) => row === standard) : []);
  };
  return input;
}
function pairingSelect(row, where, standards) {
  const input = el("select");
  input.setAttribute("aria-label", where);
  input.append(new Option("未配對", ""));
  for (const standard of standards) {
    const name = standard.label.trim();
    const option = new Option(name, name, false, row.istd_pair === standard);
    option.disabled = !name;
    input.append(option);
  }
  input.onchange = () => {
    updateTarget(row, { istd_pair: standards[input.selectedIndex - 1] ?? null });
    recordEdit();
    renderTargets();
  };
  return input;
}
function renderExpanded(tr, row) {
  tr.nextElementSibling?.classList.contains("target-delta-row") &&
    tr.nextElementSibling.remove();
  const ions = row.ions;
  const detail = el("tr", undefined, "target-delta-row");
  const td = el("td");
  td.colSpan = tr.cells.length;
  const refresh = () => {
    if (specificity === "mixed") {
      const cell = tr.querySelector(".target-delta-cell");
      cell.textContent = cell.dataset.hint = specificityLabel(row);
    } else tr.querySelector(".specificity-value").value = row.delta_mass_mz;
    $("target-editor-error").hidden = true;
    recordEdit();
    targetCount();
  };
  if (specificity === "mixed") {
    const fields = el("div", undefined, "target-custom");
    for (const [key, name, , , list] of [specificityColumns.cid_nl_loss_da, specificityColumns.product_mz]) {
      const label = el("label", name);
      const input = el("input");
      input.inputMode = "decimal";
      input.value = row[key] || "";
      input.setAttribute("list", list);
      input.oninput = () => {
        updateTarget(row, { [key]: input.value.trim() });
        refresh();
      };
      label.append(input);
      fields.append(label);
    }
    fields.append(el("span", "只填要比對的條件。填了多項時，同一峰須全部符合。", "subtle"));
    td.append(fields);
  }
  const mz = Number(row.mz);
  td.append(
    deltaMassEditor({
      ions,
      base: `${row.label || "此目標"} · 基準＝目標 m/z（定量）${Number.isFinite(mz) && mz > 0 ? ` ${row.mz}` : ""}`,
      baseMz: Number.isFinite(mz) && mz > 0 ? mz : null,
      allowNegative: true,
      showShape: true,
      optional: specificity === "mixed",
      onChange: () => {
        row.offsetDraft = null;
        refresh();
      },
    }),
  );
  detail.append(td);
  tr.after(detail);
}
function renderSharedSettings() {
  const grid = $("target-delta-settings");
  grid.replaceChildren();
  for (const [key, text] of [
    ["mz_tolerance_ppm", "m/z 容差（ppm）"],
    ["apex_floor_sec", "峰頂可相差（秒）"],
    ["scan_interval_multiplier", "或幾個掃描間隔"],
    ["shape_window_sec", "峰頂前後各（秒）"],
    ["min_shape_r", "峰形相關 r ≥"],
  ]) {
    const label = el("label", text);
    const input = el("input");
    input.type = "number";
    input.step = "any";
    input.value = deltaSettings[key] ?? "";
    input.addEventListener("input", () => {
      deltaSettings[key] =
        input.value === "" ? null : Number(input.value);
      recordEdit(input);
    });
    label.append(input);
    grid.append(label);
  }
}
function specificityProblem(row) {
  const positive = value => Number.isFinite(Number(value)) && Number(value) > 0;
  const loss = row.cid_nl_loss_da;
  if (active("cid_nl_loss_da") && loss &&
      (!positive(loss) || (row.mz && Number(loss) >= Number(row.mz))))
    return { message: "NL 中性丟失須大於 0 且小於目標 m/z。" };
  if (active("product_mz") && row.product_mz && !positive(row.product_mz))
    return { message: "PI 產物離子 m/z 須大於 0。" };
  if (!active("delta_mass_mz")) return null;
  if (row.offsetDraft != null) return { message: offsetHint };
  const issue = ionProblem(row.ions, { allowNegative: true, baseMz: Number(row.mz) });
  return issue && { issue, message: issue.message };
}
function targetListError(rows = state.targets) {
  for (const row of rows) {
    const problem = specificityProblem(row);
    if (problem)
      return { row, issue: problem.issue, message: `${row.label || "未命名目標"}：${problem.message}` };
  }
  return null;
}
function editorError(message) {
  const error = $("target-editor-error");
  error.textContent = message;
  error.hidden = false;
  error.scrollIntoView({ block: "nearest" });
}
function applyValues(rows, values, failure, success) {
  const changes = rows.map((row, index) => {
    const { delta_mass_mz, ...change } = values(index);
    if (delta_mass_mz !== undefined)
      Object.assign(change, offsetValues(delta_mass_mz, row.ions));
    return change;
  });
  const problem = targetListError(rows.map((row, i) => ({ ...row, ...changes[i] })));
  if (problem) return editorError(`${failure}。${problem.message}`);
  rows.forEach((row, i) => updateTarget(row, changes[i]));
  $("target-editor-error").hidden = true;
  recordEdit();
  renderTargets();
  done(success);
}
const bulkFields = [
  ["target-bulk-cid", "cid_nl_loss_da"],
  ["target-bulk-pi", "product_mz"],
  ["target-bulk-delta", "delta_mass_mz"],
];
function bulkChanges(ms1Only) {
  const changes = {};
  for (const [id, key] of bulkFields) {
    const field = $(id);
    if (active(key) && (ms1Only || field.value.trim() !== field.defaultValue))
      changes[key] = ms1Only ? "" : field.value.trim();
  }
  return changes;
}
function previewBulk() {
  if ($("target-bulk").hidden) return;
  const changes = bulkChanges(false);
  const fields = Object.keys(changes);
  const rows = [...selection.keys];
  const affected = rows.filter(row => fields.some(key => String(row[key] || "") !== changes[key]));
  for (const [id, key] of bulkFields)
    $(id).parentElement.toggleAttribute("data-changing", fields.includes(key));
  $("target-selection").textContent = fields.length
    ? `將更新 ${affected.length} / ${rows.length} 列` : `已選 ${rows.length} 個目標`;
  $("target-bulk-apply").disabled = !affected.length;
  $("target-bulk-apply").dataset.hint = fields.length
    ? fields.map(key => (changes[key] ? "設定 " : "清除 ") + specificityColumns[key][1]).join("、")
    : "只套用改過的欄位，其餘條件不變";
}
function applyBulk(ms1Only) {
  const rows = [...selection.keys];
  if (!rows.length) return;
  const changes = bulkChanges(ms1Only);
  if (!Object.keys(changes).length) return;
  applyValues(rows, () => changes, "未套用",
    ms1Only
      ? `已將 ${rows.length} 個目標設為 MS1 only。`
      : `已套用到 ${rows.length} 個目標。`,
  );
}
export function renderTargetSuggestions() {
  const { cid_nl_losses, product_ions } = state.config.targeted_specificity;
  function suggestions(id, entries, field) {
    $(id).replaceChildren(...entries.map(entry => {
      const option = el("option");
      option.value = String(entry[field]);
      option.label = entry.name;
      return option;
    }));
  }
  suggestions("cid-nl-losses", cid_nl_losses, "loss_da");
  suggestions("target-product-ions", product_ions, "product_mz");
}
let editingList, previewRow, lastCell;
let edits = [], position = 0, typing;
function snapshot() {
  return structuredClone({
    targets: state.targets, deltaSettings, specificity,
    dirty: state.dirty.targeted,
    preview: state.targets.indexOf(previewRow),
  });
}
function historyControls() {
  $("target-undo").disabled = position === 0;
  $("target-redo").disabled = position === edits.length - 1;
}
function recordEdit(field = null, changed = true) {
  if (field && typing === field) return;
  if (changed) dirtyTargeted();
  position++;
  typing = field;
  edits.splice(position, edits.length, snapshot());
  historyControls();
}
function restoreEdit(index) {
  if (!edits[index]) return;
  typing = null;
  position = index;
  const saved = structuredClone(edits[index]);
  const rows = saved.targets.map(row => targetDraft(row, row.ions));
  const references = new Map(saved.targets.map((row, i) => [row, rows[i]]));
  for (const row of rows)
    if (references.has(row.istd_pair)) row.istd_pair = references.get(row.istd_pair);
  setTargets(rows);
  editingList = rows;
  previewRow = rows[saved.preview];
  deltaSettings = saved.deltaSettings;
  specificity = saved.specificity;
  expandedRow = lastCell = null;
  selection.clear();
  selection.cursor = null;
  if (!visibleTargets().length) $("target-filter").value = "";
  $("target-editor-error").hidden = true;
  renderSharedSettings();
  renderTargets();
  dirtyTargeted(saved.dirty);
  historyControls();
}
let tableTop = 0;
function openTargetEditor(index) {
  const dialog = $("target-editor");
  const resume = index === undefined && editingList === state.targets;
  editingList = state.targets;
  previewRow = state.targets[index];
  edits = [snapshot()];
  position = 0;
  historyControls();
  selection.clear();
  if (!resume) {
    $("target-filter").value = "";
    $("target-delta-advanced").open = false;
    expandedRow = lastCell = null;
    tableTop = 0;
  } else if (!visibleTargets().length) {
    $("target-filter").value = "";
    tableTop = 0;
  }
  $("target-editor-error").hidden = true;
  renderSharedSettings();
  renderTargets();
  dialog.showModal();
  $("target-table").scrollTop = tableTop;
  if (previewRow)
    return $("target-rows").querySelector(`tr[data-target="${index}"] input`)?.focus();
  if (lastCell) {
    const tr = $("target-rows").querySelector(`tr[data-target="${state.targets.indexOf(lastCell.row)}"]`);
    const field = tr?.cells[lastCell.column]?.querySelector("input,select,.target-delta-cell");
    if (field) return field.focus({ preventScroll: true });
  }
  $("target-filter").focus({ preventScroll: true });
  $("target-filter").select();
}

export function bindTargeted() {
  $("targeted-form").addEventListener("input", () => dirtyTargeted());

  bindJobButton($("targeted-start"), async () => {
    if (blockedStart("targeted")) return;
    await refreshFolder("targeted");
    return analysis.start("targeted", {
      settings: settingsValues(),
      ...targetedListValues(),
      output_dir: $("t-output_dir").value,
    });
  });

  bindSettingsSave($("target-save"), "targeted", saveTargeted, () => dirtyTargeted(false));

  $("target-new").onclick = () => {
    shareRawDir("t-data_dir", "");
    $("t-injection_order_source").value = "";
    updateTargetedSettings({ data_dir: "", injection_order_source: "" });
    $("target-result").hidden = true;
    dirtyTargeted();
    focusField("t-data_dir");
  };
  $("targeted-data").addEventListener("input", (event) => {
    if (
      event.target.id === "t-data_dir" &&
      event.target.value !== event.target.dataset.batchPath
    ) {
      if ($("t-injection_order_source").value)
        done("已清空前一個 RAW 資料夾的上機資訊。");
      $("t-injection_order_source").value = "";
      event.target.dataset.batchPath = event.target.value;
      sampleMetadata.clear("targeted");
      shareRawDir("u-raw_dir", event.target.value);
    }
  });
  $("target-edit").onclick = () => openTargetEditor();
  $("target-release").onclick = () => {
    selection.clear();
    renderSelection();
    $("target-filter").focus();
  };
  $("target-undo").onclick = () => restoreEdit(position - 1);
  $("target-redo").onclick = () => restoreEdit(position + 1);
  bindDraft($("target-editor"), {
    title: "捨棄目標清單修改？",
    message: "目標清單與判定條件會回到開啟時的設定。",
    dirty: () => position > 0,
    discard: () => restoreEdit(0),
    primary: () => $("target-editor-done"),
  });
  $("target-editor").addEventListener("focusout", event => {
    if (typing !== event.target) return;
    edits[position] = snapshot();
    typing = null;
  });
  $("target-editor").addEventListener("keydown", event => {
    if (!(event.ctrlKey || event.metaKey) || event.target.matches("input, textarea")) return;
    const key = event.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    event.preventDefault();
    restoreEdit(position + (key === "y" || event.shiftKey ? 1 : -1));
  });
  $("target-editor").addEventListener("close", () => {
    edits = [];
    typing = null;
    if (!previewRow) return;
    const index = state.targets.indexOf(previewRow);
    const buttons = $("target-preview").querySelectorAll("button");
    (buttons[Math.min(index, TARGETS_SHOWN)] || $("target-edit")).focus({ preventScroll: true });
    previewRow = null;
  });
  $("target-table").onscroll = () => {
    if ($("target-editor").open) tableTop = $("target-table").scrollTop;
  };
  $("target-rows").addEventListener("focusin", event => {
    const tr = event.target.closest("tr[data-target]");
    if (tr) lastCell = { row: state.targets[tr.dataset.target], column: event.target.closest("td").cellIndex };
  });
  $("target-filter").oninput = () => {
    selection.clear();
    expandedRow = lastCell = null;
    $("target-table").scrollTop = 0;
    renderTargets();
  };
  $("target-filter").onkeydown = event => {
    if (event.key !== "Enter" || event.isComposing || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    $("target-rows").querySelector("tr[data-target] input")?.focus();
  };
  selection.bind($("target-rows"));
  for (const option of $("target-specificity").querySelectorAll("button"))
    option.onclick = () => {
      const next = option.dataset.field;
      if (specificity === next) return;
      const changed = bulkFields.some(([, key]) =>
        active(key) !== active(key, next) && state.targets.some(row => row[key]),
      );
      specificity = next;
      expandedRow = lastCell = null;
      recordEdit(null, changed);
      if (!visibleTargets().length) $("target-filter").value = "";
      $("target-editor-error").hidden = true;
      renderTargets();
    };
  $("target-bulk").oninput = previewBulk;
  $("target-bulk").onkeydown = event => {
    if (event.key === "Enter" && !event.isComposing && !event.ctrlKey && !event.metaKey && event.target.matches("input")) {
      event.preventDefault();
      $("target-bulk-apply").click();
    }
  };
  $("target-bulk-apply").onclick = () => applyBulk(false);
  $("target-bulk-ms1").onclick = () => applyBulk(true);
  $("target-add").onclick = () => {
    $("target-filter").value = "";
    selection.clear();
    expandedRow = null;
    addTarget(targetDraft({
      label: "",
      mz: "",
      expected_rt_min: "",
      role: "analyte",
      istd_pair: null,
      cid_nl_loss_da: "",
      product_mz: "",
    }));
    recordEdit();
    renderTargets();
    $("target-rows")
      .querySelector("tr[data-target]:last-of-type input")
      ?.focus();
  };
  $("target-editor-done").onclick = () => {
    const problem = targetListError();
    $("target-editor-error").hidden = true;
    if (!problem) return $("target-editor").close();
    if (problem.issue && problem.row === expandedRow)
      return showIonProblem($("target-rows").querySelector(".delta-editor"), problem.issue, true);
    editorError(problem.message);
  };
  bindAction($("target-export"), async () => {
    const list = targetedListValues();
    const path = await pickPath(
      "save-targets",
      `${$("t-output_dir").value.replace(/[\\/]+$/, "")}\\targets.xlsx`,
    );
    if (!path) return;
    const result = await api("/api/targets/export", {
      path,
      ...list,
    });
    done(result.message);
  });
  bindListUpload("target", previewTargetFiles);
  $("target-from-example").onclick = () =>
    act(async () => {
      const blob = await fetch("/examples/targets.xlsx").then((response) => {
        if (!response.ok) throw new Error("無法讀取範例清單。");
        return response.blob();
      });
      const upload = await readListFile([new File([blob], "targets.xlsx")]);
      const result = await api("/api/targets/upload", upload);
      loadTargets(result);
      targetCount();
      dirtyTargeted();
      $("target-import-status").textContent = "";
      openTargetEditor();
      done("已載入範例清單，請改成你的目標。");
    });

  $("target-import-preview").addEventListener("close", () => {
    pendingTargetImport = null;
  });
  $("target-import-confirm").onclick = () => {
    if (!pendingTargetImport || isBusy()) return;
    const result = pendingTargetImport;
    pendingTargetImport = null;
    loadTargets(result);
    targetCount();
    dirtyTargeted();
    $("target-import-preview").close();
    done(`已匯入 ${state.targets.length} 個目標。`);
  };
}
