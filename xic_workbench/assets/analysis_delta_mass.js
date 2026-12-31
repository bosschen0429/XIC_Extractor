import { button, el, svgNode } from "./analysis_ui.js";

export function ionName(offset) {
  return `${offset < 0 ? "-" : "+"}${Math.abs(offset).toFixed(4)}`;
}
export function formatOffset(offset) {
  return `${offset < 0 ? "-" : "+"}${Math.abs(offset)}`;
}
export function formatOffsets(ions) {
  return ions
    .filter(ion => Number.isFinite(ion.offset_mz))
    .map(ion => formatOffset(ion.offset_mz))
    .join(", ");
}
export function parseOffsets(text) {
  const parts = String(text || "")
    .split(/[,，]/)
    .map((part) => part.trim())
    .filter(Boolean);
  const values = parts.map(Number);
  return values.every(Number.isFinite) ? values : null;
}
export function formatRatioRange(ion) {
  const show = (value) => String(Number(Number(value).toPrecision(4)));
  return ion.ratio_min === ion.ratio_max
    ? show(ion.ratio_min)
    : `${show(ion.ratio_min)}–${show(ion.ratio_max)}`;
}
export function parseRatioRange(text) {
  const match = String(text)
    .trim()
    .match(/^([0-9]*\.?[0-9]+(?:e[+-]?\d+)?)\s*(?:[–~\-－～]\s*([0-9]*\.?[0-9]+(?:e[+-]?\d+)?))?$/i);
  if (!match) return null;
  const low = Number(match[1]);
  const high = match[2] === undefined ? low : Number(match[2]);
  return low > 0 && high >= low ? [low, high] : null;
}
export function newIon(offset, defaults = {}) {
  return {
    label: offset === null ? "" : ionName(offset),
    offset_mz: offset,
    ratio_min: 0.1,
    ratio_max: 10,
    compare_shape: true,
    ...defaults,
  };
}
export function ionsForOffsets(offsets, existing = []) {
  const kept = new Map(existing.map(ion => [ion.offset_mz, ion]));
  return offsets.map(offset => {
    const ion = kept.get(offset);
    kept.delete(offset);
    return ion ?? newIon(offset);
  });
}
const unreadableRatios = new WeakMap();
function chargeSpacings(ions, charges) {
  const offsets = ions
    .map((ion) => ion.offset_mz)
    .filter((offset) => Number.isFinite(offset))
    .sort((a, b) => a - b);
  const lines = charges
    .filter((charge) => charge > 1 && offsets.length)
    .map(
      (charge) =>
        `${charge}+ 的 m/z 間距：${offsets.map((offset) => formatOffset(Number((offset / charge).toFixed(4)))).join("、")}`,
    );
  return `搜尋電荷 ${charges.map((charge) => `${charge}+`).join("、")}；離子在 m/z 上相隔質量差 ÷ 電荷。${lines.join("；")}`;
}
export function ionProblem(ions, { allowNegative, charges, skipBlank = false }) {
  const offsetName = charges ? "質量差" : "Δm/z";
  const names = new Set();
  for (const [index, ion] of ions.entries()) {
    const issue = (message, column = 0) => ({
      index, column, message: `第 ${index + 1} 個伴隨離子：${message}`,
    });
    if (unreadableRatios.has(ion))
      return issue("強度比請填下限–上限（如 0.2–0.8）或單一數字。", 1);
    if (skipBlank && ion.offset_mz === null) continue;
    if (!Number.isFinite(ion.offset_mz)) return issue(`請填寫${offsetName}。`);
    if (!allowNegative && ion.offset_mz <= 0)
      return issue(`${offsetName}須大於 0（基準為最輕離子）。`);
    if (ion.offset_mz === 0) return issue(`${offsetName}不可為 0（0 是基準離子）。`);
    if (!(ion.ratio_min > 0 && ion.ratio_max >= ion.ratio_min))
      return issue("強度比須大於 0。", 1);
    if (names.has(ion.label)) return issue(`兩個伴隨離子的${offsetName}取 4 位小數後相同。`);
    names.add(ion.label);
  }
  return null;
}

