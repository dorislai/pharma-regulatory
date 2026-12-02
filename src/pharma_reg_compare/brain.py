"""大腦：流程裡唯二需要判斷力的兩個步驟，由它負責。

「大腦」是一個介面，有兩個方法：判斷送審機構、逐項判定。流程只認這個介面，
所以可以換成不同的實作——真的語言模型（brain_langchain.py），或這個檔案裡的假大腦。

假大腦用固定的關鍵字規則作答：可以重現、完全離線、不花錢。它的用途是把整條流程跑通、
讓測試有東西可以驗證，**它的判定不是真的**——用它產生的報告會在最上面明講這一點。

這個檔案不依賴任何框架，也不呼叫任何語言模型。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from .schema import Clause


class BrainError(Exception):
    """大腦沒辦法作答：沒有設定好、呼叫失敗，或模型拒絕回答。流程會把那一步標成失敗。"""


@dataclass(frozen=True)
class AgencyRequest:
    """「判斷送審機構」這一步交給大腦的資料。"""

    document: str
    candidates: tuple[dict[str, str], ...]  # 每個候選機構：code、name、applies_when


@dataclass(frozen=True)
class JudgeRequest:
    """「逐項判定」這一步交給大腦的資料：文件、使用者的補充說明、這一批條文。"""

    document: str
    note: str
    clauses: tuple[Clause, ...]


class Brain(Protocol):
    name: str      # 報告裡記的名稱：fake、anthropic
    model: str     # 模型名稱
    is_real: bool  # 是不是真的語言模型（假大腦是 False，報告會加上明顯的提醒）

    def identify_agencies(self, request: AgencyRequest) -> Any:
        """回傳符合 schema.agency_schema 的資料；流程會再檢查一次。"""

    def judge(self, request: JudgeRequest) -> Any:
        """回傳符合 schema.JUDGEMENT_SCHEMA 的資料；流程會再檢查一次。"""


# ════════════════════════════════════════════════════════════
# 假大腦
# ════════════════════════════════════════════════════════════

# 文件裡出現這些字，假大腦就認為文件和那個機構有關。
_AGENCY_HINTS = {
    "FDA": ("21 CFR", "FDA", "美國"),
    "TFDA": ("藥物優良製造準則", "藥事法", "TFDA", "食品藥物管理署", "衛生福利部", "國內市場", "台灣", "臺灣"),
}


@dataclass(frozen=True)
class _Topic:
    name: str
    in_clause: tuple[str, ...]    # 條文裡出現這些字（小寫比對），就算談到這個主題
    in_document: tuple[str, ...]  # 文件裡出現這些字，就算文件有寫到這個主題


_TOPICS = (
    _Topic("清潔", ("clean", "sanitiz", "清潔", "清洗"), ("清潔",)),
    _Topic("設備", ("equipment", "utensil", "設備", "器具"), ("設備",)),
    _Topic("人員與衛生", ("personnel", "clothing", "apparel", "hygiene", "illness", "人員", "衛生"), ("人員",)),
    _Topic("紀錄", ("record", " log", "紀錄", "記錄"), ("紀錄",)),
    _Topic("訓練", ("training", "訓練"), ("訓練",)),
    _Topic("洗手與廁所", ("washing", "toilet", "盥洗", "廁所"), ("洗手", "廁所")),
    _Topic("校正", ("calibrat", "校正"), ("校正",)),
    _Topic("取樣與檢驗", ("sampl", "testing", "取樣", "檢驗"), ("取樣", "檢驗")),
)

_NOTICE = "（示範用的假大腦依關鍵字作答，不是真的判讀）"


def _lead(text: str, limit: int = 220) -> str:
    """一段文字的開頭：整段不長就全取，否則在最後一個空白處截斷。截出來的仍是原文裡的連續文字。"""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit)
    return text[: cut if cut > 40 else limit].rstrip()


def _body_lines(document: str) -> list[str]:
    """文件裡有實際內容的每一行，去掉前面的清單符號。"""
    lines = []
    for line in document.splitlines():
        stripped = line.strip().lstrip("-*>").strip()
        if stripped and not set(stripped) <= set("-|: "):
            lines.append(stripped)
    return lines


def _mentions(line: str, hint: str) -> bool:
    """這一行有沒有出現這個關鍵字。英文縮寫要是完整的一個字：「TFDA」裡的 FDA 不算提到 FDA。"""
    if hint.isascii():
        return re.search(rf"(?<![A-Za-z]){re.escape(hint)}(?![A-Za-z])", line) is not None
    return hint in line


class FakeBrain:
    """固定規則的假大腦。同樣的輸入永遠得到同樣的輸出。"""

    name = "fake"
    model = "fake-rules-1"
    is_real = False

    def identify_agencies(self, request: AgencyRequest) -> dict[str, Any]:
        lines = _body_lines(request.document)
        agencies = []
        for candidate in request.candidates:
            hints = _AGENCY_HINTS.get(candidate["code"], ())
            for line in lines:
                hit = next((hint for hint in hints if _mentions(line, hint)), None)
                if hit:
                    agencies.append({
                        "authority": candidate["code"],
                        "evidence_quote": line,
                        "reason": f"文件這一句出現「{hit}」{_NOTICE}",
                    })
                    break
        return {
            "agencies": agencies,
            "explanation": "依關鍵字判斷。" + _NOTICE if agencies else "文件裡沒有出現任何候選機構的關鍵字。" + _NOTICE,
        }

    def judge(self, request: JudgeRequest) -> dict[str, Any]:
        lines = _body_lines(request.document)
        covered = {topic.name: next((line for line in lines if any(word in line for word in topic.in_document)), None)
                   for topic in _TOPICS}
        return {"clauses": [{"clause_id": clause.clause_id, "findings": self._findings(clause, covered)}
                            for clause in request.clauses]}

    def _findings(self, clause: Clause, covered: dict[str, str | None]) -> list[dict[str, str]]:
        paragraphs = [
            line.strip() for line in clause.text.splitlines()
            if line.strip() and not (line.strip().startswith("[") and line.strip().endswith("]"))  # 沿革註記不是要求
        ]
        findings = []
        for paragraph in paragraphs:
            lowered = paragraph.lower()
            topics = [topic for topic in _TOPICS if any(word in lowered for word in topic.in_clause)]
            if not topics:
                continue
            present = [topic for topic in topics if covered[topic.name]]
            names = "、".join(topic.name for topic in topics)
            base = {"requirement": f"和「{names}」有關的要求", "clause_quote": _lead(paragraph)}
            if len(present) == len(topics):
                findings.append({**base, "verdict": "符合", "document_quote": covered[present[0].name],
                                 "reason": f"文件有寫到「{names}」{_NOTICE}", "suggestion": ""})
            elif present:
                missing = "、".join(topic.name for topic in topics if topic not in present)
                findings.append({**base, "verdict": "部分符合", "document_quote": covered[present[0].name],
                                 "reason": f"文件有寫到「{present[0].name}」，但沒有寫到「{missing}」{_NOTICE}",
                                 "suggestion": f"請人工確認文件是否需要補上「{missing}」的規定{_NOTICE}"})
            else:
                findings.append({**base, "verdict": "文件未提及", "document_quote": "",
                                 "reason": f"文件裡沒有出現「{names}」的相關字眼{_NOTICE}",
                                 "suggestion": "請確認這個要求是否寫在其他文件裡。"})
        if findings:
            return findings
        return [{
            "requirement": "整條條文",
            "clause_quote": _lead(paragraphs[0] if paragraphs else clause.heading),
            "verdict": "不適用",
            "document_quote": "",
            "reason": f"這一條沒有對到文件涉及的主題{_NOTICE}",
            "suggestion": "",
        }]
