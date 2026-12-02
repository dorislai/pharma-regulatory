"""法規快照的測試：匯出、匯入、只增不減的保護、status.json，以及每日同步的 workflow 檔。

全部不連網路。「每日排程」的測試照 workflow 的步驟走：每一天都從空的資料庫開始，
先載入前一天的快照，同步，再寫回快照。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from conftest import (
    real_registry,
    ACT,
    DOWN,
    GMP,
    US,
    FakeHttp,
    add_ecfr_part,
    all_sources,
    ecfr_titles,
    ecfr_versions,
    revise_210_1,
    run_day,
    synced,
)
from pharma_reg_mcp import cli, registry, snapshot
from pharma_reg_mcp.service import RegulationService
from pharma_reg_mcp.snapshot import SnapshotError
from pharma_reg_mcp.store import Store, checksum_of

ROOT = Path(__file__).parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "sync-regulations.yml"
CLAUSE_FILES = [f"{US}/part-11.json", f"{US}/part-210.json", f"{ACT}.json", f"{GMP}.json"]


pytestmark = pytest.mark.usefixtures("small_scope", "clock")


def clause_bytes(folder: Path) -> dict[str, bytes]:
    """資料夾裡全部條文檔的內容（不含 status.json 與 index.json）。"""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*.json"))
        if path.name not in snapshot.NOT_CLAUSE_FILES
    }


def status_of(folder: Path) -> dict:
    return json.loads((folder / "status.json").read_text(encoding="utf-8"))["sources"]


# ══ 匯出：檔案怎麼切、寫法固定 ══════════════════════════════════


def test_export_writes_one_file_per_source_and_scope_plus_status(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    report = snapshot.export_snapshot(store, tmp_path / "data")
    assert sorted(clause_bytes(tmp_path / "data")) == sorted(CLAUSE_FILES)
    assert (tmp_path / "data" / "status.json").is_file()
    assert report["status"] == "ok" and report["first_export"] is True
    assert report["versions_total"] == len(store.all_versions())
    assert report["new_clause_versions"] == 19  # Part 210 有 3 條、Part 11 有 10 條、藥事法 4 條、製造準則 2 條
    by_path = {item["path"]: item for item in report["files"]}
    assert by_path[f"{US}/part-11.json"]["clauses"] == 10
    assert by_path[f"{US}/part-11.json"]["bytes"] == (tmp_path / "data" / US / "part-11.json").stat().st_size


def test_export_keeps_every_column_of_every_record(tmp_path: Path):
    """資料庫 clause_versions 的每個欄位都要在快照裡，包含附屬紀錄（修訂沿革註記、Part 目錄、法規沿革）。"""
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    rows = snapshot.read_clause_files(tmp_path / "data")
    assert rows == store.all_versions()  # 流水號、擷取時間、指紋、來源網址、內容，全部一樣
    ids = {row["clause_id"] for row in rows}
    assert {"11.100", "_meta:11.100", "_part:11", "_part:210"} <= ids
    assert "_history" in {row["clause_id"] for row in rows if row["source_id"] == ACT}
    meta = next(row for row in rows if row["clause_id"] == "_meta:11.100")
    assert "62 FR 13464" in json.loads(meta["content"])["amendment_history_note"]


def test_export_is_deterministic_and_readable(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    before = clause_bytes(tmp_path / "data")
    status_before = (tmp_path / "data" / "status.json").read_bytes()

    again = snapshot.export_snapshot(store, tmp_path / "data")
    assert clause_bytes(tmp_path / "data") == before  # 資料沒變，重跑之後逐位元組相同
    assert (tmp_path / "data" / "status.json").read_bytes() == status_before
    assert not any(item["written"] for item in again["files"])  # 而且根本沒有改寫檔案
    assert again["new_clause_versions"] == 0 and again["previous_versions"] == again["versions_total"]

    act = before[f"{ACT}.json"]
    assert "本法所稱藥物，係指藥品及醫療器材。".encode("utf-8") in act  # UTF-8、中文不轉義
    assert b"\\u" not in act and b"\r" not in act
    assert act.endswith(b"}\n") and not act.endswith(b"\n\n")  # 檔尾恰好一個換行
    assert act.startswith(b'{\n  "format": "pharma-reg-mcp/clauses/1",\n  "source_id"')  # 縮排兩格、欄位順序固定
    # 條文原文一行一個元素，改了哪一行在版本紀錄的差異裡一眼看得出來
    part_11 = json.loads(before[f"{US}/part-11.json"])
    signature = next(r for r in part_11["records"] if r["clause_id"] == "11.100")["versions"][0]
    assert len(signature["content_lines"]) > 1
    assert "\n".join(signature["content_lines"]) == store.get_version(US, "11.100")["content"]


def test_records_are_sorted_by_clause_number_not_by_text(tmp_path: Path):
    """排序是固定的，而且照條號的數字大小：211.67 在 211.110 前面，第 6 條在第 6-1 條前面。"""
    store = Store(tmp_path / "order.db")
    for clause in ("211.110", "211.67", "211.8"):  # 故意不照順序存入
        store.add_version(US, clause, f"21 CFR {clause}", "Heading.", "2016-11-29", "Text.", "https://example.test")
    store.add_version(US, "_meta:211.67", "21 CFR 211.67 附屬資訊", "", "2016-11-29", "{}", "https://example.test")
    store.add_version(US, "_part:211", "21 CFR Part 211", "PART 211", "2016-11-29", "{}", "https://example.test")
    store.add_version(US, "211.67", "21 CFR 211.67", "Heading.", "2026-01-05", "Newer text.", "https://example.test")
    for article in ("6-1", "10", "6"):
        store.add_version(ACT, article, f"藥事法 第 {article} 條", "", "2026-03-04", "條文。", "https://example.test")
    snapshot.export_snapshot(store, tmp_path / "data")
    part = json.loads((tmp_path / "data" / US / "part-211.json").read_text(encoding="utf-8"))
    assert part["scope"] == "211"
    assert [r["clause_id"] for r in part["records"]] == ["_part:211", "211.8", "211.67", "_meta:211.67", "211.110"]
    versions = next(r for r in part["records"] if r["clause_id"] == "211.67")["versions"]
    assert [v["version_date"] for v in versions] == ["2016-11-29", "2026-01-05"]  # 同一條的新舊版本排在一起
    act = json.loads((tmp_path / "data" / f"{ACT}.json").read_text(encoding="utf-8"))
    assert act["scope"] is None and [r["clause_id"] for r in act["records"]] == ["6", "6-1", "10"]


# ══ 來回一致：匯出 → 匯入空資料庫 → 再匯出 ══════════════════════


def test_round_trip_reproduces_the_snapshot_byte_for_byte(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "first")

    restored = Store(tmp_path / "restored.db")
    report = snapshot.import_snapshot(restored, tmp_path / "first")
    assert report["versions_added"] == report["versions_in_snapshot"] == len(store.all_versions())
    assert restored.all_versions() == store.all_versions()

    snapshot.export_snapshot(restored, tmp_path / "second")
    assert clause_bytes(tmp_path / "second") == clause_bytes(tmp_path / "first")
    assert (tmp_path / "second" / "status.json").read_bytes() == (tmp_path / "first" / "status.json").read_bytes()
    # 匯出回原本的資料夾也一樣：沒有任何檔案需要改寫
    back = snapshot.export_snapshot(restored, tmp_path / "first")
    assert not any(item["written"] for item in back["files"])


def test_an_imported_database_answers_the_same_as_the_original(tmp_path: Path):
    """載回來的資料庫要能照常回答：條文目錄的順序、修訂沿革註記、版本日期都和原本一樣。"""
    store, service, http = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    restored = Store(tmp_path / "restored.db")
    snapshot.import_snapshot(restored, tmp_path / "data")
    service_2 = RegulationService(restored, http)  # type: ignore[arg-type]

    def catalogue(svc: RegulationService, source_id: str) -> list[dict]:
        return svc.list_clauses(source_id)["clauses"]

    assert catalogue(service_2, US) == catalogue(service, US)
    assert catalogue(service_2, ACT) == catalogue(service, ACT)  # 台灣法規的條文順序沒有亂掉
    assert catalogue(service_2, US)[0]["amendment_history_note"] is not None
    assert restored.count_versions(US) == store.count_versions(US) == 13


def test_import_is_idempotent(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    restored = Store(tmp_path / "restored.db")
    first = snapshot.import_snapshot(restored, tmp_path / "data")
    rows, checks = restored.all_versions(), [restored.checks_of(s) for s in (US, ACT, GMP)]
    second = snapshot.import_snapshot(restored, tmp_path / "data")
    assert second["versions_added"] == 0 and second["checks_added"] == 0
    assert second["versions_already_present"] == first["versions_added"]
    assert restored.all_versions() == rows  # 資料庫完全沒有變
    assert [restored.checks_of(s) for s in (US, ACT, GMP)] == checks
    # 匯回原本的資料庫也什麼都不會加
    assert snapshot.import_snapshot(store, tmp_path / "data")["versions_added"] == 0


def test_import_of_a_folder_without_a_snapshot_is_an_error(tmp_path: Path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(SnapshotError, match="沒有快照"):
        snapshot.import_snapshot(Store(tmp_path / "x.db"), tmp_path / "empty")


# ══ 完整性：指紋不符、被手動改過，一律拒絕 ══════════════════════


def test_import_rejects_content_that_does_not_match_its_checksum(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    path = tmp_path / "data" / US / "part-11.json"
    text = path.read_text(encoding="utf-8")
    assert "shall be unique to one individual" in text
    path.write_text(text.replace("shall be unique to one individual", "may be shared by a team"), encoding="utf-8")

    target = Store(tmp_path / "target.db")
    with pytest.raises(SnapshotError) as error:
        snapshot.import_snapshot(target, tmp_path / "data")
    assert "指紋" in str(error.value) and "21 CFR 11.100" in str(error.value)
    assert target.all_versions() == [] and target.checks_of(US) == []  # 整批拒絕，一筆都沒有寫進去


def test_import_rejects_a_changed_checksum_too(tmp_path: Path):
    """只改指紋不改內容，一樣對不起來。"""
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    path = tmp_path / "data" / f"{ACT}.json"
    row = store.get_version(ACT, "4")
    forged = checksum_of(row["heading"], "被改過的內容")
    path.write_text(path.read_text(encoding="utf-8").replace(row["checksum"], forged), encoding="utf-8")
    with pytest.raises(SnapshotError, match="指紋"):
        snapshot.import_snapshot(Store(tmp_path / "target.db"), tmp_path / "data")


def test_import_rejects_a_file_that_was_rewritten_by_hand(tmp_path: Path):
    """內容和指紋都對，但檔案的寫法不是程式會寫出來的樣子（例如重新排版、紀錄放錯檔案）也拒絕。"""
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    path = tmp_path / "data" / f"{GMP}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(document, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
    with pytest.raises(SnapshotError, match="不一樣"):
        snapshot.import_snapshot(Store(tmp_path / "a.db"), tmp_path / "data")

    snapshot.export_snapshot(store, tmp_path / "moved")
    (tmp_path / "moved" / f"{GMP}.json").rename(tmp_path / "moved" / f"{ACT}-copy.json")
    with pytest.raises(SnapshotError, match="不一樣"):
        snapshot.import_snapshot(Store(tmp_path / "b.db"), tmp_path / "moved")


def test_windows_line_endings_do_not_break_the_import(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    for path in (tmp_path / "data").rglob("*.json"):
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    restored = Store(tmp_path / "restored.db")
    snapshot.import_snapshot(restored, tmp_path / "data")
    assert restored.all_versions() == store.all_versions()


def test_import_refuses_to_mix_into_an_unrelated_database(tmp_path: Path):
    """資料庫裡已有別的紀錄、流水號互相衝突時，不硬塞（順序會亂），整批不寫並說明怎麼做。"""
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    other = Store(tmp_path / "other.db")
    other.add_version(US, "314.50", "21 CFR 314.50", "Heading.", "2016-11-29", "Other text.", "https://example.test")
    with pytest.raises(SnapshotError, match="PHARMA_REG_MCP_HOME"):
        snapshot.import_snapshot(other, tmp_path / "data")
    assert len(other.all_versions()) == 1


# ══ 只增不減的保護 ══════════════════════════════════════════════


def test_export_refuses_to_drop_records_that_are_already_in_the_snapshot(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    before = {p: p.read_bytes() for p in (tmp_path / "data").rglob("*.json")}

    # 一個只同步了 Part 210 的資料庫：缺了快照裡大部分的紀錄
    http = FakeHttp()
    add_ecfr_part(http, "210")
    smaller = Store(tmp_path / "smaller.db")
    RegulationService(smaller, http).sync_source(US, scope="210")  # type: ignore[arg-type]
    with pytest.raises(SnapshotError) as error:
        snapshot.export_snapshot(smaller, tmp_path / "data")
    assert "沒有寫入任何檔案" in str(error.value) and "只能增加" in str(error.value)
    assert {p: p.read_bytes() for p in (tmp_path / "data").rglob("*.json")} == before  # 連 status.json 都沒有動

    with pytest.raises(SnapshotError, match="沒有寫入任何檔案"):
        snapshot.export_snapshot(Store(tmp_path / "empty.db"), tmp_path / "data")
    assert {p: p.read_bytes() for p in (tmp_path / "data").rglob("*.json")} == before


def test_export_refuses_to_alter_a_record_even_when_the_text_is_the_same(tmp_path: Path):
    """同一條、同一版本、同樣的內容，但出處或擷取時間不同，也算改寫既有紀錄。"""
    first = Store(tmp_path / "first.db")
    first.add_version(US, "211.67", "21 CFR 211.67", "Heading.", "2016-11-29", "Text.", "https://example.test/a")
    snapshot.export_snapshot(first, tmp_path / "data")
    before = clause_bytes(tmp_path / "data")

    second = Store(tmp_path / "second.db")
    second.add_version(US, "211.67", "21 CFR 211.67", "Heading.", "2016-11-29", "Text.", "https://example.test/b")
    with pytest.raises(SnapshotError) as error:
        snapshot.export_snapshot(second, tmp_path / "data")
    assert "source_url" in str(error.value) and "fetched_at" in str(error.value)
    assert clause_bytes(tmp_path / "data") == before


def test_export_refuses_when_the_existing_snapshot_is_damaged(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    path = tmp_path / "data" / f"{ACT}.json"
    path.write_text(path.read_text(encoding="utf-8").replace("係指藥品及醫療器材", "係指藥品"), encoding="utf-8")
    damaged = path.read_bytes()
    with pytest.raises(SnapshotError, match="既有的快照沒有通過檢查"):
        snapshot.export_snapshot(store, tmp_path / "data")
    assert path.read_bytes() == damaged  # 不會順手把壞掉的檔案蓋掉


def test_new_versions_are_added_next_to_the_old_ones(tmp_path: Path):
    store, service, http = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    old = snapshot.read_clause_files(tmp_path / "data")
    untouched = clause_bytes(tmp_path / "data")

    revise_210_1(http)
    service.sync_source()
    report = snapshot.export_snapshot(store, tmp_path / "data")
    assert report["new_clause_versions"] == 1 and report["new_clause_versions_by_source"] == {US: 1}
    assert report["previous_versions"] == len(old)
    new = snapshot.read_clause_files(tmp_path / "data")
    assert all(row in new for row in old)  # 舊紀錄一筆都沒少、一個字都沒變
    part = json.loads((tmp_path / "data" / US / "part-210.json").read_text(encoding="utf-8"))
    versions = next(r for r in part["records"] if r["clause_id"] == "210.1")["versions"]
    assert [v["version_date"] for v in versions] == ["2025-12-18", "2026-11-19"]
    # 只有有變動的那個 Part 的檔案被改寫，其他條文檔逐位元組相同
    after = clause_bytes(tmp_path / "data")
    assert {path for path in after if after[path] != untouched[path]} == {f"{US}/part-210.json"}


# ══ status.json ═════════════════════════════════════════════════


def test_status_records_the_latest_check_of_every_source(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    document = json.loads((tmp_path / "data" / "status.json").read_text(encoding="utf-8"))
    assert document["format"] == "pharma-reg-mcp/status/1"
    assert list(document["sources"]) == [US, ACT, GMP]
    us = document["sources"][US]
    assert us["last_check"]["result"] == "ok"
    assert us["last_check"]["checked_at"].endswith("+00:00")  # 一律記 UTC，不受執行的電腦在哪個時區影響
    assert us["last_check"]["source_last_amended_on"] == "2026-11-12"
    assert us["last_check"]["changed_since_previous_check"] is None  # 第一次檢查，無從比較
    assert us["last_successful_check"] == us["last_check"]
    assert us["last_change_detected"] is None
    assert us["stored"] == {
        "clauses": 13, "clause_versions": 13, "supporting_records": 15,
        "newest_version_date": "2025-12-18", "last_added_at": us["stored"]["last_added_at"],
        "files": [f"{US}/part-11.json", f"{US}/part-210.json"],
    }
    assert document["sources"][ACT]["stored"]["files"] == [f"{ACT}.json"]
    assert document["sources"][ACT]["stored"]["newest_version_date"] == "2026-03-04"


def test_status_says_unavailable_when_the_source_cannot_be_reached(tmp_path: Path):
    """連不上就記成連不上：不可以寫成「沒有變更」，而且既有的條文檔一個位元組都不能動。"""
    store, service, http = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    before = clause_bytes(tmp_path / "data")
    ok_check = status_of(tmp_path / "data")[US]["last_check"]

    http.add("ecfr.gov", DOWN)
    assert service.sync_source()["status"] == "partial"
    report = snapshot.export_snapshot(store, tmp_path / "data")
    us = status_of(tmp_path / "data")[US]
    assert us["last_check"]["result"] == "source_unavailable"
    assert us["last_check"]["changed_since_previous_check"] is None  # 不知道有沒有變，不是「沒有變」
    assert us["last_check"]["source_last_amended_on"] is None
    assert "ConnectTimeout" in us["last_check"]["detail"]
    assert us["last_successful_check"] == ok_check  # 最近一次成功的檢查仍然查得到
    assert us["last_check"]["checked_at"] > ok_check["checked_at"]
    assert status_of(tmp_path / "data")[ACT]["last_check"]["result"] == "ok"  # 其他法源照常
    assert clause_bytes(tmp_path / "data") == before
    assert report["unreachable_sources"] == [US] and report["new_clause_versions"] == 0
    message = cli.commit_message(report)
    assert "could not reach us-21cfr" in message and "no changes" not in message


def test_a_partly_failed_sync_is_not_recorded_as_a_successful_check(tmp_path: Path):
    """只有一個 Part 連不上，也不能讓這次檢查看起來像「已確認是最新的」。"""
    http = FakeHttp()
    add_ecfr_part(http, "210")
    add_ecfr_part(http, "11")
    http.add("title-21.xml?part=11", DOWN)
    store = Store(tmp_path / "partial.db")
    result = RegulationService(store, http).sync_source(US)  # type: ignore[arg-type]
    assert result["status"] == "partial"
    snapshot.export_snapshot(store, tmp_path / "data")
    us = status_of(tmp_path / "data")[US]
    assert us["last_check"]["result"] == "source_unavailable"
    assert "Part 11" in us["last_check"]["detail"] and "無法確認是否最新" in us["last_check"]["detail"]
    assert us["last_successful_check"] is None
    assert us["stored"]["files"] == [f"{US}/part-210.json"]  # 連得上的那個 Part 照樣收進來


def test_sync_writes_nothing_when_it_cannot_finish_checking_a_part(tmp_path: Path):
    """條文下載到了，但查證不了版本紀錄的起算日：寧可這次不寫、下次再試。

    快照只能新增，存進去的「不知道」之後改不掉，還會蓋過先前查證過的附屬資訊。
    """
    store, service, http = synced(tmp_path)
    rows = store.all_versions()

    revise_210_1(http)  # 來源改版了，這次會重新下載 Part 210
    http.add("issue_date[lte]=2016-12-30", DOWN)  # 但查證起算日的那個請求失敗
    fresh = RegulationService(store, http)  # type: ignore[arg-type]  # 新的執行（每日排程每次都是新的）
    result = fresh.sync_source(US)
    part_210 = next(s for s in result["results"][0]["scopes"] if s["scope"] == "210")
    assert part_210["status"] == "source_unavailable" and "沒有寫入" in part_210["error"]
    assert store.all_versions() == rows  # 一筆都沒有多
    assert store.last_check(US)["ok"] == 0

    http.add("issue_date[lte]=2016-12-30", ecfr_versions([]))  # 下一次恢復正常，就補上了
    again = RegulationService(store, http).sync_source(US)  # type: ignore[arg-type]
    assert again["status"] == "ok" and len(store.all_versions()) > len(rows)
    meta = json.loads(store.get_version(US, "_meta:210.1")["content"])
    assert meta["record_starts_on"] == "2016-12-31" and meta["is_record_baseline"] is False


def test_status_keeps_the_last_detected_change_and_does_not_grow(tmp_path: Path):
    store, service, http = synced(tmp_path)
    revise_210_1(http)
    service.sync_source()  # 這次檢查發現來源的最後修訂日變了
    for _ in range(5):
        service.sync_source()  # 之後每天檢查，都沒有再變
    assert store.count_checks(US) == 7
    snapshot.export_snapshot(store, tmp_path / "data")
    us = status_of(tmp_path / "data")[US]
    assert us["last_change_detected"]["changed_since_previous_check"] is True
    assert us["last_change_detected"]["source_last_amended_on"] == "2026-11-19"
    assert us["last_change_detected"]["checked_at"] < us["last_check"]["checked_at"]
    assert us["last_check"]["changed_since_previous_check"] is False
    assert set(us) == {  # 不是整張檢查表
        "last_check", "last_successful_check", "failing_since", "unconfirmed_days", "last_change_detected", "stored",
    }

    restored = Store(tmp_path / "restored.db")
    report = snapshot.import_snapshot(restored, tmp_path / "data")
    assert report["checks_added"] == 2 + 1 + 1  # 21 CFR 兩筆（最近的變更、最近的檢查），兩部台灣法規各一筆
    assert restored.count_checks(US) == 2


def test_check_queries_work_after_an_import(tmp_path: Path):
    store, service, http = synced(tmp_path)
    revise_210_1(http)
    service.sync_source()
    service.sync_source()
    http.add("ecfr.gov", DOWN)
    service.sync_source()  # 最近一次檢查：連不上
    snapshot.export_snapshot(store, tmp_path / "data")
    restored = Store(tmp_path / "restored.db")
    snapshot.import_snapshot(restored, tmp_path / "data")

    def same(a: dict | None, b: dict | None) -> bool:
        strip = lambda row: {k: v for k, v in row.items() if k != "id"}  # noqa: E731
        return strip(a) == strip(b)

    assert restored.last_check(US)["ok"] == 0
    assert same(restored.last_check(US), store.last_check(US))
    assert same(restored.last_check(US, only_ok=True), store.last_check(US, only_ok=True))
    assert same(restored.last_change(US), store.last_change(US))
    assert same(restored.last_check(ACT), store.last_check(ACT)) and restored.last_change(ACT) is None

    # list_sources 讀到的也一樣（它就是靠這幾個查詢）
    listed = RegulationService(restored, http).list_sources()["sources"][0]  # type: ignore[arg-type]
    assert listed["last_check_ok"] is False and listed["source_last_amended_on"] == "2026-11-19"
    assert listed["last_change_detected_at"] is not None
    # 下一次檢查會接著比：來源的最後修訂日沒變，就記「沒有變更」
    all_sources(http)
    http.add("titles.json", ecfr_titles(amended="2026-11-19"))
    RegulationService(restored, http).sync_source(US, scope="11")  # type: ignore[arg-type]
    assert restored.last_check(US)["ok"] == 1 and restored.last_check(US)["changed"] == 0


def test_import_does_not_put_an_older_check_after_a_newer_one(tmp_path: Path):
    store, service, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "old")  # 較早的快照
    restored = Store(tmp_path / "restored.db")
    snapshot.import_snapshot(restored, tmp_path / "old")
    service.sync_source()
    snapshot.export_snapshot(store, tmp_path / "new")  # 之後又檢查了一次
    snapshot.import_snapshot(restored, tmp_path / "new")
    newest = restored.last_check(US)["checked_at"]

    report = snapshot.import_snapshot(restored, tmp_path / "old")  # 再匯入一次舊的：什麼都不該變
    assert report["checks_added"] == 0 and restored.last_check(US)["checked_at"] == newest

    # 先載入新的、再載入舊的：舊快照裡那幾筆較早的檢查不會被插到後面，「最近一次檢查」不會倒退
    fresh = Store(tmp_path / "fresh.db")
    snapshot.import_snapshot(fresh, tmp_path / "new")
    report = snapshot.import_snapshot(fresh, tmp_path / "old")
    assert report["checks_added"] == 0 and report["checks_skipped_as_older"] == 3
    assert report["versions_added"] == 0 and fresh.last_check(US)["checked_at"] == newest


def test_status_file_with_impossible_content_is_rejected(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    path = tmp_path / "data" / "status.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["sources"][US]["last_check"].update(result="source_unavailable", changed_since_previous_check=False)
    document["sources"][US]["last_successful_check"] = None
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    target = Store(tmp_path / "target.db")
    with pytest.raises(SnapshotError, match="連不上來源的檢查不可能知道有沒有變更"):
        snapshot.import_snapshot(target, tmp_path / "data")
    assert target.all_versions() == []


# ══ 命令列與每日排程 ════════════════════════════════════════════


def test_the_daily_job_day_by_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: list[datetime], capsys: pytest.CaptureFixture[str]
):
    http = FakeHttp()
    all_sources(http)
    data = tmp_path / "data"

    # 第 1 天：專案裡還沒有快照
    codes, message, summary = run_day(tmp_path, monkeypatch, clock, 1, http)
    assert codes == [0, 0] and message.startswith("data: sync 2026-12-01 — 19 new clause versions\n")
    assert "First snapshot" in message
    first = clause_bytes(data)
    assert sorted(first) == sorted(CLAUSE_FILES)

    # 第 2 天：來源沒有變 → 條文檔逐位元組相同，但 status.json 記下今天檢查過
    status_1 = (data / "status.json").read_bytes()
    codes, message, summary = run_day(tmp_path, monkeypatch, clock, 2, http)
    assert codes == [0, 0, 0] and message.startswith("data: daily check 2026-12-02 — no changes\n")
    assert "No changes: all 3 sources were checked" in message and "**沒有變更：3 個法源都已向來源確認" in summary
    assert clause_bytes(data) == first and (data / "status.json").read_bytes() != status_1
    assert status_of(data)[US]["last_check"]["checked_at"].startswith("2026-12-02T")
    assert status_of(data)[US]["last_check"]["changed_since_previous_check"] is False
    assert "載入快照" in summary and "法規同步" in summary and "寫回快照" in summary

    # 第 3 天：eCFR 連不上 → 仍算成功（結束碼 0），既有資料不動，照實記錄
    http.add("ecfr.gov", DOWN)
    codes, message, summary = run_day(tmp_path, monkeypatch, clock, 3, http)
    assert codes == [0, 0, 0]
    assert message.startswith("data: daily check 2026-12-03 — nothing new stored; could not reach us-21cfr\n")
    assert "Not confirmed: us-21cfr" in message and "no changes" not in message.lower()
    assert "**無法確認：21 CFR 這次沒有成功向來源確認，無法判斷有沒有變更（其餘 2 個法源已確認，沒有變更）。**" in summary
    assert clause_bytes(data) == first
    us = status_of(data)[US]
    assert us["last_check"]["result"] == "source_unavailable"
    assert us["last_successful_check"]["checked_at"].startswith("2026-12-02T")
    assert "連不上來源" in summary and "無法確認是否最新" in summary

    # 第 4 天：恢復連線，而且 210.1 改版了 → 新版本加在舊版本旁邊
    all_sources(http)
    revise_210_1(http)
    codes, message, summary = run_day(tmp_path, monkeypatch, clock, 4, http)
    assert codes == [0, 0, 0] and message.startswith("data: sync 2026-12-04 — 1 new clause version\n")
    assert "- changed: 21 CFR 210.1 (us-21cfr): 2025-12-18 " in message and " -> 2026-11-19 " in message
    assert "https://www.ecfr.gov/on/2026-11-20/title-21/section-210.1" in message
    assert "變更：210.1（2025-12-18 → 2026-11-19）" in summary
    assert "**有變更：21 CFR 1 條出現新版本。**" in summary
    rows = snapshot.read_clause_files(data)
    assert [r["version_date"] for r in rows if r["clause_id"] == "210.1"] == ["2025-12-18", "2026-11-19"]
    assert clause_bytes(data)[f"{ACT}.json"] == first[f"{ACT}.json"]
    us = status_of(data)[US]
    assert us["last_check"]["changed_since_previous_check"] is True
    assert us["last_change_detected"] == us["last_check"]

    # 沒加 --tolerate-unavailable 時，連不上來源仍然回報失敗（原本的行為不變）
    http.add("ecfr.gov", DOWN)
    assert cli.main([]) == 1
    capsys.readouterr()


def test_cli_stops_with_a_distinct_exit_code_when_integrity_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    store, _, _ = synced(tmp_path)
    data = tmp_path / "data"
    snapshot.export_snapshot(store, data)
    before = {p: p.read_bytes() for p in data.rglob("*.json")}
    summary, message = tmp_path / "summary.md", tmp_path / "message.txt"

    # 匯出：資料庫是空的，舊紀錄會消失 → 結束碼 3、不寫任何檔案、也不產生提交訊息
    monkeypatch.setenv("PHARMA_REG_MCP_HOME", str(tmp_path / "empty-home"))
    assert cli.main(["--export", str(data), "--summary", str(summary), "--message-file", str(message)]) == 3
    assert "完整性檢查沒有通過" in capsys.readouterr().err
    assert {p: p.read_bytes() for p in data.rglob("*.json")} == before and not message.exists()
    assert "❌" in summary.read_text(encoding="utf-8") and "不會寫入或提交" in summary.read_text(encoding="utf-8")

    # 匯入：內容被改過 → 結束碼 3
    part = data / US / "part-210.json"
    part.write_text(part.read_text(encoding="utf-8").replace("minimum current good", "minimum"), encoding="utf-8")
    assert cli.main(["--import", str(data)]) == 3
    assert "指紋" in capsys.readouterr().err
    assert Store(tmp_path / "empty-home" / "regulations.db").all_versions() == []


def test_cli_snapshot_modes_do_not_mix_with_sync_options(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    for arguments in (
        ["--export", str(tmp_path), "--source", US],
        ["--import", str(tmp_path), "--tolerate-unavailable"],
        ["--export", str(tmp_path), "--import", str(tmp_path)],
        ["--message-file", str(tmp_path / "m.txt")],
    ):
        with pytest.raises(SystemExit) as stop:
            cli.main(arguments)
        assert stop.value.code == 2
    capsys.readouterr()


def test_commit_messages_say_what_happened_at_a_glance(tmp_path: Path):
    store, service, http = synced(tmp_path)
    first = cli.commit_message(snapshot.export_snapshot(store, tmp_path / "data"))
    assert first.startswith("data: sync 2026-12-01 — 19 new clause versions\n\nFirst snapshot")

    quiet = cli.commit_message(snapshot.export_snapshot(store, tmp_path / "data"))
    assert quiet.splitlines() == [
        "data: daily check 2026-12-01 — no changes", "",
        "No changes: all 3 sources were checked against the official source.",
    ]

    revise_210_1(http)
    http.add("api/Ch/Order/JSON", DOWN)
    http.add("LawAll.aspx?pcode=L0030073", DOWN)  # 同一天，藥物優良製造準則連不上
    service.sync_source()
    mixed = cli.commit_message(snapshot.export_snapshot(store, tmp_path / "data"))
    assert mixed.startswith(f"data: sync 2026-12-01 — 1 new clause version; could not reach {GMP}\n\nChanges (1):\n")
    assert f"Not confirmed: {GMP} — the source could not be reached, so whether it changed is unknown." in mixed

    service.sync_source()  # 再檢查一次：21 CFR 沒有再變，藥物優良製造準則還是連不上
    down = cli.commit_message(snapshot.export_snapshot(store, tmp_path / "data"))
    assert down.startswith(f"data: daily check 2026-12-01 — nothing new stored; could not reach {GMP}\n")
    assert "no changes" not in down.lower() and "Not confirmed" in down


# ══ workflow 檔的基本檢查 ═══════════════════════════════════════


def top_level_block(text: str, key: str) -> list[str]:
    """YAML 最外層某個鍵底下的內容（去掉註解與空行）。這個專案不為了測試多裝 YAML 套件。"""
    lines = text.splitlines()
    start = lines.index(f"{key}:")
    block = []
    for line in lines[start + 1:]:
        if line and not line.startswith((" ", "#")):
            break
        if line.strip() and not line.strip().startswith("#"):
            block.append(line.strip())
    return block


def test_workflow_runs_daily_and_can_be_started_by_hand():
    text = WORKFLOW.read_text(encoding="utf-8")
    triggers = top_level_block(text, "on")
    assert "schedule:" in triggers and "workflow_dispatch:" in triggers
    assert not any(t.startswith(("push", "pull_request")) for t in triggers)
    minute, hour = re.search(r'- cron: "(\d+) (\d+) \* \* \*"', text).groups()  # 每天一次
    assert minute != "0" and 0 <= int(hour) <= 23  # 避開整點
    assert len(re.findall(r"- cron:", text)) == 1


def test_workflow_has_only_the_permissions_it_needs_and_uses_no_secrets():
    text = WORKFLOW.read_text(encoding="utf-8")
    # 只有兩項：把 data/ 寫回專案、開 Issue 通知
    assert top_level_block(text, "permissions") == ["contents: write", "issues: write"]
    assert text.count("permissions:") == 1  # 沒有在別處另外加權限
    assert "secrets" not in text.lower()  # 不使用任何自己設定的密鑰
    # 用到的變數只有這幾個：都是 GitHub 每次執行自動提供的，憑證也是每次執行臨時發的那一個
    expressions = {e.strip() for e in re.findall(r"\$\{\{(.*?)\}\}", text)}
    assert expressions == {
        "github.token", "github.repository", "github.repository_owner", "github.server_url", "github.run_id",
        "inputs.test_notification", "!inputs.test_notification", "inputs.accept_suspicious",
        "steps.push.outcome", "always()",
    }
    assert re.findall(r"\S*token\S*", text.lower()) == ["gh_token:", "github.token"]
    assert top_level_block(text, "concurrency")[0] == "group: sync-regulations"
    assert "--force" not in text and "push -f" not in text


def test_workflow_notifies_through_issues_assigned_to_the_repository_owner():
    text = WORKFLOW.read_text(encoding="utf-8")
    step = text[text.index("- name: 有狀況就開 Issue 通知"):]
    assert "if: ${{ always() }}" in step  # 前面失敗（例如被入庫前把關擋下）也要通知
    assert "ASSIGNEE: ${{ github.repository_owner }}" in step  # 指派給專案擁有者，不寫死帳號
    assert "GH_TOKEN: ${{ github.token }}" in step
    assert "PUSH_OUTCOME: ${{ steps.push.outcome }}" in step and "id: push" in text
    assert "uv run pharma-reg-notify" in step and "bash scripts/apply_notifications.sh" in step
    assert step.index("gh issue list") < step.index("pharma-reg-notify") < step.index("apply_notifications.sh")
    # 要不要通知的判斷不寫在這裡：這個檔案裡沒有任何開 Issue 或留言的指令
    assert "gh issue create" not in text and "gh issue comment" not in text and "gh issue close" not in text
    # 不用寄信服務，也沒有寫死任何帳號或信箱（提交用的是 GitHub 官方機器人的固定身分）
    assert "smtp" not in text.lower() and len(re.findall(r"uses:", text)) == 2  # 只用到取出專案、安裝 uv 兩個 action
    addresses = re.findall(r"[\w.+\[\]-]+@[\w-]+(?:\.[\w-]+)+", text)
    assert addresses == ["41898282+github-actions[bot]@users.noreply.github.com"]


def test_workflow_has_a_switch_for_testing_notifications_and_one_for_accepting_flagged_data():
    text = WORKFLOW.read_text(encoding="utf-8")
    inputs = text[text.index("workflow_dispatch:"):text.index("permissions:")]
    for name in ("test_notification", "accept_suspicious"):
        block = inputs[inputs.index(f"{name}:"):]
        assert "type: boolean" in block.split("default:")[0] and "default: false" in block
    # 測試通知時不同步、不提交：這四個步驟都會跳過
    for name in ("載入專案裡既有的快照", "向官方來源同步全部法源", "把結果寫回 data/", "data/ 有變動就提交並推上去"):
        step = text[text.index(f"- name: {name}"):]
        assert "if: ${{ !inputs.test_notification }}" in step.split("- name:")[1]
    assert 'if [ "$TEST_NOTIFICATION" = "true" ]; then' in text and "options+=(--test)" in text
    # 人工確認的勾選項只會多帶一個參數，而且預設不帶
    assert 'if [ "$ACCEPT_SUSPICIOUS" = "true" ]; then' in text and "options+=(--accept-suspicious)" in text


def test_workflow_pins_actions_to_full_commit_ids():
    text = WORKFLOW.read_text(encoding="utf-8")
    uses = re.findall(r"uses: (\S+)@(\S+)(.*)", text)
    assert {name for name, _, _ in uses} == {"actions/checkout", "astral-sh/setup-uv"}
    for _, ref, comment in uses:
        assert re.fullmatch(r"[0-9a-f]{40}", ref)  # 完整的 commit SHA，不是會移動的標籤
        assert re.fullmatch(r" # v\d+\.\d+\.\d+", comment)  # 註解寫明對應的版本號


def test_workflow_steps_follow_the_agreed_order():
    text = WORKFLOW.read_text(encoding="utf-8")
    steps = [
        "actions/checkout@", "astral-sh/setup-uv@", "uv sync --locked",
        'PHARMA_REG_MCP_HOME=$RUNNER_TEMP/pharma-reg-mcp" >> "$GITHUB_ENV"',
        "pharma-reg-sync --import data", "options=(--tolerate-unavailable", 'uv run pharma-reg-sync "${options[@]}"',
        "pharma-reg-sync --export data", "git add data", "git diff --cached --quiet",
        'user.name="github-actions[bot]"', "git push origin", "uv run pharma-reg-notify",
    ]
    positions = [text.index(step) for step in steps]
    assert positions == sorted(positions)
    assert text.count("$GITHUB_STEP_SUMMARY") == 4  # 載入、同步、寫回、通知，四個步驟的結果都寫進執行摘要
    assert "--message-file" in text and 'commit -F "$RUNNER_TEMP/commit-message.txt"' in text
    # 同步的結果與變更清單各存一份，給通知那一步用
    assert '--result-file "$RUNNER_TEMP/sync-result.json"' in text and '--changes-file "$RUNNER_TEMP/changes.json"' in text


def test_gitignore_does_not_hide_the_snapshot():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "data/" not in ignored and "data" not in ignored and "*.json" not in ignored


# ══ 專案裡的快照（data/）═══════════════════════════════════════


def test_the_committed_snapshot_passes_every_integrity_check(monkeypatch: pytest.MonkeyPatch):
    """專案裡那份真的快照：每一筆的指紋都對，檔案的寫法和程式寫出來的完全一樣，索引和條文檔對得起來。

    這裡不寫死條數（每日同步會讓數字變動），只檢查對得起來，以及收錄的規模沒有離譜地縮水。
    """
    real_registry()  # 用真正的登錄內容（這個檔案的測試預設把登錄縮成最早的三個法源）
    data = ROOT / "data"
    rows = snapshot.read_clause_files(data)
    assert rows, "data/ 裡應該要有快照"
    status = json.loads((data / "status.json").read_text(encoding="utf-8"))
    assert status["format"] == snapshot.STATUS_FORMAT
    assert list(status["sources"])[:len(registry.SOURCES)] == list(registry.SOURCES) and len(registry.SOURCES) == 17
    files = set(snapshot.clause_file_paths(data))
    assert files == {path.relative_to(data).as_posix() for path in data.rglob("*.json")} - {"status.json", "index.json"}
    assert files == {f for entry in status["sources"].values() for f in entry["stored"]["files"]}
    for source_id, entry in status["sources"].items():
        own = [r for r in rows if r["source_id"] == source_id and not r["clause_id"].startswith("_")]
        assert entry["stored"]["clause_versions"] == len(own) and own, source_id  # 每一個登錄的法源都真的收了條文

    # 索引：和「從條文檔重新算一次」的結果逐位元組相同（所以它記的每個指紋、每個條數都是真的）
    contents = {path: (data / path).read_bytes() for path in files}
    assert (data / "index.json").read_bytes() == snapshot._render(snapshot.index_document(rows, contents))
    index = snapshot.read_index(data)
    assert set(index["files"]) == files and list(index["sources"]) == list(registry.SOURCES)

    # 21 CFR：整個 Title。每個 Part 一個檔，另有一個記分章的 title.json；預設會用到的三個 Part 一定在
    us = index["sources"]["us-21cfr"]
    parts = [option["scope"] for option in us["options"]]
    assert len(parts) >= 250 and us["clauses"] >= 8000 and {"11", "210", "211", "312", "314", "600", "1308"} <= set(parts)
    assert {f"us-21cfr/part-{part}.json" for part in parts} | {"us-21cfr/title.json"} == {
        path for path in files if path.startswith("us-21cfr/")
    }
    assert all(option["group"] for option in us["options"])  # 每個 Part 都知道自己在哪一個分章
    assert len({option["group"] for option in us["options"]}) >= 12
    # 台灣：16 部各一個檔，每一部都有可以選的範圍
    for source in registry.SOURCES.values():
        if source.provider == "twlaw":
            assert f"{source.id}.json" in files and index["sources"][source.id]["clauses"] >= 5, source.id
            assert index["sources"][source.id]["version_date"]
    # 實際要求寫在附表裡的那一部：附表的清單有記下來（內容沒有收錄）
    gdp = index["sources"]["tw-western-pharmaceuticals-gdp-regulations"]
    assert len(gdp["attachments"]) >= 1 and all(item["name"] and item["url"].startswith("https://law.moj.gov.tw/")
                                                 for item in gdp["attachments"])


def test_the_committed_snapshot_holds_only_public_material():
    """快照裡只能有公開的法規資料：出處一律是官方網址；程式自己寫的欄位裡不能有本機路徑、帳號或 email。

    條文原文是官方內容逐字照錄，不在這裡檢查（官方條文本身就可能出現網址或聯絡信箱）。
    """
    data = ROOT / "data"
    folders = "|".join(("Users", "home", "private", "tmp"))  # 個人電腦上常見的資料夾開頭
    local_path = re.compile(rf"/(?:{folders})/|[A-Za-z]:\\+(?:{folders})\\", re.I)
    email = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
    official = re.compile(r"https://(www\.ecfr\.gov|law\.moj\.gov\.tw)/")
    for row in snapshot.read_clause_files(data):
        assert official.match(row["source_url"]), row["source_url"]
        for field in ("citation", "fetched_at", "version_date", "checksum"):
            assert not local_path.search(row[field]) and not email.search(row[field]), (row["id"], field)
    for name in ("status.json", "README.md"):
        text = (data / name).read_text(encoding="utf-8")
        assert not local_path.search(text) and not email.search(text), name
    # 資料夾裡只有快照（JSON）和說明檔，沒有資料庫檔或暫存檔
    assert all(path.suffix in (".json", ".md") for path in data.rglob("*") if path.is_file())
