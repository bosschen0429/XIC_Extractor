# Inputs, Review & Auxiliary Tools

本頁涵蓋三個跨流程邊界：**Sample Metadata 與 QC**（分析前輸入契約）、**儀器檢查**（分析前診斷工具）、**Workbench 與 Inspector**（分析後唯讀檢閱契約），以及 **DDA 排除清單**（從空白針產出儀器採集排除表）。操作步驟見[使用說明](../user/README.md)；CLI 參數見 `--help` 與[命令列指南](../development/command-line.md)。

---

## Sample Metadata 與 QC {#sample-metadata-qc}

Sample metadata 描述樣本身份、注射順序、角色、批次與排除名單。

### 規則與邊界

- **唯一身份是精確 `sample_name`**：順序、角色、批次、群組與排除皆不構成身份；查表不靠補零、檔名後綴、路徑或列序模糊比對。QC 重複針與重打針保留各自完整檔名。
- **角色只是標籤；排除（exclusion）是唯一的「不分析」開關**：被排除注射保留於背景脈絡但不擷取不輸出，且只對下次執行生效，不改已發布結果。Metadata 本身不執行空白扣除、QC 加權或正規化。
- **注射順序來自 RAW 採集時間軸**：採用 copy-aware 採集時間軸，而非檔案系統時間、目錄排序或 sequence 列號；sequence 文件只作註記，不重命名也不偽造時間戳。
- **已存 metadata 嚴格綁定**：群組與排除不遷移到近似檔名。Targeted 每個 RAW 資料夾共用一份已確認名冊（在 Sample Info 修改，CLI 表格不可覆蓋已確認名冊；CLI 覆寫 RAW 資料夾時不繼承舊批次 sequence）。
- **不可讀 RAW**：只在實際要分析時報錯，單純列表時附警告保留。

### Alignment 輸入 {#alignment-input}

- Sample metadata 是 Alignment 的顯式輸入，不自動繼承自先前的 Discovery 執行。未提供時整個 RAW 目錄視為同一世代；將多個採集批次混放同一資料夾時必須明示 metadata（不同日期不會自動分批）。
- **類比通道與時間軸異常**：支援的 Finnigan v66 RAW 可直接讀取泵壓、柱溫等類比通道，不需要 DLL；未辨識格式與選用 SLD 序列檔才使用 Thermo RawFileReader。目錄中缺某針不等於當時未注射。

---

## 儀器檢查（`diagnostic_only`）

「工具 → 儀器檢查」在 [`instrument_check.py`](../../xic_extractor/applications/instrument_check.py) 依採集時間一次檢查整個 RAW 資料夾。所有發現皆為排查優先順序提示，不是儀器允收標準，也不改動任何分析數值。

| 檢查 | 對象 | 列為「要留意」條件 | 無法檢查時 |
| --- | --- | --- | --- |
| 質量偏移 | 每一針 | 連續兩個完整 15 秒區間同向且各達 10 ppm | 標為無法檢查並註明原因（廢液、PRM、MS1 過少、背景離子不足等） |
| 掃描缺口 | 每一針 | 整個 15 秒區間沒有 MS1 掃描 | 同上 |
| 訊號強度 | 檔名為 QC 的針 | 背景同步偏低（≤ 50%），或選用內標偏低（≤ 70%）／待確認 | 說明缺少梯度、採集時間或對照 |
| 管柱溫度、泵壓與其他通道 | 每一針 | 起點明顯偏離前後同方法的針 | 沒有通道紀錄時註明 |
| 管柱平衡 | 每一針 | 短方法後緊接長方法 | — |

各項檢查各自成敗；仍在採集或檔頭無法讀取的檔案單獨列出，沒有 RawFileReader 時只檢查管柱與泵壓。

### 關鍵判定規則與邊界

