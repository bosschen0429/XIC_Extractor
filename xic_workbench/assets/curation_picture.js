import { svgNode } from "./analysis_ui.js";

const FLOOR = 29;
const SPAN = 25;
const share = (value) => Math.min(1, Math.max(0, Number(value) || 0));
const rise = (value) => FLOOR - SPAN * share(value);
const block = (x, value, role, width = 9) =>
  svgNode("rect", { x, y: rise(value), width, height: FLOOR - rise(value), class: role });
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
