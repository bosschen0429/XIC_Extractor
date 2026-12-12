# Delivery & Tooling Lifecycle

本頁整合 Issue 到 PR 合併的交付規則、腳本／診斷工具生命週期，以及 repo-local agent 機制的維護原則。GitHub 操作與 `/wayfinder` 細節見 [issue-tracker.md](issue-tracker.md)；標籤詞彙見 [triage-labels.md](triage-labels.md)。

## Issue、範圍與驗收 {#acceptance-review}

- **單一概念單一 PR**：預設 1 Issue = 1 PR，不因行數或檔案數硬拆；無關發現留在 PR 外。使用者最新指示優先於舊 Issue 文字。
- **替換即清理**：替換入口、格式或決策 owner 時遵循 [Change Locality](../architecture/core-model.md#change-locality)，在同一次交付中切換所有正式入口並移除舊路徑、fallback 與舊測試。
- **驗收對照（Acceptance Review）**：每項現行驗收條件都要有實測結果或明確不適用理由。沿用仍符合程式、設定與輸入的證據；CI 綠燈不取代必要的 RAW 或瀏覽器實測。方法受阻可換等效驗法，不能用較弱的結果宣告完成。
- **實驗比較**：在相同輸入上比較候選與現行正式版的得失、成本，再於 Issue 裁決。連續優化的單步效果以最近已接受的版本為基準，與正式版的累計差異分開報告。
- **Push 前與 PR Body**：僅在打包、安裝、CI 或追蹤的生成檔變動時才檢驗 clean checkout；PR body 使用 `pr` skill 撰寫。
- **結案** {#closing}：驗收滿足後依授權關閉 Issue；持久決策寫回對應 owner 文件，過程留在 PR。

## 腳本與診斷工具邊界 {#diagnostic-boundaries}

- **定位**：`tools/diagnostics/` 為受維護 CLI（入口路由見 [INDEX.md](../../tools/diagnostics/INDEX.md)，各檔 docstring 說明細節）；可重用邏輯放 `xic_extractor/diagnostics/`，內層模組禁止匯入（`inner-layers-do-not-import-diagnostics`）。
- **唯讀與邊界**：診斷 writer 只渲染，不重算證據也不重掃 RAW；檢閱視圖歸 Inspector（`review-views-belong-to-inspector`）。可選診斷改用 sidecar，不改動既有公開 schema。
- **退役條件**：確認無 package exports、imports、tests、GUI/CLI/CI/文件與已知手動使用者後即可直接移除；不確定外部手動使用時先問維護者。

## Agent 層機制維護（Keep or Remove）

- 規則、hook、skill、檢查器或文件只在「防止真實且值得代價的損失」時保留；已無對應風險即連同文件與自指測試一併刪除（Git 即復原路徑）。
- 先跑 `git diff --check`，確認未帶入密鑰或本機絕對路徑，再驗證這次改動會影響的介面：
  - 文件：跑 `scripts/check_repository_docs.py` 與讀該文的檢查器。修改指令、欄位或範例時，對照實際 CLI 或產物；純文字改動不要求重跑分析。
  - Skill：用適用與不適用的任務核對觸發條件；變更證據判讀時，用能區分兩種結論的案例驗證。格式檢查不能證明模型會選對。
  - Codex 命令規則：用 `codex execpolicy check -r .codex/rules/xic-safety.rules -- <命令與引數>` 檢查應攔截與應放行的範例，不實際執行破壞性指令。
  - 腳本或設定：測真實介面與對應測試。
