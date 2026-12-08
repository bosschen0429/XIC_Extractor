# Issue Tracker: GitHub

本 repo 的 Issue 與 PRD 放於 GitHub Issues，一律以 `gh` CLI 操作。交付與驗收規則見 [delivery.md](delivery.md)；標籤詞彙見 [triage-labels.md](triage-labels.md)。

## 基本規則

- 多行內文使用 `--body-file`；只讀決策所需欄位，需完整盤點時才分頁。
- **PRs as a request surface: no.** _(`/triage` 讀取此旗標)_
- GitHub 共用 Issue/PR 編號：裸 `#42` 先試 `gh pr view 42`，再退回 `gh issue view 42`。
- 當 skill 要求「發布到 issue tracker」時，須先獲授權才建立 GitHub issue（要求「草稿」即止於草稿）；「抓取相關 ticket」時一併讀取含現行範圍、驗收或證據的留言。

## Wayfinding operations

供 `/wayfinder` 使用。Wayfinder 子票只解決策，不因加 task label 變成實作票；路線明確後在同父 Issue 下另開實作子票（含各自 outcome 與 acceptance）。帶實作契約的子票一律排除於 Wayfinder frontier 之外（即使殘留 `wayfinder:*` 標籤）。

- **Map**：單一標記 `wayfinder:map` 的 issue，正文含 Notes / Decisions-so-far / Fog（`gh issue create --label wayfinder:map`）。
- **Decision ticket**：以 GitHub sub-issues 關聯至 map（不支援時加入 map task list 並在子票開頭寫 `Part of #<map>`）；標籤 `wayfinder:<type>`（`research`/`prototype`/`grilling`/`task`）。
- **Blocking**：優先使用 GitHub 原生 issue dependencies：
  `gh api --method POST repos/<owner>/<repo>/issues/<child>/dependencies/blocked_by -F issue_id=<blocker-db-id>`（`<blocker-db-id>` 為 `gh api repos/<owner>/<repo>/issues/<n> --jq .id` 的數字資料庫 ID，非 `#number` 或 `node_id`）。不支援時退回子票開頭寫 `Blocked by: #<n>, #<n>`。
- **Frontier query**：只列 open、具 `wayfinder:<type>` 與 `## Question` 的決策子票；排除帶實作契約、有未關閉 blocker（`issue_dependencies_summary.blocked_by > 0`）或已有 assignee 者，按 map 順序取第一個。
- **Claim**：`gh issue edit <n> --add-assignee @me`（session 第一個寫入動作）。
- **Resolve**：`gh issue comment <n> --body "<answer>"` → `gh issue close <n>` → 補摘要與連結至 map 的 Decisions-so-far。實作子票於驗收達成後關閉（見 [delivery.md](delivery.md#closing)）。
