"""流程設定檔的測試：讀得到、打錯會被擋、數值有範圍，而且三個鎖住的步驟關不掉。"""

from __future__ import annotations

import hashlib
import re
import tomllib
from pathlib import Path

import pytest

from conftest import COMPARE_SETTINGS, compare_job, compare_settings
from pharma_reg_compare import pipeline, prompts
from pharma_reg_compare.settings import LOCKED_STEPS, SettingsError, default_settings_bytes, load_settings, parse_settings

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
