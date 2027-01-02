# 從原始碼執行與命令列

本頁供開發與進階命令列操作使用；Windows 應用程式使用者請見[使用說明](../user/README.md)。完整選項一律以各指令 `--help` 為準；開發環境、RAW 路徑與驗證規模規則見 [Local Execution](../agent/local-execution.md)。

## 公開 CLI 入口

安裝後的指令宣告於 [`pyproject.toml`](../../pyproject.toml) 的 `[project.scripts]`，皆可以 `uv run <指令>` 或 `.venv\Scripts\<指令>.exe` 執行：

| 指令 | 對應模組 | 用途 |
| --- | --- | --- |
| `xic-workbench` | `xic_workbench.cli` | 啟動本機 HTML 工作區；可帶入既有結果資料夾或 `.xlsx` 直接開啟 |
| `xic-install-thermo-reader` | `scripts.install_thermo_reader` | 安裝 Thermo RawFileReader 8.0.42（先跑 `--help` 讀授權，再加 `--accept-thermo-license`） |
| `xic-extractor-cli` | `scripts.run_extraction` | 執行 Targeted 分析（`--base-dir`、`--data-dir`、`--targets`、`--injection-order-source`） |
| `xic-discovery-cli` | `scripts.run_discovery` | 執行 Untargeted MS2（NL／PI）Discovery，輸出單檔 `discovery.sqlite` |
| `xic-delta-mass-discovery-cli` | `scripts.run_delta_mass_discovery` | 執行單針或整批 Delta Mass／Pt Discovery |
| `xic-align-cli` | `scripts.run_alignment` | 從既有 `discovery.sqlite` 執行跨樣本 Alignment、Backfill 與 Matrix（亦提供 `regroup`／`backfill`／`pair-batches`／`matrix` 單階段重播） |
| `xic-matrix-curation` | `scripts.run_matrix_curation` | 對已發布 Alignment Matrix 執行同化合物收斂與群組檢出率整理，寫入新資料夾 |
| `xic-exclusion-list` | `scripts.run_exclusion_list` | 從空白 RAW 與 recipe TOML 產生 DDA Targeted Mass Exclusion CSV 與報告 |

## 關鍵輸入與輸出契約

- **Thermo Reader CLI**：預設安裝至 `%LOCALAPPDATA%\XIC_Extractor\RawFileReader-8.0.42`（可用 `--destination` 指定）。CLI 安裝不覆寫外部 `--dll-dir` 或 `THERMO_RAWFILE_READER_DLL_DIR`，安裝後需在工作區選取該目錄。
- **Saved Method Preset（TOML）**：兩階段（`xic-discovery-cli` → `xic-align-cli`）須傳入同一份 `--preset method.toml`。`discovery.sqlite` 是完整 Discovery 結果且可獨立搬移，內部記錄各針 RAW 採集身分；Alignment 會拒絕事後被改動的 RAW。`--preset` 不可與 `--feature-list`、`--neutral-loss-da` 等零散 tag 參數混用。
- **Alignment ISTD 解析**：執行 RAW 讀取前即決定 ISTD 來源（明確指定的目標表優先，否則沿用內建 [`targets.xlsx`](../../xic_extractor/configuration/data/targets.xlsx)）；缺檔或格式錯誤直接中止。刻意不校正須加 `--allow-uncorrected`（不可與 ISTD 輸入並用）。Sample metadata 須另行提供（見 [Alignment 輸入](../product/inputs-and-review.md#alignment-input)）。
- **DDA 排除清單**：先用 `uv run xic-exclusion-list --new recipe.toml` 產生範本，再執行 `uv run xic-exclusion-list recipe.toml`。輸出寫入全新目錄（預設 `<recipe stem>_exclusion`，存在時自動遞增編號，不覆寫既有目錄；`--output-dir` 目的地亦須尚不存在）。規則見 [DDA 排除清單](../product/inputs-and-review.md#dda-exclusion-list)。
- **Targeted 驗證與基準比對**：使用 `.venv\Scripts\python.exe -m tools.diagnostics.targeted_validation --help`；手動 2RAW 校準與其他診斷工具見 [Diagnostic Tool Index](../../tools/diagnostics/INDEX.md)。
