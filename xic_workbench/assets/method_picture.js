import { svgNode } from "./analysis_ui.js";

const FLOOR = 29;
const stick = (x, height, role) =>
  svgNode("line", { x1: x, x2: x, y1: FLOOR, y2: FLOOR - height, class: role });
const PICTURES = {
  neutral_loss: () => [
    stick(12, 14, "key"),
    stick(44, 18, "peak"),
    svgNode("path", { d: "M44 6 H13 M17.5 2 L13 6 L17.5 10", class: "mark" }),
  ],
  product_ion: () => [
    stick(9, 8, "peak"),
    stick(20, 13, "peak"),
    stick(33, 19, "key"),
    stick(46, 10, "peak"),
    svgNode("path", { d: "M29 2 H37 L33 7 Z", class: "mark filled" }),
  ],
  delta_mass: () => [
    stick(10, 18, "key"),
    stick(22, 14, "key"),
    stick(34, 16, "key"),
    stick(46, 8, "key"),
    svgNode("path", { d: "M10 8 V4 H46 V8 M22 4 V8 M34 4 V8", class: "mark" }),
  ],
};

export function methodPicture(strategy) {
  const draw = PICTURES[strategy];
  if (!draw) return [];
  const svg = svgNode("svg", { viewBox: "0 0 56 32", class: "method-picture", "aria-hidden": "true" });
  svg.append(svgNode("line", { x1: 2, x2: 54, y1: FLOOR, y2: FLOOR, class: "floor" }), ...draw());
  return [svg];
}
