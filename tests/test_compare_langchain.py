"""選用的兩塊：LangGraph 的流程外殼，以及透過 LangChain 接真大腦的接線。

這個檔案需要選用的相依套件（uv sync --extra agent）；沒有安裝時整個檔案會被略過。
這裡不呼叫任何真的模型：LangChain 那一段用一個照劇本回話的 chat model 替身，
Anthropic 那一段只檢查「會用什麼參數建立模型物件」，不建立連線。
"""

from __future__ import annotations

import json
from operator import itemgetter
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("langchain_core")

from langchain_core.exceptions import ModelRefusalError  # noqa: E402
from langchain_core.language_models.chat_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage  # noqa: E402
from langchain_core.output_parsers import JsonOutputParser  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatResult  # noqa: E402
from langchain_core.runnables import RunnableMap, RunnablePassthrough  # noqa: E402

from conftest import SAMPLE_DOCUMENT, compare_job, compare_settings  # noqa: E402
from pharma_reg_compare import graph, pipeline, prompts  # noqa: E402
from pharma_reg_compare.brain import AgencyRequest, BrainError, FakeBrain, JudgeRequest  # noqa: E402
from pharma_reg_compare.brain_langchain import LangChainBrain, build_anthropic_brain  # noqa: E402
from pharma_reg_compare.schema import JUDGEMENT_SCHEMA, InvalidOutput, check_judgement_output  # noqa: E402
from pharma_reg_compare.settings import load_settings  # noqa: E402

# ══ LangGraph：同樣的六個步驟，同樣的結果 ══════════════════════


def test_the_graph_is_a_straight_line_of_the_same_six_steps():
    drawn = graph.build_graph().get_graph()
    steps = [code for code, _ in pipeline.STEPS]
    assert [name for name in drawn.nodes if not name.startswith("__")] == steps
    edges = [(edge.source, edge.target) for edge in drawn.edges]
    assert sorted(edges) == sorted(zip(["__start__", *steps], [*steps, "__end__"])) and len(edges) == 7
    assert not any(edge.conditional for edge in drawn.edges)  # 沒有分支：下一步是哪一步不由模型決定


def test_langgraph_and_plain_python_give_the_same_report(snapshot_dir: Path):
    plain = pipeline.run(compare_job(snapshot_dir, note="這份只在台灣販售。"))
    wrapped = graph.run(compare_job(snapshot_dir, note="這份只在台灣販售。"))
    assert plain["engine"] == "plain" and wrapped["engine"] == "langgraph"
    plain.pop("engine"), wrapped.pop("engine")
    assert json.dumps(plain, ensure_ascii=False, sort_keys=True) == json.dumps(wrapped, ensure_ascii=False, sort_keys=True)


def test_the_graph_emits_the_same_progress_events_and_stops_on_failure(snapshot_dir: Path):
    seen = []
    graph.run(compare_job(snapshot_dir, agencies=("FDA",), on_event=seen.append))
    assert [e.step for e in seen if e.status == "finished"] == [code for code, _ in pipeline.STEPS]
    assert [(e.current, e.total) for e in seen if e.status == "progress"] == [(4, 13), (8, 13), (12, 13), (13, 13)]

    job = compare_job(snapshot_dir, document="# 會議紀錄\n\n今天討論了午餐。\n")
    with pytest.raises(pipeline.PipelineError, match="判斷不出送審機構"):
        graph.run(job)
    assert job.events[-1].status == "failed" and not any(e.step == "judge" for e in job.events)


# ══ LangChain：真大腦的接線（用替身，不呼叫模型）═══════════════


