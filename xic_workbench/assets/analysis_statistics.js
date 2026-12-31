import { analysis, state } from "./analysis_state.js";
import { $, act, api, bindJobButton, el, pathTail, svgNode as svg, ui } from "./analysis_ui.js";
import { featureOrigin, folderKey, openFeatures } from "./workspace.js";

const choices = {
  imputation: [["min", "最小值 ÷ 5"], ["median", "中位數"], ["none", "不補值"]],
  normalization: [
    ["QCMedianPQN", "PQN（QC 參考）"],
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
let available = false;
let limitation = "";
let saved = "";
let arriving = "";
let asking = null;
let edited = false;
let applied = "";
const parentFolder = (path) => (path || "").replace(/[\\/][^\\/]+$/, "");
const sameFolder = (one, other) => folderKey(one) === folderKey(other);

export function offerStatistics({ preview }) {
  saved = parentFolder(preview?.published_matrix?.path);
  showNextAction();
  followSaved();
}
function followSaved() {
  const free = !asking && (edited || $("statistics-result").hidden);
  if (saved && free && !sameFolder(saved, shown?.curation_dir)) showStatistics({ path: saved });
}
function followReview(page) {
  arriving = "";
  const source = folderKey(parentFolder(page.source));
  if (!folderKey(saved).startsWith(`${source}/`)) saved = "";
  edited = false;
  showStatistics(page.curation);
  followSaved();
}
function showNextAction() {
  const folder = shown?.curation_dir || "";
  const current = available && sameFolder(saved, folder);
  const earlier = !current && !$("statistics-result").hidden;
  const section = $("statistics");
  section.toggleAttribute("data-waiting", !current);
  section.toggleAttribute("data-outdated", earlier && edited);
  const hasPlots = !$("statistics-result").hidden;
  const pending = current && hasPlots && applied !== JSON.stringify(settings());
  section.toggleAttribute("data-pending", pending);
  $("statistics-folder").hidden = !hasPlots;
  $("statistics-start").querySelector("span").textContent = hasPlots ? "重新執行統計" : "執行統計";
  $("statistics-start").hidden = $("statistics-edit").hidden = !current;
  if (!current) editSettings(false);
  const guidance = earlier ? `圖表來自 ${pathTail(folder, 1)}。請先儲存整理結果，再執行統計。`
    : pending ? "統計設定已變更。請重新執行統計以更新圖表。"
    : hasPlots ? ""
    : !saved ? "先儲存整理結果，再執行統計"
    : current ? comparedGroups(shown).join("、") : "";
  const readFailed = !$("statistics-error").hidden && !available;
  const note = readFailed ? ""
    : earlier || pending ? guidance : limitation || guidance;
  $("statistics-note").textContent = note;
  $("statistics-note").hidden = !note;
  if (arriving && (available || readFailed) && sameFolder(saved, folder) && sameFolder(arriving, folder)) {
    arriving = "";
    const origin = featureOrigin();
    if (origin?.target.isConnected && origin.target.checkVisibility()) {
      const plot = origin.target.closest(".statistics-plot");
      plot.scrollIntoView({ block: "center" });
      if (origin.zoomed) plot.querySelector(".plot-zoom").click();
      origin.target.focus({ preventScroll: true });
    } else section.scrollIntoView({ block: "start" });
  }
}
function setAvailability(ready, message = "") {
  available = ready;
  limitation = message;
  showNextAction();
}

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
  const folder = curation?.path || "";
  if (!folder) {
    shown = asking = null;
    failure("");
    $("statistics-result").hidden = true;
    setAvailability(false);
    return;
  }
  if (sameFolder(folder, shown?.curation_dir)) {
    showNextAction();
    return;
  }
  const opened = { curation_dir: folder };
  shown = asking = opened;
  loadAxes();
  failure("");
  $("statistics-result").hidden = true;
  setAvailability(false, "正在讀取統計設定與結果…");
  editSettings(false);
  act(async () => {
    try {
      const described = await api("/api/statistics/describe", { curation_dir: folder });
      if (shown !== opened) return;
      shown = described;
      if (described.unavailable) {
        setAvailability(false, described.unavailable);
        return;
      }
      renderForm(described);
      if (!$("statistics-result").hidden) renderStatisticsResult();
      else if (described.result) renderResult(described.result);
      else if (sameFolder(analysis.snapshot.results.curation?.output_dir, folder)) {
        arriving = folder;
        showNextAction();
      }
    } catch (error) {
      if (shown === opened) {
        failure(`讀取統計失敗。 ${error.message}`);
        setAvailability(false);
        const retry = el("button", "重新讀取", "text-button");
        retry.type = "button";
        retry.onclick = () => {
          shown = null;
          showStatistics({ path: folder });
        };
        $("statistics-error").append(retry);
      }
    } finally {
      if (asking === opened) {
        asking = null;
        followSaved();
      }
    }
  });
}

function renderForm(described) {
  for (const [key, options] of Object.entries(choices))
    fillSelect(
      $(`statistics-${key}`),
      options.filter(([value]) => value !== "QCMedianPQN" || described.qc_count),
    );

  const comparable = comparedGroups(described).length >= 2;
  for (const id of volcanoFields) $(id).closest("label").hidden = !comparable;
  $("statistics-output").hidden = true;
  setAvailability(true, comparable ? "" : "火山圖需要兩組");
  editSettings(false);
}

const comparedGroups = (described) => described.groups.map((group) => group.name).filter(Boolean);

function editSettings(open) {
  $("statistics-form").hidden = !open;
  $("statistics-edit").setAttribute("aria-expanded", String(open));
}

function settings() {
  const value = (key) => $(`statistics-${key}`).value;
  const analyses = { pca: { n_components: 2 } };
  const groups = comparedGroups(shown);
  if (groups.length >= 2) {
    const comparisons = groups.flatMap((group1, index) =>
      groups.slice(index + 1).map((group2) => ({ group1, group2 })),
    );
    analyses.volcano = { comparisons, fc_thresh: Number(value("fc")), p_thresh: Number(value("p")) };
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
  if (!result || folderKey(result.curation_dir) !== folderKey(shown?.curation_dir || "")) return;
  const host = $("statistics-result");
  const first = host.hidden;
  renderResult(result);
  if (first) host.scrollIntoView({ block: "start" });
}

function ticks(lo, hi, chosen) {
  const span = hi - lo || 1;
  const magnitude = 10 ** Math.floor(Math.log10(span / 6));
  const step =
    chosen > 0 && span / chosen <= 40 ? chosen : [1, 2, 5, 10].map((m) => m * magnitude).find((s) => span / s <= 6);
  const values = [];
  const first = Math.ceil(lo / step - 1e-9);
  for (let i = 0; first + i <= hi / step + 1e-9; i++)
    values.push(Number(((first + i) * step).toPrecision(12)));
  return { step, first, values };
}
const tickLabel = (value) => (Math.abs(value) >= 1e5 ? scientific(value) : String(value));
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
const plotFontSize = 17;
function plotGroups(root, tags, x, y, left, top, width, height, context) {
  const labels = [];
  for (const tag of tags) {
    const tx = x(tag.x);
    const ty = Math.min(Math.max(y(tag.y) - 6, top + plotFontSize), top + height - 4);
    const half = context.measureText(tag.text).width / 2 + 5;
    if (tx - half < left || tx + half > left + width ||
        labels.some(other => Math.abs(other.x - tx) < other.half + half && Math.abs(other.y - ty) < plotFontSize + 5)) {
      const legend = el("span", undefined, "plot-legend");
      for (const { text, color } of tags) {
        const entry = el("span");
        const dot = el("span", undefined, "group-swatch");
        dot.style.background = color;
        entry.append(dot, text);
        legend.append(entry);
      }
      return legend;
    }
    labels.push({ x: tx, y: ty, half, tag });
  }
  for (const { x, y, tag } of labels)
    root.append(svg("text", { x, y, "text-anchor": "middle", fill: tag.color, class: "plot-tag" }, tag.text));
}
let clipCount = 0;
function scatter({ label, xTitle, yTitle, points, guides = [], ellipses = [], tags = [], axes, areaEdges }) {
  const outlines = ellipses.map((ellipse) => ({ ...ellipse, outline: ellipseOutline(ellipse) }));
  const xs = points.map((p) => p.x).concat(guides.filter((g) => g.x !== undefined).map((g) => g.x));
  const ys = points.map((p) => p.y).concat(guides.filter((g) => g.y !== undefined).map((g) => g.y));
  for (const { outline } of outlines)
    for (const [px, py] of outline) { xs.push(px); ys.push(py); }
  const [x0, x1] = domain(xs, axes.x);
  const [y0, y1] = domain(ys, axes.y);
  const yTicks = ticks(y0, y1, axes.y.step), xTicks = ticks(x0, x1, axes.x.step);
  const context = document.createElement("canvas").getContext("2d");
  context.font = `600 ${plotFontSize}px ${getComputedStyle(document.documentElement).fontFamily}`;
  const widest = (ticks) => Math.max(0, ...ticks.values.map(v => context.measureText(tickLabel(v)).width));
  const xWidth = widest(xTicks);
  const W = 480, H = 360, T = 16;
  const L = Math.max(60, Math.ceil(widest(yTicks)) + 30);
  const right = Math.max(16, Math.ceil(xWidth / 2) + 2);
  const legendWidth = areaEdges ? Math.max(84, ...areaEdges.map(v => context.measureText(scientific(v)).width + 20)) : 0;
  const IW = W - L - right - legendWidth, IH = H - T - 54;
  const x = (v) => L + ((v - x0) / (x1 - x0)) * IW;
  const y = (v) => T + IH - ((v - y0) / (y1 - y0)) * IH;
  const xStride = Math.ceil((xWidth + 10) * (x1 - x0) / (IW * xTicks.step));
  const yStride = Math.ceil((plotFontSize + 7) * (y1 - y0) / (IH * yTicks.step));
  const clip = `statistics-clip-${++clipCount}`;
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, "font-size": plotFontSize, role: "group", "aria-label": `${label}，左右鍵切換資料點` });
  const area = svg("clipPath", { id: clip });
  area.append(svg("rect", { x: L, y: T, width: IW, height: IH }));
  root.append(area);
  for (const [i, v] of yTicks.values.entries()) {
    root.append(svg("line", { x1: L, x2: L + IW, y1: y(v), y2: y(v), class: "plot-grid" }));
    if ((yTicks.first + i) % yStride) continue;
    root.append(svg("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end", class: "plot-label" }, tickLabel(v)));
  }
  for (const [i, v] of xTicks.values.entries()) {
    if (xStride > 1) root.append(svg("path", { d: `M${x(v)},${T + IH}v4`, class: "plot-axis" }));
    if ((xTicks.first + i) % xStride) continue;
    root.append(svg("text", { x: x(v), y: T + IH + 21, "text-anchor": "middle", class: "plot-label" }, tickLabel(v)));
  }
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
  const marks = [];
  for (const point of points) {
    if (point.x < x0 || point.x > x1 || point.y < y0 || point.y > y1) continue;
    const mark = svg("circle", {
      cx: x(point.x), cy: y(point.y), r: 4, fill: point.color, class: "plot-point",
      role: point.id != null ? "button" : "img", tabindex: -1, "aria-label": point.title, "data-hint": point.title,
    });
    if (point.id != null) mark.addEventListener("click", () => openFeatures([point.id], undefined, mark));
    marks.push(mark);
    inside.append(mark);
  }
  marks.sort((a, b) => a.cx.baseVal.value - b.cx.baseVal.value);
  let current = marks[0];
  current?.setAttribute("tabindex", "0");
  inside.addEventListener("focusin", ({ target }) => {
    current.setAttribute("tabindex", "-1");
    current = target;
    current.setAttribute("tabindex", "0");
  });
  inside.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (step) marks[marks.indexOf(current) + step]?.focus();
    else if (event.key === "Home") marks[0].focus();
    else if (event.key === "End") marks.at(-1).focus();
    else if (["Enter", " "].includes(event.key) && current.matches('[role="button"]'))
      current.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    else return;
    event.preventDefault();
  });
  root.append(inside);
  root.append(svg("path", { d: `M${L},${T}V${T + IH}H${L + IW}`, class: "plot-axis" }));
  root.append(svg("text", { x: L + IW / 2, y: H - 8, "text-anchor": "middle", class: "plot-label" }, xTitle));
  root.append(
    svg("text", { "text-anchor": "middle", "dominant-baseline": "central", class: "plot-label",
      transform: `translate(12 ${T + IH / 2}) rotate(-90)` }, yTitle),
  );
  const actions = tags.length ? plotGroups(root, tags, x, y, L, T, IW, IH, context) : null;
  if (areaEdges) root.append(areaScale(areaEdges, L + IW + right, T));
  return { root, actions, scale: { x: [x0, x1, xTicks.step], y: [y0, y1, yTicks.step] } };
}

