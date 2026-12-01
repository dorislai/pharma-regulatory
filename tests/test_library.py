"""法規庫的測試：整批同步、條文目錄、本機搜尋、引述核對、比對程序。

21 CFR 的樣本是 Part 210 與 Part 11 的官方真實回應（條文與版本紀錄）。
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
from pathlib import Path

import pytest

import pharma_reg_mcp.library as library_module
from conftest import (
    FakeHttp,
    add_ecfr_211_52,
    add_ecfr_part,
    add_tw_act,
    add_tw_gmp,
    ecfr_titles,
    ecfr_version,
    ecfr_versions,
    fixture_bytes,
)
from pharma_reg_mcp import cli, registry, server
from pharma_reg_mcp.http import SourceUnavailable
from pharma_reg_mcp.service import RegulationService
from pharma_reg_mcp.store import Store

US = "us-21cfr"
ACT = "tw-pharmaceutical-affairs-act"
GMP = "tw-drug-gmp-regulations"
DOWN = SourceUnavailable("連線失敗（ConnectTimeout）：https://example.test")

UNIQUE_SIGNATURE = (
    "Each electronic signature shall be unique to one individual and shall not be reused by, "
    "or reassigned to, anyone else."
)


@pytest.fixture
def small_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """測試時把 21 CFR 的預設同步範圍縮成 Part 210 與 Part 11（有真實樣本的兩個）。"""
    source = registry.SOURCES[US]
    monkeypatch.setitem(registry.SOURCES, US, dataclasses.replace(source, sync_scopes=("210", "11")))


def full_text_downloads(http: FakeHttp) -> int:
    return sum("/full/" in url for url in http.calls)


# ══ sync_source：整批同步 ═══════════════════════════════════════


def test_sync_stores_every_clause_of_a_part_with_its_version(
    service: RegulationService, http: FakeHttp, store: Store
):
    add_ecfr_part(http, "210")
    result = service.sync_source(US, scope="210")
    assert result["status"] == "ok"
    report = result["results"][0]["scopes"][0]
    assert report["clauses_total"] == 3
    assert report["added"] == ["210.1", "210.2", "210.3"]
    assert report["changed"] == [] and report["removed"] == []
    assert report["downloaded_full_text"] is True
    assert report["source_url"].endswith("/full/2026-11-20/title-21.xml?part=210")
    assert "新增 3 條" in result["message"]

    # 每一條都有版本日期、來源網址、擷取時間、內容指紋
    row = store.get_version(US, "210.1")
    assert row["version_date"] == "2025-12-18"  # 依官方版本紀錄，210.1 最近一次異動
    assert row["citation"] == "21 CFR 210.1"
    assert row["source_url"].endswith("title-21.xml?part=210")
    assert row["fetched_at"] and row["checksum"].startswith("sha256:")
    assert store.get_version(US, "210.3")["version_date"] == "2016-11-29"
    assert store.count_versions(US) == 3  # 附屬紀錄不算條文

    # 整個同步只用了 4 次請求：狀態、版本紀錄、整個 Part 的全文、版本紀錄起算日
    assert full_text_downloads(http) == 1
    assert len(http.calls) == 4
    assert store.last_check(US)["ok"] == 1 and "整批同步" in store.last_check(US)["detail"]


def test_syncing_again_downloads_nothing_and_reports_no_change(
    service: RegulationService, http: FakeHttp, store: Store
):
    add_ecfr_part(http, "210")
    service.sync_source(US, scope="210")
    result = service.sync_source(US, scope="210")
    report = result["results"][0]["scopes"][0]
    assert result["status"] == "ok"
    assert report["added"] == [] and report["changed"] == [] and report["unchanged"] == 3
    assert report["downloaded_full_text"] is False
    assert "沒有新增或變更" in result["message"]
    assert full_text_downloads(http) == 1  # 沒有重新下載全文
    assert store.count_versions(US) == 3
    assert store.count_checks(US) == 2  # 但每一次檢查都留有紀錄


def test_sync_reports_changed_and_removed_clauses_and_keeps_the_old_version(
    service: RegulationService, http: FakeHttp, store: Store
):
    add_ecfr_part(http, "210")
    service.sync_source(US, scope="210")
    old_text = store.get_version(US, "210.1")["content"]

    # ↓ 模擬來源改版（以下修訂內容是測試用的虛構資料）：210.1 有新版本，210.2 被移除
    import json

    versions = json.loads(fixture_bytes("ecfr_versions_part_210.json"))["content_versions"]
    versions.append(ecfr_version("210.1", "2026-11-19"))
    versions.append(ecfr_version("210.2", "2026-11-19", removed=True))
    xml = fixture_bytes("ecfr_part_210.xml").replace(b"minimum current good", b"minimum CURRENT good")
    xml = re.sub(rb'<DIV8 N="210\.2".*?</DIV8>\s*', b"", xml, flags=re.S)
    http.add("versions/title-21.json?part=210&", ecfr_versions(versions))
    http.add("title-21.xml?part=210", xml)

    report = service.sync_source(US, scope="210")["results"][0]["scopes"][0]
    assert report["changed"] == [
        {"clause_id": "210.1", "previous_version_date": "2025-12-18", "version_date": "2026-11-19"}
    ]
    assert report["removed"] == ["210.2"]
    assert report["added"] == [] and report["unchanged"] == 1 and report["clauses_total"] == 2

    # 只新增、不覆蓋：新舊版本並存，舊版仍可依日期取回
    assert "minimum CURRENT good" in store.get_version(US, "210.1")["content"]
    assert store.get_version(US, "210.1", as_of="2026-01-01")["content"] == old_text
    assert store.get_version(US, "210.2") is not None  # 被移除的條文，過去的版本仍留在資料庫
    assert [c["clause_id"] for c in service.list_clauses(US, "210")["clauses"]] == ["210.1", "210.3"]


def test_sync_when_the_source_is_down_changes_nothing_and_says_so(
    service: RegulationService, http: FakeHttp, store: Store
):
    add_ecfr_part(http, "210")
    service.sync_source(US, scope="210")
    http.add("ecfr.gov", DOWN)
    result = service.sync_source(US, scope="210")
    assert result["status"] == "source_unavailable"
    assert "無法確認是否最新" in result["results"][0]["message"]
    assert "本機資料沒有變動" in result["results"][0]["message"]
    assert store.count_versions(US) == 3
    assert store.last_check(US)["ok"] == 0


def test_sync_reports_partial_when_one_part_fails(
    service: RegulationService, http: FakeHttp, small_scope: None
):
    add_ecfr_part(http, "210")
    add_ecfr_part(http, "11")
    http.add("title-21.xml?part=11", DOWN)  # Part 11 的全文抓不到
    result = service.sync_source(US)
    assert result["status"] == "partial"
    scopes = {s["scope"]: s["status"] for s in result["results"][0]["scopes"]}
    assert scopes == {"210": "ok", "11": "source_unavailable"}
    assert US in result["message"] and "無法確認是否最新" in result["message"]


def test_sync_everything_covers_all_registered_sources(
    service: RegulationService, http: FakeHttp, store: Store, small_scope: None
):
    add_ecfr_part(http, "210")
    add_ecfr_part(http, "11")
    add_tw_act(http)
    add_tw_gmp(http)
    result = service.sync_source()
    assert result["status"] == "ok"
    assert [r["source_id"] for r in result["results"]] == [US, ACT, GMP]
    act = result["results"][1]
    assert act["scopes"][0]["added"] == ["4", "5", "6-1", "61"]
    assert "首次收錄" in act["message"]
    assert store.count_versions(US) == 13 and store.count_versions(ACT) == 4
    assert "新增 19 條" in result["message"]  # 13 + 4 + 2

    again = service.sync_source()
    assert again["status"] == "ok" and "沒有新增或變更" in again["message"]


# ══ list_clauses：條文目錄 ══════════════════════════════════════


def test_list_clauses_gives_the_complete_table_of_contents(
    service: RegulationService, http: FakeHttp
):
    add_ecfr_part(http, "11")
    result = service.list_clauses(US, scope="11")
    assert result["status"] == "ok"
    assert result["total"] == 10
    assert [c["clause_id"] for c in result["clauses"]] == [
        "11.1", "11.2", "11.3", "11.10", "11.30", "11.50", "11.70", "11.100", "11.200", "11.300",
    ]
    by_id = {c["clause_id"]: c for c in result["clauses"]}
    # 版本紀錄的起算版本：日期只代表自那時起沒變
    assert by_id["11.10"]["version_date"] == "2016-12-29"
    assert by_id["11.10"]["version_is_record_baseline"] is True
    assert by_id["11.10"]["amendment_history_note"] is None
    assert by_id["11.10"]["group"] == "Part 11 > Subpart B—Electronic Records"
    assert by_id["11.10"]["heading"] == "§ 11.10 Controls for closed systems."
    # 後來有異動的條文
    assert by_id["11.100"]["version_date"] == "2023-03-02"
    assert by_id["11.100"]["version_is_record_baseline"] is False
    assert by_id["11.100"]["amendment_history_note"].endswith("as amended at 88 FR 13018, Mar. 2, 2023]")
    # Part 開頭的來源註記：適用於沒有自己沿革註記的條文
    assert result["parts"] == [{
        "scope": "11",
        "heading": "PART 11—ELECTRONIC RECORDS; ELECTRONIC SIGNATURES",
        "source_note": "Source:62 FR 13464, Mar. 20, 1997, unless otherwise noted.",
        "authority_note": "Authority:21 U.S.C. 321-393; 42 U.S.C. 262.",
        "clauses": 10,
    }]
    assert result["freshness"]["confirmed"] is True
    assert result["provenance"]["as_of"] == "2026-11-20"
    assert "不代表當天有修訂" in result["field_notes"]


def test_list_clauses_without_scope_lists_the_default_parts(
    service: RegulationService, http: FakeHttp, small_scope: None
):
    add_ecfr_part(http, "210")
    add_ecfr_part(http, "11")
    result = service.list_clauses(US)
    assert result["status"] == "ok"
    assert result["total"] == 13
    assert [p["scope"] for p in result["parts"]] == ["210", "11"]
    assert result["clauses"][0]["group"] == "Part 210"  # 這個 Part 不分 Subpart


def test_list_clauses_reuses_a_recent_check_instead_of_asking_again(
    service: RegulationService, http: FakeHttp
):
    add_ecfr_part(http, "11")
    first = service.list_clauses(US, scope="11")
    calls = len(http.calls)
    second = service.list_clauses(US, scope="11")
    assert len(http.calls) == calls  # 幾分鐘內確認過，不重複連線
    assert second["status"] == "ok"
    assert second["freshness"]["checked_at"] == first["freshness"]["checked_at"]


def test_list_clauses_for_a_part_that_does_not_exist_is_not_found(
    service: RegulationService, http: FakeHttp
):
    http.add("titles.json", ecfr_titles())
    http.add("versions/title-21.json", ecfr_versions([]))
    result = service.list_clauses(US, scope="9999")
    assert result["status"] == "not_found"
    assert "沒有 Part 9999" in result["message"]
    assert "clauses" not in result


def test_list_clauses_when_the_source_is_down(
    service: RegulationService, http: FakeHttp, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(library_module, "ECFR_RECHECK_AFTER_SECONDS", 0)  # 每次都要重新確認
    http.add("ecfr.gov", DOWN)
    empty = service.list_clauses(US, scope="11")
    assert empty["status"] == "source_unavailable"
    assert "clauses" not in empty

    add_ecfr_part(http, "11")
    service.list_clauses(US, scope="11")
    http.add("ecfr.gov", DOWN)
    stale = service.list_clauses(US, scope="11")
    assert stale["status"] == "unverified"
    assert stale["total"] == 10
    assert stale["freshness"]["confirmed"] is False
    assert any("無法確認是否最新" in w for w in stale["warnings"])


def test_list_clauses_for_a_taiwan_law_shows_how_each_article_begins(
    service: RegulationService, http: FakeHttp
):
    add_tw_act(http)
    result = service.list_clauses(ACT)
    assert result["status"] == "ok"
    assert result["total"] == 4
    assert [c["clause_id"] for c in result["clauses"]] == ["4", "5", "6-1", "61"]
    first = result["clauses"][0]
    assert first["citation"] == "藥事法 第 4 條"
    assert first["opening"] == "本法所稱藥物，係指藥品及醫療器材。"
    assert first["heading"] == "第 一 章 總則"
    assert first["version_date"] == "2026-03-04"
    assert "不代表每一條都在那天修正" in result["field_notes"]


# ══ search_clauses：已同步的範圍查本機資料庫 ════════════════════


def test_search_within_a_synced_part_uses_the_local_database(
    service: RegulationService, http: FakeHttp
):
    add_ecfr_part(http, "11")
    result = service.search_clauses("reused reassigned", source_id=US, scope="11")
    assert result["status"] == "ok"
    searched = result["sources_searched"][0]
    assert searched["search_mode"] == "local_database"
    assert searched["searched_scope"] == ["Part 11"]
    assert "本機資料庫" in searched["message"]
    assert not any("search/v1" in url for url in http.calls)  # 沒有用到線上搜尋
    assert [r["clause_id"] for r in result["results"]] == ["11.100"]  # 兩個關鍵字都要出現
    hit = result["results"][0]
    assert hit["citation"] == "21 CFR 11.100"
    assert hit["context"] == "Part 11: PART 11—ELECTRONIC RECORDS; ELECTRONIC SIGNATURES"
    assert "shall not be reused by, or reassigned to" in hit["excerpt"]
    assert hit["version_date"] == "2023-03-02"
    assert hit["web_url"] == "https://www.ecfr.gov/on/2026-11-20/title-21/section-11.100"

    nothing = service.search_clauses("zzqx-no-such-term", source_id=US, scope="11")
    assert nothing["results"] == [] and "沒有找到" in nothing["message"]


def test_search_ranks_by_how_often_the_keywords_appear(service: RegulationService, http: FakeHttp):
    add_ecfr_part(http, "11")
    result = service.search_clauses("electronic signatures", source_id=US, scope="11", limit=3)
    assert len(result["results"]) == 3
    assert result["sources_searched"][0]["matched"] >= 3


def test_search_matches_headings_too_and_ignores_case(service: RegulationService, http: FakeHttp):
    add_ecfr_part(http, "11")
    result = service.search_clauses("SIGNATURE/RECORD", source_id=US, scope="11")
    assert [r["clause_id"] for r in result["results"]] == ["11.70"]


# ══ verify_quote：引述核對 ══════════════════════════════════════


def test_verify_quote_passes_only_for_text_that_appears_verbatim(
    service: RegulationService, http: FakeHttp
):
    add_ecfr_part(http, "11")
    result = service.verify_quote(US, "11.100", UNIQUE_SIGNATURE)
    assert result["status"] == "ok"
    assert result["verified"] is True
    assert result["citation"] == "21 CFR 11.100"
    assert result["fragments"] == [{"text": UNIQUE_SIGNATURE, "found": True}]
    assert result["provenance"]["version_date"] == "2023-03-02"
    assert result["provenance"]["checksum"].startswith("sha256:")
    assert result["provenance"]["web_url"].endswith("/section-11.100")
    assert "核對通過" in result["message"]
    assert not any("section=" in url for url in http.calls)  # 直接用資料庫裡的原文，沒有再抓全文


def test_verify_quote_rejects_an_altered_quote_and_shows_where_it_diverges(
    service: RegulationService, http: FakeHttp
):
    add_ecfr_part(http, "11")
    altered = UNIQUE_SIGNATURE.replace("shall not be reused", "must never be reused")
    result = service.verify_quote(US, "11.100", altered)
    assert result["verified"] is False
    fragment = result["fragments"][0]
    assert fragment["found"] is False
    assert fragment["matched_prefix"] == "Each electronic signature shall be unique to one individual and "
    assert "從「must never be reused" in fragment["problem"]
    assert "請不要採用這段引述" in result["message"]


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        (f'"{UNIQUE_SIGNATURE}"', True),                         # 最外層的引號會去掉
        (f"“{UNIQUE_SIGNATURE}”", True),
        (UNIQUE_SIGNATURE.replace(" shall not ", "\n  shall   not "), True),  # 只有空白不同
        (UNIQUE_SIGNATURE.lower(), False),                       # 大小寫不同就不算
        (UNIQUE_SIGNATURE.replace("reused by,", "reused by"), False),         # 少一個逗號也不算
        ("§ 11.100 General requirements.", True),                # 標題也是原文的一部分
    ],
)
def test_verify_quote_normalizes_whitespace_and_nothing_else(
    service: RegulationService, http: FakeHttp, quote: str, expected: bool
):
    add_ecfr_part(http, "11")
    assert service.verify_quote(US, "11.100", quote)["verified"] is expected


def test_verify_quote_checks_each_part_of_an_elided_quote_in_order(
    service: RegulationService, http: FakeHttp
):
    add_ecfr_part(http, "11")
    elided = "Each electronic signature shall be unique to one individual … reassigned to, anyone else."
    result = service.verify_quote(US, "11.100", elided)
    assert result["verified"] is True
    assert [f["text"] for f in result["fragments"]] == [
        "Each electronic signature shall be unique to one individual",
        "reassigned to, anyone else.",
    ]

    reversed_order = "reassigned to, anyone else. ... Each electronic signature shall be unique"
    result = service.verify_quote(US, "11.100", reversed_order)
    assert result["verified"] is False
    assert "順序和引述不同" in result["fragments"][1]["problem"]


def test_verify_quote_does_not_accept_a_corrected_spelling(
    service: RegulationService, http: FakeHttp
):
    """211.52 現行原文寫 accesible：「更正」成 accessible 的引述核對不過；舊版原文才是 accessible。"""
    add_ecfr_211_52(http)
    # 讓「同步整個 Part 211」失敗，核對時就會改走逐條查詢（和 get_clause 相同的路徑）
    http.add("versions/title-21.json?part=211&issue", ecfr_versions([ecfr_version("211.52", "2025-05-27")]))
    http.add("title-21.xml?part=211", DOWN)
    http.add("full/2026-11-20/title-21.xml?part=211&section=211.52", fixture_bytes("ecfr_211_52_current.xml"))
    http.add("full/2025-04-01/title-21.xml?part=211&section=211.52", fixture_bytes("ecfr_211_52_2025-04-01.xml"))
    corrected = "clean toilet facilities easily accessible to working areas"
    assert service.verify_quote(US, "211.52", corrected)["verified"] is False
    assert service.verify_quote(US, "211.52", corrected.replace("accessible", "accesible"))["verified"] is True
    past = service.verify_quote(US, "211.52", corrected, as_of="2025-04-01")
    assert past["verified"] is True
    assert past["provenance"]["version_date"] == "2016-11-29"


def test_verify_quote_cannot_verify_a_clause_that_does_not_exist(
    service: RegulationService, http: FakeHttp
):
    add_ecfr_part(http, "11")
    http.add("section=11.9999", SourceUnavailable("unused"))
    from pharma_reg_mcp.http import NotFound

    http.add("title-21.xml?part=11&section=11.9999", NotFound("No matching content found."))
    http.add("versions/title-21.json?part=11&section=11.9999", ecfr_versions([]))
    result = service.verify_quote(US, "11.9999", "anything at all")
    assert result["status"] == "not_found"
    assert result["verified"] is False
    assert "無法核對" in result["message"]


def test_verify_quote_works_for_taiwan_laws(service: RegulationService, http: FakeHttp):
    add_tw_gmp(http)
    result = service.verify_quote(GMP, "3", "應符合中央衛生主管機關參照國際醫藥品稽查協約組織（PIC/S）其規範所訂定之西藥藥品優良製造規範")
    assert result["verified"] is True
    assert result["citation"] == "藥物優良製造準則 第 3 條"
    assert service.verify_quote(GMP, "3", "應符合 PIC/S GMP")["verified"] is False


def test_verify_quote_flags_a_very_short_quote_and_an_unverified_source(
    service: RegulationService, http: FakeHttp, monkeypatch: pytest.MonkeyPatch
):
    add_ecfr_part(http, "11")
    short = service.verify_quote(US, "11.100", "unique")
    assert short["verified"] is True
    assert any("引述很短" in w for w in short["warnings"])

    monkeypatch.setattr(library_module, "ECFR_RECHECK_AFTER_SECONDS", 0)
    http.add("ecfr.gov", DOWN)
    offline = service.verify_quote(US, "11.100", UNIQUE_SIGNATURE)
    assert offline["verified"] is True  # 和本機存的原文一致
    assert offline["clause_status"] == "unverified"  # 但無法確認本機的是不是最新版
    assert any("無法確認是否最新" in w for w in offline["warnings"])


# ══ 比對程序：MCP prompt、工具與 docs 裡的文字 ════════════════════


def test_the_procedure_in_docs_is_the_same_text_the_server_hands_out():
    packaged = server.comparison_procedure_text()
    docs_copy = Path(__file__).parent.parent / "docs" / "comparison-procedure.md"
    assert docs_copy.read_text(encoding="utf-8") == packaged


def test_the_procedure_states_the_rules_that_matter():
    text = server.comparison_procedure_text()
    for step in range(1, 10):
        assert f"### {step}. " in text
    for verdict in ("符合", "不符合", "部分符合", "文件未提及", "不適用"):
        assert f"| {verdict} |" in text
    assert "判定的單位是「一個要求」" in text
    assert "只用在單一要求做到一部分" in text
    assert "判斷不出來就問使用者" in text
    assert "list_sources(authority=機關)" in text and "list_clauses" in text
    assert "verify_quote" in text and "不得列入" in text
    assert "等使用者確認或修改之後才繼續" in text
    # 老實寫明：v0.2 的範圍確認是寫在程序裡的約定，程式層的硬關卡還在規劃中
    assert "程式本身不會擋" in text and "還在規劃中" in text
    assert "條文只能來自本專案工具的回傳" in text and "網路搜尋" in text
    for field in ("條號", "版本日期", "修訂沿革註記", "來源網址", "原文引述", "差距", "修改建議"):
        assert f"| {field} |" in text
    assert "這次比對的限制" in text


def test_server_offers_the_tools_and_the_comparison_prompt():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    assert set(tools) == {
        "list_sources", "check_updates", "get_clause", "search_clauses",
        "sync_source", "list_clauses", "verify_quote", "get_comparison_procedure",
    }
    assert "authority" in tools["list_sources"].inputSchema["properties"]
    assert tools["verify_quote"].inputSchema["required"] == ["source_id", "clause_id", "quote"]
    assert tools["sync_source"].annotations.readOnlyHint is False
    assert tools["get_clause"].annotations.readOnlyHint is True

    prompts = asyncio.run(server.mcp.list_prompts())
    assert [prompt.name for prompt in prompts] == ["compare_document"]
    message = asyncio.run(server.mcp.get_prompt("compare_document", {})).messages[0]
    assert server.comparison_procedure_text() in message.content.text

    handed_out = asyncio.run(server.get_comparison_procedure())
    assert handed_out["status"] == "ok"
    assert handed_out["procedure"] == server.comparison_procedure_text()


def test_server_instructions_point_to_the_procedure_and_forbid_other_sources():
    assert "get_comparison_procedure" in server.INSTRUCTIONS
    assert "list_clauses" in server.INSTRUCTIONS and "verify_quote" in server.INSTRUCTIONS
    assert "不使用語言模型" in server.INSTRUCTIONS
    assert "不要憑記憶" in server.INSTRUCTIONS


def test_no_language_model_is_called_anywhere_in_the_package():
    """抓取與核對全部是固定程式：原始碼裡不應該匯入任何語言模型的套件。"""
    package = Path(server.__file__).parent
    for path in package.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import|from)\s+(anthropic|openai|langchain|litellm)\b", source, re.M), path


# ══ 專案層級的設定檔 ═══════════════════════════════════════════


def test_project_mcp_config_matches_the_isolated_session_script():
    """`.mcp.json`（在專案資料夾開 Claude 時用）和隔離腳本裡寫的 server 設定必須是同一份。"""
    import json

    root = Path(__file__).parent.parent
    config = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))
    assert config == {"mcpServers": {"pharma-reg": {"command": "uv", "args": ["run", "pharma-reg-mcp"]}}}
    script = (root / "scripts" / "isolated-session.sh").read_text(encoding="utf-8")
    inline = re.search(r"--mcp-config '(\{.*\})'", script).group(1)
    assert json.loads(inline) == config


def test_project_instructions_say_clauses_come_only_from_this_project():
    text = (Path(__file__).parent.parent / "CLAUDE.md").read_text(encoding="utf-8")
    assert "條文只能來自本專案 MCP server" in text
    assert "不要用網路搜尋" in text and "不要更正" in text
    assert "get_comparison_procedure" in text


# ══ 命令列：pharma-reg-sync ═════════════════════════════════════


def test_cli_renders_a_readable_summary():
    result = {
        "status": "ok",
        "message": "同步完成：新增 3 條、變更 1 條、移除 0 條。",
        "results": [{
            "source_id": US, "status": "ok", "source_last_amended_on": "2026-11-12",
            "checked_at": "2026-11-24T17:00:00+08:00",
            "scopes": [{
                "scope": "210", "message": "共 3 條；新增 3、變更 1、移除 0、沒變 0",
                "added": ["210.1", "210.2", "210.3"], "removed": [],
                "changed": [{"clause_id": "210.1", "previous_version_date": "2024-06-18",
                             "version_date": "2025-12-18"}],
            }],
        }],
    }
    text = cli.render(result)
    assert "Part 210：共 3 條" in text
    assert "新增：210.1、210.2、210.3" in text
    assert "變更：210.1（2024-06-18 → 2025-12-18）" in text
    assert text.rstrip().endswith("同步完成：新增 3 條、變更 1 條、移除 0 條。")


def test_cli_exits_with_an_error_for_an_unknown_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv("PHARMA_REG_MCP_HOME", str(tmp_path))
    assert cli.main(["--source", "no-such-source"]) == 1
    assert "沒有登錄" in capsys.readouterr().out
