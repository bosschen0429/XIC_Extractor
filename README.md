# XIC Extractor

XIC Extractor 將一批 Thermo `.raw` LC-MS 進樣檔轉換為可用於下游分析的峰面積，並讓你隨時回到層析圖（XIC）核對每一個數值。

![XIC Extractor Untargeted 工作區](docs/user/assets/untargeted-workspace.png)

## 兩種分析方式

| 你想回答的問題 | 準備資料 | 主要輸出 |
| --- | --- | --- |
| **[Targeted](docs/user/targeted.md)**：已知目標在各樣本量到多少？ | RAW 檔與目標清單（XLSX／CSV／TSV） | Excel 結果簿（`摘要` 看結論與需先看項目，`面積` 帶去下游計算） |
| **[Untargeted](docs/user/untargeted.md)**：樣本間有哪些可比較的訊號（feature）？ | RAW 檔與 NL／PI／Delta Mass（含 Pt pattern）方法、選用 ISTD 清單 | `alignment_matrix.tsv` 與工作區證據檢閱（Delta Mass 另附 `delta_mass_candidates.csv`） |

## 安裝與啟動（Windows）

1. 從 [Releases](https://github.com/bosschen0429/XIC_Extractor/releases) 下載 `XIC_Extractor-Windows-*.zip`（不要下載 Source code 壓縮檔），完整解壓縮並保持 `_internal/` 與 `XIC_Extractor.exe` 在同一資料夾。
2. 雙擊 `XIC_Extractor.exe` 開啟本機瀏覽器工作區（不需安裝 Python、Git 或 Xcalibur）；解壓縮資料夾內的 `開始使用.html` 可離線閱讀完整[使用說明](docs/user/README.md)。
3. 首次讀取 RAW 需 **.NET 8 以上**與 **Thermo RawFileReader 8.0.42**，依工作區上方提示操作即可；自動更新與操作細節見[使用說明](docs/user/README.md#第一次使用準備-rawfilereader)。

## 判讀原則

- Targeted 有面積不等於計入偵測，Untargeted 矩陣留空也不代表沒有訊號；檢閱已保存的數值與曲線不會改動原始判定。詳見[結果判讀](docs/user/concepts.md)與[產品規則索引](docs/product/README.md)。
- 遇到問題先查[Targeted 排錯](docs/user/targeted.md#遇到問題)或[Untargeted 排錯](docs/user/untargeted.md#遇到問題)，未解決請[建立 Issue](https://github.com/bosschen0429/XIC_Extractor/issues)並附上版本、步驟與截圖。

## 開發者與 Agent

從原始碼執行、CLI 與測試方式見[開發與進階命令列](docs/development/README.md)；Coding agent 請從 [AGENTS.md](AGENTS.md) 開始。
