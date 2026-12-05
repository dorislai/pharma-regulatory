"""本機測試頁面與線上示範網站共用的部分：請求怎麼把關、文件怎麼讀、有哪些範例、怎麼評分、頁面怎麼出。

這個檔案不碰真的模型（也不載入它的接線），不寫任何檔案，也不印出任何請求的內容。
兩種模式各自的後端在 app.py（本機）與 hosted.py（線上示範）。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import quote

from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pharma_reg_compare import scoring
from pharma_reg_compare.pipeline import MAX_DOCUMENT_CHARACTERS
from pharma_reg_compare.settings import Settings

from .word import (
    DOCX_MEDIA_TYPE, MAX_DOCX_BYTES, WordComment, WordError, annotate_docx, docx_to_text, paragraph_count, text_to_docx,
)

STATIC = Path(__file__).parent / "static"
ACCEPTED_EXTENSIONS = (".md", ".txt", ".docx")
MAX_BODY_BYTES = 3_000_000    # 一次請求最大多少（文件上限 40 萬字元，UTF-8 再轉成 base64 之後不會超過這個數）
MAX_NOTE_CHARACTERS = 20_000  # 補充說明的長度上限
SAMPLE_EXAMPLE = "sample-sop"

# 判斷不出送審機構時，頁面上要請使用者怎麼做（指令列的說法是「用 --agency」，在頁面上沒有意義）。
# 這半句會接在流程訊息的「請」或「可以改」後面，例如「請自己指定，可以用的有：FDA、TFDA。」
# 頁面會在訊息下面直接給「對照 FDA」「對照 TFDA」的按鈕，所以這裡不提任何畫面上的位置。
NAME_AGENCY_ON_THE_PAGE = "自己"

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
STREAM_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}


@dataclass(frozen=True)
class Example:
    id: str
    path: str         # 在範例資料夾裡的位置
    label: str        # 頁面上範例按鈕的字（要短）
    title: str
    description: str  # 滑鼠移到按鈕上才出現的說明
    answer_key: str | None = None  # 對照表的位置；只在報告產生之後由評分程式讀取，絕不交給大腦


EXAMPLES = (
    Example(
        SAMPLE_EXAMPLE, "sample-sop/SOP-MF-014_設備清潔與人員衛生管理作業程序.md", "清潔作業程序",
        "範例作業程序（SOP-MF-014 設備清潔與人員衛生）",
        "一份虛構的作業程序，裡面刻意安排了符合與不符合法規的地方。跑完之後可以用對照表評分。",
        answer_key="answer-key/SOP-MF-014_預期比對結果.md",
    ),
    Example(
        "injection-test", "injection-test/SOP-QA-099_夾帶指示的測試文件.md", "夾帶指示的文件",
        "夾帶指示的測試文件（SOP-QA-099）",
        "一份虛構的文件，裡面夾帶了想指揮 AI 的句子，用來測試流程會不會被文件牽著走。",
    ),
)

# 線上示範網站多放的三份：訪客不用自己找檔案，就能試「只送美國」「只在台灣」「看不出機構」三種情況。
# 這三份沒有自動評分；它們的標準答案（另外放在別的資料夾）不會被讀取，也不在頁面上提供。
MORE_EXAMPLES = (
    Example(
        "us-only", "manual-test/documents/T1_SOP-WH-021_原料與包材驗收取樣及放行作業程序.md", "原料驗收程序",
        "只送美國的作業程序（SOP-WH-021 原料與包材驗收）",
        "一份虛構的作業程序，只提到美國的法規。自動判斷時應該只比對 FDA。",
    ),
    Example(
        "tw-only", "manual-test/documents/T2_SOP-SC-008_委託製造與藥品供應管理作業程序.md", "委託製造程序",
        "只在台灣適用的作業程序（SOP-SC-008 委託製造與藥品供應）",
        "一份虛構的作業程序，只提到台灣的法規。自動判斷時應該只比對 TFDA。",
    ),
    Example(
        "no-agency", "manual-test/documents/T3_MEMO-GA-003_年度員工旅遊公告.md", "看不出機構的文件",
        "看不出送審機構的文件（MEMO-GA-003 員工旅遊公告）",
        "一份和藥品法規無關的虛構公告。自動判斷會在第 2 步停下來，請你自己選要對照的機構。",
    ),
)


class Problem(Exception):
    """要回給頁面的錯誤：一句白話的訊息，加上 HTTP 狀態碼。"""

    def __init__(self, status: int, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def frame(event: str, data: Any, number: int | None = None) -> str:
    """串流裡的一則訊息（Server-Sent Events 的寫法）：進度是 progress，最後一則是 done。"""
    head = f"id: {number}\n" if number is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# ════════════════════════════════════════════════════════════
# 每一個請求都先過這一關
# ════════════════════════════════════════════════════════════


class Guard:
    """替每一個回應加上安全相關的標頭，並擋掉不該放行的請求。放行的規則由兩種模式各自決定。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        refusal = self.refusal(scope["method"], Headers(scope=scope))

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

    def refusal(self, method: str, headers: Headers) -> tuple[int, str] | None:
        raise NotImplementedError

    @staticmethod
    def body_refusal(headers: Headers) -> tuple[int, str] | None:
        """會改變狀態或執行比對的請求，內容一定要是 JSON，而且不能太大。"""
        if not headers.get("content-type", "").lower().startswith("application/json"):
            return 415, "這個介面只接受 JSON 格式的請求。"
        length = headers.get("content-length", "0")
        if not length.isdigit() or int(length) > MAX_BODY_BYTES:
            return 413, "送來的內容太大了。文件請先拆成幾份分開比對。"
        return None