- **LC 方法比對**（與 DDA 排除清單共用）：比對分析泵線性 `%B` 排程、設定流速（統一為 µL/min，nanoLC 略過上樣泵）與首末採集時長；缺資料時不判為一致。儀器檢查依完整 LC 設定分組，LC 資料不足或不相符的針不互相比較 QC 訊號。方法設定相同不代表無實際 RT 漂移。
- **質量偏移判定**（[`mass_monitor.py`](../../xic_extractor/diagnostics/mass_monitor.py)）：
  - 只讀已完成 RAW 的正離子 Full MS 原始質心（不套用 Easy-IC 還原）。從 RT 0 起每 15 秒一個左閉右開區間（略過尾端不足 15 秒）；每張 MS1 在搜尋中心 ±40 ppm 內恰有一個正強度峰、每離子至少 3 張才算區間偏移中位數。
  - 至少 2 個且嚴格過半主要參考離子落在可用偏移中位數 ±3 ppm 內，才輸出共同偏移；缺值或分歧留白並中斷連續計數。流路依轉閥（Divert Valve A）切至 Waste 的時段不視為異常；進質譜時段可判讀區間不到一半時，該針列為無法檢查質量。
  - 組織 30–40 min 主要參考不足兩個時才加入補充候選，不可推翻已有的分歧。原生 `LM Correction` 不參與偏移判斷。參考組零點對齊常見背景離子理論 m/z（MS1 僅供辨認，未以標準品或 MS2 確認；參考常數與出處見 `mass_monitor.py`）。
- **QC 跨針訊號與選用內標比較**（[`response_monitor.py`](../../xic_extractor/diagnostics/response_monitor.py)）：
  - 依質譜掃描與 LC 方法分組比較，以本針讀值相對對照基準的百分比表示（優先固定基準：最早 4 針中位數；或使用者指定的他批正常 QC；無固定基準時退回前三針近期中位數）。背景訊號至少兩者可比且同步 ≤ 50% 才提示；背景濃度可能變動，不等於靈敏度校正。
  - 選用「比較範本內標」須等量加標且梯度與範本（~60 min）相符：以未還原 MS1 按同區間共同偏移移動中心，經共用 Targeted 擷取流程選峰積分（不做 MS2 鑑定），僅輸出相對趨勢、不傳面積也不回寫。

### 已知限制

- 質量偏移目前僅支援 Orbitrap Fusion Lumos 且符合內建油樣、組織或 nanoLC 掃描／離子源組合的方法；其他機型、梯度或批次須另確認參考組適用性。
- 參考離子僅涵蓋部分 m/z 範圍，且缺乏已知真實偏移的靈敏度驗證；所有比例與 ppm 門檻皆為排查起始值，非允收標準。

---

## Workbench 與 Inspector 唯讀檢閱 {#workbench-review}

Local HTML Workbench 負責設定、執行與檢閱 Targeted / Untargeted 分析；XIC Inspector 提供其唯讀證據選擇與共用曲線繪製。

### 唯讀邊界 {#boundaries}

- **單一科學路徑**：GUI 與 CLI 呼叫同一套應用程式與科學模組，相同有效請求必有相同科學行為；Workbench 表單與本機設定不是第二套科學規則。
- **檢閱絕不改寫結果**：開啟、篩選、載入曲線、縮放或匯出皆不選峰、不積分、不改計數，也不重建 XLSX 或 Matrix。
- **下載、綁定與 Excel 匯出**：原檔下載直接讀取已登記的 workbook 或 Matrix，以檔案版本資訊辨識覆寫；Untargeted 匯出 `.xlsx` 副本保留空值與樣本順序，不取代原始發布檔。開啟 Alignment 時核對 Matrix 與 explanation 的 SHA-256 與 processing attempt 綁定，來源變動須重新開啟。
- **任務生命週期不撤回已發布結果**：啟動或取消新工作不移除既有下載；分析完成不自動切換分頁中正在檢閱的來源或覆寫草稿。
- **曲線來源區分**：
  - 已存曲線重現執行當下的處理後訊號（`alignment_explanation.sqlite` 每個樣本只存一次精確 RT 與相同 trace，Workbench 直接讀取而不開 RAW）。
  - Targeted 只顯示隨 workbook 發布在同名 [`.curves.sqlite`](../../xic_extractor/output/targeted_curve_store.py) 的已存曲線，不重讀 RAW；以 `Run Metadata` 的 `generated_at` 與 `target_config_hash` 綁定同一次分析，缺檔或不符時只顯示已存數值並說明原因。
  - Untargeted 無已存曲線時重讀 RAW 屬**新診斷視圖**（僅按檔名匹配，不驗證是否為原採集檔）；空儲存格曲線不選峰也不積分。診斷 RAW 資料夾綁定該次開啟結果。
