import {
  refreshFolder,
  renderConflicts,
  sampleMetadata,
  samplePages,
} from "./analysis_samples.js";
import {
  deltaMassEditor,
  formatOffsets,
  ionsError,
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
  setDeltaMass,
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
      : "匯入";
    const body = $("target-import-rows");
    body.replaceChildren();
    for (const row of result.targets) {
      const tr = document.createElement("tr");
      tr.append(
        el("td", row.label),
        el("td", row.mz, "num"),
        el("td", row.expected_rt_min, "num"),
        el("td", row.role === "istd" ? "ISTD" : "Analyte"),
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
function targetIons(row) {
  return state.deltaMass.ions.get(row) || [];
}
function setTargetIons(row, ions) {
  if (ions.length) state.deltaMass.ions.set(row, ions);
  else state.deltaMass.ions.delete(row);
  updateTarget(row, { delta_mass_mz: formatOffsets(ions) });
}
export function loadDeltaMass(payload) {
  setDeltaMass(payload);
  for (const row of state.targets) {
    if (state.deltaMass.ions.has(row) || !String(row.delta_mass_mz || "").trim())
      continue;
    try {
      state.deltaMass.ions.set(row, ionsForOffsets(parseOffsets(row.delta_mass_mz)));
    } catch {
    }
  }
}
function deltaText(row) {
  try {
    return parseOffsets(row.delta_mass_mz).map(ionName).join(", ");
  } catch {
    return String(row.delta_mass_mz || "");
  }
}
export function specificityLabel(row) {
  const loss = String(row.cid_nl_loss_da || "").trim();
  const product = String(row.product_mz || "").trim();
  const delta = deltaText(row);
  const parts = [];
  if (loss) parts.push(`CID-NL ${loss}`);
  if (product) parts.push(`PI ${product}`);
  if (delta) parts.push(`Delta Mass ${delta}`);
  return parts.join(" ＋ ") || "MS1 only";
}
function deltaMassPayload() {
  const ions = Object.fromEntries(
    state.targets
      .filter((row) => targetIons(row).length)
      .map((row) => [row.label, targetIons(row)]),
  );
  return { settings: state.deltaMass.settings, ions };
}
function targetedListValues() {
  return { targets: state.targets, delta_mass: deltaMassPayload() };
}
const TARGETS_SHOWN = 4;
export function targetCount() {
  const istd = state.targets.filter(isIstd).length;
  $("target-count").textContent = state.targets.length
    ? `${state.targets.length} 個，${istd} 個 ISTD`
    : "尚未載入目標";
  $("target-start").hidden = Boolean(state.targets.length);
  $("target-edit-label").textContent = state.targets.length
    ? "編輯"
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
    ["特異性 (NL / PI / Δm/z)", ""],
    ["ISTD 配對", ""],
  ])
    head.append(el("th", label, cls));
  const thead = el("thead");
  thead.append(head);
  const body = el("tbody");
  const labels = window.XicInspector.distinctLabels(state.targets.map(row => row.label).filter(Boolean));
  for (const [index, row] of state.targets.slice(0, TARGETS_SHOWN).entries()) {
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
    const show = button(`＋${more}`, () => openTargetEditor(TARGETS_SHOWN), "text-button");
    show.dataset.analysisIdle = "";
    show.dataset.hint = `查看其餘 ${more} 個目標`;
    show.setAttribute("aria-label", show.dataset.hint);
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
  return state.targets.filter(
    (row) =>
      !filter ||
      [row.label, row.istd_pair, row.mz, specificityLabel(row)]
        .join(" ")
        .toLowerCase()
        .includes(filter),
  );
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
  $("target-bulk").classList.toggle("reserved", !count);
  if (count) {
    for (const [id, key] of bulkFields) {
      const field = $(id);
      const values = new Set(Array.from(selection.keys, row => row[key] || ""));
      field.placeholder = values.size > 1 ? "多種值" : "—";
      field.value = field.defaultValue = values.size === 1 ? [...values][0] : "";
    }
  }
  for (const tr of rows)
    tr.classList.toggle(
      "selected",
      selection.keys.has(state.targets[Number(tr.dataset.target)]),
    );
}
const targetColumns = [
  ["label", "名稱"],
  ["pairing", "角色／ISTD 配對", "", "ISTD 配對"],
  ["mz", "m/z", "num"],
  ["expected_rt_min", "預期 RT（min）", "num", "RT (min)"],
  ["cid_nl_loss_da", "CID-NL 中性丟失（Da）", "num", "NL (Da)"],
  ["product_mz", "PI 產物離子（m/z）", "num", "PI (m/z)"],
  ["delta_mass_mz", "Delta Mass Δm/z", "num", "Δm/z"],
];
function renderTargets() {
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
  for (const [, label, cls, short] of targetColumns) {
    const th = el("th", short || label, cls);
    if (short) th.dataset.hint = label;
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
    for (const [key, label, cls] of targetColumns) {
      const td = el("td", undefined, cls);
      const where = `${label}（第 ${index + 1} 列）`;
      if (key === "delta_mass_mz") {
        const open = button(
          deltaText(row) || "—",
          () => {
            expandedRow = expandedRow === row ? null : row;
            renderTargets();
          },
          "target-delta-cell",
        );
        open.setAttribute("aria-label", `編輯 Delta Mass Δm/z（第 ${index + 1} 列）`);
        open.setAttribute("aria-expanded", String(expandedRow === row));
        td.append(open);
      } else if (key === "pairing") {
        td.append(pairingSelect(row, where));
      } else {
        const input = el("input");
        input.setAttribute("aria-label", where);
        input.value = row[key] || "";
        if (key !== "label") input.inputMode = "decimal";
        if (key === "cid_nl_loss_da" || key === "product_mz") {
          input.setAttribute("list", key === "product_mz" ? "target-product-ions" : "cid-nl-losses");
          input.placeholder = "—";
        }
        input.addEventListener("input", () => {
          updateTarget(row, {
            [key]: key === "label" ? input.value : input.value.trim(),
          });
          if (key === "mz" && expandedRow === row) renderExpanded(tr, row);
          dirtyTargeted();
          targetCount();
        });
        td.append(input);
      }
      tr.append(td);
    }
    const td = el("td");
    const remove = button(
      "",
      () => {
        setTargetIons(row, []);
        removeTarget(index);
        if (expandedRow === row) expandedRow = null;
        dirtyTargeted();
        renderTargets();
      },
      "icon-button",
      "x",
    );
    remove.setAttribute("aria-label", `刪除第 ${index + 1} 列`);
    remove.dataset.hint = "刪除這一列";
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
function pairingSelect(row, where) {
  const input = el("select");
  input.setAttribute("aria-label", where);
  const choices = [
    ["", "未配對"],
    ["role:istd", "此列是 ISTD"],
  ];
  for (const standard of state.targets.filter(isIstd))
    if (standard !== row) choices.push([`pair:${standard.label}`, standard.label]);
  const value = isIstd(row)
    ? "role:istd"
    : row.istd_pair
      ? `pair:${row.istd_pair}`
      : "";
  if (!choices.some(([key]) => key === value))
    choices.push([value, `${row.istd_pair}（請重新選擇）`]);
  for (const [key, label] of choices) {
    const option = el("option", label);
    option.value = key;
    input.append(option);
  }
  input.value = value;
  input.addEventListener("input", () => {
    updateTarget(row, {
      role: input.value === "role:istd" ? "istd" : "analyte",
      istd_pair: input.value.startsWith("pair:") ? input.value.slice(5) : "",
    });
    dirtyTargeted();
    renderTargets();
  });
  return input;
}
function renderExpanded(tr, row) {
  tr.nextElementSibling?.classList.contains("target-delta-row") &&
    tr.nextElementSibling.remove();
  if (!state.deltaMass.ions.has(row)) state.deltaMass.ions.set(row, []);
  const ions = state.deltaMass.ions.get(row);
  const detail = el("tr", undefined, "target-delta-row");
  const td = el("td");
  td.colSpan = targetColumns.length + 2;
  const mz = Number(row.mz);
  td.append(
    deltaMassEditor({
      ions,
      base: `${row.label || "此目標"} · 基準＝目標 m/z（定量）${Number.isFinite(mz) && mz > 0 ? ` ${row.mz}` : ""}`,
      baseMz: Number.isFinite(mz) && mz > 0 ? mz : null,
      allowNegative: true,
      showShape: true,
      empty: "尚未啟用；加第一個伴隨離子即啟用。",
      onChange: () => {
        const valid = ions.filter((ion) => Number.isFinite(ion.offset_mz));
        updateTarget(row, { delta_mass_mz: formatOffsets(valid) });
        const cell = tr.querySelector(".target-delta-cell");
        cell.lastChild.textContent = deltaText(row) || "—";
        dirtyTargeted();
        targetCount();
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
    ["apex_floor_sec", "共洗脫容差下限（秒）"],
    ["scan_interval_multiplier", "掃描間隔倍數"],
    ["shape_window_sec", "峰形比對半窗（秒）"],
    ["min_shape_r", "最低峰形 r"],
  ]) {
    const label = el("label", text);
    const input = el("input");
    input.type = "number";
    input.step = "any";
    input.value = state.deltaMass.settings[key] ?? "";
    input.addEventListener("input", () => {
      state.deltaMass.settings[key] =
        input.value === "" ? null : Number(input.value);
      dirtyTargeted();
    });
    label.append(input);
    grid.append(label);
  }
}
function targetListError() {
  for (const row of state.targets) {
    const ions = targetIons(row);
    if (!ions.length) continue;
    const problem = ionsError(ions, { allowNegative: true });
    if (problem) return `${row.label || "未命名目標"}：${problem}`;
  }
  return "";
}
const bulkFields = [
  ["target-bulk-cid", "cid_nl_loss_da"],
  ["target-bulk-pi", "product_mz"],
  ["target-bulk-delta", "delta_mass_mz"],
];
function applyBulk(ms1Only) {
  const rows = [...selection.keys];
  if (!rows.length) return;
  const changes = {};
  for (const [id, key] of bulkFields) {
    const field = $(id);
    if (ms1Only || field.value.trim() !== field.defaultValue)
      changes[key] = ms1Only ? "" : field.value.trim();
  }
  if (!Object.keys(changes).length) return;
  const { delta_mass_mz, ...ms2 } = changes;
  const offsets = delta_mass_mz ? parseOffsets(delta_mass_mz) : [];
  for (const row of rows) {
    updateTarget(row, ms2);
    if (delta_mass_mz !== undefined) setTargetIons(row, ionsForOffsets(offsets, targetIons(row)));
  }
  dirtyTargeted();
  renderTargets();
  done(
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
let tableTop = 0;
function openTargetEditor(index) {
  const dialog = $("target-editor");
  const resume = index === undefined && editingList === state.targets;
  editingList = state.targets;
  previewRow = state.targets[index];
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
  $("target-editor").addEventListener("close", () => {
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
  $("target-bulk-apply").onclick = () => act(() => applyBulk(false));
  $("target-bulk-ms1").onclick = () => act(() => applyBulk(true));
  $("target-add").onclick = () => {
    $("target-filter").value = "";
    selection.clear();
    expandedRow = null;
    addTarget({
      label: "",
      mz: "",
      expected_rt_min: "",
      role: "analyte",
      istd_pair: "",
      cid_nl_loss_da: "",
      product_mz: "",
      delta_mass_mz: "",
    });
    dirtyTargeted();
    renderTargets();
    $("target-rows")
      .querySelector("tr[data-target]:last-of-type input")
      ?.focus();
  };
  $("target-editor-done").onclick = () => {
    const problem = targetListError();
    $("target-editor-error").textContent = problem;
    $("target-editor-error").hidden = !problem;
    if (problem) $("target-editor-error").scrollIntoView({ block: "nearest" });
    else $("target-editor").close();
  };
  bindAction($("target-export"), async () => {
    const path = await pickPath(
      "save-targets",
      `${$("t-output_dir").value.replace(/[\\/]+$/, "")}\\targets.xlsx`,
    );
    if (!path) return;
    const result = await api("/api/targets/export", {
      path,
      ...targetedListValues(),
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
      setTargets(result.targets);
      loadDeltaMass(result.delta_mass);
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
    setTargets(result.targets);
    loadDeltaMass(result.delta_mass);
    targetCount();
    dirtyTargeted();
    $("target-import-preview").close();
    done(`已匯入 ${state.targets.length} 個目標。`);
  };
}
