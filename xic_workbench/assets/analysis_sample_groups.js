export const esc = (s) =>
  String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
export const parseIds = (text) => text.split(",").map(Number);
export const study = (r) => r.sample_role === "sample";
const groupName = (name) => name.trim().replace(/\s+/gu, " ");

export function groupKey(name) {
  const key = Array.from(groupName(name), (c) =>
    c === "ı" ? c : c.toLowerCase().toUpperCase(),
  ).join("");
  return key === "OTHER" ? "" : key;
}

export function previewGroups(rows) {
  const names = new Map([["", ""]]);
  for (const r of rows) {
    const key = groupKey(r.groupInput);
    if (!names.has(key)) names.set(key, groupName(r.groupInput));
    r.group = names.get(key);
  }
}

export function tokenize(file) {
  const parts = [];
  for (let m of file.matchAll(
    /\p{Lu}+(?=\p{Lu}\p{Ll})|\p{Lu}?\p{Ll}+|\p{Lu}+|\p{Lo}+|\d+/gu,
  )) {
    parts.push(m[0]);
  }
  return {
    parts,
    shape: parts.map((p) => (/^\d+$/.test(p) ? "n" : "w")).join(""),
  };
}
export function filenamePatterns(rows) {
  function shared(ids) {
    let s = rows[ids[0]].raw_stem;
    for (let i of ids)
      while (s && !rows[i].raw_stem.startsWith(s)) s = s.slice(0, -1);
    return s.replace(/[-_.+ ]+$/, "") || "多個檔名";
  }

  function partsFor(ids) {
    if (ids.length < 2) return [];
    const cols = rows[ids[0]].parts.flatMap((_, j) => {
      const values = [...new Set(ids.map((i) => rows[i].parts[j]))];
      return values.length > 1 && values.length < ids.length
        ? [{ j, values }]
        : [];
    });
    return cols;
  }

  const ids = rows.map((_, i) => i);
  let clusters = buckets(
    rows,
    ids,
    (r) => r.raw_stem.split(/[-_.+\s]/)[0] || r.raw_stem,
  );
  if (
    new Set(rows.map((r) => r.shape)).size === 1 &&
    new Set(rows.map((r) => r.sample_role)).size === 1 &&
    (clusters.length === 1 || partsFor(ids).length > 0)
  )
    clusters = [ids];
  return clusters.flatMap(cluster => buckets(rows, cluster, r => r.shape))
    .map(set => ({ ids: set, key: set.join(","), name: shared(set), axis: partsFor(set) }))
    .filter(set => set.axis.length);
}
export function buckets(rows, ids, key) {
  const bins = new Map();
  for (let i of ids) {
    let k = key(rows[i]);
    if (!bins.has(k)) bins.set(k, []);
    bins.get(k).push(i);
  }
  return [...bins.values()].sort((a, b) => b.length - a.length);
}
