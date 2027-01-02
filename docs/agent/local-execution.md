# Local Execution

本頁提供 XIC 的本機執行環境、Worktree 設定、RAW 驗證規模與分階段 Replay 指令速查。完整參數以各指令 `--help` 為準。

## Runner 與環境

- **Python 執行器**：Windows 一律使用當前 checkout 的 `.venv\Scripts\python.exe`（Linux 用 `.venv/bin/python`）；正式 RAW 驗證走 Windows Native。每個 worktree 擁有獨立 `.venv`（僅共用 `.uv-cache`），不可借用其他 checkout 的解譯器。
- **跨 OS／版本隔離**：`.venv` 綁定單一 OS；測試其他 Python 或 OS 時用 `UV_PROJECT_ENVIRONMENT` 另建環境。WSL 下環境與 pytest 暫存檔放 Linux 檔案系統。
- **Worktree 初始化與健康檢查**：

```powershell
# 首次建立 worktree（複製本機 .env.xic-local 與鎖定依賴）
uv run --cache-dir .uv-cache --no-project python scripts/bootstrap_worktree.py --local

# 檢查環境（失敗視為環境問題，非產品缺陷）
uv run --cache-dir .uv-cache --no-project python scripts/bootstrap_worktree.py --check --local --json
```

- **原生加速核心**：索引式 CID-NL 與 Delta Mass 會優先載入內建 Rust/native 核心（無 Rust 時自動退回 NumPy；分析時無需編譯器或網路）。已編譯的核心與目前原始碼的介面版本不同時不會被呼叫，會警告並改用 NumPy；重新安裝專案即可重編。
- **Git Commit Hooks**（每台機器裝一次 `prek`，每個 clone 跑一次 `install`）：

```powershell
uv tool install prek==0.6.0
prek install
```

## 本機輸入與 Thermo Reader

