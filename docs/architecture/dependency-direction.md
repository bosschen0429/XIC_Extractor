# Dependency Direction

啟動敏感入口與輕量讀取器必須把重量級、分支專屬的依賴留在真正需要它的路徑內：匯入共用模型或讀取已完成證據，不得連帶載入科學計算或 RAW/DLL 程式碼。延遲匯入（lazy import）不能用來繞過禁止依賴。

所有可機械化檢查的依賴邊由 `pyproject.toml` 的 `[tool.importlinter]` 與 `scripts/check_architecture_census.py` 強制把關（失敗時直接列出規則名與修法）。以下為靜態檢查涵蓋不到的設計原則：

- **`applications/` 是最外層組合層**：從設定到發布全程擁有一次執行；入口層傳遞 typed intent，不傳扁平執行參數。
- **`execution/` 與 `untargeted_execution/` 只做排程、儲存與清理**：執行期包裹科學計算，絕不改寫科學結果。
- **相容層只為真實外部 consumer 存在**；共用模型或 protocol 僅在避免循環依賴或 schema 漂移時建立。
- 任何 dependency ignore 皆屬過渡債，必須標明負責人與原因。
