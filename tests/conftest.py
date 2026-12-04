"""測試共用的工具：一個「假的官方網站」和幾個做假資料的小函式。

單元測試完全不連網路。FakeHttp 讓我們可以指定每個網址要回什麼——
正常資料、查不到（NotFound）、或連不上（SourceUnavailable）——
藉此驗證程式在各種情況下都照規則回報。
"""

from __future__ import annotations

import dataclasses
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import pharma_reg_mcp.store as store_module
from pharma_reg_mcp import registry
from pharma_reg_mcp.http import SourceUnavailable
from pharma_reg_mcp.service import RegulationService
from pharma_reg_mcp.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
US = "us-21cfr"
ACT = "tw-pharmaceutical-affairs-act"
GMP = "tw-drug-gmp-regulations"
DOWN = SourceUnavailable("連線失敗（ConnectTimeout）：https://example.test")


class FakeHttp:
    """假的對外連線：依「網址包含哪段文字」決定回什麼。後加入的規則優先。"""

    def __init__(self) -> None:
        self.routes: list[tuple[str, object]] = []
        self.calls: list[str] = []

    def add(self, url_fragment: str, response: object) -> None:
        self.routes.insert(0, (url_fragment, response))

    def get(self, url: str, timeout: float | None = None) -> bytes:
        self.calls.append(url)
        for fragment, response in self.routes:
            if fragment in url:
                if isinstance(response, Exception):
                    raise response
                if callable(response):  # 依網址當場算出回應（假的 Title 21 用這個）
                    return response(url)
                return response  # type: ignore[return-value]
        raise AssertionError(f"測試沒有為這個網址準備假回應：{url}")


@pytest.fixture
def http() -> FakeHttp:
    return FakeHttp()


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "test.db")


@pytest.fixture
def service(store: Store, http: FakeHttp) -> RegulationService:
    return RegulationService(store, http)  # type: ignore[arg-type]


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


# ── eCFR 假資料 ─────────────────────────────────────────────────


def ecfr_titles(amended: str = "2026-11-12", current: str = "2026-11-20") -> bytes:
    return json.dumps(
        {
            "titles": [
                {"number": 20, "name": "Employees' Benefits", "latest_amended_on": "2026-01-01",
                 "up_to_date_as_of": current},
                {"number": 21, "name": "Food and Drugs", "latest_amended_on": amended,
                 "latest_issue_date": amended, "up_to_date_as_of": current, "reserved": False},
            ],
            "meta": {"date": current, "import_in_progress": False},
        }
    ).encode()


def ecfr_version(identifier: str, version_date: str, issue_date: str | None = None, **extra) -> dict:
    return {
        "date": version_date,
        "amendment_date": version_date,
        "issue_date": issue_date or version_date,
        "identifier": identifier,
        "name": f"§ {identifier}   Test heading.",
        "part": identifier.split(".")[0],
        "substantive": True,
        "removed": False,
        "title": "21",
        "type": "section",
        **extra,
    }


def ecfr_versions(entries: list[dict], total_pages: int = 1) -> bytes:
    meta = {"title": "21", "result_count": str(len(entries)), "total_pages": str(total_pages)}
    return json.dumps({"content_versions": entries, "meta": meta}).encode()


# 21 CFR 211.52 的真實版本紀錄（2025-05-27 有一次修訂）
VERSIONS_211_52 = [
    ecfr_version("211.52", "2016-11-29", "2016-12-31"),
    ecfr_version("211.52", "2016-11-29", "2025-03-12", substantive=False),
    ecfr_version("211.52", "2025-05-27"),
]


# eCFR 版本紀錄的起算：整個 Title 在 2016-12-31 那一期之前沒有任何紀錄（真實情況）
RECORD_START_CHECK = "issue_date[lte]=2016-12-30"


