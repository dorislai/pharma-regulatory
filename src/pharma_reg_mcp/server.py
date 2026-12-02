"""MCP server 的外殼：把 service.py 與 library.py 的功能登記成 Claude 看得懂的「工具」。

MCP 的運作方式（白話版）：
1. Claude 啟動這支程式，雙方透過「標準輸入／輸出」（stdio）互傳 JSON 訊息。
2. Claude 先問「你有哪些工具？」，這支程式回覆下面每個工具的名稱、說明、參數。
   —— 每個函式的說明文字（docstring）就是 Claude 讀到的工具說明。
3. 對話中 Claude 判斷需要查法規時，送出「呼叫某工具＋參數」；
   這支程式執行固定的查詢程式，把結果（JSON）傳回去。

注意：因為標準輸出被拿來傳訊息，這支程式不可以用 print 印東西，
要記錄訊息一律寫到標準錯誤（stderr）。
"""

from __future__ import annotations

import logging
import sys
from functools import partial
from importlib import resources
from typing import Annotated, Any

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__
from .config import db_path
from .http import HttpClient
from .service import NO_GUESS, RegulationService
from .store import Store

logging.basicConfig(stream=sys.stderr, level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # 連線紀錄由 http.py 自己記一份就好
logger = logging.getLogger("pharma_reg_mcp")

INSTRUCTIONS = """\
這個 server 提供製藥法規條文的查詢，資料全部由固定程式從官方公開來源抓取並存進本機資料庫
（美國 eCFR Title 21、台灣全國法規資料庫）。server 本身不做任何解讀或比對，也不使用語言模型。

要拿一份文件比對法規時：先呼叫 get_comparison_procedure 取得比對程序，然後照著程序一步一步做。

使用規則：
1. 回答法規內容時，條文文字必須來自 get_clause 回傳的 text，不可以憑記憶引用或改寫條文。
   text 是來源原文逐字照錄，包含來源自己的拼字與標點：看起來像錯字的地方也請原樣引用，
   不要更正，也不要因此懷疑工具抓錯或建議使用者另外去核對。
2. 引用時要附上出處：citation（條號）、provenance.version_date（版本日期）、
   provenance.web_url（來源網址）、provenance.retrieved_at（擷取時間）。
   說明版本日期時請依 provenance.version_date_note：版本日期不一定是修訂日。
   條文的修訂沿革請看 provenance.amendment_history_note。
3. status 不是 ok 時，要把 message 與 warnings 如實告訴使用者：
   not_found 就說查不到；unverified、outdated、source_unavailable 就說無法確認是否最新。
4. 不確定法源代號或條號寫法時，先呼叫 list_sources；文件要送哪個主管機關，
   用 list_sources(authority=機關) 取得對應的法源。沒有登錄的機關就是無法比對，不要用別的代替。
5. 決定要看哪些條文時，用 list_clauses 取得完整目錄再挑，不要只靠關鍵字猜。
6. 報告裡引述條文前，用 verify_quote 核對引述與官方原文逐字一致；核對不過的不要引用。
7. 條文只能來自這個 server 的工具回傳：不要憑記憶、不要用網路搜尋或其他法規相關的工具補充。
"""

mcp = FastMCP("pharma-reg-mcp", instructions=INSTRUCTIONS)

# 查詢類的工具只是「查資料」，不會更動任何外部系統（只會在本機留下查詢與版本紀錄）。
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
# 同步會把條文寫進本機資料庫（只新增）；重複執行結果相同，不會更動任何外部系統。
SYNC = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)

_service: RegulationService | None = None


def get_service() -> RegulationService:
    """第一次用到時才建立（開資料庫、準備連線），之後重複使用同一個。"""
    global _service
    if _service is None:
        _service = RegulationService(Store(db_path()), HttpClient())
    return _service


async def _run(method: str, **kwargs: Any) -> dict[str, Any]:
    """在背景執行查詢（連網需要等待），並把任何意外錯誤轉成誠實的回報。"""
    try:
        function = getattr(get_service(), method)
        return await anyio.to_thread.run_sync(partial(function, **kwargs))
    except Exception as exc:  # 任何沒預料到的錯誤，都不能讓 Claude 以為「有查到」
        logger.exception("工具 %s 執行失敗", method)
        return {
            "status": "error",
            "message": (
                f"工具內部發生錯誤（{type(exc).__name__}: {exc}），沒有取得任何資料。{NO_GUESS}"
            ),
        }


