# Inputs, Review & Auxiliary Tools

本頁涵蓋三個跨流程邊界：**Sample Metadata 與 QC**（分析前輸入契約）、**Workbench 與 Inspector**（分析後唯讀檢閱契約），以及 **DDA 排除清單**（從空白針產出儀器採集排除表）。操作步驟見 [Targeted](../user/targeted.md) 與 [Untargeted](../user/untargeted.md) 使用者指南；CLI 參數見 `--help` 與 [CLI 指南](../development/command-line.md)。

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
- **注射時間軸異常預警**（Workbench 工具 → 儀器狀態）：偵測「短方法後緊接長方法」可能導致梯度或管柱未平衡，僅屬潛在干擾提示，非驗證分類器；目錄中缺某針不等於當時未注射。支援的 Finnigan v66 RAW 可直接讀取類比通道（如泵壓、柱溫），不需要 DLL；未辨識的格式與選用的 SLD 序列檔才使用 Thermo RawFileReader。

---

## Workbench 與 Inspector 唯讀檢閱 {#workbench-review}

Local HTML Workbench 負責設定、執行與檢閱 Targeted / Untargeted 分析；XIC Inspector 提供其唯讀證據選擇與共用曲線繪製。

### 唯讀邊界 {#boundaries}

- **單一科學路徑**：GUI 與 CLI 呼叫同一套應用程式與科學模組，相同有效請求必有相同科學行為；Workbench 表單與本機設定不是第二套科學規則。
- **檢閱絕不改寫結果**：開啟、篩選、載入曲線、縮放或匯出皆不選峰、不積分、不改計數，也不重建 XLSX 或 Matrix。
- **下載即原始發布檔**：下載直接讀取已登記的 workbook 或 Matrix（含整理後 Matrix），以檔案的版本資訊辨識覆寫。開啟 Alignment 時仍核對 Matrix 與 explanation 的 SHA-256 綁定；讀取已存曲線或數值須屬於同一 Alignment attempt。來源變動須重新開啟，已擷取畫面維持原資料。
- **任務生命週期不撤回已發布結果**：啟動或取消新工作不會移除既有發布下載；分析完成不會自動切換分頁中正在檢閱的來源或覆寫草稿，須手動開啟新結果。
- **曲線來源區分**：
  - 已存曲線重現執行當下的處理後訊號（`alignment_explanation.sqlite` 每個樣本只存一次精確 RT 與相同 trace，Workbench 直接讀取而不開 RAW）。
  - 無已存曲線時重讀 RAW 屬**新診斷視圖**（僅按檔名匹配，不驗證是否為原採集檔）；空儲存格在群組位置讀取的曲線不選峰也不積分。診斷 RAW 資料夾綁定該次開啟結果，切換結果不繼承。
- **狀態嚴格區分**：`NULL`、數值 `0`、文字 `ND`、Targeted 空白格與無曲線證據在表格、圖例與匯出中保持區分；缺曲線不等於零訊號。
- **`alignment_explanation.sqlite` 只負責解釋**：記錄決策、檢閱與 Matrix 外資訊（Workbench 分析亦帶寫入列序與執行設定），不授權任何 writer；schema 不符即拒絕，不自動升級。

### 檢閱視圖規則

- **導覽優先序**：Targeted 依少數結果優先（僅計研究樣本，Blank / QC / STD / 未指派不計入）；Untargeted 以 Matrix 中多數樣本皆有定量的列為主。整理預覽生效時，檢閱清單同步反映預覽保留列，但下載仍為原發布檔。排序與 m/z 搜尋不是科學評分。
- **特徵檢閱只畫一種 RT（原始峰頂）**：軌跡圖畫各樣本 raw apex RT 對注射順序（因批次校正不拉平單化合物自身斜率，斜率本身即資訊），旁附以各曲線自身 raw apex 對齊的疊圖。離群樣本僅畫圓圈與標註偏移量，不作決策。
- **積分範圍**：數值格的檢閱曲線以該格實際採用的積分起點、峰頂、終點呈現。舊報告沒有保存積分邊界時，不從曲線猜測。
- **Delta Mass 檢閱**：獨立讀取樣本內診斷來源，不經過 Alignment（見 [Discovery](discovery.md#delta-mass-與-pt-presetsdiagnostic_only)）。

---

## DDA 排除清單 {#dda-exclusion-list}

Targeted Mass Exclusion 清單讓 DDA 方法跳過溶劑與系統每針都會出現的背景離子，避免浪費 MS2 掃描。透過 Workbench 工具頁或 `xic-exclusion-list` 從空白針為各方法家族產生清單；匯入 CSV 與報告一律輸出至全新目錄（絕不複寫既有目錄）。

### 核心規則

- **Target 永遠優先**：排除列絕不可擋住方法想碎裂的目標離子。因儀器排除有排除容差、包含有包含容差，排除列只有在「兩者同時啟用期間，**排除視窗與目標包含視窗完全不重疊**」時才安全（只檢查排除 m/z 在目標窗外不夠，排除窗自身寬度仍會吃掉目標邊緣）。配方中任何目標檔都保護所有產出清單。
- **篩選與排序**：低於方法 MS2 強度門檻的背景離子不會觸發，不佔名額；離子在各方法自身的掃描範圍內排序。RT 視窗假設與空白針相同 LC 梯度；不同梯度改用無 RT 清單。

### 已知限制

- 同位素峰會保留在清單上（關閉 monoisotopic precursor selection 時儀器仍可能選中）。
- 清單僅反映單一空白針，不含樣本基質或 carryover 離子。
- 無 RT 版本的 CSV 匯入尚未於儀器 Method Editor 實測驗證。
