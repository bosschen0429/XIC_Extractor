import { $, api, count, fmt, navigation } from "./workspace_ui.js";

export function createCurveReview(state, {action, controls, status, curveStatus, onFocusChange}) {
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
        attentionOnly: Boolean(state.filters.attention_only),
        onFocusChange,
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

  function showRecorded() {
    const targeted = state.page.source_kind === "targeted_workbook";
    $("inline-curves").hidden = $("curve-activity").hidden = targeted;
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
      $("xic-note").textContent = $("xic-note").title = state.curveNotes?.[$("xic-sample").value] || "";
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

  const curveSequence = () => [...$("xic-sample").options].map((option) => option.value);
  function listCurveSamples(ids) {
    $("xic-sample").replaceChildren(...ids.map((id) => new Option(
      state.page.samples.find((sample) => sample.id === id)?.label || id, id,
    )));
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
    listCurveSamples(sample_ids.filter(id => state.item.curve_sample_ids.includes(id)));
    state.curveNotes = notes || {};
    state.curveOpener = opener;
    action(() => selectCurveSample(sample_id));
  }
  const closeCurves = () => navigation.back(() => $("xic-dialog").close());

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

  function bindDialog() {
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
  }

  function bindSources(isDeltaMass) {
    $("padding").addEventListener("change", () => {
      if (state.page?.source_kind !== "targeted_workbook" && !isDeltaMass(state.page) && state.item && needsRaw())
        action(startCurves);
    });
    for (const id of ["raw-dir", "dll-dir"])
      $(id).addEventListener("change", () => {
        if (state.pendingCurves && state.pendingCurves === state.detail && rawSourceSet())
          action(startCurves);
      });
    $("cancel").addEventListener("click", cancelCurves);
    $("xic-cancel").addEventListener("click", cancelCurves);
  }

  return {
    bindDialog, bindSources, clearReview, curveMessage, curveSequence, holdHeight, listCurveSamples,
    pollJob, setCurveJob, showCurveView, showRecorded, startCurves,
  };
}
