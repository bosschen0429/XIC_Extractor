import { readerMissing, setDirty, setView, state } from "./analysis_state.js";
import {
  $,
  act,
  api,
  el,
  focusField,
  status,
} from "./analysis_ui.js";
import { showSourceForm, syncReviewUrl } from "./workspace.js";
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
export function showMode(mode) {
  document.body.dataset.mode = mode;
  $("analysis-root").hidden = mode === "result";
  $("analysis-result").hidden = mode !== "result";
  document.dispatchEvent(new CustomEvent("xic:page-layout"));
  document
    .querySelectorAll(".view-tabs button")
    .forEach((node) =>
      node.setAttribute(
        "aria-current",
        mode === "setup" && (node.dataset.view ?? "tools") === state.view ? "page" : "false",
      ),
    );
  if (mode === "result") syncReviewUrl();
  else if (state.view) navigation.setHash(new URLSearchParams({ page: state.view }));
}
export function showResult() {
  if (!showingResult()) navigation.push();
  showMode("result");
  window.scrollTo(0, 0);
  $("batch-title").focus({ preventScroll: true });
}
export const setupViews = ["targeted", "untargeted", "tools"];
export function selectView(view, persist = true) {
  if (persist && (view !== state.view || showingResult()))
    navigation.push();
  setView(view);
  document.body.dataset.view = view;
  for (const name of setupViews)
    $(`workspace-${name}`).hidden = name !== view;
  showMode("setup");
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
  targeted: [
    ["t-data_dir", "尚未選擇資料夾"],
    ["t-output_dir", "尚未選擇位置"],
  ],
  untargeted: [
    ["u-raw_dir", "尚未選擇資料夾"],
    ["u-output_dir", "尚未選擇位置"],
  ],
};
function pathReady(id) {
  const input = $(id);
  return Boolean(input?.value.trim()) && input.dataset.validatedPath !== "";
}
function unfinishedFields(kind) {
  return [
    ...setupPaths[kind].map(([id]) => id).filter((id) => !pathReady(id)),
    readerMissing() && "reader-setup",
    kind === "targeted" && !state.targets.length && "target-import",
    kind === "untargeted" && !state.method && "u-preset",
  ].filter(Boolean);
}
export function markUnfinished(kind) {
  if (!state.config) return;
  const steps = new Set(
    unfinishedFields(kind).map((id) => $(id)?.closest(".step")),
  );
  for (const step of $(`${kind}-form`).querySelectorAll(":scope > .step")) {
    const waiting =
      step.matches("[data-sample-step], :has([data-sample-step])") &&
      !pathReady(setupPaths[kind][0][0]);
    step.classList.toggle("pending", steps.has(step));
    step.classList.toggle("ready", !steps.has(step) && !waiting);
  }
  $(`${kind}-start`).classList.toggle("primary", !readerMissing());
}
export function blockedStart(kind) {
  markUnfinished(kind);
  const [first] = unfinishedFields(kind);
  if (!first) return false;
  const missing = setupPaths[kind].find(([id]) => id === first)?.[1];
  if (missing && !$(first).value.trim()) {
    $(`${first}-problem`).textContent = missing;
    $(first).setAttribute("aria-invalid", "true");
  }
  focusField(first);
  return true;
}

export function bindSetup() {
  document
    .querySelectorAll("[data-view]")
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

  $("open-result").onclick = () => {
    const shown = showingResult();
    showResult();
    showSourceForm(!shown || $("open-form").hidden);
  };
  $("home").onclick = () => selectView(state.view);
}
