import { el as element } from "./analysis_ui.js";

const minutes = (seconds) => (seconds / 60).toFixed(2);
export const warningPpm = 10;
export const isHigh = (ppm) => ppm != null && Math.abs(ppm) >= warningPpm;
const ionWarning = (w) => !isHigh(w.ppm) && w.ions.some(isHigh);
export function signed(n) {
  if (n == null) return "—";
  const digits = !isHigh(n) && isHigh(Number(n.toFixed(2))) ? 3 : 2;
  return (n > 0 ? "+" : "") + n.toFixed(digits);
}
function warningLabel(w) {
  const common = w.alert ? "持續偏移" : isHigh(w.ppm) ? "單點警示" : "";
  return [common, ionWarning(w) && "個別離子警示"].filter(Boolean).join("、");
}
const fixed = (n, digits) => n == null ? "—" : n.toFixed(digits);

function instrumentReadings(host, w, gradient) {
  const cells = [];
  function add(label, value) {
    const cell = element("div");
    cell.append(element("span", label, "subtle"), element("strong", value));
    cells.push(cell);
  }
  const interval = w.interval_s == null ? "" : " · 間隔 " + fixed(w.interval_s, 2) + " s";
  add("MS1 掃描 · " + w.scan_count + " 張",
    w.last_scan == null ? "—" : "末張 #" + w.last_scan + interval);
  add("泵壓", w.pressure_psi == null ? "—" : fixed(w.pressure_psi, 0) + " psi");
  add("管柱溫度", w.temperature_c == null ? "—" : fixed(w.temperature_c, 2) + " °C");
  const i = gradient.findIndex(([rt]) => rt * 60 >= w.end);
  if (i > 0) {
    const [start, from] = gradient[i-1], [end, to] = gradient[i];
    add("方法梯度 · " + start + "–" + end + " min",
      (from === to ? from : from + " → " + to) + " %B");
  } else add("方法梯度", "—");
  host.replaceChildren(...cells);
}

function svgNode(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attributes)) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

function events(windows) {
  const groups = [];
  windows.forEach((w, index) => {
    if (!w.alert) return;
    const last = groups.at(-1);
    if (last && last.end + 1 === index && w.ppm * windows[last.end].ppm > 0)
      last.end = index;
    else groups.push({ start: index, end: index });
  });
  return groups;
}

