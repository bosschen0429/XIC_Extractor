# Domain Glossary

本頁是 XIC Extractor 的單一詞彙表與命名規範（One Word, One Meaning）。內部類別細節歸模組 docstring；流程與決策規則見各主題頁（[索引](README.md)）。

## Product Shape {#product-shape}

XIC Extractor 是一套以證據為核心的 LC-MS 分析系統，**Untargeted 與 Targeted 共用同一條科學管線**（Targeted 以精確目標清單約束同一流程，不是第二套核心）：

1. **Discovery**：依方法（NL、PI、Delta Mass 等）產出樣本內觀測與峰假說。
2. **Alignment**：跨樣本連結與分群，決定群組身份、成員、disposition 與系譜。
3. **Backfill（回填）**：對已成立群組／Target 的缺失儲存格進行有界回查，不建群組、不改成員、不計直接偵測。
4. **Cell Decision**：為每格選出單一數值或 typed no-write 原因。
5. **Workflow Projection & Writer**：決定列收錄、計數、原因標籤與最終交付（Untargeted Matrix 或 Targeted Workbook）。

Matrix Curation 與 Statistics 在已發布 Matrix 下游，只讀上游輸出、各自寫新資料夾（見 [Quant Matrix](quant-matrix.md#matrix-curation矩陣整理)）。

> `broad` 指方法檢視的證據關係範圍（如 dR、R、MeR），兩條工作流皆可使用，並非 Untargeted 專用。

---

## 核心詞彙表

### 訊號、證據與群組

| 詞彙 | 定義 |
| --- | --- |
| `Trace` | 單一 m/z 視窗在 retention time 上的強度序列（即 XIC）。 |
| 洗脫事件（elution event） | 一個離子離開層析管柱一次所留下的訊號：強度上升再回落一次。單針辨峰要回答的是一條 XIC 裡有幾個，現行程式以合格峰段近似（見 [Signal Processing](signal-processing.md)）。不同於 MS2 的 `event`（一張 MS2 掃描上的一次條件命中）。 |
| 峰段（segment） | 程式在一條 XIC 上切出的一段，有峰頂、兩端與面積（`PhysicalSegment`）。切法由呼叫端指定，尚未代表選中或合格。 |
| 單針證據 | 只來自這條 XIC 的訊號、背景與雜訊，用來判斷有幾個峰段、哪些合格。 |
| 具名先驗 | 來自這條 XIC 以外、可指明來源的位置資訊：目標 RT、同針 ISTD、跨針 RT、洗脫順序。指出該找哪一個峰，不是訊號存在的證據。 |
| 預期位置（`PeakLocation`、`TargetRtReference`） | 具名先驗算出的查詢位置與依據。Targeted 的依據為 `configured`（清單 RT）、`sample_drift`（加上本針 ISTD 的中位偏移）或 `paired_istd`（由配對 ISTD 實測 RT 轉移）。沒有配對 ISTD 時，跨針比較用清單 RT，避免漂移重複計算。 |
| 定位切谷（located valley） | 已知另一個峰該在的位置時，把單針切不開的相連兩峰在實測谷底切開；與只靠單針訊號的可分離谷底（separable valley）不同。 |
| `Discovery ion` / `peak` / `event` | 單樣本中依實測 MS1 離子（`xic_mz`）歸組的 NL 事件群 / 該 XIC 上的單一實體 MS1 峰（`peak_id`、`peak_mz`、`status`）/ 單一嚴格 NL 掃描事件。 |
| `owner` | 通過資格的樣本內 MS1 實體峰（`SampleLocalMS1Owner`），為 Alignment 對齊的基本單位。也用於指稱模組責任與決策權擁有者。 |
| `band` | 在同一母離子 m/z 範圍內、沿注射順序連結而成的峰序列（每針至多一峰），為最終分群前的中間結構。 |
| 外部參考（co-moving ion） | 與一條 `band` 同時洗脫、逐針一起移動的另一質量離子，用來量這條 `band` 的漂移（見 [RT 漂移](rt-drift.md#有外部參考時漂移改用量的)）。不是成員，也不是方法證據。 |
| `cross-sample group` / `Feature` | 跨樣本特徵假說，由其成員定義（每標準樣本至多一成員）。 |
| `group disposition` | 恰好四種：`established`、`provisional`、`unresolved`、`rejected`。僅 `established` 進入最終 Matrix。 |
| `feature_id` | Alignment 輸出中單次報告範圍的編號（如 `F000001`），跨報告不具身份意義。 |
| `MS2 method subject` / `alignment workset` | 單次評估問題（非 Matrix 列）/ 一同排程以達相同分群決策的相容 subject 集合（計算範圍，非化學身份）。 |
| `selected hypothesis` / `IntegrationResult` | 選中的 `PeakHypothesis` 及其稽核語境 / 選中邊界、面積與積分診斷。 |
| `final Matrix` | 決策關閉後不可變的 feature × sample 數值表。 |
| `sidecar` / `provenance` | 隨主輸出附帶的稽核或說明表（TSV/JSON）/ 記錄輸入、有效設定與決策路徑的來源資訊。 |
| `unattached event` | 未附著到任何 MS1 峰的 MS2 事件（含 `unattached_reason`），不等於隨機雜訊。 |
| `family` | 舊版檢閱／搜尋用的相關證據容器，不代表同一峰或產品授權。 |

### 缺失、不存在與失敗（獨立軸線）

- **`missing` vs `absent`**：`missing` 指未完成科學評估；`absent` 指完成評估後未找到支持假說。缺失證據、技術失敗或檔案不存在**絕不**等同化學不存在或數值 `0`。
- **`unassessable`**：已完成檢閱的結論，非待檢閱狀態。
- **缺 DDA MS2**：預設僅為「未觀測」，不是負面證據；無掃描的峰不因此優先於有 MS2 但無支持的參考峰。
- **過期（Staleness）**：是不可變成品與當前請求之間的關係；絕不修改舊成品來宣稱其為最新。

### LC-MS/MS 與校正詞彙

| 詞彙 | 定義 |
| --- | --- |
| `NL` / `CID-NL` | 中性丟失（母離子與產物離子之質量差），作為方法證據。Untargeted 稱 `NL`，可選 CID 或 HCD 掃描；Targeted 的欄位與畫面稱 `CID-NL`。 |
| `PI` | 產物離子：在母離子的 MS2 譜上比對指定的產物 m/z，不由產物回推母離子。 |
| `Delta Mass` / `Pt pattern` | 依設定 MS1 質量差搜尋共沖提峰的 Discovery 策略家族；`pt_pattern` 為第一個內建模式，完整分析同時提供逐位置候選與矩陣。 |
| `HCD` / `DDA` | 高能碰撞解離（NL 與 PI 都可選用其掃描）/ 資料相依採集。 |
| `ISTD` | 內標（internal standard），用於 RT 校正、配對確認／面積參考與方法 QC。 |
| `Batch RT warp` | 依共識錨點對每針凍結一次的一般 RT 映射。 |
| `Batch state (B)` / `Sample shift (M)` | 一般校正無法吸收的批次慢變（由 pooled QC 承載）與逐樣本位移；未知 `M` 非 0。 |
| `Feature RT trend` (`FeatureRtTrend`) | 由鄰針成員估計之已成立群組預期位置與容差，供 Backfill 查詢（區別於一般校正與連結座標）。 |
| `Backfill query RT` | 目標樣本的回填查詢中心，控制擷取與偏好位置，不取代群組 `group_center_rt`。 |
| `SDO/LEK` | 實驗室雙標準品儀器檢查組（角色推斷為 `other`）。 |

### 產品授權詞彙

- `authority`：寫入 Matrix、Workbook 或數值的權限（見 [Writer Authority](quant-matrix.md#writer-authority)）。
- `expected-diff` / `parity`：公開輸出變更有意、有界且受測試覆蓋的證據 / 替換實作維持既有公開契約。
- `activation contract`：診斷或 shadow 行為升級影響正式數值前須滿足的證據與測試條件。

---

## One Word, One Meaning（禁用同義詞與保留拼法）

| 規定用詞 | 專指意義 | 禁止混用 |
| --- | --- | --- |
| `backfill` | 缺失儲存格的有界回查階段（見 [Alignment & Backfill](alignment.md#step-4backfill回填)） | 不可在文中稱 `recovery`、`repair`、`rescue` |
| `Matrix` | 最終發布的 feature × sample 數值表 | 不可指稱樣本基質或未定案集合 |
| `sample matrix` | 樣本的化學背景（溶劑標準品、組織萃取液等） | 不可簡稱為 `Matrix` |
| `SDO/LEK` | 雙標準品儀器檢查組 | 正文不寫 `SDOLEK` |
| 鍵結物（adduct） | 化學物質與 DNA、RNA 等生物分子共價結合的產物，例如 DNA adduct | 不可譯為「加合物」 |
| 鍵結體學（adductomics） | 全面分析鍵結物的方法；adductome 為鍵結體 | 不可譯為「加合物體學」 |
| 人工加合物（artificial adduct） | 量測過程中形成的加成離子，例如 `[M+Na]⁺`、`[M+K]⁺`；上下文明確時可簡稱加合物 | 不可指 DNA、RNA 鍵結物 |
| `revisit` | 單次有語境導引的 Backfill 嘗試（`ObservationRevisit*`） | 非「修復既有峰」 |
| `recovery` | 執行期失敗後的續跑或收尾 | 非 Backfill、非召回率 |
| `recall` | 命中 oracle 參考化合物的比例 | — |
| `Workbench` / `Inspector` | 日常 HTML 應用（`xic_workbench/`）與其內嵌的共用檢閱視圖（`xic_inspector/`） | 非兩個獨立啟動程式 |

### `physical` 的三種用法

`physical` 指 MS1 實測離子或色層峰本體（相對於 MS2 證據），絕不暗示化學鑑定：
- **physical peak**（`PeakObservation`）：MS1 峰物件本身。
- **`peak_detection/physical_peak_*`**：從一條 XIC 準備訊號、找出合格峰段、依已知位置切谷，到回答並量測該峰的步驟（分工見 [Module Ownership](../architecture/module-ownership.md#證據與決策入口)）。
- **`physical_mz`**：量測該峰所用的 MS1 實測質量（不同於重播 MS2 證據的母離子鍵）。

### 保留既有拼法（因已持久化或屬公開介面）

- `alignment_owner_backfill_*`、`alignment.owner_backfill`：既有產物檔名、來源標籤與計時階段名。
- `boundary_rescue`：MS2 邊界搜尋的獨立峰偵測 fallback，不屬於 Backfill 詞彙。
