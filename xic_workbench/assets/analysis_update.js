import { state } from "./analysis_state.js";
import { $, act, api, done, isBusy, pickPath, status } from "./analysis_ui.js";

const POLL_MS = 500;
let update;
let applying = false;
let leavePage;

function render(next) {
  update = next;
  const { available, phase, target, progress } = update;
  const active = phase !== "idle";
  $("update-version").textContent = `XIC Extractor v${update.version}`;
  $("update-actions").hidden = !update.supported;
  $("update-check").disabled = active;
  $("update-from-zip").disabled = active;
  $("update-start").hidden = active || !available;
  if (available) $("update-start").textContent = `更新到 v${available.version}`;
  $("update-status").textContent = available
    ? `可更新到 v${available.version}`
    : update.check_error || (update.checked ? "已是最新版" : "");
  $("update-banner").hidden = !active;
  $("update-progress").hidden = phase !== "downloading";
  $("update-progress").value = progress;
  $("update-apply").hidden = phase !== "ready";
  $("update-apply").disabled = applying;
  $("update-cancel").disabled = applying;
  const notes = available?.version === target ? available.notes_url : "";
  $("update-notes").hidden = !notes;
  if (notes) $("update-notes").href = notes;
  $("update-message").textContent = {
    idle: "",
    downloading: `正在下載 v${target}（${Math.floor(progress * 100)}%），可以繼續使用`,
    preparing: `正在確認 v${target} 能在這台電腦執行，可以繼續使用`,
    ready: applying
      ? `正在關閉目前版本，準備開啟 v${target}…`
      : `v${target} 已準備好。先完成分析並儲存設定，再重新開啟`,
  }[phase];
}
const drafts = () => state.dirty.targeted || state.dirty.untargeted;

async function follow() {
  while (["downloading", "preparing"].includes(update.phase)) {
    await new Promise((resolve) => setTimeout(resolve, POLL_MS));
    render(await api("/api/update"));
  }
  if (update.error) status(update.error, true);
  else if (update.phase === "ready" && !isBusy() && !drafts()) await apply();
}
async function start(values) {
  render(await api("/api/update/start", values));
  await follow();
}
async function apply() {
  if (isBusy()) throw new Error("請等待目前工作完成或先停止。");
  applying = true;
  render(update);
  try {
    await api("/api/update/apply", {});
  } catch (error) {
    applying = false;
    render(update);
    throw error;
  }
  leavePage(
    "download",
    `正在更新到 v${update.target}`,
    "完成後會自動開啟新分頁，可以關閉這個分頁。若新版無法啟動，會還原並重新開啟目前的版本。",
  );
}
function announce(notice) {
  if (notice?.status === "updated") done(`已更新到 v${notice.version}。`);
  else if (notice?.status === "restored")
    status(`沒有更新到 v${notice.version}，已還原原本的版本。${notice.reason}`, true);
}

export async function bindUpdate(closePage) {
  leavePage = closePage;
  $("update-start").onclick = () => act(() => start({}));
  $("update-apply").onclick = () => act(apply);
  $("update-cancel").onclick = () =>
    act(async () => render(await api("/api/update/cancel", {})));
  $("update-check").onclick = () =>
    act(async () => {
      $("update-status").textContent = "檢查中…";
      render(await api("/api/update/check", { refresh: true }));
    });
  $("update-from-zip").onclick = () =>
    act(async () => {
      const path = await pickPath("update");
      if (!path) return;
      $("about-dialog").close();
      await start({ path });
    });
  render(await api("/api/update"));
  if (!update.supported) return;
  const checked = await api("/api/update/check", {});
  render(checked);
  announce(checked.notice);
  await follow();
}