def add_ecfr_211_52(http: FakeHttp) -> None:
    """準備好查詢 21 CFR 211.52（現行版與 2025-04-01 舊版）所需的全部假回應。"""
    http.add("titles.json", ecfr_titles())
    http.add("versions/title-21.json", ecfr_versions(VERSIONS_211_52))
    http.add(RECORD_START_CHECK, ecfr_versions([]))
    http.add("full/2026-11-20/title-21.xml", fixture_bytes("ecfr_211_52_current.xml"))
    http.add("full/2025-04-01/title-21.xml", fixture_bytes("ecfr_211_52_2025-04-01.xml"))


def add_ecfr_211_67(http: FakeHttp) -> None:
    """21 CFR 211.67：從版本紀錄開始就沒變過，而且來源附有修訂沿革註記（<CITA>）。"""
    http.add("titles.json", ecfr_titles())
    http.add("versions/title-21.json", ecfr_versions([ecfr_version("211.67", "2016-11-29", "2016-12-31")]))
    http.add(RECORD_START_CHECK, ecfr_versions([]))
    http.add("full/2026-11-20/title-21.xml", fixture_bytes("ecfr_211_67_current.xml"))


class FakeTitle:
    """一個小型的假 Title 21：幾個 Chapter、Subchapter、Part，以及對應的版本紀錄。

    內容都是測試用的虛構條文。測試可以直接改它（加條文、改內文、把整個 Part 清空），
    再同步一次，看程式怎麼反應。install() 之後，假的官方網站會依它「當下」的樣子回應三種請求：
    Title 狀態、整個 Title 的版本清單、全文（整個 Title，或單一個 Part）。
    """

    AS_OF = "2026-11-20"

    def __init__(self) -> None:
        # {Part: {"chapter": (代號, 標題), "subchapter": (代號, 標題), "heading": …, "sections": {條號: (標題, 內文)},
        #         "appendices": [標題], "images": {條號: 幾張}}}
        self.parts: dict[str, dict] = {}
        self.versions: list[dict] = []
        self.amended = "2026-11-12"
        self.broken_text: bytes | None = None      # 設了就拿它當「整個 Title 全文」的回應
        self.hidden_versions = 0                   # 版本清單少給幾筆（模擬沒有抓完整）

    def add_part(self, part: str, count: int, chapter: str = "I", subchapter: str = "A",
                 version_date: str = "2016-11-29", issue_date: str = "2016-12-31") -> "FakeTitle":
        chapters = {"I": "CHAPTER I—FOOD AND DRUG ADMINISTRATION", "II": "CHAPTER II—DRUG ENFORCEMENT ADMINISTRATION"}
        subchapters = {"A": "SUBCHAPTER A—GENERAL", "C": "SUBCHAPTER C—DRUGS: GENERAL", "": ""}
        self.parts[part] = {
            "chapter": (chapter, chapters[chapter]), "subchapter": (subchapter, subchapters[subchapter]),
            "heading": f"PART {part}—TEST PART {part}", "appendices": [], "images": {},
            "sections": {f"{part}.{n}": (f"§ {part}.{n} Test heading {n}.", f"({part}.{n}) Test requirement number {n}.")
                         for n in range(1, count + 1)},
        }
        self.versions += [ecfr_version(section, version_date, issue_date) for section in self.parts[part]["sections"]]
        return self

    def revise(self, section: str, text: str, version_date: str = "2026-11-19") -> None:
        """官方修訂一條：內文換掉，版本紀錄多一筆。"""
        part = self.parts[section.split(".")[0]]
        part["sections"][section] = (part["sections"][section][0], text)
        self.versions.append(ecfr_version(section, version_date))
        self.amended = version_date

    def remove(self, section: str, version_date: str = "2026-11-19") -> None:
        """官方移除一條：全文裡沒有了，版本紀錄記一筆 removed。"""
        del self.parts[section.split(".")[0]]["sections"][section]
        self.versions.append(ecfr_version(section, version_date, removed=True))
        self.amended = version_date

    def part_xml(self, part: str) -> str:
        info = self.parts[part]
        sections = "".join(
            f'<DIV8 N="{section}" TYPE="SECTION"><HEAD>{heading}</HEAD>'
            + (f"<P>{text}</P>" if text else "")
            + '<img src="/graphics/test.gif"/>' * info["images"].get(section, 0)
            + "</DIV8>\n"
            for section, (heading, text) in info["sections"].items()
        )
        appendices = "".join(f'<DIV9 N="{name}" TYPE="APPENDIX"><HEAD>{name}</HEAD><P>Not collected.</P></DIV9>'
                             for name in info["appendices"])
        return (f'<DIV5 N="{part}" TYPE="PART"><HEAD>{info["heading"]}</HEAD><AUTH>Authority: test.</AUTH>'
                f'<SOURCE>Source: test.</SOURCE><DIV6 N="A" TYPE="SUBPART"><HEAD>Subpart A—General Provisions</HEAD>'
                f"{sections}</DIV6>{appendices}</DIV5>")

    def xml(self) -> bytes:
        body, open_chapter, open_subchapter = "", None, None
        for part, info in self.parts.items():
            if info["chapter"] != open_chapter:
                body += ("</DIV4>" if open_subchapter and open_subchapter[0] else "") + ("</DIV3>" if open_chapter else "")
                body += f'<DIV3 N="{info["chapter"][0]}" TYPE="CHAPTER"><HEAD>{info["chapter"][1]}</HEAD>'
                open_chapter, open_subchapter = info["chapter"], None
            if info["subchapter"] != open_subchapter:
                body += "</DIV4>" if open_subchapter and open_subchapter[0] else ""
                if info["subchapter"][0]:
                    body += f'<DIV4 N="{info["subchapter"][0]}" TYPE="SUBCHAP"><HEAD>{info["subchapter"][1]}</HEAD>'
                open_subchapter = info["subchapter"]
            body += self.part_xml(part)
        body += ("</DIV4>" if open_subchapter and open_subchapter[0] else "") + ("</DIV3>" if open_chapter else "")
        return f'<?xml version="1.0"?><ECFR><DIV1 N="21" TYPE="TITLE"><HEAD>Title 21—Food and Drugs</HEAD>{body}</DIV1></ECFR>'.encode()

    def install(self, http: FakeHttp) -> None:
        def versions(url: str) -> bytes:
            entries = self.versions[: len(self.versions) - self.hidden_versions] if self.hidden_versions else self.versions
            meta = {"title": "21", "result_count": str(len(self.versions)), "total_pages": "1"}
            return json.dumps({"content_versions": entries, "meta": meta}).encode()

        def full_text(url: str) -> bytes:
            if "?part=" in url:
                part = url.split("?part=")[1].split("&")[0]
                if part not in self.parts:
                    from pharma_reg_mcp.http import NotFound
                    raise NotFound("not found")
                return self.part_xml(part).encode()
            return self.broken_text if self.broken_text is not None else self.xml()

        http.add("titles.json", lambda url: ecfr_titles(amended=self.amended, current=self.AS_OF))
        http.add("versions/title-21.json", versions)
        http.add(f"full/{self.AS_OF}/title-21.xml", full_text)