# 同步結果交給 AI 助理之前先收斂：整個 Title 21 第一次同步會新增八千多條，完整清單有三百多 KB，
# 會塞滿對話。每個範圍只留前幾個條號（總數另外寫明），範圍也只列前幾個；一筆都不少的完整結果
# 在命令列（pharma-reg-sync --result-file）拿得到。
MAX_IDS_LISTED_PER_SCOPE = 10
MAX_SCOPES_LISTED = 30


def brief_sync_result(result: dict[str, Any]) -> dict[str, Any]:
    """把同步結果裡很長的清單收斂成「總數＋前幾個」。數字一律照實，只是不把每一個條號都列出來。"""
    for source in result.get("results") or []:
        scopes = source.get("scopes")
        if not isinstance(scopes, list):
            continue
        for scope in scopes:
            for key in ("added", "changed", "removed"):
                items = scope.get(key)
                if not isinstance(items, list):
                    continue
                scope[f"{key}_count"] = len(items)
                if len(items) > MAX_IDS_LISTED_PER_SCOPE:
                    scope[key] = items[:MAX_IDS_LISTED_PER_SCOPE]
                    scope["lists_shortened"] = True
        if len(scopes) > MAX_SCOPES_LISTED:
            source["scopes_not_listed"] = len(scopes) - MAX_SCOPES_LISTED
            source["scopes"] = scopes[:MAX_SCOPES_LISTED]
    return result


@mcp.tool(annotations=READ_ONLY)
async def list_sources(
    authority: Annotated[
        str | None,
        Field(description="（選填）只列出這個主管機關或管轄地的法源，例如 FDA、TFDA、美國、台灣；不填就全部列出"),
    ] = None,
) -> dict[str, Any]:
    """列出已登錄的法源：各自的主管機關、適用情境、最後檢查時間與最後變更時間。

    不連網，只讀本機紀錄。用途之一是回答「這個主管機關對應哪些法源」：
    從文件判斷出要送哪個機關之後，用 authority 篩選（例如 FDA），回傳的就是該比對的法源。
    回傳是空的，代表沒有登錄那個機關的法規——請如實告知無法比對，不要改用別的機關的法規。
    每個法源有 source_id（其他工具要用的代號）、authority（主管機關）、applies_when（適用情境）、
    coverage_note（收錄到哪裡）、last_checked_at（最後一次向來源確認的時間）、
    source_last_amended_on（來源公告的最後修訂日）。
    attachments_not_included 列出這部法規沒有收錄的附件名稱（官方只提供檔案的表格、附表）：
    附件的內容查不到、也無法比對，請如實告訴使用者。
    """
    return await _run("list_sources", authority=authority)


@mcp.tool(annotations=SYNC)
async def sync_source(
    source_id: Annotated[
        str | None, Field(description="（選填）只同步這個法源；不填就同步全部已登錄的法源")
    ] = None,
    scope: Annotated[
        str | None,
        Field(description="（選填）us-21cfr 可填 Part 編號（如 314）只同步那個 Part；要搭配 source_id"),
    ] = None,
) -> dict[str, Any]:
    """把法規整批抓進本機資料庫，並記下每一條是哪一版。

    用固定程式向官方來源取得登錄範圍內的全部條文（21 CFR 是整個 Title 21 的每一個 Part；
    台灣是登錄的每一部法規，各收整部），連同版本日期、來源網址、擷取時間、內容指紋一起存入。
    第一次整批同步要下載整個 Title 21，大約需要一分鐘；之後只下載有變動的 Part。
    可以重複執行：資料庫只新增、不覆蓋，沒變的條文不會重複存。
    回傳這次新增（added）、變更（changed）、移除（removed）了哪些條文，以及檢查時間。
    連不上來源時 status 為 source_unavailable 或 partial，代表無法確認是否最新。
    status 為 suspicious 代表這次抓到的資料沒有通過入庫前的檢查（例如條文突然少了很多、內文是空的、
    大量條文同時變更）：那個範圍沒有寫入，既有資料不動，原因在 reasons。這需要人對照官方網站確認，
    請如實轉告使用者；這個工具無法放行，確認屬實後要由人在命令列執行 pharma-reg-sync --accept-suspicious。
    變動很多時回傳的是摘要：每個範圍的 added、changed、removed 只列前 10 個條號（lists_shortened 為 true），
    總數看 added_count、changed_count、removed_count；最多列 30 個範圍，其餘的個數在 scopes_not_listed。
    整體的數字看 message。
    """
    return brief_sync_result(await _run("sync_source", source_id=source_id, scope=scope))


