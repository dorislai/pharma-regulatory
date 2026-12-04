"""Word（.docx）的讀與寫：內文照順序取成純文字、壞掉或不尋常的檔案照實拒絕、審查意見寫成 Word 註解並標在對的地方。

測試用的 Word 檔是在記憶體裡用最少的 XML 組出來的（不需要另外安裝套件），刻意用中文版 Word 常見的寫法：
樣式編號是數字、名稱才寫 heading 1；清單的編號寫在樣式裡；表格、刪除的修訂、內容控制項。
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

import pytest

from pharma_reg_web.word import W_NS, WordComment, WordError, docx_to_text, text_to_docx

W = f"{{{W_NS}}}"


def docx(body: str, styles: str = "", extra: dict[str, bytes] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{W_NS}"><w:body>{body}</w:body></w:document>')
        if styles:
            archive.writestr("word/styles.xml", f'<w:styles xmlns:w="{W_NS}">{styles}</w:styles>')
        for name, content in (extra or {}).items():
            archive.writestr(name, content)
    return buffer.getvalue()


def p(text: str, style: str = "", numbered: bool = False) -> str:
    props = ""
    if style or numbered:
        props = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + ("<w:numPr><w:numId w:val=\"1\"/></w:numPr>" if numbered else "") + "</w:pPr>"
    return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"


STYLES = (
    '<w:style w:styleId="1"><w:name w:val="heading 1"/></w:style>'
    '<w:style w:styleId="2"><w:name w:val="heading 2"/></w:style>'
    '<w:style w:styleId="a3"><w:name w:val="List Bullet"/></w:style>'
)


def test_the_body_is_read_in_order_with_headings_lists_and_tables():
    body = (
        p("設備清潔作業程序", style="1")
        + p("本程序適用於外銷美國之產品。")
        + p("1. 目的", style="2")
        + "<w:p><w:r><w:t>設備每次使用後</w:t></w:r><w:r><w:rPr><w:b/></w:rPr><w:t>清潔</w:t></w:r>"
          "<w:del><w:r><w:delText>（刪掉的字）</w:delText></w:r></w:del><w:ins><w:r><w:t>並填寫紀錄。</w:t></w:r></w:ins></w:p>"
        + p("清潔劑依清單選用", style="a3")
        + p("由品保核准", numbered=True)
        + "<w:tbl><w:tr><w:tc>" + p("項目") + "</w:tc><w:tc>" + p("內容") + "</w:tc></w:tr>"
          "<w:tr><w:tc>" + p("版次") + "</w:tc><w:tc>" + p("03 | A") + "</w:tc></w:tr></w:tbl>"
        + "<w:sdt><w:sdtContent>" + p("內容控制項裡的字") + "</w:sdtContent></w:sdt>"
        + p("")
    )
    assert docx_to_text(docx(body, STYLES)) == (
        "# 設備清潔作業程序\n\n本程序適用於外銷美國之產品。\n\n## 1. 目的\n\n"
        "設備每次使用後清潔並填寫紀錄。\n\n- 清潔劑依清單選用\n\n- 由品保核准\n\n"
        "| 項目 | 內容 |\n| --- | --- |\n| 版次 | 03 ／ A |\n\n內容控制項裡的字\n"
    )


@pytest.mark.parametrize(("raw", "words"), [
    (b"not a zip at all", "不是有效的 Word"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1old .doc", "另存成 .docx"),
])
def test_files_that_are_not_word_documents_are_refused_plainly(raw: bytes, words: str):
    with pytest.raises(WordError, match=words):
        docx_to_text(raw)


def test_a_zip_without_a_body_or_without_text_is_refused():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("hello.txt", "x")
    with pytest.raises(WordError, match="沒有內文"):
        docx_to_text(buffer.getvalue())
    with pytest.raises(WordError, match="讀不到文字"):
        docx_to_text(docx("<w:p><w:r><w:drawing/></w:r></w:p>"))
    with pytest.raises(WordError, match="損壞"):
        docx_to_text(docx("<w:p><w:r><w:t>沒有結尾"))


def test_unusual_xml_is_not_parsed_at_all():
    """正常的 Word 檔不會有 DOCTYPE 或 ENTITY；有的話不解析（擋掉實體展開這類攻擊）。"""
    bomb = b'<?xml version="1.0"?><!DOCTYPE w [<!ENTITY a "aaaaaaaaaa">]><w:document xmlns:w="x"/>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", bomb)
    with pytest.raises(WordError, match="為了安全沒有讀取"):
        docx_to_text(buffer.getvalue())


def test_a_huge_body_is_refused_before_it_is_unpacked(monkeypatch: pytest.MonkeyPatch):
    import pharma_reg_web.word as word
    monkeypatch.setattr(word, "MAX_PART_BYTES", 100)
    with pytest.raises(WordError, match="太大"):
        docx_to_text(docx(p("字" * 200)))


def placed(data: bytes) -> dict[str, str]:
    """每一則註解標到的字：{註解內容: 被標起來的字}。"""
    archive = zipfile.ZipFile(io.BytesIO(data))
    document = archive.read("word/document.xml").decode("utf-8")
    comments = ET.fromstring(archive.read("word/comments.xml"))
    texts = {c.get(f"{W}id"): "".join(t.text or "" for t in c.iter(f"{W}t")) for c in comments.iter(f"{W}comment")}
    marked = {}
    for key, text in texts.items():  # 一則一則找：同一段可以有好幾則註解（範圍會重疊）
        match = re.search(rf'<w:commentRangeStart w:id="{key}"/>(.*?)<w:commentRangeEnd w:id="{key}"/>', document)
        assert match, f"註解 {text} 沒有標在任何字上"
        marked[text] = "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", match.group(1)))
    return marked


def test_comments_are_written_as_word_comments_on_the_quoted_sentence():
    text = ("# 設備清潔作業程序\n\n本程序適用於外銷美國之產品。\n\n設備每次使用後清潔\n並填寫紀錄。\n\n"
            "- 清潔劑由作業員視情況選用\n\n| 項目 | 內容 |\n| --- | --- |\n| 版次 | 03 |\n")
    data = text_to_docx(text, comments=[
        WordComment("設備每次使用後清潔", "一般段落"),
        WordComment("# 設備清潔作業程序", "標題（引述含「# 」）"),
        WordComment("清潔劑由作業員視情況選用", "清單"),
        WordComment("版次", "表格"),
        WordComment("", "文件未提及"),
        WordComment("文件裡已經沒有這一句", "原句改掉了"),
        WordComment("「本程序適用於外銷美國之產品」", "引號與刪節號照引述核對的規則"),
    ], clock=datetime(2026, 12, 4, tzinfo=timezone.utc))
    assert placed(data) == {
        "一般段落": "設備每次使用後清潔",
        "標題（引述含「# 」）": "設備清潔作業程序",
        "清單": "清潔劑由作業員視情況選用",
        "表格": "版次",
        "文件未提及": "（以下審查意見在文件裡沒有對應的句子）",
        "原句改掉了": "（以下審查意見在文件裡沒有對應的句子）",
        "引號與刪節號照引述核對的規則": "本程序適用於外銷美國之產品",
    }
    # 組出來的檔案讀得回來：標題、清單、表格都還在
    again = docx_to_text(data)
    assert again.startswith("（以下審查意見在文件裡沒有對應的句子）\n\n# 設備清潔作業程序\n\n")
    assert "| 版次 | 03 |" in again and "• 清潔劑由作業員視情況選用" in again
    # 同一份內容組兩次，檔案一模一樣（壓縮檔裡的時間是固定的）
    assert data == text_to_docx(text, comments=[
        WordComment("設備每次使用後清潔", "一般段落"), WordComment("# 設備清潔作業程序", "標題（引述含「# 」）"),
        WordComment("清潔劑由作業員視情況選用", "清單"), WordComment("版次", "表格"), WordComment("", "文件未提及"),
        WordComment("文件裡已經沒有這一句", "原句改掉了"), WordComment("「本程序適用於外銷美國之產品」", "引號與刪節號照引述核對的規則"),
    ], clock=datetime(2026, 12, 4, tzinfo=timezone.utc))


def test_text_that_looks_like_markup_is_escaped():
    data = text_to_docx("<script>alert(1)</script> & \"引號\"\n", title="A & B", comments=[WordComment("& \"引號\"", "<b>註解</b>", author="王 \"QA\"")])
    document = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
    assert "<script>" not in document and "&lt;script&gt;" in document
    ET.fromstring(document)  # 組出來的 XML 是合法的
    ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("word/comments.xml"))
    assert docx_to_text(data).splitlines()[0] == "# A & B" or docx_to_text(data).startswith("A & B")


def test_an_edited_comment_keeps_the_ai_original_and_the_human_edit_as_separate_lines():
    """審閱者改過的意見：「AI 原意見」與「人工修改」各一段，都寫進 Word 的註解。"""
    note = "[21 CFR 211.67] 部分符合：清潔\nAI 原意見：判定「部分符合」；建議：寫明清潔頻率\n人工修改：判定「不符合」；建議：加一步目視檢查（Doris，2026/12/4）\n處理：已修正"
    data = text_to_docx("設備每次使用後清潔\n", comments=[WordComment("設備每次使用後清潔", note, author="Doris")],
                        clock=datetime(2026, 12, 4, tzinfo=timezone.utc))
    comments = zipfile.ZipFile(io.BytesIO(data)).read("word/comments.xml").decode("utf-8")
    paragraphs = re.findall(r"<w:p><w:r><w:t[^>]*>([^<]*)</w:t></w:r></w:p>", comments)
    assert paragraphs[1].startswith("AI 原意見：") and paragraphs[2].startswith("人工修改：") and 'w:author="Doris"' in comments


# ════════════════════════════════════════════════════════════
# 寫回原檔（annotate_docx）
# ════════════════════════════════════════════════════════════

# 一份像是真的 Word 存出來的檔案：命名空間很多（mc:Ignorable 要靠宣告留著）、頁首有一個表格、內文有標題、
# 一段混用粗體的字、清單編號、表格（表格裡也有段落）、空的一段、書籤，最後是版面設定。
NAMESPACES = (
    f'xmlns:w="{W_NS}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" mc:Ignorable="w14"'
)
REAL_BODY = (
    '<w:p w14:paraId="1A2B3C4D"><w:pPr><w:pStyle w:val="1"/></w:pPr><w:r><w:t>設備清潔作業程序</w:t></w:r></w:p>\n'
    '<w:p><w:pPr><w:jc w:val="both"/></w:pPr><w:bookmarkStart w:id="0" w:name="_Toc1"/>'
    '<w:r><w:rPr><w:rFonts w:ascii="Arial" w:eastAsia="標楷體"/><w:sz w:val="24"/></w:rPr><w:t xml:space="preserve">本程序適用於</w:t></w:r>'
    '<w:r><w:rPr><w:b/></w:rPr><w:t>外銷美國</w:t></w:r><w:r><w:t>之產品。</w:t></w:r><w:bookmarkEnd w:id="0"/></w:p>\n'
    '<w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>設備每次使用後清潔。</w:t></w:r>'
    '<w:r><w:t>並填寫紀錄。</w:t></w:r></w:p>\n'
    '<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/></w:tblPr><w:tr><w:tc><w:p><w:r><w:t>項目</w:t></w:r></w:p></w:tc>'
    '<w:tc><w:p><w:r><w:rPr><w:i/></w:rPr><w:t>版次 03</w:t></w:r></w:p></w:tc></w:tr></w:tbl>\n'
    '<w:p/>\n'
    '<w:p><w:r><w:t>最後一段 &amp; 結尾。</w:t></w:r></w:p>\n'
    '<w:sectPr><w:headerReference w:type="default" r:id="rId9"/><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'
)
HEADER = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n<w:hdr {NAMESPACES}><w:tbl><w:tr><w:tc>'
          '<w:p><w:r><w:t>文件編號 SOP-MF-014</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:hdr>')


def real_docx(body: str = REAL_BODY, comments: str | None = None) -> bytes:
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId9" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/header" Target="header1.xml"/>'
            + ('<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/comments" Target="comments.xml"/>'
               if comments is not None else "")
            + "</Relationships>")
    types = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="xml" ContentType="application/xml"/>'
             + ('<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>'
                if comments is not None else "")
             + "</Types>")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", types)
        archive.writestr("word/document.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
                                              f"<w:document {NAMESPACES}><w:body>{body}</w:body></w:document>")
        archive.writestr("word/_rels/document.xml.rels", rels)
        archive.writestr("word/header1.xml", HEADER)
        archive.writestr("word/media/image1.png", b"\x89PNG not really", compress_type=zipfile.ZIP_STORED)
        if comments is not None:
            archive.writestr("word/comments.xml", comments)
    return buffer.getvalue()


def paragraphs_of(data: bytes) -> list[str]:
    """document.xml 裡每一個 w:p 的原文（照出現的順序）。"""
    document = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
    return re.findall(r"<w:p\b[^>]*/>|<w:p\b[^>]*>.*?</w:p>", document)


def test_writing_back_leaves_every_untouched_paragraph_and_file_exactly_as_it_was():
    from pharma_reg_web.word import annotate_docx, paragraph_count

    original = real_docx()
    assert paragraph_count(original) == 7 == len(paragraphs_of(original))
    data = annotate_docx(original, {6: "最後一段改過了 & 新的結尾。"}, [])
    before, after = paragraphs_of(original), paragraphs_of(data)
    assert [index for index in range(7) if before[index] != after[index]] == [6]
    # 改過的那一段之外，document.xml 一個字都沒變（命名空間、換行、mc:Ignorable 全部照舊）
    old_xml = zipfile.ZipFile(io.BytesIO(original)).read("word/document.xml").decode("utf-8")
    new_xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode("utf-8")
    assert new_xml.replace(after[6], "") == old_xml.replace(before[6], "")
    # 其他檔案（頁首、關聯、圖片）一個位元組都不動；沒有註解就不加 comments.xml
    old, new = zipfile.ZipFile(io.BytesIO(original)), zipfile.ZipFile(io.BytesIO(data))
    assert new.namelist() == old.namelist()
    for name in old.namelist():
        if name != "word/document.xml":
            assert new.read(name) == old.read(name), name
    assert new.getinfo("word/media/image1.png").compress_type == zipfile.ZIP_STORED
    assert docx_to_text(data).splitlines()[-1] == "最後一段改過了 & 新的結尾。"


def test_an_edited_paragraph_keeps_its_paragraph_format_and_the_first_runs_format():
    from pharma_reg_web.word import annotate_docx

    data = annotate_docx(real_docx(), {1: "本程序只適用於外銷美國之產品。\n第二行\t附表"}, [])
    edited = paragraphs_of(data)[1]
    # 段落的格式（左右對齊）與書籤照舊；字換成一個 run，帶著原本第一個字的字型與大小；第二個 run 的粗體不見了（已知的限制）
    assert edited.startswith('<w:p><w:pPr><w:jc w:val="both"/></w:pPr><w:bookmarkStart w:id="0" w:name="_Toc1"/>')
    assert edited.endswith('<w:bookmarkEnd w:id="0"/></w:p>')
    assert edited.count("<w:r>") == 1 and '<w:rFonts w:ascii="Arial" w:eastAsia="標楷體"/><w:sz w:val="24"/>' in edited
    assert "<w:b/>" not in edited
    # 換行寫成 w:br、定位字元寫成 w:tab
    assert '本程序只適用於外銷美國之產品。</w:t><w:br/><w:t xml:space="preserve">第二行</w:t><w:tab/><w:t xml:space="preserve">附表</w:t>' in edited
    # 段落的屬性（w14:paraId）留著；原本是空的一段也可以寫字
    data = annotate_docx(real_docx(), {0: "新標題", 5: "原本空白的一段"}, [])
    after = paragraphs_of(data)
    assert after[0].startswith('<w:p w14:paraId="1A2B3C4D"><w:pPr><w:pStyle w:val="1"/></w:pPr>')
    assert after[5] == '<w:p><w:r><w:t xml:space="preserve">原本空白的一段</w:t></w:r></w:p>'
    assert docx_to_text(data).splitlines()[0] == "新標題"


def test_paragraphs_inside_tables_are_numbered_in_order_and_can_be_edited():
    from pharma_reg_web.word import annotate_docx

    data = annotate_docx(real_docx(), {4: "版次 04"}, [])
    assert "| 項目 | 版次 04 |" in docx_to_text(data)
    assert "<w:i/>" in paragraphs_of(data)[4]  # 表格裡那一段原本的斜體照舊
    # 頁首表格裡的段落不在 document.xml 裡，不算編號，也不會被動到
    assert zipfile.ZipFile(io.BytesIO(data)).read("word/header1.xml").decode("utf-8") == HEADER


def test_comments_are_added_as_native_word_comments_without_splitting_untouched_runs():
    from pharma_reg_web.word import annotate_docx

    original = real_docx()
    data = annotate_docx(original, {6: "最後一段改過了。"}, [
        WordComment("外銷美國", "標在沒改的段落"),
        WordComment("「設備每次使用後清潔。…並填寫紀錄」", "引號與刪節號照引述核對的規則：標在第一段所在的 run"),
        WordComment("改過了", "標在改過的段落"),
        WordComment("", "文件未提及"),
    ], clock=datetime(2026, 12, 4, tzinfo=timezone.utc))
    archive = zipfile.ZipFile(io.BytesIO(data))
    # comments.xml、它的關聯、它的類型都加上了
    assert "word/comments.xml" in archive.namelist()
    assert 'Target="comments.xml"' in archive.read("word/_rels/document.xml.rels").decode("utf-8")
    assert 'PartName="/word/comments.xml"' in archive.read("[Content_Types].xml").decode("utf-8")
    ET.fromstring(archive.read("word/document.xml"))
    comments = ET.fromstring(archive.read("word/comments.xml"))
    assert [c.get(f"{W}id") for c in comments.iter(f"{W}comment")] == ["0", "1", "2", "3"]
    # 沒改的段落：只在 run 和 run 之間多了註解的記號，原本的 run 一個都沒有被切開
    note, *after = paragraphs_of(data)  # 第一段是新加的「找不到原句」那一段（見最後）
    before = paragraphs_of(original)
    assert "（以下審查意見在文件裡沒有對應的句子）" in note and len(after) == len(before)
    marked = after[1]
    assert re.sub(r'<w:commentRangeStart w:id="0"/>|<w:commentRangeEnd w:id="0"/><w:r><w:commentReference w:id="0"/></w:r>', "", marked) == before[1]
    assert marked.index('<w:commentRangeStart w:id="0"/>') < marked.index("外銷美國") < marked.index('<w:commentRangeEnd w:id="0"/>')
    assert '<w:commentRangeStart w:id="1"/><w:r><w:t>設備每次使用後清潔。</w:t></w:r><w:commentRangeEnd w:id="1"/>' in after[2]
    assert after[0] == before[0] and after[3] == before[3] and after[4] == before[4]
    # 改過的段落：註解標在新的字上
    assert re.search(r'<w:commentRangeStart w:id="2"/><w:r><w:t xml:space="preserve">改過了</w:t></w:r><w:commentRangeEnd w:id="2"/>', after[-1])
    # 找不到原句的意見：放在文件最前面新加的一段（和照文字重新組的那一條路一樣）
    assert docx_to_text(data).startswith("（以下審查意見在文件裡沒有對應的句子）\n\n設備清潔作業程序\n")


def test_quotes_copied_from_the_comparison_text_are_found_in_the_original_paragraphs():
    """比對用的文字有「# 」「- 」「| 欄 | 欄 |」這些記號，原檔裡沒有：拿掉之後再找，表格一列標在第一格。"""
    from pharma_reg_web.word import annotate_docx

    data = annotate_docx(real_docx(), {}, [
        WordComment("# 設備清潔作業程序", "標題"),
        WordComment("- 設備每次使用後清潔。並填寫紀錄。", "清單"),
        WordComment("| 項目 | 版次 03 |", "表格的一列"),
    ])
    after = paragraphs_of(data)
    assert "（以下審查意見在文件裡沒有對應的句子）" not in docx_to_text(data)
    assert '<w:commentRangeStart w:id="0"/>' in after[0]
    assert '<w:commentRangeStart w:id="1"/>' in after[2] and '<w:commentRangeEnd w:id="1"/>' in after[2]
    # 表格一列跨了兩格（兩段）：只標在第一格那一段，第二格原封不動
    assert '<w:commentRangeStart w:id="2"/>' in after[3] and '<w:commentRangeEnd w:id="2"/>' in after[3]
    assert after[4] == paragraphs_of(real_docx())[4]


