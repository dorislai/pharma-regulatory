"""命令列 pharma-reg-compare 的測試，以及「預設安裝不會多裝東西」的檢查。

重點：--brain 沒有預設值（不會不小心用到要花錢的那個）；真大腦沒有金鑰時在連線之前就停下來。
"""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

import pytest

from conftest import COMPARE_SETTINGS, SAMPLE_DOCUMENT
from pharma_reg_compare import cli

ROOT = Path(__file__).parent.parent
SAMPLE_SOP = ROOT / "examples" / "sample-sop" / "SOP-MF-014_設備清潔與人員衛生管理作業程序.md"


@pytest.fixture
def workspace(tmp_path: Path, snapshot_dir: Path) -> dict[str, Path]:
    """一份測試文件、指向小型快照的設定檔，和放報告的資料夾。"""
    document = tmp_path / "電子紀錄程序.md"
    document.write_text(SAMPLE_DOCUMENT, encoding="utf-8")
    config = tmp_path / "pipeline.toml"
    config.write_text(COMPARE_SETTINGS, encoding="utf-8")
    return {"document": document, "config": config, "data": snapshot_dir, "out": tmp_path / "out"}


def run(workspace: dict[str, Path], *extra: str) -> int:
    return cli.main([str(workspace["document"]), "--config", str(workspace["config"]), "--data", str(workspace["data"]),
                     "--out", str(workspace["out"]), *extra])


def test_the_brain_must_be_named_there_is_no_default(workspace: dict[str, Path], capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit) as stop:
        run(workspace)
    assert stop.value.code == 2
    message = capsys.readouterr().err
    assert "必須用 --brain 指定大腦，沒有預設值" in message and "不花錢" in message and "會產生費用" in message
    assert not workspace["out"].exists()  # 什麼都沒有跑


def test_a_fake_brain_run_writes_both_reports_and_prints_progress(workspace: dict[str, Path], capsys: pytest.CaptureFixture[str]):
    assert run(workspace, "--brain", "fake", "--engine", "plain") == 0
    captured = capsys.readouterr()
    progress = [line for line in captured.err.splitlines() if line.startswith("[")]
    assert progress[0] == "[1/6] 讀文件　開始" and progress[-1] == "[6/6] 寫報告　完成"
    assert any(re.fullmatch(r"\[4/6\] 逐項判定　進行中（第 \d+／19）", line) for line in progress)
    assert "比對完成。" in captured.out and "示範用的假大腦" in captured.out
    assert re.search(r"符合 \d+、不符合 \d+、部分符合 \d+、文件未提及 \d+、不適用 \d+；引述核對未通過 0 筆；判定失敗 0 條", captured.out)

    report = json.loads((workspace["out"] / "電子紀錄程序.compare-report.json").read_text(encoding="utf-8"))
    markdown = (workspace["out"] / "電子紀錄程序.compare-report.md").read_text(encoding="utf-8")
    assert report["document"]["name"] == "電子紀錄程序.md" and report["engine"] == "plain"
    assert report["brain"]["name"] == "fake" and report["settings"]["origin"] == "pipeline.toml"
    assert markdown.startswith("# 法規比對報告：電子紀錄程序.md") and "## 七、這次比對的限制" in markdown
    assert len(report["progress"]) == len(progress)  # 報告裡也留了一份進度紀錄


def test_agency_note_and_quiet_options(workspace: dict[str, Path], capsys: pytest.CaptureFixture[str], tmp_path: Path):
    assert run(workspace, "--brain", "fake", "--agency", "fda", "--note", "這份只供外銷。", "--quiet") == 0
    captured = capsys.readouterr()
    assert not any(line.startswith("[") for line in captured.err.splitlines())  # --quiet 不印進度
    report = json.loads((workspace["out"] / "電子紀錄程序.compare-report.json").read_text(encoding="utf-8"))
    assert [(a["authority"], a["basis"]) for a in report["agencies"]] == [("FDA", "user")] and report["note"] == "這份只供外銷。"

    note = tmp_path / "note.txt"
    note.write_text("第一行\n第二行\n", encoding="utf-8")
    assert run(workspace, "--brain", "fake", "--agency", "FDA,TFDA", "--note-file", str(note), "--quiet") == 0
    report = json.loads((workspace["out"] / "電子紀錄程序.compare-report.json").read_text(encoding="utf-8"))
    assert [a["authority"] for a in report["agencies"]] == ["FDA", "TFDA"] and report["note"] == "第一行\n第二行\n"

    assert run(workspace, "--brain", "fake", "--agency", "auto", "--quiet") == 0
    report = json.loads((workspace["out"] / "電子紀錄程序.compare-report.json").read_text(encoding="utf-8"))
    assert {a["basis"] for a in report["agencies"]} == {"document"}
    capsys.readouterr()

    with pytest.raises(SystemExit) as stop:
        run(workspace, "--brain", "fake", "--note", "a", "--note-file", str(note))
    assert stop.value.code == 2
    capsys.readouterr()


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--brain", "fake", "--agency", "EMA"], "指定的送審機構「EMA」不在設定檔裡"),
        (["--brain", "fake", "--agency", "auto", "--agency", "FDA"], "auto 不能和指定的機構一起用"),
        (["--brain", "fake", "--data", "no-such-folder"], "找不到法規快照"),
        (["--brain", "fake", "--config", "no-such-file.toml"], "讀不到設定檔 no-such-file.toml"),
    ],
)
def test_problems_are_explained_in_plain_words_and_nothing_is_written(
    workspace: dict[str, Path], capsys: pytest.CaptureFixture[str], arguments: list[str], message: str
):
    assert run(workspace, *arguments) == 1
    error = capsys.readouterr().err
    assert error.startswith("無法完成比對：") or "\n無法完成比對：" in error
    assert message in error and "Traceback" not in error
    assert not workspace["out"].exists()


