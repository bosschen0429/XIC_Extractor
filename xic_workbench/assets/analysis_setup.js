import { readerMissing, setDirty, setView, state } from "./analysis_state.js";
import {
  $,
  act,
  api,
  focusField,
  OUTPUT_LABEL,
  status,
  ui,
} from "./analysis_ui.js";
import { focusResult, showSourceForm, syncReviewUrl, syncViewTabs } from "./workspace.js";
import { initialRoute, navigation } from "./workspace_ui.js";

export function dirty(kind, value = true) {
  setDirty(kind, value);
  markUnfinished(kind);
}
export const showingResult = () => document.body.dataset.mode === "result";
const initialPage = initialRoute.get("page");
export const reloadedOnResult = initialPage === "result";
export const firstVisit = initialPage === null;
export const initialSetupView = ["targeted", "untargeted", "tools"].includes(initialPage)
  ? initialPage
  : null;
let reviewScroll = 0;
export function showMode(mode) {
  if (showingResult() && mode === "setup" && $("open-form").hidden)
    reviewScroll = window.scrollY;
  document.body.dataset.mode = mode;
  $("analysis-root").hidden = mode === "result";
  $("analysis-result").hidden = mode !== "result";
  document.dispatchEvent(new CustomEvent("xic:page-layout"));
  syncViewTabs();
  if (mode === "result") syncReviewUrl();
  else if (state.view) navigation.setHash(new URLSearchParams({ page: state.view }));
}
export function showResult(scroll = 0) {
  if (!showingResult()) navigation.push();
  showMode("result");
  window.scrollTo(0, scroll);
  focusResult();
}
export const setupViews = ["targeted", "untargeted", "tools"];
export function selectView(view, persist = true) {
  const switching = view !== state.view || showingResult();
  if (persist && switching) navigation.push();
  setView(view);
  document.body.dataset.view = view;
  for (const name of setupViews)
    $(`workspace-${name}`).hidden = name !== view;
  showMode("setup");
  if (persist && switching) window.scrollTo(0, 0);
  if (persist) act(() => api("/api/preferences", { view }));
}
export function registerNavigation() {
  navigation.register("workspace", {
    capture: () => ({ view: state.view, mode: document.body.dataset.mode }),
    restore: (saved) => {
      selectView(saved.view, false);
      showMode(saved.mode || "setup");
    },
  });
}

const setupPaths = {
  targeted: { raw: "t-data_dir", output: "t-output_dir" },
  untargeted: { raw: "u-raw_dir", output: "u-output_dir" },
};
function pathStep(id, label) {
  const input = $(id);
  if (!input?.value.trim()) return { id, label: `選擇${label}`, icon: "folder", browse: true };
  if (input.dataset.validatedPath === "")
    return { id, label: `修正${label}`, icon: "edit" };
}
function unfinishedSteps(kind) {
  const { raw, output } = setupPaths[kind];
  return [
    pathStep(raw, " RAW 資料夾"),
    readerMissing() && { id: "reader-setup", label: "準備 RawFileReader", icon: "sliders" },
    kind === "targeted" && !state.targets.length &&
      { id: "target-import", label: "匯入目標清單", icon: "upload" },
    kind === "untargeted" && !state.method &&
      { id: "u-preset", label: "選擇分析方法", icon: "sliders" },
    pathStep(output, OUTPUT_LABEL),
  ].filter(Boolean);
}
export function markUnfinished(kind) {
  if (!state.config) return;
  const pending = unfinishedSteps(kind);
  const steps = new Set(pending.map(({ id }) => $(id)?.closest(".step")));
  for (const step of $(`${kind}-form`).querySelectorAll(":scope > .step")) {
    step.classList.toggle("pending", steps.has(step));
    step.classList.toggle("ready", !steps.has(step));
  }
  const start = $(`${kind}-start`);
  const { label, icon } = pending[0] || { label: "開始分析", icon: "play" };
  if (start.textContent !== label) start.replaceChildren(ui.icon(icon), label);
  start.classList.toggle("primary", !readerMissing());
}
export function blockedStart(kind) {
  const [first] = unfinishedSteps(kind);
  if (!first) return false;
  focusField(first.id);
  if (first.id === "target-import") $(first.id).click();
  if (first.browse) document.querySelector(`[data-browse="${first.id}"]`).click();
  return true;
}

export function bindSetup() {
  document
    .querySelectorAll(".view-tabs [data-view]")
    .forEach((node) =>
      node.addEventListener("click", () => selectView(node.dataset.view)),
    );
  document
    .querySelectorAll("[data-close]")
    .forEach((node) =>
      node.addEventListener("click", () => $(node.dataset.close).close()),
    );
  for (const dialog of document.querySelectorAll("dialog"))
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog && dialog.id !== "confirm-dialog")
        dialog.close();
    });
  let invalidShown = 0;
  for (const form of [$("targeted-form"), $("untargeted-form")])
    form.addEventListener(
      "invalid",
      (event) => {
        if (Date.now() - invalidShown < 500) return;
        invalidShown = Date.now();
        const input = event.target;
        const name =
          input.closest("label")?.querySelector("span")?.textContent ||
          input.getAttribute("aria-label") ||
          "欄位";
        focusField(input.id);
        status(`「${name}」的值無效：${input.validationMessage}`, true);
      },
      true,
    );

  const resumeReview = () => {
    if ($("resume-review").hidden) return selectView(state.view);
    if (showingResult() && $("open-form").hidden) return;
    showSourceForm(false);
    showResult(reviewScroll);
  };
  $("resume-review").onclick = resumeReview;
  $("open-result").onclick = () => {
    if (showingResult()) {
      if (!$("open-form").hidden) return resumeReview();
      reviewScroll = window.scrollY;
      window.scrollTo(0, 0);
    } else showResult();
    showSourceForm(true);
  };
  $("open-form").onkeydown = (event) => {
    if (event.key !== "Escape") return;
    event.preventDefault();
    resumeReview();
    $("open-result").focus({ preventScroll: true });
  };
  $("home").onclick = () => selectView(state.view);
}
