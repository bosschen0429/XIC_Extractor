import { selectView } from "./analysis_setup.js";
import { analysis, state } from "./analysis_state.js";
import { $, bindJobButton, focusField, status } from "./analysis_ui.js";
import { bindInstrumentCheck, readerMissing } from "./instrument_check.js";

export const toolJobs = new Set(["instrument", "exclusion"]);

export function showTool(tool) {
  for (const button of document.querySelectorAll(".tools-nav [data-tool]"))
    button.setAttribute("aria-current", button.dataset.tool === tool ? "page" : "false");
  for (const panel of document.querySelectorAll(".tool-panel"))
    panel.hidden = panel.id !== `tool-${tool}`;
}
export function openTools(tool) {
  const rawDir =
    (state.view === "targeted"
      ? $("t-data_dir")?.value || $("u-raw_dir")?.value
      : $("u-raw_dir")?.value || $("t-data_dir")?.value) || "";
  const field = $("instrument-raw");
  if (!field.value) field.value = rawDir;
  selectView("tools");
  if (tool) showTool(tool);
}
export const toolShown = (tool) =>
  state.view === "tools" &&
  document.body.dataset.mode === "setup" &&
  !$(`tool-${tool}`).hidden;

function readerReady() {
  if (!readerMissing()) return true;
  focusField("reader-setup");
  status("請先準備 RawFileReader。", true);
  return false;
}

function failure(id, message) {
  $(id).textContent = message;
  $(id).hidden = false;
}

export function bindTools() {
  bindInstrumentCheck();
  $("open-tools").onclick = () => openTools();
  for (const button of document.querySelectorAll(".tools-nav [data-tool]"))
    button.addEventListener("click", () => showTool(button.dataset.tool));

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