def whole_title_downloads(http: FakeHttp) -> int:
    """向官方要了幾次「整個 Title 的全文」。"""
    return sum(1 for url in http.calls if url.endswith("/title-21.xml"))


def part_downloads(http: FakeHttp) -> list[str]:
    """向官方要了哪些「單一個 Part 的全文」。"""
    return [url.split("?part=")[1].split("&")[0] for url in http.calls if "title-21.xml?part=" in url]


# ── 台灣全國法規資料庫假資料 ────────────────────────────────────

ACT_ARTICLES = [
    ("C", "", "   第 一 章 總則"),
    ("A", "第 4 條", "本法所稱藥物，係指藥品及醫療器材。"),
    ("A", "第 5 條", "本法所稱試驗用藥物，係指醫療效能及安全尚未經證實，專供動物毒性藥理評估或臨床試驗用之藥物。"),
    ("A", "第 6-1 條", "經中央衛生主管機關公告類別之藥品，其販賣業者或製造業者，應依其產業模式建立藥品來源及流向之追溯或追蹤系統。"),
    ("C", "", "   第 五 章 藥物之販賣及製造"),
    ("A", "第 61 條", "（刪除）"),
]

ACT_HISTORIES = (
    "1.中華民國五十九年八月十七日總統令制定公布全文 90 條\r\n"
    "20. 中華民國一百十五年三月四日總統華總一義字第 11500017931  號令\r\n"
    "    修正公布第 27-2、48-2、80、94、96-1、106  條條文；增訂第 27-\r\n"
    "    3 條條文"
)


