# Issue Tracker: GitHub

本 repo 的 Issue 與 PRD 放於 GitHub Issues，一律以 `gh` CLI 操作。交付與驗收規則見 [delivery.md](delivery.md)。

## 基本規則

- 多行內文使用 `--body-file`；只讀決策所需欄位，需完整盤點時才分頁。
- **PRs as a request surface: no.** _(`/triage` 讀取此旗標)_
- GitHub 共用 Issue/PR 編號：裸 `#42` 先試 `gh pr view 42`，再退回 `gh issue view 42`。
- 當 skill 要求「發布到 issue tracker」時，須先獲授權才建立 GitHub issue（要求「草稿」即止於草稿）；「抓取相關 ticket」時一併讀取含現行範圍、驗收或證據的留言。

## Triage Labels {#triage-labels}

repo workflows、模板與 `/triage` 共用的 GitHub issue 標籤詞彙（`.github/ISSUE_TEMPLATE/*.yml` 標籤由 `scripts/check_repository_docs.py` 核對，使用前確認標籤已存在於 GitHub repo 設定）：

| Label | Meaning |
| --- | --- |
| `needs-triage` | 待維護者評估 |
| `needs-info` | 缺少關鍵輸入或凍結契約 |
| `ready-for-agent` | 規格完整且無阻塞，可交給 agent 實作 |
| `ready-for-human` | 需人工實作或判斷 |
| `wontfix` | 不予處理 |
