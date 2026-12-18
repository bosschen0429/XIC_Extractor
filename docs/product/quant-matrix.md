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
- 在 Alignment cell 表中，`status` 記錄峰來源：`detected`（本針具直接 CID-NL SUPPORT）、`backfilled`（MS1-only，不論哪次搜尋找到）或上述 no-write 原因。若直接觀測本身無數值，`status` 仍維持 `detected`，由 `reason` 欄載明 no-write 原因。

## Untargeted Quant Matrix

- **`Matrix` 專指最終成品**：尚未定案的 owner 觀測、Backfill 結果或暫存集合不得跨越交付介面冒充 Matrix。
- **純數值主表 + sidecar 稽核**：主表只放數值與穩定的列／樣本結構；身份、證據與檢閱細節放在 sidecar。診斷風險旗標不授權也不取消數值。
- **僅收錄 `established` 群組**：`provisional`、`unresolved`、`rejected` 留作檢閱與稽核。
- **Backfill 值不等於直接偵測**：`backfilled` 峰可提供已成立列的面積，但不建立新列，也不計為直接 CID-NL SUPPORT。截斷（censored）面積如實輸出，不插補。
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

### 核心規則與理由

| 步驟 / 規則 | 內容與原因 |
| --- | --- |
| **同化合物收斂** | 先判斷哪些離子能由同一中性質量解釋，再選統計代表。優先保留有證據的 `[M+H]⁺`，無此列時仍可由多個實測離子支持家族。 |
| **直接偵測優先 + 5.5 s 共沖提** | Backfill 在預期 RT 附近搜尋，共沖提證據較弱，僅補直接偵測不足處而不推翻之。5.5 s 對應約兩次 ~2.5 s CID-NL MS1 掃描週期。 |
| **加合物不設比值門檻** | 加合物、鹽簇與多聚體比例隨樣本鹽度與濃度變動，比值差異不代表不同化合物。 |
| **逐針檢查** | 只有候選來源的證據能涵蓋該列至少 80% 的直接偵測才移除。來源歧義時代表欄留空，不能任選一列。 |
| **內建核苷清單** | 僅對單一 `DNA_dR` 通道提供（視窗比對標籤，非鑑定）；RNA、混合或未辨識方法不繼承。 |
| **群組存在率與三道選用門檻** | 存在率計算所有 > 0 的已發布數值（含 Backfill），並跨批次合併同一研究群組。三道獨立門檻：**Stable**（跨組穩定出現）、**MNAR**（單組出現、他組缺失）、**QC 刪除**（pooled QC 未見即移除），無強度或比值門檻；預設提供三組 preset（探索／常規／發表），Workbench 可單獨微調。樣本群組直接讀自 metadata，研究樣本缺群組時該步停用而非靜默歸類。 |

### 同化合物收斂如何判斷來源

1. 依 `m/z = (nM + Δm) / |z|` 比對離子形式。M 是候選中性質量，n 是分子數，Δm 包含載體、同位素和源內丟失的質量變化。兩列的輕重只決定搜尋順序。H₂、H₂O、H₂O₂ 丟失時，較輕列是候選碎片。沿路徑推論須保持同一 M、相容的離子形式和電荷，並核對預測質量。
2. 每對須有至少 3 針共沖提，且雙方都直接偵測的針中至少 80% 共沖提。另檢查同位素比值。若某列同時有單分子加合物和二聚體支持，三者至少 3 針直接共同洗脫，則保留競爭的來源假說供檢閱。獨立同位素證據與受多離子約束的金屬家族另行判定。
3. 每列以自身直接偵測的針為分母，計算其中有任一相容來源證據同針共沖提的比例。同針只算一次，來源的 Backfill 有峰頂且相差 ≤5.5 秒才算。未達 80%、離子形式衝突、循環或受循環阻斷時保留並記入 `same_compound_review.tsv`。未知重複質量差只供檢閱，不依強弱刪列。
4. 若同位素已獲一列支持但涵蓋不足，可檢查同一質量範圍的其他載體列。各列至少 3 針直接共沖提、支持針互不重疊、個別與合計均通過同位素比值檢查、合計直接支持足以涵蓋該列時，記為 `joint_isotope_support`。不合併載體列，也不從中指定唯一代表。
5. 若所有相容來源都屬 H₂、H₂O、H₂O₂ 丟失或 +CH₂、+CH₂O、+CH₃OH 質量差，再用下述實測訊號檢查。若有一致反證，保留該列並在 `same_compound_review.tsv` 記錄 `independent_signal`。該列能代表自己的同位素，推論其他衍生列時仍沿用原來的離子形式，避免因多留一列就假定它是新的 [M+H]⁺。
6. 衍生列只有在與唯一可用代表的直接共沖提一致時才指派代表。`same_compound_relations.tsv` 的 `outcome` 記錄關係證據，`used_for_collapse` 表示該關係有參與收斂。最終去留見 `feature_decisions.tsv`，仍受內標保護與後續篩選影響。