class ScriptedChat(BaseChatModel):
    """照劇本回話的 chat model。它是真的 LangChain chat model，所以訊息會經過 LangChain 正常的轉換。"""

    replies: list[Any]
    seen: list[list[BaseMessage]] = []
    structured: list[dict[str, Any]] = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self.seen.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return ChatResult(generations=[ChatGeneration(message=reply)])

    def with_structured_output(self, schema: Any, *, include_raw: bool = False, method: str = "", **kwargs: Any) -> Any:
        # 和 langchain-anthropic 的 json_schema 做法同一個形狀：原始回覆＋解析結果＋解析錯誤
        self.structured.append({"schema": schema, "method": method, "include_raw": include_raw})
        assigned = RunnablePassthrough.assign(parsed=itemgetter("raw") | JsonOutputParser(), parsing_error=lambda _: None)
        fallback = RunnablePassthrough.assign(parsed=lambda _: None)
        return RunnableMap(raw=self) | assigned.with_fallbacks([fallback], exception_key="parsing_error")


def chat(*replies: Any) -> ScriptedChat:
    return ScriptedChat(replies=list(replies), seen=[], structured=[])


def brain_with(*replies: Any) -> tuple[LangChainBrain, ScriptedChat]:
    model = chat(*replies)
    return LangChainBrain(model, name="scripted", model="scripted-1"), model


def judge_request(snapshot_dir: Path) -> JudgeRequest:
    clauses = compare_job(snapshot_dir).corpus.clauses_for(compare_settings().agencies["FDA"])[:2]
    return JudgeRequest(SAMPLE_DOCUMENT, "這份只在台灣販售。", tuple(clauses))


def test_the_brain_sends_a_system_and_a_user_message_and_asks_for_structured_output(snapshot_dir: Path):
    request = judge_request(snapshot_dir)
    answer = FakeBrain().judge(request)
    brain, model = brain_with(AIMessage(content=json.dumps(answer, ensure_ascii=False)))
    result = brain.judge(request)
    assert check_judgement_output(result, [c.clause_id for c in request.clauses])  # 回來的資料通過流程的格式檢查

    [messages] = model.seen
    assert [type(m) for m in messages] == [SystemMessage, HumanMessage]
    assert messages[0].content == prompts.JUDGE_SYSTEM  # 規則只在系統訊息
    assert SAMPLE_DOCUMENT in messages[1].content and "這份只在台灣販售。" in messages[1].content
    assert SAMPLE_DOCUMENT not in messages[0].content
    [asked] = model.structured
    assert asked["method"] == "json_schema" and asked["include_raw"] is True  # 模型原生的結構化輸出，不是強迫呼叫工具
    assert asked["schema"]["properties"] == JUDGEMENT_SCHEMA["properties"] and asked["schema"]["title"] == "output"

    brain, model = brain_with(AIMessage(content=json.dumps(
        {"agencies": [{"authority": "FDA", "evidence_quote": "外銷美國", "reason": "市場"}], "explanation": ""}, ensure_ascii=False)))
    candidates = ({"code": "FDA", "name": "FDA", "applies_when": "…"}, {"code": "TFDA", "name": "TFDA", "applies_when": "…"})
    assert brain.identify_agencies(AgencyRequest(SAMPLE_DOCUMENT, candidates))["agencies"][0]["authority"] == "FDA"
    assert model.seen[0][0].content == prompts.AGENCY_SYSTEM
    assert model.structured[0]["schema"]["properties"]["agencies"]["items"]["properties"]["authority"]["enum"] == ["FDA", "TFDA"]


def test_output_that_is_not_the_requested_json_counts_as_invalid(snapshot_dir: Path):
    brain, _ = brain_with(AIMessage(content="好的，以下是我的判定：全部符合。"))
    with pytest.raises(InvalidOutput, match="無法解析成指定的 JSON 格式"):
        brain.judge(judge_request(snapshot_dir))

    truncated = AIMessage(content='{"clauses": [', response_metadata={"stop_reason": "max_tokens"})
    brain, _ = brain_with(truncated)
    with pytest.raises(InvalidOutput, match="在中途被截斷"):
        brain.judge(judge_request(snapshot_dir))


