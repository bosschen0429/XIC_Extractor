import { analysis, state } from "./analysis_state.js";
import { $, api, bindJobButton, button, el, focusField, scrollTable, svgNode, ui } from "./analysis_ui.js";
import { renderReplay } from "./mass_replay.js";

const fields = { raw_dir: "instrument-raw", reference_file: "instrument-history" };
let picked, resize;
const opened = new Set();

export const readerMissing = () => {
  const reader = state.config.thermo_reader;
  return reader.dll_errors.length > 0 || reader.dotnet_errors.length > 0;
};

function fail(message) {
  $("instrument-error").textContent = message;
  $("instrument-error").hidden = false;
}

export function bindInstrumentCheck() {
  $("instrument-form").oninput = () => {
    $("instrument-error").hidden = $("instrument-result").hidden = true;
  };
  bindJobButton($("instrument-start"), async () => {
    $("instrument-error").hidden = true;
    try {
      await analysis.start("instrument", {
        ...Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, $(id).value.trim()])),
        include_istd: $("instrument-istd").checked,
        dll_dir: readerMissing() ? "" : state.config.settings.dll_dir,
      });
    } catch (error) {
      fail(error.message);
    }
  });
}

const flaggedRows = (data) => data.rows.filter((row) => row.findings.length);
const spent = (min) => (min < 1 ? "不到 1 分鐘" : `${Math.round(min)} 分鐘`);

export function instrumentHeadline(data) {
  const flagged = flaggedRows(data).length;
  if (!data.rows.length) return "沒有可檢查的 RAW";
  if (flagged) return `${data.rows.length} 針中有 ${flagged} 針要留意`;
  return data.rows.every((row) => row.mass_error) ? "管柱與泵壓沒發現異常" : "沒發現異常";
}

const ratios = (signal) => [signal.fixed, signal.recent].filter((v) => v != null);
const comparable = (c) =>
  c.background_count > 0 || c.signals.some((s) => s.missing || ratios(s).length);

function facts(data) {
  const { rows } = data;
  if (!rows.length) return [];
  const shifted = rows.filter((row) => row.shift_windows);
  const unread = rows.filter((row) => row.mass_error);
  const readings = rows.filter((row) => row.channels.length);
  const qc = rows.filter((row) => row.qc);
  const compared = qc.filter((row) => row.comparison && comparable(row.comparison));
  const weak = (row) => row.comparison.background_low.length || row.comparison.low_count;
  const out = [];
  if (shifted.length)
    out.push(`質量偏移 ${shifted.length} 針，第 ${shifted[0].order}–${shifted.at(-1).order} 針之間`);
  else if (unread.length < rows.length) out.push("質量沒有持續偏移");
  if (compared.length) {
    const low = compared.filter(weak).length;
    out.push(low ? `QC 訊號偏低 ${low} 針` : `QC 訊號沒有偏低（比較 ${compared.length} 針）`);
  } else if (unread.length < rows.length)
    out.push(qc.length ? "QC 訊號還不能比較" : "檔名沒有 QC，未比較訊號強度");
  if (!readings.length) out.push("沒有管柱與泵壓紀錄");
  if (unread.length) out.push(`${unread.length} 針無法檢查質量（虛線框）`);
  return out;
}

function limits(data) {
  const out = [];
  const add = (text, cls = "subtle") => out.push(el("p", text, cls));
  if (data.waiting.length) add(`還在採集，未檢查：${data.waiting.join("、")}`);
  if (data.skipped.length)
    add(`無法讀取，未檢查：${data.skipped.map((s) => `${s.name}（${s.error.replace(/。$/, "")}）`).join("、")}`, "ic-caution");
  if (data.reference_file && data.rows.some((row) => row.comparison && !row.comparison.fixed_names.length))
    add("部分 QC 與歷史 QC 的方法、梯度或時間不符，只比較前幾針。", "ic-caution");
  return out;
}

