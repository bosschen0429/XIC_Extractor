import {
  buckets,
  esc,
  groupKey,
  parseIds,
  previewGroups,
  filenamePatterns,
  study,
  tokenize,
} from "./analysis_sample_groups.js";
import { bindSampleDrag } from "./analysis_sample_drag.js";
import { bindGroupPicker } from "./analysis_group_picker.js";
import { bindSampleKeywords } from "./analysis_sample_keywords.js";

export function createSampleEditor({ roleLabels, lock, palette }) {
  const dialog = document.getElementById("sample-editor");
  const $ = (id) => document.getElementById("sample-" + id);
  const roles = Object.keys(roleLabels);
  const rows = [];
  let patterns;
  const neutral = new Map(Object.entries(palette.neutral).map(([name, color]) => [groupKey(name), color]));
  let colors;
  function groupColors(groups) {
    const result = new Map();
    const named = [...groups.keys()].filter(Boolean).sort((a, b) =>
      Number(!groups.get(a).selected) - Number(!groups.get(b).selected) ||
      (groupKey(a).toLowerCase() < groupKey(b).toLowerCase() ? -1 : 1));
    let slot = 0;
    for (const name of named)
      result.set(name, neutral.get(groupKey(name)) || palette.colors[slot++ % palette.colors.length]);
    return result;
  }
  function dot(name, mapping = colors) {
    const color = mapping.get(name);
    return color ? `<i class="group-swatch" aria-hidden="true" style="background:${color}"></i>` : "";
  }
  const draft = { rows, rules: {}, history: [], future: [] };
  const box = $("rows"), tools = dialog.querySelector(".sample-tools");
  let source, page, analyzed, editIds, matches, added, grouped;
  let sort = "order", direction = 1, rangeStart;
  const collapsed = new Set();
  const filters = { status: "", roleFilter: "", groupFilter: "" };
  const states = { used: "納入分析", excluded: "已排除", skipped: "依角色略過", added: "新增樣本" };
  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
  let folder, listTop = 0;
  $("rows").onscroll = () => {
    if (dialog.open && !$("rows").hidden) listTop = $("rows").scrollTop;
  };
  const picked = new Set();
  const drag = bindSampleDrag({ dialog, $, draft, picked, paint, assign });
  const closeKeywords = bindSampleKeywords({
    dialog,
    $,
    draft,
    groupColors,
    dot,
    onOpen() {
      picked.clear();
      paint();
      $("popover").hidePopover();
    },
    onApply: applyKeywordGroups,
  });
  const triangle =
    '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.7"><path d="M5 3l5 5-5 5"/></svg>';
  const svg = (d) =>
    `<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="${d}" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round"/></svg>`;
  const roleOptions = (selected) =>
    roles
      .map(
        (k) =>
          `<option value="${k}" ${k === selected ? "selected" : ""}>${roleLabels[k]}</option>`,
      )
      .join("");

  function load(set, forPage, analysisRoles, rawDir, newStems) {
    const resume = folder === rawDir && page === forPage && rows.length === set.rows.length &&
      rows.every((row, i) => row.raw_stem === set.rows[i].raw_stem);
    added = new Set(newStems);
    folder = rawDir;
    source = set;
    page = forPage;
    analyzed = new Set(analysisRoles);
    closeKeywords();
    if (!resume) {
      clearFilters();
      grouped = set.rows.some(r => study(r) && groupKey(r.group || ""));
      sort = "order";
      direction = 1;
      collapsed.clear();
      listTop = 0;
    }
    rangeStart = null;
    picked.clear();
    rows.splice(
      0,
      rows.length,
      ...set.rows.map((r) => ({
        raw_stem: r.raw_stem,
        order: set.summary?.chronology_pending ? null : r.injection_order,
        name: r.sample_name || r.raw_stem,
        sample_role: r.sample_role,
        excluded: set.source === "raw" || Boolean(r.excluded),
        groupInput: r.group || "",
        ...tokenize(r.raw_stem),
      })),
    );
    patterns = filenamePatterns(rows);
    for (const set of patterns)
      for (const i of set.ids) rows[i].pattern = set.key;
    draft.rules = {};
    draft.history = [];
    draft.future = [];
    render();
    if (!matches.length && rows.length) {
      clearFilters();
      listTop = 0;
      render();
    }
    $("rows").scrollTop = listTop;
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
  function snapshot() {
    return {
      data: rows.map(r => [r.excluded, r.sample_role, r.groupInput]),
      rules: structuredClone(draft.rules),
      grouped,
    };
  }
  function save() {
    draft.history.push(snapshot());
    draft.future.length = 0;
  }
  function dirty() {
    const first = draft.history[0];
    return !!first && first.data.some(([excluded, role, group], i) =>
      rows[i].excluded !== excluded || rows[i].sample_role !== role || rows[i].groupInput !== group);
  }
  function restore(redo = false) {
    const h = (redo ? draft.future : draft.history).pop();
    if (!h) return;
    (redo ? draft.history : draft.future).push(snapshot());
    rows.forEach((r, i) => {
      [r.excluded, r.sample_role, r.groupInput] = h.data[i];
    });
    draft.rules = h.rules;
    grouped = h.grouped;
    picked.clear();
    render();
  }
  const used = (r) => !r.excluded && analyzed.has(r.sample_role);
  const allExcluded = (ids) => ids.every((i) => rows[i].excluded);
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
    picked.clear();
    render();
  }
  function assign(ids, { role, group, include }) {
    picked.clear();
    save();
    for (const i of ids) {
      const r = rows[i];
      const rule = draft.rules[r.pattern];
      if (include !== undefined) r.excluded = !include;
      if (role) r.sample_role = role;
      if (!study(r)) {
        if (role && r.sample_role !== source.rows[i].sample_role)
          r.groupInput = "";
      } else if (group !== undefined) {
        rule?.pending.delete(i);
        r.groupInput = group;
      } else if (rule && ((role && !r.group) || rule.pending.has(i))) {
        applyRule(i, rule);
      }
    }
    render();
  }
  function applyKeywordGroups(proposal) {
    save();
    clearFilters();
    for (const [i, group] of proposal) {
      rows[i].excluded = false;
      rows[i].groupInput = group;
      delete draft.rules[rows[i].pattern];
    }
    grouped = true;
    collapsed.clear();
    box.scrollTop = 0;
    render();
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
    grouped = true;
    collapsed.clear();
    picked.clear();
    render();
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
        return `<button class="axis" data-axis="${c.j}" aria-pressed="${chosen}" data-hint="${esc(c.values.join("、"))}">${svg(chosen ? "M2 8l4 4L14 4" : "M3 8h10M8 3v10")}${text}</button>`;
      })
      .join("");
    const selected = s.ids.filter(i => study(rows[i]) && !rows[i].excluded).length;
    return `<div class="options" data-pattern="${s.key}"><span>${esc(s.name)} · ${selected} 針</span>${controls}</div>`;
  }
  function clearFilters() {
    $("filter").value = "";
    for (const key in filters) filters[key] = "";
  }
  function status(r) {
    return r.excluded ? "excluded" : used(r) ? "used" : "skipped";
  }
  function filterControls() {
    const groups = new Map();
    for (const r of rows.filter(study)) {
      const count = groups.get(r.group) || { selected: 0, total: 0 };
      count.total++;
      if (!r.excluded) count.selected++;
      groups.set(r.group, count);
    }
    colors = groupColors(groups);
    const choices = {
      status: Object.entries(states).filter(([key]) => key !== "added" || added.size),
      roleFilter: Object.entries(roleLabels),
      groupFilter: [...groups.keys()].map(name => ["=" + name, name || "未分組"]),
    };
    const chips = [];
    for (const [key, options] of Object.entries(choices)) {
      const select = $(key);
      if (!options.some(([k]) => k === filters[key])) filters[key] = "";
      select.innerHTML = '<option value="">全部</option>' +
        options.map(([k, label]) => `<option value="${esc(k)}">${esc(label)}</option>`).join("");
      select.value = filters[key];
      const shortcuts = key === "groupFilter" && groups.size <= 3 && colors.size && !filters.status && !filters.roleFilter;
      for (const [k, label] of options) {
        const active = filters[key] === k;
        if (!active && !shortcuts) continue;
        const name = k.slice(1);
        const count = key === "groupFilter" && groups.get(name);
        const n = count ? " " + (count.selected === count.total ? count.total : `${count.selected}/${count.total}`) : "";
        chips.push(`<button data-key="${key}" data-value="${esc(k)}" aria-pressed="${active}">${count ? dot(name) : ""}${esc(label)}${n}${active ? " ×" : ""}</button>`);
      }
    }
    $("groups").hidden = !chips.length;
    $("groups").innerHTML = chips.join("");
  }
  function filtered() {
    return $("filter").value.trim() || Object.values(filters).some(Boolean);
  }
  function matchRows() {
    const q = $("filter").value.trim().toLowerCase();
    const { status: state, roleFilter, groupFilter } = filters;
    return rows.map((_, i) => i).filter(i => {
      const r = rows[i];
      return (!state || (state === "added" ? added.has(r.raw_stem) : status(r) === state)) &&
        (!roleFilter || roleFilter === r.sample_role) &&
        (!groupFilter || (study(r) && groupFilter === "=" + r.group)) &&
        (!q || [r.raw_stem, r.name].some(text => text.toLowerCase().includes(q)));
    }).sort((a, b) => {
      const x = rows[a], y = rows[b];
      if (sort === "order") return Number(x.order == null) - Number(y.order == null) ||
        direction * (x.order - y.order);
      const value = r => sort === "role" ? roleLabels[r.sample_role] : r[sort];
      return direction * collator.compare(value(x), value(y));
    });
  }
  function line(i) {
    const r = rows[i], stem = esc(r.raw_stem);
    return `<div class="grid line ${status(r)}" data-ids="${i}">
      <input type="checkbox" aria-label="選取 ${stem}" ${r.excluded ? "" : "checked"}>
      <span class="order">${esc(r.order ?? "—")}</span>
      <button class="member single" aria-label="編輯 ${stem}" data-index="${i}" draggable="${grouped && study(r)}" data-hint="${stem}.raw">${esc(r.name)}</button>
      <select aria-label="${stem} 角色">${roleOptions(r.sample_role)}</select>
      ${study(r) ? `<button class="byHand" data-members="${i}" aria-label="設定 ${stem} 組別">${dot(r.group)}<span>${esc(r.group || "未分組")}</span></button>` : `<span class="dash">—</span>`}
    </div>`;
  }
  function pack(ids) {
    const r = rows[ids[0]], sample = study(r);
    const key = sample ? "=" + r.group : r.sample_role;
    const open = !collapsed.has(key);
    const n = ids.filter(i => !rows[i].excluded).length;
    const name = esc(sample ? r.group || "未分組" : roleLabels[r.sample_role]);
    const count = n === ids.length ? n : `${n}/${ids.length}`;
    return `<section class="pack" data-key="${esc(key)}" ${sample ? `data-destination="${ids[0]}"` : ""}>
      <div class="packHead grid" data-ids="${ids}">
        <input type="checkbox" aria-label="勾選 ${name} 全組" ${n === ids.length ? "checked" : n ? "data-some" : ""}>
        <button class="fold" aria-expanded="${open}" aria-label="展開或收合 ${name}">${triangle}</button>
        <div class="packLabel flex">${sample ? `<button class="packtitle" draggable="true" data-members="${ids}" data-hint="設定這 ${ids.length} 針的組別">${dot(r.group)}${name}</button>` : name}
        <span>${count} 針</span></div>
      </div>${open ? ids.map(line).join("") : ""}
    </section>`;
  }
  function sections() {
    const rank = r => study(r) ? Number(!r.group) : 2 + roles.indexOf(r.sample_role);
    return buckets(rows, matches, r => study(r) ? "=" + r.group : r.sample_role)
      .sort(([a], [b]) => rank(rows[a]) - rank(rows[b]) || collator.compare(rows[a].group, rows[b].group))
      .map(pack).join("");
  }
  function stats() {
    const active = rows.filter(used);
    const groups = new Set(active.filter(r => study(r) && r.group).map(r => r.group));
    const counts = roles.map(k => {
      const n = active.filter(r => r.sample_role === k).length;
      return n ? `${roleLabels[k]} ${n}` : "";
    }).filter(Boolean);
    $("included").textContent = !rows.length ? "請先選擇 RAW 資料夾" :
      rows.every(r => r.excluded) ? "請勾選要分析的樣本" : `納入 ${active.length} / ${rows.length} 針`;
    $("counts").textContent = counts.join(" · ") || "尚無納入分析的樣本";
    const shortcut = (state, title, n) => n ? `<button data-state="${state}">${title} ${n}</button>` : "";
    $("note").innerHTML = (groups.size ? `${groups.size} 組` : "") +
      shortcut("excluded", "排除", rows.filter(r => r.excluded).length) +
      shortcut("skipped", "依角色略過", rows.filter(r => status(r) === "skipped").length) +
      shortcut("missing", "未分組", active.filter(r => study(r) && !r.group).length);
    $("undo").disabled = !draft.history.length;
    $("redo").disabled = !draft.future.length;
    $("done").disabled = !active.length;
    $("reset").hidden = !dirty();
  }
  function render() {
    drag.cancel();
    previewGroups(rows);
    const editing = $("popover").matches(":popover-open");
    $("popover").hidePopover();
    filterControls();
    matches = matchRows();
    const total = matches.length;
    const checked = matches.filter(i => !rows[i].excluded).length;
    $("all").disabled = !total;
    $("filter").disabled = $("query").disabled = !rows.length;
    $("all").checked = !!total && checked === total;
    $("all").indeterminate = checked > 0 && checked < total;
    const scope = filtered() && `全選符合的 ${total} 針`;
    $("all").setAttribute("aria-label", scope || "全選樣本");
    $("total").textContent = scope || "樣本名稱";
    $("patterns").innerHTML = "<strong>依檔名分組</strong>" + (patterns.map(axisOptions).join("") || "<p>勾選的樣本沒有可分組的共同格式。</p>");
    $("groupView").setAttribute("aria-pressed", grouped);
    $("listView").setAttribute("aria-pressed", !grouped);
    for (const b of dialog.querySelectorAll("[data-sort]"))
      b.dataset.direction = b.dataset.sort === sort ? direction === 1 ? "↑" : "↓" : "";
    stats();
    const top = box.scrollTop;
    box.innerHTML = (grouped ? sections() : matches.map(line).join("")) ||
      '<div class="empty">沒有符合的樣本 <button data-clear>清除搜尋和篩選</button></div>';
    for (const c of box.querySelectorAll("[data-some]")) c.indeterminate = true;
    box.scrollTop = top;
    paint();
    lock();
    if (editing) {
      const back = ($("typeLabel").hidden && box.querySelector(`[data-members="${editIds}"]`)) ||
        box.querySelector(`[data-index="${editIds[0]}"]`);
      (back || $("filter")).focus({ preventScroll: true });
    }
  }
  function paint() {
    for (const b of box.querySelectorAll("[data-index]"))
      b.setAttribute("aria-pressed", picked.has(+b.dataset.index));
    const ids = [...picked];
    $("picked").hidden = !ids.length;
    tools.hidden = !!ids.length;
    if (!ids.length) return;
    $("selection").textContent = `已選 ${ids.length} 針`;
    $("picked").querySelector('[data-action="toggle"]').textContent = allExcluded(ids) ? "取消排除" : "排除";
    $("picked").querySelector('[data-action="group"]').disabled = !ids.every(i => study(rows[i]));
  }

  const popover = $("popover");
  const picker = bindGroupPicker($, dot);
  const inclusion = $("include");
  let anchor;
  function positionEditor() {
    if (!anchor) return;
    const rect = anchor.getBoundingClientRect();
    const w = popover.offsetWidth, h = popover.offsetHeight;
    const x = rect.right + 9 + w < innerWidth ? rect.right + 9 : rect.left - w - 9;
    popover.style.left = Math.max(7, Math.min(x, innerWidth - w - 7)) + "px";
    popover.style.top = Math.max(7, Math.min(rect.top - 14, innerHeight - h - 7)) + "px";
  }
  new ResizeObserver(positionEditor).observe(popover);
  popover.addEventListener("beforetoggle", event => {
    if (event.newState === "closed") {
      anchor?.removeAttribute("data-editing");
      anchor = null;
    }
  });
  function updateFields() {
    const groupOnly = $("typeLabel").hidden;
    const role = $("type").value;
    const skipped = !groupOnly && !!role && !analyzed.has(role);
    $("groupLabel").hidden = !groupOnly && !!role && role !== "sample";
    $("includeLabel").hidden = groupOnly || skipped;
    $("roleNote").hidden = !skipped;
    $("roleNote").textContent = skipped
      ? `此角色不納入 ${page === "targeted" ? "Targeted" : "Untargeted"} 分析` : "";
    picker.close();
  }
  function editor(ids, el, groupOnly = false) {
    editIds = ids;
    const single = ids.length === 1;
    const first = rows[ids[0]];
    const original = source.rows[ids[0]];
    window.XicInspector.wrapLabel($("ident"), single
      ? first.raw_stem
      : (groupOnly ? "設定組別" : "編輯樣本") + " · " + ids.length + " 針");
    $("order").hidden = !single || !first.order;
    $("order").textContent = single ? `第 ${original.injection_order} 針` : "";
    const name = original.sample_name?.trim() || "";
    $("sub").hidden = !single || !name || name.replace(/\.raw$/i, "") === first.raw_stem;
    $("sub").textContent = name;
    $("typeLabel").hidden = groupOnly;
    const mixed = ids.some(i => rows[i].sample_role !== first.sample_role);
    $("type").innerHTML =
      (mixed ? '<option value="">維持原角色</option>' : "") + roleOptions();
    $("type").value = mixed ? "" : first.sample_role;
    inclusion.checked = !first.excluded;
    inclusion.indeterminate = ids.some(i => rows[i].excluded !== first.excluded);
    picker.reset(first.group, ids.some(i => rows[i].group !== first.group), colors);
    updateFields();
    anchor = el;
    anchor.setAttribute("data-editing", "");
    popover.showPopover();
    positionEditor();
    if (groupOnly) picker.open();
    else $("type").focus({ preventScroll: true });
  }
  $("type").onchange = updateFields;
  $("type").onkeydown = e => {
    if (e.key !== "Enter" || e.isComposing || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    $("editForm").requestSubmit();
  };
  $("closeEdit").onclick = () => popover.hidePopover();
  $("editForm").onsubmit = (e) => {
    e.preventDefault();
    const role = $("typeLabel").hidden ? "" : $("type").value;
    const group = $("groupLabel").hidden ? undefined : picker.change();
    const include = $("includeLabel").hidden || inclusion.indeterminate
      ? undefined : inclusion.checked;
    const roleChanged = role && editIds.some(i => rows[i].sample_role !== role);
    const inclusionChanged = include !== undefined &&
      editIds.some(i => !rows[i].excluded !== include);
    if (!roleChanged && !inclusionChanged && group === undefined)
      return popover.hidePopover();
    assign(editIds, { role: roleChanged ? role : undefined, group, include });
  };
  $("batchRole").innerHTML = '<option value="" disabled selected>設定角色</option>' + roleOptions();
  $("batchRole").onchange = e => {
    const ids = [...picked];
    assign(ids, { role: e.target.value });
    e.target.value = "";
  };
  $("picked").onclick = (e) => {
    const ids = [...picked];
    if (e.target.dataset.action === "group") editor(ids, e.target, true);
    if (e.target.dataset.action === "toggle") check(ids, allExcluded(ids));
    if (e.target.dataset.action === "clear") {
      picked.clear();
      paint();
    }
  };

  function refresh() {
    picked.clear();
    rangeStart = null;
    box.scrollTop = 0;
    render();
  }
  $("listView").onclick = $("groupView").onclick = e => {
    grouped = e.currentTarget === $("groupView");
    refresh();
  };
  for (const b of dialog.querySelectorAll("[data-sort]")) b.onclick = () => {
    direction = sort === b.dataset.sort ? -direction : 1;
    sort = b.dataset.sort;
    refresh();
  };
  $("patterns").onclick = e => {
    const b = e.target.closest(".axis");
    if (!b) return;
    const key = b.closest(".options").dataset.pattern;
    column(patterns.find(s => s.key === key), +b.dataset.axis);
    $("patterns").hidePopover();
  };
  $("filters").onchange = e => {
    filters[e.target.id.slice(7)] = e.target.value;
    collapsed.clear();
    refresh();
  };
  $("clear").onclick = () => {
    for (const k in filters) filters[k] = "";
    refresh();
    $("filters").hidePopover();
  };
  $("groups").onclick = e => {
    const b = e.target.closest("button");
    if (!b) return;
    const {key, value} = b.dataset;
    filters[key] = filters[key] === value ? "" : value;
    collapsed.clear();
    refresh();
  };
  $("note").onclick = e => {
    const state = e.target.dataset.state;
    if (!state) return;
    clearFilters();
    if (state === "missing") {
      filters.groupFilter = "=";
      filters.status = "used";
    } else filters.status = state;
    collapsed.clear();
    refresh();
  };
  box.onclick = e => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.matches("[data-clear]")) {
      clearFilters();
      refresh();
    } else if (b.matches(".fold")) {
      const key = b.closest(".pack").dataset.key;
      if (!collapsed.delete(key)) collapsed.add(key);
      picked.clear();
      render();
      box.querySelector(`[data-key="${CSS.escape(key)}"] .fold`)?.focus({ preventScroll: true });
    } else if (b.matches("[data-index]")) {
      const i = +b.dataset.index;
      if (e.shiftKey) {
        const visible = [...box.querySelectorAll(".member")].map(el => +el.dataset.index);
        const start = Math.max(0, visible.indexOf(rangeStart)), end = visible.indexOf(i);
        if (!e.ctrlKey && !e.metaKey) picked.clear();
        for (const id of visible.slice(Math.min(start, end), Math.max(start, end) + 1)) picked.add(id);
        paint();
      } else if (e.ctrlKey || e.metaKey) {
        rangeStart = i;
        if (!picked.delete(i)) picked.add(i);
        paint();
      } else {
        rangeStart = i;
        picked.clear();
        paint();
        editor([i], b);
      }
    } else if (b.hasAttribute("data-members")) {
      picked.clear();
      paint();
      editor(parseIds(b.dataset.members), b, true);
    }
  };
  box.onchange = e => {
    const ids = parseIds(e.target.closest("[data-ids]").dataset.ids);
    picked.clear();
    if (e.target.matches("input")) check(ids, e.target.checked);
    else assign(ids, { role: e.target.value });
    box.querySelector(`[data-ids="${ids}"] ${e.target.localName}`)?.focus({ preventScroll: true });
  };
  $("all").onchange = e => check(matches, e.target.checked);
  $("undo").onclick = () => restore();
  $("redo").onclick = () => restore(true);
  $("filter").oninput = () => {
    collapsed.clear();
    refresh();
  };
  $("filter").addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    $("rows").querySelector(".single")?.focus();
  });
  box.onkeydown = e => {
    if (!e.target.matches(".single") || !["ArrowUp", "ArrowDown"].includes(e.key)) return;
    e.preventDefault();
    const names = [...box.querySelectorAll(".single")];
    names[names.indexOf(e.target) + (e.key === "ArrowDown" ? 1 : -1)]?.focus();
  };
  for (const menu of dialog.querySelectorAll(".sample-menu")) {
    const trigger = dialog.querySelector(`[popovertarget="${menu.id}"]`);
    menu.addEventListener("beforetoggle", e => {
      if (e.newState !== "open") return;
      const rect = trigger.getBoundingClientRect();
      const footer = menu === $("counts");
      menu.style[footer ? "bottom" : "top"] = (footer ? innerHeight - rect.top : rect.bottom) + "px";
      menu.style.left = Math.max(8, Math.min(rect.left, innerWidth - 8 - (menu === $("patterns") ? 420 : 300))) + "px";
    });
    window.addEventListener("resize", () => menu.hidePopover());
  }
  const more = $("more");
  const moreToggle = dialog.querySelector('[popovertarget="sample-more"]');
  function positionMore() {
    const { bottom, right } = moreToggle.getBoundingClientRect();
    more.style.top = `${bottom}px`;
    more.style.right = `${document.documentElement.clientWidth - right}px`;
  }
  more.addEventListener("beforetoggle", (event) => {
    if (event.newState === "open") positionMore();
  });
  window.addEventListener("resize", () => {
    $("popover").hidePopover();
    if (more.matches(":popover-open")) positionMore();
  });
  document.addEventListener("keydown", (e) => {
    if (
      !dialog.open ||
      (e.target !== document.body && !dialog.contains(e.target))
    )
      return;
    if (more.matches(":popover-open") || dialog.querySelector(".sample-menu:popover-open")) return;
    if (drag.active) {
      if (e.key === "Escape") {
        e.preventDefault();
        drag.cancel();
      }
      return;
    }
    if (!$("matches").hidden) {
      if (e.key === "Escape") {
        e.preventDefault();
        $("cancelKw").click();
      }
      return;
    }
    if ((e.target === $("filter") && ($("filter").value || e.key !== "Escape")) || $("content").inert)
      return;
    if ($("popover").matches(":popover-open")) return;
    if (e.key === "Escape" && picked.size) {
      e.preventDefault();
      picked.clear();
      paint();
    } else if (e.key === "Escape" && filtered()) {
      e.preventDefault();
      clearFilters();
      $("filter").oninput();
      $("filter").focus();
    }
    if ((e.ctrlKey || e.metaKey) && ["z","y"].includes(e.key.toLowerCase())) {
      e.preventDefault();
      restore(e.shiftKey || e.key.toLowerCase() === "y");
    }
  });

  dialog.addEventListener("close", () => {
    drag.cancel();
    $("popover").hidePopover();
    more.hidePopover();
    picked.clear();
  });
  return {
    load,
    reset() {
      draft.history.splice(1);
      restore();
      draft.future.length = 0;
      $("redo").disabled = true;
    },
    show() {
      dialog.showModal();
      $("rows").scrollTop = listTop;
      $("filter").select();
    },
    patches,
    get dirty() {
      return dirty();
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
      $("reset").disabled = $("split").disabled = busy;
      $("keywords").disabled = busy || !rows.length;
      $("popover").inert = busy;
      const changed = dirty();
      $("import").disabled = busy || changed || !folder;
      $("remove").disabled = busy || changed;
      const warning = changed ? "請先儲存樣本或復原修改" : "";
      $("import").dataset.hint = warning || (folder
        ? "匯入後立即儲存配對到的樣本註記，關閉視窗不會復原"
        : "請先選擇 RAW 資料夾");
      $("remove").dataset.hint = warning || "移除上機資訊檔案連結，保留已確認的樣本註記";
      if (busy) drag.cancel();
    },
  };
}
