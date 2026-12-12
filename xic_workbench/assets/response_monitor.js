import { analysis, state } from "./analysis_state.js";
import { $, api, bindJobButton, button, el, isBusy, scrollTable } from "./analysis_ui.js";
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
let timer, checking = false, picked;

function watch(enabled) {
  clearInterval(timer);
  timer = enabled ? setInterval(poll, pollSeconds * 1000) : null;
  $("response-watch").hidden = enabled;
  $("response-stop").hidden = !enabled;
  $("response-state").hidden = !enabled;
  $("response-state").textContent = enabled
    ? `監測中 · 每 ${pollSeconds} 秒檢查新檔。忙碌或檢閱結果時暫停，關閉或重整分頁即停止。`
    : "";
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

export function responseWarnings(row) {
  return [
    row.shift_windows ? "持續偏移" : isHigh(row.max_ppm) && "偏移達警示值",
    row.scan_gaps && "掃描缺口",
    row.background_low.length && "背景同步偏低",
    row.low_count && `${row.low_count} 支內標偏低`,
    row.signals.some(s => s.missing) && "內標待確認",
  ].filter(Boolean).join("、");
}

const compared = row => row.signals.filter(s => s.fixed != null || s.recent != null).length;
const uncompared = row => row.signals.some(s => s.measured) ? "基準不足" : "無可用峰";

function standardCell(row) {
  const count = compared(row);
  const missing = row.signals.filter(s => s.missing).length;
  if (!count && !missing) return el("td", uncompared(row));
  return el("td",
    [count && `${row.low_count} / ${count}`, missing && `${missing} 待確認`].filter(Boolean).join(" · "),
    row.low_count ? "rs-low" : missing ? "rs-caution" : "rs-quiet");
}

const reading = (value, limit) =>
  el("td", percent(value, limit), value != null && value <= limit ? "rs-low" : "");

function backgroundTable(data, row) {
  const times = row.background.map((_, i) => i * data.bin_minutes);
  const { wrap, body } = scrollTable(["背景候選", ...times.map(t => `${t}–${t + data.bin_minutes}`)]);
  wrap.classList.add("rs-background");
  data.background_labels.forEach((name, j) => {
    const tr = body.insertRow();
    tr.append(el("th", name));
    for (const segment of row.background) tr.append(reading(segment[j], data.background_percent));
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
  const count = compared(row);
  details.open = flags.length > 0;
  details.append(el("summary", "內標趨勢 · " +
    (flags.join(" · ") || (count ? `${count} 支未偏低` : uncompared(row)))));
  const { wrap, body } = scrollTable(["內標候選", "對固定基準", "對近期基準", "訊號"]);
  row.signals.forEach((s, i) => {
    const tr = body.insertRow();
    tr.append(el("th", data.labels[i]));
    for (const val of [s.fixed, s.recent]) tr.append(reading(val, data.low_percent));
    const cell = tr.insertCell();
    cell.textContent = s.missing ? "待確認" : !s.measured ? "未確認" : s.low ? "偏低" :
      s.fixed == null && s.recent == null ? "基準不足" : "未偏低";
    if (s.low) cell.className = "rs-low";
    else if (s.missing) cell.className = "rs-caution";
  });
  details.append(wrap, el("p", `≤ ${data.low_percent}% 標為偏低。待確認的峰不當作零，身分與定量見 Targeted。`, "subtle"));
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
  const warnings = responseWarnings(row);
  const name = el("div", undefined, "rs-title");
  name.append(el("strong", row.name),
    el("span", warnings || "未見提醒", warnings ? "rs-caution" : "subtle"));
  title.append(name, check);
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
  if (row.fixed_names.length || row.recent_names.length === data.recent_count)
    container.append(
      el("strong", `背景訊號 · 對${row.fixed_names.length ? "固定" : "近期"}基準 (%) · RT (min)`),
      backgroundTable(data, row),
      el("p", `同段至少兩個訊號 ≤ ${data.background_percent}% 才算同步偏低。— 無法比較。DIOP 等為 m/z 391 的可能來源。`, "subtle"));
  if (data.labels.length) container.append(standardDetails(data, row));
}

function backgroundCell(data, row) {
  if (!row.background_count)
    return el("td", !row.fixed_names.length && row.recent_names.length < data.recent_count ? "基準不足" : "參考不足");
  return el("td", `${row.background_low.length} / ${row.background_count}`,
    row.background_low.length ? "rs-low" : "rs-quiet");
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
  const limits = [];
  if (data.waiting.length) limits.push(el("p", "等候 RAW 完成 · " + data.waiting.join("、"), "subtle"));
  if (data.skipped.length)
    limits.push(el("p", `略過 ${data.skipped.length} 個檔案 · ` + data.skipped
      .map(entry => `${entry.name}（${entry.error.replace(/。$/, "")}）`).join("、"), "rs-caution"));
  const rows = data.rows.toReversed();
  if (!rows.length) {
    root.replaceChildren(el("p", "找不到已完成且符合條件的 QC 或樣本。請確認檔名與方法。"), ...limits);
    return;
  }
  const prefix = seriesPrefix(rows);
  if (data.reference_file && rows.some(row => row.role === "qc" && !row.fixed_names.length))
    limits.push(el("p", "部分 QC 與歷史 QC 的方法、梯度或時間不符。這些針僅顯示可用的近期比較。", "rs-caution"));
  const headers = ["進樣（最新在前）", "最大偏移 (ppm)", "持續偏移 (窗)", "掃描缺口 (窗)", "背景偏低 (段)"];
  if (standards) headers.push("內標偏低 (支)");
  const { wrap, body } = scrollTable(headers);
  wrap.classList.add("rs-series");
  const selected = el("section", undefined, "rs-detail");
  const lines = new Map();
  const select = (row) => {
    body.querySelector("[aria-current]")?.removeAttribute("aria-current");
    lines.get(row).setAttribute("aria-current", "true");
    detail(data, row, selected, prefix);
  };
  const pick = (row) => {
    picked = row.name;
    select(row);
  };
  for (const row of rows) {
    const tr = body.insertRow();
    lines.set(row, tr);
    const open = button(displayName(row.name, prefix), () => pick(row), "review-link");
    open.title = row.name;
    tr.insertCell().append(open, el("small", (row.role === "qc" ? "QC" : "樣本") + " · " + row.stamp.slice(5, 16).replace("T", " ")));
    tr.append(
      el("td", signed(row.max_ppm), isHigh(row.max_ppm) ? "rs-low" : ""),
      el("td", row.max_ppm == null ? "無共識" : row.shift_windows,
        row.shift_windows ? "rs-caution" : row.max_ppm == null ? "" : "rs-quiet"),
      el("td", row.scan_gaps, row.scan_gaps ? "rs-caution" : "rs-quiet"),
      backgroundCell(data, row));
    if (standards) tr.append(standardCell(row));
  }
  select(rows.find(row => row.name === picked) ?? rows[0]);
  const flagged = data.rows.filter(responseWarnings);
  const summary = el("div", undefined, "status-summary");
  summary.dataset.attention = String(flagged.length > 0);
  const finding = el("strong", flagged.length ? "最早提醒 · " : "未見提醒");
  if (flagged.length) {
    const first = button(displayName(flagged[0].name, prefix), () => {
      pick(flagged[0]);
      lines.get(flagged[0]).scrollIntoView({ block: "center" });
    }, "review-link");
    first.title = flagged[0].name;
    finding.append(first);
  }
  summary.append(finding,
    el("span", `共 ${rows.length} 針` + (flagged.length ? ` · ${flagged.length} 針有提醒` : "")));
  root.replaceChildren(summary, ...limits, wrap,
    el("p", `每窗 ${data.window_seconds} 秒，偏移採方法參考共同讀值，達 ${warningPpm} ppm 標紅。訊號下降可能來自基質或進樣，僅供排查。`, "subtle"),
    selected);
}
