"use strict";
import { bindCuration, curation, prepareResult } from "./analysis_curation.js";
import { bindStatistics, showStatistics } from "./analysis_statistics.js";
import { bindTools } from "./analysis_tools.js";
import { bindJobs, renderJob } from "./analysis_jobs.js";
import { bindReader, renderReaderSetup } from "./analysis_reader.js";
import { renderResults } from "./analysis_results.js";
import {
  bindSamples,
  listChosenFolders,
  listSamples,
  mountSampleSteps,
  renderRoleSummary,
  renderSampleActions,
  sampleMetadata,
} from "./analysis_samples.js";
import {
  bindSetup,
  markUnfinished,
  firstVisit,
  initialSetupView,
  registerNavigation,
  reloadedOnResult,
  selectView,
  setupViews,
  showingResult,
  showMode,
} from "./analysis_setup.js";
import {
  analysis,
  initializeConfig,
  markBooted,
  markClosed,
  state,
} from "./analysis_state.js";
import {
  bindTargeted,
  loadDeltaMass,
  renderCidSuggestions,
  renderSettings,
  targetCount,
} from "./analysis_targeted.js";
import { bindUpdate } from "./analysis_update.js";
import {
  $,
  act,
  api,
  connectPage,
  el,
  isBusy,
  pathField,
  pathFields,
  status,
  ui,
} from "./analysis_ui.js";
import {
  bindUntargeted,
  addMethodChoice,
  chooseMethod,
  loadMethod,
  reloadIstd,
} from "./analysis_untargeted.js";
import { ready, resumePosition, session, showSourceForm } from "./workspace.js";

connectPage({
  busy: () => Boolean(analysis?.snapshot.busy) || sampleMetadata.saving,
  lock() {
    if ($("curation-export"))
      $("curation-export").disabled =
        isBusy() ||
        !curation?.snapshot.canExport ||
        Boolean(curation.snapshot.preview?.published_matrix);
    renderSampleActions();
  },
  pathChanged: markUnfinished,
  sourceChanged: (page) => listSamples(page).catch(() => {}),
});
registerNavigation();

