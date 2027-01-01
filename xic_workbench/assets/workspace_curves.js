import { $, api, count } from "./workspace_ui.js";

export function createCurveReview(state, {action, controls, status, curveStatus}) {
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
  function holdHeight(id) {
    const host = $(id);
    host.style.minHeight = host.offsetHeight ? `${host.offsetHeight}px` : "";
  }
  async function mountReview(id, view, mode, read = null) {
    const previous = reviewSlots.get(id);
    if (previous?.view === view && previous.handle) return true;
    holdHeight(id);
    try {
      return await replaceReview(id, view, mode, read);
    } finally {
      $(id).style.minHeight = "";
    }
  }
  async function replaceReview(id, view, mode, read) {
    clearReview(id);
    const slot = {view, detail: state.detail, handle: null};
    reviewSlots.set(id, slot);
    try {
      const payload = await api(`/api/views/${view}`);
      if (reviewSlots.get(id) !== slot || state.detail !== slot.detail) return;
      const readable = state.item.curve_sample_ids;
      const shown = read || state.item.saved_curve_sample_ids || [];
      slot.handle = window.XicInspector.mount($(id), payload, {
        mode,
        samples: state.page.all_samples,
        sampleIds: state.page.samples.map(sample => sample.id),
        sampleDetails: mode === "curves",
        requestableSampleIds: readable.filter(id => !shown.includes(id)),
        missingCurveLabels: Object.fromEntries(state.page.samples.map(({id}) =>
          [id, !readable.includes(id) ? "沒有峰位置" : read?.includes(id) ? "無可用訊號" : ""])),
        onRequestCurves: request => {
          if (reviewSlots.get(id) === slot && state.detail === slot.detail)
            requestCurves(request);
        },
      });
      $(id).dataset.viewId = view;
      if (mode === "curves" && inspectCompetition) {
        inspectCompetition = false;
        $(id).querySelector('[data-status="unresolved"]')?.scrollIntoView({block: "nearest"});
      }
      return true;
    } catch (error) {
      if (reviewSlots.get(id) !== slot || state.detail !== slot.detail) return;
      clearReview(id);
      if (mode !== "curves") status(error.message, "error");
      else if (view === state.detail?.view_id) curveStatus(error.message, "error");
      else curveMessage(error.message, true);
    }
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

  function needsRaw() {
    const saved = new Set(state.detail?.item.saved_curve_sample_ids || []);
    return [...state.samples].some(id => !saved.has(id));
  }
  function rawSourceSet() {
    return Boolean($("raw-dir").value.trim() && $("dll-dir").value.trim());
  }

  let inspectCompetition = false;
  function showRecorded(inspect) {
    inspectCompetition = inspect;
    $("inline-curves").hidden = $("curve-activity").hidden = false;
    if (!state.samples.size) mountReview("inline-curve-review", state.detail.view_id, "curves");
  }
  async function showCurveView(view) {
    state.curveView = view;
    curveStatus("正在顯示所選樣本的診斷曲線…", "working");
    const mounted = await mountReview("inline-curve-review", view.id, "curves", view.samples);
    if (!mounted || state.curveView !== view) return;
    state.viewSamples = new Set(view.samples);
    const unusable = (view.unusable || []).length;
    curveStatus(unusable ? `${count(unusable)} 個樣本在本次擷取範圍沒有可用訊號` : "");
  }
  function curveMessage(message, retry = false, kind = retry ? "error" : "working", detail = "") {
    curveStatus(message, kind, detail);
    if (kind !== "working" && state.detail && !reviewSlots.has("inline-curve-review"))
      mountReview("inline-curve-review", state.detail.view_id, "curves");
    state.curveView = null;
  }

  function askForSource(field, message) {
    state.pendingCurves = state.detail;
    $("curve-settings").open = true;
    $("curve-source-status").textContent = message;
    revealField($(field));
  }
  function revealField(input) {
    requestAnimationFrame(() => requestAnimationFrame(() => {
      input.scrollIntoView({ block: "center" });
      input.focus({ preventScroll: true });
    }));
  }
  async function startCurves() {
    if (needsRaw() && !rawSourceSet()) {
      const rawMissing = !$("raw-dir").value.trim();
      askForSource(rawMissing ? "raw-dir" : "dll-dir",
        `看 XIC 需要${rawMissing ? " RAW 資料夾" : " RawFileReader DLL 資料夾"}。`);
      return;
    }
    state.pendingCurves = null;
    $("curve-source-status").textContent = "";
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
    curveMessage(needsRaw() ? "正在讀取所選樣本的 RAW…" : "正在顯示已儲存的曲線…");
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
    } else if (job.fix === "raw_dir") {
      curveMessage(job.message, false, "error", job.detail);
      askForSource("raw-dir", job.message);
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
    $("job-message").textContent = job.total ? `${job.completed}/${job.total}` : "";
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

  function requestCurves({item_id, sample_ids}) {
    if (item_id !== state.item?.id) return;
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
  }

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

  function bindSources(isIonGroup) {
    $("padding").addEventListener("change", () => {
      if (!isIonGroup(state.page) && state.item && needsRaw())
        action(startCurves);
    });
    for (const id of ["raw-dir", "dll-dir"])
      $(id).addEventListener("change", () => {
        if (state.pendingCurves && state.pendingCurves === state.detail && rawSourceSet())
          action(startCurves);
      });
    $("cancel").addEventListener("click", cancelCurves);
  }

  return {
    bindSources, clearReview, curveMessage, holdHeight,
    pollJob, setCurveJob, showCurveView, showRecorded, startCurves,
  };
}
