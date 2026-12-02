"""美國 eCFR（Title 21）轉接頭。

只使用官方文件有記載的端點與參數
（https://www.ecfr.gov/developers/documentation/api/v1）：

- titles.json            這個 Title 最後修訂日、資料更新到哪一天
- versions/title-21.json 各條文的版本清單（可依發布日期篩選）
- full/{日期}/title-21.xml 某一天當時的條文原文（XML）；不加參數是整個 Title，加 part 是一個 Part
- search/v1/results      關鍵字搜尋

整批同步用的是「一次拿整個 Title」的兩個請求方式（版本清單、全文），不會一條一條去問。

這個檔案裡全部是固定規則的程式，不使用任何語言模型。
"""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date as Date
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from ..config import BULK_TIMEOUT_SECONDS
from ..http import HttpClient, SourceUnavailable

BASE_URL = "https://www.ecfr.gov"
TITLE = 21

# 搜尋端點沒有「限定 Title」的公開參數，但有「限定主管機關」的 agency_slugs[]。
# 這三個機關合起來剛好涵蓋 Title 21 的全部三個 Chapter（I: FDA、II: DEA、III: ONDCP）。
AGENCY_SLUGS = (
    "food-and-drug-administration",
    "drug-enforcement-administration",
    "office-of-national-drug-control-policy",
)

# 版本清單一頁 1000 筆。整個 Title 21 目前約 15,000 筆（16 頁）；上限留到 60 頁，超過就當作沒有抓完
MAX_VERSION_PAGES = 60

_SECTION_RE = re.compile(r"(?<![\d.])(\d{1,4}\.\d+[a-z]?)(?![\d])")


# ── 條號與網址 ──────────────────────────────────────────────────


def normalize_section(raw: str) -> str | None:
    """把各種寫法整理成標準條號。'21 CFR 211.22(a)'、'§ 211.22' → '211.22'。"""
    text = re.sub(r"(?i)\b21\s*CFR\b", " ", raw or "")
    match = _SECTION_RE.search(text)
    return match.group(1) if match else None


def citation(section: str) -> str:
    return f"{TITLE} CFR {section}"


def web_url(section: str, date: str) -> str:
    """人可以直接打開、看到「那一天的那一條」的官方網頁。"""
    return f"{BASE_URL}/on/{date}/title-{TITLE}/section-{section}"


def _url(path: str, pairs: list[tuple[str, Any]] | None = None) -> str:
    query = urlencode([(k, v) for k, v in (pairs or []) if v is not None], safe="[]")
    return f"{BASE_URL}{path}" + (f"?{query}" if query else "")


def _json(raw: bytes, url: str) -> dict[str, Any]:
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise SourceUnavailable(f"來源回應不是預期的 JSON 格式：{url}") from exc
    if not isinstance(payload, dict):
        raise SourceUnavailable(f"來源回應不是預期的 JSON 格式：{url}")
    return payload


# ── 1. Title 狀態：用來判斷「來源最近有沒有改版」 ────────────────


@dataclass
class TitleStatus:
    latest_amended_on: str   # 這個 Title 最後一次修訂的日期
    up_to_date_as_of: str    # eCFR 的資料更新到哪一天
    import_in_progress: bool  # eCFR 是否正在匯入新資料
    url: str


def fetch_title_status(http: HttpClient) -> TitleStatus:
    url = _url("/api/versioner/v1/titles.json")
    payload = _json(http.get(url), url)
    for title in payload.get("titles", []):
        if title.get("number") == TITLE:
            amended = title.get("latest_amended_on")
            current = title.get("up_to_date_as_of")
            if not amended or not current:
                break
            return TitleStatus(
                latest_amended_on=amended,
                up_to_date_as_of=current,
                import_in_progress=bool((payload.get("meta") or {}).get("import_in_progress")),
                url=url,
            )
    raise SourceUnavailable(f"來源回應中找不到 Title {TITLE} 的狀態：{url}")


# ── 2. 版本清單：哪些條文在什麼時候改過 ─────────────────────────


@dataclass
class VersionList:
    entries: list[dict[str, Any]]
    url: str         # 查詢用的網址（第一頁）
    total: int       # 來源說總共有幾筆
    truncated: bool  # 筆數太多、沒有全部抓完