const textWidth = (text) => [...text].reduce((sum, c) => sum + (c > "ÿ" ? 12.5 : 7), 0);

function chart(data, choose) {
  const { rows } = data;
  const wrap = el("div", undefined, "ic-chart");
  const svg = svgNode("svg", {
    role: "slider", tabindex: 0, "aria-label": "選擇要看的針",
    "aria-valuemin": 1, "aria-valuemax": rows.length,
  });
  wrap.append(svg);
  const inLane = (row, lane) => row.findings.filter((f) => f.lane === lane);
  const lanes = data.lanes.filter((lane) => rows.some((row) => inLane(row, lane).length));
  const left = Math.min(184, Math.max(112, ...lanes.map((lane) => textWidth(lane) + 14)));
  const top = 30, tall = 130, base = top + tall, right = 8;
  const height = base + 12 + lanes.length * 30 + 24;
  let step = 1, width = 0, point = () => {}, current = rows[0];
  const x = (i) => left + i * step;
  const text = (at, y, value, cls, anchor = "start") =>
    svgNode("text", { x: at, y, class: cls, "text-anchor": anchor }, value);
  const line = (y) => svgNode("line", { x1: left, x2: width - right, y1: y, y2: y, class: "ic-line" });

  function draw() {
    width = wrap.clientWidth;
    if (!width) return;
    step = Math.min(48, (width - left - right) / rows.length);
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("height", height);
    const gap = step > 4 ? 2 : 0;
    const bar = (i, y, size, cls) =>
      svgNode("rect", { x: x(i) + gap / 2, y, width: step - gap, height: size, class: cls });
    const most = Math.max(10, Math.ceil(Math.max(...rows.map((row) => row.shift_min)) / 10) * 10);
    const y = (min) => base - tall * min / most;
    const marks = [text(0, top + 10, "質量偏移", "ic-title"), text(0, top + 28, "每針幾分鐘")];
    for (const tick of [0, most / 2, most])
      marks.push(line(y(tick)), text(left - 8, y(tick) + 4, tick, "", "end"));
    rows.forEach((row, i) => {
      if (row.mass_error) marks.push(bar(i, base - 8, 8, "ic-unread"));
      else if (row.shift_min) {
        const size = Math.max(3, base - y(row.shift_min));
        marks.push(bar(i, base - size, size, "ic-flag"));
      }
    });
    lanes.forEach((lane, k) => {
      const at = base + 12 + k * 30;
      marks.push(text(0, at + 14, lane, "ic-title"), line(at + 18));
      rows.forEach((row, i) => {
        const found = inLane(row, lane);
        if (found.length)
          marks.push(bar(i, at + 2, 16, found.every((f) => f.pending) ? "ic-unread" : "ic-flag"));
      });
    });
    const foot = height - 6;
    marks.push(text(0, foot, "第幾針"));
    const every = [1, 5, 10, 20, 50, 100].find((n) => n * step >= 32) ?? 200;
    rows.forEach((row, i) => {
      if (i === 0 || (i + 1) % every === 0)
        marks.push(text(x(i) + step / 2, foot, row.order, "", "middle"));
    });
    const cursor = svgNode("rect", { y: top - 4, width: step, height: height - top - 14, class: "ic-cursor" });
    const tag = text(0, 14, "", "ic-name");
    svg.replaceChildren(cursor, ...marks, tag);
    point = (row) => {
      const i = rows.indexOf(row), middle = x(i) + step / 2;
      cursor.setAttribute("x", x(i));
      tag.textContent = label(row);
      const size = tag.getComputedTextLength();
      tag.setAttribute("x", Math.max(0, Math.min(width - right - size, middle - size / 2)));
    };
    point(current);
  }
  const label = (row) => `${row.order}　${row.name}` +
    (row.mass_error ? "　無法檢查質量" : row.shift_min ? `　${spent(row.shift_min)}` : "");
  const at = (event) => {
    const box = svg.getBoundingClientRect();
    const i = Math.floor((event.clientX - box.left - left) / step);
    return rows[Math.max(0, Math.min(rows.length - 1, i))];
  };
  svg.onpointermove = (event) => point(at(event));
  svg.onpointerleave = () => point(current);
  svg.onclick = (event) => choose(at(event));
  svg.onkeydown = (event) => {
    const i = rows.indexOf(current);
    const next = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: rows.length - 1 }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    if (rows[next]) choose(rows[next]);
  };
  return {
    wrap,
    draw,
    mark(row) {
      current = row;
      svg.setAttribute("aria-valuenow", rows.indexOf(row) + 1);
      svg.setAttribute("aria-valuetext", label(row));
      point(row);
    },
  };
}