def test_existing_comments_in_the_original_are_kept_and_new_ones_get_new_numbers():
    from pharma_reg_web.word import annotate_docx

    existing = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:comments xmlns:w="{W_NS}">'
                '<w:comment w:id="7" w:author="原作者"><w:p><w:r><w:t>原本的註解</w:t></w:r></w:p></w:comment></w:comments>')
    body = REAL_BODY.replace("<w:r><w:t>之產品。</w:t></w:r>", '<w:commentRangeStart w:id="7"/><w:r><w:t>之產品。</w:t></w:r>'
                             '<w:commentRangeEnd w:id="7"/><w:r><w:commentReference w:id="7"/></w:r>')
    data = annotate_docx(real_docx(body, existing), {1: "整段改寫。"}, [WordComment("整段改寫", "新的意見")])
    archive = zipfile.ZipFile(io.BytesIO(data))
    comments = ET.fromstring(archive.read("word/comments.xml"))
    assert [(c.get(f"{W}id"), c.get(f"{W}author")) for c in comments.iter(f"{W}comment")] == [("7", "原作者"), ("8", "法規比對")]
    # 原本的註解記號在改寫的那一段裡照樣留著，註解的關聯與類型沒有重複加
    edited = paragraphs_of(data)[1]
    assert '<w:commentRangeStart w:id="7"/>' in edited and '<w:commentReference w:id="7"/>' in edited
    assert archive.read("word/_rels/document.xml.rels").decode("utf-8").count("relationships/comments") == 1
    assert archive.read("[Content_Types].xml").decode("utf-8").count("comments+xml") == 1


