"""線上示範網站的後端：放到網路上、任何人都打得開的那一個。

它和本機測試頁面（app.py）是同一個頁面、同一套比對流程，但有幾件事刻意不同：

- **伺服器不存任何東西。** 不寫檔、沒有「之前跑過的測試」、沒有設定的覆寫檔。上傳的文件只在處理那一次
  請求時留在記憶體裡；這個檔案裡沒有任何一行會把文件、補充說明或報告的內容印出來或寫進日誌。
- **一次比對在同一個請求裡跑完。** 進度用串流一則一則送回去（就是流程發出的 ProgressEvent，加上每一批判定完的
  結果），最後一則帶著完整的報告、Markdown 文字與範例文件的評分。不靠背景工作，也不靠下一個請求讀得到上一個請求留下的東西。
- **只有假大腦。** 真的模型在這裡是寫死關掉的：不看環境變數、不管請求怎麼寫，而且這個檔案根本不載入
  真大腦的接線。
- **設定只影響自己。** 訪客調整的設定存在他自己的瀏覽器裡，每次比對時連同文件一起送來，照樣整份交給
  parse_settings 檢查；鎖住的三個步驟照樣改不動。
- **沒有「一次只跑一個」。** 每個請求各跑各的，沒有共用的狀態。
- **不寫死網址。** 用什麼網域都可以；執行比對的請求必須來自這個網站自己的頁面（同源）。

介面（頁面只透過這些和後端溝通）：

    GET    /api/config            頁面一開始要知道的事
    GET    /api/examples/{編號}   內建範例文件的內容
    POST   /api/estimate          估算如果用真的模型要呼叫幾次（不呼叫任何模型）
    POST   /api/compare           跑一次比對：串流送回進度，最後一則是結果
    GET    /api/settings          網站預設的設定與每一項的說明
    POST   /api/settings/check    檢查訪客的設定（不儲存；通過了由瀏覽器自己存）
    POST   /api/word/extract      把上傳的 Word 取成純文字（只在記憶體裡）
    POST   /api/word/export       把編輯器裡的文字組成 Word，審查意見寫成註解（只在記憶體裡）
    POST   /api/word/annotate     把改過的段落寫回訪客自己送來的原檔，審查意見寫成註解（只在記憶體裡）
"""

from __future__ import annotations

import queue
import sys
import threading
import traceback
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from pharma_reg_compare import estimate as estimating
from pharma_reg_compare import pipeline
from pharma_reg_compare.brain import Brain, BrainError, FakeBrain
from pharma_reg_compare.corpus import Corpus, CorpusError
from pharma_reg_compare.pipeline import MAX_DOCUMENT_CHARACTERS, Job, PipelineError
from pharma_reg_compare.report import render_markdown
from pharma_reg_compare.settings import Settings, SettingsError, changes_from_default, load_settings

from . import __version__
from .common import (
    ACCEPTED_EXTENSIONS, EXAMPLES, EXCEPTION_HANDLERS, MAX_NOTE_CHARACTERS, MORE_EXAMPLES, NAME_AGENCY_ON_THE_PAGE,
    STATIC, STREAM_HEADERS, Documents, Problem, SameOriginGuard, annotate_word, export_word, extract_handler, frame,
    read_json, utc_now,
)
from .overrides import describe_settings, scope_sizes, settings_from_document

PROJECT_URL = "https://github.com/dorislai/pharma-regulatory"
AUTHOR = "Doris Lai"

# 首頁上傳區旁邊一定要有的那一行提醒（寫在伺服器送出的 HTML 裡，不靠頁面的程式）
PUBLIC_NOTICE = "示範網站：請勿上傳機密文件，內容不會被儲存。目前的判定是示範用，不是真的。"
DEMO_VERDICT_NOTICE = "目前的判定是示範用，不是真的。"
VISITOR_SETTINGS = "訪客在自己的瀏覽器裡調整的設定"  # 報告裡「設定是從哪裡來的」那一欄
STOP_WAIT_SECONDS = 30  # 訪客中途離開時，最多等流程收尾多久

# 一次比對最多幾條條文。訪客可以在設定裡把範圍勾得很大（21 CFR 有兩百多個 Part、八千多條），
# 公開的網站不能讓一個請求把整份法規都讀進來，也不能讓最後那一則回應大到送不出去。
# 取 400 的理由（2026-12-02 用假大腦實測；回應是串流，但最後一則帶著整份報告）：
# - 夠用：預設的範圍是 75 條；21 CFR 最大的一個 Part（Part 520）是 320 條，任何單獨一個 Part 都放得下。
# - 回應的大小是真正的限制：代管平台一次回應的上限是 4.5 MB。最後那一則（整份報告）400 條一般約 1.4 MB，
#   挑文字最密的 Part 湊滿 400 條也只有 1.5 MB；800 條是 2.8～3.0 MB，1200 條就到 4.5 MB 了。
#   邊比對邊送的每一批結果（和報告裡的是同一份內容）會讓整個回應變大：2026-12-04 實測 400 條左右一般約 1.6 MB，
#   最密的約 2.6 MB（上限的六成）。800 條加上這一部分就會超過上限。
# - 時間不是問題：400 條伺服器約 0.1～0.3 秒，瀏覽器收下並畫出報告約 0.2 秒；800 條兩邊都還在 0.5 秒以內。
MAX_CLAUSES = 400

