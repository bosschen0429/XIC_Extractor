const $ = (id) => document.getElementById(id);
const fmt = (value, digits) =>
  Number.isFinite(value) ? value.toFixed(digits) : "—";
const count = (value) => Number(value).toLocaleString();
const node = (tag, text, className = "") => {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  element.className = className;
  return element;
};
function bindHints() {
  const tip = node("div", undefined, "workbench-hint");
  tip.id = "workbench-hint";
  tip.setAttribute("role", "tooltip");
  const selector = '[data-hint], input:not([type]), input[type="text"], select, .dialog-close, .icon-only, .icon-button';
  const measure = document.createElement("canvas").getContext("2d");
  function hint(target) {
    if (target.matches(".method-choice")) {
      const clipped = [...target.querySelectorAll("strong, small")].some(
        node => node.scrollHeight > node.clientHeight || node.scrollWidth > node.clientWidth,
      );
      if (!clipped) return "";
    }
    if (target.dataset.hint) return target.dataset.hint;
    if (target.matches("input") && target.scrollWidth > target.clientWidth) return target.value;
    if (target.matches("select")) {
      const option = target.selectedOptions[0];
      if (!option) return "";
      if (option.dataset.hint) return option.dataset.hint;
      const style = getComputedStyle(target);
      measure.font = style.font;
      const available = target.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 18;
      if (measure.measureText(option.label).width > available) return option.label;
    }
    if (target.matches(".dialog-close, .icon-only, .icon-button")) return target.getAttribute("aria-label");
  }
  let owner;
  function hide() {
    if (!owner) return;
    if (owner.getAttribute("aria-describedby") === tip.id) owner.removeAttribute("aria-describedby");
    owner = null;
    tip.remove();
  }
  function show(event) {
    const target = event.target.closest(selector);
    if (!target || event.buttons || owner === target) return;
    hide();
    if (event.type === "focusin" && !event.target.matches(":focus-visible")) return;
    const text = hint(target);
    if (!text) return;
    owner = target;
    if (!target.hasAttribute("aria-describedby") && text !== target.getAttribute("aria-label"))
      target.setAttribute("aria-describedby", tip.id);
    window.XicInspector.wrapLabel(tip, text);
    const dialog = target.closest("dialog[open]");
    const popover = target.closest(":popover-open");
    (popover || dialog || document.body).append(tip);
    const beside = popover || target.matches("circle,rect,.member,.single") || target.closest("td");
    window.XicInspector.placeTooltip(tip, dialog, target.getBoundingClientRect(), null, !beside);
  }
  let pointed;
  document.addEventListener("pointermove", event => {
    if (pointed === event.target || event.pointerType === "touch") return;
    pointed = event.target;
    show(event);
  });
  document.addEventListener("focusin", show);
  document.addEventListener("pointerout", event => {
    pointed = null;
    if (owner && !owner.contains(event.relatedTarget)) hide();
  });
  for (const type of ["focusout", "pointerdown", "click", "input", "change", "dragstart", "scroll", "close"])
    document.addEventListener(type, hide, true);
  document.addEventListener("keydown", event => { if (event.key === "Escape") hide(); });
  window.addEventListener("resize", hide);
  window.addEventListener("blur", hide);
}
bindHints();
function meter(value, total, contested = 0) {
  const wrap = node("span", undefined, "meter");
  const bar = node("span", undefined, "meter-bar");
  const fill = node("span");
  fill.style.width = `${total ? Math.round((value / total) * 100) : 0}%`;
  bar.append(fill);
  if (contested) {
    const mark = node("span", undefined, "meter-contested");
    mark.style.left = `min(${fill.style.width}, 100% - 0.25rem)`;
    mark.style.width = `${Math.round((contested / total) * 100)}%`;
    bar.append(mark);
  }
  const detail = ` / ${count(total)} 針` + (contested ? ` · ${count(contested)} 格跨列競用` : "");
  wrap.dataset.hint = `有值 ${count(value)}${detail}` + (contested ? "，點選查看競用樣本" : "");
  wrap.append(bar, node("span", "有值 ", "sr-only"), node("span", count(value), "meter-text"),
    node("span", detail, "sr-only"));
  return wrap;
}
function excelLink(artifact, label) {
  const link = node("a", undefined, "excel-link");
  const convert = /\.tsv$/i.test(artifact.name);
  link.href = artifact.url + (convert ? "/excel" : "");
  link.download = artifact.name.replace(/\.tsv$/i, ".xlsx");
  link.dataset.hint = `下載 ${link.download}`;
  link.append(icon("download"), label ?? link.download);
  return link;
}
function icon(name, cls = "") {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", `icon${cls ? ` ${cls}` : ""}`);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#i-${name}`);
  svg.append(use);
  return svg;
}
function noticeHost() {
  const dialog = document.activeElement?.closest("dialog:modal") || document.querySelector("dialog:modal");
  if (!dialog) return $("toasts");
  let host = dialog.querySelector(":scope > .toasts");
  if (!host) {
    host = node("div", undefined, "toasts");
    dialog.append(host);
    dialog.addEventListener("close", () => host.remove(), { once: true });
  }
  return host;
}
function toast(message, kind = "info", { action = null } = {}) {
  const notice = node("div", undefined, `toast ${kind}`);
  notice.setAttribute("role", kind === "error" ? "alert" : "status");
  const text = node("p", message);
  const close = document.createElement("button");
  close.type = "button";
  close.setAttribute("aria-label", "關閉訊息");
  close.append(icon("x"));
  close.addEventListener("click", () => notice.remove());
  notice.append(
    kind === "working" ? node("span", undefined, "spinner")
      : icon(kind === "error" ? "alert" : kind === "ok" ? "check-circle" : "info"),
    text,
  );
  if (action) {
    const open = document.createElement("button");
    open.type = "button";
    open.className = "toast-action";
    open.textContent = action.label;
    open.addEventListener("click", action.open);
    notice.append(open);
  }
  notice.append(close);
  const host = action ? $("toasts") : noticeHost();
  if (!action && kind === "ok") host.querySelector(".ok:not(:has(.toast-action))")?.remove();
  for (const previous of host.children) {
    if (previous.className === notice.className && previous.querySelector("p").textContent === message)
      previous.remove();
  }
  host.append(notice);
  while (host.children.length > 4) host.firstElementChild.remove();
  const delay = kind === "error" || kind === "working" || action ? 0 : 5000;
  if (delay) setTimeout(() => notice.remove(), delay);
  return notice;
}
function confirm({ title, message, accept = "確定", cancel = "取消", danger = false }) {
  const dialog = $("confirm-dialog");
  $("confirm-title").textContent = title;
  $("confirm-message").textContent = message;
  dialog.querySelector('button[value="cancel"]').textContent = cancel;
  $("confirm-accept").textContent = accept;
  $("confirm-accept").className = danger ? "danger-button" : "primary";
  dialog.returnValue = "cancel";
  dialog.showModal();
  (danger
    ? dialog.querySelector('button[value="cancel"]')
    : $("confirm-accept")
  ).focus();
  return new Promise((resolve) =>
    dialog.addEventListener(
      "close",
      () => resolve(dialog.returnValue === "ok"),
      { once: true },
    ),
  );
}
const fontScales = [100, 110, 125];
function setFontScale(scale) {
  const value = fontScales.includes(scale) ? scale : 100;
  document.documentElement.style.fontSize = value === 100 ? "" : `${value}%`;
  try {
    if (value === 100) localStorage.removeItem("xic-font-scale");
    else localStorage.setItem("xic-font-scale", value);
  } catch (_) {}
  return value;
}
function setTheme(theme) {
  document.documentElement.dataset.theme =
    theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  try {
    if (theme) localStorage.setItem("xic-theme", theme);
    else localStorage.removeItem("xic-theme");
  } catch (_) {}
}
function formatDuration(seconds) {
  const total = Math.max(0, Math.floor(seconds || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h) return `${h} 小時 ${m} 分`;
  if (m) return `${m} 分 ${String(s).padStart(2, "0")} 秒`;
  return `${s} 秒`;
}
const parseRoute = (hash = window.location.hash) => {
  const params = new URLSearchParams(hash.slice(1));
  params.delete("launch");
  return params;
};
const initialRoute = parseRoute();
const locations = new Map();
const readers = new Map();
let routeFallback = null;
const session = `${Date.now()}-${Math.random()}`;
let position = 0;
let revision = 0;
let restoring = false;
const capture = () => ({
  parts: [...readers].map(([name, reader]) => [name, reader.capture()]),
  scroll: window.scrollY,
});
const mark = () => ({ xicNavigation: session, position });
history.replaceState(mark(), "");
history.scrollRestoration = "manual";
const navigation = {
  register(name, reader) { readers.set(name, reader); },
  onRoute(handler) { routeFallback = handler; },
  setHash(params) {
    if (restoring) return;
    const text = params instanceof URLSearchParams ? params.toString() : String(params || "");
    const target = `${window.location.pathname}${window.location.search}${text ? `#${text}` : ""}`;
    if (`${window.location.pathname}${window.location.search}${window.location.hash}` === target) return;
    history.replaceState(mark(), "", target);
  },
  push() {
    if (restoring) return;
    locations.set(position, capture());
    for (const key of locations.keys()) if (key > position) locations.delete(key);
    position += 1;
    history.pushState(mark(), "");
  },
  back(fallback, matches = () => true) {
    for (let target = position - 1; target >= 0; target -= 1) {
      const location = locations.get(target);
      if (location && matches(Object.fromEntries(location.parts))) {
        history.go(target - position);
        return;
      }
    }
    fallback();
  },
};
window.addEventListener("popstate", (event) => {
  revision += 1;
  const currentRevision = revision;
  if (event.state?.xicNavigation !== session) {
    setTimeout(() => {
      if (revision !== currentRevision) return;
      restoring = true;
      try {
        routeFallback?.(parseRoute());
      } finally { restoring = false; }
    }, 0);
    return;
  }
  locations.set(position, capture());
  position = event.state.position;
  const location = locations.get(position);
  if (!location) {
    setTimeout(() => {
      if (revision !== currentRevision) return;
      restoring = true;
      try {
        routeFallback?.(parseRoute());
      } finally { restoring = false; }
    }, 0);
    return;
  }
  setTimeout(() => {
    if (revision !== currentRevision) return;
    restoring = true;
    try {
      for (const [name, value] of location.parts) readers.get(name)?.restore(value);
      requestAnimationFrame(() => window.scrollTo(0, location.scroll));
    } finally { restoring = false; }
  }, 0);
});
const sessionKey = "xic.workbench.session";
function workbenchFetch(path, options) {
  return fetch(path, {
    ...options,
    mode: "same-origin",
    credentials: "omit",
    headers: {
      "X-XIC-Client": "workbench",
      "X-XIC-Session": localStorage.getItem(sessionKey) || "",
      ...options.headers,
    },
  });
}
function trackWindow() {
  const windowId = crypto.randomUUID();
  let timer;
  const notify = (closed = false) => workbenchFetch("/api/window", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ window: windowId, closed }),
    keepalive: true,
  }).catch(() => {});
  const resume = () => {
    clearInterval(timer);
    notify();
    timer = setInterval(() => notify(), 30000);
  };
  const leave = () => { clearInterval(timer); notify(true); };
  const visible = () => { if (!document.hidden) notify(); };
  window.addEventListener("pageshow", resume);
  window.addEventListener("pagehide", leave);
  document.addEventListener("visibilitychange", visible);
  resume();
  return () => {
    clearInterval(timer);
    window.removeEventListener("pageshow", resume);
    window.removeEventListener("pagehide", leave);
    document.removeEventListener("visibilitychange", visible);
  };
}
async function api(path, values, signal, requestHeaders = {}) {
  const response = await workbenchFetch(path, {
    signal,
    method: values === undefined ? "GET" : "POST",
    headers: {
      ...(values === undefined ? {} : { "Content-Type": "application/json" }),
      ...requestHeaders,
    },
    ...(values === undefined ? {} : { body: JSON.stringify(values) }),
  }).catch(error => {
    if (error.name === "AbortError") throw error;
    throw new Error("無法連上本機工作區。請確認 XIC Extractor 仍在執行，再試一次。");
  });
  const data = await response.json().catch(error => {
    if (error.name === "AbortError") throw error;
    throw new Error("工作區回應不完整。請確認連線後再試。");
  });
  if (!response.ok)
    throw Object.assign(new Error(data.error || `要求失敗（${response.status}）`), {
      detail: data.detail || "",
      code: data.code,
    });
  return data;
}
async function openSession() {
  const fragment = new URLSearchParams(window.location.hash.slice(1));
  const capability = fragment.get("launch");
  const { session_token, ...opened } = await api(
    "/api/session",
    undefined,
    undefined,
    capability ? { "X-XIC-Launch": capability } : {},
  );
  localStorage.setItem(sessionKey, session_token);
  if (capability !== null) {
    fragment.delete("launch");
    const remaining = fragment.toString();
    history.replaceState(
      history.state,
      "",
      `${window.location.pathname}${window.location.search}${remaining ? `#${remaining}` : ""}`,
    );
  }
  return opened;
}
export {
  $,
  api,
  count,
  fmt,
  meter,
  node,
  icon,
  excelLink,
  toast,
  confirm,
  setTheme,
  fontScales,
  setFontScale,
  formatDuration,
  navigation,
  initialRoute,
  trackWindow,
  openSession,
};
