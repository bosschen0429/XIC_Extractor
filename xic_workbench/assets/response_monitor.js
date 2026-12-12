import { analysis, state } from "./analysis_state.js";
import { $, api, bindJobButton, button, el, isBusy } from "./analysis_ui.js";

const fields = {
  raw_dir: "response-folder",
  reference_file: "response-history",
  prefix: "response-prefix",
};
const inputs = () => Object.fromEntries(
  Object.entries(fields).map(([key, id]) => [key, $(id).value.trim()]),
);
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

const comparable = row => row.signals.filter(s => s.fixed != null || s.recent != null).length;

function rating(row) {
  const count = comparable(row);
  const missing = row.signals.filter(s => s.missing).length;
  if (!count && !missing) return row.signals.some(s => s.area != null) ? "基準不足" : "無可用峰";
  const flags = [];
  if (row.low_count) flags.push(`${row.low_count} 支偏低`);
  if (missing) flags.push(`${missing} 支待確認`);
  return flags.join(" · ") || `${count} 支未偏低`;
}

function reading(value, limit) {
  const text = el("span", percent(value, limit));
  if (value != null && value <= limit) text.className = "rs-low";
  return text;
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
    el("div", `${row.stamp.slice(0, 19).replace("T", " ")} · ${row.panel} · MS1 偏移警示 ${row.shift_windows} 窗 · 無掃描 ${row.scan_gaps} 窗`),
    el("div", `固定基準　${baseline}`, useHistory && !row.fixed_names.length ? "rs-caution" : ""),
    el("div", `近期基準　${recent}`),
  );
  let background = "背景訊號　可用參考不足";
  if (row.background_count) {
    const ranges = row.background_low.map(start => `${start}–${start + data.bin_minutes}`).join("、");
    background = `背景訊號　${row.background_count} 段可比，${ranges ? ranges + " 分鐘同步偏低" : "未見同步偏低"}`;
    background += row.fixed_names.length ? "（對固定基準）" : "（對近期基準）";
  }
  info.append(el("div", background, row.background_low.length ? "rs-caution" : ""));
  const { wrap, body } = table(["內標候選", "對固定基準", "對近期基準", "峰面積（強度 × 秒）", "峰頂 RT（分）"]);
  row.signals.forEach((s, i) => {
    const tr = body.insertRow();
    tr.append(el("th", data.labels[i]));
    for (const val of [s.fixed, s.recent]) tr.insertCell().append(reading(val, data.low_percent));
    tr.insertCell().textContent = s.area == null ? "未確認" : Math.round(s.area).toLocaleString();
    tr.insertCell().textContent = s.rt?.toFixed(2) ?? "—";
  });
  container.replaceChildren(title, info, wrap);
}

export function renderResponse(data) {
  const root = $("response-result");
  if (!data) {
    root.hidden = true;
    if (analysis.snapshot.job?.kind === "response" && !analysis.snapshot.running) watch(false);
    return;
  }
  for (const [key, id] of Object.entries(fields)) $(id).value = data[key];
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
  const n = rows.filter(row => row.low_count).length;
  const eligible = rows.filter(comparable).length;
  if (data.reference_file && rows.some(row => row.role === "qc" && !row.fixed_names.length))
    root.append(el("p", "部分 QC 與歷史 QC 的方法、梯度或時間不符。這些針僅顯示可用的近期比較。", "rs-caution"));
  const summary = el("div", undefined, "tool-result-head");
  const count = eligible ? `${eligible} 針可比 · ${n} 針有內標偏低` : "尚無可比的內標";
  summary.append(el("strong", `共 ${rows.length} 針 · ${count}`),
    el("span", `上排對固定基準，下排對前 ${data.recent_count} 針中位數 · ≤ ${data.low_percent}% 標色`, "subtle"));
  const { wrap, body } = table(["進樣（最新在前）", "內標狀態", ...data.labels]);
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
    const status = tr.insertCell();
    status.textContent = rating(row);
    if (row.low_count > 1) status.className = "rs-low";
    else if (row.low_count || row.signals.some(s => s.missing)) status.className = "rs-caution";
    for (const s of row.signals) {
      const cell = tr.insertCell();
      if (s.area == null) {
        cell.textContent = "未確認";
        if (s.missing) cell.className = "rs-caution";
      } else {
        cell.append(reading(s.fixed, data.low_percent), reading(s.recent, data.low_percent));
      }
    }
    if (row === rows[0]) select(row, tr);
  }
  root.append(summary, wrap,
    el("p", "點檔名看單針。— 表示基準不足，未確認的峰不算零。內標下降也可能受基質、加標或進樣影響，僅供排查。", "subtle"),
    selected,
    el("p", `背景輔助檢查 · 每 ${data.bin_minutes} 分鐘比較 D5、m/z 252 與 391，至少兩者剩下 ≤ ${data.background_percent}% 才標示。背景不計入內標警示。`, "subtle"));
}
