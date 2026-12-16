# Diagnostic Ledger

本頁只保留**能避免重跑昂貴實驗或踩重複陷阱的現行結論**（歷史優化過程與過時基準留在 Git）。只在相關程式或輸入改變、足以影響結論時重測。決定性計數器可證明少做了多少工作；要宣稱耗時縮短，須另有[可比較的計時與雜訊證據](../../.codex/skills/xic-performance-diagnosis/references/xic-performance-artifact-contract.md#compare-like-with-like)。

## Stable Inputs {#stable-inputs}

| 用途 | 來源 |
| --- | --- |
| Tissue Discovery / Alignment 輸入 | `scripts.run_tissue_validation --dataset {8,85}`（見 [local-execution.md](local-execution.md#validation-scale)） |
| RAW 根目錄 / Thermo DLL 目錄 | `$env:XIC_RAW_ROOT` / `$env:THERMO_RAWFILE_READER_DLL_DIR` |

## 已證實無效或不可採用的方向（別再重試）

| 主題 | 結論（`diagnostic_only`） | 重開條件 |
| --- | --- | --- |
| **分群成本取代方案** | 在凍結校正下，改 RT-first、去高度或去形狀、按中位/p90 誤差縮放 RT 成本，均未改善成員歸屬反而增加拆群。 | 有獨立人工裁決的新反例或不同證據假說 |
| **放寬入場／共隔離入場** | 放寬弱候選入場或納入共隔離列會拉高群組分裂並改動既有積分，未見身份增益。 | 新方法契約 |
| **固定查詢局部 Envelope Backfill** | 在純雜訊案例 20/20 全數誤選區間，低訊號區面積高估達 27 倍。 | 不重試 |
| **把無方法證據的弱峰當正式成員** | 85RAW 逾八成無方法證據峰佔滿 RT 帶後，會壓低錯放直接峰的代價並重排既有列。弱峰僅可作跨缺口橋接（不入成員）。 | 已由現行橋接設計取代 |
| **平行化 Targeted 單目標讀 RAW** | USB HDD 上 158-RAW Targeted 屬儲存 I/O 瓶頸；每目標開執行緒或行程會退化或破 parity。 | 換高速本機儲存且改為檔案級排程 |
| **Grouping snapshot 改存含曲線物件** | 平行 regroup 每個 worker 都會載入 snapshot；含曲線物件在 85RAW 峰值記憶體暴衝（~30 GB vs curve-free JSON ~20 GB），維持 curve-free JSON。 | 改為跨行程共享記憶體結構 |

## 關鍵量測特性與硬體約束

- **Workbench 選 RAW 資料夾**：85RAW 是分析樣本數，不是瀏覽器列冊的工作量；組織資料夾連子目錄共 140 個 RAW，整理為 120 筆。量「選好資料夾到名冊可用」須分開記錄後端工作耗時和瀏覽器完成時間；不要把等狀態回報算成檔頭 I/O，也不要拿已讀過的檔案代表磁碟冷啟動。
- **Workbench 管柱與泵壓**：同一批 85RAW 的 120 針都有 3 條類比通道。Finnigan v66 連續 double 資料直接讀取後，整份 TSV 與 RawFileReader 逐位元組相同（14 針需留意），vendor 開檔從 120 次降為 0。此結論不外推到質譜或其他 RAW 格式。
- **量測雜訊極大**：本機執行器相同 cache-only 測試單次壁鐘時間波動可達 **42%**；效能宣稱禁止用單次 wall time。
- **8RAW 分區大小不可外推 85RAW**：8RAW 僅觸及 8 個 mass bin，測不到 85RAW（4.3 萬成員）的 candidate budget 切分行為。
- **Worker 數與記憶體**：Process workers 在全組織 85RAW 比 threads 快約一倍且位元組一致；搭配 `CentroidIndex` lazy-RAW 與 Rust 核心後，本機預設為 **6 workers**（85RAW 實測：4w Alignment 169.1s / 3.71 GB RSS；**6w 117.2s / 4.82 GB RSS / 9.98 GB private**，吃下 8w 89% 加速幅度的同時維持 16 GB 機器餘裕；32 GB+ 機器可用 `--raw-workers 8` 進一步壓到 110.9s / 6.12 GB RSS）。
- **分群時間集中在高密度視窗**：85RAW 少數最慢 workset（~3%）佔逾 70% 分群時間，複雜度約隨 $\text{owners}^{2.3}$ 成長；漂移擬合（Theil-Sen）下限已幾乎無重複群組可快取。
- **推算母離子偏移隨 MS2 解析度放大**：ddMS2（15k）相對 MS1（60k）使推算母離子偏移在 m/z < 500 內約 ±10 ppm，500–700 放大至 −30/+60 ppm（故 Discovery 會在 MS1 峰頂重讀）。
- **Manual 2RAW 標準品用途**：適合核對身份與漏峰（100/100 峰與所有 ISTD 命中），但不可作絕對面積真值。
- **RawFileReader 8 相容性**：RawFileReader 8.0.42（.NET 8 / .NET 10）對 8RAW Targeted 與 Untargeted Discovery 數值輸出位元組一致（僅廠商文字格式微調）。
- **Windows Browser E2E TCP 埠隨機化**：Playwright 1.65.0 起已預設關閉 `TcpPortRandomizationWin`；若再見 `ERR_NO_BUFFER_SPACE` 須核對原生 socket 錯誤與當下資源計數，不可僅憑錯誤名推斷。
