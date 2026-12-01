#!/usr/bin/env bash
# 開一個「只載入本專案」的 Claude Code 對話，用來測試文件比對。
#
# 這個對話裡只有：
#   - 本專案的法規查詢工具（MCP server：pharma-reg）
#   - 一個內建工具 Read（用來讀你要比對的文件）
# 不會載入：你個人設定裡的技能、外掛、其他 MCP server、各層資料夾的 CLAUDE.md，
# 也沒有網路搜尋與執行指令的工具。這樣比對結果只可能來自本專案。
#
# 用法（在任何位置都可以執行）：
#   bash scripts/isolated-session.sh
#
# 各個選項的作用：
#   --strict-mcp-config --mcp-config '…'  只使用這裡指定的 MCP server，忽略其他所有 MCP 設定
#   --setting-sources ""                  不載入使用者、專案、本機任何一層的設定與 CLAUDE.md
#   --disable-slash-commands              停用技能與自訂指令（本專案的 MCP prompt 仍然可用）
#   --tools Read                          內建工具只留 Read
#   --allowedTools mcp__pharma-reg        本專案的工具不必逐一按允許
set -euo pipefail

cd "$(dirname "$0")/.."

exec claude \
  --strict-mcp-config \
  --mcp-config '{"mcpServers":{"pharma-reg":{"command":"uv","args":["run","pharma-reg-mcp"]}}}' \
  --setting-sources "" \
  --disable-slash-commands \
  --tools Read \
  --allowedTools mcp__pharma-reg \
  "$@"