function plot(svg, seek, data, flagged, index) {
  const { windows, alert_ppm: limit } = data;
  const width = svg.clientWidth;
  if (!width) return;
  const height = svg.clientHeight;
  const pad = 38, top = 20, bottom = height - 33;
  const span = width - pad - 16;
  const last = Math.ceil(windows.at(-1).end / 60) * 60;
  const x = (sec) => pad + span * sec / last;
  const thumbRadius = 8;
  seek.style.marginInlineStart = (x(windows[0].end) - thumbRadius) + "px";
  seek.style.marginInlineEnd = (width - x(windows.at(-1).end) - thumbRadius) + "px";
  const series = windows.concat(data.peer?.windows ?? []);
  const extent = Math.max(10, ...series.map((w) => Math.abs(w.ppm ?? 0)));
  const max = Math.ceil(extent / 10) * 10;
  const min = series.some((w) => w.ppm < -10) ? -max : -10;
  const y = (v) => top + (bottom - top) * (max - v) / (max - min);
  const marks = [];
  const line = (a, b, c, d, cls) =>
    svgNode("line", {x1:a, y1:b, x2:c, y2:d, class:cls});
  svg.setAttribute("viewBox", "0 0 " + width + " " + height);
  for (const w of windows) {
    if (w.ppm !== null && !w.alert) continue;
    const left = x(w.end - data.window_seconds);
    marks.push(svgNode("rect", {
      x: left, y: top, width: x(w.end) - left + 0.25, height: bottom - top,
      class: w.alert ? "mr-alert" : "mr-missing",
    }));
  }
  const step = max - min > 40 ? 20 : 10;
  for (let i = Math.ceil(min / step) * step; i <= max; i += step) {
    marks.push(line(pad, y(i), x(last), y(i), i ? "mr-line" : "mr-zero"));
    marks.push(svgNode("text", {x: pad - 7, y: y(i)+4, "text-anchor":"end"}, i));
  }
  for (const threshold of [-limit, limit])
    marks.push(line(pad, y(threshold), x(last), y(threshold), "mr-threshold"));
  for (let sec = 0; sec <= last; sec += width < 540 ? 900 : 600)
    marks.push(svgNode("text", {x:x(sec), y:bottom+21, "text-anchor":"middle"}, sec / 60));
  let path = "";
  const warnings = flagged.map((i) => svgNode("path", {
    d:"M" + x(windows[i].end) + " " + (top-2) + "l-5 -9h10Z", class:"mr-ion-flag",
  }));
  if (data.peer) {
    let peerPath = "";
    data.peer.windows.forEach((w, i, values) => {
      if (w.ppm == null) return;
      const prev = values[i - 1];
      peerPath += (prev?.ppm == null ? "M" : "L") + x(w.end) + " " + y(w.ppm);
      if (isHigh(w.ppm) || (prev?.ppm == null && values[i + 1]?.ppm == null))
        marks.push(svgNode("circle", {
          cx:x(w.end), cy:y(w.ppm), r:3, class:isHigh(w.ppm) ? "mr-peer-dot mr-high" : "mr-peer-dot",
        }));
    });
    marks.push(svgNode("path", {d:peerPath, class:"mr-peer-line"}));
  }
  windows.forEach((w, i) => {
    if (w.ppm == null) return;
    if (isHigh(w.ppm)) {
      const sameSide = (other) => isHigh(other?.ppm) && other.ppm * w.ppm > 0;
      const prev = windows[i-1];
      if (sameSide(prev))
        warnings.push(line(x(prev.end), y(prev.ppm), x(w.end), y(w.ppm), "mr-high"));
      else if (!sameSide(windows[i+1]))
        warnings.push(svgNode("circle", {cx:x(w.end), cy:y(w.ppm), r:3.5, class:"mr-high"}));
    }
    if (windows[i-1]?.ppm == null && windows[i+1]?.ppm == null) {
      marks.push(svgNode("circle", {cx:x(w.end), cy:y(w.ppm), r:2, class:"mr-dot"}));
    } else {
      path += (windows[i-1]?.ppm == null ? "M" : "L") + x(w.end) + " " + y(w.ppm);
    }
  });
  marks.push(svgNode("path", {d:path, class:"mr-curve"}));
  const cursor = line(0, top, 0, bottom, "mr-cursor");
  const dot = svgNode("circle", {r:5, class:"mr-point"});
  svg.replaceChildren(...marks, ...warnings, cursor, dot);
  function highlight(i) {
    const w = windows[i];
    cursor.setAttribute("x1", x(w.end));
    cursor.setAttribute("x2", x(w.end));
    dot.setAttribute("cx", x(w.end));
    dot.setAttribute("cy", y(w.ppm ?? 0));
    dot.setAttribute("visibility", w.ppm == null ? "hidden" : "visible");
    dot.classList.toggle("mr-high", isHigh(w.ppm));
  }
  highlight(index);
  return {highlight, nearest: ({clientX,clientY}) => {
    const rect = svg.getBoundingClientRect();
    const pos = (clientX - rect.left - pad) / span;
    if (clientY - rect.top <= top) {
      let closest, distance = 12;
      for (const i of flagged) {
        const dx = Math.abs(x(windows[i].end) - (clientX - rect.left));
        if (dx < distance) { closest = i; distance = dx; }
      }
      if (closest != null) return closest;
    }
    return Math.max(0, Math.min(windows.length - 1, Math.round(pos * last / data.window_seconds) - 1));
  }};
}

function referenceNames(data) {
  const details = element("details", undefined, "mr-references");
  const note = data.isFixed
    ? "兩批共用固定的實測參考值。252 僅代表質量訊號，來源和化合物身分未確認。"
    : "僅依 MS1 質量與空白背景列出可能例子，未確認化合物身分。偏差以參考組實測中位數為準。";
  details.append(element("summary", data.isFixed ? "固定參考值與候選身分" : "常見背景候選與離子形式"),
    element("p", note, "subtle"));
  const scroll = element("div", undefined, "table-scroll");
  const table = element("table", undefined, "mr-names");
  const head = table.createTHead().insertRow();
  for (const title of ["候選", "搜尋 m/z", data.isFixed ? "固定參考 m/z" : "參考中位數 m/z", "可能的背景物", "離子形式"])
    head.append(element("th", title));
  const body = table.createTBody();
  for (const [i, ref] of data.references.entries()) {
    const row = body.insertRow();
    row.append(element("th", i >= data.primary_count ? "補充 · 未指認" : ref.candidate?.label ?? "未指認"),
      element("td", ref.center.toFixed(5), "num"), element("td", ref.baseline.toFixed(8), "num"),
      element("td", ref.candidate?.name ?? "—"), element("td", ref.candidate?.ion ?? "—"));
  }
  scroll.append(table);
  details.append(scroll);
  return details;
}

