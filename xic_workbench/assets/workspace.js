import { $, api, count, excelLink, fmt, initialRoute, meter, navigation, node, openSession, toast } from "./workspace_ui.js";
import { createCurveReview } from "./workspace_curves.js";
import { createTargetedReview } from "./workspace_targeted.js";
import { methodCondition } from "./workspace_condition.js";
const state = {
  page: null,
  get item() { return this.detail?.item ?? null; },
  detail: null,
  curveView: null,
  curveCache: new Map(),
  previewChange: null,
  publishedCuration: null,
  job: null,
  samples: new Set(),
  viewSamples: new Set(),
  pendingCurves: null,
  filters: {},
};
const ops = {running: null, queued: null, epoch: 0};
const opening = () => Boolean(ops.running?.opens);
function fresh() {
  const epoch = ops.epoch;
  return () => epoch === ops.epoch;
}
let queryTimer = null;
function clearQueryTimer() {
  if (queryTimer !== null) {
    clearTimeout(queryTimer);
    queryTimer = null;
  }
}
function supersede() {
  clearQueryTimer();
  ops.epoch += 1;
  if (ops.queued?.opens) return;
  ops.queued?.resolve();
  ops.queued = null;
}
const isTargeted = (page) => page?.source_kind === "targeted_workbook";
const groupTitle = page => (page?.specificity?.[0]?.observations?.[0]?.kind || "Delta Mass") + " 候選";
const isIonGroup = (page) => ["ion_group_discovery", "ion_group_review"].includes(page?.source_kind);
const untargetedResult = (page) => page?.overview?.kind === "untargeted" && !isIonGroup(page);
const showingCuration = () => untargetedResult(state.page) && !$("targeted-overview").hidden;
const ppm = (distance, mz) => {
  const value = (distance / mz) * 1e6;
  return value < 10 ? value.toFixed(1) : Math.round(value).toLocaleString();
};
function status(message, kind = "", detail = "") {
  $("status").textContent = message;
  $("status").className = `inline-status ${kind}`;
  $("status").dataset.hint = detail;
}
function clearSourceError() {
  if (!$("source").hasAttribute("aria-invalid")) return;
  $("source").removeAttribute("aria-invalid");
  $("source").removeAttribute("aria-describedby");
  status("");
}
function curveStatus(message, kind = "", detail = "") {
  $("inline-curve-status").textContent = message;
  $("inline-curve-status").className = kind;
  $("inline-curve-status").dataset.hint = detail || message;
}
const {
  bindSources, clearReview, curveMessage, holdHeight,
  pollJob, setCurveJob, showCurveView, showRecorded, startCurves,
} = createCurveReview(state, {action, controls, status, curveStatus});
const targetedReview = createTargetedReview(() => syncReviewUrl());
function requestQuery(filters) {
  setCurveJob(null);
  const { groupLabel, ...selection } = filters;
  return api("/api/query", { ...selection, result_id: state.page.result_id });
}
const sameResult = (a, b) => Boolean(a && b) && a.result_id === b.result_id;
function supportsNearestSearch() {
  return ["matrix", "unresolved"].includes(state.page?.review_scope);
}
function validateNearestMz() {
  const text = $("nearest-mz").value.trim();
  const value = Number(text);
  const invalid = supportsNearestSearch() && text !== "" &&
    (!Number.isFinite(value) || value <= 0);
  const message = invalid ? "請輸入大於 0 的 m/z。" : "";
  $("nearest-mz").setCustomValidity(message);
  $("nearest-mz").setAttribute("aria-invalid", String(invalid));
  $("nearest-mz-error").textContent = message;
  $("nearest-mz-error").hidden = !invalid;
  return !invalid;
}
function syncQueryMode() {
  const nearest = supportsNearestSearch(), busy = opening();
  $("untargeted-search").hidden = !nearest;
  $("nearest-mz").disabled = busy || !nearest;
  $("exact-mz-range").hidden = nearest;
  for (const id of ["mz-min", "mz-max"]) $(id).disabled = busy || nearest;
  $("review-range-filters").querySelector("summary").textContent = untargetedResult(state.page)
    ? "篩選" : "m/z / RT 範圍";
  validateNearestMz();
}
export const folderKey = (path) =>
  (path || "").trim().replace(/[\\/]+/g, "/").replace(/\/$/, "").toLowerCase();
