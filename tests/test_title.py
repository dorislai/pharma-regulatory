"""整個 Title 21 一起同步的測試：對官方介面發了幾個請求、哪些 Part 會重新下載、把關在什麼時候擋。

用的是 conftest 裡的假 Title 21（FakeTitle）：幾個 Chapter、Subchapter、Part 與它們的版本紀錄，內容是虛構的。
全部不連網路。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from conftest import US, FakeHttp, FakeTitle, ecfr_version, part_downloads, whole_title_downloads
from pharma_reg_mcp import cli, guard, registry, snapshot
from pharma_reg_mcp.http import SourceUnavailable
from pharma_reg_mcp.library import PART_PREFIX, TITLE_STRUCTURE_ID, WHOLE_TITLE_WHEN_MORE_THAN
from pharma_reg_mcp.service import RegulationService
from pharma_reg_mcp.sources import ecfr
from pharma_reg_mcp.store import Store

pytestmark = pytest.mark.usefixtures("clock")


@pytest.fixture
def title() -> FakeTitle:
    """八個 Part、兩個 Chapter、三組分章，一共 61 條。"""
    fake = FakeTitle()
    fake.add_part("1", 12).add_part("11", 10).add_part("16", 4)
    fake.add_part("210", 3, subchapter="C").add_part("211", 20, subchapter="C").add_part("225", 4, subchapter="C")
    fake.add_part("1301", 5, chapter="II", subchapter="").add_part("1308", 3, chapter="II", subchapter="")
    return fake


@pytest.fixture
def site(title: FakeTitle, tmp_path: Path) -> tuple[Store, RegulationService, FakeHttp]:
    return connect(title, tmp_path / "title.db")


def connect(title: FakeTitle, path: Path, **options) -> tuple[Store, RegulationService, FakeHttp]:
    http = FakeHttp()
    title.install(http)
    store = Store(path)
    return store, RegulationService(store, http, **options), http  # type: ignore[arg-type]


def sync(service: RegulationService) -> dict:
    """只同步 21 CFR（整個 Title）。回傳這個法源的結果。"""
    return service.sync_source(US)["results"][0]


def requests_by_kind(http: FakeHttp) -> dict[str, int]:
    return {
        "titles": sum("titles.json" in url for url in http.calls),
        "versions": sum("versions/title-21.json" in url for url in http.calls),
        "whole_title": whole_title_downloads(http),
        "parts": len(part_downloads(http)),
    }


# ══ 對官方介面發了幾個請求 ══════════════════════════════════════


def test_the_registered_scope_is_the_whole_title():
    assert registry.SOURCES[US].sync_scopes == ("*",)


def test_the_first_sync_fetches_the_whole_title_in_three_requests_not_one_per_clause(site):
    store, service, http = site
    result = sync(service)
    assert result["status"] == "ok"
    # 61 條、8 個 Part：一共只發了 3 個請求（Title 狀態、版本清單、整個 Title 的全文）
    assert requests_by_kind(http) == {"titles": 1, "versions": 1, "whole_title": 1, "parts": 0}
    assert len(http.calls) == 3
    assert result["downloaded_whole_title"] is True and result["full_text_requests"] == 1
    assert (result["parts_checked"], result["clauses_total"]) == (8, 61)
    assert store.count_versions(US) == 61
    assert sum(len(scope["added"]) for scope in result["scopes"]) == 61
    assert [scope["scope"] for scope in result["scopes"]] == ["1", "11", "16", "210", "211", "225", "1301", "1308"]
    # 每一條都帶出處與版本；起算版本的說法照舊
    row = store.get_version(US, "211.7")
    assert row["citation"] == "21 CFR 211.7" and row["version_date"] == "2016-11-29"
    assert row["source_url"] == "https://www.ecfr.gov/api/versioner/v1/full/2026-11-20/title-21.xml"
    meta = json.loads(store.get_version(US, "_meta:211.7")["content"])
    assert meta["is_record_baseline"] is True and meta["record_starts_on"] == "2016-12-31"
    assert meta["subpart_heading"] == "Subpart A—General Provisions"
    # 起算日是從整個 Title 的版本紀錄得出的，沒有另外發請求去問
    assert not any("issue_date[lte]=2016-12-30" in url for url in http.calls)


def test_a_day_with_no_changes_costs_two_requests_and_downloads_no_text(site):
    store, service, http = site
    sync(service)
    before = store.all_versions()
    http.calls.clear()
    result = sync(service)
    assert result["status"] == "ok" and result["scopes"] == []
    assert requests_by_kind(http) == {"titles": 1, "versions": 1, "whole_title": 0, "parts": 0}
    assert result["parts_unchanged"] == 8 and "條文都和資料庫一致，沒有變更" in result["message"]
    assert store.all_versions() == before  # 一筆都沒有多
    assert store.last_check(US)["ok"] == 1


def test_a_few_changed_parts_are_fetched_one_request_each(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    title.revise("211.3", "(211.3) Revised requirement.")
    title.revise("1301.2", "(1301.2) Revised requirement.")
    http.calls.clear()
    result = sync(service)
    assert result["status"] == "ok"
    # 只有動到的兩個 Part 被重新下載，一個 Part 一個請求；沒有為了兩個 Part 把整個 Title 抓回來
    assert requests_by_kind(http) == {"titles": 1, "versions": 1, "whole_title": 0, "parts": 2}
    assert sorted(part_downloads(http)) == ["1301", "211"]
    assert [(scope["scope"], len(scope["changed"]), scope["unchanged"]) for scope in result["scopes"]] == [
        ("211", 1, 19), ("1301", 1, 4),
    ]
    new = store.get_version(US, "211.3")
    assert new["content"] == "(211.3) Revised requirement." and new["version_date"] == "2026-11-19"
    assert "title-21.xml?part=211" in new["source_url"]
    # 舊版本原封不動留著
    assert store.get_version(US, "211.3", as_of="2026-01-01")["content"] == "(211.3) Test requirement number 3."
    assert json.loads(store.get_version(US, "_meta:211.3")["content"])["is_record_baseline"] is False


def test_many_changed_parts_are_fetched_as_one_whole_title_request(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    changed = ["1", "11", "16", "210", "211", "225"]
    assert len(changed) > WHOLE_TITLE_WHEN_MORE_THAN == 5
    for part in changed:
        title.revise(f"{part}.1", f"({part}.1) Revised requirement.")
    http.calls.clear()
    result = sync(service)
    assert result["status"] == "ok" and result["downloaded_whole_title"] is True
    assert requests_by_kind(http) == {"titles": 1, "versions": 1, "whole_title": 1, "parts": 0}
    assert [scope["scope"] for scope in result["scopes"]] == changed  # 沒有變的 Part 不會被重寫，也不會列出來
    assert all(len(scope["changed"]) == 1 for scope in result["scopes"])


def test_a_brand_new_part_triggers_a_whole_title_fetch_so_its_subchapter_is_known(site, title: FakeTitle):
    """單獨抓一個 Part 的回應裡沒有「它在哪一個分章」；新出現的 Part 要靠整個 Title 的全文才知道。"""
    store, service, http = site
    sync(service)
    title.add_part("212", 6, subchapter="C", version_date="2026-11-19", issue_date="2026-11-19")
    http.calls.clear()
    result = sync(service)
    assert result["status"] == "ok" and whole_title_downloads(http) == 1 and part_downloads(http) == []
    assert [(scope["scope"], len(scope["added"])) for scope in result["scopes"]] == [("212", 6)]
    structure = {item["part"]: item for item in map(json.loads, store.get_version(US, TITLE_STRUCTURE_ID)["content"].split("\n"))}
    assert structure["212"]["subchapter_heading"] == "SUBCHAPTER C—DRUGS: GENERAL"


def test_the_structure_record_says_where_each_part_sits_and_is_stored_only_when_it_changes(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    rows = [row for row in store.all_versions() if row["clause_id"] == TITLE_STRUCTURE_ID]
    assert len(rows) == 1 and rows[0]["source_id"] == US
    structure = {item["part"]: item for item in map(json.loads, rows[0]["content"].split("\n"))}
    assert list(structure) == ["1", "11", "16", "210", "211", "225", "1301", "1308"]
    assert structure["211"] == {
        "part": "211", "heading": "PART 211—TEST PART 211", "has_clauses": True,
        "chapter": "I", "chapter_heading": "CHAPTER I—FOOD AND DRUG ADMINISTRATION",
        "subchapter": "C", "subchapter_heading": "SUBCHAPTER C—DRUGS: GENERAL",
    }
    assert structure["1301"]["chapter"] == "II" and structure["1301"]["subchapter"] == ""  # 有的 Chapter 沒有分章
    # 之後再抓到整個 Title、分章沒有變：不會多存一筆
    for part in ("1", "11", "16", "210", "211", "225"):
        title.revise(f"{part}.2", "Revised.")
    sync(service)
    assert sum(row["clause_id"] == TITLE_STRUCTURE_ID for row in store.all_versions()) == 1
    assert snapshot.file_for(US, TITLE_STRUCTURE_ID) == "us-21cfr/title.json"


# ══ 來源有、但沒有收錄的東西，要記下來 ══════════════════════════


def test_appendices_images_and_text_less_sections_are_recorded_as_the_source_has_them(site, title: FakeTitle):
    title.parts["1"]["appendices"] = ["Appendix A to Part 1—Examples of Graphic Enhancements"]
    title.parts["1"]["images"] = {"1.3": 2, "1.7": 1}
    title.parts["1"]["sections"]["1.5"] = ("§ 1.5 [Reserved]", "")
    title.parts["1"]["sections"]["1.6"] = ("§ 1.6 Some oral dosage forms.", "")  # 只有標題
    store, service, http = site
    assert sync(service)["status"] == "ok"  # 12 條裡 1 條只有標題（8%）：不擋
    toc = json.loads(store.get_version(US, PART_PREFIX + "1")["content"])
    assert toc["appendices_not_included"] == ["Appendix A to Part 1—Examples of Graphic Enhancements"]
    assert toc["images_not_included"] == {"1.3": 2, "1.7": 1}
    # 沒有附錄、沒有圖的 Part，目錄裡沒有這兩個欄位（和以前存的樣子一樣）
    assert set(json.loads(store.get_version(US, PART_PREFIX + "211")["content"])) == {
        "heading", "authority_note", "source_note", "sections",
    }
    # 保留的、只有標題的條文：照來源的樣子收，不補字、不丟掉
    reserved, heading_only = store.get_version(US, "1.5"), store.get_version(US, "1.6")
    assert (reserved["heading"], reserved["content"]) == ("§ 1.5 [Reserved]", "")
    assert (heading_only["heading"], heading_only["content"]) == ("§ 1.6 Some oral dosage forms.", "")
    assert "1.5" in toc["sections"] and "1.6" in toc["sections"]


def test_the_part_parser_reads_the_same_thing_from_a_whole_title_and_from_a_single_part(title: FakeTitle):
    title.parts["11"]["images"] = {"11.2": 1}
    whole = ecfr.parse_title_xml(title.xml(), "whole").parts["11"]
    single = ecfr.parse_part_xml(title.part_xml("11").encode(), "11", "single")
    assert [(s.section, s.heading, s.text, s.subpart_heading) for s in whole.sections] == [
        (s.section, s.heading, s.text, s.subpart_heading) for s in single.sections
    ]
    assert whole.images_by_section == single.images_by_section == {"11.2": 1}
    assert (whole.chapter, whole.subchapter) == ("I", "A") and (single.chapter, single.subchapter) == ("", "")
    with pytest.raises(SourceUnavailable, match="不是所要求的 Title"):
        ecfr.parse_title_xml(b'<ECFR><DIV1 N="20" TYPE="TITLE"></DIV1></ECFR>')
    with pytest.raises(SourceUnavailable, match="沒有任何 Part"):
        ecfr.parse_title_xml(b'<ECFR><DIV1 N="21" TYPE="TITLE"><HEAD>Title 21</HEAD></DIV1></ECFR>')
    with pytest.raises(SourceUnavailable, match="無法解析"):
        ecfr.parse_title_xml(b"<ECFR><DIV1")


def test_table_captions_and_notes_are_kept_with_the_rows_in_their_original_order():
    """表格的標題、和表格放在同一個區塊裡的說明：一個字都不能少（條文會寫「見本條的 Table 1」）。"""
    xml = b"""<DIV5 N="820" TYPE="PART"><HEAD>PART 820-TEST</HEAD>