export function showIonProblem(root, problem, focus = false) {
  const error = root.querySelector(".inline-status");
  const message = problem?.message ?? "";
  if (error.textContent !== message) error.textContent = message;
  error.hidden = !problem;
  root.querySelector("[aria-invalid]")?.removeAttribute("aria-invalid");
  if (!problem) return;
  const row = root.querySelectorAll("tr:has(td)")[problem.index];
  const input = row.cells[problem.column].querySelector("input");
  input.setAttribute("aria-invalid", "true");
  if (focus) input.focus();
}

export function deltaMassEditor(options) {
  const root = el("div", undefined, "delta-editor");
  const offsetName = options.charges ? "質量差" : "Δm/z";
  const render = () => {
    const table = el("table", undefined, "method-ion-table delta-ion-table");
    const head = el("tr");
    for (const [text, cls, detail] of [
      [options.charges ? "質量差 Da" : "Δm/z", "num", "伴隨 − 基準"],
      [`強度比（${options.ratioRequired ? "超出即排除" : "只記錄"}）`, "num", "伴隨 ÷ 基準"],
      ...(options.showShape ? [["比對峰形", "center"]] : []),
      ["", ""],
    ]) {
      const cell = el("th", text, cls);
      if (detail) cell.append(el("span", detail));
      head.append(cell);
    }
    const caption = el("caption", options.base);
    table.append(caption, head);
    options.ions.forEach((ion, index) => {
      const where = `第 ${index + 1} 個伴隨離子`;
      const row = el("tr");
      const offset = el("input");
      offset.inputMode = "decimal";
      offset.placeholder = "例 +6.0201";
      offset.value = ion.offset_mz === null ? "" : formatOffset(ion.offset_mz);
      offset.setAttribute("aria-label", `${offsetName}（${where}）`);
      offset.addEventListener("change", () => {
        const value = offset.value.trim() === "" ? null : Number(offset.value);
        if (value !== ion.offset_mz) {
          ion.offset_mz = Number.isFinite(value) ? value : null;
          if (ion.offset_mz !== null) ion.label = ionName(ion.offset_mz);
        }
        if (ion.offset_mz !== null) offset.value = formatOffset(ion.offset_mz);
        changed();
      });
      const ratio = el("input");
      ratio.value = unreadableRatios.get(ion) ?? formatRatioRange(ion);
      ratio.setAttribute("aria-label", `強度比範圍（${where}）`);
      ratio.addEventListener("change", () => {
        const range = parseRatioRange(ratio.value);
        ratio.setCustomValidity(range ? "" : "請輸入 0.2–0.8 或單一數字");
        if (range) {
          [ion.ratio_min, ion.ratio_max] = range;
          unreadableRatios.delete(ion);
        } else unreadableRatios.set(ion, ratio.value);
        changed();
      });
      const cells = [[offset, "num"], [ratio, "num"]];
      if (options.showShape) {
        const shape = el("input");
        shape.type = "checkbox";
        shape.checked = ion.compare_shape;
        shape.setAttribute("aria-label", `比對峰形（${where}）`);
        shape.addEventListener("change", () => {
          ion.compare_shape = shape.checked;
          changed();
        });
        const toggle = el("label");
        toggle.append(shape);
        cells.push([toggle, "center"]);
      }
      for (const [node, cls] of cells) {
        const td = el("td", undefined, cls);
        td.append(node);
        row.append(td);
      }
      const removeCell = el("td");
      const remove = button(
        "",
        () => {
          options.ions.splice(index, 1);
          changed(true);
          const left = root.querySelectorAll(".icon-button");
          (left[Math.min(index, left.length - 1)] ?? root.querySelector(".delta-add")).focus();
        },
        "icon-button",
        "x",
      );
      remove.setAttribute("aria-label", `移除${where}`);
      remove.dataset.hint = "移除";
      removeCell.append(remove);
      row.append(removeCell);
      table.append(row);
    });
    const scroll = el("div", undefined, "table-scroll");
    scroll.append(table);
    const add = button("＋ 伴隨離子", () => {
      options.ions.push(newIon(null));
      changed(true);
      root.querySelector("tr:last-child input")?.focus();
    });
    add.classList.add("delta-add");
    const error = el("p", "", "inline-status error");
    error.setAttribute("role", "alert");
    const parts = [];
    if (options.charges?.some((charge) => charge > 1))
      parts.push(
        el("p", chargeSpacings(options.ions, options.charges), "subtle delta-spacing"),
      );
    const controls = el("div", undefined, "delta-controls");
    if (!options.ions.length && options.optional) {
      controls.append(add);
      root.replaceChildren(controls);
      return;
    }
    controls.append(...parts, scroll, add, error);
    root.replaceChildren(controls, previewPlot(options.ions, options));
    showIonProblem(root, ionProblem(options.ions, { ...options, skipBlank: true }));
  };
  const changed = (structural = false) => {
    options.onChange?.();
    if (structural) render();
    else {
      showIonProblem(root, ionProblem(options.ions, options));
      const spacing = root.querySelector(".delta-spacing");
      if (spacing) spacing.textContent = chargeSpacings(options.ions, options.charges);
      root.querySelector(".delta-plot")?.replaceWith(
        previewPlot(options.ions, options),
      );
    }
  };
  render();
  return root;
}

