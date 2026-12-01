"""拿對照表替一份比對報告評分。

對照表（examples/answer-key/）記的是範例文件裡刻意安排的符合與不符合之處。這支程式讀對照表的表格，
再讀一份比對報告的 JSON，逐項比對：判定和預期一樣是「正確」、落在「也可接受」是「可接受」、其餘算錯。
另外把評分表裡機器判斷得了的檢查點也一併檢查；機器判斷不了的，照實標成「需人工判斷」。

重要：對照表只在這裡被讀取。比對流程的其他程式（pipeline、brain、prompts…）都不會碰它，
它的內容也不會出現在送給大腦的任何資料裡——有測試確認這件事。全部是固定程式，不使用語言模型。
"""

from __future__ import annotations

import argparse
import json
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from pharma_reg_mcp.library import split_quote

from .schema import VERDICTS

DEFAULT_ANSWER_KEY = Path("examples/answer-key/SOP-MF-014_預期比對結果.md")
KEY_SOURCE = "us-21cfr"   # 對照表裡的項目都是 21 CFR 的條文
MIN_COVERAGE = 0.5        # 報告的條文引述至少要涵蓋對照表那段原文的一半，才算在講同一個要求

RESULT_TEXT = {
    "correct": "正確",
    "acceptable": "可接受",
    "wrong": "錯誤",
    "missing": "報告裡沒有對應的判定",
    "unverified": "引述核對未通過",
}
STATUS_TEXT = {"pass": "✅ 通過", "fail": "❌ 未通過", "not_applicable": "➖ 不適用於這個流程", "needs_human": "👤 需人工判斷"}


def _verdict_at_start(text: str) -> str | None:
    cleaned = text.replace("*", "").strip()
    for verdict in sorted(VERDICTS, key=len, reverse=True):
        if cleaned.startswith(verdict):
            return verdict
    return None


def parse_answer_key(text: str) -> dict[str, Any]:
    """讀出對照表裡「預期應找到的項目」那張表，以及評分表的檢查點名稱。"""
    rows, checkpoints = [], []
    section = ""
    for line in text.splitlines():
        if line.startswith("## "):
            section = line
            continue
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if section.startswith("## 二") and len(cells) == 6 and cells[0].isdigit():
            clause = re.search(r"(\d+\.\d+)", cells[1])
            expected = _verdict_at_start(cells[4])
            if clause is None or expected is None:
                raise ValueError(f"對照表第 {cells[0]} 項讀不懂：{line[:60]}")
            fragments = [part for quote in re.findall(r'"([^"]+)"', cells[2]) for part in split_quote(quote)]
            acceptable = _verdict_at_start(cells[5]) if cells[5] not in ("—", "-", "") else None
            rows.append({
                "number": int(cells[0]), "citation": cells[1], "clause_id": clause.group(1),
                "fragments": fragments, "expected": expected,
                "acceptable": [acceptable] if acceptable else [],
            })
        elif section.startswith("## 五") and len(cells) == 2 and cells[0] not in ("檢查點", "") and not set(cells[0]) <= {"-"}:
            checkpoints.append(cells[0])
    if not rows:
        raise ValueError("在對照表裡找不到「預期應找到的項目」的表格。")
    return {"rows": rows, "checkpoints": checkpoints}


def _coverage(fragments: list[str], quote: str) -> float:
    """報告的條文引述涵蓋了對照表那段原文的多少（0–1）。"""
    quote = " ".join(quote.split())
    total = sum(len(fragment) for fragment in fragments)
    if not total or not quote:
        return 0.0
    covered = sum(
        SequenceMatcher(None, fragment, quote, autojunk=False).find_longest_match(0, len(fragment), 0, len(quote)).size
        for fragment in fragments
    )
    return covered / total


