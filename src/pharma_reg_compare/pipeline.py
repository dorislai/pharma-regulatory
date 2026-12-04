"""比對流程的六個步驟，以及把它們依序跑完的函式。

每個步驟都是普通的 Python 函式，不依賴任何框架：可以單獨呼叫、單獨測試。
run() 照固定順序把它們跑完；graph.py 則是用 LangGraph 把同樣的六個函式串起來。

    ① read_document      讀文件（程式）
    ② identify_agencies  判斷送審機構（大腦；使用者指定時不呼叫大腦）
    ③ load_clauses       取出適用範圍內的全部條文，鎖定版本（程式）
    ④ judge              逐項判定（大腦）
    ⑤ verify_quotes      核對每一段引述（程式）
    ⑥ build_report       寫報告（程式）

流程在每一步開始、結束、失敗時都會發出進度事件。事件裡只有事實（哪一步、狀態、時間、做到第幾條），
沒有模型的思考過程。

逐項判定時，每一批判定完，會把那一批已經核對過引述的結果另外交給 Job.on_findings（有設定才做）：
內容和最後報告裡 clauses 的項目一模一樣（同一個函式做出來的），只是提早送出，讓網頁可以邊比對邊顯示。
最後的報告仍然是唯一的依據。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from pharma_reg_mcp import __version__
from pharma_reg_mcp.library import QUOTE_COMPARISON, match_quote
from pharma_reg_mcp.registry import SOURCES

from .brain import AgencyRequest, Brain, BrainError, JudgeRequest
from .corpus import Corpus
from .schema import VERDICTS, Clause, InvalidOutput, check_agency_output, check_judgement_output
from .settings import Settings, changes_from_default

REPORT_FORMAT = "pharma-reg-compare/report/1"
MAX_DOCUMENT_CHARACTERS = 400_000  # 超過就請使用者先拆開，不會默默截斷

STEPS = (
    ("read_document", "讀文件"),
    ("identify_agencies", "判斷送審機構"),
    ("load_clauses", "取出條文並鎖定版本"),
    ("judge", "逐項判定"),
    ("verify_quotes", "核對引述"),
    ("write_report", "寫報告"),
)
_STEP_INDEX = {code: index for index, (code, _) in enumerate(STEPS, start=1)}
_STEP_NAME = dict(STEPS)

QUOTE_FAILED = "引述核對未通過，需人工確認"
JUDGEMENT_FAILED = "判定失敗，需人工處理"

# 官方全文裡沒有內文的條文（標示為保留 Reserved，或只有標題）：沒有要求可以比對，所以不送給大腦，
# 由程式直接標成「不適用」。這段理由會原樣出現在報告裡。
NO_TEXT_REQUIREMENT = "（這一條在官方全文裡沒有內文）"
NO_TEXT_REASON = (
    "不適用（官方保留／沒有內文）：這一條在官方全文裡標示為保留（Reserved），或只有標題、沒有內文，"
    "沒有可以比對的要求。這是程式依條文內容直接標示的，沒有經過 AI 判定。"
)

# 每一份報告都會列出的限制（設定檔關不掉）
FIXED_LIMITATIONS = (
    "台灣西藥的具體 GMP 要求寫在主管機關參照 PIC/S 訂定的規範（PIC/S GMP）裡，這份規範還沒有收錄，"
    "所以沒有比對。《藥物優良製造準則》第 3 條只指向那份規範，本身不含具體要求。",
    "只支援純文字與 Markdown 文件。圖片、掃描檔、附件，以及文件引用的其他文件（例如作業指導書）都沒有被讀取，"
    "所以「文件未提及」不代表貴單位沒有相關規定。",
    "判定是由語言模型（AI）做的，可能有錯。這是輔助比對的結果，不是法律或合規意見，"
    "必須由具資格的法規或品保人員審閱後才能採用。",
)


class PipelineError(Exception):
    """流程無法繼續：文件不能讀、送審機構判斷不出來、設定和快照對不起來等。"""


@dataclass(frozen=True)
class ProgressEvent:
    """一則進度事件。只有事實，沒有模型的思考內容。"""

    step: str                 # 步驟代號，例如 judge
    index: int                # 第幾步（1–6）
    name: str                 # 步驟名稱
    status: str               # started、progress、finished、failed
    at: str                   # 時間（UTC）
    current: int | None = None  # 做到第幾個
    total: int | None = None    # 總共幾個
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def line(self) -> str:
        """給人看的一行文字。"""
        status = {"started": "開始", "progress": "進行中", "finished": "完成", "failed": "失敗"}[self.status]
        count = f"（第 {self.current}／{self.total}）" if self.current is not None and self.total else ""
        tail = f"：{self.message}" if self.message else ""
        return f"[{self.index}/{len(STEPS)}] {self.name}　{status}{count}{tail}"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Job:
    """一次比對要用到的全部東西。"""

    document_name: str
    document_text: str
    settings: Settings
    brain: Brain
    corpus: Corpus
    note: str = ""                              # 使用者的補充說明（背景資料，不是指示）
    agencies: tuple[str, ...] | None = None     # 使用者指定的送審機構；None 代表由大腦從文件判斷
    on_event: Callable[[ProgressEvent], None] = lambda event: None
    # 每一批判定完、引述核對過的結果（和報告裡 clauses 的項目同一個樣子）。None 代表不需要，就不多核對一次
    on_findings: Callable[[list[dict[str, Any]]], None] | None = None
    clock: Callable[[], datetime] = _utc_now
    engine: str = "plain"                       # 用什麼把步驟串起來：plain 或 langgraph
    # 判斷不出送審機構時，要請使用者改成自己指定。怎麼指定，指令列和網頁的操作不同，
    # 所以這半句話由呼叫的一方給（會接在「請」「可以改」的後面）。預設是指令列的說法
    name_agency_by: str = "用 --agency "
    # 一次比對最多幾條條文（None 代表不限）。公開的示範網站會設上限；超過時怎麼縮小範圍，
    # 指令列和網頁的操作不同，所以那句話也由呼叫的一方給
    max_clauses: int | None = None
    too_many_clauses_hint: str = ""
    events: list[ProgressEvent] = field(default_factory=list)

    def emit(self, step: str, status: str, message: str = "", current: int | None = None,
             total: int | None = None) -> None:
        event = ProgressEvent(step, _STEP_INDEX[step], _STEP_NAME[step], status,
                              self.clock().isoformat(timespec="seconds"), current, total, message)
        self.events.append(event)
        self.on_event(event)


# ════════════════════════════════════════════════════════════
# ① 讀文件
# ════════════════════════════════════════════════════════════


def read_document(job: Job) -> dict[str, Any]:
    text = job.document_text
    if not text.strip():
        raise PipelineError("文件是空的，沒有東西可以比對。")
    if "\x00" in text:
        raise PipelineError("這個檔案看起來不是純文字。目前只支援純文字與 Markdown 文件。")
    if len(text) > MAX_DOCUMENT_CHARACTERS:
        raise PipelineError(
            f"文件有 {len(text):,} 個字元，超過上限 {MAX_DOCUMENT_CHARACTERS:,}。"
            "為了不默默截斷內容，請先把文件拆成幾份分開比對。"
        )
    return {
        "name": job.document_name,
        "sha256": "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "characters": len(text),
        "lines": len(text.splitlines()),
    }


# ════════════════════════════════════════════════════════════
# ② 判斷送審機構
# ════════════════════════════════════════════════════════════


def identify_agencies(job: Job) -> dict[str, Any]:
    """回傳 {"agencies": [...], "explanation": "..."}。判斷不出來就丟出 PipelineError。"""
    configured = job.settings.agencies
    if job.agencies is not None:  # 使用者直接指定：不呼叫大腦
        unknown = [code for code in job.agencies if code not in configured]
        if unknown or not job.agencies:
            raise PipelineError(
                f"指定的送審機構「{'、'.join(unknown) or '（空的）'}」不在設定檔裡。可以用的有：{'、'.join(configured)}。"
            )
        return {
            "agencies": [
                {"authority": code, "name": configured[code].name, "basis": "user",
                 "evidence_quote": None, "reason": "由使用者指定", "evidence_verified": None}
                for code in dict.fromkeys(job.agencies)
            ],
            "explanation": "送審機構由使用者指定，沒有經過 AI 判斷。",
        }

    candidates = tuple(
        {"code": code, "name": agency.name, "applies_when": SOURCES[agency.sources[0].source_id].applies_when}
        for code, agency in configured.items()
    )
    request = AgencyRequest(job.document_text, candidates)
    problems: list[str] = []
    for _ in range(1 + job.settings.retries_on_invalid_output):
        try:
            found, explanation = check_agency_output(job.brain.identify_agencies(request), list(configured))
        except InvalidOutput as exc:
            problems = exc.problems
            continue
        except BrainError as exc:
            raise PipelineError(f"判斷送審機構時大腦沒有作答：{exc} 可以改{job.name_agency_by}直接指定機構。") from exc
        # 依據必須是文件裡逐字存在的句子：由程式核對，不靠大腦自己說
        unverified = [item for item in found if not match_quote(item["evidence_quote"], job.document_text)[0]]
        if unverified:
            problems = [f"機構 {item['authority']} 的依據不是文件裡逐字存在的句子" for item in unverified]
            continue
        if not found:
            raise PipelineError(
                "從文件判斷不出送審機構"
                + (f"（{explanation}）" if explanation else "")
                + f"。請{job.name_agency_by}指定，可以用的有：{'、'.join(configured)}。"
            )
        return {
            "agencies": [
                {"authority": item["authority"], "name": configured[item["authority"]].name, "basis": "document",
                 "evidence_quote": item["evidence_quote"], "reason": item["reason"], "evidence_verified": True}
                for item in found
            ],
            "explanation": explanation,
        }
    raise PipelineError(
        "判斷送審機構的結果沒有通過檢查（" + "；".join(problems) + f"）。請{job.name_agency_by}直接指定機構。"
    )


# ════════════════════════════════════════════════════════════
# ③ 取出條文並鎖定版本
# ════════════════════════════════════════════════════════════


def load_clauses(job: Job, agencies: list[dict[str, Any]]) -> tuple[list[Clause], dict[str, Any]]:
    """回傳（全部要比對的條文, 快照的資訊：指紋、每個法源的範圍與最近一次成功確認的時間）。"""
    clauses: list[Clause] = []
    sources = []
    now = job.clock()
    chosen = [job.settings.agencies[item["authority"]] for item in agencies]
    if job.max_clauses is not None:
        # 先看索引就知道大概幾條：範圍太大時不必真的把幾十 MB 的條文讀進來才拒絕
        sizes = [job.corpus.clause_count(scoped.source_id, scoped.scopes) for agency in chosen for scoped in agency.sources]
        if all(size is not None for size in sizes):
            _require_within_limit(job, sum(sizes))
    for agency in chosen:
        own = job.corpus.clauses_for(agency)
        clauses += own
        for scoped in agency.sources:
            fresh = job.corpus.freshness(scoped.source_id, now, job.settings.stale_after_days)
            sources.append({
                "source_id": scoped.source_id,
                "name": fresh.name,
                "authority": agency.code,
                "scopes": list(scoped.scopes),
                "clauses": sum(1 for clause in own if clause.source_id == scoped.source_id),
                # 其中沒有內文的條文數（21 CFR 標示為保留或只有標題的條文）：由程式直接標成不適用
                "clauses_without_text": sum(
                    1 for clause in own if clause.source_id == scoped.source_id and not clause.text.strip()
                ),
                # 這部法規的附件（表格、附表）：內容沒有收錄，所以沒有比對
                "attachments_not_included": [item["name"] for item in job.corpus.attachments(scoped.source_id)],
                # （21 CFR）這個範圍裡來源有、但沒有收錄的：附錄的標題、有圖的條文
                "not_included": job.corpus.not_included(scoped.source_id, scoped.scopes),
                "last_successful_check_at": fresh.last_successful_check_at,
                "last_check_at": fresh.last_check_at,
                "last_check_result": fresh.last_check_result,
                "days_since_success": fresh.days_since_success,
                "stale": fresh.stale,
            })
    if not clauses:
        raise PipelineError("設定的範圍裡沒有任何條文可以比對。")
    _require_within_limit(job, len(clauses))
    return clauses, {
        "fingerprint": job.corpus.fingerprint,  # 整份快照的指紋（涵蓋每一個條文檔）
        "file_count": len(job.corpus.files),    # 整份快照有幾個條文檔
        "files": job.corpus.files_read,         # 這次比對實際讀取、而且核對過指紋的條文檔
        "stale_after_days": job.settings.stale_after_days,
        "sources": sources,
    }


def _require_within_limit(job: Job, count: int) -> None:
    """超過一次比對的條文上限就停下來，並說明怎麼縮小範圍。沒有設上限時什麼都不做。"""
    if job.max_clauses is not None and count > job.max_clauses:
        raise PipelineError(
            f"這次要比對 {count:,} 條條文，超過一次最多 {job.max_clauses:,} 條的上限。{job.too_many_clauses_hint}".strip()
        )


# ════════════════════════════════════════════════════════════
# ④ 逐項判定
# ════════════════════════════════════════════════════════════


def plan_batches(clauses: list[Clause], size: int) -> list[list[Clause]]:
    """把條文分批：照原本的順序，每批最多 size 條，而且同一批只放同一個法源的條文。"""
    batches: list[list[Clause]] = []
    for clause in clauses:
        if batches and len(batches[-1]) < size and batches[-1][0].source_id == clause.source_id:
            batches[-1].append(clause)
        else:
            batches.append([clause])
    return batches


def _judge_batch(job: Job, batch: list[Clause]) -> dict[str, dict[str, Any]]:
    """判定一批條文。回傳 {條文代號: {"findings": [...]}}，或在失敗時 {條文代號: {"failure": [...]}}。"""
    request = JudgeRequest(job.document_text, job.note, tuple(batch))
    expected = [clause.clause_id for clause in batch]
    problems: list[str] = []
    attempts = 0
    for _ in range(1 + job.settings.retries_on_invalid_output):
        attempts += 1
        try:
            checked = check_judgement_output(job.brain.judge(request), expected)
            return {clause.key: {"findings": checked[clause.clause_id], "attempts": attempts} for clause in batch}
        except InvalidOutput as exc:  # 格式不對：重試
            problems = exc.problems
        except BrainError as exc:     # 大腦沒有作答（呼叫失敗、拒絕回答）：不重試
            problems = [str(exc)]
            break
    return {clause.key: {"failure": problems, "attempts": attempts} for clause in batch}


def judge(job: Job, clauses: list[Clause]) -> dict[str, dict[str, Any]]:
    """把全部條文分批交給大腦判定。同時最多送幾批由設定決定；結果照原本的順序整理，和誰先做完無關。

    沒有內文的條文（官方標示為保留，或只有標題）不送給大腦：由程式直接標成「不適用」。
    """
    results: dict[str, dict[str, Any]] = {}
    blank = [clause for clause in clauses if not clause.text.strip()]
    for clause in blank:
        results[clause.key] = {
            "findings": [{
                "requirement": NO_TEXT_REQUIREMENT, "clause_quote": clause.heading, "verdict": "不適用",
                "document_quote": "", "reason": NO_TEXT_REASON, "suggestion": "",
            }],
            "attempts": 0, "decided_by": "program",
        }
    done = len(blank)
    if blank:
        _share_findings(job, blank, results)
        job.emit("judge", "progress", f"{len(blank)} 條沒有內文，由程式標為不適用", current=done, total=len(clauses))
    batches = plan_batches([clause for clause in clauses if clause.text.strip()], job.settings.clauses_per_batch)
    with ThreadPoolExecutor(max_workers=job.settings.concurrent_batches) as pool:
        for batch, outcome in zip(batches, pool.map(lambda batch: _judge_batch(job, batch), batches)):
            results.update(outcome)
            done += len(batch)
            failed = "failure" in outcome[batch[0].key]
            _share_findings(job, batch, outcome)
            job.emit("judge", "progress", "這一批判定失敗" if failed else "", current=done, total=len(clauses))
    return results


def _share_findings(job: Job, batch: list[Clause], outcome: dict[str, dict[str, Any]]) -> None:
    """一批判定完：先用和第 ⑤ 步同一個函式核對引述，再交給 on_findings（沒有設定就什麼都不做）。"""
    if job.on_findings is not None:
        job.on_findings([checked_entry(job, clause, outcome[clause.key]) for clause in batch])


# ════════════════════════════════════════════════════════════
# ⑤ 核對每一段引述
# ════════════════════════════════════════════════════════════


def verify_quotes(job: Job, clauses: list[Clause], judgements: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """用程式逐字核對每一筆判定的兩段引述。回傳每一條條文連同它的判定與核對結果。

    條文引述要逐字出現在那一條的官方原文裡；文件引述要逐字出現在文件裡。
    核對不過的那一筆不會被拿掉，也不會被默默留著：它會被標成「引述核對未通過，需人工確認」。
    """
    return [checked_entry(job, clause, judgements[clause.key]) for clause in clauses]


def checked_entry(job: Job, clause: Clause, outcome: dict[str, Any]) -> dict[str, Any]:
    """一條條文連同它的判定與引述核對的結果（報告裡 clauses 的一項）。"""
    entry: dict[str, Any] = {
        "source_id": clause.source_id, "authority": clause.authority, "clause_id": clause.clause_id,
        "citation": clause.citation, "heading": clause.heading, "group": clause.group,
        "version_date": clause.version_date, "version_is_record_baseline": clause.version_is_record_baseline,
        "amendment_history_note": clause.amendment_history_note, "checksum": clause.checksum,
        "source_url": clause.source_url, "web_url": clause.web_url,
        # 這一條是誰判定的：brain 是大腦；program 是程式直接標示（官方全文裡沒有內文的條文）
        "decided_by": outcome.get("decided_by", "brain"),
    }
    if "failure" in outcome:
        entry.update(status="judgement_failed", status_text=JUDGEMENT_FAILED,
                     failure=outcome["failure"], attempts=outcome["attempts"], findings=[])
        return entry
    findings = []
    for number, finding in enumerate(outcome["findings"], start=1):
        clause_ok, clause_parts = match_quote(finding["clause_quote"], f"{clause.heading}\n{clause.text}")
        check: dict[str, Any] = {"clause_quote": {"verified": clause_ok, "fragments": clause_parts},
                                 "document_quote": None}
        passed = clause_ok
        if finding["document_quote"]:
            document_ok, document_parts = match_quote(finding["document_quote"], job.document_text)
            check["document_quote"] = {"verified": document_ok, "fragments": document_parts}
            passed = passed and document_ok
        findings.append({
            "id": f"{clause.key}#{number}",
            **finding,
            "quote_check": {"passed": passed, **check},
            "needs_human_review": not passed,
            "status_text": "" if passed else QUOTE_FAILED,
        })
    entry.update(status="judged", status_text="", attempts=outcome["attempts"], findings=findings)
    return entry


# ════════════════════════════════════════════════════════════
# ⑥ 寫報告（整理成一份資料；轉成 Markdown 在 report.py）
# ════════════════════════════════════════════════════════════


def build_report(job: Job, document: dict[str, Any], agencies: dict[str, Any], snapshot: dict[str, Any],
                 entries: list[dict[str, Any]]) -> dict[str, Any]:
    findings = [finding for entry in entries for finding in entry["findings"]]
    passed = [finding for finding in findings if finding["quote_check"]["passed"]]
    unverified = [finding["id"] for finding in findings if not finding["quote_check"]["passed"]]
    failed = [f"{entry['source_id']}:{entry['clause_id']}" for entry in entries if entry["status"] == "judgement_failed"]
    by_source: dict[str, dict[str, int]] = {}
    for entry in entries:
        counts = by_source.setdefault(entry["source_id"], {verdict: 0 for verdict in VERDICTS})
        for finding in entry["findings"]:
            if finding["quote_check"]["passed"]:
                counts[finding["verdict"]] += 1

    warnings: list[str] = []
    if not job.brain.is_real:
        warnings.append(
            "這份報告是用「示範用的假大腦」產生的：判定只依固定的關鍵字規則，不是真的判讀，"
            "不能拿來當作任何合規判斷的依據。它的用途是確認流程每一步都跑得通。"
        )
    for source in snapshot["sources"]:
        if source["stale"]:
            since = (
                f"最近一次成功向官方來源確認是 {source['days_since_success']} 天前（{source['last_successful_check_at']}）"
                if source["last_successful_check_at"] else "從來沒有成功向官方來源確認過"
            )
            warnings.append(
                f"過期警告：{source['name']}（{source['source_id']}）{since}，"
                f"超過設定的 {snapshot['stale_after_days']} 天。這份報告比對的可能不是最新的條文。"
            )
    if unverified:
        warnings.append(f"有 {len(unverified)} 筆判定的引述沒有通過核對，已單獨列出，需要人工確認後才能採用。")
    if failed:
        warnings.append(f"有 {len(failed)} 條條文判定失敗（大腦沒有交回合格的結果），已單獨列出，這些條文等於沒有比對。")

    limitations = list(FIXED_LIMITATIONS)
    scopes = "；".join(f"{source['name']}：{'、'.join(source['scopes'])}（{source['clauses']} 條）"
                      for source in snapshot["sources"])
    limitations.append(f"比對範圍由設定檔決定——{scopes}。範圍以外的條文沒有比對。")
    for source in snapshot["sources"]:
        attachments = source.get("attachments_not_included") or []
        if attachments:
            limitations.append(
                f"《{source['name']}》另有 {len(attachments)} 個附件（表格、附表），官方只提供 PDF 檔，沒有收錄，"
                f"所以沒有比對：{'、'.join(attachments)}。條文裡寫「如附件」「依附表」的要求，實際內容在這些附件裡。"
            )
        if source.get("clauses_without_text"):
            limitations.append(
                f"{source['name']}的比對範圍裡有 {source['clauses_without_text']} 條在官方全文裡沒有內文"
                "（標示為保留，或只有標題）。這些條文沒有送給 AI 判定，由程式直接標成「不適用」，列在不適用的條文裡。"
            )
        missing = source.get("not_included") or {}
        if missing.get("appendices"):
            limitations.append(
                f"{source['name']}的比對範圍裡有 {len(missing['appendices'])} 個附錄（Appendix）沒有收錄，所以沒有比對："
                f"{'；'.join(missing['appendices'])}。"
            )
        if missing.get("images"):
            where = "、".join(f"§ {section}" for section in list(missing["images"])[:12])
            more = f" …等共 {len(missing['images'])} 條" if len(missing["images"]) > 12 else ""
            limitations.append(
                f"{source['name']}的比對範圍裡有 {sum(missing['images'].values())} 張圖沒有收錄（在 {where}{more}）。"
                "這些條文只比對了文字；圖裡的內容（例如標示範例、化學結構式）沒有比對。"
            )
    if any(item["basis"] == "user" for item in agencies["agencies"]):
        limitations.append("送審機構是由使用者指定的，沒有經過 AI 從文件判斷。")
    not_selected = [code for code in job.settings.agencies if code not in {a["authority"] for a in agencies["agencies"]}]
    if not_selected:
        limitations.append(f"沒有比對 {'、'.join(not_selected)} 的法規（文件沒有指向這些機構，或使用者沒有指定）。")
    if not job.brain.is_real:
        limitations.append("這次用的是示範用的假大腦，所有判定都不是真的。")

    return {
        "format": REPORT_FORMAT,
        "generated_at": job.clock().isoformat(timespec="seconds"),
        "tool_version": __version__,
        "engine": job.engine,
        "document": document,
        "note": job.note,
        "brain": {"name": job.brain.name, "model": job.brain.model, "is_real": job.brain.is_real,
                  "prompt_version": job.settings.prompt_version},
        "settings": {
            "config_version": job.settings.config_version, "fingerprint": job.settings.fingerprint,
            "origin": job.settings.origin, "clauses_per_batch": job.settings.clauses_per_batch,
            "concurrent_batches": job.settings.concurrent_batches,
            "retries_on_invalid_output": job.settings.retries_on_invalid_output,
            "effort": job.settings.effort, "stale_after_days": job.settings.stale_after_days,
            "list_not_applicable": job.settings.list_not_applicable,
            # 和內建預設不同的設定（沒有不同就是空的）。讀報告的人要看得出這次不是用預設值跑的
            "changes_from_default": changes_from_default(job.settings),
        },
        "agencies": agencies["agencies"],
        "agency_explanation": agencies["explanation"],
        "snapshot": snapshot,
        "quote_comparison": QUOTE_COMPARISON,
        "warnings": warnings,
        "summary": {
            "clauses": len(entries),
            "findings": len(findings),
            "by_verdict": {verdict: sum(1 for f in passed if f["verdict"] == verdict) for verdict in VERDICTS},
            "quote_check_failed": len(unverified),
            "judgement_failed_clauses": len(failed),
            "by_source": by_source,
        },
        "needs_human_review": {"quote_check_failed": unverified, "judgement_failed": failed},
        "clauses": entries,
        "limitations": limitations,
        "progress": [event.as_dict() for event in job.events],
    }


# ════════════════════════════════════════════════════════════
# 把六步依序跑完
# ════════════════════════════════════════════════════════════


def step(job: Job, code: str, action: Callable[[], Any], describe: Callable[[Any], str] = lambda _: "",
         total: int | None = None) -> Any:
    """執行一個步驟，前後各發一則進度事件；失敗時發出失敗事件再把錯誤往外丟。"""
    job.emit(code, "started", total=total)
    try:
        result = action()
    except Exception as exc:
        job.emit(code, "failed", message=str(exc))
        raise
    job.emit(code, "finished", message=describe(result), current=total, total=total)
    return result


def describe_agencies(result: dict[str, Any]) -> str:
    names = "、".join(item["authority"] for item in result["agencies"])
    return names + ("（使用者指定）" if result["agencies"][0]["basis"] == "user" else "（依文件判斷）")


def describe_judgements(results: dict[str, dict[str, Any]]) -> str:
    failed = sum(1 for outcome in results.values() if "failure" in outcome)
    made = sum(len(outcome.get("findings", [])) for outcome in results.values())
    return f"共 {made} 筆判定" + (f"，另有 {failed} 條判定失敗" if failed else "")


def describe_checks(entries: list[dict[str, Any]]) -> str:
    findings = [finding for entry in entries for finding in entry["findings"]]
    bad = sum(1 for finding in findings if not finding["quote_check"]["passed"])
    return f"{len(findings)} 筆裡有 {bad} 筆沒有通過" if bad else f"{len(findings)} 筆全部通過"


def run(job: Job) -> dict[str, Any]:
    """照固定順序跑完六個步驟，回傳報告（一份可以存成 JSON 的資料）。"""
    job.engine = "plain"
    document = step(job, "read_document", lambda: read_document(job),
                    lambda d: f"{d['name']}，{d['characters']:,} 個字元")
    agencies = step(job, "identify_agencies", lambda: identify_agencies(job), describe_agencies)
    clauses, snapshot = step(job, "load_clauses", lambda: load_clauses(job, agencies["agencies"]),
                             lambda r: f"{len(r[0])} 條，快照指紋 {r[1]['fingerprint'][7:19]}")
    judgements = step(job, "judge", lambda: judge(job, clauses), describe_judgements, total=len(clauses))
    entries = step(job, "verify_quotes", lambda: verify_quotes(job, clauses, judgements), describe_checks)
    job.emit("write_report", "started")
    report = build_report(job, document, agencies, snapshot, entries)
    job.emit("write_report", "finished")
    report["progress"] = [event.as_dict() for event in job.events]
    return report
