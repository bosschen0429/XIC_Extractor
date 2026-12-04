import { analysis } from "./analysis_state.js";
import { api, downloadLabels, downloadResult, navigation, openSession, toast } from "./workspace_ui.js";
const $ = (id) => document.getElementById(id);
const state = {
  page: null,
  get item() { return this.detail?.item ?? null; },
  detail: null,
  curveView: null,
  curveCache: new Map(),
  curveOpener: null,
  busy: false,
  previewChange: null,
  publishedCuration: null,
  job: null,
  samples: new Set(),
  viewSamples: new Set(),
  pendingCurves: null,
  pendingStep: 0,
  pendingOverview: false,
  filters: {},
};
const isDeltaMass = (page) => ["delta_mass_discovery", "delta_mass_review"].includes(page?.source_kind);
const fmt = (value, digits) =>
  Number.isFinite(value) ? value.toFixed(digits) : "—";
const count = (value) => Number(value).toLocaleString();
const ppm = (distance, mz) => {
  const value = (distance / mz) * 1e6;
  return value < 10 ? value.toFixed(1) : Math.round(value).toLocaleString();
};
const scientific = (value) => {
  const [mantissa, exponent] = value.toExponential(2).split("e");
  const power = Number(exponent);
  return `${mantissa}E${power < 0 ? "-" : "+"}${String(Math.abs(power)).padStart(2, "0")}`;
};
let statusOwner = "review";
function status(message, kind = "", owner = "review", detail = "") {
  statusOwner = owner;
  $("status").textContent = message;
  $("status").className = `inline-status ${kind}`;
  $("status").title = detail;
}
function curveStatus(message, kind = "", detail = "") {
  $("xic-status").textContent = message;
  $("inline-curve-status").textContent = message;
  $("inline-curve-status").className = kind;
  $("inline-curve-status").title = detail;
  if (state.page?.source_kind !== "targeted_workbook") {
    if (statusOwner === "curves") status("", "", "curves");
    return;
  }
  if (statusOwner === "curves" || !$("status").classList.contains("error"))
    status(message, kind, "curves");
}
const reviewSlots = new Map();
function clearReview(id) {
  const slot = reviewSlots.get(id);
  if (slot) {
    reviewSlots.delete(id);
    slot.handle?.destroy();
  }
  $(id).replaceChildren();
  delete $(id).dataset.viewId;
}
async function mountReview(id, view, mode, read = null) {
  const previous = reviewSlots.get(id);
  if (previous?.view === view && previous.handle) return true;
  const host = $(id);
  host.style.minHeight = host.offsetHeight ? `${host.offsetHeight}px` : "";
  try {
    return await replaceReview(id, view, mode, read);
  } finally {
    host.style.minHeight = "";
  }
}
async function replaceReview(id, view, mode, read) {
  clearReview(id);
  const slot = {view, detail: state.detail, handle: null};
  reviewSlots.set(id, slot);
  try {
    const payload = await api(`/api/views/${view}`);
    if (reviewSlots.get(id) !== slot || state.detail !== slot.detail) return;
    if (id === "xic-review" && !$("xic-dialog").open) {
      clearReview(id);
      return;
    }
    const readable = state.item.curve_sample_ids;
    const shown = read || state.item.saved_curve_sample_ids || [];
    slot.handle = window.XicInspector.mount($(id), payload, {
      mode,
      samples: state.page.all_samples,
      sampleIds: state.page.samples.map(sample => sample.id),
      requestableSampleIds: readable.filter(id => !shown.includes(id)),
      missingCurveLabels: Object.fromEntries(state.page.samples.map(({id}) =>
        [id, !readable.includes(id) ? "無觀測座標" : read?.includes(id) ? "無可用訊號" : ""])),
      onRequestCurves: request => {
        if (reviewSlots.get(id) === slot && state.detail === slot.detail)
          requestCurves(request);
      },
    });
    $(id).dataset.viewId = view;
    return true;
  } catch (error) {
    if (reviewSlots.get(id) !== slot || state.detail !== slot.detail) return;
    clearReview(id);
    if (mode !== "curves") status(error.message, "error");
    else if (view === state.detail?.view_id) curveStatus(error.message, "error");
    else curveMessage(error.message, true);
  }
}
function requestQuery(filters) {
  setCurveJob(null);
  return api("/api/query", { ...filters, result_id: state.page.result_id });
}
const sameResult = (a, b) => Boolean(a && b) && a.result_id === b.result_id;
function supportsNearestSearch() {
  return state.page?.source_kind !== "targeted_workbook" &&
    ["matrix", "unresolved"].includes(state.page?.review_scope);
}
function nearestSearchMode() {
  return supportsNearestSearch() && $("untargeted-search-mode").value === "nearest";
}
function validateNearestMz() {
  const text = $("nearest-mz").value.trim();
  const value = Number(text);
  const invalid = nearestSearchMode() && text !== "" &&
    (!Number.isFinite(value) || value <= 0);
  const message = invalid ? "請輸入大於 0 的 m/z，或留白瀏覽全部。" : "";
  $("nearest-mz").setCustomValidity(message);
  $("nearest-mz").setAttribute("aria-invalid", String(invalid));
  $("nearest-mz-error").textContent = message;
  $("nearest-mz-error").hidden = !invalid;
  return !invalid;
}
function syncQueryMode() {
  const nearest = nearestSearchMode(), busy = state.busy;
  $("untargeted-search").hidden = !supportsNearestSearch();
  $("untargeted-search-mode").disabled = busy || !supportsNearestSearch();
  $("nearest-mz-field").hidden = !nearest;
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
const resultFolder = (page) => page?.source.replace(/[\\/][^\\/]+$/, "");
function applyPendingCuration() {
  const published = state.publishedCuration;
  const change = state.previewChange;
  if (state.busy || (!published && !change)) return;
  const page = state.page;
  const folder = folderKey(resultFolder(page));
  state.publishedCuration = null;
  if (page && published && folderKey(published) === folder) {
    if (page.curation && folderKey($("source").value) === folderKey(page.curation.path))
      $("source").value = published;
    action(loadBatch, "正在套用新的整理結果…");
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
  if (change.kind === "unavailable") {
    state.previewChange = null;
    state.awaitingPreview = false;
    renderUntargetedOverview(page.overview, page.curation_causes);
    showTargetedOverview();
    return;
  }

  const dropping = change.kind === "drop";
  const removed = dropping && page.review_scope === "curation_removed";
  const revision = navigation.revision;
  const current = () => {
    if (state.previewChange !== change) return false;
    const stillOverview = !$("targeted-overview").hidden;
    if (state.page === page && overview === stillOverview &&
        (overview || navigation.revision === revision)) return true;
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
    if (overview) showTargetedOverview();
  });
}
function controls() {
  const busy = state.busy, analysisBusy = Boolean(analysis?.snapshot.busy);
  document
    .querySelectorAll("[data-idle]")
    .forEach((element) => (element.disabled = busy));
  document
    .querySelectorAll(".item")
    .forEach((element) => (element.disabled = busy));
  const index = itemIndex();
  $("item-position").textContent = index < 0 ? ""
    : `${count(state.page.offset + index + 1)} / ${count(state.page.matched_count)}`;
  $("item-previous").disabled = busy || index < 0 || state.page.offset + index === 0;
  $("item-next").disabled = busy || index < 0 ||
    state.page.offset + index >= state.page.matched_count - 1;
  $("previous").disabled = busy || !state.page || state.page.offset === 0;
  $("next").disabled =
    busy ||
    !state.page ||
    state.page.offset + state.page.limit >= state.page.matched_count;
  $("cancel").hidden = !state.job;
  $("cancel").disabled = state.job?.status === "cancelling";
  const sampleIndex = curveSequence().indexOf($("xic-sample").value);
  $("xic-sample").disabled = busy || analysisBusy;
  $("xic-previous").disabled = busy || analysisBusy || sampleIndex <= 0;
  $("xic-next").disabled = busy || analysisBusy || sampleIndex < 0 || sampleIndex >= curveSequence().length - 1;
  $("xic-cancel").hidden = !state.job;
  $("xic-cancel").disabled = state.job?.status === "cancelling";
  $("xic-retry").disabled = busy || analysisBusy;
  syncQueryMode();
}
let pollAbort = null;
function setCurveJob(job) {
  if (state.job?.id !== job?.id) {
    pollAbort?.abort();
    pollAbort = null;
  }
  state.job = job;
  $("job-progress").hidden = !job;
}
async function action(work, message) {
  if (state.busy) return;
  state.busy = true;
  controls();
  if (message) status(message, "working");
  try {
    return await work();
  } catch (error) {
    status(error.message, "error", "review", error.detail);
  } finally {
    state.busy = false;
    applyPendingCuration();
    controls();
    const step = Math.sign(state.pendingStep);
    state.pendingStep -= step;
    if (state.pendingOverview) {
      state.pendingOverview = false;
      state.pendingStep = 0;
      $("batch-title").click();
    } else if (step) $(step > 0 ? "item-next" : "item-previous").click();
  }
}
function stepByKey(step) {
  if (state.busy) state.pendingStep += step;
  else $(step > 0 ? "item-next" : "item-previous").click();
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
  clearReview("recorded-review");
  clearReview("xic-review");
  state.curveView = null;
  if ($("xic-dialog").open) $("xic-dialog").close();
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
const scopeLabel = (page) => [scopeName(page) || "所有紀錄",
  page.curation_causes?.find(cause => cause.key === page.curation_cause)?.label,
].filter(Boolean).join(" · ");
const scopeName = (page) => isDeltaMass(page) ? "Delta Mass 候選"
  : page.curation_preview && page.review_scope === "matrix"
  ? "整理後 feature" : reviewScopes[page.review_scope];
const reviewScopes = {matrix: "矩陣 feature", unresolved: "含跨列競用空格", archive: "未採用的 feature", curation_removed: "整理時移除", candidates: "未分組候選"};
function emptyResultGuidance() {
  const filters = state.filters, parts = [];
  if (state.page.source_kind !== "targeted_workbook") {
    parts.push(`範圍：${scopeLabel(state.page)}`);
  }
  if (filters.target_role) parts.push(`類別：${filters.target_role}`);
  if (filters.target_id) parts.push(`目標：${filters.target_id}`);
  if (filters.sample_id) {
    const sample = (state.page.all_samples || state.page.samples).find(s => s.id === filters.sample_id);
    parts.push(`樣本：${sample?.label || filters.sample_id}`);
  }
  if (filters.attention_only) parts.push("需先看");
  if (filters.nearest_mz != null) parts.push(`約略 m/z：${filters.nearest_mz}`);
  for (const [key, label] of [["mz_min", "m/z ≥"], ["mz_max", "m/z ≤"], ["rt_min", "RT ≥"], ["rt_max", "RT ≤"]]) {
    if (filters[key] != null) parts.push(`${label} ${filters[key]}${key.startsWith("rt_") ? " min" : ""}`);
  }
  return parts.join("；") || "全批結果";
}
function syncPath() {
  const page = state.page, overview = !$("targeted-overview").hidden;
  const scoped = Boolean(page?.overview) && !overview;
  const title = $("batch-title");
  if (scoped) title.removeAttribute("aria-current");
  else title.setAttribute("aria-current", "page");
  document.querySelector(".result-path-scope").hidden = !scoped;
  $("result-scope").textContent = !scoped ? ""
    : page.source_kind !== "targeted_workbook" ? scopeLabel(page)
      : state.filters.attention_only ? "需先看" : state.filters.target_id || "全部目標";
}
export function showSourceForm(open) {
  $("open-form").hidden = !open && Boolean(state.page);
  $("batch-description").setAttribute("aria-expanded", String(!$("open-form").hidden));
  if (open) $("source").focus();
}
function showTargetedOverview() {
  $("targeted-overview").hidden = false;
  $("review").hidden = true;
  syncPath();
}
function returnToOverview() {
  showTargetedOverview();
  applyPendingCuration();
  forgetPosition();
}
const POSITION_KEY = "xic-review-position";
const queryFieldValues = () =>
  [...$("query-form").elements].filter(input => input.id).map(input =>
    [input.id, input.value, input.checked]);
function rememberPosition() {
  try {
    sessionStorage.setItem(POSITION_KEY, JSON.stringify({
      result: state.page.result_id, filters: state.filters,
      offset: state.page.offset, item: state.item.id, fields: queryFieldValues(),
    }));
  } catch (_) {}
}
function forgetPosition() {
  try {
    sessionStorage.removeItem(POSITION_KEY);
  } catch (_) {}
}
export function resumePosition() {
  let saved = null;
  try {
    saved = JSON.parse(sessionStorage.getItem(POSITION_KEY));
  } catch (_) {}
  if (!saved || saved.result !== state.page?.result_id) return;
  action(async () => {
    navigation.push();
    for (const [id, value, checked] of saved.fields) {
      if (!$(id)) continue;
      $(id).value = value;
      $(id).checked = checked;
    }
    if (!(await query(saved.offset, saved.filters))) return;
    const item = state.page.items.find(listed => listed.id === saved.item);
    if (item && item.id !== state.item?.id) await selectItem(item);
  }, "正在回到上次檢閱的位置…");
}
export function showBatchOverview() {
  if ($("review").hidden || !state.page?.overview) return;
  navigation.push();
  returnToOverview();
}
navigation.register("review", {
  capture: () => ({
    page: state.page, detail: state.detail, filters: state.filters,
    fields: queryFieldValues(),
    overview: !$("targeted-overview").hidden,
    curves: $("xic-dialog").open,
    curveView: state.curveView,
    sample: $("xic-sample").value,
  }),
  restore(saved) {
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
        forgetPosition();
      } else {
        $("targeted-overview").hidden = true;
        $("review").hidden = false;
        syncPath();
        if (!state.detail) renderSelectionEmpty();
      }
    }
    if (saved.curves && sameResult(saved.page, state.page)) {
      $("xic-sample").value = saved.sample;
      if (!$("xic-dialog").open) $("xic-dialog").showModal();
      const view = saved.curveView || state.curveView;
      if (view?.id) showCurveView(view);
    } else if ($("xic-dialog").open) $("xic-dialog").close();
    applyPendingCuration();
    controls();
  },
});
async function openTargetedResults(target = "", attentionOnly = false) {
  navigation.push();
  $("query-form").reset();
  $("target-attention").checked = attentionOnly;
  if (await query(0, {target_id: target, attention_only: attentionOnly}))
    $("source-card").scrollIntoView({ block: "start" });
}
  const node = (tag, text, className = "") => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    element.className = className;
    return element;
  };
