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
  $("statistics-actions").hidden = true;
  $("statistics-summary").hidden = true;
  editSettings(false);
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
  for (const id of volcanoFields) $(id).closest("label").hidden = !comparable;
  $("statistics-source").textContent =
    `${described.curation_dir.split(/[\\/]/).pop()} · ${described.feature_count} 個特徵 · ${described.groups.length} 組` +
    (comparable ? "" : "；火山圖需要兩組");
  $("statistics-actions").hidden = false;
  editSettings(false);
  summarize();
}

function editSettings(open) {
  $("statistics-form").hidden = !open;
  $("statistics-summary").hidden = open || $("statistics-actions").hidden;
  $("statistics-edit").setAttribute("aria-expanded", String(open));
}
function summarize() {
  const chosen = (key) => $(`statistics-${key}`).selectedOptions[0]?.textContent || "";
  const parts = ["imputation", "normalization", "transformation", "scaling"].map(chosen);
  if (!$("statistics-group1").closest("label").hidden)
    parts.push(
      `${$("statistics-group1").value} 對 ${$("statistics-group2").value}`,
      `倍數 ≥ ${$("statistics-fc").value}`,
      `FDR < ${$("statistics-p").value}`,
    );
  $("statistics-summary").textContent = parts.join(" · ");
}

function settings() {
  const value = (key) => $(`statistics-${key}`).value;
  const analyses = { pca: { n_components: 2 } };
  if (!$("statistics-group1").closest("label").hidden) {
    if (value("group1") === value("group2")) throw new Error("請選兩個不同的組別。");
    const fc = Number(value("fc")), p = Number(value("p"));
    if (!(fc >= 1) || !(p > 0 && p <= 1)) throw new Error("倍數門檻需 ≥ 1，FDR 門檻需介於 0 與 1。");
    analyses.volcano = { group1: value("group1"), group2: value("group2"), fc_thresh: fc, p_thresh: p };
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
function ticks(lo, hi, chosen) {
  const span = hi - lo || 1;
  const step =
    chosen > 0 && span / chosen <= 40
      ? chosen
      : [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find((s) => span / s <= 6) || 2000;
  const values = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9; v += step) values.push(Number(v.toFixed(6)));
  return { step, values };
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
function domain(values, chosen) {
  const lo = Math.min(...values), hi = Math.max(...values);
  const pad = (hi - lo) * 0.06 || 1;
  const auto = [lo - pad, hi + pad];
  const low = Number.isFinite(chosen.min) ? chosen.min : auto[0];
  const high = Number.isFinite(chosen.max) ? chosen.max : auto[1];
  return low < high ? [low, high] : auto;
}
let clipCount = 0;
function scatter({ label, xTitle, yTitle, points, guides = [], ellipses = [], tags = [], axes }) {
  const W = 480, H = 360, L = 52, T = 16, IW = W - L - 16, IH = H - T - 50;
  const outlines = ellipses.map((ellipse) => ({ ...ellipse, outline: ellipseOutline(ellipse) }));
  const xs = points.map((p) => p.x).concat(guides.filter((g) => g.x !== undefined).map((g) => g.x));
  const ys = points.map((p) => p.y).concat(guides.filter((g) => g.y !== undefined).map((g) => g.y));
  for (const { outline } of outlines)
    for (const [px, py] of outline) { xs.push(px); ys.push(py); }
  const [x0, x1] = domain(xs, axes.x);
  const [y0, y1] = domain(ys, axes.y);
  const x = (v) => L + ((v - x0) / (x1 - x0)) * IW;
  const y = (v) => T + IH - ((v - y0) / (y1 - y0)) * IH;
  const yTicks = ticks(y0, y1, axes.y.step), xTicks = ticks(x0, x1, axes.x.step);
  const clip = `statistics-clip-${++clipCount}`;
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label });
  const area = svg("clipPath", { id: clip });
  area.append(svg("rect", { x: L, y: T, width: IW, height: IH }));
  root.append(area);
  for (const v of yTicks.values) {
    root.append(svg("line", { x1: L, x2: L + IW, y1: y(v), y2: y(v), class: "plot-grid" }));
    root.append(svg("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end", class: "plot-label" }, String(v)));
  }
  for (const v of xTicks.values)
    root.append(svg("text", { x: x(v), y: T + IH + 18, "text-anchor": "middle", class: "plot-label" }, String(v)));
  const inside = svg("g", { "clip-path": `url(#${clip})` });
  for (const guide of guides)
    inside.append(
      guide.x !== undefined
        ? svg("line", { x1: x(guide.x), x2: x(guide.x), y1: T, y2: T + IH, class: "plot-guide" })
        : svg("line", { x1: L, x2: L + IW, y1: y(guide.y), y2: y(guide.y), class: "plot-guide" }),
    );
  for (const { outline, color } of outlines)
    inside.append(
      svg("path", {
        d: `M${outline.map(([px, py]) => `${x(px).toFixed(1)},${y(py).toFixed(1)}`).join("L")}Z`,
        fill: color,
        stroke: color,
        class: "plot-ellipse",
      }),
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
    inside.append(mark);
  }
  root.append(inside);
  root.append(svg("path", { d: `M${L},${T}V${T + IH}H${L + IW}`, class: "plot-axis" }));
  root.append(svg("text", { x: L + IW / 2, y: H - 8, "text-anchor": "middle", class: "plot-label" }, xTitle));
  root.append(
    svg("text", { x: 12, y: T + IH / 2, "text-anchor": "middle", class: "plot-label", transform: `rotate(-90 12 ${T + IH / 2})` }, yTitle),
  );
  for (const tag of tags) {
    const at = tag.corner
      ? { x: tag.corner === "left" ? L + 8 : L + IW - 8, y: T + 14, anchor: tag.corner === "left" ? "start" : "end" }
      : { x: Math.min(Math.max(x(tag.x), L + 24), L + IW - 24), y: Math.min(Math.max(y(tag.y) - 6, T + 12), T + IH - 4), anchor: "middle" };
    root.append(svg("text", { x: at.x, y: at.y, "text-anchor": at.anchor, fill: tag.color, class: "plot-tag" }, tag.text));
  }
  return { root, scale: { x: [x0, x1, xTicks.step], y: [y0, y1, yTicks.step] } };
}

