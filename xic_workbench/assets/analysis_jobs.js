import {
  artifactDetails,
  renderResults,
  resultIds,
} from "./analysis_results.js";
import {
  sampleMetadata,
  renderSampleSummary,
  resumeSampleListing,
} from "./analysis_samples.js";
import { renderStatisticsResult } from "./analysis_statistics.js";
import { openTools, toolJobs, toolShown } from "./analysis_tools.js";
import { responseWarnings } from "./response_monitor.js";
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
  timeline: "LC 狀態",
  replay: "單針 MS1 偏移",
  response: "QC 訊號穩定性",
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
  if (kind === "untargeted") dirty("untargeted", false);
  if (kind === "targeted") dirtyTargeted(false);
  if (!toolJobs.has(kind) && kind !== "samples" && kind !== "statistics")
    status("分析已開始；關閉分頁不會中斷。");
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
  const label = `${jobNames[job.kind]} · ${jobLabels[job.status]}${snapshot.running ? percent : ""}`;
  pill.title = `${label}；前往目前工作`;
  pill.setAttribute("aria-label", label);
  pill.replaceChildren(
    snapshot.running
      ? el("span", undefined, "spinner")
      : ui.icon(job.status === "succeeded" ? "check-circle" : "alert"),
    el("span", label, "activity-label"),
  );
  pill.onclick = tool ? () => openTools(job.kind) : () => selectView(page);
}
const curationResultShown = () =>
  showingResult() && $("curation-result").checkVisibility();
export function renderJob() {
  const snapshot = analysis.snapshot;
  const job = snapshot.job;
  const sampleSummary =
    job?.kind === "targeted"
      ? job.sample_summary
      : snapshot.results.targeted?.sample_summary;
  $("target-samples-review").hidden = !sampleSummary;
  if (sampleSummary) renderSampleSummary(sampleSummary, "target-samples");
  const card = $("analysis-job");
  const onResult = showingResult();
  const tool = toolJobs.has(job?.kind);
  const slotName = tool
    ? job.kind
    : onResult
      ? job?.kind === "statistics" ? "statistics" : "curation"
      : state.view;
  const slot = document.querySelector(`[data-job-slot="${slotName}"]`);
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
    `${jobNames[job.kind]} · ${jobLabels[job.status]}`;
  $("analysis-job-message").textContent = publishing(snapshot, job)
    ? "正在寫出結果…"
    : snapshot.running
    ? [job.stage, job.message].filter(Boolean).join(" · ")
    : job.error ||
      {
        succeeded: "工作已完成。",
        cancelled: "工作已停止；先前結果保留。",
        failed: "工作未完成。",
      }[job.status];
  const progressText = job.total ? `${job.completed} / ${job.total} · ` : "";
  $("analysis-job-time").textContent =
    `${progressText}${snapshot.running ? "已經過" : "耗時"} ${ui.formatDuration(job.elapsed_seconds)}`;
  $("analysis-job-output").hidden = !job.output_dir;
  $("analysis-job-output").textContent = job.output_dir || "";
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
  if (artifacts.length) {
    const files = artifactDetails(artifacts, job.output_dir);
    files.open = Boolean(filesOpen);
    $("analysis-job-outputs").append(files);
  }
}

async function completeJob(snapshot, job, resumed) {
  const card = $("analysis-job");
  const showingTool = toolJobs.has(job.kind) && toolShown(job.kind);
  if (job.kind === "samples") {
    const applied = sampleMetadata.completeJob(job, resumed);
    resumeSampleListing(job.status === "cancelled");
    if ((await applied) && pageOf(job) === "untargeted") dirty("untargeted");
  }
  if (job.status === "succeeded") {
    if (job.kind === "statistics") {
      renderStatisticsResult();
    } else if (job.kind === "curation") {
      renderResults(job.kind);
      curationPublished(snapshot.results.curation);
      if (!curationResultShown())
        done(`整理矩陣完成：${snapshot.results.curation.output_dir}`);
    } else if (job.kind === "response" && !showingTool) {
      const result = snapshot.results.response;
      const latest = result.rows.at(-1);
      const warnings = latest && responseWarnings(latest);
      if (warnings && !result.waiting.length)
        status(`${latest.name} · ${warnings}，請查看「QC 訊號穩定性」。`);
    } else if (job.kind !== "samples" && !showingTool) {
      done(`${jobNames[job.kind]}完成。`);
    }
  } else if (card.hidden || (toolJobs.has(job.kind) && !showingTool))
    status(
      `${jobNames[job.kind]}${jobLabels[job.status]}：${job.error || "先前結果仍可檢閱。"}`,
      job.status === "failed",
    );
  renderResults(job.kind);
  renderJob();
}
function confirmCancel(job) {
  return ui.confirm({
    title: `停止${jobNames[job.kind]}？`,
    message:
      "已發布的結果保留；目前步驟清理完才停止。",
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
