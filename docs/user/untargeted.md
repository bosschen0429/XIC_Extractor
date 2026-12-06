# Untargeted 分析

依探索方法找出候選訊號、跨樣本對齊，輸出 **feature × 樣本** 的面積矩陣。以下用同一批 8 針組織樣本（Tumor 3 針、Normal 3 針、QC 2 針）跑 dR 中性丟失探索，一步步帶你看懂畫面與結果。

> **看結果前先記得**：矩陣的一列是對齊後的 feature，不等於已確認的化合物；空白格不是 `0`，也不代表沒有訊號。見[判讀原理](concepts.md)。
>
> **本頁導覽**：[執行一批](#執行一批) · [看結果](#看結果) · [整理矩陣](#整理矩陣) · [分析方法](#分析方法) · [ISTD 清單](#istd-清單) · [結果檔案](#結果檔案) · [遇到問題](#遇到問題)

## 開始前準備

準備 **RAW 資料夾**（同批 `.raw` 檔）並選用 **分析方法**（內建 dR、R、MeR 等）；若做 CID-NL 跨樣本對齊，可搭配 [ISTD 清單](#istd-清單) 與選用的[上機資訊](README.md#匯入樣本資訊)。首次使用請先備妥 RawFileReader（見[開始使用](README.md#第一次使用準備-rawfilereader)）。

## 執行一批

![Untargeted 工作區：資料與輸出、分析方法、樣本角色與 ISTD，最後一段是執行](assets/untargeted-workspace.png)

1. 頂端選 **Untargeted**（<kbd>Ctrl</kbd> <kbd>2</kbd>），選好 **RAW 資料夾**（與 Targeted 共用，換一邊另一邊同步）。
2. **分析方法**：從下拉選單選用內建方法（如 `dR · DNA · 116.0474 Da`），或按 **編輯方法** 自訂。
3. **樣本角色**：自動列出樣本；要修改角色、分組（如 `Tumor, Normal`）或排除請按 **調整**（見[匯入樣本資訊](README.md#匯入樣本資訊)）。
   - 只有未排除的 `Sample` 與 `QC` 會進入分析；`Blank`、`STD`、`Other` 與已排除樣本不參與對齊，也不會自動扣 Blank 背景。
4. **ISTD（選用）**：選取 ISTD 清單校正 RT。沒選過時預設會套用 **內建範例清單**——若不適用你的批次，請換成自己的清單或清空。
5. 按 **開始 Untargeted 分析**（<kbd>Ctrl</kbd> <kbd>Enter</kbd>）。分析在背景執行，關掉分頁不會中斷。

## 看結果

分析完成後，你可以直接下載原始矩陣 `alignment_matrix.tsv`，或點 **瀏覽矩陣 feature** 走進檢閱畫面核對每一個訊號。

![Untargeted 檢閱畫面：左側列出 8 個 feature，右側顯示 m/z 258.1085 的疊加峰形與 8 針樣本明細](assets/untargeted-review.png)

拿圖中選取的 **`m/z 258.1085 · RT 9.05 min`** 來看，這 8 針裡同時出現了三種典型狀況：

- **6 針實線（`detected`）**：`Sample_01`–`04` 與兩針 `QC` 都由方法直接找到，峰頂對齊後峰形高度一致，這是最可靠的定量值。
- **1 針虛線（`Sample_05`，`4.280e+4`）**：這一針原本沒觸發 MS2，系統回到原 RAW 依對齊位置做 **回填（Backfill）** 找出了較弱但完整的 MS1 峰，因此用虛線標示來源。
- **1 針留空（`Sample_06`，`跨列競用`）**：訊號可能同時屬於多個 feature、無法拆開單獨算面積，所以不勉強填值。**跨列競用不代表沒有訊號**，左側清單也特別用 `1 格跨列競用` 提醒你。

在樣本表勾選可開關單一曲線，按 **Area** 欄名可依面積排序；沒有保存曲線的樣本可按 **讀 RAW** 即時讀取。

<details>
<summary>展開查看：其他空值原因與 ⚑ 分組替代紀錄</summary>

- **空值原因**：除 `跨列競用` 外，還可能出現 `未搜尋`、`無可用 MS1 峰`、`不足以定量` 或 `無法評估`。
- **⚑ 標記**：表示該樣本有記錄其他可能的分組選項（該格仍可有值）。指到或聚焦該列時，提示會列出另一可行峰（不代表原本選錯）或可能改歸他組的資訊。
- **未進入矩陣的紀錄**：收納未採用、未分組候選，以及整理矩陣時依原因移除的列。
- 若檢閱摘要載入失敗，仍可下載已發布矩陣；按 **重試檢閱** 只會重讀結果、不重跑分析。

</details>

## 整理矩陣

原始矩陣常同時包含同一個化合物的同位素峰、鈉／鉀加成離子，以及只偶爾出現一兩針的雜訊。回到結果總覽展開 **整理矩陣**，可以把原始矩陣收斂成給下游統計用的版本——**原始矩陣完全不動，整理結果會另存新資料夾**：

![Untargeted 整理矩陣畫面：原始 8 列經同化合物收斂移除 2 列、依組別檢出率移除 1 列，即時預覽保留 5 列](assets/untargeted-curation.png)

看這批 8 列原始 feature 在圖中怎麼被收斂成 5 列：

1. **同化合物收斂（移除 2 列）**：原本的 `m/z 259.1118`（同位素）與 `m/z 280.0904`（鈉加成）和 `258.1085` 同時洗脫，收斂後只保留 `[M+H]⁺`。
2. **排除清單核苷**（選用）：若為 DNA dR 分析，可移除已知背景核苷（dG、dT、dA、dC）；RNA 或不同梯度可改選自訂清單 TSV。
3. **依組別檢出率篩選（移除 1 列）**：系統依 `Tumor 3`、`Normal 3` 各組檢出率，清掉只在 1 針出現的 `m/z 412.1650`；只在 `Tumor` 穩定出現的 `m/z 348.2104` 則透過 MNAR 規則保留下來。

右側 **整理結果** 會即時預覽列數（**ISTD 對應列全程一律保留**），確認沒問題按右上角 **下載整理後矩陣（5 列）** 就拿到 `analysis_matrix.tsv`。整理只做篩選與收斂，不做 normalization、批次校正或統計。

<details>
<summary>展開查看：三組 Preset 門檻與 Stable / MNAR / QC 規則</summary>

- **Stable**：至少兩組檢出率 ≥ Stable 門檻（單組則該組達標即可）。
- **MNAR**：某組 ≥ MNAR 高門檻且另一組 ≤ MNAR 低門檻，保留組間特異訊號。
- **QC 刪除**：`QC` 檢出率為 0 或低於 QC 門檻時刪除（除非 MNAR 已保留；無 QC 不套用）。
- Stable 或 MNAR 任一通過即保留；檢出 = 格值 > 0（回填值也算）。

| Preset | Stable 門檻 | MNAR 高／低門檻 | QC 門檻 |
| --- | --- | --- | --- |
| 寬鬆：探索型分析 | 0.2 | 0.3／0.1 | 0（只刪 QC 全無的列） |
| 預設：主力用途 | 0.33 | 0.8／0.2 | 0.25 |
| 嚴謹：發表品質 | 0.5 | 0.8／0.2 | 0.5 |

</details>

## 分析方法

| 方法 | 找什麼 | 產出 |
| --- | --- | --- |
| dR · DNA · 116.0474 Da | MS2 失去 dR（2'-deoxyribose） | 矩陣 |
| R · RNA · 132.0423 Da | MS2 失去 ribose | 矩陣 |
| MeR · RNA · 146.0579 Da | MS2 失去 methylribose | 矩陣 |
| Pt pattern · Delta Mass | 符合 Pt 同位素型態的 MS1 離子群 | 候選表（不做對齊） |
| Pt pattern ＋ CID-NL dR | Pt 型態且失去 dR | 候選表（不做對齊） |

> Delta Mass 方法（含 Pt 暫定設定）只產生候選表，不做跨樣本對齊或矩陣。

<details>
<summary>展開查看：自訂方法、另存方法檔與 RT 範圍設定</summary>

- 按 **編輯方法** 修改後，按 **套用至批次設定**（只影響本批）；要留給其他批次請按 **另存方法檔…**（TOML 格式，不含 RAW 路徑）或 **保存批次設定**。
- **多個 CID-NL 中性丟失**：可選 **全部符合**（少於兩個樣本同時見到者不進矩陣）或 **任一符合**。
- **Delta Mass 基準差異**：Untargeted 以**最輕離子（Δ 0）**為基準，Δm/z 只能 ≥ 0（Targeted 則以該列 `mz` 為基準，正負皆可；填法見[伴隨離子](targeted.md#delta-mass伴隨離子怎麼填)）。同時勾選 CID-NL 與 Delta Mass 時，中性丟失固定為 DNA_dR 116.0474 Da。
- **容差與 RT 範圍**：預設分析每個 RAW 的完整採集範圍，平常不需調整；改過的值會寫入另存的方法檔。

</details>

## ISTD 清單

直接沿用 Targeted 的[目標清單](targeted.md#目標清單)檔案，只讀 `role` 為 `istd` 且中性丟失與目前方法相符的列（不符者標為不適用，不是 ND；Delta Mass 方法不讀 ISTD）。

- 每個樣本的 ISTD 峰直接取自 Discovery 結果（`expected_rt_min` 前後 2 分鐘內，多支取 MS2 最多者）；某樣本未觸發 MS2 時，該針不用該 ISTD 校正 RT。
- 整理矩陣時，ISTD 對應列一律保留。

## 結果檔案

每次分析會在結果存放位置建立 `<日期>_<時間>_untargeted_<RAW 資料夾名>` 資料夾：

| 檔案 | 內容 |
| --- | --- |
| `alignment_matrix.tsv` | 主要結果：`Mz`、`RT` 與各樣本（依注射順序）的面積矩陣 |
| `alignment_explanation.sqlite` | 判定、曲線、設定與 RT 錨點（供 Workbench 檢閱） |
| `sample_metadata.tsv` | 本次使用的樣本角色、注射順序與排除 |
| `discovery.sqlite` | 探索結果（SQLite 工具可開 `discovery_peaks` 與 `discovery_events` 檢視） |
| `matrix_curation_<日期>_<時間>/` | 整理矩陣子資料夾（內含 `analysis_matrix.tsv`、`feature_decisions.tsv` 等） |

<details>
<summary>展開查看：整理矩陣子資料夾與 Delta Mass 候選檔案明細</summary>

- **整理矩陣資料夾**（可從 **開啟既有結果** 重開特定版本）：`analysis_matrix.tsv`（統計用矩陣）、`feature_decisions.tsv`（每步去留原因）、`same_compound_relations.tsv`／`same_compound_review.tsv`（同化合物收斂關係）、`sample_metadata.tsv`、`matrix_curation_summary.json`。
- **Delta Mass 方法**：結果不產生矩陣，按 **檢閱候選** 查看並可按 **讀取 XIC** 抽看單針曲線；輸出包含 `delta_mass_candidates.csv` 與 `discovery.sqlite`（複合方法另有 `cid_nl_dR/discovery.sqlite`）。

</details>

## 下一批與遇到問題

- **開始新批次**：清空 RAW、上機資訊與樣本，保留方法、ISTD 清單與結果存放位置。**保存批次設定**（<kbd>Ctrl</kbd> <kbd>S</kbd>）可更新預設。

### 遇到問題

| 狀況 | 處理 |
| --- | --- |
| 顯示 `discovery_gui.json` 無法讀取 | 依路徑修正或改名備份後重開工作區（共用 RAW、DLL 與既有結果不受影響） |
| 按開始後跳到某欄位 | 該欄尚未完成，見開始按鈕上方提示 |
| ISTD 清單顯示 0 個適用 | 檢查 `role` 是否為 `istd`，以及中性丟失是否與目前方法相符 |
| 選了 Delta Mass 卻沒有矩陣 | Delta Mass 只發布候選表；請按 **檢閱候選** 或下載候選表 |
| RAW 讀取環境未備妥 | 依提示安裝 .NET 或 RawFileReader（見[開始使用](README.md#第一次使用準備-rawfilereader)） |