function evidenceTable(data, choose) {
  const ppmCell = (value) =>
    element("td", signed(value), isHigh(value) ? "num mr-high" : "num");
  const details = element("details");
  details.append(element("summary", "各區間的掃描、LC 讀值與離子偏差 (ppm)"));
  const scroll = element("div", undefined, "table-scroll");
  const table = element("table", undefined, "timeline-table");
  const header = table.createTHead().insertRow();
  for (const label of ["結束 RT (min)", "共同偏差 (ppm)", "提醒", "MS1 張數", "末張編號",
    "間隔 (s)", "泵壓 (psi)", "管柱溫度 (°C)"])
    header.append(element("th", label));
  if (data.peer) header.append(element("th", "對照針 (ppm)"));
  data.references.forEach((ref,i) => {
    const th = element("th", i >= data.primary_count ? "補充" : ref.candidate?.label ?? "未指認");
    th.append(element("br"), document.createTextNode(ref.center.toFixed(5)));
    header.append(th);
  });
  const body = table.createTBody();
  const times = data.windows.map((w, index) => {
    const row = body.insertRow();
    const time = element("button", minutes(w.end), "review-link");
    time.type = "button";
    time.tabIndex = -1;
    time.setAttribute("aria-label", "跳至 " + minutes(w.end) + " min");
    time.onclick = () => choose(index);
    time.onkeydown = (e) => {
      if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
      e.preventDefault();
      const next = index + (e.key === "ArrowUp" ? -1 : 1);
      if (!times[next]) return;
      choose(next);
      times[next].focus({preventScroll:true});
    };
    const cell = row.insertCell();
    cell.className = "num";
    cell.append(time);
    row.append(ppmCell(w.ppm));
    for (const value of [warningLabel(w), w.scan_count, w.last_scan ?? "—",
      fixed(w.interval_s, 2), fixed(w.pressure_psi, 0), fixed(w.temperature_c, 2)])
      row.append(element("td", value, "num"));
    if (data.peer) row.append(ppmCell(data.peer.windows[index]?.ppm));
    row.append(...w.ions.map(ppmCell));
    return time;
  });
  scroll.append(table);
  details.append(scroll);
  let current;
  function reveal() {
    if (!details.open) return;
    const box = body.rows[current].getBoundingClientRect();
    const top = header.cells[0].getBoundingClientRect().bottom;
    const bottom = scroll.getBoundingClientRect().bottom;
    if (box.top < top || box.bottom > bottom)
      scroll.scrollTop += (box.top + box.bottom - top - bottom) / 2;
  }
  details.ontoggle = () => {
    if (details.open) {
      reveal();
      scroll.scrollIntoView({block:"nearest"});
    }
  };
  function select(index) {
    if (current === index) return;
    if (current != null) {
      times[current].tabIndex = -1;
      body.rows[current].removeAttribute("aria-current");
    }
    current = index;
    times[index].tabIndex = 0;
    body.rows[index].setAttribute("aria-current", "time");
    reveal();
  }
  return {details, select};
}

const active = new WeakMap();

function fixedView(raw, pinned) {
  const peer = pinned && pinned.raw_file !== raw.raw_file ? pinned : null;
  return {
    ...raw, isFixed:true, peer, references:raw.fixed_references,
    primary_count:raw.fixed_references.length,
    windows:raw.windows.map((w) => ({ ...w, ...w.fixed, supplemented:false })),
  };
}

function readingStatus(w, data) {
  if (!w.scan_count) return "此段無 MS1 掃描";
  if (w.ppm != null) return signed(w.ppm) + " ppm";
  const available = w.ions.filter((value) => value != null).length;
  if (!available) return "無可用參考訊號";
  if (available === 1) return "僅 1 個參考訊號";
  return data.isFixed ? "偏移不一致（相差 > " + data.agreement_ppm + " ppm）" : "偏移不一致";
}

