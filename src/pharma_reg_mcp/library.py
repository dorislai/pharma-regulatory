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
# 整個 Title 的分章：每個 Part 在哪一個 Chapter、哪一個 Subchapter（一行一個 Part 的 JSON）。
# 設定頁面用它把兩百多個 Part 分組；只有在「一次下載整個 Title」的時候才拿得到，所以單獨存一筆。
TITLE_STRUCTURE_ID = "_title:structure"

# 整批同步 21 CFR 時，需要重新下載全文的 Part 超過這個數目，就改成一次下載整個 Title（一個請求、約 4 MB）；
# 沒超過就一個 Part 一個請求（每個幾十 KB）。平常一天有變動的 Part 是 0 到幾個。
WHOLE_TITLE_WHEN_MORE_THAN = 5
# 同步結果的摘要裡，最多點名幾個有變動的 Part（其餘只寫總數；完整的在變更清單）
MAX_PARTS_IN_SUMMARY = 12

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

        self._tw_bulk_cache = {}  # 台灣的整包資料在這一次同步裡只下載一次
        try:
            results = [self._sync_one(src, scope) for src in targets]
        finally:
            self._tw_bulk_cache = None  # 整包資料很大（上百 MB），同步完就丟掉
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
            if scope:
                return self._sync_ecfr(src, [scope])
            if "*" in src.sync_scopes:
                return self._sync_ecfr_title(src)  # 整個 Title：用整批的方式，不一個 Part 一個 Part 問
            return self._sync_ecfr(src, list(src.sync_scopes))
        return self._sync_tw_report(src)

    def _default_parts(self, src: Source) -> list[str]:
        """（21 CFR）列目錄、本機搜尋沒有指定 Part 時看哪幾個。"""
        return list(src.default_scopes) if "*" in src.sync_scopes else list(src.sync_scopes)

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
        removal_dates: dict[str, str] = {}       # 版本紀錄明講已經移除的條文 → 移除的日期
        for section, entries in by_section.items():
            picked = ecfr.pick_version(entries, as_of)
            if picked and picked.get("removed"):
                removal_dates[section] = picked["date"]
            elif picked:
                current[section] = picked
        previous = self._part_meta(src, part)  # 上一次存的目錄；還沒同步過就是 None
        if not current:
            if previous and previous["sections"]:
                return self._clear_ecfr_part(src, part, previous, removal_dates, as_of, versions.url)
            if previous is not None:  # 上一次就已經沒有條文了（例如整個 Part 已改成保留）
                return {
                    "scope": part, "status": "ok", "as_of": as_of, "clauses_total": 0,
                    "added": [], "changed": [], "removed": [], "unchanged": 0,
                    "downloaded_full_text": False, "source_url": versions.url,
                    "message": "這個 Part 目前沒有現行條文（和上一次一樣），沒有變更",
                }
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
        return self._write_ecfr_part(src, part, text, current, by_section, previous, start, start_known,
                                     set(removal_dates), as_of)

    def _write_ecfr_part(
        self,
        src: Source,
        part: str,
        text: ecfr.PartText,
        current: dict[str, dict[str, Any]],
        by_section: dict[str, list[dict[str, Any]]],
        previous: dict[str, Any] | None,
        start: str | None,
        start_known: bool,
        removed_officially: set[str],
        as_of: str,
    ) -> dict[str, Any]:
        """把一個 Part 這次抓到的全文寫進資料庫：先過入庫前把關，通過了才在同一批裡全部寫入。

        單獨同步一個 Part、整個 Title 一起同步，走的都是這一個函式。
        current 是版本紀錄列為現行有效的每一條；previous 是上一次存的目錄（第一次收錄是 None）。
        """
        label = f"{ecfr.TITLE} CFR Part {part} "
        # 入庫前把關：和上一次存的比一比，不對勁就整個 Part 都不寫入（規則與門檻在 guard.py）
        stored_rows = {
            section: row
            for section in (previous["sections"] if previous else [])
            if (row := self.store.get_version(src.id, section)) is not None
        }
        concerns = guard.review(
            previous={section: row["content"] for section, row in stored_rows.items()} if previous else None,
            incoming={item.section: (item.heading, item.text) for item in text.sections},
            declared=set(current),
            removed_officially=removed_officially,
            # 版本紀錄說這一條有新版本（版本日期和上一次存的不同）
            revised_officially={
                section for section, entry in current.items()
                if section in stored_rows and stored_rows[section]["version_date"] != entry["date"]
            },
        )
        if concerns and not self.accept_suspicious:
            raise guard.SuspiciousData(label, concerns)
        added: list[str] = []
        changed: list[dict[str, Any]] = []
        unchanged = 0
        toc: list[str] = []
        with self.store.transaction():  # 一個 Part 要嘛整個寫入，要嘛完全不寫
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
            part_meta: dict[str, Any] = {
                "heading": text.heading,
                "authority_note": text.authority_note,
                "source_note": text.source_note,
                "sections": toc,
            }
            # 來源有、但沒有收錄的東西：有才記（沒有附錄、沒有圖的 Part，目錄的樣子和以前一樣）
            if text.appendices:
                part_meta["appendices_not_included"] = text.appendices
            if text.images_by_section:
                part_meta["images_not_included"] = text.images_by_section
            dates = [entry["date"] for entry in current.values()]
            self.store.add_version(
                src.id, PART_PREFIX + part, f"{ecfr.TITLE} CFR Part {part}", text.heading,
                max(dates) if dates else as_of,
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

    def _clear_ecfr_part(
        self, src: Source, part: str, previous: dict[str, Any], removal_dates: dict[str, str],
        as_of: str, source_url: str,
    ) -> dict[str, Any]:
        """一個 Part 已經沒有任何現行條文（例如官方把整個 Part 改成保留）：把它的目錄記成空的。

        上一次的每一條，版本紀錄都明講移除了 → 是官方的變動，照實記下，不擋。
        有任何一條的消失是版本紀錄沒有交代的 → 可疑，不寫入（除非人已經確認）。
        過去存的條文版本都原封不動留著。
        """
        gone = list(previous["sections"])
        unexplained = [section for section in gone if section not in removal_dates]
        concerns = [
            f"來源的版本紀錄裡沒有任何現行條文，但上一次這個 Part 有 {len(gone)} 條，"
            f"其中 {len(unexplained)} 條版本紀錄沒有說它被移除"
        ] if unexplained else []
        if concerns and not self.accept_suspicious:
            raise guard.SuspiciousData(f"{ecfr.TITLE} CFR Part {part} ", concerns)
        cleared = {**previous, "sections": []}
        heading = self.store.get_version(src.id, PART_PREFIX + part)["heading"]
        self.store.add_version(
            src.id, PART_PREFIX + part, f"{ecfr.TITLE} CFR Part {part}", heading,
            max((removal_dates[section] for section in gone if section in removal_dates), default=as_of),
            json.dumps(cleared, ensure_ascii=False, sort_keys=True), source_url,
        )
        report = {
            "scope": part, "status": "ok", "as_of": as_of, "clauses_total": 0,
            "added": [], "changed": [], "removed": sorted(gone), "unchanged": 0,
            "downloaded_full_text": False, "source_url": source_url,
            "message": f"官方已移除這個 Part 的全部 {len(gone)} 條條文（版本紀錄逐條記載了移除）；過去的版本仍然保留",
        }
        if concerns:
            report["accepted_concerns"] = concerns
            report["message"] += f"（已由人工確認後收錄；原本的疑點：{'；'.join(concerns)}）"
        return report

    # ── 整個 Title 一起同步 ─────────────────────────────────────────

    def _sync_ecfr_title(self, src: Source) -> dict[str, Any]:
        """同步整個 Title 21：先用版本紀錄找出哪些 Part 有缺或有變，只下載那些 Part 的全文。

        對官方介面的請求數：Title 狀態 1 個、版本清單一頁 1000 筆（目前 16 頁）；
        全文是「有變動的 Part 一個請求」，超過幾個就改成「整個 Title 一個請求」。不會一條一條去問。
        """
        def unavailable(exc: Exception) -> dict[str, Any]:
            self.store.record_check(src.id, False, None, str(exc))
            return {
                "source_id": src.id,
                "status": "source_unavailable",
                "message": f"連不上 {src.provider_name}，無法同步，也無法確認是否最新；本機資料沒有變動。",
                "error": str(exc),
                "scopes": [],
            }

        try:
            status = ecfr.fetch_title_status(self.http)
            versions = ecfr.fetch_versions(self.http, until=status.up_to_date_as_of)
            if versions.truncated:
                raise SourceUnavailable(
                    f"eCFR 的版本清單沒有抓完整（來源說有 {versions.total:,} 筆，只拿到 {len(versions.entries):,} 筆）："
                    f"{versions.url}"
                )
        except (SourceUnavailable, NotFound) as exc:
            return unavailable(exc)
        as_of = status.up_to_date_as_of

        # ── 版本紀錄說：現在有哪些條文、各自是哪個版本、哪些已經移除 ──
        by_section: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for entry in versions.entries:
            if entry.get("type") == "section" and entry.get("identifier"):
                by_section[entry["identifier"]].append(entry)
        current: dict[str, dict[str, Any]] = {}
        removal_dates: dict[str, str] = {}
        by_part: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for section, entries in by_section.items():
            picked = ecfr.pick_version(entries, as_of)
            if picked and picked.get("removed"):
                removal_dates[section] = picked["date"]
            elif picked:
                current[section] = picked
                by_part[str(picked.get("part") or section.split(".")[0])][section] = picked

        # ── 資料庫裡現在有什麼（一次查完，不一條一條問）──
        index = self.store.latest_index(src.id)
        tocs = {
            clause_id[len(PART_PREFIX):]: json.loads(row["content"])
            for clause_id, row in self.store.latest_with_prefix(src.id, PART_PREFIX).items()
        }
        previous_all = {section for toc in tocs.values() for section in toc["sections"]}

        def flagged(concerns: list[str]) -> dict[str, Any]:
            """整個 Title 這次的資料可疑：什麼都不寫入。"""
            problem = guard.SuspiciousData(f"{ecfr.TITLE} CFR（整個 Title）", concerns)
            check = self.store.record_check(src.id, False, None, str(problem))
            return {
                "source_id": src.id, "status": "suspicious",
                "source_last_amended_on": status.latest_amended_on, "source_up_to_date_as_of": as_of,
                "checked_at": to_local(check["checked_at"]),
                "scopes": [{"scope": "", "status": "suspicious", "message": str(problem), "reasons": concerns}],
                "message": str(problem),
            }

        accepted: list[str] = []
        concerns = guard.review_title(
            previous_all, set(current), set(removal_dates),
            redated={s for s in previous_all & current.keys() if s in index and index[s]["version_date"] != current[s]["date"]},
        )
        if concerns and not self.accept_suspicious:
            return flagged(concerns)
        accepted += concerns

        # ── 哪些 Part 需要重新下載全文：目錄不一樣，或有條文缺了、版本日期對不上 ──
        need: list[str] = []
        emptied: list[str] = []
        for part in sorted(set(by_part) | set(tocs), key=_part_order):
            now, toc = by_part.get(part, {}), tocs.get(part)
            if not now:
                if toc and toc["sections"]:
                    emptied.append(part)
                continue
            if toc is None or set(toc["sections"]) != set(now) or any(
                section not in index
                or index[section]["version_date"] != entry["date"]
                or index.get(META_PREFIX + section, {}).get("version_date") != entry["date"]
                for section, entry in now.items()
            ):
                need.append(part)

        # ── 下載全文：少數幾個 Part 就一個一個拿；很多，或還沒有分章資料，就整個 Title 一次拿 ──
        structure = self._title_structure(src)
        whole = structure is None or len(need) > WHOLE_TITLE_WHEN_MORE_THAN or any(part not in structure for part in need)
        texts: dict[str, ecfr.PartText] = {}
        failures: dict[str, dict[str, Any]] = {}
        title: ecfr.TitleText | None = None
        if whole:
            try:
                title = ecfr.fetch_title(self.http, as_of)
            except (SourceUnavailable, NotFound) as exc:
                return unavailable(exc)
            concerns = guard.review_title_text(len(current), sum(len(item.sections) for item in title.parts.values()))
            if concerns and not self.accept_suspicious:
                return flagged(concerns)
            accepted += concerns
            texts = title.parts
        else:
            for part in need:
                try:
                    texts[part] = ecfr.fetch_part(self.http, part, as_of)
                except NotFound as exc:
                    failures[part] = {"scope": part, "status": "not_found",
                                      "message": f"來源沒有 Part {part} 的條文（{exc}）。"}
                except SourceUnavailable as exc:
                    failures[part] = {"scope": part, "status": "source_unavailable",
                                      "message": f"Part {part} 同步失敗，無法確認是否最新。", "error": str(exc)}

        # ── 寫入：一個 Part 一批；某個 Part 被把關擋下，只有那個 Part 不寫，其他照常 ──
        first = ecfr.earliest_version(versions.entries)
        start = first["issue_date"] if first else None  # 整個 Title 的版本紀錄裡最早的那一期，就是起算日
        if start:
            self._ecfr_record_start = start
        scopes: list[dict[str, Any]] = []
        for part in sorted([*need, *emptied], key=_part_order):
            try:
                if part in failures:
                    scopes.append(failures[part])
                elif part in emptied:
                    scopes.append(self._clear_ecfr_part(src, part, tocs[part], removal_dates, as_of, versions.url))
                else:
                    text = texts.get(part) or ecfr.PartText(part, "", "", "", title.url if title else "", [])
                    scopes.append(self._write_ecfr_part(
                        src, part, text, by_part[part], by_section, tocs.get(part), start, True,
                        set(removal_dates), as_of,
                    ))
            except guard.SuspiciousData as exc:
                scopes.append({"scope": part, "status": "suspicious", "message": str(exc), "reasons": exc.reasons})
        if title is not None:
            self._store_title_structure(src, title, as_of)

        # ── 檢查紀錄與摘要 ──
        troubled = [scope for scope in scopes if scope["status"] != "ok"]
        suspicious = [scope for scope in troubled if scope["status"] == "suspicious"]
        touched = [scope for scope in scopes if scope["status"] == "ok"]
        summary = (
            f"整個 Title {ecfr.TITLE}：{len(by_part):,} 個 Part、{len(current):,} 條現行條文"
            f"（eCFR 資料更新至 {as_of}）；" + _parts_summary(touched, troubled)
        )
        if accepted:
            summary += f"（已由人工確認後收錄；原本的疑點：{'；'.join(accepted)}）"
        # 只要有一個 Part 連不上或資料可疑，這次檢查就記成「沒有成功」：
        # 不能讓「一部分沒有確認」在檢查紀錄裡看起來像「已確認是最新的」。
        confirmed = not troubled
        detail = f"整批同步。{summary}"
        if suspicious:  # 檢查紀錄以「可疑，需要人工確認」開頭，status.json 才分得出這不是單純連不上
            detail = "；".join(scope["message"] for scope in suspicious) + "｜" + detail
        check = self.store.record_check(src.id, confirmed, status.latest_amended_on if confirmed else None, detail)
        skipped = {scope["scope"] for scope in troubled}
        for part in by_part:
            if part not in skipped:
                self._remember_ecfr_part(part, as_of, to_local(check["checked_at"]))
        return {
            "source_id": src.id,
            "status": "suspicious" if suspicious else ("partial" if troubled else "ok"),
            "source_last_amended_on": status.latest_amended_on,
            "source_up_to_date_as_of": as_of,
            "checked_at": to_local(check["checked_at"]),
            "parts_checked": len(by_part),
            "clauses_total": len(current),
            "parts_unchanged": len(by_part) - len({scope["scope"] for scope in scopes} & set(by_part)),
            "full_text_requests": 1 if whole else len(need),
            "downloaded_whole_title": whole,
            "scopes": scopes,
            "message": summary,
        }

    def _title_structure(self, src: Source) -> dict[str, dict[str, Any]] | None:
        """資料庫裡最新的分章資料：{Part 編號: {chapter, subchapter, …}}；還沒有就是 None。"""
        row = self.store.get_version(src.id, TITLE_STRUCTURE_ID)
        if row is None:
            return None
        return {item["part"]: item for item in map(json.loads, row["content"].split("\n"))}

    def _store_title_structure(self, src: Source, title: ecfr.TitleText, as_of: str) -> None:
        """記下每個 Part 在哪一個 Chapter、哪一個 Subchapter。內容和上一次一樣就不再存一筆。"""
        content = "\n".join(
            json.dumps({
                "part": item.part, "heading": item.heading, "has_clauses": bool(item.sections),
                "chapter": item.chapter, "chapter_heading": item.chapter_heading,
                "subchapter": item.subchapter, "subchapter_heading": item.subchapter_heading,
            }, ensure_ascii=False, sort_keys=True)
            for item in title.parts.values()
        )
        latest = self.store.get_version(src.id, TITLE_STRUCTURE_ID)
        if latest is None or latest["content"] != content:
            self.store.add_version(
                src.id, TITLE_STRUCTURE_ID, f"{ecfr.TITLE} CFR 的分章", f"Title {ecfr.TITLE}", as_of, content, title.url,
            )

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
            return self._list_clauses_ecfr(src, [scope] if scope else self._default_parts(src))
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
        parts = [part] if part else self._default_parts(src)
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


def _part_order(part: str) -> tuple[int, str]:
    """Part 編號的順序：11 排在 210 前面。"""
    digits = re.match(r"\d+", part)
    return (int(digits.group(0)) if digits else 10**9, part)


def _parts_summary(touched: list[dict[str, Any]], troubled: list[dict[str, Any]]) -> str:
    """整個 Title 同步結果的一句摘要：幾個 Part 有變動、點名前幾個；其餘只寫總數。"""
    pieces: list[str] = []
    if touched:
        named = "、".join(
            f"Part {scope['scope']}（新增 {len(scope['added'])}、變更 {len(scope['changed'])}、移除 {len(scope['removed'])}）"
            for scope in touched[:MAX_PARTS_IN_SUMMARY]
        )
        more = f" …等共 {len(touched)} 個" if len(touched) > MAX_PARTS_IN_SUMMARY else ""
        total = lambda key: sum(len(scope[key]) for scope in touched)  # noqa: E731
        pieces.append(
            f"{len(touched)} 個 Part 有變動（合計新增 {total('added'):,} 條、變更 {total('changed'):,} 條、"
            f"移除 {total('removed'):,} 條）：{named}{more}"
        )
    else:
        pieces.append("條文都和資料庫一致，沒有變更")
    if troubled:
        named = "、".join(f"Part {scope['scope']}" for scope in troubled[:MAX_PARTS_IN_SUMMARY])
        more = f" …等共 {len(troubled)} 個" if len(troubled) > MAX_PARTS_IN_SUMMARY else ""
        pieces.append(f"另有 {len(troubled)} 個 Part 沒有寫入（資料可疑或連不上）：{named}{more}")
    return "；".join(pieces)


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