const axisChoices = {};
const round = (value) => String(Number(value.toPrecision(3)));
function chartPanel(key, title, draw, notes = []) {
  const chosen = (axisChoices[key] ||= { x: {}, y: {} });
  const section = el("section", undefined, "statistics-plot");
  const head = el("div", undefined, "statistics-plot-head");
  const toggle = el("button", "座標軸", "ghost");
  toggle.type = "button";
  toggle.setAttribute("aria-expanded", "false");
  head.append(el("h3", title), toggle);
  const form = el("div", undefined, "statistics-axes");
  form.hidden = true;
  form.append(el("span"), el("span", "最小"), el("span", "最大"), el("span", "間距"));
  const inputs = {};
  for (const axis of ["x", "y"]) {
    form.append(el("span", axis.toUpperCase()));
    for (const [part, name] of [["min", "最小"], ["max", "最大"], ["step", "間距"]]) {
      const input = el("input");
      input.type = "number";
      input.step = "any";
      input.setAttribute("aria-label", `${axis.toUpperCase()} ${name}`);
      if (Number.isFinite(chosen[axis][part])) input.value = String(chosen[axis][part]);
      input.addEventListener("change", () => {
        chosen[axis][part] = input.value === "" ? undefined : Number(input.value);
        render();
      });
      inputs[`${axis}-${part}`] = input;
      form.append(input);
    }
  }
  const reset = el("button", "自動", "ghost");
  reset.type = "button";
  reset.addEventListener("click", () => {
    chosen.x = {};
    chosen.y = {};
    for (const input of Object.values(inputs)) input.value = "";
    render();
  });
  form.append(reset);
  const open = (shown) => {
    form.hidden = !shown;
    toggle.setAttribute("aria-expanded", String(shown));
  };
  toggle.addEventListener("click", () => open(form.hidden));
  form.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { open(false); toggle.focus(); }
  });
  let plot = el("div");
  function render() {
    const { root, scale } = draw(chosen);
    for (const axis of ["x", "y"]) {
      const [lo, hi, step] = scale[axis];
      inputs[`${axis}-min`].placeholder = round(lo);
      inputs[`${axis}-max`].placeholder = round(hi);
      inputs[`${axis}-step`].placeholder = round(step);
    }
    plot.replaceWith(root);
    plot = root;
  }
  section.append(head, form, plot);
  render();
  for (const note of notes) section.append(el("p", note, "subtle"));
  return section;
}
function panel(title, body) {
  const section = el("section", undefined, "statistics-plot");
  section.append(el("h3", title), body);
  return section;
}
const unavailable = (method) => `未執行：${method.reason || method.notes?.[0] || "資料不足"}`;
const volcanoFields = ["statistics-group1", "statistics-group2", "statistics-fc", "statistics-p"];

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
    if (volcano.fc_thresh !== undefined) $("statistics-fc").value = String(volcano.fc_thresh);
    if (volcano.p_thresh !== undefined) $("statistics-p").value = String(volcano.p_thresh);
  }
  summarize();
}