@pytest.mark.parametrize(("original", "edits", "words"), [
    (b"not a zip at all", {}, "不是有效的 Word"),
    (b"PK" + b"\x00" * 2_000_000, {}, "太大"),
    (None, {99: "沒有這一段"}, "對不起來"),
    (None, {-1: "沒有這一段"}, "對不起來"),
])
def test_writing_back_refuses_what_it_cannot_do_safely(original: bytes | None, edits: dict[int, str], words: str):
    from pharma_reg_web.word import annotate_docx

    with pytest.raises(WordError, match=words):
        annotate_docx(original if original is not None else real_docx(), edits, [])


def test_writing_back_refuses_unusual_files_instead_of_guessing():
    from pharma_reg_web.word import annotate_docx

    # 內文的字首不是 w：不猜，交給頁面改用照文字重新組的那一條路
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", f'<x:document xmlns:x="{W_NS}"><x:body><x:p><x:r><x:t>字</x:t></x:r></x:p></x:body></x:document>')
    with pytest.raises(WordError, match="寫法不尋常"):
        annotate_docx(buffer.getvalue(), {0: "改"}, [])
    # 改到的段落裡還有一段（文字方塊）：寫回去會把文字方塊弄丟，所以不寫
    box = REAL_BODY.replace("<w:r><w:t>之產品。</w:t></w:r>", "<w:r><w:pict><w:txbxContent><w:p><w:r><w:t>方塊</w:t></w:r></w:p>"
                            "</w:txbxContent></w:pict></w:r>")
    with pytest.raises(WordError, match="文字方塊"):
        annotate_docx(real_docx(box), {1: "改"}, [])
    assert annotate_docx(real_docx(box), {4: "改別段可以"}, []).startswith(b"PK")
    # 壓縮炸彈：解開之後太大就不讀
    import pharma_reg_web.word as word
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(word, "MAX_TOTAL_BYTES", 1000)
        with pytest.raises(WordError, match="為了安全沒有讀取"):
            annotate_docx(real_docx(), {}, [])
