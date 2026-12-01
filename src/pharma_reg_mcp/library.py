"""法規庫：把法規整批抓進本機資料庫，並從資料庫回答問題。

這個檔案提供四件事（都由 service.py 的 RegulationService 繼承使用）：
1. sync_source   整批同步：把登錄範圍內的全部條文連同版本資訊寫進資料庫，回報新增或變更了哪些條
2. list_clauses  條文目錄：列出某個範圍的全部條文，讓人或模型從完整清單挑，不必猜關鍵字
3. 本機搜尋      對已同步的範圍，直接在資料庫裡找關鍵字
4. verify_quote  引述核對：用程式逐字比對一段引述有沒有出現在官方原文裡

全部是固定規則的程式，不使用任何語言模型；資料庫照舊只新增、不覆蓋。
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict
from typing import Any

from . import guard
from .config import ECFR_RECHECK_AFTER_SECONDS
from .http import NotFound, SourceUnavailable
from .registry import SOURCES, Source
from .sources import ecfr, twlaw
from .store import now_utc, to_local

# 資料庫裡除了條文本身，還存兩種附屬紀錄（代號以「_」開頭，和一般條文區分）：
META_PREFIX = "_meta:"  # 每一條的附屬資訊：沿革註記、所屬 Subpart、是不是起算版本
PART_PREFIX = "_part:"  # 每個 Part 的目錄，以及 Part 開頭的來源註記

_PART_RE = re.compile(r"\d{1,4}")
_ELLIPSIS_RE = re.compile(r"\s*(?:…+|\.{3,})\s*")
_QUOTE_MARKS = "\"'“”‘’「」『』"

VERSION_FIELD_NOTES = (
    "version_date 是 eCFR 版本紀錄裡該版本的日期。version_is_record_baseline 為 true 時，"
    "它只代表「eCFR 有版本紀錄以來內容沒變」，不代表當天有修訂。"
    "amendment_history_note 是來源附在該條最後的修訂沿革註記；為空時，"
    "所屬 Part 的來源註記（parts 裡的 source_note）可能適用。"
)


def _normalize_spaces(text: str) -> str:
    """把連續的空白（含換行）視為一個空白。引述核對時唯一做的正規化。"""
    return " ".join(text.split())


class LibraryMixin:
    """由 RegulationService 繼承；會用到它的 store、http 與台灣法規的同步函式。"""

    # ════════════════════════════════════════════════════════════
    # 整批同步
    # ════════════════════════════════════════════════════════════

    def sync_source(self, source_id: str | None = None, scope: str | None = None) -> dict[str, Any]:
        """把法規整批抓進資料庫。不指定 source_id 就同步全部已登錄的法源。"""
        source_id = (source_id or "").strip() or None
        scope = (scope or "").strip() or None
        if source_id:
            src = SOURCES.get(source_id)
            if src is None:
                return self._unknown_source(source_id)
            targets = [src]
        elif scope:
            return {"status": "invalid_input", "message": "指定 scope 時，必須同時指定 source_id。"}
        else:
            targets = list(SOURCES.values())
        if scope and targets[0].provider == "ecfr" and not _PART_RE.fullmatch(scope):
            return {
                "status": "invalid_input",
                "message": f"scope 看不懂：「{scope}」。{targets[0].scope_hint}。",
            }

        results = [self._sync_one(src, scope) for src in targets]
        good = [r for r in results if r["status"] == "ok"]
        flagged = [r["source_id"] for r in results if r["status"] == "suspicious"]
        if flagged:
            status = "suspicious"
        elif len(good) == len(results):
            status = "ok"
        elif not good and all(r["status"] == "source_unavailable" for r in results):
            status = "source_unavailable"
        else:
            status = "partial"
        added = sum(len(s.get("added", [])) for r in results for s in r.get("scopes", []))
        changed = sum(len(s.get("changed", [])) for r in results for s in r.get("scopes", []))
        removed = sum(len(s.get("removed", [])) for r in results for s in r.get("scopes", []))
        message = f"同步完成：新增 {added} 條、變更 {changed} 條、移除 {removed} 條。"
        if added == changed == removed == 0 and status == "ok":
            message = "同步完成：資料庫已經是最新的，沒有新增或變更。"
        failed = [r["source_id"] for r in results if r["status"] not in ("ok", "suspicious")]
        if failed:
            message += f" 注意：以下法源沒有同步成功或無法確認是否最新：{'、'.join(failed)}。"
        if flagged:
            message += (
                f" 注意：以下法源這次抓到的資料可疑，沒有寫入，需要人工確認：{'、'.join(flagged)}。"
                "確認屬實後，用 pharma-reg-sync --accept-suspicious 收錄。"
            )
        return {
            "status": status,
            "synced_at": to_local(now_utc()),
            "results": results,
            "message": message,
        }

    def _sync_one(self, src: Source, scope: str | None) -> dict[str, Any]:
        if src.provider == "ecfr":
            return self._sync_ecfr(src, [scope] if scope else list(src.sync_scopes))
        return self._sync_tw_report(src)

    def _sync_ecfr(self, src: Source, parts: list[str]) -> dict[str, Any]:
        try:
            status = ecfr.fetch_title_status(self.http)
        except (SourceUnavailable, NotFound) as exc:
            self.store.record_check(src.id, False, None, str(exc))
            return {
                "source_id": src.id,
                "status": "source_unavailable",
                "message": f"連不上 {src.provider_name}，無法同步，也無法確認是否最新；本機資料沒有變動。",
                "error": str(exc),
                "scopes": [],
            }
        scopes = []
        for part in parts:
            try:
                scopes.append(self._sync_ecfr_part(src, part, status))
            except NotFound as exc:
                scopes.append({"scope": part, "status": "not_found",
                               "message": f"來源沒有 Part {part} 的條文（{exc}）。"})
            except guard.SuspiciousData as exc:  # 入庫前把關擋下來的：這個 Part 什麼都沒有寫入
                scopes.append({"scope": part, "status": "suspicious", "message": str(exc),
                               "reasons": exc.reasons})
            except SourceUnavailable as exc:
                scopes.append({"scope": part, "status": "source_unavailable",
                               "message": f"Part {part} 同步失敗，無法確認是否最新。", "error": str(exc)})
        good = [s for s in scopes if s["status"] == "ok"]
        flagged = [s for s in scopes if s["status"] == "suspicious"]
        summary = "；".join(f"Part {s['scope']}：{s['message']}" for s in scopes)
        # 只要有一個 Part 連不上或資料可疑，這次檢查就記成「沒有成功」：
        # 不能讓「一部分沒有確認」在檢查紀錄裡看起來像「已確認是最新的」。
        confirmed = bool(good) and not flagged and not any(s["status"] == "source_unavailable" for s in scopes)
        detail = f"整批同步。{summary}"
        if flagged:  # 檢查紀錄以「可疑，需要人工確認」開頭，status.json 才分得出這不是單純連不上
            detail = "；".join(s["message"] for s in flagged) + "｜" + detail
        check = self.store.record_check(
            src.id, confirmed, status.latest_amended_on if confirmed else None, detail
        )
        for scope in good:
            self._remember_ecfr_part(scope["scope"], status.up_to_date_as_of, to_local(check["checked_at"]))
        if flagged:
            overall = "suspicious"
        elif len(good) == len(scopes):
            overall = "ok"
        else:
            overall = "partial" if good else scopes[0]["status"]
        return {
            "source_id": src.id,
            "status": overall,
            "source_last_amended_on": status.latest_amended_on,
            "source_up_to_date_as_of": status.up_to_date_as_of,
            "checked_at": to_local(check["checked_at"]),
            "scopes": scopes,
            "message": summary,
        }

    def _sync_ecfr_part(self, src: Source, part: str, status: ecfr.TitleStatus) -> dict[str, Any]:
        """同步一個 Part：先看版本紀錄，有缺或有變才下載整個 Part 的全文。"""
        as_of = status.up_to_date_as_of
        versions = ecfr.fetch_versions(self.http, until=as_of, part=part)
        by_section: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for entry in versions.entries:
            if entry.get("type") == "section" and entry.get("identifier"):
                by_section[entry["identifier"]].append(entry)
        current: dict[str, dict[str, Any]] = {}  # 目前有效的每一條 → 它的版本紀錄
        for section, entries in by_section.items():
            picked = ecfr.pick_version(entries, as_of)
            if picked and not picked.get("removed"):
                current[section] = picked
        previous = self._part_meta(src, part)  # 上一次存的目錄；還沒同步過就是 None
        label = f"{ecfr.TITLE} CFR Part {part} "
        if not current:
            if previous and previous["sections"] and not self.accept_suspicious:
                raise guard.SuspiciousData(label, [
                    f"來源的版本紀錄裡沒有任何現行條文，但上一次這個 Part 有 {len(previous['sections'])} 條"
                ])
            raise NotFound(f"eCFR 的版本紀錄裡沒有 Part {part}")

        # 資料庫裡已經有什麼？少了哪些、哪些版本日期對不上？
        known = {section: self.store.get_version(src.id, section) for section in current}
        outdated = [
            section
            for section, entry in current.items()
            if known[section] is None
            or known[section]["version_date"] != entry["date"]
            or self._clause_meta(src, section, entry["date"]) is None
        ]
        toc_changed = previous is None or set(previous["sections"]) != set(current)
        if not outdated and not toc_changed:
            return {
                "scope": part, "status": "ok", "as_of": as_of, "clauses_total": len(current),
                "added": [], "changed": [], "removed": [], "unchanged": len(current),
                "downloaded_full_text": False, "source_url": versions.url,
                "message": f"共 {len(current)} 條，版本紀錄與資料庫一致，沒有變更",
            }

        # 有缺或有變 → 一次下載整個 Part 的全文，逐條存入（只新增；內容相同的不會重複存）
        text = ecfr.fetch_part(self.http, part, as_of)
        first = ecfr.earliest_version(versions.entries)
        start, start_known = (
            self._find_ecfr_record_start(first["issue_date"]) if first else (None, False)
        )
        if first and not start_known:
            # 每一條的附屬資訊要記「是不是版本紀錄的起算版本」。查證不了就先不寫入、下次再試：
            # 紀錄只能新增，一旦存進「不知道」的附屬資訊，之後就改不掉，還會蓋過先前查證過的那一筆。
            raise SourceUnavailable(
                "下載到了條文，但無法向 eCFR 查證版本紀錄的起算日；為了不存進不完整的紀錄，這次沒有寫入"
            )
        # 入庫前把關：和上一次存的比一比，不對勁就整個 Part 都不寫入（規則與門檻在 guard.py）
        stored = {
            section: row["content"]
            for section in (previous["sections"] if previous else [])
            if (row := self.store.get_version(src.id, section)) is not None
        }
        concerns = guard.review(
            previous=stored if previous else None,
            incoming={item.section: (item.heading, item.text) for item in text.sections},
            declared=set(current),
        )
        if concerns and not self.accept_suspicious:
            raise guard.SuspiciousData(label, concerns)
        added: list[str] = []
        changed: list[dict[str, Any]] = []
        unchanged = 0
        toc: list[str] = []
        for item in text.sections:
            entry = current.get(item.section)
            version_date = entry["date"] if entry else ""
            before = self.store.get_version(src.id, item.section)
            _, is_new = self.store.add_version(
                src.id, item.section, ecfr.citation(item.section), item.heading, version_date,
                item.text, text.url,
            )
            if before is None:
                added.append(item.section)
            elif is_new:
                changed.append({
                    "clause_id": item.section,
                    "previous_version_date": before["version_date"] or None,
                    "version_date": version_date or None,
                })
            else:
                unchanged += 1
            baseline: bool | None = None
            section_first = ecfr.earliest_version(by_section.get(item.section, []))
            if entry and section_first:
                if section_first["date"] != version_date:
                    baseline = False
                elif start_known:
                    baseline = section_first["issue_date"] == start
            meta = {
                "amendment_history_note": item.amendment_note,
                "subpart": item.subpart,
                "subpart_heading": item.subpart_heading,
                "issued_on": entry.get("issue_date") if entry else None,
                "is_record_baseline": baseline,
                "record_starts_on": start,
            }
            self.store.add_version(
                src.id, META_PREFIX + item.section, f"{ecfr.citation(item.section)} 附屬資訊", "",
                version_date, json.dumps(meta, ensure_ascii=False, sort_keys=True), text.url,
            )
            toc.append(item.section)
        part_meta = {
            "heading": text.heading,
            "authority_note": text.authority_note,
            "source_note": text.source_note,
            "sections": toc,
        }
        self.store.add_version(
            src.id, PART_PREFIX + part, f"{ecfr.TITLE} CFR Part {part}", text.heading,
            max(entry["date"] for entry in current.values()),
            json.dumps(part_meta, ensure_ascii=False, sort_keys=True), text.url,
        )
        removed = sorted(set(previous["sections"]) - set(toc)) if previous else []
        report = {
            "scope": part, "status": "ok", "as_of": as_of, "clauses_total": len(toc),
            "added": added, "changed": changed, "removed": removed, "unchanged": unchanged,
            "downloaded_full_text": True, "source_url": text.url,
            "message": (
                f"共 {len(toc)} 條；新增 {len(added)}、變更 {len(changed)}、"
                f"移除 {len(removed)}、沒變 {unchanged}"
            ),
        }
        if concerns:  # 有疑點，但執行的人已經確認屬實（--accept-suspicious）
            report["accepted_concerns"] = concerns
            report["message"] += f"（已由人工確認後收錄；原本的疑點：{'；'.join(concerns)}）"
        return report

    def _sync_tw_report(self, src: Source) -> dict[str, Any]:
        before = [d for d in self.store.version_dates(src.id) if d]
        try:
            sync = self._sync_tw(src, force=True)
        except guard.SuspiciousData as exc:  # 入庫前把關擋下來的：這個版本什麼都沒有寫入
            self.store.record_check(src.id, False, None, str(exc))
            return {
                "source_id": src.id,
                "status": "suspicious",
                "message": str(exc),
                "scopes": [{"scope": "", "status": "suspicious", "message": str(exc), "reasons": exc.reasons}],
            }
        except SourceUnavailable as exc:
            self.store.record_check(src.id, False, None, str(exc))
            return {
                "source_id": src.id,
                "status": "source_unavailable",
                "message": f"連不上 {src.provider_name}，無法同步，也無法確認是否最新；本機資料沒有變動。",
                "error": str(exc),
                "scopes": [],
            }
        after = [d for d in self.store.version_dates(src.id) if d]
        latest = self._articles(src, after[0])
        report: dict[str, Any] = {
            "scope": "", "status": "ok", "as_of": sync.local_date, "clauses_total": len(latest),
            "added": [], "changed": [], "removed": [], "unchanged": len(latest),
            "downloaded_full_text": after != before, "source_url": twlaw.BULK_URLS[src.bulk_kind],
        }
        if not before:
            report.update(added=list(latest), unchanged=0)
            report["message"] = f"首次收錄，共 {len(latest)} 條（{after[0]} 版）"
        elif after[0] != before[0]:
            old = self._articles(src, before[0])
            added = [c for c in latest if c not in old]
            changed = [
                {"clause_id": c, "previous_version_date": before[0], "version_date": after[0]}
                for c in latest
                if c in old and old[c]["content"] != latest[c]["content"]
            ]
            removed = [c for c in old if c not in latest]
            report.update(
                added=added, changed=changed, removed=removed,
                unchanged=len(latest) - len(added) - len(changed),
            )
            report["message"] = (
                f"收錄新版本（{before[0]} → {after[0]}）：新增 {len(added)}、"
                f"變更 {len(changed)}、移除 {len(removed)}"
            )
        else:
            report["message"] = f"共 {len(latest)} 條（{after[0]} 版），沒有變更"
        if sync.lagging:
            report["message"] += "；官網已有更新的版本，但官方整包資料尚未提供"
        return {
            "source_id": src.id,
            "status": "outdated" if sync.lagging else "ok",
            "source_last_amended_on": sync.page_date,
            "checked_at": to_local(sync.check["checked_at"]),
            "scopes": [report],
            "warnings": sync.warnings,
            "message": report["message"],
        }

    # ════════════════════════════════════════════════════════════
    # 條文目錄
    # ════════════════════════════════════════════════════════════

    def list_clauses(self, source_id: str, scope: str | None = None) -> dict[str, Any]:
        """列出某個範圍的全部條文（條號、標題、版本日期）。會先確認資料庫是最新的。"""
        src = SOURCES.get(source_id)
        if src is None:
            return self._unknown_source(source_id)
        scope = (scope or "").strip() or None
        if src.provider == "ecfr":
            if scope and not _PART_RE.fullmatch(scope):
                return {"status": "invalid_input", "message": f"scope 看不懂：「{scope}」。{src.scope_hint}。"}
            return self._list_clauses_ecfr(src, [scope] if scope else list(src.sync_scopes))
        return self._list_clauses_tw(src, scope)

    def _list_clauses_ecfr(self, src: Source, parts: list[str]) -> dict[str, Any]:
        ready = self._ensure_ecfr_parts(src, parts)
        clauses: list[dict[str, Any]] = []
        part_infos: list[dict[str, Any]] = []
        for part in parts:
            meta = self._part_meta(src, part)
            if meta is None:
                continue
            for section in meta["sections"]:
                row = self.store.get_version(src.id, section)
                if row is None:
                    continue
                extra = self._clause_meta(src, section, row["version_date"]) or {}
                group = f"Part {part}"
                if extra.get("subpart_heading"):
                    group += f" > {extra['subpart_heading']}"
                clauses.append({
                    "clause_id": section,
                    "citation": row["citation"],
                    "heading": row["heading"],
                    "group": group,
                    "version_date": row["version_date"] or None,
                    "version_is_record_baseline": extra.get("is_record_baseline"),
                    "amendment_history_note": extra.get("amendment_history_note"),
                })
            part_infos.append({
                "scope": part,
                "heading": meta["heading"],
                "source_note": meta["source_note"],
                "authority_note": meta["authority_note"],
                "clauses": len(meta["sections"]),
            })
        missing = [part for part in parts if part not in {info["scope"] for info in part_infos}]
        if not clauses:
            problem = ready["problems"].get(parts[0], {})
            return {
                "status": problem.get("status", "source_unavailable"),
                "source_id": src.id,
                "scope": parts,
                "message": (
                    problem.get("message")
                    or f"連不上 {src.provider_name}，本機也沒有這個範圍的條文，無法列出目錄。"
                ),
                "error": ready["error"],
            }
        warnings = list(ready["warnings"])
        if missing:
            warnings.append(f"以下範圍沒有列出（來源沒有，或無法取得）：Part {'、'.join(missing)}。")
        return {
            "status": "ok" if ready["confirmed"] and not missing else ("unverified" if not ready["confirmed"] else "partial"),
            "source_id": src.id,
            "scope": parts,
            "total": len(clauses),
            "parts": part_infos,
            "clauses": clauses,
            "field_notes": VERSION_FIELD_NOTES,
            "provenance": {
                "source_url": ecfr.part_url(parts[0], ready["as_of"]) if ready["as_of"] else None,
                "as_of": ready["as_of"],
                "retrieved_at": to_local(now_utc()),
            },
            "freshness": {
                "confirmed": ready["confirmed"],
                "checked_at": ready["checked_at"],
                "note": (
                    f"已向 eCFR 確認，這份目錄是 {ready['as_of']} 當時有效的全部條文。"
                    if ready["confirmed"]
                    else "連不上來源，以下是本機資料庫裡的目錄，無法確認是否最新。"
                ),
            },
            "warnings": warnings,
            "message": (
                f"共 {len(clauses)} 條（Part {'、'.join(i['scope'] for i in part_infos)}）。"
                "這是完整目錄，請從中挑選要比對的條文；要看原文請用 get_clause。"
            ),
        }

    def _list_clauses_tw(self, src: Source, scope: str | None) -> dict[str, Any]:
        warnings: list[str] = []
        if scope:
            warnings.append("台灣法規不分範圍，scope 已忽略，以下列出整部法規。")
        status = "ok"
        checked_at = None
        try:
            sync = self._sync_tw(src)
        except SourceUnavailable as exc:
            self.store.record_check(src.id, False, None, str(exc))
            if not any(self.store.version_dates(src.id)):
                return {
                    "status": "source_unavailable",
                    "source_id": src.id,
                    "message": f"連不上 {src.provider_name}，本機也沒有收錄 {src.name}，無法列出目錄。",
                    "error": str(exc),
                }
            status = "unverified"
            warnings.append(f"連不上來源，以下是本機資料庫裡的目錄，無法確認是否最新（{exc}）。")
        else:
            checked_at = to_local(sync.check["checked_at"])
            if sync.lagging:
                status = "outdated"
                warnings.extend(sync.warnings)
        latest = next(d for d in self.store.version_dates(src.id) if d)
        clauses = [
            {
                "clause_id": clause_id,
                "citation": row["citation"],
                "heading": row["heading"],
                "group": row["heading"] or src.name,
                "opening": _normalize_spaces(row["content"])[:40],
                "version_date": row["version_date"],
            }
            for clause_id, row in self._articles(src, latest).items()
        ]
        return {
            "status": status,
            "source_id": src.id,
            "scope": None,
            "total": len(clauses),
            "clauses": clauses,
            "field_notes": (
                "台灣法規的條文沒有標題，heading 是所在的編／章／節，opening 是條文開頭的前 40 個字。"
                "version_date 是整部法規最近一次修正的日期，不代表每一條都在那天修正。"
            ),
            "provenance": {
                "source_url": twlaw.BULK_URLS[src.bulk_kind],
                "web_url": twlaw.page_url(src.pcode),
                "version_date": latest,
                "retrieved_at": to_local(now_utc()),
            },
            "freshness": {
                "confirmed": status == "ok",
                "checked_at": checked_at,
                "note": (
                    f"已向全國法規資料庫確認，這份目錄是 {latest} 版的全部條文。"
                    if status == "ok"
                    else "無法確認這份目錄是不是最新版，詳見 warnings。"
                ),
            },
            "warnings": warnings,
            "message": (
                f"{src.name}（{latest} 版）共 {len(clauses)} 條。"
                "這是完整目錄，請從中挑選要比對的條文；要看原文請用 get_clause。"
            ),
        }

    # ════════════════════════════════════════════════════════════
    # 本機搜尋（21 CFR 已同步的範圍）
    # ════════════════════════════════════════════════════════════

    def _search_ecfr_local(
        self, src: Source, query: str, part: str | None, limit: int
    ) -> dict[str, Any]:
        if part and not _PART_RE.fullmatch(part):
            return {
                "source_id": src.id, "status": "invalid_input", "results": [],
                "message": f"scope 看不懂：「{part}」。寫 Part 編號（例如 211），或寫 title 搜尋整個 Title 21。",
            }
        parts = [part] if part else list(src.sync_scopes)
        ready = self._ensure_ecfr_parts(src, parts)
        keywords = [k.lower() for k in query.split()]
        hits = []
        searched = []
        for scope in parts:
            meta = self._part_meta(src, scope)
            if meta is None:
                continue
            searched.append(scope)
            for section in meta["sections"]:
                row = self.store.get_version(src.id, section)
                if row is None:
                    continue
                haystack = f"{row['heading']}\n{row['content']}".lower()
                counts = [haystack.count(keyword) for keyword in keywords]
                if all(counts):
                    hits.append((sum(counts), scope, meta["heading"], row))
        if not searched:
            problem = ready["problems"].get(parts[0], {})
            return {
                "source_id": src.id,
                "status": problem.get("status", "source_unavailable"),
                "search_mode": "local_database",
                "message": problem.get("message")
                or f"連不上 {src.provider_name}，本機也沒有這個範圍的條文，無法搜尋。",
                "error": ready["error"],
                "results": [],
            }
        hits.sort(key=lambda hit: -hit[0])
        results = [
            {
                "source_id": src.id,
                "clause_id": row["clause_id"],
                "citation": row["citation"],
                "heading": row["heading"],
                "context": f"Part {scope}: {part_heading}",
                "excerpt": _excerpt(row["content"], keywords[0]),
                "version_date": row["version_date"] or None,
                "web_url": ecfr.web_url(row["clause_id"], ready["as_of"] or row["version_date"]),
                "retrieved_at": to_local(row["fetched_at"]),
            }
            for _, scope, part_heading, row in hits[:limit]
        ]
        return {
            "source_id": src.id,
            "status": "ok" if ready["confirmed"] else "unverified",
            "search_mode": "local_database",
            "searched_scope": [f"Part {scope}" for scope in searched],
            "matched": len(hits),
            "returned": len(results),
            "provenance": {
                "source_url": ecfr.part_url(searched[0], ready["as_of"]) if ready["as_of"] else None,
                "as_of": ready["as_of"],
            },
            "warnings": ready["warnings"],
            "message": (
                f"在本機資料庫搜尋 21 CFR Part {'、'.join(searched)}：符合 {len(hits)} 條，回傳 {len(results)} 條。"
                "比對方式是標題或內文必須包含每一個關鍵字（以空白分隔，不分大小寫）。"
                "只搜尋了上述 Part；要搜尋整個 Title 21，把 scope 設為 title（改用 eCFR 的線上搜尋）。"
            ),
            "field_notes": VERSION_FIELD_NOTES,
            "results": results,
        }

    # ════════════════════════════════════════════════════════════
    # 引述核對
    # ════════════════════════════════════════════════════════════

    def verify_quote(
        self, source_id: str, clause_id: str, quote: str, as_of: str | None = None
    ) -> dict[str, Any]:
        """用程式核對：這段引述是不是逐字出現在指定條文的官方原文裡。"""
        fragments = split_quote(quote)
        if not fragments:
            return {"status": "invalid_input", "verified": False, "message": "quote（引述）不可以是空的。"}

        as_of = (as_of or "").strip() or None
        clause = self._stored_clause(source_id, clause_id, as_of) or self.get_clause(
            source_id, clause_id, as_of
        )
        if "text" not in clause:
            return {
                "status": clause["status"],
                "verified": False,
                "source_id": source_id,
                "clause_id": clause.get("clause_id", clause_id),
                "message": f"無法核對，因為取不到這一條的原文。{clause.get('message', '')}",
            }

        verified, checked = match_quote(quote, f"{clause['heading']}\n{clause['text']}")

        warnings = list(clause.get("warnings", []))
        if verified and sum(len(f) for f in fragments) < 20:
            warnings.append("引述很短，就算一致也不足以證明引用正確，請引述完整的句子。")
        if clause["status"] != "ok":
            warnings.append(f"這一條原文的狀態是 {clause['status']}：核對的是本機存的版本，無法確認是否最新。")
        provenance = clause["provenance"]
        return {
            "status": "ok",
            "verified": verified,
            "source_id": source_id,
            "clause_id": clause["clause_id"],
            "citation": clause["citation"],
            "fragments": checked,
            "comparison": QUOTE_COMPARISON,
            "clause_status": clause["status"],
            "provenance": {
                "version_date": provenance["version_date"],
                "as_of": provenance["as_of"],
                "source_url": provenance["source_url"],
                "web_url": provenance["web_url"],
                "retrieved_at": provenance["retrieved_at"],
                "checksum": provenance["checksum"],
            },
            "warnings": warnings,
            "message": (
                f"核對通過：引述逐字出現在 {clause['citation']} 的官方原文裡。"
                if verified
                else f"核對不通過：引述和 {clause['citation']} 的官方原文不一致，請不要採用這段引述。"
                "請改用 get_clause 回傳的 text 重新引述。"
            ),
        }

    # ════════════════════════════════════════════════════════════
    # 共用的小工具
    # ════════════════════════════════════════════════════════════

    def _ensure_ecfr_parts(self, src: Source, parts: list[str]) -> dict[str, Any]:
        """讀資料庫之前，先確認這些 Part 已同步而且是最新的。連不上時如實記下。"""
        outcome: dict[str, Any] = {
            "confirmed": False, "as_of": None, "checked_at": None,
            "warnings": [], "problems": {}, "error": None,
        }
        recent = [self._ecfr_part_checks.get(part) for part in parts]
        if all(
            seen and time.monotonic() - seen["at"] < ECFR_RECHECK_AFTER_SECONDS for seen in recent
        ):
            # 這些 Part 幾分鐘內才確認過 → 直接沿用，不再連線（checked_at 是當時確認的時間）
            oldest = min(recent, key=lambda seen: seen["at"])
            outcome.update(confirmed=True, as_of=oldest["as_of"], checked_at=oldest["checked_at"])
            return outcome
        try:
            status = ecfr.fetch_title_status(self.http)
        except (SourceUnavailable, NotFound) as exc:
            check = self.store.record_check(src.id, False, None, str(exc))
            outcome["checked_at"] = to_local(check["checked_at"])
            outcome["error"] = str(exc)
            outcome["warnings"].append(f"連不上來源，以下是本機資料庫的內容，無法確認是否最新（{exc}）。")
            return outcome
        outcome["as_of"] = status.up_to_date_as_of
        notes = []
        flagged = []
        confirmed = True
        for part in parts:
            try:
                report = self._sync_ecfr_part(src, part, status)
                notes.append(f"Part {part}：{report['message']}")
            except NotFound as exc:
                outcome["problems"][part] = {
                    "status": "not_found",
                    "message": f"查不到：21 CFR 沒有 Part {part}（{exc}）。",
                }
            except SourceUnavailable as exc:
                confirmed = False
                outcome["error"] = str(exc)
                if isinstance(exc, guard.SuspiciousData):
                    flagged.append(str(exc))
                outcome["problems"][part] = {
                    "status": "source_unavailable",
                    "message": f"Part {part} 無法同步，也無法確認是否最新。",
                }
                outcome["warnings"].append(f"Part {part} 無法向來源確認是否最新（{exc}）。")
        check = self.store.record_check(
            src.id, confirmed, status.latest_amended_on if confirmed else None,
            "；".join(flagged + notes) or "同步檢查",
        )
        outcome["confirmed"] = confirmed
        outcome["checked_at"] = to_local(check["checked_at"])
        for part in parts:
            if part not in outcome["problems"]:
                self._remember_ecfr_part(part, status.up_to_date_as_of, outcome["checked_at"])
        if status.import_in_progress:
            outcome["warnings"].append("eCFR 正在匯入新資料，稍後內容可能更新。")
        return outcome

    def _remember_ecfr_part(self, part: str, as_of: str, checked_at: str) -> None:
        """記下「這個 Part 剛剛確認過是最新的」。"""
        self._ecfr_part_checks[part] = {"at": time.monotonic(), "as_of": as_of, "checked_at": checked_at}

    def _stored_clause(
        self, source_id: str, clause_id: str, as_of: str | None
    ) -> dict[str, Any] | None:
        """（21 CFR 現行條文）所屬的 Part 已同步時，直接用資料庫裡的原文。

        回傳的樣子和 get_clause 一樣。這樣核對很多段引述時，不必每一段都重新向來源抓全文。
        其他情況（台灣法規、指定了 as_of、Part 沒有同步成功）回傳 None，改走 get_clause。
        """
        src = SOURCES.get(source_id)
        section = ecfr.normalize_section(clause_id or "") if src and src.provider == "ecfr" else None
        if not section or as_of:
            return None
        part = section.split(".")[0]
        ready = self._ensure_ecfr_parts(src, [part])
        meta = self._part_meta(src, part)
        row = self.store.get_version(src.id, section)
        if row is None or meta is None or section not in meta["sections"]:
            return None
        return {
            "status": "ok" if ready["confirmed"] else "unverified",
            "source_id": src.id,
            "clause_id": section,
            "citation": row["citation"],
            "heading": row["heading"],
            "text": row["content"],
            "provenance": {
                "version_date": row["version_date"] or None,
                "as_of": ready["as_of"],
                "source_url": row["source_url"],
                "web_url": ecfr.web_url(section, ready["as_of"] or row["version_date"]),
                "retrieved_at": to_local(row["fetched_at"]),
                "checksum": row["checksum"],
            },
            "warnings": list(ready["warnings"]),
        }

    def _part_meta(self, src: Source, part: str) -> dict[str, Any] | None:
        """資料庫裡某個 Part 最新的目錄與 Part 層級註記；還沒同步過就是 None。"""
        row = self.store.get_version(src.id, PART_PREFIX + part)
        return json.loads(row["content"]) if row else None

    def _clause_meta(self, src: Source, clause_id: str, version_date: str) -> dict[str, Any] | None:
        """某一條、某個版本的附屬資訊；沒有就是 None。"""
        row = self.store.get_version(src.id, META_PREFIX + clause_id, version_date or None)
        if row is None or row["version_date"] != version_date:
            return None
        return json.loads(row["content"])

    def _articles(self, src: Source, version_date: str) -> dict[str, dict[str, Any]]:
        """某個版本下的全部條文（不含「_」開頭的附屬紀錄），依原本的條號順序。"""
        return {
            row["clause_id"]: row
            for row in self.store.snapshot(src.id, version_date)
            if not row["clause_id"].startswith("_")
        }


QUOTE_COMPARISON = (
    "逐字比對、區分大小寫；只把連續的空白（含換行）視為一個空白。"
    "引述最外層的引號會去掉；引述中的刪節號（… 或 ...）視為分段，每一段都必須依序出現在原文裡。"
)


def split_quote(quote: str | None) -> list[str]:
    """把一段引述整理成要核對的片段：去掉最外層的引號，在刪節號的地方分段，空白正規化。"""
    text = (quote or "").strip()
    while len(text) >= 2 and text[0] in _QUOTE_MARKS and text[-1] in _QUOTE_MARKS:
        text = text[1:-1].strip()  # 去掉包在最外面的引號
    fragments = [_normalize_spaces(part) for part in _ELLIPSIS_RE.split(text)]
    return [fragment for fragment in fragments if fragment]


def match_quote(quote: str | None, original: str) -> tuple[bool, list[dict[str, Any]]]:
    """核對一段引述是不是逐字出現在原文裡。回傳（全部通過嗎, 每個片段的核對結果）。

    固定規則的程式，不使用語言模型；規則見 QUOTE_COMPARISON。引述是空的時回傳（False, []）。
    verify_quote 工具和不需對話的比對流程用的是同一個函式。
    """
    fragments = split_quote(quote)
    official = _normalize_spaces(original)
    position = 0
    checked: list[dict[str, Any]] = []
    for fragment in fragments:
        index = official.find(fragment, position)
        if index >= 0:
            checked.append({"text": fragment, "found": True})
            position = index + len(fragment)
            continue
        anywhere = official.find(fragment)
        item: dict[str, Any] = {"text": fragment, "found": False}
        if anywhere >= 0:
            item["problem"] = "這一段在原文裡有，但出現的順序和引述不同。"
        else:
            matched = _longest_matching_prefix(fragment, official)
            item["matched_prefix"] = fragment[:matched]
            item["problem"] = (
                f"前 {matched} 個字元與原文一致，從「{fragment[matched:matched + 40]}」開始對不上。"
                if matched >= 10
                else "原文裡找不到這一段。"
            )
        checked.append(item)
    return bool(checked) and all(item["found"] for item in checked), checked


def _longest_matching_prefix(fragment: str, official: str) -> int:
    """引述的開頭有多少個字元能在原文裡找到（用來指出從哪裡開始對不上）。"""
    low, high = 0, len(fragment)
    while low < high:
        middle = (low + high + 1) // 2
        if fragment[:middle] in official:
            low = middle
        else:
            high = middle - 1
    return low


def _excerpt(content: str, keyword: str, before: int = 60, after: int = 140) -> str:
    """擷取關鍵字前後的一小段文字，方便判斷是不是要找的那一條。"""
    flat = content.replace("\n", " ")
    index = flat.lower().find(keyword)
    if index < 0:
        return flat[: before + after]
    start = max(0, index - before)
    end = min(len(flat), index + len(keyword) + after)
    return ("…" if start > 0 else "") + flat[start:end] + ("…" if end < len(flat) else "")
