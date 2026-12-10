# Untargeted 分析

依探索方法找出候選訊號、跨樣本對齊，輸出 **feature × 樣本** 的面積矩陣（首次使用請先備妥 [RawFileReader](README.md#第一次使用準備-rawfilereader)；判讀觀念見[判讀原理](concepts.md)）。

## 執行一批

以下用一批 8 針組織樣本（Tumor 3 針、Normal 3 針、QC 2 針）跑 dR 中性丟失探索，一步步帶你看懂畫面與結果：

![Untargeted 工作區：資料與輸出、分析方法、樣本角色與 ISTD，最後一段是執行](assets/untargeted-workspace.png)

1. 頂端選 **Untargeted**（<kbd>Ctrl</kbd> <kbd>2</kbd>），選好 **RAW 資料夾**（與 Targeted 共用，換一邊另一邊同步）。
2. **分析方法**：從下拉選單選用內建方法（如 `dR · DNA · 116.0474 Da`），或按 **編輯方法** 自訂（見下方[分析方法](#分析方法)）。
3. **樣本角色**：自動列出樣本；要修改角色、分組（如 `Tumor, Normal`）或排除請按 **調整**（見[匯入樣本資訊](README.md#匯入樣本資訊)）。只有未排除的 `Sample` 與 `QC` 會進入分析，系統不會用 Blank 自動扣背景。
4. **ISTD（選用）**：選取 [ISTD 清單](#istd-清單) 校正 RT。沒選過時預設套用 **內建範例清單**——若不適用你的批次，請換成自己的清單或清空。
5. 按 **開始 Untargeted 分析**（<kbd>Ctrl</kbd> <kbd>Enter</kbd>）。分析在背景執行，關掉分頁不會中斷。

## 看結果

分析完成後，你可以直接下載原始矩陣 `alignment_matrix.tsv`，或按 **檢閱結果** 進入 feature 清單核對每一個訊號。

![Untargeted 檢閱畫面：左側列出整理後保留的 5 個 feature，右側顯示 m/z 258.1085 的疊加峰形與 8 針樣本明細](assets/untargeted-review.png)

拿圖中選取的 **`m/z 258.1085 · RT 9.05 min`** 來看，這 8 針裡同時出現了三種典型狀況：

- **6 針實線（`detected`）**：`Sample_01`–`04` 與兩針 `QC` 都由方法直接找到，峰頂對齊後峰形高度一致，這是最可靠的定量值。
- **1 針虛線（`Sample_05`，`4.28E+04`）**：這一針原本沒觸發 MS2，系統回到原 RAW 依對齊位置做 **回填（Backfill）** 找出了較弱但完整的 MS1 峰，因此用虛線標示來源。
- **1 針留空（`Sample_06`，`跨列競用`）**：訊號可能同時屬於多個 feature、無法拆開單獨算面積，所以不勉強填值。**跨列競用不代表沒有訊號**，左側清單也特別用 `1 格跨列競用` 提醒你。

勾選組名可整組顯示或隱藏，點樣本名稱聚焦該曲線；沒有保存曲線的樣本可按 **讀 RAW** 即時讀取。清單上方的範圍按鈕可切換 **保留**（未整理時為 **矩陣**）、**移除**、**跨列競用**、**未採用** 與 **候選**，數字是各範圍的筆數；**移除** 範圍的每列都寫著它被移除的原因。

<details>
<summary>展開查看：其他空值原因與 ⚑ 分組替代紀錄</summary>

- **空值原因**：除 `跨列競用` 外，還可能出現 `與鄰列共峰`、`未搜尋`、`無可用 MS1 峰`、`不足以定量` 或 `無法評估`。`與鄰列共峰` 表示這針在該位置只有另一列已持有的峰（指到該列時提示會寫出是哪一列），兩者之間沒有谷可切開，因此不重複計面積；`跨列競用` 則是兩列都預測到同一峰、歸屬未定。
- **⚑ 標記**：表示該樣本有記錄其他可能的分組選項（該格仍可有值）。指到或聚焦該列時，提示會列出另一可行峰（不代表原本選錯）或可能改歸他組的資訊。
- 若檢閱摘要載入失敗，仍可下載已發布矩陣；按 **重試檢閱** 只會重讀結果、不重跑分析。

</details>

## 整理矩陣

原始矩陣常同時包含同一個化合物的同位素峰、鈉／鉀加成離子，以及只偶爾出現一兩針的雜訊。在清單上方按 **調整整理規則**（或結果卡上的 **整理矩陣**），可以把原始矩陣收斂成給下游統計用的版本——**原始矩陣完全不動，整理結果會另存新資料夾**：

![Untargeted 整理矩陣畫面：原始 8 列經同化合物收斂移除 2 列、依組別檢出率移除 1 列，即時預覽保留 5 列](assets/untargeted-curation.png)

看這批 8 列原始 feature 在圖中怎麼被收斂成 5 列：

1. **同化合物收斂（移除 2 列）**：原本的 `m/z 259.1118`（同位素）與 `m/z 280.0904`（鈉加成）和 `258.1085` 同時洗脫，收斂後只保留 `[M+H]⁺`。
2. **排除清單核苷**（選用）：若為 DNA dR 分析，可移除已知背景核苷（dG、dT、dA、dC）；RNA 或不同梯度可改選自訂清單 TSV。
3. **依組別檢出率篩選（移除 1 列）**：系統依 `Tumor 3`、`Normal 3` 各組檢出率，清掉只在 1 針出現的 `m/z 412.1650`；只在 `Tumor` 穩定出現的 `m/z 348.2104` 則透過 MNAR 規則保留下來。

右側 **整理結果** 會即時預覽列數（**ISTD 對應列全程一律保留**），確認沒問題按卡片下方的 **下載整理後矩陣** 就拿到 `analysis_matrix.tsv`（整理只做篩選與收斂，詳見[判讀原理](concepts.md#feature-不是化合物)）。預覽裡的保留、移除列數都可以點，會直接進到檢視頁的對應範圍；在檢視頁按 **調整整理規則** 就回到這裡。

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

## 統計

整理矩陣存檔後，同一頁下方會出現 **統計** 卡片，直接在檢閱中的這份整理結果上做 PCA、火山圖與 Adductome Map：

![Untargeted 統計卡片：76 個研究樣本的 PCA 依 Tumor、Normal、Benign fat 上色，旁邊是 Tumor 對 Normal 的火山圖，下方是依 RT 與 m/z 排開、依中位面積分五級上色的 Adductome Map](assets/untargeted-statistics.png)

以這批 254 個特徵、76 個研究樣本（Tumor 28、Normal 28、Benign fat 20，另有 7 針 pooled QC）為例：

1. **設定**：按 **設定** 展開這次統計的參數與存放位置；有結果後改任何參數都會自動重算（這批約 2 秒），不必再按 **執行統計**。前處理預設依序補缺值（每個特徵的最小值 ÷ 5）、以 QC 中位數做 PQN 標準化、glog2 轉換、Pareto 縮放；QC 只參與前處理，不進入 PCA 與檢定。
2. **PCA**：每點是一個研究樣本，依組別上色；橢圓是各組 95% 範圍（常態假設下預期涵蓋該組 95% 樣本，不到 3 個樣本的組不畫）。這批 Tumor 集中在左下、Benign fat 在右側，Normal 散得最開、與兩者都有重疊。
3. **火山圖**：一次執行就比完所有組別兩兩配對（依組別順序，前者為分子），標題旁的選單切換要看哪一對，不必重跑；這批有 Tumor / Normal、Tumor / Benign fat、Normal / Benign fat 三對。每對用 Mann–Whitney 檢定（看排序，不受單一極端值左右）；橫軸是兩組樣本兩兩相除的比值中位數取 log2，所以點在左或右和檢定看到的方向一致；縱軸是 FDR 校正後的 −log10 p。虛線是設定裡的 **FDR <** 門檻，在虛線之上就算顯著，用較高那組的顏色，兩上角是各組較高的特徵數；倍數只表示差多少，不另設門檻；某組多數針沒測到時，倍數來自補上的最小值 ÷ 5，大小不可當真，要點進去看曲線。**點任一點就開啟該特徵的檢閱**，先看曲線再下結論。某組有效值不到 2 針的特徵無法檢定，不畫出，數量寫在圖下。這批 Tumor / Normal 是 Normal 較高 73、Tumor 較高 63；切到 Tumor / Benign fat，兩角變成 Benign fat 較高 82、Tumor 較高 85。
4. **Adductome Map**：每點是一個特徵，橫軸 RT、縱軸 m/z；顏色是研究樣本的中位面積，依大小分成五級、每級約五分之一的特徵，由弱到強依序為藍、黃、紅、綠、黑；右上角色條標出五級的六個邊界值，與比較組無關。這批 RT 42 min 之後的 18 個特徵有 15 個落在最強的兩級。點一下同樣開啟檢閱。

**設定** 裡的 **座標軸** 可指定每張圖 X、Y 的範圍與間距（例如 Adductome Map 的 RT 填 0–60，涵蓋完整分析時間），留白即自動，不必重跑；這些範圍隨這份整理結果保存，重開後沿用。每次執行或重算都在整理資料夾內另存 `statistics_<日期>_<時間>/`；重開這份結果時會讀回最新一次與當時的設定。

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
<summary>展開查看：整理矩陣、統計與 Delta Mass 候選檔案明細</summary>

- **整理矩陣資料夾**（可從 **開啟既有結果** 重開特定版本）：`analysis_matrix.tsv`（統計用矩陣）、`feature_decisions.tsv`（每步去留原因）、`same_compound_relations.tsv`／`same_compound_review.tsv`（同化合物收斂關係）、`sample_metadata.tsv`、`matrix_curation_summary.json`。
- **統計資料夾** `statistics_<日期>_<時間>/`（在整理矩陣資料夾內）：`matrices/` 是各前處理階段的矩陣，每個分析一個子資料夾（如 `pca/scores.tsv`；火山圖每對一個編號子資料夾，如 `volcano/1/features.tsv`），`comparisons.csv` 把每個特徵在各對的 log2FC、FDR 與是否顯著並排成一列（可直接用 Excel 開；無法檢定的格子留白），`statistics_summary.json` 記錄設定與各分析狀態。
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