<DIV8 N="820.10" TYPE="SECTION"><HEAD>\xc2\xa7 820.10 Requirements.</HEAD>
<P>(2) The devices listed in the following table:</P>
<DIV width="100%"><DIV class="gpotbl_div"><TABLE class="gpo_table">
<CAPTION><P class="title">Table 1 to Paragraph (<E T="01">c</E>)(2)</P></CAPTION>
<THEAD><TR><TH>Section</TH><TH>Device</TH></TR></THEAD>
<TBODY><TR><TD>868.6810</TD><TD>Catheter, Tracheobronchial Suction.</TD></TR>
<TR><TD>878.4460</TD><TD>Glove, Non-powdered Surgeon's.</TD></TR></TBODY>
</TABLE><P class="note">Note: listed devices only.</P></DIV></DIV>
<P>(d) After the table.</P>
<CITA>[91 FR 100, Jan. 2, 2026]</CITA>
</DIV8></DIV5>"""
    [section] = ecfr.parse_part_xml(xml, "820").sections
    assert section.text.split("\n") == [
        "(2) The devices listed in the following table:",
        "Table 1 to Paragraph (c)(2)",
        "Section | Device",
        "868.6810 | Catheter, Tracheobronchial Suction.",
        "878.4460 | Glove, Non-powdered Surgeon's.",
        "Note: listed devices only.",
        "(d) After the table.",
        "[91 FR 100, Jan. 2, 2026]",
    ]
    # 內文裡的每一個字都在：去掉空白與表格的分隔線之後，和原始 XML 節點裡的全部文字一樣
    import re
    import xml.etree.ElementTree as ET

    node = ET.fromstring(xml).find("DIV8")
    squeeze = lambda text: re.sub(r"[\s|]+", "", text)  # noqa: E731
    assert squeeze(section.heading + section.text) == squeeze("".join(node.itertext()))


# ══ 把關：量變大之後，什麼擋、什麼不擋 ══════════════════════════


def test_an_incomplete_version_list_is_treated_as_unreachable_and_nothing_is_written(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    before = store.all_versions()
    title.hidden_versions = 20  # 來源說有 61 筆，實際只給了 41 筆
    result = sync(service)
    assert result["status"] == "source_unavailable" and "版本清單沒有抓完整" in result["error"]
    assert "來源說有 61 筆，只拿到 41 筆" in result["error"]
    assert store.all_versions() == before and store.last_check(US)["ok"] == 0
    assert not store.last_check(US)["detail"].startswith(guard.SUSPICIOUS_MARK)  # 這是連不上，不是可疑


def test_an_empty_version_record_holds_back_the_whole_title(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    before = store.all_versions()
    title.versions = []
    result = sync(service)
    assert result["status"] == "suspicious"
    [scope] = result["scopes"]
    assert scope["scope"] == "" and scope["reasons"] == ["來源的版本紀錄裡沒有任何現行條文（上一次有 61 條）"]
    assert scope["message"].startswith(f"{guard.SUSPICIOUS_MARK}：21 CFR（整個 Title）這次抓到的資料沒有寫入。")
    assert store.all_versions() == before
    assert store.last_check(US)["ok"] == 0 and store.last_check(US)["detail"].startswith(guard.SUSPICIOUS_MARK)
    assert whole_title_downloads(http) == 1  # 版本紀錄不對勁時，根本不會去下載全文（那一次是第一次同步的）


def test_a_version_record_that_lost_half_its_clauses_holds_back_the_whole_title(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    before = store.all_versions()
    keep = {"1", "11", "16", "210"}  # 少了 Part 211、225、1301、1308：32 條不見了，版本紀錄沒有說移除
    title.versions = [entry for entry in title.versions if entry["part"] in keep]
    result = sync(service)
    assert result["status"] == "suspicious"
    [reason] = result["scopes"][0]["reasons"]
    assert reason.startswith("上一次的 61 條裡有 32 條不在這次的版本紀錄裡，版本紀錄也沒有說它們被移除（52%，門檻 2%：")
    assert store.all_versions() == before


def test_a_truncated_whole_title_download_holds_back_the_whole_title(tmp_path: Path, title: FakeTitle):
    store, service, http = connect(title, tmp_path / "short.db")
    shortened = FakeTitle().add_part("1", 12).add_part("11", 10)  # 61 條裡只回來 22 條
    title.broken_text = shortened.xml()
    result = sync(service)
    assert result["status"] == "suspicious"
    assert result["scopes"][0]["reasons"] == ["下載到的全文裡只有 22 條，版本紀錄列為現行有效的有 61 條（不到 80%）"]
    assert store.all_versions() == [] and store.last_check(US)["ok"] == 0


def test_a_part_the_agency_turned_into_reserved_is_recorded_and_does_not_hold_back_anything(site, title: FakeTitle):
    """單一個 Part 被官方清空（改成保留）：版本紀錄逐條記了移除，這是官方的變動，不擋；其他 Part 照常。"""
    store, service, http = site
    sync(service)
    for section in list(title.parts["225"]["sections"]):
        title.remove(section)
    title.revise("211.4", "(211.4) Revised requirement.")
    http.calls.clear()
    result = sync(service)
    assert result["status"] == "ok"
    by_part = {scope["scope"]: scope for scope in result["scopes"]}
    assert set(by_part) == {"211", "225"}
    assert by_part["225"]["removed"] == ["225.1", "225.2", "225.3", "225.4"] and by_part["225"]["clauses_total"] == 0
    assert "官方已移除這個 Part 的全部 4 條條文" in by_part["225"]["message"]
    assert len(by_part["211"]["changed"]) == 1
    assert part_downloads(http) == ["211"]  # 被清空的 Part 不必下載全文
    assert json.loads(store.get_version(US, PART_PREFIX + "225")["content"])["sections"] == []
    assert store.get_version(US, "225.1")["content"] == "(225.1) Test requirement number 1."  # 過去的版本還在
    assert store.last_check(US)["ok"] == 1
    # 下一次同步：這個 Part 已經是空的，不會再被提一次
    http.calls.clear()
    again = sync(service)
    assert again["status"] == "ok" and again["scopes"] == [] and again["parts_checked"] == 7


def test_a_part_that_vanished_without_removal_records_is_held_back_but_the_others_are_written(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    title.versions = [entry for entry in title.versions if entry["part"] != "16"]  # Part 16 的版本紀錄憑空消失（4 條，不到整個 Title 的門檻）
    del title.parts["16"]
    title.revise("11.2", "(11.2) Revised requirement.")
    result = sync(service)
    assert result["status"] == "suspicious"
    by_part = {scope["scope"]: scope for scope in result["scopes"]}
    assert by_part["16"]["status"] == "suspicious"
    assert by_part["16"]["reasons"] == [
        "來源的版本紀錄裡沒有任何現行條文，但上一次這個 Part 有 4 條，其中 4 條版本紀錄沒有說它被移除"
    ]
    # 有問題的只有 Part 16：Part 11 的修訂照常寫入
    assert by_part["11"]["status"] == "ok" and store.get_version(US, "11.2")["content"] == "(11.2) Revised requirement."
    assert len(json.loads(store.get_version(US, PART_PREFIX + "16")["content"])["sections"]) == 4  # Part 16 沒有被動到
    check = store.last_check(US)
    assert check["ok"] == 0 and check["detail"].startswith(guard.SUSPICIOUS_MARK)  # 有一個 Part 沒確認，就不算成功


def test_a_part_whose_text_does_not_match_the_version_record_is_held_back_alone(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    title.revise("211.1", "(211.1) Revised requirement.")
    title.revise("11.1", "(11.1) Revised requirement.")
    del title.parts["211"]["sections"]["211.9"]  # 全文裡少了一條，版本紀錄卻說它還在
    result = sync(service)
    assert result["status"] == "suspicious"
    by_part = {scope["scope"]: scope for scope in result["scopes"]}
    assert by_part["211"]["reasons"] == ["來源的版本紀錄列為現行有效的 1 條，在下載到的全文裡找不到（211.9）"]
    assert by_part["11"]["status"] == "ok"
    assert store.get_version(US, "211.1")["content"] == "(211.1) Test requirement number 1."  # Part 211 整個沒寫
    assert store.get_version(US, "11.1")["content"] == "(11.1) Revised requirement."

    # 人對照官方網站確認之後，可以照實收錄
    confirmed = RegulationService(store, http, accept_suspicious=True)  # type: ignore[arg-type]
    accepted = sync(confirmed)
    assert accepted["status"] == "ok"
    [scope] = accepted["scopes"]
    assert scope["scope"] == "211" and scope["removed"] == ["211.9"] and "已由人工確認後收錄" in scope["message"]


def test_a_whole_part_revised_at_once_is_accepted_when_the_version_record_says_so(site, title: FakeTitle):
    """整個 Part 每一條同時改版：版本紀錄逐條記了新版本，是官方的修訂，不再因為「超過一半同時不一樣」被擋。"""
    store, service, http = site
    sync(service)
    for section in list(title.parts["211"]["sections"]):
        title.revise(section, f"({section}) Technical amendment.")
    result = sync(service)
    assert result["status"] == "ok"
    [scope] = result["scopes"]
    assert scope["scope"] == "211" and len(scope["changed"]) == 20 and "accepted_concerns" not in scope

    # 對照：版本紀錄沒有動，內文卻全部不一樣（來源格式改變、解析出錯）→ 擋
    for section in list(title.parts["11"]["sections"]):
        heading, _ = title.parts["11"]["sections"][section]
        title.parts["11"]["sections"][section] = (heading, f"({section}) GARBLED.")
    title.revise("11.1", "(11.1) Revised.")  # 只有這一條有版本紀錄
    flagged = sync(service)
    assert flagged["status"] == "suspicious"
    assert flagged["scopes"][0]["reasons"] == [
        "兩次都有的 10 條裡，有 9 條的內文同時不一樣，而且來源的版本紀錄沒有說它們有新版本（90%，門檻 50%）"
    ]


def test_an_unreachable_source_writes_nothing_and_says_so(tmp_path: Path, title: FakeTitle):
    store, service, http = connect(title, tmp_path / "down.db")
    http.add("titles.json", SourceUnavailable("連線失敗（ConnectTimeout）：https://www.ecfr.gov/api/versioner/v1/titles.json"))
    result = sync(service)
    assert result["status"] == "source_unavailable" and "無法確認是否最新" in result["message"]
    assert store.all_versions() == [] and store.last_check(US)["ok"] == 0

    title.install(http)
    http.add("full/2026-11-20/title-21.xml", SourceUnavailable("來源回應 HTTP 503：https://www.ecfr.gov/…"))
    result = sync(service)
    assert result["status"] == "source_unavailable"  # 版本清單拿到了、全文拿不到：一樣什麼都不寫
    assert store.all_versions() == []


def test_one_part_that_cannot_be_downloaded_does_not_stop_the_others(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    title.revise("211.1", "(211.1) Revised.")
    title.revise("11.1", "(11.1) Revised.")
    http.add("title-21.xml?part=211", SourceUnavailable("來源回應 HTTP 503：https://www.ecfr.gov/…"))
    result = sync(service)
    assert result["status"] == "partial"
    by_part = {scope["scope"]: scope for scope in result["scopes"]}
    assert by_part["211"]["status"] == "source_unavailable" and by_part["11"]["status"] == "ok"
    assert store.last_check(US)["ok"] == 0  # 有一個 Part 沒有確認，這次檢查就不算成功
    assert "另有 1 個 Part 沒有寫入（資料可疑或連不上）：Part 211" in result["message"]


# ══ 摘要：兩百多個 Part 也只寫成一句話 ══════════════════════════


def big_title(parts: int = 40) -> FakeTitle:
    fake = FakeTitle()
    for number in range(1, parts + 1):
        fake.add_part(str(number * 10), 3)
    return fake


def test_the_check_record_is_a_summary_not_one_sentence_per_part(tmp_path: Path):
    title = big_title()
    store, service, http = connect(title, tmp_path / "big.db")
    result = sync(service)
    detail = store.last_check(US)["detail"]
    assert detail.startswith(
        "整批同步。整個 Title 21：40 個 Part、120 條現行條文（eCFR 資料更新至 2026-11-20）；"
        "40 個 Part 有變動（合計新增 120 條、變更 0 條、移除 0 條）：Part 10（新增 3、變更 0、移除 0）"
    )
    assert detail.endswith("…等共 40 個") and detail.count("Part ") == 1 + 12  # 只點名前 12 個
    assert result["message"] in detail
    # 沒有變更的一天：一句話
    sync(service)
    assert store.last_check(US)["detail"] == (
        "整批同步。整個 Title 21：40 個 Part、120 條現行條文（eCFR 資料更新至 2026-11-20）；條文都和資料庫一致，沒有變更"
    )


def test_the_sync_result_handed_to_the_assistant_is_a_summary_with_honest_counts(tmp_path: Path):
    """整個 Title 第一次同步會新增幾千條：交給 AI 助理的結果只列前幾個條號與前幾個範圍，但數字一筆不少。"""
    from pharma_reg_mcp import server

    big = FakeTitle()
    for number in range(1, 41):
        big.add_part(str(number), 12)
    store, service, http = connect(big, tmp_path / "big.db")
    full = service.sync_source(US)
    listed_in_full = sum(len(scope["added"]) for scope in full["results"][0]["scopes"])
    assert listed_in_full == 40 * 12 and len(full["results"][0]["scopes"]) == 40

    brief = server.brief_sync_result(json.loads(json.dumps(full)))
    source = brief["results"][0]
    assert len(source["scopes"]) == server.MAX_SCOPES_LISTED and source["scopes_not_listed"] == 10
    for scope in source["scopes"]:
        assert scope["added_count"] == 12 and len(scope["added"]) == server.MAX_IDS_LISTED_PER_SCOPE
        assert scope["lists_shortened"] is True and scope["changed_count"] == 0 == scope["removed_count"]
    assert brief["message"] == full["message"] and source["clauses_total"] == 480  # 整體的數字沒有被動到
    assert len(json.dumps(brief, ensure_ascii=False)) < len(json.dumps(full, ensure_ascii=False))

    # 小的結果原樣交出去，只多了幾個總數
    small = service.sync_source(US)
    assert server.brief_sync_result(json.loads(json.dumps(small)))["results"][0]["scopes"] == []


def test_the_sync_tool_itself_hands_out_the_summary(tmp_path: Path, monkeypatch):
    """MCP 的 sync_source 工具回傳的就是收斂過的結果——不只是專案裡有這個函式而已。"""
    import asyncio

    from pharma_reg_mcp import server

    big = FakeTitle()
    for number in range(1, 41):
        big.add_part(str(number), 12)
    store, service, http = connect(big, tmp_path / "tool.db")
    monkeypatch.setattr(server, "_service", service)
    handed = asyncio.run(server.sync_source(source_id=US))
    source = handed["results"][0]
    assert handed["status"] == "ok" and handed["message"] == "同步完成：新增 480 條、變更 0 條、移除 0 條。"
    assert len(source["scopes"]) == server.MAX_SCOPES_LISTED and source["scopes_not_listed"] == 10
    assert all(
        len(scope["added"]) == server.MAX_IDS_LISTED_PER_SCOPE and scope["added_count"] == 12
        for scope in source["scopes"]
    )
    assert len(store.all_versions()) > 480  # 資料庫裡一筆不少：收斂的只是交給 AI 助理的那份說明


def test_the_command_line_output_and_run_summary_stay_short(tmp_path: Path, monkeypatch, capsys):
    title = big_title()
    http = FakeHttp()
    title.install(http)
    monkeypatch.setenv("PHARMA_REG_MCP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli, "HttpClient", lambda: http)
    summary = tmp_path / "summary.md"
    assert cli.main(["--source", US, "--summary", str(summary)]) == 0
    printed = capsys.readouterr().out
    assert "整個 Title 21：40 個 Part、120 條現行條文" in printed
    assert printed.count("新增：") == cli.MAX_SCOPES_LISTED == 15
    assert "…另外 25 個範圍的細節沒有列出" in printed
    text = summary.read_text(encoding="utf-8")
    assert "有 40 個範圍有變動或狀況，以下只列前 15 個的細節" in text and text.count(" 新增：") == 15

    # 寫回快照：檔案明細只列有改寫的，最多 30 個；提交訊息有每個法源的總結
    message = tmp_path / "message.txt"
    data = tmp_path / "data"
    assert cli.main(["--export", str(data), "--message-file", str(message), "--summary", str(summary)]) == 0
    printed = capsys.readouterr().out
    assert "快照共 42 個檔案" in printed and "這次改寫了 42 個" in printed and "…另外 12 個檔案沒有列出" in printed
    assert (data / "index.json").is_file() and (data / "us-21cfr" / "title.json").is_file()

    title.revise("10.1", "Revised.")
    for number in range(2, 31):
        title.revise(f"{number * 10}.1", "Revised.")
    assert cli.main(["--source", US]) == 0
    assert cli.main(["--export", str(data), "--message-file", str(message)]) == 0
    text = message.read_text(encoding="utf-8")
    assert text.startswith("data: sync 2026-12-01 — 30 new clause versions\n")
    assert "…and 10 more; the full list is in the run summary." in text
    assert "By source:\n- us-21cfr: 30 changed in 30 parts (10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120, 130, 140, 150, …)" in text


def test_change_entries_say_which_part_they_belong_to_and_link_to_a_page_that_exists(tmp_path: Path, title: FakeTitle):
    title.parts["1"]["sections"]["1.48-1.49"] = ("§§ 1.48-1.49 [Reserved]", "")  # 保留的條文會寫成一段範圍
    title.versions.append(ecfr_version("1.48-1.49", "2016-11-29", "2016-12-31"))
    store, service, http = connect(title, tmp_path / "links.db")
    sync(service)
    data = tmp_path / "data"
    snapshot.export_snapshot(store, data)
    title.revise("211.2", "(211.2) Revised.")
    title.revise("1.48-1.49", "", version_date="2026-11-19")
    title.parts["1"]["sections"]["1.48-1.49"] = ("§§ 1.48-1.49 [Reserved; see 1.50]", "")
    sync(service)
    changes = snapshot.export_snapshot(store, data)["changes"]["changes"]
    by_clause = {entry["clause_id"]: entry for entry in changes}
    assert by_clause["211.2"]["scope"] == "211" and by_clause["1.48-1.49"]["scope"] == "1"
    # 連結的日期是抓取當天（2026-11-20），不是版本日期；起算版本的日期（2016-11-29）早於網站能回查的範圍
    assert by_clause["211.2"]["web_url"] == "https://www.ecfr.gov/on/2026-11-20/title-21/section-211.2"
    # 條號是一段範圍的，沒有自己的頁面：連到所屬的 Part
    assert by_clause["1.48-1.49"]["web_url"] == "https://www.ecfr.gov/on/2026-11-20/title-21/part-1"


def test_listing_and_local_search_default_to_three_parts_not_the_whole_title(site, title: FakeTitle):
    store, service, http = site
    sync(service)
    listed = service.list_clauses(US)
    assert listed["status"] == "ok" and listed["scope"] == ["11", "210", "211"] and listed["total"] == 33
    found = service.search_clauses("requirement", source_id=US)
    assert found["sources_searched"][0]["searched_scope"] == ["Part 11", "Part 210", "Part 211"]
    # 指定 Part 就看那個 Part
    assert service.list_clauses(US, "1301")["total"] == 5


def test_the_fake_clock_fixture_is_in_use(clock: list[datetime]):
    assert clock[0].year == 2026
