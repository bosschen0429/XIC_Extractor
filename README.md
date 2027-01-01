# XIC Extractor

XIC Extractor 將一批 Thermo `.raw` LC-MS 進樣檔轉換為可用於下游分析的峰面積，並讓你隨時回到層析圖（XIC）核對每一個數值。

例如跑完一批 DNA adduct 樣本後，你可以得到：

- **已知目標結果簿（Targeted）**：每個樣本 × 每個目標的面積、整批摘要，以及建議優先檢查的清單；或
- **特徵 × 樣本面積矩陣（Untargeted）**：從中性丟失、產物離子或質量差證據找出候選並跨樣本對齊，點開任何有值或空白格都能查看判定與原因，搭配原 RAW 檔即可即時重抽層析圖。

![XIC Extractor Untargeted 工作區](docs/user/assets/untargeted-workspace.png)

## 開始使用

### 選擇分析方式

| 你想回答的問題 | 準備資料 | 從哪裡看結果 |
| --- | --- | --- |
| **Targeted**：這批樣本裡，已知目標各自量到多少？ | RAW 檔與目標清單（XLSX、CSV 或 TSV：名稱、m/z、預期 RT、CID-NL／Delta Mass 特異性、選用 ISTD 配對） | 一份 Excel 結果簿：`摘要` 看整批結論與需先看的項目，`面積` 帶去下游計算 |
| **Untargeted**：這批樣本之間有哪些可比較的訊號（feature）？ | RAW 檔與中性丟失方法（dR、R、MeR）或自訂的中性丟失、產物離子條件；確認樣本資訊與選用 ISTD 清單 | `alignment_matrix.tsv` 取得 feature × 樣本面積矩陣，並在工作區檢閱每個 feature 或空格的證據 |
| **Untargeted**：單針裡有哪些符合質量差的離子群？ | RAW 檔與 Delta Mass 方法（含 Pt pattern，可搭配中性丟失或產物離子） | **檢閱候選** 或下載 `delta_mass_candidates.csv`；也會產生 `alignment_matrix.tsv`，目前只供檢閱 |

[Targeted 分析指南](docs/user/targeted.md)與[Untargeted 分析指南](docs/user/untargeted.md)各自從準備、執行到看結果一頁說完。

### 安裝與啟動工作區

從 [Releases](https://github.com/bosschen0429/XIC_Extractor/releases) 下載 `XIC_Extractor-Windows-*.zip`（不要下載 Source code 壓縮檔）。完整解壓縮後雙擊 `XIC_Extractor.exe`，並保持 `_internal/` 與它在同一資料夾。不需要安裝 Python、uv、Git 或 Xcalibur。程式會開啟本機瀏覽器工作區；資料夾內的 `開始使用.html` 可離線閱讀[使用說明](docs/user/README.md)。

讀取 RAW 需要 **.NET 8 以上**與 **Thermo RawFileReader 8.0.42**。第一次啟動時依畫面提示操作：閱讀連結的 Thermo 授權、勾選同意，再按 **下載並設定 RawFileReader**。若缺少 .NET，執行畫面提供的指令後重新啟動即可（不支援 Xcalibur 舊版 DLL）。若本機已有安裝，見[準備 RawFileReader](docs/user/README.md#第一次使用準備-rawfilereader)。

在工作區選好分析方式、資料與方法即可執行；完成後同一頁面會顯示總覽、檢閱與下載。重開已完成的結果請按 **開啟既有結果**（不需 RAW 檔）。修改設定只影響下一次分析，不會改動目前顯示的結果。關閉瀏覽器分頁不會中斷進行中的分析，要中止請用工作區的取消按鈕；使用完畢按 **更多 → 結束工作區**。

有新版時，工作區右上角會出現 **更新到 v…**，按一下就會下載、核對並重新開啟，設定與結果會保留。詳見[更新版本](docs/user/README.md#更新版本)。

## 看懂結果

- **Targeted**：開啟 `xic_results_YYYYMMDD_HHMM.xlsx`。先看 `摘要` 第一行寫出有幾筆 **需先看** 的結果，下方隨即逐筆列出；`面積` 則是樣本 × 目標的面積表。也可在工作區開啟這份 XLSX 檢閱單筆結果。詳見[Targeted 看結果](docs/user/targeted.md#看結果)。
- **Untargeted**：先看 `alignment_matrix.tsv`（列是對齊後的 feature、欄是樣本、格值是面積），再到工作區檢閱特定 feature、異常值或空白格。需要給下游統計用的版本時，可用 **整理矩陣** 另存新矩陣（不改動原檔；方法包含 Delta Mass 時先不開放），匯出前可預覽每步保留與移除的列數。詳見[Untargeted 看結果](docs/user/untargeted.md#看結果)。

檢閱已保存的數值與判定不需要 RAW 檔；只有要畫出 XIC 曲線時才需要原 RAW 與 RawFileReader。檢閱畫面不會悄悄改動已保存的判定。

## 判讀原則

Targeted 有面積不代表計入偵測；Untargeted 矩陣留空也不代表樣本裡沒有訊號。遇到 `ND`、空白或回填值，見[結果判讀](docs/user/concepts.md)。

完整科學規則見[產品規則索引](docs/product/README.md)。

## 遇到問題

先查看對應流程的排錯表：[Targeted 遇到問題](docs/user/targeted.md#遇到問題) 或 [Untargeted 遇到問題](docs/user/untargeted.md#遇到問題)。

如果問題仍未解決，歡迎[建立 Issue](https://github.com/bosschen0429/XIC_Extractor/issues)，請附上程式版本、分析流程、操作步驟、預期與實際結果，以及錯誤訊息或截圖。若要提新功能，請描述你想完成的分析任務。

## 開發者資訊

從原始碼執行、支援平台與測試方式見[開發與進階命令列](docs/development/README.md)。Coding agent 請從 [AGENTS.md](AGENTS.md) 開始。
