import { node } from "./workspace_ui.js";

const JOIN = { all: "且", any: "或" };

function termName([name], kind, companions) {
  const shown = name.replaceAll("_", " ");
  if (kind !== companions?.kind) return shown;
  const pattern = shown.toLowerCase() === kind.toLowerCase()
    ? "" : `${shown[0].toUpperCase()}${shown.slice(1)} `;
  return `${pattern}基準＋${companions.count} 離子`;
}

function token(kind, terms, companions) {
  const box = node("span", undefined, "condition-token");
  box.append(node("b", kind), ...terms.map((term) => node("span", termName(term, kind, companions))));
  return box;
}

function parts(rule, companions) {
  const kinds = Map.groupBy(rule.terms, ([, [kind]]) => kind);
  const boxes = [...kinds].flatMap(([kind, terms]) => rule.mode === "any"
    ? [[token(kind, terms, companions)]]
    : terms.map((term) => [token(kind, [term], companions)]));
  for (const group of rule.groups) {
    const inner = parts(group, companions);
    boxes.push(inner.length > 1 && group.mode !== rule.mode ? ["（", ...inner, "）"] : inner);
  }
  return boxes.flatMap((box, index) => (index ? [JOIN[rule.mode], ...box] : box));
}

function details(method) {
  const list = node("dl");
  const add = (label, value) => list.append(node("dt", label), node("dd", value));
  for (const { kind, source, targets, unit } of method.observations) {
    const values = targets.filter(({ value }) => typeof value === "number")
      .map(({ name, value }) => `${name.replaceAll("_", " ")} ${Number(value.toFixed(5))} ${unit}`);
    add(`${kind} · ${source === "any" ? "全部來源" : source}`, values.join("、") || "同一 RT 一起出現的離子");
  }
  for (const text of method.parameters) list.append(node("dd", text, "condition-parameter"));
  return list;
}

function quantifier({ quantification }) {
  if (!quantification || quantification.member === "reference") return [];
  const { member } = quantification;
  return [node("span", member === "none" ? "不定量" : `定量 ${member}`)];
}

export function methodCondition(methods) {
  const distinct = [...Map.groupBy(methods, (method) =>
    JSON.stringify([method.rule, method.quantification])).values()];
  const button = node("button", undefined, "method-condition");
  button.type = "button";
  const panel = node("div", undefined, "condition-details");
  panel.popover = "auto";
  distinct.forEach((same, index) => {
    const [method] = same;
    const companions = method.members && {
      kind: method.observations[0].kind, count: method.members.length - 1,
    };
    if (index) button.append(node("span", "／"));
    if (distinct.length > 1) button.append(node("span", same.map(({ batch }) => batch).join("、")));
    button.append(...parts(method.rule, companions), ...quantifier(method));
  });
  const settings = Map.groupBy(methods, (method) => JSON.stringify([method.observations, method.parameters]));
  for (const same of settings.values()) {
    if (settings.size > 1) panel.append(node("strong", same.map(({ batch }) => batch).join("、")));
    panel.append(details(same[0]));
  }
  button.setAttribute("aria-label", `分析條件 ${[...button.childNodes].map((part) =>
    part.children?.length ? [...part.children].map((cell) => cell.textContent).join(" ") : part.textContent).join(" ")}`);
  button.popoverTargetElement = panel;
  panel.addEventListener("toggle", ({ newState }) => {
    if (newState !== "open") return;
    const box = button.getBoundingClientRect();
    panel.style.left = `${Math.max(8, Math.min(box.left, innerWidth - panel.offsetWidth - 8))}px`;
    panel.style.top = `${box.bottom + 6}px`;
  });
  return [button, panel];
}