def test_files_that_are_not_text_are_refused(workspace: dict[str, Path], capsys: pytest.CaptureFixture[str]):
    workspace["document"].write_bytes(b"\xff\xfe\x00binary\x00")
    assert run(workspace, "--brain", "fake") == 1
    assert "不是 UTF-8 的純文字檔" in capsys.readouterr().err
    assert cli.main(["no-such-document.md", "--brain", "fake", "--data", str(workspace["data"])]) == 1
    assert "讀不到文件 no-such-document.md" in capsys.readouterr().err


def test_the_real_brain_without_a_key_stops_before_anything_is_sent(
    workspace: dict[str, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert run(workspace, "--brain", "anthropic") == 1
    error = capsys.readouterr().err
    assert "沒有設定環境變數 ANTHROPIC_API_KEY" in error and "--brain fake" in error
    assert not any(line.startswith("[") for line in error.splitlines())  # 流程根本沒有開始
    assert not workspace["out"].exists()


def test_estimate_needs_no_brain_and_calls_none(workspace: dict[str, Path], capsys: pytest.CaptureFixture[str]):
    assert run(workspace, "--estimate", "--agency", "FDA") == 0
    text = capsys.readouterr().out
    assert "這是估算，沒有呼叫任何模型" in text
    assert "條文：13 條；每批 4 條 → 逐項判定要呼叫模型 4 次" in text
    assert "合計呼叫模型 4 次；同時最多 2 批 → 逐項判定分 2 輪跑完" in text
    assert not workspace["out"].exists()  # 不寫報告

    assert run(workspace, "--estimate") == 0  # 沒有指定機構：假設每個機構都比對，另外加一次判斷機構的呼叫
    text = capsys.readouterr().out
    assert "沒有指定，所以假設設定檔裡的每個機構都比對" in text and "判斷送審機構：另外 1 次" in text
    assert "合計呼叫模型 7 次" in text


def test_the_estimate_for_part_211_matches_the_default_batching(capsys: pytest.CaptureFixture[str]):
    """用專案裡真的快照與預設設定估算 FDA（Part 211）：條文數與批數由程式算出來，不是寫死的。"""
    from pharma_reg_compare import estimate
    from pharma_reg_compare.corpus import Corpus
    from pharma_reg_compare.settings import load_settings

    settings = load_settings()
    plan = estimate.estimate(settings, Corpus(ROOT / "data"), SAMPLE_SOP.read_text(encoding="utf-8"), "", ("FDA",))
    assert plan["clauses"] >= 60 and plan["agency_call"] is None
    assert plan["judge_calls"] == -(-plan["clauses"] // settings.clauses_per_batch) == plan["model_calls"]
    assert plan["waves"] == -(-plan["judge_calls"] // settings.concurrent_batches)
    assert sum(batch["clauses"] for batch in plan["batches"]) == plan["clauses"]
    assert all(batch["input_characters"] > batch["clause_characters"] for batch in plan["batches"])
    assert plan["input_tokens_estimate"] == sum(batch["input_tokens_estimate"] for batch in plan["batches"])
    assert estimate.rough_tokens("abcdefg") == 2 and estimate.rough_tokens("中文字") == 4  # 換算規則寫成常數


def test_without_langgraph_the_default_engine_falls_back_to_plain_python(
    workspace: dict[str, Path], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    """模擬「預設安裝」：沒有 LangGraph 時，流程照樣跑得完；明確要求 LangGraph 才會報錯。"""
    monkeypatch.setitem(sys.modules, "langgraph", None)  # 讓 import langgraph 失敗
    monkeypatch.setitem(sys.modules, "langgraph.graph", None)
    monkeypatch.delitem(sys.modules, "pharma_reg_compare.graph", raising=False)
    monkeypatch.delattr("pharma_reg_compare.graph", raising=False)  # 連已經載入過的那一份也拿掉，才會重新載入
    assert run(workspace, "--brain", "fake", "--quiet") == 0
    report = json.loads((workspace["out"] / "電子紀錄程序.compare-report.json").read_text(encoding="utf-8"))
    assert report["engine"] == "plain"
    capsys.readouterr()
    assert run(workspace, "--brain", "fake", "--engine", "langgraph", "--quiet") == 1
    error = capsys.readouterr().err
    assert "沒有安裝 LangGraph" in error and "uv sync --extra agent" in error and "--engine plain" in error


def test_markdown_can_be_switched_off_but_json_is_always_written(workspace: dict[str, Path], capsys: pytest.CaptureFixture[str]):
    workspace["config"].write_text(COMPARE_SETTINGS.replace("write_markdown = true", "write_markdown = false"), encoding="utf-8")
    assert run(workspace, "--brain", "fake", "--quiet", "--agency", "FDA") == 0
    assert [path.name for path in workspace["out"].iterdir()] == ["電子紀錄程序.compare-report.json"]
    capsys.readouterr()


def test_the_sample_document_runs_with_the_built_in_settings_and_the_committed_snapshot(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    assert cli.main([str(SAMPLE_SOP), "--brain", "fake", "--data", str(ROOT / "data"), "--out", str(tmp_path), "--quiet"]) == 0
    capsys.readouterr()
    report = json.loads((tmp_path / f"{SAMPLE_SOP.stem}.compare-report.json").read_text(encoding="utf-8"))
    assert report["settings"]["origin"] == "內建預設（pipeline.toml）" and report["summary"]["quote_check_failed"] == 0


# ══ 預設安裝不帶 LangGraph／LangChain；每日排程不受影響 ═════════


def test_the_frameworks_are_an_optional_extra_not_a_default_dependency():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    base = " ".join(project["project"]["dependencies"])
    # starlette 與 uvicorn 是本機測試頁面直接用到的；它們本來就跟著 mcp 一起裝，所以預設安裝沒有多任何套件
    assert [re.match(r"[a-z0-9-]+", dep).group(0) for dep in project["project"]["dependencies"]] == [
        "mcp", "httpx", "starlette", "uvicorn"]
    assert "langgraph" not in base and "langchain" not in base and "anthropic" not in base
    assert [re.match(r"[a-z0-9-]+", dep).group(0) for dep in project["dependency-groups"]["dev"]] == ["pytest"]
    extra = [re.match(r"[a-z0-9-]+", dep).group(0) for dep in project["project"]["optional-dependencies"]["agent"]]
    assert sorted(extra) == ["langchain-anthropic", "langchain-core", "langgraph"]
    assert project["project"]["scripts"]["pharma-reg-compare"] == "pharma_reg_compare.cli:main"
    assert project["project"]["scripts"]["pharma-reg-score"] == "pharma_reg_compare.scoring:main"
    assert "src/pharma_reg_compare" in project["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    assert project["project"]["requires-python"] == ">=3.11"  # 設定檔用標準函式庫的 tomllib 讀

    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    assert 'name = "langgraph"' in lock and 'name = "langchain-anthropic"' in lock  # 版本鎖在 uv.lock
    # mcp 自己就需要 starlette 與 uvicorn：把它們寫進預設相依，不會讓預設安裝多裝任何東西
    mcp_block = lock.split('[[package]]\nname = "mcp"\n', 1)[1].split("[[package]]", 1)[0]
    assert '{ name = "starlette"' in mcp_block and '{ name = "uvicorn"' in mcp_block


def test_the_daily_job_still_installs_only_the_default_set():
    workflow = (ROOT / ".github" / "workflows" / "sync-regulations.yml").read_text(encoding="utf-8")
    assert "run: uv sync --locked\n" in workflow
    assert "--extra" not in workflow and "--all-extras" not in workflow and "pharma-reg-compare" not in workflow
    assert "pharma-reg-web" not in workflow
    # 每日排程用到的三個指令所在的套件，不會把比對流程、測試頁面或任何框架拉進來
    for name in ("cli.py", "notify.py", "snapshot.py", "guard.py", "server.py"):
        source = (ROOT / "src" / "pharma_reg_mcp" / name).read_text(encoding="utf-8")
        assert "pharma_reg_compare" not in source and "langgraph" not in source and "langchain" not in source
        assert "pharma_reg_web" not in source
