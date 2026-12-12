import { analysis, state } from "./analysis_state.js";
import { $, api, bindJobButton, button, el, isBusy } from "./analysis_ui.js";
import { isHigh, signed, warningPpm } from "./mass_replay.js";

const fields = {
  raw_dir: "response-folder",
  reference_file: "response-history",
  prefix: "response-prefix",
};
const inputs = () => ({
  ...Object.fromEntries(Object.entries(fields).map(([key, id]) => [key, $(id).value.trim()])),
  include_istd: $("response-istd").checked,
});
const pollSeconds = 30;
let timer, checking = false;

function watch(enabled) {
  clearInterval(timer);
  timer = enabled ? setInterval(poll, pollSeconds * 1000) : null;
  $("response-watch").hidden = enabled;
  $("response-stop").hidden = !enabled;
  $("response-state").textContent = enabled
    ? `監測中 · 每 ${pollSeconds} 秒檢查新檔。忙碌或檢閱結果時暫停，關閉或重整分頁即停止。`
    : "自動監測只在此分頁開啟時運作，逐針讀取已完成的 RAW。";
}

function fail(error) {
  watch(false);
  $("response-error").textContent = error.message;
  $("response-error").hidden = false;
}

async function inspect() {
  $("response-error").hidden = true;
  try {
    await analysis.start("response", { ...inputs(), dll_dir: state.config.settings.dll_dir });
  } catch (error) {
    fail(error);
  }
}

const paused = () => isBusy() || document.body.dataset.mode === "result";

async function poll() {
  if (checking || paused() || !timer) return;
  const session = timer;
  checking = true;
  try {
    const { revisions } = await api("/api/response/status", inputs());
    if (session !== timer || paused()) return;
    const last = analysis.snapshot.results.response;
    if (!last || last.waiting.length ||
        Object.keys(revisions).length !== Object.keys(last.revisions).length ||
        Object.entries(revisions).some(([path, rev]) => last.revisions[path] !== rev))
      await inspect();
  } catch (error) {
    if (session === timer) fail(error);
  } finally {
    checking = false;
  }
}

export function bindResponse(readerReady) {
  watch(false);
  $("response-stop").onclick = () => watch(false);
  $("response-form").oninput = () => {
    watch(false);
    $("response-error").hidden = $("response-result").hidden = true;
  };
  bindJobButton($("response-start"), () => {
    if (readerReady()) return inspect();
  });
  bindJobButton($("response-watch"), () => {
    if (!readerReady()) return;
    watch(true);
    return inspect();
  });
}

function percent(value, limit) {
  if (value == null) return "—";
  if (value > limit && Number(value.toFixed(1)) === limit) return `>${limit}%`;
  return `${Number(value.toFixed(1))}%`;
}

function displayName(name, prefix) {
  const stem = name.replace(/\.raw$/i, "");
  return prefix && stem.startsWith(prefix) ? stem.slice(prefix.length) : stem;
}

function seriesPrefix(rows) {
  const sorted = rows.map(row => row.name).sort();
  if (sorted.length < 2 || sorted[0].length < 22) return "";
  let end = 0;
  while (end < sorted[0].length && sorted[0][end] === sorted.at(-1)[end]) end++;
  const prefix = sorted[0].slice(0, end);
  return prefix.substring(0, prefix.lastIndexOf("_") + 1);
}

function table(headers) {
  const wrap = el("div", undefined, "table-scroll");
  const node = el("table", undefined, "timeline-table");
  const head = node.createTHead().insertRow();
  for (const title of headers) head.append(el("th", title));
  wrap.append(node);
  return { wrap, body: node.createTBody() };
}

export function responseWarnings(row) {
  return [
    row.shift_windows ? "持續偏移" : isHigh(row.max_ppm) && "偏移達警示值",
    row.scan_gaps && "掃描缺口",
    row.background_low.length && "背景同步偏低",
    row.low_count && `${row.low_count} 支內標偏低`,
    row.signals.some(s => s.missing) && "內標待確認",
  ].filter(Boolean).join("、");
}

