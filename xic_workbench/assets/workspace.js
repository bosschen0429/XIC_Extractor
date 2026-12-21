import { $, api, count, downloadLabels, downloadResult, fmt, initialRoute, meter, navigation, node, openSession, toast } from "./workspace_ui.js";
import { createCurveReview } from "./workspace_curves.js";
import { renderUntargetedOverview } from "./workspace_overview.js";
import { createTargetedReview } from "./workspace_targeted.js";
const state = {
  page: null,
  get item() { return this.detail?.item ?? null; },
  detail: null,
  curveView: null,
  curveCache: new Map(),
  previewChange: null,
  latestPreviewId: null,
  landing: false,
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
const isDeltaMass = (page) => ["delta_mass_discovery", "delta_mass_review"].includes(page?.source_kind);
const untargetedResult = (page) => page?.overview?.kind === "untargeted" && !isDeltaMass(page);
const showingCuration = () => untargetedResult(state.page) && !$("targeted-overview").hidden && !state.landing;
const ppm = (distance, mz) => {
  const value = (distance / mz) * 1e6;
  return value < 10 ? value.toFixed(1) : Math.round(value).toLocaleString();
};
function status(message, kind = "", detail = "") {
  $("status").textContent = message;
  $("status").className = `inline-status ${kind}`;
  $("status").title = detail;
}
function curveStatus(message, kind = "", detail = "") {
  $("inline-curve-status").textContent = message;
  $("inline-curve-status").className = kind;
  $("inline-curve-status").title = detail || message;
}
const {
  bindSources, clearReview, curveMessage, holdHeight,
  pollJob, setCurveJob, showCurveView, showRecorded, startCurves,
} = createCurveReview(state, {action, controls, status, curveStatus});
const targetedReview = createTargetedReview(() => syncReviewUrl());
function requestQuery(filters) {
  setCurveJob(null);
  return api("/api/query", { ...filters, result_id: state.page.result_id });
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
  const message = invalid ? "請輸入大於 0 的 m/z，或留白瀏覽全部。" : "";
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
  $("review-range-filters").querySelector("summary").textContent = nearest
    ? "RT 範圍" : "m/z / RT 範圍";
  const ranges = nearest ? ["rt-min", "rt-max"] : ["mz-min", "mz-max", "rt-min", "rt-max"];
  if (ranges.some((id) => $(id).value)) $("review-range-filters").open = true;
  validateNearestMz();
}
export const folderKey = (path) =>
  (path || "").trim().replace(/[\\/]+/g, "/").replace(/\/$/, "").toLowerCase();
const resultFolder = (page) =>
  page?.result_folder || page?.source?.replace(/[\\/][^\\/]+$/, "") || "";
const previewMatchesPage = (page) =>
  Boolean(page?.curation_preview_id && state.latestPreviewId &&
    page.curation_preview_id === state.latestPreviewId);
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
    action(() => loadBatch(undefined, showingCuration()), "正在套用新的整理結果…", {opens: true});
    return;
  }

  if (!change) return;
  if (change.source !== folder || page?.curation || page?.overview?.kind !== "untargeted") {
    state.previewChange = null;
    return;
  }
  const overview = !$("targeted-overview").hidden;
  if (!change.pending || (change.kind === "follow" && !overview && !change.force)) return;
  change.pending = false;
  if (change.kind === "unavailable") {
    state.previewChange = null;
    state.awaitingPreview = false;
    showUntargetedSummary(page);
    if (state.landing) action(() => landOnList(page));
    else showTargetedOverview();
    return;
  }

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
    state.awaitingPreview = false;
    if (removed) state.filters = {review_scope: "matrix"};
    renderPage(updated);
    if (state.landing) await landOnList(updated);
    else if (overview) showTargetedOverview();
  });
}
function controls() {
  const busy = opening();
  document
    .querySelectorAll("[data-idle]")
    .forEach((element) => (element.disabled = busy));
  if ($("result-save-curated").dataset.previewMismatch === "true")
    $("result-save-curated").disabled = true;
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
function action(work, message, {opens = false, step = 0} = {}) {
  return new Promise((resolve) => enqueue({work, message, opens, step, resolve}));
}
function enqueue(op) {
  if (!ops.running) return void run(op);
  if (opening() || (ops.queued?.opens && !op.opens)) return op.resolve();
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
async function run(op) {
  ops.running = op;
  const rest = op.step - Math.sign(op.step);
  if (rest) ops.queued = {...op, step: rest};
  const current = fresh();
  controls();
  if (op.message) status(op.message, "working");
  try {
    op.resolve(await op.work(op));
  } catch (error) {
    if (current()) status(error.message, "error", error.detail);
    op.resolve();
  } finally {
    ops.running = null;
    const next = ops.queued;
    ops.queued = null;
    if (next) run(next);
    else applyPendingCuration();
    controls();
  }
}
function stepWork(op) {
  if (op.step && itemIndex() >= 0) return stepItem(Math.sign(op.step));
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
  if (isDeltaMass(state.page) && state.page.run_total === 0)
    selectionEmpty("沒有保存的候選", "");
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
  if (!counts) return;
  const labels = reviewScopes(page);
  const scopes = [
    ["matrix", counts.matrix_count],
    ["curation_removed", counts.curation_removed_count],
    ["unresolved", counts.unresolved_count],
    ["archive", counts.archive_count],
    ["candidates", counts.candidate_count],
  ].filter(([scope, n]) => n || scope === "matrix" || scope === page.review_scope);
  $("scope-buttons").replaceChildren(...scopes.map(([scope, n]) =>
    scopeButton(labels[scope], n, page.review_scope === scope, () => browseUntargetedScope(scope))));
}
function scopeButton(label, n, pressed, open) {
  const button = node("button", undefined, "scope-button");
  button.type = "button";
  button.dataset.idle = "";
  button.setAttribute("aria-pressed", String(pressed));
  button.append(node("span", label), node("span", count(n), "scope-count"));
  button.addEventListener("click", open);
  return button;
}
function rangeChipLabel(prefix, lo, hi, unit = "") {
  const suffix = unit ? ` ${unit}` : "";
  if (lo != null && hi != null) return `${prefix} ${lo}–${hi}${suffix}`;
  if (lo != null) return `${prefix} ≥ ${lo}${suffix}`;
  return `${prefix} ≤ ${hi}${suffix}`;
}
function renderActiveFilters(page) {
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
      clear();
      validateNearestMz();
      action(() => query(0, queryFields()), "正在更新結果…");
    });
    chips.push(button);
  };
  if (filters.nearest_mz != null) {
    add("nearest_mz", `m/z ≈ ${page.nearest_mz ?? filters.nearest_mz}`, () => {
      $("nearest-mz").value = "";
    });
  }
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
    add("group_ids", "指定項目", () => {
      state.filters = { ...state.filters, group_ids: undefined };
    });
  }
  host.hidden = !chips.length;
  host.replaceChildren(...chips);
  if (chips.length > 1) {
    const clearAll = node("button", "清除全部", "text-button");
    clearAll.type = "button";
    clearAll.id = "clear-all-filters";
    clearAll.dataset.idle = "";
    clearAll.addEventListener("click", () => {
      clearQueryTimer();
      for (const id of ["nearest-mz", "mz-min", "mz-max", "rt-min", "rt-max"]) $(id).value = "";
      state.filters = { ...state.filters, group_ids: undefined };
      validateNearestMz();
      action(() => query(0, queryFields()), "正在讀取全批結果…");
    });
    host.append(clearAll);
  }
}
const scopeName = (page) => isDeltaMass(page) ? "Delta Mass 候選" : reviewScopes(page)[page.review_scope];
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
const formatCurationVersion = (name) => {
  const match = /^matrix_curation_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})/.exec(name || "");
  return match ? `${match[2]}/${match[3]} ${match[4]}:${match[5]}` : name || "";
};
const scopeHeading = (page) => {
  if (untargetedResult(page) && page.review_scope === "matrix") {
    if (page.curation) return `保留 · ${formatCurationVersion(page.curation.name)}`;
    if (page.curation_preview) return "保留（預覽）";
  }
  return scopeLabel(page);
};
function syncResultActions() {
  const page = state.page;
  const targeted = isTargeted(page);
  const untargeted = untargetedResult(page);
  const curating = showingCuration();
  const folderButton = $("result-open-folder");
  folderButton.hidden = !targeted || !resultFolder(page);
  const saveCurated = $("result-save-curated");
  saveCurated.hidden = !(untargeted && !curating && !page.curation && page.curation_preview);
  const mismatch = !saveCurated.hidden && !previewMatchesPage(page);
  saveCurated.dataset.previewMismatch = String(mismatch);
  saveCurated.disabled = opening() || mismatch;
  const download = $("result-download");
  let artifact = null;
  let label = "";
  let title = "";
  if (targeted && page.result_artifact) {
    artifact = page.result_artifact;
    label = downloadLabels.workbook;
    title = "下載 Excel 副本（僅含 Excel，不含 XIC 曲線）";
  } else if (untargeted && curating) {
    artifact = page.raw_matrix_artifact || page.result_artifact;
    label = downloadLabels.matrix;
    title = artifact?.name || "";
  } else if (untargeted && page.curation) {
    artifact = page.result_artifact;
    label = downloadLabels.curatedMatrix;
    title = artifact?.name || "";
  } else if (untargeted && !page.curation_preview && !state.awaitingPreview && page.result_artifact) {
    artifact = page.result_artifact;
    label = downloadLabels.matrix;
    title = artifact.name;
  } else if (!untargeted && !targeted && page?.result_artifact) {
    artifact = page.result_artifact;
    label = downloadLabels.matrix;
    title = artifact.name;
  }
  download.hidden = !artifact;
  if (artifact) {
    download.href = artifact.url;
    download.download = artifact.name;
    download.title = title || artifact.name;
    download.querySelector("span").textContent = label;
  } else {
    download.removeAttribute("href");
    download.removeAttribute("download");
    download.removeAttribute("title");
  }
}
function syncPath() {
  const page = state.page, overview = !$("targeted-overview").hidden;
  const untargeted = untargetedResult(page), curating = showingCuration();
  const scoped = Boolean(page?.overview) && (untargeted ? !state.landing || !overview : !overview);
  const title = $("batch-title");
  if (untargeted ? curating : scoped) title.removeAttribute("aria-current");
  else title.setAttribute("aria-current", "page");
  document.querySelector(".result-path-scope").hidden = !scoped;
  $("adjust-curation").hidden = !untargeted || !page.overview || !page.curatable || curating ||
    state.awaitingPreview;
  $("result-scope").textContent = !scoped ? "" : curating ? "整理矩陣" : scopeHeading(page);
  syncResultActions();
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
      if (f.group_ids?.length) params.set("group", f.group_ids.join(","));
      if (page.offset) params.set("offset", String(page.offset));
      if (state.item?.id) params.set("item", state.item.id);
    }
  }
  navigation.setHash(params);
}
export function showSourceForm(open) {
  $("open-form").hidden = !open && Boolean(state.page);
  $("open-result").setAttribute("aria-expanded", String(!$("open-form").hidden));
  if (open) $("source").focus();
}
function showTargetedOverview() {
  $("targeted-overview").hidden = false;
  $("review").hidden = true;
  syncPath();
}
async function landOnList(page) {
  state.landing = false;
  $("targeted-overview").hidden = true;
  $("review").hidden = false;
  syncPath();
  if (page.items.length) await selectItem(page.items[0]);
}
export function showCuration() {
  state.landing = false;
  returnToOverview();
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
      ...(isDeltaMass(state.page) && sample ? { sample_id: sample } : {}),
    };
    if (mz !== undefined) filters.nearest_mz = mz;
    if (mzMin !== undefined) filters.mz_min = mzMin;
    if (mzMax !== undefined) filters.mz_max = mzMax;
    if (rtMin !== undefined) filters.rt_min = rtMin;
    if (rtMax !== undefined) filters.rt_max = rtMax;
    if (groups.length) filters.group_ids = groups;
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
    waiting: state.landing,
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
      if (saved.overview && !(saved.waiting && !state.landing)) {
        showTargetedOverview();
      } else {
        $("targeted-overview").hidden = true;
        $("review").hidden = false;
        if (
          untargetedResult(state.page) &&
          !state.page.curation &&
          state.page.curation_preview &&
          !previewMatchesPage(state.page)
        ) {
          state.previewChange = {
            source: folderKey(resultFolder(state.page)),
            kind: state.latestPreviewId ? "follow" : "drop",
            pending: true,
            force: true,
          };
        }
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
    navigation.push(); $("query-form").reset();
    await query(0, {review_scope: scope});
  });
}
export function openFeature(featureId) {
  return action(async () => {
    navigation.push(); $("query-form").reset();
    await query(0, {review_scope: "matrix", group_ids: [featureId]});
    window.scrollTo({ top: 0 });
  });
}
function showUntargetedSummary() {
  renderUntargetedOverview(state.awaitingPreview);
  controls();
}
const keptLabel = (kept) => `屬於 m/z ${fmt(kept.mz, 3)}`;
function renderPage(page, keepOpen = false) {
  state.page = page;
  const targeted = isTargeted(page);
  const nearest = Number.isFinite(page.nearest_mz);
  if (nearest) {
    if (Number($("nearest-mz").value) !== page.nearest_mz)
      $("nearest-mz").value = String(page.nearest_mz);
    state.filters = {nearest_mz: page.nearest_mz, review_scope: page.review_scope};
    for (const [id, key] of [["rt-min", "rt_min"], ["rt-max", "rt_max"]]) {
      $(id).value = page[key] == null ? "" : String(page[key]);
      if (page[key] != null) state.filters[key] = page[key];
    }
  }
  const deltaMass = isDeltaMass(page);
  const noun = deltaMass ? "候選" : "項目";
  $("targeted-overview").hidden = true;
  $("targeted-overview").classList.toggle("targeted-review", targeted);
  if (targeted) targetedReview.show(page, new URLSearchParams(location.hash.slice(1)));
  else {
    targetedReview.clear();
    if (page.overview?.kind === "untargeted") showUntargetedSummary();
    else $("targeted-overview").replaceChildren();
  }
  $("targeted-filters").hidden = !deltaMass;
  syncQueryMode();
  $("curve-padding").hidden = deltaMass;
  const selectedSample = state.filters.sample_id || "";
  $("target-sample").replaceChildren(new Option("全部樣本", ""), ...(page.all_samples || page.samples).map(s => new Option(s.label, s.id)));
  $("target-sample").value = selectedSample;
  if (!keepOpen) clearSelection();
  else if (!state.curveView?.id) state.curveView = null;
  $("review").hidden = false;
  document.querySelector(".result-path").hidden = false;
  $("batch-title").textContent = targeted ? "Targeted 結果" : deltaMass ? "Delta Mass 候選" : "Untargeted 結果";
  $("batch-title").title = [page.source, page.curation && `依整理結果 ${page.curation.name}`].filter(Boolean).join("\n");
  const filtered = page.matched_count !== page.run_total;
  const untargetedScope = page.overview?.kind === "untargeted";
  const narrowed = ["nearest_mz", "mz_min", "mz_max", "rt_min", "rt_max"].some((key) => key in state.filters) || Boolean(state.filters.group_ids?.length);
  renderScopes(page);
  renderActiveFilters(page);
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
  for (const item of page.items) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "item";
    button.dataset.itemId = item.id;
    button.setAttribute("aria-current", String(item.id === state.item?.id));
    const top = document.createElement("span");
    top.className = "item-top";
    const title = document.createElement("strong");
    title.textContent = `m/z ${fmt(item.precursor_mz, 4)}`;
    const rt = document.createElement("span");
    rt.className = "item-rt";
    rt.textContent = `RT ${fmt(item.rt_apex_min, 2)} min`;
    top.append(title, rt);
    const bottom = document.createElement("span");
    bottom.className = "item-bottom";
    if (deltaMass) bottom.append(node("span", item.title));
    else bottom.append(meter(item.numeric_count, page.samples.length, "有值樣本"));
    if (item.unresolved_count) bottom.append(node("span", `${count(item.unresolved_count)} 格跨列競用`, "chip"));
    button.append(top);
    if (nearest) {
      button.append(node("span", `Δ ${ppm(item.mz_distance, page.nearest_mz)} ppm`, "item-distance"));
    }
    button.append(bottom);
    if (item.curation_reason) button.append(node("span",
      [item.curation_reason, item.curation_kept && keptLabel(item.curation_kept)].filter(Boolean).join("，"),
      "item-reason"));
    button.addEventListener("click", () =>
      action(() => selectItem(item), "正在準備檢閱內容…"),
    );
    list.append(button);
  }
  if (!page.items.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = deltaMass && page.run_total === 0 ? "沒有保存的候選。" : `沒有符合條件的${noun}。`;
    list.append(empty);
  }
  list.scrollTop = 0;
  document.querySelector(".pagination").hidden = page.matched_count <= page.limit;
  $("page-label").textContent = `${count(Math.floor(page.offset / page.limit) + 1)} / ${count(Math.ceil(page.matched_count / page.limit))} 頁`;
  status("");
  controls();
}
async function selectItem(item) {
  const current = fresh();
  setCurveJob(null);
  const detail = await api("/api/detail", { page_id: state.page.page_id, item_id: item.id });
  if (current()) {
    restoreDetail(detail);
    if (state.samples.size) await startCurves();
  }
}
function restoreDetail(detail) {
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
  $("item-title").hidden = isDeltaMass(state.page);
  $("item-title").textContent = `m/z ${fmt(item.precursor_mz, 4)} · RT ${fmt(item.rt_apex_min, 2)} min`;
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
  showRecorded();
  status("");
  syncReviewUrl();
}
async function openBatch(reviewPaths) {
  const page = await loadBatch(reviewPaths);
  document.dispatchEvent(new CustomEvent("xic:result-opened", {detail: page}));
  return page;
}
async function loadBatch(reviewPaths, keepCuration = false) {
  setCurveJob(null);
  const paths = reviewPaths ? {raw_dir: reviewPaths.raw_dir} : state.page
    ? {previous_result_id: state.page.result_id, raw_dir: $("raw-dir").value} : {};
  const page = await api("/api/open", {source: $("source").value, ...paths});
  $("raw-dir").value = page.raw_dir;
  if (reviewPaths?.dll_dir) $("dll-dir").value = reviewPaths.dll_dir;
  $("query-form").reset();
  state.filters = {};
  state.samples = new Set();
  state.awaitingPreview = page.overview?.kind === "untargeted" && page.curatable &&
    !page.curation && !page.curation_preview;
  renderPage(page);
  document.dispatchEvent(new CustomEvent("xic:review-loaded", {detail: page}));
  showSourceForm(false);
  state.landing = untargetedResult(page) && !keepCuration;
  if (!state.landing) {
    if (page.overview) showTargetedOverview();
    else if (page.items.length) await selectItem(page.items[0]);
  } else if (state.awaitingPreview) showTargetedOverview();
  else await landOnList(page);
  return page;
}
function queryFields() {
  const nearest = supportsNearestSearch();
  const filters = { review_scope: state.page.review_scope,
    ...(isDeltaMass(state.page) ? {sample_id: $("target-sample").value} : {}) };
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
async function query(offset, filters = state.filters, select = null) {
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
  state.filters = filters;
  const keepOpen = page.items.some((item) => item.id === select);
  renderPage(page, keepOpen);
  if (!keepOpen && page.items.length)
    await selectItem(select === "last" ? page.items.at(-1) : page.items[0]);
  return current();
}
function itemIndex() {
  return state.page && state.item
    ? state.page.items.findIndex((item) => item.id === state.item.id)
    : -1;
}
async function stepItem(step) {
  const page = state.page, target = itemIndex() + step;
  if (target >= 0 && target < page.items.length) {
    await selectItem(page.items[target]);
    document.querySelector(`.item[data-item-id="${CSS.escape(page.items[target].id)}"]`)
      ?.scrollIntoView({ block: "nearest" });
    return;
  }
  const offset = page.offset + step * page.limit;
  if (offset < 0 || offset >= page.matched_count) return;
  await query(offset, state.filters, step < 0 ? "last" : "first");
}
$("item-kept").addEventListener("click", () => openFeature($("item-kept").dataset.featureId));
$("result-open-folder").addEventListener("click", () => {
  const folder = resultFolder(state.page);
  if (!folder) return;
  api("/api/open-local", { path: folder }).catch((error) =>
    toast(error.message || "無法開啟結果資料夾。", "error"),
  );
});
$("result-save-curated").addEventListener("click", () => $("curation-export")?.click());
$("result-download").addEventListener("click", downloadResult);
$("open-form").addEventListener("submit", (event) => {
  event.preventDefault();
  action(() => openBatch(), "正在讀取批次結果…", {opens: true});
});
$("nearest-mz").addEventListener("input", validateNearestMz);
$("query-form").addEventListener("submit", (event) => {
  event.preventDefault();
  clearQueryTimer();
  action(() => query(0, queryFields()), "正在搜尋全批結果…");
});
$("query-form").addEventListener("input", (event) => {
  if (!event.target.matches("input")) return;
  clearQueryTimer();
  if (event.target.id === "nearest-mz" && !validateNearestMz()) return;
  queryTimer = setTimeout(() => {
    queryTimer = null;
    if (!state.page || opening() || !validateNearestMz()) return;
    action(() => query(0, queryFields()), "正在搜尋全批結果…");
  }, 250);
});
$("query-form").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || !event.target.matches("input")) return;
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
    browseUntargetedScope(keep ? scope : "matrix");
  }
});
$("adjust-curation").addEventListener("click", () => {
  navigation.push();
  showCuration();
});
$("previous").addEventListener("click", () =>
  action(() => query(Math.max(0, state.page.offset - 25)), "正在載入上一頁…"),
);
$("next").addEventListener("click", () =>
  action(() => query(state.page.offset + 25), "正在載入下一頁…"),
);
$("list-toggle").addEventListener("click", () => {
  const collapsed = $("review").classList.toggle("list-collapsed");
  const label = collapsed ? "展開清單" : "收合清單";
  $("list-toggle").setAttribute("aria-expanded", String(!collapsed));
  $("list-toggle").setAttribute("aria-label", label);
  $("list-toggle").title = label;
});
bindSources(isDeltaMass);
document.addEventListener("keydown", (event) => {
  if (
    !["ArrowDown", "ArrowUp"].includes(event.key) ||
    event.ctrlKey || event.metaKey || event.altKey || event.shiftKey ||
    $("review").hidden || itemIndex() < 0 ||
    document.querySelector("dialog[open]") ||
    event.target.closest?.("input, select, textarea, svg, [contenteditable]")
  )
    return;
  event.preventDefault();
  stepByKey(event.key === "ArrowDown" ? 1 : -1);
});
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
  } catch (error) {
    toast(error.message, "error");
  } finally {
    button.removeAttribute("aria-busy");
  }
});
export function openReview(source, reviewPaths) {
  return action(() => {
    $("source").value = source;
    return openBatch(reviewPaths);
  }, "正在讀取分析結果…", {opens: true});
}
export function curationPreviewSettled(sourceDir) {
  const source = folderKey(sourceDir);
  if (!source || folderKey(resultFolder(state.page)) !== source) return;
  state.latestPreviewId = null;
  const previous = state.previewChange;
  if (previous?.source === source && previous.kind === "drop") return;
  const hadPreview = state.page.curation_preview ||
    (previous?.source === source && previous.kind === "follow");
  if (!hadPreview && !state.awaitingPreview) return;
  state.previewChange = {source, kind: hadPreview ? "drop" : "unavailable", pending: true};
  applyPendingCuration();
}
export function curationPreviewed(sourceDir, previewId = null) {
  const source = folderKey(sourceDir);
  if (source && folderKey(resultFolder(state.page)) === source)
    state.latestPreviewId = previewId;
  state.previewChange = {source, kind: "follow", pending: true};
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
