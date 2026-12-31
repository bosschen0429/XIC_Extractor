import { readerMissing, state } from "./analysis_state.js";
import { compareBlank } from "./lc_method.js";
import { $, api, latestOnly } from "./analysis_ui.js";

const field = key => $("dda-" + key);
const display = n => Number(n.toFixed(6));
export const formatScanRange = bounds => bounds.map(display).join("–");

function bindRange() {
  const panel = field("range");
  const low = field("low"), high = field("high");
  const left = field("left"), right = field("right");
  const track = left.parentElement;
  const reset = field("reset");
  let start, end, initial;

  function values() {
    return [low, high].map((node, i) => {
      const value = node.valueAsNumber;
      const bound = i ? end : start;
      if (value === display(initial[i])) return initial[i];
      return value === display(bound) ? bound : value;
    });
  }

  function update() {
    const [lo, hi] = values();
    const hint = "請在空白針範圍 " + formatScanRange([start, end]) + " 內設定，下限須小於上限。";
    low.setCustomValidity(lo >= start && lo < hi && hi <= end ? "" : hint);
    reset.disabled = lo === initial[0] && hi === initial[1];
    if (!low.validity.valid || !high.validity.valid) return;
    left.value = lo;
    right.value = hi;
    for (const [key, value] of [["--left", lo], ["--right", hi]])
      track.style.setProperty(key, ((value - start) / (end - start)) * 100 + "%");
  }
  function restore(bounds = initial) {
    low.value = display(bounds[0]);
    high.value = display(bounds[1]);
    update();
  }
  const notify = () => low.dispatchEvent(new Event("input", { bubbles: true }));
  reset.onclick = () => { restore(); notify(); };
  low.oninput = high.oninput = update;
  for (const slider of [left, right]) {
    const lower = slider === left;
    function move(value) {
      const [lo, hi] = values();
      const next = Math.max(start, Math.min(end, value));
      if (lower && next < hi) low.value = display(next);
      if (!lower && next > lo) high.value = display(next);
      update();
    }
    slider.oninput = () => {
      const value = slider.valueAsNumber;
      const unit = end - start >= 100 ? 1 : .1;
      move(value <= start || value >= end ? value : Math.round(value / unit) * unit);
    };
    slider.onkeydown = event => {
      const step = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[event.key];
      if (!step) return;
      event.preventDefault();
      move(slider.valueAsNumber + step * (event.shiftKey ? 10 : 1));
      notify();
    };
  }
  return {
    hide() { panel.hidden = panel.disabled = true; },
    show(bounds, selected) {
      [start, end] = bounds;
      initial = selected;
      panel.hidden = panel.disabled = false;
      reset.textContent = start === selected[0] && end === selected[1] ? "恢復全範圍" : "恢復方法範圍";
      for (const slider of [left, right]) {
        slider.min = start;
        slider.max = end;
      }
      restore();
    },
    values: () => panel.hidden ? null : values(),
    custom: () => panel.hidden || reset.disabled ? null : values(),
    retain(bounds) {
      if (!panel.hidden && bounds && bounds[0] >= start && bounds[1] <= end) restore(bounds);
    },
  };
}