def test_a_refusal_or_a_failed_call_is_reported_as_the_brain_not_answering(snapshot_dir: Path):
    brain, _ = brain_with(AIMessage(content="", response_metadata={"stop_reason": "refusal"}))
    with pytest.raises(BrainError, match="模型拒絕回答"):
        brain.judge(judge_request(snapshot_dir))
    brain, _ = brain_with(ModelRefusalError("refused"))
    with pytest.raises(BrainError, match="模型拒絕回答"):
        brain.judge(judge_request(snapshot_dir))
    brain, _ = brain_with(ConnectionError("network is down"))
    with pytest.raises(BrainError, match="呼叫模型失敗（ConnectionError）：network is down"):
        brain.judge(judge_request(snapshot_dir))


def test_the_whole_flow_runs_on_a_langchain_brain_with_retry_and_quote_checks(snapshot_dir: Path):
    """整條流程接上 LangChain 大腦：第一次回了不是 JSON 的東西 → 重試；回來的引述照樣由程式核對。"""
    job = compare_job(snapshot_dir, settings=compare_settings(**{"clauses_per_batch = 4": "clauses_per_batch = 50",
                                                                 "concurrent_batches = 2": "concurrent_batches = 1"}),
                      agencies=("FDA",))
    clauses = job.corpus.clauses_for(job.settings.agencies["FDA"])
    answer = FakeBrain().judge(JudgeRequest(SAMPLE_DOCUMENT, "", tuple(clauses)))
    answer["clauses"][0]["findings"][0]["clause_quote"] = "This text does not appear in the clause."
    job.brain, model = brain_with(AIMessage(content="抱歉，我先說明一下……"),
                                  AIMessage(content=json.dumps(answer, ensure_ascii=False)))
    report = pipeline.run(job)
    assert len(model.seen) == 2 and report["clauses"][0]["attempts"] == 2
    assert report["brain"] == {"name": "scripted", "model": "scripted-1", "is_real": True,
                               "prompt_version": prompts.PROMPT_VERSION}
    assert report["summary"]["judgement_failed_clauses"] == 0 and report["summary"]["quote_check_failed"] == 1
    assert not any("假大腦" in warning for warning in report["warnings"])


# ══ Anthropic 的接線：只看參數，不建立連線 ═════════════════════


class RecordingChatClass:
    """假裝是 ChatAnthropic 的類別：只記下建立時收到的參數。"""

    created: list[dict[str, Any]] = []

    def __init__(self, **kwargs: Any) -> None:
        type(self).created.append(kwargs)


def test_the_anthropic_brain_is_built_from_settings_and_takes_the_key_only_from_the_environment():
    RecordingChatClass.created = []
    settings = load_settings()
    brain = build_anthropic_brain(settings, chat_class=RecordingChatClass,
                                  environment={"ANTHROPIC_API_KEY": "placeholder-not-a-real-key"})
    [created] = RecordingChatClass.created
    assert created == {"model": "claude-opus-5-5", "max_tokens": 32000, "reasoning_effort": "high",
                       "streaming": True, "timeout": 600.0, "max_retries": 2}
    assert not any("key" in name.lower() for name in created)  # 金鑰不經過我們的程式傳遞：由函式庫自己從環境變數讀
    assert "temperature" not in created  # 這個模型不接受取樣參數
    assert (brain.name, brain.model, brain.is_real) == ("anthropic", "claude-opus-5-5", True)


def test_without_the_key_in_the_environment_no_model_object_is_even_created():
    RecordingChatClass.created = []
    with pytest.raises(BrainError) as error:
        build_anthropic_brain(load_settings(), chat_class=RecordingChatClass, environment={})
    assert "沒有設定環境變數 ANTHROPIC_API_KEY" in str(error.value) and "--brain fake" in str(error.value)
    assert RecordingChatClass.created == []


def test_the_real_chat_class_accepts_these_parameters():
    """用真的 ChatAnthropic 類別檢查欄位名稱都存在（只看類別的欄位定義，不建立物件、不連線）。"""
    from langchain_anthropic import ChatAnthropic

    fields = ChatAnthropic.model_fields
    aliases = {field.alias for field in fields.values() if field.alias} | set(fields)
    for name in ("model", "max_tokens", "reasoning_effort", "streaming", "timeout", "max_retries"):
        assert name in aliases, name
    import inspect

    assert "json_schema" in str(inspect.signature(ChatAnthropic.with_structured_output))
