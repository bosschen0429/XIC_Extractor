import { button, el as element, scrollTable, svgNode, ui } from "./analysis_ui.js";

export const plotGutter = () =>
  8.5 * parseFloat(getComputedStyle(document.documentElement).fontSize);
const minutes = (seconds) => (seconds / 60).toFixed(2);
const fontSize = () => 0.75 * parseFloat(getComputedStyle(document.documentElement).fontSize);
function judge({ alert_ppm: limit }) {
  const isHigh = (ppm) => ppm != null && Math.abs(ppm) >= limit;
  const ionWarning = (w) => !isHigh(w.ppm) && w.ions.some(isHigh);
  const signed = (n) => {
    if (n == null) return "—";
    const digits = !isHigh(n) && isHigh(Number(n.toFixed(2))) ? 3 : 2;
    return (n > 0 ? "+" : "") + n.toFixed(digits);
  };
  const warningLabel = (w) => {
    const common = w.alert ? "持續偏移" : isHigh(w.ppm) ? "單點警示" : "";
    return [common, ionWarning(w) && "個別離子警示"].filter(Boolean).join("、");
  };
  const readingStatus = (w) => {
    if (!w.scan_count) return "此區間無 MS1 掃描";
    if (w.ppm != null) return signed(w.ppm);
    if (w.waste) return "轉至廢液";
    const available = w.ions.filter((value) => value != null).length;
    if (!available) return "無可用參考訊號";
    if (available === 1) return "僅 1 個參考訊號";
    return "偏移不一致";
  };
  return { isHigh, ionWarning, signed, warningLabel, readingStatus };
}
const ionName = (ref) => ref.candidate?.label ?? ref.center.toFixed(3);
const refLabel = (data, i, extra = "補充 · 未指認") =>
  i >= data.primary_count ? extra : data.references[i].candidate?.label ?? "未指認";

function scheduledPercent(gradient, rt) {
  const i = gradient.findIndex(([time]) => time >= rt);
  if (i <= 0) return null;
  const [start, from] = gradient[i-1], [end, to] = gradient[i];
  return from + (to - from) * (end > start ? (rt - start) / (end - start) : 1);
}

function readout(track, name, unit, ...values) {
  const box = element("div", undefined, "mr-readout"), title = element("span", name, "mr-title");
  if (unit) title.append(element("span", ` (${unit})`));
  box.style.top = `var(--mr-${track})`;
  box.append(title, ...values);
  return box;
}

