"""流程設定檔的測試：讀得到、打錯會被擋、數值有範圍，而且三個鎖住的步驟關不掉。"""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path

import pytest

from conftest import COMPARE_SETTINGS, compare_job, compare_settings
from pharma_reg_compare import pipeline, prompts
from pharma_reg_compare.report import render_markdown
from pharma_reg_compare.settings import (
    LABELS, LIMITS, LOCKED_STEPS, SettingsError, as_document, changes_from_default, default_settings_bytes,
    load_settings, parse_settings,
)

ROOT = Path(__file__).parent.parent


def test_the_built_in_settings_load_and_cover_what_can_be_adjusted():
    settings = load_settings()
    raw = default_settings_bytes()
    assert raw == (ROOT / "src" / "pharma_reg_compare" / "pipeline.toml").read_bytes()
    assert settings.fingerprint == "sha256:" + hashlib.sha256(raw).hexdigest()
    assert settings.origin == "內建預設（pipeline.toml）" and settings.config_version
    assert settings.model == "claude-opus-5-5"  # 預設的模型；不自行換成較便宜的
    assert settings.prompt_version == prompts.PROMPT_VERSION
    assert (settings.clauses_per_batch, settings.concurrent_batches, settings.stale_after_days) == (10, 4, 3)
    assert settings.write_markdown is True and settings.list_not_applicable is True
    # 各機構對應哪些法源與範圍
    assert list(settings.agencies) == ["FDA", "TFDA"]
    assert [(s.source_id, s.scopes) for s in settings.agencies["FDA"].sources] == [("us-21cfr", ("211",))]
    assert [s.source_id for s in settings.agencies["TFDA"].sources] == ["tw-pharmaceutical-affairs-act", "tw-drug-gmp-regulations"]
    # 設定檔只用標準函式庫就讀得了
    assert tomllib.loads(raw.decode("utf-8"))["locked"] == {name: True for name in LOCKED_STEPS}


@pytest.mark.parametrize("name", sorted(LOCKED_STEPS))
def test_locked_steps_cannot_be_switched_off(name: str):
    text = COMPARE_SETTINGS + f"\n[locked]\n{name} = false\n"
    with pytest.raises(SettingsError) as error:
        compare_settings(text)
    message = str(error.value)
    assert f"[locked] {name} 不可以關掉" in message and "這一步是鎖住的" in message
    assert LOCKED_STEPS[name] in message  # 說明為什麼不能關


def test_the_three_locked_steps_are_quote_checking_version_pinning_and_limitations():
    assert set(LOCKED_STEPS) == {"verify_quotes", "lock_versions", "limitations_section"}
    assert compare_settings(COMPARE_SETTINGS + "\n[locked]\nverify_quotes = true\n")  # 寫 true 或不寫都可以
    with pytest.raises(SettingsError, match="不認得的項目：skip_everything"):
        compare_settings(COMPARE_SETTINGS + "\n[locked]\nskip_everything = true\n")


def test_a_locked_step_cannot_be_smuggled_in_as_an_optional_one():
    text = COMPARE_SETTINGS.replace("list_not_applicable = true", "list_not_applicable = true\nverify_quotes = false")
    with pytest.raises(SettingsError) as error:
        compare_settings(text)
    assert "verify_quotes 是鎖住的步驟，不能在這裡開關" in str(error.value)


