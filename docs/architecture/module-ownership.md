# Module Ownership

本頁定義各 package 與跨層模組的責任邊界。精確檔案、匯出與函式呼叫關係以現行原始碼與 CBM 為準。

## Package 責任表

| Package | 負責（Owns） | 不負責（Does not own） |
| --- | --- | --- |
| `raw/` | Thermo DLL 載入、native handle 生命週期、RAW/SLD 讀取、centroid/superwindow 讀取 | 質量還原演算法、峰偵測或工作流策略 |
| `spectra/` | MS1/MS2 掃描與 XIC 模型、母離子／MS2 證據、記憶體內質量還原計算 | Thermo DLL 呼叫、RAW handle 或輸出 writer |
| `samples/` | Sample metadata 解析、RAW 對應、角色推斷、群組與注射時間軸 | RAW 擷取、分群決策或 workbook 呈現 |
| `configuration/` | 設定、target/config 載入、驗證、Specificity 方法宣告與 typed 執行設定 | 擷取或呈現 |
| `applications/targeted/` | 受理請求、核對擷取列與樣本／目標、[發布完成 workbook](../../xic_extractor/applications/targeted/output_boundary.py) | 決定報哪個面積、讀光譜或排版 |
| `applications/untargeted/` | 完整方法路由、凍結輸入、離子組 Discovery→Matrix 的組合與取消 | 分群、cell 決策、第二套執行期或 writer 演算法 |
| `discovery/` | 候選搜尋、種子產生、中立 Discovery 事實與 `discovery.sqlite` 發布 | Matrix 決策或 target list 策略 |
| `execution/` | 通用嘗試生命週期、排程、workers、取消、清理、結果暫存與計時指標 | 方法科學、subject 切分或寫入權 |
| `extraction/` | 解析 Targeted 樣本與順序、擷取峰證據、投影批次報告 | Job 生命週期、workbook 發布或共用 cell 決策 |
| `untargeted_execution/` | Untargeted 分區規劃、執行與私有結果生命週期 | Targeted 策略、application 組合或 Matrix 寫入 |
| `peak_detection/` | 物理觀測、假說、切段／切谷／回答與證據組合 | 跨樣本分群、工作流策略或 writer |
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

- **Untargeted 路由與特異性擴充**：[`UntargetedAnalysis`](../../xic_extractor/applications/untargeted/full_analysis.py) 路由 `FullAnalysisRequest`；所有方法共用候選、分組、回查、定量與檢閱流程。新增或擴充特異性方法時，在 [`configuration/specificity.py`](../../xic_extractor/configuration/specificity.py)（`EVIDENCE_METHODS`、`MethodParameter`）宣告，並依歸屬註冊至 [`discovery/ms2_events.py`](../../xic_extractor/discovery/ms2_events.py)（`peak` 的 `DETECTORS`）或 [`discovery/ion_group_pipeline.py`](../../xic_extractor/discovery/ion_group_pipeline.py)（`ion_group` 的 `GROUP_DETECTORS`）。
- **方法模組隔離**：MS2 條件語意留在方法模組；共用分群與 cell closure 不讀方法原因字串（`grouping-and-cell-consume-method-answers` 契約），直接消費 `CellObservation` 狀態。分區排程絕非特徵邊界。
- **跨切單一來源與綁定核對**：
  - [`ion_masses.py`](../../xic_extractor/ion_masses.py) 與 [`ion_forms.py`](../../xic_extractor/ion_forms.py) 是原子／同位素／離子形式質量的唯一來源；容差與採用清單由各階段決定。
  - 可下載檔案清單由 [`applications/untargeted/publication.py`](../../xic_extractor/applications/untargeted/publication.py) 回傳已提交路徑；Workbench 不靠檔名猜測。
  - [`EvidenceLocator`](../../xic_extractor/evidence_artifacts.py) 指引 explanation 與 Matrix 位置；開啟時核對實際 Matrix 的 SHA-256 與 attempt ID（同名不算綁定）。
  - 單針辨峰依「訊號 → 峰段 → 切谷與回答」單向依賴（`peak_detection/physical_peak_*`）；漂移外部參考的純計算在 `alignment/co_moving_ions.py`，MS1 讀取與排程在 `untargeted_execution/co_moving_acquisition.py`。

## RAW 讀取與 Handle 生命週期 {#raw-acquisition}

`raw.reader` 是唯一呼叫 Thermo DLL 的層，由呼叫端控制 handle 存活期；`spectra.mass_recalibration` 負責記憶體內還原運算。

| 檢閱開啟情境 | 誰提供曲線？ | 誰管 RAW Handle？ |
| --- | --- | --- |
| **Targeted Workbook** | Workbook 提供已存事實／設定；同名的 `.curves.sqlite`（[`output/targeted_curve_store.py`](../../xic_extractor/output/targeted_curve_store.py)）提供原始 XIC，[`xic_inspector/targeted_curves.py`](../../xic_inspector/targeted_curves.py) 依已存設定補畫平滑線。 | 不開 RAW。 |
| **Untargeted Alignment** | [`xic_workbench/review_curves.py`](../../xic_workbench/review_curves.py) 優先讀已存曲線；缺曲線或同 m/z 診斷時依執行設定讀 RAW 視窗。 | [`xic_workbench/workspace.py`](../../xic_workbench/workspace.py) 跨視窗重用 handle，於切換或關閉結果時釋放。 |

> 兩條檢閱路徑皆不重選峰或回寫面積。

## 程式更新與前端契約

- **跨版本更新相容**：[`app_update.py`](../../xic_workbench/app_update.py) 在舊版下載、核對並試跑新版；舊版結束後由新版 [`update_swap.py`](../../xic_workbench/update_swap.py) 換檔與重開。`--apply-update` 與 `--smoke-test` 由前一個版本呼叫，變更語意會破壞既有安裝的升級路徑。
- **前端狀態邊界**：瀏覽器只送意圖並消費不可變快照（不代送整理決策，匯出必綁定已預覽評估）；過期檢閱回應與歷史還原契約見 [ADR 0010](../adr/0010-reject-stale-workbench-review-responses.md)。
