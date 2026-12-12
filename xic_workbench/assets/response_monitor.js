import { analysis, state } from "./analysis_state.js";
import { $, api, bindJobButton, button, el, isBusy, scrollTable, svgNode } from "./analysis_ui.js";
import { isHigh, signed, warningPpm } from "./mass_replay.js";

const fields = {
  raw_dir: "response-folder",
  reference_file: "response-history",
  prefix: "response-prefix",
};
const inputs = () => ({
  ...Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, $(id).value.trim()])),
  include_istd: $("response-istd").checked,
});
const pollSeconds = 30;
let timer, checking = false, picked, resize, valuesOpen = false, seriesOpen = false;

function watch(enabled) {
  clearInterval(timer);
  timer = enabled ? setInterval(poll, pollSeconds * 1000) : null;
  $("response-watch").hidden = enabled;
  $("response-stop").hidden = !enabled;
  $("response-state").hidden = !enabled;
  $("response-state").textContent = enabled
    ? `監測中 · 每 ${pollSeconds} 秒檢查新檔，忙碌或檢閱結果時暫停`
    : "";
}

function fail(error) {
  watch(false);
  $("response-error").textContent = error.message;
  $("response-error").hidden = false;
}

async function inspect() {
  $("response-error").hidden = true;
  try {
    await analysis.start("response", { ...inputs(), dll_dir: state.config.settings.dll_dir });
  } catch (error) {
    fail(error);
  }
}

const paused = () => isBusy() || document.body.dataset.mode === "result";

async function poll() {
  if (checking || paused() || !timer) return;
  const session = timer;
  checking = true;
  try {
    const { revisions } = await api("/api/response/status", inputs());
    if (session !== timer || paused()) return;
    const last = analysis.snapshot.results.response;
    if (!last || last.waiting.length ||
        Object.keys(revisions).length !== Object.keys(last.revisions).length ||
        Object.entries(revisions).some(([path, rev]) => last.revisions[path] !== rev))
      await inspect();
  } catch (error) {
    if (session === timer) fail(error);
  } finally {
    checking = false;
  }
}

export function bindResponse(readerReady) {
  watch(false);
  $("response-stop").onclick = () => watch(false);
  $("response-form").oninput = () => {
    watch(false);
    $("response-error").hidden = $("response-result").hidden = true;
  };
  bindJobButton($("response-start"), () => {
    if (readerReady()) return inspect();
  });
  bindJobButton($("response-watch"), () => {
    if (!readerReady()) return;
    watch(true);
    return inspect();
  });
}

function percent(value, limit) {
  if (value == null) return "—";
  if (value > limit && Number(value.toFixed(1)) === limit) return `>${limit}%`;
  return `${Number(value.toFixed(1))}%`;
}

function displayName(name, prefix) {
  const stem = name.replace(/\.raw$/i, "");
  return prefix && stem.startsWith(prefix) ? stem.slice(prefix.length) : stem;
}

function seriesPrefix(rows) {
  const sorted = rows.map(row => row.name).sort();
  if (sorted.length < 2 || sorted[0].length < 22) return "";
  let end = 0;
  while (end < sorted[0].length && sorted[0][end] === sorted.at(-1)[end]) end++;
  const prefix = sorted[0].slice(0, end);
  return prefix.substring(0, prefix.lastIndexOf("_") + 1);
}

const warningKinds = [
  ["質量偏移", row => row.shift_windows || isHigh(row.max_ppm)],
  ["掃描缺口", row => row.scan_gaps],
  ["背景偏低", row => row.background_low.length],
  ["內標偏低", row => row.low_count],
  ["內標待確認", row => row.signals.some(s => s.missing)],
];

export function responseWarnings(row) {
  return warningKinds.flatMap(([kind, seen]) => seen(row) ? [kind] : []).join("、");
}

const roleName = row => row.role === "qc" ? "QC" : "樣本";

const compared = row => row.signals.filter(s => s.fixed != null || s.recent != null).length;
const uncompared = row => row.signals.some(s => s.measured) ? "基準不足" : "無可用峰";

function standardCell(row) {
  const count = compared(row);
  const missing = row.signals.filter(s => s.missing).length;
  if (!count && !missing) return el("td", uncompared(row), "rs-quiet");
  return el("td",
    [count && `${row.low_count} / ${count}`, missing && `${missing} 待確認`].filter(Boolean).join(" · "),
    row.low_count ? "rs-low" : missing ? "rs-caution" : "rs-quiet");
}