const resultFolder = (page) => page?.source?.replace(/[\\/][^\\/]+$/, "") || "";
const openFolder = (page) => page?.result_folder || resultFolder(page);
function applyPendingCuration() {
  const published = state.publishedCuration;
  const change = state.previewChange;
  if (ops.running || (!published && !change)) return;
  const page = state.page;
  const folder = folderKey(resultFolder(page));
  state.publishedCuration = null;
  if (page && published && folderKey(published) === folder) {
    if (page.curation && folderKey($("source").value) === folderKey(page.curation.path))
      $("source").value = published;
    action(() => loadBatch(undefined, {reloading: page.source, keepCuration: showingCuration()}),
      "正在套用新的整理結果…", {opens: true, reloads: true});
    return;
  }

  if (!change) return;
  if (change.source !== folder || page?.curation || page?.overview?.kind !== "untargeted") {
    state.previewChange = null;
    return;
  }
  const overview = !$("targeted-overview").hidden;
  if (!change.pending || (change.kind === "follow" && !overview)) return;
  change.pending = false;
  const dropping = change.kind === "drop";
  const removed = dropping && page.review_scope === "curation_removed";
  const unchanged = fresh();
  const current = () => {
    if (state.previewChange !== change) return false;
    const stillOverview = !$("targeted-overview").hidden;
    if (state.page === page && overview === stillOverview &&
        (overview || unchanged())) return true;
    change.pending = true;
    return false;
  };
  action(async () => {
    let updated;
    try {
      updated = await requestQuery({
        ...(removed ? {} : state.filters), review_scope: removed ? "matrix" : page.review_scope,
        offset: 0, limit: page.limit, ...(dropping ? {without_curation_preview: true} : {}),
      });
    } catch (error) {
      if (!current()) return;
      if (dropping) state.previewChange = null;
      throw error;
    }
    if (!current()) return;
    if (dropping) state.previewChange = null;
    if (removed) state.filters = {review_scope: "matrix"};
    renderPage(updated);
    if (overview) showTargetedOverview();
  });
}
function controls() {
  const busy = opening();
  document
    .querySelectorAll("[data-idle]")
    .forEach((element) => (element.disabled = busy &&
      !(ops.running.reloads && $("open-form").contains(element))));
  document
    .querySelectorAll(".item")
    .forEach((element) => (element.disabled = busy));
  $("previous").disabled = busy || !state.page || state.page.offset === 0;
  $("next").disabled =
    busy ||
    !state.page ||
    state.page.offset + state.page.limit >= state.page.matched_count;
  $("cancel").hidden = !state.job;
  $("cancel").disabled = state.job?.status === "cancelling";
  syncQueryMode();
}
function action(work, message, {opens = false, reloads = false, step = 0} = {}) {
  return new Promise((resolve) => enqueue({work, message, opens, reloads, step, resolve}));
}
function enqueue(op) {
  if (!ops.running) return void run(op);
  if ((opening() && !(ops.running.reloads && op.opens)) || (ops.queued?.opens && !op.opens))
    return op.resolve();
  if (op.work === stepWork && ops.queued?.work === stepWork) {
    const queued = ops.queued;
    queued.step += op.step;
    queued.message = stepMessage(queued.step);
    if (!queued.step) {
      queued.resolve();
      ops.queued = null;
    }
    return op.resolve();
  }
  ops.queued?.resolve();
  ops.queued = op;
  if (op.work !== stepWork) ops.epoch += 1;
}
let reviewError;
async function run(op) {
  ops.running = op;
  const current = fresh();
  controls();
  if (op.opens) {
    clearSourceError();
    reviewError?.remove();
    reviewError = null;
  }
  if (op.message) status(op.message, "working");
  $("review").setAttribute("aria-busy", "true");
  try {
    op.resolve(await op.work(op));
  } catch (error) {
    if (current()) {
      const unavailable = op.opens && error.message.startsWith("Source unavailable:");
      const message = unavailable
        ? "找不到結果。請確認路徑，或重新選擇 Targeted 的 XLSX 檔或 Untargeted 結果資料夾。"
        : error.message;
      if (op.opens && !$("open-form").hidden && !$("analysis-result").hidden) {
        $("source").setAttribute("aria-invalid", "true");
        $("source").setAttribute("aria-describedby", "status");
      }
      if ($("analysis-result").hidden && !document.body.classList.contains("booting")) {
        status("");
        reviewError = toast(message, "error");
      } else status(message, "error", unavailable ? error.message : error.detail);
    }
    op.resolve();
  } finally {
    ops.running = null;
    $("review").removeAttribute("aria-busy");
    if ($("status").classList.contains("working")) status("");
    const next = ops.queued;
    ops.queued = null;
    if (next) run(next);
    else applyPendingCuration();
    controls();
  }
}
function stepWork(op) {
  if (itemIndex() >= 0) return stepItem(op.step);
}
const stepMessage = (step) => step > 0 ? "正在開啟下一筆…" : "正在開啟上一筆…";
function stepByKey(step) {
  if (itemIndex() >= 0) action(stepWork, stepMessage(step), {step});
}
function clearSelection() {
  setCurveJob(null);
  $("inline-curves").hidden = true;
  $("curve-source-status").textContent = "";
  state.pendingCurves = null;
  clearReview("inline-curve-review");
  state.detail = null;
  state.curveCache.clear();
  $("selection").hidden = true;
  $("selection-empty").hidden = false;
  renderSelectionEmpty();
  state.curveView = null;
  $("job-progress").hidden = true;
}
function renderSelectionEmpty() {
  if (isIonGroup(state.page) && state.page.run_total === 0)
    selectionEmpty("這份結果沒有候選紀錄", "");
  else if (state.page?.matched_count === 0)
    selectionEmpty("沒有符合的結果", emptyResultGuidance());
  else selectionEmpty("", "");
}
function selectionEmpty(title, description) {
  $("selection-empty-title").textContent = title;
  $("selection-empty-description").textContent = description;
}
const scopeLabel = (page) => scopeName(page) || "所有紀錄";
function renderScopes(page) {
  const counts = untargetedResult(page) ? page.overview : null;
  $("review-scopes").hidden = !counts;
  $("scope-filters").hidden = !counts;
  if (!counts) return;
  const labels = reviewScopes(page);
  const current = page.review_scope;
  const button = (scope, n) => {
    const active = current === scope || (scope === "matrix" && current === "unresolved");
    const btn = node("button", undefined, "scope-button");
    btn.type = "button";
    btn.dataset.idle = "";
    btn.setAttribute("aria-pressed", String(active));
    btn.append(node("span", labels[scope]), node("span", count(n), "scope-count"));
    btn.onclick = () => browseUntargetedScope(scope === "unresolved" && active ? "matrix" : scope);
    return btn;
  };
  const main = $("scope-buttons");
  main.replaceChildren(button("matrix", counts.matrix_count));
  if (counts.curation_removed_count || current === "curation_removed")
    main.append(button("curation_removed", counts.curation_removed_count));
  const status = $("matrix-status");
  status.hidden = !supportsNearestSearch() || !(counts.unresolved_count || current === "unresolved");
  status.replaceChildren();
  if (!status.hidden) status.append(node("span", "矩陣狀態"), button("unresolved", counts.unresolved_count));
  const other = $("other-results");
  other.replaceChildren(node("span", "其他結果"));
  for (const [scope, n] of [["archive", counts.archive_count], ["candidates", counts.candidate_count]])
    if (n || scope === current) other.append(button(scope, n));
  other.hidden = other.childElementCount === 1;
  $("scope-filters").hidden = status.hidden && other.hidden;
  renderRtCalibrationNote(counts.without_rt_map);
}
function renderRtCalibrationNote({common_shift: shifted, measured}) {
  const note = $("rt-calibration-note"), stems = measured.length ? measured : shifted;
  note.hidden = !stems.length;
  note.dataset.hint = stems.join("\n");
  note.textContent = measured.length
    ? `RT 未校正：${count(measured.length)} 針，可能漏配或配到鄰峰`
    : `RT 只校正整針位移：${count(shifted.length)} 針，可能漏配`;
}
function rangeChipLabel(prefix, lo, hi, unit = "") {
  const suffix = unit ? ` ${unit}` : "";
  if (lo != null && hi != null) return `${prefix} ${lo}–${hi}${suffix}`;
  if (lo != null) return `${prefix} ≥ ${lo}${suffix}`;
  return `${prefix} ≤ ${hi}${suffix}`;
}
const searchFields = ["nearest_mz", "mz_min", "mz_max", "rt_min", "rt_max"];
let lastSearch = null;
function rememberSearch(filters) {
  const previous = state.filters;
  if (!searchFields.some(key => previous[key] != null && filters[key] == null)) return;
  lastSearch = Object.fromEntries(searchFields.map(key => [key, previous[key]]));
}