function groupTags(pca, colors) {
  return [...colors].flatMap(([name, color]) => {
    const ellipse = pca.ellipses.find((item) => item.group === name);
    if (ellipse) {
      const top = ellipseOutline(ellipse).reduce((best, point) => (point[1] > best[1] ? point : best));
      return [{ x: top[0], y: top[1], text: name, color }];
    }
    const members = pca.points.filter((point) => point.group === name);
    if (!members.length) return [];
    const top = members.reduce((best, point) => ((point.y ?? 0) > (best.y ?? 0) ? point : best));
    return [{ x: members.reduce((sum, point) => sum + point.x, 0) / members.length, y: top.y ?? 0, text: name, color }];
  });
}

function renderResult(result) {
  showSettings(result.config);
  $("statistics-source").title = result.output_dir;
  const host = $("statistics-result");
  const colors = new Map((shown?.groups || []).map((group) => [group.name, group.color]));
  const panels = [];
  const pca = result.methods.pca;
  if (pca?.points) {
    const [first, second = 0] = pca.explained;
    const ellipses = pca.ellipses.map((ellipse) => ({ ...ellipse, color: colors.get(ellipse.group) || "var(--group-other)" }));
    const tags = groupTags(pca, colors);
    panels.push(
      chartPanel("pca", `PCA · 橢圓 ${Math.round(pca.ellipse_level * 100)}%`, (axes) =>
        scatter({
          label: "PCA scores",
          xTitle: `PC1（${(first * 100).toFixed(1)}%）`,
          yTitle: `PC2（${(second * 100).toFixed(1)}%）`,
          points: pca.points.map((point) => ({
            x: point.x,
            y: point.y ?? 0,
            color: colors.get(point.group) || "var(--group-other)",
            title: `${point.sample} · ${point.group}`,
          })),
          ellipses,
          tags,
          axes,
        }),
      ),
    );
  } else if (pca) panels.push(panel("PCA", el("p", unavailable(pca), "subtle")));
  const volcano = result.methods.volcano;
  if (volcano?.points) {
    const { group1, group2, fc_thresh: fc, p_thresh: p, use_fdr: fdr } = volcano.metrics;
    const tested = volcano.points.filter((point) => point.log2fc !== null && point.p !== null);
    const untested = volcano.points.length - tested.length;
    const higher = (sign) => tested.filter((point) => point.significant && Math.sign(point.log2fc) === sign).length;
    panels.push(
      chartPanel(
        "volcano",
        `火山圖 · ${group1} 對 ${group2}`,
        (axes) =>
          scatter({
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
            tags: [
              { corner: "left", text: `${group2} 較高 ${higher(-1)}`, color: colors.get(group2) },
              { corner: "right", text: `${group1} 較高 ${higher(1)}`, color: colors.get(group1) },
            ],
            axes,
          }),
        untested ? [`${untested} 個特徵無法檢定，未畫出。`] : [],
      ),
    );
  } else if (volcano) panels.push(panel("火山圖", el("p", unavailable(volcano), "subtle")));
  host.replaceChildren(el("div", undefined, "statistics-panels"));
  host.firstElementChild.append(...panels);
  host.hidden = false;
}

export function bindStatistics() {
  document.addEventListener("xic:review-loaded", (event) => showStatistics(event.detail.curation));
  $("statistics-edit").addEventListener("click", () => editSettings($("statistics-form").hidden));
  $("statistics-form").addEventListener("change", summarize);
  $("statistics-form").addEventListener("invalid", () => editSettings(true), true);
  bindJobButton($("statistics-start"), async () => {
    failure("");
    let chosen;
    try {
      chosen = settings();
    } catch (error) {
      editSettings(true);
      failure(error.message);
      return;
    }
    try {
      await analysis.start("statistics", { curation_dir: shown.curation_dir, settings: chosen });
    } catch (error) {
      failure(error.message);
    }
  });
}
