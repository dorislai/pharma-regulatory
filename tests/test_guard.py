"""入庫前把關的測試：來源給的資料不對勁時，不寫入、既有資料不動、照實標成「可疑，需要人工確認」。

全部不連網路。21 CFR 用 Part 11 的官方真實樣本（10 條）當底，再把回應改壞；
改壞的內容都是測試用的虛構資料。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from conftest import (
    ACT,
    ACT_ARTICLES,
    OTHER_LAW,
    US,
    FakeHttp,
    add_ecfr_part,
    add_tw_act,
    all_sources,
    ecfr_version,
    ecfr_versions,
    fixture_bytes,
    run_day,
    synced,
    tw_bulk_zip,
    tw_law,
    tw_page,
)
from pharma_reg_mcp import guard, snapshot
from pharma_reg_mcp.guard import SUSPICIOUS_MARK
from pharma_reg_mcp.service import RegulationService
from pharma_reg_mcp.store import Store

pytestmark = pytest.mark.usefixtures("small_scope", "clock")

PART_11 = fixture_bytes("ecfr_part_11.xml")


def without_sections(xml: bytes, *sections: str) -> bytes:
    """從整個 Part 的 XML 裡拿掉幾條（模擬全文被截掉）。"""
    pattern = "|".join(re.escape(section) for section in sections)
    return re.sub(rf'<DIV8 N="(?:{pattern})".*?</DIV8>\s*'.encode(), b"", xml, flags=re.S)


def with_empty_body(xml: bytes, section: str) -> bytes:
    """讓某一條只剩標題、沒有內文。"""
    return re.sub(rf'(<DIV8 N="{re.escape(section)}"[^>]*>\s*<HEAD>.*?</HEAD>).*?</DIV8>'.encode(),
                  rb"\1</DIV8>", xml, flags=re.S)


# ══ 規則與門檻 ══════════════════════════════════════════════════


def clauses(count: int, text: str = "Text.") -> dict[str, str]:
    return {f"1.{number}": text for number in range(1, count + 1)}


def incoming(count: int, text: str = "Text.", changed: int = 0) -> dict[str, tuple[str, str]]:
    return {
        f"1.{number}": ("Heading.", "Revised." if number <= changed else text)
        for number in range(1, count + 1)
    }


def test_thresholds_are_named_constants_with_their_reasons_written_down():
    assert (guard.MAX_REMOVED_SHARE, guard.MIN_REMOVED_TO_FLAG) == (0.20, 2)
    assert (guard.MAX_CHANGED_SHARE, guard.MIN_CHANGED_TO_FLAG) == (0.50, 5)
    source = Path(guard.__file__).read_text(encoding="utf-8")
    for name in ("MAX_REMOVED_SHARE", "MIN_REMOVED_TO_FLAG", "MAX_CHANGED_SHARE", "MIN_CHANGED_TO_FLAG"):
        before = source[: source.index(f"\n{name} = ")].rstrip().splitlines()
        assert before[-1].startswith("#") and before[-2].startswith("#"), name  # 每個門檻上面都有說明理由的註解


def test_an_ordinary_revision_passes():
    assert guard.review(None, incoming(10)) == []  # 第一次收錄
    assert guard.review(clauses(10), incoming(10)) == []  # 完全沒變
    assert guard.review(clauses(10), incoming(11, changed=2)) == []  # 改兩條、多一條
    assert guard.review(clauses(10), incoming(10), declared=set(clauses(10))) == []


def test_nothing_parsed_is_suspicious():
    assert guard.review(None, {}) == ["來源回傳的內容解析後沒有任何條文"]
    assert guard.review(clauses(10), {}) == ["來源回傳的內容解析後沒有任何條文（上一次有 10 條）"]


def test_a_clause_that_loses_its_text_is_suspicious_unless_it_is_marked_reserved():
    data = incoming(3)
    data["1.2"] = ("§ 1.2 Scope.", "  \n ")
    assert guard.review(clauses(3), data) == ["有 1 條上一次有內文、這次變成空的（1.2）"]  # 一條就擋
    data["1.2"] = ("§ 1.2 [Reserved]", "")
    assert guard.review({"1.1": "Text.", "1.3": "Text."}, data) == []
    assert guard.review(clauses(3), data) == []  # 官方把它改成保留：標題寫明了，不算


def test_a_few_heading_only_clauses_are_normal_but_many_at_once_are_suspicious():
    """官方的全文裡本來就有「只有標題」的條文（Part 520 有 9.7%）；一次超過四分之一才擋。"""
    assert (guard.MAX_EMPTY_SHARE, guard.MIN_EMPTY_TO_FLAG) == (0.25, 2)
    data = incoming(40)
    for number in (5, 6, 7, 8):  # 40 條裡 4 條只有標題：10%
        data[f"1.{number}"] = (f"§ 1.{number} Some oral dosage forms.", "")
    assert guard.review(None, data) == []
    for number in range(9, 16):  # 再加 7 條：11 條，27.5%
        data[f"1.{number}"] = (f"§ 1.{number} Some oral dosage forms.", "")
    assert guard.review(None, data) == [
        "這次的 40 條裡有 11 條只有標題、沒有內文（28%，門檻 25%：1.5、1.6、1.7、1.8、1.9、1.10、1.11、1.12 …等共 11 條）"
    ]
    # 很小的範圍：只有一條是空的不擋（比例沒有意義），兩條都空就擋
    assert guard.review(None, {"1.1": ("Heading.", ""), "1.2": ("Heading.", "Text."), "1.3": ("Heading.", "Text.")}) == []
    assert len(guard.review(None, {"1.1": ("Heading.", ""), "1.2": ("Heading.", "")})) == 1


def test_removals_and_revisions_that_the_official_version_record_states_are_not_suspicious():
    """只擋「官方版本紀錄解釋不了」的異常：版本紀錄明講移除的、明講有新版本的，是官方的變動。"""
    # 少了一半，而且版本紀錄逐條記了移除 → 通過；只記了其中一條 → 其餘四條還是擋
    half = incoming(5)
    gone = {f"1.{number}" for number in range(6, 11)}
    assert guard.review(clauses(10), half, removed_officially=gone) == []
    assert guard.review(clauses(10), half, removed_officially={"1.6"}) == [
        "上一次的 10 條裡有 4 條不見了，而且來源的版本紀錄沒有說它們被移除（40%，門檻 20%：1.7、1.8、1.9、1.10）"
    ]
    # 整個範圍被官方清空（例如整個 Part 改成保留）：每一條都有移除紀錄 → 通過；少記一條 → 擋
    assert guard.review(clauses(10), {}, removed_officially=set(clauses(10))) == []
    assert guard.review(clauses(10), {}, removed_officially=set(clauses(9))) == [
        "來源回傳的內容解析後沒有任何條文（上一次有 10 條）"
    ]
    # 每一條都改了，而且版本紀錄說每一條都有新版本 → 通過；版本紀錄只說了兩條 → 其餘八條擋
    revised = incoming(10, changed=10)
    assert guard.review(clauses(10), revised, revised_officially=set(clauses(10))) == []
    assert guard.review(clauses(10), revised, revised_officially={"1.1", "1.2"}) == [
        "兩次都有的 10 條裡，有 8 條的內文同時不一樣，而且來源的版本紀錄沒有說它們有新版本（80%，門檻 50%）"
    ]
    # 沒有版本紀錄可以對照的來源（台灣法規）：照舊，不見的、不一樣的全部都算
    assert guard.review(clauses(10), half) == ["上一次的 10 條裡有 5 條不見了（50%，門檻 20%：1.6、1.7、1.8、1.9、1.10）"]


def numbered(count: int) -> set[str]:
    return {f"1.{number}" for number in range(1, count + 1)}


def test_the_whole_title_is_held_back_when_its_version_record_looks_wrong():
    """整個 Title 的檢查：版本紀錄是空的、少掉一大片、或一半以上同時換了版本日期，就整個 Title 都不寫入。"""
    everything = numbered(8000)
    assert guard.review_title(set(), everything, set(), set()) == []            # 第一次收錄
    assert guard.review_title(everything, everything, set(), set()) == []       # 沒有變
    assert guard.review_title(set(), set(), set(), set()) == ["來源的版本紀錄裡沒有任何現行條文"]
    assert guard.review_title(everything, set(), set(), set()) == ["來源的版本紀錄裡沒有任何現行條文（上一次有 8,000 條）"]
    # 少了一大半，版本紀錄又沒有說移除
    [reason] = guard.review_title(everything, numbered(3000), set(), set())
    assert reason.startswith("上一次的 8,000 條裡有 5,000 條不在這次的版本紀錄裡，版本紀錄也沒有說它們被移除（62%，門檻 2%：")
    # 一整個 Part（300 條）被官方移除，版本紀錄逐條記了 → 不擋，其他 Part 照常
    removed = everything - numbered(7700)
    assert guard.review_title(everything, numbered(7700), removed, set()) == []
    # 沒有交代的消失：19 條以內（不到 20 條）不擋，交給各個 Part 自己的檢查；超過 2% 才擋
    assert guard.review_title(everything, numbered(7981), set(), set()) == []
    assert guard.review_title(everything, numbered(7900), set(), set()) == []   # 100 條 = 1.25%
    assert len(guard.review_title(everything, numbered(7800), set(), set())) == 1  # 200 條 = 2.5%
    # 一半以上同時換了版本日期
    assert guard.review_title(everything, everything, set(), numbered(3999)) == []
    assert guard.review_title(everything, everything, set(), numbered(4001)) == [
        "上一次的 8,000 條裡有 4,001 條同時換了版本日期（50%，門檻 50%）"
    ]
    assert (guard.TITLE_MIN_UNEXPLAINED_GONE, guard.TITLE_MAX_UNEXPLAINED_GONE_SHARE) == (20, 0.02)
    assert (guard.TITLE_MIN_REDATED, guard.TITLE_MAX_REDATED_SHARE) == (100, 0.50)


def test_a_whole_title_download_that_is_far_shorter_than_the_version_record_is_held_back():
    assert guard.TITLE_MIN_TEXT_SHARE == 0.80
    assert guard.review_title_text(8437, 8437) == []
    assert guard.review_title_text(8437, 6800) == []  # 80.6%
    assert guard.review_title_text(8437, 4000) == [
        "下載到的全文裡只有 4,000 條，版本紀錄列為現行有效的有 8,437 條（不到 80%）"
    ]


def test_a_clause_the_source_lists_as_current_but_is_missing_from_the_text_is_always_suspicious():
    """21 CFR 的版本紀錄說現行有效、全文裡卻沒有：只少一條也擋（這是最明確的「內容不完整」）。"""
    reasons = guard.review(clauses(60), incoming(59), declared=set(clauses(60)))
    assert reasons == ["來源的版本紀錄列為現行有效的 1 條，在下載到的全文裡找不到（1.60）"]


def test_losing_a_fifth_of_the_clauses_is_suspicious():
    assert guard.review(clauses(10), incoming(9)) == []  # 少 1 條（10%）
    assert guard.review(clauses(11), incoming(9)) == []  # 少 2 條，但只有 18%
    [reason] = guard.review(clauses(10), incoming(8))  # 少 2 條，剛好兩成
    assert "上一次的 10 條裡有 2 條不見了（20%，門檻 20%：1.9、1.10）" == reason
    assert guard.review(clauses(3), incoming(2)) == []  # 條文很少時，只少一條不算（否則正常的移除也會被擋）
    assert len(guard.review(clauses(3), incoming(1))) == 1


def test_more_than_half_the_clauses_changing_at_once_is_suspicious():
    assert guard.review(clauses(10), incoming(10, changed=5)) == []  # 剛好一半，不算
    [reason] = guard.review(clauses(10), incoming(10, changed=6))
    assert reason == "兩次都有的 10 條裡，有 6 條的內文同時不一樣（60%，門檻 50%）"
    assert guard.review(clauses(4), incoming(4, changed=4)) == []  # 不到 5 條不算：條文很少時比例沒有意義
    assert guard.review(clauses(60), incoming(60, changed=16)) == []  # 27%，官方紀錄裡真的發生過的規模


def test_several_problems_are_all_reported():
    data = incoming(4)
    data["1.1"] = ("Heading.", "")
    reasons = guard.review(clauses(10), data)
    assert len(reasons) == 2 and "這次變成空的" in reasons[0] and "不見了" in reasons[1]


# ══ 21 CFR：壞資料不會被當成改版存進去 ══════════════════════════


def part_11(tmp_path: Path) -> tuple[Store, RegulationService, FakeHttp]:
    """已經同步過 Part 11 的資料庫；接著讓版本紀錄顯示 11.1 有新版本，下一次同步就會重新下載全文。"""
    http = FakeHttp()
    add_ecfr_part(http, "11")
    store = Store(tmp_path / "part-11.db")
    service = RegulationService(store, http)  # type: ignore[arg-type]
    assert service.sync_source(US, "11")["status"] == "ok"
    versions = json.loads(fixture_bytes("ecfr_versions_part_11.json"))["content_versions"]
    http.add("versions/title-21.json?part=11&", ecfr_versions([*versions, ecfr_version("11.1", "2026-11-19")]))
    return store, service, http


@pytest.mark.parametrize(
    ("situation", "full_text", "expected_reason"),
    [
        ("解析後沒有任何條文", re.sub(rb"<DIV8.*?</DIV8>\s*", b"", PART_11, flags=re.S),
         "來源回傳的內容解析後沒有任何條文（上一次有 10 條）"),
        ("全文被截掉一半", without_sections(PART_11, "11.1", "11.2", "11.3", "11.10", "11.30"),
         "來源的版本紀錄列為現行有效的 5 條，在下載到的全文裡找不到（11.1、11.2、11.3、11.10、11.30）"),
        ("只少了一條", without_sections(PART_11, "11.300"),
         "來源的版本紀錄列為現行有效的 1 條，在下載到的全文裡找不到（11.300）"),
        ("某一條的內文變成空的", with_empty_body(PART_11, "11.10"), "有 1 條上一次有內文、這次變成空的（11.10）"),
        # 版本紀錄只說 11.1 有新版本；其餘 9 條的內文也變了，這是版本紀錄解釋不了的
        ("每一條的內文同時都變了", PART_11.replace(b" the ", b" THE "),
         "兩次都有的 10 條裡，有 9 條的內文同時不一樣，而且來源的版本紀錄沒有說它們有新版本（90%，門檻 50%）"),
    ],
)
def test_bad_ecfr_data_is_held_back_and_nothing_is_written(
    tmp_path: Path, situation: str, full_text: bytes, expected_reason: str
):
    store, service, http = part_11(tmp_path)
    before = store.all_versions()
    http.add("title-21.xml?part=11", full_text)

    result = service.sync_source(US, "11")
    assert result["status"] == "suspicious", situation
    scope = result["results"][0]["scopes"][0]
    assert scope["status"] == "suspicious" and expected_reason in scope["reasons"]
    assert scope["message"].startswith(f"{SUSPICIOUS_MARK}：21 CFR Part 11 這次抓到的資料沒有寫入。")
    assert "需要人工確認" in result["message"] and "--accept-suspicious" in result["message"]

    assert store.all_versions() == before  # 一筆都沒有多，既有的也沒有被動到
    check = store.last_check(US)
    assert check["ok"] == 0 and check["detail"].startswith(SUSPICIOUS_MARK) and expected_reason in check["detail"]

    # 換一個新的執行來查：目錄與條文都還是原本那一份，並且明講無法確認是否最新
    later = RegulationService(store, http)  # type: ignore[arg-type]
    listed = later.list_clauses(US, "11")
    assert listed["status"] == "unverified" and listed["total"] == 10
    assert any(SUSPICIOUS_MARK in warning for warning in listed["warnings"])
    assert len(store.get_version(US, "11.10")["content"]) > 2000


@pytest.mark.parametrize("payload", [b"<html><body>Service unavailable</body></html>", b"", b"{}"])
def test_an_error_page_or_empty_body_counts_as_unreachable(tmp_path: Path, payload: bytes):
    """錯誤頁、空內容根本不是法規：照「連不上來源」處理，同樣什麼都不寫。（這是原本就有的行為。）"""
    store, service, http = part_11(tmp_path)
    before = store.all_versions()
    http.add("title-21.xml?part=11", payload)
    result = service.sync_source(US, "11")
    assert result["status"] == "source_unavailable"
    assert store.all_versions() == before and store.last_check(US)["ok"] == 0
    assert not store.last_check(US)["detail"].startswith(SUSPICIOUS_MARK)

    http.add("versions/title-21.json?part=11&", b"<html>oops</html>")  # 版本清單也一樣
    assert service.sync_source(US, "11")["status"] == "source_unavailable"
    assert store.all_versions() == before


def test_an_empty_version_record_is_suspicious_only_when_we_had_clauses_before(tmp_path: Path):
    store, service, http = part_11(tmp_path)
    http.add("versions/title-21.json?part=11&", ecfr_versions([]))
    result = service.sync_source(US, "11")
    assert result["status"] == "suspicious"
    assert "但上一次這個 Part 有 10 條" in result["results"][0]["scopes"][0]["reasons"][0]

    http.add("versions/title-21.json?part=999&", ecfr_versions([]))  # 從來沒收過的 Part：照舊回「查不到」
    assert service.sync_source(US, "999")["results"][0]["scopes"][0]["status"] == "not_found"


def test_a_person_can_accept_flagged_data_after_checking_it(tmp_path: Path):
    store, service, http = part_11(tmp_path)
    before = len(store.all_versions())
    http.add("title-21.xml?part=11", PART_11.replace(b" the ", b" THE "))
    assert service.sync_source(US, "11")["status"] == "suspicious"

    confirmed = RegulationService(store, http, accept_suspicious=True)  # type: ignore[arg-type]
    result = confirmed.sync_source(US, "11")
    assert result["status"] == "ok"
    scope = result["results"][0]["scopes"][0]
    assert len(scope["changed"]) == 10 and "已由人工確認後收錄" in scope["message"]
    assert scope["accepted_concerns"] == [
        "兩次都有的 10 條裡，有 9 條的內文同時不一樣，而且來源的版本紀錄沒有說它們有新版本（90%，門檻 50%）"
    ]
    assert len(store.all_versions()) > before and store.last_check(US)["ok"] == 1
    latest = store.get_version(US, "11.10")
    assert " THE " in latest["content"]
    # 原本的內容照樣留著：11.10 的版本日期沒有變，所以同一個日期下現在有兩份內容
    assert store.count_contents(US, "11.10", latest["version_date"]) == 2
    assert any(row["clause_id"] == "11.10" and " THE " not in row["content"] for row in store.all_versions())


def test_the_mcp_tool_cannot_accept_flagged_data():
    """放行可疑資料只能由人在命令列做：MCP 工具沒有這個參數，模型無法自己放行。"""
    import asyncio

    from pharma_reg_mcp import server

    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    assert "accept" not in json.dumps(tools["sync_source"].inputSchema).lower()


def test_an_ordinary_amendment_still_goes_through(tmp_path: Path):
    store, service, http = part_11(tmp_path)
    http.add("title-21.xml?part=11", PART_11.replace(b"Each electronic signature shall", b"Every electronic signature shall"))
    result = service.sync_source(US, "11")
    assert result["status"] == "ok"
    scope = result["results"][0]["scopes"][0]
    assert {change["clause_id"] for change in scope["changed"]} <= {"11.1", "11.100"} and scope["removed"] == []
    assert "Every electronic signature" in store.get_version(US, "11.100")["content"]


# ══ 台灣法規 ════════════════════════════════════════════════════

SIX = [("C", "", "   第 一 章 總則")] + [("A", f"第 {n} 條", f"第 {n} 條的內容。") for n in range(1, 7)]


def taiwan(tmp_path: Path) -> tuple[Store, RegulationService, FakeHttp]:
    """已經收了一部 6 條的法規（2026-03-04 版）。"""
    http = FakeHttp()
    add_tw_act(http, law=tw_law(articles=SIX))
    store = Store(tmp_path / "tw.db")
    service = RegulationService(store, http)  # type: ignore[arg-type]
    assert service.sync_source(ACT)["status"] == "ok"
    return store, service, http


def publish(http: FakeHttp, articles: list[tuple[str, str, str]]) -> None:
    """官網與整包資料都出現 2026-06-01 的新版本。"""
    http.add("LawAll.aspx?pcode=L0030001", tw_page(115, 6, 1))
    http.add("api/Ch/Law/JSON", tw_bulk_zip([OTHER_LAW, tw_law(modified="20260601", articles=articles)]))


def edited(count: int) -> list[tuple[str, str, str]]:
    return [(kind, number, content + "（測試用虛構修正）" if kind == "A" and index <= count else content)
            for index, (kind, number, content) in enumerate(SIX)]


@pytest.mark.parametrize(
    ("situation", "articles", "expected_reason"),
    [
        ("新版本沒有任何條文", SIX[:1], "來源回傳的內容解析後沒有任何條文（上一次有 6 條）"),
        ("新版本只剩一半", SIX[:4], "上一次的 6 條裡有 3 條不見了（50%，門檻 20%：4、5、6）"),
        ("有條文的內文是空的", [*SIX[:6], ("A", "第 6 條", "")], "有 1 條上一次有內文、這次變成空的（6）"),
        ("每一條的內文同時都變了", edited(6), "兩次都有的 6 條裡，有 6 條的內文同時不一樣（100%，門檻 50%）"),
    ],
)
def test_bad_taiwan_data_is_held_back_and_nothing_is_written(
    tmp_path: Path, situation: str, articles: list[tuple[str, str, str]], expected_reason: str
):
    store, service, http = taiwan(tmp_path)
    before = store.all_versions()
    publish(http, articles)

    result = service.sync_source(ACT)
    item = result["results"][0]
    assert result["status"] == item["status"] == "suspicious", situation
    assert item["scopes"][0]["reasons"] == [expected_reason]
    assert item["message"].startswith(f"{SUSPICIOUS_MARK}：藥事法這次抓到的資料沒有寫入。")
    assert store.all_versions() == before and store.version_dates(ACT) == ["2026-03-04"]
    assert store.last_check(ACT)["ok"] == 0 and store.last_check(ACT)["detail"].startswith(SUSPICIOUS_MARK)

    # 查改版的工具也不會把它當成改版；它如實說明資料可疑、無法確認
    updates = service.check_updates(ACT, "2026-05-01")
    assert updates["status"] == "source_unavailable" and "資料可疑，沒有收錄" in updates["message"]
    assert "items" not in updates


def test_an_ordinary_taiwan_amendment_still_goes_through(tmp_path: Path):
    store, service, http = taiwan(tmp_path)
    revised = [*edited(2)[:6], ("A", "第 7 條", "（測試用虛構新增條文）")]  # 改兩條、刪一條（第 6 條）、加一條
    publish(http, revised)
    result = service.sync_source(ACT)
    assert result["status"] == "ok"
    report = result["results"][0]["scopes"][0]
    assert report["added"] == ["7"] and report["removed"] == ["6"]
    assert [change["clause_id"] for change in report["changed"]] == ["1", "2"]
    assert store.version_dates(ACT) == ["2026-06-01", "2026-03-04"]


def test_a_flagged_taiwan_revision_can_be_accepted_by_a_person(tmp_path: Path):
    store, service, http = taiwan(tmp_path)
    publish(http, edited(6))
    assert service.sync_source(ACT)["status"] == "suspicious"
    result = RegulationService(store, http, accept_suspicious=True).sync_source(ACT)  # type: ignore[arg-type]
    assert result["status"] == "ok" and store.version_dates(ACT) == ["2026-06-01", "2026-03-04"]
    assert any("已由人工確認後收錄" in warning for warning in result["results"][0]["warnings"])


def test_the_very_first_fetch_is_checked_too(tmp_path: Path):
    http = FakeHttp()
    add_tw_act(http, law=tw_law(articles=[("C", "", "第 一 章 總則")]))  # 第一次抓就沒有任何條文
    store = Store(tmp_path / "first.db")
    result = RegulationService(store, http).sync_source(ACT)  # type: ignore[arg-type]
    assert result["status"] == "suspicious" and store.all_versions() == []
    assert ACT_ARTICLES  # （正常的樣本有條文；這裡故意給空的）


# ══ status.json、命令列與每日排程 ═══════════════════════════════


def test_status_records_suspicious_separately_from_unreachable(tmp_path: Path):
    store, service, http = synced(tmp_path)
    snapshot.export_snapshot(store, tmp_path / "data")
    before = {p.name: p.read_bytes() for p in (tmp_path / "data").rglob("*.json") if p.name != "status.json"}

    versions = json.loads(fixture_bytes("ecfr_versions_part_11.json"))["content_versions"]
    http.add("versions/title-21.json?part=11&", ecfr_versions([*versions, ecfr_version("11.1", "2026-11-19")]))
    http.add("title-21.xml?part=11", without_sections(PART_11, "11.1", "11.2", "11.3"))
    assert service.sync_source()["status"] == "suspicious"

    report = snapshot.export_snapshot(store, tmp_path / "data")
    status = json.loads((tmp_path / "data" / "status.json").read_text(encoding="utf-8"))["sources"]
    us = status[US]
    assert us["last_check"]["result"] == "suspicious"  # 不是 ok，也不是單純的連不上
    assert us["last_check"]["detail"].startswith(SUSPICIOUS_MARK) and "找不到（11.1、11.2、11.3）" in us["last_check"]["detail"]
    assert us["last_check"]["changed_since_previous_check"] is None
    assert us["last_successful_check"]["result"] == "ok"
    assert us["failing_since"] == us["last_check"] and us["unconfirmed_days"] == 1
    assert status[ACT]["last_check"]["result"] == "ok" and status[ACT]["unconfirmed_days"] == 0
    assert status[ACT]["failing_since"] is None
    assert report["suspicious_sources"] == [US] and report["unreachable_sources"] == []
    # 條文檔一個位元組都沒有變
    assert {p.name: p.read_bytes() for p in (tmp_path / "data").rglob("*.json") if p.name != "status.json"} == before
    # 變更清單不會把它寫成「沒有變更」
    assert report["changes"]["verdict"] == "unconfirmed" and "沒有變更：" not in report["changes"]["summary"]
    assert report["changes"]["summary"].startswith("無法確認：21 CFR 這次沒有成功向來源確認")

    # 來回一次仍然一樣
    restored = Store(tmp_path / "restored.db")
    snapshot.import_snapshot(restored, tmp_path / "data")
    assert restored.last_check(US)["detail"] == store.last_check(US)["detail"]
    snapshot.export_snapshot(restored, tmp_path / "again")
    assert (tmp_path / "again" / "status.json").read_bytes() == (tmp_path / "data" / "status.json").read_bytes()


def test_the_daily_job_fails_without_committing_when_data_is_flagged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: list[datetime], capsys: pytest.CaptureFixture[str]
):
    http = FakeHttp()
    all_sources(http)
    data = tmp_path / "data"
    assert run_day(tmp_path, monkeypatch, clock, 1, http)[0] == [0, 0]
    committed = {p: p.read_bytes() for p in data.rglob("*.json")}

    # 第 2 天：Part 11 的全文被截掉一半
    versions = json.loads(fixture_bytes("ecfr_versions_part_11.json"))["content_versions"]
    http.add("versions/title-21.json?part=11&", ecfr_versions([*versions, ecfr_version("11.1", "2026-11-19")]))
    http.add("title-21.xml?part=11", without_sections(PART_11, "11.1", "11.2", "11.3", "11.10", "11.30"))
    codes, message, summary = run_day(tmp_path, monkeypatch, clock, 2, http)
    assert codes == [0, 4]  # 同步那一步以 4 結束（就算加了 --tolerate-unavailable），後面的寫回與提交都不會做
    assert message == "" and not (tmp_path / "changes.json").exists()
    assert {p: p.read_bytes() for p in data.rglob("*.json")} == committed  # 專案裡的資料完全沒有變
    assert "🛑 資料可疑，沒有寫入，需要人工確認" in summary and "這次執行以失敗結束" in summary
    assert "在下載到的全文裡找不到（11.1、11.2、11.3、11.10、11.30）" in summary
    result = json.loads((tmp_path / "sync-result.json").read_text(encoding="utf-8"))
    assert result["status"] == "suspicious"  # 同步結果另外存了一份，給通知那一步用

    # 第 3 天：有人對照過官方網站，確認屬實，手動執行並勾選收錄
    codes, message, summary = run_day(tmp_path, monkeypatch, clock, 3, http, sync_options=("--accept-suspicious",))
    assert codes == [0, 0, 0] and message.startswith("data: sync 2026-12-03 — ")
    assert "已由人工確認後收錄" in summary
    status = json.loads((data / "status.json").read_text(encoding="utf-8"))["sources"][US]
    assert status["last_check"]["result"] == "ok" and status["unconfirmed_days"] == 0
    capsys.readouterr()