function restoreSearchButton() {
  const restore = $("reuse-search");
  restore.hidden = true;
  if (!lastSearch || searchFields.some(key => state.filters[key] != null && state.filters[key] !== lastSearch[key])) return;
  const { nearest_mz, mz_min, mz_max, rt_min, rt_max } = lastSearch;
  if (nearest_mz != null && !supportsNearestSearch()) return;
  if ((mz_min != null || mz_max != null) && supportsNearestSearch()) return;
  if (!searchFields.some(key => state.filters[key] !== lastSearch[key])) return;
  const parts = [];
  if (nearest_mz != null) parts.push(`m/z ${nearest_mz}`);
  if (mz_min != null || mz_max != null) parts.push(rangeChipLabel("m/z", mz_min, mz_max));
  if (rt_min != null || rt_max != null) parts.push(rangeChipLabel("RT", rt_min, rt_max, "min"));
  restore.textContent = "再用 " + parts.join(" · ");
  restore.hidden = false;
  restore.onclick = () => {
    clearQueryTimer();
    for (const key of searchFields) $(key.replace("_", "-")).value = lastSearch[key] ?? "";
    validateNearestMz();
    action(() => query(0, queryFields()), "正在更新結果…");
  };
}
const secondaryScope = page => untargetedResult(page) && ["unresolved", "archive", "candidates"].includes(page.review_scope);
function renderActiveFilters() {
  const host = $("active-filters");
  const filters = state.filters;
  const chips = [];
  const add = (key, label, clear) => {
    const button = node("button", undefined, "filter-chip");
    button.type = "button";
    button.dataset.filterChip = key;
    button.dataset.idle = "";
    button.setAttribute("aria-label", `移除篩選：${label}`);
    button.append(node("span", label), node("span", "×", "filter-chip-x"));
    button.addEventListener("click", () => {
      clearQueryTimer();
      if (key === "review_scope") return browseUntargetedScope("matrix");
      clear();
      validateNearestMz();
      action(() => query(0, queryFields()), "正在更新結果…");
    });
    chips.push(button);
  };
  const secondary = secondaryScope(state.page);
  if (secondary)
    add("review_scope", scopeName(state.page));
  if (filters.mz_min != null || filters.mz_max != null) {
    add("mz_range", rangeChipLabel("m/z", filters.mz_min, filters.mz_max), () => {
      $("mz-min").value = "";
      $("mz-max").value = "";
    });
  }
  if (filters.rt_min != null || filters.rt_max != null) {
    add("rt_range", rangeChipLabel("RT", filters.rt_min, filters.rt_max, "min"), () => {
      $("rt-min").value = "";
      $("rt-max").value = "";
    });
  }
  if (filters.group_ids?.length) {
    add("group_ids", filters.groupLabel || "指定項目", () => {
      state.filters = { ...state.filters, group_ids: undefined };
    });
    const hint = featureOrigin()?.target.dataset.hint;
    if (hint) chips.at(-1).dataset.hint = hint;
  }
  host.hidden = !chips.length;
  host.replaceChildren(...chips);
  if (chips.length > 1) {
    const clearAll = node("button", "清除篩選", "text-button");
    clearAll.type = "button";
    clearAll.id = "clear-all-filters";
    clearAll.dataset.idle = "";
    clearAll.addEventListener("click", () => {
      clearQueryTimer();
      for (const id of ["nearest-mz", "mz-min", "mz-max", "rt-min", "rt-max"]) $(id).value = "";
      state.filters = { ...state.filters, group_ids: undefined };
      validateNearestMz();
      if (secondary) return browseUntargetedScope("matrix");
      action(() => query(0, queryFields()), "正在讀取全批結果…");
    });
    host.append(clearAll);
  }
  restoreSearchButton();
}
const scopeName = (page) => isIonGroup(page) ? groupTitle(page) : reviewScopes(page)[page.review_scope];
const reviewScopes = (page) => ({
  matrix: page.curation || page.curation_preview ? "保留" : "矩陣",
  curation_removed: "移除",
  unresolved: "跨列競用",
  archive: "未採用",
  candidates: "候選",
});
function emptyResultGuidance() {
  const filters = state.filters, parts = [];
  parts.push(`範圍：${scopeLabel(state.page)}`);
  if (filters.sample_id) {
    const sample = (state.page.all_samples || state.page.samples).find(s => s.id === filters.sample_id);
    parts.push(`樣本：${sample?.label || filters.sample_id}`);
  }
  if (filters.nearest_mz != null) parts.push(`m/z：${filters.nearest_mz}`);
  for (const [key, label] of [["mz_min", "m/z ≥"], ["mz_max", "m/z ≤"], ["rt_min", "RT ≥"], ["rt_max", "RT ≤"]]) {
    if (filters[key] != null) parts.push(`${label} ${filters[key]}${key.startsWith("rt_") ? " min" : ""}`);
  }
  return parts.join("；") || "全批結果";
}
function syncResultActions() {
  const page = state.page;
  const previewOnly =
    untargetedResult(page) &&
    !showingCuration() &&
    !page.curation &&
    page.curation_preview;
  $("matrix-preview").hidden = !previewOnly;
  $("result-open-folder").hidden = !openFolder(page) || previewOnly;
  $("review-excel")?.remove();
  if (page?.result_artifact && !previewOnly && !showingCuration()) {
    const link = excelLink(page.result_artifact, "Excel");
    link.id = "review-excel";
    link.setAttribute("aria-label", isTargeted(page) ? "下載 Excel 結果簿" :
      page.curation ? "匯出整理後矩陣 Excel" : "匯出原始矩陣 Excel");
    $("open-result").before(link);
  }
}
function syncResultBar() {
  const workspace = untargetedResult(state.page) && state.page.curatable;
  const plain = state.page && !isIonGroup(state.page) && !workspace;
  const path = document.querySelector(".result-path");
  path.hidden = !state.page || Boolean(plain);
  $("source-card").classList.toggle("review-navigation", Boolean(workspace));
  $("source-card").hidden = Boolean(plain && $("open-form").hidden);
  const host = plain ? document.querySelector(".list-batch") : path;
  if ($("result-condition").parentElement !== host) host.append($("result-condition"));
}
export function syncViewTabs() {
  const setup = document.body.dataset.mode === "setup";
  $("resume-review").hidden = !state.page;
  const view = setup ? document.body.dataset.view : "result";
  for (const tab of document.querySelectorAll(".view-tabs button"))
    tab.setAttribute("aria-current", (tab.dataset.view ?? "result") === view ? "page" : "false");
  $("open-result").setAttribute("aria-expanded", String(!setup && !$("open-form").hidden));
}
export function focusResult() {
  const title = $("batch-title");
  (title.checkVisibility() && !untargetedResult(state.page) ? title : $("analysis-result")).focus({ preventScroll: true });
}
function syncSection() {
  const curating = showingCuration();
  const stats = $("statistics");
  const atStats = curating && stats.checkVisibility() &&
    (stats.getBoundingClientRect().top <= $("source-card").getBoundingClientRect().bottom + 36 ||
      (window.scrollY > 0 && window.scrollY + innerHeight >= document.documentElement.scrollHeight - 2));
  for (const [button, active] of [[$("adjust-curation"), curating && !atStats], [$("back-statistics"), atStats]]) {
    if (active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
}
window.addEventListener("scroll", () => {
  if (showingCuration()) syncSection();
}, {passive: true});
function syncPath() {
  const page = state.page, overview = !$("targeted-overview").hidden;
  const untargeted = untargetedResult(page), curating = showingCuration();
  const scoped = Boolean(page?.overview) && (untargeted || !overview);
  const title = $("batch-title");
  if (untargeted ? curating : scoped) title.removeAttribute("aria-current");
  else title.setAttribute("aria-current", "page");
  const workspace = untargeted && page.curatable;
  $("adjust-curation").hidden = $("back-statistics").hidden = !workspace;
  const fromPlot = !curating && featureOrigin() && !$("statistics-result").hidden;
  $("back-statistics").textContent = fromPlot ? "回到統計圖" : "統計分析";
  if (workspace) {
    const unavailable = !curating && !page.curation && !fromPlot;
    $("back-statistics").setAttribute("aria-disabled", String(unavailable));
    $("back-statistics").dataset.hint = unavailable ? "請先整理矩陣並儲存結果" : "";
    syncSection();
  }
  $("result-scope").textContent = !scoped ? "" : curating ? "整理矩陣" : untargeted ? "" : scopeLabel(page);
  document.querySelector(".result-path-scope").hidden = workspace || !$("result-scope").textContent;
  syncResultActions();
  syncResultBar();
  syncViewTabs();
  syncReviewUrl();
}
export function syncReviewUrl() {
  if (document.body.dataset.mode !== "result") return;
  const params = new URLSearchParams({ page: "result" });
  const page = state.page;
  if (page) {
    params.set("result", page.result_id);
    if (showingCuration()) {
      params.set("panel", "curation");
    } else if (isTargeted(page)) {
      const {target, sample} = targetedReview.position();
      if (target) params.set("target", target);
      if (sample) params.set("sample", sample);
    } else if ($("targeted-overview").hidden) {
      const f = state.filters;
      if (untargetedResult(page) && page.review_scope && page.review_scope !== "matrix")
        params.set("scope", page.review_scope);
      if (f.sample_id) params.set("sample", f.sample_id);
      if (f.nearest_mz != null) params.set("mz", String(f.nearest_mz));
      if (f.mz_min != null) params.set("mz_min", String(f.mz_min));
      if (f.mz_max != null) params.set("mz_max", String(f.mz_max));
      if (f.rt_min != null) params.set("rt_min", String(f.rt_min));
      if (f.rt_max != null) params.set("rt_max", String(f.rt_max));
      if (f.group_ids?.length) {
        params.set("group", f.group_ids.join(","));
        if (f.groupLabel) params.set("group_label", f.groupLabel);
      }
      if (page.offset) params.set("offset", String(page.offset));
      if (state.item?.id) params.set("item", state.item.id);
    }
  }
  navigation.setHash(params);
}
export function showSourceForm(open) {
  if (!open) clearSourceError();
  $("open-form").hidden = !open && Boolean(state.page);
  syncViewTabs();
  syncResultBar();
  if (open) {
    $("source").focus();
    $("source").select();
  }
}
function showTargetedOverview() {
  $("targeted-overview").hidden = false;
  $("review").hidden = true;
  syncPath();
}
async function landOnList(page) {
  $("targeted-overview").hidden = true;
  $("review").hidden = false;
  syncPath();
  if (page.items.length) await selectItem(page.items[0]);
}
export function showCuration() {
  returnToOverview();
  document.dispatchEvent(new CustomEvent("xic:curation-shown", {detail: state.page}));
  document.dispatchEvent(new CustomEvent("xic:page-layout"));
}
function returnToOverview() {
  supersede();
  showTargetedOverview();
  applyPendingCuration();
}
const queryFieldValues = () =>
  [...$("query-form").elements].filter(input => input.id).map(input =>
    [input.id, input.value, input.checked]);
export function resumePosition(route = initialRoute) {
  if (route.get("page") !== "result") return;
  if (!state.page) {
    showSourceForm(true);
    return;
  }
  const routeResult = route.get("result");
  if (routeResult && routeResult !== state.page.result_id) {
    syncReviewUrl();
    return;
  }
  if (route.get("panel") === "curation") {
    if (state.page.curatable) showCuration();
    return;
  }
  const num = (key) => {
    const raw = route.get(key);
    if (raw === null || raw === "") return undefined;
    const value = Number(raw);
    return Number.isFinite(value) ? value : undefined;
  };
  const sample = route.get("sample") || "";
  if (isTargeted(state.page)) {
    showTargetedOverview();
    targetedReview.select({target: route.get("target"), sample});
    return;
  }
  const scope = route.get("scope");
  const mz = num("mz");
  const mzMin = num("mz_min");
  const mzMax = num("mz_max");
  const rtMin = num("rt_min");
  const rtMax = num("rt_max");
  const groups = (route.get("group") || "").split(",").filter(Boolean);
  const offset = num("offset") || 0;
  const itemId = route.get("item") || "";
  const hasQuery = Boolean(
    scope || sample ||
    mz !== undefined || mzMin !== undefined || mzMax !== undefined ||
    rtMin !== undefined || rtMax !== undefined || groups.length || offset || itemId,
  );
  if (!hasQuery) {
    if (untargetedResult(state.page)) {
      if (!$("targeted-overview").hidden || state.page.review_scope !== "matrix" || Object.keys(state.filters).some(k => k !== "review_scope")) {
        action(async () => {
          $("query-form").reset();
          await query(0, { review_scope: "matrix" });
        }, "正在回到上次檢閱的位置…");
      }
    }
    return;
  }
  action(async () => {
    $("target-sample").value = sample;
    $("nearest-mz").value = mz !== undefined ? String(mz) : "";
    $("mz-min").value = mzMin !== undefined ? String(mzMin) : "";
    $("mz-max").value = mzMax !== undefined ? String(mzMax) : "";
    $("rt-min").value = rtMin !== undefined ? String(rtMin) : "";
    $("rt-max").value = rtMax !== undefined ? String(rtMax) : "";
    const filters = {
      review_scope: untargetedResult(state.page) ? (scope || "matrix") : state.page.review_scope,
      ...(isIonGroup(state.page) && sample ? { sample_id: sample } : {}),
    };
    if (mz !== undefined) filters.nearest_mz = mz;
    if (mzMin !== undefined) filters.mz_min = mzMin;
    if (mzMax !== undefined) filters.mz_max = mzMax;
    if (rtMin !== undefined) filters.rt_min = rtMin;
    if (rtMax !== undefined) filters.rt_max = rtMax;
    if (groups.length) {
      filters.group_ids = groups;
      filters.groupLabel = route.get("group_label");
    }
    if (!(await query(offset, filters))) return;
    const item = itemId && state.page.items.find(listed => listed.id === itemId);
    if (item && item.id !== state.item?.id) await selectItem(item);
  }, "正在回到上次檢閱的位置…");
}
navigation.register("review", {
  capture: () => ({
    page: state.page, detail: state.detail, filters: state.filters,
    fields: queryFieldValues(),
    overview: !$("targeted-overview").hidden,
    position: targetedReview.position(),
  }),
  restore(saved) {
    supersede();
    if (saved.page && sameResult(saved.page, state.page)) {
      if (!saved.overview && (state.page !== saved.page || state.detail !== saved.detail)) {
        for (const [id, value, checked] of saved.fields) {
          $(id).value = value;
          $(id).checked = checked;
        }
        state.filters = saved.filters;
        renderPage(saved.page);
        if (saved.detail) restoreDetail(saved.detail);
      }
      if (saved.overview) {
        showTargetedOverview();
      } else {
        $("targeted-overview").hidden = true;
        $("review").hidden = false;
        syncPath();
        if (!state.detail) renderSelectionEmpty();
      }
    }
    if (isTargeted(state.page) && sameResult(saved.page, state.page))
      targetedReview.select(saved.position);
    applyPendingCuration();
    controls();
  },
});
export function browseUntargetedScope(scope) {
  return action(async () => {
    clearQueryTimer();
    const toggleStatus = !showingCuration() && supportsNearestSearch() &&
      (scope === "unresolved" || (scope === "matrix" && state.page.review_scope === "unresolved"));
    const filters = toggleStatus ? queryFields() : {};
    navigation.push();
    if (!toggleStatus) $("query-form").reset();
    $("review-range-filters").open = false;
    await query(0, {...filters, review_scope: scope}, toggleStatus ? state.item?.id : undefined);
  });
}
let lastPlot = null;
export function featureOrigin() {
  return lastPlot && state.filters.group_ids === lastPlot.ids ? lastPlot : null;
}
export function openFeatures(featureIds, groupLabel, target) {
  const dialog = target?.closest("dialog");
  lastPlot = target ? { ids: featureIds, target, zoomed: Boolean(dialog) } : null;
  dialog?.close();
  return action(async () => {
    navigation.push(); $("query-form").reset();
    if (await query(0, {review_scope: "matrix", group_ids: featureIds, groupLabel}))
      window.scrollTo({ top: 0 });
  });
}
const keptLabel = (kept) => `屬於 m/z ${fmt(kept.mz, 3)}`;
function renderPage(page) {
  if (!sameResult(state.page, page)) lastSearch = null;
  state.page = page;
  const targeted = isTargeted(page);
  const nearest = Number.isFinite(page.nearest_mz);
  if (nearest) {
    if (Number($("nearest-mz").value) !== page.nearest_mz)
      $("nearest-mz").value = String(page.nearest_mz);
    state.filters = { ...state.filters, nearest_mz: page.nearest_mz, review_scope: page.review_scope };
    for (const [id, key] of [["rt-min", "rt_min"], ["rt-max", "rt_max"]]) {
      $(id).value = page[key] == null ? "" : String(page[key]);
      if (page[key] != null) state.filters[key] = page[key];
    }
  }
  const ionGroup = isIonGroup(page);
  const noun = ionGroup ? "候選" : "項目";
  $("targeted-overview").hidden = true;
  $("targeted-overview").classList.toggle("targeted-review", targeted);
  if (targeted) targetedReview.show(page, new URLSearchParams(location.hash.slice(1)));
  else {
    targetedReview.clear();
    $("targeted-overview").replaceChildren();
  }
  $("targeted-filters").hidden = !ionGroup;
  syncQueryMode();
  $("curve-padding").hidden = ionGroup;
  const selectedSample = state.filters.sample_id || "";
  $("target-sample").replaceChildren(new Option("全部樣本", ""), ...(page.all_samples || page.samples).map(s => new Option(s.label, s.id)));
  $("target-sample").value = selectedSample;
  clearSelection();
  $("review").hidden = false;
  $("batch-title").textContent = targeted ? "Targeted 結果" : ionGroup ? groupTitle(page) : page.curatable ? "結果檢視" : "Untargeted 結果";
  $("batch-title").dataset.hint = $("result-open-folder").dataset.hint =
    [page.source, page.curation && `依整理結果 ${page.curation.name}`].filter(Boolean).join("\n");
  $("result-condition").hidden = !page.specificity.length;
  $("result-condition").replaceChildren(...(page.specificity.length ? methodCondition(page.specificity) : []));
  const filtered = page.matched_count !== page.run_total;
  const untargetedScope = page.overview?.kind === "untargeted";
  const narrowed = secondaryScope(page) ||
    ["mz_min", "mz_max", "rt_min", "rt_max"].some((key) => key in state.filters) || Boolean(state.filters.group_ids?.length);
  renderScopes(page);
  renderActiveFilters();
  $("list-summary").hidden = untargetedScope && !narrowed;
  $("list-summary").replaceChildren(...(untargetedScope
    ? (narrowed ? [node("span", `${count(page.matched_count)} 筆`)] : [])
    : [node("strong", noun), node("span", filtered
      ? `${count(page.matched_count)} / ${count(page.run_total)}` : count(page.run_total))]));
  syncPath();
  $("nearest-results-note").hidden = !(nearest && page.missing_mz_count);
  $("nearest-results-note").textContent = nearest && page.missing_mz_count
    ? `${count(page.missing_mz_count)} 筆缺少有效 m/z，未排序`
    : "";
  const list = $("item-list");
  list.replaceChildren();
  list.classList.toggle("is-nearest", nearest);
  const excluded = page.review_scope === "candidates" && !ionGroup;
  list.classList.toggle("is-ion-group", ionGroup);
  list.classList.toggle("is-excluded", excluded);
  if (page.items.length) {
    const head = node("div", undefined, "item-head");
    head.setAttribute("aria-hidden", "true");
    head.append(node("span", "m/z"));
    if (nearest) head.append(node("span", "Δ ppm"));
    head.append(node("span", excluded ? "未列入原因" : "RT (min)"));
    if (!excluded && !ionGroup) head.append(node("span", `有值 / ${count(page.samples.length)} 針`));
    list.append(head);
  }
  for (const item of page.items) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "item";
    button.dataset.itemId = item.id;
    button.setAttribute("aria-current", String(item.id === state.item?.id));
    const top = document.createElement("span");
    top.className = "item-top";
    const title = document.createElement("strong");
    title.append(node("span", "m/z ", "sr-only"), fmt(item.precursor_mz, 4));
    const rt = document.createElement("span");
    rt.className = "item-rt";
    rt.append(node("span", "RT ", "sr-only"), fmt(item.rt_apex_min, 2), node("span", " min", "sr-only"));
    top.append(title);
    if (nearest) {
      const distance = node("span", undefined, "item-distance");
      distance.append(node("span", "Δ ", "sr-only"), ppm(item.mz_distance, page.nearest_mz), node("span", " ppm", "sr-only"));
      top.append(distance);
    }
    top.append(excluded ? node("span", item.title, "item-rt") : rt);
    button.append(top);
    if (ionGroup) button.append(node("span", item.title, "item-reason"));
    else if (!excluded) top.append(meter(item.numeric_count, page.samples.length, item.unresolved_count));
    if (item.curation_reason) button.append(node("span",
      [item.curation_reason, item.curation_kept && keptLabel(item.curation_kept)].filter(Boolean).join("，"),
      "item-reason"));
    button.addEventListener("click", (event) => {
      const inspect = item.unresolved_count && (event.detail === 0 || event.target.closest(".meter"));
      action(() => selectItem(item, state.page, Boolean(inspect)), "正在準備檢閱內容…");
    });
    list.append(button);
  }
  if (!page.items.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = ionGroup && page.run_total === 0 ? "這份結果沒有候選紀錄。" : `沒有符合條件的${noun}。`;
    list.append(empty);
  }
  list.scrollTop = 0;
  document.querySelector(".pagination").hidden = page.matched_count <= page.limit;
  const number = $("page-number");
  number.max = Math.ceil(page.matched_count / page.limit);
  number.value = Math.floor(page.offset / page.limit) + 1;
  $("page-label").textContent = `/ ${count(Number(number.max))} 頁`;
  status("");
  controls();
}
async function selectItem(item, page = state.page, inspectCompetition = false) {
  const current = fresh();
  setCurveJob(null);
  const detail = await api("/api/detail", { page_id: page.page_id, item_id: item.id });
  if (current()) {
    if (page !== state.page) renderPage(page);
    restoreDetail(detail, inspectCompetition);
    if (state.samples.size) await startCurves();
  }
}
function restoreDetail(detail, inspectCompetition = false) {
  holdHeight("inline-curve-review");
  clearReview("inline-curve-review");
  state.curveView = null;
  state.detail = detail;
  const item = detail.item;
  $("curve-settings").open = false;
  state.pendingCurves = null;
  state.curveCache.clear();
  $("selection").hidden = false;
  $("selection-empty").hidden = true;
  $("job-progress").hidden = true;
  const matrixRow = ["matrix", "unresolved", "curation_removed"].includes(state.page.review_scope);
  $("item-kind").textContent = matrixRow ? "" : item.title;
  const kept = state.page.items.find((listed) => listed.id === item.id)?.curation_kept;
  $("item-kept").hidden = !kept;
  $("item-kept").textContent = kept ? `${keptLabel(kept)} →` : "";
  $("item-kept").dataset.featureId = kept?.id || "";
  $("item-title").hidden = isIonGroup(state.page);
  $("item-title").replaceChildren(node("span", `m/z ${fmt(item.precursor_mz, 4)}`));
  if (item.rt_apex_min != null)
    $("item-title").append(" · ", node("span", `RT ${fmt(item.rt_apex_min, 2)} min`));
  document
    .querySelectorAll(".item")
    .forEach((button) =>
      button.setAttribute(
        "aria-current",
        String(button.dataset.itemId === item.id),
      ),
    );
  state.samples = new Set(detail.item.saved_curve_sample_ids || []);
  state.viewSamples = new Set();
  $("inline-curve-status").textContent = "";
  showRecorded(inspectCompetition);
  status("");
  syncReviewUrl();
}
async function openBatch(reviewPaths) {
  const page = await loadBatch(reviewPaths, {wholeMatrix: true});
  state.previewChange = null;
  document.dispatchEvent(new CustomEvent("xic:result-opened", {detail: page}));
  return page;
}
async function loadBatch(reviewPaths, {reloading = "", keepCuration = false, wholeMatrix = false} = {}) {
  setCurveJob(null);
  const paths = reviewPaths ? {raw_dir: reviewPaths.raw_dir} : state.page
    ? {previous_result_id: state.page.result_id, raw_dir: $("raw-dir").value} : {};
  const page = await api("/api/open", {
    source: reloading || $("source").value, ...paths, without_curation_preview: wholeMatrix,
  });
  $("raw-dir").value = page.raw_dir;
  if (reviewPaths?.dll_dir) $("dll-dir").value = reviewPaths.dll_dir;
  $("query-form").reset();
  state.filters = {};
  lastPlot = null;
  state.samples = new Set();
  renderPage(page);
  document.dispatchEvent(new CustomEvent("xic:review-loaded", {detail: page}));
  if (!reloading) showSourceForm(false);
  if (untargetedResult(page) && !keepCuration) await landOnList(page);
  else if (page.overview) showTargetedOverview();
  else if (page.items.length) await selectItem(page.items[0]);
  return page;
}
function queryFields() {
  const nearest = supportsNearestSearch();
  const filters = { review_scope: state.page.review_scope,
    ...(isIonGroup(state.page) ? {sample_id: $("target-sample").value} : {}) };
  if (state.filters.group_ids?.length) {
    filters.group_ids = state.filters.group_ids;
    filters.groupLabel = state.filters.groupLabel;
  }
  if (nearest) {
    if (!validateNearestMz()) throw new Error($("nearest-mz-error").textContent);
    if ($("nearest-mz").value.trim()) filters.nearest_mz = Number($("nearest-mz").value);
  } else {
    for (const [id, key] of [["mz-min", "mz_min"], ["mz-max", "mz_max"]])
      if ($(id).value.trim()) filters[key] = Number($(id).value);
  }
  for (const [id, key] of [["rt-min", "rt_min"], ["rt-max", "rt_max"]])
    if ($(id).value.trim()) filters[key] = Number($(id).value);
  return filters;
}
async function query(offset, filters = state.filters, preferredId) {
  const current = fresh();
  if (!$("selection-empty").hidden)
    selectionEmpty("正在查詢結果…", "");
  let page;
  try {
    page = await requestQuery({ ...filters, offset, limit: 25 });
  } catch (error) {
    if (!current()) return false;
    if (!$("selection-empty").hidden)
      selectionEmpty("查詢未完成", `${error.message}。這不代表零筆結果。`);
    throw error;
  }
  if (!current()) return false;
  rememberSearch(filters);
  state.filters = filters;
  renderPage(page);
  if (page.items.length) await selectItem(page.items.find(item => item.id === preferredId) ?? page.items[0]);
  return current();
}
function itemIndex() {
  return state.page && state.item
    ? state.page.items.findIndex((item) => item.id === state.item.id)
    : -1;
}
async function stepItem(step) {
  const current = fresh();
  const from = state.page.offset + itemIndex();
  const target = Math.max(0, Math.min(state.page.matched_count - 1, from + step));
  if (target === from) return status("");
  let page = state.page;
  if (!page.items[target - page.offset]) {
    const offset = Math.floor(target / page.limit) * page.limit;
    page = await requestQuery({ ...state.filters, offset, limit: page.limit });
    if (!current()) return;
  }
  await selectItem(page.items[target - page.offset], page);
  document.querySelector('.item[aria-current="true"]')?.scrollIntoView({ block: "nearest" });
}
$("item-kept").addEventListener("click", () => openFeatures([$("item-kept").dataset.featureId]));
$("result-open-folder").addEventListener("click", () => {
  const folder = openFolder(state.page);
  if (!folder) return;
  api("/api/open-local", { path: folder }).catch((error) =>
    toast(error.message || "無法開啟結果資料夾。", "error"),
  );
});
$("source").addEventListener("input", clearSourceError);
$("open-form").addEventListener("submit", (event) => {
  event.preventDefault();
  action(() => openBatch(), "正在讀取批次結果…", {opens: true});
});
$("nearest-mz").addEventListener("input", validateNearestMz);
$("query-form").addEventListener("submit", (event) => {
  event.preventDefault();
  clearQueryTimer();
  const field = document.activeElement;
  const value = field.value;
  action(async () => {
    if (await query(0, queryFields()) && field === document.activeElement && field.value === value)
      $("item-list").querySelector('.item[aria-current="true"]')?.focus();
  }, "正在搜尋結果…");
});
$("query-form").addEventListener("input", (event) => {
  if (!event.target.matches("input")) return;
  clearQueryTimer();
  if (event.target.id === "nearest-mz" && !validateNearestMz()) return;
  queryTimer = setTimeout(() => {
    queryTimer = null;
    if (!state.page || opening() || !validateNearestMz()) return;
    action(() => query(0, queryFields()), "正在搜尋結果…");
  }, 250);
});
$("query-form").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing || !event.target.matches("input")) return;
  event.preventDefault();
  $("query-form").requestSubmit();
});
$("target-sample").addEventListener("change", () => {
  clearQueryTimer();
  action(() => query(0, queryFields()), "正在更新結果…");
});
$("batch-title").addEventListener("click", () => {
  if (showingCuration()) {
    const scope = state.page?.review_scope;
    const keep = scope && (scope !== "curation_removed" || state.page?.overview?.curation_removed_count);
    window.scrollTo({top: 0});
    if (!keep) return browseUntargetedScope("matrix");
    action(async () => {
      navigation.push();
      await query(state.page.offset, state.filters, state.item?.id);
    });
  }
});
$("adjust-curation").addEventListener("click", () => {
  if (!showingCuration()) {
    navigation.push();
    showCuration();
  }
  window.scrollTo({top: 0});
  syncSection();
});
$("back-statistics").onclick = () => {
  if ($("back-statistics").ariaDisabled !== "true" && !showingCuration()) {
    navigation.push();
    showCuration();
  }
};
$("page-jump").onsubmit = event => {
  event.preventDefault();
  const offset = ($("page-number").valueAsNumber - 1) * state.page.limit;
  if (offset !== state.page.offset)
    action(() => query(offset), "正在跳至指定頁…");
};
document.addEventListener("focusin", ({ target }) => {
  if (target.matches('input[type="number"], input[inputmode="decimal"]') && !target.readOnly)
    target.select();
});
$("page-number").onblur = event => {
  if (state.page) event.target.value = Math.floor(state.page.offset / state.page.limit) + 1;
};
$("previous").addEventListener("click", () =>
  action(() => query(Math.max(0, state.page.offset - state.page.limit)), "正在載入上一頁…"),
);
$("next").addEventListener("click", () =>
  action(() => query(state.page.offset + state.page.limit), "正在載入下一頁…"),
);
$("list-toggle").addEventListener("click", () => {
  const collapsed = $("review").classList.toggle("list-collapsed");
  const label = collapsed ? "展開清單" : "收合清單";
  $("list-toggle").setAttribute("aria-expanded", String(!collapsed));
  $("list-toggle").setAttribute("aria-label", label);
  $("list-toggle").dataset.hint = label;
});
bindSources(isIonGroup);
document.addEventListener("keydown", (event) => {
  if (
    !["ArrowDown", "ArrowUp"].includes(event.key) ||
    event.ctrlKey || event.metaKey || event.altKey || event.shiftKey ||
    !$("review").checkVisibility() || itemIndex() < 0 ||
    document.querySelector("dialog[open], :popover-open") ||
    event.target.closest?.("input, select, textarea, svg, [contenteditable]")
  )
    return;
  event.preventDefault();
  stepByKey(event.key === "ArrowDown" ? 1 : -1);
});
document.addEventListener("input", ({ target }) => {
  if (!target.matches("input.path")) return;
  const quoted = target.value.match(/^\s*"([^"]+)"\s*$/);
  if (quoted) target.value = quoted[1];
}, true);
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-browse]");
  if (!button || button.getAttribute("aria-busy") === "true") return;
  const target = $(button.dataset.browse);
  button.setAttribute("aria-busy", "true");
  try {
    const { path } = await api("/api/pick", {
      kind: button.dataset.kind || "folder",
      path: target.value,
    });
    if (!path) return;
    target.value = path;
    target.dispatchEvent(new Event("input", { bubbles: true }));
    target.dispatchEvent(new Event("change", { bubbles: true }));
    if (target.form === $("open-form")) target.form.requestSubmit();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    button.removeAttribute("aria-busy");
  }
});
export function openReview(source, reviewPaths) {
  const message = "正在讀取分析結果…";
  return action(async () => {
    $("source").value = source;
    let notice;
    const timer = setTimeout(() => {
      if ($("analysis-result").hidden) notice = toast(message, "working");
    }, 250);
    try {
      return await openBatch(reviewPaths);
    } finally {
      clearTimeout(timer);
      notice?.remove();
    }
  }, message, {opens: true});
}
export function curationPreviewSettled(sourceDir) {
  const source = folderKey(sourceDir);
  if (!source || folderKey(resultFolder(state.page)) !== source) return;
  const previous = state.previewChange;
  if (previous?.source === source && previous.kind === "drop") return;
  const hadPreview = state.page.curation_preview ||
    (previous?.source === source && previous.kind === "follow");
  if (!hadPreview) return;
  state.previewChange = {source, kind: "drop", pending: true};
  applyPendingCuration();
}
export function curationPreviewed(sourceDir) {
  state.previewChange = {source: folderKey(sourceDir), kind: "follow", pending: true};
  applyPendingCuration();
}
export function curationPublished(result) {
  state.publishedCuration = result.source_dir;
  applyPendingCuration();
}
export function analysisBusyChanged() {
  controls();
}
export function analysisStarted() {
  if (state.job || (state.curveView && !state.curveView.id)) {
    setCurveJob(null);
    curveMessage("已停止曲線載入，分析工作已開始。", false, "");
    controls();
  }
}
export const session = openSession();
export const ready = action(async () => {
  const { defaults } = await session;
  $("source").value = defaults.source || "";
  $("dll-dir").value = defaults.dll_dir || "";
  const review = await api("/api/review");
  if (review.page) {
    $("source").value = review.page.source;
    $("raw-dir").value = review.page.raw_dir;
    renderPage(review.page);
    showSourceForm(false);
    if (review.job) state.samples = new Set(review.job.sample_ids);
    if (review.page.overview && !untargetedResult(review.page)) showTargetedOverview();
    else if (review.detail) restoreDetail(review.detail);
    else if (untargetedResult(review.page)) await landOnList(review.page);
    if (review.job) {
      setCurveJob(review.job);
      state.curveView = {id: null};
      $("job-progress").hidden = false;
      pollJob(review.job.id, state.curveView);
    }
  } else if ($("source").value) await openBatch({raw_dir: defaults.review_raw_dir});
  else status("");
  return { page: state.page, opened: !review.page && !!defaults.source };
}, "正在連接本機工作區…", {opens: true});
