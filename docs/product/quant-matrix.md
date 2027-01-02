# Quant Matrix, Decision Policy & Curation

本頁定義 **Writer Authority**（誰有權寫出最終結果）、**Cell Decision 與 `no-write` 原因**、**Untargeted Quant Matrix**，以及下游 **Matrix Curation（矩陣整理）**與 **Statistics（統計）**的邊界與規則。操作指南見 [Untargeted 指南](../user/untargeted.md#整理矩陣)。

```mermaid
flowchart LR
    CD["Cell Decision<br/>數值 或 typed no-write"] --> PROJ["Workflow Projection<br/>只收 established 群組"]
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
- 在 Alignment cell 表中，`status` 記錄峰來源：`detected`（本針具直接的方法 SUPPORT）、`backfilled`（MS1-only）或上述 no-write 原因。若直接觀測本身無數值，`status` 維持 `detected`，由 `reason` 欄載明 no-write 原因。

## Untargeted Quant Matrix

- **`Matrix` 專指最終成品**：未定案的 owner 觀測、Backfill 結果或暫存集合不得跨越交付介面冒充 Matrix。
- **純數值主表 + sidecar 稽核**：主表只放數值與穩定的列／樣本結構；身份、證據與檢閱細節放在 sidecar。診斷風險旗標不授權也不取消數值。
- **僅收錄 `established` 群組**：`provisional`、`unresolved`、`rejected` 留作檢閱與稽核。
- **Backfill 值不等於直接偵測**：`backfilled` 峰可提供已成立列的面積，但不建新列也不計為直接方法 SUPPORT。截斷（censored）面積如實輸出，不插補。
- **列中心與排序**：列 m/z 於建組時一次決定（成員採[精確質量重讀](discovery.md#2-精確質量與母離子電荷)的 `peak_mz`）；依輸出 `Mz` → `RT` → 未四捨五入中心排序，`feature_id` 僅限該次報告有效。儲存格數值只看峰積分，不看 RT 錨點資格旗標。`validation-minimal` 寫出的 explanation report 僅供檢閱，不代表上線就緒。

## Matrix Curation（矩陣整理）

Matrix Curation 在已發布的 Alignment Matrix 上執行可獨立開關的列篩選步驟，輸出至**新資料夾**，絕不重跑 Untargeted、不改動原始 Matrix 或儲存格數值（補值與正規化歸下游 [Statistics](#statistics)，下游不得重複全域特徵過濾）。

### 邊界

- **移出即不遞補**：同化合物合併移除的衍生離子不進入後續步驟，代表離子若後續被篩除也不復活衍生離子。
- **ISTD 永遠保留**於每一步。
- **綁定來源與預覽一致**：需讀 explanation 的步驟核對 Matrix SHA-256 與 processing attempt；不含 summary 的資料夾屬不完整匯出。Workbench 只匯出已預覽的結果且絕不重開 RAW。
- **含 Delta Mass 的結果不開放整理（亦無統計）**：Workbench 與 CLI 於統一入口 `locate_curation_source` 拒絕（單用或組合皆同；矩陣與候選照常檢閱）。原因：（1）多電荷／換鈉離子系列目前無法被同化合物收斂識別；（2）尚缺同條件至少 3 針重複進樣證實跨針面積穩定度。

### 核心規則與理由

| 步驟 / 規則 | 內容與原因 |
| --- | --- |
| **同化合物合併（`[M+H]⁺` 為代表）** | 統計矩陣不以較強的 Na/K 加合物取代 `[M+H]⁺`；無 `[M+H]⁺` 家族依實測家族判定。不設加合物比值門檻（比例隨鹽度與濃度變動）。 |
| **直接偵測優先 + 共沖提容差** | Backfill 共沖提證據較弱，僅補直接偵測不足處而不推翻之。預設 5.5 s 對應約兩次 MS1 掃描週期；不全域放寬以避免假質量差巧合倍增。 |
| **被壓低的金屬鹽** | 主離子最強時會壓低自己的 Na／K／Mg／Ca／Fe 鹽，使鹽的曲線在兩側各留峰頂而偏離主離子。具名金屬鹽若峰頂差落於放寬區間且已存曲線谷底對準較強主離子峰頂（足夠直接偵測樣本），視為共沖提；非金屬關係不適用。 |
| **含金屬二聚體與重複質量差** | 具名收斂含 Mg／Ca／Fe／Ni／Zn 或三鈉的二聚體（因質量差含分子自身質量，重複質量差認不出；三鈉與過渡金屬採較嚴 5 ppm 上限；三聚體不具名收斂）。無具名關係配對須在多對共沖提列重現且足夠比例的直接偵測峰頂落於同一次 MS1 掃描，才收斂較弱列。 |
| **根節點共沖提** | 先定出移除清單再判歸屬：共沖提候選收斂至同一保留列時歸該列，分屬不同保留列時如實記錄，不任意合併或擇一。 |
| **內建核苷清單** | 僅對單一 `DNA_dR` 通道提供（視窗比對標籤，非鑑定）；RNA、混合或未辨識方法不繼承。 |
| **群組存在率與三道選用門檻** | 存在率計所有 > 0 已發布數值（含 Backfill）並跨批合併同研究群組。三道獨立門檻：**Stable**（跨組穩定）、**MNAR**（單組出現、他組缺失）、**QC 刪除**（pooled QC 未達標即移），無強度或比值門檻；研究樣本缺群組時該步停用而非靜默歸類。 |

### 已知限制

- 同化合物收斂、被壓低金屬鹽、金屬二聚體與離子家族門檻皆依既有油樣／組織批次結果建立，尚無獨立批次驗證（無保存曲線的舊結果不套用被壓低金屬鹽規則）。
- `M+2_unassigned`、Mg／Ca／Fe／Ni／Zn 等名稱僅表質量與同位素相容，非元素確認；`+CH₂`、`+H₂`、`+CH₂O`、`+CH₃OH`、`−H₂O` 僅標註檢閱。比值篩選採已發布中心 m/z，非逐樣本質量。

## Statistics（統計）{#statistics}

Statistics 在已發布整理矩陣上做前處理與統計分析（僅由 Workbench 整理矩陣頁進入），寫入該資料夾內的**新資料夾** `statistics_<時間>/`，不改動整理矩陣。

### 邊界與規則

- **輸入與樣本角色**：僅讀整理資料夾的 `analysis_matrix.tsv`、`feature_decisions.tsv`（保留列）與 `sample_metadata.tsv`。僅未排除的研究樣本（`sample`）進入分析；`qc` 只參與補值、正規化與轉換，不進縮放與分析；`blank`、`std`、`other` 不參與。
- **前處理與方法**：所有前處理（預設最小值 ÷ 5、QC-PQN、glog2、Pareto）皆明確紀錄於 `statistics_summary.json`（最後寫出代表完整）；任何步驟改動順序或產生非有限值即中止。PCA（含各組 95% 橢圓）與火山圖（Mann–Whitney + 逐對獨立 Benjamini–Hochberg FDR）僅依賴 numpy 與 scipy；公開表身分欄一律為 `feature_id`、`sample`、`group`。
- **倍數變化取比值中位數**：`log2FC` 取兩組樣本兩兩比值中位數，與 Mann–Whitney 方向一致（避免單一極端樣本反向拉偏）；無法計算時記 `fc_status`，不補極小常數造假倍數。
- **無法檢定 ≠ 不顯著**：某組有效值不足 2 或兩組無變異時標 `test_status = unavailable`，不給 p 值也不畫點。

### 已知限制

- 前處理與 PCA 以 IonStats（MetaboAnalyst 移植）為 `parity` 參照（實作一致，非獨立真值）；火山圖無 IonStats 參照。
- 不提供批次效應校正（ComBat）與 DNA 量校正。