function instrumentReadings(host, data) {
  const pressure = element("span"), percent = element("span"), count = element("span");
  host.replaceChildren(
    ...(pressuresOf(data.windows).length ? [readout("pressure", "泵壓", "psi", pressure)] : []),
    ...(hasGradient(data) ? [readout("gradient", "梯度", "%B", percent)] : []),
    ...(hasGaps(data) ? [readout("scans", "MS1", "張", count)] : []),
  );
  return (w) => {
    pressure.textContent = ui.fmt(w.pressure_psi, 0);
    percent.textContent = ui.fmt(scheduledPercent(data.gradient, w.end / 60), 1);
    count.textContent = w.scan_count;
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

const pressuresOf = (windows) => windows.flatMap((w) => w.pressure_psi ?? []);
const hasGradient = (data) => data.gradient.length > 1;
const hasGaps = (data) => data.windows.some((w) => !w.scan_count);

function plot(svg, data, flagged, index) {
  const { windows, alert_ppm: limit } = data;
  const { isHigh } = judge(data);
  const width = svg.clientWidth;
  if (!width) return;
  const pad = plotGutter(), right = 8, top = 20, row = 44, apart = 52;
  const bottom = top + 200;
  const pressures = pressuresOf(windows);
  const rows = { ppm: top };
  let base = bottom;
  for (const [track, shown] of [
    ["pressure", pressures.length], ["gradient", hasGradient(data)], ["scans", hasGaps(data)],
  ]) {
    if (!shown) continue;
    rows[track] = base + apart;
    base = rows[track] + row;
  }
  rows.time = base + 24;
  const height = base + 53;
  const span = width - pad - right;
  svg.setAttribute("height", height);
  for (const [track, at] of Object.entries(rows))
    svg.parentElement.style.setProperty(`--mr-${track}`, at + "px");
  const last = Math.ceil(windows.at(-1).end / 60) * 60;
  const x = (sec) => pad + span * sec / last;
  const max = Math.ceil(Math.max(10, ...windows.map((w) => w.ppm ?? 0)) / 10) * 10;
  const lowest = Math.min(...windows.map((w) => w.ppm ?? 0));
  const min = lowest < -5 ? Math.floor(lowest / 10) * 10 : -5;
  const y = (v) => top + (bottom - top) * (max - v) / (max - min);
  const marks = [];
  const line = (a, b, c, d, cls) =>
    svgNode("line", {x1:a, y1:b, x2:c, y2:d, class:cls});
  svg.setAttribute("viewBox", "0 0 " + width + " " + height);
  const interval = [60, 120, 300, 600, 900, 1200, 1800]
    .find((sec) => last / sec <= (width < 540 ? 4 : 6)) ?? 3600;
  for (let sec = 0; sec <= last; sec += interval)
    for (const [track, at] of Object.entries(rows))
      if (track !== "time")
        marks.push(line(x(sec), at, x(sec), track === "ppm" ? bottom : at + row, "mr-line"));
  const bands = { "mr-alert": "持續偏移", "mr-waste": "廢液", "mr-missing": "無法判讀" };
  const bandClass = (w) => w?.alert ? "mr-alert" : w?.waste ? "mr-waste" : w?.ppm === null ? "mr-missing" : "";
  const widest = {};
  let from = 0;
  windows.forEach((w, i) => {
    const kind = bandClass(w);
    if (kind === bandClass(windows[i + 1])) return;
    const left = x(windows[from].end - data.window_seconds);
    from = i + 1;
    if (!kind) return;
    const band = svgNode("rect", {
      x: left, y: top, width: x(w.end) - left, height: bottom - top, class: kind,
    });
    band.append(svgNode("title", {}, bands[kind]));
    marks.push(band);
    const size = x(w.end) - left;
    if (size > (widest[kind]?.size ?? 0))
      widest[kind] = { size, middle: left + size / 2, below: w.alert && w.ppm < 0 };
  });
  const label = (px, py, value, anchor = "start") =>
    svgNode("text", {x:px, y:py, "text-anchor":anchor}, value);
  const em = fontSize();
  const rules = [max, limit, 0, -limit, min].filter((v, i, all) => v >= min && v !== all[i - 1]);
  const [upper, lower] = rules.slice(1)
    .map((v, i) => [rules[i], v])
    .reduce((a, b) => (b[0] - b[1] > a[0] - a[1] ? b : a));
  for (const [kind, name] of Object.entries(bands)) {
    const band = widest[kind];
    if (!band) continue;
    const [over, under] = kind !== "mr-alert" ? [upper, lower] : band.below ? [0, -limit] : [limit, 0];
    const length = name.length * em, across = band.size >= length + 4;
    if (!across && (band.size < em + 8 || y(under) - y(over) < length + 4)) continue;
    marks.push(svgNode("text", {
      x: band.middle, y: (y(over) + y(under)) / 2,
      class: `${kind}-name${across ? "" : " mr-down"}`,
      "text-anchor": "middle", "dominant-baseline": "central",
    }, name));
  }
  const tick = (at, value) => marks.push(label(pad - 7, at + 4, value, "end"));
  for (let v = max; v >= min; v -= 10) {
    marks.push(line(pad, y(v), x(last), y(v),
      v === 0 ? "mr-zero" : Math.abs(v) === limit ? "mr-threshold" : "mr-line"));
    tick(y(v), (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v));
  }
  for (let sec = 0; sec <= last; sec += interval)
    marks.push(label(x(sec), base + 28, sec / 60, "middle"));
  const trace = (read, py) => windows.reduce((d, w, i) => {
    const value = read(w);
    if (value == null) return d;
    const joined = i && read(windows[i-1]) != null;
    return d + (joined ? "L" : "M") + x(w.end) + " " + py(value) + (joined ? "" : "h0");
  }, "");
  const low = Math.min(...pressures), high = Math.max(...pressures);
  const level = (track, v, min, max) =>
    rows[track] + row * (max > min ? (max - v) / (max - min) : 0.5);
  const scale = (track, min, max) => {
    for (const v of max > min ? [max, min] : [min]) tick(level(track, v, min, max), ui.fmt(v, 0));
    for (const at of [rows[track], rows[track] + row])
      marks.push(line(pad, at, x(last), at, "mr-line"));
  };
  const schedule = data.gradient.filter(([rt]) => rt * 60 <= last);
  if (schedule.length < data.gradient.length)
    schedule.push([last / 60, scheduledPercent(data.gradient, last / 60)]);
  if (rows.gradient) {
    scale("gradient", 0, 100);
    marks.push(svgNode("path", {
      d:schedule.map(([rt, b], i) => (i ? "L" : "M") + x(rt * 60) + " " + level("gradient", b, 0, 100)).join(""),
      class:"mr-gradient",
    }));
  }
  if (rows.pressure) {
    scale("pressure", low, high);
    marks.push(svgNode("path", {
      d:trace((w) => w.pressure_psi, (v) => level("pressure", v, low, high)), class:"mr-trace",
    }));
  }
  if (rows.scans) {
    const most = Math.max(1, ...windows.map((w) => w.scan_count));
    scale("scans", 0, most);
    marks.push(svgNode("path", {
      d:windows.reduce((d, w) => d + "V" + level("scans", w.scan_count, 0, most) + "H" + x(w.end),
        "M" + x(windows[0].end - data.window_seconds) + " " + base) + "V" + base + "Z",
      class:"mr-scans",
    }));
  }
  let path = "";
  const flags = [];
  for (const i of flagged) {
    const at = x(windows[i].end), last = flags.at(-1);
    const [ppm, ref] = windows[i].ions
      .map((value, k) => [value ?? 0, data.references[k]])
      .reduce((a, b) => (Math.abs(b[0]) > Math.abs(a[0]) ? b : a));
    if (last && at - last.at < 12) {
      if (Math.abs(ppm) > Math.abs(last.ppm)) Object.assign(last, { i, ppm, ref });
    } else flags.push({ i, at, ppm, ref });
  }
  const warnings = flags.map((flag) => {
    const mark = svgNode("path", {d:"M" + flag.at + " " + (top-3) + "l-5 -9h10Z", class:"mr-ion-flag"});
    mark.append(svgNode("title", {}, "個別離子警示"));
    return mark;
  });
  const names = flags.map(({ at, ppm, ref }) => svgNode("text", {
    x: at + 8, y: top - 4, class: "mr-ion-name",
  }, `${ionName(ref)} ${ppm > 0 ? "+" : "−"}${Math.abs(ppm).toFixed(0)}`));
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
  const cursor = svgNode("path", {class:"mr-cursor"});
  const dot = svgNode("circle", {r:4, class:"mr-point"});
  svg.replaceChildren(...marks, ...warnings, ...names, cursor, dot);
  let taken = pad - 8;
  names.forEach((node, k) => {
    const size = node.getComputedTextLength(), { at } = flags[k];
    const next = k + 1 < flags.length ? flags[k + 1].at - 8 : width;
    if (at + 8 + size <= next) taken = at + 8 + size;
    else if (at - 8 - size >= taken + 8) {
      node.setAttribute("x", at - 8 - size);
      taken = at + 5;
    } else {
      node.remove();
      taken = at + 5;
    }
  });
  function highlight(i) {
    const w = windows[i];
    cursor.setAttribute("d", "M" + x(w.end) + " " + top + "V" + base);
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
      for (const { i, at } of flags) {
        const dx = Math.abs(at - (clientX - rect.left));
        if (dx < distance) { closest = i; distance = dx; }
      }
      if (closest != null) return closest;
    }
    return Math.max(0, Math.min(windows.length - 1, Math.round(pos * last / data.window_seconds) - 1));
  }};
}