function applyThemeButton() {
  const dark = document.documentElement.dataset.theme === "dark";
  const toggle = $("theme-toggle");
  toggle.replaceChildren(ui.icon(dark ? "sun" : "moon"));
  toggle.dataset.hint = dark ? "切換淺色模式" : "切換深色模式";
  toggle.setAttribute("aria-label", toggle.dataset.hint);
}
let fontScale = 100;
function applyFontScale(scale) {
  fontScale = ui.setFontScale(scale);
  $("font-scale-value").textContent = `${fontScale}%`;
  $("font-scale-down").disabled = fontScale === ui.fontScales[0];
  $("font-scale-up").disabled = fontScale === ui.fontScales.at(-1);
  placeFontScalePanel();
}
function placeFontScalePanel() {
  const panel = $("font-scale-panel");
  if (!panel.matches(":popover-open")) return;
  const anchor = $("font-scale-toggle").getBoundingClientRect();
  panel.style.top = `${anchor.bottom + 6}px`;
  panel.style.right = `${innerWidth - anchor.right}px`;
}
function stepFontScale(step) {
  const scales = ui.fontScales;
  const index = scales.indexOf(fontScale) + step;
  if (index < 0 || index >= scales.length) return;
  applyFontScale(scales[index]);
  act(() => api("/api/preferences", { font_scale: fontScale }));
}
async function shutdown() {
  if (isBusy()) throw new Error("請等待目前工作完成或先停止。");
  const accepted = await ui.confirm({
    title: "結束工作區？",
    message:
      "工作區停止後此分頁無法再操作；已儲存的設定與結果保留。",
    accept: "結束工作區",
    danger: true,
  });
  if (!accepted) return;
  await api("/api/shutdown", {});
  closePage("power", "工作區已結束", "可以關閉此分頁。");
}
function closePage(iconName, title, message) {
  stopWindowTracking?.();
  stopAnalysis?.();
  curation?.dispose();
  markClosed();
  const screen = el("div", undefined, "closed-screen");
  const inner = el("div");
  const glyph = el("span", undefined, "empty-glyph");
  glyph.append(ui.icon(iconName));
  inner.append(
    glyph,
    el("h1", title),
    el("p", message, "subtle"),
  );
  screen.append(inner);
  document.body.append(screen);
}
let stopWindowTracking;
let stopAnalysis;
function unboot() {
  $("startup").remove();
  document.body.classList.remove("booting");
  document.body.inert = false;
  document.body.removeAttribute("aria-busy");
  document.body.classList.add("intro");
  setTimeout(() => document.body.classList.remove("intro"), 1600);
}
try {
  const response = await fetch("/assets/analysis.html");
  if (!response.ok) throw new Error("分析頁面無法載入。");
  $("analysis-root").innerHTML = await response.text();
  $("analysis-result").append($("result-curation"));
  mountSampleSteps();
  await session;
  stopWindowTracking = ui.trackWindow();
  initializeConfig(await api("/api/config"));
  if (reloadedOnResult || (firstVisit && (await session).defaults.source)) {
    showMode("result");
    document.body.classList.remove("booting");
  }
  loadDeltaMass(state.config.delta_mass);
  renderCidSuggestions();
  ui.setTheme(state.config.preferences.theme);
  $("dll-dir").value = state.config.settings.dll_dir || "";
  applyThemeButton();
  applyFontScale(state.config.preferences.font_scale);
  renderReaderSetup(state.config.thermo_reader);
  renderSettings(state.config.settings);
  for (const [key, label, kind, help] of pathFields)
    pathField(
      $(key === "output_dir" ? "untargeted-output" : "untargeted-data"),
      key,
      label,
      kind,
      state.config.untargeted[key],
      "u-",
      help,
    );
  pathField(
    $("istd-path-field"),
    "targets_csv",
    "ISTD 清單",
    "targets",
    state.config.untargeted.targets_csv,
  ).placeholder = "選用　XLSX · CSV · TSV";

  $("sequence-source").value = state.config.untargeted.sequence_source || "";
  for (const method of state.config.methods) {
    addMethodChoice(method);
  }
  try {
    await loadMethod(state.config.untargeted.preset, {
      overrides: state.config.untargeted.overrides,
      choice: state.config.untargeted.preset_choice,
    });
  } catch (error) {
    const { preset } = state.config.untargeted;
    addMethodChoice({ key: preset, title: "無法讀取", note: preset, evidence: [] });
    chooseMethod(preset);
    status(error.message, true);
  }
  bindReader();
  bindSetup();
  bindTargeted();
  bindUntargeted();
  bindSamples();
  const observeAnalysis = bindJobs(state.config.analysis);
  bindTools();
  bindCuration();
  bindStatistics();
  bindShell();
  targetCount();
  renderRoleSummary("targeted");
  renderRoleSummary("untargeted");
  renderResults();
  selectView(
    initialSetupView ||
      (setupViews.includes(state.config.preferences.view)
        ? state.config.preferences.view
        : "targeted"),
    false,
  );
  renderJob();
  const initialReview = await ready;
  if (initialReview?.page) {
    prepareResult(initialReview.page);
    showStatistics(initialReview.page.curation);
    if (reloadedOnResult || initialReview.opened) showMode("result");
    if (reloadedOnResult) resumePosition();
  } else if (reloadedOnResult || (!initialReview && (await session).defaults.source)) {
    showMode("result");
    showSourceForm(true);
  }
  ui.navigation.onRoute((route) => {
    const page = route.get("page");
    if (page === "result") {
      showMode("result");
      resumePosition(route);
      return;
    }
    const view = setupViews.includes(page)
      ? page
      : setupViews.includes(state.config.preferences.view)
        ? state.config.preferences.view
        : "targeted";
    selectView(view, false);
  });
  markBooted();
  markUnfinished("targeted");
  markUnfinished("untargeted");
  await act(reloadIstd);
  stopAnalysis = observeAnalysis();
  listChosenFolders();
  unboot();
  act(() => bindUpdate(closePage));
} catch (error) {
  const startup = $("startup");
  if (startup) {
    document.body.inert = false;
    document.body.removeAttribute("aria-busy");
    startup.className = "inline-status error";
    startup.setAttribute("role", "alert");
    const retry = el("button", "重新載入");
    retry.onclick = () => location.reload();
    startup.replaceChildren(el("span", `工作區載入失敗。 ${error.message}`), retry);
    $("analysis-root").hidden = $("analysis-result").hidden = true;
    document.querySelector(".topbar").inert = true;
  } else ui.toast(error.message, "error");
}

