import {
  deliverCuratedMatrix,
  openCuration,
  showCurationResult,
} from "./analysis_curation.js";
import { analysis } from "./analysis_state.js";
import { renderTimeline } from "./analysis_tools.js";
import { renderReplay } from "./mass_replay.js";
import { renderResponse } from "./response_monitor.js";
import { $, api, button, el, pathTail, ui } from "./analysis_ui.js";
import { openReview } from "./workspace.js";

export const resultIds = {
  targeted: "target-result",
  untargeted: "untargeted-result",
  curation: "curation-result",
  exclusion: "exclusion-result",
  timeline: "timeline-result",
  replay: "replay-result",
  response: "response-result",
};

export function artifactLink(artifact, label = artifact.name) {
  const link = el("a");
  link.append(ui.icon("file"), label);
  link.href = artifact.url;
  link.download = artifact.name;
  link.title = `下載 ${artifact.name}`;
  return link;
}
function metric(container, value, label) {
  const cell = el("div");
  cell.append(el("strong", value ?? "—"), el("span", label));
  container.append(cell);
}
export function artifactDetails(artifacts, folder = "") {
  const details = el("details", undefined, "artifact-details setup-tools");
  details.append(
    el("summary", "其他檔案"),
  );
  if (folder) {
    details.append(el("p", folder, "subtle mono"));
    details.append(
      button(
        "開啟結果資料夾",
        () => api("/api/open-local", { path: folder }),
        "",
        "folder",
      ),
    );
  }
  const root = folder.split(/[\\/]/).at(-1);
  const groups = new Map();
  for (const artifact of artifacts) {
    const parent = artifact.path.split(/[\\/]/).at(-2);
    const label = parent && parent !== root ? parent : "整批分析紀錄";
    if (!groups.has(label)) {
      const list = el("div", undefined, "artifact-list");
      details.append(el("h3", label), list);
      groups.set(label, list);
    }
    groups.get(label).append(artifactLink(artifact));
  }
  return details;
}
function resultBase(kind, result) {
  const container = $(resultIds[kind]);
  container.hidden = false;
  const head = el("div", undefined, "result-head");
  const title = el("h2");
  title.append(
    ui.icon("check-circle"),
    {
      targeted: "Targeted 分析結果",
      untargeted: "Untargeted 分析結果",
      curation: "已存檔",
    }[kind],
  );
  const titleBlock = el("div");
  titleBlock.append(title);
  const folder =
    result.output_dir || result.excel_path?.replace(/[\\/][^\\/]+$/, "");
  if (folder && kind !== "curation") {
    const location = el("small", pathTail(folder, 1), "subtle mono");
    location.title = folder;
    titleBlock.append(location);
  }
  head.append(titleBlock);
  container.replaceChildren(head);
  const primaryPath =
    result.excel_path || result.matrix_tsv || result.delta_mass?.candidates_csv;
  const artifacts = result.artifacts || [];
  const downloads = el("div", undefined, "artifact-list");
  const primary =
    kind === "curation"
      ? undefined
      : artifacts.find((artifact) => artifact.path === primaryPath);
  if (primary) {
    const link = artifactLink(primary, {
      targeted: ui.downloadLabels.workbook,
      untargeted: result.delta_mass
        ? ui.downloadLabels.candidates
        : ui.downloadLabels.matrix,
    }[kind]);
    link.addEventListener("click", ui.downloadResult);
    downloads.append(link);
  }
  const details = artifactDetails(
    artifacts.filter((artifact) => artifact !== primary),
    folder,
  );
  return { container, downloads, details };
}
export function renderResults(completedKind) {
  if (!completedKind || completedKind === "response")
    renderResponse(analysis.snapshot.results.response);
  const replay = analysis.snapshot.results.replay;
  if (replay && (!completedKind || completedKind === "replay")) {
    const file = $("replay-file");
    if (!file.value) file.value = replay.raw_file;
    if (file.value.trim() === replay.raw_file) renderReplay($("replay-result"), replay);
  }
  const timeline = analysis.snapshot.results.timeline;
  if (timeline) {
    const downloads = el("div", undefined, "artifact-list");
    for (const artifact of timeline.artifacts || [])
      downloads.append(artifactLink(artifact, "下載 TSV"));
    renderTimeline(timeline, downloads);
  }
  const exclusion = analysis.snapshot.results.exclusion;
  if (exclusion) {
    const container = $(resultIds.exclusion);
    const head = el("div", undefined, "result-head");
    const title = el("h2");
    title.append(ui.icon("check-circle"), "排除清單結果");
    head.append(title);
    const location = el("p", exclusion.output_dir, "subtle mono");
    const actions = el("div", undefined, "artifact-list");
    actions.append(
      button(
        "開啟結果資料夾",
        () => api("/api/open-local", { path: exclusion.output_dir }),
        "",
        "folder",
      ),
    );
    for (const artifact of exclusion.artifacts)
      actions.append(
        artifactLink(
          artifact,
          artifact.path === exclusion.report_path ? "排除報告" : artifact.name,
        ),
      );
    container.replaceChildren(head, location, actions);
    container.hidden = false;
  }
  const targeted = analysis.snapshot.results.targeted;
  if (targeted) {
    const { container, downloads, details } = resultBase("targeted", targeted);
    const metrics = el("div", undefined, "result-metrics");
    metric(metrics, targeted.total_files, "RAW 檔案");
    metric(metrics, targeted.target_count, "目標");
    container.append(metrics);
    if (targeted.excel_path)
      container.append(
        button(
          "檢閱結果",
          () => openReview(targeted.excel_path, targeted.review_paths),
          "primary",
          "review",
        ),
      );
    container.append(downloads);
    const warnings = el("div");
    for (const warning of targeted.istd_warnings || []) {
      const line = el("p", undefined, "result-warning");
      line.append(
        ui.icon("alert"),
        `ISTD ${warning.label}：${warning.detected} / ${warning.total} 個樣本通過確認；未通過不代表沒有訊號。`,
      );
      warnings.append(line);
    }
    if (warnings.childElementCount) container.append(warnings);
    container.append(details);
  }
  const result = analysis.snapshot.results.untargeted;
  if (result) {
    const { container, downloads, details } = resultBase("untargeted", result);
    const metrics = el("div", undefined, "result-metrics");
    if (result.delta_mass) {
      metric(metrics, result.delta_mass.candidate_count, "Delta Mass 候選");
      metric(metrics, result.sample_count, "RAW 檔案");
    } else if (result.overview) {
      metric(metrics, result.overview.matrix_count, "矩陣 feature");
      metric(metrics, result.overview.complete_count, "全部樣本都有值");
    }
    if (metrics.childElementCount) container.append(metrics);
    if (result.overview_warning) {
      const warning = el("p", undefined, "result-warning");
      warning.append(ui.icon("alert"), result.overview_warning);
      container.append(warning);
    }
    if (result.delta_mass)
      container.append(
        el(
          "p",
          "Delta Mass 只做 Discovery，沒有跨樣本對齊與矩陣。",
          "subtle",
        ),
      );
    const actions = el("div", undefined, "button-row");
    const evidence = result.evidence?.path || result.evidence?.report_path;
    if (result.delta_mass) {
      actions.append(button("檢閱候選",
        () => openReview(result.output_dir, result.review_paths), "primary", "review"));
    } else if (evidence) {
      actions.append(
        button(
          result.overview_warning ? "重試檢閱" : "檢閱結果",
          () => openReview(evidence, result.review_paths),
          "primary",
          "review",
        ),
      );
    }
    if (result.matrix_tsv && evidence)
      actions.append(
        button(
          "整理矩陣",
          () => openCuration(evidence, result.review_paths),
          "",
          "sliders",
        ),
      );
    container.append(actions, details);
    actions.append(...downloads.childNodes);
  }
  const curated = analysis.snapshot.results.curation;
  if (curated) {
    const { container, downloads, details } = resultBase("curation", curated);
    container.append(
      el("p", `已存到 ${pathTail(curated.output_dir, 1)}`, "subtle mono"),
      details,
    );
    details.append(el("p", `來源：${curated.source_dir}`, "subtle mono"));
    showCurationResult();
    deliverCuratedMatrix(curated);
  }
}
