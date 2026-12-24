# Core Model

**一個概念、一種表示、單一來源（One concept, one representation, one source）。**

- **單一表示**：同一個概念從產出到寫出維持同一物件與詞彙，不另造第二套拼法。
- **單一來源**：一個事實只在一個地方決定或計算，其他處只讀取、不重算也不重述。

| 概念 | 定義 |
| --- | --- |
| **Run** | 樣本集合、有效設定與單一 run id |
| **Peak** | 單樣本內一顆實測峰：m/z、apex、邊界、面積、高度與其方法證據。Targeted 的候選峰就是切出的峰段（`PhysicalSegment`），證據另記於 `CandidateEvidenceFacts` |
| **預期位置** | 一個峰在單一樣本中該在哪、依據是什麼（`PeakLocation`）。Targeted 另記設定 RT 與配對 ISTD 實測 RT（`TargetRtReference`）。它是先驗，不是訊號證據 |
| **Group** | 跨樣本視為同一特徵的峰群：中心座標與是否送入 Matrix |
| **Cell** | 單一 group/target 在單一樣本的結果：數值或 no-write 原因，以及來源為直接偵測或 Backfill |
| **Matrix** | 依 group/target × sample 排出的儲存格數值表，寫出時衍生 |
| **Statistics** | 已發布整理矩陣上的前處理階段矩陣與各分析結果，以 `feature_id`／`sample`／`group` 指稱，不回寫 Matrix |

## 核心紀律

- 新增 class、欄位或數值必歸屬上表其一；若有全新概念，於同次變更補入上表。
- 語意不同的概念不混用（如 Targeted 與 Untargeted cell 決策依據不同；峰量測與方法證據是兩個事實）。演算法內部暫存結構不跨階段邊界即可自定。
- **只在進程邊界驗證**：於檔案、使用者輸入與輸出邊界驗證；進程內部傳遞只有一份實例，不再為內部交接疊加 hash、receipt、identity wrapper 或建構子自我防禦。
- 以領域自然鍵（sample / group / peak）指稱物件，不無故發行人工 ID；缺失證據一律標為不可用，絕不補 0 或假裝成功。
- 替換表示時，於同一次變更移除舊表示與其 adapter。

## Change Locality {#change-locality}

改動「誰產出事實、如何序列化、如何識別」時：

1. 追出受影響的正式入口、producer 與所有現有 consumer，只針對該條資料流套用 Core Model（記錄於 PR，不必做全庫普查）。
2. 只有在跨檔案、跨表格或人類介面且自然鍵不足時，才配置公開或持久化 ID（既有 ID 或測它的測試不是保留理由）。
3. 排序與平手裁決以**原始實測事實**為據，不用彙總中心、分數、hash 或執行順序；完整鍵值仍平手時回報歧義，不硬編身份。
4. 跨檔案交接點核對檔案指紋（fingerprint）。

## 結構調整原則

- **先搬動、再改行為**：不把結構搬移與評分／選峰／積分邏輯變更混在同一筆修改；無覆蓋行為先補特徵測試。
- 依內聚複雜度或獨立變更理由拆分模組，不依行數拆分。
- 只有在現行使用者有實際可觀測選擇時才新增設定項（計入驗證、replay、UI 與文件成本）。
