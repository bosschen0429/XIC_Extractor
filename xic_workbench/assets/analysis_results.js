import {
  openCuration,
  showCurationResult,
} from "./analysis_curation.js";
import { analysis } from "./analysis_state.js";
import { renderInstrumentCheck } from "./instrument_check.js";
import { $, api, button, el, iconButton, pathTail, ui } from "./analysis_ui.js";
import { openReview } from "./workspace.js";

export const resultIds = {
  targeted: "target-result",
  untargeted: "untargeted-result",
  curation: "curation-result",
  exclusion: "exclusion-result",
  instrument: "instrument-result",
};

export function artifactLink(artifact, label = artifact.name) {
  const link = el("a");
  link.append(ui.icon("file"), label);
  link.href = artifact.url;
  link.download = artifact.name;
  link.dataset.hint = `下載 ${artifact.name}`;
  return link;
}
function metric(container, value, label) {
  const cell = el("div");
  cell.append(el("strong", value ?? "—"), el("span", label));
  container.append(cell);
}
export function artifactDetails(artifacts, folder = "", { includeFolder = true, label: heading = "其他檔案", excel = false } = {}) {
  const details = el("details", undefined, "artifact-details setup-tools");
  details.append(
    el("summary", heading),
  );
  if (folder) {
    details.append(el("p", folder, "subtle mono"));
    if (includeFolder) {
      details.append(
        iconButton("開啟結果資料夾", "folder", () => api("/api/open-local", { path: folder })),
      );
    }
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
    groups.get(label).append(excel && artifact.name.endsWith(".tsv")
      ? ui.excelLink(artifact) : artifactLink(artifact));
  }
  return details;
}
const resultNames = {
  targeted: "Targeted 分析結果",
  untargeted: "Untargeted 分析結果",
  curation: "已存到",
};
export function renderResultTitles() {
  const job = analysis.snapshot.job;
  for (const kind of ["targeted", "untargeted"]) {
    const title = $(resultIds[kind]).querySelector(".result-title");
    if (!title) continue;
    const earlier = job?.kind === kind && job.status !== "succeeded";
    title.textContent = (earlier ? "上次的 " : "") + resultNames[kind];
  }
}
function resultBase(kind, result) {
  const container = $(resultIds[kind]);
  container.hidden = false;
  const head = el("div", undefined, "result-head");
  const title = el("h2");
  title.append(
    ui.icon("check-circle"),
    el("span", resultNames[kind], "result-title"),
  );
  const titleBlock = el("div");
  titleBlock.append(title);
  const folder =
    result.output_dir || result.excel_path?.replace(/[\\/][^\\/]+$/, "");
  if (folder) {
    const location = el("small", pathTail(folder, 1), "subtle mono");
    location.dataset.hint = folder;
    titleBlock.append(location);
  }
  head.append(titleBlock);
  container.replaceChildren(head);
  const primaryPath =
    result.excel_path || result.matrix_tsv || result.ion_group?.candidates_csv;
  const others = (result.artifacts || []).filter((artifact) => artifact.path !== primaryPath);
  const details = others.length || kind === "curation"
    ? artifactDetails(others, folder, { includeFolder: false, excel: kind === "curation" })
    : null;
  return { container, details, folder };
}
export function reviewAction(kind) {
  const result = analysis.snapshot.results[kind];
  if (!result) return null;
  const action = (label, source) => ({
    label,
    open: () => openReview(source, result.review_paths),
  });
  if (kind === "targeted")
    return result.excel_path ? action("檢閱結果", result.excel_path) : null;
  if (kind !== "untargeted") return null;
  if (result.ion_group && !result.matrix_tsv) return action("檢閱候選", result.output_dir);
  const evidence = result.evidence?.path || result.evidence?.report_path;
  return evidence
    ? action(result.overview_warning ? "重試檢閱" : "檢閱結果", evidence)
    : null;
}
export function renderResults(completedKind) {
  if (!completedKind || completedKind === "instrument") {
    const checked = analysis.snapshot.results.instrument;
    renderInstrumentCheck(checked, checked && artifactLink(checked.artifacts[0], "下載表格"));
  }
  const exclusion = analysis.snapshot.results.exclusion;
  if (exclusion) {
    const container = $(resultIds.exclusion);
    const head = el("div", undefined, "result-head");
    const title = el("h2");
    title.append(ui.icon("check-circle"), "上次產生的排除清單");
    head.append(title);
    const location = el("p", exclusion.output_dir, "subtle mono");
    const actions = el("div", undefined, "artifact-list");
    actions.append(
      iconButton("開啟結果資料夾", "folder", () => api("/api/open-local", { path: exclusion.output_dir })),
    );
    for (const artifact of exclusion.artifacts)
      actions.append(
        artifactLink(
          artifact,
          artifact.path === exclusion.report_path ? "排除報告" : artifact.name,
        ),
      );
    const summaries = exclusion.lists.map(item => {
      const line = el("p");
      const count = item.named + item.background;
      const span = item.rt ? "依 RT" : "全程";
      line.append(el("strong", item.name + " · " + count + " 列"),
        "　指定 " + item.named + "，背景 " + item.background + "　m/z " + item.range.join("–") + " · " + span);
      if (item.conflicts) line.append(el("br"), "為保護目標，已移除或縮短 " + item.conflicts + " 項排除條件。");
      if (item.outside) line.append(el("br"), item.outside + " 項指定排除超出掃描範圍，未列入。");
      return line;
    });
    title.append(" · " + exclusion.blank);
    container.replaceChildren(head, ...summaries, location, actions);
    container.hidden = false;
  }
  const targeted = analysis.snapshot.results.targeted;
  if (targeted) {
    const { container, details, folder } = resultBase("targeted", targeted);
    const actions = el("div", undefined, "button-row");
    const review = reviewAction("targeted");
    if (review)
      actions.append(button(review.label, review.open, "primary", "review"));
    const book = targeted.artifacts?.find((item) => item.path === targeted.excel_path);
    if (book) actions.append(ui.excelLink(book, "下載 Excel 結果簿"));
    if (folder)
      actions.append(
        iconButton("開啟結果資料夾", "folder", () => api("/api/open-local", { path: folder })),
      );
    if (actions.childElementCount) container.append(actions);
    if (targeted.istd_warnings?.length) {
      const warning = el("div", undefined, "result-warning");
      const text = el("div");
      const counts = el("ul");
      for (const { label, detected, total } of targeted.istd_warnings)
        counts.append(el("li", `${label}：${detected} / ${total} 個樣本通過`));
      text.append(
        el("p", "下列 ISTD 在部分樣本中未通過確認。這不代表沒有訊號，請按「檢閱結果」查看峰圖。"),
        counts,
      );
      warning.append(ui.icon("alert"), text);
      container.append(warning);
    }
    if (details) container.append(details);
  }
  const result = analysis.snapshot.results.untargeted;
  if (result) {
    const { container, details, folder } = resultBase("untargeted", result);
    const metrics = el("div", undefined, "result-metrics");
    if (result.ion_group) {
      metric(metrics, result.ion_group.candidate_count, result.ion_group.kind + " 候選");
    }
    if (result.overview) {
      metric(metrics, result.overview.matrix_count, "矩陣裡的訊號（feature）");
      metric(metrics, result.overview.complete_count, "其中每個樣本都有值");
    }
    if (metrics.childElementCount) container.append(metrics);
    for (const missing of result.missing_sources || []) {
      const scans =
        { any: "MS2", "CID+HCD": "CID 或 HCD" }[missing.source] || missing.source;
      const warning = el("p", undefined, "result-warning");
      warning.append(
        ui.icon("alert"),
        `${missing.samples} / ${missing.total} 個樣本沒有 ${scans} 掃描，這些樣本不會有 ${missing.condition} 結果。`,
      );
      if (missing.source !== "any")
        warning.append(`可改選 ${missing.condition} 來源後重跑。`);
      container.append(warning);
    }
    if (result.overview_warning) {
      const warning = el("p", undefined, "result-warning");
      warning.append(ui.icon("alert"), result.overview_warning);
      container.append(warning);
    }
    const actions = el("div", undefined, "button-row");
    const evidence = result.evidence?.path || result.evidence?.report_path;
    const review = reviewAction("untargeted");
    if (review)
      actions.append(button(review.label, review.open, "primary", "review"));
    if (result.matrix_tsv && result.ion_group && result.discovery)
      actions.append(button("檢閱候選", () => openReview(result.discovery, result.review_paths), "", "review"));
    if (result.matrix_tsv && evidence && !result.ion_group)
      actions.append(
        button(
          "整理矩陣",
          () => openCuration(evidence, result.review_paths),
          "",
          "sliders",
        ),
      );
    const matrix = result.artifacts?.find((item) => item.path === result.matrix_tsv);
    if (matrix) actions.append(ui.excelLink(matrix, "匯出原始矩陣 Excel"));
    if (folder)
      actions.append(
        iconButton("開啟結果資料夾", "folder", () => api("/api/open-local", { path: folder })),
      );
    container.append(actions);
    if (details) container.append(details);
  }
  const curated = analysis.snapshot.results.curation;
  if (curated) {
    const { container, details, folder } = resultBase("curation", curated);
    const actions = el("div", undefined, "button-row");
    if (folder)
      actions.append(
        iconButton("開啟結果資料夾", "folder", () => api("/api/open-local", { path: folder })),
      );
    container.append(actions, details);
    details.append(el("p", `來源：${curated.source_dir}`, "subtle mono"));
    showCurationResult();
  }
}
