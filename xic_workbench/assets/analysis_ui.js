import { state } from "./analysis_state.js";
import * as ui from "./workspace_ui.js";

export const { $, node: el } = ui;
export { ui };
export const OUTPUT_LABEL = "結果存放位置";
export const pathFields = [
  ["raw_dir", "RAW 資料夾", "folder"],
  ["output_dir", OUTPUT_LABEL, "folder"],
  ["dll_dir", "RawFileReader DLL 資料夾", "folder"],
];
export const { api } = ui;
export function status(text, error = false) {
  ui.toast(text, error ? "error" : "info");
}
export function done(text, action = null) {
  return ui.toast(text, "ok", { action });
}
export async function act(fn) {
  try {
    return await fn();
  } catch (error) {
    if (error.name !== "AbortError") status(error.message, true);
    return null;
  }
}
export function latestOnly() {
  let request = new AbortController();
  return () => {
    request.abort();
    request = new AbortController();
    return request.signal;
  };
}
export function bindDraft(dialog, { title, message, dirty, discard, primary }) {
  let pending;
  dialog.addEventListener("cancel", async event => {
    event.preventDefault();
    if (pending) await pending;
    if (!dialog.open) return;
    if (dirty()) {
      pending = ui.confirm({
        title, message, accept: "捨棄修改", cancel: "繼續編輯", danger: true,
      });
      const confirmed = await pending;
      pending = null;
      if (!confirmed) return;
      discard?.();
    }
    dialog.close();
  });
  dialog.addEventListener("keydown", event => {
    if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) || event.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.repeat) return;
    if (event.target.closest(":popover-open")) return event.target.form?.requestSubmit();
    const action = primary();
    if (!action.checkVisibility() || action.disabled) return;
    action.focus({ preventScroll: true });
    action.click();
  });
}

export const { svgNode } = window.XicUI;
export function scrollTable(headers, cls = "timeline-table") {
  const wrap = el("div", undefined, "table-scroll");
  const table = el("table", undefined, cls);
  const head = table.createTHead().insertRow();
  for (const title of headers) head.append(el("th", title));
  wrap.append(table);
  return { wrap, head, body: table.createTBody() };
}
export function bindAction(trigger, work) {
  trigger.onclick = async () => {
    if (trigger.hasAttribute("aria-busy")) return;
    trigger.setAttribute("aria-busy", "true");
    try {
      await act(work);
    } finally {
      trigger.removeAttribute("aria-busy");
    }
  };
}
export function bindJobButton(trigger, start) {
  trigger.form.onsubmit = (event) => event.preventDefault();
  bindAction(trigger, () => trigger.form.reportValidity() && start());
}
export function button(label, fn, cls = "", iconName = "") {
  const node = el("button", undefined, cls);
  node.type = "button";
  if (iconName) node.append(ui.icon(iconName));
  node.append(label);
  node.addEventListener("click", () => act(fn));
  return node;
}
export function iconButton(label, iconName, fn = null) {
  const node = el("button", undefined, "icon-only");
  node.type = "button";
  node.dataset.hint = label;
  node.setAttribute("aria-label", label);
  node.append(ui.icon(iconName));
  if (fn) node.addEventListener("click", () => act(fn));
  return node;
}
export function pathTail(path, parts = 2) {
  const segments = String(path || "")
    .replace(/[\\/]+$/, "")
    .split(/[\\/]/)
    .filter(Boolean);
  return segments.length > parts
    ? `…\\${segments.slice(-parts).join("\\")}`
    : String(path || "");
}
let page;
export function connectPage(hooks) {
  page = hooks;
}
export function isBusy() {
  return state.importing || page.busy();
}
export function lock() {
  document
    .querySelectorAll("[data-analysis-idle]")
    .forEach(
      (node) =>
        (node.disabled =
          isBusy() ||
          (node.dataset.rtBound === "true" && !$("u-rt-crop")?.checked)),
    );
  page.lock();
}
export const isTemplatePath = (value) =>
  value.startsWith("<") || /[\\/]your[\\/]/i.test(value);
