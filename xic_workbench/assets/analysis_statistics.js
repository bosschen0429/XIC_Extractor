import { analysis } from "./analysis_state.js";
import { $, act, api, bindJobButton, el } from "./analysis_ui.js";
import { folderKey, openFeature } from "./workspace.js";

const SVG = "http://www.w3.org/2000/svg";
const choices = {
  imputation: [["min", "最小值 ÷ 5"], ["knn", "KNN"], ["median", "中位數"], ["none", "不補值"]],
  normalization: [
    ["QCMedianPQN", "PQN（QC 參考）"],
    ["SamplePQN", "PQN（樣本參考）"],
    ["SumNorm", "總和"],
    ["MedianNorm", "中位數"],
    ["None", "不標準化"],
  ],
  transformation: [["LogNorm", "glog2"], ["Log10Norm", "glog10"], ["CrNorm", "立方根"], ["None", "不轉換"]],
  scaling: [
    ["ParetoNorm", "Pareto"],
    ["AutoNorm", "Auto"],
    ["MeanCenter", "平均中心化"],
    ["RangeNorm", "Range"],
    ["None", "不縮放"],
  ],
};
let shown = null;

function fillSelect(select, options, value = options[0]?.[0]) {
  select.replaceChildren(
    ...options.map(([key, label]) => {
      const option = el("option", label);
      option.value = key;
      return option;
    }),
  );
  select.value = value;
}
function failure(message) {
  $("statistics-error").textContent = message;
  $("statistics-error").hidden = !message;
}

export function showStatistics(curation) {
  const card = $("statistics");
  const folder = curation?.path || "";
  card.hidden = !folder;
  if (!folder || folderKey(folder) === folderKey(shown?.curation_dir || "")) return;
  shown = { curation_dir: folder };
  failure("");
  $("statistics-result").hidden = true;
  $("statistics-form").hidden = true;
  act(async () => {
    try {
      const described = await api("/api/statistics/describe", { curation_dir: folder });
      if (shown?.curation_dir !== folder) return;
      shown = described;
      if (described.unavailable) {
        $("statistics-source").textContent = described.unavailable;
        return;
      }
      renderForm(described);
      if (described.result) renderResult(described.result);
    } catch (error) {
      failure(error.message);
    }
  });
}

function renderForm(described) {
  const groups = described.groups.map((group) => [group.name, `${group.name}（${group.count}）`]);
  for (const [key, options] of Object.entries(choices))
    fillSelect(
      $(`statistics-${key}`),
      options.filter(([value]) => value !== "QCMedianPQN" || described.qc_count),
    );

  fillSelect($("statistics-group1"), groups);
  fillSelect($("statistics-group2"), groups, groups[1]?.[0]);
  const comparable = groups.length >= 2;
  for (const id of ["statistics-group1", "statistics-group2"])
    $(id).closest("label").hidden = !comparable;
  $("statistics-source").textContent =
    `${described.curation_dir.split(/[\\/]/).pop()} · ${described.feature_count} 個特徵 · ${described.groups.length} 組` +
    (comparable ? "" : "；火山圖需要兩組");
  $("statistics-form").hidden = false;
}

function settings() {
  const value = (key) => $(`statistics-${key}`).value;
  const analyses = { pca: { n_components: 2 } };
  if (!$("statistics-group1").closest("label").hidden) {
    if (value("group1") === value("group2")) throw new Error("請選兩個不同的組別。");
    analyses.volcano = { group1: value("group1"), group2: value("group2") };
  }
  return {
    imputation: { method: value("imputation") },
    normalization: { method: value("normalization") },
    transformation: value("transformation"),
    scaling: value("scaling"),
    analyses,
  };
}

export function renderStatisticsResult() {
  const result = analysis.snapshot.results.statistics;
  if (result && folderKey(result.curation_dir) === folderKey(shown?.curation_dir || ""))
    renderResult(result);
}

