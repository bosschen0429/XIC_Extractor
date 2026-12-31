import { svgNode } from "./analysis_ui.js";

const FLOOR = 29;
const SPAN = 25;
const share = (value) => Math.min(1, Math.max(0, Number(value) || 0));
const rise = (value) => FLOOR - SPAN * share(value);
const block = (x, value, role, width = 9) =>
  svgNode("rect", { x, y: rise(value), width, height: FLOOR - rise(value), class: role });
const tank = (x, value, role) => [block(x, 1, "whole"), block(x, value, role)];
const limit = (value, from, to) =>
  svgNode("line", { x1: from, x2: to, y1: rise(value), y2: rise(value), class: "limit" });
const above = (value, part) => share(value) + (1 - share(value)) * part;

function picture(width, meaning, marks) {
  const svg = svgNode("svg", {
    viewBox: `0 0 ${width} 32`, class: "curation-picture", role: "img", "aria-label": meaning,
  });
  svg.style.aspectRatio = `${width} / 32`;
  svg.append(
    svgNode("title", {}, meaning),
    svgNode("line", { x1: 1, x2: width - 1, y1: FLOOR, y2: FLOOR, class: "floor" }),
    ...marks,
  );
  return svg;
}

export function compoundPicture(meaning) {
  const ions = [[10, 1, "keep"], [18, 0.5, "drop"], [26, 0.22, "drop"], [58, 0.62, "drop"], [66, 0.3, "drop"]];
  return picture(76, meaning, ions.map(([x, height, role]) => block(x, height, role, 3)));
}

const GATES = {
  stable: ({ stable_min: low }, groups) => [
    groups === 1 ? "這一組的檢出率達門檻就保留" : "至少兩組的檢出率達門檻就保留",
    [
      ...(groups === 1 ? [[24, 0.6]] : [[14, 0.75], [33, 0.35]])
        .flatMap(([x, part]) => tank(x, above(low, part), "keep")),
      limit(low, 4, 52),
    ],
  ],
  mnar: ({ mnar_high: high, mnar_low: low }) => [
    "一組檢出率高、另一組檢出率低就保留",
    [
      ...tank(14, above(high, 0.6), "keep"),
      ...tank(33, share(low) / 2, "keep"),
      limit(high, 8, 29),
      limit(low, 27, 48),
    ],
  ],
  qc: ({ qc_min: low }) => [
    "QC 檢出率不到門檻就移除",
    [...tank(24, share(low) / 2, "drop"), limit(low, 4, 52)],
  ],
};

export function gatePicture(gate, values, groups) {
  const draw = GATES[gate];
  if (!draw) return [];
  const [meaning, marks] = draw(values, groups);
  return [picture(56, meaning, marks)];
}
