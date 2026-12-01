#!/usr/bin/env bash
# 照「通知計畫」呼叫 gh：建立標籤、開 Issue、留言、關閉。
#
# 這支腳本不做任何判斷。要不要通知、通知什麼，都由 pharma-reg-notify 依固定規則決定並寫成計畫
# （規則與離線測試在 src/pharma_reg_mcp/notify.py）；這裡只是一行一行照著做。
#
# 用法：scripts/apply_notifications.sh <通知計畫所在的資料夾>
# 需要的環境變數（由每日排程提供）：
#   GH_TOKEN  這次執行的臨時憑證
#   GH_REPO   要開 Issue 的專案（owner/name）
#   ASSIGNEE  Issue 指派給誰（專案擁有者）；沒有設定就不指派
#
# 計畫檔 plan.tsv 一行一個動作，欄位用 Tab 分隔：
#   label    <標籤名稱>  <顏色>       <說明>
#   create   <標籤名稱>  <標題>       <內文檔名>
#   comment  <Issue 編號> <內文檔名>
#   close    <Issue 編號>
set -euo pipefail

plan_dir="${1:?請指定通知計畫所在的資料夾}"
plan="$plan_dir/plan.tsv"

if [ ! -s "$plan" ]; then
  echo "這次不需要通知。"
  exit 0
fi

while IFS=$'\t' read -r kind first second third; do
  case "$kind" in
    label)
      gh label create "$first" --force --color "$second" --description "$third" </dev/null
      ;;
    create)
      if [ -n "${ASSIGNEE:-}" ]; then
        # 指派失敗（例如擁有者是組織帳號，不能被指派）就改成不指派，通知本身不能因此漏掉
        gh issue create --title "$second" --body-file "$plan_dir/$third" --label "$first" --assignee "$ASSIGNEE" </dev/null \
          || gh issue create --title "$second" --body-file "$plan_dir/$third" --label "$first" </dev/null
      else
        gh issue create --title "$second" --body-file "$plan_dir/$third" --label "$first" </dev/null
      fi
      ;;
    comment)
      gh issue comment "$first" --body-file "$plan_dir/$second" </dev/null
      ;;
    close)
      gh issue close "$first" </dev/null
      ;;
    *)
      echo "看不懂的通知動作：$kind" >&2
      exit 1
      ;;
  esac
done < "$plan"
