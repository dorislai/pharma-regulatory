"""不實際呼叫模型，先估算一次比對會有幾次呼叫、每次大概多大。

用途是事前評估費用與時間（例如網頁後端單次執行的時間上限）。這裡算的是「會送出去的文字有多長」，
這是確定的；換算成 token 數與輸出長度則是粗估，實際數字要以模型供應商的計數為準。
"""

from __future__ import annotations

from typing import Any

from . import prompts
from .corpus import Corpus
from .pipeline import plan_batches
from .settings import Settings

# 粗估用的換算（寫成常數，方便日後依實測調整）
CHARS_PER_TOKEN_LATIN = 3.5       # 英文與符號：大約每 3.5 個字元 1 個 token
TOKENS_PER_CJK_CHARACTER = 1.2    # 中文：大約每個字 1.2 個 token
FINDINGS_PER_CLAUSE = 3           # 假設平均每條條文拆成 3 筆判定
OUTPUT_TOKENS_PER_FINDING = 220   # 假設每筆判定（兩段引述＋理由＋建議）約 220 個 token


def rough_tokens(text: str) -> int:
    cjk = sum(1 for char in text if "㐀" <= char <= "鿿" or "＀" <= char <= "￯")
    return round(cjk * TOKENS_PER_CJK_CHARACTER + (len(text) - cjk) / CHARS_PER_TOKEN_LATIN)


def estimate(settings: Settings, corpus: Corpus, document: str, note: str,
             agencies: tuple[str, ...] | None) -> dict[str, Any]:
    """回傳這次比對的呼叫計畫：每一批有幾條、送出去的文字多長、粗估的 token 數。"""
    codes = list(agencies) if agencies else list(settings.agencies)
    # 沒有內文的條文（官方保留，或只有標題）不會送給模型，由程式直接標成不適用，所以不算進呼叫次數
    clauses = [clause for code in codes for clause in corpus.clauses_for(settings.agencies[code])
               if clause.text.strip()]
    batches = []
    for number, batch in enumerate(plan_batches(clauses, settings.clauses_per_batch), start=1):
        messages = prompts.judge_messages(document, note, batch)
        text = "".join(message["content"] for message in messages)
        batches.append({
            "batch": number,
            "source_id": batch[0].source_id,
            "clauses": len(batch),
            "first": batch[0].clause_id,
            "last": batch[-1].clause_id,
            "clause_characters": sum(len(clause.text) + len(clause.heading) for clause in batch),
            "input_characters": len(text),
            "input_tokens_estimate": rough_tokens(text),
            "output_tokens_estimate": len(batch) * FINDINGS_PER_CLAUSE * OUTPUT_TOKENS_PER_FINDING,
        })
    shared = "".join(m["content"] for m in prompts.judge_messages(document, note, []))
    agency_call = None
    if not agencies:
        candidates = [{"code": code, "name": agency.name, "applies_when": ""} for code, agency in settings.agencies.items()]
        text = "".join(m["content"] for m in prompts.agency_messages(document, candidates))
        agency_call = {"input_characters": len(text), "input_tokens_estimate": rough_tokens(text),
                       "output_tokens_estimate": 300}
    waves = -(-len(batches) // settings.concurrent_batches)  # 無條件進位
    return {
        "agencies": codes,
        "agencies_assumed": not agencies,
        "clauses": len(clauses),
        "clauses_per_batch": settings.clauses_per_batch,
        "concurrent_batches": settings.concurrent_batches,
        "model_calls": len(batches) + (1 if agency_call else 0),
        "agency_call": agency_call,
        "judge_calls": len(batches),
        "waves": waves,
        "repeated_prefix_characters": len(shared),  # 每一批都相同的部分：規則＋文件＋補充說明
        "input_tokens_estimate": sum(b["input_tokens_estimate"] for b in batches) + (agency_call or {}).get("input_tokens_estimate", 0),
        "output_tokens_estimate": sum(b["output_tokens_estimate"] for b in batches) + (agency_call or {}).get("output_tokens_estimate", 0),
        "largest_batch_input_tokens_estimate": max((b["input_tokens_estimate"] for b in batches), default=0),
        "largest_batch_output_tokens_estimate": max((b["output_tokens_estimate"] for b in batches), default=0),
        "assumptions": {
            "chars_per_token_latin": CHARS_PER_TOKEN_LATIN,
            "tokens_per_cjk_character": TOKENS_PER_CJK_CHARACTER,
            "findings_per_clause": FINDINGS_PER_CLAUSE,
            "output_tokens_per_finding": OUTPUT_TOKENS_PER_FINDING,
        },
        "batches": batches,
    }


def render(plan: dict[str, Any]) -> str:
    lines = [
        "這是估算，沒有呼叫任何模型。「字元數」是確定的；token 數與輸出長度是依下列假設粗估的。",
        "",
        f"比對的機構：{'、'.join(plan['agencies'])}" + ("（沒有指定，所以假設設定檔裡的每個機構都比對）" if plan["agencies_assumed"] else ""),
        f"條文：{plan['clauses']} 條；每批 {plan['clauses_per_batch']} 條 → 逐項判定要呼叫模型 {plan['judge_calls']} 次",
    ]
    if plan["agency_call"]:
        lines.append(f"判斷送審機構：另外 1 次（輸入約 {plan['agency_call']['input_tokens_estimate']:,} token）")
    lines += [
        f"合計呼叫模型 {plan['model_calls']} 次；同時最多 {plan['concurrent_batches']} 批 → 逐項判定分 {plan['waves']} 輪跑完",
        f"粗估輸入合計約 {plan['input_tokens_estimate']:,} token，輸出合計約 {plan['output_tokens_estimate']:,} token",
        f"每一批都重複送的部分（規則＋文件＋補充說明）：{plan['repeated_prefix_characters']:,} 個字元",
        "",
        "批次｜法源｜條數｜條號範圍｜條文字元｜送出字元｜粗估輸入 token｜粗估輸出 token",
    ]
    for b in plan["batches"]:
        lines.append(
            f"{b['batch']:>3}｜{b['source_id']}｜{b['clauses']}｜{b['first']}–{b['last']}｜{b['clause_characters']:,}"
            f"｜{b['input_characters']:,}｜{b['input_tokens_estimate']:,}｜{b['output_tokens_estimate']:,}"
        )
    a = plan["assumptions"]
    lines += [
        "",
        f"假設：英文每 {a['chars_per_token_latin']} 個字元 1 個 token；中文每個字 {a['tokens_per_cjk_character']} 個 token；"
        f"每條條文平均 {a['findings_per_clause']} 筆判定；每筆判定約 {a['output_tokens_per_finding']} 個 token（不含模型的思考）。",
    ]
    return "\n".join(lines)
