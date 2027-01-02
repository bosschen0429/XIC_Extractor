import { formatScanRange } from "./exclusion_method.js";
import { $, api, button, el, iconButton, latestOnly, scrollTable } from "./analysis_ui.js";

const count = value => value.toLocaleString("en-US");
const nextReview = latestOnly();

export function renderExclusion(result, open, artifactLink) {
  const root = $("exclusion-result");
  const last = $("dda-last");
  last.hidden = false;
  last.onclick = show;
  if (open && result.blank_version && $("exclusion-start").dataset.version === result.blank_version) {
    delete $("exclusion-start").dataset.version;
    const csv = result.artifacts.find(file => file.name === result.lists[0].name);
    if (csv) artifactLink(csv).click();
    else show();
  } else if (open) show();

  function switchView(reviewing) {
    root.hidden = !reviewing;
    $("exclusion-form").hidden = reviewing;
    $("dda-footer").toggleAttribute("data-reviewing", reviewing);
    if ($("tool-exclusion").checkVisibility()) window.scrollTo(0, 0);
  }

  function show() {
    switchView(true);
    const back = button("← 返回設定", () => {
      nextReview();
      switchView(false);
      root.replaceChildren();
      $("dda-actions").focus({ preventScroll: true });
    }, "text-button");
    const bar = el("div", undefined, "dda-review-bar");
    const source = el("span");
    bar.append(back, source);
    if (result.lists.length > 1) {
      const select = el("select");
      select.setAttribute("aria-label", "結果檔案");
      result.lists.forEach((item, i) => select.add(new Option(item.name, i)));
      select.onchange = () => load(result.lists[select.selectedIndex]);
      bar.append(select);
    }
    const files = el("div", undefined, "dda-files");
    files.append(iconButton("開啟結果資料夾", "folder", () => api("/api/open-local", { path: result.output_dir })));
    const report = result.artifacts.find(file => file.path === result.report_path);
    if (report) files.append(artifactLink(report, "排除報告"));
    const download = el("span");
    files.append(download);
    bar.append(files);
    const heading = el("div", undefined, "dda-heading");
    const total = el("h2");
    heading.append(total, el("span", `輸入　保護 ${count(result.targets)} 項　·　指定排除 ${count(result.named)} 項`));
    const main = el("div", undefined, "dda-review-body");
    root.replaceChildren(bar, heading, main, el("small", result.output_dir, "subtle"));
    load(result.lists[0]);
    if (root.checkVisibility()) back.focus({ preventScroll: true });

    async function load(item) {
      const signal = nextReview();
      const csv = result.artifacts.find(file => file.name === item.name);
      download.replaceChildren(csv ? artifactLink(csv, "下載 " + item.name) : "找不到輸出檔案");
      source.textContent = [result.blank, "m/z " + formatScanRange(item.range), item.rt ? "依 RT 排除" : "全程排除"].join("　·　");
      total.textContent = "排除清單　" + count(item.background + item.named) + " 列";
      main.textContent = "讀取清單中…";
      try {
        const data = await api("/api/exclusion/" + item.review_id, undefined, signal);
        if (signal.aborted) return;
        main.replaceChildren();
        if (data.conflicts.length || data.outside.length) main.append(protectionDetails(data));
        renderRows(main, item, data.rows, data.strengths);
      } catch (error) {
        if (!signal.aborted) main.replaceChildren(el("p", error.message, "inline-status error"));
      }
    }
  }
}

export function protectionDetails({ conflicts, outside }) {
  const details = el("details", undefined, "dda-protection");
  const notes = [];
  if (conflicts.length) {
    const action = conflicts.some(hit => hit.kept.length) ? "移除或縮短" : "移除";
    notes.push(`為保護目標，已${action} ${count(conflicts.length)} 項排除條件`);
  }
  if (outside.length) notes.push(`${count(outside.length)} 項指定排除超出掃描範圍`);
  details.append(el("summary", notes.join("　·　")));
  const list = el("ul");
  for (const { candidate, targets, kept } of conflicts) {
    const action = kept.length ? "僅排除 " + kept.map(([a, b]) => `${a}–${b} min`).join("、") : "已移除";
    const label = candidate.replace(/^(m\/z [\d.]+) whole run$/, "$1（全程）");
    list.append(el("li", `${label}　${action}，保護 ${targets.join("、")}`));
  }
  for (const { name, mz } of outside) list.append(el("li", `${name} m/z ${mz}　超出掃描範圍，未列入`));
  details.append(list);
  return details;
}

