import { el as element } from "./analysis_ui.js";

const minutes = (seconds) => (seconds / 60).toFixed(2);
const warningPpm = 10;
const isHigh = (ppm) => ppm != null && Math.abs(ppm) >= warningPpm;
function signed(n) {
  if (n == null) return "—";
  const digits = !isHigh(n) && isHigh(Number(n.toFixed(2))) ? 3 : 2;
  return (n > 0 ? "+" : "") + n.toFixed(digits);
}
const warningLabel = (w) => w.alert ? "持續偏移" : isHigh(w.ppm) ? "單點警示" : "";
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

function plot(svg, data, index) {
  const { windows, alert_ppm: limit } = data;
  const width = svg.clientWidth;
  if (!width) return;
  const height = svg.clientHeight;
  const pad = 38, top = 20, bottom = height - 33;
  const span = width - pad - 16;
  const last = Math.ceil(windows.at(-1).end / 60) * 60;
  const x = (sec) => pad + span * sec / last;
  const extent = Math.max(10, ...windows.map((w) => Math.abs(w.ppm ?? 0)));
  const max = Math.ceil(extent / 10) * 10;
  const min = windows.some((w) => w.ppm < -10) ? -max : -10;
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
  const warnings = [];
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
  return {highlight, nearest: (clientX) => {
    const pos = (clientX - svg.getBoundingClientRect().left - pad) / span;
    return Math.max(0, Math.min(windows.length - 1, Math.round(pos * last / data.window_seconds) - 1));
  }};
}

function evidenceTable(data) {
  const ppmCell = (value) =>
    element("td", signed(value), isHigh(value) ? "num mr-high" : "num");
  const details = element("details");
  details.append(element("summary", "各區間的掃描、LC 讀值與離子偏差"));
  const scroll = element("div", undefined, "table-scroll");
  const table = element("table", undefined, "timeline-table");
  const header = table.createTHead().insertRow();
  for (const label of ["結束 RT (min)", "偏差 (ppm)", "提醒", "MS1 張數", "末張編號",
    "間隔 (s)", "泵壓 (psi)", "管柱溫度 (°C)", ...data.references.map((v,i) =>
    (i >= data.primary_count ? "補 " : "") + v.toFixed(5))])
    header.append(element("th", label));
  const body = table.createTBody();
  for (const w of data.windows) {
    const row = body.insertRow();
    row.append(element("td", minutes(w.end), "num"), ppmCell(w.ppm));
    for (const value of [warningLabel(w), w.scan_count, w.last_scan ?? "—",
      fixed(w.interval_s, 2), fixed(w.pressure_psi, 0), fixed(w.temperature_c, 2)])
      row.append(element("td", value, "num"));
    row.append(...w.ions.map(ppmCell));
  }
  scroll.append(table);
  details.append(scroll);
  return details;
}

const active = new WeakMap();

