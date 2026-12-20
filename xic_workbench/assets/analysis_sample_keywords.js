import { esc, groupKey, study } from "./analysis_sample_groups.js";
export function bindSampleKeywords({
  dialog,
  $,
  rows,
  tree,
  draft,
  allIds,
  picked,
  paint,
  save,
  render,
}) {
  const proposal = new Map(),
    skipped = new Set();
  function keywords(on) {
    for (const el of [$("rows"), $("note").parentElement]) el.hidden = on;
    dialog.querySelector(".head").classList.toggle("active", on);
    for (const el of [$("kw"), $("matches"), $("kwActions")]) el.hidden = !on;
    $("file-actions").hidden = on;
    if (!on) {
      $("query").value = "";
      return;
    }
    picked.clear();
    paint();
    $("popover").hidePopover();
    const samples = rows().filter(study),
      n = samples.filter((r) => r.keep).length;
    $("kw").innerHTML =
      '<option value="all">全部 Sample · ' +
      samples.length +
      "</option>" +
      (n ? '<option value="kept">已勾選的 Sample · ' + n + "</option>" : "");
    skipped.clear();
    suggest();
  }
  function highlighted(file, terms) {
    const parts = [],
      low = file.toLowerCase();
    let from = 0;
    while (from < file.length) {
      const hits = terms
        .map((t) => [low.indexOf(t.toLowerCase(), from), t.length])
        .filter((a) => a[0] >= 0)
        .sort((a, b) => a[0] - b[0] || b[1] - a[1]);
      if (!hits.length) break;
      let [pos, n] = hits[0];
      parts.push(
        esc(file.slice(from, pos)),
        "<mark>" + esc(file.slice(pos, pos + n)) + "</mark>",
      );
      from = pos + n;
    }
    return parts.join("") + esc(file.slice(from));
  }
  function suggest() {
    const scope = allIds().filter(
      (i) => study(rows()[i]) && ($("kw").value === "all" || rows()[i].keep),
    );
    const names = [
      ...new Map(
        $("query")
          .value.split(/[,，、;；]/)
          .map((s) => s.trim())
          .filter(Boolean)
          .map((t) => [t.toLowerCase(), t]),
      ).values(),
    ];
    const bins = names.map(() => []),
      other = [],
      amb = [];
    proposal.clear();
    const view = $("matches");
    view.scrollTop = 0;
    if (!names.length) {
      view.innerHTML =
        tree()
          .map((f) => {
            const a = f.ids.filter((i) => scope.includes(i));
            return a.length
              ? "<details " +
                  (scope.length < 30 ? "open" : "") +
                  "><summary>" +
                  esc(f.name) +
                  "　" +
                  a.length +
                  " 針</summary>" +
                  files(a) +
                  "</details>"
              : "";
          })
          .join("") || '<div class="empty">沒有 Sample</div>';
      totals();
      return;
    }
    for (const i of scope) {
      const low = rows()[i].file.toLowerCase();
      const found = names.filter((t) => low.includes(t.toLowerCase()));
      const distinct = found.filter(function hasIndependentMatch(t) {
        const k = t.toLowerCase();
        for (let p = low.indexOf(k); p >= 0; p = low.indexOf(k, p + 1)) {
          if (
            !found.some((v) => {
              if (v.length <= k.length) return false;
              const start = low.indexOf(
                v.toLowerCase(),
                Math.max(0, p + k.length - v.length),
              );
              return start >= 0 && start <= p;
            })
          )
            return true;
        }
        return false;
      });
      if (!distinct.length) {
        other.push(i);
        continue;
      }
      const r = rows()[i];
      if (distinct.length > 1) {
        amb.push(
          "<label><span>" +
            highlighted(r.file, distinct) +
            '</span><select class="resolve" data-i="' +
            i +
            '" aria-label="' +
            esc(r.file) +
            '"><option value="">保持原狀</option>' +
            distinct.map((t) => "<option>" + esc(t) + "</option>").join("") +
            "</select></label>",
        );
        continue;
      }
      const name = distinct[0];
      if (!skipped.has(i)) proposal.set(i, name);
      const previous =
        r.group && groupKey(r.group) !== groupKey(name)
          ? "<em>原組 " + esc(r.group) + "</em>"
          : "";
      bins[names.indexOf(name)].push(
        '<label><input type="checkbox" ' +
          (skipped.has(i) ? "" : "checked") +
          ' data-i="' +
          i +
          '" value="' +
          esc(name) +
          '"><span>' +
          highlighted(r.file, [name]) +
          "</span>" +
          previous +
          "</label>",
      );
    }
    const cards = names
      .map(
        (t, j) =>
          '<div class="kwbox"><strong>' +
          esc(t) +
          '<span class="kwcount"></span></strong>' +
          (bins[j].join("") || '<div class="empty">沒有單獨命中的檔名</div>') +
          "</div>",
      )
      .join("");
    view.innerHTML =
      '<div class="kwlist">' +
      cards +
      "</div>" +
      (amb.length
        ? '<div class="kwbox" style="margin-top:12px"><strong class="ambig">符合多組，請選擇<span>' +
          amb.length +
          " 針</span></strong>" +
          amb.join("") +
          "</div>"
        : "") +
      (other.length
        ? "<details><summary>未命中 · " +
          other.length +
          " 針</summary>" +
          files(other) +
          "</details>"
        : "");
    totals();
  }
  function files(ids) {
    return (
      '<div class="unmatched">' +
      ids.map((i) => "<span>" + esc(rows()[i].file) + "</span>").join("") +
      "</div>"
    );
  }
  function totals() {
    const added = [...proposal.keys()].filter((i) => !rows()[i].keep).length;
    const changed = [...proposal].filter(
      ([i, t]) => rows()[i].group && groupKey(rows()[i].group) !== groupKey(t),
    ).length;
    $("kwNote").textContent = !$("query").value.trim()
      ? "比對檔名，不分大小寫"
      : proposal.size +
        " 針 · " +
        new Set([...proposal.values()].map(groupKey).filter(Boolean)).size +
        " 組" +
        (added ? "　新勾選 " + added + " 針" : "") +
        (changed ? "　改組 " + changed + " 針" : "");
    $("applyKw").disabled = !proposal.size;
    $("applyKw").textContent = added ? "勾選並分組" : "套用分組";
    for (const el of $("matches").querySelectorAll(".kwcount")) {
      const card = el.closest(".kwbox"),
        n = card.querySelectorAll("input:checked").length,
        all = card.querySelectorAll("input").length;
      el.textContent = (n < all ? n + "/" : "") + all + " 針";
    }
  }
  $("query").oninput = () => {
    if (!$("query").value.trim()) {
      if (!$("kw").hidden) keywords(false);
      return;
    }
    if ($("kw").hidden) keywords(true);
    else suggest();
  };
  $("cancelKw").onclick = () => keywords(false);
  $("kw").onchange = suggest;
  $("matches").onchange = (e) => {
    const el = e.target;
    if (!el.hasAttribute("data-i")) return;
    const i = +el.dataset.i;
    if (el.matches("input")) {
      if (el.checked) skipped.delete(i);
      else skipped.add(i);
    }
    if (el.value && (el.checked || el.matches("select")))
      proposal.set(i, el.value);
    else proposal.delete(i);
    totals();
  };
  $("applyKw").onclick = () => {
    if (!proposal.size) return;
    save();
    for (const [i, group] of proposal) {
      rows()[i].keep = true;
      rows()[i].groupInput = group;
    }
    const affected = tree().filter((f) => f.ids.some((i) => proposal.has(i)));
    for (const f of affected) {
      for (const s of f.sets)
        if (s.ids.some((i) => proposal.has(i))) delete draft().rules[s.key];
      if (f.ids.length > 1) {
        draft().open.add(f.ids[0]);
        draft().compact.add(f.ids[0]);
      }
    }
    keywords(false);
    render();
    const item = $("rows").children[tree().indexOf(affected[0])];
    $("rows").scrollTop +=
      item.getBoundingClientRect().top - $("rows").getBoundingClientRect().top;
  };

  return () => keywords(false);
}