@mcp.tool(annotations=READ_ONLY)
async def list_clauses(
    source_id: Annotated[str, Field(description="法源代號，例如 us-21cfr、tw-drug-gmp-regulations")],
    scope: Annotated[
        str | None,
        Field(description="（選填）us-21cfr 填 Part 編號如 211，Title 21 的每一個 Part 都可以填；不填就只列出 Part 11、210、211。台灣法規不需要"),
    ] = None,
) -> dict[str, Any]:
    """列出某個範圍的完整條文目錄：每一條的條號、標題、版本日期。

    決定「要比對哪些條文」時用這個工具：從完整目錄挑，不必猜關鍵字，也不會漏掉沒想到的條文。
    會先確認本機資料庫是最新的（必要時自動同步）。
    21 CFR 的每一條另有 group（所屬 Subpart）、version_is_record_baseline、amendment_history_note；
    parts 裡的 source_note 是 Part 開頭的來源註記，適用於沒有自己沿革註記的條文。
    台灣法規的條文沒有標題，改附 opening（條文開頭）。
    要看條文原文請再用 get_clause。
    """
    return await _run("list_clauses", source_id=source_id, scope=scope)


@mcp.tool(annotations=READ_ONLY)
async def check_updates(
    source_id: Annotated[str, Field(description="法源代號，例如 us-21cfr（可用 list_sources 查）")],
    since: Annotated[str, Field(description="起始日期 YYYY-MM-DD，查這一天（含）之後的改版")],
    scope: Annotated[
        str | None,
        Field(description="（選填）縮小範圍。us-21cfr 可填 Part 編號如 211；台灣法規不適用"),
    ] = None,
    max_items: Annotated[int, Field(description="最多列出幾筆異動（1–500）")] = 50,
) -> dict[str, Any]:
    """即時向官方來源查詢：某法源自某日起有哪些條文改版。

    會連網，並把這次檢查記錄在本機。回傳 has_updates、異動清單（條號、版本日期、
    來源網址）與查詢出處。連不上來源時 status 為 source_unavailable，
    代表「無法確認是否最新」，不可當作「沒有改版」。
    台灣法規的官方開放資料只有現行版，所以改版以整部法規為單位回報，
    並附上官方沿革原文（amendment_note）說明修了哪些條。
    """
    return await _run(
        "check_updates", source_id=source_id, since=since, scope=scope, max_items=max_items
    )


@mcp.tool(annotations=READ_ONLY)
async def get_clause(
    source_id: Annotated[str, Field(description="法源代號，例如 us-21cfr、tw-pharmaceutical-affairs-act")],
    clause_id: Annotated[
        str, Field(description="條號。21 CFR 寫 section，如 211.22；台灣法規寫條號，如 57 或 6-1")
    ],
    as_of: Annotated[
        str | None,
        Field(description="（選填）YYYY-MM-DD，回查這一天當時有效的版本；不填就是最新版"),
    ] = None,
) -> dict[str, Any]:
    """取得某一條條文的原文（逐字），可指定日期回查當時的版本。

    回傳 text（原文）與 provenance（版本日期、來源網址、擷取時間、內容指紋）。
    text 是來源原文逐字照錄，包含來源自己的拼字與標點（例如 21 CFR 211.52 現行原文就寫
    accesible）：請原樣引用，不要更正，也不要因此懷疑工具抓錯。
    provenance.version_date_note 用白話說明版本日期的意思——它是版本紀錄裡的日期，
    不一定是條文的修訂日；provenance.amendment_history_note 是來源附的修訂沿革註記
    （沒有時為空，並在 amendment_history_explanation 說明）。
    status 為 not_found 表示查不到，此時沒有 text，請直接告訴使用者查不到；
    status 為 unverified 或 outdated 表示附上的是本機舊資料、無法確認是否最新，
    必須把 warnings 一併告訴使用者。
    21 CFR 可回查歷史版本；台灣法規的官方資料只有現行版，更早的日期會回 not_found。
    """
    return await _run("get_clause", source_id=source_id, clause_id=clause_id, as_of=as_of)


