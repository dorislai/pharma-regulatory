"""本機測試頁面的後端：一個只給這台電腦用的小型網頁伺服器。

（放到網路上的線上示範網站是另一個後端，在 hosted.py；兩邊共用的部分在 common.py。）

頁面（static/）只透過下面這些介面和後端溝通：

    GET    /api/config                    頁面一開始要知道的事：有哪些範例、能不能用真的模型、目前的設定狀態
    GET    /api/examples/{編號}           內建範例文件的內容（給頁面預覽）
    POST   /api/estimate                  估算用真的模型要呼叫幾次（不呼叫任何模型）
    POST   /api/compare                   開始一次比對，並在同一個回應裡串流送回進度與結果（頁面用的是這個）
    POST   /api/word/extract              把上傳的 Word 取成純文字（不寫檔），頁面拿它去比對、在編輯器裡打開
    POST   /api/word/export               把編輯器裡的文字組成 Word，審查意見寫成 Word 的註解（不寫檔）
    POST   /api/word/annotate             把改過的段落寫回原本那一份 Word，審查意見寫成 Word 的註解（不寫檔）
    POST   /api/runs                      開始一次比對但不等結果（給腳本用；一次只能跑一個）
    GET    /api/runs                      之前跑過的測試
    GET    /api/runs/{編號}               某一次比對的狀態與進度事件
    GET    /api/runs/{編號}/events        進度的即時串流（Server-Sent Events；比對中還有每一批判定完的結果）
    GET    /api/runs/{編號}/report.json   報告（結構化資料）；加 ?download=1 變成下載
    GET    /api/runs/{編號}/report.md     報告（Markdown）
    GET    /api/settings                  目前生效的設定與每一項的說明
    PUT    /api/settings                  檢查並儲存設定（存到本機的覆寫檔）
    DELETE /api/settings                  恢復預設（刪掉覆寫檔）

安全上的考量（這是開在自己電腦上的工具，但瀏覽器同時也開著別的網站）：
- 只接受寫著本機位址的請求（Host 檢查），別的網站沒辦法假裝成這個頁面。
- 會改變狀態的請求必須是 JSON，而且來源必須是這個頁面自己；別的網站送不出這種請求。
- 回應都帶內容安全政策：頁面只能載入自己的檔案，載不了任何外部網站的資源。
- 真的模型有三道關卡：啟動時的旗標、環境變數裡的金鑰、每一次送出前的估算與勾選確認。
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from pharma_reg_compare import estimate as estimating
from pharma_reg_compare import pipeline
from pharma_reg_compare.brain import Brain, BrainError, FakeBrain
from pharma_reg_compare.brain_langchain import API_KEY_ENV, build_anthropic_brain
from pharma_reg_compare.cli import pick_engine
from pharma_reg_compare.corpus import Corpus, CorpusError
from pharma_reg_compare.pipeline import MAX_DOCUMENT_CHARACTERS, Job
from pharma_reg_compare.settings import Settings, SettingsError

from . import __version__
from .common import (
    ACCEPTED_EXTENSIONS, EXAMPLES, EXCEPTION_HANDLERS, MAX_NOTE_CHARACTERS, NAME_AGENCY_ON_THE_PAGE, SAMPLE_EXAMPLE,
    STATIC, STREAM_HEADERS, Documents, LocalGuard, Problem, annotate_word, export_word, extract_handler, frame, read_json,
    sha256, utc_now,
)
from .overrides import DEFAULT_OVERRIDE_FILE, SettingsStore, describe
from .runs import Busy, Run, RunManager

__all__ = ["API_KEY_ENV", "DEFAULT_PORT", "SAMPLE_EXAMPLE", "WebConfig", "create_app"]

DEFAULT_PORT = 8765

REAL_BRAIN_DATA_WARNING = "文件內容會送到模型供應商，請勿上傳真實機密文件。"
REAL_BRAIN_COST_WARNING = "使用真的模型會產生費用。下面的數字是粗估，實際費用以模型供應商的計算為準。"


@dataclass(frozen=True)
class WebConfig:
    data: Path = Path("data")                        # 法規快照
    out: Path = Path("compare-output")               # 報告寫到哪裡
    examples: Path = Path("examples")                # 內建範例
    settings_file: Path = Path(DEFAULT_OVERRIDE_FILE)  # 設定的覆寫檔
    port: int = DEFAULT_PORT
    allow_real_brain: bool = False                   # 啟動指令有沒有明確加上旗標


def create_app(
    config: WebConfig | None = None,
    *,
    environment: Mapping[str, str] | None = None,
    fake_brain: Callable[[], Brain] = FakeBrain,
    real_brain: Callable[..., Brain] | None = None,
    clock: Callable[[], datetime] = utc_now,
) -> Starlette:
    """組出本機測試頁面的應用程式。

    environment、fake_brain、real_brain、clock 只給測試用：換成替身，就不會真的建立模型連線。
    real_brain 不指定時用正式的接線（build_anthropic_brain）；它只在三道關卡都通過時才會被呼叫。
    """
    config = config or WebConfig()
    environment = os.environ if environment is None else environment
    store = SettingsStore(config.settings_file)
    manager = RunManager(config.out, clock)
    documents = Documents(config.examples, EXAMPLES, "請在專案資料夾裡啟動測試頁面。")
    uses_real_wiring = real_brain is None
    build_real = real_brain or (lambda settings: build_anthropic_brain(settings, environment=environment))

    # ── 共用的小工具 ────────────────────────────────────────────

    def real_brain_state() -> dict[str, Any]:
        """真的模型能不能用。要同時滿足：啟動指令加了旗標、環境變數裡有金鑰。"""
        if not config.allow_real_brain or not environment.get(API_KEY_ENV):
            return {"available": False}
        installed = not uses_real_wiring or importlib.util.find_spec("langchain_anthropic") is not None
        return {"available": True, "packages_installed": installed,
                "data_warning": REAL_BRAIN_DATA_WARNING, "cost_warning": REAL_BRAIN_COST_WARNING}

    def load_corpus() -> Corpus:
        try:
            return Corpus(config.data)  # 每次都重新讀：法規快照更新之後，不用重開伺服器
        except CorpusError as exc:
            raise Problem(503, f"法規快照讀不到，沒辦法比對。{exc}") from exc

    def load_settings_or_problem() -> Settings:
        try:
            return store.load()
        except SettingsError as exc:
            raise Problem(409, str(exc)) from exc

    def confirm_token(text: str, note: str, agencies: tuple[str, ...] | None, settings: Settings, corpus: Corpus) -> str:
        """把「看過的那一份估算」和「要送出的那一次比對」綁在一起：文件、說明、機構、設定、快照任何一樣變了都會不同。"""
        material = "\n".join([sha256(text), sha256(note), ",".join(agencies or ("auto",)),
                              settings.fingerprint, corpus.fingerprint])
        return sha256(material)[:32]

    def start_run(body: dict[str, Any]) -> Run:
        """檢查請求、選好大腦，在背景開始一次比對。有任何一項不對就丟出 Problem，什麼都不會開始。"""
        settings = load_settings_or_problem()
        name, text, note, agencies = documents.read_inputs(body, settings)
        corpus = load_corpus()

        choice = body.get("brain", "fake")
        if choice == "fake":
            brain = fake_brain()
        elif choice == "anthropic":
            if not real_brain_state()["available"]:
                raise Problem(403, "這個測試頁面沒有開放真的模型，只能用示範用的假大腦。要開放的話，啟動時要明確加上 "
                                   f"--allow-real-brain，而且這台電腦的環境變數 {API_KEY_ENV} 要有金鑰。")
            confirm = body.get("confirm")
            accepted = (
                isinstance(confirm, dict) and confirm.get("accept_cost") is True and confirm.get("accept_data_leaves") is True
                and confirm.get("token") == confirm_token(text, note, agencies, settings, corpus)
            )
            if not accepted:
                raise Problem(400, "用真的模型之前，要先看過這一次的估算，並勾選兩項確認（會產生費用、文件內容會送到模型供應商）。"
                                   "文件、補充說明、送審機構或設定有任何更動，都要重新估算。")
            try:
                brain = build_real(settings)
            except BrainError as exc:
                raise Problem(400, str(exc)) from exc
        else:
            raise Problem(400, "大腦只能選示範用的假大腦，或（有開放時）真的模型。")

        job = Job(document_name=name, document_text=text, settings=settings, brain=brain, corpus=corpus,
                  note=note, agencies=agencies, clock=clock, name_agency_by=NAME_AGENCY_ON_THE_PAGE)
        try:
            return manager.start(job, pick_engine("auto"), documents.scorer_for(text))
        except Busy as exc:
            raise Problem(
                409,
                f"已經有一個比對在進行中（{exc.running.document_name}，{exc.running.started_at} 開始）。"
                "這個測試頁面一次只跑一個，請等它跑完再開始下一個。",
                running=exc.running.id,
            ) from exc

    # ── 頁面 ────────────────────────────────────────────────────

    async def index(request: Request) -> Response:
        return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")

    # ── 介面 ────────────────────────────────────────────────────

    async def get_config(request: Request) -> Response:
        problem = None
        try:
            settings = store.load()
        except SettingsError as exc:
            settings, problem = None, str(exc)
        try:
            Corpus(config.data)
            snapshot_problem = None
        except CorpusError as exc:
            snapshot_problem = str(exc)
        running = manager.running()
        real = real_brain_state()
        if real["available"] and settings is not None:
            real.update(model=settings.model, effort=settings.effort)
        return JSONResponse({
            "mode": "local",
            "version": __version__,
            "steps": [{"code": code, "name": name} for code, name in pipeline.STEPS],
            "brain": {"real": real},
            "examples": documents.listing(),
            "accepted_extensions": list(ACCEPTED_EXTENSIONS),
            "max_document_characters": MAX_DOCUMENT_CHARACTERS,
            "max_note_characters": MAX_NOTE_CHARACTERS,
            "max_clauses": None,  # 本機不設一次比對的條文上限（設定頁面會提醒範圍太大的後果）
            "agencies": [{"code": code, "name": agency.name} for code, agency in (settings.agencies.items() if settings else [])],
            "settings": None if settings is None else {
                "using": "override" if store.exists() else "default",
                "config_version": settings.config_version,
                "override_file": store.name,
            },
            "settings_problem": problem,
            "snapshot_problem": snapshot_problem,
            "running": running.id if running else None,
            "output_folder": (Path(config.out) / manager.folder.name).as_posix(),
        })

    async def get_example(request: Request) -> Response:
        return JSONResponse(documents.preview(request.path_params["example_id"]))

    async def post_estimate(request: Request) -> Response:
        body = await read_json(request)
        settings = load_settings_or_problem()
        name, text, note, agencies = documents.read_inputs(body, settings)
        corpus = load_corpus()
        try:
            plan = estimating.estimate(settings, corpus, text, note, agencies)
        except CorpusError as exc:
            raise Problem(409, f"照目前的設定取不到條文：{exc}") from exc
        return JSONResponse({
            "document_name": name,
            "model": settings.model,
            "effort": settings.effort,
            "plan": plan,
            "text": estimating.render(plan),
            "confirm_token": confirm_token(text, note, agencies, settings, corpus),
            "data_warning": REAL_BRAIN_DATA_WARNING,
            "cost_warning": REAL_BRAIN_COST_WARNING,
        })

    async def post_run(request: Request) -> Response:
        run = start_run(await read_json(request))
        return JSONResponse({"run": run.public()}, status_code=202)

    async def follow(run: Run, sent: int, last: Callable[[str, str | None], dict[str, Any]]) -> AsyncIterator[str]:
        """把一次比對的進度一則一則送出去，跑完時送最後一則。事件就是流程發出的 ProgressEvent，沒有另外加工。

        每一批判定完的結果（流程的 on_findings）也原樣轉送（findings，沒有編號；接回來時從頭再送一次，
        頁面用每一筆判定的編號認得已經有的）。
        """
        shared = 0
        while True:
            batches = run.findings_since(shared)  # 先讀這個再讀進度：這裡的每一批都排在讀到的進度之內
            events, status, error = run.since(sent)
            for event in events:
                while batches and batches[0][0] <= sent:  # 照原本的先後：那一批在這則進度之前送來
                    shared += 1
                    yield frame("findings", {"clauses": batches.pop(0)[1]})
                sent += 1
                yield frame("progress", event, sent)
            for _, entries in batches:
                shared += 1
                yield frame("findings", {"clauses": entries})
            if status != "running":
                for _, entries in run.findings_since(shared):  # 最後一次讀進度之前剛好又判定完的那幾批
                    shared += 1
                    yield frame("findings", {"clauses": entries})
                yield frame("done", last(status, error))
                return
            await asyncio.sleep(0.05)

    async def post_compare(request: Request) -> Response:
        """開始一次比對，並在同一個回應裡把進度與結果送回來。和線上示範網站是同一種回應，所以頁面只有一套寫法。

        比對仍然在背景執行、報告仍然存進輸出資料夾：中途關掉頁面，它還是會跑完，之後可以從「之前跑過的測試」打開。
        """
        run = start_run(await read_json(request))
        return StreamingResponse(follow(run, 0, lambda status, error: manager.outcome(run.id)),
                                 media_type="text/event-stream", headers=STREAM_HEADERS)

    async def get_runs(request: Request) -> Response:
        return JSONResponse({"runs": manager.history()})

    def find_run(request: Request) -> dict[str, Any]:
        record = manager.get(request.path_params["run_id"])
        if record is None:
            raise Problem(404, "找不到這一次比對的紀錄。")
        return record

    async def get_run(request: Request) -> Response:
        return JSONResponse({"run": find_run(request)})

    async def get_run_events(request: Request) -> Response:
        """即時送出某一次比對的進度（重新整理頁面之後接回正在跑的那一次，或重播以前跑完的）。"""
        record = find_run(request)
        last = request.headers.get("last-event-id", "")
        sent = int(last) if last.isdigit() else 0
        live = manager.live(record["id"])

        async def replay() -> AsyncIterator[str]:  # 以前跑完的：把存下來的事件一次送完
            for number, event in enumerate(record.get("events", [])[sent:], start=sent + 1):
                yield frame("progress", event, number)
            yield frame("done", {"status": record["status"], "error": record.get("error")})

        stream = replay() if live is None else follow(live, sent, lambda status, error: {"status": status, "error": error})
        return StreamingResponse(stream, media_type="text/event-stream", headers=STREAM_HEADERS)

    async def get_report(request: Request) -> Response:
        kind = request.path_params["kind"]
        record = find_run(request)
        path = manager.file(record["id"], kind)
        if path is None:
            if kind == "md" and record["status"] == "finished":
                raise Problem(404, "這一次比對沒有 Markdown 報告（設定裡把「另外寫一份 Markdown 報告」關掉了）。")
            raise Problem(404, "這一次比對沒有報告（可能還在進行中，或沒有跑完）。")
        media = "application/json" if kind == "json" else "text/markdown; charset=utf-8"
        headers = {}
        if request.query_params.get("download"):
            stem = PurePosixPath(record["document_name"]).stem or "文件"
            headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(f'{stem}.compare-report.{kind}')}"
        return FileResponse(path, media_type=media, headers=headers)

    async def get_settings(request: Request) -> Response:
        try:
            corpus = Corpus(config.data)
        except CorpusError:
            corpus = None
        return JSONResponse(describe(store, corpus))

    async def put_settings(request: Request) -> Response:
        body = await read_json(request)
        if manager.running() is not None:
            raise Problem(409, "有一個比對正在進行中。請等它跑完再改設定，免得弄不清楚那一次用的是哪一份設定。")
        try:
            saved = store.save(body.get("settings"), clock())
        except SettingsError as exc:
            raise Problem(422, f"設定沒有通過檢查，沒有儲存：{exc}") from exc
        except OSError as exc:
            raise Problem(500, f"設定寫不進 {store.name}：{exc.strerror or exc}") from exc
        return JSONResponse({"saved": True, "using": "override" if store.exists() else "default",
                             "config_version": saved.config_version})

    async def delete_settings(request: Request) -> Response:
        if manager.running() is not None:
            raise Problem(409, "有一個比對正在進行中。請等它跑完再恢復預設。")
        return JSONResponse({"reset": True, "had_override": store.reset()})

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/api/config", get_config),
            Route("/api/examples/{example_id}", get_example),
            Route("/api/estimate", post_estimate, methods=["POST"]),
            Route("/api/compare", post_compare, methods=["POST"]),
            Route("/api/runs", post_run, methods=["POST"]),
            Route("/api/runs", get_runs),
            Route("/api/runs/{run_id}", get_run),
            Route("/api/runs/{run_id}/events", get_run_events),
            Route("/api/runs/{run_id}/report.{kind}", get_report),
            Route("/api/settings", get_settings),
            Route("/api/settings", put_settings, methods=["PUT"]),
            Route("/api/settings", delete_settings, methods=["DELETE"]),
            Route("/api/word/extract", extract_handler(documents), methods=["POST"]),
            Route("/api/word/export", export_word, methods=["POST"]),
            Route("/api/word/annotate", annotate_word, methods=["POST"]),
            Mount("/static", StaticFiles(directory=STATIC), name="static"),
        ],
        exception_handlers=EXCEPTION_HANDLERS,
    )
    app.state.manager = manager
    app.state.store = store
    app.state.config = config
    app.add_middleware(LocalGuard, port=config.port)
    return app
