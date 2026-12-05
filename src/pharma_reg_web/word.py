"""Word（.docx）和頁面上的純文字之間的轉換。本機測試頁面與線上示範網站共用。

讀（docx_to_text）：把 Word 的內文照順序取成純文字，比對流程與編輯器用的是同一份文字，
審查意見的引述才標得回去。標題變成「# 」開頭、清單變成「- 」開頭、表格變成「| 欄 | 欄 |」，其餘一段一行。

寫（text_to_docx）：把編輯器裡的文字組回一份 Word，審查意見寫成 Word 原生的註解，標在被指出的那一句上。

寫回原檔（annotate_docx）：拿使用者上傳的那一份 Word，只換掉改過的段落、加上審查意見的註解，
其他部分（沒改的段落、頁首頁尾、表格框線、編號、圖片、字型）一個位元組都不動。

只用標準函式庫（zipfile、xml），全部在記憶體裡完成：不寫任何檔案，也不印出內容。
已知的限制（照實寫在頁面與 README）：比對用的文字不含頁首頁尾、註腳、文字方塊、圖片、字型與顏色；
寫回原檔時，改過的那一段會變成同一種格式（沿用那一段第一個字的格式），同一段裡混用的粗體、顏色等會不見。
寫不回原檔時（例如檔案的寫法不尋常），頁面改用 text_to_docx 照文字重新組一份，並在畫面上說明。
"""

from __future__ import annotations

import bisect
import html
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"

MAX_PART_BYTES = 30_000_000   # 解壓縮後的 document.xml 最大多少（擋掉壓縮炸彈）
MAX_ENTRIES = 2_000           # 壓縮檔裡最多幾個檔案
MAX_DOCX_BYTES = 2_000_000    # 要寫回的原檔最大多少（和頁面上傳 Word 的上限相同）
MAX_TOTAL_BYTES = 100_000_000  # 寫回原檔時，壓縮檔裡全部檔案解開後加起來最大多少（擋掉壓縮炸彈）

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class WordError(ValueError):
    """Word 檔讀不出來：訊息是一句可以直接給使用者看的白話。"""


# ════════════════════════════════════════════════════════════
# 讀：.docx → 純文字
# ════════════════════════════════════════════════════════════


def _read_part(archive: zipfile.ZipFile, name: str, required: bool) -> bytes | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        if required:
            raise WordError("這個檔案不是 Word 文件（裡面沒有內文）。如果是舊版的 .doc，請先用 Word 另存成 .docx。") from None
        return None
    if info.file_size > MAX_PART_BYTES:
        raise WordError("這份 Word 文件的內容太大了。請先把文件拆成幾份分開比對。")
    data = archive.read(info)
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:  # 正常的 Word 檔不會有；有的話一律不解析
        raise WordError("這份 Word 文件的格式不尋常，為了安全沒有讀取。請用 Word 另存一次再上傳。")
    return data


def _parse(data: bytes) -> ET.Element:
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise WordError("這份 Word 文件已經損壞，讀不出內容。請用 Word 打開確認，另存一次再上傳。") from exc


LIST = -1  # 樣式本身就是清單（例如 List Bullet）：編號寫在樣式裡，段落上看不到


def _heading_styles(styles: bytes | None) -> dict[str, int]:
    """樣式編號 → 標題層級（清單樣式是 LIST）。中文版 Word 的樣式編號常常是數字，所以要看樣式的名稱（heading 1、Title）。"""
    levels: dict[str, int] = {}
    if not styles:
        return levels
    for style in _parse(styles).iter(f"{W}style"):
        style_id = style.get(f"{W}styleId") or ""
        name_node = style.find(f"{W}name")
        name = (name_node.get(f"{W}val") if name_node is not None else "") or ""
        match = re.fullmatch(r"heading\s*([1-6])", name.strip(), flags=re.I)
        if match:
            levels[style_id] = int(match.group(1))
        elif name.strip().lower() == "title":
            levels[style_id] = 1
        elif re.match(r"list (bullet|number)", name.strip(), flags=re.I) or style.find(f"{W}pPr/{W}numPr") is not None:
            levels[style_id] = LIST
    return levels


def _paragraph_text(paragraph: ET.Element) -> str:
    """一段裡的字，照順序。刪除的修訂（w:delText）與功能變數的程式碼（w:instrText）不算。"""
    parts: list[str] = []
    for node in paragraph.iter():
        if node.tag == f"{W}t":
            parts.append(node.text or "")
        elif node.tag == f"{W}tab":
            parts.append("\t")
        elif node.tag in (f"{W}br", f"{W}cr"):
            parts.append(" ")
    return "".join(parts).strip()


