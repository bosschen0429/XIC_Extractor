import { selectView } from "./analysis_setup.js";
import { analysis, state } from "./analysis_state.js";
import { $, bindJobButton, el, focusField, status } from "./analysis_ui.js";
import { bindResponse } from "./response_monitor.js";

export const toolJobs = new Set(["timeline", "replay", "response", "exclusion"]);

function statusMode(mode) {
  $("tool-replay").hidden = mode !== "replay";
  $("tool-response").hidden = mode !== "response";
  $("status-batch").hidden = mode !== "timeline";
  if (mode === "response" && !$("response-folder").value && $("timeline-raw").value)
    $("response-folder").value = $("timeline-raw").value;
  if (mode === "timeline" && !$("timeline-raw").value && $("response-folder").value)
    $("timeline-raw").value = $("response-folder").value;
  for (const button of document.querySelectorAll("[data-status-mode]"))
    button.setAttribute("aria-pressed", String(button.dataset.statusMode === mode));
}

export function showTool(tool) {
  if (tool === "replay" || tool === "response") {
    statusMode(tool);
    tool = "timeline";
  }
  for (const button of document.querySelectorAll(".tools-nav [data-tool]"))
    button.setAttribute("aria-current", button.dataset.tool === tool ? "page" : "false");
  for (const panel of document.querySelectorAll(".tool-panel"))
    panel.hidden = panel.id !== `tool-${tool}`;
}
export function openTools(tool) {
  const output = $("timeline-output");
  if (!output.value) output.value = $("u-output_dir")?.value || "";
  const rawDir =
    (state.view === "targeted"
      ? $("t-data_dir")?.value || $("u-raw_dir")?.value
      : $("u-raw_dir")?.value || $("t-data_dir")?.value) || "";
  for (const id of ["timeline-raw", "response-folder"]) {
    const field = $(id);
    if (field && !field.value && rawDir) field.value = rawDir;
  }
  selectView("tools");
  if (tool === "timeline") statusMode(tool);
  if (tool) showTool(tool);
}
export const toolShown = (tool) =>
  state.view === "tools" &&
  document.body.dataset.mode === "setup" &&
  !$(`tool-${tool}`).hidden &&
  (tool !== "timeline" || !$("status-batch").hidden) &&
  (!["replay", "response"].includes(tool) || !$("tool-timeline").hidden);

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
  bindResponse(readerReady);
  $("open-tools").onclick = () => openTools();
  for (const button of document.querySelectorAll("[data-status-mode]"))
    button.onclick = () => statusMode(button.dataset.statusMode);
  const replay = $("replay-file");
  replay.addEventListener("input", () => { $("replay-result").hidden = true; });
  bindJobButton($("replay-start"), async () => {
    $("replay-result").hidden = true;
    $("replay-error").hidden = true;
    if (!readerReady()) return;
    try {
      await analysis.start("replay", {
        raw_file: replay.value.trim(),
        dll_dir: state.config.settings.dll_dir,
      });
    } catch (error) {
      failure("replay-error", error.message);
    }
  });
  for (const button of document.querySelectorAll(".tools-nav [data-tool]"))
    button.addEventListener("click", () => showTool(button.dataset.tool));

  bindJobButton($("timeline-start"), async () => {
    $("timeline-error").hidden = true;
    try {
      await analysis.start("timeline", {
        raw_dir: $("timeline-raw").value.trim(),
        output_dir: $("timeline-output").value.trim(),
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
const middle = (text, size = 24) =>
  text.length <= size ? text : `${text.slice(0, 11)}…${text.slice(-(size - 12))}`;

export function renderTimeline(result, downloads) {
  const host = $("timeline-result");
  host.hidden = false;
  const summary = el(
    "p",
    `${result.injection_count} 針 · ` +
      (result.attention_count ? `${result.attention_count} 針需留意` : "沒有需留意的針"),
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
    ...labels.map((label) => [label, "起點與前後同方法針的差距；標色：明顯偏離"]),
    ["長度 min", "這一針的採集長度；標色：短方法後緊接長方法"],
    ["間隔 min", "前一針結束到這一針開始"],
    ["開始", "採集開始時間"],
  ]) {
    const cell = el("th", text);
    if (title) cell.title = title;
    header.append(cell);
  }
  table.append(header);
  for (const row of result.rows || []) {
    const line = el("tr");
    if (row.attention) line.className = "flagged";
    const reasons = row.attention ? row.attention.split("；") : [];
    const length = el("td", minutes(row.run_length_min), "num");
    if (row.possibly_perturbed) {
      length.classList.add("unusual");
      length.title = "短方法後緊接長方法";
    }
    const raw = el("td", middle(String(row.raw_stem)), "mono");
    raw.title = row.raw_stem;
    line.append(el("td", String(row.injection_order), "num"), raw);
    for (const label of labels) {
      const value = row[`${label} start vs neighbours`];
      const cell = el(
        "td",
        value == null || value === "" ? "—" : Number(value).toFixed(2),
        "num",
      );
      if (reasons.some((reason) => reason.startsWith(`${label} 起點`))) {
        cell.classList.add("unusual");
        cell.title = "起點明顯偏離前後同方法針";
      }
      line.append(cell);
    }
    line.append(
      length,
      el("td", minutes(row.idle_min), "num"),
      el("td", clock(row.acquisition_start), "num"),
    );
    table.append(line);
  }
  const scroll = el("div", undefined, "table-scroll");
  scroll.append(table);
  host.replaceChildren(head, scroll);
}