const superscript = (text) => [...text].map((c) => "⁰¹²³⁴⁵⁶⁷⁸⁹⁻"["0123456789-".indexOf(c)]).join("");
function scientific(value) {
  if (value === 0) return "0";
  const power = Math.floor(Math.log10(Math.abs(value)));
  return `${(value / 10 ** power).toFixed(1)}×10${superscript(String(power))}`;
}
function areaScale(edges, x, T) {
  const cell = plotFontSize + 7, bar = 12, top = T + 42;
  const scale = svg("g");
  scale.append(svg("text", { x: x - 2, y: T + 21, class: "plot-label" }, "中位面積"));
  for (let level = 1; level <= 5; level++)
    scale.append(svg("rect", { x, y: top + (5 - level) * cell, width: bar, height: cell, fill: `var(--area-${level})`, class: "plot-scale-cell" }));
  edges.forEach((edge, i) =>
    scale.append(svg("text", { x: x + bar + 4, y: top + (5 - i) * cell + 4, class: "plot-label" }, scientific(edge))),
  );
  return scale;
}

const axisChoices = { pca: { x: {}, y: {} }, volcano: { x: {}, y: {} }, adductome: { x: {}, y: {} } };
const axisInputs = {};
const charts = {};
const round = (value) => String(Number(value.toPrecision(3)));
function buildAxisSettings() {
  const grid = $("statistics-axes");
  grid.append(el("span"));
  for (const axis of ["X", "Y"])
    for (const name of ["最小", "最大", "間距"]) grid.append(el("span", `${axis} ${name}`));
  for (const [key, label] of [["pca", "PCA"], ["volcano", "火山圖"], ["adductome", "Adductome Map"]]) {
    const row = [el("span", label)];
    axisInputs[key] = { row };
    for (const axis of ["x", "y"])
      for (const part of ["min", "max", "step"]) {
        const input = el("input");
        input.type = "number";
        input.step = "any";
        input.setAttribute("aria-label", `${label} ${axis.toUpperCase()} ${{ min: "最小", max: "最大", step: "間距" }[part]}`);
        input.addEventListener("change", () => {
          if (input.value === "") delete axisChoices[key][axis][part];
          else axisChoices[key][axis][part] = Number(input.value);
          saveAxes();
          charts[key]?.();
        });
        axisInputs[key][`${axis}-${part}`] = input;
        row.push(input);
      }
    grid.append(...row);
  }
  $("statistics-axes-reset").addEventListener("click", () => {
    for (const key of Object.keys(axisChoices)) axisChoices[key] = { x: {}, y: {} };
    showAxes();
    saveAxes();
    for (const key of Object.keys(axisChoices)) charts[key]?.();
  });
}
function showAxes() {
  for (const [key, choice] of Object.entries(axisChoices))
    for (const axis of ["x", "y"])
      for (const part of ["min", "max", "step"])
        axisInputs[key][`${axis}-${part}`].value = choice[axis][part] ?? "";
}
function loadAxes() {
  const saved = state.config.preferences.statistics_axes?.[folderKey(shown.curation_dir)] || {};
  for (const key of Object.keys(axisChoices))
    axisChoices[key] = { x: { ...saved[key]?.x }, y: { ...saved[key]?.y } };
  showAxes();
}
function saveAxes() {
  const all = { ...state.config.preferences.statistics_axes };
  const chosen = Object.entries(axisChoices).filter(([, choice]) => Object.keys({ ...choice.x, ...choice.y }).length);
  const folder = folderKey(shown.curation_dir);
  if (chosen.length) all[folder] = Object.fromEntries(chosen);
  else delete all[folder];
  state.config.preferences.statistics_axes = all;
  act(() => api("/api/preferences", { statistics_axes: all }));
}
function chartPanel(key, title, draw) {
  const section = el("section", undefined, "statistics-plot");
  const heading = el("h3");
  const dialog = el("dialog", undefined, "statistics-zoom");
  const zoom = el("button", undefined, "plot-zoom icon-only");
  zoom.type = "button";
  const label = { pca: "PCA", volcano: "火山圖", adductome: "Adductome Map" }[key];
  dialog.setAttribute("aria-label", label);
  function zoomControl(open) {
    const text = open ? "關閉放大圖" : `放大 ${label}`;
    zoom.setAttribute("aria-label", text);
    zoom.dataset.hint = text;
    zoom.replaceChildren(ui.icon(open ? "x" : "expand"));
  }
  zoomControl(false);
  heading.append(title, zoom);
  const inputs = axisInputs[key];
  let plot = el("div");
  const notes = el("p", undefined, "subtle");
  function render() {
    const { root, scale, note: text = "", actions } = draw(axisChoices[key]);
    for (const axis of scale ? ["x", "y"] : []) {
      const [lo, hi, step] = scale[axis];
      inputs[`${axis}-min`].placeholder = round(lo);
      inputs[`${axis}-max`].placeholder = round(hi);
      inputs[`${axis}-step`].placeholder = round(step);
    }
    plot.replaceWith(root);
    plot = root;
    zoom.hidden = !dialog.open && !scale;
    notes.replaceChildren(...(actions ? [actions] : []), text);
    notes.hidden = !text && !actions;
  }
  charts[key] = render;
  zoom.onclick = () => {
    if (dialog.open) return dialog.close();
    section.style.height = `${section.offsetHeight}px`;
    dialog.append(heading, plot, notes);
    zoomControl(true);
    dialog.showModal();
    zoom.focus();
  };
  dialog.onclose = () => {
    section.prepend(heading, plot, notes);
    section.style.height = "";
    zoomControl(false);
    zoom.hidden = !plot.matches("svg");
    (zoom.hidden ? heading.querySelector("select") : zoom)?.focus({ preventScroll: true });
  };
  section.append(heading, plot, notes, dialog);
  render();
  return section;
}
function panel(title, body) {
  const section = el("section", undefined, "statistics-plot");
  section.append(el("h3", title), body);
  return section;
}
const unavailable = (method) => `未執行：${method.reason || method.notes?.[0] || "資料不足"}`;
const volcanoFields = ["statistics-fc", "statistics-p"];
let comparisonShown = 0;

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
  if (volcano?.fc_thresh !== undefined) $("statistics-fc").value = String(volcano.fc_thresh);
  if (volcano?.p_thresh !== undefined) $("statistics-p").value = String(volcano.p_thresh);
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
  applied = JSON.stringify(settings());
  const output = $("statistics-output");
  output.replaceChildren(el("bdi", result.output_dir));
  output.dataset.hint = result.output_dir;
  output.hidden = false;
  const host = $("statistics-result");
  for (const key of Object.keys(charts)) delete charts[key];
  const colors = new Map((shown?.groups || []).map((group) => [group.name, group.color]));
  const panels = [];
  const pca = result.methods.pca;
  if (pca?.points) {
    const [first, second = 0] = pca.explained;
    const ellipses = pca.ellipses.map((ellipse) => ({ ...ellipse, color: colors.get(ellipse.group) || "var(--group-other)" }));
    const tags = groupTags(pca, colors);
    panels.push(
      chartPanel("pca", `PCA · ${Math.round(pca.ellipse_level * 100)}% 橢圓`, (axes) =>
        scatter({
          label: "PCA scores",
          xTitle: `PC1 (${(first * 100).toFixed(1)}%)`,
          yTitle: `PC2 (${(second * 100).toFixed(1)}%)`,
          points: pca.points.map((point) => ({
            x: point.x,
            y: point.y ?? 0,
            color: colors.get(point.group) || "var(--group-other)",
            title: `${point.sample}\n${point.group}\nPC1 ${round(point.x)} · PC2 ${point.y == null ? "—" : round(point.y)}`,
          })),
          ellipses,
          tags,
          axes,
        }),
      ),
    );
  } else if (pca) panels.push(panel("PCA", el("p", unavailable(pca), "subtle")));
  const features = new Map(result.features.map((feature) => [feature.feature_id, feature]));
  const where = (id) => `m/z ${features.get(id).mz.toFixed(4)} · RT ${features.get(id).rt.toFixed(2)} min`;
  const comparisons = result.methods.volcano?.comparisons || [];
  if (comparisonShown >= comparisons.length) comparisonShown = 0;
  if (comparisons.length) {
    const names = window.XicInspector.distinctLabels(comparisons.flatMap(c => [c.group1, c.group2]), 14);
    let title = "火山圖";
    if (comparisons.length > 1) {
      const picker = el("select", undefined, "statistics-comparison");
      picker.setAttribute("aria-label", "比較");
      comparisons.forEach((comparison, index) => {
        const option = el("option", `${comparison.group1} / ${comparison.group2}`);
        option.label = `${names.get(comparison.group1)} / ${names.get(comparison.group2)}`;
        if (option.label !== option.text) option.dataset.hint = option.text;
        option.value = String(index);
        picker.append(option);
      });
      picker.value = String(comparisonShown);
      picker.addEventListener("change", () => {
        comparisonShown = Number(picker.value);
        charts.volcano();
      });
      title = el("span");
      title.append("火山圖 · ", picker);
    }
    panels.push(
      chartPanel("volcano", title, (axes) => {
        const comparison = comparisons[comparisonShown];
        if (!comparison.points) return { root: el("p", unavailable(comparison), "subtle"), scale: null };
        const { group1, group2 } = comparison;
        const pair = `${names.get(group1)} / ${names.get(group2)}`;
        const { fc_thresh: fc, p_thresh: p } = comparison.metrics;
        const colored = new Map(
          comparison.points
            .filter((point) => point.significant && point.log2fc !== null)
            .map((point) => [point.feature_id, colors.get(point.log2fc > 0 ? group1 : group2)]),
        );
        const tested = comparison.points.filter((point) => point.log2fc !== null && point.p !== null);
        const untested = comparison.points.length - tested.length;
        const actions = el("span", undefined, "volcano-groups");
        for (const [sign, group, reference] of [[-1, group2, group1], [1, group1, group2]]) {
          const ids = tested.filter(point => point.significant && Math.sign(point.log2fc) === sign)
            .map(point => point.feature_id);
          const entry = el(ids.length ? "button" : "span", undefined, ids.length ? "text-button" : "subtle");
          entry.append(el("span", names.get(group)), " ", el("span", `較高 ${ids.length}`));
          if (names.get(group) !== group) entry.dataset.hint = group;
          if (ids.length) {
            entry.type = "button";
            entry.style.color = colors.get(group);
            entry.dataset.hint = `檢閱 ${group} 顯著高於 ${reference} 的 ${ids.length} 個特徵`;
            entry.onclick = () => openFeatures(ids, `${names.get(group)} 高於 ${names.get(reference)}`, entry);
          }
          actions.append(entry);
        }
        return {
          ...scatter({
            label: `${group1} 對 ${group2} 火山圖`,
            xTitle: pair.length > 25 ? "log₂ FC" : `log₂ FC (${pair})`,
            yTitle: "−log₁₀ FDR",
            guides: [{ x: Math.log2(fc) }, { x: -Math.log2(fc) }, { y: -Math.log10(p) }],
            points: tested.map((point) => ({
              x: point.log2fc,
              y: -Math.log10(Math.max(point.p, 1e-300)),
              color: colored.get(point.feature_id) || "var(--group-other)",
              title: `${where(point.feature_id)}\nlog₂ FC ${point.log2fc.toFixed(2)} · FDR ${round(point.p)}`,
              id: point.feature_id,
            })),
            axes,
          }),
          actions,
          note: untested ? `${untested} 個特徵無法檢定，未畫出。` : "",
        };
      }),
    );
  }
  if (features.size) {
    panels.push(
      chartPanel("adductome", "Adductome Map", (axes) => {
        return scatter({
          label: "Adductome Map",
          xTitle: "RT (min)",
          yTitle: "m/z",
          points: [...features.values()]
            .sort((a, b) => (a.area_level || 0) - (b.area_level || 0))
            .map((feature) => ({
              x: feature.rt,
              y: feature.mz,
              color: feature.area_level ? `var(--area-${feature.area_level})` : "var(--group-other)",
              title: `${where(feature.feature_id)} · 中位面積 ${feature.area === null ? "—" : scientific(feature.area)}`,
              id: feature.feature_id,
            })),
          axes,
          areaEdges: result.area_edges,
        });
      }),
    );
  }
  host.replaceChildren(el("div", undefined, "statistics-panels"));
  host.firstElementChild.append(...panels);
  for (const [key, inputs] of Object.entries(axisInputs))
    for (const cell of inputs.row) cell.hidden = !charts[key];
  host.hidden = false;
  showNextAction();
}

export function bindStatistics() {
  $("back-statistics").addEventListener("click", () => {
    arriving = shown?.curation_dir || "";
    if (!featureOrigin()) $("statistics").scrollIntoView({ block: "start" });
    showNextAction();
  });
  buildAxisSettings();
  $("statistics-folder").onclick = () =>
    act(() => api("/api/open-local", { path: $("statistics-output").textContent }));
  document.addEventListener("xic:review-loaded", (event) => followReview(event.detail));
  for (const type of ["input", "change"])
    $("curation-form").addEventListener(type, () => {
      edited = true;
    }, true);
  $("statistics-edit").addEventListener("click", () => {
    const form = $("statistics-form");
    editSettings(form.hidden);
    if (!form.hidden) form.scrollIntoView({ block: "nearest" });
  });
  $("statistics-form").addEventListener("invalid", () => editSettings(true), true);
  $("statistics-form").addEventListener("input", (event) => {
    if (!event.target.closest(".statistics-axes-field")) showNextAction();
  });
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