function referenceNames(data) {
  const { wrap, body } = scrollTable(["候選離子", "搜尋 m/z",
    "參考 m/z", "可能的背景物", "離子形式"], "mr-names");
  wrap.title = "僅依 MS1 質量與空白背景列出，未確認化合物身分";
  for (const [i, ref] of data.references.entries()) {
    const row = body.insertRow();
    row.append(element("th", refLabel(data, i)),
      element("td", ref.center.toFixed(5), "num"), element("td", ref.baseline.toFixed(8), "num"),
      element("td", ref.candidate?.name ?? "—"), element("td", ref.candidate?.ion ?? "—"));
  }
  return wrap;
}

function evidenceTable(data, choose) {
  const { isHigh, signed, warningLabel } = judge(data);
  const ppmCell = (value) =>
    element("td", signed(value), isHigh(value) ? "num mr-high" : "num");
  const { wrap: scroll, head: header, body } = scrollTable(["結束 RT (min)", "共同偏移 (ppm)",
    "提醒", "MS1 張數", "末張編號", "間隔 (s)", "泵壓 (psi)", "管柱溫度 (°C)"]);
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
    row.append(...w.ions.map(ppmCell));
    return time;
  });
  let current;
  function reveal() {
    if (current == null || !scroll.checkVisibility()) return;
    const box = body.rows[current].getBoundingClientRect();
    const top = header.cells[0].getBoundingClientRect().bottom;
    const bottom = scroll.getBoundingClientRect().bottom;
    if (box.top < top || box.bottom > bottom)
      scroll.scrollTop += (box.top + box.bottom - top - bottom) / 2;
  }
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
  return {table: scroll, reveal, select};
}

const cleanup = new WeakMap();

export function renderReplay(host, numbers, data) {
  cleanup.get(host)?.();
  cleanup.set(host, renderView(host, numbers, data));
}

