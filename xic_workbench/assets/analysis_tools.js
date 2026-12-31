import { selectView } from "./analysis_setup.js";
import { analysis, readerMissing, state } from "./analysis_state.js";
import { $, bindJobButton, focusField, status, ui } from "./analysis_ui.js";
import { bindInstrumentCheck } from "./instrument_check.js";

export const toolJobs = new Set(["instrument", "exclusion"]);

const currentTool = () => document.querySelector('.tools-nav [aria-current="page"]').dataset.tool;
const positions = new Map();
function showTool(tool, remember = true) {
  const current = currentTool();
  if (current === tool) return;
  if (remember) ui.navigation.push();
  if (toolShown(current)) positions.set(current, window.scrollY);
  for (const button of document.querySelectorAll(".tools-nav [data-tool]"))
    button.setAttribute("aria-current", button.dataset.tool === tool ? "page" : "false");
  for (const panel of document.querySelectorAll(".tool-panel"))
    panel.hidden = panel.id !== `tool-${tool}`;
  if (toolShown(tool)) window.scrollTo(0, positions.get(tool) ?? 0);
}
export function openTools(tool) {
  const alreadyHere = toolShown(currentTool());
  selectView("tools");
  if (tool) showTool(tool, alreadyHere);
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
  ui.navigation.register("tool", {
    capture: currentTool,
    restore: tool => showTool(tool, false),
  });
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