- 機器專屬路徑放於 ignored `.env.xic-local`（變數名稱見 `config/env.example`）；穩定輸入位置見 [Stable Inputs](diagnostic-ledger.md#stable-inputs)。缺少設定輸入時不得靜默換用其他資料集。
- 安裝 Thermo Reader（詳見[使用說明](../user/README.md#第一次使用準備-rawfilereader)）：

```powershell
.venv\Scripts\python.exe -m scripts.install_thermo_reader --accept-thermo-license
```

在此 checkout 的 `.env.xic-local` 設定 `THERMO_RAWFILE_READER_DLL_DIR`，指向已安裝且沙箱可讀的 DLL 目錄。若沙箱無法讀取 AppData 下的 DLL，將同版本的三個 DLL 複製到 Git 忽略的 `config/RawFileReader-<版本>/`，比對 SHA-256 後更新設定。副本放在 `.venv` 外，重建環境時才能保留。

每次讀 RAW（含臨時查譜與 XIC 腳本）都從這份設定取得 DLL 路徑，不在腳本或命令中寫死路徑。缺少設定時先修正設定。Python 範例使用專案現有的讀取函式，從子目錄執行也能定位設定檔。

```python
from pathlib import Path
from scripts.run_tissue_validation import _LOCAL_ENV, _read_local_environment

dll_dir = Path(_read_local_environment(_LOCAL_ENV)["THERMO_RAWFILE_READER_DLL_DIR"])
```

## Validation Scale {#validation-scale}

驗證資料依方法選擇，並非固定階梯；只跑足以回答當前問題的最小範圍，8RAW 已判 `NO_GO` 時不升級 85RAW。

| 規模 | 意義 |
| --- | --- |
| `synthetic/unit` | 僅工程回歸覆蓋 |
| `manual-2RAW` | 人工真值與選峰校準（身分核對，非面積真值） |
| `lane subset`（如 8RAW） | Smoke、parity 或指定基準 |
| `85RAW` | 昂貴的全組織驗證，僅在明確要求時執行 |

**CID-NL 組織驗證入口**（自動驗證輸入、印出計畫並建新輸出目錄；加 `--preflight-only` 僅檢視計畫）：

```powershell
.venv\Scripts\python.exe -m scripts.run_tissue_validation --dataset 8
# 全世代驗證改用 --dataset 85
```

8RAW 與 85RAW 共用同一科學 preset、blank library、ISTD 與 [execution_profile.py](../../xic_extractor/configuration/execution_profile.py)。`output/` 下舊腳本與指令紀錄皆為歷史產物，非預設入口。

## Alignment And Handoff {#alignment-and-handoff}

主指令：`.venv\Scripts\python.exe -m scripts.run_alignment --help`（`--preset` 用產生該 Discovery 的同一個方法；語意與輸出契約見 [quant-matrix.md](../product/quant-matrix.md) 與 [discovery.md](../product/discovery.md)）。Timing 檔解讀使用 `xic-performance-diagnosis` skill。

### Replay only the stage you changed {#replay-only-the-stage-you-changed}

在完整 Alignment 執行時加上對應 capture flag 保留該階段輸入，即可只重跑改動的階段（每次試跑用新 `--output-dir`；若只看初始分群可加 `--stop-after grouping`）：

| 階段 | 擷取參數 → 產物 | 比較對象與限制 |
| --- | --- | --- |
| `regroup` | `--save-grouping-inputs` → `grouping-inputs.pickle.gz` | 用 `--set key=val` 調參，`--compare-to <dir>` 比對同一快照的先前結果。免 RAW/DLL，僅含連結與漂移重擬，不含形狀篩選。 |
| `backfill` | `--save-backfill-inputs` → `backfill-inputs/` | `backfill-cells.tsv`（需待完整跑完寫出樣本名冊；唯一會讀 RAW 的 replay，方法有多個 MS2 條件時也讀擷取時的 `discovery.sqlite`；改動 query 規劃須重擷取）。 |
| `pair-batches` | `--save-pairing-inputs` → 每批一個 `.pickle.gz` | `batch_correspondence.tsv`、`summary.json`（免 RAW，可跨次擷取混搭）。 |
| `matrix` | `--save-matrix-inputs` → `matrix-cells.pickle.gz`（多批另含 `matrix-join.pickle.gz`） | 僅比較正式 writer 寫出的 `alignment_matrix.tsv`（免 RAW 與前置計算）。 |

重播分群時，在 `groups.tsv` 看每群的 `reason`，例如 `peak_band` 表示依峰帶分群，`known_identity` 表示使用已知身分。`members.tsv` 列出各群成員。使用 `--compare-to` 時，即使參數沒變，也能在 `changes.tsv` 比對 `before_reason` 和 `after_reason`。舊表的 `evidence` 與 `reason` 若不同，`before_reason` 會標出兩個原值。

```powershell
# 1. Regroup（免 RAW/DLL）
.venv\Scripts\python.exe -m scripts.run_alignment regroup --inputs output/baseline/grouping-inputs.pickle.gz --set precursor_mz_tolerance_ppm=20 --output-dir output/regroup-trial

# 2. Backfill / Pair-batches
.venv\Scripts\python.exe -m scripts.run_alignment backfill --inputs output/baseline/backfill-inputs --output-dir output/backfill-trial
.venv\Scripts\python.exe -m scripts.run_alignment pair-batches --inputs output/baseline/pairing-inputs/batch-1.pickle.gz output/baseline/pairing-inputs/batch-2.pickle.gz --output-dir output/pairing-trial

# 3. Matrix writer（單批省略 --pairing；重繪改動後的 backfill/pairing 結果改用各自輸出）
.venv\Scripts\python.exe -m scripts.run_alignment matrix --backfill output/baseline/matrix-cells.pickle.gz --pairing output/baseline/matrix-join.pickle.gz --output-dir output/matrix-trial
```

> **Capture 有效條件**：只重播自己產生的 pickle；若資料類別欄位變動、格式舊版或上游輸出已改，必須重新擷取。Windows 快取路徑受 259 字元上限限制，執行目錄名稱不宜過長。
