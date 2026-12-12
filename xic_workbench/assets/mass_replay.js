import { button, el as element, scrollTable, svgNode, ui } from "./analysis_ui.js";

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
const refLabel = (data, i, extra = "補充 · 未指認") =>
  i >= data.primary_count ? extra : data.references[i].candidate?.label ?? "未指認";

function instrumentReadings(host, windows, gradient) {
  const lc = element("div"), scans = element("div");
  const pressure = element("strong"), percent = element("span", undefined, "subtle");
  const count = element("strong"), interval = element("span", undefined, "subtle");
  if (windows.some((w) => w.pressure_psi != null)) lc.append(pressure);
  if (gradient.length > 1) lc.append(percent);
  scans.append(count, interval);
  host.replaceChildren(lc, scans);
  const blank = "\u00a0";
  return (w) => {
    pressure.textContent = w.pressure_psi == null ? blank : ui.fmt(w.pressure_psi, 0) + " psi";
    const i = gradient.findIndex(([rt]) => rt * 60 >= w.end);
    if (i > 0) {
      const [start, from] = gradient[i-1], [end, to] = gradient[i];
      const share = end > start ? (w.end / 60 - start) / (end - start) : 1;
      percent.textContent = "梯度 " + ui.fmt(from + (to - from) * share, 1) + " %B";
    } else percent.textContent = blank;
    count.textContent = w.scan_count + " 張";
    interval.textContent = w.interval_s == null ? blank : "間隔 " + ui.fmt(w.interval_s, 2) + " s";
  };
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

function plot(svg, seek, data, flagged, index, gutter) {
  const { windows, alert_ppm: limit } = data;
  const width = svg.clientWidth;
  if (!width) return;
  const height = svg.clientHeight;
  const wide = gutter > 0;
  const pad = wide ? gutter : 38, top = wide ? 20 : 38, base = height - 33;
  const title = wide ? [0, 4] : [pad, -12];
  const pressures = windows.flatMap((w) => w.pressure_psi ?? []);
  const hasLc = pressures.length || data.gradient.length > 1;
  const scanTop = base - 34, lcBottom = scanTop - 34, lcTop = lcBottom - 60;
  const bottom = (hasLc ? lcTop : scanTop) - 34;
  const span = width - pad * 2;
  svg.parentElement.style.setProperty("--mr-lc", lcTop + "px");
  svg.parentElement.style.setProperty("--mr-scans", scanTop + "px");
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
    marks.push(svgNode("text", {x:x(sec), y:base+21, "text-anchor":"middle"}, sec / 60));
  const label = (px, py, value, anchor = "start") =>
    svgNode("text", {x:px, y:py, "text-anchor":anchor}, value);
  const trace = (read, py) => windows.reduce((d, w, i) => {
    const value = read(w);
    if (value == null) return d;
    const joined = i && read(windows[i-1]) != null;
    return d + (joined ? "L" : "M") + x(w.end) + " " + py(value) + (joined ? "" : "h0");
  }, "");
  const low = Math.min(...pressures), high = Math.max(...pressures);
  const pressureKey = [label(title[0], lcTop + title[1], "泵壓 (psi)"),
    line(0, lcTop + title[1] - 4, 0, lcTop + title[1] - 4, "mr-trace")];
  const level = (v, min, max) => lcBottom - (lcBottom - lcTop) * (max > min ? (v - min) / (max - min) : 0.5);
  if (hasLc) marks.push(line(pad, lcBottom, x(last), lcBottom, "mr-line"));
  if (data.gradient.length > 1)
    marks.push(line(x(last) - 16, lcTop - 16, x(last), lcTop - 16, "mr-gradient"),
      label(x(last) - 22, lcTop - 12, "梯度 (%B)", "end"),
      label(x(last) + 7, lcTop + 4, 100), label(x(last) + 7, lcBottom + 4, 0), svgNode("path", {
      d:data.gradient.map(([rt, b], i) => (i ? "L" : "M") + x(rt * 60) + " " + level(b, 0, 100)).join(""),
      class:"mr-gradient",
    }));
  marks.push(label(title[0], wide ? top + 4 : 14, "共同偏移 (ppm)"));
  if (wide) marks.push(label(0, base + 21, "RT (min)"));
  if (pressures.length)
    marks.push(...pressureKey, label(pad - 7, lcTop + 4, Math.round(high), "end"),
      label(pad - 7, lcBottom + 4, Math.round(low), "end"),
      svgNode("path", {d:trace((w) => w.pressure_psi, (v) => level(v, low, high)), class:"mr-trace"}));
  const most = Math.max(1, ...windows.map((w) => w.scan_count));
  marks.push(label(title[0], scanTop + title[1], "MS1 (張 / " + data.window_seconds + " 秒)"),
    label(pad - 7, scanTop + 4, most, "end"),
    svgNode("path", {
      d:windows.reduce((d, w) => d + "V" + (base - (base - scanTop) * w.scan_count / most) + "H" + x(w.end),
        "M" + x(windows[0].end - data.window_seconds) + " " + base) + "V" + base + "Z",
      class:"mr-scans",
    }), line(pad, base, x(last), base, "mr-line"));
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
  const cursor = line(0, top, 0, base, "mr-cursor");
  const dot = svgNode("circle", {r:5, class:"mr-point"});
  svg.replaceChildren(...marks, ...warnings, cursor, dot);
  const sample = title[0] + pressureKey[0].getComputedTextLength() + 6;
  pressureKey[1].setAttribute("x1", sample);
  pressureKey[1].setAttribute("x2", sample + 16);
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
    : "僅依 MS1 質量與空白背景列出可能例子，未確認化合物身分。偏移以參考組實測中位數為準。";
  details.append(element("summary", data.isFixed ? "固定參考值與候選身分" : "常見背景候選與離子形式"),
    element("p", note, "subtle"));
  const { wrap, body } = scrollTable(["候選", "搜尋 m/z",
    data.isFixed ? "固定參考 m/z" : "參考中位數 m/z", "可能的背景物", "離子形式"], "mr-names");
  for (const [i, ref] of data.references.entries()) {
    const row = body.insertRow();
    row.append(element("th", refLabel(data, i)),
      element("td", ref.center.toFixed(5), "num"), element("td", ref.baseline.toFixed(8), "num"),
      element("td", ref.candidate?.name ?? "—"), element("td", ref.candidate?.ion ?? "—"));
  }
  details.append(wrap);
  return details;
}

function evidenceTable(data, choose) {
  const ppmCell = (value) =>
    element("td", signed(value), isHigh(value) ? "num mr-high" : "num");
  const details = element("details");
  details.append(element("summary", "各區間的掃描、LC 讀值與離子偏移 (ppm)"));
  const { wrap: scroll, head: header, body } = scrollTable(["結束 RT (min)", "共同偏移 (ppm)",
    "提醒", "MS1 張數", "末張編號", "間隔 (s)", "泵壓 (psi)", "管柱溫度 (°C)",
    ...(data.peer ? ["對照針 (ppm)"] : [])]);
  data.references.forEach((ref, i) => {
    const th = element("th", refLabel(data, i, "補充"));
    th.append(element("br"), document.createTextNode(ref.center.toFixed(5)));
    header.append(th);
  });
  const times = data.windows.map((w, index) => {
    const row = body.insertRow();
    const time = button(minutes(w.end), () => choose(index), "review-link");
    time.tabIndex = -1;
    time.setAttribute("aria-label", "跳至 " + minutes(w.end) + " min");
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
      ui.fmt(w.interval_s, 2), ui.fmt(w.pressure_psi, 0), ui.fmt(w.temperature_c, 2)])
      row.append(element("td", value, "num"));
    if (data.peer) row.append(ppmCell(data.peer.windows[index]?.ppm));
    row.append(...w.ions.map(ppmCell));
    return time;
  });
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
  if (!w.scan_count) return "此區間無 MS1 掃描";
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
      const b = button(label, () => {
        handle();
        host.querySelector('.mr-modes [aria-pressed="true"]')?.focus({preventScroll:true});
      });
      if (pressed != null) b.setAttribute("aria-pressed", String(pressed));
      if (pressed === false) {
        const count = events(alternate).length;
        if (count) b.append(element("span", " · " + count + " 段持續偏移", "mr-other-alert"));
      }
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
  const {windows, panel, name, alert_ppm: limit} = data;
  const groups = events(windows);
  const ready = windows.filter((w) => w.ppm != null).length;
  const heading = element("div", undefined, "mr-heading");
  const currentFile = element("strong", name);
  currentFile.title = data.raw_file;
  const scope = element("span", data.isFixed
    ? "D5 ＋ m/z 252.1099 · 相差 ≤ " + data.agreement_ppm + " ppm 才取平均"
    : "參考組 " + panel, "subtle");
  const file = element("div", undefined, "status-title");
  file.append(currentFile, scope);
  heading.append(file, actions);
  const comparison = element("div", undefined, "mr-comparison");
  if (data.peer) {
    const overlap = windows.filter((w, i) => w.ppm != null && data.peer.windows[i]?.ppm != null).length;
    scope.append(element("strong", " · 同 RT 可比較 " + overlap + " / " + windows.length + " 個區間"));
    comparison.title = data.peer.raw_file;
  }
  const summary = element("div", undefined, "status-summary");
  const finding = !ready ? "無法判讀" : groups.length ? groups.length + " 段持續偏移" : "未見持續偏移";
  summary.dataset.attention = String(!!groups.length);
  const jumps = element("div", undefined, "mr-jumps");
  jumps.append(element("strong", finding));
  const temperatures = windows.flatMap((w) => w.temperature_c ?? []);
  const coolest = ui.fmt(Math.min(...temperatures), 2), warmest = ui.fmt(Math.max(...temperatures), 2);
  summary.append(jumps, element("span", "可判讀 " + ready + " / " + windows.length + " 區間" +
    (temperatures.length ? " · 管柱 " + (coolest === warmest ? "" : coolest + "–") + warmest + " °C" : "")));
  const legend = element("div", undefined, "status-legend");
  const peerHigh = data.peer?.windows.some((w) => isHigh(w.ppm));
  if (peerHigh || windows.some((w) => isHigh(w.ppm)))
    legend.append(element("span", "|偏移| ≥ " + warningPpm + " ppm", "mr-key-high"));
  legend.append(element("span", "持續偏移門檻 ±" + limit + " ppm", "key-limit"));
  if (groups.length) legend.append(element("span", "持續偏移 · 連續 2 區間同向", "mr-key-alert"));
  if (ready < windows.length) legend.append(element("span", "無法判讀", "mr-key-missing"));
  if (data.peer) legend.append(element("span", "對照針", "mr-key-peer"));
  const svg = svgNode("svg", {class:"mr-plot", role:"img", "aria-label":"共同偏移隨 RT 的變化"});
  const seek = element("input");
  seek.type = "range";
  seek.min = 0;
  seek.max = windows.length - 1;
  seek.setAttribute("aria-label", "回放時間");
  const reading = element("div", undefined, "mr-reading");
  const time = element("strong"), status = element("span"), unread = element("span");
  const notice = element("span"), added = element("span", undefined, "subtle");
  reading.append(time, status, unread, notice, added);
  function read(w) {
    time.textContent = "RT " + minutes(w.end) + " min";
    status.textContent = readingStatus(w, data);
    status.classList.toggle("mr-high", isHigh(w.ppm));
    unread.textContent = w.ppm == null ? "無法判讀" : "";
    notice.textContent = warningLabel(w);
    notice.classList.toggle("mr-ion-notice", ionWarning(w));
    added.textContent = w.supplemented ? "已搜尋探索性補充候選" : "";
    reading.dataset.attention = String(w.alert);
  }
  const layouts = new Map(windows.map((w, i) =>
    [[w.ppm == null && readingStatus(w, data), warningLabel(w), w.supplemented].join(), i]));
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
    jumps.append(field);
    legend.append(element("span", "個別離子警示", "mr-key-ion"));
  }
  const instrument = element("div", undefined, "mr-instrument");
  instrument.setAttribute("role", "group");
  instrument.setAttribute("aria-label", "區間儀器讀值");
  const instruments = instrumentReadings(instrument, windows, data.gradient);
  const ions = element("div", undefined, data.isFixed ? "mr-ions mr-pair" : "mr-ions");
  const supplemented = windows.some((w) => w.supplemented);
  const cards = data.references.flatMap((ref, i) => {
    const extra = i >= data.primary_count;
    if (extra && !supplemented) return [];
    const cell = element("div", undefined, extra ? "mr-extra" : ""), value = element("strong");
    cell.append(element("span", refLabel(data, i), "mr-ion-label"),
      element("span", "m/z " + ref.center.toFixed(5), "subtle"), value);
    ions.append(cell);
    return [{cell, value, extra, i}];
  });
  const peer = [element("span"), element("strong"), element("span")];
  if (data.peer) {
    peer[0].textContent = "對照針 · " + data.peer.name;
    comparison.append(...peer);
  }
  const evidence = evidenceTable(data, choose);
  const longest = groups.reduce((a,b) => !a || b.end-b.start > a.end-a.start ? b : a, null);
  let selected = index == null
    ? longest?.start ?? Math.max(0,windows.findIndex((w)=>w.ppm!=null))
    : Math.min(index, windows.length - 1);
  let graph, shown;
  function display(index, preview = false) {
    if (preview && index === shown) return;
    shown = preview ? index : undefined;
    const w = windows[index];
    seek.value = index;
    graph?.highlight(index);
    seek.setAttribute("aria-valuetext",
      [minutes(w.end) + " 分鐘", readingStatus(w, data), warningLabel(w)].filter(Boolean).join("，"));
    if (!preview) {
      state.index = index;
      evidence.select(index);
      groups.forEach(({start,end}, i) => {
        if (index >= start && index <= end) jumpButtons[i].setAttribute("aria-current", "time");
        else jumpButtons[i].removeAttribute("aria-current");
      });
    }
    read(w);
    if (data.peer) {
      const other = data.peer.windows[index]?.ppm;
      const delta = other != null && w.ppm != null ? w.ppm - other : null;
      peer[1].textContent = other == null ? "無法判讀" : signed(other) + " ppm";
      peer[1].classList.toggle("mr-high", isHigh(other));
      peer[2].textContent = delta == null ? "" : "本針 − 對照　" + signed(delta) + " ppm";
      peer[2].classList.toggle("mr-high", isHigh(delta));
    }
    instruments(w);
    for (const {cell, value, extra, i} of cards) {
      const idle = extra && !w.supplemented;
      cell.classList.toggle("mr-idle", idle);
      cell.classList.toggle("mr-high", !idle && isHigh(w.ions[i]));
      value.textContent = idle ? "未使用" : w.ions[i] == null ? "—" : signed(w.ions[i]) + " ppm";
    }
  }
  function choose(index) {
    display(selected = index);
  }
  const jumpButtons = groups.map((group) =>
    button(minutes(windows[group.start].end), () => choose(group.start)));
  if (groups.length) jumps.firstChild.after(element("span", "跳至 (min)"), ...jumpButtons);
  seek.oninput = () => choose(Number(seek.value));
  svg.onpointermove = (e) => {
    if (graph && e.pointerType !== "touch") display(graph.nearest(e), true);
  };
  svg.onpointerleave = () => display(selected);
  svg.onclick = (e) => { if (graph) choose(graph.nearest(e)); };
  host.classList.add("ms-replay");
  host.hidden = false;
  if (data.isFixed && state.pinned && !data.peer)
    scope.append(element("strong", " · 已設為對照針，請讀取另一針"));
  const tracks = element("div", undefined, "mr-tracks");
  tracks.append(svg, seek, reading, instrument);
  legend.append(element("span", "區間 = " + data.window_seconds + " 秒", "key-note"));
  const more = element("div", undefined, "status-more");
  more.append(referenceNames(data), evidence.details);
  host.replaceChildren(heading, summary, legend, tracks, ...(data.peer ? [comparison] : []), ions, more);
  const resize = new ResizeObserver(() => {
    const wide = svg.clientWidth >= 640;
    host.classList.toggle("mr-wide", wide);
    graph = plot(svg, seek, data, flagged, selected, wide ? instrument.offsetWidth + 12 : 0);
    reading.style.minHeight = "";
    if (!wide) {
      let tall = 0;
      for (const i of layouts.values()) {
        read(windows[i]);
        tall = Math.max(tall, reading.offsetHeight);
      }
      reading.style.minHeight = tall + "px";
    }
    display(selected);
  });
  resize.observe(svg);
  display(selected);
  return () => resize.disconnect();
}