export function renderReplay(host, raw) {
  const previous = active.get(host);
  const state = { pinned:previous?.pinned };
  previous?.release();
  active.set(host, state);
  function show(fixed, index) {
    state.release?.();
    state.fixed = fixed;
    const data = fixed ? fixedView(raw, state.pinned) : raw;
    const actions = element("div", undefined, "mr-modes");
    function control(label, handle, pressed, alternate) {
      const b = element("button", label);
      b.type = "button";
      if (pressed != null) b.setAttribute("aria-pressed", String(pressed));
      if (pressed === false) {
        const count = events(alternate).length;
        if (count) b.append(element("span", " · " + count + " 段持續偏移", "mr-other-alert"));
      }
      b.onclick = () => {
        handle();
        host.querySelector('.mr-modes [aria-pressed="true"]')?.focus({preventScroll:true});
      };
      actions.append(b);
    }
    control("方法參考", () => show(false, state.index), !fixed, raw.windows);
    control("跨批次固定參考", () => show(true, state.index), fixed, raw.windows.map(w => w.fixed));
    if (fixed) {
      if (!state.pinned) {
        control("設為對照針", () => {
          state.pinned = {
            name:raw.name, raw_file:raw.raw_file,
            windows:data.windows.map(({end, ppm}) => ({end, ppm})),
          };
          show(true, state.index);
        });
      } else {
        control("清除對照", () => {
          state.pinned = null;
          show(true, state.index);
        });
      }
    }
    state.release = renderView(host, data, actions, state, index);
  }
  show(!!state.pinned && previous.fixed, state.pinned ? previous.index : null);
}

