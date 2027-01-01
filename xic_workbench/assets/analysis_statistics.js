import { analysis, state } from "./analysis_state.js";
import { $, act, api, bindJobButton, el, pathTail, svgNode as svg, ui } from "./analysis_ui.js";
import { featureOrigin, folderKey, openFeatures } from "./workspace.js";

const choices = {
  imputation: [
    ["min", "最小值 ÷ 5", "用該特徵的小值代表缺值"],
    ["median", "中位數", "用該特徵的典型值補缺"],
    ["none", "不補值", "保留缺值"],
  ],
  normalization: [
    ["QCMedianPQN", "PQN（QC 參考）", "以 QC 的中位數為基準校正各針"],
    ["SumNorm", "總和", "依每針的總訊號調整"],
    ["MedianNorm", "中位數", "依每針的訊號中位數調整"],
    ["None", "不標準化", "保留各針的整體強度差異"],
  ],
  transformation: [
    ["LogNorm", "glog2", "用廣義對數壓縮高強度訊號"],
    ["Log10Norm", "glog10", "用廣義對數壓縮高強度訊號"],
    ["CrNorm", "立方根", "對每個數值取立方根"],
    ["None", "不轉換", "保留目前的強度尺度"],
  ],
  scaling: [
    ["ParetoNorm", "Pareto", "減少高變異特徵對 PCA 的影響"],
    ["AutoNorm", "Auto", "讓各特徵以相同的標準差進入 PCA"],
    ["MeanCenter", "平均中心化", "減去各特徵的平均值"],
    ["RangeNorm", "Range", "按各特徵的最大與最小值之差縮放"],
    ["None", "不縮放", "保留各特徵原有的變異幅度"],
  ],
};

function describePreparation() {
  let custom = false;
  for (const [key, options] of Object.entries(choices)) {
    const select = $(`statistics-${key}`);
    select.nextElementSibling.textContent = options.find(([value]) => value === select.value)?.[2] || "";
    custom ||= select.selectedIndex > 0;
  }
  $("statistics-defaults").disabled = !custom;
  $("statistics-plan").textContent = (custom ? "自訂" : "預設") +
    (shown.qc_count ? ` · ${shown.qc_count} 針 QC 只參與前處理` : " · 無 QC，預設用每針總和校正");
}
let shown = null;
let available = false;
let limitation = "";
let saved = "";
let previewReady = false;
let arriving = "";
let asking = null;
let edited = false;
let applied = null;
let previewThresholds = null;
let activePlot = "volcano";
const parentFolder = (path) => (path || "").replace(/[\\/][^\\/]+$/, "");
const sameFolder = (one, other) => folderKey(one) === folderKey(other);

