# Triage Labels

本頁定義 repo workflows、模板與 `/triage` 共用的 GitHub issue 標籤詞彙（`.github/ISSUE_TEMPLATE/*.yml` 標籤由 `scripts/check_repository_docs.py` 核對，使用前確認標籤已存在於 GitHub repo 設定）：

| Label | Meaning |
| --- | --- |
| `needs-triage` | 待維護者評估 |
| `needs-info` | 缺少關鍵輸入或凍結契約 |
| `ready-for-agent` | 規格完整且無阻塞，可交給 agent 實作 |
| `ready-for-human` | 需人工實作或判斷 |
| `wontfix` | 不予處理 |