def test_locked_steps_still_run_whatever_the_settings_say(snapshot_dir: Path):
    """鎖住的步驟不是靠設定檔的值在執行：流程裡根本沒有略過它們的路。"""
    report = pipeline.run(compare_job(snapshot_dir, agencies=("FDA",)))
    assert all("quote_check" in item for entry in report["clauses"] for item in entry["findings"])  # 引述核對
    assert report["snapshot"]["fingerprint"] and all(entry["checksum"] for entry in report["clauses"])  # 版本鎖定
    assert len(report["limitations"]) >= 3  # 限制說明
    source = (ROOT / "src" / "pharma_reg_compare" / "pipeline.py").read_text(encoding="utf-8")
    assert "verify_quotes" in source and "settings.verify" not in source and "settings.lock" not in source


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("clauses_per_batch = 4", "clauses_per_batch = 0", "clauses_per_batch 要是 1 到 50 之間的整數"),
        ("concurrent_batches = 2", "concurrent_batches = 99", "concurrent_batches 要是 1 到 16 之間的整數"),
        ("stale_after_days = 3", 'stale_after_days = "三天"', "stale_after_days 要是 1 到 365 之間的整數"),
        ("retries_on_invalid_output = 1", "retries_on_invalid_output = 9", "retries_on_invalid_output 要是 0 到 3"),
        ('effort = "high"', 'effort = "extreme"', "effort 必須是 low、medium、high、xhigh、max 之一"),
        ('prompt_version = "2026-12-01.1"', 'prompt_version = "v999"', "不是程式裡有的提示詞版本"),
        ('model = "claude-opus-5-5"', 'model = ""', "model 要是文字，而且不能是空的"),
        ("write_markdown = true", 'write_markdown = "yes"', "write_markdown 要是 true 或 false"),
        ("clauses_per_batch = 4", "clauses_per_batchh = 4", "不認得的項目：clauses_per_batchh"),
        ("[snapshot]\nstale_after_days = 3", "", "缺少 [snapshot] 這一段"),
        ('config_version = "test-1"', "", "缺少 config_version"),
        ('source_id = "us-21cfr"', 'source_id = "eu-gmp"', "沒有登錄代號為「eu-gmp」的法源"),
        ('scopes = ["11", "210"]', 'scopes = ["Part 211"]', "要寫 Part 編號"),
        ('scopes = ["11", "210"]', "scopes = []", "scopes 要是非空的文字清單"),
        ("[agencies.FDA]", "[agencies.fda]", "機構代號要用大寫英文字母"),
    ],
)
def test_mistakes_in_the_settings_are_reported_not_ignored(old: str, new: str, message: str):
    with pytest.raises(SettingsError, match=re.escape(message)):
        compare_settings(**{old: new})


def test_an_agency_cannot_be_pointed_at_another_authoritys_regulations():
    text = COMPARE_SETTINGS.replace('source_id = "us-21cfr"\nscopes = ["11", "210"]',
                                    'source_id = "tw-pharmaceutical-affairs-act"\nscopes = ["*"]')
    with pytest.raises(SettingsError) as error:
        compare_settings(text)
    assert "主管機關是 TFDA，不是 FDA" in str(error.value) and "不可以拿別的機關的法規代替" in str(error.value)


def test_settings_that_are_not_toml_or_cannot_be_read(tmp_path: Path):
    with pytest.raises(SettingsError, match="不是合法的 TOML"):
        parse_settings(b"config_version = [unclosed")
    with pytest.raises(SettingsError, match="讀不到設定檔 missing.toml"):
        load_settings(tmp_path / "missing.toml")


def test_a_custom_settings_file_is_recorded_in_the_report(tmp_path: Path, snapshot_dir: Path):
    path = tmp_path / "my-pipeline.toml"
    path.write_text(COMPARE_SETTINGS.replace("test-1", "後台-2026-12-05"), encoding="utf-8")
    settings = load_settings(path)
    assert settings.origin == "my-pipeline.toml" and settings.config_version == "後台-2026-12-05"
    report = pipeline.run(compare_job(snapshot_dir, settings=settings, agencies=("FDA",)))
    assert report["settings"]["config_version"] == "後台-2026-12-05"
    assert report["settings"]["fingerprint"] == "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    assert report["settings"]["fingerprint"] != load_settings().fingerprint  # 設定改了，指紋就不同


# ══ 和內建預設的差異 ═══════════════════════════════════════════