const reading = (value, limit) =>
  el("td", percent(value, limit), value != null && value <= limit ? "rs-low" : "rs-quiet");

function section(title, key, table) {
  const head = el("div", undefined, "tool-result-head");
  head.append(el("strong", title), el("span", key, "subtle"));
  return [head, table];
}

function backgroundTable(data, row) {
  const times = row.background.map((_, i) => i * data.bin_minutes);
  const { wrap, body } = scrollTable(["RT (min)", ...times.map(t => `${t}–${t + data.bin_minutes}`)]);
  wrap.classList.add("rs-background");
  data.background_labels.forEach((name, j) => {
    const tr = body.insertRow();
    tr.append(el("th", name));
    for (const segment of row.background) tr.append(reading(segment[j], data.background_percent));
  });
  return wrap;
}

function standardTable(data, row) {
  const { wrap, body } = scrollTable(["內標", "對固定基準", "對近期基準"]);
  wrap.classList.add("rs-standards");
  row.signals.forEach((s, i) => {
    const tr = body.insertRow();
    tr.append(el("th", data.labels[i]));
    if (s.fixed != null || s.recent != null) {
      for (const val of [s.fixed, s.recent]) tr.append(reading(val, data.low_percent));
      return;
    }
    const cell = el("td", s.missing ? "待確認" : s.measured ? "基準不足" : "未確認",
      s.missing ? "rs-caution" : "rs-quiet");
    cell.colSpan = 2;
    tr.append(cell);
  });
  return wrap;
}

function spans(starts, step) {
  const out = [];
  for (const start of starts) {
    if (out.at(-1)?.[1] === start) out.at(-1)[1] = start + step;
    else out.push([start, start + step]);
  }
  return out.map(([from, to]) => `${from}–${to}`).join("、");
}

function detail(data, row, container, prefix, mixed) {
  const title = el("div", undefined, "tool-result-head");
  const check = button("回放這一針", () => {
    document.querySelector('[data-status-mode="replay"]').click();
    $("replay-file").value = row.raw_file;
    $("replay-start").click();
    $("tool-replay").scrollIntoView({ block: "start" });
  });
  check.dataset.analysisIdle = "";
  check.disabled = isBusy();
  const name = el("div", undefined, "status-title");
  name.append(el("strong", row.name), el("span",
    `${mixed ? roleName(row) + " · " : ""}參考組 ${row.panel} · ${row.stamp.slice(5, 16).replace("T", " ")}`, "subtle"));
  title.append(name, check);
  const missing = row.signals.filter(s => s.missing).length;
  const findings = [
    row.max_ppm == null ? el("span", "偏移無共識")
      : el("span", `最大偏移 ${signed(row.max_ppm)} ppm`, isHigh(row.max_ppm) ? "rs-low" : ""),
    row.shift_windows && el("span", `持續偏移 ${row.shift_windows} 區間`, "rs-caution"),
    row.scan_gaps && el("span", `掃描缺口 ${row.scan_gaps} 區間`, "rs-caution"),
    row.background_low.length &&
      el("span", `背景 ${spans(row.background_low, data.bin_minutes)} min 偏低`, "rs-low"),
    row.low_count && el("span", `${row.low_count} 支內標偏低`, "rs-low"),
    missing && el("span", `${missing} 支內標待確認`, "rs-caution"),
  ].filter(Boolean);
  const readout = el("div", undefined, "rs-readout");
  readout.append(...findings);
  const info = el("div", undefined, "rs-info");
  const useHistory = data.reference_file && row.role === "qc";
  const short = names => names.map(name => displayName(name, prefix)).join("、");
  const baseline = row.fixed_names.length ? (useHistory ? row.fixed_names[0] : short(row.fixed_names)) :
    useHistory ? "歷史 QC 方法、梯度或時間不符，無法比較" : `尚未累積 ${data.reference_count} 針`;
  const recent = row.recent_names.length === data.recent_count ?
    short(row.recent_names) : `尚未累積 ${data.recent_count} 針`;
  info.append(
    el("span", `固定基準　${baseline}`, useHistory && !row.fixed_names.length ? "rs-caution" : ""),
    el("span", `近期基準　${recent}`));
  container.replaceChildren(title, readout, info);
  const values = el("details");
  values.open = valuesOpen;
  values.ontoggle = () => { valuesOpen = values.open; };
  values.append(el("summary", "這一針的比值 (%)"));
  if (!pending(data, row))
    values.append(...section(
      `背景 · 對${row.fixed_names.length ? "固定" : "近期"}基準`,
      `同時段 2 個訊號 ≤ ${data.background_percent}% 算偏低`, backgroundTable(data, row)));
  if (data.labels.length)
    values.append(...section("內標", `≤ ${data.low_percent}% 算偏低`, standardTable(data, row)));
  return values.childElementCount > 1 ? [values] : [];
}

