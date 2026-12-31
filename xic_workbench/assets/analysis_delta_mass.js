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
const ratioDefaults = { ratio_min: 0.1, ratio_max: 10 };
export function newIon(offset, defaults = {}) {
  return {
    label: offset === null ? "" : ionName(offset),
    offset_mz: offset,
    ...ratioDefaults,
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
export function ionProblem(ions, { allowNegative, charges, baseMz, skipBlank = false }) {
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
    if (baseMz > 0 && baseMz + ion.offset_mz <= 0) return issue("伴隨離子的 m/z 須大於 0。");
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
  if (focus) {
    const details = input.closest("details");
    if (details) details.open = true;
    if (problem.column === 1) root.querySelector(".ratio-toggle[aria-pressed=false]")?.click();
    input.focus();
  }
}

export function deltaMassEditor(options) {
  const root = el("div", undefined, "delta-editor");
  const offsetName = options.charges ? "質量差" : "Δm/z";
  const plot = () => previewPlot(options.ions, { ...options, quantifier: options.quantifier?.() });
  const custom = ion => unreadableRatios.has(ion) || ion.ratio_min !== ratioDefaults.ratio_min || ion.ratio_max !== ratioDefaults.ratio_max;
  let ratios = options.ratioRequired || options.ions.some(custom);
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
      offset.addEventListener("input", () => {
        const value = offset.value.trim() === "" ? null : Number(offset.value);
        if (value !== ion.offset_mz) {
          const selected = options.quantifier?.() === ion.label;
          ion.offset_mz = Number.isFinite(value) ? value : null;
          if (ion.offset_mz !== null) {
            ion.label = ionName(ion.offset_mz);
            if (selected) options.renameQuantifier(ion.label);
          }
        }
        changed();
      });
      offset.addEventListener("change", () => {
        if (ion.offset_mz !== null) offset.value = formatOffset(ion.offset_mz);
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
    const controls = el("div", undefined, "delta-controls");
    if (!options.ions.length && options.optional) {
      controls.append(add);
      root.replaceChildren(controls);
      return;
    }
    const actions = el("div", undefined, "delta-actions");
    actions.append(add);
    if (!options.ratioRequired) {
      const toggle = button("強度比只記錄", () => {
        ratios = !ratios;
        toggle.setAttribute("aria-pressed", ratios);
        table.classList.toggle("hide-ratio", !ratios);
      }, "text-button ratio-toggle");
      toggle.dataset.hint = "顯示或隱藏強度比範圍，不用來排除候選";
      toggle.setAttribute("aria-pressed", ratios);
      table.classList.toggle("hide-ratio", !ratios);
      actions.append(toggle);
    }
    controls.append(scroll, actions, error);
    if (options.details) {
      options.details.querySelector(".delta-controls")?.remove();
      options.details.querySelector("summary").after(controls);
      root.replaceChildren(plot(), options.details);
    } else root.replaceChildren(controls, plot());
    showIonProblem(root, ionProblem(options.ions, { ...options, skipBlank: true }));
  };
  const changed = (structural = false) => {
    options.onChange?.();
    if (structural) render();
    else {
      showIonProblem(root, ionProblem(options.ions, options));
      root.querySelector(".delta-plot")?.replaceWith(plot());
    }
  };
  render();
  return root;
}

function previewPlot(ions, { baseMz, charges, quantifier, selectIon }) {
  const target = !charges;
  const plot = el("div", undefined, "delta-plot");
  const points = [{ label: "reference", name: target ? "目標" : "基準", offset: 0 }];
  ions.forEach((ion, index) => {
    if (!Number.isFinite(ion.offset_mz)) return;
    points.push({ label: ion.label, name: "伴隨 " + (index + 1), offset: ion.offset_mz, ion });
  });
  if (target && (!baseMz || points.some(p => baseMz + p.offset <= 0))) {
    plot.append(el("p", "目標與伴隨離子的 m/z 都須大於 0。", "subtle"));
    return plot;
  }
  const tracks = charges ?? [1];
  const offsets = points.map(p => p.offset / Math.min(...tracks));
  const lo = Math.min(...offsets), hi = Math.max(...offsets);
  const width = target ? 460 : 980, left = target ? 61 : 90;
  const half = target ? 58 : 51;
  const scale = (width - left - 65) / (hi - lo || 1);
  const svg = svgNode("svg", {
    role: target ? "img" : "group",
    "aria-label": target ? "預期 m/z 位置" : "依電荷預覽 m/z 間距，選擇定量離子",
  });
  let top = 0;
  for (const charge of tracks) {
    const ends = [];
    const row = svgNode("g");
    if (!target) row.append(svgNode("text", { x: 4, y: top + 38, class: "charge" }, charge + "+"));
    for (const p of [...points].sort((a, b) => a.offset - b.offset)) {
      const offset = p.offset / charge;
      const x = left + (offset - lo) * scale;
      let lane = ends.findIndex(end => end <= x - half);
      if (lane < 0) lane = ends.length;
      ends[lane] = x + half;
      const y = top + lane * 69;
      if (lane) row.append(svgNode("path", { d: `M${x} ${top + 45}V${y + 1}`, class: "axis" }));
      const selected = p.label === (target ? "reference" : quantifier);
      const value = target ? (baseMz + offset).toFixed(4) : offset ? formatOffset(Number(offset.toPrecision(6))) : "Δ 0";
      const title = p.name + (selected ? " · 定量" : "");
      const mark = svgNode("g", {
        transform: `translate(${x} ${y})`, class: "ion-mark" + (selected ? " chosen" : ""),
        "text-anchor": "middle",
      });
      if (!target) {
        mark.setAttribute("role", "button");
        mark.setAttribute("tabindex", "0");
        mark.setAttribute("aria-pressed", selected);
        mark.setAttribute("aria-label", `${charge}+ ${p.name} ${value} m/z`);
        mark.dataset.hint = p.ion ? "強度須為基準的 " + formatRatioRange(p.ion) + " 倍" : "最輕的離子";
        mark.onclick = () => selectIon(p.label, charge);
        mark.onkeydown = event => {
          if (event.key !== "Enter" && event.key !== " ") return;
          event.preventDefault();
          mark.onclick();
        };
      }
      mark.append(
        svgNode("rect", { x: 1 - half, y: 2, width: half * 2 - 2, height: 65, rx: 6 }),
        svgNode("text", { y: 19 }, title),
        svgNode("path", { d: "M0 25V45" }),
        svgNode("text", { y: 61, class: "tick" }, value),
      );
      row.append(mark);
    }
    svg.append(svgNode("path", { d: `M${left - 54} ${top + 45}H${width - 10}`, class: "axis" }), row);
    top += ends.length * 69 + 6;
  }
  svg.setAttribute("viewBox", `0 0 ${width} ${top}`);
  plot.append(svg);
  const note = target
    ? "預期 m/z · 須找到伴隨離子" + (ions.some(i => i.compare_shape) ? "，勾選時還須符合峰形" : "")
    : "預期 m/z 間距 · 點選離子定量，強度比不符會排除候選";
  plot.append(el("p", note, "subtle"));
  return plot;
}