function revealTheme(origin, flip) {
  if (
    !document.startViewTransition ||
    matchMedia("(prefers-reduced-motion: reduce)").matches
  )
    return flip();
  const { left, top, width, height } = origin.getBoundingClientRect();
  const x = left + width / 2;
  const y = top + height / 2;
  const radius = Math.hypot(
    Math.max(x, innerWidth - x),
    Math.max(y, innerHeight - y),
  );
  document.startViewTransition(flip).ready.then(
    () =>
      document.documentElement.animate(
        {
          clipPath: [
            `circle(0 at ${x}px ${y}px)`,
            `circle(${radius}px at ${x}px ${y}px)`,
          ],
        },
        {
          duration: 300,
          easing: "ease-out",
          pseudoElement: "::view-transition-new(root)",
        },
      ),
    () => {},
  );
}

function bindShell() {
  $("theme-toggle").onclick = () =>
    act(async () => {
      const theme =
        document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      revealTheme($("theme-toggle"), () => {
        ui.setTheme(theme);
        applyThemeButton();
      });
      await api("/api/preferences", { theme });
    });

  $("font-scale-down").onclick = () => stepFontScale(-1);
  $("font-scale-up").onclick = () => stepFontScale(1);
  $("font-scale-panel").addEventListener("toggle", placeFontScalePanel);
  const runBar = new IntersectionObserver(
    (entries) => {
      for (const { target, intersectionRatio, boundingClientRect, rootBounds } of entries)
        target.classList.toggle(
          "stuck",
          intersectionRatio < 1 && boundingClientRect.bottom > rootBounds.bottom,
        );
    },
    { threshold: [0, 1], rootMargin: "0px 0px -1px 0px" },
  );
  for (const step of document.querySelectorAll(".run-step")) runBar.observe(step);
  $("about-workspace").onclick = () => $("about-dialog").showModal();
  $("shutdown-workspace").onclick = () => act(shutdown);
  document.addEventListener("keydown", (event) => {
    if (
      !(event.ctrlKey || event.metaKey) ||
      document.querySelector("dialog[open]")
    )
      return;
    if (["1", "2"].includes(event.key)) {
      event.preventDefault();
      selectView({ 1: "targeted", 2: "untargeted" }[event.key]);
    } else if (event.key === ".") {
      event.preventDefault();
      act(() => analysis.cancel());
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (!event.repeat && !event.isComposing && !isBusy() && !showingResult())
        (state.view === "tools"
          ? document.querySelector(".tool-panel:not([hidden]) button.primary")
          : $(`${state.view}-start`))?.click();
    } else if (
      event.key.toLowerCase() === "s" &&
      !showingResult() &&
      ["targeted", "untargeted"].includes(state.view)
    ) {
      event.preventDefault();
      if (!event.repeat && !isBusy())
        $(state.view === "targeted" ? "target-save" : "untargeted-save").click();
    }
  });
  window.addEventListener("beforeunload", (event) => {
    if (!state.closed && (state.dirty.targeted || state.dirty.untargeted))
      event.preventDefault();
  });
}