const pending = (data, row) => !row.fixed_names.length && row.recent_names.length < data.recent_count;

function backgroundCell(data, row) {
  if (!row.background_count)
    return el("td", pending(data, row) ? "基準不足" : "參考不足", "rs-quiet");
  return el("td", `${row.background_low.length} / ${row.background_count}`,
    row.background_low.length ? "rs-low" : "rs-quiet");
}

function trendChart(data, rows, prefix, mixed, pick) {
  const wrap = el("div", undefined, "rs-trend");
  const side = svgNode("svg", { "aria-hidden": "true" });
  const scroll = el("div");
  const svg = svgNode("svg", { role: "listbox", "aria-label": "跨針趨勢", "aria-orientation": "horizontal" });
  const values = svgNode("svg", { class: "rs-values", role: "group", "aria-label": "選定一針的數值" });
  scroll.append(svg);
  wrap.append(side, scroll, values);
  const names = rows.map(row => displayName(row.name, prefix));
  const bins = Math.max(...rows.map(row => row.background.length));
  const roles = mixed ? 18 : 0;
  const mid = 80 + roles, reach = 42, strip = 194 + roles, cell = 8, tall = 20;
  const counts = [["持續偏移 (區間)", "shift_windows", 146 + roles], ["掃描缺口 (區間)", "scan_gaps", 170 + roles]];
  const standards = strip + bins * cell + 34;
  const height = (data.labels.length ? standards + data.labels.length * tall : strip + bins * cell) + 6;
  const line = (x1, y1, x2, y2, cls) => svgNode("line", { x1, y1, x2, y2, class: cls });
  const text = (x, y, value, cls = "", anchor = "start") =>
    svgNode("text", { x, y, class: cls, "text-anchor": anchor }, value);
  const rect = (x, y, width, height, cls) => svgNode("rect", { x, y, width, height, class: cls });
  const titles = [
    text(0, mid + 5, "最大偏移 (ppm)"), ...counts.map(([label, , at]) => text(0, at + 5, label)),
    text(0, strip + 13, "背景 (對基準)"), text(0, strip + 31, "RT (min)"), ...(mixed ? [text(0, 33, "樣本")] : []),
    ...(data.labels.length ? [text(0, standards - 10, "內標 (對基準 %)")] : []),
  ];
  const standardNames = data.labels.map((label, j) => {
    const name = text(0, standards + j * tall + 15, label);
    name.append(svgNode("title", {}, label));
    return name;
  });
  const ticks = [
    [0, "+" + warningPpm], [0, "−" + warningPpm],
    [strip + 11, 0], [strip + bins * cell, bins * data.bin_minutes],
  ].map(([at, value]) => text(0, at, value, "", "end"));
  let current, columns = new Map(), gutter = 0, scale = 1;
  const size = (node, width) => {
    node.setAttribute("width", width * scale);
    node.setAttribute("height", height * scale);
    node.setAttribute("viewBox", `0 0 ${width} ${height}`);
  };
  function readout(row) {
    if (!gutter) return;
    const out = [text(gutter, 15, names[rows.indexOf(row)], "rs-name", "end")];
    const add = (at, value, cls = "") => out.push(text(gutter, at, value, cls, "end"));
    if (mixed) add(33, roleName(row));
    add(mid + 5, row.max_ppm == null ? "無共識" : signed(row.max_ppm), isHigh(row.max_ppm) ? "rs-flag" : "");
    for (const [, key, at] of counts) add(at + 5, row[key], row[key] ? "rs-count" : "");
    const low = row.background_low;
    add(strip + 13, row.background_count ? `${low.length} / ${row.background_count} 時段`
      : pending(data, row) ? "基準不足" : "參考不足", low.length ? "rs-flag" : "");
    if (low.length) add(strip + 31, spans(low, data.bin_minutes) + " min", "rs-flag");
    row.signals.forEach((signal, j) => {
      const ratios = [signal.fixed, signal.recent].filter(v => v != null);
      add(standards + j * tall + 15,
        ratios.length ? percent(Math.min(...ratios), data.low_percent) : signal.missing ? "待確認" : "—",
        signal.low ? "rs-flag" : signal.missing ? "rs-count" : "");
    });
    values.replaceChildren(...out);
  }
  function runs(test) {
    const out = [];
    rows.forEach((row, i) => {
      if (!test(row)) return;
      if (out.at(-1)?.[1] === i) out.at(-1)[1] = i + 1;
      else out.push([i, i + 1]);
    });
    return out;
  }
  function draw() {
    if (!wrap.clientWidth) return;
    side.replaceChildren(...titles, ...standardNames, ...ticks);
    const longest = nodes => Math.max(0, ...nodes.map(node => node.getComputedTextLength()));
    const wide = wrap.clientWidth >= 640;
    $("response-result").classList.toggle("rs-wide", wide);
    scale = parseFloat(getComputedStyle(wrap).fontSize) / 14;
    const room = wrap.clientWidth / scale;
    const share = Math.floor(room * (wide ? 0.25 : 0.4));
    const left = Math.ceil(Math.min(share, Math.max(longest(titles) + 36, longest(standardNames) + 10)));
    gutter = wide ? left : 0;
    for (const name of standardNames) {
      const label = name.lastChild.textContent;
      for (let keep = label.length - 1; name.getComputedTextLength() > left - 10 && keep > 1; keep--)
        name.firstChild.textContent = label.slice(0, keep) + "…";
    }
    size(side, left);
    size(values, gutter);
    const width = Math.max(room - left - gutter, rows.length * 18);
    const step = Math.min(160, width / rows.length);
    const start = (width - step * rows.length) / 2;
    const x = i => start + step * (i + 0.5);
    const extent = Math.max(warningPpm + 2, ...rows.map(row => Math.abs(row.max_ppm ?? 0) + 2));
    const y = ppm => mid - reach * ppm / extent;
    ticks[0].setAttribute("y", y(warningPpm) + 5);
    ticks[1].setAttribute("y", y(-warningPpm) + 5);
    for (const tick of ticks) tick.setAttribute("x", left - 7);
    const back = [], marks = [], front = [];
    marks.push(line(0, mid, width, mid, "rs-axis"), line(0, y(warningPpm), width, y(warningPpm), "rs-threshold"),
      line(0, y(-warningPpm), width, y(-warningPpm), "rs-threshold"),
      svgNode("path", {
        d: rows.reduce((d, row, i) => row.max_ppm == null ? d :
          d + (i && rows[i-1].max_ppm != null ? "L" : "M") + x(i) + " " + y(row.max_ppm), ""),
        class: "rs-line",
      }));
    const span = Math.max(...names.map(name => name.length)) * 8.8 + 12;
    const every = Math.ceil((span + Math.max(0, span - step) / 2) / step);
    for (const [from, to] of runs(row => pending(data, row))) {
      const edge = start + step * from + 1.5, across = step * (to - from) - 3;
      marks.push(rect(edge, strip + 0.5, across, bins * cell - 2, "rs-pending"));
      if (data.labels.length)
        marks.push(rect(edge, standards + 0.5, across, data.labels.length * tall - 2, "rs-pending"));
      if (across >= 84)
        marks.push(text(edge + across / 2, strip + bins * cell / 2 + 5, "基準累積中", "", "middle"));
    }
    columns = new Map();
    rows.forEach((row, i) => {
      const edge = start + step * i, inner = Math.max(step - 2, 1);
      const highlight = rect(edge, 0, step, height, "rs-pick");
      back.push(highlight);
      if ((rows.length - 1 - i) % every === 0)
        marks.push(text(Math.min(Math.max(x(i), span / 2), width - span / 2), 15, names[i], "rs-name", "middle"));
      if (mixed && row.role !== "qc") {
        const across = Math.min(inner, 16);
        marks.push(rect(x(i) - across / 2, 27, across, 4, "rs-role"));
      }
      if (row.max_ppm == null) marks.push(text(x(i), mid + 5, "×", "", "middle"));
      else {
        const high = isHigh(row.max_ppm);
        marks.push(svgNode("circle",
          { cx: x(i), cy: y(row.max_ppm), r: 4, class: high ? "rs-dot rs-flag" : "rs-dot" }));
        if (high && step >= 44)
          marks.push(text(x(i), y(row.max_ppm) + (row.max_ppm > 0 ? -9 : 19), signed(row.max_ppm), "rs-flag", "middle"));
      }
      for (const [, key, at] of counts)
        marks.push(row[key] ? text(x(i), at + 5, row[key], "rs-count", "middle")
          : svgNode("circle", { cx: x(i), cy: at, r: 1.5, class: "rs-zero" }));
      if (!pending(data, row)) {
        row.background.forEach((ratios, b) => {
          const low = row.background_low.includes(b * data.bin_minutes);
          if (low || ratios.filter(v => v != null).length > 1)
            marks.push(rect(edge + 1, strip + b * cell, inner, cell - 1, low ? "rs-cell rs-flag" : "rs-cell"));
        });
        row.signals.forEach((signal, j) => {
          const at = standards + j * tall;
          const ratios = [signal.fixed, signal.recent].filter(v => v != null);
          if (ratios.length)
            marks.push(rect(edge + 1, at, inner, tall - 1, signal.low ? "rs-cell rs-flag" : "rs-cell"));
          if (signal.low && step >= 44)
            marks.push(text(x(i), at + 15, percent(Math.min(...ratios), data.low_percent), "rs-on", "middle"));
          if (signal.missing) marks.push(text(x(i), at + 15, "?", "rs-count", "middle"));
        });
      }
      const column = svgNode("g", {
        role: "option", tabindex: -1, class: "rs-column", "aria-selected": "false",
        "aria-label": [names[i], mixed && roleName(row), responseWarnings(row) || "未見提醒"]
          .filter(Boolean).join(" · "),
      });
      column.append(rect(edge, 0, step, height));
      column.onclick = () => pick(row);
      column.onkeydown = (event) => {
        const next = rows[i + { ArrowLeft: -1, ArrowRight: 1 }[event.key]];
        if (!next) return;
        event.preventDefault();
        pick(next);
        columns.get(next).column.focus();
      };
      front.push(column);
      columns.set(row, { column, highlight });
    });
    const focused = svg.contains(document.activeElement);
    size(svg, width);
    svg.replaceChildren(...back, ...marks, ...front);
    if (current) mark(current);
    if (focused) columns.get(current)?.column.focus();
  }
  function mark(row) {
    current = row;
    for (const [other, { column, highlight }] of columns) {
      column.setAttribute("aria-selected", String(other === row));
      column.setAttribute("tabindex", other === row ? 0 : -1);
      highlight.toggleAttribute("data-current", other === row);
    }
    readout(row);
    const box = columns.get(row)?.highlight.getBBox();
    const from = box?.x * scale, to = (box?.x + box?.width) * scale;
    if (box && (from < scroll.scrollLeft || to > scroll.scrollLeft + scroll.clientWidth))
      scroll.scrollLeft = (from + to) / 2 - scroll.clientWidth / 2;
  }
  return { wrap, draw, mark };
}

