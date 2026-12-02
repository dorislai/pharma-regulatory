# CLAUDE.md

給在這個專案資料夾裡工作的 Claude 的說明。

## 這個專案是什麼

`pharma-regulatory` 是一個法規查詢 MCP server（名稱 `pharma-reg`）：用固定程式把官方公開的製藥法規抓進本機資料庫，
每一筆回傳都帶條號、版本日期、來源網址與擷取時間。專案根目錄的 `.mcp.json` 會讓 Claude Code 在這個資料夾裡提供這個 server。

## 規則：法規條文只能透過本專案的工具取得

在這個專案裡回答法規內容，或拿文件比對法規時：

- 條文只能來自本專案 MCP server（`pharma-reg`）的工具回傳。
- 不要憑記憶引用或補充條文，不要用網路搜尋，也不要用其他與法規有關的技能、外掛或工具。
- 本專案的工具查不到的，就說查不到。
- `get_clause` 回傳的 `text` 是來源原文逐字照錄，包含來源自己的拼字：照樣引用，不要更正，也不要因此懷疑工具。
- 要比對文件時，先呼叫 `get_comparison_procedure`（或使用 MCP prompt `compare_document`），然後照程序一步一步做。
  程序的全文也在 `docs/comparison-procedure.md`。

## 開發這個專案時

```bash
uv sync                                  # 安裝
uv run pytest                            # 單元測試（不連網路）
uv run python scripts/smoke_test.py      # 端到端冒煙測試（連真實來源）
uv run python scripts/verify_examples.py # 核對範例對照表裡的引述
uv run pharma-reg-web                    # 在這台電腦上開測試頁面（只綁 127.0.0.1，預設只有假大腦）
uv run pharma-reg-web --hosted           # 在這台電腦上預覽線上示範模式（和放上網的是同一支程式）
```

要守住的設計原則：

- 抓取、解析與核對全部是固定程式；`src/pharma_reg_mcp/` 裡不可以呼叫任何語言模型。語言模型只出現在比對流程（`src/pharma_reg_compare/`）的兩個步驟：判斷送審機構、逐項判定。
- 不可以執行會產生費用的指令（例如 `pharma-reg-compare --brain anthropic`），除非使用者本人明確要求；測試與示範一律用 `--brain fake`。
- 啟動測試頁面時不要加 `--allow-real-brain`，除非使用者本人明確要求。頁面上改過的設定存在 `pipeline.local.toml`（不進版本庫），不要改內建的 `pipeline.toml` 來代替。
- `src/pharma_reg_web/` 只做網頁這一層：比對一律呼叫 `pharma_reg_compare` 的流程，設定的檢查一律走 `parse_settings`，不要在這裡複製流程或檢查規則。
- 線上示範模式（`src/pharma_reg_web/hosted.py`、根目錄的 `asgi.py`）是公開的：只有假大腦、伺服器不寫任何檔、不印出任何請求的內容、不載入真大腦的接線。這四件事都有測試守著，不要為了方便繞過。兩種模式共用的東西放 `common.py`；`hosted.py` 不可以匯入 `app.py`、`runs.py` 或 `brain_langchain.py`。
- 不要自己部署，也不要安裝或登入任何部署平台的工具；部署由使用者本人在平台上操作。
- 資料庫只能新增，不可修改或刪除既有的版本紀錄。
- `data/` 是每日排程寫入的法規快照：只增不減，不要手動編輯裡面的 JSON；要更新就照「先 `--import`、再同步、再 `--export`」的順序。
- `data/` 約 32 MB、280 個條文檔：不要整個資料夾讀進來；先看 `data/index.json`，再開需要的那個檔。
- 21 CFR 收錄整個 Title 21。`sync_source` 不帶參數會同步整個 Title（第一次約一分鐘）；列目錄與本機搜尋不帶 `scope` 時只看 Part 11、210、211。
- 台灣法規的附件、21 CFR 的附錄與圖片沒有收錄；回答時照實說查不到，不要補。
- 哪些範圍有變更才開 Issue，由 `src/pharma_reg_mcp/watchlist.toml` 決定；「連不上」與「把關擋下」的通知不看它。
- 線上示範一次最多比對 400 條（`hosted.py` 的 `MAX_CLAUSES`），有測試守著，不要為了方便調掉。
- 每個工具的回傳都要帶出處；查不到就回報查不到；連不上來源就回報無法確認是否最新。
- 只使用公開的法規資料。不要把密鑰、本機的絕對路徑或任何非公開的資訊寫進專案。
- `src/pharma_reg_mcp/comparison_procedure.md` 與 `docs/comparison-procedure.md` 必須是同一份文字（有測試檢查）。
