"""變更清單的測試：和原有的快照相比，這次有哪些條文出現新版本、新收錄或被移除。

重點是三種結論要分清楚：有變更、沒有變更、無法確認。連不上來源時不可以寫成「沒有變更」。
全部不連網路；修訂內容都是測試用的虛構資料。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from conftest import (
    ACT,
    DOWN,
    GMP,
    OTHER_LAW,
    US,
    FakeHttp,
    add_tw_act,
    ecfr_titles,
    ecfr_version,
    ecfr_versions,
    fixture_bytes,
    revise_210_1,
    synced,
    tw_bulk_zip,
    tw_law,
    tw_page,
)
from pharma_reg_mcp import cli, snapshot
from pharma_reg_mcp.service import RegulationService
from pharma_reg_mcp.store import Store

pytestmark = pytest.mark.usefixtures("small_scope", "clock")


def exported(store: Store, folder: Path) -> dict:
    return snapshot.export_snapshot(store, folder)["changes"]


def test_a_new_version_is_listed_with_both_dates_checksums_and_links(tmp_path: Path):
    store, service, http = synced(tmp_path)
    exported(store, tmp_path / "data")
    old = store.get_version(US, "210.1")

    revise_210_1(http)
    service.sync_source()
    changes = exported(store, tmp_path / "data")
    new = store.get_version(US, "210.1")
    assert changes["format"] == "pharma-reg-mcp/changes/1"
    assert changes["verdict"] == "changes" and changes["total"] == 1 and changes["first_export"] is False
    assert changes["summary"] == "有變更：21 CFR 1 條出現新版本。"
    assert changes["changes"] == [{
        "source_id": US,
        "source": "21 CFR",
        "clause_id": "210.1",
        "scope": "210",  # 屬於哪個 Part：關心清單靠它決定要不要通知
        "citation": "21 CFR 210.1",
        "heading": new["heading"],
        "kind": "changed",
        "old_version_date": "2025-12-18",
        "old_checksum": old["checksum"],
        "new_version_date": "2026-11-19",
        "new_checksum": new["checksum"],
        "source_url": new["source_url"],
        # 連結的日期是「抓這段原文時的基準日」（那一天的頁面一定有這一條），不是版本日期
        "web_url": "https://www.ecfr.gov/on/2026-11-20/title-21/section-210.1",
    }]
    assert "/full/2026-11-20/" in new["source_url"]
    assert old["checksum"] != new["checksum"] and new["source_url"].startswith("https://www.ecfr.gov/api/")
    us = changes["sources"][US]
    assert (us["changed"], us["added"], us["removed"], us["redated"]) == (1, 0, 0, 0)
    assert us["confirmed"] is True and us["result"] == "ok" and us["name"] == "21 CFR"
    assert changes["unconfirmed_sources"] == []


def test_a_removed_clause_is_listed_and_its_past_versions_stay(tmp_path: Path):
    store, service, http = synced(tmp_path)
    exported(store, tmp_path / "data")
    gone = store.get_version(US, "210.2")

    versions = json.loads(fixture_bytes("ecfr_versions_part_210.json"))["content_versions"]
    versions.append(ecfr_version("210.2", "2026-11-19", removed=True))
    http.add("versions/title-21.json?part=210&", ecfr_versions(versions))
    http.add("title-21.xml?part=210",
             re.sub(rb'<DIV8 N="210\.2".*?</DIV8>\s*', b"", fixture_bytes("ecfr_part_210.xml"), flags=re.S))
    assert service.sync_source()["status"] == "ok"

    changes = exported(store, tmp_path / "data")
    [entry] = changes["changes"]
    assert entry["kind"] == "removed" and entry["citation"] == "21 CFR 210.2"
    assert entry["old_version_date"] == gone["version_date"] and entry["old_checksum"] == gone["checksum"]
    assert entry["new_version_date"] is None and entry["new_checksum"] is None
    # 連到它還在的那一天：當初抓到它的那個基準日（版本日期可能早於 eCFR 網站能回查的最早日期，連結會打不開）
    assert gone["version_date"] == "2025-12-18" and "/full/2026-11-20/" in gone["source_url"]
    assert entry["web_url"].endswith("/on/2026-11-20/title-21/section-210.2")
    assert changes["summary"] == "有變更：21 CFR 1 條被移除。"
    assert store.get_version(US, "210.2")["checksum"] == gone["checksum"]  # 過去的版本還在


SIX = [("C", "", "   第 一 章 總則")] + [("A", f"第 {n} 條", f"第 {n} 條的內容。") for n in range(1, 7)]


def test_a_taiwan_revision_lists_only_the_articles_whose_text_changed(tmp_path: Path):
    """台灣法規改版時每一條都會多一筆新版本日期的紀錄；清單只列內文真的不同的，其餘只計數。"""
    http = FakeHttp()
    add_tw_act(http, law=tw_law(articles=SIX))
    store = Store(tmp_path / "tw.db")
    service = RegulationService(store, http)  # type: ignore[arg-type]
    service.sync_source(ACT)
    exported(store, tmp_path / "data")

    revised = [
        SIX[0],
        ("A", "第 1 條", "第 1 條的內容。（測試用虛構修正）"),
        ("A", "第 2 條", "第 2 條的內容。（測試用虛構修正）"),
        *SIX[3:6],  # 第 3、4、5 條沒有變；第 6 條刪除
        ("A", "第 7 條", "（測試用虛構新增條文）"),
    ]
    http.add("LawAll.aspx?pcode=L0030001", tw_page(115, 6, 1))
    http.add("api/Ch/Law/JSON", tw_bulk_zip([OTHER_LAW, tw_law(modified="20260601", articles=revised)]))
    assert service.sync_source(ACT)["status"] == "ok"

    changes = exported(store, tmp_path / "data")
    assert [(e["kind"], e["clause_id"]) for e in changes["changes"]] == [
        ("changed", "1"), ("changed", "2"), ("removed", "6"), ("added", "7"),
    ]
    first = changes["changes"][0]
    assert (first["old_version_date"], first["new_version_date"]) == ("2026-03-04", "2026-06-01")
    assert first["citation"] == "藥事法 第 1 條" and first["source"] == "藥事法"
    assert first["web_url"] == "https://law.moj.gov.tw/LawClass/LawSingle.aspx?pcode=L0030001&flno=1"
    act = changes["sources"][ACT]
    assert (act["changed"], act["added"], act["removed"], act["redated"]) == (2, 1, 1, 3)
    # （這個測試只同步了藥事法，另外兩個法源還沒檢查過，所以結論後面還會接一句「無法確認」）
    assert changes["summary"].startswith("有變更：藥事法 2 條出現新版本、新收錄 1 條、1 條被移除。無法確認：21 CFR、")
    assert "另有 藥事法 3 條只是多了一個新的版本日期、內文一字不差，沒有列出。" in cli.markdown_changes(changes)


def test_no_changes_is_stated_only_when_every_source_was_confirmed(tmp_path: Path):
    store, service, http = synced(tmp_path)
    exported(store, tmp_path / "data")
    service.sync_source()
    changes = exported(store, tmp_path / "data")
    assert changes["verdict"] == "no_changes" and changes["changes"] == [] and changes["total"] == 0
    assert changes["summary"] == "沒有變更：3 個法源都已向來源確認，沒有條文出現新版本。"
    assert all(info["confirmed"] for info in changes["sources"].values())


def test_an_unreachable_source_makes_the_answer_unconfirmed_not_no_changes(tmp_path: Path):
    store, service, http = synced(tmp_path)
    exported(store, tmp_path / "data")
    http.add("ecfr.gov", DOWN)
    service.sync_source()
    changes = exported(store, tmp_path / "data")
    assert changes["verdict"] == "unconfirmed" and changes["changes"] == []
    assert changes["summary"] == (
        "無法確認：21 CFR 這次沒有成功向來源確認，無法判斷有沒有變更（其餘 2 個法源已確認，沒有變更）。"
    )
    assert not changes["summary"].startswith("沒有變更")
    assert changes["unconfirmed_sources"] == [US]
    us = changes["sources"][US]
    assert us["confirmed"] is False and us["result"] == "source_unavailable" and "ConnectTimeout" in us["detail"]
    assert us["unconfirmed_days"] == 1 and us["failing_since"] == us["checked_at"]
    assert us["last_successful_check_at"] < us["checked_at"]

    text = cli.markdown_changes(changes)
    assert "⚠️ 連不上來源，無法確認有沒有變更" in text and "✅ 已向來源確認" in text


def test_changes_and_an_unreachable_source_are_both_reported(tmp_path: Path):
    store, service, http = synced(tmp_path)
    exported(store, tmp_path / "data")
    revise_210_1(http)
    http.add("LawAll.aspx?pcode=L0030073", DOWN)
    http.add("api/Ch/Order/JSON", DOWN)
    service.sync_source()
    changes = exported(store, tmp_path / "data")
    assert changes["verdict"] == "changes" and changes["unconfirmed_sources"] == [GMP]
    assert changes["summary"] == (
        "有變更：21 CFR 1 條出現新版本。無法確認：藥物優良製造準則 這次沒有成功向來源確認，無法判斷有沒有變更。"
    )


def test_the_first_export_is_described_as_the_first_snapshot(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    changes = exported(store, tmp_path / "data")
    assert changes["first_export"] is True and changes["verdict"] == "changes"
    assert changes["summary"] == "首次建立快照：共收錄 19 筆條文版本。"
    assert changes["total"] == 19 and {e["kind"] for e in changes["changes"]} == {"added"}
    assert "| 變更 | 條號 |" not in cli.markdown_changes(changes)  # 首次建立時不逐筆列出


def test_an_older_version_stored_later_is_not_reported_as_a_change(tmp_path: Path):
    store, _, _ = synced(tmp_path)
    exported(store, tmp_path / "data")
    store.add_version(US, "210.3", "21 CFR 210.3", "§ 210.3 Definitions.", "2010-01-01", "Older text.",
                      "https://www.ecfr.gov/api/versioner/v1/full/2010-01-01/title-21.xml?part=210")
    changes = exported(store, tmp_path / "data")
    assert changes["changes"] == [] and changes["verdict"] == "no_changes"
    assert changes["sources"][US]["backfilled"] == 1


def test_the_list_is_available_from_the_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    store, service, http = synced(tmp_path, "regulations.db")
    monkeypatch.setenv("PHARMA_REG_MCP_HOME", str(tmp_path))
    data, listing, summary = tmp_path / "data", tmp_path / "changes.json", tmp_path / "summary.md"
    assert cli.main(["--export", str(data)]) == 0
    revise_210_1(http)
    service.sync_source()
    capsys.readouterr()

    assert cli.main(["--export", str(data), "--changes-file", str(listing), "--summary", str(summary)]) == 0
    printed = capsys.readouterr().out
    assert "變更清單：有變更：21 CFR 1 條出現新版本。" in printed
    assert "出現新版本｜21 CFR 210.1｜" in printed and "2025-12-18" in printed and "2026-11-19" in printed
    document = json.loads(listing.read_text(encoding="utf-8"))
    assert document["verdict"] == "changes" and document["changes"][0]["citation"] == "21 CFR 210.1"

    table = summary.read_text(encoding="utf-8")
    assert "## 變更清單" in table and "**有變更：21 CFR 1 條出現新版本。**" in table
    row = next(line for line in table.splitlines() if line.startswith("| 出現新版本 | 21 CFR 210.1 |"))
    assert "2025-12-18<br>`" in row and "2026-11-19<br>`" in row
    assert "[連結](https://www.ecfr.gov/on/2026-11-20/title-21/section-210.1)" in row

    assert cli.main(["--export", str(data), "--json"]) == 0  # 完整的 JSON 輸出裡也有同一份清單
    assert json.loads(capsys.readouterr().out)["changes"]["verdict"] == "no_changes"

    with pytest.raises(SystemExit):
        cli.main(["--changes-file", str(listing)])  # 只能搭配 --export
    capsys.readouterr()


def test_a_long_list_is_cut_short_with_the_total_stated(tmp_path: Path):
    store = Store(tmp_path / "many.db")
    url = "https://www.ecfr.gov/api/versioner/v1/full/2026-11-20/title-21.xml?part=211"
    for number in range(1, 61):
        store.add_version(US, f"211.{number}", f"21 CFR 211.{number}", "Heading.", "2016-11-29", "Text.", url)
    store.record_check(US, True, "2026-11-12", "整批同步。")
    snapshot.export_snapshot(store, tmp_path / "data")
    for number in range(1, 61):
        store.add_version(US, f"211.{number}", f"21 CFR 211.{number}", "Heading.", "2026-11-19", "Revised text.", url)
    store.record_check(US, True, "2026-11-19", "整批同步。")
    report = snapshot.export_snapshot(store, tmp_path / "data")
    assert report["changes"]["total"] == 60

    message = cli.commit_message(report)
    assert message.splitlines()[0].startswith("data: sync ") and "— 60 new clause versions" in message.splitlines()[0]
    assert "Changes (60):" in message and message.count("- changed: ") == cli.MAX_CHANGES_IN_COMMIT == 20
    assert "…and 40 more; the full list is in the run summary." in message
    assert message.index("- changed: 21 CFR 211.1 ") < message.index("- changed: 21 CFR 211.2 ")  # 照條號排

    table = cli.markdown_changes(report["changes"])
    assert table.count("\n| 出現新版本 | 21 CFR 211.") == cli.MAX_CHANGES_IN_SUMMARY == 50
    assert "共 60 筆，以上只列前 50 筆。" in table


def test_the_change_list_never_claims_no_changes_for_a_source_never_checked(tmp_path: Path):
    """還沒檢查過的法源也算「無法確認」。"""
    http = FakeHttp()
    http.add("titles.json", ecfr_titles())
    store = Store(tmp_path / "empty.db")
    changes = exported(store, tmp_path / "data")
    assert changes["verdict"] == "unconfirmed" and len(changes["unconfirmed_sources"]) == 3
    assert {info["result"] for info in changes["sources"].values()} == {"never_checked"}
