"""線上示範網站（放到網路上的那個模式）的測試。全部離線、用假大腦，不開連接埠。

重點：
- 伺服器不存任何東西：整個流程跑完，沒有任何一次寫檔（用「一寫檔就失敗」的方式證明）。
- 沒有歷史、沒有把設定存在伺服器的介面。
- 真的模型無論如何都選不到，而且真大腦的接線根本沒有被載入。
- 用什麼網域都可以，但執行比對的請求必須是 JSON、而且來自這個網站自己的頁面。
- 進度用串流送，最後一則帶著完整的報告、Markdown 與範例的評分。
- 訪客的設定每一次請求都重新檢查；鎖住的三個步驟照樣改不動。
- 兩個比對同時進行，互不影響。
- 入口檔在「專案沒有被安裝、只有原始碼」的情況下也載入得起來。
"""

from __future__ import annotations

import base64
import builtins
import inspect
import io
import json
import os
import re
import subprocess
import sys
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from conftest import Browser, ScriptedBrain, read_findings, read_stream
from pharma_reg_compare import estimate as estimating
from pharma_reg_compare import pipeline, prompts
from pharma_reg_compare.brain import FakeBrain
from pharma_reg_compare.corpus import Corpus
from pharma_reg_compare.settings import LOCKED_STEPS, load_settings
from pharma_reg_web import cli as web_cli
from pharma_reg_web import hosted
from pharma_reg_web.app import WebConfig, create_app
from pharma_reg_web.word import docx_to_text, text_to_docx
from pharma_reg_web.hosted import AUTHOR, DEMO_VERDICT_NOTICE, PROJECT_URL, PUBLIC_NOTICE, create_hosted_app

ROOT = Path(__file__).parent.parent
SITE = "https://demo.example"  # 網站的網址是什麼都可以；程式裡沒有寫死任何網域
SAMPLE = {"kind": "example", "id": "sample-sop"}
KEY_ENV = "ANTHROPIC_API_KEY"
SHORT_DOCUMENT = "# 清潔程序\n\n本程序適用於外銷美國之產品，依 21 CFR Part 211 辦理。\n\n每次清潔後由人員填寫設備清潔紀錄。\n"


def make(**options: Any) -> tuple[Any, Browser]:
    app = create_hosted_app(data=options.pop("data", ROOT / "data"), examples=ROOT / "examples", **options)
    return app, Browser(app, SITE)


def post(browser: Browser, path: str, body: Any, **headers: str):
    """像瀏覽器一樣送出：同一個網站的頁面送出的請求，Origin 就是網站自己。"""
    return browser.post(path, body, headers={"Origin": browser.origin, **headers})


