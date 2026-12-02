"""命令列的整批同步與快照：不必開 Claude，也能把法規抓進本機資料庫、寫成專案裡的文字檔。

用法（在專案資料夾裡）：
    uv run pharma-reg-sync                       同步全部已登錄的法源
    uv run pharma-reg-sync --source us-21cfr     只同步一個法源
    uv run pharma-reg-sync --source us-21cfr --scope 314    只同步 21 CFR 的某個 Part
    uv run pharma-reg-sync --export data         把資料庫寫成快照（文字檔），放進 data 資料夾
    uv run pharma-reg-sync --import data         把 data 資料夾裡的快照載入資料庫

同步做的事情和 MCP 工具 sync_source 完全一樣，只是把結果印成人看的文字。
匯出與匯入只讀寫本機的檔案，不連網路。匯出時會一併算出「變更清單」（這次有哪些條文出現新版本）。

結束碼：0 成功；1 同步沒有完全成功（例如連不上來源）；3 快照的完整性檢查沒有通過；
4 這次抓到的資料可疑、沒有寫入，需要人工確認。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import snapshot
from .config import db_path
from .http import HttpClient
from .registry import SOURCES
from .service import RegulationService
from .store import Store

INTEGRITY_FAILURE = 3
SUSPICIOUS_DATA = 4

MAX_CHANGES_IN_COMMIT = 20   # 提交訊息裡最多逐筆列出幾條變更（其餘只寫總數）
MAX_CHANGES_IN_SUMMARY = 50  # 執行摘要的表格最多列幾條
MAX_SCOPES_LISTED = 15       # 同步結果裡最多逐一列出幾個範圍（21 CFR 的 Part）的細節，其餘只寫總數
MAX_FILES_LISTED = 30        # 寫回快照的檔案明細最多列幾個（只列這次有改寫的）

KIND_TEXT = {"changed": "出現新版本", "added": "新收錄", "removed": "已移除"}
_STATUS_TEXT = {
    "ok": "✅ 已向來源確認",
    "source_unavailable": "⚠️ 連不上來源，無法確認是否最新（既有資料沒有變動）",
    "outdated": "⚠️ 來源已有新版，但還拿不到新版條文",
    "partial": "⚠️ 只有一部分成功，其餘無法確認是否最新",
    "suspicious": "🛑 資料可疑，沒有寫入，需要人工確認",
    "not_found": "⚠️ 來源沒有這個範圍",
    "invalid_input": "❌ 參數有問題",
}
_RESULT_TEXT = {
    "ok": "已向來源確認",
    "source_unavailable": "連不上來源，無法確認有沒有變更",
    "suspicious": "資料可疑，沒有寫入，無法確認有沒有變更",
    "never_checked": "還沒有檢查過",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pharma-reg-sync",
        description=(
            "把登錄範圍內的法規條文連同版本資訊，整批同步到本機資料庫（只新增、不覆蓋）；"
            "也可以把資料庫寫成文字快照（--export），或把快照載回資料庫（--import）。"
        ),
    )
    parser.add_argument("--source", help=f"只同步這個法源；不指定就同步全部。可用的代號：{'、'.join(SOURCES)}")
    parser.add_argument("--scope", help="（21 CFR）只同步這個 Part，例如 211；要搭配 --source")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--export", dest="export_dir", metavar="資料夾",
        help="不同步；把資料庫裡的每一筆條文版本寫成文字檔放進這個資料夾。資料夾裡已有的紀錄只會增加，不會被改寫",
    )
    mode.add_argument(
        "--import", dest="import_dir", metavar="資料夾",
        help="不同步；把這個資料夾裡的快照載入資料庫（只新增、可重複執行；每一筆都會核對內容指紋）",
    )
    parser.add_argument("--json", action="store_true", help="改為輸出完整的 JSON 結果")
    parser.add_argument(
        "--tolerate-unavailable", action="store_true",
        help="（同步時）連不上來源不算失敗：結果照實回報，但結束碼仍是 0。給每日排程用。資料可疑時仍然回傳 4",
    )
    parser.add_argument(
        "--accept-suspicious", action="store_true",
        help="（同步時）入庫前把關認為可疑的資料也照樣收錄。只有在人已經對照官方網站、確認變動屬實之後才使用",
    )
    parser.add_argument("--result-file", metavar="檔案", help="（同步時）把完整的同步結果另外寫成一個 JSON 檔")
    parser.add_argument("--changes-file", metavar="檔案", help="（搭配 --export）把變更清單寫成一個 JSON 檔")
    parser.add_argument("--summary", metavar="檔案", help="把這次的結果用 Markdown 附加到這個檔案的最後（給排程的執行摘要用）")
    parser.add_argument("--message-file", metavar="檔案", help="（搭配 --export）把提交訊息寫進這個檔案，排程用它提交")
    args = parser.parse_args(argv)
    sync_only = args.source or args.scope or args.tolerate_unavailable or args.accept_suspicious or args.result_file
    if (args.export_dir or args.import_dir) and sync_only:
        parser.error(
            "--export 與 --import 只讀寫快照，不能和 --source、--scope、--tolerate-unavailable、"
            "--accept-suspicious、--result-file 一起用。"
        )
    if (args.message_file or args.changes_file) and not args.export_dir:
        parser.error("--message-file 與 --changes-file 要搭配 --export 使用。")

    store = Store(db_path())
    if args.export_dir or args.import_dir:
        try:
            if args.export_dir:
                report = snapshot.export_snapshot(store, args.export_dir)
                text, markdown = render_export(report), markdown_export(report)
            else:
                report = snapshot.import_snapshot(store, args.import_dir)
                text, markdown = report["message"], f"## 載入快照\n\n{report['message']}\n"
        except snapshot.SnapshotError as exc:
            print(f"完整性檢查沒有通過。{exc}", file=sys.stderr)
            _append(args.summary, f"## ❌ 快照的完整性檢查沒有通過\n\n{exc}\n\n這次不會寫入或提交任何資料。\n")
            return INTEGRITY_FAILURE
        if args.message_file:
            Path(args.message_file).write_text(commit_message(report) + "\n", encoding="utf-8")
        if args.changes_file:
            _write_json(args.changes_file, report["changes"])
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else text)
        _append(args.summary, markdown)
        return 0

    service = RegulationService(store, HttpClient(), accept_suspicious=args.accept_suspicious)
    result = service.sync_source(args.source, args.scope)
    if args.result_file:
        _write_json(args.result_file, result)
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result))
    _append(args.summary, markdown_sync(result))
    if result["status"] == "ok":
        return 0
    if result["status"] == "suspicious":
        return SUSPICIOUS_DATA  # 不受 --tolerate-unavailable 影響：可疑的資料一定要有人看過
    if args.tolerate_unavailable and result["status"] != "invalid_input":
        return 0
    return 1


def render(result: dict[str, Any]) -> str:
    """把同步結果整理成人看的文字。"""
    lines = [f"資料庫：{db_path()}"]
    for item in result.get("results", []):
        source = SOURCES.get(item["source_id"])
        lines.append(f"\n{source.name if source else item['source_id']}（{item['source_id']}）— {item['status']}")
        if item.get("source_last_amended_on"):
            lines.append(f"  來源最後修訂日：{item['source_last_amended_on']}；檢查時間：{item.get('checked_at')}")
        whole_title = "parts_checked" in item  # 整個 Title 一起同步：先給一句總結，底下只列有變動的 Part
        if whole_title or not item.get("scopes"):
            lines.append(f"  {item.get('message', '')}")
        scopes = item.get("scopes", [])
        for scope in scopes[:MAX_SCOPES_LISTED]:
            label = f"Part {scope['scope']}" if scope.get("scope") else ("整個 Title" if whole_title else "整部法規")
            lines.append(f"  {label}：{scope['message']}")
            if scope.get("added"):
                lines.append(f"    新增：{_brief(scope['added'])}")
            for change in scope.get("changed", [])[:MAX_SCOPES_LISTED]:
                lines.append(
                    f"    變更：{change['clause_id']}"
                    f"（{change['previous_version_date']} → {change['version_date']}）"
                )
            if len(scope.get("changed", [])) > MAX_SCOPES_LISTED:
                lines.append(f"    …共變更 {len(scope['changed'])} 條")
            if scope.get("removed"):
                lines.append(f"    移除：{_brief(scope['removed'])}")
        if len(scopes) > MAX_SCOPES_LISTED:
            lines.append(f"  …另外 {len(scopes) - MAX_SCOPES_LISTED} 個範圍的細節沒有列出（完整的在 --result-file 與變更清單）")
        for warning in item.get("warnings", []):
            lines.append(f"  注意：{warning}")
    lines.append(f"\n{result.get('message', '')}")
    return "\n".join(lines)


def render_export(report: dict[str, Any]) -> str:
    """把匯出結果整理成人看的文字。"""
    lines = [report["message"], ""]
    written = [item for item in report["files"] if item["written"]]
    total_bytes = sum(item["bytes"] for item in report["files"])
    lines.append(f"  快照共 {len(report['files'])} 個檔案、{total_bytes:,} 位元組；這次改寫了 {len(written)} 個：")
    for item in written[:MAX_FILES_LISTED]:
        counts = f"{item['clauses']} 條、{item['versions']} 筆紀錄" if item["versions"] is not None else "各法源的檢查狀態"
        lines.append(f"  {item['path']}：{item['bytes']:,} 位元組，{counts}")
    if len(written) > MAX_FILES_LISTED:
        lines.append(f"  …另外 {len(written) - MAX_FILES_LISTED} 個檔案沒有列出")
    changes = report["changes"]
    lines += ["", f"變更清單：{changes['summary']}"]
    for entry in changes["changes"][:MAX_CHANGES_IN_SUMMARY]:
        lines.append(f"  {_change_line(entry)}")
    if changes["total"] > MAX_CHANGES_IN_SUMMARY:
        lines.append(f"  …共 {changes['total']} 筆，以上只列前 {MAX_CHANGES_IN_SUMMARY} 筆。")
    with_records = set(report.get("never_checked_with_records", ()))
    for source_id in report["never_checked_sources"]:
        if source_id in with_records:
            lines.append(f"  注意：{source_id} 的條文已經在快照裡，但還沒有檢查紀錄；請同步一次再匯出。")
        else:
            lines.append(f"  注意：{source_id} 還沒有檢查過，快照裡沒有它的資料。")
    return "\n".join(lines)


def _change_line(entry: dict[str, Any]) -> str:
    """變更清單的一筆，寫成一行文字。"""
    old = f"{entry['old_version_date'] or '日期不明'}（{_short(entry['old_checksum'])}）" if entry["old_checksum"] else "—"
    new = f"{entry['new_version_date'] or '日期不明'}（{_short(entry['new_checksum'])}）" if entry["new_checksum"] else "—"
    return f"{KIND_TEXT[entry['kind']]}｜{entry['citation']}｜{entry['heading']}｜{old} → {new}｜{entry['web_url'] or entry['source_url']}"


def _short(checksum: str | None) -> str:
    """內容指紋的前 12 碼，夠用來辨認；完整的值在快照的條文檔裡。"""
    return (checksum or "").removeprefix("sha256:")[:12] or "—"


def commit_message(report: dict[str, Any]) -> str:
    """給每日排程用的提交訊息。

    第一行一眼看得出結果；內文是變更清單。連不上來源時一定寫「無法確認」，不會寫成「沒有變更」。
    """
    day = report["checked_on"] or datetime.now(timezone.utc).date().isoformat()
    new, extra = report["new_clause_versions"], report["new_supporting_records"]
    down, flagged = report["unreachable_sources"], report.get("suspicious_sources", [])
    if new:
        headline = f"data: sync {day} — {new} new clause version{'' if new == 1 else 's'}"
    elif extra:
        headline = f"data: sync {day} — {extra} new supporting record{'' if extra == 1 else 's'}"
    elif down or flagged:
        headline = f"data: daily check {day} — nothing new stored"
    else:
        headline = f"data: daily check {day} — no changes"
    if down:
        headline += f"; could not reach {', '.join(down)}"
    if flagged:
        headline += f"; held back as suspicious: {', '.join(flagged)}"

    changes = report["changes"]
    body: list[str] = []
    if changes["first_export"]:
        body.append("First snapshot: every stored clause version is new.")
    elif changes["changes"]:
        body.append(f"Changes ({changes['total']}):")
        for entry in changes["changes"][:MAX_CHANGES_IN_COMMIT]:
            old = f"{entry['old_version_date'] or 'undated'} {_short(entry['old_checksum'])}" if entry["old_checksum"] else "(none)"
            new_side = f"{entry['new_version_date'] or 'undated'} {_short(entry['new_checksum'])}" if entry["new_checksum"] else "(none)"
            body.append(f"- {entry['kind']}: {entry['citation']} ({entry['source_id']}): {old} -> {new_side}")
            body.append(f"  {entry['web_url'] or entry['source_url']}")
        if changes["total"] > MAX_CHANGES_IN_COMMIT:
            body.append(f"…and {changes['total'] - MAX_CHANGES_IN_COMMIT} more; the full list is in the run summary.")
            body.append("By source:")
            body += [f"- {line}" for line in _counts_by_source(changes)]
    elif not changes["unconfirmed_sources"]:
        body.append(f"No changes: all {len(changes['sources'])} sources were checked against the official source.")
    redated = {s: info["redated"] for s, info in changes["sources"].items() if info["redated"]}
    for source_id, count in redated.items():
        body.append(f"{source_id}: {count} clause{'' if count == 1 else 's'} re-dated with identical text (not listed).")
    for source_id in changes["unconfirmed_sources"]:
        info = changes["sources"][source_id]
        reason = {
            "source_unavailable": "the source could not be reached",
            "suspicious": "the data received looked suspicious and was not stored",
            "never_checked": "it has never been checked",
        }[info["result"]]
        body.append(f"Not confirmed: {source_id} — {reason}, so whether it changed is unknown.")
    if body and not changes["first_export"] and changes["changes"]:
        body.append("Checksums are shortened to 12 characters; full values are in the clause files.")
    return headline + ("\n\n" + "\n".join(body) if body else "")


def markdown_sync(result: dict[str, Any]) -> str:
    """同步結果的 Markdown 摘要（每日排程會把它放在執行頁面上）。"""
    lines = [
        f"## 法規同步（{result.get('synced_at', '')}）",
        "",
        result.get("message", ""),
        "",
        "| 法源 | 結果 | 來源最後修訂日 | 說明 |",
        "|---|---|---|---|",
    ]
    details: list[str] = []
    for item in result.get("results", []):
        status = _STATUS_TEXT.get(item["status"], item["status"])
        lines.append(
            f"| `{item['source_id']}` | {status} | {item.get('source_last_amended_on') or '—'} "
            f"| {_cell(item.get('message', ''))} |"
        )
        if item.get("error"):
            details.append(f"- `{item['source_id']}` 的錯誤訊息：{item['error']}")
        scopes = item.get("scopes", [])
        if len(scopes) > MAX_SCOPES_LISTED:
            details.append(
                f"- `{item['source_id']}` 有 {len(scopes)} 個範圍有變動或狀況，以下只列前 {MAX_SCOPES_LISTED} 個的細節"
                "（可疑或連不上的一定會列）；完整的在變更清單。"
            )
        # 有狀況的排前面，才不會被上限擋掉
        scopes = sorted(scopes, key=lambda scope: scope.get("status") == "ok")
        for position, scope in enumerate(scopes):
            if position >= MAX_SCOPES_LISTED and scope.get("status") == "ok":
                continue
            label = f"`{item['source_id']}`" + (f" Part {scope['scope']}" if scope.get("scope") else "")
            if scope.get("added"):
                details.append(f"- {label} 新增：{_brief(scope['added'])}")
            for change in scope.get("changed", [])[:MAX_SCOPES_LISTED]:
                details.append(
                    f"- {label} 變更：{change['clause_id']}"
                    f"（{change['previous_version_date']} → {change['version_date']}）"
                )
            if len(scope.get("changed", [])) > MAX_SCOPES_LISTED:
                details.append(f"- {label} …共變更 {len(scope['changed'])} 條")
            if scope.get("removed"):
                details.append(f"- {label} 移除：{_brief(scope['removed'])}")
            if scope.get("error"):
                details.append(f"- {label} 的錯誤訊息：{scope['error']}")
            for reason in scope.get("reasons", []):
                details.append(f"- 🛑 {label} 可疑，需要人工確認：{reason}")
            for concern in scope.get("accepted_concerns", []):
                details.append(f"- {label} 已由人工確認後收錄；原本的疑點：{concern}")
        details += [f"- `{item['source_id']}` 注意：{warning}" for warning in item.get("warnings", [])]
    if result.get("status") == "suspicious":
        details.append(
            "- **這次執行以失敗結束，沒有寫入可疑的資料，也不會提交。** 請對照官方網站確認："
            "如果只是這次抓取有問題，下一次排程會自動重試；如果法規真的有這樣的變動，"
            "請手動執行並加上 `--accept-suspicious`（排程的手動執行畫面有對應的勾選項）。"
        )
    return "\n".join(lines + ([""] + details if details else [])) + "\n"


def markdown_export(report: dict[str, Any]) -> str:
    """匯出結果的 Markdown 摘要：變更清單在前，檔案明細在後。"""
    return markdown_changes(report["changes"]) + "\n" + "\n".join([
        "## 寫回快照",
        "",
        report["message"],
        "",
        f"快照共 {len(report['files'])} 個檔案、{sum(item['bytes'] for item in report['files']):,} 位元組。"
        f"下表只列這次有改寫的 {sum(1 for item in report['files'] if item['written'])} 個"
        f"（最多 {MAX_FILES_LISTED} 個）；每個檔案的指紋與條數在 `data/index.json`。",
        "",
        "| 檔案 | 大小（位元組） | 條文數 | 紀錄數 |",
        "|---|---:|---:|---:|",
        *[
            f"| `{item['path']}` | {item['bytes']:,} | {item['clauses'] if item['versions'] is not None else '—'} "
            f"| {item['versions'] if item['versions'] is not None else '—'} |"
            for item in [item for item in report["files"] if item["written"]][:MAX_FILES_LISTED]
        ],
    ]) + "\n"


def markdown_changes(changes: dict[str, Any], limit: int = MAX_CHANGES_IN_SUMMARY) -> str:
    """變更清單的 Markdown：一句結論、每個法源有沒有確認、逐筆的表格。"""
    lines = ["## 變更清單", "", f"**{changes['summary']}**", "", "| 法源 | 這次的檢查 | 出現新版本 | 新收錄 | 已移除 |", "|---|---|---:|---:|---:|"]
    for source_id, info in changes["sources"].items():
        mark = "✅" if info["confirmed"] else "⚠️"
        lines.append(
            f"| {info['name']}（`{source_id}`） | {mark} {_RESULT_TEXT.get(info['result'], info['result'])} "
            f"| {info['changed']} | {info['added']} | {info['removed']} |"
        )
    listed = changes["changes"][:limit]
    if listed and not changes["first_export"]:
        lines += ["", "| 變更 | 條號 | 標題 | 舊版本（日期／指紋） | 新版本（日期／指紋） | 官方頁面 |", "|---|---|---|---|---|---|"]
        for entry in listed:
            old = f"{entry['old_version_date'] or '日期不明'}<br>`{_short(entry['old_checksum'])}`" if entry["old_checksum"] else "—"
            new = f"{entry['new_version_date'] or '日期不明'}<br>`{_short(entry['new_checksum'])}`" if entry["new_checksum"] else "—"
            link = entry["web_url"] or entry["source_url"]
            lines.append(
                f"| {KIND_TEXT[entry['kind']]} | {_cell(entry['citation'])} | {_cell(entry['heading'])} "
                f"| {old} | {new} | [連結]({link}) |"
            )
        if changes["total"] > limit:
            lines.append(f"\n共 {changes['total']} 筆，以上只列前 {limit} 筆。")
        lines.append("\n指紋只列前 12 碼，完整的值在快照的條文檔裡。")
    redated = [f"{info['name']} {info['redated']} 條" for info in changes["sources"].values() if info["redated"]]
    if redated:
        lines.append(f"\n另有 {'、'.join(redated)}只是多了一個新的版本日期、內文一字不差，沒有列出。")
    return "\n".join(lines) + "\n"


def _counts_by_source(changes: dict[str, Any]) -> list[str]:
    """變更很多時給提交訊息用的摘要：每個法源各幾筆；21 CFR 另外列出動到哪些 Part。"""
    lines = []
    for source_id, info in changes["sources"].items():
        if not any(info[kind] for kind in snapshot.LISTED_KINDS):
            continue
        counts = ", ".join(f"{info[kind]} {kind}" for kind in snapshot.LISTED_KINDS if info[kind])
        parts = list(dict.fromkeys(
            entry.get("scope") or "" for entry in changes["changes"] if entry["source_id"] == source_id
        ))
        parts = [part for part in parts if part]
        where = ""
        if parts:
            shown = ", ".join(parts[:MAX_SCOPES_LISTED]) + (", …" if len(parts) > MAX_SCOPES_LISTED else "")
            where = f" in {len(parts)} part{'' if len(parts) == 1 else 's'} ({shown})"
        lines.append(f"{source_id}: {counts}{where}")
    return lines


def _write_json(path: str, document: dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _append(path: str | None, text: str) -> None:
    """把一段文字附加到檔案最後（沒有指定檔案就什麼都不做）。"""
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def _cell(text: str) -> str:
    """放進 Markdown 表格的儲存格之前，處理會破壞表格的字元。"""
    return text.replace("|", "\\|").replace("\n", " ")


def _brief(items: list[str], keep: int = 8) -> str:
    """清單太長時只列前幾個。"""
    shown = "、".join(items[:keep])
    return shown if len(items) <= keep else f"{shown} …等共 {len(items)} 條"


if __name__ == "__main__":
    raise SystemExit(main())