def tw_law(
    pcode: str = "L0030001",
    name: str = "藥事法",
    modified: str = "20260304",
    articles: list[tuple[str, str, str]] | None = None,
    histories: str = ACT_HISTORIES,
    effective_note: str = "",
) -> dict:
    """一部法規在整包資料裡的樣子（欄位順序與官方資料相同）。"""
    return {
        "LawLevel": "法律",
        "LawName": name,
        "LawURL": f"https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode={pcode}",
        "LawCategory": "行政＞衛生福利部＞食品藥物管理目",
        "LawModifiedDate": modified,
        "LawEffectiveDate": "",
        "LawEffectiveNote": effective_note,
        "LawAbandonNote": "",
        "LawHasEngVersion": "Y",
        "EngLawName": "Pharmaceutical Affairs Act",
        "LawAttachements": [],
        "LawHistories": histories,
        "LawForeword": "",
        "LawArticles": [
            {"ArticleType": kind, "ArticleNo": number, "ArticleContent": content}
            for kind, number, content in (articles or ACT_ARTICLES)
        ],
    }


OTHER_LAW = tw_law(
    pcode="A0000001", name="測試用的另一部法規", modified="20200101",
    articles=[("A", "第 1 條", "這是排在前面的另一部法規，用來確認程式不會拿錯。")],
    histories="",
)


def tw_bulk_zip(laws: list[dict], update_date: str = "2026/11/13 上午 12:00:00") -> bytes:
    """做一個和官方整包資料同樣格式的 ZIP（JSON 有縮排、CRLF 換行、開頭有 BOM）。"""
    text = json.dumps({"UpdateDate": update_date, "Laws": laws}, ensure_ascii=False, indent=2)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("ChLaw.json", ("﻿" + text.replace("\n", "\r\n")).encode("utf-8"))
        archive.writestr("schema.csv", "name,title\r\nLawLevel,法規位階\r\n")
    return buffer.getvalue()


def tw_page(roc_year: int = 115, month: int = 3, day: int = 4, label: str = "修正日期") -> bytes:
    """法規頁面中顯示日期的那一小段 HTML。"""
    return (
        "<table><tr>\r\n\t<th>法規名稱：</th>\r\n\t<td>藥事法</td>\r\n</tr>\r\n<tr>\r\n"
        f"\t<th>{label}：</th>\r\n\t<td>民國 {roc_year} 年 {month:02d} 月 {day:02d} 日 </td>\r\n"
        "</tr></table>"
    ).encode("utf-8")


def add_tw_act(http: FakeHttp, law: dict | None = None, page: bytes | None = None) -> None:
    """準備好查詢藥事法所需的假回應（法規頁 + 整包資料）。"""
    http.add("LawAll.aspx?pcode=L0030001", page or tw_page())
    http.add("api/Ch/Law/JSON", tw_bulk_zip([OTHER_LAW, law or tw_law()]))


def add_ecfr_part(http: FakeHttp, part: str) -> None:
    """準備好同步 21 CFR 某個 Part 所需的假回應（Part 210 與 Part 11 用的是官方真實回應）。"""
    http.add("titles.json", ecfr_titles())
    http.add(f"versions/title-21.json?part={part}&", fixture_bytes(f"ecfr_versions_part_{part}.json"))
    http.add(RECORD_START_CHECK, ecfr_versions([]))
    http.add(f"title-21.xml?part={part}", fixture_bytes(f"ecfr_part_{part}.xml"))


