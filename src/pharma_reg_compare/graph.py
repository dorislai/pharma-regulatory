"""用 LangGraph 當流程外殼：把 pipeline.py 的六個步驟接成一張固定的流程圖。

這裡不含任何比對邏輯——每個節點只是呼叫 pipeline.py 裡同名的函式。所以不裝 LangGraph 時，
pipeline.run() 可以得到完全相同的結果（有測試確認）。用 LangGraph 的好處在之後：
同一張圖可以逐步回報進度、接上中斷與續跑、或接到網頁的後端。

這是一張沒有分支的直線圖：下一步是哪一步由程式決定，不是由語言模型決定。
這個檔案需要選用的相依套件（安裝時加 `--extra agent`）。
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import pipeline
from .pipeline import Job


class CompareState(TypedDict, total=False):
    """在節點之間傳遞的資料。每個節點只回傳它新增的那一部分。"""

    job: Job
    document: dict[str, Any]
    agencies: dict[str, Any]
    clauses: list[Any]
    snapshot: dict[str, Any]
    judgements: dict[str, Any]
    entries: list[dict[str, Any]]
    report: dict[str, Any]


def _read_document(state: CompareState) -> CompareState:
    job = state["job"]
    document = pipeline.step(job, "read_document", lambda: pipeline.read_document(job),
                             lambda d: f"{d['name']}，{d['characters']:,} 個字元")
    return {"document": document}


def _identify_agencies(state: CompareState) -> CompareState:
    job = state["job"]
    return {"agencies": pipeline.step(job, "identify_agencies", lambda: pipeline.identify_agencies(job),
                                      pipeline.describe_agencies)}


def _load_clauses(state: CompareState) -> CompareState:
    job = state["job"]
    clauses, snapshot = pipeline.step(
        job, "load_clauses", lambda: pipeline.load_clauses(job, state["agencies"]["agencies"]),
        lambda r: f"{len(r[0])} 條，快照指紋 {r[1]['fingerprint'][7:19]}",
    )
    return {"clauses": clauses, "snapshot": snapshot}


def _judge(state: CompareState) -> CompareState:
    job, clauses = state["job"], state["clauses"]
    return {"judgements": pipeline.step(job, "judge", lambda: pipeline.judge(job, clauses),
                                        pipeline.describe_judgements, total=len(clauses))}


def _verify_quotes(state: CompareState) -> CompareState:
    job = state["job"]
    return {"entries": pipeline.step(
        job, "verify_quotes", lambda: pipeline.verify_quotes(job, state["clauses"], state["judgements"]),
        pipeline.describe_checks,
    )}


def _write_report(state: CompareState) -> CompareState:
    job = state["job"]
    job.emit("write_report", "started")
    report = pipeline.build_report(job, state["document"], state["agencies"], state["snapshot"], state["entries"])
    job.emit("write_report", "finished")
    report["progress"] = [event.as_dict() for event in job.events]
    return {"report": report}


_NODES = (
    ("read_document", _read_document),
    ("identify_agencies", _identify_agencies),
    ("load_clauses", _load_clauses),
    ("judge", _judge),
    ("verify_quotes", _verify_quotes),
    ("write_report", _write_report),
)


def build_graph() -> Any:
    """六個步驟、五條固定的邊，沒有任何條件分支。"""
    assert [name for name, _ in _NODES] == [code for code, _ in pipeline.STEPS]
    builder = StateGraph(CompareState)
    previous = START
    for name, node in _NODES:
        builder.add_node(name, node)
        builder.add_edge(previous, name)
        previous = name
    builder.add_edge(previous, END)
    return builder.compile()


def run(job: Job) -> dict[str, Any]:
    """用 LangGraph 跑完流程，回傳報告。結果和 pipeline.run() 相同，只有報告裡記的流程外殼不同。"""
    job.engine = "langgraph"
    return build_graph().invoke({"job": job})["report"]
