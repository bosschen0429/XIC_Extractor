import { bindSpectrum } from "./exclusion_spectrum.js";
import { bindMethod } from "./exclusion_method.js";
import { setImporting, state } from "./analysis_state.js";
import {
  $, api, bindAction, bindListUpload, button, el, iconButton,
  isBusy, latestOnly, lock, readListFile,
} from "./analysis_ui.js";

const field = key => $("dda-" + key);
const timed = () => field("rt").value === "timed";
const positive = value => Number.isFinite(Number(value)) && Number(value) > 0;

function ionTable(kind, paste) {
  const { titles, columns } = state.config.exclusion;
  const protect = kind === "targets";
  const labels = protect ? columns : columns.slice(0, 2);
  const table = el("table");
  table.setAttribute("aria-label", titles[kind]);
  const header = table.createTHead().insertRow();
  for (const label of [...labels, ""]) header.append(el("th", label));
  const body = table.createTBody();
  field(kind).append(table);
  const inputs = row => Array.from(row.querySelectorAll("input"));
  const cells = row => inputs(row).map(input => input.value.trim());
  const values = () => Array.from(body.rows, cells).filter(row => row.some(Boolean));
  const changed = () => table.dispatchEvent(new Event("input", { bubbles: true }));

  const clear = button("清空", () => {
    if (undo) {
      const previous = undo;
      undo = null;
      append(previous);
    } else {
      undo = values();
      body.replaceChildren();
      add();
      changed();
    }
  }, "text-button");
  clear.setAttribute("aria-label", "清空" + titles[kind]);
  const jump = button("＋ 新增一列", () => {
    const entry = inputs(body.lastElementChild)[0];
    entry.focus();
    entry.scrollIntoView({ block: "nearest" });
  }, "text-button");
  const actions = el("div", undefined, "dda-row-buttons");
  actions.append(jump, clear);
  field(kind + "-count").parentElement.append(actions);
  let undo = null;
  table.addEventListener("input", event => {
    if (event.target !== table) undo = null;
  });

  function add(values = []) {
    const row = body.insertRow();
    const fields = labels.map((label, index) => {
      const input = el("input");
      input.setAttribute("aria-label", label);
      input.autocomplete = "off";
      if (index !== 1) input.inputMode = "decimal";
      input.value = values[index] ?? "";
      input.placeholder = ["輸入 m/z", "選填", "全程", "全程"][index];
      row.insertCell().append(input);
      return input;
    });
    const remove = iconButton("刪除這一列", "x", () => {
      const next = row.nextElementSibling ?? row.previousElementSibling;
      undo = null;
      row.remove();
      if (!body.rows.length) add();
      inputs(next || body.rows[0])[0].focus();
      changed();
    });
    row.insertCell().append(remove);
    const update = () => {
      const data = cells(row);
      const [mz, , start, stop] = data;
      const filled = data.some(Boolean);
      remove.hidden = !filled;
      fields[0].setCustomValidity(filled && !positive(mz) ? "請輸入大於 0 的 m/z。" : "");
      if (protect) {
        const valid = !start && !stop || start && Number(start) >= 0 && positive(stop) && Number(stop) > Number(start);
        fields[2].setCustomValidity(valid ? "" : "請填完整起訖時間，結束須晚於開始，或兩欄都留空。");
      }
      if (filled && !row.nextElementSibling) add();
    };
    row.oninput = update;
    row.onpaste = event => {
      const text = event.clipboardData.getData("text/plain").trimEnd();
      if (!/[\t\n\r]/.test(text)) return;
      event.preventDefault();
      paste(kind, text);
    };
    row.onkeydown = event => {
      if (event.key !== "Enter" || event.ctrlKey || event.metaKey) return;
      event.preventDefault();
      if (row.nextElementSibling) inputs(row.nextElementSibling)[fields.indexOf(event.target)].focus();
    };
    if (!values.length) update();
    return { row, update };
  }
  function append(data) {
    undo = null;
    const last = body.lastElementChild;
    if (!cells(last).some(Boolean)) last.remove();
    const added = data.map(add);
    for (const item of added) item.update();
    if (!body.rows.length) add();
    if (added.length) field(kind).scrollTop = added[0].row.offsetTop - header.offsetHeight;
    changed();
  }
  add();
  return {
    values, append,
    showCount(count) {
      field(kind + "-count").textContent = count.toLocaleString("en-US") + " 項";
      jump.hidden = count < 4;
      clear.hidden = !count && !undo;
      clear.textContent = undo ? "復原" : "清空";
      clear.setAttribute("aria-label", clear.textContent + titles[kind]);
    },
  };
}

