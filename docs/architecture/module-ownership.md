# Module Ownership

本頁定義各 package 與跨層模組的責任邊界。精確欄位、匯出與建構位置以原始碼為準；搬移 owner 前先用 CBM 查詢。

## Package 責任表

| Package | 負責（Owns） | 不負責（Does not own） |
| --- | --- | --- |
| `raw/` | Thermo DLL 載入、native handle 生命週期、RAW/SLD 讀取、centroid/superwindow 讀取 | 質量還原演算法、峰偵測或工作流策略 |
| `spectra/` | MS1/MS2 掃描與 XIC 模型、母離子／MS2 證據、記憶體內質量還原計算 | Thermo DLL 呼叫、RAW handle 或輸出 writer |
| `samples/` | Sample metadata 解析、RAW 對應、角色推斷、群組與注射時間軸 | RAW 擷取、分群決策或 workbook 呈現 |
| `configuration/` | 設定、target/config 載入、驗證與 typed 執行設定 | 擷取或呈現 |
| `applications/targeted/` | 受理請求、核對擷取列與樣本／目標、[發布完成 workbook](../../xic_extractor/applications/targeted/output_boundary.py) | 決定報哪個面積、讀光譜或排版 |
| `applications/untargeted/` | 完整方法路由、凍結輸入、單峰 Discovery→Matrix 或離子組診斷的組合與取消 | 分群、cell 決策、第二套執行期或 writer 演算法 |
| `discovery/` | 候選搜尋、種子產生、中立 Discovery 事實與 `discovery.sqlite` 發布 | Matrix 決策或 target list 策略 |
| `execution/` | 通用嘗試生命週期、排程、workers、取消、清理、結果暫存與計時指標 | 方法科學、subject 切分或寫入權 |
| `extraction/` | 解析 Targeted 樣本與順序、擷取峰證據、投影批次報告 | Job 生命週期、workbook 發布或共用 cell 決策 |
| `untargeted_execution/` | Untargeted 分區規劃、執行與私有結果生命週期 | Targeted 策略、application 組合或 Matrix 寫入 |
| `peak_detection/` | 物理觀測、假說、resolver、邊界、積分與證據組合 | 跨樣本分群、工作流策略或 writer |
| `alignment/` | 跨樣本分群、Backfill 與 Alignment adapter | 第二套執行期、傳輸層或讀 Targeted 擷取結果 |
| `output/` | Schema 呈現與 Targeted 結果模型；`output/alignment/` 寫出 Matrix 產物 | 重算證據、application store 生命週期或讀 RAW |
| `alignment_explanation/` | 共用 SQLite 格式、壓縮編碼、原子發布與已完成證據查詢 | 科學決策、RAW 擷取或 Inspector 排版策略 |
| `exclusion_list/` | 空白背景離子、目標安全篩選與 DDA 排除匯入 CSV | Untargeted discovery、blank library 或儀器方法檔 |
| `diagnostics/` | 可重用診斷與已完成事實的特定投影 | 正式產品產物、CLI 解析或重算領域決策 |
| `xic_inspector/` | 唯讀檢閱 API、來源 adapter、選取與共用曲線繪製 | RAW 擷取、科學重算、身份／Matrix 決策或寫入權 |
| `xic_workbench/` | HTML 互動、本機傳輸、job 佇列、下載與[檢閱期 RAW 讀取](#raw-acquisition) | 決定報值或宣告發布清單 |
| `scripts/` | CLI 入口與 repo 維護腳本 | 另寫一套 application 決策 |
| root facades | 既有公開相容與薄層編排 | 新實作細節 |

## 關鍵協作與邊界

- **Untargeted 階段路由**：[`UntargetedAnalysis`](../../xic_extractor/applications/untargeted/full_analysis.py) 路由 `FullAnalysisRequest`（Workbench 只轉接與呈現）。單峰方法走 Discovery → Alignment/Backfill → Matrix。離子組方法從 MS1 建立候選組，依需要在同一 RAW 逐位置取得 MS2 證據，輸出診斷結果。兩者都由 [Specificity](../../xic_extractor/configuration/specificity.py) 判定同一對象上的條件。
- **可下載檔案清單**：由 [Alignment publisher](../../xic_extractor/applications/untargeted/publication.py) 回傳已提交路徑（含多批對照表）；Workbench 直接顯示而不靠檔名猜測，僅供 replay 的檔案不列下載。
- **跨切模組與綁定核對**：
  - `samples/metadata.py` 負責 `SampleMetadata` 解析與角色推斷；`matrix_curation/` 負責發布後整理。
  - [`ion_masses`](../../xic_extractor/ion_masses.py) 是原子質量與同位素、溶劑等質量差的唯一來源；[`ion_forms`](../../xic_extractor/ion_forms.py) 是分子離子形式的名稱與質量的唯一來源。容差與採用哪些形式由各階段決定。
  - [`EvidenceLocator`](../../xic_extractor/evidence_artifacts.py) 指引 explanation 與 Matrix 位置；開啟時 [Inspector](../../xic_inspector/api.py) 對實際開啟的 Matrix 算 SHA-256，由 [`require_matrix_binding`](../../xic_extractor/alignment_explanation/storage.py) 核對摘要與 attempt ID（同名不算綁定）。
- **方法模組隔離**：CID-NL 語意位於專屬方法模組；共用分群與 cell closure 不選方法也不讀方法原因字串（`grouping-and-cell-consume-method-answers` 契約），直接消費 `CellObservation` 的狀態答案。分區排程絕非特徵邊界。
- **設定凍結**：Targeted 共用 Discovery matcher 與 `evidence.targeted_identification`；`prepare_targeted_config` 將設定、Targets 與注射順序凍結於記憶體，公開範例置於 `configuration/data/`。

## RAW 讀取與 Handle 生命週期 {#raw-acquisition}

`raw.reader` 是唯一呼叫 Thermo DLL 的層，由呼叫端控制 handle 存活期；`spectra.mass_recalibration` 負責記憶體內還原運算。

| 檢閱開啟情境 | 誰提供曲線？ | 誰管 RAW Handle？ |
| --- | --- | --- |
| **Targeted Workbook** | Workbook 提供已存事實／設定；[`output.targeted_curve_store`](../../xic_extractor/output/targeted_curve_store.py) 隨 workbook 發布並讀回判定所用的 XIC；[`xic_inspector.targeted_curves`](../../xic_inspector/targeted_curves.py) 依已存設定補上平滑線。 | 不開 RAW。 |
| **Untargeted Alignment** | [`xic_workbench.review_curves`](../../xic_workbench/review_curves.py) 優先讀已存曲線；缺曲線或同 m/z 診斷時依執行設定讀 RAW 視窗。 | [Workbench workspace](../../xic_workbench/workspace.py) 跨視窗重用 handle，於切換或關閉結果時釋放。 |

> 兩條檢閱路徑皆不重選峰或回寫面積。

## 證據與決策入口

- `peak_detection.evidence_semantics` 角色中立，Targeted 與 Alignment 共用。
- **改單針辨峰**：依要改的問題選模組，規則見 [Signal Processing](../product/signal-processing.md)。四者只往下依賴：訊號 ← 峰段 ← 切谷與回答。

  | 要改什麼 | 模組（`peak_detection/`） |
  | --- | --- |
  | 輸入檢查、canonical signal、背景對比 | [`physical_peak_signal`](../../xic_extractor/peak_detection/physical_peak_signal.py) |
  | 一條 XIC 有哪些峰段、哪些合格；底層找峰與切谷在 `chrom_peak_segments` | [`physical_peak_segments`](../../xic_extractor/peak_detection/physical_peak_segments.py) |
  | 已知位置時如何切開相連的峰；位置由 `alignment/` 預測 | [`physical_peak_located_valley`](../../xic_extractor/peak_detection/physical_peak_located_valley.py) |
  | 查詢回答哪一段、面積與高度 | [`physical_peak_answer`](../../xic_extractor/peak_detection/physical_peak_answer.py) |

- **改漂移的外部參考**：規則在 [`co_moving_ions`](../../xic_extractor/alignment/co_moving_ions.py)，只算記憶體內的資料；讀 MS1 與排程在 [`co_moving_acquisition`](../../xic_extractor/untargeted_execution/co_moving_acquisition.py)。
- **改儲存格能否定量**：從共用 [cell decision](../../xic_extractor/alignment/cell_decision/owner.py) 著手。
- **改 Targeted 是否報告或計數**：從 [`targeted_product_projection`](../../xic_extractor/extraction/targeted_product_projection.py)（角色與 paired-ISTD）與 [`targeted_report`](../../xic_extractor/extraction/targeted_report.py)（全批套用）著手；writer 只消費報告（見 [Writer Authority](../product/quant-matrix.md#writer-authority)）。
- **Targeted 選峰與評分**：`TargetedBatchContext.select` 選實體峰段，`TargetedCandidateAssessment.score_selected_segment` 只為該選定段整理證據；候選峰就是峰段；`physical_peak_candidate_adapter` 列出候選並回答選定段，`candidate_scoring` 把證據附到選峰結果。

## 程式更新

- **[`app_update`](../../xic_workbench/app_update.py)**：在舊版裡查詢、下載、核對並試跑新版，不動已安裝的程式。
- **[`update_swap`](../../xic_workbench/update_swap.py)**：舊版結束後，由新版的暫存副本換檔、重開或還原。`--apply-update` 與 `--smoke-test` 由前一個版本呼叫，改變語意會讓已安裝的版本無法更新。

## Workbench 前端模組

- **[Analysis Session](../../xic_workbench/assets/analysis_session.js)**：管理前端 job 指令、回應順序、連線與單次完成送達；consumer 只送意圖並讀不可變快照（由 `analysis_jobs.js` 組合呈現）。結束觀測不取消後端 job。
- **[Sample Metadata](../../xic_workbench/assets/analysis_sample_metadata.js)**：依 RAW stem 僅送變動欄位套用至資料夾最新已確認註記；重開頁面重讀資料夾，RAW header 依檔身份快取。同頁內 metadata 寫入與 Analysis job 互斥。
- **[Curation Session](../../xic_workbench/assets/analysis_curation_session.js)**：管理草稿、debounce 單飛預覽與匯出放行；草稿一改舊預覽立即失效，後端匯出綁定該預覽評估，瀏覽器不能代送整理決策。
- 過期檢閱回應處理見 [ADR 0010](../adr/0010-reject-stale-workbench-review-responses.md)。