### 同位素的輕重離子比

兩列分別積分時，較寬的積分窗可能納入鄰峰。每針以兩峰頂中點 ±12 秒內的共同 MS1 掃描計算輕、重離子的強度總和之比。只使用同針、時間相同的掃描，不平移或補點。至少需要 7 個共同點、跨度 9 秒，且兩側各有至少 3 個正值。曲線缺失或共同掃描不足時，該針沿用已發布的面積比，仍納入逐針上限與跨針穩定度檢查。

此比值適用於所有同位素關係、不同載體的合併支持及其個別驗證。直接共沖提足夠時只取直接針，否則可用有峰頂的補測針。計算不依賴研究樣本分組。關係表的 `median_light_heavy_ratio` 與 `log_ratio_mad` 反映實際使用的比值，保留列在定量矩陣中的數值不變。

### 保留有獨立變化的訊號

例如油樣 R 通道的 338.1098 和 356.1204 相差一個 H₂O，峰頂經常只差兩張掃描。26 針研究樣本中，較輕離子的訊號重心持續較晚，核心峰形相關中位數為 0.26。把兩者視為固定比例的一條曲線會丟失樣本間差異。

從綁定的 Alignment 說明檔讀取已保存的 XIC。依樣本資料的 `batch_id` 分批（空白視為同一批），排除標記為 excluded 的針。每批至少要有 6 針研究樣本在該列與所有來源都直接偵測且峰形可比較。以兩峰頂中點 ±12 秒的共同掃描計算，不平移峰形。兩峰頂須在範圍內，至少 7 張掃描、跨度至少 9 秒，兩側各至少 3 個正值且有變化。缺樣本資料、曲線或足夠配對時，沿用原有來源判斷。

同批的所有候選來源須共同符合下列至少一項。

- **峰形錯開**。Pearson 相關中位數低於 0.60。以強度加權的時間重心差中位數至少 2 秒，縮至 ±9 秒後仍同向且至少 1.5 秒。每個來源至少 80% 的配對針與該方向一致，且所有來源的偏移方向一致。
- **比例改變**。僅用直接偵測的研究樣本，依被檢查列面積除以所有來源的面積總和排序，最低三針與最高三針各依升序配對。對每個來源分別計算同針面積比、峰高比及共同掃描的強度總和比。每一對的三種高低倍數，分別除以該比值的品管波動倍數後，都須至少為 4 倍。所有來源使用相同的三對研究樣本。

各來源按同批混合品管（`qc`）估計技術變異。取成員與該來源都直接偵測且峰形可比較的品管針，計算各比值在任兩針間的絕對對數差，取中位數後反轉對數得到波動倍數。可用品管少於兩針時沿用原倍數。品管不計入研究樣本，也不改寫定量值。這個估計假設同批品管材料一致，不能分離與進樣順序重疊的組別效應。

先檢查直接偵測的研究樣本。未達保留條件時，加入具峰頂與實測曲線的 Backfill 共同檢查峰形，避免只看兩側都觸發碎裂的針。所有來源共用同一組針，擴大後的方向在直接偵測子集也須達 80% 一致。Backfill 可能對應鄰峰，因此不抵銷已成立的直接反證，也不參與比例排序。`same_compound_review.tsv` 的 `independent_signal` 記錄直接、實際採用的峰形與品管針數，以及校正前後的最低倍數。

這是保留統計資訊的判斷。門檻來自單批探索，按觀測值排序會挑到極端樣本，無法據此宣稱有處理效應或已鑑定不同化合物。金屬加合物、同位素與聚集離子沿用各自的收斂證據。

### 已知限制

- 同化合物、Zn 比值與離子家族門檻係依單一／局部批次診斷建立，尚未跨批次驗證。
- `M+2_unassigned`、Mg/Ca 等名稱只代表質量與同位素豐度相容。源內丟失、`+CH₂`、`+CH₂O`、`+CH₃OH` 均可觸發收斂，也可能是真實化學差異。相對質量差本身無法確認載體或中性分子身分。
- 80% 涵蓋率是整理策略，未經跨批次校準。弱母離子、飽和峰或缺少峰頂都可能讓重複訊號留下。多個來源合計涵蓋一列也無法證明它只來自一個分子。
- 比值篩選使用已發布中心 m/z，非逐樣本質量證據。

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