export function bindMethod(blank, fromFile, defaults) {
  const range = bindRange();
  const segment = field("segment");
  const reference = field("reference");
  const info = field("source");
  const keys = ["intensity_threshold", "inclusion_tolerance_ppm", "exclusion_tolerance_ppm"];
  const next = latestOnly();
  const manual = new Set();
  let pending, previous, blankData, referenceData;

  function note(text, warning = false) {
    info.textContent = text;
    info.toggleAttribute("data-warning", warning);
  }
  function applySettings() {
    const settings = (referenceData || blankData)?.settings ?? {};
    field("auto").hidden = !manual.size;
    for (const key of keys) {
      if (manual.has(key)) continue;
      field(key).value = settings[key] ?? defaults[key];
      field(key).setCustomValidity("");
      field(key + "-origin").textContent = key in settings ? (referenceData ? "參考方法" : "空白 RAW") : "預設";
    }
  }
  for (const key of keys) {
    field(key).addEventListener("input", () => {
      manual.add(key);
      field(key + "-origin").textContent = "手動";
      field("auto").hidden = false;
    });
  }
  field("auto").onclick = () => {
    manual.clear();
    applySettings();
    field("method").dispatchEvent(new Event("input", { bubbles: true }));
  };
  applySettings();

  function selectRange() {
    if (!segment.disabled && !segment.value) {
      range.hide();
      note("空白針有多個不連續的掃描區段，請選擇這次要排除的範圍。");
      return;
    }
    const bounds = blankData.ranges[Number(segment.value)];
    const [low, high] = bounds;
    const choices = referenceData?.ranges.filter(([a, b]) => b > low && a < high) ?? [];
    if (!referenceData) {
      range.show(bounds, bounds);
      note(Object.keys(blankData.settings).length ? "已從空白 RAW 帶入可辨識的儀器設定。" : "");
    } else if (choices.length === 1) {
      const [a, b] = choices[0];
      range.show(bounds, [Math.max(a, low), Math.min(b, high)]);
      const clipped = a < low || b > high;
      note("參考方法 " + formatScanRange([a, b]) + " m/z　·　空白針 " + formatScanRange(bounds) +
        " m/z" + (clipped ? "　自動帶入重疊範圍" : ""), clipped);
    } else {
      range.show(bounds, bounds);
      note(choices.length ? "參考方法有多個掃描區段，請調整範圍。" :
        "參考方法與此區段沒有重疊，已沿用空白針範圍。", true);
    }
  }
  segment.onchange = () => { selectRange(); field("range").dispatchEvent(new Event("input", { bubbles: true })); };

  function read(raw, signal) {
    return api("/api/exclusion/method", { raw, dll_dir: state.config.settings.dll_dir }, signal);
  }
  async function load(raw, ref, signal, custom) {
    range.hide();
    segment.hidden = segment.disabled = true;
    field("coverage").hidden = !raw;
    field("lc").replaceChildren();
    referenceData = null;
    if (blankData?.path !== raw) blankData = null;
    applySettings();
    if (!raw) return false;
    note("正在讀取 MS1 掃描範圍…");
    try {
      if (!raw.toLowerCase().endsWith(".raw") || (ref && !ref.toLowerCase().endsWith(".raw")))
        throw new Error("請選擇 .raw 檔案。");
      if (!blankData) {
        const data = await read(raw, signal);
        if (signal.aborted) return false;
        blankData = { path: raw, ...data };
      }
      if (ref) {
        const method = ref === raw ? blankData : await read(ref, signal);
        if (signal.aborted) return false;
        referenceData = method;
        field("lc").append(compareBlank(blankData.lc, method.lc));
      }
      applySettings();
      field("duration").textContent = "空白針 " + blankData.lc.duration_min + " 分鐘";
      const ranges = blankData.ranges;
      segment.replaceChildren(new Option("選擇空白針掃描區段", ""),
        ...ranges.map((bounds, i) => new Option(formatScanRange(bounds) + " m/z", i)));
      segment.hidden = segment.disabled = ranges.length === 1;
      const hits = ranges.filter(([lo, hi]) => referenceData?.ranges.some(([a, b]) => b > lo && a < hi));
      if (hits.length === 1) segment.value = ranges.indexOf(hits[0]);
      if (custom) {
        const index = ranges.findIndex(([lo, hi]) => custom[0] >= lo && custom[1] <= hi);
        if (index >= 0) segment.value = String(index);
      }
      selectRange();
      range.retain(custom);
      return true;
    } catch (err) {
      if (signal.aborted) return false;
      previous = null;
      note(err.message, true);
      return false;
    }
  }
  function changed() {
    if (fromFile() || readerMissing()) return;
    const raw = blank.value.trim();
    const ref = reference.value.trim();
    const id = JSON.stringify([raw, ref]);
    if (id === previous) return;
    previous = id;
    pending = load(raw, ref, next());
  }
  blank.addEventListener("input", changed);
  reference.addEventListener("input", changed);
  return {
    inputs() {
      return {
        scan_range: range.values(),
        blank_revision: blankData.revision,
        reference_raw: reference.value.trim(),
        reference_revision: referenceData?.revision,
      };
    },
    reload() {
      blankData = null;
      pending = load(blank.value.trim(), reference.value.trim(), next(), range.custom());
    },
    async ready() {
      changed();
      const current = pending;
      return await current && current === pending && !fromFile() && !field("range").hidden;
    },
  };
}