export function renderReplay(host, data) {
  active.get(host)?.();
  const {windows, panel, name, alert_ppm: limit, window_seconds: seconds} = data;
  const groups = events(windows);
  const ready = windows.filter((w) => w.ppm != null).length;
  const heading = element("div", undefined, "mr-heading");
  heading.append(element("strong", name), element("span", "參考組 · " + panel, "subtle"));
  const summary = element("div", undefined, "mr-summary");
  const finding = !ready ? "無法判讀" : groups.length ? groups.length + " 段持續偏移" : "可判讀區間未見持續偏移";
  summary.dataset.attention = String(!!groups.length);
  summary.append(element("strong", finding), element("span",
    "可判讀 " + ready + " / " + windows.length + " 個區間（" +
    (100 * ready / windows.length).toFixed(1) + "%）"));
  const label = element("div", undefined, "mr-heading");
  label.append(element("strong", "相對參考組的質量偏差 (ppm)"),
    element("span", "RT (min) · 紅色 |偏差| ≥ " + warningPpm +
      " ppm · 橙底 持續偏移 · 灰底 無法判讀", "subtle"));
  const svg = svgNode("svg", {class:"mr-plot", role:"img", "aria-label":"質量偏差隨 RT 的變化"});
  const seek = element("input");
  seek.type = "range";
  seek.min = 0;
  seek.max = windows.length - 1;
  seek.setAttribute("aria-label", "回放時間");
  const play = element("button", "播放");
  play.type = "button";
  const row = element("div", undefined, "mr-controls");
  row.append(play, seek);
  const reading = element("div", undefined, "mr-reading");
  const instrument = element("div", undefined, "mr-instrument");
  instrument.setAttribute("role", "group");
  instrument.setAttribute("aria-label", "區間儀器讀值");
  const ions = element("div", undefined, "mr-ions");
  const jumps = element("div", undefined, "mr-jumps");
  const longest = groups.reduce((a,b) => !a || b.end-b.start > a.end-a.start ? b : a, null);
  let selected = longest?.start ?? Math.max(0,windows.findIndex((w)=>w.ppm!=null));
  let timer, graph;
  function stop() {
    clearInterval(timer);
    timer = undefined;
    play.textContent = "播放";
  }
  function display(index) {
    const w = windows[index];
    seek.value = index;
    seek.setAttribute("aria-valuetext", minutes(w.end) + " 分鐘");
    graph?.highlight(index);
    const status = !w.scan_count ? "此段無 MS1 掃描" :
      w.ppm == null ? "參考不足或不一致" : signed(w.ppm) + " ppm";
    const current = element("strong", "RT " + minutes(w.end) + " min　");
    current.append(element("span", status, isHigh(w.ppm) ? "mr-high" : ""));
    reading.replaceChildren(current, element("span",
      warningLabel(w) || (w.ppm == null ? "無法判讀" : "未觸發持續偏移提醒")));
    reading.dataset.attention = String(w.alert);
    if (w.supplemented) reading.append(element("span", "已搜尋探索性補充候選", "subtle"));
    reading.append(element("span", "前 " + seconds + " 秒 · 間隔與 LC 讀值取中位數", "subtle mr-scope"));
    instrumentReadings(instrument, w, data.gradient);
    ions.replaceChildren();
    w.ions.forEach((value, i) => {
      if (!w.supplemented && i >= data.primary_count) return;
      const cell = element("div");
      cell.classList.toggle("mr-high", isHigh(value));
      cell.append(element("span", (i >= data.primary_count ? "補 " : "") + "m/z " +
        data.references[i].toFixed(5), "subtle"), element("strong", signed(value)));
      ions.append(cell);
    });
  }
  function choose(index) {
    stop();
    display(selected = index);
  }
  if (groups.length) jumps.append(element("span", "跳至持續偏移 (min)", "subtle"));
  for (const group of groups) {
    const b = element("button", minutes(windows[group.start].end));
    b.type = "button";
    b.onclick = () => choose(group.start);
    jumps.append(b);
  }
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
    if (!timer && graph && e.pointerType !== "touch") display(graph.nearest(e.clientX));
  };
  svg.onpointerleave = () => display(selected);
  svg.onclick = (e) => { if (graph) choose(graph.nearest(e.clientX)); };
  const note = element("p", "每 " + seconds + " 秒彙整一次。連續兩段同向達 ±" + limit +
    " ppm（虛線）列為持續偏移。— 表示缺值。只反映相對偏移，無法判定整機合格。", "subtle");
  host.classList.add("ms-replay");
  host.hidden = false;
  host.replaceChildren(heading, summary, reading, instrument, label, svg, row, ions);
  if (groups.length) host.append(jumps);
  host.append(note, evidenceTable(data));
  const resize = new ResizeObserver(() => { graph = plot(svg, data, selected); });
  resize.observe(svg);
  active.set(host, () => { resize.disconnect(); stop(); });
  display(selected);
}
