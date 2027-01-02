# Runtime Execution

`xic_extractor.execution.partitions` 負責分區排程並決定批次執行狀態（全部分區與全域收斂完成，或整體失敗／取消）。執行期完成本身**不授予**任何科學、產物或寫入權。

## 排程與資源擁有權

- **失敗優先於取消**：真實執行錯誤優先於兄弟工作回報的取消；缺失的計時觀測保留不可用原因，絕不補 0，且計時只描述成本，不影響任何科學或寫入決策。
- **單一資源配置擁有者（`ExecutionProfile`）**：統一管理 worker 預算與 process/thread 後端。CLI、Workbench 與診斷入口於啟動時各建一份傳給各階段（Targeted 於 `configuration/settings.py` 解析；RAW header 讀取使用固定執行緒數），各階段不自收 worker 參數。
- **集中開池**：僅 `xic_extractor.execution` 能建立分析用 thread/process pool（`only-execution-opens-pools` 契約）。Workbench 單執行緒 job queue 只排使用者請求順序，非分析平行化。

## Windows 多行程與暫存約束

- **Spawn 啟動與序列化**：Windows spawn worker 匯入主模組後才跑 initializer，應傳共享記憶體名稱而非大型序列化 payload；跨行程物件必須可 pickle（禁止巢狀 closure 或不可 pickle factory）。
- **Worker 的 OpenBLAS 只開一條執行緒**：OpenBLAS 在載入 NumPy 時就替每條執行緒保留記憶體（12 執行緒的機器約 740 MB commit），早於 pool initializer，所以由 `execution/workers.py` 在建立子行程當下設定。使用者自設的 `OPENBLAS_NUM_THREADS` 優先；父行程不受影響。
- **中止與收尾**：返回或發布前，worker 必須已停下並放開 RAW 與暫存檔，呼叫端才能清除本次執行的檔案。停下的方式依情況而定：
  - 結果全部收齊後直接結束 worker 行程，不等它自行退出：讀過 RAW 的 worker 退出前會先卸載 .NET，耗時數秒且不釋放其他資源。
  - `execute_process_jobs`（Discovery、Targeted 擷取）取消時直接結束 worker 行程並等作業系統收回，丟棄未完成的結果；取消前已收到的錯誤仍算失敗。因此 worker 只能寫本次執行的私有檔案，且寫完才改成正式檔名，半成品只會留下 `.tmp`。
  - `WorkerAdmissionPool`（Alignment、Backfill）的失敗與取消，以暫存區裡的一個標記檔通知其他 worker；執行中的分區做完手上的樣本就停。
- **Alignment 的分區由一個 worker 做到底**：第一階段量測並初步分群，第二階段用全批校正重新分群、回填並組出結果。評估結果由 worker 直接寫進暫存區給下一階段讀，主行程只收校正用的錨點與檔案位置；逐樣本送回主行程再存一次，會讓同一份資料多搬兩趟。
- **Partition Store 與計時**：透過原生 memo reference 維持物件身份並避免重複查表，可獨立尋址的欄位須能不載入整張圖即還原；exclusive creation 失敗不移轉既有檔案所有權。整體 wall time 與分階段計時分開計鐘，巢狀耗時歸入父層而不重複加總。
