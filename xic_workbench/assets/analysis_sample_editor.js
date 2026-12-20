import {
  buckets,
  esc,
  parseIds,
  previewGroups,
  sampleFamilies,
  study,
  tokenize,
} from "./analysis_sample_groups.js";
import { bindSampleDrag } from "./analysis_sample_drag.js";
import { bindSampleKeywords } from "./analysis_sample_keywords.js";

export function createSampleEditor({ roleLabels, lock }) {
  const dialog = document.getElementById("sample-editor");
  const $ = (id) => document.getElementById("sample-" + id);
  const roles = Object.values(roleLabels);
  let db,
    rows = [],
    tree = [],
    editIds,
    source,
    analyzed,
    mode;
  const picked = new Set();
  const drag = bindSampleDrag({
    dialog,
    $,
    rows: () => rows,
    picked,
    paint,
    assign,
  });
  const closeKeywords = bindSampleKeywords({
    dialog,
    $,
    rows: () => rows,
    tree: () => tree,
    draft: () => db,
    allIds: () => allIds(),
    picked,
    paint,
    save,
    render,
  });
  const triangle =
    '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7"><path d="M5 3l5 5-5 5"/></svg>';
  const pen =
    '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M3 10L11 2 14 5 6 13 2 14Z M9 4L12 7"/></svg>';

  const svg = (d) =>
    '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="' +
    d +
    '" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>';

  function load(set, page, analysisRoles) {
    source = set;
    mode = page === "targeted" ? "Targeted" : "Untargeted";
    analyzed = new Set(analysisRoles);
    closeKeywords();
    picked.clear();
    rows = set.rows.map((r) => ({
      file: r.raw_stem,
      role: roleLabels[r.sample_role],
      keep: set.source !== "raw" && !r.excluded,
      groupInput: r.group || "",
      ...tokenize(r.raw_stem),
    }));
    tree = sampleFamilies(rows);
    for (const set of tree.flatMap((f) => f.sets)) {
      for (const i of set.ids) rows[i].pattern = set.key;
    }
    db = {
      rules: {},
      open: new Set(),
      compact: new Set(
        tree
          .filter((f) => f.ids.some((i) => rows[i].groupInput))
          .map((f) => f.ids[0]),
      ),
      history: [],
    };
    $("rows").scrollTop = 0;
    render();
  }
  function values(r) {
    return {
      sample_role: r.role.toLowerCase(),
      group: r.group,
      excluded: !r.keep,
    };
  }
  function patches() {
    const out = new Map();
    rows.forEach((row, i) => {
      const before = source.rows[i],
        changes = values(row);
      if (row.groupInput === (before.group || "")) delete changes.group;
      for (const key of Object.keys(changes)) {
        if (changes[key] === (before[key] ?? (key === "group" ? "" : false)))
          delete changes[key];
      }
      if (Object.keys(changes).length) out.set(row.file, changes);
    });
    return Object.fromEntries(out);
  }
  function save() {
    db.history.push({
      data: rows.map((r) => [r.keep, r.role, r.groupInput]),
      rules: structuredClone(db.rules),
      open: new Set(db.open),
      compact: new Set(db.compact),
    });
  }
  function restore() {
    const h = db.history.pop();
    if (!h) return;
    rows.forEach((r, i) => {
      [r.keep, r.role, r.groupInput] = h.data[i];
    });
    db.rules = h.rules;
    db.open = h.open;
    db.compact = h.compact;
    picked.clear();
    render();
  }
  const used = (r) => r.keep && analyzed.has(r.role.toLowerCase());
  const allIds = () => rows.map((_, i) => i);
  function hasOptions(f) {
    return (
      f.sets.length <= 2 &&
      f.sets.some((s) => s.axis.length && s.ids.some((i) => study(rows[i])))
    );
  }
  function applyRule(i, rule) {
    const r = rows[i];
    if (!r.keep || !study(r)) return;
    rule.pending.delete(i);
    r.groupInput = rule.columns.map((j) => r.parts[j]).join(" · ");
  }
  function check(ids, keep, scope = "") {
    save();
    for (const i of ids) {
      const r = rows[i];
      r.keep = keep;
      const rule = db.rules[r.pattern];
      if (rule?.pending.has(i)) applyRule(i, rule);
    }
    if (scope === "all") {
      db.open.clear();
      const main = tree.find(hasOptions);
      if (keep && main) db.open.add(main.ids[0]);
    }
    if (scope === "family") {
      const f = tree.find((f) => f.ids[0] === ids[0]);
      if (keep && (hasOptions(f) || db.compact.has(ids[0])))
        db.open.add(ids[0]);
      if (!keep) db.open.delete(ids[0]);
    }
    render();
  }
  function assign(ids, role, group, include = false) {
    save();
    for (let i of ids) {
      const r = rows[i];
      const rule = db.rules[r.pattern];
      if (include) r.keep = true;
      if (role) r.role = role;
      if (!study(r)) {
        if (role && r.role !== roleLabels[source.rows[i].sample_role])
          r.groupInput = "";
      } else if (group !== undefined) {
        rule?.pending.delete(i);
        r.groupInput = group;
      } else if (role && rule && (!r.group || rule.pending.has(i))) {
        applyRule(i, rule);
      }
    }
    render();
  }
  function column(set, j) {
    const basis = db.rules[set.key]?.columns || [];
    const next = basis.includes(j)
      ? basis.filter((v) => v !== j)
      : [...basis, j].sort((a, b) => a - b);
    save();
    const rule = { columns: next, pending: new Set(set.ids) };
    db.rules[set.key] = rule;
    for (const i of set.ids) applyRule(i, rule);
    picked.clear();
    render();
  }
  function label(ids) {
    const groups = new Set(ids.map((i) => rows[i].group).filter(Boolean));
    if (!groups.size) return "未分組";
    if (groups.size === 1 && ids.every((i) => rows[i].group))
      return [...groups][0];
    return groups.size + " 組";
  }
  function line(ids, title, canOpen = false, options = "", root = false) {
    const id = ids[0],
      open = canOpen && db.open.has(id);
    const n = ids.filter((i) => rows[i].keep).length;
    const types = new Set(ids.map((i) => rows[i].role));
    const one = types.size === 1 ? rows[id].role : "";
    const subjects = ids.filter((i) => study(rows[i]));
    const active = subjects.filter((i) => rows[i].keep);
    const members = active.length ? active : subjects;
    const group = label(members);
    const name = esc(title),
      compact = db.compact.has(id);
    const checkbox = `<input type="checkbox" aria-label="選取 ${name}" ${n === ids.length ? "checked" : n ? "data-some" : ""}>`;
    let groupControl = '<span class="dash">—</span>';
    if (subjects.length) {
      groupControl = `<button class="byHand ${group === "未分組" ? "" : "mark"}" data-members="${members}" title="指定組別">${esc(group)}${pen}</button>`;
      if (open)
        groupControl =
          compact || subjects.some((i) => rows[i].group)
            ? `<button class="switchView" data-id="${id}">${compact ? "依檔名檢視" : "依組別檢視"}</button>`
            : "";
    }
    let content;
    if (root) {
      const detail = canOpen
        ? `<button class="file" aria-expanded="${open}" aria-label="${open ? "收合" : "展開"} ${name}" title="查看樣本">${triangle}</button>`
        : `<button data-index="${id}" class="single" aria-label="編輯 ${name}" title="編輯這一針">${pen}</button>`;
      content = `<label class="checkName">${checkbox}<span>${name}</span></label>${detail}`;
    } else {
      const file =
        ids.length === 1
          ? `<button class="file single" data-index="${id}">${name}</button>`
          : `<span class="file">${name}</span>`;
      content = checkbox + (options || file);
    }
    const choices = roles
      .map((k) => `<option ${k === one ? "selected" : ""}>${k}</option>`)
      .join("");
    return `<div class="grid line ${n ? "" : "off"} ${open ? "open" : ""}" data-ids="${ids}">
      <div class="name">${content}</div>
      <div class="count">${n && n < ids.length ? n + "/" : ""}${ids.length}</div>
      <select class="role ${one === "QC" ? "qc" : ""}" aria-label="${name} 類型">
        ${one ? "" : "<option disabled selected>多種</option>"}${choices}
      </select>
      <div>${groupControl}</div>
    </div>`;
  }
  function preview(s) {
    const hasGroup =
      s.combined &&
      s.ids.some((k) => rows[k].keep && study(rows[k]) && rows[k].group);
    const offer = (i) => hasGroup && study(rows[i]) && !rows[i].keep;
    const ids = s.ids,
      selected = ids.some((i) => rows[i].keep),
      memberName = (i) => rows[i].file.slice(s.prefix.length) || rows[i].file;
    function member(i, text) {
      const r = rows[i];
      const drag = offer(i)
        ? 'draggable="true" title="拖入組別即可勾選"'
        : r.keep && study(r)
          ? 'draggable="true" title="拖曳換組，點一下編輯"'
          : "";
      const muted = !r.keep && selected && !offer(i);
      return `<button ${drag} class="member ${/^\d+$/.test(text) ? "num" : ""} ${muted ? "muted" : ""}" data-index="${i}" aria-label="${esc(r.file)}">${esc(text)}</button>`;
    }
    const packs = buckets(rows, ids, (r) =>
      JSON.stringify([
        r.keep,
        r.keep || !selected || s.combined ? r.role : "",
        (r.keep || !selected) && study(r) ? r.group : "",
      ]),
    ).sort((a, b) => {
      const rank = (g) => (!rows[g[0]].keep ? 2 : !study(rows[g[0]]) ? 1 : 0);
      return rank(a) - rank(b) || a[0] - b[0];
    });
    const uniform = packs.length === 1,
      flat = uniform && !rows[ids[0]].group;
    const cols = (n) => (n < 5 ? n : 3);
    const cards = packs
      .map((p) => {
        const available = offer(p[0]),
          head = rows[p[0]],
          name = available
            ? "未勾選"
            : !head.keep && selected
              ? "已排除"
              : !study(head)
                ? head.role
                : head.group || "未分組";
        const named = (head.keep || !selected) && study(head);
        const runs = new Map();
        for (const i of p) {
          const text = memberName(i),
            m = text.match(/^(.*?)(\d+)$/u);
          const key = m ? m[1] : "";
          if (!runs.has(key)) runs.set(key, []);
          runs.get(key).push(i);
        }
        const units = [...runs].map(([stem, items]) => {
          const buttons = items
            .map((i) => member(i, memberName(i).slice(stem.length)))
            .join("");
          return { stem, buttons };
        });
        const a = units[0];
        const brief =
          named &&
          head.group &&
          units.length === 1 &&
          a.stem &&
          a.stem
            .split(/[-+_.\s]+/)
            .filter(Boolean)
            .join(" · ") === name &&
          p.length <= 5;
        const movable = named && head.keep;
        const destination = movable ? ' data-destination="' + p[0] + '"' : "";
        const handle = movable
          ? 'draggable="true" title="拖曳整組，點一下修改組名"'
          : 'title="修改組名"';
        const count = brief ? "" : `<span>${p.length} 針</span>`;
        const heading = esc(name) + count;
        let caption = "";
        if (available)
          caption = `<button class="packtitle" draggable="true" data-members="${p}" title="拖入組別即可勾選">${heading}</button>`;
        else if (!flat)
          caption = named
            ? `<button class="packtitle" ${handle} data-members="${p}">${heading}</button>`
            : `<div class="packtitle">${heading}</div>`;
        if (brief)
          return `<div class="pack tight"${destination}>${caption}<div class="files">${a.buttons}</div></div>`;
        const lines = units
          .map((u) => {
            const stem = u.stem
              ? `<span class="base">${esc(u.stem)}</span>`
              : "";
            return `<div class="sampleLine">${stem}<div class="files">${u.buttons}</div></div>`;
          })
          .join("");
        return `<div class="pack ${available ? "available" : ""}"${destination}>${caption}<div class="runs" style="--n:${uniform ? cols(units.length) : 1}">${lines}</div></div>`;
      })
      .join("");
    return `<div class="groups" style="--n:${cols(packs.length)}">${cards}</div>`;
  }
  function panel(f) {
    if (db.compact.has(f.ids[0]))
      return (
        '<div class="panel combined">' +
        preview({ ids: f.ids, prefix: "", combined: true }) +
        "</div>"
      );
    return (
      '<div class="panel">' +
      f.sets
        .map((s, num) => {
          const a = s.ids;
          if (a.length === 1)
            return (
              '<div class="' +
              (num ? "separate" : "") +
              '">' +
              line(a, rows[a[0]].file) +
              "</div>"
            );
          const keys = db.rules[s.key]?.columns || [];
          const subjects = a.filter((i) => study(rows[i]));
          const controls =
            subjects.some((i) => rows[i].keep) && s.axis.length
              ? s.axis
                  .map((c) => {
                    const text =
                      c.values.slice(0, 4).map(esc).join(" / ") +
                      (c.values.length > 4 ? " …" : "");
                    const chosen = keys.includes(c.j);
                    return (
                      '<button class="axis" data-axis="' +
                      c.j +
                      '" aria-pressed="' +
                      chosen +
                      '" title="' +
                      esc(c.values.join("、")) +
                      '">' +
                      svg(chosen ? "M2 8l4 4L14 4" : "M3 8h10M8 3v10") +
                      text +
                      "</button>"
                    );
                  })
                  .join("")
              : "";
          const sharedName = s.prefix.replace(/[-+_.\s]+$/, "");
          const options = controls
            ? '<div class="options"><strong>分組依據</strong>' +
              controls +
              "</div>"
            : "";
          const own =
            f.sets.length > 1
              ? line(
                  a,
                  sharedName && sharedName !== f.name
                    ? sharedName + "…"
                    : f.name + " 系列",
                  false,
                  options,
                )
              : options;
          return (
            '<div data-pattern="' +
            s.key +
            '" class="' +
            (num ? "separate" : "") +
            '">' +
            own +
            preview(s) +
            "</div>"
          );
        })
        .join("") +
      "</div>"
    );
  }
  function render() {
    drag.cancel();
    previewGroups(rows);
    $("popover").hidePopover();
    const active = rows.filter(used),
      dropped = rows.filter((r) => !r.keep).length,
      excludedRole = rows.length - dropped - active.length;
    const selected = rows.length - dropped;
    $("stats").innerHTML = !rows.length
      ? "<span>請先選擇 RAW 資料夾</span>"
      : !selected
        ? '<span class="zero">尚未選取樣本</span>'
        : "<span><strong>分析 " +
          active.length +
          "</strong> 針</span>" +
          (dropped ? "<span>排除 " + dropped + "</span>" : "") +
          (excludedRole
            ? '<span title="此分析模式不處理的類型">類型不納入 ' +
              excludedRole +
              "</span>"
            : "");
    $("all").disabled = !rows.length;
    $("query").disabled = !rows.length;
    $("all").checked = !!rows.length && !dropped;
    $("all").indeterminate = selected > 0 && dropped > 0;
    $("total").textContent = rows.length + " 針";
    $("undo").disabled = !db.history.length;
    $("done").disabled = !active.length;
    $("reset").disabled = !db.history.length;
    let nGroups = new Set(
      active.filter((r) => study(r) && r.group).map((r) => r.group),
    ).size;
    $("note").textContent =
      roles
        .map((k) => {
          let n = active.filter((r) => r.role === k).length;
          return n ? k + " " + n : "";
        })
        .filter(Boolean)
        .join(" · ") + (nGroups ? "　｜　" + nGroups + " 組" : "");
    if (!selected) $("note").textContent = "";
    else if (!active.length) $("note").textContent = "所選類型未納入 " + mode;
    $("note").dataset.normal = $("note").textContent;
    const box = $("rows"),
      top = box.scrollTop;
    box.innerHTML = tree
      .map(
        (f) =>
          '<div class="family">' +
          line(f.ids, f.name, f.ids.length > 1, "", true) +
          (db.open.has(f.ids[0]) ? panel(f) : "") +
          "</div>",
      )
      .join("");
    for (const c of box.querySelectorAll("[data-some]")) c.indeterminate = true;
    box.scrollTop = top;
    paint();
    lock();
  }
  function paint() {
    for (let b of $("rows").querySelectorAll("[data-index]"))
      b.setAttribute("aria-pressed", picked.has(+b.dataset.index));
    const ids = [...picked];
    $("picked").hidden = !ids.length;
    $("note").hidden = !!ids.length;
    if (!ids.length) return;
    $("picked").innerHTML =
      "<strong>已選 " +
      ids.length +
      ' 針</strong><button data-action="modify">類型與組別</button><button data-action="toggle">' +
      (ids.every((i) => !rows[i].keep) ? "選取" : "排除") +
      '</button><button data-action="clear">取消</button>';
  }

  function editor(ids, el, groupOnly = false) {
    editIds = ids;
    const single = ids.length === 1,
      first = rows[ids[0]],
      allOff = ids.every((i) => !rows[i].keep);
    $("ident").textContent = single
      ? first.file + ".raw"
      : (groupOnly ? "設定組別" : "編輯樣本") + " · " + ids.length + " 針";
    $("sub").textContent = single
      ? [
          source.rows[ids[0]].sample_name,
          source.rows[ids[0]].injection_order
            ? "第 " + source.rows[ids[0]].injection_order + " 針"
            : "",
        ]
          .filter(Boolean)
          .join(" · ") +
        " · " +
        (!first.keep ? "未選取" : used(first) ? "納入分析" : "類型不納入")
      : "";
    $("typeLabel").hidden = groupOnly;
    $("keepOne").hidden = groupOnly;
    $("keepOne").textContent = allOff ? "選取" : single ? "排除這一針" : "排除";
    $("keepOne").className = allOff ? "back" : "";
    const mixed = ids.some((i) => rows[i].role !== first.role);
    $("type").innerHTML =
      (mixed ? '<option value="">維持原類型</option>' : "") +
      roles.map((k) => "<option>" + k + "</option>").join("");
    $("type").value = mixed ? "" : first.role;
    $("groupLabel").hidden =
      !groupOnly && !!$("type").value && $("type").value !== "Sample";
    const mixedGroup = ids.some((i) => rows[i].group !== first.group);
    $("group").defaultValue = mixedGroup ? "" : first.group;
    $("group").value = $("group").defaultValue;
    $("group").placeholder = mixedGroup ? "維持各組" : "未分組";
    $("known").innerHTML = [
      ...new Set(rows.map((r) => r.group).filter(Boolean)),
    ]
      .map((x) => '<option value="' + esc(x) + '"></option>')
      .join("");
    const rect = el.getBoundingClientRect(),
      p = $("popover");
    p.showPopover();
    const w = p.offsetWidth,
      h = p.offsetHeight;
    const x =
      rect.right + 9 + w < innerWidth ? rect.right + 9 : rect.left - w - 9;
    p.style.left = Math.max(7, Math.min(x, innerWidth - w - 7)) + "px";
    p.style.top =
      Math.max(7, Math.min(rect.top - 14, innerHeight - h - 7)) + "px";
    if (groupOnly) $("group").select();
    else $("type").focus({ preventScroll: true });
  }
  $("type").onchange = () => {
    $("groupLabel").hidden = !!$("type").value && $("type").value !== "Sample";
  };
  $("closeEdit").onclick = () => $("popover").hidePopover();
  $("editForm").onsubmit = (e) => {
    e.preventDefault();
    const role = $("typeLabel").hidden ? "" : $("type").value;
    const field = $("group");
    const group =
      field.value.trim() === field.defaultValue
        ? undefined
        : field.value.trim();
    if (
      group === undefined &&
      (!role || editIds.every((i) => rows[i].role === role))
    ) {
      $("popover").hidePopover();
      return;
    }
    assign(editIds, role, group);
  };
  $("keepOne").onclick = () =>
    check(
      editIds,
      editIds.every((i) => !rows[i].keep),
    );
  $("picked").onclick = (e) => {
    const ids = [...picked];
    if (e.target.dataset.action === "modify") editor(ids, e.target);
    if (e.target.dataset.action === "toggle")
      check(
        ids,
        ids.every((i) => !rows[i].keep),
      );
    if (e.target.dataset.action === "clear") {
      picked.clear();
      paint();
    }
  };

  $("rows").onclick = (e) => {
    if (
      e.target.matches(".family>.line>.name,.family>.line>.count,.family>.line")
    ) {
      e.target.closest(".line").querySelector("input").click();
      return;
    }
    const b = e.target.closest("button");
    if (!b) return;
    if (b.matches(".available .packtitle")) {
      const ids = parseIds(b.dataset.members);
      picked.clear();
      for (const i of ids) picked.add(i);
      paint();
      return;
    }
    if (b.matches(".switchView")) {
      const k = +b.dataset.id;
      if (db.compact.has(k)) db.compact.delete(k);
      else db.compact.add(k);
      render();
      return;
    }
    if (b.matches(".axis")) {
      const key = b.closest("[data-pattern]").dataset.pattern;
      const s = tree.flatMap((f) => f.sets).find((s) => s.key === key);
      column(s, +b.dataset.axis);
      $("rows")
        .querySelector(
          '[data-pattern="' + key + '"] [data-axis="' + b.dataset.axis + '"]',
        )
        ?.focus({ preventScroll: true });
      return;
    }
    if (b.matches("[data-index]")) {
      const i = +b.dataset.index;
      if (e.ctrlKey || e.metaKey) {
        if (picked.has(i)) picked.delete(i);
        else picked.add(i);
        paint();
      } else {
        picked.clear();
        paint();
        editor([i], b);
      }
    } else if (b.hasAttribute("data-members")) {
      picked.clear();
      paint();
      editor(parseIds(b.dataset.members), b, true);
    } else if (b.matches(".file")) {
      let id = parseIds(b.closest(".line").dataset.ids)[0];
      if (db.open.has(id)) db.open.delete(id);
      else db.open.add(id);
      render();
    }
  };
  $("rows").onchange = (e) => {
    let ids = parseIds(e.target.closest(".line").dataset.ids);
    picked.clear();
    if (e.target.matches("input"))
      check(
        ids,
        e.target.checked,
        e.target.closest(".family>.line") ? "family" : "",
      );
    else assign(ids, e.target.value);
  };
  $("all").onchange = (e) => {
    picked.clear();
    check(allIds(), e.target.checked, "all");
  };

  $("undo").onclick = restore;
  $("reset").onclick = () => load(source, mode.toLowerCase(), analyzed);
  $("rows").addEventListener("pointerover", (e) => {
    const b = e.target.closest("[data-index]");
    if (b && !picked.size && !drag.active)
      $("note").textContent = rows[+b.dataset.index].file + ".raw";
  });
  $("rows").addEventListener("pointerout", (e) => {
    if (!drag.active && e.target.closest("[data-index]"))
      $("note").textContent = $("note").dataset.normal;
  });
  window.addEventListener("resize", () => $("popover").hidePopover());
  document.addEventListener("keydown", (e) => {
    if (
      !dialog.open ||
      (e.target !== document.body && !dialog.contains(e.target))
    )
      return;
    if (drag.active) {
      if (e.key === "Escape") {
        e.preventDefault();
        drag.cancel();
      }
      return;
    }
    if (!$("kw").hidden) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeKeywords();
      }
      return;
    }
    if ((e.target === $("query") && $("query").value) || $("content").inert)
      return;
    if ($("popover").matches(":popover-open")) return;
    if (e.key === "Escape" && picked.size) {
      e.preventDefault();
      picked.clear();
      paint();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      restore();
    }
  });

  dialog.addEventListener("close", () => {
    drag.cancel();
    $("popover").hidePopover();
    picked.clear();
  });
  return {
    load,
    patches,
    get dirty() {
      return !!db?.history.length;
    },
    get exportRows() {
      return rows.map((r, i) => ({ ...source.rows[i], ...values(r) }));
    },
    setBusy(busy) {
      $("content").inert = busy;
      $("popover").inert = busy;
      $("import").disabled = busy || this.dirty;
      $("import").title = this.dirty ? "請先完成或重設本次編輯" : "";
      if (busy) drag.cancel();
    },
  };
}
