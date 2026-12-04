import { selectView } from "./analysis_setup.js";
import { analysis, state } from "./analysis_state.js";
import { $, bindJobButton, el, focusField, status } from "./analysis_ui.js";

export const toolJobs = new Set(["timeline", "exclusion"]);

export function showTool(tool) {
  for (const button of document.querySelectorAll(".tools-nav [data-tool]"))
    button.setAttribute("aria-current", button.dataset.tool === tool ? "page" : "false");
  for (const panel of document.querySelectorAll(".tool-panel"))
    panel.hidden = panel.id !== `tool-${tool}`;
}
export function openTools(tool) {
  const output = $("timeline-output");
  if (!output.value) output.value = $("u-output_dir")?.value || "";
  selectView("tools");
  if (tool) showTool(tool);
}
export const toolShown = (tool) =>
  state.view === "tools" &&
  document.body.dataset.mode === "setup" &&
  !$(`tool-${tool}`).hidden;

function readerReady() {
  const reader = state.config.thermo_reader;
  if (!reader.dll_errors.length && !reader.dotnet_errors.length) return true;
  focusField("reader-setup");
  status("請先準備 RawFileReader。", true);
  return false;
}

function failure(id, message) {
  $(id).textContent = message;
  $(id).hidden = false;
}

export function bindTools() {
  $("open-tools").onclick = () => openTools();
  for (const button of document.querySelectorAll(".tools-nav [data-tool]"))
    button.addEventListener("click", () => showTool(button.dataset.tool));

  bindJobButton($("timeline-start"), async () => {
    $("timeline-error").hidden = true;
    if (!readerReady()) return;
    const sld = $("timeline-sld").value.trim();
    try {
      await analysis.start("timeline", {
        raw_dir: $("timeline-raw").value.trim(),
        output_dir: $("timeline-output").value.trim(),
        sld: sld ? [sld] : [],
        dll_dir: state.config.settings.dll_dir,
      });
    } catch (error) {
      failure("timeline-error", error.message);
    }
  });

  bindJobButton($("exclusion-start"), async () => {
    $("exclusion-error").hidden = true;
    const recipeField = $("exclusion-recipe");
    const recipe = recipeField.value.trim();
    if (!recipe) {
      recipeField.focus();
      failure("exclusion-error", "請選擇排除清單配方。");
      return;
    }
    if (!readerReady()) return;
    try {
      await analysis.start("exclusion", {
        recipe,
        blank_raw: $("exclusion-blank").value.trim(),
        dll_dir: state.config.settings.dll_dir,
      });
    } catch (error) {
      failure("exclusion-error", error.message);
    }
  });
}

const minutes = (value) =>
  value == null || value === "" ? "—" : Number(value).toFixed(1);
const clock = (value) =>
  value ? String(value).replace("T", " ").slice(5, 16) : "—";

export function renderTimeline(result, downloads) {
  const host = $("timeline-result");
  host.hidden = false;
  const summary = el(
    "p",
    `${result.injection_count} 針` +
      (result.duplicate_copy_count
        ? `（另有 ${result.duplicate_copy_count} 個重複複本）`
        : "") +
      ` · ${result.flagged_count} 針可能受擾動`,
    "tool-result-summary",
  );
  const head = el("div", undefined, "tool-result-head");
  head.append(summary, downloads);
  const labels = result.trace_labels || [];
  const table = el("table", undefined, "timeline-table");
  const header = el("tr");
  for (const [text, title] of [
    ["#", "上機順序"],
    ["RAW", ""],
    ["開始", "採集開始時間"],
    ["長度 min", "這一針的採集長度"],
    ["前一針", "時間上緊鄰的前一針與其長度"],
    ["間隔 min", "前一針結束到這一針開始"],
    ["可能受擾動", "短方法後緊接長方法；門檻是提示，不是判定"],
    ...labels.map((label) => [label, "起點與前後同方法進樣的差距"]),
  ]) {
    const cell = el("th", text);
    if (title) cell.title = title;
    header.append(cell);
  }
  table.append(header);
  for (const row of result.rows || []) {
    const line = el("tr");
    if (row.possibly_perturbed) line.className = "flagged";
    const previous = row.previous_raw_stem
      ? `${row.previous_raw_stem}（${minutes(row.previous_run_length_min)}）`
      : "—";
    for (const [value, cls] of [
      [row.injection_order, "num"],
      [row.raw_stem, "mono"],
      [clock(row.acquisition_start), "num"],
      [minutes(row.run_length_min), "num"],
      [previous, "mono"],
      [minutes(row.idle_min), "num"],
      [row.possibly_perturbed ? "是" : "", ""],
      ...labels.map((label) => {
        const value = row[`${label} start vs neighbours`];
        return [
          value == null || value === "" ? "—" : Number(value).toFixed(2),
          "num",
        ];
      }),
    ])
      line.append(el("td", String(value), cls));
    table.append(line);
  }
  const scroll = el("div", undefined, "table-scroll");
  scroll.append(table);
  host.replaceChildren(head, scroll);
}