function renderView(host, numbers, data) {
  const {windows, panel} = data;
  const { isHigh, ionWarning, signed, warningLabel, readingStatus } = judge(data);
  const groups = events(windows);
  const temperatures = windows.flatMap((w) => w.temperature_c ?? []);
  const coolest = ui.fmt(Math.min(...temperatures), 2), warmest = ui.fmt(Math.max(...temperatures), 2);
  const context = element("p", [panel, ...(temperatures.length
    ? ["管柱 " + (coolest === warmest ? "" : coolest + "–") + warmest + " °C"] : [])].join(" · "), "subtle");
  const svg = svgNode("svg", {class:"mr-plot", role:"img", "aria-label":"共同偏移隨 RT 的變化"});
  const seek = element("input");
  seek.type = "range";
  seek.min = 0;
  seek.max = windows.length - 1;
  seek.setAttribute("aria-label", "回放時間");
  const status = element("strong"), time = element("span"), ionNote = element("span", undefined, "mr-ion-note");
  const reading = readout("ppm", "質量偏移", "ppm", status, ionNote);
  reading.classList.add("mr-reading");
  function read(w) {
    time.textContent = minutes(w.end);
    status.textContent = readingStatus(w);
    status.classList.toggle("mr-high", isHigh(w.ppm));
    reading.dataset.attention = String(w.alert);
    const highIons = ionWarning(w)
      ? data.references.flatMap((ref, i) =>
          isHigh(w.ions[i]) && !(i >= data.primary_count && !w.supplemented)
            ? [`${ionName(ref)} ${signed(w.ions[i])}`]
            : [])
      : [];
    ionNote.textContent = highIons.length ? "▾ " + highIons.join("、") : "";
  }
  const flagged = windows.flatMap((w,i) => ionWarning(w) ? [i] : []);
  const instrument = element("div", undefined, "mr-instrument");
  instrument.setAttribute("role", "group");
  instrument.setAttribute("aria-label", "區間儀器讀值");
  const instruments = instrumentReadings(instrument, data);
  const ions = element("table", undefined, "mr-ions");
  const lines = ions.createTBody();
  const supplemented = windows.some((w) => w.supplemented);
  const cards = data.references.flatMap((ref, i) => {
    const extra = i >= data.primary_count;
    if (extra && !supplemented) return [];
    const cell = lines.insertRow(), value = element("td");
    const label = element("th", ionName(ref));
    label.title = "m/z " + ref.center.toFixed(5);
    cell.append(label, value);
    return [{cell, value, extra, i}];
  });
  const evidence = evidenceTable(data, choose);
  const longest = groups.reduce((a,b) => !a || b.end-b.start > a.end-a.start ? b : a, null);
  let selected = longest?.start ?? Math.max(0, windows.findIndex((w) => w.ppm != null && !w.waste));
  let graph, shown;
  function display(index, preview = false) {
    if (preview && index === shown) return;
    shown = preview ? index : undefined;
    const w = windows[index];
    seek.value = index;
    graph?.highlight(index);
    seek.setAttribute("aria-valuetext",
      [minutes(w.end) + " 分鐘", readingStatus(w) + (w.ppm == null ? "" : " ppm"), warningLabel(w)].filter(Boolean).join("，"));
    if (!preview) {
      evidence.select(index);
    }
    read(w);
    instruments(w);
    for (const {cell, value, extra, i} of cards) {
      const idle = extra && !w.supplemented;
      cell.classList.toggle("mr-idle", idle);
      cell.classList.toggle("mr-high", !idle && isHigh(w.ions[i]));
      value.textContent = idle ? "" : signed(w.ions[i]);
    }
  }
  function choose(index) {
    display(selected = index);
  }
  seek.oninput = () => choose(Number(seek.value));
  svg.onpointermove = (e) => {
    if (graph && e.pointerType !== "touch") display(graph.nearest(e), true);
  };
  svg.onpointerleave = () => display(selected);
  svg.onclick = (e) => { if (graph) choose(graph.nearest(e)); };
  for (const part of [host, numbers]) part.classList.add("ms-replay");
  host.hidden = false;
  const tracks = element("div", undefined, "mr-tracks");
  tracks.append(svg, seek, reading, instrument, readout("time", "RT", "min", time));
  host.replaceChildren(tracks);
  numbers.replaceChildren(context, ions, evidence.table, referenceNames(data));
  const resize = new ResizeObserver(() => {
    graph = plot(svg, data, flagged, selected);
    evidence.reveal();
  });
  resize.observe(svg);
  resize.observe(evidence.table);
  display(selected);
  return () => resize.disconnect();
}
