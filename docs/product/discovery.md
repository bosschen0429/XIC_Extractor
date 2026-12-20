# Discovery

Discovery 回答「單一樣本裡哪些訊號值得進入後續分析」。不同 provider 依各自方法產生樣本內候選與證據，透過統一契約交給 [Alignment](alignment.md)，使下游不因 provider 分叉。Discovery 本身不發布最終數值（見 [Writer Authority](quant-matrix.md#writer-authority)）。操作與輸出見 [Untargeted 指南](../user/untargeted.md)。

```mermaid
flowchart LR
    PRE["Presets + Easy-IC 質量還原"] --> QUERY["RAW 查詢<br/>(scan filter / mass & RT window)"]
    QUERY --> CID["CID-NL<br/>MS1 實體峰 + MS2 NL 附著 + 電荷篩選"]
    QUERY --> DM["Delta Mass / Pt<br/>MS1 質量差與共沖提（diagnostic_only）"]
    CID --> BLK["選用：Blank 資格過濾<br/>（預設關閉）"]
    BLK --> ALIGN["送入 Alignment"]
```

## CID-NL 候選與支持關係

### 1. 離子、峰與事件分層

| 層級 | 定義與核心規則 |
| --- | --- |
| **Discovery ion** | 單樣本中依 MS1 實測離子（`xic_mz`）歸組的 NL 事件，不依 tag、product 或 RT 歸組。因相鄰 XIC 視窗重疊，以**完全相同的強度序列**辨識同一離子，而非質量接近度（避免把相距 ~25 ppm 的 ¹³C 與 ¹⁵N 混為一談）。 |
| **Discovery peak** | 該離子 XIC 上經谷底切分的單一實體 MS1 峰（`peak_id`、`peak_mz`、`status`）。多個 NL 事件落於同峰時共用同一面積，不互相競爭；共享一張 MS2 不代表兩個離子的峰是重複峰。 |
| **Discovery event** | 單一嚴格 NL 事件（MS2 scan、tag、product）。僅定位並提供方法證據。 |

- **只有通過資格的峰（admitted peak）能進入 Alignment**、決定查詢中心、產生 method subject 或授權 Backfill；被拒絕的峰不會被 Backfill 復活（Backfill 只能在其他樣本為已成立群組另找 MS1 觀測）。
- 肩峰本身不構成獨立峰；平台與拖尾由跨針[形狀一致性](alignment.md#step-3跨針拆併與形狀篩選)整列排除。

### 2. 精確質量與母離子電荷

- **精確質量重讀**：ddMS2 解析度僅為 MS1 的四分之一，因此推算母離子（inferred precursor）會在峰頂重讀 MS1 並以量測視窗中心為 `peak_mz`。已選定母離子（selected precursor）則保留選定 m/z，避免在共沖提鄰離子上誤跳。
- **僅保留單電荷母離子**：CID-NL 規則假設單電荷，多電荷峰（無論 selected 或 inferred）一律不進入 Alignment：
  - **規則**：峰頂多數掃描點在 +¹³C/2 或 +¹³C/3（10 ppm 內，容許未解析精細結構偏移）出現 ≥ 10% 強度同位素，或本身位於更強離子的 +¹³C/2、+¹³C/3 位置，皆判為多電荷並攔截（HOLD）。
  - **邊界**：下方離子若更弱則保留本峰（避免強單電荷離子被微弱雙電荷鄰離子誤殺）；同位素只在單一峰頂掃描出現時維持未定並保留。真正帶該中性丟失的雙電荷化合物會一併被排除。

### 3. MS2 附著與支持證據

- **統一附著規則**：所有母離子來源共用同一套 MS2 → MS1 實體峰附著規則。RT 容忍邊際涵蓋 DDA 觸發於峰腳或拖尾，但絕不跨越另一個已量測峰去附著。
- **重複掃描算一次事件**：同峰內多次嚴格掃描算單一色層事件，不是多個獨立投票；落在共享端點或重疊區的事件只支持整個相連集合，不單獨指派給其中一峰。
- **推算母離子與誤差**：`product + loss` 推算出的母離子不提供獨立量測（loss 誤差為 null 而非 0），也不直接給予嚴格關聯或偵測計數；母 MS1 驗證僅為方法支持。AND 複合條件要求每個 loss 都落於同一樣本的同一實體峰上。
- **DDA 範圍限制**：本系統針對 DDA/ddMS2 設計，不含 DIA 契約。技術失敗絕不轉為 `REJECT`；未搜尋或未觸發 MS2 不構成負面證據。

## RAW 證據即查詢（RAW Evidence Is a Query）

任何以 RAW 為據的結論都對應一次可重現查詢，必須保留其 scan filter、trace 類型（XIC / TIC / base-peak / NL / product-ion）、質量視窗、RT 視窗、擷取後端與處理階段（raw / smoothed / boundary / quantitation）。

- 只有查詢條件已知且一致時，兩條 trace 才可比較；不主張與廠商積分器（ICIS、Avalon、Genesis）等價。
- **XIC 中的零值不等於離子不存在**：調整視窗或演算法前，應先檢查原始 centroid 串流、相鄰掃描與掃描模式。
- 人工檢閱與覆寫留在檢閱層，不改寫自動規則。

## Blank 資格過濾（預設關閉）

- 產生 blank library 不會自動啟用過濾；啟用前須經對應方法的驗證。過濾只影響資格，不改峰邊界、峰頂或面積。
- Blank library 不存 RT 也不審形狀。短梯度溶劑空白（如 15 分鐘）僅供診斷參考，不得線性縮放 RT 套用到長梯度（如 60 分鐘）作為硬排除。
- 儀器採集排除清單（見 [DDA 排除清單](inputs-and-review.md#dda-exclusion-list)）與軟體空白過濾是兩回事：關閉軟體過濾無法還原未採集的光譜。

## Delta Mass 與 Pt Presets（`diagnostic_only`）

- **定位**：在樣本內尋找符合預設質量差、共沖提與（在鑑別位點上的）形狀相關的 MS1 峰組合。無內建化學知識，輸出皆標示 **`diagnostic_only`**，不進入 Alignment、Backfill、計數或 Matrix。
- **電荷**：位置的 `delta_da` 是中性質量差；方法的 `charges` 列出要搜尋的離子電荷（未設定時只搜尋 1+），電荷 z 的位置落在 base 上方 `delta_da / z` 的 m/z。每個候選記錄自己的電荷，同一組離子可能在不同電荷下各成立一個候選。Pt presets 搜尋 1+ 與 2+。
- **複合方法的中性丟失**：複合方法對每個候選回答「這組離子是否丟失方法指定的中性質量」，寫在候選的 `nl_status`。判讀只用同一個 RAW 的 MS2：電荷 z 的候選以「中性丟失 / z」的 m/z 位移比對，各位置只看自己峰範圍內的 MS2，回報的仍是中性丟失質量。MS2 記錄的前驅電荷若已知，必須等於候選的電荷；只讀取前驅可對應到候選位置的 MS2。這是候選的證據，不擋候選，也不讀寫 CID-NL Discovery；CID-NL 方法本身維持單電荷標準。
  - **各位置的回答**：`supported`（有支持）、`ambiguous`（峰歸屬不明）、`unresolved`（前驅未確認）、`no_match`（有 MS2 但沒看到）、`incomplete`（峰範圍內有 MS2 讀取失敗；失敗的 RT 不明時，同一段讀取範圍內的峰都算）、`no_spectrum`、`no_ms2`（峰範圍內沒有 MS2）、`no_peak_bounds`（該位置沒有偵測峰範圍）。
  - **候選的回答**：取各位置回答中依上列順序最前面的一個；候選檢閱讀取 XIC 時，依方法保存的中性丟失一併重讀 MS2，用同一套判讀。
- **強度比**：各位置對 base 的實測高度比必須落在方法設定的範圍內，超出即不成為候選；量不到比例的位置不因此被拒。比例兩側用同一種高度：兩個位置都是偵測到的特徵時用偵測高度；任一側由 RAW 補量時，兩側都用 RAW 曲線的未平滑峰頂（此時比例不等於表中兩個 `height` 相除）。Targeted 的伴隨離子仍只回報比例狀態。
- **峰寬**：Delta Mass 的 MS1 峰偵測不設峰寬上限，持續背景由各位置的共沖提與峰形相關排除。
- **證據邊界**：比例不預測缺失訊號，也不回頭補全孤立種子；偵測高度為平滑篩選高度而非面積；背景門檻為篩選條件而非校準後偵測極限。
- **Pt Presets**：屬試用版應用，先執行 Easy-IC 質量還原再建構特徵；豐度參考 NIST Pt 同位素組成，但比例範圍屬暫定規則，通過不等於 Pt 確認機率。
- **唯讀候選檢閱**：檢閱不改寫 Discovery 結論；檢閱時按檔名重讀 RAW 屬新診斷視圖（Inspector 本身不讀 RAW）；Pt 包絡以 base m/z 乘上候選電荷換算質量，擬合分數（Pt+C / Cl / S / 2S）越接近 1 僅代表擬合較近，不觸發門檻或狀態切換。

## Presets 與 Easy-IC 質量還原

- **Preset 只含方法意圖**：不含檔案路徑、worker 數或應用程式狀態；預設值與鍵名由內建 TOML 與程式碼擁有。標準 Alignment 只接受 CID-NL 路徑；Pt 與 Pt + CID-NL 複合方法走 Delta Mass 路徑。
- **RAW 質量還原（Easy-IC）**：CID-NL preset 預設還原 lock-mass 座標，下游直接吃修正後質量，不再二次校正。
  - **僅適用正離子模式**：其他極性維持廠商原質量。
  - **非絕對質量校準**：固定基準也會移動正常掃描間波動，且不消除背景離子原生偏差；inclusion list 設定點不變。
  - **重播依原執行結果**：各 RAW 校正結果隨執行保存，檢閱重播沿用保存值；有／無還原屬於不同科學結果。
- **驗證集原則**：8RAW 為 85RAW 組織世代的子集，共用同一 `dna_dr` preset，不另建專屬 preset。不同 Discovery 方法須各自以對應方法樣本驗證，CID-NL 測試集不作為其他方法的通用門檻。