def _paragraph_line(paragraph: ET.Element, headings: dict[str, int]) -> str:
    text = _paragraph_text(paragraph)
    if not text:
        return ""
    properties = paragraph.find(f"{W}pPr")
    level = 0
    is_list = False
    if properties is not None:
        style = properties.find(f"{W}pStyle")
        if style is not None:
            level = headings.get(style.get(f"{W}val") or "", 0)
        outline = properties.find(f"{W}outlineLvl")
        if not level and outline is not None and (outline.get(f"{W}val") or "").isdigit():
            value = int(outline.get(f"{W}val"))
            level = value + 1 if value < 6 else 0
        is_list = properties.find(f"{W}numPr") is not None
        if level == LIST:
            level, is_list = 0, True
    if level:
        return f"{'#' * level} {text}"
    if is_list:
        return f"- {text}"
    return text


def _cell_text(cell: ET.Element) -> str:
    texts = [_paragraph_text(paragraph) for paragraph in cell.iter(f"{W}p")]
    return " ".join(text for text in texts if text).replace("|", "／")


def _table_lines(table: ET.Element) -> list[str]:
    rows = []
    for row in table.findall(f"{W}tr"):
        cells = [_cell_text(cell) for cell in row.findall(f"{W}tc")]
        if any(cells):
            rows.append(f"| {' | '.join(cells)} |")
    if len(rows) >= 1:
        columns = rows[0].count(" | ") + 1
        rows.insert(1, f"| {' | '.join(['---'] * columns)} |")
    return rows


