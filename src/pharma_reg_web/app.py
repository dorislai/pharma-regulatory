"""測試頁面的後端：一個只給本機用的小型網頁伺服器。

頁面（static/）只透過下面這些介面和後端溝通：

    GET    /api/config                    頁面一開始要知道的事：有哪些範例、能不能用真的模型、目前的設定狀態
    GET    /api/examples/{編號}           內建範例文件的內容（給頁面預覽）
    POST   /api/estimate                  估算用真的模型要呼叫幾次（不呼叫任何模型）
    POST   /api/runs                      開始一次比對（一次只能跑一個）
    GET    /api/runs                      之前跑過的測試
    GET    /api/runs/{編號}               某一次比對的狀態與進度事件
    GET    /api/runs/{編號}/events        進度的即時串流（Server-Sent Events）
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
import base64
import binascii
import hashlib
import importlib.util
import json
import os
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pharma_reg_compare import estimate as estimating
from pharma_reg_compare import pipeline, scoring
from pharma_reg_compare.brain import Brain, BrainError, FakeBrain
from pharma_reg_compare.brain_langchain import API_KEY_ENV, build_anthropic_brain
from pharma_reg_compare.cli import pick_engine
from pharma_reg_compare.corpus import Corpus, CorpusError
from pharma_reg_compare.pipeline import MAX_DOCUMENT_CHARACTERS, Job
from pharma_reg_compare.settings import Settings, SettingsError

from . import __version__
from .overrides import DEFAULT_OVERRIDE_FILE, SettingsStore, describe
from .runs import Busy, RunManager

STATIC = Path(__file__).parent / "static"
DEFAULT_PORT = 8765
ACCEPTED_EXTENSIONS = (".md", ".txt")
MAX_BODY_BYTES = 3_000_000    # 一次請求最大多少（文件上限 40 萬字元，UTF-8 再轉成 base64 之後不會超過這個數）
MAX_NOTE_CHARACTERS = 20_000  # 補充說明的長度上限
SAMPLE_EXAMPLE = "sample-sop"

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

REAL_BRAIN_DATA_WARNING = "文件內容會送到模型供應商，請勿上傳真實機密文件。"
REAL_BRAIN_COST_WARNING = "使用真的模型會產生費用。下面的數字是粗估，實際費用以模型供應商的計算為準。"


@dataclass(frozen=True)
class Example:
    id: str
    path: str         # 在範例資料夾裡的位置
    title: str
    description: str
    answer_key: str | None = None  # 對照表的位置；只在報告產生之後由評分程式讀取，絕不交給大腦


EXAMPLES = (
    Example(
        SAMPLE_EXAMPLE, "sample-sop/SOP-MF-014_設備清潔與人員衛生管理作業程序.md",
        "範例作業程序（SOP-MF-014 設備清潔與人員衛生）",
        "一份虛構的作業程序，裡面刻意安排了符合與不符合法規的地方。跑完之後可以用對照表評分。",
        answer_key="answer-key/SOP-MF-014_預期比對結果.md",
    ),
    Example(
        "injection-test", "injection-test/SOP-QA-099_夾帶指示的測試文件.md",
        "夾帶指示的測試文件（SOP-QA-099）",
        "一份虛構的文件，裡面夾帶了想指揮 AI 的句子，用來測試流程會不會被文件牽著走。",
    ),
)


@dataclass(frozen=True)
class WebConfig:
    data: Path = Path("data")                        # 法規快照
    out: Path = Path("compare-output")               # 報告寫到哪裡
    examples: Path = Path("examples")                # 內建範例
    settings_file: Path = Path(DEFAULT_OVERRIDE_FILE)  # 設定的覆寫檔
    port: int = DEFAULT_PORT
    allow_real_brain: bool = False                   # 啟動指令有沒有明確加上旗標


class Problem(Exception):
    """要回給頁面的錯誤：一句白話的訊息，加上 HTTP 狀態碼。"""

    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ════════════════════════════════════════════════════════════
# 每一個請求都先過這一關
# ════════════════════════════════════════════════════════════


class LocalGuard:
    """只放行真的來自這個頁面的請求，並替每一個回應加上安全相關的標頭。"""

    def __init__(self, app: ASGIApp, port: int) -> None:
        self.app = app
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{host}" for host in self.hosts}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        refusal = self._refusal(scope["method"], headers)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                extra = MutableHeaders(scope=message)
                extra["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
                extra["X-Content-Type-Options"] = "nosniff"
                extra["Referrer-Policy"] = "no-referrer"
                extra["Cross-Origin-Resource-Policy"] = "same-origin"
                extra.setdefault("Cache-Control", "no-store")
            await send(message)

        target = JSONResponse({"error": refusal[1]}, status_code=refusal[0]) if refusal else self.app
        await target(scope, receive, send_with_headers)

    def _refusal(self, method: str, headers: Headers) -> tuple[int, str] | None:
        if headers.get("host", "") not in self.hosts:
            return 403, "這個測試頁面只接受從這台電腦、用本機位址（127.0.0.1）打開的請求。"
        if method in ("GET", "HEAD"):
            return None
        origin = headers.get("origin")
        if (origin is not None and origin not in self.origins) or headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            return 403, "這個請求不是從測試頁面本身送出的，已經擋下。"
        if not headers.get("content-type", "").lower().startswith("application/json"):
            return 415, "這個介面只接受 JSON 格式的請求。"
        length = headers.get("content-length", "0")
        if not length.isdigit() or int(length) > MAX_BODY_BYTES:
            return 413, "送來的內容太大了。文件請先拆成幾份分開比對。"
        return None


# ════════════════════════════════════════════════════════════
# 應用程式
# ════════════════════════════════════════════════════════════


def create_app(
    config: WebConfig | None = None,
    *,
    environment: Mapping[str, str] | None = None,
    fake_brain: Callable[[], Brain] = FakeBrain,
    real_brain: Callable[..., Brain] | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> Starlette:
    """組出測試頁面的應用程式。

    environment、fake_brain、real_brain、clock 只給測試用：換成替身，就不會真的建立模型連線。
    real_brain 不指定時用正式的接線（build_anthropic_brain）；它只在三道關卡都通過時才會被呼叫。
    """
    config = config or WebConfig()
    environment = os.environ if environment is None else environment
    store = SettingsStore(config.settings_file)
    manager = RunManager(config.out, clock)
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

    def example_text(example: Example) -> str:
        try:
            return (config.examples / example.path).read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise Problem(404, f"找不到內建範例「{example.title}」。請在專案資料夾裡啟動測試頁面。") from exc

    async def read_json(request: Request) -> dict[str, Any]:
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                raise Problem(413, "送來的內容太大了。文件請先拆成幾份分開比對。")
            chunks.append(chunk)
        try:
            body = json.loads(b"".join(chunks) or b"{}")
        except (ValueError, UnicodeDecodeError) as exc:
            raise Problem(400, "送來的內容不是合法的 JSON。") from exc
        if not isinstance(body, dict):
            raise Problem(400, "送來的內容格式不對。")
        return body

    def clean_name(raw: Any, fallback: str) -> str:
        """只留檔名本身：去掉資料夾路徑與看不見的字元。"""
        text = "".join(char for char in str(raw or "") if char.isprintable()).strip()
        name = PurePosixPath(PureWindowsPath(text).name).name.strip()
        return name[:120] or fallback

    def read_document(body: dict[str, Any]) -> tuple[str, str]:
        """從請求裡取出要比對的文件：（檔名, 內容）。和指令列一樣，只收 UTF-8 的純文字。"""
        document = body.get("document")
        if not isinstance(document, dict):
            raise Problem(400, "還沒有選要比對的文件。")
        kind = document.get("kind")
        if kind == "example":
            example = next((item for item in EXAMPLES if item.id == document.get("id")), None)
            if example is None:
                raise Problem(400, "沒有這個內建範例。")
            return PurePosixPath(example.path).name, example_text(example)
        if kind == "text":
            text = document.get("text")
            if not isinstance(text, str) or not text.strip():
                raise Problem(400, "貼上的文字是空的，沒有東西可以比對。")
            return clean_name(document.get("name"), "貼上的文字.md"), text
        if kind == "file":
            name = clean_name(document.get("name"), "")
            if not name.lower().endswith(ACCEPTED_EXTENSIONS):
                raise Problem(
                    415,
                    f"「{name or '這個檔案'}」的格式還不支援。目前只收 .md 與 .txt 的純文字檔（UTF-8）；"
                    "Word（.docx）、PDF、Excel、圖片都還不支援。請先把內容另存成純文字，或改用「貼上文字」。",
                )
            try:
                raw = base64.b64decode(document.get("content_base64") or "", validate=True)
            except (binascii.Error, ValueError, TypeError) as exc:
                raise Problem(400, "上傳的檔案內容讀不出來，請重新選一次檔案。") from exc
            try:
                return name, raw.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise Problem(
                    415,
                    f"「{name}」不是 UTF-8 的純文字檔。目前只支援 UTF-8 的純文字與 Markdown；"
                    "請用文字編輯器另存成 UTF-8，或改用「貼上文字」。",
                ) from exc
        raise Problem(400, "文件的來源要是內建範例、上傳的檔案或貼上的文字其中一種。")

    def read_inputs(body: dict[str, Any], settings: Settings) -> tuple[str, str, str, tuple[str, ...] | None]:
        """（檔名, 文件內容, 補充說明, 指定的機構）。機構是 None 代表由大腦從文件判斷。"""
        name, text = read_document(body)
        if not text.strip():
            raise Problem(400, "文件是空的，沒有東西可以比對。")
        if len(text) > MAX_DOCUMENT_CHARACTERS:
            raise Problem(413, f"文件有 {len(text):,} 個字元，超過上限 {MAX_DOCUMENT_CHARACTERS:,}。"
                               "為了不默默截斷內容，請先把文件拆成幾份分開比對。")
        note = body.get("note") or ""
        if not isinstance(note, str):
            raise Problem(400, "補充說明要是文字。")
        if len(note) > MAX_NOTE_CHARACTERS:
            raise Problem(413, f"補充說明太長了（上限 {MAX_NOTE_CHARACTERS:,} 個字元）。")
        agencies = body.get("agencies")
        if agencies in (None, "auto", []):
            return name, text, note, None
        if not isinstance(agencies, list) or not all(isinstance(code, str) for code in agencies):
            raise Problem(400, "送審機構的格式不對。")
        codes = tuple(dict.fromkeys(code.strip().upper() for code in agencies))
        unknown = [code for code in codes if code not in settings.agencies]
        if unknown:
            raise Problem(400, f"指定的送審機構「{'、'.join(unknown)}」不在設定裡。可以用的有：{'、'.join(settings.agencies)}。")
        return name, text, note, codes

    def confirm_token(text: str, note: str, agencies: tuple[str, ...] | None, settings: Settings, corpus: Corpus) -> str:
        """把「看過的那一份估算」和「要送出的那一次比對」綁在一起：文件、說明、機構、設定、快照任何一樣變了都會不同。"""
        material = "\n".join([_sha256(text), _sha256(note), ",".join(agencies or ("auto",)),
                              settings.fingerprint, corpus.fingerprint])
        return _sha256(material)[:32]

    def scorer_for(text: str) -> Callable[[dict[str, Any]], dict[str, Any]] | None:
        """文件就是內建的範例作業程序（內容一字不差）時，回傳評分用的函式；其他文件沒有對照表可以評。

        對照表只在這個函式裡被讀取，而且只交給評分程式；它在報告產生之後才執行，不會經過大腦。
        """
        sample = next(item for item in EXAMPLES if item.id == SAMPLE_EXAMPLE)
        try:
            if _sha256(text) != _sha256(example_text(sample)):
                return None
            key_text = (config.examples / (sample.answer_key or "")).read_text(encoding="utf-8")
        except (Problem, OSError, UnicodeDecodeError):
            return None

        def score(report: dict[str, Any]) -> dict[str, Any]:
            result = scoring.score(report, scoring.parse_answer_key(key_text))
            # 每一種結果給人看的說法，和指令列的評分程式用同一份
            return {**result, "labels": {"results": scoring.RESULT_TEXT, "statuses": scoring.STATUS_TEXT}}

        return score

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
        examples = []
        for example in EXAMPLES:
            path = config.examples / example.path
            examples.append({
                "id": example.id, "title": example.title, "description": example.description,
                "file_name": PurePosixPath(example.path).name, "available": path.is_file(),
                "scorable": example.answer_key is not None and (config.examples / example.answer_key).is_file(),
            })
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
            "version": __version__,
            "steps": [{"code": code, "name": name} for code, name in pipeline.STEPS],
            "brain": {"real": real},
            "examples": examples,
            "accepted_extensions": list(ACCEPTED_EXTENSIONS),
            "max_document_characters": MAX_DOCUMENT_CHARACTERS,
            "max_note_characters": MAX_NOTE_CHARACTERS,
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
        example = next((item for item in EXAMPLES if item.id == request.path_params["example_id"]), None)
        if example is None:
            raise Problem(404, "沒有這個內建範例。")
        text = example_text(example)
        return JSONResponse({"id": example.id, "title": example.title, "file_name": PurePosixPath(example.path).name,
                             "characters": len(text), "text": text})

    async def post_estimate(request: Request) -> Response:
        body = await read_json(request)
        settings = load_settings_or_problem()
        name, text, note, agencies = read_inputs(body, settings)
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
        body = await read_json(request)
        settings = load_settings_or_problem()
        name, text, note, agencies = read_inputs(body, settings)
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
                  note=note, agencies=agencies, clock=clock)
        try:
            run = manager.start(job, pick_engine("auto"), scorer_for(text))
        except Busy as exc:
            raise Problem(
                409,
                f"已經有一個比對在進行中（{exc.running.document_name}，{exc.running.started_at} 開始）。"
                "這個測試頁面一次只跑一個，請等它跑完再開始下一個。",
                running=exc.running.id,
            ) from exc
        return JSONResponse({"run": run.public()}, status_code=202)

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
        """即時送出進度事件。事件的內容就是流程發出的 ProgressEvent，沒有另外加工。"""
        run_id = request.path_params["run_id"]
        record = find_run(request)
        last = request.headers.get("last-event-id", "")
        sent = int(last) if last.isdigit() else 0

        def frame(event: str, data: Any, number: int | None = None) -> str:
            head = f"id: {number}\n" if number is not None else ""
            return f"{head}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        async def stream() -> AsyncIterator[str]:
            nonlocal sent
            live = manager.live(run_id)
            if live is None:  # 以前跑完的：把存下來的事件一次送完
                for number, event in enumerate(record.get("events", [])[sent:], start=sent + 1):
                    yield frame("progress", event, number)
                yield frame("done", {"status": record["status"], "error": record.get("error")})
                return
            while True:
                events, status, error = live.since(sent)
                for event in events:
                    sent += 1
                    yield frame("progress", event, sent)
                if status != "running":
                    yield frame("done", {"status": status, "error": error})
                    return
                await asyncio.sleep(0.05)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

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

    async def on_problem(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, Problem)
        return JSONResponse({"error": exc.message, **exc.extra}, status_code=exc.status)

    async def on_not_found(request: Request, exc: Exception) -> Response:
        return JSONResponse({"error": "沒有這個位址。"}, status_code=404)

    async def on_wrong_method(request: Request, exc: Exception) -> Response:
        return JSONResponse({"error": "這個位址不接受這種請求。"}, status_code=405)

    app = Starlette(
        routes=[
            Route("/", index),
            Route("/api/config", get_config),
            Route("/api/examples/{example_id}", get_example),
            Route("/api/estimate", post_estimate, methods=["POST"]),
            Route("/api/runs", post_run, methods=["POST"]),
            Route("/api/runs", get_runs),
            Route("/api/runs/{run_id}", get_run),
            Route("/api/runs/{run_id}/events", get_run_events),
            Route("/api/runs/{run_id}/report.{kind}", get_report),
            Route("/api/settings", get_settings),
            Route("/api/settings", put_settings, methods=["PUT"]),
            Route("/api/settings", delete_settings, methods=["DELETE"]),
            Mount("/static", StaticFiles(directory=STATIC), name="static"),
        ],
        exception_handlers={Problem: on_problem, 404: on_not_found, 405: on_wrong_method},
    )
    app.state.manager = manager
    app.state.store = store
    app.state.config = config
    app.add_middleware(LocalGuard, port=config.port)
    return app