export function renderRows(main, item, cells, strengths, preview = false) {
  const rows = cells.map(([name, mz, ...times], index) => ({
    name, mz, times, number: index + 1, source: index < item.named ? "named" : "background",
  }));
  let source = "all";
  const chart = !preview && item.background > 0 && distribution(item.range, rows.slice(item.named), selected => {
    source = selected ? "background" : "all";
    search.value = "";
    refresh();
  });
  if (chart) main.append(chart.element);
  const filters = el("div", undefined, "dda-filters");
  const buttons = new Map();
  for (const [key, title, size] of [
    ["all", "全部", rows.length],
    ["background", "空白背景", item.background],
    ["named", "指定排除", item.named],
  ]) {
    const control = button(title + " " + count(size), () => {
      source = key;
      if (chart) chart.clear();
      refresh();
    });
    buttons.set(key, control);
    filters.append(control);
  }
  const matches = el("span");
  matches.setAttribute("role", "status");
  const search = el("input");
  search.type = "search";
  search.placeholder = "搜尋 m/z 或名稱";
  search.setAttribute("aria-label", search.placeholder);
  search.oninput = refresh;
  filters.append(matches, search);
  const textColumns = new Set([1, 4]);
  const headers = ["列", "來源", "m/z", "MS1 峰頂強度 ↓", "名稱"];
  if (item.rt) headers.push("開始 (min)", "結束 (min)");
  const { wrap, head, body } = scrollTable(headers, "dda-output");
  for (const [i, cell] of [...head.cells].entries()) cell.classList.toggle("num", !textColumns.has(i));
  wrap.classList.add("dda-output-scroll");
  const empty = el("p", rows.length ? "沒有符合的排除項目。" : "這份清單沒有排除項目。");
  wrap.append(empty);
  main.append(filters, wrap);
  refresh();

  function refresh() {
    for (const [key, control] of buttons) control.setAttribute("aria-pressed", String(key === source));
    const query = search.value.trim().toLowerCase();
    const fragment = document.createDocumentFragment();
    let visible = 0;
    for (const row of rows) {
      if (source !== "all" && source !== row.source) continue;
      if (chart && !chart.includes(row)) continue;
      if (query && !row.mz.includes(query) && !row.name.toLowerCase().includes(query)) continue;
      const tr = el("tr");
      const named = row.source === "named";
      if (named) tr.className = "dda-named-row";
      for (const [i, value] of [row.number, named ? "指定排除" : "空白背景", row.mz, named ? "—" : count(Math.round(strengths[row.number - item.named - 1])), row.name, ...row.times].entries())
        tr.append(el("td", value, textColumns.has(i) ? undefined : "num"));
      fragment.append(tr);
      visible++;
    }
    matches.textContent = query ? count(visible) + " 列" : "";
    body.replaceChildren(fragment);
    wrap.scrollTop = 0;
    empty.hidden = visible > 0;
  }
}

function distribution([low, high], rows, onSelect) {
  const targetWidth = (high - low) / 18;
  const unit = 10 ** Math.floor(Math.log10(targetWidth));
  const step = Math.max(0.000001, Math.ceil(targetWidth / unit) * unit);
  const from = Math.floor(low / step) * step;
  const size = Math.ceil((high - from) / step);
  const edge = i => Number((from + i * step).toFixed(6));
  const group = row => {
    const mz = Number(row.mz);
    for (let i = 1; i < size; i++) if (mz < edge(i)) return i - 1;
    return size - 1;
  };
  const counts = Array(size).fill(0);
  for (const row of rows) counts[group(row)]++;
  const peak = Math.max(...counts);
  const describe = i => {
    const bounds = [Math.max(low, edge(i)), Math.min(high, edge(i + 1))];
    return "m/z " + formatScanRange(bounds) + "　" + count(counts[i]) + " 列";
  };
  const element = el("div", undefined, "dda-distribution");
  const head = el("div", undefined, "dda-chart-head");
  const context = el("span");
  const reset = button("清除區間", () => choose(null), "text-button");
  head.append(el("strong", "背景排除列數"), context, reset);
  const plot = el("div", undefined, "dda-plot");
  const axis = el("div", undefined, "dda-axis");
  element.append(head, plot, axis);
  let selected = null;
  const columns = counts.map((n, i) => {
    const bar = button("", () => choose(i === selected ? null : i), "dda-column");
    bar.setAttribute("aria-label", describe(i));
    bar.disabled = !n;
    const fill = el("span");
    fill.style.height = n / peak * 100 + "%";
    bar.append(fill, el("small", n ? count(n) : ""));
    bar.onmouseenter = bar.onfocus = () => { context.textContent = describe(i); };
    bar.onmouseleave = bar.onblur = caption;
    plot.append(bar);
    return bar;
  });
  const stride = String(edge(size)).length > 5 ? 3 : 1;
  for (let i = 0; i <= size; i++) {
    if (i !== size && (i % stride || size - i < stride)) continue;
    const tick = el("span", edge(i));
    tick.style.left = i / size * 100 + "%";
    if ((i / stride) % 2 && i !== size) tick.className = "dda-minor";
    axis.append(tick);
  }
  axis.append(el("b", "m/z"));

  function caption() {
    context.textContent = selected === null
      ? count(rows.length) + " 列　·　點選長條可篩選 m/z 區間" : describe(selected);
  }
  function choose(index) {
    highlight(index);
    onSelect(index !== null);
  }
  function highlight(index) {
    selected = index;
    reset.hidden = index === null;
    columns.forEach((bar, i) => bar.setAttribute("aria-pressed", String(index === i)));
    caption();
  }
  highlight(null);
  return { element, clear: () => highlight(null), includes: row => selected === null || group(row) === selected };
}
