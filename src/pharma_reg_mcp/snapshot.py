"""法規快照：把資料庫的內容寫成專案裡的文字檔（匯出），以及把文字檔載回資料庫（匯入）。

為什麼需要：本機資料庫是一個 SQLite 檔，不適合放進版本庫，也沒辦法放在唯讀的執行環境裡。
快照是同一份資料的文字版，可以跟著專案一起保存，每次變動在版本紀錄裡都看得到。

快照資料夾裡有三種檔案：
1. 條文檔      每個法源＋範圍一個 JSON 檔（21 CFR 一個 Part 一個檔，另有一個 title.json 記整個 Title 的分章；
               台灣法規一部一個檔），收錄資料庫裡每一筆條文版本的全部欄位。
2. status.json 每個法源最近一次檢查的時間與結果、最近一次成功的檢查、最近一次偵測到來源改版的檢查，
               以及（沒有成功確認時）是從哪一次檢查開始的。
3. index.json  索引：每個條文檔的指紋與大小、每個法源有哪些範圍可以選、各有幾條。它是從條文檔算出來的，
               用途是讓「只需要其中幾個檔案」的程式（比對流程、設定頁面）不必把兩百多個檔案全部讀一遍。

匯出時另外會算出一份「變更清單」：和資料夾裡原有的快照相比，這次有哪些條文出現新版本。

守住的規則（全部是固定程式，不使用任何語言模型）：
- 輸出是決定性的：同樣的資料庫內容，寫出來的條文檔逐位元組相同。
- 快照只增不減：匯出到已經有快照的資料夾時，舊快照裡的每一筆紀錄都必須原封不動還在，否則中止、不寫任何檔案。
- 匯入時每一筆都重新計算內容指紋，和快照裡記的不一致就整批拒絕。
- 連不上來源的檢查，在 status.json 裡照實記成 source_unavailable，不會寫成「沒有變更」。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from .guard import SUSPICIOUS_MARK
from .library import META_PREFIX, PART_PREFIX, TITLE_STRUCTURE_ID
from .registry import SOURCES
from .sources import ecfr, twlaw
from .store import Store, checksum_of

CLAUSES_FORMAT = "pharma-reg-mcp/clauses/1"
STATUS_FORMAT = "pharma-reg-mcp/status/1"
CHANGES_FORMAT = "pharma-reg-mcp/changes/1"
INDEX_FORMAT = "pharma-reg-mcp/index/1"
STATUS_FILE = "status.json"
INDEX_FILE = "index.json"
NOT_CLAUSE_FILES = (STATUS_FILE, INDEX_FILE)  # 資料夾裡不是條文檔的兩個檔案
TITLE_FILE = "title.json"  # （21 CFR）整個 Title 層級的紀錄放這個檔

# 條文檔裡每一筆版本的欄位與順序（資料庫 clause_versions 的全部欄位；
# source_id 與 clause_id 寫在外層，content 拆成一行一個元素的 content_lines）。
_TEXT_FIELDS = ("version_date", "citation", "heading", "checksum", "source_url", "fetched_at")
_ROW_FIELDS = ("id", "source_id", "clause_id", "citation", "heading", "version_date",
               "content", "checksum", "source_url", "fetched_at")

_RESULT_OK = "ok"
_RESULT_DOWN = "source_unavailable"  # 連不上來源，無法確認是否最新
_RESULT_FLAGGED = "suspicious"       # 連上了，但抓到的資料可疑、沒有寫入，需要人工確認
_CHECK_ROLES = ("last_change_detected", "last_successful_check", "failing_since", "last_check")  # 由舊到新

# 變更清單裡會逐筆列出的三種情況（另外兩種只計數：redated、backfilled）
LISTED_KINDS = ("changed", "added", "removed")

_SAFE_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")


class SnapshotError(Exception):
    """快照的完整性檢查沒有通過（內容與指紋不符、格式不對、或匯出會讓既有紀錄消失或改變）。"""


# ════════════════════════════════════════════════════════════
# 資料庫的紀錄 ⇄ 檔案內容
# ════════════════════════════════════════════════════════════


def file_for(source_id: str, clause_id: str) -> str:
    """這一筆紀錄要寫進哪個檔案（相對於快照資料夾的路徑）。"""
    if not _SAFE_NAME.fullmatch(source_id):
        raise SnapshotError(f"法源代號「{source_id}」不能當作檔名。")
    source = SOURCES.get(source_id)
    if source is not None and source.provider == "ecfr":
        if clause_id.startswith("_title:"):
            return f"{source_id}/{TITLE_FILE}"  # 整個 Title 層級的紀錄（分章）
        return f"{source_id}/part-{_ecfr_part(clause_id) or 'other'}.json"  # 21 CFR：一個 Part 一個檔
    return f"{source_id}.json"  # 其他法源：整部法規一個檔


def _ecfr_part(clause_id: str) -> str | None:
    """條號屬於哪個 Part（附屬紀錄跟著它所屬的條文或 Part 走）。"""
    for prefix in (META_PREFIX, PART_PREFIX):
        if clause_id.startswith(prefix):
            clause_id = clause_id[len(prefix):]
    match = re.match(r"\d+", clause_id)
    return match.group(0) if match else None


def _natural(text: str) -> tuple[tuple[int, Any], ...]:
    """讓 211.67 排在 211.110 前面、第 6 條排在第 6-1 條前面的排序依據。"""
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in re.findall(r"\d+|\D+", text))


def _record_order(clause_id: str) -> tuple[Any, ...]:
    """檔案裡的固定順序：Part 的目錄最前面，接著每一條和它的附屬資訊，最後是整部法規的附屬紀錄。"""
    if clause_id.startswith(PART_PREFIX):
        return (0, _natural(clause_id[len(PART_PREFIX):]), 0, clause_id)
    if clause_id.startswith(META_PREFIX):
        return (1, _natural(clause_id[len(META_PREFIX):]), 1, clause_id)
    if clause_id.startswith("_"):
        return (2, _natural(clause_id), 0, clause_id)
    return (1, _natural(clause_id), 0, clause_id)


def _key(row: dict[str, Any]) -> tuple[str, str, str, str]:
    """資料庫用來認定「同一筆版本」的四個欄位。"""
    return (row["source_id"], row["clause_id"], row["version_date"], row["checksum"])


def _label(row: dict[str, Any]) -> str:
    return f"{row['citation']}（{row['source_id']} {row['clause_id']}，版本 {row['version_date'] or '不明'}）"


def _render(document: dict[str, Any]) -> bytes:
    """固定的寫法：UTF-8、中文不轉義、縮排兩格、欄位順序固定、檔尾換行。"""
    return (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def render_clause_files(rows: list[dict[str, Any]]) -> dict[str, bytes]:
    """把條文版本整理成條文檔。回傳 {相對路徑: 檔案內容}。"""
    grouped: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    owner: dict[str, str] = {}
    for row in rows:
        path = file_for(row["source_id"], row["clause_id"])
        owner[path] = row["source_id"]
        grouped[path][row["clause_id"]].append(row)
    files: dict[str, bytes] = {}
    for path in sorted(grouped):
        source_id = owner[path]
        source = SOURCES.get(source_id)
        ecfr_part_file = bool(source and source.provider == "ecfr" and not path.endswith("/" + TITLE_FILE))
        scope = _ecfr_part(next(iter(grouped[path]))) if ecfr_part_file else None
        records = []
        for clause_id in sorted(grouped[path], key=_record_order):
            versions = sorted(grouped[path][clause_id], key=lambda row: (row["version_date"], row["id"]))
            records.append({
                "clause_id": clause_id,
                "versions": [
                    {
                        "id": row["id"],
                        **{field: row[field] for field in _TEXT_FIELDS},
                        "content_lines": row["content"].split("\n"),
                    }
                    for row in versions
                ],
            })
        files[path] = _render({
            "format": CLAUSES_FORMAT,
            "source_id": source_id,
            "scope": scope,
            "records": records,
        })
    return files


def read_clause_files(folder: Path) -> list[dict[str, Any]]:
    """讀出資料夾裡全部的條文檔，逐筆驗證後回傳（依流水號排序）。資料夾裡沒有條文檔就回傳空清單。"""
    rows: list[dict[str, Any]] = []
    if folder.is_dir():
        for path in sorted(folder.rglob("*.json")):
            relative = path.relative_to(folder).as_posix()
            if relative not in NOT_CLAUSE_FILES:
                rows.extend(_read_clause_file(path, relative))
    seen_ids: dict[int, dict[str, Any]] = {}
    seen_keys: set[tuple[str, str, str, str]] = set()
    for row in rows:
        if row["id"] in seen_ids:
            raise SnapshotError(
                f"快照裡有兩筆紀錄用了同一個流水號 {row['id']}：{_label(seen_ids[row['id']])} 與 {_label(row)}。"
            )
        if _key(row) in seen_keys:
            raise SnapshotError(f"快照裡同一筆版本出現了兩次：{_label(row)}。")
        seen_ids[row["id"]] = row
        seen_keys.add(_key(row))
    return sorted(rows, key=lambda row: row["id"])


def clause_file_paths(folder: Path) -> list[str]:
    """資料夾裡有哪些條文檔（相對路徑，固定的順序）。只看檔名，不讀內容。"""
    if not folder.is_dir():
        return []
    paths = []
    for directory, _, names in os.walk(folder):  # 比逐一比對檔名樣式快得多；每一次比對都會列一次
        inside = Path(directory).relative_to(folder).as_posix()
        paths += [name if inside == "." else f"{inside}/{name}" for name in names if name.endswith(".json")]
    return sorted((path for path in paths if path not in NOT_CLAUSE_FILES), key=_file_order)


def _file_order(path: str) -> tuple[str, ...]:
    """條文檔的固定順序（照資料夾一層一層比）。快照的指紋是照這個順序算的，不可以改。"""
    return PurePosixPath(path).parts


def digest_of(raw: bytes) -> str:
    """一個條文檔的指紋。換行寫法不影響結果。"""
    return "sha256:" + hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def read_clause_file(folder: Path, relative: str, expected_digest: str | None = None) -> list[dict[str, Any]]:
    """只讀一個條文檔，逐筆驗證後回傳。expected_digest 是索引記的指紋；給了就先核對檔案沒有被換過。"""
    path = folder / relative
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise SnapshotError(f"{relative}：讀不到這個條文檔（{exc.strerror or exc}）。") from exc
    if expected_digest is not None and digest_of(raw) != expected_digest:
        raise SnapshotError(f"{relative}：檔案的內容和索引（{INDEX_FILE}）記的指紋不一樣，快照可能被改過或沒有匯出完整。")
    return _read_clause_file(path, relative, raw)


def _read_clause_file(path: Path, relative: str, raw: bytes | None = None) -> list[dict[str, Any]]:
    raw = (path.read_bytes() if raw is None else raw).replace(b"\r\n", b"\n")  # 換行寫法不影響內容（JSON 字串裡不會有真的換行）
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SnapshotError(f"{relative}：不是合法的 UTF-8 JSON（{exc}）。") from exc
    if not isinstance(document, dict) or document.get("format") != CLAUSES_FORMAT:
        raise SnapshotError(f"{relative}：不是這個版本認得的條文檔（format 應為 {CLAUSES_FORMAT}）。")
    try:
        rows = [
            {
                "id": version["id"],
                "source_id": document["source_id"],
                "clause_id": record["clause_id"],
                **{field: version[field] for field in _TEXT_FIELDS},
                "content": "\n".join(version["content_lines"]),
            }
            for record in document["records"]
            for version in record["versions"]
        ]
    except (KeyError, TypeError) as exc:
        raise SnapshotError(f"{relative}：欄位不完整或型別不對（{type(exc).__name__}: {exc}）。") from exc
    for row in rows:
        if type(row["id"]) is not int or row["id"] < 1:
            raise SnapshotError(f"{relative}：流水號 id 必須是正整數，讀到的是 {row['id']!r}。")
        if not all(isinstance(row[field], str) for field in _ROW_FIELDS if field != "id"):
            raise SnapshotError(f"{relative}：第 {row['id']} 筆的欄位型別不對（除了 id 都應該是文字）。")

    mismatched = [row for row in rows if checksum_of(row["heading"], row["content"]) != row["checksum"]]
    if mismatched:
        listed = "；".join(_label(row) for row in mismatched[:5])
        raise SnapshotError(
            f"{relative}：有 {len(mismatched)} 筆的內容和記錄的指紋（checksum）不符，快照可能被改過或已損毀：{listed}。"
        )
    # 最後一關：照同樣的規則重新寫一次，必須和檔案完全一樣。
    # 這樣可以抓出被手動改過、紀錄放錯檔案、多了或少了欄位等所有情況。
    if render_clause_files(rows) != {relative: raw}:
        raise SnapshotError(
            f"{relative}：檔案的內容和程式會寫出來的樣子不一樣（可能被手動改過，或紀錄放錯了檔案）。"
        )
    return rows


# ════════════════════════════════════════════════════════════
# status.json
# ════════════════════════════════════════════════════════════


def _result(check: dict[str, Any]) -> str:
    """一筆檢查紀錄的結果：成功、連不上，還是資料可疑。"""
    if check["ok"]:
        return _RESULT_OK
    return _RESULT_FLAGGED if check["detail"].startswith(SUSPICIOUS_MARK) else _RESULT_DOWN


def _unconfirmed_days(last: dict[str, Any] | None, since: dict[str, Any] | None) -> int:
    """已經連續幾天沒有成功確認（含開始與最近的那一天，以 UTC 日期計）。最近一次成功就是 0。"""
    if last is None or since is None or last["ok"]:
        return 0

    def day(check: dict[str, Any]) -> Any:
        return datetime.fromisoformat(check["checked_at"]).astimezone(timezone.utc).date()

    return (day(last) - day(since)).days + 1


def _source_order(store: Store, rows: list[dict[str, Any]]) -> list[str]:
    """法源的固定順序：先照登錄的順序，其餘（資料庫裡有、但沒有登錄的）照字母排在後面。"""
    in_database = {row["source_id"] for row in rows} | set(store.checked_source_ids())
    return list(SOURCES) + sorted(in_database - set(SOURCES))


def _check_view(check: dict[str, Any] | None) -> dict[str, Any] | None:
    if check is None:
        return None
    return {
        "checked_at": check["checked_at"],
        "result": _result(check),
        "changed_since_previous_check": None if check["changed"] is None else bool(check["changed"]),
        "source_last_amended_on": check["source_last_amended_on"],
        "detail": check["detail"],
    }


def status_document(store: Store, rows: list[dict[str, Any]], paths: list[str]) -> dict[str, Any]:
    """每個法源的檢查狀態，加上快照裡目前收了多少資料。"""
    sources: dict[str, Any] = {}
    for source_id in _source_order(store, rows):
        own = [row for row in rows if row["source_id"] == source_id]
        clauses = [row for row in own if not row["clause_id"].startswith("_")]
        last, since = store.last_check(source_id), store.failing_since(source_id)
        sources[source_id] = {
            "last_check": _check_view(last),
            "last_successful_check": _check_view(store.last_check(source_id, only_ok=True)),
            "failing_since": _check_view(since),
            "unconfirmed_days": _unconfirmed_days(last, since),
            "last_change_detected": _check_view(store.last_change(source_id)),
            "stored": {
                "clauses": len({row["clause_id"] for row in clauses}),
                "clause_versions": len(clauses),
                "supporting_records": len(own) - len(clauses),
                "newest_version_date": max((row["version_date"] for row in clauses), default="") or None,
                "last_added_at": max((row["fetched_at"] for row in own), default=None),
                "files": [path for path in paths if path.split("/")[0].removesuffix(".json") == source_id],
            },
        }
    return {"format": STATUS_FORMAT, "sources": sources}


def _read_status(folder: Path) -> dict[str, list[dict[str, Any]]] | None:
    """讀 status.json，整理成每個法源要還原的檢查紀錄（由舊到新）。沒有這個檔就回傳 None。"""
    path = folder / STATUS_FILE
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SnapshotError(f"{STATUS_FILE}：不是合法的 UTF-8 JSON（{exc}）。") from exc
    if not isinstance(document, dict) or document.get("format") != STATUS_FORMAT:
        raise SnapshotError(f"{STATUS_FILE}：不是這個版本認得的狀態檔（format 應為 {STATUS_FORMAT}）。")
    sources = document.get("sources")
    if not isinstance(sources, dict):
        raise SnapshotError(f"{STATUS_FILE}：缺少 sources。")
    checks: dict[str, list[dict[str, Any]]] = {}
    for source_id, entry in sources.items():
        if not isinstance(entry, dict):
            raise SnapshotError(f"{STATUS_FILE}：{source_id} 的內容格式不對。")
        records: list[dict[str, Any]] = []
        for role in _CHECK_ROLES:
            if entry.get(role) is None:
                continue
            row = _check_row(source_id, role, entry[role])
            if row not in records:
                records.append(row)
        if records != sorted(records, key=lambda row: datetime.fromisoformat(row["checked_at"])):
            raise SnapshotError(f"{STATUS_FILE}：{source_id} 的幾筆檢查紀錄時間順序不合理。")
        checks[source_id] = records
    return checks


def _check_row(source_id: str, role: str, item: Any) -> dict[str, Any]:
    """把 status.json 裡的一筆檢查紀錄轉回資料庫的樣子，順便檢查內容合不合理。"""
    where = f"{STATUS_FILE}：{source_id} 的 {role}"
    try:
        checked_at, result = item["checked_at"], item["result"]
        changed, amended, detail = (
            item["changed_since_previous_check"], item["source_last_amended_on"], item["detail"]
        )
        datetime.fromisoformat(checked_at)
    except (KeyError, TypeError, ValueError) as exc:
        raise SnapshotError(f"{where} 欄位不完整或格式不對（{type(exc).__name__}: {exc}）。") from exc
    if (
        result not in (_RESULT_OK, _RESULT_DOWN, _RESULT_FLAGGED)
        or changed not in (True, False, None)
        or not (amended is None or isinstance(amended, str))
        or not isinstance(detail, str)
    ):
        raise SnapshotError(f"{where} 的內容不合規定。")
    ok = result == _RESULT_OK
    if (
        (role == "last_successful_check" and not ok)
        or (role == "last_change_detected" and not (ok and changed))
        or (role == "failing_since" and ok)
    ):
        raise SnapshotError(f"{where} 和它的名稱不符（result={result}、changed={changed}）。")
    if not ok and changed is not None:
        raise SnapshotError(f"{where}：連不上來源的檢查不可能知道有沒有變更。")
    if not ok and (result == _RESULT_FLAGGED) != detail.startswith(SUSPICIOUS_MARK):
        raise SnapshotError(f"{where}：result 和 detail 對不起來（「可疑」的紀錄，detail 應以「{SUSPICIOUS_MARK}」開頭）。")
    return {
        "source_id": source_id,
        "checked_at": checked_at,
        "ok": int(ok),
        "changed": None if changed is None else int(changed),
        "source_last_amended_on": amended,
        "detail": detail,
    }


# ════════════════════════════════════════════════════════════
# index.json：每個條文檔的指紋，以及每個法源有哪些範圍可以選
# ════════════════════════════════════════════════════════════


def fingerprint_of(digests: dict[str, str]) -> str:
    """整份快照的指紋：把每個條文檔的路徑與指紋照固定順序排成一份清單，再算一次。"""
    listing = "\n".join(f"{path} {digests[path]}" for path in sorted(digests, key=_file_order))
    return "sha256:" + hashlib.sha256(listing.encode("utf-8")).hexdigest()


def _has_text(row: dict[str, Any]) -> bool:
    """這一條有沒有內文。21 CFR 裡標示為保留、或只有標題的條文沒有內文，沒有東西可以比對。"""
    return bool(row["content"].strip())


def index_document(rows: list[dict[str, Any]], contents: dict[str, bytes]) -> dict[str, Any]:
    """從條文紀錄與寫出來的條文檔，算出索引。contents 是 {相對路徑: 檔案內容}。

    索引完全由條文檔決定：同樣的條文檔，算出來的索引逐位元組相同。
    """
    per_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    per_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        per_file[file_for(row["source_id"], row["clause_id"])].append(row)
        per_source[row["source_id"]].append(row)
    digests = {path: digest_of(raw) for path, raw in contents.items()}
    files = {
        path: {
            "sha256": digests[path],
            "bytes": len(contents[path]),
            "source_id": per_file[path][0]["source_id"] if per_file[path] else None,
            "clauses": len({row["clause_id"] for row in per_file[path] if _is_clause(row)}),
            "records": len(per_file[path]),
        }
        for path in sorted(contents, key=_file_order)
    }
    order = list(SOURCES) + sorted(set(per_source) - set(SOURCES))
    sources = {source_id: _source_index(source_id, per_source[source_id]) for source_id in order if per_source[source_id]}
    return {"format": INDEX_FORMAT, "fingerprint": fingerprint_of(digests), "files": files, "sources": sources}


def _source_index(source_id: str, own: list[dict[str, Any]]) -> dict[str, Any]:
    """一個法源在索引裡的那一段：現行有幾條、有哪些範圍可以選、（台灣）有哪些附件沒有收錄。"""
    source = SOURCES.get(source_id)
    by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in own:
        by_id[row["clause_id"]].append(row)
    if source is not None and source.provider == "ecfr":
        structure: dict[str, dict[str, Any]] = {}
        if TITLE_STRUCTURE_ID in by_id:
            lines = _newest(by_id[TITLE_STRUCTURE_ID])["content"].split("\n")
            structure = {item["part"]: item for item in map(json.loads, lines)}
        options = []
        parts = [clause_id[len(PART_PREFIX):] for clause_id in by_id if clause_id.startswith(PART_PREFIX)]
        for part in sorted(parts, key=lambda number: _natural(number)):
            try:
                toc = json.loads(_newest(by_id[PART_PREFIX + part])["content"])
                sections = list(toc["sections"])
            except (ValueError, KeyError, TypeError):
                continue  # 目錄讀不懂：這個 Part 不列進可以選的範圍（取條文時會另外報錯）
            current = [_newest(by_id[section]) for section in sections if section in by_id]
            # 來源的標題長得像「PART 211—CURRENT GOOD…」：前面的編號已經另外寫了，只留後面的名稱
            title = re.sub(rf"^PART {part}\s*[—–-]\s*", "", toc.get("heading") or "", flags=re.IGNORECASE)
            place = structure.get(part, {})
            options.append({
                "scope": part,
                "label": f"Part {part}：{title}" if title else f"Part {part}",
                "clauses": len(current),  # 現行條文數（含沒有內文的）
                "without_text": sum(1 for row in current if not _has_text(row)),  # 其中標示為保留、或只有標題的
                "group": place.get("subchapter_heading") or place.get("chapter_heading") or "",
                "file": file_for(source_id, PART_PREFIX + part),
                # 來源有、但沒有收錄的：附錄的標題、有圖的條文（{條號: 幾張}）
                "appendices_not_included": toc.get("appendices_not_included") or [],
                "images_not_included": toc.get("images_not_included") or {},
            })
        return {"clauses": sum(option["clauses"] for option in options), "version_date": None,
                "options": options, "attachments": []}
    articles = [row for row in own if _is_clause(row)]
    latest = max((row["version_date"] for row in articles), default="")
    counts: dict[str, int] = {}
    for row in sorted((row for row in articles if row["version_date"] == latest), key=lambda row: row["id"]):
        chapter = " > ".join(row["heading"].split(" > ")[:2])  # 取到「編 > 章」；只有章的法規就是章
        counts[chapter] = counts.get(chapter, 0) + 1
    attachments = []
    listed = [row for row in by_id.get("_attachments", []) if row["version_date"] == latest]
    if listed:
        for line in _newest(listed)["content"].split("\n"):
            name, _, url = line.partition("\t")
            attachments.append({"name": name, "url": url})
    return {
        "clauses": sum(counts.values()),
        "version_date": latest or None,
        "options": [{"scope": chapter, "label": chapter, "clauses": count, "without_text": 0,
                     "group": "", "file": f"{source_id}.json",
                     "appendices_not_included": [], "images_not_included": {}}
                    for chapter, count in counts.items() if chapter],
        "attachments": attachments,
    }


def read_index(folder: Path) -> dict[str, Any] | None:
    """讀快照的索引。沒有這個檔就回傳 None；有但讀不懂，丟出 SnapshotError。"""
    path = folder / INDEX_FILE
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise SnapshotError(f"{INDEX_FILE}：不是合法的 UTF-8 JSON（{exc}）。") from exc
    if (
        not isinstance(document, dict) or document.get("format") != INDEX_FORMAT
        or not isinstance(document.get("files"), dict) or not isinstance(document.get("sources"), dict)
    ):
        raise SnapshotError(f"{INDEX_FILE}：不是這個版本認得的索引（format 應為 {INDEX_FORMAT}）。")
    return document


# ════════════════════════════════════════════════════════════
# 變更清單：和原有的快照相比，這次有哪些條文出現新版本
# ════════════════════════════════════════════════════════════


def _is_clause(row: dict[str, Any]) -> bool:
    return not row["clause_id"].startswith("_")


def _newest(versions: list[dict[str, Any]]) -> dict[str, Any]:
    return max(versions, key=lambda row: (row["version_date"], row["id"]))


def _by_clause(rows: list[dict[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if _is_clause(row):
            grouped[(row["source_id"], row["clause_id"])].append(row)
    return grouped


def short_name(source_id: str) -> str:
    """給人看的簡短名稱：21 CFR、藥事法。"""
    source = SOURCES.get(source_id)
    if source is None:
        return source_id
    return f"{ecfr.TITLE} CFR" if source.provider == "ecfr" else source.name


def _web_url(row: dict[str, Any]) -> str | None:
    """人可以直接打開看這一條的官方網頁。"""
    source = SOURCES.get(row["source_id"])
    if source is None:
        return None
    if source.provider == "ecfr":
        # 日期用「抓這段原文時的基準日」（寫在來源網址裡）：那一天的頁面一定有這一條。
        # 不用版本日期：版本紀錄的起算版本（例如 2016-11-29）比 eCFR 網站能回查的最早日期還早，連結會打不開。
        fetched_as_of = re.search(r"/full/(\d{4}-\d{2}-\d{2})/", row["source_url"])
        date = fetched_as_of.group(1) if fetched_as_of else row["version_date"]
        if not date:
            return None
        if ecfr.normalize_section(row["clause_id"]) != row["clause_id"]:
            # 條號是一段範圍（保留的條文會寫成 112.48-112.49）：沒有單獨的頁面，連到所屬的 Part
            return f"{ecfr.BASE_URL}/on/{date}/title-{ecfr.TITLE}/part-{_ecfr_part(row['clause_id'])}"
        return ecfr.web_url(row["clause_id"], date)
    return twlaw.article_url(source.pcode, row["clause_id"])


def scope_of(source_id: str, clause_id: str) -> str:
    """這一條屬於法源的哪個範圍：21 CFR 是 Part 編號；整部法規就是一個範圍的法源是空字串。"""
    source = SOURCES.get(source_id)
    if source is not None and source.provider == "ecfr":
        return _ecfr_part(clause_id) or ""
    return ""


def _tables_of_contents(rows: list[dict[str, Any]]) -> dict[str, set[str]]:
    """（21 CFR）每個 Part 最新的目錄裡有哪些條。"""
    parts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["clause_id"].startswith(PART_PREFIX):
            parts[row["clause_id"]].append(row)
    contents: dict[str, set[str]] = {}
    for part, versions in parts.items():
        try:
            contents[part] = set(json.loads(_newest(versions)["content"])["sections"])
        except (ValueError, KeyError, TypeError):
            continue  # 目錄讀不懂就不判斷這個 Part 有沒有條文被移除
    return contents


def _removed(previous: list[dict[str, Any]], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """這次從現行條文裡消失的條文（回傳它們在原有快照裡最新的那一筆）。過去的版本仍然留在快照裡。"""
    before = _by_clause(previous)
    gone: list[dict[str, Any]] = []
    for source_id in dict.fromkeys(row["source_id"] for row in previous):
        old = [row for row in previous if row["source_id"] == source_id]
        new = [row for row in rows if row["source_id"] == source_id]
        source = SOURCES.get(source_id)
        if source is not None and source.provider == "ecfr":
            # 21 CFR：比較每個 Part 新舊兩份目錄
            old_toc, new_toc = _tables_of_contents(old), _tables_of_contents(new)
            missing = {s for part, sections in old_toc.items() for s in sections - new_toc.get(part, sections)}
        else:
            # 其他法源每個版本都是整部法規：比較新舊兩個版本各有哪些條
            old_date = max((row["version_date"] for row in old if _is_clause(row)), default="")
            new_date = max((row["version_date"] for row in new if _is_clause(row)), default="")
            if not old_date or new_date <= old_date:
                continue
            missing = (
                {row["clause_id"] for row in old if _is_clause(row) and row["version_date"] == old_date}
                - {row["clause_id"] for row in new if _is_clause(row) and row["version_date"] == new_date}
            )
        gone += [_newest(before[(source_id, clause)]) for clause in missing if (source_id, clause) in before]
    return gone


def change_list(
    previous: list[dict[str, Any]], rows: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]]]:
    """比較原有的快照（previous）和這次要寫出的內容（rows）。

    回傳（逐筆列出的變更, 每個法源各種情況的筆數）。每一條歸在五種情況之一：
    - changed     出現新版本，而且內文和原本最新的版本不同
    - added       原有的快照裡沒有這一條（新收錄；程式分不出是法規新增的條文，還是新納入收錄範圍）
    - removed     這次不在現行條文裡了（過去的版本仍然留著）
    - redated     多了一筆新的版本日期，但內文一字不差（台灣法規改版時，沒有修改的條文都是這樣）
    - backfilled  補收了一筆比原有最新版本更早的版本（例如回查歷史版本時存下來的）
    前三種會逐筆列出，後兩種只計數。
    """
    known = {_key(row) for row in previous}
    before = _by_clause(previous)
    counts: dict[str, dict[str, int]] = defaultdict(lambda: dict.fromkeys((*LISTED_KINDS, "redated", "backfilled"), 0))
    entries: list[dict[str, Any]] = []

    def entry(kind: str, old: dict[str, Any] | None, new: dict[str, Any] | None) -> dict[str, Any]:
        row = new or old
        counts[row["source_id"]][kind] += 1
        return {
            "source_id": row["source_id"],
            "source": short_name(row["source_id"]),
            "clause_id": row["clause_id"],
            "scope": scope_of(row["source_id"], row["clause_id"]),
            "citation": row["citation"],
            "heading": row["heading"],
            "kind": kind,
            "old_version_date": (old["version_date"] or None) if old else None,
            "old_checksum": old["checksum"] if old else None,
            "new_version_date": (new["version_date"] or None) if new else None,
            "new_checksum": new["checksum"] if new else None,
            "source_url": row["source_url"],
            "web_url": _web_url(row),
        }

    for ident, versions in _by_clause(rows).items():
        if all(_key(row) in known for row in versions):
            continue  # 這一條沒有新的紀錄
        new = _newest(versions)
        old = _newest(before[ident]) if ident in before else None
        if old is None:
            entries.append(entry("added", None, new))
        elif _key(new) in known:
            entry("backfilled", old, new)
        elif new["checksum"] == old["checksum"]:
            entry("redated", old, new)
        else:
            entries.append(entry("changed", old, new))
    entries += [entry("removed", old, None) for old in _removed(previous, rows)]

    order = {source_id: index for index, source_id in enumerate(SOURCES)}
    entries.sort(key=lambda e: (order.get(e["source_id"], len(order)), e["source_id"], _record_order(e["clause_id"])))
    return entries, {source_id: dict(numbers) for source_id, numbers in counts.items()}


def changes_document(store: Store, previous: list[dict[str, Any]], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """變更清單，加上每個法源這次「有沒有成功向來源確認」。

    連不上來源時，「沒有列出變更」不等於「沒有變更」，所以結論分三種：
    changes（有變更）、no_changes（都確認過，沒有變更）、unconfirmed（有法源無法確認）。
    """
    entries, counts = change_list(previous, rows)
    blank = dict.fromkeys((*LISTED_KINDS, "redated", "backfilled"), 0)
    sources: dict[str, Any] = {}
    for source_id in _source_order(store, rows):
        last, since = store.last_check(source_id), store.failing_since(source_id)
        last_ok = store.last_check(source_id, only_ok=True)
        result = _result(last) if last else "never_checked"
        sources[source_id] = {
            "name": short_name(source_id),
            "result": result,
            "confirmed": result == _RESULT_OK,
            "checked_at": last["checked_at"] if last else None,
            "last_successful_check_at": last_ok["checked_at"] if last_ok else None,
            "failing_since": since["checked_at"] if since else None,
            "unconfirmed_days": _unconfirmed_days(last, since),
            "detail": last["detail"] if last else None,
            **counts.get(source_id, blank),
        }
    unconfirmed = [source_id for source_id, info in sources.items() if not info["confirmed"]]
    checked = [info["checked_at"] for info in sources.values() if info["checked_at"]]
    first_export = not previous
    if first_export and rows:
        headline = f"首次建立快照：共收錄 {sum(1 for row in rows if _is_clause(row))} 筆條文版本。"
    elif entries:
        labels = {"changed": "{} 條出現新版本", "added": "新收錄 {} 條", "removed": "{} 條被移除"}
        parts = [
            f"{info['name']} " + "、".join(labels[kind].format(info[kind]) for kind in LISTED_KINDS if info[kind])
            for info in sources.values()
            if any(info[kind] for kind in LISTED_KINDS)
        ]
        headline = "有變更：" + "；".join(parts) + "。"
    elif unconfirmed:
        headline = ""
    else:
        headline = f"沒有變更：{len(sources)} 個法源都已向來源確認，沒有條文出現新版本。"
    if unconfirmed:
        names = "、".join(sources[source_id]["name"] for source_id in unconfirmed)
        others = len(sources) - len(unconfirmed)
        headline += f"無法確認：{names} 這次沒有成功向來源確認，無法判斷有沒有變更"
        headline += f"（其餘 {others} 個法源已確認，沒有變更）。" if not entries and not first_export and others else "。"
    return {
        "format": CHANGES_FORMAT,
        "checked_on": max(checked)[:10] if checked else None,
        "first_export": first_export,
        "verdict": "changes" if entries else ("unconfirmed" if unconfirmed else "no_changes"),
        "summary": headline,
        "unconfirmed_sources": unconfirmed,
        "sources": sources,
        "total": len(entries),
        "changes": entries,
    }


# ════════════════════════════════════════════════════════════
# 匯出
# ════════════════════════════════════════════════════════════


def export_snapshot(store: Store, folder: Path | str) -> dict[str, Any]:
    """把資料庫寫成快照。先通過全部檢查才動檔案；任何一項沒過就丟出 SnapshotError，什麼都不寫。"""
    target = Path(folder)
    rows = store.all_versions()
    damaged = [row for row in rows if checksum_of(row["heading"], row["content"]) != row["checksum"]]
    if damaged:
        raise SnapshotError(
            f"匯出中止，沒有寫入任何檔案：資料庫裡有 {len(damaged)} 筆紀錄的內容和指紋不符："
            + "；".join(_label(row) for row in damaged[:5]) + "。"
        )
    try:
        previous = read_clause_files(target)
    except SnapshotError as exc:
        raise SnapshotError(
            f"匯出中止，沒有寫入任何檔案：{target} 裡既有的快照沒有通過檢查，無法確認匯出後舊紀錄都還在。{exc}"
        ) from exc
    _require_only_growth(previous, rows, target)

    files = render_clause_files(rows)
    index = _render(index_document(rows, files))
    files[STATUS_FILE] = _render(status_document(store, rows, sorted(files)))
    written = {path: _write(target / path, data) for path, data in files.items()}
    index_written = _write(target / INDEX_FILE, index)

    known = {_key(row) for row in previous}
    added = [row for row in rows if _key(row) not in known]
    new_by_source: dict[str, int] = defaultdict(int)
    for row in added:
        if not row["clause_id"].startswith("_"):
            new_by_source[row["source_id"]] += 1
    changes = changes_document(store, previous, rows)
    results = {source_id: info["result"] for source_id, info in changes["sources"].items()}
    per_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        per_file[file_for(row["source_id"], row["clause_id"])].append(row)
    new_clause_versions = sum(new_by_source.values())
    return {
        "status": "ok",
        "folder": str(folder),
        "first_export": not previous,
        "files": [
            {
                "path": path,
                "bytes": len(data),
                "clauses": len({r["clause_id"] for r in per_file[path] if not r["clause_id"].startswith("_")}),
                "versions": len(per_file[path]) if path != STATUS_FILE else None,
                "written": written[path],
            }
            for path, data in files.items()
        ],
        "index": {"path": INDEX_FILE, "bytes": len(index), "written": index_written},
        "versions_total": len(rows),
        "previous_versions": len(previous),
        "new_clause_versions": new_clause_versions,
        "new_supporting_records": len(added) - new_clause_versions,
        "new_clause_versions_by_source": dict(new_by_source),
        "unreachable_sources": [s for s, result in results.items() if result == _RESULT_DOWN],
        "suspicious_sources": [s for s, result in results.items() if result == _RESULT_FLAGGED],
        "never_checked_sources": [s for s, result in results.items() if result == "never_checked"],
        "never_checked_with_records": sorted(
            {row["source_id"] for row in rows} & {s for s, result in results.items() if result == "never_checked"}
        ),
        "checked_on": changes["checked_on"],
        "changes": changes,
        "message": (
            f"已匯出 {len(rows)} 筆紀錄到 {folder}（{len(files) - 1} 個條文檔＋{STATUS_FILE}、{INDEX_FILE}）："
            f"比原有的快照多 {new_clause_versions} 筆條文版本、{len(added) - new_clause_versions} 筆附屬紀錄；"
            f"實際改寫了 {sum(written.values())} 個檔案。原有的 {len(previous)} 筆紀錄都原封不動還在。"
        ),
    }


def _require_only_growth(previous: list[dict[str, Any]], rows: list[dict[str, Any]], target: Path) -> None:
    """只增不減的保護：舊快照裡的每一筆，都必須在這次要寫出的結果裡，而且每個欄位一字不差。"""
    current = {_key(row): row for row in rows}
    problems = []
    for row in previous:
        kept = current.get(_key(row))
        if kept is None:
            problems.append(f"{_label(row)}：這次的結果裡沒有這一筆")
        elif kept != row:
            fields = "、".join(field for field in _ROW_FIELDS if kept[field] != row[field])
            problems.append(f"{_label(row)}：{fields} 和快照裡記的不一樣")
    if problems:
        raise SnapshotError(
            f"匯出中止，沒有寫入任何檔案：{target} 裡已有的快照有 {len(problems)} 筆紀錄會消失或被改寫。"
            "快照只能增加，不能減少或修改既有的紀錄。"
            "正確的做法是先用 --import 把這個資料夾載入一個全新的資料庫，同步之後再匯出。"
            "問題紀錄：" + "；".join(problems[:5]) + ("…" if len(problems) > 5 else "") + "。"
        )


def _write(path: Path, data: bytes) -> bool:
    """內容有變才寫（先寫暫存檔再換名，不會留下寫到一半的檔案）。回傳有沒有寫。"""
    if path.is_file() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)
    return True


# ════════════════════════════════════════════════════════════
# 匯入
# ════════════════════════════════════════════════════════════


def import_snapshot(store: Store, folder: Path | str) -> dict[str, Any]:
    """把快照載入資料庫：只新增、可以重複執行。任何一筆沒通過檢查就整批不寫。"""
    source = Path(folder)
    rows = read_clause_files(source)
    checks = _read_status(source)
    if not rows and checks is None:
        raise SnapshotError(f"{source} 裡沒有快照（找不到任何條文檔，也沒有 {STATUS_FILE}）。")

    existing = store.all_versions()
    known = {_key(row) for row in existing}
    taken = {row["id"]: row for row in existing}
    missing = [row for row in rows if _key(row) not in known]
    clashes = [row for row in missing if row["id"] in taken]
    if clashes:
        raise SnapshotError(
            f"匯入中止，資料庫沒有變動：這個資料庫裡已經有不是來自這份快照的紀錄，"
            f"有 {len(clashes)} 筆的流水號互相衝突（例如快照的第 {clashes[0]['id']} 筆是 {_label(clashes[0])}，"
            f"資料庫的第 {clashes[0]['id']} 筆是 {_label(taken[clashes[0]['id']])}）。"
            "請匯入到全新的資料庫：把環境變數 PHARMA_REG_MCP_HOME 指到一個空的資料夾再執行。"
        )

    new_checks: list[dict[str, Any]] = []
    present = older = 0
    for source_id, records in (checks or {}).items():
        history = [_comparable(check) for check in store.checks_of(source_id)]
        latest = datetime.fromisoformat(history[-1]["checked_at"]) if history else None
        for record in records:
            if record in history:
                present += 1
            elif latest is not None and datetime.fromisoformat(record["checked_at"]) < latest:
                older += 1  # 資料庫已經有更新的檢查紀錄：不把舊的插到後面，以免「最近一次檢查」倒退
            else:
                new_checks.append(record)
                latest = datetime.fromisoformat(record["checked_at"])
    store.import_rows(missing, new_checks)
    files = len({file_for(row["source_id"], row["clause_id"]) for row in rows})
    return {
        "status": "ok",
        "folder": str(folder),
        "files_read": files,
        "has_status_file": checks is not None,
        "versions_in_snapshot": len(rows),
        "versions_added": len(missing),
        "versions_already_present": len(rows) - len(missing),
        "checks_added": len(new_checks),
        "checks_already_present": present,
        "checks_skipped_as_older": older,
        "message": (
            f"已從 {folder} 匯入：快照共 {len(rows)} 筆紀錄（{files} 個條文檔），每一筆的指紋都核對過；"
            f"新增 {len(missing)} 筆，另外 {len(rows) - len(missing)} 筆資料庫裡本來就有。"
            f"檢查紀錄新增 {len(new_checks)} 筆。"
            + ("" if checks is not None else f"（資料夾裡沒有 {STATUS_FILE}，所以沒有還原檢查紀錄。）")
        ),
    }


def _comparable(check: dict[str, Any]) -> dict[str, Any]:
    """資料庫裡的一筆檢查紀錄，去掉流水號之後的樣子（用來和快照裡的比對）。"""
    return {field: check[field] for field in
            ("source_id", "checked_at", "ok", "changed", "source_last_amended_on", "detail")}
