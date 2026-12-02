"""通知：每日排程跑完之後，決定要不要通知人、通知什麼。

通知的方式是 GitHub Issue：排程在專案裡開一張指派給專案擁有者的 Issue，GitHub 就會寄 email 給那個人。
不用寄信服務、不用密鑰，專案裡也不會出現任何人的 email。

這個檔案只做兩件事：依固定規則決定要做哪些動作、把標題與內文寫好。它不連網路，也不呼叫 gh。
輸出是一份「通知計畫」（plan.tsv 加上幾個內文檔），由 scripts/apply_notifications.sh 照著呼叫 gh。
所以判斷邏輯都在這裡，可以離線測試。全部是固定程式，不使用任何語言模型。

判斷表（哪種情況 → 做什麼）：

| 情況                                           | 動作                                                         |
|------------------------------------------------|--------------------------------------------------------------|
| 手動勾選「測試通知」                           | 只開一張標題寫明「測試通知」的 Issue（標籤 test）            |
| 入庫前把關被觸發（那次執行是失敗的、沒有提交） | 標籤 needs-review：沒有未關閉的就開一張；已經有就在那張留言  |
| 關心清單裡的條文出現新版本、新收錄或被移除     | 標籤 regulation-change：每次都開新的一張，內文是變更清單     |
| （已寫回專案）                                 | （只列關心清單裡的；清單在 watchlist.toml，可以改）          |
| 有變更，但都不在關心清單裡                     | 不開 Issue；變更照樣寫在執行摘要與提交訊息裡                 |
| 同一個來源連續 3 天以上沒有成功確認            | 標籤 source-unreachable：沒有未關閉的就開一張；已經有的話，  |
|                                                | 只在第 3、10、17…天留言提醒（不每天洗版）                    |
| 之前連不上，現在每個來源都恢復了               | 在那張 source-unreachable 留言並關閉                         |
| 之前被把關擋下，這次通過了                     | 在那張 needs-review 留言並關閉                               |
| 例行檢查沒有變更；或只是單日連不上             | 不通知                                                       |
| 程式出錯、完整性檢查沒過、推送失敗             | 不開 Issue（GitHub 內建的失敗通知會寄信）                    |
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .cli import markdown_changes
from .registry import SOURCES
from .snapshot import LISTED_KINDS, scope_of, short_name
from .watchlist import Watchlist, WatchlistError, load_watchlist

# 同一個來源連續幾天沒有成功確認才通知。單日連不上很常見（來源維護、網路不穩），不值得打擾人。
UNREACHABLE_DAYS_BEFORE_NOTIFY = 3
# 通知之後如果一直沒恢復，每隔幾天再提醒一次。每天都提醒等於洗版，完全不提醒又容易被忘記。
UNREACHABLE_REMINDER_EVERY_DAYS = 7
# Issue 內文最多逐筆列出幾條變更（其餘只寫總數）。
MAX_CHANGES_IN_ISSUE = 50

# 標籤：名稱 → （顏色, 說明）。標籤不存在時由排程先建立。
LABELS = {
    "regulation-change": ("1d76db", "法規條文出現新版本，請確認有沒有影響"),
    "needs-review": ("d93f0b", "排程抓到可疑的資料，沒有收錄，需要人工確認"),
    "source-unreachable": ("fbca04", "官方來源連續多天無法確認"),
    "test": ("c5def5", "通知測試，可以直接關閉"),
}


@dataclass(frozen=True)
class Action:
    """通知計畫裡的一個動作。kind：label（建立標籤）、create（開 Issue）、comment（留言）、close（關閉）。"""

    kind: str
    label: str = ""
    title: str = ""
    body: str = ""
    issue: int = 0


# ════════════════════════════════════════════════════════════
# 決定要做什麼
# ════════════════════════════════════════════════════════════


def plan(
    *,
    sync_result: dict[str, Any] | None = None,
    changes: dict[str, Any] | None = None,
    issues: list[dict[str, Any]] | None = None,
    push_outcome: str = "",
    run_url: str = "",
    test: bool = False,
    today: str | None = None,
    watchlist: Watchlist | None = None,
) -> list[Action]:
    """依這次執行的結果，列出要做的通知動作（可能是空的）。

    watchlist     關心清單：只有清單裡的範圍有變更才開 Issue；不指定就用專案內建的那一份

    sync_result   同步的完整結果（pharma-reg-sync --result-file）；同步沒有跑到就是 None
    changes       變更清單（pharma-reg-sync --export … --changes-file）；沒有寫回快照就是 None
    issues        專案裡帶有本排程標籤的 Issue（gh issue list --state all --json number,state,labels,closedAt）
    push_outcome  「提交並推上去」那一步的結果；只有 success 才代表這次的資料真的進了專案
    """
    today = today or datetime.now(timezone.utc).date().isoformat()
    footer = f"\n\n---\n這張 Issue 由每日法規同步的排程自動建立。執行紀錄：{run_url or '（未提供）'}\n"
    if test:
        return _open(None, "test", "【測試通知】法規每日同步的通知測試（收到信之後可以直接關閉）", _TEST_BODY + footer)

    issues = issues or []
    actions: list[Action] = []

    # ── 入庫前把關被觸發：那次執行是失敗的，資料沒有寫入、也沒有提交 ──
    flagged = _flagged(sync_result)
    if flagged:
        names = "、".join(dict.fromkeys(short_name(source_id) for source_id, _, _ in flagged))
        actions += _open(
            _open_issue(issues, "needs-review"), "needs-review",
            f"需要人工確認 {today}：{names} 這次抓到的資料可疑，沒有收錄",
            _needs_review_body(flagged, today) + footer,
        )

    # ── 以下幾種都要等「這次的結果真的寫回專案」才通知，否則通知的內容和專案裡的資料會對不起來 ──
    if changes is None or push_outcome != "success":
        return actions
    day = changes.get("checked_on") or today
    sources = changes["sources"]

    watched = watched_changes(changes, watchlist or load_watchlist())
    if watched["changes"] and not changes["first_export"]:
        # 每一批變更都開新的一張：一張 Issue 代表一批需要有人看過的變更。只列關心清單裡的。
        actions += _open(None, "regulation-change", f"法規變更 {day}：{_change_headline(watched['sources'])}",
                         _change_body(watched, day) + footer)

    waiting = _open_issue(issues, "needs-review")
    if waiting and not flagged:
        actions += [
            Action("comment", issue=waiting, body=(
                f"✅ {day} 的同步已經通過入庫前的檢查，資料正常寫回專案。這張 Issue 自動關閉。" + footer
            )),
            Action("close", issue=waiting),
        ]

    down = {sid: info for sid, info in sources.items() if not info["confirmed"] and info["result"] != "never_checked"}
    overdue = {sid: info for sid, info in down.items() if info["unconfirmed_days"] >= UNREACHABLE_DAYS_BEFORE_NOTIFY}
    reported = _open_issue(issues, "source-unreachable")
    if overdue:
        reminder_day = any(
            (info["unconfirmed_days"] - UNREACHABLE_DAYS_BEFORE_NOTIFY) % UNREACHABLE_REMINDER_EVERY_DAYS == 0
            for info in overdue.values()
        )
        longest = max(info["unconfirmed_days"] for info in overdue.values())
        names = "、".join(info["name"] for info in overdue.values())
        title = f"來源連不上 {day}：{names} 已經連續 {longest} 天無法確認"
        body = _unreachable_body(overdue, day) + footer
        if reported:
            if reminder_day:  # 已經有一張還開著：只在提醒日留言，不每天洗版
                actions.append(Action("comment", issue=reported, body=f"**{title}**\n\n" + body))
        elif reminder_day or not _dismissed_since(issues, "source-unreachable", overdue):
            # 這一輪還沒通知過就開一張；如果有人已經把這一輪的 Issue 關掉了，就等下一個提醒日再開
            actions += _open(None, "source-unreachable", title, body)
    elif reported and not down:
        actions += [
            Action("comment", issue=reported, body=(
                f"✅ 已恢復：{day} 的檢查，每個來源都成功連上並確認過了。這張 Issue 自動關閉。" + footer
            )),
            Action("close", issue=reported),
        ]
    return actions


def watched_changes(changes: dict[str, Any], watchlist: Watchlist) -> dict[str, Any]:
    """變更清單裡「在關心清單上」的那一部分：格式和原本的變更清單一樣，另外記下有幾筆被略過。

    每個法源「出現新版本／新收錄／已移除」的筆數會照留下來的重算；有沒有成功確認等其他欄位原樣保留。
    """
    def scope(entry: dict[str, Any]) -> str:
        return entry["scope"] if "scope" in entry else scope_of(entry["source_id"], entry["clause_id"])

    kept = [entry for entry in changes["changes"] if watchlist.watches(entry["source_id"], scope(entry))]
    skipped = [entry for entry in changes["changes"] if not watchlist.watches(entry["source_id"], scope(entry))]
    sources = {}
    for source_id, info in changes["sources"].items():
        counts = {kind: sum(1 for entry in kept if entry["source_id"] == source_id and entry["kind"] == kind)
                  for kind in LISTED_KINDS}
        sources[source_id] = {**info, **counts}
    summary = "關心清單裡的範圍有變更：" + _change_headline(sources) + "。" if kept else "關心清單裡的範圍沒有變更。"
    return {
        **changes, "changes": kept, "total": len(kept), "sources": sources, "summary": summary,
        "not_on_watchlist": len(skipped),
        "not_on_watchlist_scopes": _skipped_scopes(skipped),
        "watchlist_version": watchlist.version,
    }


def _skipped_scopes(skipped: list[dict[str, Any]], keep: int = 12) -> str:
    """被略過的變更屬於哪些範圍，寫成一句話：21 CFR Part 73（4 筆）、Part 892（2 筆）…"""
    counts: dict[tuple[str, str], int] = {}
    for entry in skipped:
        key = (entry["source"], entry.get("scope") or scope_of(entry["source_id"], entry["clause_id"]))
        counts[key] = counts.get(key, 0) + 1
    names = [f"{source}{f' Part {part}' if part else ''}（{count} 筆）" for (source, part), count in counts.items()]
    return "、".join(names[:keep]) + (f" …等共 {len(names)} 個範圍" if len(names) > keep else "")


def _open(existing: int | None, label: str, title: str, body: str) -> list[Action]:
    """同一種標籤已經有未關閉的 Issue 就在那張留言；沒有才開新的（開之前先確保標籤存在）。"""
    if existing:
        return [Action("comment", issue=existing, body=f"**{title}**\n\n{body}")]
    return [Action("label", label=label), Action("create", label=label, title=title, body=body)]


def _labels(issue: dict[str, Any]) -> set[str]:
    return {str(label.get("name") if isinstance(label, dict) else label) for label in issue.get("labels") or []}


def _open_issue(issues: list[dict[str, Any]], label: str) -> int | None:
    """帶有這個標籤、還沒關閉的 Issue 編號（有好幾張就取最新的）；沒有就是 None。"""
    numbers = [
        int(issue["number"]) for issue in issues
        if str(issue.get("state", "")).upper() == "OPEN" and label in _labels(issue)
    ]
    return max(numbers) if numbers else None


def _dismissed_since(issues: list[dict[str, Any]], label: str, overdue: dict[str, Any]) -> bool:
    """這一輪連不上開始之後，有沒有人關掉過同一種標籤的 Issue（代表已經通知過、對方也知道了）。"""
    starts = [_moment(info["failing_since"]) for info in overdue.values() if info.get("failing_since")]
    if not starts:
        return False
    began = min(starts)
    return any(
        label in _labels(issue) and issue.get("closedAt") and _moment(issue["closedAt"]) >= began
        for issue in issues
    )


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def _flagged(sync_result: dict[str, Any] | None) -> list[tuple[str, str, list[str]]]:
    """同步結果裡被入庫前把關擋下來的範圍：（法源, 範圍, 原因）。"""
    found = []
    for item in (sync_result or {}).get("results", []):
        for scope in item.get("scopes", []):
            if scope.get("status") == "suspicious":
                found.append((item["source_id"], scope.get("scope") or "", list(scope.get("reasons") or [])))
    return found


# ════════════════════════════════════════════════════════════
# 標題與內文（繁體中文；只放公開的法規資訊）
# ════════════════════════════════════════════════════════════

_TEST_BODY = (
    "這是一則**測試通知**，用來確認「排程開 Issue → GitHub 寄 email」這條路是通的。\n\n"
    "- 如果你是在信箱裡看到這段文字：通知設定沒問題，之後法規有變更或排程出狀況時，你會用同樣的方式收到信。\n"
    "- 這次執行沒有同步法規，也沒有改動專案裡的任何資料。\n"
    "- 看完直接關閉這張 Issue 即可。"
)


def _change_headline(sources: dict[str, Any]) -> str:
    """標題的後半段：21 CFR 有 3 條出現新版本、1 條被移除；藥事法 新收錄 2 條。"""
    parts = []
    for info in sources.values():
        pieces = []
        if info["changed"]:
            pieces.append(f"有 {info['changed']} 條出現新版本")
        if info["added"]:
            pieces.append(f"新收錄 {info['added']} 條")
        if info["removed"]:
            pieces.append(f"{info['removed']} 條被移除")
        if pieces:
            parts.append(f"{info['name']} " + "、".join(pieces))
    return "；".join(parts)


def _change_body(changes: dict[str, Any], day: str) -> str:
    lines = [
        f"每日同步在 {day}（UTC）發現下列條文有變動，已經收進專案的 `data/`。舊版本仍然完整保留，沒有被蓋掉。",
        "",
        "**請確認這些變動對你手上的文件有沒有影響。** 看完之後關閉這張 Issue，就代表這一批變更有人看過了。",
        "",
        markdown_changes(changes, MAX_CHANGES_IN_ISSUE).replace("## 變更清單", "### 變更清單"),
        "### 怎麼讀這張表",
        "",
        "- 「出現新版本」：這一條多了一個內文不同的新版本。「新收錄」：快照裡原本沒有這一條。"
        "「已移除」：這一條不在現行條文裡了（過去的版本仍然留著）。",
        "- 版本日期不一定是修訂日：21 CFR 是 eCFR 版本紀錄裡該版本的日期；台灣法規是整部法規最近一次修正的日期。",
        "- 「官方頁面」連到官方網站上的那一條；判斷之前請以官方內容為準。",
        "- 這裡只列「關心清單」裡的範圍（清單是專案裡的 `src/pharma_reg_mcp/watchlist.toml`，可以改）。",
    ]
    if changes.get("not_on_watchlist"):
        lines.append(
            f"- 另有 {changes['not_on_watchlist']} 筆變更不在關心清單裡，沒有列在這裡"
            f"（{changes['not_on_watchlist_scopes']}）。它們一樣收進了 `data/`，完整的清單在這次執行的摘要與提交訊息。"
        )
    if changes["unconfirmed_sources"]:
        names = "、".join(changes["sources"][sid]["name"] for sid in changes["unconfirmed_sources"])
        lines.append(f"- ⚠️ {names} 這次沒有成功向來源確認，**無法判斷它有沒有變更**（不是沒有變更）。")
    return "\n".join(lines)


def _needs_review_body(flagged: list[tuple[str, str, list[str]]], today: str) -> str:
    lines = [
        f"每日同步在 {today}（UTC）抓到的資料沒有通過入庫前的檢查，所以**沒有寫入，也沒有提交**。"
        "專案裡既有的資料完全沒有變動。",
        "",
        "### 原因",
        "",
    ]
    for source_id, scope, reasons in flagged:
        where = short_name(source_id) + (f" Part {scope}" if scope else "")
        lines += [f"- **{where}**（`{source_id}`）：{reason}" for reason in reasons or ["（沒有提供原因）"]]
    lines += [
        "",
        "### 這代表什麼",
        "",
        "有兩種可能，程式分不出來，所以請人判斷：",
        "",
        "1. 來源這次回傳的內容不完整或格式臨時有變（比較常見）。",
        "2. 法規真的有大幅修訂，例如整個章節改寫。",
        "",
        "### 怎麼確認",
        "",
        "1. 打開官方網站，看這個範圍現在的條文是不是真的像上面說的那樣：",
    ]
    for source_id in dict.fromkeys(source_id for source_id, _, _ in flagged):
        source = SOURCES.get(source_id)
        if source is not None:
            lines.append(f"   - {short_name(source_id)}：{source.homepage}")
    lines += [
        "2. **官方內容正常**（只是這次抓取有問題）：不用處理。下一次排程會自動重試，通過之後這張 Issue 會自動留言並關閉。",
        "3. **法規真的有這樣的變動**：到專案的 Actions 頁面 → Sync regulations → Run workflow，"
        "勾選 `accept_suspicious` 再執行。那一次會照實收錄，並在紀錄裡註明是人工確認後收錄的。",
        "",
        "在有人確認之前，排程每天都會重試，並在這張 Issue 留言。",
    ]
    return "\n".join(lines)


def _unreachable_body(overdue: dict[str, Any], day: str) -> str:
    lines = [
        f"到 {day}（UTC）為止，下列來源已經連續多天沒有成功確認。這段期間專案裡的條文檔沒有被動過，"
        "但也**無法確認它們是不是最新的**。",
        "",
        "| 法源 | 連續幾天 | 從什麼時候開始（UTC） | 最近一次成功確認（UTC） | 最近一次的訊息 |",
        "|---|---:|---|---|---|",
    ]
    for source_id, info in overdue.items():
        detail = (info.get("detail") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| {info['name']}（`{source_id}`） | {info['unconfirmed_days']} | {info.get('failing_since') or '—'} "
            f"| {info.get('last_successful_check_at') or '還沒有成功過'} | {detail} |"
        )
    lines += [
        "",
        "### 可以怎麼做",
        "",
        "1. 用瀏覽器打開官方網站，看它是不是正常：",
    ]
    for source_id in overdue:
        source = SOURCES.get(source_id)
        if source is not None:
            lines.append(f"   - {short_name(source_id)}：{source.homepage}")
    lines += [
        "2. 官方網站正常，但排程一直連不上：可能是來源擋下了 GitHub 機器的自動連線。"
        "這種情況要改由其他地方執行同步，再把結果寫回專案。",
        "3. 官方網站也打不開：等它恢復即可。恢復之後這張 Issue 會自動留言並關閉。",
        "",
        f"還沒恢復的話，每 {UNREACHABLE_REMINDER_EVERY_DAYS} 天會在這裡提醒一次。",
    ]
    return "\n".join(lines)


# ════════════════════════════════════════════════════════════
# 把計畫寫成檔案，交給 scripts/apply_notifications.sh
# ════════════════════════════════════════════════════════════


def _field(text: str) -> str:
    """計畫檔一行一個動作、用 Tab 分隔欄位，所以欄位裡不能有 Tab 或換行。"""
    return " ".join(str(text).split())


def _no_mentions(text: str) -> str:
    """GitHub 會通知內文裡被 @ 到的帳號。內文不該 @ 任何人，所以把 @ 換成全形，避免意外提及。"""
    return text.replace("@", "＠")


def write_plan(actions: list[Action], out_dir: Path | str) -> str:
    """把通知計畫寫進資料夾（plan.tsv 加上每個動作的內文檔），回傳給人看的摘要（Markdown）。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    notes: list[str] = []
    for number, action in enumerate(actions, start=1):
        body_file = f"body-{number}.md"
        if action.kind in ("create", "comment"):
            (out / body_file).write_text(_no_mentions(action.body), encoding="utf-8")
        if action.kind == "label":
            color, description = LABELS[action.label]
            lines.append("\t".join(["label", action.label, color, _field(description)]))
        elif action.kind == "create":
            title = _field(_no_mentions(action.title))
            lines.append("\t".join(["create", action.label, title, body_file]))
            notes.append(f"- 開一張 Issue（標籤 `{action.label}`）：{title}")
        elif action.kind == "comment":
            lines.append("\t".join(["comment", str(action.issue), body_file]))
            notes.append(f"- 在第 {action.issue} 號 Issue 留言")
        elif action.kind == "close":
            lines.append("\t".join(["close", str(action.issue)]))
            notes.append(f"- 關閉第 {action.issue} 號 Issue")
        else:
            raise ValueError(f"看不懂的通知動作：{action.kind}")
    (out / "plan.tsv").write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return "## 通知\n\n" + ("\n".join(notes) if notes else "這次不需要通知。") + "\n"


