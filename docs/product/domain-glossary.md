# Domain Glossary

本頁是 XIC Extractor 的單一詞彙表與命名規範（One Word, One Meaning）。內部類別細節歸模組 docstring；管線結構見[產品規則索引](README.md)與[架構導覽](../architecture/README.md)。

## Product Shape {#product-shape}

Targeted 與 Untargeted 共用同一條科學管線（Discovery → Alignment → Backfill → Cell Decision → Workflow Projection & Writer）；Targeted 以精確目標清單約束搜尋並輸出固定列，不是第二套核心。Matrix Curation 與 Statistics 位在已發布 Matrix 下游，只讀上游並寫入新資料夾（見 [Quant Matrix](quant-matrix.md#matrix-curation矩陣整理)）。`broad` 指方法檢視的證據範圍，非 Untargeted 專用。

## 核心詞彙表

### 訊號、證據與群組

| 詞彙 | 定義 |
| --- | --- |
| `Trace` | 單一 m/z 視窗在 retention time 上的強度序列（即 XIC）。 |
| 洗脫事件（elution event） | 一個離子離開層析管柱一次所留下的訊號（強度上升再回落一次），現行以合格峰段近似（見 [Signal Processing](signal-processing.md)）；不同於 MS2 的 `event`（單張 MS2 條件命中）。 |
| 峰段（segment） | 在一條 XIC 上切出的一段（`PhysicalSegment`），切法由呼叫端指定，尚未代表選中或合格。 |
| 單針證據 / 具名先驗 | 只來自本條 XIC 的訊號、背景與雜訊 / 來自本條 XIC 以外具來源的位置資訊（目標 RT、同針 ISTD、跨針 RT、洗脫順序）；先驗指出找哪一峰，不是訊號存在的證據。 |
| 預期位置（`PeakLocation`、`TargetRtReference`） | 具名先驗算出的查詢位置與依據（`configured`、`sample_drift`、`paired_istd`）。 |
| 定位切谷（located valley） | 已知另一個峰位置時，把單針切不開的相連兩峰於實測谷底切開；不同於單針訊號的可分離谷底。 |
| `Discovery ion` / `peak` / `event` | 單樣本中依 `xic_mz` 歸組的事件群 / 該 XIC 上單一實體 MS1 峰 / 單一嚴格條件命中。 |
| `owner` | 通過資格的樣本內 MS1 實體峰（`SampleLocalMS1Owner`），Alignment 對齊基本單位；亦指模組責任或決策權擁有者。 |
| `band` | 同母離子 m/z 範圍內沿注射順序連結的峰序列（每針至多一峰），分群前中間結構。 |
| 外部參考（co-moving ion） | 與一條 `band` 同時洗脫、逐針共移的另一質量離子，用來量漂移（見 [RT 漂移](rt-drift.md#有外部參考時漂移改用量的)），不是成員也不是方法證據。 |
| `cross-sample group` / `Feature` | 跨樣本特徵假說，由其成員定義（每標準樣本至多一成員）。 |
| `group disposition` | 恰好四種：`established`、`provisional`、`unresolved`、`rejected`；僅 `established` 進最終 Matrix。 |
| `feature_id` | 單次 Alignment 報告範圍的編號（如 `F000001`），跨報告不具身份意義。 |
| `MS2 method subject` / `alignment workset` | 單次評估問題（非 Matrix 列）/ 一同排程以達相同分群決策的相容 subject 集合（計算範圍，非化學身份）。 |
| `final Matrix` / `sidecar` / `provenance` | 決策關閉後不可變的 feature × sample 數值表 / 隨主輸出附帶的稽核或說明表 / 記錄輸入、有效設定與決策路徑的來源資訊。 |

### 缺失、不存在與失敗（獨立軸線）

- **`missing` vs `absent`**：`missing` 指未完成科學評估；`absent` 指完成評估後未找到支持假說。缺失證據、技術失敗或檔案不存在**絕不**等同化學不存在或數值 `0`。
- **`unassessable`**：已完成檢閱的結論，非待檢閱狀態。
- **缺 DDA MS2**：預設為「未觀測」，不是負面證據；無掃描的峰不因此優先於有 MS2 但無支持的參考峰。
- **過期（Staleness）**：是不可變成品與當前請求之間的關係；絕不修改舊成品來宣稱其為最新。

### LC-MS/MS 與校正詞彙

| 詞彙 | 定義 |
| --- | --- |
| `NL` / `CID-NL` | 中性丟失（母離子與產物離子之質量差）。Untargeted 稱 `NL`（可選 CID 或 HCD）；Targeted 欄位與畫面稱 `CID-NL`。 |
| `PI` | 產物離子：在母離子的 MS2 譜上比對指定產物 m/z，不由產物回推母離子。 |
| `Delta Mass` / `Pt pattern` | 依設定 MS1 質量差搜尋共沖提峰的 Discovery 策略家族；`pt_pattern` 為內建模式，完整分析同時提供逐位置候選與矩陣。 |
| `HCD` / `DDA` / `ISTD` | 高能碰撞解離 / 資料相依採集 / 內標（用於 RT 校正、配對確認與方法 QC）。 |
| `Batch RT warp` | 依共識錨點對每針凍結一次的一般 RT 映射。 |
| `Batch state (B)` / `Sample shift (M)` | 一般校正無法吸收的批次慢變與逐樣本位移；未知 `M` 非 0。 |
| `Feature RT trend` (`FeatureRtTrend`) / `Backfill query RT` | 鄰針成員估計的群組預期位置與容差 / 目標樣本的回填查詢中心（不取代 `group_center_rt`）。 |
| `authority` / `expected-diff` / `parity` | 寫入最終數值的權限（[Writer Authority](quant-matrix.md#writer-authority)）/ 公開輸出有意且有界的變更證據 / 替換實作維持既有公開契約。 |

---

## One Word, One Meaning（禁用同義詞與保留拼法）

| 規定用詞 | 專指意義 | 禁止混用 |
| --- | --- | --- |
| `backfill` | 缺失儲存格的有界回查階段（見 [Alignment & Backfill](alignment.md#step-4backfill回填)） | 不可稱 `recovery`、`repair`、`rescue` |
| `Matrix` | 最終發布的 feature × sample 數值表 | 不可指稱樣本基質或未定案集合 |
| `sample matrix` | 樣本的化學背景（溶劑標準品、組織萃取液等） | 不可簡稱為 `Matrix` |
| `SDO/LEK` | 實驗室雙標準品儀器檢查組（角色推斷為 `other`） | 正文不寫 `SDOLEK` |
| 鍵結物（adduct） | 化學物質與 DNA、RNA 等生物分子共價結合的產物 | 不可譯為「加合物」 |
| 鍵結體學（adductomics） | 全面分析鍵結物的方法；adductome 為鍵結體 | 不可譯為「加合物體學」 |
| 人工加合物（artificial adduct） | 量測過程中形成的加成離子（`[M+Na]⁺`、`[M+K]⁺` 等）；上下文明確時可簡稱加合物 | 不可指 DNA、RNA 鍵結物 |
| `revisit` | 單次有語境導引的 Backfill 嘗試（`ObservationRevisit*`） | 非「修復既有峰」 |
| `recovery` / `recall` | 執行期失敗後的續跑或收尾 / 命中 oracle 參考化合物的比例 | `recovery` 非 Backfill、非召回率 |
| `Workbench` / `Inspector` | 日常 HTML 應用（`xic_workbench/`）與其內嵌共用檢閱視圖（`xic_inspector/`） | 非兩個獨立啟動程式 |

### `physical` 的三種用法與保留拼法

`physical` 專指 MS1 實測離子或色層峰本體（不暗示化學鑑定）：**physical peak**（`PeakObservation`）、**`peak_detection/physical_peak_*`**（訊號→峰段→切谷→回答四層模組）、**`physical_mz`**（MS1 實測質量）。因已持久化或屬公開介面而保留的既有拼法：`alignment_owner_backfill_*`、`alignment.owner_backfill`、`boundary_rescue`（MS2 邊界搜尋 fallback，非 Backfill）。
