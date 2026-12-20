import { $, node } from "./workspace_ui.js";

export function renderUntargetedOverview(awaitingPreview) {
  $("targeted-overview").replaceChildren(
    ...(awaitingPreview ? [node("p", "正在計算整理預覽…", "subtle")] : []),
  );
}