def fetch_versions(
    http: HttpClient,
    *,
    since: str | None = None,
    until: str | None = None,
    part: str | None = None,
    section: str | None = None,
) -> VersionList:
    """取得版本清單。since / until 以「發布日期（issue date）」篩選。"""
    pairs: list[tuple[str, Any]] = [
        ("part", part),
        ("section", section),
        ("issue_date[gte]", since),
        ("issue_date[lte]", until),
    ]
    path = f"/api/versioner/v1/versions/title-{TITLE}.json"
    first_url = _url(path, pairs)
    entries: list[dict[str, Any]] = []
    total = 0
    total_pages = 1
    page = 1
    while page <= total_pages and page <= MAX_VERSION_PAGES:
        url = first_url if page == 1 else _url(path, pairs + [("page", page)])
        payload = _json(http.get(url), url)
        entries.extend(payload.get("content_versions") or [])
        meta = payload.get("meta") or {}
        total = int(meta.get("result_count") or len(entries))
        total_pages = int(meta.get("total_pages") or 1)
        page += 1
    # 沒有抓完整的兩種情況：頁數超過上限；或來源說有 N 筆，實際拿到的比較少
    return VersionList(entries, first_url, total,
                       truncated=total_pages > MAX_VERSION_PAGES or len(entries) < total)


def count_issued_before(http: HttpClient, issue_date: str) -> int:
    """整個 Title 在某個發布日「之前」有幾筆版本紀錄。

    用途：判斷 eCFR 版本紀錄的起算日。如果某個發布日之前一筆都沒有，
    那個發布日就是版本紀錄開始的那一期——由資料得出，不是寫死的。
    """
    day_before = (Date.fromisoformat(issue_date) - timedelta(days=1)).isoformat()
    url = _url(f"/api/versioner/v1/versions/title-{TITLE}.json", [("issue_date[lte]", day_before)])
    payload = _json(http.get(url), url)
    meta = payload.get("meta") or {}
    return int(meta.get("result_count") or len(payload.get("content_versions") or []))