function meter(value, total, label = "") {
  const wrap = node("span", undefined, "meter");
  const bar = node("span", undefined, "meter-bar");
  const fill = node("span");
  fill.style.width = `${total ? Math.round((value / total) * 100) : 0}%`;
  bar.append(fill);
  wrap.append(bar, node("span", `${count(value)} / ${count(total)}`, "meter-text"));
  if (label) wrap.title = `${label} ${count(value)} / ${count(total)}`;
  return wrap;
}
function renderTargetedOverview(summary) {
  const host = $("targeted-overview");
  host.replaceChildren();
  if (!summary) return;
  const resultButton = (text, target = "", attentionOnly = false, className = "") => {
    const button = node("button", text, className);
    button.type = "button";
    button.dataset.idle = "";
    button.addEventListener("click", () => action(
      () => openTargetedResults(target, attentionOnly), "正在開啟樣本結果…",
    ));
    return button;
  };
  const lead = node("div", undefined, "overview-lead");
  const heading = node("div", undefined, "overview-heading");
  const conclusion = !summary.result_count ? "尚無已保存結果"
    : summary.focus_count ? `先看 ${count(summary.focus_count)} 筆結果`
      : "沒有需要先看的結果";
  const title = node("h2", conclusion);
  title.title = `需先看：各目標中占 ${Math.round(summary.minority_share * 100)}% 以下的一方；只影響閱讀順序，不改判定。`;
  heading.append(title);
  const actions = node("div", undefined, "overview-actions");
  if (summary.focus_count) actions.append(resultButton(`先看這 ${count(summary.focus_count)} 筆 →`, "", true, "primary"));
  actions.append(resultButton("查看所有樣本結果 →"));
  heading.append(actions);
  const metrics = node("div", undefined, "overview-metrics");
  const ratio = (counted, total) => `${count(counted)} / ${count(total)}`;
  for (const [value, label] of [
    [ratio(summary.analyte_counted, summary.analyte_total), "Analyte 計入"],
    [ratio(summary.istd_counted, summary.istd_total), "ISTD 計入"],
  ]) {
    if (label === "ISTD 計入" && !summary.istd_total) continue;
    const metric = node("div");
    metric.append(node("strong", value), node("span", label));
    metrics.append(metric);
  }
  lead.append(heading, metrics);
  host.append(lead);
  if (summary.count_unknown) host.append(node("p", `${count(summary.count_unknown)} 筆未記錄偵測判定，未推測為未偵測`, "overview-unknown"));
  const others = Object.entries(summary.other_samples || {});
  if (others.length) host.append(node("p", `未納入：${others.map(([group, n]) => `${group} ${count(n)}`).join("、")} 針`, "subtle"));
  const table = node("table", undefined, "overview-table overview-targets");
  const head = node("thead");
  const header = node("tr");
  for (const text of ["目標", "類型", "計入", "需先看"]) header.append(node("th", text));
  head.append(header);
  const body = node("tbody");
  const question = {
    minority_counted: "是否抓錯峰",
    minority_not_counted: "是否漏抓",
    mixed: "沒有明顯多數",
  };
  for (const target of summary.targets) {
    const row = node("tr");
    const name = node("td");
    name.append(resultButton(target.label, target.label, false, "text-button"));
    const counted = node("td");
    counted.append(meter(target.counted, target.total));
    if (target.count_unknown) counted.append(node("span", ` ${target.count_unknown} 未記錄`, "overview-unknown"));
    const focus = node("td");
    if (target.focus_samples.length) focus.append(resultButton(
      [`${target.focus_samples.length} 筆`, question[target.focus_kind]].filter(Boolean).join(" · "),
      target.label, true, "text-button focus-link"));
    row.append(name, node("td", target.role || "—"), counted, focus);
    body.append(row);
  }
  table.append(head, body);
  const scroll = node("div", undefined, "overview-table-scroll");
  scroll.append(table);
  host.append(scroll);
  const quantities = node("details", undefined, "overview-quantities");
  quantities.append(node("summary", "量值摘要（僅計入偵測）"));
  const values = node("table", undefined, "overview-table");
  const valueHeader = node("tr");
  for (const text of ["目標", "RT 範圍 (min)", "Area 中位數"]) valueHeader.append(node("th", text));
  const valueHead = node("thead");
  valueHead.append(valueHeader);
  const valueBody = node("tbody");
  for (const target of summary.targets) {
    const row = node("tr");
    row.append(node("td", target.label), node("td", target.rt_min === null ? "—" : `${fmt(target.rt_min, 4)}–${fmt(target.rt_max, 4)}`), node("td", Number.isFinite(target.median_area) ? scientific(target.median_area) : "—"));
    valueBody.append(row);
  }
  values.append(valueHead, valueBody);
  quantities.append(values);
  host.append(quantities);
}
function renderUntargetedOverview(summary, causes = []) {
  const host = $("targeted-overview");
  host.replaceChildren();
  const openScope = (label, scope, parent, className = "", cause = "") => {
    const button = node("button", label, className); button.type = "button"; button.dataset.idle = "";
    button.addEventListener("click", () => action(async () => {
      navigation.push(); $("query-form").reset();
      await query(0, cause ? {review_scope: scope, curation_cause: cause} : {review_scope: scope});
    })); parent.append(button);
  };
  const lead = node("div", undefined, "overview-lead");
  const heading = node("div", undefined, "overview-heading");
  if (state.awaitingPreview) {
    host.append(node("p", "正在計算整理預覽…", "subtle"));
    return;
  }
  const preview = state.page?.curation_preview;
  heading.append(node("h2", preview
    ? `矩陣 ${count(summary.matrix_count + summary.curation_removed_count)} 個 feature，整理後剩 ${count(summary.matrix_count)} 個`
    : `${count(summary.matrix_count)} 個 feature 進入矩陣`));
  const actions = node("div", undefined, "overview-actions");
  openScope(preview ? "瀏覽整理後 feature" : "瀏覽矩陣 feature", "matrix", actions, "primary");
  heading.append(actions);
  const metrics = node("div", undefined, "overview-metrics");
  const share = (n) => `${count(n)} / ${count(summary.matrix_count)}`;
  const complete = node("div"); complete.append(node("strong", share(summary.complete_count)), node("span", "全部樣本都有值")); metrics.append(complete);
  if (summary.unresolved_count) {
    const unresolved = node("button", undefined, "overview-metric-link"); unresolved.type = "button"; unresolved.dataset.idle = "";
    unresolved.title = "有樣本的訊號涉及別列，未單獨定量";
    unresolved.append(node("strong", share(summary.unresolved_count)), node("span", reviewScopes.unresolved));
    unresolved.addEventListener("click", () => action(async () => {
      navigation.push(); $("query-form").reset(); await query(0, {review_scope: "unresolved"});
    }));
    metrics.append(unresolved);
  }
  lead.append(heading, metrics);
  host.append(lead);
  const more = node("details", undefined, "overview-more"); more.append(node("summary", "未進入矩陣的紀錄"));
  const archived = node("div", undefined, "overview-actions");
  openScope(`${count(summary.archive_count)} 個未採用`, "archive", archived);
  openScope(`${count(summary.candidate_count)} 筆未分組候選`, "candidates", archived);
  more.append(archived);
  if (summary.curation_removed_count) {
    const removed = node("div", undefined, "overview-actions");
    removed.append(node("span", `${count(summary.curation_removed_count)} 個整理時移除：`));
    for (const cause of causes)
      openScope(`${cause.label} ${count(cause.count)}`, "curation_removed", removed, "", cause.key);
    more.append(removed);
  }
  host.append(more);
}
const keptLabel = (kept) => `屬於 m/z ${fmt(kept.mz, 3)}`;
function renderPage(page) {
  state.page = page;
  const targeted = page.source_kind === "targeted_workbook";
  const nearest = Number.isFinite(page.nearest_mz);
  if (nearest) {
    $("untargeted-search-mode").value = "nearest";
    if (Number($("nearest-mz").value) !== page.nearest_mz)
      $("nearest-mz").value = String(page.nearest_mz);
    state.filters = {nearest_mz: page.nearest_mz, review_scope: page.review_scope};
    for (const [id, key] of [["rt-min", "rt_min"], ["rt-max", "rt_max"]]) {
      $(id).value = page[key] == null ? "" : String(page[key]);
      if (page[key] != null) state.filters[key] = page[key];
    }
  }
  const deltaMass = isDeltaMass(page);
  const noun = targeted ? "目標" : deltaMass ? "候選" : "項目";
  $("targeted-overview").hidden = true;
  if (page.overview?.kind === "untargeted") renderUntargetedOverview(page.overview, page.curation_causes);
  else renderTargetedOverview(page.overview);
  $("targeted-filters").hidden = !(targeted || deltaMass);
  for (const field of $("targeted-filters").querySelectorAll("[data-targeted-only]"))
    field.hidden = !targeted;
  syncQueryMode();
  const selectedTarget = state.filters.target_id || "";
  $("target-role").value = state.filters.target_role || "";
  document.querySelector(".review-grid").classList.toggle("single-target", targeted && Boolean(selectedTarget) && page.matched_count === 1);
  $("target-id").replaceChildren(new Option("全部目標", ""), ...(page.target_names || []).map(name => new Option(name, name)));
  $("target-id").value = selectedTarget;
  $("curve-padding").hidden = targeted || deltaMass;
  const selectedSample = state.filters.sample_id || "";
  $("target-sample").replaceChildren(new Option("全部樣本", ""), ...(page.all_samples || page.samples).map(s => new Option(s.label, s.id)));
  $("target-sample").value = selectedSample;
  clearSelection();
  $("review").hidden = false;
  $("batch-title").textContent = targeted ? "Targeted 結果" : deltaMass ? "Delta Mass 候選" : "Untargeted 結果";
  const sourceParts = page.source.split(/[\\/]/);
  $("batch-description").textContent = targeted ? sourceParts.at(-1) : sourceParts.at(-2) || sourceParts.at(-1);
  document.querySelector(".result-path-name").hidden = false;
  $("batch-description").title = page.source;
  $("batch-curation").hidden = !page.curation;
  $("batch-curation").textContent = page.curation ? `依整理結果 ${page.curation.name}` : "";
  $("batch-curation").title = page.curation?.path || "";
  const download = $("result-download");
  download.hidden = !page.result_artifact;
  if (page.result_artifact) {
    download.href = page.result_artifact.url;
    download.download = page.result_artifact.name;
    download.title = page.result_artifact.name;
    download.querySelector("span").textContent = targeted ? downloadLabels.workbook
      : page.curation ? downloadLabels.curatedMatrix : downloadLabels.matrix;
  } else {
    download.removeAttribute("href");
    download.removeAttribute("download");
  }
  $("batch-count").hidden = false;
  $("batch-count").textContent = page.overview?.kind === "untargeted"
    ? `${count(page.samples.length)} 樣本 · ${count(page.overview.matrix_count + (page.curation_preview ? page.overview.curation_removed_count : 0))} 個 feature`
    : `${count(page.samples.length)} 樣本 · ${count(page.run_total)} ${noun}`;
  const filtered = page.matched_count !== page.run_total;
  const untargetedScope = page.overview?.kind === "untargeted";
  $("list-summary").replaceChildren(
    node("strong", untargetedScope ? scopeLabel(page) : noun),
    node("span", untargetedScope ? `${count(page.matched_count)} 筆`
      : filtered ? `${count(page.matched_count)} / ${count(page.run_total)}` : count(page.run_total)),
  );
  if (nearest) $("list-summary").append(node("span", `≈ m/z ${page.nearest_mz}`, "list-sort"));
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
    button.setAttribute("aria-current", "false");
    const top = document.createElement("span");
    top.className = "item-top";
    const title = document.createElement("strong");
    title.textContent = targeted ? item.title
      : `m/z ${fmt(item.precursor_mz, 4)}`;
    const rt = document.createElement("span");
    rt.className = "item-rt";
    rt.textContent = targeted ? `m/z ${fmt(item.precursor_mz, 4)}` : `RT ${fmt(item.rt_apex_min, 2)} min`;
    top.append(title, rt);
    const bottom = document.createElement("span");
    bottom.className = "item-bottom";
    if (targeted) bottom.append(node("span", `${item.review_summary.scope_sample_count} 樣本`));
    else if (deltaMass) bottom.append(node("span", item.title));
    else bottom.append(meter(item.numeric_count, page.samples.length, "有值樣本"));
    const label = targeted
      ? item.badge === "check_first" && !state.filters.attention_only ? window.XicInspector.badges.check_first : ""
      : item.unresolved_count ? `${count(item.unresolved_count)} 格跨列競用` : "";
    if (label) bottom.append(node("span", label, targeted ? "chip warn" : "chip"));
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
  $("page-label").textContent = page.matched_count
    ? `${count(Math.floor(page.offset / page.limit) + 1)} / ${count(Math.max(1, Math.ceil(page.matched_count / page.limit)))} 頁`
    : "0 筆";
  status("");
}
async function selectItem(item) {
  const revision = navigation.revision;
  setCurveJob(null);
  const detail = await api("/api/detail", { page_id: state.page.page_id, item_id: item.id });
  if (revision === navigation.revision) {
    restoreDetail(detail);
    if (state.page.source_kind !== "targeted_workbook" && state.samples.size)
      await startCurves();
  }
}
function needsRaw() {
  const saved = new Set(state.detail?.item.saved_curve_sample_ids || []);
  return [...state.samples].some(id => !saved.has(id));
}
function rawSourceSet() {
  return Boolean($("raw-dir").value.trim() && $("dll-dir").value.trim());
}
function restoreDetail(detail) {
  clearReview("inline-curve-review");
  clearReview("xic-review");
  state.curveView = null;
  state.detail = detail;
  const item = detail.item;
  if (isDeltaMass(state.page)) $("curve-settings").open = false;
  state.pendingCurves = null;
  state.curveCache.clear();
  $("selection").hidden = false;
  $("selection-empty").hidden = true;
  $("job-progress").hidden = true;
  const targeted = state.page.source_kind === "targeted_workbook";
  (targeted ? $("recorded-review") : $("inline-curves")).after($("curve-settings"));
  $("item-kind").textContent = targeted ? "" : item.title;
  const kept = state.page.items.find((listed) => listed.id === item.id)?.curation_kept;
  $("item-kept").hidden = !kept;
  $("item-kept").textContent = kept ? `${keptLabel(kept)} →` : "";
  $("item-kept").dataset.featureId = kept?.id || "";
  $("item-title").hidden = isDeltaMass(state.page);
  $("item-title").textContent = targeted
    ? `${item.title} · m/z ${fmt(item.precursor_mz, 4)}`
    : `m/z ${fmt(item.precursor_mz, 4)} · RT ${fmt(item.rt_apex_min, 2)} min`;
  document
    .querySelectorAll(".item")
    .forEach((button) =>
      button.setAttribute(
        "aria-current",
        String(button.dataset.itemId === item.id),
      ),
    );
  const available = new Set(detail.item.curve_sample_ids);
  state.samples = targeted ? new Set(
    [...state.samples].filter((id) => available.has(id)),
  ) : new Set(detail.item.saved_curve_sample_ids || []);
  state.viewSamples = new Set();
  $("inline-curve-status").textContent = "";
  if (targeted && !state.samples.size)
    state.samples = new Set(
      state.page.samples
        .filter((sample) => available.has(sample.id))
        .slice(0, 2)
        .map((sample) => sample.id),
    );
  $("xic-sample").replaceChildren(...detail.item.curve_sample_ids.map(id => new Option(
    state.page.samples.find(sample => sample.id === id)?.label || id, id,
  )));
  showRecorded();
  status("");
  rememberPosition();
}
function showRecorded() {
  const targeted = state.page.source_kind === "targeted_workbook";
  $("inline-curves").hidden = targeted;
  if (targeted) mountReview("recorded-review", state.detail.view_id, "result");
  else if (!state.samples.size) mountReview("inline-curve-review", state.detail.view_id, "curves");
}
async function showCurveView(view) {
  state.curveView = view;
  const targeted = state.page.source_kind === "targeted_workbook";
  const loadedLabel = () => $("xic-sample").selectedOptions[0]?.textContent;
  if (targeted && !$("xic-dialog").open) {
    curveStatus("診斷曲線已載入。");
    return;
  }
  curveStatus("正在顯示所選樣本的診斷曲線…", "working");
  if (targeted) {
    $("xic-review").hidden = true;
    $("xic-loading").hidden = false;
    $("xic-retry").hidden = true;
  }
  const mounted = await mountReview(targeted ? "xic-review" : "inline-curve-review", view.id, "curves", view.samples);
  if (!mounted || state.curveView !== view) return;
  if (!targeted) {
    state.viewSamples = new Set(view.samples);
    const unusable = (view.unusable || []).length;
    curveStatus(unusable ? `${count(unusable)} 個樣本在本次擷取範圍沒有可用訊號` : "");
    return;
  }
  curveStatus(`${loadedLabel()} 的診斷曲線已載入`);
  $("xic-review").hidden = false;
  $("xic-loading").hidden = true;
  $("xic-retry").hidden = true;
}
function curveMessage(message, retry = false, kind = retry ? "error" : "working", detail = "") {
  curveStatus(message, kind, detail);
  if (kind !== "working" && state.detail && state.page.source_kind !== "targeted_workbook" &&
      !reviewSlots.has("inline-curve-review"))
    mountReview("inline-curve-review", state.detail.view_id, "curves");
  state.curveView = null;
  $("xic-loading").hidden = false;
  $("xic-review").hidden = true;
  $("xic-retry").hidden = !retry;
  $("xic-retry").textContent = "重試";
  delete $("xic-retry").dataset.field;
}
function selectCurveSample(id) {
  state.samples = new Set([id]);
  return startCurves();
}
async function openBatch(reviewPaths) {
  const page = await loadBatch(reviewPaths);
  document.dispatchEvent(new CustomEvent("xic:result-opened", {detail: page}));
}
async function loadBatch(reviewPaths) {
  setCurveJob(null);
  const paths = reviewPaths ? {raw_dir: reviewPaths.raw_dir} : state.page
    ? {previous_result_id: state.page.result_id, raw_dir: $("raw-dir").value} : {};
  const page = await api("/api/open", {source: $("source").value, ...paths});
  forgetPosition();
  $("raw-dir").value = page.raw_dir;
  if (reviewPaths?.dll_dir) $("dll-dir").value = reviewPaths.dll_dir;
  $("query-form").reset();
  state.filters = {};
  state.samples = new Set();
  state.awaitingPreview = page.overview?.kind === "untargeted" && page.curatable &&
    !page.curation && !page.curation_preview;
  renderPage(page);
  showSourceForm(false);
  if (page.overview) showTargetedOverview();
  else if (page.items.length) await selectItem(page.items[0]);
  return page;
}
function queryFields() {
  const nearest = nearestSearchMode();
  const filters = state.page?.source_kind === "targeted_workbook"
    ? { target_role: $("target-role").value, target_id: $("target-id").value.trim(), sample_id: $("target-sample").value, attention_only: $("target-attention").checked }
    : { review_scope: state.page.review_scope,
      ...(isDeltaMass(state.page) ? {sample_id: $("target-sample").value} : {}),
      ...(state.filters.curation_cause ? { curation_cause: state.filters.curation_cause } : {}) };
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
  const revision = navigation.revision;
  if (!$("selection-empty").hidden)
    selectionEmpty("正在查詢結果…", "");
  let page;
  try {
    page = await requestQuery({ ...filters, offset, limit: 25 });
  } catch (error) {
    if (revision !== navigation.revision) return false;
    if (!$("selection-empty").hidden)
      selectionEmpty("查詢未完成", `${error.message}。這不代表零筆結果。`);
    throw error;
  }
  if (revision !== navigation.revision) return false;
  state.filters = filters;
  renderPage(page);
  if (page.items.length)
    await selectItem(page.items[select === "last" ? page.items.length - 1 : 0]);
  return revision === navigation.revision;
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
function askForSource(field, message) {
  state.pendingCurves = state.detail;
  $("curve-settings").open = true;
  $("curve-source-status").textContent = message;
  if ($("xic-dialog").open) {
    state.curveOpener = $(field);
    closeCurves();
    return;
  }
  revealField($(field));
}
function revealField(input) {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    input.scrollIntoView({ block: "center" });
    input.focus({ preventScroll: true });
  }));
}
async function startCurves() {
  const targeted = state.page.source_kind === "targeted_workbook";
  if ((targeted || needsRaw()) && !rawSourceSet()) {
    const rawMissing = !$("raw-dir").value.trim();
    askForSource(rawMissing ? "raw-dir" : "dll-dir",
      `看 XIC 需要${rawMissing ? " RAW 資料夾" : " RawFileReader DLL 資料夾"}。`);
    return;
  }
  state.pendingCurves = null;
  $("curve-source-status").textContent = "";
  $("xic-title").textContent = targeted ? state.item.title : `XIC · m/z ${fmt(state.item.precursor_mz, 4)}`;
  $("xic-navigation").hidden = !targeted;
  if (targeted) {
    $("xic-sample").value = [...state.samples][0];
    const ids = curveSequence(), index = ids.indexOf($("xic-sample").value);
    $("xic-position").textContent = index < 0 ? "" : `${index + 1} / ${ids.length}`;
    const note = state.curveNotes?.[$("xic-sample").value];
    $("xic-note").textContent = note || "";
    $("xic-note").hidden = !$("xic-note").textContent;
  }
  if (targeted && !$("xic-dialog").open) {
    navigation.push();
    $("xic-dialog").showModal();
  }
  const request = {
    view_id: state.detail.view_id,
    sample_ids: [...state.samples],
    padding_min: Number($("padding").value),
    ...(rawSourceSet() ? {raw_dir: $("raw-dir").value, dll_dir: $("dll-dir").value} : {}),
  };
  const key = JSON.stringify(request);
  const previousJob = state.job;
  setCurveJob(null);
  if (state.curveCache.has(key)) {
    if (previousJob) void cancelCurveJob(previousJob.id);
    showCurveView({...state.curveCache.get(key)});
    return;
  }
  curveMessage(targeted || needsRaw() ? "正在讀取所選樣本的 RAW…"
    : "正在顯示保存的曲線…");
  clearReview("xic-review");
  const view = state.curveView = {id: null, key, samples: request.sample_ids};
  const detail = state.detail;
  try {
    const job = await api("/api/curves", request);
    if (state.detail !== detail || state.curveView !== view) return;
    if (job.status === "running") {
      setCurveJob(job);
      $("job-progress").hidden = false;
      updateProgress(job);
      controls();
      setTimeout(() => pollJob(job.id, view), 100);
    } else finishCurves(job, view);
  } catch (error) {
    if (state.curveView === view) curveMessage(error.message, true);
  }
}
function finishCurves(job, view) {
  if (state.curveView !== view) return;
  if (job.status === "succeeded") {
    view.id = job.view_id;
    view.unusable = job.unusable_samples || [];
    if (view.key) state.curveCache.set(view.key, {...view});
    if (state.curveCache.size > 8) state.curveCache.delete(state.curveCache.keys().next().value);
    showCurveView(view);
  } else if (job.fix === "raw_dir" && !$("xic-dialog").open) {
    curveMessage(job.message, false, "error", job.detail);
    askForSource("raw-dir", job.message);
  } else if (job.fix === "raw_dir") {
    curveMessage(job.message, true, "error", job.detail);
    $("xic-retry").textContent = "改 RAW 資料夾";
    $("xic-retry").dataset.field = "raw-dir";
  } else {
    curveMessage(job.message, true, job.status === "failed" ? "error" : "", job.detail);
  }
}
function updateProgress(job) {
  const progress = $("progress");
  if (job.total) {
    progress.max = job.total;
    progress.value = job.completed;
  } else progress.removeAttribute("value");
  $("job-message").textContent =
    `${job.phase}${job.total ? ` · ${job.completed}/${job.total}` : ""}`;
  curveStatus(job.message, job.status === "failed" ? "error" : "working");
}
async function pollJob(jobId, view) {
  if (state.job?.id !== jobId) return;
  try {
    pollAbort = new AbortController();
    const job = await api(`/api/jobs/${jobId}`, undefined, pollAbort.signal);
    if (state.job?.id !== jobId) return;
    setCurveJob(job);
    updateProgress(job);
    if (["running", "cancelling"].includes(job.status)) {
      controls();
      setTimeout(() => pollJob(jobId, view), 150);
      return;
    }
    $("job-progress").hidden = true;
    setCurveJob(null);
    finishCurves(job, view);
    controls();
  } catch (error) {
    if (state.job?.id !== jobId) return;
    curveStatus(`無法讀取工作進度：${error.message}。正在重新連線…`, "error");
    setTimeout(() => pollJob(jobId, view), 2000);
  }
}