function seriesTable(data, rows, prefix, mixed, pick) {
  const headers = ["進樣", "最大偏移 (ppm)", "持續偏移 (區間)", "掃描缺口 (區間)", "背景偏低 (時段)"];
  if (data.labels.length) headers.push("內標偏低 (支)");
  const { wrap, body } = scrollTable(headers);
  wrap.classList.add("rs-series");
  const lines = new Map();
  for (const row of rows) {
    const tr = body.insertRow();
    lines.set(row, tr);
    const open = button(displayName(row.name, prefix), () => pick(row), "review-link");
    open.title = row.name;
    tr.insertCell().append(open, el("small",
      (mixed ? roleName(row) + " · " : "") + row.stamp.slice(5, 16).replace("T", " ")));
    tr.append(
      el("td", signed(row.max_ppm), isHigh(row.max_ppm) ? "rs-low" : ""),
      el("td", row.max_ppm == null ? "無共識" : row.shift_windows,
        row.shift_windows ? "rs-caution" : row.max_ppm == null ? "" : "rs-quiet"),
      el("td", row.scan_gaps, row.scan_gaps ? "rs-caution" : "rs-quiet"),
      backgroundCell(data, row));
    if (data.labels.length) tr.append(standardCell(row));
  }
  const details = el("details");
  details.open = seriesOpen;
  details.ontoggle = () => {
    seriesOpen = details.open;
    body.querySelector("[aria-current]")?.scrollIntoView({ block: "nearest" });
  };
  details.append(el("summary", "各針數值（最新在前）"), wrap);
  return {
    details,
    mark(row) {
      body.querySelector("[aria-current]")?.removeAttribute("aria-current");
      lines.get(row).setAttribute("aria-current", "true");
    },
  };
}

