# Architecture

Code organization: who owns what, which way dependencies point and how a run
executes. Product behavior is in [`docs/product/`](../product/README.md); exact
exports, schemas and construction rules are in source and executable checks.

先把 XIC 理解成一套「從量測證據得到樣本格值，再交付結果」的系統。
Targeted 用已知 target 約束搜尋並輸出固定列；Untargeted 找一般候選並輸出
feature-by-sample Matrix。兩者共用科學判斷，但保留不同搜尋政策及 writer。

```mermaid
flowchart TD
    T["Targeted 擷取"] --> C["共用核心：峰證據、分組、Backfill 與 cell decision"]
    D["Untargeted CID-NL Discovery"] --> C
    C -->|逐 target 量測| R["Targeted 批次報告：決定報值與檢出"]
    C -->|各組的樣本格值| M["Untargeted Matrix 投影"]
    R --> X["發布 Targeted XLSX"]
    M --> U["發布 Matrix 與 Alignment 產物"]
    X --> I["Inspector：唯讀檢閱"]
    U --> I
```

圖中是產生定量表格的兩條路徑。Delta Mass 與 CID-NL dR composite
交付診斷結果，不走 Matrix 分支。各步驟的程式入口見[責任分工](module-ownership.md)。

Targeted and Untargeted are applications of one evidence lifecycle. Targeted
adds target-list search and fixed-row delivery; Untargeted adds general
discovery, grouping and Matrix delivery. Separate entry points and writers do
not justify duplicate capture, peak identity, cross-sample, revisit or
cell-decision owners. The scientific lifecycle is in the
[Domain Glossary](../product/domain-glossary.md#product-shape),
[`alignment.md`](../product/alignment.md) and
[`backfill.md`](../product/backfill.md).

## Topics

| Question | Read |
| --- | --- |
| Which concepts exist, and what does a change to a fact's producer, format or identity check? | [Core model](core-model.md) |
| Which package or module owns a behavior? | [Module ownership](module-ownership.md) |
| Which imports are allowed, and which checks enforce them? | [Dependency direction](dependency-direction.md) |
| How is work scheduled, parallelized and timed? | [Runtime execution](runtime-execution.md) |
| Who can write a value? | [Writer Authority](../product/decision-policy.md#writer-authority) |
| What is a public contract? | [Public Contracts](../agent/product-validation-contract.md#public-contracts) |
| How are modules named, and where do files go? | [Project layout](../project-layout.md#module-naming) |
| Where does diagnostic code live? | [Diagnostic Boundaries](../agent/script-tool-lifecycle.md#diagnostic-boundaries) |
| 只想理解分析概念 | [人讀版核心導覽](../development/core-modules-explainer.html) |

## Entry Points And Handoffs

安裝後的命令由 [`pyproject.toml`](../../pyproject.toml) 的 `project.scripts` 宣告。

| 要追的行為 | 從哪裡讀 |
| --- | --- |
| HTML 工作區啟動、工作與檢閱 | [`xic_workbench/cli.py`](../../xic_workbench/cli.py)、[`xic_workbench/server.py`](../../xic_workbench/server.py) |
| Targeted 分析與交付 | [`xic_workbench/targeted.py`](../../xic_workbench/targeted.py)、[`scripts/run_extraction.py`](../../scripts/run_extraction.py) → [`applications/targeted/application.py`](../../xic_extractor/applications/targeted/application.py) |
| Discovery 候選產生 | [`scripts/run_discovery.py`](../../scripts/run_discovery.py) → [`discovery/pipeline.py`](../../xic_extractor/discovery/pipeline.py) |
| Untargeted 完整方法流程 | Workbench 的 [`jobs.py`](../../xic_workbench/jobs.py) → [`applications/untargeted/full_analysis.py`](../../xic_extractor/applications/untargeted/full_analysis.py)；非 UI caller 直接使用相同 request 與 runner |
| 從既有 Discovery 開始的 Alignment 與 Matrix | [`scripts/run_alignment.py`](../../scripts/run_alignment.py) 或完整 CID-NL application → [`applications/untargeted/application.py`](../../xic_extractor/applications/untargeted/application.py) |
| 完成 Matrix 後的矩陣整理 | [`xic_workbench/matrix_curation.py`](../../xic_workbench/matrix_curation.py)、[`scripts/run_matrix_curation.py`](../../scripts/run_matrix_curation.py) → [`matrix_curation/export.py`](../../xic_extractor/matrix_curation/export.py)；只判定來源能否整理時讀 [`matrix_curation/source.py`](../../xic_extractor/matrix_curation/source.py) |
| 完成證據的只讀檢閱 | Workbench 的 [`workspace.py`](../../xic_workbench/workspace.py) → [`xic_inspector/api.py`](../../xic_inspector/api.py) |

檔案層級的 owner 以現行 source 為準：用 CBM 查 callers 與 consumers，再讀
module docstring。Package 名稱不是分層證明：`alignment/` 同時含科學與外層
adapter；通過 `pyproject.toml` 的 `[tool.importlinter]` 不代表所有 I/O 已隔離。
