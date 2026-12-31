import { el, svgNode } from "./analysis_ui.js";

const fields = { gradient: "%B 梯度", flow_ul_min: "流速", duration_min: "時長" };
const available = (lc, key) => key === "duration_min" ? lc?.[key] > 0 : lc?.[key]?.length > 0;
const missing = lc => Object.keys(fields).filter(key => !available(lc, key));
const names = keys => keys.map(key => fields[key]).join("、");
const format = value => Number(value.toFixed(3));

function differences(a, b) {
  return Object.keys(fields).filter(key => available(a, key) && available(b, key)
    && JSON.stringify(a[key]) !== JSON.stringify(b[key]));
}

function description(lc) {
  const rates = lc.flow_ul_min.map(point => point[1]);
  const flow = rates.length > 1 ? Math.min(...rates) + "–" + Math.max(...rates) : rates[0];
  return [lc.duration_min ? lc.duration_min + " 分鐘" : "", rates.length ? flow + " µL/min" : ""]
    .filter(Boolean).join(" · ");
}

function overlay(pair, key) {
  const flow = key === "flow_ul_min";
  const unit = flow ? "µL/min" : "%B";
  const end = Math.max(...pair.map(lc => Math.max(lc.duration_min, lc[key].at(-1)[0])));
  const top = flow ? Math.max(...pair.flatMap(lc => lc[key].map(point => point[1]))) : 100;
  const plot = svgNode("svg", { viewBox: "0 0 660 148", role: "img", "aria-label": unit + " 方法排程比較" });
  const x = t => 62 + 544 * t / (end || 1);
  const y = v => 118 - 102 * v / (top || 1);
  for (const v of [0, top / 2, top]) {
    plot.append(svgNode("line", { x1: x(0), x2: x(end), y1: y(v), y2: y(v) }),
      svgNode("text", { x: 55, y: y(v) + 4, "text-anchor": "end" }, format(v)));
  }
  plot.append(svgNode("text", { x: 0, y: 11 }, unit),
    svgNode("text", { x: 622, y: 139 }, "min"));
  for (let i = 0; i <= 6; i++) {
    const t = end * i / 6;
    plot.append(svgNode("text", { x: x(t), y: 139, "text-anchor": "middle" }, format(t)));
  }
  pair.forEach((lc, i) => {
    const points = [...lc[key]];
    const [time, value] = points.at(-1);
    if (time < lc.duration_min) points.push([lc.duration_min, value]);
    const trace = svgNode("g", { class: "lc-line-" + i });
    trace.append(svgNode("polyline", { points: points.map(([t, v]) => x(t) + "," + y(v)).join(" ") }));
    for (const [t, v] of lc[key]) {
      const dot = svgNode("circle", { cx: x(t), cy: y(v), r: 3 });
      dot.append(svgNode("title", {}, t + " min · " + v + " " + unit));
      trace.append(dot);
    }
    plot.append(trace);
  });
  return plot;
}

function comparison(a, b, labels, changed) {
  const body = el("div", undefined, "lc-comparison");
  const legend = el("div", undefined, "lc-legend");
  [a, b].forEach((lc, i) => legend.append(el("span", labels[i] + " " + description(lc), "lc-line-" + i)));
  body.append(legend);
  for (const key of ["gradient", "flow_ul_min"]) {
    if (changed.includes(key) || (key === "gradient" && changed.includes("duration_min") &&
        a.gradient.length && b.gradient.length))
      body.append(overlay([a, b], key));
  }
  return body;
}

export function compareBlank(blank, reference) {
  const changed = differences(blank, reference);
  const absent = [...new Set([...missing(blank), ...missing(reference)])];
  const gap = absent.length ? "缺少" + names(absent) + "設定" : "";
  if (!changed.length) return gap
    ? el("div", "LC 方法無法完整比對，" + gap, "lc-check")
    : el("div", "LC 梯度、流速與時長一致　·　" + description(blank), "lc-check lc-match");
  const wrap = el("details", undefined, "lc-check lc-different");
  const time = changed.includes("duration_min") ? "，參考方法 " + reference.duration_min + " 分鐘" : "";
  const advice = changed.length === 1 && changed[0] === "gradient"
    ? "排除時段可能對不上，建議改用相同梯度的空白針" : "建議改用同時長、同梯度及同流速的空白針";
  wrap.append(el("summary", "LC " + names(changed) + "不同" + time + "　" + advice),
    comparison(blank, reference, ["空白針", "參考方法"], changed));
  if (gap) wrap.append(el("span", gap));
  return wrap;
}

function orders(rows) {
  const spans = [];
  for (const { order } of rows) {
    const last = spans.at(-1);
    if (last && last[1] + 1 === order) last[1] = order;
    else spans.push([order, order]);
  }
  return "第 " + spans.map(([a, b]) => a === b ? a : a + "–" + b).join("、") + " 針";
}

export function compareBatch(rows) {
  const groups = [], unknown = [], byRow = new Map();
  for (const row of rows) {
    if (missing(row.lc).length) {
      unknown.push(row);
      continue;
    }
    let group = groups.find(g => !differences(g.lc, row.lc).length);
    if (!group) {
      group = { lc: row.lc, rows: [], name: "第 " + (groups.length + 1) + " 組" };
      groups.push(group);
    }
    group.rows.push(row);
    byRow.set(row, group);
  }
  const label = row => {
    if (!byRow.has(row)) return " · LC 資料不足";
    return groups.length > 1 ? " · LC " + byRow.get(row).name : "";
  };
  const mixed = groups.length > 1;
  const partial = unknown.length > 0 && groups.length > 0;
  const summary = el(mixed || partial ? "details" : "div", undefined, "lc-check");
  if (!mixed && !partial) {
    if (!groups.length) summary.textContent = "LC 方法資料不足，無法比對";
    else {
      summary.textContent = (rows.length === 1 ? "LC 方法" : "全批 LC 梯度、流速與時長一致") +
        "　·　" + description(groups[0].lc);
      if (rows.length > 1) summary.classList.add("lc-match");
    }
    return { summary, label };
  }
  const [base, ...others] = groups.sort((a, b) => b.rows.length - a.rows.length);
  const changed = [...new Set(others.flatMap(g => differences(base.lc, g.lc)))];
  const title = mixed ? "LC 方法分成 " + groups.length + " 組　·　" + names(changed) + "不同"
    : base.rows.length + " 針有完整 LC 設定";
  summary.append(el("summary", title + (partial ? "　·　" + unknown.length + " 針資料不足" : "")));
  if (groups.length !== 2) for (const group of groups)
    summary.append(el("div", group.name + "　" + orders(group.rows) + "　·　" + description(group.lc)));
  if (partial) summary.append(el("div", "資料不足　" + orders(unknown), "subtle"));
  if (mixed) {
    const plot = el("div");
    const legend = group => groups.length === 2
      ? group.name + "（" + orders(group.rows) + "）" : group.name;
    const show = group => plot.replaceChildren(comparison(base.lc, group.lc,
      [legend(base), legend(group)], differences(base.lc, group.lc)));
    if (others.length > 1) {
      const select = el("select");
      select.setAttribute("aria-label", "選擇要比較的 LC 方法");
      others.forEach((group, i) => select.add(new Option(base.name + " 與 " + group.name, i)));
      select.onchange = () => show(others[select.selectedIndex]);
      summary.append(select);
    }
    show(others[0]);
    summary.append(plot);
  }
  return { summary, label };
}