export function renderResponse(data) {
  const root = $("response-result");
  resize?.disconnect();
  if (!data) {
    root.hidden = true;
    if (analysis.snapshot.job?.kind === "response" && !analysis.snapshot.running) watch(false);
    return;
  }
  for (const [key, id] of Object.entries(fields)) $(id).value = data[key];
  $("response-istd").checked = data.labels.length > 0;
  if (data.prefix || data.reference_file) $("response-options").open = true;
  root.hidden = false;
  const limits = [];
  if (data.waiting.length) limits.push(el("p", "等候 RAW 完成 · " + data.waiting.join("、"), "subtle"));
  if (data.skipped.length)
    limits.push(el("p", `略過 ${data.skipped.length} 個檔案 · ` + data.skipped
      .map(entry => `${entry.name}（${entry.error.replace(/。$/, "")}）`).join("、"), "rs-caution"));
  const rows = data.rows;
  if (!rows.length) {
    root.replaceChildren(el("p", "找不到已完成且符合條件的 QC 或樣本。請確認檔名與方法。"), ...limits);
    return;
  }
  const prefix = seriesPrefix(rows);
  if (data.reference_file && rows.some(row => row.role === "qc" && !row.fixed_names.length))
    limits.push(el("p", "部分 QC 與歷史 QC 的方法、梯度或時間不符。這些針僅顯示可用的近期比較。", "rs-caution"));
  const selected = el("section", undefined, "rs-detail");
  const select = (row) => {
    chart.mark(row);
    table.mark(row);
    more.replaceChildren(...detail(data, row, selected, prefix, mixed), table.details);
  };
  const more = el("div", undefined, "status-more");
  const pick = (row) => {
    picked = row.name;
    select(row);
  };
  const mixed = rows.some(row => row.role !== rows[0].role);
  const chart = trendChart(data, rows, prefix, mixed, pick);
  const table = seriesTable(data, rows.toReversed(), prefix, mixed, pick);
  const flagged = rows.filter(responseWarnings);
  const summary = el("div", undefined, "status-summary");
  summary.dataset.attention = String(flagged.length > 0);
  const finding = el("div", undefined, "rs-first");
  finding.append(el("strong", flagged.length ? "最早提醒" : "未見提醒"));
  const earliest = new Map();
  for (const [kind, seen] of warningKinds) {
    const row = rows.find(seen);
    if (row) earliest.set(row, [...(earliest.get(row) ?? []), kind]);
  }
  for (const row of rows) {
    if (!earliest.has(row)) continue;
    const first = button(displayName(row.name, prefix), () => pick(row), "review-link");
    first.title = row.name;
    const item = el("span");
    item.append(earliest.get(row).join("、") + " ", first);
    finding.append(item);
  }
  summary.append(finding,
    el("span", flagged.length ? `${flagged.length} / ${rows.length} 針有提醒` : `${rows.length} 針`));
  const legend = el("div", undefined, "status-legend");
  legend.append(el("span", `警示 ±${warningPpm} ppm`, "key-limit"));
  if (rows.some(row => !pending(data, row)))
    legend.append(el("span", [`偏低 · 背景 2 個訊號 ≤ ${data.background_percent}%`,
      data.labels.length && `內標 ≤ ${data.low_percent}%`].filter(Boolean).join("、"), "key-low"),
    el("span", "未偏低", "key-level"));
  if (rows.some(row => row.max_ppm == null)) legend.append(el("span", "× 無共識", "key-note"));
  if (rows.some(row => row.signals.some(s => s.missing))) legend.append(el("span", "? 待確認", "key-note"));
  legend.append(el("span", `區間 = ${data.window_seconds} 秒`, "key-note"));
  root.replaceChildren(summary, ...limits, legend, chart.wrap, selected, more);
  resize = new ResizeObserver(chart.draw);
  resize.observe(chart.wrap);
  chart.draw();
  select(rows.find(row => row.name === picked) ?? rows.at(-1));
}
