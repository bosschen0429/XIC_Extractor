import { node } from "./workspace_ui.js";

const OPERATORS = {
  all: { symbol: "∩", word: "且", meaning: "都要符合" },
  any: { symbol: "∪", word: "或", meaning: "任一即可" },
};

export function operator(mode) {
  const { symbol, meaning } = OPERATORS[mode];
  const mark = node("i", symbol, "condition-operator");
  mark.dataset.hint = meaning;
  mark.setAttribute("aria-hidden", "true");
  return mark;
}

export function operatorNote(mode) {
  const note = node("span", undefined, "operator-note");
  note.append(operator(mode), OPERATORS[mode].meaning);
  return note;
}

export function operatorChoice(id, label, mode, change) {
  const group = node("div", undefined, "operator-choice");
  group.id = id;
  group.setAttribute("role", "radiogroup");
  group.setAttribute("aria-label", label);
  for (const [value, { meaning }] of Object.entries(OPERATORS)) {
    const option = node("label");
    const input = node("input");
    input.type = "radio";
    input.name = id;
    input.value = value;
    input.checked = value === mode;
    input.addEventListener("change", () => change(value));
    option.append(input, operator(value), node("span", meaning));
    group.append(option);
  }
  return group;
}

function termName([name], kind, companions) {
  const shown = name.replaceAll("_", " ");
  if (kind !== companions?.kind) return shown;
  const pattern = shown.toLowerCase() === kind.toLowerCase()
    ? "" : `${shown[0].toUpperCase()}${shown.slice(1)} `;
  return `${pattern}基準＋${companions.count} 離子`;
}

const joined = (mode, parts) => parts.flatMap((part, index) => index ? [operator(mode), ...part] : part);

function token(kind, terms, mode, companions) {
  const box = node("span", undefined, "condition-token");
  box.append(node("b", kind),
    ...joined(mode, terms.map((term) => [node("span", termName(term, kind, companions))])));
  return box;
}

function parts(rule, companions) {
  const kinds = Map.groupBy(rule.terms, ([, [kind]]) => kind);
  const boxes = [...kinds].map(([kind, terms]) => [token(kind, terms, rule.mode, companions)]);
  for (const group of rule.groups) {
    const inner = parts(group, companions);
    boxes.push(inner.length > 1 && group.mode !== rule.mode
      ? [node("span", "("), ...inner, node("span", ")")] : inner);
  }
  return joined(rule.mode, boxes);
}

function spoken(element) {
  if (element.children.length) return [...element.children].map(spoken).join(" ");
  const read = Object.values(OPERATORS).find(({ symbol }) => symbol === element.textContent);
  return read ? read.word : element.textContent;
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
  const used = Object.keys(OPERATORS)
    .filter((mode) => button.textContent.includes(OPERATORS[mode].symbol));
  if (used.length) {
    const legend = node("p");
    legend.append(...used.map(operatorNote));
    panel.append(legend);
  }
  const settings = Map.groupBy(methods, (method) => JSON.stringify([method.observations, method.parameters]));
  for (const same of settings.values()) {
    if (settings.size > 1) panel.append(node("strong", same.map(({ batch }) => batch).join("、")));
    panel.append(details(same[0]));
  }
  button.setAttribute("aria-label", `分析條件 ${spoken(button)}`);
  button.popoverTargetElement = panel;
  panel.addEventListener("toggle", ({ newState }) => {
    if (newState !== "open") return;
    const box = button.getBoundingClientRect();
    panel.style.left = `${Math.max(8, Math.min(box.left, innerWidth - panel.offsetWidth - 8))}px`;
    panel.style.top = `${box.bottom + 6}px`;
  });
  return [button, panel];
}