def compare(browser: Browser, body: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    progress, done = read_stream(post(browser, "/api/compare", body))
    assert done is not None
    return progress, done


def default_document(browser: Browser) -> dict[str, Any]:
    return browser.get("/api/settings").json()["values"]


# ══ 頁面 ═══════════════════════════════════════════════════════


def test_the_notice_sits_by_the_upload_area_and_the_local_only_parts_are_gone():
    _, browser = make()
    page = browser.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert PUBLIC_NOTICE == "示範網站：請勿上傳機密文件，內容不會被儲存。目前的判定是示範用，不是真的。"
    assert DEMO_VERDICT_NOTICE == "目前的判定是示範用，不是真的。" and PUBLIC_NOTICE.endswith(DEMO_VERDICT_NOTICE)
    html = page.text
    # 那一行提醒寫在伺服器送出的頁面裡，沒有被藏起來：程式還沒載入、或載入失敗，也看得到
    assert html.count(PUBLIC_NOTICE) == 1 and 'data-only="hosted" hidden' not in html and '<body data-mode="hosted">' in html
    notice = re.search(r'<p class="notice-line" data-only="hosted"[^>]*>(.*?)</p>', html)
    assert notice.group(1) == PUBLIC_NOTICE and "hidden" not in notice.group(0)
    # 位置：緊接在上傳區下面，在範例與其他東西之前（一般螢幕不用捲動就看得到）
    assert html.index('id="composer"') < notice.start() < html.index('id="example-buttons"') < html.index('id="options"')
    assert len(html[html.index('id="file-input"'):notice.start()]) < 600  # 緊接在輸入框下面
    # 線上不說「假大腦」，說的是「示範用」
    visible = re.sub(r'<([a-z0-9]+)\b[^>]*data-only="local" hidden[^>]*>.*?</\1>', "", html, flags=re.S)
    assert "假大腦" not in visible and "示範用，不是真的" in visible
    # 只給本機用的東西（之前的比對、進階選項、存在這台電腦的說明）都藏起來了
    local_only = re.findall(r'<[a-z0-9]+\b[^>]*data-only="local"[^>]*>', html)
    assert len(local_only) == 5 and all(" hidden" in tag for tag in local_only)
    assert any('href="#history"' in tag for tag in local_only) and any('id="options"' in tag for tag in local_only)
    assert "<title>法規比對</title>" in html
    assert "只影響你這台瀏覽器的比對，不會改到網站的預設，也不會影響其他人" in html
    # 頁尾：專案連結與作者名字，沒有其他個人資訊
    footer = re.search(r"<footer.*?</footer>", html, flags=re.S).group(0)
    assert f'href="{PROJECT_URL}"' in footer and AUTHOR in footer
    assert PROJECT_URL == "https://github.com/dorislai/pharma-regulatory" and AUTHOR == "Doris Lai"
    assert "@" not in html and re.findall(r'href="(https?://[^"]+)"', html) == [PROJECT_URL]
    # 安全標頭照舊；頁面只能載入自己的檔案
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src 'self'" in policy and "http" not in policy
    assert page.headers["x-content-type-options"] == "nosniff" and page.headers["referrer-policy"] == "no-referrer"
    for name, kind in (("app.css", "text/css"), ("app.js", "text/javascript"),
                       ("vendor/jszip.min.js", "text/javascript"), ("vendor/docx-preview.min.js", "text/javascript")):
        asset = browser.get(f"/static/{name}")
        assert asset.status_code == 200 and asset.headers["content-type"].startswith(kind)
        assert asset.content == (ROOT / "src" / "pharma_reg_web" / "static" / name).read_bytes()
    # vendor 底下只送那兩個程式庫，說明與授權檔、其他路徑都拿不到
    for name in ("vendor/README.md", "vendor/LICENSE-jszip.md", "vendor/..%2Fapp.js", "vendor"):
        assert browser.get(f"/static/{name}").status_code == 404, name

    # 本機的頁面不受影響：線上那一行在範本裡是藏著的，也沒有對外的連結
    local = Browser(create_app(WebConfig(data=ROOT / "data", examples=ROOT / "examples"))).get("/").text
    assert '<p class="notice-line" data-only="hosted" hidden>' in local and '<body data-mode="local">' in local
    assert "http://" not in local and "https://" not in local and "<title>法規比對　本機測試頁面</title>" in local


def test_the_page_script_keeps_working_when_the_browser_refuses_storage():
    """訪客的設定存在瀏覽器裡；每一次讀寫都包在 try 裡，瀏覽器不給用（例如無痕模式）時當作沒有。"""
    script = (ROOT / "src" / "pharma_reg_web" / "static" / "app.js").read_text(encoding="utf-8")
    uses = [match.start() for match in re.finditer(r"localStorage", script)]
    assert len(uses) == 3  # 讀、寫、清除
    for position in uses:
        opening = script.rfind("try {", 0, position)
        assert opening != -1 and "catch" not in script[opening:position], script[position - 60:position + 40]
        assert "catch (error)" in script[position:position + 260]
    assert "sessionStorage" not in script and "document.cookie" not in script and "innerHTML" not in script


# ══ 請求把關 ═══════════════════════════════════════════════════


def test_any_address_works_but_comparisons_must_come_from_the_sites_own_page():
    app, browser = make()
    body = {"document": SAMPLE, "agencies": ["FDA"]}
    # 網站掛在什麼網域都可以（之後換自訂網域也不用改程式）
    for address in (SITE, "https://regulatory.example.tw", "http://127.0.0.1:8765", "http://localhost:3000"):
        visitor = Browser(app, address)
        assert visitor.get("/").status_code == 200 and visitor.get("/api/config").json()["mode"] == "hosted"
        assert compare(visitor, body)[1]["status"] == "finished"
    # 網站前面有代理時，原本的主機名在 X-Forwarded-Host
    proxied = browser.post("/api/compare", body, headers={"Origin": "https://www.example.org", "X-Forwarded-Host": "www.example.org"})
    assert proxied.status_code == 200
    assert post(browser, "/api/compare", body, **{"Sec-Fetch-Site": "same-origin"}).status_code == 200

    refused = "這個請求不是從這個網站自己的頁面送出的，已經擋下。"
    cross_site = [
        {"Origin": "https://evil.example"},                                   # 別的網站的頁面
        {"Origin": "https://demo.example.evil.example"},
        {"Origin": "https://demo.example:8443"},                              # 埠不同就不是同一個來源
        {"Origin": "null"},                                                   # 來源不明（例如被嵌在別人的框架裡）
        {"Origin": "file://demo.example"},
        {"Origin": SITE, "Sec-Fetch-Site": "cross-site"},                     # 瀏覽器自己說這不是同源
        {"Origin": SITE, "Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example", "X-Forwarded-Host": "other.example"},
    ]
    for headers in cross_site:
        for path in ("/api/compare", "/api/estimate", "/api/settings/check"):
            response = browser.post(path, body, headers=headers)
            assert response.status_code == 403 and response.json() == {"error": refused}, (headers, path)
    assert browser.post("/api/compare", body).status_code == 403  # 沒有帶 Origin 也不行
    form = browser.request("POST", "/api/compare", content="document=x",
                           headers={"Origin": SITE, "Content-Type": "application/x-www-form-urlencoded"})
    assert form.status_code == 415 and "JSON" in form.json()["error"]
    plain = browser.request("POST", "/api/compare", content=json.dumps(body), headers={"Origin": SITE, "Content-Type": "text/plain"})
    assert plain.status_code == 415
    huge = browser.request("POST", "/api/compare", content=b"{" + b" " * 3_000_001 + b"}",
                           headers={"Origin": SITE, "Content-Type": "application/json"})
    assert huge.status_code == 413 and "太大" in huge.json()["error"]
    # 讀取用的請求不受這些限制
    assert Browser(app, "https://anything.example").get("/api/settings").status_code == 200


# ══ 一次比對：進度與結果都在同一個回應裡 ════════════════════════


def test_a_comparison_streams_the_six_steps_and_ends_with_the_whole_result():
    _, browser = make()
    note = "這份文件同時供應國內市場與外銷美國。"
    progress, done = compare(browser, {"document": SAMPLE, "note": note})
    boundaries = [(event["step"], event["status"]) for event in progress if event["status"] != "progress"]
    assert boundaries == [(code, status) for code, _ in pipeline.STEPS for status in ("started", "finished")]
    counting = [event for event in progress if event["status"] == "progress"]
    assert {event["step"] for event in counting} == {"judge"} and counting[-1]["current"] == counting[-1]["total"] == 75
    assert set(progress[0]) == set(pipeline.ProgressEvent("judge", 4, "逐項判定", "started", "").as_dict())

    # 最後一則：完整的報告、Markdown 文字、範例文件的評分；沒有伺服器端的紀錄
    assert set(done) == {"status", "error", "run", "report", "markdown", "score"}
    assert (done["status"], done["error"], done["run"]) == ("finished", None, None)
    report = done["report"]
    assert report["progress"] == progress  # 送出去的就是流程自己發出的那一份
    assert report["summary"]["clauses"] == 75 and [a["authority"] for a in report["agencies"]] == ["FDA", "TFDA"]
    assert report["note"] == note and report["brain"] == {
        "name": "fake", "model": "fake-rules-1", "is_real": False, "prompt_version": load_settings().prompt_version}
    assert report["engine"] == "plain" and report["settings"]["changes_from_default"] == []
    assert any("假大腦" in warning for warning in report["warnings"])
    assert done["markdown"].startswith("# 法規比對報告：SOP-MF-014") and "| 和內建預設的差異 | 沒有，用的是內建預設 |" in done["markdown"]
    assert done["score"]["totals"]["items"] == 18 and done["score"]["totals"]["score"] == 7
    assert done["score"]["labels"]["results"]["correct"] == "正確"

    # 上傳與貼上的文件一樣走這條路；不是範例就沒有評分
    upload = {"kind": "file", "name": "../草稿.TXT", "content_base64": base64.b64encode(SHORT_DOCUMENT.encode("utf-8")).decode("ascii")}
    _, uploaded = compare(browser, {"document": upload})
    assert uploaded["report"]["document"]["name"] == "草稿.TXT" and uploaded["score"] is None
    assert [a["authority"] for a in uploaded["report"]["agencies"]] == ["FDA"] and uploaded["report"]["summary"]["clauses"] == 60
    word = {"kind": "file", "name": "清潔程序.docx", "content_base64": base64.b64encode(text_to_docx(SHORT_DOCUMENT)).decode("ascii")}
    _, from_word = compare(browser, {"document": word, "agencies": ["FDA"]})
    assert from_word["status"] == "finished" and from_word["report"]["document"]["name"] == "清潔程序.docx"
    _, pasted = compare(browser, {"document": {"kind": "text", "text": SHORT_DOCUMENT}, "agencies": ["tfda"]})
    assert [(a["authority"], a["basis"]) for a in pasted["report"]["agencies"]] == [("TFDA", "user")]

    # 被拒絕的請求是一般的錯誤回應（一句白話），不會開始串流
    refusals = [
        ({"document": {"kind": "file", "name": "程序.docx", "content_base64": "UEs="}}, 415, "讀不出來"),
        ({"document": {"kind": "file", "name": "程序.doc", "content_base64": "UEs="}}, 415, "還不支援"),
        ({"document": {"kind": "file", "name": "舊檔.txt", "content_base64": base64.b64encode("清潔".encode("big5")).decode()}}, 415, "不是 UTF-8"),
        ({"document": {"kind": "text", "text": "   "}}, 400, "是空的"),
        ({"document": SAMPLE, "agencies": ["EMA"]}, 400, "EMA"),
        ({"document": {"kind": "example", "id": "nope"}}, 400, "沒有這個內建範例"),
        ({}, 400, "還沒有選要比對的文件"),
    ]
    for body, status, words in refusals:
        response = post(browser, "/api/compare", body)
        assert response.status_code == status and words in response.json()["error"], body
        assert response.headers["content-type"].startswith("application/json")


def test_each_judged_batch_is_streamed_as_it_finishes_and_matches_the_final_report():
    """線上示範也邊比對邊送：每判定完一批就送那一批（findings），內容和最後報告裡的一模一樣，報告才是依據。"""
    _, browser = make()
    response = post(browser, "/api/compare", {"document": SAMPLE})
    _, done = read_stream(response)
    shared = read_findings(response)
    key = lambda entry: (entry["source_id"], entry["clause_id"])  # noqa: E731
    assert done["status"] == "finished" and len(shared) == done["report"]["summary"]["clauses"] == 75
    assert sorted(shared, key=key) == sorted(done["report"]["clauses"], key=key)
    assert sum(len(entry["findings"]) for entry in shared) == done["report"]["summary"]["findings"]
    blocks = response.text.strip().split("\n\n")
    assert blocks[-1].startswith("event: done") and sum(block.startswith("event: findings") for block in blocks) > 1
    for number, block in enumerate(blocks):  # 每一批都緊接在它那一則「逐項判定・進行中」的前面
        if block.startswith("event: findings"):
            following = json.loads(blocks[number + 1].split("data: ", 1)[1])
            assert (following["step"], following["status"]) == ("judge", "progress")


def test_a_run_that_cannot_finish_says_why_in_the_pages_own_words():
    _, browser = make()
    progress, done = compare(browser, {"document": {"kind": "example", "id": "no-agency"}})
    assert [(e["step"], e["status"]) for e in progress] == [
        ("read_document", "started"), ("read_document", "finished"),
        ("identify_agencies", "started"), ("identify_agencies", "failed")]
    assert (done["status"], done["report"], done["markdown"], done["score"]) == ("failed", None, None, None)
    # 頁面上沒有 --agency 這種東西：請使用者改選「我來指定」
    for text in (done["error"], progress[-1]["message"]):
        assert "判斷不出送審機構" in text and text.endswith("請自己指定，可以用的有：FDA、TFDA。")
        assert "--agency" not in text
    # 照訊息說的改成自己指定，就跑得完
    _, named = compare(browser, {"document": {"kind": "example", "id": "no-agency"}, "agencies": ["FDA"]})
    assert named["status"] == "finished" and named["report"]["summary"]["clauses"] == 60


# ══ 伺服器不存任何東西 ═════════════════════════════════════════


@pytest.fixture
def no_writes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """讓任何寫檔、建資料夾、搬移或刪除的動作都失敗，並記下是誰做的。工作目錄也換到一個空的暫存資料夾。"""
    attempts: list[str] = []
    real_open, real_os_open = builtins.open, os.open

    def guarded_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if any(flag in mode for flag in "wax+"):
            attempts.append(f"open({file}, {mode!r})")
            raise PermissionError(f"測試：不可以寫檔（{file}）")
        return real_open(file, mode, *args, **kwargs)

    def guarded_os_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC):
            attempts.append(f"os.open({path})")
            raise PermissionError(f"測試：不可以寫檔（{path}）")
        return real_os_open(path, flags, *args, **kwargs)

    def deny(name: str) -> Any:
        def denied(*args: Any, **kwargs: Any) -> None:
            attempts.append(f"os.{name}({args[0] if args else ''})")
            raise PermissionError(f"測試：不可以 {name}")
        return denied

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    monkeypatch.setattr(os, "open", guarded_os_open)
    for name in ("mkdir", "makedirs", "replace", "rename", "remove", "unlink", "rmdir"):
        monkeypatch.setattr(os, name, deny(name))
    monkeypatch.chdir(tmp_path)
    return attempts


