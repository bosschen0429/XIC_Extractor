import { $, el, scrollTable } from "./analysis_ui.js";
import { protectionDetails, renderRows } from "./exclusion_review.js";

const field = key => $("dda-" + key);
const count = value => Math.round(value).toLocaleString("en-US");
const clean = value => Number(value.toFixed(6));

export function bindSpectrum() {
  const plot = field("plot");
  const canvas = plot.querySelector("canvas");
  const tip = field("tip");
  const low = field("left"), high = field("right");
  const review = field("review"), rows = field("rows");
  const conflicts = field("conflicts");
  let result, data, peaks = [], cutoff, hover = -1, yRatio;
  const domain = () => [Number(low.min), Number(high.max)];
  const ratio = mz => (mz - Number(low.min)) / (Number(high.max) - Number(low.min));
  const inside = ([mz]) => mz >= data.scan_range[0] && mz <= data.scan_range[1];

  function pending() {
    result = null;
    hideTip();
    field("count").classList.remove("error");
    field("count").textContent = "正在依 MS1 峰頂強度排序…";
    field("floor").hidden = field("all").hidden = conflicts.hidden = true;
    field("policy").textContent = "";
    plot.classList.add("dda-pending");
    draw();
  }

  function show(next, inputs) {
    data = inputs;
    result = next;
    plot.classList.remove("dda-pending");
    const { named, strengths, rt } = result;
    const limit = data.method.max_entries;
    const size = result.rows.length;
    const [a, b] = domain();
    peaks = result.peaks.filter(([mz]) => mz >= a && mz <= b);
    const inRange = peaks.filter(inside);
    const included = inRange.filter(p => p[2]).length;
    const total = inRange.length;
    cutoff = size === limit ? strengths.at(-1) : undefined;
    field("floor").hidden = !cutoff;
    if (cutoff) field("floor").textContent = "入選最低強度 " + count(cutoff);
    field("all").hidden = !peaks.length;
    field("all").textContent = "查看全部 " + count(peaks.length) + (rt ? " 個時段" : " 個訊號");
    field("count").textContent = total
      ? "範圍內 " + count(total) + (rt ? " 個時段" : " 個訊號") + "　·　選入 " + count(included) + "　·　未選入 " + count(total - included)
      : "範圍內沒有達到強度門檻的背景訊號";
    field("policy").textContent = "　·　" + (rt ? "依 RT 排除" : "全程排除，CSV 不含 RT") + "　·　上限 " + count(limit) + " 列";
    field("total").textContent = size ? "排除清單　" + count(size) + " 列" : "這份清單沒有排除項目。";
    field("breakdown").textContent = "空白背景 " + count(strengths.length) + " 列　·　指定排除 " + count(named) + " 列"
      + (rt && result.whole_run ? "　·　其中 " + count(result.whole_run) + " 列涵蓋全程" : "");
    conflicts.hidden = !result.conflicts.length && !result.outside.length;
    if (!conflicts.hidden) conflicts.replaceChildren(protectionDetails(result));
    draw();
  }

  function draw() {
    const w = plot.clientWidth, h = plot.clientHeight;
    if (!w || !h) return;
    const dpr = window.devicePixelRatio || 1;
    const style = getComputedStyle(plot);
    const color = n => style.getPropertyValue("--" + n).trim();
    const bounds = domain();
    const range = [low.valueAsNumber, high.valueAsNumber];
    if (bounds[1] <= bounds[0]) return;
    const opts = data?.method ?? { intensity_threshold: 1 };
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    const lines = field("ticks");
    lines.replaceChildren();
    const start = ratio(range[0]) * w,
      stop = ratio(range[1]) * w;
    ctx.fillStyle = color("accent-soft");
    ctx.globalAlpha = 0.52;
    ctx.fillRect(start, 0, stop - start, h);
    ctx.globalAlpha = 1;
    const visible = data?.blank_raw === $("exclusion-blank").value.trim() ? peaks.filter(([m]) => m >= bounds[0] && m <= bounds[1]) : [];
    const max = visible.reduce((acc, p) => Math.max(acc, p[1]), opts.intensity_threshold);
    const base = Math.floor(Math.log10(opts.intensity_threshold)),
      top = Math.max(base + 1, Math.ceil(Math.log10(max)));
    yRatio = (v) => Math.min(1, Math.max(0, (top - Math.log10(v)) / (top - base)));
    const tick = (text, pos, vertical) => {
      const n = el("span", text, "tick " + (vertical ? "yt" : "xt"));
      n.style[vertical ? "top" : "left"] = 100 * pos + "%";
      lines.append(n);
    };
    ctx.fillStyle = color("line");
    for (let exp = base; exp <= top; exp += Math.max(1, Math.ceil((top - base) / 6))) {
      const y = (top - exp) / (top - base);
      ctx.fillRect(0, Math.min(h - 1, Math.round(y * h)), w, 1);
      const label =
        "10" +
        String(exp)
          .split("")
          .map((d) => (d === "-" ? "⁻" : "⁰¹²³⁴⁵⁶⁷⁸⁹"[+d]))
          .join("");
      tick(label, y, true);
    }
    const spacing = (bounds[1] - bounds[0]) / Math.max(2, Math.floor(w / 83));
    const order = 10 ** Math.floor(Math.log10(spacing));
    const step = Math.max(.000001, [1, 2, 2.5, 5, 10].find(a => a * order >= spacing) * order);
    for (let i = Math.ceil(bounds[0] / step); i <= Math.floor(bounds[1] / step); i++) {
      const r = ratio(i * step);
      tick(clean(i * step), r, false);
      ctx.fillRect(Math.round(r * w), 0, 1, h);
    }
    lines.append(el("span", "m/z", "tick xt unit"));
    const forced = matchMedia("(forced-colors:active)").matches;
    const selected = peak => result && peak[2];
    for (const p of visible.sort((a, b) => Number(selected(a)) - Number(selected(b)))) {
      const [mz, apex] = p;
      const x = ratio(mz) * w,
        y = h * yRatio(apex);
      ctx.fillStyle = forced ? (selected(p) ? "Highlight" : "GrayText") : color(selected(p) ? "accent" : "field-border");
      ctx.fillRect(x, y, selected(p) ? 1.6 : 1, Math.max(1, h - y));
    }
    if (result && cutoff) {
      const y = h * yRatio(cutoff);
      ctx.setLineDash([5, 5]);
      for (const [stroke, width] of [["surface", 3], ["ink", 1.25]]) {
        ctx.beginPath();
        ctx.strokeStyle = color(stroke);
        ctx.lineWidth = width;
        ctx.moveTo(start, y);
        ctx.lineTo(stop, y);
        ctx.stroke();
      }
    }
  }
  function hideTip() {
    hover = -1;
    tip.hidden = true;
  }
  function describe(p) {
    return p[2] ? "已選入" : inside(p) ? "未選入" : "範圍外";
  }
  function showPeak(i) {
    if (!result || !peaks[i]) return hideTip();
    hover = i;
    const p = peaks[i];
    const [mz, apex, , start, stop] = p;
    const x = ratio(mz) * plot.clientWidth;
    tip.textContent = "m/z " + mz.toFixed(6) + "　" + describe(p) + "\n峰頂強度 " + count(apex)
      + (result.rt ? "\n空白時段 " + start + "–" + stop + " min" : "");
    tip.hidden = false;
    tip.style.left = Math.max(0, x + tip.offsetWidth + 12 > plot.clientWidth ? x - tip.offsetWidth - 12 : x + 12) + "px";
    tip.style.top = Math.max(0, Math.min(plot.clientHeight - tip.offsetHeight, yRatio(apex) * plot.clientHeight - 16)) + "px";
  }
  canvas.onpointerleave = canvas.onblur = hideTip;
  canvas.onpointermove = event => {
    if (!result || event.buttons) return hideTip();
    let best = -1, score = 30;
    peaks.forEach(([mz, apex], i) => {
      const dx = Math.abs(ratio(mz) * canvas.clientWidth - event.offsetX);
      const dy = Math.abs(yRatio(apex) * canvas.clientHeight - event.offsetY);
      const d = dx + dy / 5;
      if (dx < 10 && d < score) { best = i; score = d; }
    });
    showPeak(best);
  };
  canvas.onkeydown = event => {
    if (event.key === "Escape") return hideTip();
    if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    event.preventDefault();
    showPeak(Math.max(0, Math.min(peaks.length - 1, hover + (event.key === "ArrowLeft" ? -1 : 1))));
  };
  new ResizeObserver(() => { hideTip(); draw(); }).observe(plot);
  new MutationObserver(draw).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class"] });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", draw);

  field("back").onclick = () => review.close();
  review.onclose = () => rows.replaceChildren();
  review.onkeydown = event => {
    if (event.key !== "Escape") return;
    event.preventDefault();
    review.close();
  };
  field("inspect").onclick = () => {
    const item = { named: result.named, background: result.strengths.length, rt: result.rt };
    field("title").textContent = "排除清單明細";
    renderRows(rows, item, result.rows, result.strengths, true);
    review.showModal();
  };
  field("all").onclick = () => {
    field("title").textContent = "空白背景訊號";
    const search = el("input");
    search.type = "search";
    search.placeholder = "搜尋 m/z";
    const headers = ["狀態", "m/z", "MS1 峰頂強度 ↓"];
    if (result.rt) headers.push("開始 (min)", "結束 (min)");
    const { wrap, body } = scrollTable(headers, "dda-output");
    wrap.classList.add("dda-output-scroll");
    const ranked = [...peaks].sort((a, b) => b[1] - a[1]);
    search.oninput = () => {
      const fragment = document.createDocumentFragment();
      for (const p of ranked) {
        const mz = p[0].toFixed(6);
        if (!mz.includes(search.value.trim())) continue;
        const tr = el("tr");
        const values = [describe(p), mz, count(p[1])];
        if (result.rt) values.push(p[3], p[4]);
        for (const value of values) tr.append(el("td", value));
        fragment.append(tr);
      }
      body.replaceChildren(fragment);
      wrap.scrollTop = 0;
    };
    search.oninput();
    rows.replaceChildren(search, wrap);
    review.showModal();
  };
  return { pending, show };
}