VENDOR_SCRIPTS = ("jszip.min.js", "docx-preview.min.js")  # 頁面顯示 Word 時才載入；說明在 static/vendor/README.md
SHRINK_SCOPE = "請到右上角的「設定」，把「對照哪些法規」勾選的範圍縮小之後再試一次。"


class _Stopped(Exception):
    """訪客已經離開，這一次比對不用再跑下去了。"""


def hosted_page(html: str) -> str:
    """把共用的頁面範本換成線上示範網站的樣子。

    在伺服器這一端就換好（不是等頁面的程式載入之後才換），所以「示範網站：請勿上傳機密文件…」那一行
    一打開就看得到。範本裡只給本機用的區塊會被藏起來，只給線上用的區塊會被打開。
    """
    footer = f'<p><a href="{PROJECT_URL}" rel="noopener noreferrer">GitHub 上的專案</a>・作者：{AUTHOR}</p>'

    swaps = (
        ('data-only="hosted" hidden', 'data-only="hosted"'),
        ('data-only="local"', 'data-only="local" hidden'),
        ('<body data-mode="local">', '<body data-mode="hosted">'),
        ("<title>法規比對　本機測試頁面</title>", "<title>法規比對</title>"),
        ("<!-- hosted-footer -->", footer),
    )
    for old, new in swaps:
        if old not in html:
            raise RuntimeError(f"頁面範本和線上示範模式對不起來：找不到 {old!r}。")
        html = html.replace(old, new)
    for sentence in (PUBLIC_NOTICE, DEMO_VERDICT_NOTICE):
        if sentence not in html:
            raise RuntimeError(f"頁面範本裡少了一定要有的那句話：{sentence}")
    return html


def _note_crash(exc: BaseException) -> None:
    """沒有預期到的錯誤：只記下錯誤的種類與發生在程式的哪幾行，不記錯誤訊息（訊息裡可能帶著請求的內容）。"""
    frames = traceback.extract_tb(exc.__traceback__)[-4:]
    where = " < ".join(f"{Path(item.filename).name}:{item.lineno} {item.name}" for item in reversed(frames))
    print(f"unexpected {type(exc).__name__} at {where}", file=sys.stderr, flush=True)


def _safely(handler: Callable[[Request], Awaitable[Response]]) -> Callable[[Request], Awaitable[Response]]:
    """沒有預期到的錯誤也用一句白話回答，不讓訪客看到空白頁或一串英文。"""

    async def wrapped(request: Request) -> Response:
        try:
            return await handler(request)
        except Problem:
            raise
        except Exception as exc:
            _note_crash(exc)
            raise Problem(500, f"網站發生沒有預期到的錯誤（{type(exc).__name__}）。請稍後再試一次。") from None

    return wrapped


