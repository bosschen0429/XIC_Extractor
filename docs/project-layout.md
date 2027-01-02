# Project Layout

哪些檔案放哪裡、哪些要追蹤。Repo 只追蹤長期維護的程式、文件與它們真正讀取的資料；
施工計畫與交付歷史在 GitHub Issues／PRs。

## Repository Tree

目錄清單看 `git ls-files`，各 package 的責任看 module docstring 與[模組責任](architecture/module-ownership.md)。
`xic_extractor/output/` 是輸出**程式**；根目錄 `output/` 是不追蹤的執行**產物**。
`alignment/` 同時容納演算法、流程、I/O 與交付 adapter，不是純計算層。`docs/` 根目錄檔案與禁追蹤本機家目錄路徑由 `scripts/check_architecture_census.py` 把關。

## 新檔案放哪裡

Repo root 留給專案級設定、必要入口與主要目錄。Git、套件與工具依慣例讀取的
設定可留在 root；工具實作依下列責任歸位，不因執行方便而新增 root 檔案。
一次性工具輸入、分析腳本及其產物集中在 ignored `output/<purpose>/`，
大檔依[中間檔](#working-files)處理；有持續維護需求時才移入正式工具目錄。
工具管理的 cache 與狀態沿用其設定位置，失效後清理，不另建目錄搬存。Worktree 與驗證輸入不視為可隨手清除的 cache。

1. HTML 互動、本機 transport、workflow adapter → `xic_workbench/`。
2. Public CLI → `scripts/run_<purpose>.py`，並在 `pyproject.toml` 註冊 entry point。
3. 可重用的 domain 邏輯 → `xic_extractor/<owner>/`；owner 查 architecture contract。
4. 證據來源 adapter、selection、共用檢閱 renderer → `xic_inspector/`。
5. 維護中的診斷 → `tools/diagnostics/<purpose>.py`，用途寫在 module docstring。
6. 測試 → `tests/test_<module>_<behavior>.py`；共用 fixture → `tests/fixtures/`。
7. 格式契約跟著 consumer：內部資料留在 owner 的 typed model；執行時需要的
   schema/data 隨讀它的 package 安裝。不因資料是 JSON 就另建 schema。
8. 小型驗證輸入或 fixture → 放在讀它的程式或 `tests/fixtures/` 旁，必須有現存 consumer。

命名規則見 [Module Naming](#module-naming)。

### 中間檔 {#working-files}

`output/` 沒有自動清理，由建立檔案的任務負責刪除。

- **位置**：可重算的大檔（`.pkl`、`.npz`、試跑的 `.sqlite`、程式包副本）放
  `output/<purpose>/work/`；腳本、結論、圖和表格放在 `output/<purpose>/`。
- **RAW**：直接讀原始位置；工具需要另一個資料夾時用 hard link。
- **任務結束前**：刪除自己建立的 `work/`，回報留下的路徑與大小。後續任務還要用的
  輸入留下，並在 Issue 或 `.handoffs/` 寫明用途與何時可刪。
- **8RAW／85RAW 驗證結果**：比對完成後，只留仍作為比較基準的那一次。
- **別人的檔案**：其他任務或使用者建立的，先列出內容與大小，取得同意再刪。

## Module Naming

模組與命令以它提供的能力命名，讀者不需要知道開發歷史。內容改變時沿用名稱，意義改變時換新名稱；版本、Issue／ticket 與 phase 標籤由 architecture census 拒絕。這條規則不要求順手改掉無關的舊名稱。

## 文件放哪裡

| 內容 | 位置 |
| --- | --- |
| 產品行為與科學規則 | `docs/product/<topic>.md` |
| Readiness 與 expected-diff | `docs/agent/product-validation-contract.md` |
| Writer authority | [`quant-matrix.md`](product/quant-matrix.md#writer-authority) |
| 架構與依賴 | `docs/architecture/` |
| UI 設計原則 | `docs/ui-design.md` |
| 診斷結論與重跑條件 | `docs/agent/diagnostic-ledger.md` |
| 要做的事：計畫、acceptance、未決的產品決策 | GitHub Issue |
| 交付的 diff、驗證結果、review 結論 | GitHub PR body |
| 下一步 1–3 個動作、目前卡點 | 本機 `.handoffs/`（不追蹤） |
| 私人研究與推理 | Obsidian（選用；不能是唯一副本） |
| 產生的報表、完整驗證輸出、一次性 audit | ignored `output/` |

- 一條規則只有一個詳細 owner；其他文件只連過去。
- 行為改變時直接改現行文件；舊版由 Git 保留，不另建歸檔、計畫、spec 或歷史 stub。
- 刪除文件前，把仍有效的內容移到 owner 並修好連結。
- Repo 不放聊天紀錄、命令逐字稿、私人 RAW 佈局、本機路徑、憑證，或需要私人
  vault 才看得懂的內容。完整 workbook、matrix、RAW dump 與探索報告不因曾被人工
  看過就進版控。

## 不追蹤的目錄

| 目錄 | 用途 |
| --- | --- |
| `.venv/`, `.uv-cache/`, `.pytest_cache/`, `.ruff_cache/`, `.tmp/` | 可重建的 cache |
| `output/` | 執行產物與本機證據；不是可重用輸入 |
| `tmp_runtime/` | pytest 暫存，見[測試暫存](agent/testing.md#local-pytest) |
| `.worktrees/` | 本機 Git worktrees；不是 cache，移除前確認 branch 與未提交變更 |
| `local_validation_artifacts/` | 跨 worktree 重用的驗證輸入，以相對路徑引用 |
| `local_raw_samples/`, `local_validation_raw/` | 私人 RAW，永不追蹤 |
| `.superpowers/`, `.remember/` | Agent 工具暫存 |
| `.handoffs/` | 本機 handoff：下一步動作與卡點，不進版控 |

清理前先確認確切目標；本檔不提供遞迴刪除命令。

## 搬移時的連動

- **Package roots：** `pyproject.toml` 的 `packages.find` 包含 `scripts*`、
  `tools*`、`xic_extractor*`、`xic_inspector*`、`xic_workbench*`，排除
  `tests*`。這些目錄須留在 repo root；搬移時驗證已安裝 CLI 與 package。
- **Frozen bundle：** `packaging/xic_extractor.spec` 從 `xic_workbench/__main__.py`
  啟動，以 repo root 解析路徑，打包設定範例、workbench／Inspector assets、preset
  TOML 與 package data；app icon 在同一目錄。
  搬移這些路徑要同步更新 spec 與 build workflow，並驗證打包後的程式；原始碼入口
  不能證明打包結果。交付 ZIP 由 `tools/distribution.py` 組裝，包內容與離線連結由
  `tests/test_distribution.py` 檢查。使用說明以 Markdown 撰寫，頁面清單與閱讀順序
  由 `xic_workbench/user_guide.py` 的 `GUIDE_PAGES` 維護，入口是 `docs/user/README.md`。
- **Config 與 output：** `xic_extractor/configuration/loader.py` 由 config 的
  上層目錄導出 `output/`。搬移 `config/` 或 `output/` 時，驗證 HTML 工作區與 CLI
  的路徑。