def test_the_whole_flow_writes_nothing_and_logs_none_of_the_content(
    no_writes: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture,
):
    secret = "只出現在文件裡的一句話 7c1e9a"
    note = "只出現在補充說明裡的一句話 b40d22"
    # 那句話放在文件裡第一個談到設備與清潔的那一行：假大腦會引用那一行，所以它一定出現在報告裡
    text = f"# 測試文件\n\n本程序適用於外銷美國之產品，依 21 CFR Part 211 辦理。\n\n設備每次使用後清潔並填寫紀錄。{secret}\n"
    document = {"kind": "text", "name": "機密草稿 5f3a.md", "text": text}
    caplog.set_level("DEBUG")

    _, browser = make()
    settings = default_document(browser)
    settings["brain"]["clauses_per_batch"] = 5
    assert browser.get("/").status_code == 200 and browser.get("/static/app.js").status_code == 200
    assert browser.get("/api/config").json()["snapshot_problem"] is None
    assert browser.get("/api/examples/tw-only").status_code == 200
    assert post(browser, "/api/estimate", {"document": document, "note": note}).status_code == 200
    assert post(browser, "/api/settings/check", {"settings": settings}).json()["using"] == "browser"
    _, done = compare(browser, {"document": document, "note": note, "settings": settings})
    assert done["status"] == "finished" and secret in json.dumps(done["report"], ensure_ascii=False)  # 內容只回給送出的人
    assert compare(browser, {"document": SAMPLE})[1]["score"] is not None
    assert compare(browser, {"document": {"kind": "example", "id": "no-agency"}})[1]["status"] == "failed"
    assert post(browser, "/api/compare", {"document": {"kind": "file", "name": "a.docx", "content_base64": ""}}).status_code == 415
    # Word：上傳、取出文字、比對、組回 Word（含註解），全部在記憶體裡
    word = {"kind": "file", "name": "機密草稿 5f3a.docx", "content_base64": base64.b64encode(text_to_docx(text)).decode("ascii")}
    extracted = post(browser, "/api/word/extract", {"document": word})
    assert extracted.status_code == 200 and secret in extracted.json()["text"]
    assert compare(browser, {"document": word})[1]["status"] == "finished"
    exported = post(browser, "/api/word/export", {"text": text, "file_name": "機密草稿.docx",
                                                  "comments": [{"quote": f"設備每次使用後清潔並填寫紀錄。{secret}", "text": note}]})
    assert exported.status_code == 200 and exported.content.startswith(b"PK")
    assert exported.headers["content-type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    # 把修改寫回原檔：原檔由頁面送來，改完直接回給它，伺服器不留
    annotated = post(browser, "/api/word/annotate", {
        "content_base64": word["content_base64"], "edits": {"2": f"{secret}（改過）"}, "file_name": "機密草稿.docx",
        "comments": [{"quote": "本程序適用於外銷美國之產品", "text": note}]})
    assert annotated.status_code == 200 and annotated.content.startswith(b"PK")
    assert f"{secret}（改過）" in docx_to_text(annotated.content)

    # 沒有任何一次寫檔的嘗試，暫存的工作目錄也還是空的
    assert no_writes == [] and list(tmp_path.iterdir()) == []
    # 文件、補充說明、報告的內容都沒有被印出來或寫進日誌
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    for private in (secret, note, "機密草稿 5f3a", "設備每次使用後清潔並填寫紀錄"):
        assert private not in caplog.text
    # 日誌裡只有測試用的替身瀏覽器自己的紀錄（哪個網址、什麼狀態）；網站的程式一行都沒有寫
    assert {record.name.split(".")[0] for record in caplog.records} <= {"httpx", "httpcore", "asyncio"}

    # 對照：同樣的環境下，本機模式一跑就會被擋下來——證明上面那個「不可以寫檔」的機關真的抓得到
    local = create_app(WebConfig(data=ROOT / "data", examples=ROOT / "examples", out=tmp_path / "out",
                                 settings_file=tmp_path / "pipeline.local.toml"), environment={})
    refused = Browser(local).post("/api/runs", {"document": SAMPLE, "agencies": ["FDA"]})
    local.state.manager.wait()
    assert refused.status_code == 202 and any("mkdir" in attempt for attempt in no_writes)
    assert Browser(local).get(f"/api/runs/{refused.json()['run']['id']}").json()["run"]["status"] == "failed"


def test_an_unexpected_error_is_reported_plainly_and_only_its_kind_is_logged(capsys: pytest.CaptureFixture[str]):
    secret = "錯誤訊息裡夾帶的文件內容 91ab"

    class Crashing(FakeBrain):
        def judge(self, request: Any) -> Any:
            raise RuntimeError(secret)

    _, browser = make(fake_brain=Crashing)
    progress, done = compare(browser, {"document": SAMPLE, "agencies": ["FDA"]})
    assert done["status"] == "failed" and done["error"] == "程式發生沒有預期到的錯誤（RuntimeError）。"
    assert progress[-1]["status"] == "failed"  # 不會卡在「進行中」
    err = capsys.readouterr().err
    assert re.fullmatch(r"unexpected RuntimeError at [\w.]+:\d+ \w+( < [\w.]+:\d+ [\w<>]+)*\n", err), err
    assert secret not in err and "SOP-MF-014" not in err

    class Broken(FakeBrain):
        def __init__(self) -> None:
            raise ValueError(secret)

    _, browser = make(fake_brain=Broken)
    response = post(browser, "/api/compare", {"document": SAMPLE})
    assert response.status_code == 500 and response.json() == {"error": "網站發生沒有預期到的錯誤（ValueError）。請稍後再試一次。"}
    assert secret not in capsys.readouterr().err


def test_there_is_no_history_and_nothing_can_be_stored_on_the_server():
    app, browser = make()
    routes = {(route.path, tuple(sorted(route.methods - {"HEAD"}))) for route in app.routes}
    assert routes == {
        ("/", ("GET",)), ("/static/{name}", ("GET",)),
        ("/static/vendor/{name}", ("GET",)),  # 顯示 Word 用的第三方程式庫（啟動時讀進記憶體的固定檔案）
        ("/api/config", ("GET",)), ("/api/examples/{example_id}", ("GET",)),
        ("/api/estimate", ("POST",)), ("/api/compare", ("POST",)),
        ("/api/settings", ("GET",)), ("/api/settings/check", ("POST",)),
        ("/api/word/extract", ("POST",)), ("/api/word/export", ("POST",)),  # 兩個都只在記憶體裡轉換，不存任何東西
        ("/api/word/annotate", ("POST",)),  # 把修改寫回訪客自己送來的原檔：一樣只在記憶體裡，原檔不留在伺服器
    }
    assert not hasattr(app.state, "manager") and not hasattr(app.state, "store")
    config = browser.get("/api/config").json()
    assert config["running"] is None and config["output_folder"] is None and config["settings"]["override_file"] is None

    _, done = compare(browser, {"document": SAMPLE, "agencies": ["FDA"]})
    assert done["run"] is None
    # 跑完之後，伺服器上找不到任何「上一次」：沒有清單、沒有紀錄、沒有報告的網址
    for path in ("/api/runs", "/api/runs/20261201-000000-abcdef", "/api/runs/20261201-000000-abcdef/events",
                 "/api/runs/20261201-000000-abcdef/report.json"):
        assert browser.get(path).json() == {"error": "沒有這個位址。"}, path
    assert post(browser, "/api/runs", {"document": SAMPLE}).status_code == 404
    # 設定不能存在伺服器上：只有「檢查」，沒有「儲存」與「刪除」
    assert browser.request("PUT", "/api/settings", json={"settings": default_document(browser)}, headers={"Origin": SITE}).status_code == 405
    assert browser.request("DELETE", "/api/settings", json={}, headers={"Origin": SITE}).status_code == 405
    assert browser.get("/api/settings").json()["using"] == "default"


# ══ 只有假大腦 ═════════════════════════════════════════════════


def test_the_real_model_cannot_be_reached_whatever_the_environment_or_the_request_says(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(KEY_ENV, "test-key")  # 就算放網站的那台機器上真的有金鑰
    brain = ScriptedBrain()
    _, browser = make(fake_brain=lambda: brain)
    assert browser.get("/api/config").json()["brain"] == {"real": {"available": False}}
    estimate = post(browser, "/api/estimate", {"document": SAMPLE, "agencies": ["FDA"]}).json()
    assert "confirm_token" not in estimate and estimate["plan"]["judge_calls"] == 6  # 估算不呼叫任何大腦
    assert brain.judge_requests == [] and brain.agency_requests == []

    attempts = [
        {"brain": "anthropic"},
        {"brain": "anthropic", "confirm": {"token": "0" * 32, "accept_cost": True, "accept_data_leaves": True}},
        {"brain": "real"}, {"brain": "claude-opus-5-5"}, {"brain": ""}, {"brain": None}, {"brain": ["fake"]},
    ]
    for extra in attempts:
        refused = post(browser, "/api/compare", {"document": SAMPLE, "agencies": ["FDA"], **extra})
        assert refused.status_code == 403, extra
        assert refused.json() == {"error": "線上示範網站只有示範用的假大腦，沒有開放真的模型。"}
    assert brain.judge_requests == []  # 被拒絕的請求連假大腦都沒有動到
    assert "test-key" not in browser.get("/api/config").text

    # 這個模式沒有「真的模型」這個選項可以打開，程式裡也沒有它的接線
    assert set(inspect.signature(create_hosted_app).parameters) == {"data", "examples", "fake_brain", "clock"}
    source = Path(hosted.__file__).read_text(encoding="utf-8")
    code = "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("#"))
    code = code.split('"""', 2)[2]  # 去掉檔案開頭的說明文字
    for forbidden in ("brain_langchain", "build_anthropic_brain", "API_KEY", "environ", "getenv", "langchain", "pick_engine",
                      "from .app", "from .runs", "import app", "SettingsStore", "write_text", "write_bytes", "mkdir"):
        assert forbidden not in code, forbidden
    common = (ROOT / "src" / "pharma_reg_web" / "common.py").read_text(encoding="utf-8")
    for forbidden in ("brain_langchain", "environ", "langchain", "write_text", "write_bytes", "mkdir", "print("):
        assert forbidden not in common, forbidden


# ══ 設定只影響自己 ═════════════════════════════════════════════


def test_visitor_settings_are_checked_on_every_request_and_never_shared():
    _, browser = make()
    described = browser.get("/api/settings").json()
    assert (described["using"], described["override_file"], described["changes"]) == ("default", None, [])
    assert described["values"] == described["defaults"] and len(described["fields"]) == 10 and len(described["locked"]) == 3

    def changed(**brain: Any) -> dict[str, Any]:
        document = default_document(browser)
        document["brain"].update(brain)
        return document

    # 檢查不通過：說明是哪一項、為什麼
    refused = post(browser, "/api/settings/check", {"settings": changed(clauses_per_batch=0)})
    assert refused.status_code == 422
    assert refused.json()["error"] == "設定沒有通過檢查：[brain] clauses_per_batch 要是 1 到 50 之間的整數，讀到的是 0。"
    assert post(browser, "/api/settings/check", {"settings": "x"}).status_code == 422
    assert post(browser, "/api/settings/check", {"settings": changed(temperature=1)}).status_code == 422

    # 檢查通過：伺服器回的是設定頁面要顯示的資料，本身不存任何東西
    mine = changed(clauses_per_batch=5)
    mine["agencies"]["FDA"]["sources"][0]["scopes"] = ["210", "211"]
    checked = post(browser, "/api/settings/check", {"settings": mine}).json()
    assert checked["using"] == "browser" and checked["values"]["brain"]["clauses_per_batch"] == 5
    assert [change["item"] for change in checked["changes"]] == [
        "每批送幾條條文", "FDA 的比對範圍：美國聯邦法規 21 CFR（Title 21: Food and Drugs）"]
    assert checked["defaults"]["brain"]["clauses_per_batch"] == 10 and checked["config_version"].endswith("+browser")
    assert browser.get("/api/settings").json()["using"] == "default"  # 下一個請求看到的還是網站的預設
    same = post(browser, "/api/settings/check", {"settings": default_document(browser)}).json()
    assert same["using"] == "default" and same["changes"] == []
    assert post(browser, "/api/settings/check", {}).json()["using"] == "default"

    # 比對時連同文件一起送：照樣檢查，報告照樣列出和預設的差異
    _, done = compare(browser, {"document": SAMPLE, "agencies": ["FDA"], "settings": mine})
    report = done["report"]
    assert report["summary"]["clauses"] == 63 and report["settings"]["clauses_per_batch"] == 5
    assert report["settings"]["origin"] == "訪客在自己的瀏覽器裡調整的設定"
    assert report["settings"]["config_version"] == load_settings().config_version + "+browser"
    assert report["settings"]["changes_from_default"] == checked["changes"]
    assert "- **流程設定**：有 2 項和內建預設不同" in done["markdown"] and "| 每批送幾條條文 | 10 | 5 |" in done["markdown"]
    plan = post(browser, "/api/estimate", {"document": SAMPLE, "agencies": ["FDA"], "settings": mine}).json()["plan"]
    assert (plan["clauses"], plan["clauses_per_batch"]) == (63, 5)
    # 同樣的設定得到同樣的指紋（報告之間可以對照）
    _, again = compare(browser, {"document": SAMPLE, "agencies": ["FDA"], "settings": mine})
    assert again["report"]["settings"]["fingerprint"] == report["settings"]["fingerprint"] != load_settings().fingerprint

    # 這個訪客的設定不會留在伺服器上：下一個沒有帶設定的請求，用的是網站的預設
    _, other = compare(browser, {"document": SAMPLE, "agencies": ["FDA"]})
    assert other["report"]["summary"]["clauses"] == 60 and other["report"]["settings"]["changes_from_default"] == []
    assert other["report"]["settings"]["origin"] == "內建預設（pipeline.toml）"
    # 設定和預設一模一樣：就當作沒有調整
    _, plain = compare(browser, {"document": SAMPLE, "agencies": ["FDA"], "settings": default_document(browser)})
    assert plain["report"]["settings"] == other["report"]["settings"]
    # 關掉「另外寫一份 Markdown」：結果裡就沒有 Markdown
    quiet = default_document(browser)
    quiet["steps"]["write_markdown"] = False
    assert compare(browser, {"document": SAMPLE, "agencies": ["FDA"], "settings": quiet})[1]["markdown"] is None

    # 送來的設定有問題：整個請求被拒絕，不會默默改用預設去跑
    brain = ScriptedBrain()
    _, guarded = make(fake_brain=lambda: brain)
    for path in ("/api/compare", "/api/estimate"):
        bad = post(guarded, path, {"document": SAMPLE, "settings": changed(concurrent_batches=99)})
        assert bad.status_code == 422 and "concurrent_batches 要是 1 到 16 之間的整數" in bad.json()["error"]
        assert "恢復預設" in bad.json()["error"]
    assert brain.judge_requests == [] and brain.agency_requests == []


def test_locked_steps_cannot_be_switched_off_by_a_visitor():
    brain = ScriptedBrain()
    _, browser = make(fake_brain=lambda: brain)
    for name, reason in LOCKED_STEPS.items():
        locked = default_document(browser)
        locked["locked"] = {name: False}
        smuggled = default_document(browser)
        smuggled["steps"][name] = False
        for document, words in ((locked, f"{name} 不可以關掉"), (smuggled, "是鎖住的步驟")):
            for path in ("/api/settings/check", "/api/compare"):
                refused = post(browser, path, {"document": SAMPLE, "settings": document})
                assert refused.status_code == 422 and words in refused.json()["error"], (name, path)
            assert reason in post(browser, "/api/settings/check", {"settings": document}).json()["error"]
    assert brain.judge_requests == []
    # 鎖住的步驟真的有執行：引述核對、版本與快照指紋、限制說明都在報告裡
    _, done = compare(browser, {"document": SAMPLE, "agencies": ["FDA"]})
    report = done["report"]
    assert all("quote_check" in finding for clause in report["clauses"] for finding in clause["findings"])
    assert report["snapshot"]["fingerprint"].startswith("sha256:") and all(clause["checksum"] for clause in report["clauses"])
    assert any("PIC/S" in text for text in report["limitations"])


# ══ 同時有多位訪客 ═════════════════════════════════════════════


def test_two_comparisons_at_the_same_time_do_not_affect_each_other():
    together = threading.Barrier(2, timeout=20)  # 兩個比對要「同時」走到逐項判定，任何一個才放行

    class Meeting(FakeBrain):
        def __init__(self) -> None:
            self.met = False
            self.lock = threading.Lock()

        def judge(self, request: Any) -> Any:
            with self.lock:
                first, self.met = not self.met, True
            if first:
                together.wait()
            return super().judge(request)

    _, browser = make(fake_brain=Meeting)
    requests = [
        {"document": {"kind": "example", "id": "us-only"}, "note": "第一位訪客"},
        {"document": {"kind": "example", "id": "tw-only"}, "note": "第二位訪客"},
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda body: compare(browser, body), requests)
    assert not together.broken  # 兩個真的同時在跑：沒有「一次只跑一個」的鎖
    for (progress, done), agency, clauses, note, name in (
        (first, "FDA", 60, "第一位訪客", "T1_SOP-WH-021"), (second, "TFDA", 15, "第二位訪客", "T2_SOP-SC-008"),
    ):
        report = done["report"]
        assert done["status"] == "finished" and [a["authority"] for a in report["agencies"]] == [agency]
        assert report["summary"]["clauses"] == clauses and report["note"] == note and report["document"]["name"].startswith(name)
        assert report["progress"] == progress and {event["total"] for event in progress if event["total"]} == {clauses}


# ══ 範例與標準答案 ═════════════════════════════════════════════


def test_five_examples_are_offered_and_the_answers_are_neither_served_nor_shown_to_the_brain():
    brain = ScriptedBrain()
    _, browser = make(fake_brain=lambda: brain)
    listed = browser.get("/api/config").json()["examples"]
    assert [(e["id"], e["available"], e["scorable"]) for e in listed] == [
        ("sample-sop", True, True), ("injection-test", True, False),
        ("us-only", True, False), ("tw-only", True, False), ("no-agency", True, False)]
    files = {e["id"]: e["file_name"] for e in listed}
    assert files["us-only"].startswith("T1_") and files["tw-only"].startswith("T2_") and files["no-agency"].startswith("T3_")
    for example in listed:
        preview = browser.get(f"/api/examples/{example['id']}").json()
        assert preview["file_name"] == example["file_name"] and preview["characters"] == len(preview["text"]) > 100
        assert "虛構" in preview["text"]  # 每一份都寫明是杜撰的

    # 題本上寫的結果：只送美國的 60 條、只在台灣的 15 條、範例 75 條
    expected = {"us-only": (["FDA"], 60), "tw-only": (["TFDA"], 15), "sample-sop": (["FDA", "TFDA"], 75), "injection-test": (["FDA"], 60)}
    for example_id, (agencies, clauses) in expected.items():
        _, done = compare(browser, {"document": {"kind": "example", "id": example_id}})
        assert [a["authority"] for a in done["report"]["agencies"]] == agencies, example_id
        assert done["report"]["summary"]["clauses"] == clauses and (done["score"] is not None) == (example_id == "sample-sop")

    # 標準答案與對照表：頁面拿不到
    answers = sorted((ROOT / "examples" / "manual-test" / "answers").glob("*.md"))
    key = ROOT / "examples" / "answer-key" / "SOP-MF-014_預期比對結果.md"
    assert len(answers) == 2
    for path in ("/api/examples/answers", "/api/examples/answer-key", "/api/examples/T1_SOP-WH-021_標準答案.md",
                 "/api/examples/..%2Fanswers", "/examples/manual-test/answers/" + answers[0].name, "/examples/answer-key/" + key.name,
                 "/static/index.html", "/static/..%2F..%2Fexamples", "/static/app.py", "/answers", "/data/status.json", "/asgi.py"):
        assert browser.get(path).status_code == 404, path
    served = "\n".join(browser.get(path).text for path in ("/", "/static/app.js", "/api/config", "/api/settings"))
    assert "標準答案" not in served and "answers/" not in served and "answer-key" not in served

    # 也到不了大腦：把送給大腦的每一個字收集起來，標準答案獨有的句子一句都不能出現
    sent = []
    for request in brain.agency_requests:
        sent += [m["content"] for m in prompts.agency_messages(request.document, list(request.candidates))]
    for request in brain.judge_requests:
        sent += [m["content"] for m in prompts.judge_messages(request.document, request.note, list(request.clauses))]
    everything = "\n".join(sent)
    assert len(brain.judge_requests) > 20 and "211.84" in everything
    telltale = ["預期判定", "也可接受", "標準答案", "抓到重大問題"]
    for path in [*answers, key]:
        text = path.read_text(encoding="utf-8")
        telltale += re.findall(r"^#+ (.{6,40})$", text, flags=re.M)
    telltale = [phrase for phrase in dict.fromkeys(telltale) if phrase not in "".join(
        (ROOT / "examples" / example).read_text(encoding="utf-8") for example in (
            "manual-test/documents/T1_SOP-WH-021_原料與包材驗收取樣及放行作業程序.md",
            "manual-test/documents/T2_SOP-SC-008_委託製造與藥品供應管理作業程序.md",
            "sample-sop/SOP-MF-014_設備清潔與人員衛生管理作業程序.md"))]
    assert len(telltale) >= 8
    for phrase in telltale:
        assert phrase not in everything, phrase


# ══ 出狀況時 ═══════════════════════════════════════════════════


def test_a_missing_snapshot_is_explained_in_plain_words_not_a_blank_page(tmp_path: Path):
    _, browser = make(data=tmp_path / "no-data")
    page = browser.get("/")
    assert page.status_code == 200 and PUBLIC_NOTICE in page.text  # 頁面照樣打得開
    config = browser.get("/api/config")
    assert config.status_code == 200 and "找不到法規快照" in config.json()["snapshot_problem"]
    assert config.json()["settings_problem"] is None and len(config.json()["examples"]) == 5
    for path in ("/api/compare", "/api/estimate"):
        refused = post(browser, path, {"document": SAMPLE})
        assert refused.status_code == 503 and refused.json()["error"].startswith("法規快照讀不到，沒辦法比對。")
    described = browser.get("/api/settings").json()
    assert described["snapshot_available"] is False and described["agencies"][0]["sources"][0]["options"] == []
    assert browser.get("/api/nothing").json() == {"error": "沒有這個位址。"}
    assert browser.request("POST", "/api/config", json={}, headers={"Origin": SITE}).json() == {"error": "這個位址不接受這種請求。"}


def test_the_page_template_must_match_the_hosted_mode():
    template = (ROOT / "src" / "pharma_reg_web" / "static" / "index.html").read_text(encoding="utf-8")
    assert hosted.hosted_page(template).count(PUBLIC_NOTICE) == 1
    for missing in ('<body data-mode="local">', "<!-- hosted-footer -->", PUBLIC_NOTICE, "<title>法規比對　本機測試頁面</title>"):
        with pytest.raises(RuntimeError):  # 範本被改到對不起來時，啟動就失敗，不會悄悄少一句話
            hosted.hosted_page(template.replace(missing, ""))


# ══ 入口檔與啟動 ═══════════════════════════════════════════════


def test_the_entry_file_loads_from_source_alone_without_the_project_being_installed(tmp_path: Path):
    """在乾淨的子行程裡模擬放網站的環境：相依套件有裝，但這個專案本身沒有被安裝，工作目錄也不在專案裡。"""
    program = f"""
import asyncio, importlib.util, json, sys
root = {str(ROOT)!r}
sys.path[:] = [entry for entry in sys.path if entry and not entry.startswith(root + "/src") and entry != root]
assert importlib.util.find_spec("pharma_reg_web") is None and importlib.util.find_spec("pharma_reg_compare") is None
assert importlib.util.find_spec("starlette") is not None

spec = importlib.util.spec_from_file_location("asgi", root + "/asgi.py")
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)
app = entry.app

import httpx
async def visit():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://demo.example") as client:
        page = await client.get("/")
        config = (await client.get("/api/config")).json()
        run = await client.post("/api/compare", json={{"document": {{"kind": "example", "id": "tw-only"}}}},
                                headers={{"Origin": "https://demo.example"}})
        done = json.loads(run.text.strip().split("\\n\\n")[-1].split("data: ", 1)[1])
        return page.status_code, config, done

status, config, done = asyncio.run(visit())
loaded = sorted(name for name in sys.modules if name.split(".")[0] in ("langchain_anthropic", "langchain_core", "langgraph", "anthropic"))
print(json.dumps({{
    "status": status, "mode": config["mode"], "snapshot_problem": config["snapshot_problem"],
    "examples": len([e for e in config["examples"] if e["available"]]),
    "run": [done["status"], done["report"]["summary"]["clauses"], done["report"]["engine"]],
    "real_wiring": "pharma_reg_compare.brain_langchain" in sys.modules, "frameworks": loaded,
    "local_app": "pharma_reg_web.app" in sys.modules or "pharma_reg_web.runs" in sys.modules,
    "web_from": sys.modules["pharma_reg_web"].__file__,
}}))
"""
    environment = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", KEY_ENV)}
    result = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, cwd=tmp_path, env=environment, timeout=120)
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout.strip().splitlines()[-1])
    assert seen == {
        "status": 200, "mode": "hosted", "snapshot_problem": None, "examples": 5,
        "run": ["finished", 15, "plain"],
        "real_wiring": False, "frameworks": [], "local_app": False,  # 真大腦的接線與本機模式的程式都沒有被載入
        "web_from": str(ROOT / "src" / "pharma_reg_web" / "__init__.py"),
    }
    assert result.stderr.strip() == "" and list(tmp_path.iterdir()) == []