function reasons(row) {
  const out = row.findings.map((finding) => finding.text);
  if (row.mass_error) out.push(`無法檢查質量：${row.mass_error}`);
  if (row.comparison_gap) out.push(`無法比較訊號強度：${row.comparison_gap}`);
  else if (row.comparison && !comparable(row.comparison)) out.push("前面的 QC 還不夠，這針不能比較訊號強度");
  return out.length ? out : ["沒發現異常"];
}

function percent(value, limit) {
  if (value == null) return "—";
  if (value > limit && Number(value.toFixed(1)) === limit) return `>${limit}%`;
  return `${Number(value.toFixed(1))}%`;
}
const reading = (value, limit) =>
  el("td", percent(value, limit), value != null && value <= limit ? "num ic-low" : "num");

function comparisonTables(data, row) {
  const c = row.comparison;
  const names = (list, need) => list.length ? list.join("、") : `尚未累積 ${need} 針`;
  const fixed = data.reference_file && !c.fixed_names.length
    ? "歷史 QC 的方法、梯度或時間不符" : names(c.fixed_names, data.reference_count);
  const recent = c.recent_names.length === data.recent_count ? c.recent_names : [];
  const out = [el("p", `固定基準：${fixed}　近期基準：${names(recent, data.recent_count)}`, "subtle")];
  if (c.background_count) {
    const times = c.background.map((_, i) => i * data.bin_minutes);
    const { wrap, body } = scrollTable([
      `背景離子，對${c.fixed_names.length ? "固定" : "近期"}基準`,
      ...times.map((t) => `${t}–${t + data.bin_minutes} 分`),
    ]);
    c.background_labels.forEach((name, j) => {
      const tr = body.insertRow();
      tr.append(el("th", name));
      for (const segment of c.background) tr.append(reading(segment[j], data.background_percent));
    });
    out.push(wrap);
  }
  if (data.labels.length) {
    const { wrap, body } = scrollTable(["內標", "對固定基準", "對近期基準"]);
    c.signals.forEach((signal, i) => {
      const tr = body.insertRow();
      tr.append(el("th", data.labels[i]));
      if (ratios(signal).length) {
        for (const value of [signal.fixed, signal.recent]) tr.append(reading(value, data.low_percent));
        return;
      }
      const cell = el("td", signal.missing ? "待確認" : signal.measured ? "基準不足" : "未確認", "num");
      cell.colSpan = 2;
      tr.append(cell);
    });
    out.push(wrap);
  }
  return out;
}

function channelTable(row) {
  const { wrap, body } = scrollTable(["通道", "起點", "平均", "最低", "最高", "終點", "起點與前後針差距"]);
  for (const channel of row.channels) {
    const tr = body.insertRow();
    tr.append(el("th", channel.label));
    const digits = channel.label.endsWith("psi") ? 0 : 1;
    channel.values.forEach((value, i) => {
      const shown = value?.toFixed(digits).replace(/^-(0(?:\.0+)?)$/, "$1") ?? "—";
      tr.append(el("td", i === 5 && Number(shown) > 0 ? `+${shown}` : shown, "num"));
    });
  }
  return [wrap];
}