- **狀態嚴格區分**：`NULL`、數值 `0`、文字 `ND`、Targeted 空白格與無曲線證據在表格、圖例與匯出中保持區分；缺曲線不等於零訊號。
- **`alignment_explanation.sqlite` 只負責解釋**：記錄決策、檢閱與 Matrix 外資訊，不授權任何 writer；schema 不符即拒絕，不自動升級。

### 檢閱視圖規則

- **導覽優先序**：Targeted 依少數結果優先（僅計研究樣本，Blank / QC / STD / 未指派不計入）；Untargeted 先列完整 Matrix，打開整理矩陣後預覽才生效，但下載仍為原發布檔。排序與 m/z 搜尋不是科學評分。
- **特徵檢閱只畫原始峰頂 RT**：軌跡圖畫各樣本 raw apex RT 對注射順序（保留單化合物自身斜率資訊），旁附以各曲線自身 raw apex 對齊的疊圖；離群標註不作決策。
- **積分範圍與 Delta Mass**：數值格以實際採用的積分邊界呈現（舊報告缺邊界時不猜測）。Delta Mass 跨樣本檢閱共用同一 Alignment 結果，候選檢閱另開 [Discovery](discovery.md#delta-mass-與-pt-presets) 逐位置證據。

---

## DDA 排除清單 {#dda-exclusion-list}

Targeted Mass Exclusion 清單讓 DDA 方法跳過溶劑或空白針的背景離子。透過 Workbench 工具頁或 `xic-exclusion-list` 僅從空白 RAW 的 Full MS（不需 MS2）擷取背景並輸出至全新目錄（絕不覆寫既有目錄）；預覽與下載前皆核對空白與參考 RAW 檔案版本，檔變則停用舊預覽。

### 核心規則

- **Target 永遠優先**：排除列絕不可擋住目標包含視窗；必須在兩者同時啟用期間，**排除視窗與目標包含視窗完全不重疊**才安全（配方中任一目標檔保護所有產出清單）。
- **方法參數與 LC 比對**：表格模式優先從參考方法 RAW（未提供時從空白 RAW）讀取 MS2 強度門檻與 TargetedInclusionMassList／TargetedExclusionMassList 容差（不對稱取較大值，不採用 DynamicExclusion），手動設定優先。LC 排程比對沿用儀器檢查規則，差異僅作提示、不阻擋也不縮放排除時段。
- **篩選、分段與排序**：先保留指定排除，背景避開保護目標後依片段內實測 MS1 峰頂強度由高到低分配剩餘名額（預設上限 1,000 列，指定排除與被切開片段皆逐列計入；跳過已被前列涵蓋的條件）。依 RT 排除時按 MS1 連續觀測分段並對達標時段前後延伸固定容差（不估跨針漂移），僅被目標切開或縮短的片段受最短長度限制；全程模式合併各段並省略 RT，與目標重疊則整列移除。

### 已知限制

- 同位素峰會保留在清單上（關閉 monoisotopic precursor selection 時儀器仍可能選中）。
- 清單僅反映單一空白針，不含樣本基質或 carryover 離子。
- 無 RT 版本的 CSV 匯入尚未於儀器 Method Editor 實測驗證。
