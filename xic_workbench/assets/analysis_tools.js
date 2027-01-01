import { bindExclusionJob } from "./exclusion_job.js";
import { selectView } from "./analysis_setup.js";
import { state } from "./analysis_state.js";
import { $, ui } from "./analysis_ui.js";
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

export function bindTools() {
  bindInstrumentCheck();
  bindExclusionJob();
  ui.navigation.register("tool", {
    capture: currentTool,
    restore: tool => showTool(tool, false),
  });
  for (const button of document.querySelectorAll(".tools-nav [data-tool]"))
    button.addEventListener("click", () => showTool(button.dataset.tool));
}