function svg(tag, attributes = {}, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}
function ticks(lo, hi) {
  const span = hi - lo || 1;
  const step = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find((s) => span / s <= 6) || 2000;
  const values = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) values.push(Number(v.toFixed(6)));
  return values;
}
function ellipseOutline({ x, y, major, minor, angle }) {
  const turn = (angle * Math.PI) / 180;
  return Array.from({ length: 73 }, (_, step) => {
    const t = (step / 72) * 2 * Math.PI;
    return [
      x + major * Math.cos(turn) * Math.cos(t) - minor * Math.sin(turn) * Math.sin(t),
      y + major * Math.sin(turn) * Math.cos(t) + minor * Math.cos(turn) * Math.sin(t),
    ];
  });
}
function scatter({ label, xTitle, yTitle, points, guides = [], ellipses = [] }) {
  const W = 480, H = 360, L = 52, T = 16, IW = W - L - 16, IH = H - T - 50;
  const outlines = ellipses.map((ellipse) => ({ ...ellipse, outline: ellipseOutline(ellipse) }));
  const xs = points.map((p) => p.x).concat(guides.filter((g) => g.x !== undefined).map((g) => g.x));
  const ys = points.map((p) => p.y).concat(guides.filter((g) => g.y !== undefined).map((g) => g.y));
  for (const { outline } of outlines)
    for (const [px, py] of outline) { xs.push(px); ys.push(py); }
  const pad = (lo, hi) => { const d = (hi - lo) * 0.06 || 1; return [lo - d, hi + d]; };
  const [x0, x1] = pad(Math.min(...xs), Math.max(...xs));
  const [y0, y1] = pad(Math.min(...ys), Math.max(...ys));
  const x = (v) => L + ((v - x0) / (x1 - x0)) * IW;
  const y = (v) => T + IH - ((v - y0) / (y1 - y0)) * IH;
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label });
  for (const v of ticks(y0, y1)) {
    root.append(svg("line", { x1: L, x2: L + IW, y1: y(v), y2: y(v), class: "plot-grid" }));
    root.append(svg("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end", class: "plot-label" }, String(v)));
  }
  for (const v of ticks(x0, x1))
    root.append(svg("text", { x: x(v), y: T + IH + 18, "text-anchor": "middle", class: "plot-label" }, String(v)));
  for (const guide of guides)
    root.append(
      guide.x !== undefined
        ? svg("line", { x1: x(guide.x), x2: x(guide.x), y1: T, y2: T + IH, class: "plot-guide" })
        : svg("line", { x1: L, x2: L + IW, y1: y(guide.y), y2: y(guide.y), class: "plot-guide" }),
    );
  for (const { outline, color } of outlines)
    root.append(
      svg("path", {
        d: `M${outline.map(([px, py]) => `${x(px).toFixed(1)},${y(py).toFixed(1)}`).join("L")}Z`,
        fill: color,
        stroke: color,
        class: "plot-ellipse",
      }),
    );
  root.append(svg("path", { d: `M${L},${T}V${T + IH}H${L + IW}`, class: "plot-axis" }));
  root.append(svg("text", { x: L + IW / 2, y: H - 8, "text-anchor": "middle", class: "plot-label" }, xTitle));
  root.append(
    svg("text", { x: 12, y: T + IH / 2, "text-anchor": "middle", class: "plot-label", transform: `rotate(-90 12 ${T + IH / 2})` }, yTitle),
  );
  for (const point of points) {
    const mark = svg("circle", { cx: x(point.x), cy: y(point.y), r: point.r || 4, fill: point.color, class: point.className || "plot-point" });
    mark.append(svg("title", {}, point.title));
    if (point.open) {
      mark.setAttribute("tabindex", "0");
      mark.setAttribute("role", "button");
      mark.setAttribute("aria-label", point.title);
      mark.addEventListener("click", point.open);
      mark.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); point.open(); }
      });
    }
    root.append(mark);
  }
  return root;
}
function panel(title, plot, notes = []) {
  const section = el("section", undefined, "statistics-plot");
  section.append(el("h3", title), plot);
  for (const note of notes) section.append(el("p", note, "subtle"));
  return section;
}
const percent = (ratio) => `${(ratio * 100).toFixed(1)}%`;
const unavailable = (method) => `未執行：${method.reason || method.notes?.[0] || "資料不足"}`;

function showSettings(config) {
  const value = (key, chosen) => {
    const select = $(`statistics-${key}`);
    if ([...select.options].some((option) => option.value === chosen)) select.value = chosen;
  };
  value("imputation", config.imputation.method);
  value("normalization", config.normalization.method);
  value("transformation", config.transformation);
  value("scaling", config.scaling);
  const volcano = config.analyses.volcano;
  if (volcano) {
    value("group1", volcano.group1);
    value("group2", volcano.group2);
  }
}

