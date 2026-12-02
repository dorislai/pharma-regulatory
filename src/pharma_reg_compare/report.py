"""把比對結果排成給人看的 Markdown 報告。

報告的內容全部來自 pipeline.build_report 整理好的資料；這裡只負責排版，不做任何判斷。
最上面先放需要注意的事（假大腦、資料過期、引述沒通過核對），再來才是結論與逐項結果。
"""

from __future__ import annotations

from typing import Any

from .pipeline import QUOTE_FAILED
from .schema import VERDICTS


def _cell(text: Any) -> str:
    """放進表格儲存格之前，處理會破壞表格的字元。"""
    return str(text or "").replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def _quote(text: str) -> str:
    return f"「{_cell(text)}」" if text else "—"


def _version(entry: dict[str, Any]) -> str:
    text = entry["version_date"] or "來源未提供"
    if entry.get("version_is_record_baseline"):
        text += "（這是 eCFR 版本紀錄的起算版本，只代表有版本紀錄以來內容沒變，不代表當天有修訂）"
    return text


def render_markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    document = report["document"]
    lines: list[str] = [f"# 法規比對報告：{document['name']}", ""]
    for warning in report["warnings"]:
        lines += [f"> ⚠️ **{warning}**", ""]

    # ── 一、結論 ──
    agencies = "、".join(
        f"{a['authority']}（{'使用者指定' if a['basis'] == 'user' else '依文件判斷'}）" for a in report["agencies"]
    )
    scope = "；".join(f"{s['name']} {'、'.join(s['scopes'])}，{s['clauses']} 條" for s in report["snapshot"]["sources"])
    lines += [
        "## 一、結論", "",
        f"- **文件**：{document['name']}（{document['characters']:,} 個字元）",
        f"- **送審機構**：{agencies}",
        f"- **比對範圍**：{scope}。共 {summary['clauses']} 條條文、{summary['findings']} 筆判定。",
        f"- **判定的大腦**：{report['brain']['name']}（{report['brain']['model']}）"
        + ("" if report["brain"]["is_real"] else "——示範用的假大腦，判定不是真的"),
    ]
    changed = report["settings"].get("changes_from_default") or []
    if changed:
        lines.append(f"- **流程設定**：有 {len(changed)} 項和內建預設不同（列在第六節）。拿這份報告和別份比較時請留意。")
    lines += ["", "| 判定 | 筆數 |", "|---|---:|"]
    lines += [f"| {verdict} | {summary['by_verdict'][verdict]} |" for verdict in VERDICTS]
    lines += [
        f"| {QUOTE_FAILED} | {summary['quote_check_failed']} |",
        f"| 判定失敗的條文 | {summary['judgement_failed_clauses']} 條 |",
        "",
    ]
    serious = [(entry, finding) for entry in report["clauses"] for finding in entry["findings"]
               if finding["verdict"] == "不符合" and finding["quote_check"]["passed"]]
    if serious:
        lines += ["**最需要處理的項目（不符合）：**", ""]
        lines += [f"- {entry['citation']}：{finding['requirement']}" for entry, finding in serious]
        lines.append("")
    else:
        lines += ["通過引述核對的判定裡，沒有「不符合」的項目。", ""]

    # ── 二、需要人工確認 ──
    lines += ["## 二、需要人工確認的項目", ""]
    flagged = [(entry, finding) for entry in report["clauses"] for finding in entry["findings"]
               if not finding["quote_check"]["passed"]]
    failed = [entry for entry in report["clauses"] if entry["status"] == "judgement_failed"]
    if not flagged and not failed:
        lines += ["沒有。每一段引述都通過了程式的逐字核對，每一條條文也都有判定結果。", ""]
    if flagged:
        lines += [
            f"### {QUOTE_FAILED}（{len(flagged)} 筆）", "",
            "下面這些判定的引述，在條文原文或文件裡找不到逐字相同的文字。它們**沒有被計入**上面的統計，"
            "也沒有被拿掉；請對照原文確認之後再決定要不要採用。", "",
            "| 條號 | 大腦給的判定 | 哪一段對不上 | 對不上的引述 | 說明 |", "|---|---|---|---|---|",
        ]
        for entry, finding in flagged:
            for label, key in (("條文引述", "clause_quote"), ("文件引述", "document_quote")):
                check = finding["quote_check"][key]
                if check is None or check["verified"]:
                    continue
                problems = "；".join(part.get("problem", "") for part in check["fragments"] if not part["found"])
                lines.append(
                    f"| {_cell(entry['citation'])} | {finding['verdict']} | {label} | {_quote(finding[key])} "
                    f"| {_cell(problems or '引述是空的')} |"
                )
        lines.append("")
    if failed:
        lines += [
            f"### 判定失敗的條文（{len(failed)} 條）", "",
            "大腦沒有交回合格的結果（已照設定重試）。這些條文**等於沒有比對**，需要重跑或人工判讀。", "",
            "| 條號 | 標題 | 原因 |", "|---|---|---|",
        ]
        lines += [f"| {_cell(e['citation'])} | {_cell(e['heading'])} | {_cell('；'.join(e['failure']))} |" for e in failed]
        lines.append("")

    # ── 三、逐項結果 ──
    lines += ["## 三、逐項結果（一個要求一筆）", ""]
    not_applicable: list[tuple[dict[str, Any], dict[str, Any]]] = []
    current_source = None
    for entry in report["clauses"]:
        findings = entry["findings"]
        if not findings:
            continue
        if all(f["verdict"] == "不適用" and f["quote_check"]["passed"] for f in findings):
            not_applicable += [(entry, finding) for finding in findings]
            continue
        if entry["source_id"] != current_source:
            current_source = entry["source_id"]
            name = next(s["name"] for s in report["snapshot"]["sources"] if s["source_id"] == current_source)
            lines += [f"### {name}", ""]
        link = f"[官方頁面]({entry['web_url']})" if entry["web_url"] else "—"
        lines += [
            f"#### {entry['citation']}　{entry['heading']}", "",
            f"- 版本日期：{_version(entry)}",
            f"- 修訂沿革註記：{entry['amendment_history_note'] or '來源未附'}",
            f"- 出處：{link}｜內容指紋 `{entry['checksum'][7:19]}`",
            "",
            "| 要求 | 判定 | 條文原文 | 文件原文 | 理由 | 修改建議 |", "|---|---|---|---|---|---|",
        ]
        for finding in findings:
            verdict = finding["verdict"] if finding["quote_check"]["passed"] else f"⚠️ {QUOTE_FAILED}（大腦給的判定：{finding['verdict']}）"
            lines.append(
                f"| {_cell(finding['requirement'])} | {verdict} | {_quote(finding['clause_quote'])} "
                f"| {_quote(finding['document_quote'])} | {_cell(finding['reason'])} | {_cell(finding['suggestion']) or '—'} |"
            )
        lines.append("")
    if not_applicable:
        lines += [f"### 不適用的條文（{len(not_applicable)} 筆）", ""]
        if report["settings"]["list_not_applicable"]:
            lines += ["| 條號 | 標題 | 不適用的理由 |", "|---|---|---|"]
            lines += [f"| {_cell(e['citation'])} | {_cell(e['heading'])} | {_cell(f['reason'])} |" for e, f in not_applicable]
        else:
            lines.append("依設定不逐筆列出；完整內容在 JSON 報告裡。")
        lines.append("")

    # ── 四、送審機構的判斷依據 ──
    lines += ["## 四、送審機構的判斷依據", ""]
    for agency in report["agencies"]:
        if agency["basis"] == "user":
            lines.append(f"- **{agency['authority']}**（{agency['name']}）：由使用者指定，沒有經過 AI 判斷。")
        else:
            lines.append(
                f"- **{agency['authority']}**（{agency['name']}）：文件原句{_quote(agency['evidence_quote'])}"
                f"（已由程式確認這句話逐字出現在文件裡）。{agency['reason']}"
            )
    if report["agency_explanation"]:
        lines += ["", report["agency_explanation"]]
    lines.append("")

    # ── 五、補充說明 ──
    lines += ["## 五、使用者的補充說明（原文照錄）", ""]
    if report["note"].strip():
        lines += ["這段文字只當作判定時參考的背景資料，不會改變判定的規則，也不會讓任何條文被略過。", ""]
        lines += [f"> {line}" for line in report["note"].splitlines()] + [""]
    else:
        lines += ["沒有。", ""]

    # ── 六、版本與設定 ──
    snapshot = report["snapshot"]
    lines += [
        "## 六、這次比對用的版本與設定", "",
        "| 項目 | 內容 |", "|---|---|",
        f"| 大腦與模型 | {report['brain']['name']}／{report['brain']['model']} |",
        f"| 提示詞版本 | {report['brain']['prompt_version']} |",
        f"| 流程設定 | 版本 {report['settings']['config_version']}（{_cell(report['settings']['origin'])}），指紋 `{report['settings']['fingerprint']}` |",
        f"| 分批方式 | 每批 {report['settings']['clauses_per_batch']} 條，同時最多 {report['settings']['concurrent_batches']} 批 |",
        "| 和內建預設的差異 | " + (f"有 {len(changed)} 項不同，列在下面" if changed else "沒有，用的是內建預設") + " |",
        f"| 法規快照指紋 | `{snapshot['fingerprint']}` |",
        f"| 文件指紋 | `{document['sha256']}` |",
        f"| 流程外殼 | {report['engine']} |",
        f"| 工具版本／產生時間 | {report['tool_version']}／{report['generated_at']}（UTC） |",
        "",
        "| 法源 | 比對範圍 | 條數 | 最近一次成功向官方確認（UTC） | 距今 |", "|---|---|---:|---|---|",
    ]
    for source in snapshot["sources"]:
        days = "從未成功" if source["days_since_success"] is None else f"{source['days_since_success']} 天"
        lines.append(
            f"| {source['name']}（`{source['source_id']}`） | {_cell('、'.join(source['scopes']))} | {source['clauses']} "
            f"| {source['last_successful_check_at'] or '—'} | {days}{'　⚠️ 已超過門檻' if source['stale'] else ''} |"
        )
    if changed:
        lines += ["", "和內建預設不同的設定：", "", "| 項目 | 內建預設 | 這次用的 |", "|---|---|---|"]
        lines += [f"| {_cell(c['item'])} | {_cell(c['default'])} | {_cell(c['value'])} |" for c in changed]
    total = snapshot.get("file_count")
    lines += ["", "這次比對讀取並核對過的條文檔與它們的指紋"
              + (f"（整份快照共 {total} 個條文檔，完整的清單在快照的 `index.json`）" if total else "")
              + "，對照專案 `data/` 資料夾在那個時間點的內容：", ""]
    lines += [f"- `{name}`：`{digest}`" for name, digest in snapshot["files"].items()]
    lines += ["", f"引述的核對方式：{report['quote_comparison']}", ""]

    # ── 七、限制 ──
    lines += ["## 七、這次比對的限制", ""]
    lines += [f"{number}. {text}" for number, text in enumerate(report["limitations"], start=1)]
    lines.append("")
    return "\n".join(lines)