GMP_ARTICLES = [
    ("C", "", "第 一 編 總則"),
    ("A", "第 1 條", "本準則依藥事法（以下簡稱本法）第五十七條第五項規定訂定之。"),
    ("C", "", "第 二 編 藥品優良製造規範"),
    ("C", "", "   第 一 章 西藥"),
    ("A", "第 3 條", "西藥藥品含外銷專用產品之製造、加工、分裝、包裝、儲存及運銷，應符合中央衛生主管機關參照國際醫藥品稽查協約組織（PIC/S）其規範所訂定之西藥藥品優良製造規範。"),
]


def add_tw_gmp(http: FakeHttp) -> None:
    """準備好查詢藥物優良製造準則所需的假回應（法規頁 + 命令的整包資料）。"""
    law = tw_law(pcode="L0030073", name="藥物優良製造準則", modified="20130730",
                 articles=GMP_ARTICLES, histories="")
    http.add("LawAll.aspx?pcode=L0030073", tw_page(102, 7, 30))
    http.add("api/Ch/Order/JSON", tw_bulk_zip([OTHER_LAW, law]))


# ── 快照、把關、通知的測試共用：一個同步好的資料庫、假的時鐘、照排程的步驟跑一天 ──────


FIRST_THREE = (US, ACT, GMP)  # 最早登錄的三個法源
REGISTERED = dict(registry.SOURCES)  # 真正的登錄內容（順序也算）


def real_registry() -> None:
    """把登錄表恢復成真正的內容與順序（測試中途需要用真正的登錄內容時呼叫）。"""
    registry.SOURCES.clear()
    registry.SOURCES.update(REGISTERED)


@pytest.fixture
def small_scope(monkeypatch: pytest.MonkeyPatch):
    """測試用的小世界：只留最早登錄的三個法源，21 CFR 的同步範圍縮成 Part 210 與 Part 11（有真實樣本的兩個）。

    整個 Title 21 與後來加的 14 部台灣法規，另外有自己的測試（test_title.py、test_expansion.py）。
    """
    registry.SOURCES.clear()
    registry.SOURCES.update({source_id: REGISTERED[source_id] for source_id in FIRST_THREE})
    registry.SOURCES[US] = dataclasses.replace(REGISTERED[US], sync_scopes=("210", "11"))
    # 關心清單也換成這個小世界的版本（專案內建的那一份列了全部 17 個法源）
    from pharma_reg_mcp import notify, watchlist

    small = watchlist.Watchlist("test-1", {US: ("210", "11"), ACT: ("*",), GMP: ("*",)})
    monkeypatch.setattr(notify, "load_watchlist", lambda path=None: small if path is None else watchlist.load_watchlist(path))
    yield
    real_registry()  # 內容與順序都還原，不影響後面的測試


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """假的時鐘：資料庫每記一筆就往前走一秒，讓每筆紀錄的時間都不同而且可預期。"""
    now = [datetime(2026, 12, 1, 21, 23, 0, tzinfo=timezone.utc)]

    def tick() -> str:
        now[0] += timedelta(seconds=1)
        return now[0].isoformat(timespec="seconds")

    monkeypatch.setattr(store_module, "now_utc", tick)
    return now


def all_sources(http: FakeHttp) -> None:
    add_ecfr_part(http, "210")
    add_ecfr_part(http, "11")
    add_tw_act(http)
    add_tw_gmp(http)


def synced(tmp_path: Path, name: str = "first.db") -> tuple[Store, RegulationService, FakeHttp]:
    """一個已經同步過全部法源的資料庫（要搭配 small_scope）。"""
    http = FakeHttp()
    all_sources(http)
    store = Store(tmp_path / name)
    service = RegulationService(store, http)  # type: ignore[arg-type]
    assert service.sync_source()["status"] == "ok"
    return store, service, http


def revise_210_1(http: FakeHttp) -> None:
    """模擬來源改版（修訂內容是測試用的虛構資料）：210.1 有新版本，Title 21 的最後修訂日也跟著變。"""
    versions = json.loads(fixture_bytes("ecfr_versions_part_210.json"))["content_versions"]
    versions.append(ecfr_version("210.1", "2026-11-19"))
    http.add("versions/title-21.json?part=210&", ecfr_versions(versions))
    http.add("title-21.xml?part=210",
             fixture_bytes("ecfr_part_210.xml").replace(b"minimum current good", b"minimum CURRENT good"))
    http.add("titles.json", ecfr_titles(amended="2026-11-19"))