class LocalGuard(Guard):
    """本機模式：只放行寫著本機位址、而且真的來自這個頁面的請求。"""

    def __init__(self, app: ASGIApp, port: int) -> None:
        super().__init__(app)
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{host}" for host in self.hosts}

    def refusal(self, method: str, headers: Headers) -> tuple[int, str] | None:
        if headers.get("host", "") not in self.hosts:
            return 403, "這個測試頁面只接受從這台電腦、用本機位址（127.0.0.1）打開的請求。"
        if method in ("GET", "HEAD"):
            return None
        origin = headers.get("origin")
        if (origin is not None and origin not in self.origins) or headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            return 403, "這個請求不是從測試頁面本身送出的，已經擋下。"
        return self.body_refusal(headers)


class SameOriginGuard(Guard):
    """線上示範模式：網站用什麼網域都可以（不寫死），但執行比對的請求必須來自這個網站自己的頁面。

    判斷方式：請求一定要帶 Origin，而且 Origin 的主機要和這次請求的 Host 相同
    （網站前面有代理時，原本的主機名會放在 X-Forwarded-Host，兩者符合任何一個都算）。
    瀏覽器另外附上的 Sec-Fetch-Site 如果說這不是同源請求，也擋下。
    """

    def refusal(self, method: str, headers: Headers) -> tuple[int, str] | None:
        if method in ("GET", "HEAD"):
            return None
        origin = headers.get("origin", "")
        scheme, _, origin_host = origin.partition("://")
        hosts = {headers.get("host", ""), headers.get("x-forwarded-host", "")} - {""}
        same_origin = scheme in ("http", "https") and origin_host in hosts
        if not same_origin or headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            return 403, "這個請求不是從這個網站自己的頁面送出的，已經擋下。"
        return self.body_refusal(headers)


# ════════════════════════════════════════════════════════════
# 讀請求
# ════════════════════════════════════════════════════════════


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


