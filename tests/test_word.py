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