def run_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: list[datetime], number: int,
            http: FakeHttp, sync_options: tuple[str, ...] = ()) -> tuple[list[int], str, str]:
    """照 workflow 的步驟跑一天：全新的資料庫 → 載入快照 → 同步 → 寫回快照。

    和排程一樣，前一步失敗就不做後面的步驟。回傳（各步驟的結束碼, 提交訊息, 執行摘要）。
    這一天的同步結果與變更清單寫在 tmp_path 底下的 sync-result.json 與 changes.json（沒跑到的就不存在）。
    """
    from pharma_reg_mcp import cli

    clock[0] = datetime(2026, 12, number, 21, 23, 0, tzinfo=timezone.utc)
    monkeypatch.setenv("PHARMA_REG_MCP_HOME", str(tmp_path / f"runner-day-{number}"))
    monkeypatch.setattr(cli, "HttpClient", lambda: http)
    data, summary, message = tmp_path / "data", tmp_path / f"summary-{number}.md", tmp_path / "message.txt"
    result_file, changes_file = tmp_path / "sync-result.json", tmp_path / "changes.json"
    for leftover in (message, result_file, changes_file):
        leftover.unlink(missing_ok=True)
    steps = []
    if any(data.rglob("*.json")):
        steps.append(["--import", str(data), "--summary", str(summary)])
    steps.append(["--tolerate-unavailable", "--result-file", str(result_file), "--summary", str(summary),
                  *sync_options])
    steps.append(["--export", str(data), "--summary", str(summary), "--message-file", str(message),
                  "--changes-file", str(changes_file)])
    codes = []
    for arguments in steps:
        codes.append(cli.main(arguments))
        if codes[-1] != 0:
            break
    return (
        codes,
        message.read_text(encoding="utf-8") if message.exists() else "",
        summary.read_text(encoding="utf-8") if summary.exists() else "",
    )


# ── 比對流程（v0.3）的測試共用：一份小型的法規快照、指向它的設定、可以照劇本作答的大腦 ──────

COMPARE_SETTINGS = '''
config_version = "test-1"

[snapshot]
stale_after_days = 3

[brain]
model = "claude-opus-5-5"
effort = "high"
max_output_tokens = 32000
prompt_version = "2026-12-01.1"
clauses_per_batch = 4
concurrent_batches = 2
retries_on_invalid_output = 1

[steps]
write_markdown = true
list_not_applicable = true

[agencies.FDA]
name = "美國食品藥物管理局（FDA）"

[[agencies.FDA.sources]]
source_id = "us-21cfr"
scopes = ["11", "210"]

[agencies.TFDA]
name = "衛生福利部食品藥物管理署（TFDA）"

[[agencies.TFDA.sources]]
source_id = "tw-pharmaceutical-affairs-act"
scopes = ["*"]

[[agencies.TFDA.sources]]
source_id = "tw-drug-gmp-regulations"
scopes = ["第 一 編 總則", "第 二 編 藥品優良製造規範 > 第 一 章 西藥"]
'''

SAMPLE_DOCUMENT = """# 電子紀錄管理作業程序

本程序適用於外銷美國之產品，並依 21 CFR Part 11 辦理；國內市場之產品另依藥事法辦理。

## 1. 電子簽章

1.1 每一位人員的電子簽章都是唯一的，不得轉讓或重複使用。

1.2 人員使用電子簽章前，須經主管確認身分。

## 2. 紀錄

2.1 電子紀錄應保留完整的稽核軌跡，並由製造部保存。
"""


def compare_settings(text: str = COMPARE_SETTINGS, **replace: str):
    """測試用的流程設定。replace 可以把設定文字裡的某一段換掉，例如 clauses_per_batch。"""
    from pharma_reg_compare.settings import parse_settings

    for old, new in replace.items():
        assert old in text, old
        text = text.replace(old, new)
    return parse_settings(text.encode("utf-8"), "測試設定")


