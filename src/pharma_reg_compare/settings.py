"""讀取並檢查比對流程的設定檔（TOML）。

可以調整的東西都集中在設定檔裡，之後的管理後台改的也是這一份。
檢查的重點：打錯的鍵名要擋下來（不能默默忽略）、數值要在合理範圍內，
以及三個鎖住的步驟——引述核對、版本鎖定、報告裡的限制說明——不可以被關掉。
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from pharma_reg_mcp.registry import SOURCES

from .prompts import AVAILABLE_PROMPT_VERSIONS

EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")

# 可以調整的數值各自允許的範圍（最小、最大）。檢查和給人看的說明都用這一份。
LIMITS = {
    "stale_after_days": (1, 365),
    "max_output_tokens": (1024, 128000),
    "clauses_per_batch": (1, 50),
    "concurrent_batches": (1, 16),
    "retries_on_invalid_output": (0, 3),
}

# 每個可調項目給人看的名稱。報告列出「和內建預設不同的設定」時用，設定頁面也用同一份。
LABELS = {
    "stale_after_days": "快照幾天沒更新算過期",
    "model": "模型",
    "effort": "思考深度",
    "max_output_tokens": "每次呼叫的輸出上限",
    "prompt_version": "提示詞版本",
    "clauses_per_batch": "每批送幾條條文",
    "concurrent_batches": "同時最多送幾批",
    "retries_on_invalid_output": "輸出格式不合時重試幾次",
    "write_markdown": "另外寫一份 Markdown 報告",
    "list_not_applicable": "逐筆列出不適用的條文",
}

# 鎖住的步驟：設定檔關不掉。值是「為什麼不能關」，會出現在錯誤訊息裡。
LOCKED_STEPS = {
    "verify_quotes": "報告裡的每一段引述都必須由程式逐字核對，否則無法保證引述真的出自條文或文件",
    "lock_versions": "報告必須記下比對的是哪個版本的條文與哪一份快照，否則結果無法重現、也無法查證",
    "limitations_section": "報告必須寫明這次比對的限制，否則讀報告的人會誤以為比對是完整的",
}


class SettingsError(Exception):
    """設定檔有問題：格式不對、有不認得的項目、數值不合理，或想關掉鎖住的步驟。"""


@dataclass(frozen=True)
class SourceScope:
    source_id: str
    scopes: tuple[str, ...]  # 21 CFR：Part 編號；台灣法規：章節名稱的開頭，"*" 代表整部


@dataclass(frozen=True)
class Agency:
    code: str  # FDA、TFDA
    name: str
    sources: tuple[SourceScope, ...]


@dataclass(frozen=True)
class Settings:
    config_version: str
    fingerprint: str  # 整個設定檔內容的指紋
    origin: str       # 設定是從哪裡讀的（內建預設，或檔名）
    stale_after_days: int
    model: str
    effort: str
    max_output_tokens: int
    prompt_version: str
    clauses_per_batch: int
    concurrent_batches: int
    retries_on_invalid_output: int
    write_markdown: bool
    list_not_applicable: bool
    agencies: dict[str, Agency]


def default_settings_bytes() -> bytes:
    """套件內建的預設設定檔。"""
    return resources.files(__package__).joinpath("pipeline.toml").read_bytes()


def load_settings(path: Path | str | None = None) -> Settings:
    """讀設定檔；不指定就用內建預設。任何一項沒通過檢查都會丟出 SettingsError，並說明原因。"""
    if path is None:
        raw, origin = default_settings_bytes(), "內建預設（pipeline.toml）"
    else:
        try:
            raw, origin = Path(path).read_bytes(), Path(path).name
        except OSError as exc:
            raise SettingsError(f"讀不到設定檔 {Path(path).name}：{exc.strerror or exc}") from exc
    return parse_settings(raw, origin)


def parse_settings(raw: bytes, origin: str = "（記憶體中的設定）") -> Settings:
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise SettingsError(f"設定檔不是合法的 TOML：{exc}") from exc

    _only(document, {"config_version", "snapshot", "brain", "steps", "locked", "agencies"}, "設定檔")
    version = document.get("config_version")
    if not isinstance(version, str) or not version.strip():
        raise SettingsError("設定檔缺少 config_version（設定檔的版本，文字）。")

    snapshot = _section(document, "snapshot", {"stale_after_days"})
    brain = _section(document, "brain", {
        "model", "effort", "max_output_tokens", "prompt_version",
        "clauses_per_batch", "concurrent_batches", "retries_on_invalid_output",
    })
    steps = _section(document, "steps", {"write_markdown", "list_not_applicable"}, locked_hint=True)
    _check_locked(document.get("locked", {}))

    effort = _text(brain, "effort", "brain")
    if effort not in EFFORT_LEVELS:
        raise SettingsError(f"[brain] effort 必須是 {'、'.join(EFFORT_LEVELS)} 之一，讀到的是「{effort}」。")
    prompt_version = _text(brain, "prompt_version", "brain")
    if prompt_version not in AVAILABLE_PROMPT_VERSIONS:
        raise SettingsError(
            f"[brain] prompt_version「{prompt_version}」不是程式裡有的提示詞版本"
            f"（目前有：{'、'.join(AVAILABLE_PROMPT_VERSIONS)}）。"
        )

    return Settings(
        config_version=version.strip(),
        fingerprint="sha256:" + hashlib.sha256(raw).hexdigest(),
        origin=origin,
        stale_after_days=_whole(snapshot, "stale_after_days", "snapshot"),
        model=_text(brain, "model", "brain"),
        effort=effort,
        max_output_tokens=_whole(brain, "max_output_tokens", "brain"),
        prompt_version=prompt_version,
        clauses_per_batch=_whole(brain, "clauses_per_batch", "brain"),
        concurrent_batches=_whole(brain, "concurrent_batches", "brain"),
        retries_on_invalid_output=_whole(brain, "retries_on_invalid_output", "brain"),
        write_markdown=_flag(steps, "write_markdown", "steps"),
        list_not_applicable=_flag(steps, "list_not_applicable", "steps"),
        agencies=_agencies(document.get("agencies")),
    )


def as_document(settings: Settings) -> dict[str, Any]:
    """把一份設定轉回設定檔的結構（和 TOML 檔的段落、鍵名一一對應）。設定頁面顯示與送回的就是這個結構。"""
    return {
        "snapshot": {"stale_after_days": settings.stale_after_days},
        "brain": {
            "model": settings.model, "effort": settings.effort, "max_output_tokens": settings.max_output_tokens,
            "prompt_version": settings.prompt_version, "clauses_per_batch": settings.clauses_per_batch,
            "concurrent_batches": settings.concurrent_batches,
            "retries_on_invalid_output": settings.retries_on_invalid_output,
        },
        "steps": {"write_markdown": settings.write_markdown, "list_not_applicable": settings.list_not_applicable},
        "agencies": {
            code: {
                "name": agency.name,
                "sources": [{"source_id": scoped.source_id, "scopes": list(scoped.scopes)} for scoped in agency.sources],
            }
            for code, agency in settings.agencies.items()
        },
    }


def changes_from_default(settings: Settings) -> list[dict[str, str]]:
    """這份設定和內建預設不同的地方。每一項是 {"item", "default", "value"}，都是給人看的文字。

    比的是實際會影響比對的內容；設定的版本名稱、指紋、檔名不算。沒有不同就回傳空清單。
    """
    default = parse_settings(default_settings_bytes(), "內建預設（pipeline.toml）")

    def show(value: Any) -> str:
        return {True: "開", False: "關"}[value] if isinstance(value, bool) else str(value)

    changes = [
        {"item": label, "default": show(getattr(default, name)), "value": show(getattr(settings, name))}
        for name, label in LABELS.items() if getattr(default, name) != getattr(settings, name)
    ]
    for code in dict.fromkeys([*default.agencies, *settings.agencies]):
        before = {s.source_id: s.scopes for s in default.agencies[code].sources} if code in default.agencies else {}
        after = {s.source_id: s.scopes for s in settings.agencies[code].sources} if code in settings.agencies else {}
        for source_id in dict.fromkeys([*before, *after]):
            if before.get(source_id) != after.get(source_id):
                changes.append({
                    "item": f"{code} 的比對範圍：{SOURCES[source_id].name}",
                    "default": "、".join(before[source_id]) if source_id in before else "（不比對）",
                    "value": "、".join(after[source_id]) if source_id in after else "（不比對）",
                })
        if code in default.agencies and code in settings.agencies and default.agencies[code].name != settings.agencies[code].name:
            changes.append({"item": f"{code} 的名稱", "default": default.agencies[code].name,
                            "value": settings.agencies[code].name})
    return changes


def _check_locked(locked: Any) -> None:
    if not isinstance(locked, dict):
        raise SettingsError("[locked] 的格式不對。")
    _only(locked, set(LOCKED_STEPS), "[locked]")
    for name, reason in LOCKED_STEPS.items():
        if locked.get(name, True) is not True:
            raise SettingsError(
                f"[locked] {name} 不可以關掉：{reason}。這一步是鎖住的，請把它改回 true 或整行刪掉。"
            )


def _agencies(raw: Any) -> dict[str, Agency]:
    if not isinstance(raw, dict) or not raw:
        raise SettingsError("設定檔至少要有一個機構（[agencies.機構代號]）。")
    agencies: dict[str, Agency] = {}
    for code, entry in raw.items():
        where = f"[agencies.{code}]"
        if not re.fullmatch(r"[A-Z][A-Z0-9-]{1,15}", code):
            raise SettingsError(f"{where}：機構代號要用大寫英文字母，例如 FDA、TFDA。")
        if not isinstance(entry, dict):
            raise SettingsError(f"{where} 的格式不對。")
        _only(entry, {"name", "sources"}, where)
        name = _text(entry, "name", f"agencies.{code}")
        sources = entry.get("sources")
        if not isinstance(sources, list) or not sources:
            raise SettingsError(f"{where} 至少要有一個法源（[[agencies.{code}.sources]]）。")
        scoped = []
        for item in sources:
            if not isinstance(item, dict):
                raise SettingsError(f"{where} 的 sources 格式不對。")
            _only(item, {"source_id", "scopes"}, f"{where} 的 sources")
            source_id = _text(item, "source_id", f"agencies.{code}.sources")
            source = SOURCES.get(source_id)
            if source is None:
                raise SettingsError(
                    f"{where}：沒有登錄代號為「{source_id}」的法源。已登錄的有：{'、'.join(SOURCES)}。"
                )
            if source.authority != code:
                raise SettingsError(
                    f"{where}：{source_id} 的主管機關是 {source.authority}，不是 {code}。"
                    "不可以拿別的機關的法規代替。"
                )
            scopes = item.get("scopes")
            if not isinstance(scopes, list) or not scopes or not all(isinstance(s, str) and s.strip() for s in scopes):
                raise SettingsError(f"{where}：{source_id} 的 scopes 要是非空的文字清單。")
            if source.provider == "ecfr" and not all(re.fullmatch(r"\d{1,4}", s) for s in scopes):
                raise SettingsError(f"{where}：{source_id} 的 scopes 要寫 Part 編號，例如 \"211\"。")
            if any(existing.source_id == source_id for existing in scoped):
                raise SettingsError(f"{where}：{source_id} 出現了兩次。")
            scoped.append(SourceScope(source_id, tuple(s.strip() for s in scopes)))
        agencies[code] = Agency(code, name, tuple(scoped))
    return agencies


# ── 小工具 ──────────────────────────────────────────────────────


def _only(table: dict[str, Any], allowed: set[str], where: str, locked_hint: bool = False) -> None:
    """不認得的鍵一律擋下來：設定打錯字卻被默默忽略，比報錯更危險。"""
    unknown = sorted(set(table) - allowed)
    if not unknown:
        return
    locked = [name for name in unknown if name in LOCKED_STEPS]
    if locked_hint and locked:
        raise SettingsError(
            f"{where} 裡的 {'、'.join(locked)} 是鎖住的步驟，不能在這裡開關："
            + "；".join(LOCKED_STEPS[name] for name in locked) + "。"
        )
    raise SettingsError(f"{where} 有不認得的項目：{'、'.join(unknown)}。可以用的有：{'、'.join(sorted(allowed))}。")


def _section(document: dict[str, Any], name: str, allowed: set[str], locked_hint: bool = False) -> dict[str, Any]:
    section = document.get(name)
    if not isinstance(section, dict):
        raise SettingsError(f"設定檔缺少 [{name}] 這一段。")
    _only(section, allowed, f"[{name}]", locked_hint)
    missing = sorted(allowed - set(section))
    if missing:
        raise SettingsError(f"[{name}] 缺少：{'、'.join(missing)}。")
    return section


def _text(table: dict[str, Any], key: str, where: str) -> str:
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SettingsError(f"[{where}] {key} 要是文字，而且不能是空的。")
    return value.strip()


def _whole(table: dict[str, Any], key: str, where: str) -> int:
    low, high = LIMITS[key]
    value = table.get(key)
    if type(value) is not int or not low <= value <= high:
        raise SettingsError(f"[{where}] {key} 要是 {low} 到 {high} 之間的整數，讀到的是 {value!r}。")
    return value


def _flag(table: dict[str, Any], key: str, where: str) -> bool:
    value = table.get(key)
    if type(value) is not bool:
        raise SettingsError(f"[{where}] {key} 要是 true 或 false，讀到的是 {value!r}。")
    return value
