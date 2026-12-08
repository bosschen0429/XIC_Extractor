# Architecture

本目錄說明程式碼組織：誰負責什麼、依賴指向哪裡、以及分析如何在執行期排程。科學與產品規則見 [docs/product/](../product/README.md)；精確匯出、schema 與建構規則以原始碼與檢查腳本為準。

XIC 是一套「從量測證據得到樣本格值，再交付結果」的單一管線系統：Targeted 以已知 target list 約束搜尋並輸出固定列，Untargeted 搜尋一般候選並輸出 feature-by-sample Matrix；兩者共用科學核心，但各自保留搜尋策略與 writer。

```mermaid
flowchart TD
    T["Targeted 擷取"] --> C["共用核心：峰證據、分群、Backfill 與 Cell Decision"]
    D["Untargeted CID-NL Discovery"] --> C
    C -->|逐 Target 量測| R["Targeted 批次報告：決定報值與計數"]
    C -->|各組的樣本格值| M["Untargeted Matrix 投影"]
    R --> X["發布 Targeted XLSX"]
    M --> U["發布 Matrix 與 Alignment 產物"]
    X --> I["Inspector：唯讀檢閱"]
    U --> I
```

> Delta Mass 與 CID-NL dR composite 只交付診斷結果，不走 Matrix 分支。生命週期定義見 [Domain Glossary](../product/domain-glossary.md#product-shape) 與 [Alignment & Backfill](../product/alignment.md)。

## 主題導覽

| 你想查的問題 | 負責文件 |
| --- | --- |
| 核心概念有哪些？改動 producer、格式或身份時要檢查什麼？ | [Core Model](core-model.md) |
| 哪個 package 或模組負責哪項行為？ | [Module Ownership](module-ownership.md) |
| 哪些 import 被允許、哪些檢查強制執行？ | [Dependency Direction](dependency-direction.md) |
| 多工、分區、取消與計時怎麼排程？ | [Runtime Execution](runtime-execution.md) |
| 誰有權寫出最終數值？ | [Writer Authority](../product/quant-matrix.md#writer-authority) |
| 公開契約與診斷工具邊界？ | [Public Contracts](../agent/product-validation-contract.md#public-contracts) · [Diagnostic Boundaries](../agent/delivery.md#diagnostic-boundaries) |
| 模組命名與檔案放置？ | [Project Layout](../project-layout.md#module-naming) |
| 只想快速理解整體概念？ | [人讀版核心導覽](../development/core-modules-explainer.html) |

## 主要程式入口

安裝後的 CLI 指令宣告於 [`pyproject.toml`](../../pyproject.toml) 的 `project.scripts`。

| 要追的行為 | 程式入口 |
| --- | --- |
| HTML 工作區啟動、工作與檢閱 | [`xic_workbench/cli.py`](../../xic_workbench/cli.py)、[`xic_workbench/server.py`](../../xic_workbench/server.py) |
| Targeted 分析與交付 | [`xic_workbench/targeted.py`](../../xic_workbench/targeted.py)、[`scripts/run_extraction.py`](../../scripts/run_extraction.py) → [`applications/targeted/application.py`](../../xic_extractor/applications/targeted/application.py) |
| Discovery 候選產生 | [`scripts/run_discovery.py`](../../scripts/run_discovery.py) → [`discovery/pipeline.py`](../../xic_extractor/discovery/pipeline.py) |
| Untargeted 完整方法流程 | [`xic_workbench/jobs.py`](../../xic_workbench/jobs.py) → [`applications/untargeted/full_analysis.py`](../../xic_extractor/applications/untargeted/full_analysis.py)（非 UI caller 共用同一 request 與 runner） |
| 從既有 Discovery 跑 Alignment 與 Matrix | [`scripts/run_alignment.py`](../../scripts/run_alignment.py) → [`applications/untargeted/application.py`](../../xic_extractor/applications/untargeted/application.py) |
| Matrix Curation（矩陣整理） | [`xic_workbench/matrix_curation.py`](../../xic_workbench/matrix_curation.py)、[`scripts/run_matrix_curation.py`](../../scripts/run_matrix_curation.py) → [`matrix_curation/export.py`](../../xic_extractor/matrix_curation/export.py)（資格判定見 [`matrix_curation/source.py`](../../xic_extractor/matrix_curation/source.py)） |
| 已完成證據的唯讀檢閱 | [`xic_workbench/workspace.py`](../../xic_workbench/workspace.py) → [`xic_inspector/api.py`](../../xic_inspector/api.py) |

> 檔案層級 owner 以現行原始碼為準：先用 CBM 查 callers/consumers，再讀 module docstring。Package 名稱不等於分層證明（例如 `alignment/` 同時含科學與外層 adapter）。
