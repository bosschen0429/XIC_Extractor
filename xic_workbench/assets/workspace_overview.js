import { $, count, node } from "./workspace_ui.js";

const question = {
  minority_counted: "是否抓錯峰",
  minority_not_counted: "是否漏抓",
};

const outcomeText = { counted: "已計入", missed: "未計入", unknown: "未記錄" };

function sampleBlocks(samples, others) {
  const blocks = new Map();
  samples.forEach((sample, index) => {
    const included = !(sample.id in others), name = (included ? sample.group : others[sample.id]) || "Other";
    const key = `${included}:${name}`;
    if (!blocks.has(key)) blocks.set(key, { name, included, color: sample.group_color, members: [] });
    blocks.get(key).members.push({ ...sample, index });
  });
  return [...blocks.values()].sort((a, b) => b.included - a.included);
}

export function renderTargetedOverview(page, openTarget) {
  const host = $("targeted-overview"), summary = page.overview;
  host.replaceChildren();
  if (!summary) return;
  const title = node("h2", !summary.result_count ? "尚無已保存結果"
    : summary.focus_count ? `先看 ${count(summary.focus_count)} 筆結果`
      : "沒有需要先看的結果");
  title.title = `需先看：各目標中占 ${Math.round(summary.minority_share * 100)}% 以下的一方；只影響閱讀順序，不改判定。`;
  const legend = node("p", undefined, "matrix-legend");
  const key = (mark, text) => {
    const item = node("span");
    item.append(node("i", undefined, `matrix-mark ${mark}`), document.createTextNode(text));
    legend.append(item);
  };
  key("counted", `分析物計入 ${count(summary.analyte_counted)} / ${count(summary.analyte_total)}`);
  if (summary.istd_total) key("counted istd", `ISTD 計入 ${count(summary.istd_counted)} / ${count(summary.istd_total)}`);
  key("missed", "未計入");
  if (summary.count_unknown) key("unknown", `未記錄 ${count(summary.count_unknown)}`);
  const readout = node("span", "", "matrix-readout");
  readout.hidden = true;

  const blocks = sampleBlocks(page.all_samples, summary.other_samples);
  const table = node("table", undefined, "target-matrix");
  table.style.setProperty("--samples", page.all_samples.length);
  const groups = node("tr");
  groups.append(node("td"));
  const included = blocks.filter((block) => block.included).length;
  blocks.forEach((block, order) => {
    if (order === included) groups.append(node("td"));
    const cell = node("th", block.name, "matrix-group");
    cell.colSpan = block.members.length;
    cell.scope = "colgroup";
    cell.style.setProperty("--group", block.color);
    groups.append(cell);
  });
  if (included === blocks.length) groups.append(node("td"));
  groups.append(node("td"));
  const head = node("thead"), body = node("tbody");
  head.append(groups);
  for (const target of summary.targets) {
    const row = node("tr"), name = node("th"), istd = target.role === "ISTD";
    name.scope = "row";
    const open = node("button", target.label, `text-button${istd ? " istd" : ""}`);
    open.type = "button";
    open.dataset.idle = "";
    name.append(open);
    row.append(name);
    const focus = new Set(target.focus_samples);
    const counted = node("td", `${count(target.counted)} / ${count(target.total)}`, "matrix-count");
    blocks.forEach((block, order) => {
      if (order === included) row.append(counted);
      block.members.forEach((sample, position) => {
        const outcome = summary.outcomes[target.label][sample.index];
        const state = outcome === true ? "counted" : outcome === false ? "missed" : "unknown";
        const cell = node("td", undefined, position ? "" : "block-start");
        cell.dataset.sample = sample.label;
        const mark = node("i", undefined,
          `matrix-mark ${state}${istd ? " istd" : ""}${focus.has(sample.id) ? " focus" : ""}`);
        mark.role = "img";
        mark.ariaLabel = `${sample.label} · ${outcomeText[state]}`;
        cell.append(mark);
        row.append(cell);
      });
    });
    if (included === blocks.length) row.append(counted);
    const check = node("td", undefined, "matrix-check");
    if (focus.size) {
      const button = node("button", question[target.focus_kind] || `${count(focus.size)} 筆有疑點`, "text-button focus-link");
      button.type = "button";
      button.dataset.idle = "";
      check.append(button);
    }
    row.append(check);
    row.addEventListener("click", (event) => openTarget(target.label,
      Boolean(event.target.closest("td")?.querySelector(".focus, .focus-link"))));
    body.append(row);
  }
  table.addEventListener("pointerover", (event) => {
    const cell = event.target.closest("td[data-sample]");
    readout.hidden = !cell;
    if (!cell) return;
    readout.textContent = cell.dataset.sample;
    const at = cell.firstChild.getBoundingClientRect(), frame = host.getBoundingClientRect();
    readout.style.left = `${at.left + at.width / 2 - frame.left}px`;
    readout.style.top = `${at.top - frame.top}px`;
  });
  table.addEventListener("pointerleave", () => { readout.hidden = true; });
  if (blocks.length > 1) table.append(head);
  table.append(body);
  const scroll = node("div", undefined, "overview-table-scroll");
  scroll.append(table);
  host.append(title, legend, scroll, readout);
}
export function renderUntargetedOverview(awaitingPreview) {
  $("targeted-overview").replaceChildren(
    ...(awaitingPreview ? [node("p", "正在計算整理預覽…", "subtle")] : []),
  );
}