function renderView(host, data, actions, state, index) {
  const {windows, panel, name, alert_ppm: limit, window_seconds: seconds} = data;
  const groups = events(windows);
  const ready = windows.filter((w) => w.ppm != null).length;
  const heading = element("div", undefined, "mr-heading");
  const currentFile = element("strong", name);
  currentFile.title = data.raw_file;
  heading.append(currentFile, actions);
  const description = data.isFixed
    ? "D5 ＋ m/z 252.1099 · 共用固定值，兩者相差 ≤ " + data.agreement_ppm + " ppm 才取平均"
    : "參考組 · " + panel;
  const scope = element("div", description, "subtle");
  const comparison = element("div", undefined, "mr-comparison");
  if (data.peer) {
    const overlap = windows.filter((w, i) => w.ppm != null && data.peer.windows[i]?.ppm != null).length;
    scope.append(element("strong", "　同 RT 可比較 " + overlap + " / " + windows.length + " 個區間"));
    comparison.title = data.peer.raw_file;
  }
  const summary = element("div", undefined, "mr-summary");
  const finding = !ready ? "無法判讀" : groups.length ? groups.length + " 段持續偏移" : "可判讀區間未見持續偏移";
  summary.dataset.attention = String(!!groups.length);
  const jumps = element("div", undefined, "mr-jumps");
  jumps.append(element("strong", finding));
  summary.append(jumps, element("span",
    "可判讀 " + ready + " / " + windows.length + " 個區間（" +
    (100 * ready / windows.length).toFixed(1) + "%）"));
  const label = element("div", undefined, "mr-heading");
  const legend = element("div", undefined, "mr-legend");
  legend.append(element("span", "|偏差| ≥ " + warningPpm + " ppm", "mr-key-high"),
    element("span", "±" + limit + " ppm", "mr-key-limit"),
    element("span", "持續偏移", "mr-key-alert"),
    element("span", "無法判讀", "mr-key-missing"));
  label.append(element("strong", "共同偏差 (ppm) · RT (min)"), legend);
  if (data.peer) legend.append(element("span", "對照針", "mr-key-peer"));
  const svg = svgNode("svg", {class:"mr-plot", role:"img", "aria-label":"共同偏差隨 RT 的變化"});
  const seek = element("input");
  seek.type = "range";
  seek.min = 0;
  seek.max = windows.length - 1;
  seek.setAttribute("aria-label", "回放時間");
  const play = element("button", "播放");
  play.type = "button";
  const row = element("div", undefined, "mr-controls");
  const reading = element("div", undefined, "mr-reading");
  row.append(play, reading);
  const flagged = windows.flatMap((w,i) => ionWarning(w) ? [i] : []);
  if (flagged.length) {
    const field = element("label", undefined, "mr-ion-jump");
    const menu = element("select");
    menu.setAttribute("aria-label", "跳至個別離子警示");
    menu.add(new Option("個別離子警示 · " + flagged.length + " 處", ""));
    menu.options[0].disabled = true;
    for (const i of flagged) menu.add(new Option(minutes(windows[i].end) + " min", i));
    menu.onchange = () => choose(Number(menu.value));
    menu.onblur = () => { menu.value = ""; };
    field.append(menu);
    legend.append(field);
  }
  const instrument = element("div", undefined, "mr-instrument");
  instrument.setAttribute("role", "group");
  instrument.setAttribute("aria-label", "區間儀器讀值");
  const ions = element("div", undefined, "mr-ions");
  const evidence = evidenceTable(data, choose);
  const longest = groups.reduce((a,b) => !a || b.end-b.start > a.end-a.start ? b : a, null);
  let selected = index == null
    ? longest?.start ?? Math.max(0,windows.findIndex((w)=>w.ppm!=null))
    : Math.min(index, windows.length - 1);
  let timer, graph;
  function stop() {
    clearInterval(timer);
    timer = undefined;
    play.textContent = "播放";
  }
  function display(index, preview = false) {
    const w = windows[index];
    seek.value = index;
    graph?.highlight(index);
    const status = readingStatus(w, data);
    const notice = warningLabel(w);
    seek.setAttribute("aria-valuetext", [minutes(w.end) + " 分鐘", status, notice].filter(Boolean).join("，"));
    if (!preview) {
      state.index = index;
      evidence.select(index);
      groups.forEach(({start,end}, i) => {
        if (index >= start && index <= end) jumpButtons[i].setAttribute("aria-current", "time");
        else jumpButtons[i].removeAttribute("aria-current");
      });
    }
    const current = element("strong", "RT " + minutes(w.end) + " min　");
    current.append(element("span", status, isHigh(w.ppm) ? "mr-high" : ""));
    reading.replaceChildren(current);
    if (w.ppm == null) reading.append(element("span", "無法判讀"));
    if (notice) reading.append(element("span", notice, ionWarning(w) ? "mr-ion-notice" : ""));
    reading.dataset.attention = String(w.alert);
    if (w.supplemented) reading.append(element("span", "已搜尋探索性補充候選", "subtle"));
    reading.append(element("span", "前 " + seconds + " 秒 · 間隔與 LC 讀值取中位數", "subtle mr-scope"));
    if (data.peer) {
      const other = data.peer.windows[index]?.ppm;
      const value = other == null ? "無法判讀" : signed(other) + " ppm";
      comparison.replaceChildren(element("span", "對照針 · " + data.peer.name),
        element("strong", value, isHigh(other) ? "mr-high" : ""));
      if (other != null && w.ppm != null) {
        const delta = w.ppm - other;
        comparison.append(element("span", "本針 − 對照　" + signed(delta) + " ppm", isHigh(delta) ? "mr-high" : ""));
      }
    }
    instrumentReadings(instrument, w, data.gradient);
    ions.replaceChildren();
    w.ions.forEach((value, i) => {
      if (!w.supplemented && i >= data.primary_count) return;
      const ref = data.references[i];
      const extra = i >= data.primary_count;
      const cell = element("div", undefined, extra ? "mr-extra" : "");
      cell.classList.toggle("mr-high", isHigh(value));
      cell.append(element("span", extra ? "補充 · 未指認" : ref.candidate?.label ?? "未指認", "mr-ion-label"),
        element("span", "m/z " + ref.center.toFixed(5), "subtle"),
        element("strong", value == null ? "—" : signed(value) + " ppm"));
      ions.append(cell);
    });
  }
  function choose(index) {
    stop();
    display(selected = index);
  }
  const jumpButtons = groups.map((group) => {
    const b = element("button", minutes(windows[group.start].end));
    b.type = "button";
    b.onclick = () => choose(group.start);
    return b;
  });
  if (groups.length) jumps.append(element("span", "跳至 (min)"), ...jumpButtons);
  play.onclick = () => {
    if (timer) return stop();
    if (selected === windows.length - 1) display(selected = 0);
    play.textContent = "暫停";
    timer = setInterval(() => {
      if (!host.getClientRects().length || selected === windows.length - 1) return stop();
      display(++selected);
    }, 500);
  };
  seek.oninput = () => choose(Number(seek.value));
  svg.onpointermove = (e) => {
    if (!timer && graph && e.pointerType !== "touch") display(graph.nearest(e), true);
  };
  svg.onpointerleave = () => display(selected);
  svg.onclick = (e) => { if (graph) choose(graph.nearest(e)); };
  const note = element("p", "連續兩段同向達 ±" + limit + " ppm 才算持續偏移。" +
    (flagged.length ? "▼ 個別離子達 " + warningPpm + " ppm，共同偏差未達或無法判讀。" : "") +
    "— 表示缺值。相對偏差無法判定整機合格。", "subtle");
  host.classList.add("ms-replay");
  host.hidden = false;
  if (data.isFixed && state.pinned && !data.peer)
    scope.append(element("strong", "　已設為對照針，請讀取另一針 RAW。"));
  host.replaceChildren(heading, scope, summary, label, svg, seek, row,
    ...(data.peer ? [comparison] : []), instrument, referenceNames(data), ions, note, evidence.details);
  ions.classList.toggle("mr-pair", !!data.isFixed);
  const resize = new ResizeObserver(() => { graph = plot(svg, seek, data, flagged, selected); });
  resize.observe(svg);
  display(selected);
  return () => { resize.disconnect(); stop(); };
}
