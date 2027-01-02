import { analysis, readerMissing, state } from "./analysis_state.js";
import { $, api, bindJobButton, button, el, focusField, scrollTable, svgNode, ui } from "./analysis_ui.js";
import { compareBatch } from "./lc_method.js";
import { plotBounds, renderReplay } from "./mass_replay.js";

const fields = { raw_dir: "instrument-raw", reference_file: "instrument-history" };
let picked, resize, expanded = false;

function describeComparison() {
  const history = $("instrument-history").value.trim();
  const label = history ? "歷史 QC · " + history.split(/[\\/]/).pop() : "本批 QC";
  $("instrument-local").hidden = !history;
  $("instrument-plan").textContent = "訊號對照採用" + label +
    ($("instrument-istd").checked ? " · 同時比較範本內標" : "");
}

function showSettings(open) {
  $("instrument-options").hidden = !open;
  $("instrument-settings").setAttribute("aria-expanded", String(open));
}

function fail(message) {
  $("instrument-error").textContent = message;
  $("instrument-error").hidden = false;
}

export function bindInstrumentCheck() {
  describeComparison();
  const folder = $("instrument-raw");
  let followAnalysis = true;
  folder.oninput = () => { followAnalysis = !folder.value.trim(); };
  document.addEventListener("xic:page-layout", () => {
    if (state.view !== "tools" || !followAnalysis || !$("instrument-result").hidden || analysis.snapshot.busy) return;
    const batch = $("u-raw_dir").value || $("t-data_dir").value;
    if (folder.value !== batch) {
      folder.value = batch;
      $("instrument-error").hidden = true;
    }
  });
  $("instrument-form").oninput = () => {
    $("instrument-start").querySelector("span").textContent = "開始檢查";
    describeComparison();
    $("instrument-error").hidden = $("instrument-result").hidden = true;
  };
  $("instrument-local").onclick = () => {
    const field = $("instrument-history");
    field.value = "";
    field.dispatchEvent(new Event("input", { bubbles: true }));
    $("instrument-settings").focus();
  };
  $("instrument-settings").onclick = () => showSettings($("instrument-options").hidden);
  $("instrument-form").addEventListener("keydown", (event) => {
    const within = $("instrument-options").contains(event.target) || event.target === $("instrument-settings");
    if (event.key !== "Escape" || $("instrument-options").hidden || !within) return;
    event.preventDefault();
    showSettings(false);
    $("instrument-settings").focus();
  });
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

function batchAnswer(rows, flagged) {
  if (!rows.length) return "沒有可檢查的 RAW";
  if (flagged) return `${flagged} / ${rows.length} 針要留意`;
  if (rows.some((row) => !row.mass_error)) return "沒發現異常";
  return rows.some((row) => row.channels.length) ? "管柱與泵壓沒發現異常" : "無法檢查";
}

const ratios = (signal) => [signal.fixed, signal.recent].filter((v) => v != null);
const comparable = (c) =>
  c.background_count > 0 || c.signals.some((s) => s.missing || ratios(s).length);

function unchecked(data) {
  const { rows } = data;
  const unread = rows.filter((row) => row.mass_error).length;
  const missingChannels = rows.filter(row => !row.channels.length).length;
  const compared = rows.some((row) => row.comparison && comparable(row.comparison));
  return [
    unread > 0 && (unread === rows.length ? "無法檢查質量" : `${unread} 針無法檢查質量`),
    unread < rows.length && !compared && "QC 無法比較",
    missingChannels > 0 && (missingChannels === rows.length ? "無管柱與泵壓紀錄" : `${missingChannels} 針無管柱與泵壓紀錄`),
    data.waiting.length && `採集中：${data.waiting.join("、")}`,
    data.skipped.length &&
      `無法讀取：${data.skipped.map((s) => `${s.name}（${s.error.replace(/。$/, "")}）`).join("、")}`,
    data.reference_file && rows.some((row) => row.comparison && !row.comparison.fixed_names.length) &&
      "部分 QC 與歷史 QC 條件不同",
  ].filter(Boolean).join("；");
}

const icons = { ms: "peak", temperature: "thermometer", pressure: "gauge", column: "column", channel: "sliders" };
const kindOf = (data, lane) => data.lanes.find(({ name }) => name === lane)?.kind ?? "ms";

function chart(data, choose) {
  const { rows } = data;
  const names = window.XicUI.distinctLabels(rows.map(row => row.name));
  const wrap = el("div", undefined, "ic-chart");
  const svg = svgNode("svg", {
    role: "slider", tabindex: 0, "aria-label": "選擇要看的針",
    "aria-valuemin": 1, "aria-valuemax": rows.length,
  });
  wrap.append(svg);
  const inLane = (row, names) => row.findings.filter((f) => names.includes(f.lane));
  const found = data.lanes
    .map((lane) => ({ ...lane, names: [lane.name] }))
    .filter(({ names }) => rows.some((row) => inLane(row, names).length));
  const standards = found.filter(({ name }) => data.labels.includes(name));
  const grouped = standards.length > 1;
  const groupAt = found.indexOf(standards[0]);
  const toggle = button("", () => {
    expanded = !expanded;
    draw();
  }, "text-button ic-toggle");
  if (grouped) wrap.append(toggle);
  function visibleLanes() {
    if (!grouped) return found;
    const members = expanded ? standards.map((lane) => ({ ...lane, member: true })) : [];
    return found.filter((lane) => !standards.includes(lane)).toSpliced(groupAt, 0,
      { name: "內標", kind: "ms", names: standards.map(({ name }) => name) }, ...members);
  }
  const longest = Math.max(...rows.map((row) => row.shift_min));
  const top = 20, base = top + (longest ? 110 : 24), pitch = 26;
  const first = base + 24;
  let left = 0, step = 1, point = () => {}, current = rows[0];
  const x = (i) => left + i * step;
  const text = (at, y, value, cls, anchor = "start") =>
    svgNode("text", { x: at, y, class: cls, "text-anchor": anchor }, value);

  function draw() {
    const width = wrap.clientWidth;
    if (!width) return;
    const lanes = visibleLanes(), height = first + lanes.length * pitch + 24;
    const bounds = plotBounds(width);
    left = bounds.left;
    step = bounds.span / rows.length;
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.setAttribute("height", height);
    const gap = step > 4 ? 2 : 0;
    const barWidth = Math.min(46, step - gap);
    const bar = (i, y, size, cls) =>
      svgNode("rect", { x: x(i) + (step - barWidth) / 2, y, width: barWidth, height: size, class: cls });
    const line = (y) => svgNode("line", { x1: left, x2: x(rows.length), y1: y, y2: y, class: "ic-line" });
    const tick = [5, 10, 20, 50, 100].find((n) => longest / n <= 4) ?? 200;
    const most = Math.max(2, Math.ceil(longest / tick)) * tick;
    const marks = [], title = (y, name, kind, count, below) => {
      const node = text(kind ? 20 : 0, y, name, "ic-title");
      if (count) node.append(svgNode("tspan", below ? { x: 20, dy: 16 } : {}, `${below ? "" : " "}${count}`));
      if (kind) marks.push(svgNode("use", {
        href: `#i-${icons[kind]}`, y: y - 12, width: 15, height: 15, class: `icon ic-${kind}`,
      }));
      marks.push(node);
      return node;
    };
    rows.forEach((row, i) => {
      if (!row.mass_error || rows[i - 1]?.mass_error) return;
      let end = i;
      while (rows[end]?.mass_error) end += 1;
      marks.push(svgNode("rect", {
        x: x(i) + gap / 2, y: top, width: (end - i) * step - gap, height: base - top, class: "ic-unread",
      }));
    });
    const shifted = rows.filter((row) => row.shift_min).length;
    if (longest) {
      title(top + 5, "質量偏移", "ms", shifted, true);
      for (let v = 0; v <= most; v += tick) {
        const y = base - (base - top) * v / most;
        marks.push(line(y), text(left - 7, y + 4, v === most ? `${v} 分` : v, "", "end"));
      }
    } else {
      title(base - 1, "質量偏移", "ms");
      marks.push(line(base));
    }
    rows.forEach((row, i) => {
      if (row.shift_min) {
        const size = Math.max(3, (base - top) * row.shift_min / most);
        marks.push(bar(i, base - size, size, "ic-ms"));
      }
    });
    if (grouped) {
      toggle.textContent = expanded ? "收合" : "展開";
      toggle.setAttribute("aria-expanded", String(expanded));
      toggle.setAttribute("aria-label", `${toggle.textContent} ${standards.length} 個內標`);
      toggle.style.top = `${first + groupAt * pitch + 9}px`;
      toggle.style.right = `${width - left + 4}px`;
    }
    lanes.forEach(({ name: lane, kind, names: laneNames, member }, k) => {
      const at = first + k * pitch;
      const count = rows.filter((row) => inLane(row, laneNames).length).length;
      const node = title(at + 13, lane, member ? null : kind, count);
      if (member) {
        node.setAttribute("x", 20);
        node.setAttribute("class", "ic-member");
      }
      svg.append(node);
      for (let end = lane.length - 1; end && node.getComputedTextLength() > left - 28; end--) {
        node.firstChild.data = `${lane.slice(0, end)}…`;
        node.dataset.hint = lane;
      }
      marks.push(line(at + 18));
      rows.forEach((row, i) => {
        const found = inLane(row, laneNames);
        if (found.length)
          marks.push(found.every((f) => f.pending)
            ? text(x(i) + step / 2, at + 15, "?", "ic-pending", "middle")
            : svgNode("circle", {
              cx: x(i) + step / 2, cy: at + 9, r: Math.max(3, Math.min(5, step / 2 - 0.5)), class: `ic-${kind}`,
            }));
      });
    });
    const foot = height - 4;
    title(foot, "針序");
    const every = [1, 5, 10, 20, 50, 100].find((n) => n * step >= 48) ?? 200;
    rows.forEach((row, i) => {
      if (i === 0 || ((i + 1) % every === 0 && i * step >= 24))
        marks.push(text(x(i) + step / 2, foot, row.order, "", "middle"));
    });
    const frame = (cls) => svgNode("rect", { y: top - 4, width: step, height: foot - top - 12, rx: 2, class: cls });
    const pinned = frame("ic-cursor"), hovered = frame("ic-hover");
    const tag = text(0, 11, "", "ic-name");
    const hits = [];
    rows.forEach((row, i) => {
      if (names.get(row.name) === row.name && row.name.length <= 24) return;
      const hit = frame("ic-hit");
      hit.setAttribute("x", x(i));
      hit.setAttribute("fill", "transparent");
      hit.dataset.hint = label(row);
      hits.push(hit);
    });
    svg.replaceChildren(...marks, hovered, pinned, tag, ...hits);
    point = (row) => {
      const i = rows.indexOf(row), middle = x(i) + step / 2;
      pinned.setAttribute("x", x(rows.indexOf(current)));
      hovered.setAttribute("x", x(i));
      hovered.toggleAttribute("hidden", row === current);
      tag.textContent = row === current ? "" : label(row, names.get(row.name));
      if (tag.getComputedTextLength() > bounds.span)
        tag.textContent = `第 ${row.order} 針`;
      const size = tag.getComputedTextLength();
      tag.setAttribute("x", Math.max(left, Math.min(width - bounds.right - size, middle - size / 2)));
    };
    point(current);
  }
  const label = (row, name = row.name) => [row.order, name,
    row.mass_error || row.shift_min && spent(row.shift_min)].filter(Boolean).join("　");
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

function groupStandards(data, row) {
  const mine = row.findings.filter((f) => data.labels.includes(f.lane));
  const merge = (list, describe) => list.length > 1 ? [{ lane: list[0].lane, text: describe(list) }] : list;
  const left = ({ lane }) =>
    `${lane} 剩 ${Math.min(...ratios(row.comparison.signals[data.labels.indexOf(lane)])).toFixed(0)}%`;
  return [
    ...row.findings.filter((f) => !mine.includes(f)),
    ...merge(mine.filter((f) => !f.pending), (low) => `${low.length} 個內標低於基準：${low.map(left).join("、")}`),
    ...merge(mine.filter((f) => f.pending), (list) => `${list.length} 個內標待確認：${list.map((f) => f.lane).join("、")}`),
  ];
}

function reasons(data, row) {
  const out = groupStandards(data, row).map((finding) => {
    const kind = kindOf(data, finding.lane), item = el("li");
    const mark = ui.icon(icons[kind]);
    mark.classList.add(`ic-${kind}`);
    item.append(mark, el("span", finding.text));
    return item;
  });
  if (row.mass_error) out.push(el("li", `無法檢查質量：${row.mass_error}`, "ic-unread"));
  if (row.comparison_gap) out.push(el("li", `QC 無法比較：${row.comparison_gap}`));
  else if (row.comparison && !comparable(row.comparison)) out.push(el("li", "QC 對照不足"));
  return out.length ? out : [el("li", "沒發現異常")];
}

function percent(value, limit) {
  if (value == null) return "—";
  if (value > limit && Number(value.toFixed(1)) === limit) return `>${limit}%`;
  return `${Number(value.toFixed(1))}%`;
}
const ratio = (value, limit) =>
  el("td", percent(value, limit), value != null && value <= limit ? "num ic-low" : "num");

function comparisonTables(data, row) {
  const c = row.comparison;
  const names = (list, need) => list.length ? list.join("、") : `尚未累積 ${need} 針`;
  const fixed = data.reference_file && !c.fixed_names.length
    ? "歷史 QC 的方法、梯度或時間不符" : names(c.fixed_names, data.reference_count);
  const recent = c.recent_names.length === data.recent_count ? c.recent_names : [];
  const out = [el("p", `固定基準 ${fixed}；近期基準 ${names(recent, data.recent_count)}`, "subtle")];
  if (c.background_count) {
    const times = c.background.map((_, i) => i * data.bin_minutes);
    const { wrap, body } = scrollTable([
      `背景離子，對${c.fixed_names.length ? "固定" : "近期"}基準`,
      ...times.map((t) => `${t}–${t + data.bin_minutes} 分`),
    ]);
    c.background_labels.forEach((name, j) => {
      const tr = body.insertRow();
      tr.append(el("th", name));
      for (const segment of c.background) tr.append(ratio(segment[j], data.background_percent));
    });
    out.push(wrap);
  }
  if (data.labels.length) {
    const { wrap, body } = scrollTable(["內標", "對固定基準", "對近期基準"]);
    c.signals.forEach((signal, i) => {
      const tr = body.insertRow();
      tr.append(el("th", data.labels[i]));
      if (ratios(signal).length) {
        for (const value of [signal.fixed, signal.recent]) tr.append(ratio(value, data.low_percent));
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
  return wrap;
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
  describeComparison();
  showSettings(false);
  $("instrument-start").querySelector("span").textContent = "重新檢查";
  root.hidden = false;
  const { rows } = data;
  const flagged = flaggedRows(data);
  const head = el("div", undefined, "ic-head"), title = el("div");
  for (const node of [el("strong", batchAnswer(rows, flagged.length)), el("span", unchecked(data), "ic-coverage")])
    if (node.textContent) title.append(node);
  head.append(title);
  if (!rows.length) {
    root.replaceChildren(head);
    return;
  }
  if (rows.every((row) => row.mass_error) && readerMissing())
    title.append(button("準備 RawFileReader", () => focusField("reader-setup")));
  head.append(table);

  const name = el("strong"), when = el("span", undefined, "subtle"), why = el("div", undefined, "ic-findings");
  const replay = el("div"), failed = el("p", undefined, "ic-caution");
  const numbers = el("details", undefined, "ic-numbers");
  const curve = el("div"), batch = el("div");
  numbers.append(el("summary", "數值"), batch, curve);
  let selected;
  const near = (d) => d < 0
    ? flagged.findLast((row) => row.order < selected.order)
    : flagged.find((row) => row.order > selected.order);
  const jump = (d, sign, label) => {
    const node = button(sign, () => { if (near(d)) choose(near(d)); }, "icon-button");
    node.dataset.hint = label;
    node.setAttribute("aria-label", label);
    return node;
  };
  const previous = jump(-1, "‹", "上一個要留意"), next = jump(1, "›", "下一個要留意");
  const bar = el("div", undefined, "ic-head"), heading = el("div"), nav = el("div", undefined, "ic-nav");
  heading.append(name, when);
  nav.append(previous, next);
  nav.hidden = !flagged.length;
  bar.append(heading, nav);
  const detail = el("section", undefined, "ic-detail");
  detail.setAttribute("aria-label", "選到的針");
  failed.hidden = replay.hidden = curve.hidden = true;
  detail.append(bar, why, failed, replay, numbers);
  const lc = compareBatch(rows);
  const view = chart(data, choose);
  const findings = new Map();
  for (const row of rows) {
    const list = el("ul");
    list.append(...reasons(data, row));
    list.inert = true;
    findings.set(row, list);
    why.append(list);
  }

  async function choose(row) {
    if (selected) findings.get(selected).inert = true;
    findings.get(row).inert = false;
    selected = row;
    picked = row.name;
    view.mark(row);
    window.XicUI.wrapLabel(name, row.name);
    when.textContent = `第 ${row.order} 針，${row.start.slice(5, 16).replace("T", " ")}`;
    when.textContent += lc.label(row);
    previous.disabled = !near(-1);
    next.disabled = !near(1);
    batch.replaceChildren(
      ...(row.comparison && comparable(row.comparison) ? comparisonTables(data, row) : []),
      ...(row.channels.length ? [channelTable(row)] : []),
    );
    numbers.hidden = !row.replay_id && !batch.childElementCount;
    if (!row.replay_id) {
      replay.hidden = curve.hidden = failed.hidden = true;
      return;
    }
    try {
      const run = await api(`/api/instrument/${row.replay_id}`);
      if (selected !== row) return;
      replay.hidden = curve.hidden = false;
      failed.hidden = true;
      renderReplay(replay, curve, run);
    } catch (error) {
      if (selected !== row) return;
      replay.hidden = curve.hidden = true;
      failed.textContent = error.message;
      failed.hidden = false;
    }
  }
  root.replaceChildren(head, lc.summary, view.wrap, detail);
  resize = new ResizeObserver(view.draw);
  resize.observe(view.wrap);
  const longest = rows.reduce((a, row) => (row.shift_windows > (a?.shift_windows ?? 0) ? row : a), null);
  view.draw();
  choose(rows.find((row) => row.name === picked) ?? longest ?? flagged[0] ?? rows[0]);
}
