"""法源登錄表的測試：主管機關對應哪些法源；登錄了哪些法規。"""

import re

import pytest

from pharma_reg_mcp import registry

# 台灣全國法規資料庫的 16 部（法規代碼 → 官方開放資料裡的名稱）
TAIWAN = {
    "L0030001": "藥事法",
    "L0030073": "藥物優良製造準則",
    "L0030010": "管制藥品管理條例",
    "L0030023": "藥害救濟法",
    "L0030002": "藥事法施行細則",
    "L0030011": "管制藥品管理條例施行細則",
    "L0030057": "藥品查驗登記審查準則",
    "L0030056": "藥品優良臨床試驗作業準則",
    "L0030086": "西藥優良運銷準則",
    "L0030147": "再生醫療製劑查驗登記及許可審查準則",
    "L0030143": "再生醫療製劑安全監視管理辦法",
    "L0030144": "再生醫療製劑供應來源及流向資料保存辦法",
    "L0030148": "再生醫療製劑組織細胞提供者合適性判定辦法",
    "L0030009": "藥物製造業者檢查辦法",
    "L0030065": "藥品生體可用率及生體相等性試驗作業準則",
    "L0030141": "藥害救濟申請及審議委員會審議辦法",
}
TAIWAN_IDS = [source.id for source in registry.SOURCES.values() if source.jurisdiction == "TW"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("FDA", ["us-21cfr"]),
        ("fda", ["us-21cfr"]),
        ("U.S. FDA", ["us-21cfr"]),
        ("美國", ["us-21cfr"]),
        ("US", ["us-21cfr"]),
        ("TFDA", TAIWAN_IDS),
        ("Taiwan FDA", TAIWAN_IDS),
        ("食藥署", TAIWAN_IDS),
        ("台灣", TAIWAN_IDS),
        ("EMA", []),
        ("DA", []),  # 只是別的名稱的一部分，不算相符
    ],
)
def test_sources_for_an_authority_requires_an_exact_name(query, expected):
    assert [source.id for source in registry.sources_for(query)] == expected


def test_no_filter_returns_every_source():
    assert len(registry.sources_for(None)) == len(registry.SOURCES) == 17
    assert len(registry.sources_for("  ")) == 17


def test_every_source_states_its_authority_and_when_it_applies():
    assert registry.authorities() == ["FDA", "TFDA"]
    for source in registry.SOURCES.values():
        assert source.jurisdiction and source.jurisdiction_name
        assert source.authority and source.authority_name
        assert source.applies_when.endswith("適用。")
        assert source.coverage_note
        assert source.sync_scopes
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]*", source.id)  # 代號會被拿來當檔名


def test_21_cfr_covers_the_whole_title_but_lists_three_parts_by_default():
    source = registry.SOURCES["us-21cfr"]
    assert source.sync_scopes == ("*",)                    # 整批同步收整個 Title
    assert source.default_scopes == ("11", "210", "211")   # 列目錄、本機搜尋不指定時只看這三個
    assert "全部 Part" in source.coverage_note
    # 沒有收錄的東西要老實寫出來
    assert "附錄" in source.coverage_note and "圖片" in source.coverage_note and "保留" in source.coverage_note


def test_the_sixteen_taiwan_laws_are_registered_under_tfda_with_their_official_names():
    taiwan = [source for source in registry.SOURCES.values() if source.jurisdiction == "TW"]
    assert {source.pcode: source.name for source in taiwan} == TAIWAN
    assert TAIWAN_IDS[:2] == ["tw-pharmaceutical-affairs-act", "tw-drug-gmp-regulations"]  # 原有的兩部排最前面
    for source in taiwan:
        assert source.authority == "TFDA" and source.provider == "twlaw" and source.sync_scopes == ("",)
        assert source.bulk_kind in ("Law", "Order")
        assert source.homepage == f"https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode={source.pcode}"
    # 法律在「法律」那一包，其餘是命令
    assert {source.pcode for source in taiwan if source.bulk_kind == "Law"} == {"L0030001", "L0030010", "L0030023"}


def test_laws_whose_attachments_are_not_collected_say_so_in_their_coverage_note():
    """附件（表格、附表）沒有收錄的法規，來源說明裡一定要寫明，不可以讓人以為附件也比對了。"""
    by_pcode = {source.pcode: source for source in registry.SOURCES.values() if source.pcode}
    gdp = by_pcode["L0030086"]  # 西藥優良運銷準則：12 條裡有 10 條只指向附表
    assert "12 條" in gdp.coverage_note and "10 個附表" in gdp.coverage_note
    assert "附表沒有收錄，目前無法就附表的內容比對" in gdp.coverage_note
    with_attachments = {"L0030010": 1, "L0030057": 16, "L0030147": 2, "L0030143": 2, "L0030148": 2, "L0030065": 2}
    for pcode, count in with_attachments.items():
        note = by_pcode[pcode].coverage_note
        assert f"{count} 個附件" in note and "附件沒有收錄，目前無法就附件的內容比對" in note
    for pcode in set(TAIWAN) - set(with_attachments) - {"L0030086"}:
        assert "附件" not in by_pcode[pcode].coverage_note and "附表" not in by_pcode[pcode].coverage_note
