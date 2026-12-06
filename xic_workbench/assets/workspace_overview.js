import { $, count, fmt, meter, node } from "./workspace_ui.js";

const scientific = (value) => {
  const [mantissa, exponent] = value.toExponential(2).split("e");
  const power = Number(exponent);
  return `${mantissa}E${power < 0 ? "-" : "+"}${String(Math.abs(power)).padStart(2, "0")}`;
};

export function renderTargetedOverview(summary, openResults) {
  const host = $("targeted-overview");
  host.replaceChildren();
  if (!summary) return;
  const resultButton = (text, target = "", attentionOnly = false, className = "") => {
    const button = node("button", text, className);
    button.type = "button";
    button.dataset.idle = "";
    button.addEventListener("click", () => openResults(target, attentionOnly));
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
export function renderUntargetedOverview(summary, causes = [], {awaitingPreview, preview, browseScope, unresolvedLabel}) {
  const host = $("targeted-overview");
  host.replaceChildren();
  const openScope = (label, scope, parent, className = "", cause = "") => {
    const button = node("button", label, className); button.type = "button"; button.dataset.idle = "";
    button.addEventListener("click", () => browseScope(scope, cause));
    parent.append(button);
  };
  const lead = node("div", undefined, "overview-lead");
  const heading = node("div", undefined, "overview-heading");
  if (awaitingPreview) {
    host.append(node("p", "正在計算整理預覽…", "subtle"));
    return;
  }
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
    unresolved.append(node("strong", share(summary.unresolved_count)), node("span", unresolvedLabel));
    unresolved.addEventListener("click", () => browseScope("unresolved"));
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