def _read_json(path: str | None) -> Any:
    """讀一個 JSON 檔；沒有指定、檔案不存在或讀不懂都回傳 None（前面的步驟沒跑到時就是這樣）。"""
    if not path or not Path(path).is_file():
        return None
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pharma-reg-notify",
        description="依每日同步的結果，決定要用 GitHub Issue 通知什麼，寫成一份通知計畫。只寫檔案，不連網路。",
    )
    parser.add_argument("--out", required=True, metavar="資料夾", help="通知計畫要寫到哪個資料夾")
    parser.add_argument("--sync-result", metavar="檔案", help="同步結果（pharma-reg-sync --result-file 寫的）")
    parser.add_argument("--changes", metavar="檔案", help="變更清單（pharma-reg-sync --export … --changes-file 寫的）")
    parser.add_argument("--issues", metavar="檔案", help="專案裡現有的 Issue（gh issue list … --json number,state,labels,closedAt）")
    parser.add_argument("--push-outcome", default="", help="「提交並推上去」那一步的結果；只有 success 才通知法規變更")
    parser.add_argument("--run-url", default="", help="這次執行的網址，會附在 Issue 最後")
    parser.add_argument("--test", action="store_true", help="只產生一則測試通知")
    parser.add_argument("--watchlist", metavar="檔案", help="關心清單（TOML）；不指定就用專案內建的 watchlist.toml")
    parser.add_argument("--summary", metavar="檔案", help="把通知計畫的摘要用 Markdown 附加到這個檔案的最後")
    args = parser.parse_args(argv)

    issues = _read_json(args.issues)
    try:
        watchlist = load_watchlist(args.watchlist)
    except WatchlistError as exc:
        print(f"關心清單有問題，沒有產生通知計畫。{exc}", file=sys.stderr)
        return 2
    changes = _read_json(args.changes)
    actions = plan(
        sync_result=_read_json(args.sync_result),
        changes=changes,
        issues=issues if isinstance(issues, list) else [],
        push_outcome=args.push_outcome,
        run_url=args.run_url,
        test=args.test,
        watchlist=watchlist,
    )
    summary = write_plan(actions, args.out)
    if isinstance(changes, dict) and changes.get("changes") and not args.test:
        watched = watched_changes(changes, watchlist)
        if watched["not_on_watchlist"]:
            summary += (
                f"\n這次有 {watched['not_on_watchlist']} 筆變更不在關心清單裡（{watched['not_on_watchlist_scopes']}），"
                "所以沒有為它們開 Issue；它們已經收進 `data/`，列在上面的變更清單裡。\n"
            )
    print(summary)
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(summary + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