@mcp.tool(annotations=READ_ONLY)
async def search_clauses(
    query: Annotated[str, Field(description="關鍵字。21 CFR 用英文；台灣法規用中文，多個詞以空白分隔")],
    source_id: Annotated[
        str | None, Field(description="（選填）只搜尋這個法源；不填就搜尋全部已登錄的法源")
    ] = None,
    scope: Annotated[
        str | None,
        Field(description="（選填）us-21cfr：Part 編號如 211 只搜該 Part；填 title 搜尋整個 Title 21；不填則只搜尋 Part 11、210、211"),
    ] = None,
    limit: Annotated[int, Field(description="每個法源最多回傳幾筆（1–50）")] = 10,
) -> dict[str, Any]:
    """用關鍵字檢索條文，找出「可能相關的是哪幾條」。

    每筆結果有條號、標題、摘要、版本日期、來源網址與擷取時間。
    摘要只是用來定位的片段，不是完整條文；要引用時請再用 get_clause 取得全文。
    沒有結果就是沒有找到，請如實回報。
    搜尋方式寫在回傳的 search_mode：local_database 是在本機資料庫裡比對關鍵字
    （21 CFR 已同步的 Part 與台灣法規；條文必須包含每一個關鍵字），
    ecfr_search_api 是 eCFR 的線上搜尋（scope 設為 title 時，搜尋整個 Title 21）。
    關鍵字搜尋可能漏掉用詞不同的條文；要確定比對範圍，請用 list_clauses 看完整目錄。
    """
    return await _run(
        "search_clauses", query=query, source_id=source_id, scope=scope, limit=limit
    )


@mcp.tool(annotations=READ_ONLY)
async def verify_quote(
    source_id: Annotated[str, Field(description="法源代號，例如 us-21cfr")],
    clause_id: Annotated[str, Field(description="條號，例如 211.22")],
    quote: Annotated[
        str, Field(description="要核對的引述。節錄時用刪節號（…）標出省略處，每一段會分開核對")
    ],
    as_of: Annotated[
        str | None, Field(description="（選填）YYYY-MM-DD，核對這一天當時有效的版本；不填就是最新版")
    ] = None,
) -> dict[str, Any]:
    """用程式核對：一段引述是不是逐字出現在指定條文的官方原文裡。

    這是「核對引用」的關卡，由固定程式比對，不靠模型判斷。逐字比對、區分大小寫，
    只把連續的空白視為一個空白；刪節號視為分段，每一段都必須依序出現在原文裡。
    verified 為 true 才代表引述與官方原文一致。verified 為 false 時不要採用這段引述，
    fragments 會指出從哪裡開始對不上。注意官方原文可能有自己的拼字（例如 accesible），
    「更正」過的引述會核對不過——請照原文引用。
    """
    return await _run(
        "verify_quote", source_id=source_id, clause_id=clause_id, quote=quote, as_of=as_of
    )


def comparison_procedure_text() -> str:
    """比對程序的全文（和 docs/comparison-procedure.md 是同一份文字）。"""
    return (
        resources.files("pharma_reg_mcp")
        .joinpath("comparison_procedure.md")
        .read_text(encoding="utf-8")
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
async def get_comparison_procedure() -> dict[str, Any]:
    """取得「文件與法規的比對程序」全文。要拿文件比對法規時，先呼叫這個工具，再照程序做。

    程序規定：先從文件判斷送審機構（判斷不出來就問人）、用 list_sources 取得對應法源、
    用 list_clauses 從完整目錄提議比對範圍、停下來請使用者確認範圍、逐條 get_clause、
    以「一個要求一筆」做五種判定、每段引述用 verify_quote 核對、依固定格式輸出。
    """
    return {
        "status": "ok",
        "version": __version__,
        "procedure": comparison_procedure_text(),
        "message": "請完整照這份程序進行；條文只能來自本 server 的工具回傳。",
    }


@mcp.prompt(
    name="compare_document",
    title="依程序比對文件與法規",
    description="把一份製藥文件依本專案的比對程序與官方法規逐項比對（先判斷送審機構、確認範圍、再逐項判定與核對引述）。",
)
def compare_document() -> str:
    """MCP prompt：把比對程序交給模型，並請它從讀文件開始。"""
    return (
        "請依下面的程序，比對我提供的文件與法規。如果我還沒有提供文件，請先向我要。\n\n"
        + comparison_procedure_text()
    )


def main() -> None:
    """啟動 server，用 stdio 與 Claude 溝通。"""
    mcp.run()


if __name__ == "__main__":
    main()
