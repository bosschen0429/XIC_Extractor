# Targeted

Targeted 以精確的 target list 約束共用的科學管線（[Discovery](discovery.md) → [Alignment](alignment.md) → Backfill → Cell Decision），為每個設定的 Target 保留固定一列輸出，並於批次量測完成後決定「報告什麼數值」與「是否計入偵測（Counted Detection）」。操作與欄位說明見 [Targeted 指南](../user/targeted.md)。

```mermaid
flowchart LR
    TL["Target List<br/>（參考 RT 前後各 3 分鐘找峰）"] --> SEL["候選選峰<br/>僅採個別歸屬且有紀錄母離子的 CID-NL"]
    SEL --> CD["Cell Decision<br/>數值或 no-write（含不足以定量）"]
    CD --> REP["Targeted Batch Report<br/>套用 paired-ISTD 確認／排除 → 決定計數"]
    REP --> XLSX["Targeted Workbook (.xlsx)<br/>唯讀呈現 + 隱藏診斷事件表"]
```

## 選峰與量測規則

- **共用核心，獨立決策**：Targeted 沿用共用擷取、分群、Backfill 與 cell decision，不另建第二套核心。但「量測到數值」不等於「報告或計數」：批次內所有 Target 與其配對 ISTD 量測完畢後，由 Targeted 報告決定輸出與計數，且絕不回頭重選峰或重積分。
- **所有 Target、所有樣本**：每個設定的 Target 皆對所有選定分析樣本評估；檔名不篩選 Target 或配對面積參考，Untargeted NL 選項也不限制清單。
- **只在參考 RT 前後各 3 分鐘內找峰**：ISTD 的參考 RT 是預期 RT（expected RT），分析物再加上本樣本的 ISTD 偏移（見下方「逐樣本 RT 參考」）；視窗不超出擷取起訖，範圍外的峰不會成為候選。Delta Mass 伴隨離子在同一段 RT 內找峰，需要比對峰形或背景時再讀候選峰附近的曲線；Targeted Backfill 只比對這段已取得的候選，不另讀 RAW。[檢閱](inputs-and-review.md#workbench-review)可看全擷取曲線，但不重選峰。
- **預期 RT 是先驗，不是接受門檻**：它決定去哪裡找，不證明找到的峰就是目標；範圍內沒有通用的固定 RT 接受門檻。
- **僅採個別歸屬、已紀錄母離子的 CID-NL 排序**：`product + loss` 推算僅代表質量與隔離窗相容，無法證明哪個共隔離離子碎裂，故不參與 Targeted 選峰或鑑定。無 MS2 與 MS2 無合格支持皆屬未確認，兩者互不優先。
- **保留所有候選**：所有擷取候選、方法產物與被拒解讀皆保留曲線與評估結果供檢閱；弱但具參考支持的峰體保留於強鄰峰旁，避免豐度篩選變成身份否決。
- **ISTD 比對完整峰體**：不以固定 RT 門檻或最近峰頂決定 ISTD，避免微弱殘留取代標準品，同時容許真實漂移。
- **逐樣本 RT 參考**：可信的配對 ISTD 把「該樣本的實測偏移」連同設定的 analyte–ISTD 差值轉移給分析物；外部 RT 先驗檔或其他樣本不能取代本樣本缺少的身份支持。跨樣本位移不重複加計為對稱容差。
- **共區域衝突**：不同 Target 只能共享同一離子區時，雙方皆保留暫定數值與關聯原因，不各自獨立計入偵測。

## Paired-ISTD 身份確認與排除 {#paired-istd-identity}

同位素標記 ISTD 與分析物共沖提，因此已計數（counted）的配對 ISTD 同時具備**確認**與**排除**效力：

| 情境 | Targeted 報告結果 | 說明 |
| --- | --- | --- |
| **配對 ISTD 已計數，分析物峰位於配對位置** | 可計入偵測（標記 `paired_istd_identity`） | 不強制要求分析物自身 NL；若缺少 NL 或形態有疑慮，仍保留為疑點。 |
| **配對 ISTD 已計數，分析物峰偏離配對位置** | **`RT = ND`、`Area = ND`、`Counted Detection = FALSE`** | 即使分析物自身有 NL 證據也必須扣留，不靜默改選他峰；實測 RT 與面積僅留於診斷事件。 |
| **配對 ISTD 未計數或缺失** | 不觸發排除 | 依分析物自身證據決定；互相矛盾的計數峰不得用來「校正消掉」自身錯位。 |

- **計數底線**：計數必須有正 MS1 峰（有限 RT、正面積）；未見正峰絕不推論計數。設定的 ISTD 若出現合理 dropout 可計為 `detected_flagged`；分析物缺 MS2 或 NL 未過則須仰賴配對 ISTD。

## 不足以定量（`not_quantifiable`） {#targeted-quantitative-support}

僅適用於 Target cell decision。當以下**三項同時成立**時，即使有實測積分也不輸出數值：

1. 訊號品質回報低 S/N。
2. 選中原始 XIC 掃描點中，非零點不足一半。
3. 沒有任何連續區段包含至少一半的非零點。

- 單獨低 S/N、外圍稀疏側翼或缺少品質中繼資料皆不觸發；NL 或 ISTD 身份不能覆寫不足的 MS1 支撐。
- Writer 將其呈現為**空白數值格 + `不足以定量` 標籤**（非 0、非 ND），且不以診斷積分代填；原始積分、trace 與方法證據完整保留。

## Targeted Workbook（`.xlsx`）契約

Targeted XLSX 是單次執行的唯一交付成品，同時作為人類閱讀文件與 Workbench/工具的讀回紀錄。

- **閱讀順序依少數結果優先**：同一 Target 內，極少數計數可能是誤峰、極少數未計數可能是漏峰；所有樣本一致的結果屬批次事實。
- **標籤規則**：使用固定事實標籤（不寫長句），由所在欄位決定角色；細部數值留在隱藏的 `診斷事件` 工作表供追查選峰理由。缺少 NL 但在他處取得身份時，缺 NL 留在疑點欄，僅在決定結果時才進 `依據`。
- **數值呈現**：`面積` 欄忠實投影所有已存 Area（含 0、ND、空白），獨立於計數狀態；數字保持數值型別、ND 保持文字，使 Excel `AVERAGE` 與比值自動跳過 ND。
- **表格與讀回契約**：
  - 程式讀回綁定**欄位名稱**，不綁欄序或版面標籤；人類工作表調整版面不得改變已存數值與決策。
  - 單格單值、不合併儲存格、每表單一標題列、無圖表與裝飾色塊；使用原生 Excel Table（不可在同一範圍重疊工作表自動篩選，否則桌面版 Excel 會觸發修復並移除 Table）。
- **執行凍結**：送出分析時即凍結設定、Target 清單與注射順序，事後編輯方法不影響排隊或執行中的工作。Workbook 不保存 RAW 位元組，也不構成可重跑的執行收據。

## 已知限制

- XIC 視窗僅提供有界質量支撐，不等於實測 centroid 或零質量誤差；`No target-matched MS2 in peak` 描述的是採集機會，不是化學不存在。
- 缺少足夠 RT 校正時，可量測候選維持暫定並回報 RT 合理性未建立。
