import { roleSummary, sampleId, sampleMetadata } from "./analysis_samples.js";
import { setDirty, setView, state } from "./analysis_state.js";
import {
  $,
  OUTPUT_LABEL,
  act,
  api,
  el,
  focusField,
  status,
  ui,
} from "./analysis_ui.js";
import { showSourceForm, syncReviewUrl } from "./workspace.js";
import { initialRoute, navigation } from "./workspace_ui.js";

export function dirty(kind, value = true) {
  setDirty(kind, value);
  checklist(kind);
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
    .querySelectorAll(".view-tabs [data-view]")
    .forEach((node) =>
      node.setAttribute(
        "aria-current",
        mode === "setup" && node.dataset.view === state.view ? "page" : "false",
      ),
    );
  $("open-tools").setAttribute(
    "aria-current",
    mode === "setup" && state.view === "tools" ? "page" : "false",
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

function checkItem(tone, label, detail, focus) {
  return { tone, label, detail, focus };
}
function pathItem(label, id, missing) {
  const input = $(id);
  const value = input?.value.trim() || "";
  if (value && input.dataset.validatedPath !== "") return null;
  return checkItem(
    "todo",
    label,
    value ? $(`${id}-problem`)?.textContent || missing : missing,
    id,
  );
}
function readerItem() {
  const reader = state.config.thermo_reader;
  if (!reader.dll_errors.length && !reader.dotnet_errors.length) return null;
  return checkItem("todo", "RAW 讀取環境", "需要修復讀取環境", "reader-setup");
}
function sampleCountItem(page) {
  const rows = sampleMetadata.forPage(page).rows;
  if (!rows.length) return null;
  return checkItem(
    "ok",
    "樣本角色",
    roleSummary(page, rows),
    sampleId(page, "samples-edit"),
  );
}
function excludedItem(page) {
  const excluded = sampleMetadata.forPage(page).overview?.excluded;
  if (!excluded?.length) return null;
  return checkItem(
    "info",
    "排除的樣本",
    `${excluded.length} 個：` + excluded.map((row) => row.raw_stem).join("、"),
    sampleId(page, "samples-edit"),
  );
}
const unfinished = {};
const setupPaths = {
  targeted: [
    ["RAW 資料夾", "t-data_dir", "尚未選擇資料夾"],
    [OUTPUT_LABEL, "t-output_dir", "尚未選擇位置"],
  ],
  untargeted: [
    ["RAW 資料夾", "u-raw_dir", "尚未選擇資料夾"],
    [OUTPUT_LABEL, "u-output_dir", "尚未選擇位置"],
  ],
};
export function checklist(kind) {
  if (!state.config) return;
  const paths = setupPaths[kind].map((spec) => pathItem(...spec));
  const items =
    kind === "targeted"
      ? [
          ...paths,
          readerItem(),
          !state.targets.length &&
            checkItem(
              "todo",
              "目標清單",
              "清單是空的，請匯入或新增目標",
              "target-import",
            ),
          sampleCountItem(kind),
        ]
      : [
          ...paths,
          readerItem(),
          !state.method &&
            checkItem("todo", "分析方法", "尚未選擇方法", "u-preset"),
        ];
  const shown = [...items, excludedItem(kind)].filter(Boolean);
  unfinished[kind] = shown.filter((item) => item.tone === "todo");
  const pending = new Set(
    unfinished[kind].map((item) => $(item.focus)?.closest(".step")),
  );
  for (const step of $(`${kind}-form`).querySelectorAll(":scope > .step"))
    step.classList.toggle("pending", pending.has(step));
  const list = $(`${kind === "targeted" ? "target" : "untargeted"}-checklist`);
  list.replaceChildren(
    ...shown.map((item) => {
      const li = el("li", undefined, item.tone);
      const target = el("button", undefined, "check-item");
      target.type = "button";
      target.append(
        ui.icon({ todo: "dot", ok: "check-circle" }[item.tone] || "info"),
        el("strong", item.label),
        el("small", item.detail),
      );
      target.title = item.detail;
      target.addEventListener("click", () => focusField(item.focus));
      li.append(target);
      return li;
    }),
  );
}
export function blockedStart(kind) {
  checklist(kind);
  const first = unfinished[kind]?.[0];
  if (first) focusField(first.focus);
  return Boolean(first);
}

export function bindSetup() {
  sampleMetadata.subscribe(({ pages }) => pages.forEach(checklist));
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