function curveSequence() {
  return state.curveSequence?.length ? state.curveSequence : state.item?.curve_sample_ids || [];
}
function requestCurves({item_id, sample_id, opener, sample_ids, notes}) {
  if (item_id !== state.item?.id) return;
  if (state.page.source_kind !== "targeted_workbook") {
    action(() => {
      const loading = state.curveView && !state.curveView.id;
      const shown = state.viewSamples.size ? state.viewSamples
        : state.item.saved_curve_sample_ids || [];
      state.samples = new Set([
        ...(loading ? state.samples : shown),
        ...sample_ids.filter(id => state.item.curve_sample_ids.includes(id)),
      ]);
      return startCurves();
    });
    return;
  }
  if (!state.item.curve_sample_ids.includes(sample_id)) return;
  state.curveSequence = (sample_ids || []).filter(id => state.item.curve_sample_ids.includes(id));
  state.curveNotes = notes || {};
  state.curveOpener = opener;
  action(() => selectCurveSample(sample_id));
}
const closeCurves = () => navigation.back(() => $("xic-dialog").close());
$("xic-close").addEventListener("click", closeCurves);
$("xic-dialog").addEventListener("cancel", (event) => {
  event.preventDefault();
  closeCurves();
});
$("xic-dialog").addEventListener("close", () => {
  if ($("xic-dialog").open) return;
  if (!reviewSlots.get("xic-review")?.handle) {
    clearReview("xic-review");
    if (state.page?.source_kind === "targeted_workbook" && state.curveView?.id)
      showCurveView(state.curveView);
  }
  if (state.curveOpener?.matches("input")) revealField(state.curveOpener);
  else if (state.curveOpener?.isConnected) state.curveOpener.focus({preventScroll: true});
});
$("xic-sample").addEventListener("change", () => action(() => selectCurveSample($("xic-sample").value)));
for (const [id, step] of [["xic-previous", -1], ["xic-next", 1]]) {
  $(id).addEventListener("click", () => {
    const ids = curveSequence(), index = ids.indexOf($("xic-sample").value);
    if (ids[index + step]) action(() => selectCurveSample(ids[index + step]));
  });
}
$("xic-retry").addEventListener("click", () => {
  const field = $("xic-retry").dataset.field;
  if (field) askForSource(field, $("xic-status").textContent);
  else action(startCurves);
});
$("item-kept").addEventListener("click", () => action(async () => {
  navigation.push();
  $("query-form").reset();
  await query(0, {review_scope: "matrix", group_ids: [$("item-kept").dataset.featureId]});
}));
$("result-download").addEventListener("click", downloadResult);
$("open-form").addEventListener("submit", (event) => {
  event.preventDefault();
  action(openBatch, "正在讀取批次結果…");
});
$("untargeted-search-mode").addEventListener("change", syncQueryMode);
$("nearest-mz").addEventListener("input", validateNearestMz);
$("query-form").addEventListener("submit", (event) => {
  event.preventDefault();
  action(() => query(0, queryFields()), "正在搜尋全批結果…");
});
$("target-role").addEventListener("change", () => {
  $("target-id").value = "";
  action(() => query(0, queryFields()), "正在更新類別結果…");
});
for (const id of ["target-id", "target-sample", "target-attention"]) {
  $(id).addEventListener("change", () =>
    action(() => query(0, queryFields()), "正在更新結果…"),
  );
}
$("batch-title").addEventListener("click", () => {
  if (!state.page?.overview || !$("targeted-overview").hidden) return;
  if (state.busy) {
    state.pendingOverview = true;
    return;
  }
  navigation.back(
    returnToOverview,
    saved => saved.review?.overview &&
      saved.review.page?.source === state.page?.source,
  );
});
$("batch-description").addEventListener("click", () =>
  showSourceForm($("open-form").hidden));
