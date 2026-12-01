"""通知的測試：哪種情況 → 開 Issue、留言、關閉，還是什麼都不做。

判斷邏輯全部在 pharma_reg_mcp.notify（固定程式），這裡逐條驗證判斷表；
最後用一個假的 gh 指令，確認排程用的小腳本真的照計畫呼叫。全部不連網路。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from conftest import ACT, DOWN, GMP, US, FakeHttp, all_sources, ecfr_version, ecfr_versions, fixture_bytes, revise_210_1, run_day
from pharma_reg_mcp import notify
from pharma_reg_mcp.notify import Action

pytestmark = pytest.mark.usefixtures("small_scope", "clock")

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "scripts" / "apply_notifications.sh"
RUN_URL = "https://github.com/example-owner/example-repo/actions/runs/123"
DAY_1 = "2026-12-01T21:23:10+00:00"

ENTRY = {
    "source_id": US, "source": "21 CFR", "clause_id": "210.1", "citation": "21 CFR 210.1",
    "heading": "§ 210.1 Status of current good manufacturing practice regulations.", "kind": "changed",
    "old_version_date": "2025-12-18", "old_checksum": "sha256:" + "a" * 64,
    "new_version_date": "2026-11-19", "new_checksum": "sha256:" + "b" * 64,
    "source_url": "https://www.ecfr.gov/api/versioner/v1/full/2026-11-20/title-21.xml?part=210",
    "web_url": "https://www.ecfr.gov/on/2026-11-19/title-21/section-210.1",
}


def source(name: str, days: int = 0, since: str = DAY_1, **counts: int) -> dict:
    """變更清單裡一個法源的狀態。days 是已經連續幾天沒有成功確認（0 代表這次確認過了）。"""
    return {
        "name": name, "result": "ok" if days == 0 else "source_unavailable", "confirmed": days == 0,
        "checked_at": "2026-12-05T21:23:10+00:00", "last_successful_check_at": "2026-11-30T21:23:10+00:00",
        "failing_since": since if days else None, "unconfirmed_days": days,
        "detail": "連線失敗（ConnectTimeout）：https://www.ecfr.gov/api/versioner/v1/titles.json" if days else "整批同步。",
        "changed": 0, "added": 0, "removed": 0, "redated": 0, "backfilled": 0, **counts,
    }


def changes(entries: list[dict] | None = None, first: bool = False, **sources: dict) -> dict:
    """一份變更清單。用 us=、act=、gmp= 覆寫個別法源的狀態。"""
    entries = entries or []
    state = {
        US: sources.get("us", source("21 CFR", changed=sum(e["kind"] == "changed" for e in entries))),
        ACT: sources.get("act", source("藥事法")),
        GMP: sources.get("gmp", source("藥物優良製造準則")),
    }
    unconfirmed = [sid for sid, info in state.items() if not info["confirmed"]]
    return {
        "format": "pharma-reg-mcp/changes/1", "checked_on": "2026-12-05", "first_export": first,
        "verdict": "changes" if entries else ("unconfirmed" if unconfirmed else "no_changes"),
        "summary": "（測試）", "unconfirmed_sources": unconfirmed, "sources": state,
        "total": len(entries), "changes": entries,
    }


def flagged_result(reason: str = "來源的版本紀錄列為現行有效的 5 條，在下載到的全文裡找不到（11.1、11.2）") -> dict:
    return {"status": "suspicious", "results": [
        {"source_id": US, "status": "suspicious", "scopes": [
            {"scope": "210", "status": "ok"},
            {"scope": "11", "status": "suspicious", "message": "可疑，需要人工確認：…", "reasons": [reason]},
        ]},
        {"source_id": ACT, "status": "ok", "scopes": [{"scope": "", "status": "ok"}]},
    ]}


def issue(number: int, label: str, state: str = "OPEN", closed_at: str | None = None) -> dict:
    return {"number": number, "state": state, "labels": [{"name": label}], "closedAt": closed_at}


def decide(**inputs) -> list[Action]:
    inputs.setdefault("push_outcome", "success")
    inputs.setdefault("run_url", RUN_URL)
    inputs.setdefault("today", "2026-12-05")
    return notify.plan(**inputs)


def kinds(actions: list[Action]) -> list[tuple[str, object]]:
    return [(action.kind, action.issue or action.label) for action in actions]


# ══ 判斷表 ══════════════════════════════════════════════════════


def test_a_routine_day_with_no_changes_sends_nothing():
    assert decide(sync_result={"status": "ok", "results": []}, changes=changes()) == []
    assert decide(changes=changes(), issues=[issue(7, "regulation-change")]) == []  # 別的 Issue 還開著也不打擾


def test_new_versions_open_a_new_issue_with_the_change_list():
    actions = decide(changes=changes([ENTRY]))
    assert kinds(actions) == [("label", "regulation-change"), ("create", "regulation-change")]
    created = actions[1]
    assert created.title == "法規變更 2026-12-05：21 CFR 有 1 條出現新版本"
    row = next(line for line in created.body.splitlines() if line.startswith("| 出現新版本 | 21 CFR 210.1 |"))
    assert "2025-12-18<br>`aaaaaaaaaaaa`" in row and "2026-11-19<br>`bbbbbbbbbbbb`" in row  # 新舊版本日期與指紋
    assert "[連結](https://www.ecfr.gov/on/2026-11-19/title-21/section-210.1)" in row  # 官方網址
    assert "§ 210.1 Status of current good manufacturing practice regulations." in row
    assert "舊版本仍然完整保留" in created.body and "看完之後關閉這張 Issue" in created.body
    assert created.body.rstrip().endswith(f"執行紀錄：{RUN_URL}")


def test_every_batch_of_changes_gets_its_own_issue_even_if_one_is_still_open():
    """regulation-change 是例外：每一張代表一批需要有人看過的變更，所以不併進舊的那張。"""
    actions = decide(changes=changes([ENTRY]), issues=[issue(7, "regulation-change")])
    assert kinds(actions) == [("label", "regulation-change"), ("create", "regulation-change")]


def test_the_title_sums_up_every_kind_of_change_per_source():
    removed = {**ENTRY, "kind": "removed", "clause_id": "210.2", "citation": "21 CFR 210.2",
               "new_version_date": None, "new_checksum": None}
    added = {**ENTRY, "source_id": ACT, "source": "藥事法", "kind": "added", "clause_id": "7",
             "citation": "藥事法 第 7 條", "heading": "第 一 章 總則", "old_version_date": None, "old_checksum": None}
    doc = changes([ENTRY, removed, added], us=source("21 CFR", changed=1, removed=1), act=source("藥事法", added=1))
    [_, created] = decide(changes=doc)
    assert created.title == "法規變更 2026-12-05：21 CFR 有 1 條出現新版本、1 條被移除；藥事法 新收錄 1 條"
    assert "| 已移除 | 21 CFR 210.2 |" in created.body and "| 新收錄 | 藥事法 第 7 條 |" in created.body


def test_changes_are_announced_only_after_they_really_reached_the_repository():
    for outcome in ("failure", "skipped", "cancelled", ""):
        assert decide(changes=changes([ENTRY]), push_outcome=outcome) == []
    assert decide(changes=None) == []  # 沒有寫回快照（前面的步驟就失敗了）：交給 GitHub 內建的失敗通知


def test_the_first_snapshot_is_not_announced_as_a_change():
    assert decide(changes=changes([{**ENTRY, "kind": "added"}], first=True)) == []


def test_an_unreachable_source_part_way_through_a_change_is_said_to_be_unconfirmed():
    doc = changes([ENTRY], gmp=source("藥物優良製造準則", days=1))
    [_, created] = decide(changes=doc)
    assert "⚠️ 藥物優良製造準則 這次沒有成功向來源確認，**無法判斷它有沒有變更**（不是沒有變更）。" in created.body


# ── 入庫前把關被觸發 ──


def test_flagged_data_opens_a_needs_review_issue_even_though_the_run_failed():
    actions = decide(sync_result=flagged_result(), changes=None, push_outcome="skipped")
    assert kinds(actions) == [("label", "needs-review"), ("create", "needs-review")]
    created = actions[1]
    assert created.title == "需要人工確認 2026-12-05：21 CFR 這次抓到的資料可疑，沒有收錄"
    assert "**沒有寫入，也沒有提交**" in created.body and "既有的資料完全沒有變動" in created.body
    assert "- **21 CFR Part 11**（`us-21cfr`）：來源的版本紀錄列為現行有效的 5 條" in created.body
    assert "Part 210" not in created.body  # 沒有問題的範圍不列
    assert "https://www.ecfr.gov/current/title-21" in created.body  # 去哪裡對照官方內容
    assert "勾選 `accept_suspicious`" in created.body and "下一次排程會自動重試" in created.body


def test_flagged_data_again_adds_a_comment_instead_of_a_second_issue():
    actions = decide(sync_result=flagged_result(), changes=None, push_outcome="skipped",
                     issues=[issue(12, "needs-review"), issue(3, "needs-review", "CLOSED", "2026-11-01T00:00:00Z")])
    assert kinds(actions) == [("comment", 12)]
    assert actions[0].body.startswith("**需要人工確認 2026-12-05：21 CFR 這次抓到的資料可疑，沒有收錄**")


def test_once_the_check_passes_again_the_needs_review_issue_is_closed():
    actions = decide(sync_result={"status": "ok", "results": []}, changes=changes(), issues=[issue(12, "needs-review")])
    assert kinds(actions) == [("comment", 12), ("close", 12)]
    assert "已經通過入庫前的檢查" in actions[0].body
    # 還沒通過（這次又被擋下）就不會關
    again = decide(sync_result=flagged_result(), changes=None, push_outcome="skipped", issues=[issue(12, "needs-review")])
    assert ("close", 12) not in kinds(again)


# ── 來源連續多天連不上 ──


def test_thresholds_for_unreachable_sources_are_named_constants():
    assert notify.UNREACHABLE_DAYS_BEFORE_NOTIFY == 3 and notify.UNREACHABLE_REMINDER_EVERY_DAYS == 7


@pytest.mark.parametrize("days", [1, 2])
def test_a_source_down_for_a_day_or_two_sends_nothing(days: int):
    assert decide(changes=changes(us=source("21 CFR", days=days))) == []


def test_three_days_in_a_row_opens_an_issue():
    actions = decide(changes=changes(us=source("21 CFR", days=3)))
    assert kinds(actions) == [("label", "source-unreachable"), ("create", "source-unreachable")]
    created = actions[1]
    assert created.title == "來源連不上 2026-12-05：21 CFR 已經連續 3 天無法確認"
    assert "**無法確認它們是不是最新的**" in created.body and "條文檔沒有被動過" in created.body
    row = next(line for line in created.body.splitlines() if line.startswith("| 21 CFR（`us-21cfr`）"))
    assert f"| 3 | {DAY_1} | 2026-11-30T21:23:10+00:00 |" in row and "ConnectTimeout" in row
    assert "可能是來源擋下了 GitHub 機器的自動連線" in created.body and "每 7 天會在這裡提醒一次" in created.body


def test_while_the_issue_is_open_it_only_gets_a_reminder_every_seven_days():
    open_issue = [issue(20, "source-unreachable")]
    for days in (4, 5, 9, 11):
        assert decide(changes=changes(us=source("21 CFR", days=days)), issues=open_issue) == []
    for days in (10, 17):
        actions = decide(changes=changes(us=source("21 CFR", days=days)), issues=open_issue)
        assert kinds(actions) == [("comment", 20)]
        assert f"已經連續 {days} 天無法確認" in actions[0].body


def test_a_second_source_crossing_the_threshold_is_added_to_the_open_issue():
    doc = changes(us=source("21 CFR", days=5), gmp=source("藥物優良製造準則", days=3, since="2026-12-03T21:23:10+00:00"))
    actions = decide(changes=doc, issues=[issue(20, "source-unreachable")])
    assert kinds(actions) == [("comment", 20)]
    assert "21 CFR、藥物優良製造準則 已經連續 5 天無法確認" in actions[0].body


def test_a_missed_threshold_day_still_gets_an_issue():
    """第 3 天排程剛好沒跑也沒關係：只要這一輪還沒通知過，就補開一張。"""
    actions = decide(changes=changes(us=source("21 CFR", days=4)))
    assert kinds(actions) == [("label", "source-unreachable"), ("create", "source-unreachable")]


def test_an_issue_someone_closed_is_not_reopened_every_day():
    """有人已經把這一輪的 Issue 關掉了（代表知道了）：不要每天再開一張，等下一個提醒日。"""
    dismissed = [issue(20, "source-unreachable", "CLOSED", "2026-12-04T02:00:00Z")]  # 在這一輪開始之後關的
    assert decide(changes=changes(us=source("21 CFR", days=5)), issues=dismissed) == []
    again = decide(changes=changes(us=source("21 CFR", days=10)), issues=dismissed)
    assert kinds(again) == [("label", "source-unreachable"), ("create", "source-unreachable")]
    # 上一輪（已經恢復過）留下來的舊 Issue 不算
    earlier = [issue(8, "source-unreachable", "CLOSED", "2026-11-20T00:00:00Z")]
    assert kinds(decide(changes=changes(us=source("21 CFR", days=5)), issues=earlier))[-1] == ("create", "source-unreachable")


def test_recovery_comments_on_the_issue_and_closes_it():
    actions = decide(changes=changes(), issues=[issue(20, "source-unreachable")])
    assert kinds(actions) == [("comment", 20), ("close", 20)]
    assert "已恢復" in actions[0].body and "每個來源都成功連上" in actions[0].body
    # 還有別的來源沒恢復（即使才第一天）就先不關
    partly = decide(changes=changes(gmp=source("藥物優良製造準則", days=1)), issues=[issue(20, "source-unreachable")])
    assert partly == []


def test_a_source_that_was_never_checked_is_not_reported_as_unreachable():
    never = {**source("藥事法"), "result": "never_checked", "confirmed": False, "unconfirmed_days": 0}
    assert decide(changes=changes(act=never)) == []


# ── 測試通知 ──


def test_the_test_switch_opens_exactly_one_clearly_marked_issue():
    actions = notify.plan(test=True, run_url=RUN_URL, sync_result=flagged_result(), changes=changes([ENTRY]),
                          push_outcome="success", issues=[issue(20, "source-unreachable")])
    assert kinds(actions) == [("label", "test"), ("create", "test")]  # 其他情況一概不處理
    assert "測試通知" in actions[1].title and "沒有同步法規，也沒有改動專案裡的任何資料" in actions[1].body


# ══ 內文只放公開的法規資訊 ══════════════════════════════════════


def test_issue_text_is_in_traditional_chinese_and_holds_only_public_information():
    batches = [
        decide(changes=changes([ENTRY])),
        decide(sync_result=flagged_result(), changes=None, push_outcome="skipped"),
        decide(changes=changes(us=source("21 CFR", days=3))),
        notify.plan(test=True, run_url=RUN_URL),
    ]
    for actions in batches:
        for action in actions:
            text = action.title + "\n" + action.body
            assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", text)  # 沒有任何 email
            assert not re.search("/(?:" + "|".join(("Users", "home", "private")) + ")/", text)  # 沒有本機路徑
            assert "@" not in text  # 內文不 @ 任何人
            for url in re.findall(r"https?://[^\s)|]+", text):  # 網址只有官方來源與這次執行的紀錄
                assert url.startswith(("https://www.ecfr.gov/", "https://law.moj.gov.tw/", RUN_URL)), url
            if action.kind == "create":
                assert re.search(r"[一-鿿]", action.title) and RUN_URL in action.body


def test_at_signs_from_source_text_cannot_mention_anyone(tmp_path: Path):
    """官方條文或錯誤訊息裡萬一出現 @，寫出去之前會換掉，不會意外通知到不相干的帳號。"""
    actions = [Action("label", label="needs-review"),
               Action("create", label="needs-review", title="標題\t有 Tab\n和換行 @someone", body="聯絡 @someone 或 @another-team")]
    notify.write_plan(actions, tmp_path)
    body = (tmp_path / "body-2.md").read_text(encoding="utf-8")
    assert "@" not in body and "＠someone" in body
    plan_line = (tmp_path / "plan.tsv").read_text(encoding="utf-8").splitlines()[1]
    assert plan_line == "create\tneeds-review\t標題 有 Tab 和換行 ＠someone\tbody-2.md"  # 一行一個動作，欄位裡沒有 Tab 或換行


# ══ 通知計畫的檔案，以及照計畫呼叫 gh 的腳本 ════════════════════


def test_the_plan_is_written_as_one_action_per_line(tmp_path: Path):
    actions = decide(changes=changes([ENTRY]), issues=[issue(12, "needs-review")])
    summary = notify.write_plan(actions, tmp_path / "plan")
    lines = (tmp_path / "plan" / "plan.tsv").read_text(encoding="utf-8").splitlines()
    assert lines == [
        "label\tregulation-change\t1d76db\t法規條文出現新版本，請確認有沒有影響",
        "create\tregulation-change\t法規變更 2026-12-05：21 CFR 有 1 條出現新版本\tbody-2.md",
        "comment\t12\tbody-3.md",
        "close\t12",
    ]
    assert "| 出現新版本 | 21 CFR 210.1 |" in (tmp_path / "plan" / "body-2.md").read_text(encoding="utf-8")
    assert "開一張 Issue（標籤 `regulation-change`）" in summary and "關閉第 12 號 Issue" in summary

    assert notify.write_plan([], tmp_path / "empty") == "## 通知\n\n這次不需要通知。\n"
    assert (tmp_path / "empty" / "plan.tsv").read_text(encoding="utf-8") == ""


def fake_gh(tmp_path: Path, fail_when: str = "") -> tuple[dict[str, str], Path]:
    """一個假的 gh：把每次被呼叫的參數記下來。fail_when 有值時，參數裡出現那個字就回報失敗。"""
    tools = tmp_path / "bin"
    tools.mkdir()
    log = tmp_path / "gh.log"
    script = tools / "gh"
    script.write_text(
        '#!/usr/bin/env bash\n'
        'printf "%s|" "$@" >> "$GH_LOG"; printf "\\n" >> "$GH_LOG"\n'
        'if [ -n "$FAIL_WHEN" ]; then for arg in "$@"; do [ "$arg" = "$FAIL_WHEN" ] && exit 1; done; fi\n'
        'exit 0\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    environment = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(log),
                   "FAIL_WHEN": fail_when, "ASSIGNEE": "example-owner"}
    return environment, log


needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="這個測試需要 bash")


@needs_bash
def test_the_script_calls_gh_exactly_as_the_plan_says(tmp_path: Path):
    plan_dir = tmp_path / "plan"
    actions = decide(changes=changes([ENTRY]), issues=[issue(12, "needs-review")])
    notify.write_plan(actions, plan_dir)
    environment, log = fake_gh(tmp_path)
    done = subprocess.run(["bash", str(SCRIPT), str(plan_dir)], env=environment, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        "label|create|regulation-change|--force|--color|1d76db|--description|法規條文出現新版本，請確認有沒有影響|",
        f"issue|create|--title|法規變更 2026-12-05：21 CFR 有 1 條出現新版本|--body-file|{plan_dir}/body-2.md|"
        "--label|regulation-change|--assignee|example-owner|",  # 指派給專案擁有者（由排程傳進來，不寫死）
        f"issue|comment|12|--body-file|{plan_dir}/body-3.md|",
        "issue|close|12|",
    ]


@needs_bash
def test_the_script_still_opens_the_issue_when_assigning_fails(tmp_path: Path):
    plan_dir = tmp_path / "plan"
    notify.write_plan(notify.plan(test=True, run_url=RUN_URL), plan_dir)
    environment, log = fake_gh(tmp_path, fail_when="--assignee")
    done = subprocess.run(["bash", str(SCRIPT), str(plan_dir)], env=environment, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls[0].startswith("label|create|test|--force|")
    assert "--assignee|example-owner|" in calls[1] and "--assignee" not in calls[2]  # 第二次不指派，通知照樣送出
    assert calls[2].startswith("issue|create|--title|【測試通知】") and len(calls) == 3


@needs_bash
def test_the_script_does_nothing_for_an_empty_plan_and_stops_on_anything_unexpected(tmp_path: Path):
    environment, log = fake_gh(tmp_path)
    notify.write_plan([], tmp_path / "empty")
    done = subprocess.run(["bash", str(SCRIPT), str(tmp_path / "empty")], env=environment, capture_output=True, text=True)
    assert done.returncode == 0 and "這次不需要通知" in done.stdout and not log.exists()

    odd = tmp_path / "odd"
    odd.mkdir()
    (odd / "plan.tsv").write_text("delete\t12\n", encoding="utf-8")
    done = subprocess.run(["bash", str(SCRIPT), str(odd)], env=environment, capture_output=True, text=True)
    assert done.returncode != 0 and "看不懂的通知動作" in done.stderr and not log.exists()


def test_the_script_only_carries_out_the_plan():
    """要不要通知的判斷不在腳本裡：它只認得四種動作，而且不刪任何東西。"""
    text = SCRIPT.read_text(encoding="utf-8")
    assert re.findall(r"^\s+(\w+)\)$", text, flags=re.M) == ["label", "create", "comment", "close"]
    assert "gh label create" in text and "--force" in text  # 標籤不存在時先建立
    for forbidden in ("delete", "gh api", "gh repo", "gh secret", "curl", "@"):
        assert forbidden not in text.replace('"${ASSIGNEE:-}"', "").replace("$@", ""), forbidden


# ══ 和每日排程接在一起 ══════════════════════════════════════════


def planned(tmp_path: Path, number: int, codes: list[int], issues: list[dict], capsys) -> list[str]:
    """照排程最後一步的做法呼叫 pharma-reg-notify，回傳通知計畫的每一行。"""
    (tmp_path / "issues.json").write_text(json.dumps(issues), encoding="utf-8")
    out = tmp_path / f"notify-{number}"
    pushed = "success" if codes[-1] == 0 and len(codes) >= 2 and codes == [0] * len(codes) else "skipped"
    assert notify.main([
        "--out", str(out), "--issues", str(tmp_path / "issues.json"), "--run-url", RUN_URL,
        "--sync-result", str(tmp_path / "sync-result.json"), "--changes", str(tmp_path / "changes.json"),
        "--push-outcome", pushed, "--summary", str(tmp_path / f"summary-{number}.md"),
    ]) == 0
    capsys.readouterr()
    return (out / "plan.tsv").read_text(encoding="utf-8").splitlines()


def test_the_daily_job_and_its_notifications_day_by_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: list[datetime], capsys: pytest.CaptureFixture[str]
):
    http = FakeHttp()
    all_sources(http)

    # 第 1 天：首次建立快照 → 不通知
    codes, _, _ = run_day(tmp_path, monkeypatch, clock, 1, http)
    assert planned(tmp_path, 1, codes, [], capsys) == []

    # 第 2 天：沒有變更 → 不通知
    codes, _, summary = run_day(tmp_path, monkeypatch, clock, 2, http)
    assert planned(tmp_path, 2, codes, [], capsys) == []
    assert "這次不需要通知" in (tmp_path / "summary-2.md").read_text(encoding="utf-8")

    # 第 3 天：210.1 出現新版本 → 開一張 regulation-change
    revise_210_1(http)
    codes, _, _ = run_day(tmp_path, monkeypatch, clock, 3, http)
    lines = planned(tmp_path, 3, codes, [], capsys)
    assert [line.split("\t")[:2] for line in lines] == [["label", "regulation-change"], ["create", "regulation-change"]]
    assert lines[1].split("\t")[2] == "法規變更 2026-12-03：21 CFR 有 1 條出現新版本"
    body = (tmp_path / "notify-3" / "body-2.md").read_text(encoding="utf-8")
    assert "| 出現新版本 | 21 CFR 210.1 |" in body and "2025-12-18" in body and "2026-11-19" in body

    # 第 4 天：Part 11 的全文被截掉一半 → 執行失敗、不提交，開一張 needs-review
    versions = json.loads(fixture_bytes("ecfr_versions_part_11.json"))["content_versions"]
    http.add("versions/title-21.json?part=11&", ecfr_versions([*versions, ecfr_version("11.1", "2026-11-19")]))
    http.add("title-21.xml?part=11", re.sub(rb'<DIV8 N="11\.(1|2|3|10|30)".*?</DIV8>\s*', b"",
                                            fixture_bytes("ecfr_part_11.xml"), flags=re.S))
    codes, _, _ = run_day(tmp_path, monkeypatch, clock, 4, http)
    assert codes[-1] == 4
    lines = planned(tmp_path, 4, codes, [], capsys)
    assert [line.split("\t")[:2] for line in lines] == [["label", "needs-review"], ["create", "needs-review"]]
    assert "找不到（11.1、11.2、11.3、11.10、11.30）" in (tmp_path / "notify-4" / "body-2.md").read_text(encoding="utf-8")

    # 第 5 天：來源恢復正常 → 那張 needs-review 留言並關閉
    http.add("versions/title-21.json?part=11&", fixture_bytes("ecfr_versions_part_11.json"))
    http.add("title-21.xml?part=11", fixture_bytes("ecfr_part_11.xml"))
    codes, _, _ = run_day(tmp_path, monkeypatch, clock, 5, http)
    assert codes == [0, 0, 0]
    assert planned(tmp_path, 5, codes, [issue(31, "needs-review")], capsys) == ["comment\t31\tbody-1.md", "close\t31"]

    # 第 6、7 天：eCFR 連不上 → 還不通知；第 8 天（連續第 3 天）→ 開一張 source-unreachable
    http.add("ecfr.gov", DOWN)
    for number in (6, 7):
        codes, _, _ = run_day(tmp_path, monkeypatch, clock, number, http)
        assert codes == [0, 0, 0] and planned(tmp_path, number, codes, [], capsys) == []
    codes, _, _ = run_day(tmp_path, monkeypatch, clock, 8, http)
    lines = planned(tmp_path, 8, codes, [], capsys)
    assert [line.split("\t")[:2] for line in lines] == [["label", "source-unreachable"], ["create", "source-unreachable"]]
    assert lines[1].split("\t")[2] == "來源連不上 2026-12-08：21 CFR 已經連續 3 天無法確認"
    status = json.loads((tmp_path / "data" / "status.json").read_text(encoding="utf-8"))["sources"][US]
    assert status["unconfirmed_days"] == 3 and status["failing_since"]["checked_at"].startswith("2026-12-06T")
    assert status["last_successful_check"]["checked_at"].startswith("2026-12-05T")

    # 第 9 天：還是連不上，Issue 還開著 → 不洗版
    codes, _, _ = run_day(tmp_path, monkeypatch, clock, 9, http)
    assert planned(tmp_path, 9, codes, [issue(40, "source-unreachable")], capsys) == []

    # 第 10 天：恢復 → 留言並關閉
    all_sources(http)
    revise_210_1(http)
    codes, _, _ = run_day(tmp_path, monkeypatch, clock, 10, http)
    assert planned(tmp_path, 10, codes, [issue(40, "source-unreachable")], capsys) == ["comment\t40\tbody-1.md", "close\t40"]
    status = json.loads((tmp_path / "data" / "status.json").read_text(encoding="utf-8"))["sources"][US]
    assert status["unconfirmed_days"] == 0 and status["failing_since"] is None


def test_missing_inputs_mean_no_notification_rather_than_a_crash(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """前面的步驟出錯、該有的檔案沒有產生時：不開 Issue（GitHub 內建的失敗通知會寄信），也不會再多一個錯誤。"""
    (tmp_path / "broken.json").write_text("{ not json", encoding="utf-8")
    assert notify.main(["--out", str(tmp_path / "out"), "--sync-result", str(tmp_path / "missing.json"),
                        "--changes", str(tmp_path / "broken.json"), "--issues", str(tmp_path / "broken.json"),
                        "--push-outcome", "failure"]) == 0
    assert (tmp_path / "out" / "plan.tsv").read_text(encoding="utf-8") == ""
    assert "這次不需要通知" in capsys.readouterr().out

    assert notify.main(["--out", str(tmp_path / "test"), "--test", "--run-url", RUN_URL]) == 0
    assert (tmp_path / "test" / "plan.tsv").read_text(encoding="utf-8").splitlines()[1].startswith("create\ttest\t【測試通知】")
    capsys.readouterr()