function standardRating(row) {
  const count = row.signals.filter(s => s.fixed != null || s.recent != null).length;
  const missing = row.signals.filter(s => s.missing).length;
  if (row.low_count && missing) return `${row.low_count} 支偏低 · ${missing} 支待確認`;
  if (row.low_count) return `${row.low_count} / ${count} 支偏低`;
  if (missing) return `${missing} 支待確認`;
  if (!count) return row.signals.some(s => s.measured) ? "基準不足" : "無可用峰";
  return `${count} 支未偏低`;
}

function reading(value, limit) {
  const text = el("span", percent(value, limit));
  if (value != null && value <= limit) text.className = "rs-low";
  return text;
}

function backgroundTable(data, row) {
  const times = row.background.map((_, i) => i * data.bin_minutes);
  const { wrap, body } = table(["背景候選", ...times.map(t => `${t}–${t + data.bin_minutes}`)]);
  wrap.classList.add("rs-background");
  data.background_labels.forEach((name, j) => {
    const tr = body.insertRow();
    tr.append(el("th", name));
    for (const segment of row.background)
      tr.insertCell().append(reading(segment[j], data.background_percent));
  });
  return wrap;
}

function standardDetails(data, row) {
  const details = el("details");
  const low = data.labels.filter((_, i) => row.signals[i].low);
  const missing = data.labels.filter((_, i) => row.signals[i].missing);
  const flags = [
    low.length && low.join("、") + " 偏低",
    missing.length && missing.join("、") + " 待確認",
  ].filter(Boolean);
  details.append(el("summary", "內標趨勢 · " + (flags.join(" · ") || standardRating(row))));
  const { wrap, body } = table(["內標候選", "對固定基準", "對近期基準", "訊號"]);
  row.signals.forEach((s, i) => {
    const tr = body.insertRow();
    tr.append(el("th", data.labels[i]));
    for (const val of [s.fixed, s.recent]) tr.insertCell().append(reading(val, data.low_percent));
    const cell = tr.insertCell();
    cell.textContent = s.missing ? "待確認" : !s.measured ? "未確認" : s.low ? "偏低" :
      s.fixed == null && s.recent == null ? "基準不足" : "未偏低";
    if (s.low) cell.className = "rs-low";
    else if (s.missing) cell.className = "rs-caution";
  });
  details.append(wrap, el("p", `任一比值 ≤ ${data.low_percent}% 就提示偏低。未確認的峰不當作零。峰身分與定量請到 Targeted 檢閱。`, "subtle"));
  return details;
}

function detail(data, row, container, prefix) {
  const title = el("div", undefined, "tool-result-head");
  const check = button("回放這一針", () => {
    document.querySelector('[data-status-mode="replay"]').click();
    $("replay-file").value = row.raw_file;
    $("replay-start").click();
    $("tool-replay").scrollIntoView({ block: "start" });
  });
  check.dataset.analysisIdle = "";
  check.disabled = isBusy();
  title.append(el("strong", row.name), check);
  const info = el("div", undefined, "rs-info");
  const useHistory = data.reference_file && row.role === "qc";
  const short = names => names.map(name => displayName(name, prefix)).join("、");
  const baseline = row.fixed_names.length ? (useHistory ? row.fixed_names[0] : short(row.fixed_names)) :
    useHistory ? "歷史 QC 方法、梯度或時間不符，無法比較" : `尚未累積 ${data.reference_count} 針`;
  const recent = row.recent_names.length === data.recent_count ?
    short(row.recent_names) : `尚未累積 ${data.recent_count} 針`;
  info.append(
    el("div", `${row.stamp.slice(0, 19).replace("T", " ")} · ${row.panel}`),
    el("div", `固定基準　${baseline}`, useHistory && !row.fixed_names.length ? "rs-caution" : ""),
    el("div", `近期基準　${recent}`),
  );
  container.replaceChildren(title, info);
  if (data.labels.length) container.append(standardDetails(data, row));
  if (!row.fixed_names.length && row.recent_names.length < data.recent_count) {
    container.append(el("p", "尚無背景基準。可先檢查本針質量偏移與掃描缺口。", "subtle"));
    return;
  }
  const basis = row.fixed_names.length ? "固定" : "近期";
  container.append(el("strong", `背景訊號 · 對${basis}基準（時間單位為分鐘）`),
    backgroundTable(data, row),
    el("p", `每 ${data.bin_minutes} 分鐘至少兩個背景訊號都降至基準的 ${data.background_percent}% 以下才提示同步偏低。— 表示無法比較。DIOP 等為 m/z 391 的可能來源。`, "subtle"));
}