$("reset-query").addEventListener("click", () =>
  action(async () => {
    $("query-form").reset();
    await query(0, {});
  }, "正在讀取全批結果…"),
);
$("previous").addEventListener("click", () =>
  action(() => query(Math.max(0, state.page.offset - 25)), "正在載入上一頁…"),
);
$("next").addEventListener("click", () =>
  action(() => query(state.page.offset + 25), "正在載入下一頁…"),
);
$("item-previous").addEventListener("click", () =>
  action(() => stepItem(-1), "正在開啟上一筆…"));
$("item-next").addEventListener("click", () =>
  action(() => stepItem(1), "正在開啟下一筆…"));
$("padding").addEventListener("change", () => {
  if (state.page?.source_kind !== "targeted_workbook" && !isDeltaMass(state.page) && state.item && needsRaw())
    action(startCurves);
});
for (const id of ["raw-dir", "dll-dir"])
  $(id).addEventListener("change", () => {
    if (state.pendingCurves && state.pendingCurves === state.detail && rawSourceSet())
      action(startCurves);
  });
async function cancelCurveJob(jobId) {
  if (!jobId) return;
  try {
    const job = await api(`/api/jobs/${jobId}/cancel`, {});
    if (state.job?.id !== jobId) return;
    setCurveJob(job);
    updateProgress(job);
    controls();
  } catch (error) {
    if (state.job?.id !== jobId) return;
    status(error.message, "error");
  }
}
const cancelCurves = () => cancelCurveJob(state.job?.id);
$("cancel").addEventListener("click", cancelCurves);
$("xic-cancel").addEventListener("click", cancelCurves);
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
  action(() => {
    $("source").value = source;
    return openBatch(reviewPaths);
  }, "正在讀取分析結果…");
}
export function curationPreviewSettled(sourceDir) {
  const source = folderKey(sourceDir);
  if (!source || folderKey(resultFolder(state.page)) !== source) return;
  const previous = state.previewChange;
  if (previous?.source === source && previous.kind === "drop") return;
  const hadPreview = state.page.curation_preview ||
    (previous?.source === source && previous.kind === "follow");
  if (!hadPreview && !state.awaitingPreview) return;
  state.previewChange = {source, kind: hadPreview ? "drop" : "unavailable", pending: true};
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
    if (review.page.overview) showTargetedOverview();
    else if (review.detail) restoreDetail(review.detail);
    if (review.job) {
      setCurveJob(review.job);
      state.curveView = {id: null};
      $("job-progress").hidden = false;
      pollJob(review.job.id, state.curveView);
    }
  } else if ($("source").value) await openBatch({raw_dir: defaults.review_raw_dir});
  else status("");
  return { page: state.page, opened: !review.page && !!defaults.source };
}, "正在連接本機工作區…");
