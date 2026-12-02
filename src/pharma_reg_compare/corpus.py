"""比對用的法規來源：專案裡的 data/ 快照。

比對時不連網路，也不讀本機的資料庫，只讀快照的文字檔。這樣同一份快照、同一份文件，
取到的條文一定相同；報告裡記下快照的指紋，之後就查得出當時比對的是哪一份。

快照有兩百多個條文檔（約三十 MB）。這裡**不會**把它們全部讀進來：
- 打開快照時只讀兩個小檔案：索引（index.json）與檢查狀態（status.json）。
- 取條文時只讀這一次比對用得到的那幾個條文檔；每讀一個，都先核對它的指紋和索引記的一樣，
  再逐筆核對內容指紋與檔案寫法（和以前整份讀進來時做的檢查相同）。
- 「有哪些範圍可以選、各有幾條」直接從索引回答，不讀任何條文檔。

資料夾裡沒有索引時（很舊的快照，或測試時手動組的資料夾），才會退回「整份讀進來、自己算一份索引」。

全部是固定程式。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pharma_reg_mcp import snapshot
from pharma_reg_mcp.library import META_PREFIX, PART_PREFIX
from pharma_reg_mcp.registry import SOURCES
from pharma_reg_mcp.sources import ecfr, twlaw

from .schema import Clause
from .settings import Agency, SourceScope


class CorpusError(Exception):
    """快照讀不到、沒有通過完整性檢查，或設定的範圍在快照裡找不到條文。"""


@dataclass(frozen=True)
class Freshness:
    """某個法源的資料有多新。"""

    source_id: str
    name: str
    last_successful_check_at: str | None  # 最近一次成功向官方來源確認的時間（UTC）
    last_check_at: str | None
    last_check_result: str | None         # ok、source_unavailable、suspicious
    days_since_success: int | None        # 距離現在幾天；從來沒有成功過就是 None
    stale: bool                           # 超過設定的天數（或從來沒有成功過）


def _newest(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return max(rows, key=lambda row: (row["version_date"], row["id"]))


class Corpus:
    """一份法規快照。打開時只讀索引；條文檔用到才讀。"""

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder)
        self._loaded: dict[str, list[dict[str, Any]]] = {}  # 這次已經讀過（而且核對過）的條文檔
        on_disk = snapshot.clause_file_paths(self.folder)  # 只看檔名
        try:
            index = snapshot.read_index(self.folder)
            if index is None:
                index = self._index_everything(on_disk)
        except snapshot.SnapshotError as exc:
            raise CorpusError(f"法規快照沒有通過完整性檢查，不能拿來比對。{exc}") from exc
        if not on_disk:
            raise CorpusError(
                f"在 {self.folder} 裡找不到法規快照。請確認資料夾對不對；"
                "專案的 data/ 資料夾由每日排程更新，也可以自己用 pharma-reg-sync 同步後匯出。"
            )
        if set(on_disk) != set(index["files"]):
            extra, missing = sorted(set(on_disk) - set(index["files"])), sorted(set(index["files"]) - set(on_disk))
            raise CorpusError(
                "法規快照沒有通過完整性檢查，不能拿來比對。索引（index.json）和資料夾裡的條文檔對不起來"
                + (f"；索引裡沒有：{'、'.join(extra[:5])}" if extra else "")
                + (f"；資料夾裡少了：{'、'.join(missing[:5])}" if missing else "")
                + "。請重新匯出快照（pharma-reg-sync --export）。"
            )
        self._index = index
        self.files: dict[str, str] = {name: info["sha256"] for name, info in index["files"].items()}
        self.fingerprint = snapshot.fingerprint_of(self.files)  # 自己照清單再算一次，不直接相信索引裡寫的
        self._status = self._read_status()

    def _index_everything(self, on_disk: list[str]) -> dict[str, Any]:
        """沒有索引檔時的退路：把全部條文檔讀進來核對，自己算一份索引。"""
        contents = {name: (self.folder / name).read_bytes() for name in on_disk}
        rows: list[dict[str, Any]] = []
        for name in on_disk:
            self._loaded[name] = snapshot.read_clause_file(self.folder, name)
            rows += self._loaded[name]
        return snapshot.index_document(rows, contents)

    def _read_status(self) -> dict[str, Any]:
        path = self.folder / snapshot.STATUS_FILE
        try:
            sources = json.loads(path.read_text(encoding="utf-8"))["sources"]
        except (OSError, ValueError, KeyError, TypeError):
            return {}  # 沒有狀態檔：每個法源都會被當成「無法確認多久沒更新」而標成過期
        return sources if isinstance(sources, dict) else {}

    def _rows(self, name: str) -> list[dict[str, Any]]:
        """讀一個條文檔（同一個檔只讀一次）。先核對檔案的指紋和索引記的一樣，再逐筆核對。"""
        if name not in self._loaded:
            try:
                self._loaded[name] = snapshot.read_clause_file(self.folder, name, self.files[name])
            except snapshot.SnapshotError as exc:
                raise CorpusError(f"法規快照沒有通過完整性檢查，不能拿來比對。{exc}") from exc
        return self._loaded[name]

    @property
    def files_read(self) -> dict[str, str]:
        """到目前為止讀過並核對過的條文檔：{路徑: 指紋}。報告用它記下「這次比對實際用到哪些檔案」。"""
        return {name: self.files[name] for name in self.files if name in self._loaded}

    # ── 取條文 ──────────────────────────────────────────────────

    def clauses_for(self, agency: Agency) -> list[Clause]:
        """這個機構適用範圍內的全部現行條文，照設定與條文原本的順序。只讀範圍用得到的條文檔。"""
        clauses: list[Clause] = []
        for scoped in agency.sources:
            source = SOURCES[scoped.source_id]
            if scoped.source_id not in self._index["sources"]:
                raise CorpusError(f"快照裡沒有 {source.name}（{scoped.source_id}）的資料，無法比對 {agency.code}。")
            if source.provider == "ecfr":
                clauses += self._ecfr(agency, scoped)
            else:
                clauses += self._whole_law(agency, scoped)
        return clauses

    def _ecfr(self, agency: Agency, scoped: SourceScope) -> list[Clause]:
        clauses = []
        for part in scoped.scopes:
            name = snapshot.file_for(scoped.source_id, PART_PREFIX + part)
            if name not in self.files:
                raise CorpusError(
                    f"設定要比對 21 CFR Part {part}，但快照裡沒有這個 Part。"
                    "請先把它加進同步範圍，或從設定檔拿掉。"
                )
            by_id: dict[str, list[dict[str, Any]]] = {}
            for row in self._rows(name):
                by_id.setdefault(row["clause_id"], []).append(row)
            index = by_id.get(PART_PREFIX + part)
            if not index:
                raise CorpusError(
                    f"設定要比對 21 CFR Part {part}，但快照裡沒有這個 Part。"
                    "請先把它加進同步範圍，或從設定檔拿掉。"
                )
            for section in json.loads(_newest(index)["content"])["sections"]:
                if section not in by_id:
                    continue
                row = _newest(by_id[section])
                # 標示為保留、或只有標題的條文照來源的樣子取出來（內文是空的）；流程不會把它送給大腦
                notes = [m for m in by_id.get(META_PREFIX + section, []) if m["version_date"] == row["version_date"]]
                meta = json.loads(max(notes, key=lambda m: m["id"])["content"]) if notes else {}
                group = f"21 CFR Part {part}" + (f" > {meta['subpart_heading']}" if meta.get("subpart_heading") else "")
                # 官方頁面的連結用「抓這段原文時的基準日」，那一天的頁面一定存在
                fetched_as_of = re.search(r"/full/(\d{4}-\d{2}-\d{2})/", row["source_url"])
                page_date = fetched_as_of.group(1) if fetched_as_of else row["version_date"]
                clauses.append(Clause(
                    source_id=scoped.source_id, authority=agency.code, clause_id=section,
                    citation=row["citation"], heading=row["heading"], text=row["content"],
                    version_date=row["version_date"] or None, checksum=row["checksum"],
                    source_url=row["source_url"],
                    web_url=ecfr.web_url(section, page_date) if page_date else None,
                    group=group,
                    amendment_history_note=meta.get("amendment_history_note"),
                    version_is_record_baseline=meta.get("is_record_baseline"),
                ))
        return clauses

    def _whole_law(self, agency: Agency, scoped: SourceScope) -> list[Clause]:
        source = SOURCES[scoped.source_id]
        own = self._rows(snapshot.file_for(scoped.source_id, ""))
        articles = [row for row in own if not row["clause_id"].startswith("_")]
        latest = max(row["version_date"] for row in articles)
        current = sorted((row for row in articles if row["version_date"] == latest), key=lambda row: row["id"])
        for scope in scoped.scopes:
            if scope != "*" and not any(row["heading"].startswith(scope) for row in current):
                raise CorpusError(
                    f"設定的範圍「{scope}」在 {source.name}（{latest} 版）裡找不到任何條文。"
                    "請對照條文所在的編／章名稱（含空格）修改設定檔。"
                )
        return [
            Clause(
                source_id=scoped.source_id, authority=agency.code, clause_id=row["clause_id"],
                citation=row["citation"], heading=row["heading"], text=row["content"],
                version_date=row["version_date"] or None, checksum=row["checksum"],
                source_url=row["source_url"], web_url=twlaw.article_url(source.pcode, row["clause_id"]),
                group=f"{source.name} > {row['heading']}" if row["heading"] else source.name,
            )
            for row in current
            if any(scope == "*" or row["heading"].startswith(scope) for scope in scoped.scopes)
        ]

    # ── 快照裡有哪些範圍可以選（只看索引，不讀條文檔）──────────────

    def available_scopes(self, source_id: str) -> list[dict[str, Any]]:
        """這部法規在快照裡有哪些範圍可以寫進設定。每一項有 scope、label、clauses（有內文、可以比對的條數）、
        group（21 CFR：所屬的 Subchapter，設定頁面用它分組）。

        21 CFR 是快照裡有的 Part；台灣法規是現行版本的章（條文在「編 > 章 > 節」底下時取到章）。
        快照裡沒有這部法規就回傳空清單。
        """
        entry = self._index["sources"].get(source_id)
        if entry is None or source_id not in SOURCES:
            return []
        return [
            {"scope": option["scope"], "label": option["label"], "clauses": option["clauses"],
             "group": option.get("group", "")}
            for option in entry["options"]
        ]

    def clause_count(self, source_id: str, scopes: tuple[str, ...] | list[str]) -> int | None:
        """照這個範圍比對，這部法規會取出幾條（只看索引）。範圍在索引裡對不到時回傳 None，交給取條文時報錯。"""
        entry = self._index["sources"].get(source_id)
        if entry is None:
            return None
        if "*" in scopes:
            return entry["clauses"]
        source = SOURCES.get(source_id)
        if source is not None and source.provider == "ecfr":
            sizes = {option["scope"]: option["clauses"] for option in entry["options"]}
            return sum(sizes[scope] for scope in scopes) if all(scope in sizes for scope in scopes) else None
        # 台灣法規的範圍是「章節名稱的開頭」：索引裡的選項取到「編 > 章」，開頭對得上的都算
        matched = [option for option in entry["options"]
                   if any(option["scope"].startswith(scope) or scope.startswith(option["scope"]) for scope in scopes)]
        return sum(option["clauses"] for option in matched) if matched else None

    def not_included(self, source_id: str, scopes: tuple[str, ...] | list[str]) -> dict[str, Any]:
        """（21 CFR）這個範圍裡，來源有、但沒有收錄的東西：附錄的標題，以及哪些條文裡有圖。

        回傳 {"appendices": [標題, …], "images": {條號: 幾張}}；都沒有就是空的。只看索引。
        """
        entry = self._index["sources"].get(source_id) or {"options": []}
        appendices: list[str] = []
        images: dict[str, int] = {}
        for option in entry["options"]:
            if option["scope"] in scopes:
                appendices += option.get("appendices_not_included") or []
                images.update(option.get("images_not_included") or {})
        return {"appendices": appendices, "images": images}

    def attachments(self, source_id: str) -> list[dict[str, str]]:
        """（台灣）這部法規現行版本的附件清單：只有檔名與官方下載連結，內容沒有收錄。"""
        entry = self._index["sources"].get(source_id) or {}
        return list(entry.get("attachments") or [])

    # ── 資料有多新 ──────────────────────────────────────────────

    def freshness(self, source_id: str, now: datetime, stale_after_days: int) -> Freshness:
        entry = self._status.get(source_id) or {}
        success = (entry.get("last_successful_check") or {}).get("checked_at")
        last = entry.get("last_check") or {}
        days = None
        if success:
            confirmed = datetime.fromisoformat(success).astimezone(timezone.utc)
            days = max((now.astimezone(timezone.utc) - confirmed).days, 0)
        source = SOURCES.get(source_id)
        return Freshness(
            source_id=source_id,
            name=source.name if source else source_id,
            last_successful_check_at=success,
            last_check_at=last.get("checked_at"),
            last_check_result=last.get("result"),
            days_since_success=days,
            stale=days is None or days > stale_after_days,
        )
