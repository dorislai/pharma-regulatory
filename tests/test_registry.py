"""法源登錄表的測試：主管機關對應哪些法源。"""

import pytest

from pharma_reg_mcp import registry


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("FDA", ["us-21cfr"]),
        ("fda", ["us-21cfr"]),
        ("U.S. FDA", ["us-21cfr"]),
        ("美國", ["us-21cfr"]),
        ("US", ["us-21cfr"]),
        ("TFDA", ["tw-pharmaceutical-affairs-act", "tw-drug-gmp-regulations"]),
        ("Taiwan FDA", ["tw-pharmaceutical-affairs-act", "tw-drug-gmp-regulations"]),
        ("食藥署", ["tw-pharmaceutical-affairs-act", "tw-drug-gmp-regulations"]),
        ("台灣", ["tw-pharmaceutical-affairs-act", "tw-drug-gmp-regulations"]),
        ("EMA", []),
        ("DA", []),  # 只是別的名稱的一部分，不算相符
    ],
)
def test_sources_for_an_authority_requires_an_exact_name(query, expected):
    assert [source.id for source in registry.sources_for(query)] == expected


def test_no_filter_returns_every_source():
    assert len(registry.sources_for(None)) == len(registry.SOURCES) == 3
    assert len(registry.sources_for("  ")) == 3


def test_every_source_states_its_authority_and_when_it_applies():
    assert registry.authorities() == ["FDA", "TFDA"]
    for source in registry.SOURCES.values():
        assert source.jurisdiction and source.jurisdiction_name
        assert source.authority and source.authority_name
        assert source.applies_when.endswith("適用。")
        assert source.coverage_note
        assert source.sync_scopes
    assert registry.SOURCES["us-21cfr"].sync_scopes == ("11", "210", "211")