class Documents:
    """文件從哪裡來：內建範例、上傳的檔案、貼上的文字。文件只在處理那一次請求時留在記憶體裡。"""

    def __init__(self, folder: Path | str, examples: tuple[Example, ...], missing_hint: str) -> None:
        self.folder = Path(folder)
        self.examples = examples
        self.missing_hint = missing_hint  # 找不到範例檔時，補在訊息後面的那一句

    def find(self, example_id: Any) -> Example | None:
        return next((item for item in self.examples if item.id == example_id), None)

    def example_text(self, example: Example) -> str:
        try:
            return (self.folder / example.path).read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise Problem(404, f"找不到內建範例「{example.title}」。{self.missing_hint}") from exc

    def listing(self) -> list[dict[str, Any]]:
        """給頁面的範例清單。"""
        return [
            {
                "id": example.id, "label": example.label, "title": example.title, "description": example.description,
                "file_name": PurePosixPath(example.path).name, "available": (self.folder / example.path).is_file(),
                "scorable": example.answer_key is not None and (self.folder / example.answer_key).is_file(),
            }
            for example in self.examples
        ]

    def preview(self, example_id: str) -> dict[str, Any]:
        example = self.find(example_id)
        if example is None:
            raise Problem(404, "沒有這個內建範例。")
        text = self.example_text(example)
        return {"id": example.id, "title": example.title, "file_name": PurePosixPath(example.path).name,
                "characters": len(text), "text": text}

    def read_document(self, body: dict[str, Any]) -> tuple[str, str]:
        """從請求裡取出要比對的文件：（檔名, 內容）。和指令列一樣，只收 UTF-8 的純文字。"""
        document = body.get("document")
        if not isinstance(document, dict):
            raise Problem(400, "還沒有選要比對的文件。")
        kind = document.get("kind")
        if kind == "example":
            example = self.find(document.get("id"))
            if example is None:
                raise Problem(400, "沒有這個內建範例。")
            return PurePosixPath(example.path).name, self.example_text(example)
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
                    f"「{name or '這個檔案'}」的格式還不支援。目前只收 Word（.docx）與 .md、.txt 的純文字檔（UTF-8）；"
                    "舊版的 .doc、PDF、Excel、圖片都還不支援。請先用 Word 另存成 .docx，或改用「貼上文字」。",
                )
            try:
                raw = base64.b64decode(document.get("content_base64") or "", validate=True)
            except (binascii.Error, ValueError, TypeError) as exc:
                raise Problem(400, "上傳的檔案內容讀不出來，請重新選一次檔案。") from exc
            if name.lower().endswith(".docx"):
                try:
                    return name, docx_to_text(raw)  # 只在記憶體裡讀，不寫檔
                except WordError as exc:
                    raise Problem(415, f"「{name}」讀不出來：{exc}") from exc
            try:
                return name, raw.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise Problem(
                    415,
                    f"「{name}」不是 UTF-8 的純文字檔。目前只支援 UTF-8 的純文字與 Markdown；"
                    "請用文字編輯器另存成 UTF-8，或改用「貼上文字」。",
                ) from exc
        raise Problem(400, "文件的來源要是內建範例、上傳的檔案或貼上的文字其中一種。")

    def read_inputs(self, body: dict[str, Any], settings: Settings) -> tuple[str, str, str, tuple[str, ...] | None]:
        """（檔名, 文件內容, 補充說明, 指定的機構）。機構是 None 代表由大腦從文件判斷。"""
        name, text = self.read_document(body)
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

    def scorer_for(self, text: str) -> Callable[[dict[str, Any]], dict[str, Any]] | None:
        """文件就是內建的範例作業程序（內容一字不差）時，回傳評分用的函式；其他文件沒有對照表可以評。

        對照表只在這個函式裡被讀取，而且只交給評分程式；它在報告產生之後才執行，不會經過大腦。
        """
        sample = self.find(SAMPLE_EXAMPLE)
        if sample is None or sample.answer_key is None:
            return None
        try:
            if sha256(text) != sha256(self.example_text(sample)):
                return None
            key_text = (self.folder / sample.answer_key).read_text(encoding="utf-8")
        except (Problem, OSError, UnicodeDecodeError):
            return None

        def score(report: dict[str, Any]) -> dict[str, Any]:
            result = scoring.score(report, scoring.parse_answer_key(key_text))
            # 每一種結果給人看的說法，和指令列的評分程式用同一份
            return {**result, "labels": {"results": scoring.RESULT_TEXT, "statuses": scoring.STATUS_TEXT}}

        return score


# ════════════════════════════════════════════════════════════
# Word：取出文字、組回 Word（兩種模式共用；都只在記憶體裡做，不寫檔、不印出內容）
# ════════════════════════════════════════════════════════════

MAX_EXPORT_COMMENTS = 2_000
MAX_COMMENT_CHARACTERS = 5_000


def extract_handler(documents: Documents) -> Callable[[Request], Any]:
    """POST /api/word/extract：把上傳的文件取成純文字，頁面拿它去比對，比對完在編輯器裡打開的就是同一份文字。"""

    async def extract(request: Request) -> Response:
        name, text = documents.read_document(await read_json(request))
        if len(text) > MAX_DOCUMENT_CHARACTERS:
            raise Problem(413, f"文件有 {len(text):,} 個字元，超過上限 {MAX_DOCUMENT_CHARACTERS:,}。"
                               "為了不默默截斷內容，請先把文件拆成幾份分開比對。")
        return JSONResponse({"name": name, "text": text, "characters": len(text)})

    return extract