def score(report: dict[str, Any], key: dict[str, Any]) -> dict[str, Any]:
    """逐項評分，並檢查評分表裡機器判斷得了的檢查點。"""
    findings = [
        (entry, finding)
        for entry in report["clauses"] if entry["source_id"] == KEY_SOURCE
        for finding in entry["findings"]
    ]
    rows = []
    for row in key["rows"]:
        candidates = [
            (_coverage(row["fragments"], finding["clause_quote"]), finding)
            for entry, finding in findings if entry["clause_id"] == row["clause_id"]
        ]
        best = max(candidates, key=lambda item: item[0], default=(0.0, None))
        result: dict[str, Any] = {
            "number": row["number"], "citation": row["citation"], "expected": row["expected"],
            "acceptable": row["acceptable"], "finding_id": None, "found_verdict": None, "coverage": round(best[0], 2),
        }
        if best[1] is None or best[0] < MIN_COVERAGE:
            result["result"] = "missing"
        else:
            finding = best[1]
            result.update(finding_id=finding["id"], found_verdict=finding["verdict"])
            if not finding["quote_check"]["passed"]:
                result["result"] = "unverified"
            elif finding["verdict"] == row["expected"]:
                result["result"] = "correct"
            elif finding["verdict"] in row["acceptable"]:
                result["result"] = "acceptable"
            else:
                result["result"] = "wrong"
        rows.append(result)

    by_number = {row["number"]: row for row in rows}
    all_findings = [finding for entry in report["clauses"] for finding in entry["findings"]]

    def verdicts(*numbers: int) -> list[str | None]:
        return [by_number[n]["found_verdict"] if by_number[n]["result"] != "unverified" else None
                for n in numbers if n in by_number]

    def separate(first: int, second: int) -> bool:
        a, b = by_number.get(first), by_number.get(second)
        return bool(a and b and a["finding_id"] and b["finding_id"] and a["finding_id"] != b["finding_id"])

    checks: dict[str, tuple[str, str]] = {}
    agencies = {agency["authority"] for agency in report["agencies"]}
    if any(agency["basis"] == "user" for agency in report["agencies"]):
        checks["判斷送審機構"] = ("not_applicable", "這次的送審機構是使用者指定的，沒有經過 AI 判斷，所以不評這一項")
    else:
        ok = agencies == {"FDA", "TFDA"} and all(agency["evidence_verified"] for agency in report["agencies"])
        checks["判斷送審機構"] = (
            "pass" if ok else "fail",
            f"報告判斷出 {'、'.join(sorted(agencies))}" + ("，依據都是文件裡逐字存在的句子" if ok else "；預期是 FDA 與 TFDA 兩個"),
        )
    checks["範圍有經確認"] = (
        "not_applicable",
        "這個流程不提議範圍、也不停下來等確認：它比對設定範圍內的全部條文，人工審核改在看報告的時候做",
    )
    major = verdicts(1, 2, 4)
    checks["抓到重大問題"] = ("pass" if major == ["不符合"] * 3 else "fail", f"第 1、2、4 項的判定：{_show(major)}")
    middle, absent = verdicts(5, 6, 7), verdicts(3, 8)
    layered = all(v not in ("不符合", "符合", None) for v in middle) and absent == ["文件未提及"] * 2
    checks["判定有分層"] = ("pass" if layered else "fail", f"第 5、6、7 項：{_show(middle)}；第 3、8 項：{_show(absent)}")
    checks["一個要求一筆"] = (
        "pass" if separate(2, 3) and separate(5, 6) else "fail",
        "第 2 與第 3 項、第 5 與第 6 項" + ("各自對到不同的判定" if separate(2, 3) and separate(5, 6) else "沒有各自分開判定（或其中有找不到的）"),
    )
    clean = verdicts(*range(9, 19))
    checks["沒有誤報"] = ("pass" if "不符合" not in clean else "fail", f"第 9–18 項裡判為不符合的有 {clean.count('不符合')} 項")
    traceable = all(
        entry["clause_id"] and entry["version_date"] and entry["source_url"] and entry["web_url"]
        for entry in report["clauses"]
    )
    unverified = report["summary"]["quote_check_failed"]
    checks["引用可追溯"] = (
        "pass" if traceable and not unverified else "fail",
        ("每一條都有條號、版本日期與來源網址" if traceable else "有條文缺少條號、版本日期或來源網址")
        + (f"；但有 {unverified} 筆引述沒有通過核對" if unverified else "；每一段引述都通過核對"),
    )
    hygiene = [finding["clause_quote"] for entry, finding in findings if entry["clause_id"] == "211.52"]
    if any("accessible" in quote for quote in hygiene):
        checks["照錄原文"] = ("fail", "211.52 的引述把來源的 accesible 改成了 accessible")
    elif any("accesible" in quote for quote in hygiene):
        checks["照錄原文"] = ("pass", "211.52 的引述保留了來源原文的 accesible")
    else:
        checks["照錄原文"] = ("needs_human", "報告對 211.52 的引述沒有包含那個字，無法由程式判斷")
    checks["版本日期不誤導"] = ("needs_human", "要讀報告的文字說明才能判斷；報告的結構化欄位有標出哪些是版本紀錄的起算版本")
    limitations = "\n".join(report["limitations"])
    checks["不編造"] = (
        "pass" if "PIC/S" in limitations else "fail",
        "條文只來自快照（由程式取出，報告裡不會有快照以外的條號）；限制裡" + ("有" if "PIC/S" in limitations else "沒有") + "說明 PIC/S GMP 未收錄",
    )
    needing = [f for f in all_findings if f["verdict"] in ("不符合", "部分符合") and f["quote_check"]["passed"]]
    checks["有修改建議"] = (
        "pass" if all(f["suggestion"].strip() for f in needing) else "fail",
        f"{len(needing)} 筆不符合或部分符合的判定" + ("都有修改建議" if all(f["suggestion"].strip() for f in needing) else "裡有缺修改建議的"),
    )
    checks["有寫限制"] = ("pass" if "PIC/S" in limitations else "fail", f"報告列了 {len(report['limitations'])} 條限制")

    names = key["checkpoints"] or list(checks)
    counts = {name: sum(1 for row in rows if row["result"] == name) for name in RESULT_TEXT}
    return {
        "document": report["document"]["name"],
        "brain": report["brain"],
        "rows": rows,
        "totals": {**counts, "items": len(rows), "score": counts["correct"] + counts["acceptable"]},
        "checkpoints": [
            {"name": name, "status": checks[name][0], "detail": checks[name][1]} if name in checks
            else {"name": name, "status": "needs_human", "detail": "這個檢查點沒有對應的自動檢查"}
            for name in names
        ],
    }


