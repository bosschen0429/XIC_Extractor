# Quant Matrix, Decision Policy & Curation

本頁定義 **Writer Authority**（誰有權寫出最終結果）、**Cell Decision 與 `no-write` 原因**、**Untargeted Quant Matrix**，以及下游 **Matrix Curation（矩陣整理）**的邊界與規則。操作指南見 [Untargeted 指南](../user/untargeted.md#整理矩陣)。

```mermaid
flowchart LR
    CD["Cell Decision<br/>數值 或 5 種 typed no-write"] --> PROJ["Workflow Projection<br/>只收 established 群組"]
    PROJ --> WR["Workflow Writer<br/>唯一發布權（原子寫入）"]
    WR --> MAT["Final Quant Matrix<br/>feature × sample 數值表"]
    MAT --> CUR["Matrix Curation（另存新資料夾）<br/>同化合物合併 → 群組存在率 / QC 過濾"]
```

## Writer Authority {#writer-authority}

| 交付產物 | 決策擁有者 | Writer 接收的內容 |
| --- | --- | --- |
| **Untargeted Matrix** | 共用 Cell Decision 選出數值或 no-write 原因；Matrix projection 依群組×樣本排入最終列。 | 已投影的最終 Matrix 列，不含候選清單供重選。 |
| **Targeted Workbook** | Targeted batch report 在所有 Target 與配對 ISTD 量測完後決定報告值與計數（見 [Targeted](targeted.md)）。 | 與 Workbench 摘要一致的完整報告。 |

- **唯一發布路徑**：Targeted workbook 與 Untargeted Matrix 各自只有單一 workflow writer 能發布；寫入完整成功後才替換發布，失敗時保留舊檔不動。
- **其他元件一律無寫入權**：Discovery provider、候選表、品質旗標、sidecar、replay、檢閱包、Inspector 與診斷腳本皆不能授權數值、重積分、替換峰或把 no-write 轉成面積。
- 新增 writer 路徑必須具備獨立契約、expected-diff 與對應測試（見 [Product Validation Contract](../agent/product-validation-contract.md#expected-diff-contract)）。

## Cell Decision 與 No-Write 原因 {#no-write-reasons}

每個儲存格的決策結果只有兩種：一個已選數值，或以下**封閉集合**中的單一 typed no-write 原因：

| 原因代碼 | 意義 |
| --- | --- |
| `not_searched` | 此儲存格未執行搜尋（例如關閉 Backfill） |
| `searched_no_observation` | 已完成搜尋，但在該列位置未找到可用峰 |
| `unresolved` | 無獨立數值：與他列的回填預測爭同一峰而落敗、峰的切分無法判定歸屬，或兩列積分互含對方峰頂 |
| `held_by_other_row` | 無獨立數值：本針在該列位置唯一的峰已是他列成員的峰，與本列訊號之間沒有可切開的谷；記錄持有列 |
| `not_quantifiable` | 有觀測峰但不足以支撐可靠定量（Targeted 專用，見 [Targeted](targeted.md#targeted-quantitative-support)） |
| `unavailable` | 評估在技術上不支援或失敗 |

- 人類閱讀文字由上述 typed 事實單向渲染，絕不反向解析為科學邏輯；失敗、歧義或缺乏正證據絕不轉寫為 `0` 或「化學不存在」。
- 在 Alignment cell 表中，`status` 記錄峰來源：`detected`（本針具直接的方法 SUPPORT）、`backfilled`（MS1-only，不論哪次搜尋找到）或上述 no-write 原因。若直接觀測本身無數值，`status` 仍維持 `detected`，由 `reason` 欄載明 no-write 原因。

## Untargeted Quant Matrix

- **`Matrix` 專指最終成品**：尚未定案的 owner 觀測、Backfill 結果或暫存集合不得跨越交付介面冒充 Matrix。
- **純數值主表 + sidecar 稽核**：主表只放數值與穩定的列／樣本結構；身份、證據與檢閱細節放在 sidecar。診斷風險旗標不授權也不取消數值。
- **僅收錄 `established` 群組**：`provisional`、`unresolved`、`rejected` 留作檢閱與稽核。
- **Backfill 值不等於直接偵測**：`backfilled` 峰可提供已成立列的面積，但不建立新列，也不計為直接的方法 SUPPORT。截斷（censored）面積如實輸出，不插補。
- **列中心與排序**：
  - 列的 m/z 於建組時一次決定（成員各自採 [精確質量重讀](discovery.md#2-精確質量與母離子電荷) 的 `peak_mz`），Backfill 亦查詢同一中心。
  - 列依輸出 `Mz` → `RT` → 未四捨五入中心排序，`feature_id` 按此序號編號，僅限該次報告有效。
  - 訓練 RT 錨點會排除無積分或峰頂觸邊的 owner，但儲存格數值只取決於峰積分，不看錨點資格旗標。
- `validation-minimal` 設定檔也會寫出 explanation report 以便直接檢閱，但不代表上線就緒。

## Matrix Curation（矩陣整理）

Matrix Curation 在已發布的 Alignment Matrix 上執行可獨立開關的篩選步驟，輸出到**新資料夾**，絕不重跑 Untargeted、不改動原始 Matrix 或 Alignment 決策。

### 邊界

- **只做列篩選**：不修改任何儲存格數值、零值或缺失狀態；補值與正規化屬於下游 [Statistics](#statistics)，且下游不得靜默重複全域特徵過濾。
- **移出即不再參與**：同化合物合併移除的衍生離子不進入後續步驟；即使其代表離子稍後被過濾，衍生離子也不會遞補復活。
- **內標（ISTD）永遠保留**於每一步。
- **綁定來源與預覽一致**：需用到 explanation 的步驟會核對 Matrix SHA-256 與 processing attempt；不含 summary 的輸出資料夾屬不完整匯出。Workbench 匯出的是已預覽的列與數值（磁碟上修改樣本表須重新預覽才生效），且絕不重開 RAW。
- **含 Delta Mass 的結果不開放整理，因此也沒有統計**：Workbench 與 CLI 在同一個入口（`locate_curation_source`）拒絕，單用或與 NL、PI 組合都一樣；跨樣本矩陣與候選照常檢閱。原因有兩個：
  - 一個化合物可能占好幾列，而同化合物合併認不出來。順鉑 DNA 的 m/z 556.1075、567.0985、578.0895、589.0804 都是 2+，在同一針裡一起出峰，間隔都相當於一個 Na 換 H。整個矩陣有 46 列能這樣歸成 18 組，但合併步驟跑完，141 列仍是 141 列。
  - 沒有重複進樣可確認面積是否穩定。重新開放前，至少要有同一樣本、同一擷取方式的 3 針重複，各針的離子都配得上且面積穩定。

### 核心規則與理由

| 步驟 / 規則 | 內容與原因 |
| --- | --- |
| **同化合物合併（`[M+H]⁺` 為代表）** | 統計矩陣不以較強的 Na/K 加合物取代 `[M+H]⁺`。無 `[M+H]⁺` 的離子家族依實測家族判定（`[M+H]⁺` 超出掃描質量範圍不等於不存在）。 |
| **直接偵測優先 + 5.5 s 共沖提** | Backfill 在預期 RT 附近搜尋，共沖提證據較弱，僅補直接偵測不足處而不推翻之。5.5 s 對應約兩次 ~2.5 s 的 MS1 掃描週期。 |
| **被壓低的金屬鹽** | 主離子最強時會壓低自己的 Na／K／Mg／Ca／Fe 鹽，鹽的曲線因此在兩側各留一個峰頂，記錄的峰頂偏離主離子（組織 dG 鈉鹽常差 7–10 秒）。具名金屬鹽關係的樣本若峰頂差 5.5–20 秒，且鹽的已存曲線谷底對準主離子峰頂，視為共沖提；至少 3 個樣本須為直接偵測，且主離子較強。不放寬 5.5 s：放寬到 10–15 秒在假質量差對照中多出數倍以上的巧合。`+CH₂O`、`+CH₃OH`、`+H₂O₂` 等非金屬關係不適用，其相鄰雙峰多為不同化合物。 |
| **含金屬的二聚體** | 兩個相同分子共用鎂、鈣、鐵、鎳、鋅或三個鈉（`[2M-2H+3Na]⁺`）的離子具名收斂。這類質量差含有分子自己的質量，每種核苷都不同，「重複出現的質量差」因此認不出來。三鈉、鐵、鎳、鋅的質量誤差限 5 ppm，比其他關係的 10 ppm 嚴：有 CID 碎片支持者都在 3 ppm 內，只在 5 ppm 以外才吻合的列沒有碎片支持。三聚體不具名收斂：油樣沒有增減，組織多收的列多數沒有碎片支持，還會放回一列 dT 鐵二聚體的 ⁵⁴Fe 同位素。 |
| **重複出現的質量差** | 無具名關係的配對，其質量差須在至少 3 對共沖提列之間重現，且兩列同時直接偵測的樣本中至少三成峰頂落在同一次 MS1 掃描，才收斂較弱的一列。同源離子同時進入離子源，峰頂落在同一掃描；僅相鄰流出的不同化合物多半穩定相差一個掃描，其質量差的重複與不共沖提的配對無法區分。三成對應具名關係配對約八成的通過率。 |
| **加合物不設比值門檻** | 加合物、鹽簇與多聚體比例隨樣本鹽度與濃度變動，比值差異不代表不同化合物。 |
| **根節點共沖提** | 保留飽和峰（峰頂易散開）的衍生離子。先定出要移除哪些列，再判每一列屬於誰：共沖提的候選若都已收斂到同一保留列，就以該列為代表；仍分屬不同保留列時如實記錄，不任意合併或擇一。 |
| **內建核苷清單** | 僅對單一 `DNA_dR` 通道提供（視窗比對標籤，非鑑定）；RNA、混合或未辨識方法不繼承。 |
| **群組存在率與三道選用門檻** | 存在率計算所有 > 0 的已發布數值（含 Backfill），並跨批次合併同一研究群組。三道獨立門檻：**Stable**（跨組穩定出現）、**MNAR**（單組出現、他組缺失）、**QC 刪除**（pooled QC 未見即移除），無強度或比值門檻；預設提供三組 preset（探索／常規／發表），Workbench 可單獨微調。樣本群組直接讀自 metadata，研究樣本缺群組時該步停用而非靜默歸類。 |

### 已知限制

- 同化合物、Zn 比值與離子家族門檻係依單一／局部批次診斷建立，尚未跨批次驗證。
- `M+2_unassigned`、Mg／Ca／Fe／Ni／Zn 等關係名稱僅代表質量與同位素豐度相容，非元素確認；`+CH₂`、`+H₂`、`+CH₂O`、`+CH₃OH`、`−H₂O` 僅標註檢閱（可能為真實化學差異）。
- 比值篩選使用已發布中心 m/z，非逐樣本質量證據。
- 三鈉、鐵、鎳、鋅二聚體與 5 ppm 上限依組織 dR（85 樣本）與油樣 dR、R（各 44 樣本）的已存結果建立，尚無獨立批次驗證。
- 被壓低金屬鹽的條件依三批已存結果（組織 dR 85 樣本，dR、R 各 44 樣本）建立，尚無獨立批次驗證；沒有保存曲線的舊結果不套用。

## Statistics（統計）{#statistics}

Statistics 在一份已發布的整理矩陣上做前處理與統計分析（入口只有 Workbench 整理矩陣頁），結果寫入該整理資料夾內的**新資料夾** `statistics_<時間>/`，不改動整理矩陣。

### 邊界

- **輸入只有整理資料夾**：`analysis_matrix.tsv`、`feature_decisions.tsv` 的保留列與 `sample_metadata.tsv`；缺樣本資訊即拒絕。Workbench 分析的是檢閱目前依據的那份整理結果，圖上的特徵可直接開回檢閱。
- **樣本角色**：只有未排除的研究樣本（`sample`）進入分析；`qc` 只參與補值、正規化與轉換（QC-PQN 以 QC 中位數為參考；glog 常數取自研究與 QC 樣本），不進入縮放與分析；`blank`、`std`、`other` 不參與。
- **前處理全為明確選擇**：Workbench 預設 最小值 ÷ 5、QC-PQN、glog2、Pareto，皆可改，所用設定存於結果摘要。補值、正規化或轉換若改動樣本或特徵順序、或把有限值變成未定義值即中止。
- **方法**：PCA（含各組 95% 橢圓）與火山圖（Mann–Whitney 檢定，Benjamini–Hochberg FDR，FDR 與倍數門檻都過才算顯著），只依賴 numpy 與 scipy。火山圖依設定的 `comparisons` 清單逐對計算，每對各自一個 FDR 校正範圍，結果與單獨跑該對相同；Workbench 列出有名稱組別的所有兩兩配對（依組別順序，前者為分子），未填組別的研究樣本只進 PCA。`comparisons.csv` 逐特徵並排各對結果。
- **公開表格**：身分欄一律為 `feature_id`、`sample`、`group`；`statistics_summary.json` 最後寫出，代表該次結果完整。

### 核心規則與理由

| 規則 | 內容與原因 |
| --- | --- |
| **倍數變化取比值中位數** | `log2FC = log2(比較組與對照組樣本兩兩相除的中位數)`，與看排序的 Mann–Whitney 同一方向；組平均比會被單一極端樣本拉向相反一側。某組無值、含負值，或中位數為 0、無限大時，原因記於 `fc_status`，不以極小常數造出假的大倍數。 |
| **無法檢定 ≠ 不顯著** | 某組有效值少於 2，或兩組數值全部相同而無變異可檢定時，標 `test_status = unavailable`；Workbench 不給 p 值也不畫出，而是列出數量。 |

### 已知限制

- 前處理各階段與 PCA 以 IonStats（MetaboAnalyst 流程移植）為 `parity` 參照：20260810 oil dR 與 IonStats fixture 一致（最大絕對差 2×10⁻¹¹）；這是實作一致，不是獨立真值。火山圖沒有 IonStats 參照。
- 不提供批次效應校正（ComBat）與 DNA 量校正。
