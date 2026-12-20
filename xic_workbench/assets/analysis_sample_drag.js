import { parseIds, study } from "./analysis_sample_groups.js";
export function bindSampleDrag({ dialog, $, draft, picked, paint, assign }) {
  const board = $("rows");
  let dragging = null;

  let marquee = null;
  function markMembers(next) {
    if (next.size === picked.size && [...next].every((i) => picked.has(i)))
      return;
    picked.clear();
    for (const i of next) picked.add(i);
    paint();
  }
  function updateBox() {
    const m = marquee,
      b = board.getBoundingClientRect();
    const x = Math.min(b.right, Math.max(b.left, m.mx)),
      y = Math.min(innerHeight, b.bottom, Math.max(0, b.top, m.my));
    const x0 = b.left + m.x,
      y0 = b.top + m.y - board.scrollTop;
    const left = Math.min(x0, x),
      right = Math.max(x0, x),
      top = Math.min(y0, y),
      bottom = Math.max(y0, y);
    const visibleTop = Math.max(top, b.top);
    Object.assign($("selectionBox").style, {
      left: left + "px",
      top: visibleTop + "px",
      width: right - left + "px",
      height: Math.max(0, Math.min(bottom, b.bottom) - visibleTop) + "px",
    });
    const next = new Set(m.add ? m.original : []);
    for (const el of board.querySelectorAll(".member[draggable=true]")) {
      const r = el.getBoundingClientRect();
      if (r.right > left && r.left < right && r.bottom > top && r.top < bottom)
        next.add(+el.dataset.index);
    }
    markMembers(next);
  }
  function scrollBox() {
    const m = marquee;
    if (!m || !m.active) return;
    const b = board.getBoundingClientRect(),
      before = board.scrollTop;
    const dy =
      Math.max(0, m.my - Math.min(innerHeight, b.bottom) + 18) -
      Math.max(0, Math.max(0, b.top) + 18 - m.my);
    board.scrollTop +=
      Math.sign(dy) * Math.min(13, Math.ceil(Math.abs(dy) / 3));
    if (board.scrollTop !== before) updateBox();
    m.frame = requestAnimationFrame(scrollBox);
  }
  function stopBox(cancel = false) {
    const m = marquee;
    if (!m) return;
    marquee = null;
    cancelAnimationFrame(m.frame);
    if (board.hasPointerCapture(m.id)) board.releasePointerCapture(m.id);
    board.classList.remove("selecting");
    $("selectionBox").hidden = true;
    if (cancel) markMembers(m.original);
    else if (!m.active && !m.add) markMembers(new Set());
    $("note").textContent = $("note").dataset.normal;
  }
  board.addEventListener("pointerdown", (e) => {
    if (
      board.inert ||
      marquee ||
      dragging ||
      !e.isPrimary ||
      e.button !== 0 ||
      e.pointerType === "touch"
    )
      return;
    if (
      !e.target.closest(".panel") ||
      e.target.closest("button,input,select,label,.line,.options,.packtitle")
    )
      return;
    e.preventDefault();
    $("popover").hidePopover();
    const b = board.getBoundingClientRect();
    marquee = {
      id: e.pointerId,
      x: e.clientX - b.left,
      y: e.clientY - b.top + board.scrollTop,
      originX: e.clientX,
      originY: e.clientY,
      original: new Set(picked),
      add: e.ctrlKey || e.metaKey,
    };
    board.setPointerCapture(e.pointerId);
  });
  board.addEventListener("pointermove", (e) => {
    const m = marquee;
    if (!m || e.pointerId !== m.id) return;
    m.mx = e.clientX;
    m.my = e.clientY;
    if (!m.active) {
      if (Math.hypot(m.mx - m.originX, m.my - m.originY) < 4) return;
      m.active = true;
      board.classList.add("selecting");
      $("selectionBox").hidden = false;
      m.frame = requestAnimationFrame(scrollBox);
    }
    updateBox();
  });
  board.addEventListener("pointerup", (e) => {
    if (e.pointerId === marquee?.id) stopBox();
  });
  for (const type of ["pointercancel", "lostpointercapture"])
    board.addEventListener(type, (e) => {
      if (e.pointerId === marquee?.id) stopBox(true);
    });
  window.addEventListener("blur", () => stopBox(true));

  function endMove() {
    if (!dragging) return;
    dragging = null;
    for (const el of board.querySelectorAll(".moving,.possible,.over"))
      el.classList.remove("moving", "possible", "over");
    $("ghost").remove();
    $("note").textContent = $("note").dataset.normal;
    paint();
  }
  board.ondragstart = (e) => {
    const source = e.target.closest("[draggable=true]");
    if (board.inert || !source || !e.dataTransfer) {
      e.preventDefault();
      return;
    }
    const i = +source.dataset.index;
    const ids = source.dataset.members
      ? parseIds(source.dataset.members)
      : picked.has(i)
        ? [...picked]
        : [i];
    const rows = draft.rows;
    const adding = ids.some((k) => rows[k].excluded);
    if (
      !ids.every(
        (k) =>
          study(rows[k]) &&
          (!rows[k].excluded ||
            (adding &&
              board.querySelector(
                '.available .member[data-index="' + k + '"]',
              ))),
      )
    ) {
      e.preventDefault();
      return;
    }
    const targets = [
      ...board.querySelectorAll(".pack[data-destination]"),
    ].filter(
      (el) =>
        (!adding || rows[+el.dataset.destination].group) &&
        ids.some(
          (k) =>
            rows[k].excluded ||
            rows[k].group !== rows[+el.dataset.destination].group,
        ),
    );
    if (!targets.length) {
      e.preventDefault();
      return;
    }
    const ghost = document.createElement("div");
    ghost.id = "sample-ghost";
    ghost.textContent =
      ids.length === 1 ? rows[ids[0]].raw_stem : ids.length + " 針";
    dialog.append(ghost);
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("application/x-sample-move", String(ids.length));
    e.dataTransfer.setDragImage(ghost, 10, 15);
    dragging = { ids, adding };
    for (const el of targets) el.classList.add("possible");
    for (const el of board.querySelectorAll(".member"))
      if (ids.includes(+el.dataset.index)) el.classList.add("moving");
    $("picked").hidden = true;
    $("note").hidden = false;
    $("note").textContent =
      (adding ? "勾選並移入 " : "移動 ") + ids.length + " 針";
  };
  function indicate(target) {
    const old = board.querySelector(".pack.over");
    if (old === target) return;
    old?.classList.remove("over");
    target?.classList.add("over");
    $("note").textContent =
      (dragging.adding ? "勾選並移入 " : "") +
      dragging.ids.length +
      " 針" +
      (target
        ? " → " +
          (draft.rows[+target.dataset.destination].group || "未分組")
        : "");
  }
  board.ondragover = (e) => {
    if (!dragging) return;
    const target = e.target.closest(".pack.possible");
    indicate(target);
    if (!target) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
  };
  board.ondragleave = (e) => {
    if (dragging && !board.contains(e.relatedTarget)) indicate(null);
  };
  board.ondrop = (e) => {
    if (!dragging) return;
    e.preventDefault();
    const target = e.target.closest(".pack.possible"),
      ids = dragging.ids;
    endMove();
    if (!target) return;
    const group = draft.rows[+target.dataset.destination].group;
    picked.clear();
    assign(ids, { group, include: true });
    for (const el of board.querySelectorAll(".member"))
      if (ids.includes(+el.dataset.index)) el.classList.add("arrived");
  };
  document.addEventListener("dragend", endMove);

  return {
    get active() {
      return !!(marquee || dragging);
    },
    cancel() {
      stopBox(true);
      endMove();
    },
  };
}