@pytest.fixture
def snapshot_dir(tmp_path: Path, small_scope: None, clock: list[datetime]) -> Path:
    """一份小型的法規快照：21 CFR Part 11 與 Part 210（官方真實樣本）、兩部台灣法規的測試樣本。"""
    from pharma_reg_mcp import snapshot

    store, _, _ = synced(tmp_path, "snapshot-source.db")
    folder = tmp_path / "snapshot"
    snapshot.export_snapshot(store, folder)
    return folder


class ScriptedBrain:
    """照劇本作答的大腦：沒有指定的部分就交給假大腦。會記下每一次收到的請求。"""

    name = "scripted"
    model = "scripted-1"
    is_real = True

    def __init__(self, agencies=None, judge=None) -> None:
        from pharma_reg_compare.brain import FakeBrain

        self._fake = FakeBrain()
        self._agencies = agencies
        self._judge = judge
        self.agency_requests: list = []
        self.judge_requests: list = []

    def identify_agencies(self, request):
        self.agency_requests.append(request)
        if self._agencies is None:
            return self._fake.identify_agencies(request)
        return self._agencies(request) if callable(self._agencies) else self._agencies

    def judge(self, request):
        self.judge_requests.append(request)
        return self._judge(request, self._fake.judge(request)) if self._judge else self._fake.judge(request)


def compare_job(snapshot_dir: Path, brain=None, document: str = SAMPLE_DOCUMENT, settings=None, **options):
    """組出一次比對要用的東西。時間固定在快照同步之後不久，所以預設不會觸發過期警告。"""
    from pharma_reg_compare.brain import FakeBrain
    from pharma_reg_compare.corpus import Corpus
    from pharma_reg_compare.pipeline import Job

    options.setdefault("clock", lambda: datetime(2026, 12, 2, 8, 0, 0, tzinfo=timezone.utc))
    return Job(
        document_name="測試文件.md", document_text=document, settings=settings or compare_settings(),
        brain=brain or FakeBrain(), corpus=Corpus(snapshot_dir), **options,
    )


# ══ 網頁（本機測試頁面與線上示範網站）共用的測試工具 ═══════════════════


class Browser:
    """替身瀏覽器：把請求直接交給網頁應用程式（ASGI），不開連接埠、不經過網路。

    origin 是「瀏覽器網址列上的網址」：請求的 Host 會是它的主機名。
    """

    def __init__(self, app, origin: str = "http://127.0.0.1:8765") -> None:
        self.app, self.origin = app, origin

    def request(self, method: str, path: str, **options):
        import asyncio

        import httpx

        async def go():
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url=self.origin) as client:
                return await client.request(method, path, **options)

        return asyncio.run(go())

    def get(self, path: str, **options):
        return self.request("GET", path, **options)

    def post(self, path: str, body, **options):
        return self.request("POST", path, json=body, **options)

    def put(self, path: str, body):
        return self.request("PUT", path, json=body)

    def delete(self, path: str):
        return self.request("DELETE", path, json={})


def read_stream(response) -> tuple[list[dict], dict | None]:
    """讀完一個進度串流：回傳（每一則進度事件, 最後那一則 done 的內容）。事件的編號要從 1 連續往上數。"""
    import json

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    progress, done = [], None
    for block in response.text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        if fields["event"] == "findings":  # 每一批判定完的結果（沒有編號、一定在 done 之前）：另外用 read_findings 讀
            assert done is None and "id" not in fields
            continue
        if fields["event"] == "progress":
            assert done is None and int(fields["id"]) == len(progress) + 1
            progress.append(json.loads(fields["data"]))
        else:
            assert fields["event"] == "done" and done is None
            done = json.loads(fields["data"])
    return progress, done


def read_findings(response) -> list[dict]:
    """串流裡每一批判定完的結果，攤平成一張清單（每一項就是報告裡 clauses 的一項）。"""
    import json

    entries = []
    for block in response.text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        if fields["event"] == "findings":
            entries.extend(json.loads(fields["data"])["clauses"])
    return entries