function renderResult(result) {
  showSettings(result.config);
  const host = $("statistics-result");
  const colors = new Map((shown?.groups || []).map((group) => [group.name, group.color]));
  const panels = [];
  const pca = result.methods.pca;
  if (pca?.points) {
    const [first, second = 0] = pca.explained;
    const legend = el("p", undefined, "statistics-legend");
    for (const [name, color] of colors) {
      const swatch = el("span", undefined, "statistics-swatch");
      swatch.style.background = color;
      legend.append(swatch, name);
    }
    const plot = scatter({
      label: "PCA scores",
      xTitle: `PC1（${percent(first)}）`,
      yTitle: `PC2（${percent(second)}）`,
      points: pca.points.map((point) => ({
        x: point.x,
        y: point.y ?? 0,
        color: colors.get(point.group) || "var(--group-other)",
        title: `${point.sample} · ${point.group}`,
      })),
      ellipses: pca.ellipses.map((ellipse) => ({
        ...ellipse,
        color: colors.get(ellipse.group) || "var(--group-other)",
      })),
    });
    const drawn = new Set(pca.ellipses.map((ellipse) => ellipse.group));
    const missing = [...colors.keys()].filter((name) => !drawn.has(name));
    const level = Math.round(pca.ellipse_level * 100);
    const section = panel("PCA", plot);
    section.append(
      legend,
      el(
        "p",
        `橢圓：各組 ${level}% 範圍，常態假設下預期涵蓋該組 ${level}% 的樣本` +
          (missing.length ? `；${missing.join("、")} 不到 3 個樣本，不畫。` : "。"),
        "subtle",
      ),
    );
    panels.push(section);
  } else if (pca) panels.push(panel("PCA", el("p", unavailable(pca), "subtle")));
  const volcano = result.methods.volcano;
  if (volcano?.points) {
    const { group1, group2, fc_thresh: fc, p_thresh: p, use_fdr: fdr } = volcano.metrics;
    const tested = volcano.points.filter((point) => point.log2fc !== null && point.p !== null);
    const untested = volcano.points.length - tested.length;
    const plot = scatter({
      label: `${group1} 對 ${group2} 火山圖`,
      xTitle: `log2 倍數變化（${group1} / ${group2}）`,
      yTitle: fdr ? "−log10 FDR" : "−log10 p",
      guides: [{ x: Math.log2(fc) }, { x: -Math.log2(fc) }, { y: -Math.log10(p) }],
      points: tested.map((point) => ({
        x: point.log2fc,
        y: -Math.log10(Math.max(point.p, 1e-300)),
        color: point.significant ? colors.get(point.log2fc > 0 ? group1 : group2) : "var(--group-other)",
        className: point.significant ? "plot-point significant" : "plot-point",
        title: `m/z ${point.mz.toFixed(4)} · RT ${point.rt.toFixed(2)} min · log2FC ${point.log2fc.toFixed(2)}`,
        open: () => openFeature(point.feature_id),
      })),
    });
    const significant = tested.filter((point) => point.significant).length;
    const higher = el("p", undefined, "statistics-legend");
    for (const name of [group1, group2]) {
      const swatch = el("span", undefined, "statistics-swatch");
      swatch.style.background = colors.get(name);
      higher.append(swatch, `${name} 較高`);
    }
    const section = panel(`火山圖 · ${group1} 對 ${group2}`, plot, [
        `${significant} 個特徵達門檻（倍數 ≥ ${fc}、${fdr ? "FDR" : "p"} < ${p}）；點選開啟該特徵。`,
      ...(untested ? [`${untested} 個特徵無法檢定或計算倍數，未畫出。`] : []),
    ]);
    section.insertBefore(higher, section.querySelector("p"));
    panels.push(section);
  } else if (volcano) panels.push(panel("火山圖", el("p", unavailable(volcano), "subtle")));
  const folder = el("p", result.output_dir, "subtle mono");
  host.replaceChildren(el("div", undefined, "statistics-panels"), folder);
  host.firstElementChild.append(...panels);
  host.hidden = false;
}

export function bindStatistics() {
  document.addEventListener("xic:review-loaded", (event) => showStatistics(event.detail.curation));
  bindJobButton($("statistics-start"), async () => {
    failure("");
    try {
      await analysis.start("statistics", {
        curation_dir: shown.curation_dir,
        settings: settings(),
      });
    } catch (error) {
      failure(error.message);
    }
  });
}
