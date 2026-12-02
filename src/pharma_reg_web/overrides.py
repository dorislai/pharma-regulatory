"""測試頁面的「設定」：讀目前生效的設定、把頁面送回來的設定存成本機的覆寫檔、恢復預設。

覆寫檔是一份完整的設定檔（和內建的 pipeline.toml 同一種格式），放在專案資料夾裡、不進版本庫；
內建的 pipeline.toml 不會被改到。用指令列時加上 `--config 覆寫檔` 就能用同一份設定。

檢查一律交給 pharma_reg_compare.settings.parse_settings——打錯的項目、超出範圍的數值、想關掉鎖住的
步驟，都由它擋下來並說明原因。這個檔案不重複任何檢查規則，只負責把頁面送來的資料寫成 TOML 的文字，
以及替每個項目準備一句白話的說明。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from pharma_reg_compare.corpus import Corpus
from pharma_reg_compare.prompts import AVAILABLE_PROMPT_VERSIONS
from pharma_reg_compare.settings import (
    EFFORT_LEVELS, LABELS, LIMITS, LOCKED_STEPS, Settings, SettingsError,
    as_document, changes_from_default, load_settings, parse_settings,
)
from pharma_reg_mcp.registry import SOURCES

DEFAULT_OVERRIDE_FILE = "pipeline.local.toml"

# 勾選的範圍超過這麼多條，設定頁面就提醒「會跑很久；用真的模型還會很貴」。只是提醒，不擋。
# 預設的範圍是 75 條；21 CFR 最大的一個 Part 有三百多條。
LARGE_SCOPE_REMINDER = 300

_HEADER = (
    "# 這個檔案是測試頁面的「設定」存下來的，內容會蓋過內建的預設設定。\n"
    "# 它只存在這台電腦上，不進版本庫。刪掉它（或在頁面上按「恢復預設」）就回到內建預設。\n"
    "# 指令列要用同一份設定時：uv run pharma-reg-compare 文件.md --brain fake --config {name}\n\n"
)

# 每個可調項目的說明：short 是頁面上直接看得到的一句短話；help 是展開才看得到的細節（它是什麼、調了會怎樣）。
# 名稱（label）與允許的範圍來自 settings.py。
# kind：number 整數、choice 從清單選一個、text 文字、flag 開關。
FIELDS: tuple[dict[str, Any], ...] = (
    {"group": "batching", "section": "brain", "key": "clauses_per_batch", "short": "一次交給大腦幾條條文。", "kind": "number",
     "help": "一次交給大腦幾條條文一起判定。調小：每次的工作量小、比較不會被截斷，但呼叫的次數變多；"
             "調大：呼叫次數少，但單次比較久，也比較容易超過輸出上限。"},
    {"group": "batching", "section": "brain", "key": "concurrent_batches", "short": "同一時間最多送出幾批。", "kind": "number",
     "help": "同一時間最多送出幾批。調大：整體比較快，但用真的模型時比較容易碰到供應商的流量限制。"},
    {"group": "batching", "section": "brain", "key": "retries_on_invalid_output", "short": "大腦回的格式不對時，再試幾次。", "kind": "number",
     "help": "大腦交回來的結果格式不對時，再試幾次。試完還是不對，那一批會標成「判定失敗，需人工處理」，"
             "不會被默默當成有結果。"},
    {"group": "freshness", "section": "snapshot", "key": "stale_after_days", "short": "法規資料幾天沒有成功更新，報告就提醒可能過期。", "kind": "number",
     "help": "法規資料每天會自動向官方來源確認一次。某部法規超過這個天數沒有成功確認，報告最上面就會出現"
             "「過期警告」。調大：比較少看到警告，但可能拿到舊條文而不自知；調小：資料一有延遲就會提醒。"},
    {"group": "model", "section": "brain", "key": "model", "short": "用真的模型時用哪一個。", "kind": "text",
     "help": "用真的模型時要用哪一個（填模型的代號）。換模型會改變判定的品質、速度與費用。"},
    {"group": "model", "section": "brain", "key": "effort", "short": "真的模型作答前想得多仔細。", "kind": "choice", "choices": EFFORT_LEVELS,
     "help": "真的模型作答前想得多仔細：low 最快最省，max 最仔細、也最慢最貴。合規判讀建議 high 以上。"},
    {"group": "model", "section": "brain", "key": "max_output_tokens", "short": "真的模型每次回答最多寫多長。", "kind": "number",
     "help": "真的模型每一次回答最多可以寫多長（含它的思考；token 是模型計算字數的單位）。"
             "太小，回答會被截斷，那一批會判定失敗；調大本身不會多花錢，它只是上限。"},
    {"group": "model", "section": "brain", "key": "prompt_version", "short": "交給大腦的說明文字是哪一版。", "kind": "choice", "choices": AVAILABLE_PROMPT_VERSIONS,
     "help": "交給大腦的說明文字（提示詞）是哪一版。之後有新版時可以在這裡切換，方便比較不同版本的結果。"},
    {"group": "report", "section": "steps", "key": "write_markdown", "short": "另外產生一份給人讀的 Markdown 報告。", "kind": "flag",
     "help": "除了給程式讀的 JSON 之外，另外存一份給人讀的 Markdown 報告。關掉後就不能下載 .md 檔，"
             "但頁面上還是看得到報告。"},
    {"group": "report", "section": "steps", "key": "list_not_applicable", "short": "Markdown 報告裡逐筆列出「不適用」的條文。", "kind": "flag",
     "help": "在 Markdown 報告裡，把每一條「不適用」的條文和理由逐筆列出來。關掉後只列筆數"
             "（完整內容還是在 JSON 報告裡）。"},
)

GROUPS = (
    {"id": "scope", "title": "對照哪些法規",
     "intro": "勾選的範圍裡每一條都會拿來比對。範圍愈大，比對愈久。"},
    {"id": "batching", "title": "怎麼分批", "intro": ""},
    {"id": "freshness", "title": "法規資料多舊算過期", "intro": ""},
    {"id": "model", "title": "真的模型", "intro": "只有用真的模型時才會用到；示範用的假大腦不看這幾項。"},
    {"id": "report", "title": "報告", "intro": ""},
    {"id": "locked", "title": "鎖住的步驟", "intro": "這三步一定會執行，關不掉。"},
)

LOCKED_LABELS = {
    "verify_quotes": "核對每一段引述",
    "lock_versions": "記下條文的版本與快照的指紋",
    "limitations_section": "報告裡的「這次比對的限制」",
}


# ════════════════════════════════════════════════════════════
# 把設定寫成 TOML 的文字
# ════════════════════════════════════════════════════════════

_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def _scalar(value: Any, where: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value == value and abs(value) != float("inf"):
        return repr(value)  # 照實寫出去，由設定的檢查說明「這一項要是整數」
    if isinstance(value, str):
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
            raise SettingsError(f"{where} 裡有不能使用的字元（例如換行）。")
        return json.dumps(value, ensure_ascii=False)
    raise SettingsError(f"{where} 沒有填，或格式不對（要是文字、數字或開關）。")


def _table(lines: list[str], path: tuple[str, ...], table: dict[str, Any]) -> None:
    scalars: list[str] = []
    tables: list[tuple[str, dict[str, Any]]] = []
    arrays: list[tuple[str, list[dict[str, Any]]]] = []
    for key, value in table.items():
        if not isinstance(key, str) or not _BARE_KEY.fullmatch(key):
            raise SettingsError(f"設定裡有不能使用的項目名稱：{key!r}。")
        where = ".".join((*path, key))
        if isinstance(value, dict):
            tables.append((key, value))
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            arrays.append((key, value))
        elif isinstance(value, list):
            scalars.append(f"{key} = [{', '.join(_scalar(item, where) for item in value)}]")
        else:
            scalars.append(f"{key} = {_scalar(value, where)}")
    if path and (scalars or not (tables or arrays)):
        lines.append(f"[{'.'.join(path)}]")
    if scalars:
        lines.extend(scalars)
        lines.append("")
    for key, child in tables:
        _table(lines, (*path, key), child)
    for key, items in arrays:
        for item in items:
            lines.append(f"[[{'.'.join((*path, key))}]]")
            for name, value in item.items():
                if not isinstance(name, str) or not _BARE_KEY.fullmatch(name):
                    raise SettingsError(f"設定裡有不能使用的項目名稱：{name!r}。")
                where = ".".join((*path, key, name))
                if isinstance(value, list) and not any(isinstance(entry, (dict, list)) for entry in value):
                    lines.append(f"{name} = [{', '.join(_scalar(entry, where) for entry in value)}]")
                else:
                    lines.append(f"{name} = {_scalar(value, where)}")
            lines.append("")


def render_toml(document: dict[str, Any]) -> str:
    """把設定檔結構的資料寫成 TOML。只負責寫，不判斷內容對不對（那是 parse_settings 的事）。"""
    lines: list[str] = []
    _table(lines, (), document)
    return "\n".join(lines).rstrip("\n") + "\n"


def settings_from_document(document: Any, *, version: str, origin: str, header: str = "") -> tuple[Settings, str]:
    """把頁面送來的設定（和設定檔同樣的結構）寫成 TOML，整份交給 parse_settings 檢查。

    回傳（通過檢查的設定, TOML 的文字）；沒通過就丟出 SettingsError。設定的版本名稱由程式給，不由頁面決定。
    本機模式存檔、線上示範模式每一次比對，走的都是這一個函式。
    """
    if not isinstance(document, dict):
        raise SettingsError("送來的設定格式不對。")
    full = {"config_version": version, **{key: value for key, value in document.items() if key != "config_version"}}
    text = header + render_toml(full)
    return parse_settings(text.encode("utf-8"), origin), text


# ════════════════════════════════════════════════════════════
# 覆寫檔
# ════════════════════════════════════════════════════════════


class SettingsStore:
    """本機的設定覆寫檔。檔案不存在就代表用內建預設。"""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    @property
    def name(self) -> str:
        return self.path.name

    def exists(self) -> bool:
        return self.path.is_file()

    def load(self) -> Settings:
        """目前生效的設定。覆寫檔有問題時丟出 SettingsError——不會默默改用預設。"""
        if not self.exists():
            return load_settings()
        try:
            return load_settings(self.path)
        except SettingsError as exc:
            raise SettingsError(
                f"自訂設定檔 {self.name} 有問題：{exc} 請到「設定」修正後重新儲存，或按「恢復預設」。"
            ) from exc

    def save(self, document: Any, now: datetime) -> Settings:
        """檢查頁面送來的設定，通過就存成覆寫檔並回傳；沒通過就丟出 SettingsError，不寫任何東西。

        存下來的內容如果和內建預設完全相同，就不留覆寫檔（等於恢復預設）。
        """
        default = load_settings()
        # 設定的版本名稱由程式給：內建預設的版本，加上「在這台電腦改過」與時間，報告裡一看就知道不是預設
        version = f"{default.config_version}+local.{now:%Y%m%dT%H%M%SZ}"
        settings, text = settings_from_document(document, version=version, origin=self.name,
                                                header=_HEADER.format(name=self.name))
        if not changes_from_default(settings):
            self.reset()
            return default
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, self.path)
        return settings

    def reset(self) -> bool:
        """刪掉覆寫檔，回到內建預設。回傳原本有沒有覆寫檔。"""
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True


# ════════════════════════════════════════════════════════════
# 給設定頁面看的資料
# ════════════════════════════════════════════════════════════


def scope_sizes(settings: Settings, corpus: Corpus | None) -> dict[str, int | None]:
    """照這份設定，對照每個機構各會取出幾條條文（只看快照的索引，不讀條文檔）。算不出來的是 None。"""
    sizes: dict[str, int | None] = {}
    for code, agency in settings.agencies.items():
        counts = [corpus.clause_count(scoped.source_id, scoped.scopes) if corpus else None for scoped in agency.sources]
        sizes[code] = None if any(count is None for count in counts) else sum(counts)
    return sizes


def describe(store: SettingsStore, corpus: Corpus | None) -> dict[str, Any]:
    """（本機模式）設定頁面需要的全部資料：目前生效的是覆寫檔還是內建預設，以及每一項的說明。"""
    default = load_settings()
    problem = None
    try:
        current = store.load()
    except SettingsError as exc:
        current, problem = default, str(exc)
    using = "broken" if problem else ("override" if store.exists() else "default")
    return describe_settings(current, default, corpus, using=using, problem=problem, override_file=store.name)


def describe_settings(current: Settings, default: Settings, corpus: Corpus | None, *, using: str,
                      problem: str | None = None, override_file: str | None = None,
                      max_clauses: int | None = None) -> dict[str, Any]:
    """設定頁面需要的全部資料：目前生效的值、內建預設、每一項的說明、鎖住的步驟、可以勾選的範圍。

    using 說明目前生效的是哪一份：default 內建預設、override 本機的覆寫檔、browser 訪客存在瀏覽器裡的那一份、
    broken 存下來的那一份有問題（這時 current 是內建預設）。
    max_clauses 是一次比對最多幾條條文（線上示範網站才有；本機是 None，只提醒不擋）。
    可以勾選的範圍來自快照的索引，不會為了列清單把條文讀進來。
    """
    fields = []
    for field in FIELDS:
        entry = {
            "group": field["group"], "section": field["section"], "key": field["key"], "kind": field["kind"],
            "label": LABELS[field["key"]], "short": field["short"], "help": field["help"],
        }
        if field["key"] in LIMITS:
            entry["min"], entry["max"] = LIMITS[field["key"]]
        if "choices" in field:
            entry["choices"] = list(field["choices"])
        fields.append(entry)

    agencies = []
    for code in dict.fromkeys([*default.agencies, *current.agencies]):
        agency = current.agencies.get(code) or default.agencies[code]
        agencies.append({
            "code": code,
            "name": agency.name,
            "sources": [
                {
                    "source_id": source.id, "name": source.name, "coverage_note": source.coverage_note,
                    "whole_law_allowed": source.provider != "ecfr",  # 台灣法規可以用 "*" 代表整部
                    # 附件（表格、附表）沒有收錄：有的話設定頁面會寫明，免得人以為附件也比對了
                    "attachments_not_included": [item["name"] for item in corpus.attachments(source.id)] if corpus else [],
                    # 整部法規現行共幾條（快照裡沒有這部法規就是 None）。沒有分章的法規只能整部勾選，條數看這裡
                    "clauses": corpus.clause_count(source.id, ("*",)) if corpus else None,
                    "options": corpus.available_scopes(source.id) if corpus else [],
                }
                for source in SOURCES.values() if source.authority == code
            ],
        })

    return {
        "using": using,
        "override_file": override_file,
        "problem": problem,
        "config_version": current.config_version,
        "fingerprint": current.fingerprint,
        "values": as_document(current),
        "defaults": as_document(default),
        "changes": [] if problem else changes_from_default(current),
        "groups": list(GROUPS),
        "fields": fields,
        "agencies": agencies,
        "locked": [{"key": key, "label": LOCKED_LABELS[key], "why": why} for key, why in LOCKED_STEPS.items()],
        "snapshot_available": corpus is not None,
        # 範圍的大小：對照每個機構各幾條、上限（沒有就是 None）、超過幾條要提醒
        "scope": {"sizes": scope_sizes(current, corpus), "max_clauses": max_clauses,
                  "large_scope_reminder": LARGE_SCOPE_REMINDER},
    }