def test_the_project_is_laid_out_the_way_the_hosting_documentation_describes():
    """每一項都對應 Vercel 官方文件寫明的事；文件沒寫的，這個專案就不依賴。"""
    entry = (ROOT / "asgi.py").read_text(encoding="utf-8")
    # 入口：專案根目錄的 asgi.py，最上層有一個叫 app 的變數
    assert re.search(r"^app = create_hosted_app\(", entry, flags=re.M)
    assert 'sys.path.insert(0, str(ROOT / "src"))' in entry  # 不假設專案已經被安裝
    assert "ROOT / \"data\"" in entry and "ROOT / \"examples\"" in entry  # 不依賴啟動時所在的資料夾
    for forbidden in ("environ", "getenv", "brain_langchain", "allow_real", "create_app("):
        assert forbidden not in entry, forbidden
    # 文件列出的入口檔名只有這一個，免得平台選錯
    candidates = ("app.py", "index.py", "server.py", "main.py", "wsgi.py", "asgi.py")
    found = [str(path.relative_to(ROOT)) for folder in (ROOT, ROOT / "src", ROOT / "app") if folder.is_dir()
             for name in candidates if (path := folder / name).is_file()]
    assert found == ["asgi.py"]
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "vercel" not in project.get("tool", {}) and "app" not in project["project"]["scripts"]
    # Python 版本：平台支援 3.12、3.13、3.14
    assert (ROOT / ".python-version").read_text(encoding="utf-8").strip() in ("3.12", "3.13", "3.14")
    assert project["project"]["requires-python"] == ">=3.11"
    # 相依：線上示範用到的都在預設相依裡；選用套件（真的模型用的）不需要
    declared = {re.split(r"[<>=!~ ]", item, maxsplit=1)[0] for item in project["project"]["dependencies"]}
    assert declared == {"mcp", "httpx", "starlette", "uvicorn"}
    # 沒有非必要的平台設定檔；有的話每一行都要有文件依據
    assert not (ROOT / "vercel.json").exists() and not (ROOT / "public").exists() and not (ROOT / "api").exists()
    # 範例與法規快照都在版本庫裡（平台會把專案的檔案一起打包）
    for needed in ("data/status.json", "examples/sample-sop", "examples/manual-test/documents", "examples/answer-key"):
        assert (ROOT / needed).exists(), needed


