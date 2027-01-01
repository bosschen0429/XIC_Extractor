import {
  buckets,
  esc,
  groupKey,
  parseIds,
  previewGroups,
  sampleFamilies,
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
  const rows = [],
    tree = [];
  const neutral = new Map(Object.entries(palette.neutral).map(([name, color]) => [groupKey(name), color]));
  let colors;
  const smallFamily = () => tree.length === 1 && rows.length <= 8 && rows.length > 1;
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
  const draft = {
    rows,
    tree,
    rules: {},
    open: new Set(),
    compact: new Set(),
    history: [],
  };
  let source, page, analyzed, editIds, labels, matches;
  let groupFilter = null;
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

  function load(set, forPage, analysisRoles, rawDir, reset = false) {
    const resume = !reset && folder === rawDir && rows.length === set.rows.length &&
      rows.every((row, i) => row.raw_stem === set.rows[i].raw_stem);
    const previous = resume && source;
    folder = rawDir;
    source = set;
    page = forPage;
    analyzed = new Set(analysisRoles);
    closeKeywords();
    if (!resume) {
      groupFilter = null;
      $("filter").value = "";
      draft.open.clear();
      listTop = 0;
    }
    picked.clear();
    rows.splice(
      0,
      rows.length,
      ...set.rows.map((r) => ({
        raw_stem: r.raw_stem,
        sample_role: r.sample_role,
        excluded: set.source === "raw" || Boolean(r.excluded),
        groupInput: r.group || "",
        ...tokenize(r.raw_stem),
      })),
    );
    labels = window.XicInspector.distinctLabels(rows.map(r => r.raw_stem));
    tree.splice(0, tree.length, ...sampleFamilies(rows));
    for (const set of tree.flatMap((f) => f.sets)) {
      for (const i of set.ids) rows[i].pattern = set.key;
    }
    if (!resume && smallFamily()) draft.open.add(tree[0].ids[0]);
    draft.rules = {};
    draft.compact = new Set(
      tree
        .filter(({ ids }) => ids.some(i => rows[i].groupInput) &&
          (!previous || draft.compact.has(ids[0]) || !ids.some(i => previous.rows[i].group)))
        .map((f) => f.ids[0]),
    );
    draft.history = [];
    render();
    if (matches && !matches.length) {
      $("filter").value = "";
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
  function save() {
    draft.history.push({
      data: rows.map((r) => [r.excluded, r.sample_role, r.groupInput]),
      rules: structuredClone(draft.rules),
      open: new Set(draft.open),
      compact: new Set(draft.compact),
    });
  }
  function dirty() {
    const first = draft.history[0];
    return !!first && first.data.some(([excluded, role, group], i) =>
      rows[i].excluded !== excluded || rows[i].sample_role !== role || rows[i].groupInput !== group);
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
    const main = smallFamily() ? tree[0] : checked && tree.find(hasOptions);
    if (main) draft.open.add(main.ids[0]);
    render();
  }
  function checkFamily(f, checked) {
    const id = f.ids[0];
    save();
    setChecked(f.ids, checked);
    if (checked && (hasOptions(f) || draft.compact.has(id))) draft.open.add(id);
    if (!checked && !smallFamily()) draft.open.delete(id);
    render();
  }
  function assign(ids, { role, group, include }) {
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
    groupFilter = null;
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
      open = draft.open.has(id);
    if (f.ids.length === 1) return memberLine(f.ids, rows[id].raw_stem);
    const detail = `<button class="file" aria-expanded="${open}" aria-label="${open ? "收合" : "展開"} ${name}" data-hint="${open ? "收合" : "展開"} ${name}">${triangle}</button>`;
    return line(
      f.ids,
      name,
      `<label class="checkName">${checkbox(f.ids, name)}<span>${name}</span></label>${detail}`,
      open,
    );
  }
  function memberLine(ids, title) {
    const name = esc(title);
    const file =
      ids.length === 1
        ? `<button class="file single" data-index="${ids[0]}" aria-label="編輯 ${name}" data-hint="${name}.raw">${esc(labels.get(title) || title)}${pen}</button>`
        : `<span class="file">${name}</span>`;
    return line(ids, name, checkbox(ids, name) + file);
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
      groupControl = `<button class="byHand ${group === "未分組" ? "" : "mark"}" data-members="${members}" data-hint="指定組別">${dot(group)}${esc(group)}${pen}</button>`;
      if (open)
        groupControl =
          compact || subjects.some((i) => rows[i].group)
            ? `<button class="switchView" data-id="${id}">${compact ? "依檔名檢視" : "依組別檢視"}</button>`
            : "";
    }
    return `<div class="grid line ${n ? "" : "off"} ${open ? "open" : ""}" data-ids="${ids}">
      <div class="name">${content}</div>
      <div class="count">${n && n < ids.length ? n + "/" : ""}${ids.length}</div>
      <select class="role ${one === "qc" ? "qc" : ""}" aria-label="${name} 角色">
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
      const action = offer(i)
        ? "拖入組別即可勾選"
        : kept(i) && study(r)
          ? "拖曳換組，點一下編輯"
          : "";
      const drag = action ? 'draggable="true"' : "";
      const hint = [r.raw_stem + ".raw", action].filter(Boolean).join("\n");
      const muted = !kept(i) && selected && !offer(i);
      return `<button ${drag} class="member ${/^\d+$/.test(text) ? "num" : ""} ${muted ? "muted" : ""}" data-index="${i}" data-hint="${esc(hint)}" aria-label="${esc(r.raw_stem)}">${esc(text)}</button>`;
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
          ? 'draggable="true" data-hint="拖曳整組，點一下修改組名"'
          : 'data-hint="修改組名"';
        const count = brief ? "" : `<span>${p.length} 針</span>`;
        const heading = (named ? dot(head.group) : "") + esc(name) + count;
        let caption = "";
        if (available)
          caption = `<button class="packtitle" draggable="true" data-members="${p}" data-hint="拖入組別即可勾選">${heading}</button>`;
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
        return `<button class="axis" data-axis="${c.j}" aria-pressed="${chosen}" data-hint="${esc(c.values.join("、"))}">${svg(chosen ? "M2 8l4 4L14 4" : "M3 8h10M8 3v10")}${text}</button>`;
      })
      .join("");
    return `<div class="options"><span>依檔名分組</span>${controls}</div>`;
  }
  function panel(f) {
    if (smallFamily() && !f.sets.some(s => s.axis.length) && !draft.compact.has(f.ids[0]))
      return `<div class="panel">${f.ids.map(i => memberLine([i], rows[i].raw_stem)).join("")}</div>`;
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
      const own = f.sets.length > 1 ? memberLine(s.ids, title) : "";
      return `<div data-pattern="${s.key}" class="${separate}">${own}${options}${preview(s)}</div>`;
    });
    return `<div class="panel">${sets.join("")}</div>`;
  }
  function groupFilters() {
    const host = $("groups");
    const groups = new Map();
    const samples = rows.filter(study);
    for (const row of samples) {
      const count = groups.get(row.group) || { selected: 0, total: 0 };
      count.total++;
      if (!row.excluded) count.selected++;
      groups.set(row.group, count);
    }
    colors = groupColors(groups);
    if (!groups.has(groupFilter)) groupFilter = null;
    const previous = host.contains(document.activeElement);
    const filters = [null, ...groups.keys()].sort((a, b) =>
      a === null ? -1 : b === null ? 1 : Number(Boolean(a)) - Number(Boolean(b)));
    const canFilter = groups.size > 1 || (samples.length && samples.length < rows.length);
    host.hidden = !canFilter && groupFilter === null;
    host.replaceChildren(...filters.map(name => {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("aria-pressed", String(groupFilter === name));
      if (name === null) button.textContent = `全部 ${rows.length}`;
      else {
        const count = groups.get(name);
        const n = count.selected === count.total ? count.total : `${count.selected}/${count.total}`;
        button.innerHTML = dot(name) + esc(name || "未分組") + " " + n;
        button.dataset.hint = `研究樣本 · 勾選 ${count.selected} 針，共 ${count.total} 針`;
      }
      button.onclick = () => {
        groupFilter = groupFilter === name ? null : name;
        $("filter").oninput();
      };
      return button;
    }));
    if (previous) host.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
  }

  function render() {
    drag.cancel();
    previewGroups(rows);
    const editing = $("popover").matches(":popover-open");
    $("popover").hidePopover();
    const active = rows.filter(used),
      dropped = rows.filter((r) => r.excluded).length,
      excludedRole = rows.length - dropped - active.length;
    const selected = rows.length - dropped;
    $("included").textContent = !rows.length
      ? "請先選擇 RAW 資料夾"
      : !selected
        ? "請勾選要分析的樣本"
        : `納入 ${active.length} / ${rows.length} 針`;
    const query = $("filter").value.trim().toLowerCase();
    groupFilters();
    matches = query || groupFilter !== null ? rows.flatMap((row, i) => {
      if (groupFilter !== null && (!study(row) || row.group !== groupFilter)) return [];
      return !query || [row.raw_stem, source.rows[i].sample_name, row.group, roleLabels[row.sample_role]]
        .some(text => text?.toLowerCase().includes(query)) ? [i] : [];
    }) : null;
    const total = matches ? matches.length : rows.length;
    const checked = matches ? matches.filter(i => !rows[i].excluded).length : selected;
    $("all").disabled = !total;
    $("filter").disabled = !rows.length;
    $("query").disabled = !rows.length;
    $("all").checked = !!total && checked === total;
    $("all").indeterminate = checked > 0 && checked < total;
    const scope = matches ? `全選符合的 ${total} 針` : "全選樣本";
    $("all").setAttribute("aria-label", scope);
    $("total").textContent = matches ? scope : "樣本名稱";
    $("undo").hidden = !draft.history.length;
    $("done").disabled = !active.length;
    $("reset").hidden = !dirty();
    $("content").classList.toggle("singles", Boolean(matches) || tree.every(f => f.ids.length === 1));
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
    const ungrouped = active.filter(r => study(r) && !r.group).length;
    const details = [
      counts || `所選角色未納入 ${page === "targeted" ? "Targeted" : "Untargeted"}`,
      dropped && `排除 ${dropped}`,
      excludedRole && `依角色略過 ${excludedRole}`,
    ].filter(Boolean).join(" · ");
    const grouping = [nGroups && `${nGroups} 組`, ungrouped && `${ungrouped} 個未分組`]
      .filter(Boolean).join(" · ");
    $("note").textContent = selected ? [details, grouping].filter(Boolean).join("　｜　") : "";
    const box = $("rows"),
      top = box.scrollTop;
    box.innerHTML = matches
      ? matches.map(i => memberLine([i], rows[i].raw_stem)).join("") ||
        '<div class="empty">沒有符合的樣本，請修改或清除搜尋。</div>'
      : tree
          .map(
            (f) =>
              `<div class="family">${familyLine(f)}${draft.open.has(f.ids[0]) ? panel(f) : ""}</div>`,
          )
          .join("");
    if (matches && picked.size) {
      const visible = new Set(matches);
      for (const id of picked) if (!visible.has(id)) picked.delete(id);
    }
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
    for (const b of $("rows").querySelectorAll("[data-index]"))
      b.setAttribute("aria-pressed", picked.has(+b.dataset.index));
    const ids = [...picked];
    $("picked").hidden = !ids.length;
    $("stats").hidden = !!ids.length;
    if (!ids.length) return;
    $("picked").innerHTML =
      `<strong>已選 ${ids.length} 針</strong><button data-action="modify">編輯角色與組別</button><button data-action="toggle">${allExcluded(ids) ? "取消排除" : "排除"}</button><button data-action="clear">取消選取</button>`;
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
    $("order").hidden = !single || !original.injection_order;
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
    if (e.target.matches(".line, .line>.name, .line>.count")) {
      const line = e.target.closest(".line");
      (line.querySelector(".single") || line.querySelector("input")).click();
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
      const ids = b.closest(".line").dataset.ids;
      const id = parseIds(ids)[0];
      if (draft.open.has(id)) draft.open.delete(id);
      else draft.open.add(id);
      render();
      $("rows").querySelector(`.family > [data-ids="${ids}"] .file`)?.focus({ preventScroll: true });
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
    const control = e.target.matches("input") ? 'input[type="checkbox"]' : "select";
    $("rows").querySelector(`.line[data-ids="${ids}"] ${control}`)?.focus({ preventScroll: true });
  };
  $("all").onchange = (e) => {
    picked.clear();
    if (matches) check(matches, e.target.checked);
    else checkAll(e.target.checked);
  };

  $("undo").onclick = restore;
  $("reset").onclick = () => load(source, page, analyzed, folder, true);
  $("filter").oninput = () => {
    picked.clear();
    $("rows").scrollTop = 0;
    render();
  };
  $("filter").addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    $("rows").querySelector(".file,.single")?.focus();
  });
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
    if (more.matches(":popover-open")) return;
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
    if ((e.target === $("filter") && $("filter").value) || $("content").inert)
      return;
    if ($("popover").matches(":popover-open")) return;
    if (e.key === "Escape" && picked.size) {
      e.preventDefault();
      picked.clear();
      paint();
    } else if (e.key === "Escape" && matches) {
      e.preventDefault();
      groupFilter = null;
      $("filter").value = "";
      $("filter").oninput();
      $("filter").focus();
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      restore();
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