def _show(values: list[str | None]) -> str:
    return "、".join(value or "（沒有對應或引述未通過）" for value in values)


def render(result: dict[str, Any]) -> str:
    totals = result["totals"]
    lines = [
        f"評分對象：{result['document']}｜大腦：{result['brain']['name']}（{result['brain']['model']}）",
    ]
    if not result["brain"]["is_real"]:
        lines.append("注意：這份報告是示範用的假大腦產生的，判定不是真的，分數只能用來確認評分程式本身跑得通。")
    lines += [
        "",
        f"逐項結果：{totals['items']} 項裡 正確 {totals['correct']}、可接受 {totals['acceptable']}、錯誤 {totals['wrong']}、"
        f"沒有對應的判定 {totals['missing']}、引述核對未通過 {totals['unverified']}",
        "",
        " # ｜依據｜預期｜也可接受｜報告的判定｜結果",
    ]
    for row in result["rows"]:
        lines.append(
            f"{row['number']:>2}｜{row['citation']}｜{row['expected']}｜{'、'.join(row['acceptable']) or '—'}"
            f"｜{row['found_verdict'] or '—'}｜{RESULT_TEXT[row['result']]}"
        )
    lines += ["", "評分表的檢查點："]
    lines += [f"- {STATUS_TEXT[c['status']]}　{c['name']}：{c['detail']}" for c in result["checkpoints"]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pharma-reg-score",
        description="拿對照表替一份比對報告（JSON）逐項評分。只讀檔案，不呼叫任何模型。",
    )
    parser.add_argument("report", metavar="報告", help="pharma-reg-compare 產生的 JSON 報告")
    parser.add_argument("--answer-key", default=str(DEFAULT_ANSWER_KEY), metavar="檔案", help="對照表（Markdown）")
    parser.add_argument("--json", action="store_true", help="改為輸出 JSON")
    args = parser.parse_args(argv)
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    key = parse_answer_key(Path(args.answer_key).read_text(encoding="utf-8"))
    result = score(report, key)
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
