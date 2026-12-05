"""測試頁面的「一次比對」：在背景執行現有的比對流程、收集進度事件、把報告寫進本機的輸出資料夾。

比對本身完全交給 pharma_reg_compare（pipeline.run，或有裝 LangGraph 時的流程外殼）；這裡沒有任何流程邏輯，
進度也是直接用流程發出的 ProgressEvent，沒有另外一套。

一次只允許跑一個比對（本機測試用）。文件內容只留在記憶體裡、跑完就丟，不會另外存檔；
寫進資料夾的只有報告、評分結果與這次執行的紀錄。每一次比對有自己的資料夾：

    <輸出資料夾>/web-runs/<編號>/report.json   比對報告（結構化資料）
                                 report.md     比對報告（給人看的；設定關掉時沒有）
                                 score.json    用對照表評分的結果（只有範例文件才有）
                                 run.json      這次執行的紀錄：時間、文件名稱、進度事件、結果摘要
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from pharma_reg_compare.brain import BrainError
from pharma_reg_compare.corpus import CorpusError
from pharma_reg_compare.pipeline import Job, PipelineError
from pharma_reg_compare.report import render_markdown
from pharma_reg_compare.settings import SettingsError, changes_from_default

RUNS_FOLDER = "web-runs"
RUN_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
REPORT_FILES = {"json": "report.json", "md": "report.md"}
HISTORY_LIMIT = 200  # 「之前跑過的測試」最多列幾筆（最新的在前）


class Busy(Exception):
    """已經有一個比對在跑。"""

    def __init__(self, running: Run) -> None:
        super().__init__(running.id)
        self.running = running


@dataclass
class Run:
    """一次比對的狀態。進度事件由背景的執行緒寫入、由網頁的請求讀取，所以讀寫都要上鎖。"""

    id: str
    document_name: str
    brain: dict[str, Any]                 # name、model、is_real
    agencies_requested: list[str] | None  # 使用者指定的機構；None 代表自動判斷
    note_given: bool
    settings: dict[str, Any]              # config_version、origin、changes_from_default
    started_at: str
    status: str = "running"               # running、finished、failed
    finished_at: str | None = None
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    # 每一批判定完、核對過引述的結果（流程的 on_findings 原樣交來的）。只給正在看的頁面邊跑邊顯示，
    # 只留在記憶體裡（下一次比對開始就換掉），不寫進 run.json：跑完之後報告就是唯一的依據。
    # 每一批記著它送來時已經有幾則進度事件，送給頁面時才排得回原本的先後
    findings: list[tuple[int, list[dict[str, Any]]]] = field(default_factory=list)
    result: dict[str, Any] | None = None  # 跑完之後的摘要：機構、各判定的筆數、警告、評分
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, event: dict[str, Any]) -> None:
        with self._lock:
            self.events.append(event)

    def add_findings(self, entries: list[dict[str, Any]]) -> None:
        with self._lock:
            self.findings.append((len(self.events), entries))

    def since(self, count: int) -> tuple[list[dict[str, Any]], str, str | None]:
        """第 count 則之後的進度事件，以及此刻的狀態與錯誤訊息（同一把鎖裡讀，不會漏掉最後幾則）。"""
        with self._lock:
            return self.events[count:], self.status, self.error

    def findings_since(self, count: int) -> list[tuple[int, list[dict[str, Any]]]]:
        """第 count 批之後、每一批判定完的結果：（送來時已經有幾則進度事件, 那一批）。"""
        with self._lock:
            return self.findings[count:]

    def finish(self, status: str, at: str, error: str | None, result: dict[str, Any] | None) -> None:
        with self._lock:
            self.status, self.finished_at, self.error, self.result = status, at, error, result

    def public(self, with_events: bool = True) -> dict[str, Any]:
        with self._lock:
            record = {
                "id": self.id, "document_name": self.document_name, "brain": self.brain,
                "agencies_requested": self.agencies_requested, "note_given": self.note_given,
                "settings": self.settings, "started_at": self.started_at, "status": self.status,
                "finished_at": self.finished_at, "error": self.error, "result": self.result,
            }
            if with_events:
                record["events"] = list(self.events)
            return record


class RunManager:
    def __init__(self, out: Path | str, clock: Callable[[], datetime]) -> None:
        self.folder = Path(out) / RUNS_FOLDER
        self._clock = clock
        self._lock = threading.Lock()
        self._current: Run | None = None
        self._threads: list[threading.Thread] = []

    # ── 開始 ────────────────────────────────────────────────────

    def start(self, job: Job, engine: Callable[[Job], dict[str, Any]],
              score: Callable[[dict[str, Any]], dict[str, Any]] | None = None) -> Run:
        """在背景開始一次比對，馬上回傳。已經有一個在跑就丟出 Busy。

        score：報告產生之後要不要用對照表評分（只有範例文件才傳進來）。它只會拿到做好的報告。
        """
        now = self._clock()
        with self._lock:
            if self._current is not None and self._current.status == "running":
                raise Busy(self._current)
            run = Run(
                id=f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}",
                document_name=job.document_name,
                brain={"name": job.brain.name, "model": job.brain.model, "is_real": job.brain.is_real},
                agencies_requested=list(job.agencies) if job.agencies is not None else None,
                note_given=bool(job.note.strip()),
                settings={
                    "config_version": job.settings.config_version, "origin": job.settings.origin,
                    "changes_from_default": changes_from_default(job.settings),
                },
                started_at=now.isoformat(timespec="seconds"),
            )
            self._current = run
        job.on_event = lambda event: run.add(event.as_dict())
        job.on_findings = run.add_findings
        thread = threading.Thread(target=self._work, args=(run, job, engine, score), name=f"compare-{run.id}", daemon=True)
        self._threads = [t for t in self._threads if t.is_alive()] + [thread]
        thread.start()
        return run

    def _work(self, run: Run, job: Job, engine: Callable[[Job], dict[str, Any]],
              score: Callable[[dict[str, Any]], dict[str, Any]] | None) -> None:
        status, error, result = "failed", None, None
        try:
            report = engine(job)
            folder = self.folder / run.id
            folder.mkdir(parents=True, exist_ok=True)
            (folder / REPORT_FILES["json"]).write_text(
                json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if job.settings.write_markdown:
                (folder / REPORT_FILES["md"]).write_text(render_markdown(report), encoding="utf-8")
            result = {
                "agencies": [agency["authority"] for agency in report["agencies"]],
                "summary": report["summary"],
                "warnings": report["warnings"],
                "has_markdown": job.settings.write_markdown,
                "engine": report["engine"],
                "score": None,
            }
            if score is not None:
                scored = score(report)
                (folder / "score.json").write_text(json.dumps(scored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                result["score"] = scored
            status = "finished"
        except (PipelineError, CorpusError, BrainError, SettingsError) as exc:
            error = str(exc)
        except Exception as exc:  # 沒有預期到的錯誤也要讓頁面看得到，不能讓比對卡在「進行中」
            error = f"程式發生沒有預期到的錯誤（{type(exc).__name__}）：{exc}"
        finally:
            finished = self._clock().isoformat(timespec="seconds")
            record = {**run.public(), "status": status, "finished_at": finished, "error": error, "result": result}
            try:  # 先把紀錄寫好，再把狀態改成結束：頁面一看到「結束」，報告與紀錄一定已經在資料夾裡
                folder = self.folder / run.id
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "run.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except OSError as exc:
                if status == "finished":
                    status, error = "failed", f"報告寫不進輸出資料夾：{exc.strerror or exc}"
            run.finish(status, finished, error, result)

    def wait(self, timeout: float = 30.0) -> None:
        """等背景的比對跑完（測試與關閉伺服器時用）。"""
        for thread in list(self._threads):
            thread.join(timeout)

    # ── 查詢 ────────────────────────────────────────────────────

    def running(self) -> Run | None:
        with self._lock:
            return self._current if self._current is not None and self._current.status == "running" else None

    def live(self, run_id: str) -> Run | None:
        """這次啟動以來最近的那一次比對（進行中或剛跑完），用來即時送出進度。"""
        with self._lock:
            return self._current if self._current is not None and self._current.id == run_id else None

    def get(self, run_id: str) -> dict[str, Any] | None:
        if not RUN_ID.fullmatch(run_id):
            return None
        live = self.live(run_id)
        if live is not None:
            return live.public()
        return self._read(self.folder / run_id / "run.json")

    def outcome(self, run_id: str) -> dict[str, Any]:
        """一次比對結束之後，頁面需要的全部東西：這次的紀錄、報告、Markdown 文字、評分。

        報告是從輸出資料夾讀回來的，所以頁面看到的和存下來的是同一份。
        """
        record = self.get(run_id)
        if record is None:
            return {"status": "failed", "error": "找不到這一次比對的紀錄。", "run": None,
                    "report": None, "markdown": None, "score": None}
        payload: dict[str, Any] = {
            "status": record["status"], "error": record.get("error"), "run": record,
            "report": None, "markdown": None, "score": (record.get("result") or {}).get("score"),
        }
        if record["status"] == "finished":
            try:
                payload["report"] = json.loads((self.folder / run_id / REPORT_FILES["json"]).read_text(encoding="utf-8"))
                markdown = self.folder / run_id / REPORT_FILES["md"]
                payload["markdown"] = markdown.read_text(encoding="utf-8") if markdown.is_file() else None
            except (OSError, ValueError) as exc:
                payload.update(status="failed", error=f"報告讀不回來：{exc}", report=None)
        return payload

    def history(self) -> list[dict[str, Any]]:
        """之前跑過的測試，最新的在前。只讀每一次的紀錄檔，不讀整份報告。"""
        records = []
        if self.folder.is_dir():
            names = sorted((p.name for p in self.folder.iterdir() if RUN_ID.fullmatch(p.name)), reverse=True)
            for name in names[:HISTORY_LIMIT]:
                record = self._read(self.folder / name / "run.json")
                if record is not None:
                    records.append(record)
        running = self.running()
        if running is not None:
            records.insert(0, running.public())
        for record in records:
            record.pop("events", None)
            score = (record.get("result") or {}).get("score")
            if score:  # 清單裡只需要總分
                record["result"] = {**record["result"], "score": {"totals": score["totals"]}}
        return records

    def file(self, run_id: str, kind: str) -> Path | None:
        """某一次比對的報告檔；編號不合格式、或檔案不存在，都回傳 None。"""
        if not RUN_ID.fullmatch(run_id) or kind not in REPORT_FILES:
            return None
        path = self.folder / run_id / REPORT_FILES[kind]
        return path if path.is_file() else None

    @staticmethod
    def _read(path: Path) -> dict[str, Any] | None:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) and "id" in record else None
