import { $ } from "./workspace_ui.js";

export const mzKeys = ["mz_min", "mz_max"];
export const rtKeys = ["rt_min", "rt_max"];
export const keys = ["nearest_mz", ...mzKeys, ...rtKeys];
export const field = key => $(key.replace("_", "-"));
const routeKey = key => key === "nearest_mz" ? "mz" : key;

export function readRoute(number) {
  const filters = {};
  for (const key of keys) {
    const value = number(routeKey(key));
    if (value !== undefined) filters[key] = value;
  }
  return filters;
}

export function writeRoute(params, filters) {
  for (const key of keys)
    if (filters[key] != null) params.set(routeKey(key), String(filters[key]));
}

export function fill(filters) {
  for (const key of keys) field(key).value = filters[key] ?? "";
}

export function read(nearest) {
  if (!validate(nearest)) throw new Error($("nearest-mz-error").textContent);
  const filters = {};
  for (const key of nearest ? ["nearest_mz", ...rtKeys] : [...mzKeys, ...rtKeys]) {
    const text = field(key).value.trim();
    if (text) filters[key] = Number(text);
  }
  return filters;
}

export function validate(nearest) {
  const text = $("nearest-mz").value.trim();
  const value = Number(text);
  const invalid = nearest && text !== "" &&
    (!Number.isFinite(value) || value <= 0);
  const message = invalid ? "請輸入大於 0 的 m/z。" : "";
  $("nearest-mz").setCustomValidity(message);
  $("nearest-mz").setAttribute("aria-invalid", String(invalid));
  $("nearest-mz-error").textContent = message;
  $("nearest-mz-error").hidden = !invalid;
  return !invalid;
}

function rangeChipLabel(prefix, lo, hi, unit = "") {
  const suffix = unit ? ` ${unit}` : "";
  if (lo != null && hi != null) return `${prefix} ${lo}–${hi}${suffix}`;
  if (lo != null) return `${prefix} ≥ ${lo}${suffix}`;
  return `${prefix} ≤ ${hi}${suffix}`;
}

export const hasMzRange = filters => mzKeys.some(key => filters[key] != null);

export function activeRanges(filters) {
  const ranges = [];
  for (const [key, fields, prefix, unit] of [
    ["mz_range", mzKeys, "m/z", ""],
    ["rt_range", rtKeys, "RT", "min"],
  ]) {
    const [lo, hi] = fields.map(name => filters[name]);
    if (lo == null && hi == null) continue;
    ranges.push({
      key, label: rangeChipLabel(prefix, lo, hi, unit),
      clear() { for (const name of fields) field(name).value = ""; },
    });
  }
  return ranges;
}
