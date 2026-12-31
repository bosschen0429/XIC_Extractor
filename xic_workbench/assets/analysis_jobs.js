import { reloadCuration } from "./analysis_curation.js";
import {
  artifactDetails,
  renderResults,
  renderResultTitles,
  resultIds,
  reviewAction,
} from "./analysis_results.js";
import {
  sampleMetadata,
  renderConflicts,
  resumeSampleListing,
} from "./analysis_samples.js";
import { renderStatisticsResult } from "./analysis_statistics.js";
import { openTools, toolJobs, toolShown } from "./analysis_tools.js";
import { createAnalysisSession } from "./analysis_session.js";
import {
  dirty,
  selectView,
  showingResult,
} from "./analysis_setup.js";
import {
  adoptAnalysis,
  analysis,
  state,
} from "./analysis_state.js";
import { dirtyTargeted } from "./analysis_targeted.js";
import {
  $,
  act,
  api,
  done,
  el,
  isBusy,
  lock,
  status,
  ui,
} from "./analysis_ui.js";
import {
  analysisBusyChanged,
  analysisStarted,
  curationPublished,
} from "./workspace.js";

const jobLabels = {
  running: "執行中",
  cancelling: "正在停止",
  succeeded: "已完成",
  failed: "執行失敗",
  cancelled: "已停止",
};
const jobNames = {
  targeted: "Targeted 分析",
  untargeted: "Untargeted 分析",
  samples: "讀取樣本資訊",
  curation: "整理矩陣",
  exclusion: "DDA 排除清單",
  instrument: "儀器檢查",
  statistics: "統計",
};
const jobPage = { targeted: "targeted", curation: "untargeted", statistics: "untargeted" };
const resultPageJobs = new Set(["curation", "statistics"]);
export const pageOf = (job) => job?.page || jobPage[job?.kind] || "untargeted";
function prepareStart(kind, values) {
  if (isBusy()) throw new Error("請等待目前工作完成或先停止。");
  return kind === "samples" ? sampleMetadata.prepareJob(values) : null;
}

async function acceptedStart(kind, job, acceptSampleRead) {
  analysisStarted();
  if (acceptSampleRead) acceptSampleRead(job);
  if (["targeted", "untargeted"].includes(kind)) window.scrollTo(0, 0);
  if (kind === "untargeted") dirty("untargeted", false);
  if (kind === "targeted") dirtyTargeted(false);
}
const publishing = (snapshot, job) =>
  snapshot.running && job.total > 0 && job.completed >= job.total;

function renderActivity() {
  const snapshot = analysis.snapshot;
  const job = snapshot.job;
  const pill = $("activity");
  const page = pageOf(job);
  const tool = toolJobs.has(job?.kind);
  const recentlyFinished =
    snapshot.lastCompletionAt && Date.now() - snapshot.lastCompletionAt < 20000;
  const visible =
    job &&
    (snapshot.running || ((tool || state.view !== page) && recentlyFinished));
  pill.hidden = !visible;
  if (!visible) return;
  const percent =
    job.total > 0 && !publishing(snapshot, job)
      ? ` ${Math.round((job.completed / job.total) * 100)}%`
      : "";
  pill.className = `activity-pill${job.status === "succeeded" ? " done" : job.status === "failed" ? " failed" : ""}`;
  const label = `${jobNames[job.kind]}${jobLabels[job.status]}${snapshot.running ? percent : ""}`;
  pill.dataset.hint = `${label}；前往目前工作`;
  pill.setAttribute("aria-label", label);
  pill.replaceChildren(
    snapshot.running
      ? el("span", undefined, "spinner")
      : ui.icon(job.status === "succeeded" ? "check-circle" : "alert"),
    el("span", label, "activity-label"),
  );
  pill.onclick = () => {
    if (tool) openTools(job.kind);
    else selectView(page);
    const card = $("analysis-job");
    const destination = card.hidden ? $(resultIds[job.kind]) : card;
    destination?.scrollIntoView({ block: "nearest" });
  };
}
const curationResultShown = () =>
  showingResult() && $("curation-result").checkVisibility();
