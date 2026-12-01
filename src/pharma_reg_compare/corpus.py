"""比對用的法規來源：專案裡的 data/ 快照。

比對時不連網路，也不讀本機的資料庫，只讀快照的文字檔。這樣同一份快照、同一份文件，
取到的條文一定相同；報告裡記下快照的指紋，之後就查得出當時比對的是哪一份。

這個檔案做三件事：依設定取出某個機構適用範圍內的全部條文（每一條都鎖定版本）、
算出快照的指紋、回報每個法源最近一次成功向官方確認的時間。全部是固定程式。
"""

from __future__ import annotations

import hashlib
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
    """一份讀進記憶體的法規快照。"""

    def __init__(self, folder: Path | str) -> None:
        self.folder = Path(folder)
        try:
            self._rows = snapshot.read_clause_files(self.folder)  # 逐筆核對內容指紋與檔案寫法
        except snapshot.SnapshotError as exc:
            raise CorpusError(f"法規快照沒有通過完整性檢查，不能拿來比對。{exc}") from exc
        if not self._rows:
            raise CorpusError(
                f"在 {self.folder} 裡找不到法規快照。請確認資料夾對不對；"
                "專案的 data/ 資料夾由每日排程更新，也可以自己用 pharma-reg-sync 同步後匯出。"
            )
        self.files: dict[str, str] = {}
        for path in sorted(self.folder.rglob("*.json")):
            relative = path.relative_to(self.folder).as_posix()
            if relative != snapshot.STATUS_FILE:
                content = path.read_bytes().replace(b"\r\n", b"\n")
                self.files[relative] = "sha256:" + hashlib.sha256(content).hexdigest()
        listing = "\n".join(f"{name} {digest}" for name, digest in self.files.items())
        self.fingerprint = "sha256:" + hashlib.sha256(listing.encode("utf-8")).hexdigest()
        self._status = self._read_status()

    def _read_status(self) -> dict[str, Any]:
        path = self.folder / snapshot.STATUS_FILE
        try:
            sources = json.loads(path.read_text(encoding="utf-8"))["sources"]
        except (OSError, ValueError, KeyError, TypeError):
            return {}  # 沒有狀態檔：每個法源都會被當成「無法確認多久沒更新」而標成過期
        return sources if isinstance(sources, dict) else {}

    # ── 取條文 ──────────────────────────────────────────────────

    def clauses_for(self, agency: Agency) -> list[Clause]:
        """這個機構適用範圍內的全部現行條文，照設定與條文原本的順序。"""
        clauses: list[Clause] = []
        for scoped in agency.sources:
            source = SOURCES[scoped.source_id]
            own = [row for row in self._rows if row["source_id"] == scoped.source_id]
            if not own:
                raise CorpusError(f"快照裡沒有 {source.name}（{scoped.source_id}）的資料，無法比對 {agency.code}。")
            if source.provider == "ecfr":
                clauses += self._ecfr(agency, scoped, own)
            else:
                clauses += self._whole_law(agency, scoped, own)
        return clauses

    def _ecfr(self, agency: Agency, scoped: SourceScope, own: list[dict[str, Any]]) -> list[Clause]:
        by_id: dict[str, list[dict[str, Any]]] = {}
        for row in own:
            by_id.setdefault(row["clause_id"], []).append(row)
        clauses = []
        for part in scoped.scopes:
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

    def _whole_law(self, agency: Agency, scoped: SourceScope, own: list[dict[str, Any]]) -> list[Clause]:
        source = SOURCES[scoped.source_id]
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

    # ── 快照裡有哪些範圍可以選 ──────────────────────────────────

    def available_scopes(self, source_id: str) -> list[dict[str, Any]]:
        """這部法規在快照裡有哪些範圍可以寫進設定：每一項是 {"scope", "label", "clauses"}。

        21 CFR 是快照裡有的 Part；台灣法規是現行版本的章（條文在「編 > 章 > 節」底下時取到章）。
        設定頁面用它列出可以勾選的範圍；快照裡沒有這部法規就回傳空清單。
        """
        own = [row for row in self._rows if row["source_id"] == source_id]
        source = SOURCES.get(source_id)
        if not own or source is None:
            return []
        if source.provider == "ecfr":
            present = {row["clause_id"] for row in own}
            parts = {}
            for row in own:
                if row["clause_id"].startswith(PART_PREFIX):
                    parts.setdefault(row["clause_id"][len(PART_PREFIX):], []).append(row)
            options = []
            for part in sorted(parts, key=lambda number: (len(number), number)):
                index = json.loads(_newest(parts[part])["content"])
                # 來源的標題長得像「PART 211—CURRENT GOOD…」：前面的編號已經另外寫了，只留後面的名稱
                title = re.sub(rf"^PART {part}\s*[—–-]\s*", "", index.get("heading") or "", flags=re.IGNORECASE)
                options.append({
                    "scope": part,
                    "label": f"Part {part}：{title}" if title else f"Part {part}",
                    "clauses": sum(1 for section in index["sections"] if section in present),
                })
            return options
        articles = [row for row in own if not row["clause_id"].startswith("_")]
        latest = max(row["version_date"] for row in articles)
        counts: dict[str, int] = {}
        for row in sorted((row for row in articles if row["version_date"] == latest), key=lambda row: row["id"]):
            chapter = " > ".join(row["heading"].split(" > ")[:2])  # 取到「編 > 章」；只有章的法規就是章
            counts[chapter] = counts.get(chapter, 0) + 1
        return [{"scope": chapter, "label": chapter or "（沒有分章）", "clauses": count}
                for chapter, count in counts.items() if chapter]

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
