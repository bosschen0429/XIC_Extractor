import { reloadCuration } from "./analysis_curation.js";
import {
  artifactDetails,
  renderResults,
  renderResultTitles,
  resultIds,
  reviewAction,
} from "./analysis_results.js";
import {
  sampleId,
  sampleMetadata,
  renderConflicts,
  resumeSampleListing,
} from "./analysis_samples.js";
import { renderStatisticsResult } from "./analysis_statistics.js";
import { openTools, toolJobs } from "./analysis_tools.js";
import { createAnalysisSession } from "./analysis_session.js";
import {
  dirty,
  selectView,
  showResult,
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
  ui,
} from "./analysis_ui.js";
import {
  analysisBusyChanged,
  analysisStarted,
  curationPublished,
  showCuration,
  showSourceForm,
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
const publishing = (job) =>
  job.status === "running" && job.total > 0 && job.completed >= job.total;

function progressLabel(job) {
  if (job.status !== "running" || !job.total || job.completed >= job.total) return "";
  return `${Math.floor(100 * job.completed / job.total)}%`;
}
function visitJob(job) {
  if (toolJobs.has(job.kind)) openTools(job.kind);
  else if (resultPageJobs.has(job.kind) && !$("result-curation").hidden) {
    showSourceForm(false);
    if (!showingResult()) showResult();
    if (!$("result-curation").checkVisibility()) showCuration();
  } else selectView(pageOf(job));
  const card = $("analysis-job");
  const result = job.kind === "statistics" ? "statistics-result" : resultIds[job.kind];
  const destination = job.status === "succeeded" ? $(result) : card;
  destination?.scrollIntoView({ block: "nearest" });
}

let cardInView = false;
function renderActivity() {
  const snapshot = analysis.snapshot;
  const job = snapshot.job;
  const pill = $("activity");
  pill.hidden = !snapshot.running || cardInView;
  if (pill.hidden) return;
  const percent = snapshot.connection === "offline" ? "" : progressLabel(job);
  const phase = snapshot.connection === "offline" ? "等待連線"
    : publishing(job) ? "正在寫出結果" : jobLabels[job.status];
  const label = `${jobNames[job.kind]}${phase}${percent ? " " + percent : ""}`;
  pill.dataset.hint = [label, $("analysis-job-message").textContent, "點選查看工作"].filter(Boolean).join("\n");
  pill.setAttribute("aria-label", label);
  pill.replaceChildren(
    el("span", undefined, "spinner"),
    el("span", label, "activity-label"),
    el("span", percent || phase, "activity-brief"),
  );
  pill.onclick = () => visitJob(job);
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
      ? $(sampleId(pageOf(job), "samples-job"))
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
  renderResultTitles();
  if (!job) return renderActivity();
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
  const kept = job.kind === "instrument" && job.status === "failed" && !$("instrument-result").hidden;
  const title = kept ? "重新檢查失敗" : `${jobNames[job.kind]}${jobLabels[job.status]}`;
  if ($("analysis-job-title").textContent !== title) $("analysis-job-title").textContent = title;
  const activity = publishing(job) ? "正在寫出結果…" : job.message;
  $("analysis-job-message").textContent = job.status === "cancelling"
    ? "目前步驟完成後就會停止。"
    : snapshot.running
    ? [job.stage, activity].filter(Boolean).join("：")
    : kept ? `${job.error.replace(/。$/, "")}。以下是上次的結果。` : job.error || "";
  const count = job.total ? `${job.completed} / ${job.total}${job.kind === "instrument" ? "" : " 個樣本"}` : "";
  $("analysis-job-time").textContent =
    [count, `${snapshot.running ? "已經過" : "耗時"} ${ui.formatDuration(job.elapsed_seconds)}`].filter(Boolean).join(" · ");
  $("analysis-job-time").dataset.hint = job.output_dir || "";
  renderActivity();
  if (job.total > 0 && !publishing(job)) {
    $("analysis-progress").max = job.total;
    $("analysis-progress").value = job.completed;
  } else $("analysis-progress").removeAttribute("value");
  $("analysis-stop").hidden = !snapshot.running || !job.cancellable;
  $("analysis-stop").disabled = !snapshot.canCancel;
  const filesOpen = $("analysis-job-outputs").querySelector("details")?.open;
  $("analysis-job-outputs").replaceChildren();
  const artifacts = (job.available_outputs || []).flatMap((item) =>
    item.artifact ? [item.artifact] : [],
  );
  if (artifacts.length && !snapshot.running) {
    const files = artifactDetails(artifacts, job.output_dir, { label: "已儲存的檔案" });
    files.open = Boolean(filesOpen);
    $("analysis-job-outputs").append(files);
  }
}

const completionNotices = new Map();
function clearNotice(target) {
  completionNotices.get(target)?.remove();
  completionNotices.delete(target);
}
document.addEventListener("xic:result-opened", () => {
  for (const target of completionNotices.keys()) clearNotice(target);
});
async function completeJob(snapshot, job, resumed) {
  const card = $("analysis-job");
  if (job.kind === "samples") {
    const applied = sampleMetadata.completeJob(job, resumed);
    resumeSampleListing(job.status === "cancelled");
    if ((await applied) && pageOf(job) === "untargeted") dirty("untargeted");
  }
  renderResults(job.kind);
  if (job.status === "succeeded") {
    if (["targeted", "untargeted"].includes(job.kind)) sampleMetadata.acceptFolder();
    if (job.kind === "statistics") {
      renderStatisticsResult();
    } else if (job.kind === "curation") {
      reloadCuration();
      curationPublished(snapshot.results.curation);
      if (!curationResultShown())
        done(`整理矩陣完成：${snapshot.results.curation.output_dir}`);
    }
    if (job.kind !== "samples" && job.kind !== "curation") {
      const stats = job.kind === "statistics";
      const target = $(stats ? "statistics-result" : resultIds[job.kind]);
      clearNotice(target);
      const { top, bottom } = target.getBoundingClientRect();
      if (top >= innerHeight || bottom <= document.querySelector(".topbar").offsetHeight) {
        const action = reviewAction(job.kind) || {
          label: stats ? "查看統計" : "查看結果",
          open: () => visitJob(job),
        };
        completionNotices.set(target, done(`${jobNames[job.kind]}已完成。`, action));
      }
    }
  } else if (!cardInView) {
    clearNotice(card);
    const message = `${jobNames[job.kind]}${jobLabels[job.status]}`;
    completionNotices.set(card, ui.toast(message, job.status === "failed" ? "error" : "info", {
      action: { label: "查看工作", open: () => visitJob(job) },
    }));
  }
  renderJob();
}
function confirmCancel(job) {
  return ui.confirm({
    title: `要停止「${jobNames[job.kind]}」嗎？`,
    message: "目前步驟完成後就會停止。先前的結果會保留，下次需從頭執行。",
    cancel: "繼續執行",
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
  const visibility = new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (isIntersecting) clearNotice(target);
      if (target === $("analysis-job")) {
        cardInView = isIntersecting;
        renderActivity();
      }
    }
  }, { rootMargin: `-${document.querySelector(".topbar").offsetHeight}px 0px 0px` });
  for (const id of ["analysis-job", "statistics-result", ...Object.values(resultIds)])
    visibility.observe($(id));
  document.addEventListener("xic:page-layout", renderJob);
  $("tool-instrument").addEventListener("input", renderJob);
  let wasBusy = false;
  return () =>
    analysis.subscribe((snapshot, completed) => {
      if (wasBusy !== snapshot.busy) {
        wasBusy = snapshot.busy;
        if (snapshot.busy) clearNotice($("analysis-job"));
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
