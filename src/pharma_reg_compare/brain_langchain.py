"""真大腦的接線：透過 LangChain 的 chat model 介面呼叫語言模型。

LangChainBrain 接受任何 LangChain 的 chat model，所以要換模型供應商，只要換掉傳進來的那個物件。
build_anthropic_brain 是其中一種：Anthropic 的模型，金鑰只從環境變數 ANTHROPIC_API_KEY 讀。

這個檔案需要選用的相依套件（安裝時加 `--extra agent`）。只有在命令列明確指定 `--brain anthropic`
時才會被載入；呼叫模型會產生費用。

輸出一律用模型的結構化輸出功能（指定 JSON 格式），回來之後流程還會再用程式檢查一次。
"""

from __future__ import annotations

import os
from typing import Any

from . import prompts
from .brain import AgencyRequest, BrainError, JudgeRequest
from .schema import JUDGEMENT_SCHEMA, InvalidOutput, agency_schema
from .settings import Settings

API_KEY_ENV = "ANTHROPIC_API_KEY"
REQUEST_TIMEOUT_SECONDS = 600.0  # 單次呼叫最多等多久


class LangChainBrain:
    """把兩個步驟接到一個 LangChain chat model 上。"""

    is_real = True

    def __init__(self, chat_model: Any, *, name: str, model: str, method: str = "json_schema") -> None:
        self._chat = chat_model
        self._method = method  # json_schema：用模型原生的結構化輸出，不靠「強迫呼叫工具」（較新的模型不支援後者）
        self.name = name
        self.model = model

    def identify_agencies(self, request: AgencyRequest) -> Any:
        codes = [candidate["code"] for candidate in request.candidates]
        messages = prompts.agency_messages(request.document, list(request.candidates))
        return self._ask(agency_schema(codes), messages)

    def judge(self, request: JudgeRequest) -> Any:
        messages = prompts.judge_messages(request.document, request.note, list(request.clauses))
        return self._ask(JUDGEMENT_SCHEMA, messages)

    def _ask(self, schema: dict[str, Any], messages: list[dict[str, str]]) -> Any:
        from langchain_core.exceptions import ModelRefusalError

        # title 與 description 是 LangChain 轉換格式時需要的；內容規則都在 schema 本身
        named = {"title": "output", "description": "依指定欄位輸出", **schema}
        runnable = self._chat.with_structured_output(named, method=self._method, include_raw=True)
        try:
            result = runnable.invoke([(message["role"], message["content"]) for message in messages])
        except ModelRefusalError as exc:
            raise BrainError("模型拒絕回答這個請求。") from exc
        except Exception as exc:  # 連線、額度、認證等問題：都算這一步失敗，由流程標記
            raise BrainError(f"呼叫模型失敗（{type(exc).__name__}）：{str(exc)[:200]}") from exc

        raw = result.get("raw")
        stop_reason = (getattr(raw, "response_metadata", None) or {}).get("stop_reason")
        error = result.get("parsing_error")
        if stop_reason == "refusal" or isinstance(error, ModelRefusalError):
            raise BrainError("模型拒絕回答這個請求。")
        if stop_reason == "max_tokens":
            raise InvalidOutput(["模型的輸出在中途被截斷（達到輸出長度上限），不是完整的結果"])
        if error is not None or result.get("parsed") is None:
            raise InvalidOutput([f"模型的輸出無法解析成指定的 JSON 格式（{type(error).__name__}）"])
        return result["parsed"]


def build_anthropic_brain(
    settings: Settings, *, chat_class: Any = None, environment: Any = None
) -> LangChainBrain:
    """建立接到 Anthropic 模型的大腦。模型名稱與思考深度來自設定檔；金鑰只從環境變數讀。

    chat_class 與 environment 只給測試用（換成替身，不真的建立連線）。
    """
    environment = os.environ if environment is None else environment
    if not environment.get(API_KEY_ENV):
        raise BrainError(
            f"沒有設定環境變數 {API_KEY_ENV}，無法使用真的模型。金鑰只從這個環境變數讀取，"
            "不會寫進設定檔或專案裡。只是想把流程跑一遍的話，請改用 --brain fake（不花錢）。"
        )
    if chat_class is None:
        try:
            from langchain_anthropic import ChatAnthropic as chat_class
        except ImportError as exc:
            raise BrainError(
                "使用真的模型需要選用的相依套件，請先安裝：uv sync --extra agent"
            ) from exc
    chat = chat_class(
        model=settings.model,
        max_tokens=settings.max_output_tokens,
        reasoning_effort=settings.effort,
        streaming=True,  # 輸出可能很長：用串流避免單次請求逾時
        timeout=REQUEST_TIMEOUT_SECONDS,
        max_retries=2,
    )
    return LangChainBrain(chat, name="anthropic", model=settings.model)