export function previewPlot(ions, { baseMz = null, charges } = {}) {
  const shown = ions.filter((ion) => Number.isFinite(ion.offset_mz));
  const points = [
    { label: "基準", offset: 0, low: 1, high: 1 },
    ...shown.map((ion) => ({
      label: ion.label,
      offset: ion.offset_mz,
      low: ion.ratio_min,
      high: ion.ratio_max,
    })),
  ];
  const width = 520;
  const height = 170;
  const pad = { left: 44, right: 16, top: 12, bottom: 34 };
  const offsets = points.map((p) => p.offset);
  let [x0, x1] = [Math.min(...offsets), Math.max(...offsets)];
  const span = Math.max(x1 - x0, 1);
  x0 -= span * 0.12;
  x1 += span * 0.12;
  const ratios = points.flatMap((p) => [p.low, p.high]);
  const y0 = Math.log10(Math.min(0.05, ...ratios) / 1.5);
  const y1 = Math.log10(Math.max(10, ...ratios) * 1.5);
  const x = (v) =>
    pad.left + ((v - x0) / (x1 - x0)) * (width - pad.left - pad.right);
  const y = (v) =>
    pad.top +
    (1 - (Math.log10(v) - y0) / (y1 - y0)) * (height - pad.top - pad.bottom);
  const svg = svgNode("svg", {
    viewBox: `0 0 ${width} ${height}`,
    class: "delta-plot",
    role: "img",
    "aria-label": `伴隨離子預覽：橫軸${charges ? "質量差（Da）" : " m/z"}，縱軸強度比（對數）`,
  });
  const floor = height - pad.bottom;
  svg.append(
    svgNode("line", { x1: pad.left, x2: width - pad.right, y1: floor, y2: floor, class: "axis" }),
    svgNode("line", { x1: pad.left, x2: pad.left, y1: pad.top, y2: floor, class: "axis" }),
  );
  for (const tick of [0.1, 1, 10]) {
    if (Math.log10(tick) < y0 || Math.log10(tick) > y1) continue;
    svg.append(
      svgNode("line", { x1: pad.left, x2: width - pad.right, y1: y(tick), y2: y(tick), class: "grid" }),
      svgNode("text", { x: pad.left - 6, y: y(tick) + 4, class: "tick", "text-anchor": "end" }, String(tick)),
    );
  }
  for (const point of points) {
    const px = x(point.offset);
    const mid = Math.sqrt(point.low * point.high);
    if (point.high > point.low)
      svg.append(
        svgNode("rect", {
          x: px - 7,
          y: y(point.high),
          width: 14,
          height: Math.max(2, y(point.low) - y(point.high)),
          class: "band",
        }),
      );
    svg.append(
      svgNode("line", { x1: px, x2: px, y1: floor, y2: y(mid), class: point.offset === 0 ? "stick base" : "stick" }),
      svgNode(
        "text",
        { x: px, y: floor + 14, class: "tick", "text-anchor": "middle" },
        baseMz === null
          ? point.offset === 0
            ? "Δ 0"
            : formatOffset(point.offset)
          : (baseMz + point.offset).toFixed(4),
      ),
      svgNode("text", { x: px, y: floor + 28, class: "tick", "text-anchor": "middle" }, point.label),
    );
  }
  return svg;
}