export function bindExclusion() {
  const { titles, settings: defaults } = state.config.exclusion;
  const blank = $("exclusion-blank");
  const mode = $("exclusion-mode");
  const manual = $("exclusion-manual");
  const file = $("exclusion-file");
  const fromFile = () => !file.hidden;
  const method = bindMethod(blank, fromFile, defaults);
  const placeholder = blank.placeholder;
  const editor = field("editor");
  const error = field("import-error");
  let active;
  function edit(kind) {
    active = kind;
    for (const key of Object.keys(titles)) {
      field(key).closest("section").hidden = kind !== key;
      field("tab-" + key).setAttribute("aria-pressed", String(kind === key));
    }
    if (!editor.open) editor.showModal();
    field(kind).querySelector("input").focus();
  }
  field("tab-targets").onclick = field("protect").onclick = () => edit("targets");
  field("tab-named").onclick = field("exclude").onclick = () => edit("named");
  function finish() {
    if (isBusy()) return;
    const invalid = editor.querySelector("input:invalid");
    if (invalid) {
      edit(invalid.closest("#dda-targets") ? "targets" : "named");
      invalid.reportValidity();
      return;
    }
    error.hidden = true;
    editor.close();
    schedule();
  }
  field("close").onclick = finish;
  editor.oncancel = event => { event.preventDefault(); finish(); };
  mode.onclick = () => {
    const useFile = !fromFile();
    file.hidden = file.disabled = !useFile;
    manual.hidden = manual.disabled = useFile;
    mode.textContent = useFile ? "改用表格" : "使用既有配方";
    blank.placeholder = useFile ? "留空則使用配方指定的 RAW" : placeholder;
    blank.required = !useFile;
    blank.dispatchEvent(new Event("input", { bubbles: true }));
    (useFile ? $("exclusion-recipe") : blank).focus();
  };

  const tables = {
    targets: ionTable("targets", paste),
    named: ionTable("named", paste),
  };
  const entries = () => ({ targets: tables.targets.values(), named: tables.named.values() });
  function append(data) {
    if (data.named?.some(row => row[2] || row[3]))
      throw new Error("指定排除只接受 m/z 和名稱。請先確認是否要匯入保護目標。");
    let count = 0;
    for (const key of Object.keys(tables)) {
      if (!data[key]?.length) continue;
      tables[key].append(data[key]);
      count += data[key].length;
    }
    if (!count) throw new Error("沒有可加入的訊號，請確認表格內有 m/z。");
    edit(data[active]?.length ? active : data.targets?.length ? "targets" : "named");
  }
  async function receive(load, kind) {
    if (isBusy()) return;
    error.hidden = true;
    setImporting(true);
    lock();
    try {
      const data = await api("/api/exclusion/import", await load());
      if (!data.unassigned) return append(data);
      append({ [kind]: data.unassigned });
    } catch (err) {
      if (!editor.open) edit(kind);
      error.textContent = err.message;
      error.hidden = false;
    } finally {
      setImporting(false);
      lock();
    }
  }
  function paste(kind, text) {
    receive(() => ({ text }), kind);
  }
  const upload = files => receive(() => readListFile(files), editor.open ? active : "targets");
  bindListUpload("dda", upload);
  for (const [node, kind] of [[editor, null], [field("exclude"), "named"]]) {
    node.ondragover = event => event.preventDefault();
    node.ondrop = event => {
      event.preventDefault();
      event.stopPropagation();
      field("dropzone").classList.remove("drag-over");
      receive(() => readListFile(event.dataTransfer.files), kind || active);
    };
  }
  bindAction(field("export"), async () => {
    const { content } = await api("/api/exclusion/export", entries());
    const link = el("a");
    link.href = URL.createObjectURL(new Blob([Uint8Array.from(atob(content), c => c.charCodeAt(0))]));
    link.download = "DDA.xlsx";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });

  field("max_entries").value = defaults.max_entries;
  const number = key => field(key).valueAsNumber;
  function refresh() {
    const data = entries();
    for (const [key, rows] of Object.entries(data))
      tables[key].showCount(rows.length);
    field("protect").querySelector("span").textContent = data.targets.length ? data.targets.length + " 項" : "匯入 Inclusion list";
    field("exclude").querySelector("span").textContent = data.named.length ? data.named.length + " 項" : "加入已知干擾";
    const hasTimes = data.targets.some(row => row[2] || row[3]);
    field("targets").classList.toggle("times-inactive", !timed() && hasTimes);
    field("targets").classList.toggle("dda-whole", !timed() && !hasTimes);
    field("export").textContent = data.targets.length || data.named.length ? "匯出 Excel" : "下載 Excel 範本";
    const timing = field("timing");
    timing.textContent = timed()
      ? "請確認分析時長與 LC 梯度相同。未填 RT 的目標全程保護。"
      : "所有 m/z 都會全程排除或保護，CSV 不含時間。";
    for (const key of Object.keys(defaults))
      field(key).setCustomValidity(number(key) > 0 ? "" : "請填入大於 0 的數值。");
  }
  manual.addEventListener("input", event => {
    if (!field("range").contains(event.target)) refresh();
  });
  manual.addEventListener("invalid", event => {
    if (field("method").contains(event.target)) field("method").open = true;
  }, true);
  refresh();
  function inputs() {
    return {
      blank_raw: blank.value.trim(), ...entries(), rt: timed(),
      method: {
        max_entries: number("max_entries"),
        intensity_threshold: number("intensity_threshold"),
        inclusion_tolerance_ppm: number("inclusion_tolerance_ppm"),
      },
      exclusion_tolerance_ppm: number("exclusion_tolerance_ppm"),
      ...method.inputs(),
    };
  }
  const spectrum = bindSpectrum();
  const next = latestOnly();
  const footer = field("footer");
  const start = $("exclusion-start");
  let prepared, timer;
  function schedule() {
    const signal = next();
    clearTimeout(timer);
    prepared = null;
    footer.hidden = !fromFile() && field("range").hidden;
    footer.setAttribute("aria-busy", String(!fromFile()));
    field("summary").hidden = fromFile();
    start.querySelector("span").textContent = fromFile() ? "分析空白針並產生排除清單" : "下載 Exclusion.csv";
    start.querySelector("use").setAttribute("href", fromFile() ? "#i-play" : "#i-download");
    start.hidden = false;
    spectrum.pending();
    if (fromFile() || editor.open || !blank.value.trim()) return;
    timer = setTimeout(() => preview(false), 160);
    async function preview(reloaded) {
      if (!await method.ready() || signal.aborted) return;
      const invalid = manual.querySelector("input:invalid");
      if (invalid) {
        field("count").textContent = invalid.validationMessage;
        return;
      }
      const data = inputs();
      try {
        const result = await api("/api/exclusion/background", { ...data, dll_dir: state.config.settings.dll_dir }, signal);
        if (signal.aborted) return;
        if (result.refresh_method) {
          if (reloaded) throw new Error("RAW 持續變更，請在採集完成後重新選取。");
          method.reload();
          return preview(true);
        }
        spectrum.show(result, data);
        prepared = { ...data, blank_version: result.version };
        footer.setAttribute("aria-busy", "false");
        footer.hidden = false;
        start.hidden = !result.rows.length;
      } catch (err) {
        if (!signal.aborted) {
          field("count").textContent = err.message;
          field("count").classList.add("error");
        }
      }
    }
  }
  $("exclusion-form").addEventListener("input", event => {
    if (!field("review").contains(event.target) && !editor.contains(event.target)) schedule();
  });
  return {
    fromFile,
    inputs: () => editor.open ? null : prepared,
  };
}
