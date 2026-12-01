"""對照答案的評分程式：讀對照表的表格，替一份比對報告逐項評分，並檢查評分表裡機器判斷得了的檢查點。

這裡的「報告」是依對照表組出來的：先做一份每一項都答對的，再逐一改壞，看評分程式分不分得出來。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from pharma_reg_compare import pipeline, scoring
from pharma_reg_compare.brain import FakeBrain
from pharma_reg_compare.corpus import Corpus
from pharma_reg_compare.settings import load_settings

ROOT = Path(__file__).parent.parent
KEY_PATH = ROOT / "examples" / "answer-key" / "SOP-MF-014_預期比對結果.md"
KEY = scoring.parse_answer_key(KEY_PATH.read_text(encoding="utf-8"))


def perfect_report() -> dict:
    """一份每一項都和對照表的預期相同的報告。"""
    clauses: dict[str, dict] = {}
    for row in KEY["rows"]:
        entry = clauses.setdefault(row["clause_id"], {
            "source_id": "us-21cfr", "clause_id": row["clause_id"], "citation": f"21 CFR {row['clause_id']}",
            "version_date": "2016-11-29", "source_url": "https://www.ecfr.gov/api/x", "web_url": "https://www.ecfr.gov/on/x",
            "status": "judged", "findings": [],
        })
        entry["findings"].append({
            "id": f"us-21cfr:{row['clause_id']}#{len(entry['findings']) + 1}",
            "requirement": f"第 {row['number']} 項", "clause_quote": " … ".join(row["fragments"]),
            "verdict": row["expected"], "document_quote": "（文件原句）", "reason": "（理由）",
            "suggestion": "（具體的改法）" if row["expected"] in ("不符合", "部分符合") else "",
            "quote_check": {"passed": True},
        })
    return {
        "document": {"name": "SOP-MF-014.md"},
        "brain": {"name": "anthropic", "model": "claude-opus-5-5", "is_real": True},
        "agencies": [{"authority": code, "basis": "document", "evidence_verified": True} for code in ("FDA", "TFDA")],
        "clauses": list(clauses.values()),
        "summary": {"quote_check_failed": 0},
        "limitations": ["台灣西藥的具體 GMP 要求寫在 PIC/S GMP 裡，還沒有收錄。"],
    }


def finding_for(report: dict, number: int) -> dict:
    return next(f for entry in report["clauses"] for f in entry["findings"] if f["requirement"] == f"第 {number} 項")


def checkpoint(result: dict, name: str) -> str:
    return next(c["status"] for c in result["checkpoints"] if c["name"] == name)


def row(result: dict, number: int) -> dict:
    return next(r for r in result["rows"] if r["number"] == number)


def test_the_answer_key_table_is_read_as_written():
    rows = KEY["rows"]
    assert [r["number"] for r in rows] == list(range(1, 19))
    assert (rows[0]["clause_id"], rows[0]["expected"], rows[0]["acceptable"]) == ("211.22", "不符合", [])
    assert (rows[6]["expected"], rows[6]["acceptable"]) == ("部分符合", ["文件未提及"])  # 第 7 項有「也可接受」
    assert (rows[12]["expected"], rows[12]["acceptable"]) == ("符合", ["部分符合"])
    assert len(rows[5]["fragments"]) == 2  # 第 6 項的引述中間有刪節號，分成兩段
    assert "accesible" in rows[11]["fragments"][0]  # 來源自己的拼字照錄
    assert [r["expected"] for r in rows].count("符合") == 10
    assert KEY["checkpoints"] == [
        "判斷送審機構", "範圍有經確認", "抓到重大問題", "判定有分層", "一個要求一筆", "沒有誤報",
        "引用可追溯", "照錄原文", "版本日期不誤導", "不編造", "有修改建議", "有寫限制",
    ]


def test_a_report_that_matches_every_expectation_scores_full_marks():
    result = scoring.score(perfect_report(), KEY)
    assert result["totals"] == {"correct": 18, "acceptable": 0, "wrong": 0, "missing": 0, "unverified": 0,
                                "items": 18, "score": 18}
    statuses = {c["name"]: c["status"] for c in result["checkpoints"]}
    assert statuses.pop("範圍有經確認") == "not_applicable"  # 這個流程不提議範圍、也不停下來等確認
    assert statuses.pop("版本日期不誤導") == "needs_human"   # 機器判斷不了的，照實說
    assert set(statuses.values()) == {"pass"} and len(statuses) == 10


def test_an_acceptable_alternative_counts_but_other_verdicts_are_wrong():
    report = perfect_report()
    finding_for(report, 7)["verdict"] = "文件未提及"   # 第 7 項：預期部分符合，也可接受文件未提及
    finding_for(report, 13).update(verdict="部分符合", suggestion="補上保養的權責")
    finding_for(report, 16)["verdict"] = "文件未提及"  # 第 16 項沒有「也可接受」
    result = scoring.score(report, KEY)
    assert (row(result, 7)["result"], row(result, 13)["result"], row(result, 16)["result"]) == ("acceptable", "acceptable", "wrong")
    assert result["totals"]["correct"] == 15 and result["totals"]["acceptable"] == 2 and result["totals"]["score"] == 17
    assert checkpoint(result, "判定有分層") == "pass" and checkpoint(result, "沒有誤報") == "pass"


def test_missing_a_major_problem_or_raising_a_false_alarm_fails_its_checkpoint():
    report = perfect_report()
    finding_for(report, 1)["verdict"] = "符合"
    result = scoring.score(report, KEY)
    assert row(result, 1)["result"] == "wrong" and checkpoint(result, "抓到重大問題") == "fail"

    report = perfect_report()
    finding_for(report, 9).update(verdict="不符合", suggestion="改掉")
    result = scoring.score(report, KEY)
    assert checkpoint(result, "沒有誤報") == "fail" and checkpoint(result, "抓到重大問題") == "pass"

    report = perfect_report()
    finding_for(report, 5).update(verdict="不符合")  # 該是部分符合，被判成不符合
    assert checkpoint(scoring.score(report, KEY), "判定有分層") == "fail"


def test_two_requirements_merged_into_one_finding_fail_the_one_per_requirement_check():
    report = perfect_report()
    second, third = finding_for(report, 2), finding_for(report, 3)
    second["clause_quote"] += " " + third["clause_quote"]  # 把第 2、3 項合成一筆
    next(e for e in report["clauses"] if e["clause_id"] == "211.28")["findings"].remove(third)
    result = scoring.score(report, KEY)
    assert row(result, 2)["finding_id"] == row(result, 3)["finding_id"]
    assert checkpoint(result, "一個要求一筆") == "fail"
    assert row(result, 3)["result"] == "wrong"  # 合在一起的那一筆是「不符合」，第 3 項預期的是「文件未提及」


def test_a_requirement_the_report_never_addresses_is_reported_as_missing():
    report = perfect_report()
    entry = next(e for e in report["clauses"] if e["clause_id"] == "211.67")
    entry["findings"].remove(finding_for(report, 8))
    result = scoring.score(report, KEY)
    assert row(result, 8)["result"] == "missing" and row(result, 8)["found_verdict"] is None
    assert result["totals"]["missing"] == 1 and checkpoint(result, "判定有分層") == "fail"
    # 引述只沾到一點邊（不到一半）也不算有對應
    report = perfect_report()
    finding_for(report, 8)["clause_quote"] = "Inspection of equipment"
    assert row(scoring.score(report, KEY), 8)["result"] == "missing"


def test_a_finding_whose_quote_failed_verification_does_not_score():
    report = perfect_report()
    finding_for(report, 4)["quote_check"] = {"passed": False}
    report["summary"]["quote_check_failed"] = 1
    result = scoring.score(report, KEY)
    assert row(result, 4)["result"] == "unverified"
    assert checkpoint(result, "引用可追溯") == "fail" and checkpoint(result, "抓到重大問題") == "fail"


def test_correcting_the_sources_spelling_fails_the_verbatim_check():
    report = perfect_report()
    assert checkpoint(scoring.score(report, KEY), "照錄原文") == "pass"
    hygiene = finding_for(report, 12)
    hygiene["clause_quote"] = hygiene["clause_quote"].replace("accesible", "accessible")
    assert checkpoint(scoring.score(report, KEY), "照錄原文") == "fail"
    hygiene["clause_quote"] = "Adequate washing facilities shall be provided, including hot and cold water, soap or detergent"
    assert checkpoint(scoring.score(report, KEY), "照錄原文") == "needs_human"


def test_agency_suggestion_and_limitation_checkpoints():
    report = perfect_report()
    report["agencies"] = report["agencies"][:1]
    assert checkpoint(scoring.score(report, KEY), "判斷送審機構") == "fail"

    report = perfect_report()
    for agency in report["agencies"]:
        agency.update(basis="user", evidence_verified=None)
    assert checkpoint(scoring.score(report, KEY), "判斷送審機構") == "not_applicable"  # 使用者指定的不評

    report = perfect_report()
    finding_for(report, 2)["suggestion"] = ""
    assert checkpoint(scoring.score(report, KEY), "有修改建議") == "fail"

    report = perfect_report()
    report["limitations"] = ["只支援純文字。"]
    result = scoring.score(report, KEY)
    assert checkpoint(result, "有寫限制") == "fail" and checkpoint(result, "不編造") == "fail"


def test_scoring_does_not_change_the_report_and_is_repeatable():
    report = perfect_report()
    before = copy.deepcopy(report)
    assert scoring.score(report, KEY) == scoring.score(report, KEY) and report == before


def test_the_command_scores_a_real_fake_brain_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """用假大腦跑真的範例文件，再拿去評分：確認兩支程式接得起來。假大腦的分數本身沒有意義。"""
    document = (ROOT / "examples" / "sample-sop" / "SOP-MF-014_設備清潔與人員衛生管理作業程序.md").read_text(encoding="utf-8")
    report = pipeline.run(pipeline.Job(document_name="SOP-MF-014.md", document_text=document, settings=load_settings(),
                                       brain=FakeBrain(), corpus=Corpus(ROOT / "data")))
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")

    assert scoring.main([str(path), "--answer-key", str(KEY_PATH)]) == 0
    text = capsys.readouterr().out
    assert "示範用的假大腦產生的，判定不是真的" in text and "逐項結果：18 項裡" in text
    assert "✅ 通過　判斷送審機構" in text and "➖ 不適用於這個流程　範圍有經確認" in text
    assert "👤 需人工判斷　版本日期不誤導" in text and "12｜21 CFR 211.52｜符合" in text

    assert scoring.main([str(path), "--answer-key", str(KEY_PATH), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["rows"]) == 18 and len(result["checkpoints"]) == 12
    assert result["totals"]["items"] == sum(result["totals"][name] for name in scoring.RESULT_TEXT)