export function renderJob() {
  const snapshot = analysis.snapshot;
  const job = snapshot.job;
  renderConflicts("targeted");
  const card = $("analysis-job");
  const onResult = showingResult();
  const tool = toolJobs.has(job?.kind);
  const slotName = tool
    ? job.kind
    : onResult
      ? "curation"
      : state.view;
  const slot =
    job?.kind === "samples"
      ? $(`${state.view === "targeted" ? "t" : "u"}-samples-job`)
      : document.querySelector(`[data-job-slot="${slotName}"]`);
  if (slot && card.parentElement !== slot) slot.append(card);
  const summarizedByResult =
    job?.status === "succeeded" &&
    (job.kind === "samples" ||
      job.kind === "statistics" ||
      (job.kind in resultIds &&
        (!onResult || job.kind !== "curation" || curationResultShown())));
  card.hidden =
    !job ||
    summarizedByResult ||
    (!tool &&
      (onResult ? !resultPageJobs.has(job.kind) : pageOf(job) !== state.view));
  lock();
  renderActivity();
  renderResultTitles();
  if (!job) return;
  card.className = `card job-card ${snapshot.running ? "running" : job.status}`;
  $("analysis-job-icon").replaceChildren(
    snapshot.running
      ? el("span", undefined, "spinner")
      : ui.icon(
          job.status === "succeeded"
            ? "check-circle"
            : job.status === "failed"
              ? "alert"
              : "stop",
        ),
  );
  $("analysis-job-title").textContent =
    `${jobNames[job.kind]}${jobLabels[job.status]}`;
  const activity = publishing(snapshot, job) ? "正在寫出結果…" : job.message;
  $("analysis-job-message").textContent = job.status === "cancelling"
    ? "做完目前這一步就會停下。"
    : snapshot.running
    ? [job.stage, activity].filter(Boolean).join("：")
    : job.error ||
      {
        succeeded: "工作已完成。",
        cancelled: "這次沒有跑完；先前的結果不受影響。",
        failed: "工作未完成。",
      }[job.status];
  const progressText = job.total ? `${job.completed} / ${job.total} 個樣本，` : "";
  $("analysis-job-time").textContent =
    `${progressText}${snapshot.running ? "已經過" : "耗時"} ${ui.formatDuration(job.elapsed_seconds)}`;
  $("analysis-job-output").hidden = !job.output_dir || job.status !== "running";
  $("analysis-job-output").textContent = `結果會存到 ${job.output_dir}`;
  if (job.total > 0 && !publishing(snapshot, job)) {
    $("analysis-progress").max = job.total;
    $("analysis-progress").value = job.completed;
  } else $("analysis-progress").removeAttribute("value");
  $("analysis-stop").hidden = !snapshot.running || (toolJobs.has(job.kind) && !job.cancellable);
  $("analysis-stop").disabled = !snapshot.canCancel;
  const filesOpen = $("analysis-job-outputs").querySelector("details")?.open;
  $("analysis-job-outputs").replaceChildren();
  const artifacts = (job.available_outputs || []).flatMap((item) =>
    item.artifact ? [item.artifact] : [],
  );
  if (artifacts.length && !snapshot.running) {
    const files = artifactDetails(artifacts, job.output_dir, { label: "已存下的檔案" });
    files.open = Boolean(filesOpen);
    $("analysis-job-outputs").append(files);
  }
}

const completionNotices = new Map();
document.addEventListener("xic:result-opened", () => {
  for (const notice of completionNotices.values()) notice.remove();
  completionNotices.clear();
});
async function completeJob(snapshot, job, resumed) {
  const card = $("analysis-job");
  const showingTool = toolJobs.has(job.kind) && toolShown(job.kind);
  if (job.kind === "samples") {
    const applied = sampleMetadata.completeJob(job, resumed);
    resumeSampleListing(job.status === "cancelled");
    if ((await applied) && pageOf(job) === "untargeted") dirty("untargeted");
  }
  if (job.status === "succeeded") {
    if (["targeted", "untargeted"].includes(job.kind)) sampleMetadata.acceptFolder();
    if (job.kind === "statistics") {
      renderStatisticsResult();
    } else if (job.kind === "curation") {
      renderResults(job.kind);
      reloadCuration();
      curationPublished(snapshot.results.curation);
      if (!curationResultShown())
        done(`整理矩陣完成：${snapshot.results.curation.output_dir}`);
    } else if (job.kind !== "samples" && !showingTool) {
      completionNotices.get(job.kind)?.remove();
      completionNotices.set(
        job.kind,
        done(`${jobNames[job.kind]}完成。`, reviewAction(job.kind)),
      );
    }
  } else if (
    card.hidden ||
    (toolJobs.has(job.kind) && !showingTool) ||
    (job.kind === "curation" && !curationResultShown())
  )
    status(
      `${jobNames[job.kind]}${jobLabels[job.status]}：${job.error || "先前結果仍可檢閱。"}`,
      job.status === "failed",
    );
  renderResults(job.kind);
  renderJob();
}
function confirmCancel(job) {
  return ui.confirm({
    title: `要停止「${jobNames[job.kind]}」嗎？`,
    message:
      "做完目前這一步才會停下，之後要從頭重跑。先前的結果不受影響。",
    accept: "停止工作",
    danger: true,
  });
}

export function bindJobs(initial) {
  const openingJobId = initial.job?.job_id;
  adoptAnalysis(createAnalysisSession(initial, {
    request: api,
    prepareStart,
    acceptedStart,
    confirmCancel,
  }));
  $("analysis-stop").onclick = () => act(() => analysis.cancel());
  document.addEventListener("xic:page-layout", renderJob);
  let wasBusy = false;
  return () =>
    analysis.subscribe((snapshot, completed) => {
      if (wasBusy !== snapshot.busy) {
        wasBusy = snapshot.busy;
        analysisBusyChanged();
      }
      const offline = snapshot.connection === "offline";
      document.body.classList.toggle("offline", offline);
      $("offline-banner").hidden = !offline;
      renderJob();
      if (completed)
        act(() => completeJob(snapshot, completed, completed.job_id === openingJobId));
    });
}
