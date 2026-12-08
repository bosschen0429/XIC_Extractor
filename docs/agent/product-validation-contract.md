# Product Validation Contract

本頁定義就緒宣稱、公開契約與 Expected-Diff 紀律。一般不改輸出數值或契約的回歸修改無需查本頁；凡涉及**科學決策、公開輸出、選峰／面積／計數、Matrix 身份或寫入權**時適用。科學規則本身見 [docs/product/](../product/README.md)。

## Evidence Labels {#evidence-labels}

每個標籤只描述該次驗證已建立的事實，本身不授予寫入權（唯一寫入權見 [Writer Authority](../product/quant-matrix.md#writer-authority)）：

| 標籤 | 意義 |
| --- | --- |
| `diagnostic_only` | 僅量測或檢驗，未改變任何產品行為 |
| `exact_safe` | 效能或資源調整，已比對產品輸出完全一致 |
| `expected_diff` | 經審閱、有意且有界的產品輸出變更 |
| `production_ready` | 在宣告範圍內完成上線驗證 |
| `inconclusive` | 證據不足以支持更強宣稱 |

- 測試綠燈、候選表、sidecar、診斷報告皆不等於 `production_ready` 或寫入授權。

## Public Contracts {#public-contracts}

宣告於 `[project.scripts]` 或受產品／下游契約綁定的介面皆屬公開契約（僅位於 `scripts/` 或可匯入不算公開）：

- 公開 CLI 指令、設定鍵與預設值
- TSV/CSV schema、Workbook 工作表／順序／隱藏狀態／欄位
- HTML 報告命名與執行 metadata 鍵
- 持久化識別字、Matrix 列／儲存格身份
- 選中峰、面積、數值、計數偵測與跨 repo 交付契約

變更公開契約前須明列受影響 consumer、可觀測差異與回退方式。

## Expected-Diff Contract {#expected-diff-contract}

凡可能改動選峰、計數、Matrix 身份、公開 schema、CLI/設定/HTML 或 writer 行為的變更，PR body 必須載明：

1. **會變什麼**：具體到受影響的輸出檔、列、Target 或樣本。
2. **什麼不可變**：受保護的回歸邊界。
3. **驗證方式**：分開列出合成測試與真實資料（依對應方法與 lane 選取，CID-NL 8RAW/85RAW 非 Pt/HCD/Delta Mass 的通用門檻）。
4. **回退方式與殘餘風險**。

- 缺少 expected-diff 或無法回退的數值變更不得合併。
- 當人工 EIC/MS2 檢閱與診斷標籤矛盾時，修正共用規則並補回歸測試，不寫單樣本／單目標特例。
- 跨階段交互變更須在合併後的 head 上取得證據；「能解釋差異」不等於「已接受取捨」，重大損失須綁定明確裁決。