export function offerStatistics({ preview }) {
  previewReady = Boolean(preview);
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
  const draft = current && hasPlots ? settings() : null;
  const preparationChanged = draft && ["imputation", "normalization", "transformation", "scaling"]
    .some(key => JSON.stringify(applied[key]) !== JSON.stringify(draft[key]));
  const thresholds = applied?.analyses.volcano;
  const preview = hasPlots && thresholds &&
    (thresholds.fc_thresh !== $("statistics-fc").valueAsNumber || thresholds.p_thresh !== $("statistics-p").valueAsNumber);
  const pending = Boolean(current && (preview || preparationChanged));
  section.toggleAttribute("data-pending", pending);
  section.toggleAttribute("data-preview", Boolean(preview));
  $("statistics-more").hidden = !hasPlots;
  $("statistics-start").querySelector("span").textContent = hasPlots ? "重新執行統計" : "執行統計";
  $("statistics-edit").hidden = !current;
  $("statistics-start").hidden = !current || (hasPlots && !pending && $("statistics-form").hidden);
  if (!current) editSettings(false);
  const guidance = earlier ? `圖表來自 ${pathTail(folder, 1)}。請先儲存整理結果，再執行統計。`
    : preview && preparationChanged ? "門檻預覽適用所有比較。前處理設定已變更，圖表沿用上次的前處理，重算後另存。"
    : preview ? "門檻預覽適用所有比較，尚未另存。"
    : pending ? "前處理設定已變更。重新執行後更新圖表並另存結果。"
    : hasPlots ? `${shown.groups.reduce((sum, group) => sum + group.count, 0)} 針研究樣本 · QC ${shown.qc_count} 針`
    : !saved ? "先儲存整理結果，再執行統計"
    : current ? comparedGroups(shown).join("、") : "";
  const readFailed = !$("statistics-error").hidden && !available;
  const note = readFailed ? ""
    : earlier || pending ? guidance : limitation || guidance;
  $("statistics-note").textContent = note;
  $("statistics-note").hidden = !note;
  if (arriving && !asking && (available || readFailed) && previewReady && sameFolder(arriving, folder)) {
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
        if (arriving) showNextAction();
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

  describePreparation();
  const comparable = comparedGroups(described).length >= 2;
  previewThresholds = null;
  moveThresholdsToForm();
  $("statistics-thresholds").hidden = !comparable;
  for (const id of volcanoFields) {
    $(id).value = $(id).defaultValue;
    $(id).setCustomValidity("");
  }
  setAvailability(true, comparable ? "" : "火山圖需要兩組");
  editSettings(false);
}

const comparedGroups = (described) => described.groups.map((group) => group.name).filter(Boolean);

function moveThresholdsToForm() {
  $("statistics-restore").hidden = true;
  $("statistics-form").append($("statistics-thresholds"));
}

function editSettings(open) {
  $("statistics-form").hidden = !open;
  $("statistics-edit").setAttribute("aria-expanded", String(open));
  const result = $("statistics-result");
  const anchor = open || result.hidden ? $("statistics-form") : $("statistics-note");
  if (anchor.nextElementSibling !== $("statistics-start")) anchor.after($("statistics-start"));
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
  renderResult(result);
  $("statistics").scrollIntoView({ block: "start" });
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
function plotGroups(root, tags, x, y, left, top, width, height, context, plotFontSize) {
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
        dot.style.setProperty("--group-color", color);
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
  const style = getComputedStyle(document.documentElement);
  const plotFontSize = parseFloat(style.getPropertyValue("--title-size")) * parseFloat(style.fontSize);
  context.font = `${style.getPropertyValue("--weight-emphasis")} ${plotFontSize}px ${style.fontFamily}`;
  const widest = (ticks) => Math.max(0, ...ticks.values.map(v => context.measureText(tickLabel(v)).width));
  const xWidth = widest(xTicks);
  const W = 820, H = 380, T = 20;
  const L = Math.max(60, Math.ceil(widest(yTicks)) + 30);
  const right = Math.max(16, Math.ceil(xWidth / 2) + 2);
  const legendWidth = areaEdges ? Math.max(84, ...areaEdges.map(v => context.measureText(scientific(v)).width + 20)) : 0;
  const IW = W - L - right - legendWidth, IH = H - T - 54;
  const x = (v) => L + ((v - x0) / (x1 - x0)) * IW;
  const y = (v) => T + IH - ((v - y0) / (y1 - y0)) * IH;
  const xStride = Math.ceil((xWidth + 10) * (x1 - x0) / (IW * xTicks.step));
  const yStride = Math.ceil((plotFontSize + 7) * (y1 - y0) / (IH * yTicks.step));
  const clip = `statistics-clip-${++clipCount}`;
  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": `${label}，左右鍵切換資料點` });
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
  const handles = svg("g");
  const moveGuides = guides.map(guide => {
    const vertical = guide.x !== undefined;
    const rule = svg("line", { class: "plot-guide" });
    const handle = svg("circle", { r: 8, class: vertical ? "plot-handle x" : "plot-handle y" });
    handle.dataset.hint = vertical ? "拖曳調整倍數" : "拖曳調整 FDR";
    inside.append(rule);
    handles.append(handle);
    const input = $(guide.field);
    let initial;
    handle.onpointerdown = event => {
      if (event.button !== 0 || input.disabled || !previewThresholds) return;
      initial = input.value;
      handle.setPointerCapture(event.pointerId);
      event.preventDefault();
    };
    handle.onpointercancel = () => {
      input.value = initial;
      previewThresholds();
      showNextAction();
    };
    handle.onpointermove = event => {
      if (!handle.hasPointerCapture(event.pointerId) || input.disabled) return;
      const pos = new DOMPoint(event.clientX, event.clientY).matrixTransform(root.getScreenCTM().inverse());
      const clamp = v => Math.max(0, Math.min(1, v));
      const value = vertical
        ? 2 ** Math.max(0, guide.sign * (x0 + clamp((pos.x - L) / IW) * (x1 - x0)))
        : 10 ** -Math.max(0, y1 - clamp((pos.y - T) / IH) * (y1 - y0));
      if (value > 0 && Number.isFinite(value)) {
        input.value = round(value);
        previewThresholds();
        showNextAction();
      }
    };
    return () => {
      const value = input.valueAsNumber;
      const px = vertical ? x(guide.sign * Math.log2(value)) : L;
      const py = vertical ? T : y(-Math.log10(value));
      for (const [key, v] of Object.entries({ x1: px, x2: vertical ? px : L + IW, y1: py, y2: vertical ? T + IH : py }))
        rule.setAttribute(key, v);
      handle.setAttribute("cx", px);
      handle.setAttribute("cy", py);
      const outside = px < L || px > L + IW || py < T || py > T + IH;
      handle.toggleAttribute("hidden", outside);
      return outside;
    };
  });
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
    point.mark = mark;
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
  root.append(handles);
  const actions = tags.length ? plotGroups(root, tags, x, y, L, T, IW, IH, context, plotFontSize) : null;
  if (areaEdges) root.append(areaScale(areaEdges, L + IW + right, T, plotFontSize));
  const updateGuides = () => moveGuides.map(move => move()).some(Boolean);
  return { root, actions, updateGuides, scale: { x: [x0, x1, xTicks.step], y: [y0, y1, yTicks.step] } };
}

const superscript = (text) => [...text].map((c) => "⁰¹²³⁴⁵⁶⁷⁸⁹⁻"["0123456789-".indexOf(c)]).join("");
function scientific(value) {
  if (value === 0) return "0";
  const power = Math.floor(Math.log10(Math.abs(value)));
  return `${(value / 10 ** power).toFixed(1)}×10${superscript(String(power))}`;
}
function areaScale(edges, x, T, plotFontSize) {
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
const charts = {};
const round = (value) => String(Number(value.toPrecision(3)));
function axisEditor(key, label) {
  const editor = el("details", undefined, "statistics-axes-field");
  const reset = el("button", "恢復自動", "text-button");
  reset.type = "button";
  const inputs = {};
  const grid = el("div", undefined, "statistics-axes");
  grid.append(el("span"), ...["最小", "最大", "間距"].map(name => el("span", name)));
  for (const axis of ["x", "y"]) {
    grid.append(el("span", axis.toUpperCase()));
    for (const [part, name] of [["min", "最小"], ["max", "最大"], ["step", "間距"]]) {
      const input = el("input");
      input.type = "number";
      input.step = "any";
      input.value = axisChoices[key][axis][part] ?? "";
      input.setAttribute("aria-label", label + " " + axis.toUpperCase() + " " + name);
      input.onchange = () => {
        if (!input.value) delete axisChoices[key][axis][part];
        else axisChoices[key][axis][part] = input.valueAsNumber;
        saveAxes();
        charts[key]();
      };
      inputs[axis + "-" + part] = input;
      grid.append(input);
    }
  }
  reset.onclick = () => {
    axisChoices[key] = { x: {}, y: {} };
    for (const input of Object.values(inputs)) input.value = "";
    saveAxes();
    charts[key]();
  };
  editor.append(el("summary", "座標軸"), grid, reset);
  return { editor, inputs };
}
function loadAxes() {
  const saved = state.config.preferences.statistics_axes?.[folderKey(shown.curation_dir)] || {};
  for (const key of Object.keys(axisChoices))
    axisChoices[key] = { x: { ...saved[key]?.x }, y: { ...saved[key]?.y } };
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
  section.dataset.plot = key;
  const { editor, inputs } = axisEditor(key, label);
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
    editor.hidden = !scale;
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
  section.append(heading, plot, notes, editor, dialog);
  render();
  return section;
}
function panel(key, title, body) {
  const section = el("section", undefined, "statistics-plot");
  section.dataset.plot = key;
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
  describePreparation();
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
  applied = settings();
  moveThresholdsToForm();
  previewThresholds = null;
  $("statistics-folder").dataset.hint = result.output_dir;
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
  } else if (pca) panels.push(panel("pca", "PCA", el("p", unavailable(pca), "subtle")));
  const features = new Map(result.features.map((feature) => [feature.feature_id, feature]));
  const where = (id) => `m/z ${features.get(id).mz.toFixed(4)} · RT ${features.get(id).rt.toFixed(2)} min`;
  const comparisons = result.methods.volcano?.comparisons || [];
  if (comparisonShown >= comparisons.length) comparisonShown = 0;
  if (comparisons.length) {
    const names = window.XicUI.distinctLabels(comparisons.flatMap(c => [c.group1, c.group2]), 14);
    const first = comparisons[0];
    let title = `${names.get(first.group1)} / ${names.get(first.group2)}`;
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
      title.append(picker);
    }
    panels.push(
      chartPanel("volcano", title, (axes) => {
        const comparison = comparisons[comparisonShown];
        previewThresholds = null;
        if (!comparison.points) return { root: el("p", unavailable(comparison), "subtle"), scale: null };
        const { group1, group2, metrics } = comparison;
        const pair = `${names.get(group1)} / ${names.get(group2)}`;
        const points = comparison.points
          .filter(point => point.log2fc !== null && point.p !== null)
          .map(point => ({
            x: point.log2fc,
            y: -Math.log10(Math.max(point.p, 1e-300)),
            color: "var(--group-other)",
            title: `${where(point.feature_id)}\nlog₂ FC ${point.log2fc.toFixed(2)} · FDR ${round(point.p)}`,
            id: point.feature_id,
            source: point,
          }));
        const untested = comparison.points.length - points.length;
        const fc = $("statistics-fc").valueAsNumber;
        const p = $("statistics-p").valueAsNumber;
        const chart = scatter({
          label: `${group1} 對 ${group2} 火山圖`,
          xTitle: pair.length > 25 ? "log₂ FC" : `log₂ FC (${pair})`,
          yTitle: "−log₁₀ FDR",
          guides: [
            ...[-1, 1].map(sign => ({ x: sign * Math.log2(fc), sign, field: "statistics-fc" })),
            { y: -Math.log10(p), field: "statistics-p" },
          ],
          points,
          axes,
        });
        const actions = el("span", undefined, "volcano-groups");
        const status = el("span", undefined, "volcano-status");
        status.setAttribute("aria-live", "polite");
        const sides = [group2, group1].map((group, index) => {
          const reference = index ? group2 : group1;
          const entry = el("button", undefined, "text-button");
          entry.type = "button";
          entry.style.setProperty("--group-color", colors.get(group));
          const count = el("span");
          entry.append(el("span", names.get(group)), " ", count);
          return { group, reference, entry, count };
        });
        actions.append(sides[0].entry, status, sides[1].entry);
        previewThresholds = () => {
          const fold = $("statistics-fc").valueAsNumber;
          const fdr = $("statistics-p").valueAsNumber;
          const preview = fold !== metrics.fc_thresh || fdr !== metrics.p_thresh;
          const cutoff = Math.log2(fold);
          const ids = [[], []];
          const outside = chart.updateGuides();
          for (const { x, source, mark, id } of points) {
            const hit = preview ? Math.abs(x) >= cutoff && source.p < fdr : source.significant;
            const side = x > 0 ? 1 : 0;
            if (hit && x !== 0) ids[side].push(id);
            const color = hit && x !== 0 ? colors.get(sides[side].group) : "var(--group-other)";
            if (mark && mark.getAttribute("fill") !== color) mark.setAttribute("fill", color);
          }
          const text = preview ? "門檻預覽 · 尚未另存" : "拖曳空心圓調整門檻";
          if (status.textContent !== text) status.textContent = text;
          sides.forEach(({ group, reference, entry, count }, i) => {
            count.textContent = `較高 ${ids[i].length}`;
            entry.disabled = !ids[i].length;
            const prefix = preview ? "預覽 · " : "";
            entry.dataset.hint = `${prefix}${group} 高於 ${reference} 的 ${ids[i].length} 個特徵`;
            entry.onclick = () => openFeatures(ids[i], `${prefix}${names.get(group)} 高於 ${names.get(reference)}`, entry);
          });
          return outside;
        };
        previewThresholds();
        return { ...chart, actions, note: untested ? `${untested} 個特徵無法檢定，未畫出。` : "" };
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
  const tabs = el("div", undefined, "statistics-tabs secondary-tabs");
  const titles = { volcano: "組間差異 · 火山圖", pca: "樣本分群 · PCA", adductome: "特徵分布 · Adductome Map" };
  const buttons = new Map();
  function selectPlot(key) {
    activePlot = key;
    for (const plot of panels) {
      plot.hidden = plot.dataset.plot !== key;
      buttons.get(plot.dataset.plot).setAttribute("aria-pressed", String(!plot.hidden));
    }
  }
  for (const [key, text] of Object.entries(titles)) {
    if (!panels.some(panel => panel.dataset.plot === key)) continue;
    const [purpose, label] = text.split(" · ");
    const button = el("button", label, "ghost");
    button.dataset.hint = purpose;
    button.setAttribute("aria-label", text);
    button.type = "button";
    button.onclick = () => selectPlot(key);
    buttons.set(key, button);
    tabs.append(button);
  }
  if (panels.length) selectPlot(buttons.has(activePlot) ? activePlot : buttons.keys().next().value);
  host.replaceChildren(el("div", undefined, "statistics-panels"));
  host.firstElementChild.append(...panels);
  if (panels.length > 1) host.prepend(tabs);
  const volcano = host.querySelector('[data-plot="volcano"] h3');
  if (volcano) {
    $("statistics-restore").hidden = false;
    volcano.append($("statistics-thresholds"));
  }
  host.hidden = false;
  editSettings(false);
  showNextAction();
}

export function bindStatistics() {
  $("back-statistics").addEventListener("click", () => {
    if ($("back-statistics").ariaDisabled === "true") return;
    arriving = shown?.curation_dir || "";
    if (!featureOrigin()) $("statistics").scrollIntoView({ block: "start" });
    showNextAction();
  });

  $("statistics-folder").onclick = () =>
    act(() => api("/api/open-local", { path: $("statistics-folder").dataset.hint }));
  document.addEventListener("xic:review-loaded", (event) => followReview(event.detail));
  for (const type of ["input", "change"])
    $("curation-form").addEventListener(type, () => {
      edited = true;
    }, true);
  $("statistics-edit").addEventListener("click", () => {
    const form = $("statistics-form");
    editSettings(form.hidden);
    showNextAction();
    if (!form.hidden) form.scrollIntoView({ block: "nearest" });
  });
  $("statistics-form").addEventListener("invalid", () => editSettings(true), true);
  for (const id of volcanoFields) {
    const input = $(id);
    input.addEventListener("focus", () => { input.dataset.previous = input.value; });
    input.addEventListener("input", () => {
      input.setCustomValidity(id === "statistics-p" && input.valueAsNumber <= 0 ? "FDR 須大於 0" : "");
      if (volcanoFields.every(key => $(key).validity.valid)) {
        if (previewThresholds?.()) charts.volcano();
        showNextAction();
      }
    });
    input.addEventListener("change", () => {
      if (!input.validity.valid) {
        const label = id === "statistics-fc" ? "倍數須至少為 1" : "FDR 須大於 0 且不超過 1";
        input.value = input.dataset.previous;
        input.setCustomValidity("");
        ui.toast(`${label}，已還原為 ${input.value}。`, "error");
      }
      previewThresholds?.();
      showNextAction();
    });
  }
  $("statistics-restore").onclick = () => {
    const volcano = applied.analyses.volcano;
    $("statistics-fc").value = volcano.fc_thresh;
    $("statistics-p").value = volcano.p_thresh;
    charts.volcano();
    showNextAction();
  };
  $("statistics-defaults").onclick = () => {
    for (const key of Object.keys(choices)) $(`statistics-${key}`).selectedIndex = 0;
    describePreparation();
    showNextAction();
  };
  $("statistics-form").addEventListener("input", (event) => {
    if (event.target.matches("select")) describePreparation();
    showNextAction();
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