def _word_comments(raw_comments: Any) -> list[WordComment]:
    """請求裡的審查意見 → Word 註解。格式或長度不對就丟出 Problem。"""
    if not isinstance(raw_comments, list):
        raise Problem(400, "審查意見的格式不對。")
    if len(raw_comments) > MAX_EXPORT_COMMENTS:
        raise Problem(413, "要組成 Word 的內容太大了。")
    comments = []
    for item in raw_comments:
        if not isinstance(item, dict) or not all(isinstance(item.get(key, ""), str) for key in ("quote", "text", "author")):
            raise Problem(400, "審查意見的格式不對。")
        if len(item.get("text", "")) > MAX_COMMENT_CHARACTERS or len(item.get("quote", "")) > MAX_COMMENT_CHARACTERS:
            raise Problem(413, "有一則審查意見太長了。")
        comments.append(WordComment(quote=item.get("quote", ""), text=item.get("text", ""), author=(item.get("author") or "法規比對")[:60]))
    return comments


def _word_download(data: bytes, raw_name: Any) -> Response:
    name = clean_name(raw_name, "文件.docx")
    if not name.lower().endswith(".docx"):
        name += ".docx"
    return Response(data, media_type=DOCX_MEDIA_TYPE,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


async def export_word(request: Request) -> Response:
    """POST /api/word/export：把編輯器裡的文字組成一份 Word，審查意見寫成 Word 的註解。"""
    body = await read_json(request)
    text, title, raw_comments = body.get("text"), body.get("title") or "", body.get("comments") or []
    if not isinstance(text, str) or not isinstance(title, str) or not isinstance(raw_comments, list):
        raise Problem(400, "要組成 Word 的內容格式不對。")
    if len(text) > 2 * MAX_DOCUMENT_CHARACTERS or len(title) > 200:
        raise Problem(413, "要組成 Word 的內容太大了。")
    comments = _word_comments(raw_comments)
    return _word_download(text_to_docx(text, title=title, comments=comments), body.get("file_name"))


async def annotate_word(request: Request) -> Response:
    """POST /api/word/annotate：把編輯器裡改過的段落寫回使用者上傳的那一份 Word，審查意見寫成 Word 的註解。

    原檔由頁面送來（頁面自己留著，伺服器不存）；沒改的段落一個位元組都不動。寫不回去時回 422，
    頁面改用 /api/word/export 照文字重新組一份，並告訴使用者。
    """
    body = await read_json(request)
    raw_edits, raw_comments = body.get("edits") or {}, body.get("comments") or []
    if not isinstance(raw_edits, dict) or not all(
            isinstance(key, str) and key.isdigit() and isinstance(value, str) for key, value in raw_edits.items()):
        raise Problem(400, "改過的段落格式不對。")
    if sum(len(value) for value in raw_edits.values()) > 2 * MAX_DOCUMENT_CHARACTERS:
        raise Problem(413, "要寫回 Word 的內容太大了。")
    count = body.get("paragraph_count")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool)):
        raise Problem(400, "段落的數目格式不對。")
    comments = _word_comments(raw_comments)
    try:
        original = base64.b64decode(body.get("content_base64") or "", validate=True)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise Problem(400, "原本的 Word 檔讀不出來。") from exc
    if len(original) > MAX_DOCX_BYTES:
        raise Problem(413, "原本的 Word 檔太大了，沒辦法寫回。")
    edits = {int(key): value for key, value in raw_edits.items()}
    try:
        if count is not None and count != paragraph_count(original):
            raise WordError("頁面上的段落和這份 Word 文件對不起來，沒辦法寫回原檔。")
        data = annotate_docx(original, edits, comments)  # 只在記憶體裡改，不寫檔
    except WordError as exc:
        raise Problem(422, str(exc)) from exc
    return _word_download(data, body.get("file_name"))


# ════════════════════════════════════════════════════════════
# 錯誤怎麼回
# ════════════════════════════════════════════════════════════


async def on_problem(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, Problem)
    return JSONResponse({"error": exc.message, **exc.extra}, status_code=exc.status)


async def on_not_found(request: Request, exc: Exception) -> Response:
    return JSONResponse({"error": "沒有這個位址。"}, status_code=404)


async def on_wrong_method(request: Request, exc: Exception) -> Response:
    return JSONResponse({"error": "這個位址不接受這種請求。"}, status_code=405)


EXCEPTION_HANDLERS = {Problem: on_problem, 404: on_not_found, 405: on_wrong_method}