function fold(title, content) {
  const details = el("details");
  details.open = opened.has(title);
  details.ontoggle = () => opened[details.open ? "add" : "delete"](title);
  details.append(el("summary", title), ...content);
  return details;
}

export function renderInstrumentCheck(data, table) {
  const root = $("instrument-result");
  resize?.disconnect();
  if (!data) {
    root.hidden = true;
    return;
  }
  for (const [key, id] of Object.entries(fields)) $(id).value = data[key];
  $("instrument-istd").checked = data.labels.length > 0;
  if (data.reference_file || data.labels.length) $("instrument-options").open = true;
  root.hidden = false;
  const { rows } = data;
  const flagged = flaggedRows(data);
  const head = el("div", undefined, "ic-head"), title = el("div");
  title.append(el("strong", instrumentHeadline(data)), el("p", facts(data).join(" · "), "subtle"), ...limits(data));
  head.append(title);
  if (!rows.length) {
    root.replaceChildren(head);
    return;
  }
  head.append(table);
  if (rows.every((row) => row.mass_error) && readerMissing())
    title.append(button("準備 RawFileReader 以檢查質量", () => focusField("reader-setup")));

  const name = el("strong"), when = el("span", undefined, "subtle"), why = el("ul");
  const replay = el("div"), numbers = el("div", undefined, "status-more");
  const unavailable = el("p", undefined, "ic-caution");
  let selected;
  const near = (d) => d < 0
    ? flagged.findLast((row) => row.order < selected.order)
    : flagged.find((row) => row.order > selected.order);
  const jump = (d) => button(d < 0 ? "‹ 上一個要留意" : "下一個要留意 ›", () => { if (near(d)) choose(near(d)); });
  const previous = jump(-1), next = jump(1);
  const bar = el("div", undefined, "ic-bar"), heading = el("div"), nav = el("div", undefined, "ic-nav");
  heading.append(name, when);
  nav.append(previous, next);
  nav.hidden = !flagged.length;
  bar.append(heading, nav);
  const detail = el("section", undefined, "ic-detail");
  detail.setAttribute("aria-label", "選到的針");
  detail.append(bar, why, unavailable, replay, numbers);
  const view = chart(data, choose);

  async function choose(row) {
    selected = row;
    picked = row.name;
    view.mark(row);
    name.textContent = `第 ${row.order} 針　${row.name}`;
    when.textContent = `${row.start.slice(5, 16).replace("T", " ")} · ${ui.fmt(row.length_min, 0)} 分鐘` +
      (row.idle_min == null ? "" : ` · 與前一針隔 ${ui.fmt(row.idle_min, 1)} 分鐘`);
    why.replaceChildren(...reasons(row).map((reason) => el("li", reason)));
    previous.disabled = !near(-1);
    next.disabled = !near(1);
    numbers.replaceChildren(
      ...(row.comparison && comparable(row.comparison) ? [fold("QC 比值", comparisonTables(data, row))] : []),
      ...(row.channels.length ? [fold("管柱與泵壓數值", channelTable(row))] : []),
    );
    replay.hidden = !row.replay_id;
    unavailable.hidden = true;
    if (!row.replay_id) return;
    try {
      const run = await api(`/api/instrument/${row.replay_id}`);
      if (selected === row) renderReplay(replay, run);
    } catch (error) {
      if (selected !== row) return;
      replay.hidden = true;
      unavailable.textContent = error.message;
      unavailable.hidden = false;
    }
  }
  root.replaceChildren(head, view.wrap, detail);
  resize = new ResizeObserver(view.draw);
  resize.observe(view.wrap);
  const longest = rows.reduce((a, row) => (row.shift_windows > (a?.shift_windows ?? 0) ? row : a), null);
  view.draw();
  choose(rows.find((row) => row.name === picked) ?? longest ?? flagged[0] ?? rows[0]);
}