def create_hosted_app(
    *,
    data: Path | str = Path("data"),
    examples: Path | str = Path("examples"),
    fake_brain: Callable[[], Brain] = FakeBrain,
    clock: Callable[[], datetime] = utc_now,
) -> Starlette:
    """組出線上示範網站的應用程式。fake_brain 與 clock 只給測試用。

    這裡沒有「真的模型」的參數：這個模式裡它不存在。
    """
    documents = Documents(examples, EXAMPLES + MORE_EXAMPLES, "請改用「上傳檔案」或「貼上文字」。")
    page = hosted_page((STATIC / "index.html").read_text(encoding="utf-8")).encode("utf-8")
    assets = {
        "app.css": ((STATIC / "app.css").read_bytes(), "text/css; charset=utf-8"),
        "app.js": ((STATIC / "app.js").read_bytes(), "text/javascript; charset=utf-8"),
    }
    # 顯示 Word 用的兩個第三方程式庫（固定版本，跟著專案放在 static/vendor/）：一樣是啟動時讀進記憶體、照名字送出
    vendor = {name: ((STATIC / "vendor" / name).read_bytes(), "text/javascript; charset=utf-8") for name in VENDOR_SCRIPTS}

    # ── 共用的小工具 ────────────────────────────────────────────

    def load_corpus() -> Corpus:
        try:
            return Corpus(data)
        except CorpusError as exc:
            raise Problem(503, f"法規快照讀不到，沒辦法比對。{exc}") from exc

    def default_settings() -> Settings:
        try:
            return load_settings()
        except SettingsError as exc:
            raise Problem(500, f"網站內建的設定有問題，沒辦法比對：{exc}") from exc

    def settings_for(body: dict[str, Any], checking: bool) -> Settings:
        """這一次請求要用的設定：訪客有帶就檢查之後用他的，沒帶就用網站的預設。

        checking：訪客正在設定頁面上檢查（訊息只說哪裡不對）；否則是比對或估算時帶來的（訊息還要說怎麼排除）。
        """
        default = default_settings()
        document = body.get("settings")
        if document is None:
            return default
        try:
            settings, _ = settings_from_document(document, version=f"{default.config_version}+browser",
                                                 origin=VISITOR_SETTINGS)
        except SettingsError as exc:
            if checking:
                raise Problem(422, f"設定沒有通過檢查：{exc}") from exc
            raise Problem(422, f"你在這台瀏覽器存的設定沒有通過檢查：{exc} "
                               "請到「設定」修正後重新儲存，或按「恢復預設」。") from exc
        if not changes_from_default(settings):
            return default  # 和預設一模一樣就當作沒有調整
        if checking:
            # 存設定的時候就先說：光是對照某一個機構就超過上限的範圍，存了也跑不動
            try:
                sizes = scope_sizes(settings, Corpus(data))
            except CorpusError:
                sizes = {}
            for code, size in sizes.items():
                if size is not None and size > MAX_CLAUSES:
                    raise Problem(422, f"設定沒有通過檢查：對照 {code} 勾選的範圍共有 {size:,} 條條文，"
                                       f"超過這個網站一次最多比對 {MAX_CLAUSES:,} 條的上限。請少勾幾個範圍再儲存。")
        return settings

    def compare_stream(job: Job, score: Callable[[dict[str, Any]], dict[str, Any]] | None) -> Iterator[str]:
        """跑一次比對，邊跑邊把進度送出去，最後送結果。全部發生在這一個請求裡。"""
        waiting: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        gone = threading.Event()  # 訪客離開了

        def on_event(event: pipeline.ProgressEvent) -> None:
            if gone.is_set():
                raise _Stopped
            waiting.put(("progress", event.as_dict()))

        def on_findings(entries: list[dict[str, Any]]) -> None:  # 每一批判定完的結果，原樣轉送給頁面
            if gone.is_set():
                raise _Stopped
            waiting.put(("findings", {"clauses": entries}))

        def work() -> None:
            failed = {"status": "failed", "run": None, "report": None, "markdown": None, "score": None}
            try:
                report = pipeline.run(job)
                result: dict[str, Any] | None = {
                    "status": "finished", "error": None, "run": None, "report": report,
                    "markdown": render_markdown(report) if job.settings.write_markdown else None,
                    "score": score(report) if score is not None else None,
                }
            except _Stopped:
                result = None
            except (PipelineError, CorpusError, BrainError, SettingsError) as exc:
                result = {**failed, "error": str(exc)}
            except Exception as exc:  # 沒有預期到的錯誤也要讓頁面看得到，不能讓它一直停在「進行中」
                _note_crash(exc)
                result = {**failed, "error": f"程式發生沒有預期到的錯誤（{type(exc).__name__}）。"}
            waiting.put(("done", result))

        job.on_event = on_event
        job.on_findings = on_findings
        worker = threading.Thread(target=work, name="compare", daemon=True)
        worker.start()
        try:
            number = 0
            while True:
                kind, payload = waiting.get()
                if kind == "done":
                    if payload is not None:
                        yield frame("done", payload)
                    return
                if kind == "findings":
                    yield frame("findings", payload)  # 沒有編號：線上示範斷了就重來，不會接回去
                    continue
                number += 1
                yield frame("progress", payload, number)
        finally:
            # 回應結束時（正常跑完，或訪客中途關掉頁面）流程也跟著收尾，不留在背景繼續跑
            gone.set()
            worker.join(STOP_WAIT_SECONDS)

    # ── 頁面 ────────────────────────────────────────────────────

    async def index(request: Request) -> Response:
        return Response(page, media_type="text/html; charset=utf-8")

    async def asset(request: Request) -> Response:
        found = assets.get(request.path_params["name"])
        if found is None:
            raise Problem(404, "沒有這個位址。")
        return Response(found[0], media_type=found[1])

    async def vendor_asset(request: Request) -> Response:
        found = vendor.get(request.path_params["name"])
        if found is None:
            raise Problem(404, "沒有這個位址。")
        return Response(found[0], media_type=found[1])

    # ── 介面 ────────────────────────────────────────────────────

    async def get_config(request: Request) -> Response:
        settings_problem = snapshot_problem = None
        try:
            settings: Settings | None = load_settings()
        except SettingsError as exc:
            settings, settings_problem = None, f"網站內建的設定有問題：{exc}"
        try:
            Corpus(data)
        except CorpusError as exc:
            snapshot_problem = str(exc)
        return JSONResponse({
            "mode": "hosted",
            "version": __version__,
            "steps": [{"code": code, "name": name} for code, name in pipeline.STEPS],
            "brain": {"real": {"available": False}},  # 寫死：線上示範網站沒有真的模型
            "examples": documents.listing(),
            "accepted_extensions": list(ACCEPTED_EXTENSIONS),
            "max_document_characters": MAX_DOCUMENT_CHARACTERS,
            "max_note_characters": MAX_NOTE_CHARACTERS,
            "max_clauses": MAX_CLAUSES,
            "agencies": [{"code": code, "name": agency.name} for code, agency in (settings.agencies.items() if settings else [])],
            "settings": None if settings is None else {
                "using": "default", "config_version": settings.config_version, "override_file": None,
            },
            "settings_problem": settings_problem,
            "snapshot_problem": snapshot_problem,
            "running": None,
            "output_folder": None,
            "project": {"url": PROJECT_URL, "author": AUTHOR},
        })

    async def get_example(request: Request) -> Response:
        return JSONResponse(documents.preview(request.path_params["example_id"]))

    async def post_estimate(request: Request) -> Response:
        body = await read_json(request)
        settings = settings_for(body, checking=False)
        name, text, note, agencies = documents.read_inputs(body, settings)
        corpus = load_corpus()
        codes = agencies or tuple(settings.agencies)
        sizes = scope_sizes(settings, corpus)
        if all(sizes.get(code) is not None for code in codes) and sum(sizes[code] for code in codes) > MAX_CLAUSES:
            raise Problem(422, f"照目前的設定要比對 {sum(sizes[code] for code in codes):,} 條條文，"
                               f"超過這個網站一次最多 {MAX_CLAUSES:,} 條的上限。{SHRINK_SCOPE}")
        try:
            plan = estimating.estimate(settings, corpus, text, note, agencies)
        except CorpusError as exc:
            raise Problem(409, f"照目前的設定取不到條文：{exc}") from exc
        return JSONResponse({"document_name": name, "model": settings.model, "effort": settings.effort,
                             "plan": plan, "text": estimating.render(plan)})

    async def post_compare(request: Request) -> Response:
        body = await read_json(request)
        if body.get("brain", "fake") != "fake":
            raise Problem(403, "線上示範網站只有示範用的假大腦，沒有開放真的模型。")
        settings = settings_for(body, checking=False)
        name, text, note, agencies = documents.read_inputs(body, settings)
        job = Job(document_name=name, document_text=text, settings=settings, brain=fake_brain(), corpus=load_corpus(),
                  note=note, agencies=agencies, clock=clock, name_agency_by=NAME_AGENCY_ON_THE_PAGE,
                  max_clauses=MAX_CLAUSES, too_many_clauses_hint=SHRINK_SCOPE)
        return StreamingResponse(compare_stream(job, documents.scorer_for(text)),
                                 media_type="text/event-stream", headers=STREAM_HEADERS)

    def describe(current: Settings) -> dict[str, Any]:
        try:
            corpus: Corpus | None = Corpus(data)
        except CorpusError:
            corpus = None
        using = "browser" if changes_from_default(current) else "default"
        return describe_settings(current, default_settings(), corpus, using=using, max_clauses=MAX_CLAUSES)

    async def get_settings(request: Request) -> Response:
        return JSONResponse(describe(default_settings()))

    async def check_settings(request: Request) -> Response:
        """檢查訪客的設定，回傳設定頁面要顯示的全部資料。伺服器不存；通過了由瀏覽器自己存。"""
        body = await read_json(request)
        return JSONResponse(describe(settings_for(body, checking=True)))

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/static/{name}", asset),
            Route("/static/vendor/{name}", vendor_asset),
            Route("/api/config", _safely(get_config)),
            Route("/api/examples/{example_id}", _safely(get_example)),
            Route("/api/estimate", _safely(post_estimate), methods=["POST"]),
            Route("/api/compare", _safely(post_compare), methods=["POST"]),
            Route("/api/settings", _safely(get_settings)),
            Route("/api/settings/check", _safely(check_settings), methods=["POST"]),
            Route("/api/word/extract", _safely(extract_handler(documents)), methods=["POST"]),
            Route("/api/word/export", _safely(export_word), methods=["POST"]),
            Route("/api/word/annotate", _safely(annotate_word), methods=["POST"]),
        ],
        exception_handlers=EXCEPTION_HANDLERS,
    )
    app.add_middleware(SameOriginGuard)
    return app
