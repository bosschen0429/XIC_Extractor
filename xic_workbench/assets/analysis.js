"use strict";
import { bindCuration, curation, prepareResult } from "./analysis_curation.js";
import { bindJobs, renderJob } from "./analysis_jobs.js";
import { bindReader, renderReaderSetup } from "./analysis_reader.js";
import { renderResults } from "./analysis_results.js";
import {
  bindSamples,
  listSamples,
  mountSampleSteps,
  renderRoleSummary,
  renderSampleActions,
  sampleMetadata,
  samplePages,
} from "./analysis_samples.js";
import {
  bindSetup,
  checklist,
  firstVisit,
  registerNavigation,
  reloadedOnResult,
  selectView,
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
  saveTargeted,
  targetCount,
} from "./analysis_targeted.js";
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
  loadMethod,
  reloadIstd,
  saveUntargeted,
} from "./analysis_untargeted.js";
import { ready, resumePosition, session } from "./workspace.js";

connectPage({
  busy: () => Boolean(analysis?.snapshot.busy) || sampleMetadata.saving,
  lock() {
    if ($("curation-export"))
      $("curation-export").disabled = isBusy() || !curation?.snapshot.canExport;
    renderSampleActions();
  },
  pathChanged: checklist,
  sourceChanged: listSamples,
});
registerNavigation();

function applyThemeButton() {
  const dark = document.documentElement.dataset.theme === "dark";
  const toggle = $("theme-toggle");
  toggle.replaceChildren(ui.icon(dark ? "sun" : "moon"));
  toggle.title = dark ? "切換淺色模式" : "切換深色模式";
  toggle.setAttribute("aria-label", toggle.title);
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
  stopWindowTracking?.();
  stopAnalysis?.();
  curation?.dispose();
  markClosed();
  const screen = el("div", undefined, "closed-screen");
  const inner = el("div");
  const glyph = el("span", undefined, "empty-glyph");
  glyph.append(ui.icon("power"));
  inner.append(
    glyph,
    el("h1", "工作區已結束"),
    el("p", "可以關閉此分頁。", "subtle"),
  );
  screen.append(inner);
  document.body.append(screen);
}
let stopWindowTracking;
let stopAnalysis;
function unboot() {
  document.body.classList.remove("booting");
  document.body.inert = false;
  document.body.removeAttribute("aria-busy");
}

async function restoreUntargeted(settings) {
  for (const [key, label, kind, help] of pathFields)
    pathField($("untargeted-paths"), key, label, kind, settings?.[key], "u-", help);
  pathField(
    $("istd-path-field"),
    "targets_csv",
    "ISTD 清單",
    "targets",
    settings?.targets_csv,
  ).placeholder = "留空不使用 · 可拖入 XLSX、CSV、TSV";

  if (!settings) {
    const message = $("untargeted-settings-error");
    message.querySelector("p").textContent = state.config.untargeted_settings_error;
    message.hidden = false;
    $("untargeted-form").hidden = true;
    $("untargeted-run-controls").hidden = true;
    $("untargeted-new").hidden = true;
    return;
  }

  $("sequence-source").value = settings.sequence_source || "";
  for (const method of state.config.methods) {
    const option = el("option", method.display_name);
    option.value = method.key;
    $("u-preset").append(option);
  }
  try {
    await loadMethod(settings.preset, settings.overrides);
  } catch (error) {
    const option = el("option", `無法讀取：${settings.preset}`);
    option.value = settings.preset;
    $("u-preset").append(option);
    $("u-preset").value = option.value;
    status(error.message, true);
  }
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
  renderReaderSetup(state.config.thermo_reader);
  renderSettings(state.config.settings);
  const untargeted = state.config.untargeted;
  await restoreUntargeted(untargeted);
  bindReader();
  bindSetup();
  bindTargeted();
  if (untargeted) bindUntargeted();
  bindSamples();
  const observeAnalysis = bindJobs(state.config.analysis);
  bindCuration();
  bindShell();
  targetCount();
  renderRoleSummary("targeted");
  renderRoleSummary("untargeted");
  renderResults();
  selectView(
    ["targeted", "untargeted"].includes(state.config.preferences.view)
      ? state.config.preferences.view
      : "targeted",
    false,
  );
  renderJob();
  const initialReview = await ready;
  if (initialReview?.page) {
    prepareResult(initialReview.page);
    if (reloadedOnResult || initialReview.opened) showMode("result");
    if (reloadedOnResult) resumePosition();
  }
  markBooted();
  checklist("targeted");
  checklist("untargeted");
  if (untargeted) await act(reloadIstd);
  stopAnalysis = observeAnalysis();
  const headerReads = new Set();
  for (const [page, spec] of Object.entries(samplePages)) {
    if (page === "untargeted" && !untargeted) continue;
    if (!$(spec.rawDir).value.trim() || sampleMetadata.forPage(page).rows.length)
      continue;
    const inputs = [spec.rawDir, spec.sequence, spec.dll].map((id) => $(id).value);
    const shared = headerReads.has(inputs.join("|"));
    headerReads.add(inputs.join("|"));
    act(async () => {
      await sampleMetadata.preview(page, undefined, true);
      if (!shared) await sampleMetadata.readHeaders(page).catch(() => false);
    });
  }
  unboot();
} catch (error) {
  unboot();
  ui.toast(error.message, "error");
}

function bindShell() {
  $("theme-toggle").onclick = () =>
    act(async () => {
      const theme =
        document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      ui.setTheme(theme);
      applyThemeButton();
      await api("/api/preferences", { theme });
    });

  $("about-workspace").onclick = () => $("about-dialog").showModal();
  $("shutdown-workspace").onclick = () => act(shutdown);
  document.addEventListener("keydown", (event) => {
    if (
      !(event.ctrlKey || event.metaKey) ||
      document.querySelector("dialog[open]")
    )
      return;
    const settingsError =
      state.view === "untargeted" && state.config.untargeted_settings_error;
    if (
      settingsError &&
      ((event.key === "Enter" && !showingResult()) || event.key.toLowerCase() === "s")
    ) {
      event.preventDefault();
      if (showingResult()) status(settingsError, true);
      else $("untargeted-settings-error").focus();
      return;
    }
    if (["1", "2"].includes(event.key)) {
      event.preventDefault();
      selectView({ 1: "targeted", 2: "untargeted" }[event.key]);
    } else if (event.key === ".") {
      event.preventDefault();
      act(() => analysis.cancel());
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (!isBusy() && !showingResult())
        $(`${state.view}-start`).click();
    } else if (
      event.key.toLowerCase() === "s" &&
      ["targeted", "untargeted"].includes(state.view)
    ) {
      event.preventDefault();
      if (!isBusy())
        act(() =>
          state.view === "targeted" ? saveTargeted() : saveUntargeted(),
        );
    }
  });
  window.addEventListener("beforeunload", (event) => {
    if (!state.closed && (state.dirty.targeted || state.dirty.untargeted))
      event.preventDefault();
  });
}
