import { esc, groupKey } from "./analysis_sample_groups.js";

export function bindGroupPicker($, dot) {
  const input = $("group"), list = $("known"), field = $("groupField");
  let names, mixed, cleared, active;
  function mark() {
    field.querySelector(".group-swatch")?.remove();
    const key = groupKey(input.value);
    const match = names.find(name => groupKey(name) === key);
    if (match) field.insertAdjacentHTML("afterbegin", dot(match));
  }
  function close() {
    active = -1;
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  function show(filter) {
    const text = input.value.trim();
    const key = groupKey(text);
    const choices = names.filter(name => !filter || groupKey(name).includes(key));
    const options = choices.map(name => [name, dot(name) + esc(name)]);
    if (!filter || !text) options.unshift(["", "未分組"]);
    if (text && key && !names.some(name => groupKey(name) === key))
      options.push([text, "＋ 新增組別「" + esc(text) + "」"]);
    list.innerHTML = options.map(([name, label], i) =>
      `<div role="option" id="sample-option-${i}" data-value="${esc(name)}" aria-selected="${groupKey(name) === key && (!mixed || cleared || text !== "")}">${label}</div>`
    ).join("");
    active = -1;
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    input.removeAttribute("aria-activedescendant");
    list.scrollTop = 0;
  }
  function open() {
    input.focus({ preventScroll: true });
    input.select();
    show(false);
  }
  function choose(option) {
    input.value = option.dataset.value;
    cleared = !input.value;
    if (cleared) input.placeholder = "未分組";
    mark();
    close();
    input.focus({ preventScroll: true });
  }
  $("groupToggle").onclick = () => list.hidden ? open() : close();
  input.onclick = () => {
    if (list.hidden) open();
  };
  input.oninput = () => {
    cleared = false;
    mark();
    show(true);
  };
  list.onmousedown = e => e.preventDefault();
  list.onclick = e => {
    const option = e.target.closest('[role="option"]');
    if (option) choose(option);
  };
  input.onkeydown = e => {
    if (e.isComposing) return;
    if (e.key === "Tab") close();
    if (e.key === "Enter" && active >= 0) {
      e.preventDefault();
      choose(list.children[active]);
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    if (list.hidden) show(false);
    const options = list.children;
    if (!options.length) return;
    options[active]?.removeAttribute("data-active");
    active = active < 0 ? (e.key === "ArrowDown" ? 0 : options.length - 1)
      : (active + (e.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
    const option = options[active];
    option.setAttribute("data-active", "");
    input.setAttribute("aria-activedescendant", option.id);
    option.scrollIntoView({ block: "nearest" });
  };
  return {
    open,
    close,
    reset(group, varied, colors) {
      names = [...colors.keys()];
      mixed = varied;
      cleared = false;
      input.defaultValue = input.value = mixed ? "" : group;
      input.placeholder = mixed ? "維持各組" : "未分組";
      mark();
    },
    change() {
      const value = input.value.trim();
      return value !== input.defaultValue || (mixed && cleared) ? value : undefined;
    },
  };
}
