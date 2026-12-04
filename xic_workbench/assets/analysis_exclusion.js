import { analysis, state } from "./analysis_state.js";
import { $, bindJobButton, focusField, status } from "./analysis_ui.js";

export function bindExclusion() {
  bindJobButton($("exclusion-start"), async () => {
    const recipeField = $("exclusion-recipe");
    const recipe = recipeField.value.trim();
    if (!recipe) {
      recipeField.focus();
      throw new Error("請選擇排除清單配方。");
    }
    const reader = state.config.thermo_reader;
    if (reader.dll_errors.length || reader.dotnet_errors.length) {
      focusField("reader-setup");
      status("請先準備 RawFileReader。", true);
      return;
    }
    await analysis.start("exclusion", {
      recipe,
      blank_raw: $("exclusion-blank").value.trim(),
      dll_dir: state.config.settings.dll_dir,
    });
  });
}
