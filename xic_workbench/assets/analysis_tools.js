import { formatScanRange } from "./exclusion_method.js";
import { bindExclusion } from "./exclusion.js";
import { selectView } from "./analysis_setup.js";
import { analysis, readerMissing, state } from "./analysis_state.js";
import { $, api, bindJobButton, el, focusField, latestOnly, status, ui } from "./analysis_ui.js";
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

  const editor = bindExclusion();
  const plan = $("exclusion-plan");
  const nextPreview = latestOnly();
  const blank = $("exclusion-blank");
  const inputs = () => {
    if (!editor.fromFile()) return editor.inputs();
    const field = $("exclusion-recipe");
    const recipe = field.value.trim();
    $("exclusion-error").hidden = true;
    if (!recipe) {
      field.focus();
      failure("exclusion-error", "請選擇排除清單配方。");
      return null;
    }
    return { recipe, blank_raw: blank.value.trim() };
  };
  $("exclusion-from-recipe").onclick = () => {
    blank.value = "";
    blank.dispatchEvent(new Event("input", { bubbles: true }));
    $("exclusion-preview").focus();
  };
  $("exclusion-form").oninput = () => {
    nextPreview();
    $("exclusion-from-recipe").hidden = !blank.value.trim();
    $("exclusion-error").textContent = "";
    plan.hidden = $("exclusion-error").hidden = true;
  };
  $("exclusion-preview").onclick = async () => {
    const signal = nextPreview();
    const fields = inputs();
    if (!fields) return;
    plan.hidden = false;
    plan.textContent = "正在讀取配方…";
    try {
      const data = await api("/api/exclusion/preview", fields, signal);
      if (signal.aborted) return;
      const source = fields.blank_raw ? "這次指定" : "沿用配方";
      const files = data.lists.map(item => {
        const line = el("div");
        line.append(el("strong", item.file), el("span", "m/z " + formatScanRange(item.range)),
          el("span", item.rt ? "含 RT" : "全程排除"));
        return line;
      });
      plan.replaceChildren(
        el("div", `${source} · ${data.blank}`),
        el("div", `保護 ${data.targets} 個目標 · 指定排除 ${data.named} 項 · 預計產生 ${files.length} 份清單`),
        ...files,
      );
    } catch (error) {
      if (signal.aborted) return;
      plan.hidden = true;
      failure("exclusion-error", error.message);
    }
  };
  bindJobButton($("exclusion-start"), async () => {
    nextPreview();
    plan.hidden = true;
    if (!readerReady()) return;
    const fields = inputs();
    if (!fields) return;
    try {
      $("exclusion-start").dataset.version = fields.blank_version || "";
      await analysis.start("exclusion", {
        ...fields,
        dll_dir: state.config.settings.dll_dir,
      });
    } catch (error) {
      failure("exclusion-error", error.message);
    }
  });
}
