import { readerMissing, setDirty, setView, state } from "./analysis_state.js";
import {
  $,
  act,
  api,
  bindAction,
  done,
  focusField,
  OUTPUT_LABEL,
  status,
  ui,
} from "./analysis_ui.js";
import { focusResult, showSourceForm, syncReviewUrl, syncViewTabs } from "./workspace.js";
import { initialRoute, navigation } from "./workspace_ui.js";

const revisions = { targeted: 0, untargeted: 0 };
export function dirty(kind, value = true) {
  if (value) revisions[kind]++;
  setDirty(kind, value);
  markUnfinished(kind);
}
export function bindSettingsSave(trigger, kind, save, markSaved) {
  let notice;
  bindAction(trigger, async () => {
    notice?.remove();
    const revision = revisions[kind];
    try {
      const message = await save();
      if (revision !== revisions[kind]) {
        notice = ui.toast("已儲存先前的設定。若要保留最新修改，請再按「儲存為預設」。");
        return;
      }
      markSaved();
      notice = done(message);
    } catch (error) {
      const name = kind === "targeted" ? "Targeted" : "Untargeted";
      notice = ui.toast(`${name} 設定儲存失敗。${error.message}`, "error", {
        action: { label: "重新儲存", open: () => trigger.click() },
      });
    }
  });
}
export const showingResult = () => document.body.dataset.mode === "result";
const initialPage = initialRoute.get("page");
export const reloadedOnResult = initialPage === "result";
export const firstVisit = initialPage === null;
export const initialSetupView = ["targeted", "untargeted", "tools"].includes(initialPage)
  ? initialPage
  : null;
let reviewScroll = 0, reviewField;
let sourceFromSetup = false;
const setupPositions = new Map();
function rememberSetup() {
  if (showingResult()) return;
  const field = document.activeElement;
  setupPositions.set(state.view, {
    top: window.scrollY,
    field: field.matches("input,select,textarea") && field.closest(".page") ? field : null,
  });
}
export function showMode(mode) {
  if (mode === "result") rememberSetup();
  if (showingResult() && mode === "setup" && $("open-form").hidden) {
    reviewScroll = window.scrollY;
    const field = document.activeElement;
    reviewField = $("analysis-result").contains(field) ? field : null;
  }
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
  if (switching) rememberSetup();
  setView(view);
  document.body.dataset.view = view;
  for (const name of setupViews)
    $(`workspace-${name}`).hidden = name !== view;
  showMode("setup");
  if (switching) {
    const saved = setupPositions.get(view);
    window.scrollTo(0, saved?.top ?? 0);
    if (saved?.field?.checkVisibility()) saved.field.focus({ preventScroll: true });
  }
  if (persist) act(() => api("/api/preferences", { view }));
}
export function registerNavigation() {
  navigation.register("workspace", {
    capture: () => ({
      view: state.view, mode: document.body.dataset.mode,
      sourceOpen: showingResult() && !$("open-form").hidden,
      sourceFromSetup,
    }),
    restore: (saved) => {
      selectView(saved.view, false);
      if (saved.mode === "result") showMode("result");
      sourceFromSetup = saved.sourceFromSetup;
      showSourceForm(saved.sourceOpen);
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
  for (const menu of document.querySelectorAll(":is(dialog, .statistics-head) .more-actions[popover]")) {
    const trigger = document.querySelector(`[popovertarget="${menu.id}"]`);
    menu.addEventListener("beforetoggle", event => {
      if (event.newState !== "open") return;
      const { bottom, right } = trigger.getBoundingClientRect();
      menu.style.top = `${bottom}px`;
      menu.style.right = `${document.documentElement.clientWidth - right}px`;
    });
    menu.addEventListener("click", event => {
      if (event.target.closest("button")) menu.hidePopover();
    });
    window.addEventListener("resize", () => menu.hidePopover());
  }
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
      if (event.target === dialog && !dialog.matches("#confirm-dialog, #method-editor, #sample-editor"))
        dialog.close();
    });
  for (const [editor, action] of [
    ["target-editor", "target-editor-done"],
    ["method-editor", "method-apply"],
    ["sample-editor", "sample-done"],
  ]) {
    $(editor).addEventListener("keydown", event => {
      if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) || event.isComposing) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat) return;
      if (event.target.closest(":popover-open")) return event.target.form?.requestSubmit();
      const primary = editor === "sample-editor" && !$("sample-matches").hidden ? $("sample-applyKw") : $(action);
      if (!primary.checkVisibility() || primary.disabled) return;
      primary.focus({ preventScroll: true });
      primary.click();
    });
  }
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

  document.addEventListener("xic:result-opened", () => {
    reviewScroll = 0;
    reviewField = null;
  });
  const resumeReview = () => {
    if ($("resume-review").hidden) return selectView(state.view);
    if (showingResult() && $("open-form").hidden) return;
    showSourceForm(false);
    showResult(reviewScroll);
    if (reviewField?.checkVisibility()) reviewField.focus({ preventScroll: true });
  };
  $("resume-review").onclick = resumeReview;
  function dismissSource() {
    if (sourceFromSetup) navigation.back(() => selectView(state.view));
    else resumeReview();
    $("open-result").focus({ preventScroll: true });
  }
  $("open-result").onclick = () => {
    if (showingResult()) {
      if (!$("open-form").hidden) return dismissSource();
      sourceFromSetup = false;
      reviewScroll = window.scrollY;
      window.scrollTo(0, 0);
    } else {
      showResult();
      sourceFromSetup = true;
    }
    showSourceForm(true);
  };
  $("open-form").onkeydown = (event) => {
    if (event.key !== "Escape") return;
    event.preventDefault();
    dismissSource();
  };
  $("home").onclick = () => selectView(state.view);
}
