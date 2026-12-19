# Product Rules Index

本目錄收錄 XIC Extractor 的**科學規則、階段邊界與已知限制**（供維護者、審閱者與 Agent 查閱）。操作教學見[使用者指南](../user/README.md)；模組責任見[架構索引](../architecture/README.md)；驗證與就緒門檻見[產品驗證契約](../agent/product-validation-contract.md)。

## 整體管線與文件對應

[從 RAW 到矩陣：CID-NL 的五個步驟](assets/raw-to-matrix.svg)概述一個候選訊號如何進入矩陣。下圖列出各步驟的規則與責任邊界。

```mermaid
flowchart LR
    IN["輸入與設定<br/>inputs-and-review.md"] --> SIG["MS1 訊號與實體峰<br/>signal-processing.md"]
    SIG --> DIS["Discovery & Presets<br/>discovery.md"]
    DIS --> RTC["RT 校正與漂移 B/M<br/>rt-calibration.md"]
    RTC --> ALI["Alignment & Backfill<br/>alignment.md"]
    ALI --> MAT["Untargeted Matrix & 整理<br/>quant-matrix.md"]
    ALI --> TGT["Targeted 選峰與 Workbook<br/>targeted.md"]
    MAT --> REV["唯讀檢閱<br/>inputs-and-review.md"]
    TGT --> REV
```

## 快速導覽

| 你想查的問題 | 負責文件 |
| --- | --- |
| 專有名詞、核心概念與禁用同義詞？ | [domain-glossary.md](domain-glossary.md) |
| 一條 XIC 有幾個洗脫事件？訊號怎麼算、峰怎麼切、怎麼過資格？ | [signal-processing.md](signal-processing.md) |
| CID-NL 候選與電荷怎麼篩、Easy-IC / Blank / Delta Mass 規則？ | [discovery.md](discovery.md) |
| 逐針 RT 校正與早期未平衡修正如何影響對齊？ | [RT 校正](rt-calibration.md) |
| 一般校正後為何仍會漂移？如何區分批次慢變與逐針位移？ | [RT 漂移模型：85 針案例與演算法](rt-drift.md) |
| 跨樣本怎麼連結成 band、跨缺口合併、拆併與 Backfill 回填？ | [alignment.md](alignment.md) |
| Targeted 怎麼選峰、paired-ISTD 何時確認／判 ND、Workbook 規則？ | [targeted.md](targeted.md) |
| 誰有權寫出數值（Writer Authority）、no-write 代碼、Matrix 與整理規則？ | [quant-matrix.md](quant-matrix.md) |
| Sample Metadata/QC、Workbench/Inspector 唯讀邊界、DDA 排除清單？ | [inputs-and-review.md](inputs-and-review.md) |

## 全域不變原則（全目錄適用，各頁不重複贅述）

1. **管線分離與方法定位**：比照 LC-MS 社群主流架構（XCMS / MZmine / asari / CAMERA），Discovery、Alignment、Backfill 與 Matrix 輸出各自獨立；**候選命中 ≠ 跨樣本特徵 ≠ 已鑑定化合物 ≠ 可發布數值**。
2. **缺失不等於零或不存在**：技術失敗、未搜尋、無 MS2 或截斷訊號一律保留明確狀態，絕不轉寫為 `0` 或「化學不存在」。
3. **門檻是運作策略，非校準機率**：除另有說明外，各項容差與門檻（RT、m/z、SNR、形狀、同化合物比值）皆為依實驗批次建立的產品策略，不是校準後的 LOD/LOQ 或誤報率。
4. **程式碼與測試為可執行契約**：精確常數、欄位、錯誤碼以程式碼與測試為準；本目錄記錄設計骨架、規則邊界、理由與限制。公開輸出或預設值變更須遵循[產品驗證契約](../agent/product-validation-contract.md)與 [Writer Authority](quant-matrix.md#writer-authority)。
5. **只寫現行行為**：歷史沿革、過渡設計與一次性實驗紀錄留在 Git、PR 與[診斷帳本](../agent/diagnostic-ledger.md)。