def test_differences_from_the_packaged_defaults_are_listed_in_plain_words():
    assert changes_from_default(load_settings()) == []
    # 只改版本名稱、多幾行註解：不算有差異（比的是會影響比對的內容，不是檔案的寫法）
    raw = default_settings_bytes().decode("utf-8")
    renamed = parse_settings(("# 多一行註解\n" + raw.replace('config_version = "2026-12-01.1"', 'config_version = "我的版本"')).encode("utf-8"), "x")
    assert renamed.fingerprint != load_settings().fingerprint and changes_from_default(renamed) == []

    changed = raw
    for old, new in [
        ("stale_after_days = 3", "stale_after_days = 14"),
        ('effort = "high"', 'effort = "max"'),
        ("clauses_per_batch = 10", "clauses_per_batch = 5"),
        ("write_markdown = true", "write_markdown = false"),
        ('scopes = ["211"] ', 'scopes = ["211", "11"] '),
        ('scopes = ["第 五 章 藥物之販賣及製造"]', 'scopes = ["*"]'),
    ]:
        assert old in changed, old
        changed = changed.replace(old, new)
    # 再把 TFDA 的一部法規整個拿掉
    head, _, _ = changed.partition('[[agencies.TFDA.sources]]\nsource_id = "tw-drug-gmp-regulations"')
    assert changes_from_default(parse_settings(head.encode("utf-8"), "x")) == [
        {"item": "快照幾天沒更新算過期", "default": "3", "value": "14"},
        {"item": "思考深度", "default": "high", "value": "max"},
        {"item": "每批送幾條條文", "default": "10", "value": "5"},
        {"item": "另外寫一份 Markdown 報告", "default": "開", "value": "關"},
        {"item": "FDA 的比對範圍：美國聯邦法規 21 CFR（Title 21: Food and Drugs）", "default": "211", "value": "211、11"},
        {"item": "TFDA 的比對範圍：藥事法", "default": "第 五 章 藥物之販賣及製造", "value": "*"},
        {"item": "TFDA 的比對範圍：藥物優良製造準則",
         "default": "第 一 編 總則、第 二 編 藥品優良製造規範 > 第 一 章 西藥", "value": "（不比對）"},
    ]


def test_a_report_shows_which_settings_differ_from_the_defaults(snapshot_dir: Path):
    report = pipeline.run(compare_job(snapshot_dir, agencies=("FDA",)))  # 測試用的設定：每批 4 條、範圍是 Part 11 與 210
    changes = report["settings"]["changes_from_default"]
    assert changes == changes_from_default(compare_settings())
    assert {"item": "每批送幾條條文", "default": "10", "value": "4"} in changes
    markdown = render_markdown(report)
    assert f"- **流程設定**：有 {len(changes)} 項和內建預設不同（列在第六節）" in markdown
    assert f"| 和內建預設的差異 | 有 {len(changes)} 項不同，列在下面 |" in markdown
    assert "| 項目 | 內建預設 | 這次用的 |" in markdown and "| 每批送幾條條文 | 10 | 4 |" in markdown
    # 設定和預設相同時照實寫「沒有」；舊版報告沒有這個欄位也讀得了
    report["settings"]["changes_from_default"] = []
    same = render_markdown(report)
    assert "| 和內建預設的差異 | 沒有，用的是內建預設 |" in same and "**流程設定**" not in same
    del report["settings"]["changes_from_default"]
    assert render_markdown(report) == same


def test_names_and_ranges_cover_every_adjustable_setting():
    packaged = tomllib.loads(default_settings_bytes().decode("utf-8"))
    adjustable = {key for section in ("snapshot", "brain", "steps") for key in packaged[section]}
    assert set(LABELS) == adjustable  # 每個可調的項目都有一個給人看的名稱
    assert set(LIMITS) == {key for key in adjustable if type({**packaged["snapshot"], **packaged["brain"]}.get(key)) is int}
    for key, (low, high) in LIMITS.items():
        section = "snapshot" if key in packaged["snapshot"] else "brain"
        for bad in (low - 1, high + 1):
            with pytest.raises(SettingsError, match=f"{key} 要是 {low} 到 {high} 之間的整數"):
                compare_settings(default_settings_bytes().decode("utf-8"), **{f"{key} = {packaged[section][key]}": f"{key} = {bad}"})
    # 轉回設定檔的結構：和內建設定檔的內容一一對應（鎖住的那一段與版本名稱不在裡面）
    document = as_document(load_settings())
    assert document == {name: packaged[name] for name in ("snapshot", "brain", "steps", "agencies")}
