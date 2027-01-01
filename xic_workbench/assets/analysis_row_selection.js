import { el } from "./analysis_ui.js";

export function createRowSelection(options) {
  const startSelector = options.startSelector || options.rowSelector;
  const selection = {
    keys: new Set(),
    anchor: null,
    cursor: null,
    clear() {
      selection.keys = new Set();
      selection.anchor = null;
    },
    set(keys) {
      selection.keys = new Set(keys);
    },
    retain(known) {
      selection.keys = new Set([...selection.keys].filter((key) => known.has(key)));
      if (!known.has(selection.anchor)) selection.anchor = null;
    },
    click(key, event) {
      selection.cursor = key;
      if (event.shiftKey && selection.anchor !== null) {
        for (const each of between(selection.anchor, key)) selection.keys.add(each);
      } else if (event.ctrlKey || event.metaKey) {
        if (!selection.keys.delete(key)) selection.keys.add(key);
        selection.anchor = key;
      } else {
        const only = selection.keys.size === 1 && selection.keys.has(key);
        selection.keys = only ? new Set() : new Set([key]);
        selection.anchor = key;
      }
      options.onChange();
    },
  };
  const between = (from, to) => {
    const order = options.order();
    const [a, b] = [order.indexOf(from), order.indexOf(to)].sort((x, y) => x - y);
    return a < 0 ? [] : order.slice(a, b + 1);
  };
  let drag = null;
  let suppressDragClick = false;

  function start(event) {
    suppressDragClick = false;
    const origin = event.target.closest(startSelector);
    if (!origin || event.button !== 0 || event.shiftKey) return;
    const box = options.box();
    const bounds = box.getBoundingClientRect();
    drag = {
      box,
      band: null,
      y0: event.clientY - bounds.top + box.scrollTop,
      base: event.ctrlKey || event.metaKey ? new Set(selection.keys) : new Set(),
      last: null,
      moved: false,
    };
    event.preventDefault();
    box.focus({ preventScroll: true });
  }
  function move(event) {
    if (!drag) return;
    const { box } = drag;
    const bounds = box.getBoundingClientRect();
    const y = event.clientY - bounds.top + box.scrollTop;
    if (!drag.moved && Math.abs(y - drag.y0) < 4) return;
    if (!drag.moved) {
      drag.moved = true;
      drag.band = el("div", undefined, "select-band");
      box.append(drag.band);
    }
    if (event.clientY > bounds.bottom - 28) box.scrollTop += 14;
    else if (event.clientY < bounds.top + 28) box.scrollTop -= 14;
    const y1 = Math.max(
      0,
      Math.min(event.clientY - bounds.top + box.scrollTop, box.scrollHeight),
    );
    const top = Math.min(drag.y0, y1);
    const bottom = Math.max(drag.y0, y1);
    drag.band.style.top = `${top}px`;
    drag.band.style.height = `${bottom - top}px`;
    const hit = new Set(drag.base);
    for (const tr of box.querySelectorAll(options.rowSelector)) {
      const rect = tr.getBoundingClientRect();
      const a = rect.top - bounds.top + box.scrollTop;
      if (a + rect.height > top && a < bottom) {
        const key = options.keyOf(tr);
        hit.add(key);
        drag.last = key;
      }
    }
    selection.keys = hit;
    options.onChange();
  }
  function end() {
    if (!drag) return;
    const ended = drag;
    drag = null;
    ended.band?.remove();
    if (ended.moved && ended.last !== null) {
      selection.anchor = selection.cursor = ended.last;
      suppressDragClick = true;
    }
  }
  function onClick(event) {
    const tr = event.target.closest(options.rowSelector);
    if (!tr || !event.target.closest(startSelector)) return;
    if (suppressDragClick && event.detail > 0) {
      suppressDragClick = false;
      return;
    }
    selection.click(options.keyOf(tr), event);
  }
  function step(order, direction, extend) {
    const at = order.indexOf(selection.cursor);
    const last = order.length - 1;
    const next =
      at < 0 ? (direction > 0 ? 0 : last) : Math.max(0, Math.min(last, at + direction));
    if (!order[next]) return;
    selection.cursor = order[next];
    if (!extend || !order.includes(selection.anchor)) selection.anchor = order[next];
    selection.keys = new Set(between(selection.anchor, selection.cursor));
    options.onChange();
    [...options.box().querySelectorAll(options.rowSelector)]
      .find((tr) => options.keyOf(tr) === selection.cursor)
      ?.scrollIntoView({ block: "nearest" });
  }
  function onKeyDown(event) {
    if (event.target !== options.box() || event.altKey) return;
    const order = options.order();
    const command = event.ctrlKey || event.metaKey;
    const direction = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (command && event.key.toLowerCase() === "a") {
      selection.keys = new Set(order);
      options.onChange();
    } else if (!command && direction) step(order, direction, event.shiftKey);
    else return;
    event.preventDefault();
  }
  function onEscape(event) {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (event.currentTarget.querySelector(":popover-open")) return;
    if (event.target.type === "search" && event.target.value) return;
    if (!options.onEscape?.()) {
      if (!selection.keys.size) return;
      selection.clear();
      options.onChange();
    }
    event.preventDefault();
  }
  selection.bind = (rows) => {
    options.box().addEventListener("keydown", onKeyDown);
    rows.closest("dialog").addEventListener("keydown", onEscape);
    rows.addEventListener("pointerdown", start);
    rows.addEventListener("click", onClick);
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", end);
  };
  return selection;
}