def earliest_version(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """版本清單裡最早發布的那一筆（也就是 eCFR 對這一條所保存的最早版本）。"""
    dated = [e for e in entries if e.get("issue_date") and e.get("date")]
    if not dated:
        return None
    return min(dated, key=lambda e: (e["issue_date"], e["date"]))


def pick_version(entries: list[dict[str, Any]], as_of: str) -> dict[str, Any] | None:
    """從版本清單挑出「as_of 那一天有效的版本」：版本日期不晚於 as_of 的最新一筆。"""
    candidates = [e for e in entries if e.get("date") and e["date"] <= as_of]
    if not candidates:
        return None
    return max(candidates, key=lambda e: (e["date"], e.get("issue_date") or ""))


# ── 3. 條文原文 ─────────────────────────────────────────────────


@dataclass
class ParsedSection:
    heading: str
    text: str                   # 條文原文（逐字照錄；結尾含來源附的沿革註記那一行）
    amendment_note: str | None  # 來源附的修訂沿革註記（XML 的 <CITA>）；來源沒附就是 None


@dataclass
class SectionText:
    heading: str
    text: str
    url: str
    amendment_note: str | None = None


def section_url(section: str, date: str) -> str:
    part = section.split(".")[0]
    return _url(
        f"/api/versioner/v1/full/{date}/title-{TITLE}.xml",
        [("part", part), ("section", section)],
    )


def fetch_section(http: HttpClient, section: str, date: str) -> SectionText:
    """取得某條在某一天當時的原文。來源說沒有時，http 會丟出 NotFound。"""
    url = section_url(section, date)
    parsed = parse_section_xml(http.get(url), section)
    return SectionText(parsed.heading, parsed.text, url, parsed.amendment_note)


def parse_section_xml(raw: bytes, expected_section: str) -> ParsedSection:
    """把 eCFR 的 XML 轉成標題、內文與沿革註記。回傳的不是指定條文就視為失敗，絕不將錯就錯。"""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SourceUnavailable("來源回傳的 XML 無法解析") from exc
    if root.tag != "DIV8" or root.get("N") != expected_section:
        raise SourceUnavailable(
            f"來源回傳的不是所要求的條文（要求 {expected_section}，"
            f"收到 {root.tag} {root.get('N')}）"
        )
    return parse_section_element(root)


def parse_section_element(element: ET.Element) -> ParsedSection:
    """解析一個條文節點（<DIV8>）。

    <CITA> 是來源附在條文最後的修訂沿革註記，例如
    "[43 FR 45077, Sept. 29, 1978, as amended at 73 FR 51931, Sept. 8, 2008]"。
    它照樣留在內文的最後一行（官方條文頁也是這樣顯示），另外單獨取出一份方便引用。
    """
    heading = ""
    blocks: list[str] = []
    notes: list[str] = []
    for child in element:
        if child.tag == "HEAD" and not heading:
            heading = _clean("".join(child.itertext()))
            continue
        block = _block_text(child)
        if not block:
            continue
        blocks.append(block)
        if child.tag == "CITA":
            notes.append(block)
    return ParsedSection(heading, "\n".join(blocks), " ".join(notes) or None)


# ── 3b. 整個 Part 一次取回（整批同步用）──────────────────────────


@dataclass
class PartSection:
    section: str                # 條號
    heading: str
    text: str
    amendment_note: str | None
    subpart: str                # 所屬 Subpart 的代號（沒有分 Subpart 時為空字串）
    subpart_heading: str        # 所屬 Subpart 的標題


@dataclass
class PartText:
    part: str
    heading: str             # Part 的標題
    authority_note: str      # Part 開頭的法源依據（Authority）
    source_note: str         # Part 開頭的來源註記（Source）：條文沒有自己的沿革註記時適用
    url: str
    sections: list[PartSection]
    # 這個 Part 在 Title 裡的位置。只有「整個 Title 一次取回」時才知道；單獨取一個 Part 時是空的
    chapter: str = ""             # 例如 I
    chapter_heading: str = ""     # 例如 CHAPTER I—FOOD AND DRUG ADMINISTRATION, …
    subchapter: str = ""          # 例如 C
    subchapter_heading: str = ""  # 例如 SUBCHAPTER C—DRUGS: GENERAL
    # 來源有、但這個工具沒有收錄的兩樣東西（只記「有哪些」，讓讀的人知道缺了什麼）：
    appendices: list[str] = field(default_factory=list)          # Part 後面的附錄（Appendix）的標題
    images_by_section: dict[str, int] = field(default_factory=dict)  # {條號: 這一條裡有幾張圖}


def part_url(part: str, date: str) -> str:
    return _url(f"/api/versioner/v1/full/{date}/title-{TITLE}.xml", [("part", part)])


def fetch_part(http: HttpClient, part: str, date: str) -> PartText:
    """取得整個 Part 在某一天當時的全部條文（一次請求）。"""
    url = part_url(part, date)
    return parse_part_xml(http.get(url), part, url)


def parse_part_xml(raw: bytes, expected_part: str, url: str = "") -> PartText:
    """把整個 Part 的 XML 拆成一條一條。回傳的不是指定的 Part 就視為失敗。"""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SourceUnavailable("來源回傳的 XML 無法解析") from exc
    if root.tag != "DIV5" or root.get("N") != expected_part:
        raise SourceUnavailable(
            f"來源回傳的不是所要求的 Part（要求 {expected_part}，收到 {root.tag} {root.get('N')}）"
        )
    return parse_part_element(root, url)


def parse_part_element(root: ET.Element, url: str = "") -> PartText:
    """把一個 Part 的節點（<DIV5>）拆成一條一條。單獨取一個 Part、整個 Title 一次取回，都用這一個函式。"""
    expected_part = root.get("N") or ""

    def child_text(tag: str) -> str:
        node = root.find(tag)
        return _clean("".join(node.itertext())) if node is not None else ""

    sections: list[PartSection] = []

    def walk(node: ET.Element, subpart: str, subpart_heading: str) -> None:
        for child in node:
            if child.tag == "DIV8":  # 條文
                parsed = parse_section_element(child)
                sections.append(
                    PartSection(child.get("N") or "", parsed.heading, parsed.text,
                                parsed.amendment_note, subpart, subpart_heading)
                )
            elif child.tag == "DIV6":  # Subpart
                heading = child.find("HEAD")
                label = _clean("".join(heading.itertext())) if heading is not None else ""
                walk(child, child.get("N") or "", label)
            elif child.tag.startswith("DIV"):  # 其他層級（例如主題分組），沿用目前的 Subpart
                walk(child, subpart, subpart_heading)

    walk(root, "", "")
    images = {
        section.get("N") or "": count
        for section in root.iter("DIV8")
        if (count := sum(1 for _ in section.iter("img")))
    }
    return PartText(
        part=expected_part,
        heading=child_text("HEAD"),
        authority_note=child_text("AUTH"),
        source_note=child_text("SOURCE"),
        url=url,
        sections=[section for section in sections if section.section],
        appendices=[
            _clean("".join(head.itertext()))
            for appendix in root.iter("DIV9") if (head := appendix.find("HEAD")) is not None
        ],
        images_by_section=images,
    )


# ── 3c. 整個 Title 一次取回（整批同步用）────────────────────────


@dataclass
class TitleText:
    url: str
    parts: dict[str, PartText]  # {Part 編號: 內容}，照來源原本的順序；標示為保留、沒有條文的 Part 也在裡面


def title_url(date: str) -> str:
    return _url(f"/api/versioner/v1/full/{date}/title-{TITLE}.xml")


def fetch_title(http: HttpClient, date: str) -> TitleText:
    """取得整個 Title 在某一天當時的全部條文（一次請求，約 20 MB，傳輸時有壓縮）。"""
    url = title_url(date)
    return parse_title_xml(http.get(url, timeout=BULK_TIMEOUT_SECONDS), url)


def parse_title_xml(raw: bytes, url: str = "") -> TitleText:
    """把整個 Title 的 XML 拆成一個一個 Part，並記下每個 Part 在哪一個 Chapter、哪一個 Subchapter。

    結構是 Title（DIV1）> Chapter（DIV3）> Subchapter（DIV4，有的 Chapter 沒有這一層）> Part（DIV5）。
    回傳的不是這個 Title、或裡面一個 Part 都沒有，就視為失敗。
    """
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SourceUnavailable("來源回傳的 XML 無法解析") from exc
    title = root if root.tag == "DIV1" else root.find("DIV1")
    if title is None or title.get("N") != str(TITLE):
        raise SourceUnavailable(f"來源回傳的不是所要求的 Title {TITLE}")
    parts: dict[str, PartText] = {}

    def heading_of(node: ET.Element) -> str:
        head = node.find("HEAD")
        return _clean("".join(head.itertext())) if head is not None else ""

    def walk(node: ET.Element, chapter: tuple[str, str], subchapter: tuple[str, str]) -> None:
        for child in node:
            if child.tag == "DIV5":
                part = parse_part_element(child, url)
                part.chapter, part.chapter_heading = chapter
                part.subchapter, part.subchapter_heading = subchapter
                if part.part in parts:
                    raise SourceUnavailable(f"來源回傳的內容裡 Part {part.part} 出現了兩次")
                parts[part.part] = part
            elif child.tag == "DIV3":
                walk(child, (child.get("N") or "", heading_of(child)), ("", ""))
            elif child.tag == "DIV4":
                walk(child, chapter, (child.get("N") or "", heading_of(child)))
            elif child.tag.startswith("DIV"):
                walk(child, chapter, subchapter)

    walk(title, ("", ""), ("", ""))
    if not parts:
        raise SourceUnavailable(f"來源回傳的 Title {TITLE} 裡沒有任何 Part")
    return TitleText(url, parts)


def _block_text(element: ET.Element) -> str:
    """一個段落的文字。遇到表格時，一列一行、儲存格之間用「|」分隔。

    表格以外的文字——表格的標題（<CAPTION>）、和表格放在同一個區塊裡的說明或註腳——照原本的順序各自一行，
    一個字都不能少：條文裡常寫「見本條的 Table 1」，標題不見了就對不起來。
    """
    if next(element.iter("TR"), None) is None:
        return _clean("".join(element.itertext()))
    lines: list[str] = []

    def keep(text: str | None) -> None:
        cleaned = _clean(text or "")
        if cleaned:
            lines.append(cleaned)

    def walk(node: ET.Element) -> None:
        if node.tag == "TR":
            cells = [_clean("".join(cell.itertext())) for cell in node if cell.tag in ("TH", "TD")]
            if any(cells):
                lines.append(" | ".join(cells))
        elif next(node.iter("TR"), None) is None:
            keep("".join(node.itertext()))  # 裡面沒有表格列的一整塊（標題、說明、註腳）
        else:
            keep(node.text)
            for child in node:
                walk(child)
                keep(child.tail)

    walk(element)
    return "\n".join(lines)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# ── 4. 關鍵字搜尋 ───────────────────────────────────────────────


@dataclass
class SearchPage:
    results: list[dict[str, Any]]
    total: int
    url: str


def search(http: HttpClient, query: str, date: str, per_page: int) -> SearchPage:
    """搜尋 Title 21 在指定日期當時有效的條文。"""
    pairs: list[tuple[str, Any]] = [("query", query)]
    pairs += [("agency_slugs[]", slug) for slug in AGENCY_SLUGS]
    pairs += [("date", date), ("per_page", per_page), ("page", 1)]
    url = _url("/api/search/v1/results", pairs)
    payload = _json(http.get(url), url)
    results = []
    for item in payload.get("results") or []:
        hierarchy = item.get("hierarchy") or {}
        headings = item.get("headings") or {}
        # 只收 Title 21 的「條文」（附錄等其他類型 v0.1 先不處理）
        if str(hierarchy.get("title")) != str(TITLE) or item.get("type") != "Section":
            continue
        if not hierarchy.get("section"):
            continue
        results.append(
            {
                "section": hierarchy["section"],
                "part": hierarchy.get("part"),
                "heading": _strip_tags(headings.get("section") or ""),
                "part_heading": _strip_tags(headings.get("part") or ""),
                "excerpt": _strip_tags(item.get("full_text_excerpt") or ""),
                "starts_on": item.get("starts_on"),
            }
        )
    total = int((payload.get("meta") or {}).get("total_count") or 0)
    return SearchPage(results, total, url)


def _strip_tags(text: str) -> str:
    """搜尋結果的摘要裡夾了 <strong> 等標記，拿掉只留文字。"""
    return _clean(html.unescape(re.sub(r"<[^>]+>", "", text)))