def docx_to_text(raw: bytes) -> str:
    """把一份 .docx 的內文取成純文字。讀不出來時丟出 WordError（訊息可以直接給使用者看）。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, ValueError) as exc:
        raise WordError("這個檔案不是有效的 Word（.docx）文件。如果是舊版的 .doc，請先用 Word 另存成 .docx。") from exc
    with archive:
        if len(archive.infolist()) > MAX_ENTRIES:
            raise WordError("這份 Word 文件的格式不尋常，為了安全沒有讀取。請用 Word 另存一次再上傳。")
        document = _parse(_read_part(archive, "word/document.xml", required=True) or b"")
        headings = _heading_styles(_read_part(archive, "word/styles.xml", required=False))
    body = document.find(f"{W}body")
    if body is None:
        raise WordError("這份 Word 文件裡沒有內文。")
    blocks: list[str] = []

    def walk(container: ET.Element) -> None:
        for child in container:
            if child.tag == f"{W}p":
                line = _paragraph_line(child, headings)
                if line:
                    blocks.append(line)
            elif child.tag == f"{W}tbl":
                lines = _table_lines(child)
                if lines:
                    blocks.append("\n".join(lines))
            elif child.tag in (f"{W}sdt", f"{W}sdtContent", f"{W}customXml"):
                walk(child)  # 內容控制項、自訂標記：裡面的段落照樣讀

    walk(body)
    text = "\n\n".join(blocks)
    if not text.strip():
        raise WordError("這份 Word 文件裡讀不到文字（可能整份是圖片或掃描檔）。")
    return text + "\n"


# ════════════════════════════════════════════════════════════
# 寫：純文字 → .docx（審查意見寫成 Word 註解）
# ════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class WordComment:
    quote: str   # 文件裡被指出的原句（和比對流程交回、通過引述核對的那一句相同）
    text: str    # 註解的內容
    author: str = "法規比對"


def _flatten(text: str) -> tuple[str, list[int]]:
    """把連續空白當一個空白（和引述核對的規則相同），並記住每一個字在原文的位置。"""
    flat: list[str] = []
    positions: list[int] = []
    space = False
    for index, char in enumerate(text):
        if char.isspace():
            space = bool(flat)
            continue
        if space:
            flat.append(" ")
            positions.append(index - 1)
            space = False
        flat.append(char)
        positions.append(index)
    return "".join(flat), positions


_QUOTE_MARKS = "\"'“”‘’「」『』"
_ELLIPSIS = re.compile(r"\s*(?:…+|\.{3,})\s*")


def _first_fragment(quote: str) -> str:
    text = (quote or "").strip()
    while len(text) >= 2 and text[0] in _QUOTE_MARKS and text[-1] in _QUOTE_MARKS:
        text = text[1:-1].strip()
    for part in _ELLIPSIS.split(text):
        part = " ".join(part.split())
        if part:
            return part
    return ""


@dataclass
class _Block:
    kind: str           # heading / paragraph / bullet / table
    raw: str            # 編輯器裡那一行原本的樣子（含「# 」「- 」）
    text: str = ""      # 放進 Word 的字
    level: int = 0
    rows: list[list[str]] | None = None
    dropped: int = 0    # raw 開頭去掉了幾個字（「# 」「- 」「> 」）
    added: int = 0      # text 開頭多加了幾個字（清單的「• 」）

    def position(self, raw_position: int) -> int:
        """raw 裡的位置 → text 裡的位置。"""
        return min(max(raw_position - self.dropped + self.added, self.added), len(self.text))


_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^[-*+]\s+(.*)$")
_TABLE_RULE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")


def _blocks(text: str) -> list[_Block]:
    blocks: list[_Block] = []
    table: list[str] = []

    def end_table() -> None:
        if table:
            rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in table if not _TABLE_RULE.match(line.strip())]
            blocks.append(_Block("table", "\n".join(table), rows=rows))
            table.clear()

    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        if stripped.startswith("|"):
            table.append(stripped)
            continue
        end_table()
        if not stripped or re.fullmatch(r"-{3,}|\*{3,}|_{3,}", stripped):
            continue
        heading = _HEADING.match(stripped)
        bullet = _BULLET.match(stripped)
        if heading:
            core = heading.group(2).strip()
            blocks.append(_Block("heading", stripped, core, len(heading.group(1)), dropped=stripped.index(core) if core else len(stripped)))
        elif bullet:
            core = bullet.group(1).strip()
            blocks.append(_Block("bullet", stripped, f"• {core}", dropped=stripped.index(core), added=2))
        elif stripped.startswith(">"):
            core = stripped.lstrip("> ").strip()
            blocks.append(_Block("paragraph", stripped, core, dropped=stripped.index(core) if core else len(stripped)))
        else:
            blocks.append(_Block("paragraph", stripped, stripped))
    end_table()
    return blocks


class _CommentPlacer:
    """決定每一則註解標在哪一段的哪幾個字。找不到原句的註解，放到文件最前面那一段。"""

    def __init__(self, comments: list[WordComment]) -> None:
        self.fragments = [_first_fragment(comment.quote) for comment in comments]
        self.placed: set[int] = set()

    def ranges(self, text: str) -> list[tuple[int, int, int]]:
        """這段文字裡要標的範圍：（開始, 結束, 註解編號）。"""
        flat, positions = _flatten(text)
        found = []
        for number, fragment in enumerate(self.fragments):
            if number in self.placed or not fragment:
                continue
            index = flat.find(fragment)
            if index < 0:
                continue
            found.append((positions[index], positions[index + len(fragment) - 1] + 1, number))
            self.placed.add(number)
        return found

    def leftovers(self) -> list[int]:
        return [number for number in range(len(self.fragments)) if number not in self.placed]


def _run(text: str, bold: bool = False, props: str | None = None) -> str:
    """一個 run。props 是現成的 <w:rPr>（寫回原檔時沿用那一段第一個字的格式）；換行寫成 w:br、定位字元寫成 w:tab。"""
    if props is None:
        props = "<w:rPr><w:b/></w:rPr>" if bold else ""
    pieces = []
    for part in re.split(r"(\n|\t)", text):
        if part == "\n":
            pieces.append("<w:br/>")
        elif part == "\t":
            pieces.append("<w:tab/>")
        elif part:
            pieces.append(f'<w:t xml:space="preserve">{escape(part)}</w:t>')
    return f"<w:r>{props}{''.join(pieces)}</w:r>"


COMMENT_REFERENCE_STYLE = '<w:rPr><w:rStyle w:val="CommentReference"/></w:rPr>'


def _runs_with_comments(text: str, ranges: list[tuple[int, int, int]], bold: bool = False,
                        props: str | None = None, reference: str = COMMENT_REFERENCE_STYLE) -> str:
    """把一段字切成幾個 run，註解的開始、結束與參照放在對的位置（範圍可以重疊）。

    寫回原檔時 props 是那一段原本第一個字的格式；reference 是空的（原檔不一定有註解參照的樣式）。
    """
    cuts = sorted({0, len(text), *[r[0] for r in ranges], *[r[1] for r in ranges]})
    out: list[str] = []
    for start, end in zip(cuts, cuts[1:]):
        out.extend(f'<w:commentRangeStart w:id="{number}"/>' for begin, _, number in ranges if begin == start)
        if end > start:
            out.append(_run(text[start:end], bold, props))
        for _, finish, number in ranges:
            if finish == end:
                out.append(_comment_end(number, reference))
    if not out and props:  # 改成空白的一段：留一個空的 run，帶著原本的格式
        out.append(f"<w:r>{props}</w:r>")
    return "".join(out)


def _comment_end(number: int, reference: str = COMMENT_REFERENCE_STYLE) -> str:
    return f'<w:commentRangeEnd w:id="{number}"/><w:r>{reference}<w:commentReference w:id="{number}"/></w:r>'


def _paragraph(text: str, ranges: list[tuple[int, int, int]], style: str | None = None, bold: bool = False, extra: str = "") -> str:
    props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    return f"<w:p>{props}{extra}{_runs_with_comments(text, ranges, bold)}</w:p>"


def text_to_docx(text: str, title: str = "", comments: list[WordComment] | None = None,
                 clock: datetime | None = None) -> bytes:
    """把編輯器裡的文字組成一份 .docx。comments 會寫成 Word 原生的註解。"""
    comments = comments or []
    placer = _CommentPlacer(comments)
    body: list[str] = []

    if title:
        body.append(_paragraph(title, [], style="Title"))
    for block in _blocks(text):
        if block.kind == "table" and block.rows:
            columns = max(len(row) for row in block.rows)
            grid = "".join("<w:gridCol/>" for _ in range(columns))
            rows_xml = []
            for row_number, row in enumerate(block.rows):
                cells = []
                for cell in row + [""] * (columns - len(row)):
                    cells.append(f'<w:tc><w:tcPr><w:tcW w:w="0" w:type="auto"/></w:tcPr>'
                                 f"{_paragraph(cell, placer.ranges(cell), bold=row_number == 0)}</w:tc>")
                rows_xml.append(f"<w:tr>{''.join(cells)}</w:tr>")
            body.append('<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:w="0" w:type="auto"/></w:tblPr>'
                        f"<w:tblGrid>{grid}</w:tblGrid>{''.join(rows_xml)}</w:tbl>")
            continue
        # 先拿編輯器裡那一行原本的樣子找原句（引述可能含「# 」），再換算成放進 Word 的字的位置
        ranges = []
        for begin, end, number in placer.ranges(block.raw):
            begin, end = block.position(begin), block.position(end)
            if end <= begin:  # 引述只標到「# 」這類符號：整段標起來
                begin, end = 0, len(block.text)
            ranges.append((begin, end, number))
        style = f"Heading{min(block.level, 3)}" if block.kind == "heading" else None
        body.append(_paragraph(block.text, ranges, style=style))

    # 文件裡找不到原句的註解（例如「文件未提及」、原句已經改掉）：放到最前面一段，整段標起來
    leftovers = placer.leftovers()
    if leftovers:
        note = "（以下審查意見在文件裡沒有對應的句子）"
        ranges = [(0, len(note), number) for number in leftovers]
        body.insert(1 if title else 0, _paragraph(note, ranges))

    comments_xml = _comments_xml(comments, clock)

    document = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{W_NS}">'
        f"<w:body>{''.join(body)}"
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        'w:header="851" w:footer="992" w:gutter="0"/></w:sectPr></w:body></w:document>')
    parts = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
            "</Types>"),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>"),
        "word/_rels/document.xml.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>'
            "</Relationships>"),
        "word/styles.xml": _STYLES,
        "word/comments.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:comments xmlns:w="{W_NS}">{comments_xml}</w:comments>',
        "word/document.xml": document,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), content.encode("utf-8"),
                             compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()


def _comments_xml(comments: list[WordComment], clock: datetime | None, first_id: int = 0) -> str:
    """每一則審查意見寫成一個 w:comment（編號從 first_id 開始）。"""
    stamp = (clock or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return "".join(
        f'<w:comment w:id="{first_id + number}" w:author="{escape(comment.author, {chr(34): "&quot;"})}" w:date="{stamp}" w:initials="RC">'
        + "".join(f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>' for line in (comment.text.split("\n") or [""]))
        + "</w:comment>"
        for number, comment in enumerate(comments))


_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    f'<w:styles xmlns:w="{W_NS}">'
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft JhengHei"/>'
    '<w:sz w:val="22"/><w:lang w:val="en-US" w:eastAsia="zh-TW"/></w:rPr></w:rPrDefault>'
    '<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="300" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
    '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
    '<w:pPr><w:spacing w:after="240"/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
    '<w:pPr><w:keepNext/><w:spacing w:before="240" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/><w:sz w:val="32"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
    '<w:pPr><w:keepNext/><w:spacing w:before="200" w:after="100"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading3"><w:name w:val="heading 3"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/>'
    '<w:pPr><w:keepNext/><w:spacing w:before="160" w:after="80"/><w:outlineLvl w:val="2"/></w:pPr><w:rPr><w:b/><w:sz w:val="24"/></w:rPr></w:style>'
    '<w:style w:type="character" w:styleId="CommentReference"><w:name w:val="annotation reference"/><w:rPr><w:sz w:val="16"/></w:rPr></w:style>'
    '<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>'
    '<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="auto"/><w:insideV w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
    "</w:tblBorders></w:tblPr></w:style>"
    "</w:styles>"
)


# ════════════════════════════════════════════════════════════
# 寫回原檔：改過的段落換掉、審查意見寫成註解，其他一個位元組都不動
# ════════════════════════════════════════════════════════════
#
# 段落的編號：document.xml 裡每一個 w:p，照在檔案裡出現的順序（表格裡的、文字方塊裡的都算）從 0 開始數。
# 頁面在顯示前也照同一個規則替每一段做記號（它找的是同一個命名空間裡的 p），所以兩邊數到的是同一段。
# 為了保證「沒改的地方一個位元組都不動」，這裡不把整份 XML 解析再寫回去（那樣會改掉命名空間的寫法），
# 而是找出每一段在原文裡的起訖位置，只替換或插入需要的那幾小段文字。

_TOKEN = re.compile(
    r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<!.*?>"
    r"|<(/?)([^\s/>]+)((?:\s+[^\s=/>]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*)\s*(/?)>",
    re.S)
_MARKERS = ("bookmarkStart", "commentRangeStart")  # 改寫一段時原樣留在最前面的記號
_END_MARKERS = ("bookmarkEnd", "commentRangeEnd")   # 原樣留在最後面的記號


class _Node:
    """XML 裡的一個元素在原文的位置：start～end 是整個元素，inner～inner_end 是裡面的內容（自己結束的元素沒有內容）。"""

    __slots__ = ("name", "start", "end", "inner", "inner_end", "children")

    def __init__(self, name: str, start: int, inner: int | None) -> None:
        self.name, self.start, self.inner = name, start, inner
        self.end = self.inner_end = -1
        self.children: list[_Node] = []


def _scan(xml: str) -> tuple[_Node, list[_Node]]:
    """找出每一個元素的起訖位置。回傳（根元素, 依出現順序的全部元素）。"""
    root = _Node("", 0, 0)
    stack = [root]
    order: list[_Node] = []
    for match in _TOKEN.finditer(xml):
        name = match.group(2)
        if name is None:  # 註解、處理指令、宣告
            continue
        if match.group(1):  # 結束標記
            node = stack.pop()
            if node.name != name or not stack:
                raise WordError("這份 Word 文件的格式不尋常，沒辦法寫回原檔。")
            node.inner_end, node.end = match.start(), match.end()
            continue
        node = _Node(name, match.start(), None if match.group(4) else match.end())
        stack[-1].children.append(node)
        order.append(node)
        if match.group(4):
            node.end = match.end()
        else:
            stack.append(node)
    if len(stack) != 1:
        raise WordError("這份 Word 文件的格式不尋常，沒辦法寫回原檔。")
    return root, order


def _word_prefix(xml: str) -> str:
    """Word 內文的命名空間在這份檔案裡用的字首。只接受最常見的 w（其他寫法太少見，交給頁面改用重新組的那一條路）。"""
    head = re.search(r"<[^?!][^>]*>", xml)
    declared = re.findall(r'xmlns:([\w.-]+)\s*=\s*["\']' + re.escape(W_NS) + r'["\']', head.group(0) if head else "")
    if "w" not in declared:
        raise WordError("這份 Word 文件的寫法不尋常，沒辦法寫回原檔。")
    return "w"


def _local(node: _Node) -> str:
    return node.name.split(":", 1)[-1]


def _is(node: _Node, local: str) -> bool:
    return node.name == f"w:{local}"


def _node_text(xml: str, node: _Node, pieces: list[str]) -> None:
    """一個元素裡的字（和 docx_to_text 同樣的規則：w:t 的字、定位字元、換行）。裡面另外一段（文字方塊）不算。"""
    for child in node.children:
        if _is(child, "p"):
            continue
        if _is(child, "t") and child.inner is not None:
            pieces.append(html.unescape(xml[child.inner:child.inner_end]))
        elif _is(child, "tab"):
            pieces.append("\t")
        elif _is(child, "br") or _is(child, "cr"):
            pieces.append(" ")
        else:
            _node_text(xml, child, pieces)


def _child_spans(xml: str, paragraph: _Node) -> tuple[str, list[tuple[int, int, _Node]]]:
    """一段的字，以及每一個直接下層的元素佔了這段字的哪幾個位置。"""
    text = ""
    spans = []
    for child in paragraph.children:
        pieces: list[str] = []
        if _is(child, "t") and child.inner is not None:
            pieces.append(html.unescape(xml[child.inner:child.inner_end]))
        elif not _is(child, "p"):
            _node_text(xml, child, pieces)
        part = "".join(pieces)
        spans.append((len(text), len(text) + len(part), child))
        text += part
    return text, spans


def _first_run_props(xml: str, paragraph: _Node) -> str:
    """這一段第一個字的格式（第一個 w:r 的 w:rPr，原文照抄）。段落記號自己的格式（w:pPr 裡的）不算。"""
    def find(node: _Node) -> str | None:
        for child in node.children:
            if _is(child, "pPr") or _is(child, "p"):
                continue
            if _is(child, "r"):
                props = next((item for item in child.children if _is(item, "rPr")), None)
                return xml[props.start:props.end] if props is not None else ""
            found = find(child)
            if found is not None:
                return found
        return None

    return find(paragraph) or ""


def _has_reference(node: _Node) -> bool:
    return _is(node, "commentReference") or any(_has_reference(child) for child in node.children)


def _rewrite_paragraph(xml: str, paragraph: _Node, text: str, ranges: list[tuple[int, int, int]]) -> str:
    """改過的一段：段落的屬性與格式（w:pPr）、書籤、原有的註解記號原樣留下，字換成一個帶原本格式的 run。"""
    opening = xml[paragraph.start:paragraph.inner if paragraph.inner is not None else paragraph.end]
    if paragraph.inner is None:  # 原本是空的一段（<w:p/>）
        opening = re.sub(r"\s*/>$", ">", opening)
    head, front, back = [], [], []
    for child in paragraph.children:
        if _is(child, "pPr"):
            head.append(xml[child.start:child.end])
        elif _local(child) in _MARKERS:
            front.append(xml[child.start:child.end])
        elif _local(child) in _END_MARKERS or (_is(child, "r") and _has_reference(child)):
            back.append(xml[child.start:child.end])
    runs = _runs_with_comments(text, ranges, props=_first_run_props(xml, paragraph), reference="")
    return f"{opening}{''.join(head)}{''.join(front)}{runs}{''.join(back)}</w:p>"


def _insert_before(content: str, closing: str, addition: str) -> str:
    """在最後一個結束標記（例如 </Types>）前面插入一段。找不到就是格式不尋常。"""
    position = content.rfind(closing)
    if position < 0:
        raise WordError("這份 Word 文件的格式不尋常，沒辦法寫回原檔。")
    return content[:position] + addition + content[position:]


def _contains_paragraph(node: _Node) -> bool:
    return any(_is(child, "p") or _contains_paragraph(child) for child in node.children)


def _word_quote(quote: str) -> str:
    """比對用的文字從 Word 取出來時，標題前面加了「# 」、清單加了「- 」、表格一列寫成「| 欄 | 欄 |」；
    原檔裡沒有這些記號，所以先拿掉（和頁面上 app.js 的 wordQuote 同一個規則）。"""
    lines = [re.sub(r"\s*\|\s*", " ", re.sub(r"^\s*(?:#{1,6}\s+|[-*+]\s+|>\s?)", "", line))
             for line in (quote or "").split("\n")]
    return "\n".join(lines)


def _place_in_document(texts: list[str], comments: list[WordComment]) -> dict[int, list[tuple[int, int, int]]]:
    """每一則註解落在哪一段的哪幾個字：段落編號 → [（開始, 結束, 註解編號）]。找不到的不在裡面。"""
    whole = "\n".join(texts)
    starts, position = [], 0
    for text in texts:
        starts.append(position)
        position += len(text) + 1
    flat, positions = _flatten(whole)
    placed: dict[int, list[tuple[int, int, int]]] = {}
    for number, comment in enumerate(comments):
        fragment = _first_fragment(_word_quote(comment.quote))
        index = flat.find(fragment) if fragment else -1
        if index < 0:
            continue
        begin, end = positions[index], positions[index + len(fragment) - 1] + 1
        paragraph = bisect.bisect_right(starts, begin) - 1
        start = starts[paragraph]
        placed.setdefault(paragraph, []).append((begin - start, min(end, start + len(texts[paragraph])) - start, number))
    return placed


def paragraph_count(original: bytes) -> int:
    """document.xml 裡一共有幾個 w:p（頁面用來確認它數的段落和這裡一樣）。"""
    xml, archive = _open_document(original)
    archive.close()
    return sum(1 for node in _scan(xml)[1] if _is(node, "p"))


def _open_document(original: bytes) -> tuple[str, zipfile.ZipFile]:
    if len(original) > MAX_DOCX_BYTES:
        raise WordError("這份 Word 文件太大了，沒辦法寫回原檔。")
    try:
        archive = zipfile.ZipFile(io.BytesIO(original))
    except (zipfile.BadZipFile, ValueError) as exc:
        raise WordError("這個檔案不是有效的 Word（.docx）文件。") from exc
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES or sum(info.file_size for info in infos) > MAX_TOTAL_BYTES:
        raise WordError("這份 Word 文件的格式不尋常，為了安全沒有讀取。請用 Word 另存一次再上傳。")
    data = _read_part(archive, "word/document.xml", required=True) or b""
    try:
        xml = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WordError("這份 Word 文件的寫法不尋常，沒辦法寫回原檔。") from exc
    return xml, archive


def annotate_docx(original: bytes, paragraph_edits: dict[int, str], comments: list[WordComment],
                  clock: datetime | None = None) -> bytes:
    """拿原本那一份 Word，換掉改過的段落、把審查意見寫成 Word 的註解，回傳新的一份（全部在記憶體裡）。

    paragraph_edits：段落編號（document.xml 裡第幾個 w:p，從 0 數）→ 改過之後的字（\\n 是段落裡的換行，\\t 是定位字元）。
    註解標在被指出的那一句第一段所在的 run 上（不切開原本的 run，沒改的段落只多了註解的記號）；
    文件裡找不到原句的註解，放在文件最前面新加的一段，和 text_to_docx 一樣。
    沒有改、也沒有被標註解的段落，一個位元組都不動；其他檔案（頁首頁尾、樣式、圖片）原樣搬過去。
    寫不回去時丟出 WordError（訊息可以直接給使用者看）。
    """
    xml, archive = _open_document(original)
    with archive:
        _word_prefix(xml)
        parsed = _parse(xml.encode("utf-8"))
        root, order = _scan(xml)
        paragraphs = [node for node in order if _is(node, "p")]
        if len(paragraphs) != sum(1 for _ in parsed.iter(f"{W}p")):
            raise WordError("這份 Word 文件的寫法不尋常，沒辦法寫回原檔。")
        for index in paragraph_edits:
            if not 0 <= index < len(paragraphs):
                raise WordError("要改的段落和這份 Word 文件對不起來，沒辦法寫回原檔。")
        edited = {id(paragraphs[index]): text for index, text in paragraph_edits.items()}
        if any(_contains_paragraph(paragraphs[index]) for index in paragraph_edits):
            raise WordError("改到的段落裡有文字方塊，沒辦法寫回原檔。")

        rels_name = "word/_rels/document.xml.rels"
        rels = (_read_part(archive, rels_name, required=False) or b"").decode("utf-8", "replace")
        types = (_read_part(archive, "[Content_Types].xml", required=True) or b"").decode("utf-8", "replace")
        comments_part = None
        if rels:
            found = re.search(r'<Relationship\b[^>]*Type="[^"]*/relationships/comments"[^>]*>', rels)
            if found:
                target = re.search(r'Target="([^"]+)"', found.group(0))
                comments_part = "word/" + target.group(1).lstrip("/").removeprefix("word/") if target else None
        existing = (_read_part(archive, comments_part, required=False) or b"").decode("utf-8") if comments_part else ""
        if existing and ("<!DOCTYPE" in existing or "<!ENTITY" in existing):
            raise WordError("這份 Word 文件的格式不尋常，為了安全沒有讀取。請用 Word 另存一次再上傳。")
        used = [int(number) for number in re.findall(r'<w:comment\b[^>]*\bw:id="(-?\d+)"', existing)]
        first_id = max(used, default=-1) + 1

        # 每一則註解標在哪一段：和頁面上的編輯器一樣，把全部段落接成一份字（段落之間換行）去找原句的第一段，
        # 找到的位置落在哪一段就標在那一段（跨到下一段的部分不標）。表格的每一格是自己一段，所以也找得到
        texts = [edited[id(node)] if id(node) in edited else (_child_spans(xml, node)[0] if node.inner is not None else "")
                 for node in paragraphs]
        ranges_of = _place_in_document(texts, comments)
        placed = {number for found in ranges_of.values() for _, _, number in found}
        changes: list[tuple[int, int, str]] = []  # （開始, 結束, 換成的字）；開始等於結束就是插入
        for index, node in enumerate(paragraphs):
            found = ranges_of.get(index, [])
            if id(node) in edited:
                ranges = [(begin, end, first_id + number) for begin, end, number in found]
                changes.append((node.start, node.end, _rewrite_paragraph(xml, node, edited[id(node)], ranges)))
                continue
            if node.inner is None or not found:
                continue
            _, spans = _child_spans(xml, node)
            for begin, end, number in found:
                first = next((child for low, high, child in spans if low <= begin < high), None)
                last = next((child for low, high, child in reversed(spans) if low < end <= high), None)
                if first is None or last is None:
                    placed.discard(number)  # 不會發生（找得到字就一定落在某個元素裡）；保險起見放到最前面
                    continue
                changes.append((first.start, first.start, f'<w:commentRangeStart w:id="{first_id + number}"/>'))
                changes.append((last.end, last.end, _comment_end(first_id + number, "")))
        leftovers = [number for number in range(len(comments)) if number not in placed]
        if leftovers:
            body = next((child for child in root.children[0].children if _is(child, "body")), None) if root.children else None
            if body is None or body.inner is None:
                raise WordError("這份 Word 文件裡沒有內文，沒辦法寫回原檔。")
            note = "（以下審查意見在文件裡沒有對應的句子）"
            ranges = [(0, len(note), first_id + number) for number in leftovers]
            changes.append((body.inner, body.inner, f"<w:p>{_runs_with_comments(note, ranges, reference='')}</w:p>"))

        # 從後面往前換，前面的位置才不會跑掉；同一個位置的插入照加進來的順序
        for position, (start, end, replacement) in sorted(enumerate(changes), key=lambda item: (item[1][0], item[0]), reverse=True):
            xml = xml[:start] + replacement + xml[end:]
        _parse(xml.encode("utf-8"))  # 換完之後還要是合格的 XML

        replaced = {"word/document.xml": xml.encode("utf-8")}
        if comments:
            entries = _comments_xml(comments, clock, first_id)
            if existing:
                if not re.search(r'xmlns:w\s*=\s*["\']' + re.escape(W_NS), existing):
                    raise WordError("這份 Word 文件的寫法不尋常，沒辦法寫回原檔。")
                replaced[comments_part] = _insert_before(existing, "</w:comments>", entries).encode("utf-8")
                _parse(replaced[comments_part])
            else:
                comments_part = "word/comments.xml"
                if comments_part in archive.namelist():
                    raise WordError("這份 Word 文件的格式不尋常，沒辦法寫回原檔。")
                replaced[comments_part] = (
                    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:comments xmlns:w="{W_NS}">{entries}</w:comments>'
                ).encode("utf-8")
                taken = set(re.findall(r'Id="([^"]+)"', rels))
                rel_id = next(f"rIdComments{n}" for n in range(1, 10_000) if f"rIdComments{n}" not in taken)
                relationship = (f'<Relationship Id="{rel_id}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                                'relationships/comments" Target="comments.xml"/>')
                if rels:
                    replaced[rels_name] = _insert_before(rels, "</Relationships>", relationship).encode("utf-8")
                else:
                    replaced[rels_name] = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships '
                                           'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                           f"{relationship}</Relationships>").encode("utf-8")
            if f'PartName="/{comments_part}"' not in types:
                replaced["[Content_Types].xml"] = _insert_before(types, "</Types>", (
                    f'<Override PartName="/{comments_part}" '
                    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>')).encode("utf-8")

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as output:
            names = set()
            for info in archive.infolist():
                names.add(info.filename)
                data = replaced.get(info.filename)
                copy = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                copy.external_attr = info.external_attr
                output.writestr(copy, archive.read(info) if data is None else data, compress_type=info.compress_type)
            for name, data in replaced.items():
                if name not in names:
                    output.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data,
                                    compress_type=zipfile.ZIP_DEFLATED)
        return buffer.getvalue()
