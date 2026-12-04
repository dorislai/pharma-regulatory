"""Word（.docx）和頁面上的純文字之間的轉換。本機測試頁面與線上示範網站共用。

讀（docx_to_text）：把 Word 的內文照順序取成純文字，比對流程與編輯器用的是同一份文字，
審查意見的引述才標得回去。標題變成「# 」開頭、清單變成「- 」開頭、表格變成「| 欄 | 欄 |」，其餘一段一行。

寫（text_to_docx）：把編輯器裡的文字組回一份 Word，審查意見寫成 Word 原生的註解，標在被指出的那一句上。

只用標準函式庫（zipfile、xml），全部在記憶體裡完成：不寫任何檔案，也不印出內容。
已知的限制（照實寫在頁面與 README）：頁首頁尾、註腳、文字方塊、圖片、字型與顏色不會讀進來；
下載的 Word 是照文字重新組出來的，不是原本那份檔案的版面。
"""

from __future__ import annotations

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


def _run(text: str, bold: bool = False) -> str:
    props = "<w:rPr><w:b/></w:rPr>" if bold else ""
    return f'<w:r>{props}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def _runs_with_comments(text: str, ranges: list[tuple[int, int, int]], bold: bool = False) -> str:
    """把一段字切成幾個 run，註解的開始、結束與參照放在對的位置（範圍可以重疊）。"""
    cuts = sorted({0, len(text), *[r[0] for r in ranges], *[r[1] for r in ranges]})
    out: list[str] = []
    for start, end in zip(cuts, cuts[1:]):
        out.extend(f'<w:commentRangeStart w:id="{number}"/>' for begin, _, number in ranges if begin == start)
        if end > start:
            out.append(_run(text[start:end], bold))
        for _, finish, number in ranges:
            if finish == end:
                out.append(f'<w:commentRangeEnd w:id="{number}"/>')
                out.append(f'<w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr><w:commentReference w:id="{number}"/></w:r>')
    return "".join(out)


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

    stamp = (clock or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    comments_xml = "".join(
        f'<w:comment w:id="{number}" w:author="{escape(comment.author, {chr(34): "&quot;"})}" w:date="{stamp}" w:initials="RC">'
        + "".join(f'<w:p><w:r><w:t xml:space="preserve">{escape(line)}</w:t></w:r></w:p>' for line in (comment.text.split("\n") or [""]))
        + "</w:comment>"
        for number, comment in enumerate(comments))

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