@pytest.fixture
def launched(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import uvicorn

    seen: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: seen.update(app=app, **options))
    monkeypatch.setattr(web_cli.webbrowser, "open", lambda *args: seen.setdefault("opened", args))
    monkeypatch.setattr(web_cli, "_port_is_free", lambda port: True)
    seen["arguments"] = ["--data", str(ROOT / "data"), "--examples", str(ROOT / "examples"), "--no-open"]
    return seen


def test_the_hosted_mode_can_be_previewed_on_this_computer_only(
    launched: dict[str, Any], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv(KEY_ENV, "test-key")
    assert web_cli.main([*launched["arguments"], "--hosted"]) == 0
    assert launched["host"] == "127.0.0.1" and launched["port"] == 8765 and "opened" not in launched
    out = capsys.readouterr().out
    assert "線上示範模式" in out and "http://127.0.0.1:8765" in out and "只有這台電腦連得到" in out and "test-key" not in out
    browser = Browser(launched["app"])
    config = browser.get("/api/config").json()
    assert config["mode"] == "hosted" and config["brain"] == {"real": {"available": False}} and len(config["examples"]) == 5
    assert PUBLIC_NOTICE in browser.get("/").text and browser.get("/api/runs").status_code == 404
    # 線上示範模式沒有真的模型：兩個旗標不能一起用
    with pytest.raises(SystemExit) as stop:
        web_cli.main([*launched["arguments"], "--hosted", "--allow-real-brain"])
    assert stop.value.code == 2 and "不能和 --allow-real-brain 一起用" in capsys.readouterr().err
    # 沒加 --hosted 就是原本的本機測試頁面
    assert web_cli.main(launched["arguments"]) == 0
    assert Browser(launched["app"]).get("/api/config").json()["mode"] == "local"


def test_the_estimate_matches_the_command_line():
    _, browser = make()
    text = (ROOT / "examples" / "sample-sop" / "SOP-MF-014_設備清潔與人員衛生管理作業程序.md").read_text(encoding="utf-8")
    data = post(browser, "/api/estimate", {"document": SAMPLE, "agencies": ["FDA"], "note": "外銷美國"}).json()
    expected = estimating.estimate(load_settings(), Corpus(ROOT / "data"), text, "外銷美國", ("FDA",))
    assert set(data) == {"document_name", "model", "effort", "plan", "text"}
    assert data["plan"] == expected and data["text"] == estimating.render(expected)
