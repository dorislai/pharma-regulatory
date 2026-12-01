"""大腦輸出的格式，以及格式檢查。

大腦（不管是真的模型還是假大腦）只能交回固定格式的資料。這裡定義那個格式，並逐項檢查：
判定只能是五種之一、該有的欄位都要有、每一條條文都要有結果。
沒通過檢查的輸出不會進到報告裡——流程會重試，再不過就把那一批標成「判定失敗」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# 五種判定（定義見 docs/comparison-procedure.md）
VERDICTS = ("符合", "不符合", "部分符合", "文件未提及", "不適用")
# 這三種判定在說「文件寫了什麼」，所以一定要引出文件原句
NEEDS_DOCUMENT_QUOTE = frozenset({"符合", "不符合", "部分符合"})
# 這兩種判定要附具體的修改建議
NEEDS_SUGGESTION = frozenset({"不符合", "部分符合"})

MAX_FINDINGS_PER_CLAUSE = 40  # 一條條文拆出的要求數上限；超過多半是輸出失控


@dataclass(frozen=True)
class Clause:
    """一條鎖定了版本的條文。"""

    source_id: str
    authority: str            # 這一條屬於哪個機構（FDA、TFDA）
    clause_id: str
    citation: str
    heading: str
    text: str                 # 條文原文，逐字照錄
    version_date: str | None
    checksum: str
    source_url: str           # 這段原文是從哪個官方網址抓的
    web_url: str | None       # 人可以直接打開看的官方頁面
    group: str                # 所屬的 Part／Subpart 或編章
    amendment_history_note: str | None = None      # 來源附的修訂沿革註記（21 CFR）
    version_is_record_baseline: bool | None = None  # 版本日期是不是 eCFR 版本紀錄的起算版本

    @property
    def key(self) -> str:
        return f"{self.source_id}:{self.clause_id}"


class InvalidOutput(Exception):
    """大腦的輸出沒有通過格式檢查。problems 逐條列出哪裡不對。"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("；".join(self.problems))


# ── 交給模型的輸出格式（JSON Schema）。只用最基本的寫法；細部規則由下面的程式檢查。──────


def agency_schema(codes: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "agencies": {
                "type": "array",
                "description": "文件要符合哪些主管機關的法規。判斷不出來就給空清單。",
                "items": {
                    "type": "object",
                    "properties": {
                        "authority": {"type": "string", "enum": list(codes)},
                        "evidence_quote": {
                            "type": "string",
                            "description": "作為依據的文件原句，必須逐字照錄文件裡的文字",
                        },
                        "reason": {"type": "string", "description": "為什麼這句話指向這個機構"},
                    },
                    "required": ["authority", "evidence_quote", "reason"],
                    "additionalProperties": False,
                },
            },
            "explanation": {"type": "string", "description": "整體說明；判斷不出來時寫原因"},
        },
        "required": ["agencies", "explanation"],
        "additionalProperties": False,
    }


JUDGEMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "clauses": {
            "type": "array",
            "description": "這一批的每一條條文各一筆，不可以漏、不可以多。",
            "items": {
                "type": "object",
                "properties": {
                    "clause_id": {"type": "string", "description": "條號，照給定的寫法"},
                    "findings": {
                        "type": "array",
                        "description": "這一條裡的每個要求各一筆。整條都不適用時給一筆「不適用」。",
                        "items": {
                            "type": "object",
                            "properties": {
                                "requirement": {"type": "string", "description": "這個要求是什麼（一句話）"},
                                "clause_quote": {"type": "string", "description": "條文原文裡對應這個要求的句子，逐字照錄"},
                                "verdict": {"type": "string", "enum": list(VERDICTS)},
                                "document_quote": {
                                    "type": "string",
                                    "description": "文件裡對應的原句，逐字照錄；文件未提及或不適用時給空字串",
                                },
                                "reason": {"type": "string", "description": "為什麼是這個判定；文件和要求差在哪裡"},
                                "suggestion": {
                                    "type": "string",
                                    "description": "具體、可以照著做的修改建議；不符合與部分符合必填，其餘可給空字串",
                                },
                            },
                            "required": ["requirement", "clause_quote", "verdict", "document_quote", "reason", "suggestion"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["clause_id", "findings"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["clauses"],
    "additionalProperties": False,
}


# ── 格式檢查 ────────────────────────────────────────────────────


def _string(item: dict[str, Any], key: str) -> str | None:
    value = item.get(key)
    return value.strip() if isinstance(value, str) else None


def check_agency_output(raw: Any, codes: list[str]) -> tuple[list[dict[str, str]], str]:
    """檢查「判斷送審機構」的輸出。回傳（機構清單, 整體說明）；不合格就丟出 InvalidOutput。"""
    if not isinstance(raw, dict) or not isinstance(raw.get("agencies"), list):
        raise InvalidOutput(["輸出不是預期的格式（應該是含有 agencies 清單的物件）"])
    problems: list[str] = []
    found: list[dict[str, str]] = []
    for index, item in enumerate(raw["agencies"], start=1):
        if not isinstance(item, dict):
            problems.append(f"第 {index} 個機構不是物件")
            continue
        authority, quote, reason = (_string(item, key) for key in ("authority", "evidence_quote", "reason"))
        if authority not in codes:
            problems.append(f"第 {index} 個機構「{item.get('authority')}」不在可以選的機構裡（{'、'.join(codes)}）")
        elif any(existing["authority"] == authority for existing in found):
            problems.append(f"機構 {authority} 出現了兩次")
        elif not quote:
            problems.append(f"機構 {authority} 沒有引出文件原句當依據")
        elif not reason:
            problems.append(f"機構 {authority} 沒有寫理由")
        else:
            found.append({"authority": authority, "evidence_quote": quote, "reason": reason})
    if problems:
        raise InvalidOutput(problems)
    explanation = raw.get("explanation")
    return found, explanation.strip() if isinstance(explanation, str) else ""


def check_judgement_output(raw: Any, expected: list[str]) -> dict[str, list[dict[str, str]]]:
    """檢查「逐項判定」的輸出。回傳 {條號: [判定, ...]}；不合格就丟出 InvalidOutput。

    expected 是這一批送出去的條號：每一條都要剛好有一筆結果，不能漏、不能多、不能重複。
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("clauses"), list):
        raise InvalidOutput(["輸出不是預期的格式（應該是含有 clauses 清單的物件）"])
    problems: list[str] = []
    results: dict[str, list[dict[str, str]]] = {}
    for entry in raw["clauses"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("clause_id"), str):
            problems.append("有一筆結果沒有條號")
            continue
        clause_id = entry["clause_id"].strip()
        if clause_id not in expected:
            problems.append(f"出現了沒有送出去的條號「{clause_id}」")
            continue
        if clause_id in results:
            problems.append(f"條號 {clause_id} 出現了兩次")
            continue
        findings = entry.get("findings")
        if not isinstance(findings, list) or not findings:
            problems.append(f"{clause_id} 沒有任何判定")
            continue
        if len(findings) > MAX_FINDINGS_PER_CLAUSE:
            problems.append(f"{clause_id} 有 {len(findings)} 筆判定，超過上限 {MAX_FINDINGS_PER_CLAUSE}")
            continue
        checked = []
        for number, finding in enumerate(findings, start=1):
            where = f"{clause_id} 的第 {number} 筆"
            if not isinstance(finding, dict):
                problems.append(f"{where}不是物件")
                continue
            requirement, clause_quote, verdict, document_quote, reason, suggestion = (
                _string(finding, key)
                for key in ("requirement", "clause_quote", "verdict", "document_quote", "reason", "suggestion")
            )
            if verdict not in VERDICTS:
                problems.append(f"{where}的判定「{finding.get('verdict')}」不是五種判定之一")
                continue
            if not requirement:
                problems.append(f"{where}沒有寫是哪個要求")
            if not clause_quote:
                problems.append(f"{where}沒有條文原文引述")
            if not reason:
                problems.append(f"{where}沒有寫理由")
            if verdict in NEEDS_DOCUMENT_QUOTE and not document_quote:
                problems.append(f"{where}判為「{verdict}」卻沒有引出文件原句")
            if verdict in NEEDS_SUGGESTION and not suggestion:
                problems.append(f"{where}判為「{verdict}」卻沒有修改建議")
            checked.append({
                "requirement": requirement or "",
                "clause_quote": clause_quote or "",
                "verdict": verdict,
                "document_quote": document_quote or "",
                "reason": reason or "",
                "suggestion": suggestion or "",
            })
        results[clause_id] = checked
    missing = [clause_id for clause_id in expected if clause_id not in results]
    if missing and not problems:
        problems.append(f"漏了 {len(missing)} 條沒有判定：{'、'.join(missing[:8])}")
    elif missing:
        problems.append(f"另外有 {len(missing)} 條沒有結果")
    if problems:
        raise InvalidOutput(problems)
    return results
