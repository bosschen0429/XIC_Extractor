import { analysis, state } from "./analysis_state.js";
import { $, bindJobButton, focusField, status } from "./analysis_ui.js";

export function openTools() {
  const dialog = $("tools-dialog");
  if (!dialog.open) dialog.showModal();
}

export function bindExclusion() {
  const dialog = $("tools-dialog");
  const start = $("exclusion-start");
  const error = $("exclusion-error");
  $("open-tools").onclick = openTools;
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      start.click();
    }
  });
  bindJobButton(start, async () => {
    error.hidden = true;
    const recipeField = $("exclusion-recipe");
    const recipe = recipeField.value.trim();
    if (!recipe) {
      recipeField.focus();
      error.textContent = "請選擇排除清單配方。";
      error.hidden = false;
      return;
    }
    const reader = state.config.thermo_reader;
    if (reader.dll_errors.length || reader.dotnet_errors.length) {
      dialog.close();
      focusField("reader-setup");
      status("請先準備 RawFileReader。", true);
      return;
    }
    try {
      await analysis.start("exclusion", {
        recipe,
        blank_raw: $("exclusion-blank").value.trim(),
        dll_dir: state.config.settings.dll_dir,
      });
    } catch (failure) {
      error.textContent = failure.message;
      error.hidden = false;
    }
  });
}
