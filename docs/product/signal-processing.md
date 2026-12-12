# Signal Processing

本頁定義 MS1 標準訊號、物理峰資格、邊界切分與面積計算的科學規則。參數數值與錯誤碼以程式碼與測試為準；Targeted 層的選峰與計數規則見 [Targeted](targeted.md)。

```mermaid
flowchart LR
    RAW["原始 MS1 Trace"] --> SIG["Canonical Signal<br/>max(0, Gaussian(raw) − AsLS(raw))"]
    SIG --> QUAL["峰資格審查<br/>原始採樣支撐 + 3 點差分雜訊對比"]
    QUAL --> ENV["邊界與 Envelope<br/>可分離谷底才切開；觸邊則無數值"]
    ENV --> AREA["Height（原始） / Area（扣基線）"]
```

## Canonical Signal

邊界偵測、面積、強度、掃描點支撐與相對形狀比較共用同一條正值訊號，避免下游各自前處理產生分歧：

$$\text{canonical} = \max\bigl(0,\ \text{Gaussian}(\text{raw}) - \text{AsLS}(\text{raw})\bigr)$$

- **計算順序不可互換**：`Gaussian(raw)` 與 `AsLS(raw)` 分別作用在原始訊號上再相減截斷；因 AsLS 非線性，交換順序會改變結果。公式與參數屬於 profile 身份，調整需另立 profile 版本與實測證據。
- **RT 加權基線**：AsLS 平滑懲罰依 retention time 距離而非 scan index，避免掃描密度變化讓基線貼著寬峰上浮。
- **截斷負基線**：外推的負背景不得製造假正值訊號。
- **原始強度只作輸入與稽核**：`Area` 與 Matrix/Workbook 數值永遠採用 morphology 面積，絕不以 raw area 作為 fallback；無 morphology 面積即不輸出數值。**Height** 則報告未扣基線強度。

## 峰資格審查（Peak Qualification）

Gaussian 平滑不能無中生有，一般候選峰需同時滿足：

1. **峰頂附近有原始採樣支撐**（非純平滑外推）。
2. **相對已接受邊界的隆起高度超過局部原始雜訊**：雜訊以正規化三點差分（Brown & Levine 2007 差分法）估計，避免寬平滑器把鄰近已分離峰誤當雜訊；MAD 彙總與倍數為產品門檻，非校準後的假陽性率。

特殊情境：
- **近偵測極限截斷訊號（censored cluster）**：因零值截斷破壞連續形狀，改以命中密度富集度判定，不對截斷強度做插補。
- **不設全域相對高度門檻**：不以整個 envelope 或視窗最高峰的比例過濾，避免遠處強峰在分群前抹掉局部弱峰。
- **已知參考 ISTD**：定位採用專屬 contour 策略（見 [Targeted](targeted.md)），不放寬 Discovery、Backfill 或非 ISTD 資格。

## 邊界、Envelope 與可分離谷底

- **觸及擷取邊界即無法定量**：選中區間碰到原始 trace 邊界時缺少完整邊界語境，不輸出面積（Discovery 可透過有界重新擷取補救）。各 adapter 與 writer 不得自行補齊側翼或展寬邊界。
- **單針形狀不能鑑定化合物**：沒有可分離谷底的肩峰不另行定量；谷底兩側若能各自量測，Untargeted 依[跨針成列證據](alignment.md#step-3跨針拆併與形狀篩選)決定是否各自出列。Targeted 面積可能包含未分離鄰峰。
- **可分離谷底（Separable Valley）**：只在「谷底兩側各自構成獨立尺度的峰」且非單點 dropout 時切分，結果只取決於原始掃描值，與峰 ID 或輸入順序無關。弱同位素或低訊號雙峰若谷底不深於雜訊，保守維持單一 envelope。單針未切開的相連兩峰，Untargeted Backfill 可依跨針預測位置再切一次（見 [定位切谷](alignment.md#預測位置與搜尋規則)）。在原始掃描谷底切出的峰葉（可分離谷底或定位切谷）兩端改讀原始掃描，對比度由谷底規則判定，不再用平滑訊號重算：平滑會把谷底抬向相連的峰頂。

## 雜訊、SNR 與方法變更邊界

- **短尺度雜訊估計**：假設原始掃描雜訊近似獨立常態；低 SNR 提示本身不清空、不歸零、也不授權 Matrix 數值（Targeted 需結合缺點與破碎度才判 `not_quantifiable`，見 [Targeted](targeted.md#targeted-quantitative-support)）。
- **物理層不跨界決策**：物理峰模組只回答單階段給定的峰問題，不選擇假說、不改寫分群、不以最近 apex/高度/面積強行解歧義。
- **修改訊號處理時的比較原則**：
  - 9 點預設視窗對掃描速率敏感；不規則 RT 網格下，固定點數 Gaussian 不保證嚴格保留梯形面積。
  - 比較新舊方法時需拆開檢查 trace 成員、邊界、基線與面積；不同積分器的面積差異屬可接受差異，不靠第二套計算湊 parity。

## 已知限制

- 極短峰的三點差分雜訊估計可能混入峰曲率，導致保守漏檢（false negative）。
- 掃描 dropout 可能壓掉較弱側峰的種子，使原本已分離的雙峰併為單一 envelope。
- 相關雜訊與截斷訊號仍超出短尺度雜訊估計的假設範圍。
