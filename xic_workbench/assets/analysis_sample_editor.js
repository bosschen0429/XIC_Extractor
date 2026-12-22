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
  const roles = Object.keys(roleLabels);
  const rows = [],
    tree = [];
  const draft = {
    rows,
    tree,
    rules: {},
    open: new Set(),
    compact: new Set(),
    history: [],
  };
  let source, page, analyzed, editIds;
  const picked = new Set();
  const drag = bindSampleDrag({ dialog, $, draft, picked, paint, assign });
  const closeKeywords = bindSampleKeywords({
    dialog,
    $,
    draft,
    onOpen() {
      picked.clear();
      paint();
      $("popover").hidePopover();
    },
    onApply: applyKeywordGroups,
  });
  const triangle =
    '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7"><path d="M5 3l5 5-5 5"/></svg>';
  const pen =
    '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M3 10L11 2 14 5 6 13 2 14Z M9 4L12 7"/></svg>';
  const svg = (d) =>
    `<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="${d}" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>`;
  const roleOptions = (selected) =>
    roles
      .map(
        (k) =>
          `<option value="${k}" ${k === selected ? "selected" : ""}>${roleLabels[k]}</option>`,
      )
      .join("");

  function load(set, forPage, analysisRoles) {
    source = set;
    page = forPage;
    analyzed = new Set(analysisRoles);
    closeKeywords();
    picked.clear();
    rows.splice(
      0,
      rows.length,
      ...set.rows.map((r) => ({
        raw_stem: r.raw_stem,
        sample_role: r.sample_role,
        excluded: Boolean(r.excluded),
        groupInput: r.group || "",
        ...tokenize(r.raw_stem),
      })),
    );
    tree.splice(0, tree.length, ...sampleFamilies(rows));
    for (const set of tree.flatMap((f) => f.sets)) {
      for (const i of set.ids) rows[i].pattern = set.key;
    }
    draft.rules = {};
    const main = set.source === "raw" && tree.find(hasOptions);
    draft.open = new Set(main ? [main.ids[0]] : []);
    draft.compact = new Set(
      tree
        .filter((f) => f.ids.some((i) => rows[i].groupInput))
        .map((f) => f.ids[0]),
    );
    draft.history = [];
    $("rows").scrollTop = 0;
    render();
  }
  function patches() {
    const edits = {};
    rows.forEach((row, i) => {
      const before = source.rows[i],
        group = before.group || "",
        changes = {};
      if (row.sample_role !== before.sample_role)
        changes.sample_role = row.sample_role;
      if (row.groupInput !== group && row.group !== group)
        changes.group = row.group;
      if (row.excluded !== Boolean(before.excluded))
        changes.excluded = row.excluded;
      if (Object.keys(changes).length) edits[row.raw_stem] = changes;
    });
    return edits;
  }
  function save() {
    draft.history.push({
      data: rows.map((r) => [r.excluded, r.sample_role, r.groupInput]),
      rules: structuredClone(draft.rules),
      open: new Set(draft.open),
      compact: new Set(draft.compact),
    });
  }
  function restore() {
    const h = draft.history.pop();
    if (!h) return;
    rows.forEach((r, i) => {
      [r.excluded, r.sample_role, r.groupInput] = h.data[i];
    });
    draft.rules = h.rules;
    draft.open = h.open;
    draft.compact = h.compact;
    picked.clear();
    render();
  }
  const used = (r) => !r.excluded && analyzed.has(r.sample_role);
  const allExcluded = (ids) => ids.every((i) => rows[i].excluded);
  function hasOptions(f) {
    return (
      f.sets.length <= 2 &&
      f.sets.some((s) => s.axis.length && s.ids.some((i) => study(rows[i])))
    );
  }
  function applyRule(i, rule) {
    const r = rows[i];
    if (r.excluded || !study(r)) return;
    rule.pending.delete(i);
    r.groupInput = rule.columns.map((j) => r.parts[j]).join(" · ");
  }
  function setChecked(ids, checked) {
    for (const i of ids) {
      const r = rows[i];
      r.excluded = !checked;
      const rule = draft.rules[r.pattern];
      if (rule?.pending.has(i)) applyRule(i, rule);
    }
  }
  function check(ids, checked) {
    save();
    setChecked(ids, checked);
    render();
  }
  function checkAll(checked) {
    save();
    setChecked(
      rows.map((_, i) => i),
      checked,
    );
    draft.open.clear();
    const main = tree.find(hasOptions);
    if (checked && main) draft.open.add(main.ids[0]);
    render();
  }
  function checkFamily(f, checked) {
    const id = f.ids[0];
    save();
    setChecked(f.ids, checked);
    if (checked && (hasOptions(f) || draft.compact.has(id))) draft.open.add(id);
    if (!checked) draft.open.delete(id);
    render();
  }
  function assign(ids, { role, group, include = false }) {
    save();
    for (const i of ids) {
      const r = rows[i];
      const rule = draft.rules[r.pattern];
      if (include) r.excluded = false;
      if (role) r.sample_role = role;
      if (!study(r)) {
        if (role && r.sample_role !== source.rows[i].sample_role)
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
  function applyKeywordGroups(proposal) {
    save();
    for (const [i, group] of proposal) {
      rows[i].excluded = false;
      rows[i].groupInput = group;
    }
    const affected = tree.filter((f) => f.ids.some((i) => proposal.has(i)));
    for (const f of affected) {
      for (const s of f.sets)
        if (s.ids.some((i) => proposal.has(i))) delete draft.rules[s.key];
      if (f.ids.length > 1) {
        draft.open.add(f.ids[0]);
        draft.compact.add(f.ids[0]);
      }
    }
    render();
    const item = $("rows").children[tree.indexOf(affected[0])];
    $("rows").scrollTop +=
      item.getBoundingClientRect().top - $("rows").getBoundingClientRect().top;
  }
  function column(set, j) {
    const basis = draft.rules[set.key]?.columns || [];
    const next = basis.includes(j)
      ? basis.filter((v) => v !== j)
      : [...basis, j].sort((a, b) => a - b);
    save();
    const rule = { columns: next, pending: new Set(set.ids) };
    draft.rules[set.key] = rule;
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
  function checkbox(ids, name) {
    const n = ids.filter((i) => !rows[i].excluded).length;
    return `<input type="checkbox" aria-label="選取 ${name}" ${n === ids.length ? "checked" : n ? "data-some" : ""}>`;
  }
  function familyLine(f) {
    const id = f.ids[0],
      name = esc(f.name),
      canOpen = f.ids.length > 1,
      open = canOpen && draft.open.has(id);
    const detail = canOpen
      ? `<button class="file" aria-expanded="${open}" aria-label="${open ? "收合" : "展開"} ${name}" title="查看樣本">${triangle}</button>`
      : `<button data-index="${id}" class="single" aria-label="編輯 ${name}" title="編輯這一針">${pen}</button>`;
    return line(
      f.ids,
      name,
      `<label class="checkName">${checkbox(f.ids, name)}<span>${name}</span></label>${detail}`,
      open,
    );
  }
  function memberLine(ids, title, options = "") {
    const name = esc(title);
    const file =
      ids.length === 1
        ? `<button class="file single" data-index="${ids[0]}">${name}</button>`
        : `<span class="file">${name}</span>`;
    return line(ids, name, checkbox(ids, name) + (options || file));
  }
  function line(ids, name, content, open = false) {
    const id = ids[0];
    const n = ids.filter((i) => !rows[i].excluded).length;
    const types = new Set(ids.map((i) => rows[i].sample_role));
    const one = types.size === 1 ? rows[id].sample_role : "";
    const subjects = ids.filter((i) => study(rows[i]));
    const active = subjects.filter((i) => !rows[i].excluded);
    const members = active.length ? active : subjects;
    const group = label(members);
    const compact = draft.compact.has(id);
    let groupControl = '<span class="dash">—</span>';
    if (subjects.length) {
      groupControl = `<button class="byHand ${group === "未分組" ? "" : "mark"}" data-members="${members}" title="指定組別">${esc(group)}${pen}</button>`;
      if (open)
        groupControl =
          compact || subjects.some((i) => rows[i].group)
            ? `<button class="switchView" data-id="${id}">${compact ? "依檔名檢視" : "依組別檢視"}</button>`
            : "";
    }
    return `<div class="grid line ${n ? "" : "off"} ${open ? "open" : ""}" data-ids="${ids}">
      <div class="name">${content}</div>
      <div class="count">${n && n < ids.length ? n + "/" : ""}${ids.length}</div>
      <select class="role ${one === "qc" ? "qc" : ""}" aria-label="${name} 類型">
        ${one ? "" : "<option disabled selected>多種</option>"}${roleOptions(one)}
      </select>
      <div>${groupControl}</div>
    </div>`;
  }
  function packName(head, available, selected) {
    if (available) return "未勾選";
    if (head.excluded && selected) return "已排除";
    if (!study(head)) return roleLabels[head.sample_role];
    return head.group || "未分組";
  }
  function preview(s) {
    const kept = (i) => !rows[i].excluded;
    const hasGroup =
      s.combined &&
      s.ids.some((k) => kept(k) && study(rows[k]) && rows[k].group);
    const offer = (i) => hasGroup && study(rows[i]) && !kept(i);
    const ids = s.ids,
      selected = ids.some(kept),
      memberName = (i) =>
        rows[i].raw_stem.slice(s.prefix.length) || rows[i].raw_stem;
    function member(i, text) {
      const r = rows[i];
      const drag = offer(i)
        ? 'draggable="true" title="拖入組別即可勾選"'
        : kept(i) && study(r)
          ? 'draggable="true" title="拖曳換組，點一下編輯"'
          : "";
      const muted = !kept(i) && selected && !offer(i);
      return `<button ${drag} class="member ${/^\d+$/.test(text) ? "num" : ""} ${muted ? "muted" : ""}" data-index="${i}" aria-label="${esc(r.raw_stem)}">${esc(text)}</button>`;
    }
    const packs = buckets(rows, ids, (r) =>
      JSON.stringify([
        !r.excluded,
        !r.excluded || !selected || s.combined ? r.sample_role : "",
        (!r.excluded || !selected) && study(r) ? r.group : "",
      ]),
    ).sort((a, b) => {
      const rank = (g) => (!kept(g[0]) ? 2 : !study(rows[g[0]]) ? 1 : 0);
      return rank(a) - rank(b) || a[0] - b[0];
    });
    const uniform = packs.length === 1,
      flat = uniform && !rows[ids[0]].group;
    const cols = (n) => (n < 5 ? n : 3);
    const cards = packs
      .map((p) => {
        const available = offer(p[0]),
          head = rows[p[0]],
          name = packName(head, available, selected);
        const named = (!head.excluded || !selected) && study(head);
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
        const movable = named && !head.excluded;
        const destination = movable ? ` data-destination="${p[0]}"` : "";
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
  function axisOptions(s) {
    if (
      !s.axis.length ||
      !s.ids.some((i) => study(rows[i]) && !rows[i].excluded)
    )
      return "";
    const keys = draft.rules[s.key]?.columns || [];
    const controls = s.axis
      .map((c) => {
        const text =
          c.values.slice(0, 4).map(esc).join(" / ") +
          (c.values.length > 4 ? " …" : "");
        const chosen = keys.includes(c.j);
        return `<button class="axis" data-axis="${c.j}" aria-pressed="${chosen}" title="${esc(c.values.join("、"))}">${svg(chosen ? "M2 8l4 4L14 4" : "M3 8h10M8 3v10")}${text}</button>`;
      })
      .join("");
    return `<div class="options"><strong>分組依據</strong>${controls}</div>`;
  }
  function panel(f) {
    if (draft.compact.has(f.ids[0]))
      return `<div class="panel combined">${preview({ ids: f.ids, prefix: "", combined: true })}</div>`;
    const sets = f.sets.map((s, num) => {
      const separate = num ? "separate" : "";
      if (s.ids.length === 1)
        return `<div class="${separate}">${memberLine(s.ids, rows[s.ids[0]].raw_stem)}</div>`;
      const options = axisOptions(s);
      const sharedName = s.prefix.replace(/[-+_.\s]+$/, "");
      const title =
        sharedName && sharedName !== f.name
          ? sharedName + "…"
          : f.name + " 系列";
      const own = f.sets.length > 1 ? memberLine(s.ids, title, options) : options;
      return `<div data-pattern="${s.key}" class="${separate}">${own}${preview(s)}</div>`;
    });
    return `<div class="panel">${sets.join("")}</div>`;
  }
  function render() {
    drag.cancel();
    previewGroups(rows);
    $("popover").hidePopover();
    const active = rows.filter(used),
      dropped = rows.filter((r) => r.excluded).length,
      excludedRole = rows.length - dropped - active.length;
    const selected = rows.length - dropped;
    $("stats").innerHTML = !rows.length
      ? "<span>請先選擇 RAW 資料夾</span>"
      : !selected
        ? '<span class="zero">尚未選取樣本</span>'
        : `<span><strong>分析 ${active.length}</strong> 針</span>` +
          (dropped ? `<span>排除 ${dropped}</span>` : "") +
          (excludedRole
            ? `<span title="此分析模式不處理的類型">類型不納入 ${excludedRole}</span>`
            : "");
    $("all").disabled = !rows.length;
    $("query").disabled = !rows.length;
    $("all").checked = !!rows.length && !dropped;
    $("all").indeterminate = selected > 0 && dropped > 0;
    $("total").textContent = rows.length + " 針";
    $("undo").disabled = !draft.history.length;
    $("done").disabled = !active.length;
    $("reset").disabled = !draft.history.length;
    const nGroups = new Set(
      active.filter((r) => study(r) && r.group).map((r) => r.group),
    ).size;
    const counts = roles
      .map((k) => {
        const n = active.filter((r) => r.sample_role === k).length;
        return n ? `${roleLabels[k]} ${n}` : "";
      })
      .filter(Boolean)
      .join(" · ");
    $("note").textContent = !selected
      ? ""
      : !active.length
        ? `所選類型未納入 ${page === "targeted" ? "Targeted" : "Untargeted"}`
        : counts + (nGroups ? `　｜　${nGroups} 組` : "");
    $("note").dataset.normal = $("note").textContent;
    const box = $("rows"),
      top = box.scrollTop;
    box.innerHTML = tree
      .map(
        (f) =>
          `<div class="family">${familyLine(f)}${draft.open.has(f.ids[0]) ? panel(f) : ""}</div>`,
      )
      .join("");
    for (const c of box.querySelectorAll("[data-some]")) c.indeterminate = true;
    box.scrollTop = top;
    paint();
    lock();
  }
  function paint() {
    for (const b of $("rows").querySelectorAll("[data-index]"))
      b.setAttribute("aria-pressed", picked.has(+b.dataset.index));
    const ids = [...picked];
    $("picked").hidden = !ids.length;
    $("note").hidden = !!ids.length;
    if (!ids.length) return;
    $("picked").innerHTML =
      `<strong>已選 ${ids.length} 針</strong><button data-action="modify">類型與組別</button><button data-action="toggle">${allExcluded(ids) ? "選取" : "排除"}</button><button data-action="clear">取消</button>`;
  }

  function editor(ids, el, groupOnly = false) {
    editIds = ids;
    const single = ids.length === 1,
      first = rows[ids[0]],
      allOff = allExcluded(ids);
    $("ident").textContent = single
      ? first.raw_stem + ".raw"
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
        (first.excluded ? "未選取" : used(first) ? "納入分析" : "類型不納入")
      : "";
    $("typeLabel").hidden = groupOnly;
    $("keepOne").hidden = groupOnly;
    $("keepOne").textContent = allOff ? "選取" : single ? "排除這一針" : "排除";
    $("keepOne").className = allOff ? "back" : "";
    const mixed = ids.some((i) => rows[i].sample_role !== first.sample_role);
    $("type").innerHTML =
      (mixed ? '<option value="">維持原類型</option>' : "") + roleOptions();
    $("type").value = mixed ? "" : first.sample_role;
    $("groupLabel").hidden =
      !groupOnly && !!$("type").value && $("type").value !== "sample";
    const mixedGroup = ids.some((i) => rows[i].group !== first.group);
    $("group").defaultValue = mixedGroup ? "" : first.group;
    $("group").value = $("group").defaultValue;
    $("group").placeholder = mixedGroup ? "維持各組" : "未分組";
    $("known").innerHTML = [
      ...new Set(rows.map((r) => r.group).filter(Boolean)),
    ]
      .map((x) => `<option value="${esc(x)}"></option>`)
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
    $("groupLabel").hidden = !!$("type").value && $("type").value !== "sample";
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
      (!role || editIds.every((i) => rows[i].sample_role === role))
    ) {
      $("popover").hidePopover();
      return;
    }
    assign(editIds, { role, group });
  };
  $("keepOne").onclick = () => check(editIds, allExcluded(editIds));
  $("picked").onclick = (e) => {
    const ids = [...picked];
    if (e.target.dataset.action === "modify") editor(ids, e.target);
    if (e.target.dataset.action === "toggle") check(ids, allExcluded(ids));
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
      if (draft.compact.has(k)) draft.compact.delete(k);
      else draft.compact.add(k);
      render();
      return;
    }
    if (b.matches(".axis")) {
      const key = b.closest("[data-pattern]").dataset.pattern;
      const s = tree.flatMap((f) => f.sets).find((s) => s.key === key);
      column(s, +b.dataset.axis);
      $("rows")
        .querySelector(
          `[data-pattern="${key}"] [data-axis="${b.dataset.axis}"]`,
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
      const id = parseIds(b.closest(".line").dataset.ids)[0];
      if (draft.open.has(id)) draft.open.delete(id);
      else draft.open.add(id);
      render();
    }
  };
  $("rows").onchange = (e) => {
    const line = e.target.closest(".line");
    const ids = parseIds(line.dataset.ids);
    picked.clear();
    if (!e.target.matches("input")) assign(ids, { role: e.target.value });
    else if (line.matches(".family>.line"))
      checkFamily(
        tree.find((f) => f.ids[0] === ids[0]),
        e.target.checked,
      );
    else check(ids, e.target.checked);
  };
  $("all").onchange = (e) => {
    picked.clear();
    checkAll(e.target.checked);
  };

  $("undo").onclick = restore;
  $("reset").onclick = () => load(source, page, analyzed);
  $("rows").addEventListener("pointerover", (e) => {
    const b = e.target.closest("[data-index]");
    if (b && !picked.size && !drag.active)
      $("note").textContent = rows[+b.dataset.index].raw_stem + ".raw";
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
      return !!draft.history.length;
    },
    get exportRows() {
      return rows.map((r, i) => ({
        ...source.rows[i],
        sample_role: r.sample_role,
        group: r.group,
        excluded: r.excluded,
      }));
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
