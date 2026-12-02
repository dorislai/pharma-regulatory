"""關心清單：哪些法源、哪些範圍有變更時要開 Issue 通知。

清單是專案裡的一個文字檔（watchlist.toml，和這個檔案放在一起），可以直接改。
這裡只負責讀它、檢查它寫得對不對，以及回答「這一筆變更在不在清單裡」。

不在清單裡的變更照樣收錄、照樣寫進變更清單與提交訊息，只是不另外通知；
「來源連不上」「資料可疑需要人工確認」這兩種通知不看這份清單。全部是固定程式。
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from .registry import SOURCES

DEFAULT_FILE = "watchlist.toml"


class WatchlistError(Exception):
    """關心清單有問題：格式不對、寫了沒有登錄的法源，或範圍的寫法不對。"""


@dataclass(frozen=True)
class Watchlist:
    version: str
    scopes: dict[str, tuple[str, ...]]  # {法源代號: 關心的範圍}；("*",) 代表整部都關心

    def watches(self, source_id: str, scope: str = "") -> bool:
        """這個法源的這個範圍（21 CFR 的 Part 編號；其他法源是空字串）在不在清單裡。"""
        wanted = self.scopes.get(source_id)
        return bool(wanted) and ("*" in wanted or scope in wanted)

    def describe(self, source_id: str) -> str:
        """給人看的一句話：這個法源關心哪些範圍。"""
        wanted = self.scopes.get(source_id)
        if not wanted:
            return "不在關心清單裡"
        return "整部" if "*" in wanted else "Part " + "、".join(wanted)


def load_watchlist(path: Path | str | None = None) -> Watchlist:
    """讀關心清單；不指定就用專案內建的那一份。任何一項沒通過檢查都會丟出 WatchlistError，並說明原因。"""
    if path is None:
        raw = resources.files(__package__).joinpath(DEFAULT_FILE).read_bytes()
    else:
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            raise WatchlistError(f"讀不到關心清單 {Path(path).name}：{exc.strerror or exc}") from exc
    return parse_watchlist(raw)


def parse_watchlist(raw: bytes) -> Watchlist:
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise WatchlistError(f"關心清單不是合法的 TOML：{exc}") from exc
    unknown = sorted(set(document) - {"version", "sources"})
    if unknown:
        raise WatchlistError(f"關心清單有不認得的項目：{'、'.join(unknown)}。可以用的有：version、sources。")
    version = document.get("version")
    if not isinstance(version, str) or not version.strip():
        raise WatchlistError("關心清單缺少 version（清單的版本，文字）。")
    sources = document.get("sources", {})
    if not isinstance(sources, dict):
        raise WatchlistError("關心清單的 [sources] 格式不對。")
    scopes: dict[str, tuple[str, ...]] = {}
    for source_id, entry in sources.items():
        where = f"[sources.{source_id}]"
        source = SOURCES.get(source_id)
        if source is None:
            raise WatchlistError(f"{where}：沒有登錄代號為「{source_id}」的法源。已登錄的有：{'、'.join(SOURCES)}。")
        if not isinstance(entry, dict) or set(entry) != {"scopes"}:
            raise WatchlistError(f"{where} 只能有 scopes 這一項。")
        wanted = entry["scopes"]
        if not isinstance(wanted, list) or not wanted or not all(isinstance(item, str) and item.strip() for item in wanted):
            raise WatchlistError(f"{where} 的 scopes 要是非空的文字清單。")
        wanted = [item.strip() for item in wanted]
        if source.provider == "ecfr":
            if not all(item == "*" or re.fullmatch(r"\d{1,4}", item) for item in wanted):
                raise WatchlistError(f"{where} 的 scopes 要寫 Part 編號（例如 \"211\"），或用 \"*\" 代表全部。")
        elif wanted != ["*"]:
            raise WatchlistError(f"{where}：這部法規整部就是一個範圍，scopes 請寫 [\"*\"]。")
        scopes[source_id] = tuple(dict.fromkeys(wanted))
    return Watchlist(version.strip(), scopes)