export function field(spec, value, prefix) {
  const kind = spec.kind === "choice" ? "select" : spec.kind;
  const label = el(
    "label",
    undefined,
    `field${kind === "checkbox" ? " checkbox" : ""}`,
  );
  const title = el("span", spec.label);
  const input = document.createElement(kind === "select" ? "select" : "input");
  input.id = `${prefix}${spec.key}`;
  input.dataset.analysisIdle = "";
  input.dataset.key = spec.key;
  if (kind === "select")
    for (const option of spec.options || spec.choices || []) {
      const node = el("option", option);
      node.value = option;
      input.append(node);
    }
  else
    input.type =
      kind === "checkbox" ? "checkbox" : kind === "number" ? "number" : "text";
  if (kind === "number") {
    input.step = spec.step ?? "any";
    if (spec.min !== undefined || spec.minimum !== undefined)
      input.min = spec.min ?? spec.minimum;
    if (spec.max !== undefined || spec.maximum !== undefined)
      input.max = spec.max ?? spec.maximum;
  }
  if (["folder", "file"].includes(kind)) input.className = "path";
  if (kind === "checkbox")
    input.checked = value === true || String(value).toLowerCase() === "true";
  else input.value = value ?? "";
  if (spec.placeholder) input.placeholder = spec.placeholder;
  const help = spec.help ? el("small", spec.help) : null;
  if (["folder", "file"].includes(kind)) {
    const browse = iconButton(`瀏覽${spec.label}`, "folder");
    browse.dataset.browse = input.id;
    browse.dataset.kind = kind;
    browse.dataset.analysisIdle = "";
    const row = el("span", undefined, "input-action");
    row.append(input, browse);
    label.append(title, row);
    if (help) label.append(help);
  } else if (kind === "checkbox") {
    if (help) title.append(help);
    label.append(input, title);
  } else {
    label.append(title, input);
    if (help) label.append(help);
  }
  return label;
}
const pathChecks = new Map();
function checkPath(path, kind, signal) {
  const key = `${kind}|${path}`;
  let check = pathChecks.get(key);
  if (!check) {
    const stop = new AbortController();
    const reply = api("/api/paths/validate", { path, kind }, stop.signal);
    check = { stop, reply, fields: 0 };
    pathChecks.set(key, check);
  }
  const forget = () => {
    if (pathChecks.get(key) === check) pathChecks.delete(key);
  };
  check.fields += 1;
  signal.addEventListener("abort", () => {
    check.fields -= 1;
    if (check.fields) return;
    forget();
    check.stop.abort();
  });
  return check.reply.finally(forget);
}
export function pathField(
  container,
  key,
  label,
  kind,
  value,
  prefix = "u-",
  help = "",
) {
  const wrap = el("div", undefined, "path-line");
  wrap.id = `${prefix}${key}-row`;
  const title = el("label", label);
  title.htmlFor = `${prefix}${key}`;
  const input = el("input", undefined, "path");
  input.id = title.htmlFor;
  input.value = isTemplatePath(String(value || "")) ? "" : value || "";
  input.dataset.analysisIdle = "";
  const raw = ["raw_dir", "data_dir"].includes(key);
  if (raw) input.placeholder = "放 .raw 檔的資料夾";
  const browse = iconButton(`瀏覽${label}`, "folder");
  browse.dataset.browse = input.id;
  browse.dataset.kind = kind;
  browse.dataset.analysisIdle = "";
  wrap.append(title, input, browse);
  if (help) wrap.append(el("small", help, "field-help"));
  container.append(wrap);
  if (key === "targets_csv") return input;
  if (key === "dll_dir") wrap.hidden = true;
  const problem = el("small", "", "field-help");
  problem.id = `${input.id}-problem`;
  problem.setAttribute("role", "status");
  input.setAttribute("aria-describedby", problem.id);
  wrap.append(problem);
  const newCheck = latestOnly();
  const validate = async () => {
    const signal = newCheck();
    const value = input.value.trim();
    delete input.dataset.validatedPath;
    problem.textContent = value ? "檢查路徑中…" : "";
    let result;
    try {
      result = await checkPath(value, key === "output_dir" ? "output" : kind, signal);
    } catch (error) {
      if (signal.aborted || input.value.trim() !== value) return false;
      const retry = button("重新檢查", async () => {
        if (await validate() && raw) await page.sourceChanged(view);
      }, "text-button");
      problem.replaceChildren(`無法檢查路徑。 ${error.message} `, retry);
      input.removeAttribute("aria-invalid");
      return false;
    }
    signal.throwIfAborted();
    if (input.value.trim() !== value) return false;
    input.dataset.validatedPath = result.usable ? value : "";
    problem.textContent = result.usable ? "" : result.message;
    input.setAttribute("aria-invalid", String(!result.usable));
    page.pathChanged(view);
    return result.usable;
  };
  const view = prefix === "t-" ? "targeted" : "untargeted";
  input.addEventListener("input", () => {
    newCheck();
    delete input.dataset.validatedPath;
    problem.textContent = "";
    input.removeAttribute("aria-invalid");
    page.pathChanged(view);
  });
  if (raw) input.addEventListener("xic:validate", () => act(validate));
  input.addEventListener("change", () =>
    act(async () => {
      if (raw) {
        const other = $(key === "data_dir" ? "u-raw_dir" : "t-data_dir");
        if (other?.value === input.value) other.dispatchEvent(new Event("xic:validate"));
        if (await validate()) await page.sourceChanged(view);
      } else await validate();
    }),
  );
  if (input.value && key !== "dll_dir") act(validate);
  return input;
}

