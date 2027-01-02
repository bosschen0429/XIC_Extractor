# Testing

測試只保護**現行可觀測行為**，不是開發過程的紀錄。

## 加測試與刪測試的準則

只在以下條件全數成立時新增或修改測試：
1. 保護可觸及的行為、公開契約或語意 owner 邊界。
2. 輸入能重現真實失敗機制，斷言能區分正確結果與可觀測損失。
3. 沒有現有測試或驗證器在相同真實路徑上已覆蓋同一損失。
4. 變更合併後仍具長期價值（非鎖死私有 helper 或過渡版型）。

- **替換實作同次清理**：換掉舊 owner 或移除多餘內部防禦時，於同一次變更刪掉只測舊實作或只測「手造非法內部物件被拒」的測試。拒絕測試必須對應真實可觸及的輸入來源（外部檔案、使用者操作、實際呼叫端）。
- **先紅後綠**：有穩定 oracle 的行為修復，先讓測試在缺陷上失敗再修復。

## Oracle 與歸因邊界

1. **獨立 Oracle**：預期值須來自解析公式、獨立化學標準或已確認產品契約，不可用被測程式反算預期值，也不可把未驗證歷史數字當黃金真值（詳見 [ADR 0011](../adr/0011-use-independent-regression-oracles.md)）。
2. **多樣本歸因**：凡可能混亂樣本間擷取、對齊或寫入結果的變更，至少用兩個預期值不同的樣本分別斷言；僅檢查檔案存在、非空或 mock 被呼叫不算正確性證明。
3. **斷言真實產物**：只在昂貴或外部邊界 mock，不可 mock 掉被測策略本身。非同步測試除非延遲屬產品契約，否則 timeout 僅作防卡死上限。

| 介面 | 應保護的可觀測契約 |
| --- | --- |
| CLI / Config | 合法輸入、預設值、無效輸入報錯、輸出 schema |
| CSV / Workbook | 標題、工作表／欄序、關鍵數值、隱藏狀態、安全文字 |
| Scoring / Selection | 選中峰、原因標籤、信心、候選範圍內證據 |
| GUI / Report | 設定往返、預設與啟停狀態、驗證錯誤、使用者可見區塊與跳脫 |
| Parallel Work | 單／多工等價性、取消、進度與可讀錯誤 |

## 常用執行指令 {#local-pytest}

本機直接指定能驗出這次行為變更的測試檔或節點。CI 在每次 PR 跑完整測試，依執行環境分工；推送到主分支時，檔案樹與 PR 測過的相同就沿用該次結果，否則重跑，見 [CI 分工](../adr/0004-isolate-ci-lanes.md)。

```powershell
# 以公開結果標籤為例
.venv\Scripts\python.exe -m pytest -q tests/test_result_labels.py

# 一般回歸與 Windows 序列測試可分開執行
.venv\Scripts\python.exe -m pytest -q -m "not browser_e2e and not serial_ci" -n 4 --dist worksteal
.venv\Scripts\python.exe -m pytest -q -m serial_ci -n 0

# 安裝鎖定 Chromium（首次）並跑 Browser E2E
.venv\Scripts\python.exe -m playwright install chromium
.venv\Scripts\python.exe -m pytest -m browser_e2e -q -n 4 --dist worksteal

# 手動啟動隔離設定的本機 Workbench 檢閱（僅接受 127.0.0.1 與印出的 launch URL）
.venv\Scripts\xic-workbench.exe --no-open --port <N> --config-dir <scratch dir>
```

- **測試暫存**：用預設的 `tmp_runtime/`。每次執行有自己的資料夾，平行 session 互不干擾，pytest 只留失敗測試的檔案並輪替舊的。預設位置無法寫入時才指定 `--basetemp`，每個 session 用不同路徑，跑完即刪，因為 pytest 不會輪替它。
- **空選取不算通過**：產品行為有變時，補跑能驗出該差異的 pytest 節點；只改文件或 agent 設定時，依[實際受影響的介面](delivery.md)驗證，不拿無關的 pytest 綠燈代替。

## Browser 與 RAW 驗證分工

- **Browser E2E**（`tests/test_workbench_browser_<topic>.py`）：以 Playwright sync API 透過 ephemeral loopback server 與假 runner 測真實元件與 DOM/SVG；資料規則留在 Python 層。CI 用內建 Chromium（本機可選 `XIC_PLAYWRIGHT_CHANNEL=chrome|msedge`）。失敗產物見 `output/browser-failures/`（`browser-trace.zip`、`browser-events.json`）。Workbench console error 與 page exception 均判失敗。背景分頁會節流動畫，動效與時序改用 headless Playwright 檢驗。
- **RAW 科學驗證**：預設 pytest 不可依賴本機 RAW 路徑（其中硬寫 `local_raw_samples`／`local_validation_raw` 由 `scripts/check_architecture_census.py` 把關）；單元測試只代表工程回歸。測試中以空檔案充當 RAW 時，fake header reader 用檔案時間充當採集時間戳，這只是 fixture 權宜做法，絕非真實 RAW 的排序 fallback。實跑 RAW 請見 [local-execution.md](local-execution.md#validation-scale)。