function backgroundStatus(data, row) {
  if (!row.background_count)
    return !row.fixed_names.length && row.recent_names.length < data.recent_count ? "基準不足" : "參考不足";
  return row.background_low.length
    ? `${row.background_low.length} / ${row.background_count} 段偏低`
    : `${row.background_count} 段未同步偏低`;
}

export function renderResponse(data) {
  const root = $("response-result");
  if (!data) {
    root.hidden = true;
    if (analysis.snapshot.job?.kind === "response" && !analysis.snapshot.running) watch(false);
    return;
  }
  for (const [key, id] of Object.entries(fields)) $(id).value = data[key];
  const standards = data.labels.length > 0;
  $("response-istd").checked = standards;
  if (data.prefix || data.reference_file) $("response-options").open = true;
  root.hidden = false;
  root.replaceChildren();
  if (data.waiting.length) root.append(el("p", "等候 RAW 完成 · " + data.waiting.join("、"), "subtle"));
  for (const entry of data.skipped)
    root.append(el("p", `略過 ${entry.name} · ${entry.error}`, "rs-caution"));
  const rows = data.rows.toReversed();
  if (!rows.length) {
    root.append(el("p", "找不到已完成且符合條件的 QC 或樣本。請確認檔名與方法。"));
    return;
  }
  const prefix = seriesPrefix(rows);
  if (data.reference_file && rows.some(row => row.role === "qc" && !row.fixed_names.length))
    root.append(el("p", "部分 QC 與歷史 QC 的方法、梯度或時間不符。這些針僅顯示可用的近期比較。", "rs-caution"));
  const summary = el("div", undefined, "tool-result-head");
  summary.append(el("strong", `共 ${rows.length} 針 · ${rows.filter(responseWarnings).length} 針有提醒`),
    el("span", `點檔名查看趨勢或回放。偏移絕對值達 ${warningPpm} ppm 標紅。`, "subtle"));
  const headers = ["進樣（最新在前）", "最大偏移 (ppm)", "持續偏移", "掃描缺口", "背景訊號"];
  if (standards) headers.push("內標訊號");
  const { wrap, body } = table(headers);
  wrap.classList.add("rs-series");
  const selected = el("section", undefined, "rs-detail");
  const select = (row, tr) => {
    body.querySelector("[aria-current]")?.removeAttribute("aria-current");
    tr.setAttribute("aria-current", "true");
    detail(data, row, selected, prefix);
  };
  for (const row of rows) {
    const tr = body.insertRow();
    const open = button(displayName(row.name, prefix), () => select(row, tr), "review-link");
    open.title = row.name;
    tr.insertCell().append(open, el("small", (row.role === "qc" ? "QC" : "樣本") + " · " + row.stamp.slice(5, 16).replace("T", " ")));
    const cell = (text, style) => tr.append(el("td", text, style));
    cell(signed(row.max_ppm), isHigh(row.max_ppm) && "rs-low");
    cell(row.max_ppm == null ? "無共識" : `${row.shift_windows} 窗`, row.shift_windows && "rs-caution");
    cell(`${row.scan_gaps} 窗`, row.scan_gaps && "rs-caution");
    cell(backgroundStatus(data, row), row.background_low.length && "rs-low");
    if (standards) cell(standardRating(row), row.low_count ? "rs-low" : row.signals.some(s => s.missing) && "rs-caution");
    if (row === rows[0]) select(row, tr);
  }
  root.append(summary, wrap,
    el("p", `偏移採方法參考的共同讀值，每窗 ${data.window_seconds} 秒。訊號下降也可能受基質或進樣影響，僅供排查。`, "subtle"),
    selected);
}