export function shareRawDir(id, value) {
  const other = $(id);
  if (!other || other.value === value) return;
  other.value = value;
  other.dispatchEvent(new Event("input", { bubbles: true }));
}

export function focusField(id) {
  const node = $(id);
  if (!node) return;
  for (let parent = node.parentElement; parent; parent = parent.parentElement)
    if (parent.tagName === "DETAILS") parent.open = true;
  node.scrollIntoView({ behavior: "smooth", block: "center" });
  if (node.tagName !== "DETAILS") node.focus({ preventScroll: true });
}

export function bindListUpload(
  prefix,
  receive,
  zone = $(`${prefix}-dropzone`),
) {
  const chooser = $(`${prefix}-import-file`);
  if (chooser) {
    $(`${prefix}-import`).onclick = () => chooser.click();
    chooser.onchange = (event) => {
      receive(event.target.files);
      event.target.value = "";
    };
  }
  for (const type of ["dragenter", "dragover", "dragleave", "drop"]) {
    zone.addEventListener(type, (event) => {
      event.preventDefault();
      zone.classList.toggle(
        "drag-over",
        !isBusy() && ["dragenter", "dragover"].includes(type),
      );
      if (type === "drop") receive(event.dataTransfer.files);
    });
  }
}
export async function readListFile(files) {
  if (files.length !== 1) throw new Error("請一次選擇一個檔案。");
  const file = files[0];
  if (!/\.(xlsx|csv|tsv)$/i.test(file.name))
    throw new Error("請選擇 XLSX、CSV 或 TSV 檔案。不支援 .xls。");
  if (!file.size) throw new Error("檔案是空的，請選擇有資料的清單。");
  if (file.size > 1024 * 1024)
    throw new Error("檔案超過 1 MiB，請只保留清單資料後再匯入。");
  const content = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",")[1]);
    reader.onerror = () => reject(new Error("無法讀取檔案，請重新選擇。"));
    reader.readAsDataURL(file);
  });
  return { name: file.name, content };
}
export async function pickPath(kind, path = "") {
  return (await api("/api/pick", { kind, path })).path;
}
