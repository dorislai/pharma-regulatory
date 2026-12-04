"""頁面設計的檢查：色調集中在一組變數、對比真的算過、三個畫面該有的東西都在。

這裡檢查的是「寫在檔案裡看得出來」的事。報告畫面是程式在瀏覽器裡排出來的，
它的實際樣子（結論那一句、需要處理的項目的順序、展開與收合）要用瀏覽器看，這裡只確認程式裡有那些規則。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from conftest import Browser
from pharma_reg_web.hosted import PUBLIC_NOTICE, create_hosted_app

ROOT = Path(__file__).parent.parent
STATIC = ROOT / "src" / "pharma_reg_web" / "static"
CSS = (STATIC / "app.css").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
SCRIPT = (STATIC / "app.js").read_text(encoding="utf-8")

# 換色調時要給的那一組：背景、卡片、文字、次要文字、線條、主色、主色上的字、主色當字用時的顏色、
# 點綴（只用在裝飾）、三個角色（AI／程式／人），以及六種判定各自的底色與字色
VERDICTS = {"fail": "不符合", "partial": "部分符合", "silent": "文件未提及", "pass": "符合", "na": "不適用", "review": "需人工確認"}
PALETTE = {"bg", "card", "text", "muted", "line", "primary", "on-primary", "primary-ink", "accent",
           "role-ai", "role-code", "role-human"} | {
    f"{kind}-{part}" for kind in VERDICTS for part in ("bg", "fg")}

# 毛玻璃的材質（半透明的底、玻璃的邊、分隔線、背景場、陰影、模糊程度）：寫成 rgba() 或長度，不算在上面那組色調裡。
# 新的設計（Apple Pages 加毛玻璃）決定加這一組；它們也只能寫在兩個 :root 裡，其他樣式一樣只能用名字。
GLASS = {"glass", "glass-strong", "glass-edge", "fill-quiet", "hairline", "bg-tint-a", "bg-tint-b", "bg-tint-c",
         "shadow-glass", "shadow-paper", "glass-blur"}

HEADLINE = '<h1 id="home-title" class="headline" tabindex="-1">今天要審哪一份文件？</h1>'

TEXT = 4.5     # 一般大小的文字：字色和底色的對比至少要這麼多（WCAG 2 的 AA 標準）
GRAPHIC = 3.0  # 圓點、按鈕的邊界這類圖形：至少要這麼多


def palette(block: str) -> dict[str, str]:
    return {name: value.lower() for name, value in re.findall(r"--([a-z-]+):\s*(#[0-9a-fA-F]{6})\s*;", block)}


def blocks() -> dict[str, dict[str, str]]:
    light = re.search(r"^:root \{(.*?)^\}", CSS, flags=re.S | re.M).group(1)
    dark = re.search(r"@media \(prefers-color-scheme: dark\) \{\s*:root \{(.*?)\}\s*\}", CSS, flags=re.S).group(1)
    return {"淺色": palette(light), "深色": palette(dark)}


def luminance(color: str) -> float:
    def channel(value: int) -> float:
        share = value / 255
        return share / 12.92 if share <= 0.04045 else ((share + 0.055) / 1.055) ** 2.4

    red, green, blue = (int(color[index:index + 2], 16) for index in (1, 3, 5))
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)


def contrast(first: str, second: str) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_the_contrast_formula_matches_known_values():
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#ffffff", "#ffffff") == pytest.approx(1.0)
    assert contrast("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)  # 常被拿來當門檻範例的灰


def test_both_colour_schemes_define_the_same_small_set_of_variables():
    schemes = blocks()
    for name, colours in schemes.items():
        assert set(colours) == PALETTE, (name, set(colours) ^ PALETTE)
    assert schemes["淺色"] != schemes["深色"]
    # 現在的色調是選定的那一組「Apple Pages 加毛玻璃」：淡灰的底、白紙、藍色主色、青綠打勾（原本是「薄荷配深海藍」）
    light = schemes["淺色"]
    assert [light[name] for name in ("bg", "card", "text", "muted", "line", "primary", "on-primary", "accent")] == [
        "#f3f5f8", "#ffffff", "#1d1d1f", "#5f6b76", "#d9dee4", "#0a64c8", "#ffffff", "#1f8f84"]
    assert [(light[f"{kind}-bg"], light[f"{kind}-fg"]) for kind in ("fail", "partial", "pass")] == [
        ("#fbe4e1", "#8e2a22"), ("#f7ebcb", "#6a4a07"), ("#d8f0ea", "#0f5a50")]
    # 深色版：近黑的底，主色是亮一點的藍（上面的字用深色）；原本是青綠 #2bb3a3
    dark = schemes["深色"]
    assert luminance(dark["bg"]) < 0.02 and dark["primary"] == "#4c9bff" and luminance(dark["on-primary"]) < 0.02
    # 玻璃的材質兩種模式各有一組（模糊程度兩種模式一樣，只寫在淺色那一組）
    light_block = re.search(r"^:root \{(.*?)^\}", CSS, flags=re.S | re.M).group(1)
    dark_block = re.search(r"@media \(prefers-color-scheme: dark\) \{\s*:root \{(.*?)\}\s*\}", CSS, flags=re.S).group(1)
    assert set(re.findall(r"--([a-z-]+):\s*[^#\s]", light_block)) == GLASS
    assert set(re.findall(r"--([a-z-]+):\s*[^#\s]", dark_block)) == GLASS - {"glass-blur"}


def test_colours_are_only_written_in_the_variable_blocks():
    """換色調只需要改那一組變數：其他樣式一律用變數的名字，沒有另外寫死的顏色。"""
    rest = re.sub(r"^:root \{.*?^\}", "", CSS, count=1, flags=re.S | re.M)
    rest = re.sub(r"@media \(prefers-color-scheme: dark\) \{\s*:root \{.*?\}\s*\}", "", rest, count=1, flags=re.S)
    rest = re.sub(r"/\*.*?\*/", "", rest, flags=re.S)
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(|:\s*(?:white|black|red|gray|grey)\b", rest)
    used = set(re.findall(r"var\(--([a-z-]+)\)", rest))
    assert used == PALETTE | GLASS  # 樣式只用色調和玻璃材質這兩組變數，而且每一個都真的有用到
    assert "style=" not in HTML and "style:" not in SCRIPT  # 頁面與程式裡也沒有另外指定顏色
    # 程式只用 style 排審查意見卡片的位置（對齊文件裡的句子），不碰顏色
    assert set(re.findall(r"\.style\.(?:setProperty|removeProperty)\('([a-z-]+)'", SCRIPT)) == {"top", "height"}
    assert not re.findall(r"\.style\.(?!setProperty\('(?:top|height)'|removeProperty\('(?:top|height)')", SCRIPT)
    assert "color-scheme: light dark" in CSS  # 深色模式保留
    # 點綴色比較淺，只拿來當小面積的裝飾（色條、進度條、外框的光暈）：不當字的顏色，上面也不放字
    accent_rules = re.findall(r"([^{}]+)\{([^{}]*var\(--accent\)[^{}]*)\}", rest)
    assert len(accent_rules) == 4  # 新設計：側欄名稱前的小方塊改成深色底的文件圖示，不再用點綴色（原本 5 處）
    for selector, body in accent_rules:
        for declaration in body.split(";"):
            if "var(--accent)" in declaration:
                assert declaration.split(":")[0].strip() in {"background", "border-top", "box-shadow"}, (selector, declaration)
        if "background: var(--accent)" in body:  # 整塊塗成點綴色的，只有裡面沒有字的小色塊，和進度條走過的那一段
            assert 'content: ""' in body or "progress::" in selector, selector


@pytest.mark.parametrize("scheme", ["淺色", "深色"])
def test_every_text_and_background_pair_is_readable(scheme: str):
    """實際算每一對的對比。換色調之後跑這個測試，就知道新的顏色夠不夠清楚。"""
    c = blocks()[scheme]
    pairs: list[tuple[str, str, str, float]] = [
        ("文字／背景", c["text"], c["bg"], TEXT), ("文字／卡片", c["text"], c["card"], TEXT),
        ("次要文字／背景", c["muted"], c["bg"], TEXT), ("次要文字／卡片", c["muted"], c["card"], TEXT),
        ("主色上的字／主色", c["on-primary"], c["primary"], TEXT),
        ("主色當字／背景", c["primary-ink"], c["bg"], TEXT), ("主色當字／卡片", c["primary-ink"], c["card"], TEXT),
        ("主色按鈕／背景", c["primary"], c["bg"], GRAPHIC),
        ("選中的小按鈕（背景色的字／文字色的底）", c["bg"], c["text"], TEXT),
        ("危險按鈕（卡片色的字／不符合的字色當底）", c["card"], c["fail-fg"], TEXT),
        ("焦點框（AI 的顏色）／背景", c["role-ai"], c["bg"], GRAPHIC), ("焦點框／卡片", c["role-ai"], c["card"], GRAPHIC),
    ]
    for role in ("role-ai", "role-code", "role-human"):
        pairs += [(f"{role} 圓點／背景", c[role], c["bg"], GRAPHIC), (f"{role} 圓點／卡片", c[role], c["card"], GRAPHIC)]
    for kind, label in VERDICTS.items():
        pairs += [
            (f"{label} 標籤的字／底", c[f"{kind}-fg"], c[f"{kind}-bg"], TEXT),
            (f"{label} 的字色／卡片", c[f"{kind}-fg"], c["card"], TEXT),
            (f"{label} 的字色／背景", c[f"{kind}-fg"], c["bg"], TEXT),
        ]
    too_faint = [f"{name} {first} 配 {second}：{contrast(first, second):.2f}（至少 {need}）"
                 for name, first, second, need in pairs if contrast(first, second) < need]
    assert not too_faint, "\n".join(too_faint)
    # 新的主色 #0a64c8 配白字是 5.72（原本深海藍 #0f4c75 是 9.09）
    assert contrast(c["on-primary"], c["primary"]) == pytest.approx(5.72, abs=0.01) or c["primary"] != "#0a64c8"
    # 三個角色的顏色要彼此分得出來：兩兩不是同一個顏色，明暗也有差
    roles = [c["role-ai"], c["role-code"], c["role-human"]]
    assert len(set(roles)) == 3 and all(contrast(a, b) >= 1.15 for a in roles for b in roles if a != b)


def test_keyboard_focus_stays_visible_and_small_screens_get_one_column():
    assert re.search(r":focus-visible \{ outline: 3px solid var\(--role-ai\)", CSS)
    assert "outline: none" not in re.sub(r"h1:focus, main:focus \{ outline: none; \}", "", CSS)  # 只有程式移過去的標題不畫框
    assert "@media (max-width: 640px)" in CSS and ".shell { grid-template-columns: minmax(0, 1fr); min-height: 0; }" in CSS  # 窄螢幕：側欄移到上面
    assert ".compare-cols { grid-template-columns: minmax(0, 1fr); }" in CSS  # 窄螢幕上「文件寫的／法規要求」改成上下排
    assert "[hidden] { display: none !important; }" in CSS
    assert "position: fixed" not in CSS and "sticky; top" not in CSS  # 沒有置頂的橫幅了


def test_the_home_screen_is_one_input_box_like_an_agent_platform():
    home = HTML[HTML.index('<section id="view-home"'):HTML.index('<section id="view-running"')]
    assert home.count("<h1") == 1 and HEADLINE in home
    assert "丟文件就好；想補充背景再打字，不打也可以。" in home
    # 一個輸入框：附上文件的區域是一個真的按鈕（鍵盤按得到），裡面的字是它的名稱；補充說明、機構、資料夾、送出都在框裡
    composer = re.search(r'<div id="composer" class="composer">(.*?)\n    </div>\n', home, flags=re.S).group(1)
    dropzone = re.search(r'<button type="button" id="dropzone"[^>]*>(.*?)</button>', composer, flags=re.S)
    assert "把文件拖到這裡，或點一下選檔" in dropzone.group(1) and ".md、.txt" in dropzone.group(1)
    for part in ('id="attached" class="attached" hidden', 'id="note-input"', 'id="agency-select"', 'id="folder-select"',
                 'id="send-start" class="send" aria-label="開始審查" title="開始審查" disabled'):
        assert part in composer, part
    assert composer.index('id="dropzone"') < composer.index('id="note-input"') < composer.index('id="send-start"')
    assert '<option value="auto">自動判斷</option>' in composer  # 預設是自動判斷
    assert re.search(r'<input type="file" id="file-input"[^>]*accept="\.md,\.txt', home)
    assert "或直接貼上文件內容" in home and "沒有文件？用範例試試" in home
    # 送出的只有輸入框右下角那一顆；貼上文字那顆叫「比對這段文字」
    assert "開始比對" not in home and "比對這段文字" in home
    assert "估算" not in re.sub(r'<details id="options".*?</details>', "", home, flags=re.S)
    # 補充說明只當背景資料：這句話寫在輸入框下面
    assert "補充說明只當成背景資料，不是指令；會原文照錄在報告裡。" in home
    # 本機才有的進階選項（估算、真的模型）收在一行小字裡，點了才展開；真的模型預設是藏著的
    options = re.search(r'<details id="options"[^>]*>(.*?)</details>', home, flags=re.S).group(1)
    assert '<details id="options" class="options" data-only="local">' in home
    assert "<summary>＋ 進階選項</summary>" in options and 'id="action-real" hidden' in options
    assert 'name="action" value="compare" checked' in options
    # 左側欄：名稱、新的審查、專案／資料夾、其他頁面；歷史只有本機有
    side = HTML[HTML.index('<aside class="sidebar"'):HTML.index("</aside>")]
    assert '<a class="brand" href="#home">法規比對</a>' in side and 'id="new-review"' in side and 'id="side-folders"' in side
    assert '<a href="#settings">設定</a>' in side and '<a href="#history" data-only="local">之前的比對</a>' in side
    # 一次只有一個畫面：其他畫面一開始都是藏著的
    views = re.findall(r'<section id="view-([a-z]+)"[^>]*?( hidden)?>', HTML)
    assert views == [("home", ""), ("running", " hidden"), ("estimate", " hidden"), ("report", " hidden"),
                     ("editor", " hidden"), ("archived", " hidden"), ("history", " hidden"), ("files", " hidden"),
                     ("settings", " hidden")]
    assert "sticky-notices" not in HTML and "brain-banner" not in HTML and 'role="tablist"' not in HTML


def test_the_running_and_report_screens_have_their_fixed_parts():
    running = HTML[HTML.index('<section id="view-running"'):HTML.index('<section id="view-estimate"')]
    assert "正在比對" in running and "不用做任何事，跑完會直接打開文件編輯器，不符合的地方會標好。" in running
    assert '<ol id="step-list" class="steps"' in running and "程式做的" in running and "AI 做的" in running
    assert 'id="run-failure" class="failure" role="alert" hidden' in running
    report = HTML[HTML.index('<section id="view-report"'):HTML.index('<section id="view-history"')]
    assert ">比對報告</h1>" in report and 'id="report-meta"' in report
    assert "下載報告" in report and ">Markdown</button>" in report and ">JSON</button>" in report and ">再比對一份</button>" in report


def test_the_page_script_keeps_the_rules_that_must_not_be_lost_for_looks():
    # 結論只用報告的數字組出來：那個函式裡沒有向後端要任何東西
    start = SCRIPT.index("function conclusion(summary) {")
    body = SCRIPT[start:SCRIPT.index("\n  }\n", start)]
    assert "summary.by_verdict['不符合']" in body and "summary.quote_check_failed + summary.judgement_failed_clauses" in body
    assert "這份文件有 ${fails} 項不符合" in body and "沒有發現不符合的項目" in body and "另有 ${more} 項需要補充或確認。" in body
    assert "fetch" not in body and "api(" not in body
    # 引述核對未通過、判定失敗的條文，算在「需要處理的項目」裡，而且排在明確的判定後面
    assert "const NEEDS_ACTION = ['fail', 'partial', 'silent', 'review'];" in SCRIPT
    assert "if (entry.status === 'judgement_failed') items.push({ kind: 'review', failed: true" in SCRIPT
    assert "const kind = finding.quote_check.passed ? (VERDICT_KIND[finding.verdict] || 'review') : 'review';" in SCRIPT
    assert "const FIRST_SHOWN = 5;" in SCRIPT and "顯示全部 ${group.length} 項" in SCRIPT
    # 「判定不是真的」放在結論旁邊（在數字方塊之前），線上與本機各有說法
    render = SCRIPT[SCRIPT.index("function renderReport() {"):SCRIPT.index("function renderActionItems() {")]
    assert "const NOT_REAL_HOSTED = '示範用，判定不是真的';" in SCRIPT and "const NOT_REAL_LOCAL = '假大腦，判定不是真的';" in SCRIPT
    assert render.index("id: 'conclusion'") < render.index("id: 'not-real'") < render.index("class: 'tiles'")
    assert "summary', { text: hosted() ? NOT_REAL_HOSTED : NOT_REAL_LOCAL }" in render
    # 報告原本的警告一項一行，放在數字方塊之前；用了非預設的設定也在這裡提醒
    assert render.index("id: 'warnings'") < render.index("class: 'tiles'")
    assert "const lines = report.warnings.filter((warning) => warning !== fakeWarning);" in render
    assert "這次用的設定有 ${changed.length} 項和預設不同" in render
    # 限制可以收合，但標題和一句摘要一直看得到；內容照報告原文，一項不少
    assert "fold('這次比對的限制'," in render and "共 ${report.limitations.length} 項。" in render
    assert "report.limitations.map((text) => h('li', { text }))" in render
    # 下載的內容就是後端給的那一份，頁面沒有改寫
    assert "JSON.stringify(current.report, null, 2)" in SCRIPT and "current.markdown, 'text/markdown'" in SCRIPT
    # 失敗時直接給下一步：看不出機構就用同一份文件、指定機構重跑
    assert "text: `對照 ${agency.code}`" in SCRIPT and "'兩個都對照'" in SCRIPT and "text: '換一份文件'" in SCRIPT
    assert "state.request = { ...state.request, agencies: codes };" in SCRIPT
    # 丟進文件或按範例就直接開始
    assert "on: { click: () => begin({ kind: 'example', id: example.id }, example.file_name) }" in SCRIPT
    # 丟進文件（或選檔）只是附上；按送出（或在補充說明按 Enter）才開始
    assert "$('composer').addEventListener('drop'," in SCRIPT and "return attachFile(files[0]);" in SCRIPT
    assert "$('send-start').addEventListener('click', sendAttached);" in SCRIPT and "return beginWithFile(file);" in SCRIPT


def test_the_hosted_home_screen_shows_the_same_structure_with_its_own_notice():
    browser = Browser(create_hosted_app(data=ROOT / "data", examples=ROOT / "examples"), "https://demo.example")
    html = browser.get("/").text
    home = html[html.index('<section id="view-home"'):html.index('<section id="view-running"')]
    assert PUBLIC_NOTICE in home and HEADLINE in home
    assert '<a href="#history" data-only="local" hidden>之前的比對</a>' in html  # 線上沒有歷史
    assert '<details id="options" class="options" data-only="local" hidden>' in home  # 線上沒有估算與真的模型
    labels = [example["label"] for example in browser.get("/api/config").json()["examples"]]
    assert labels == ["清潔作業程序", "夾帶指示的文件", "原料驗收程序", "委託製造程序", "看不出機構的文件"]
    assert all(len(label) <= 8 for label in labels)  # 按鈕上的字要短


def test_setting_descriptions_come_in_a_short_line_and_a_longer_detail():
    browser = Browser(create_hosted_app(data=ROOT / "data", examples=ROOT / "examples"), "https://demo.example")
    fields = browser.get("/api/settings").json()["fields"]
    assert len(fields) == 10
    for field in fields:
        assert 6 <= len(field["short"]) <= 26 and field["short"].endswith("。"), field["key"]
        assert len(field["help"]) > len(field["short"])
    assert "h('p', { class: 'setting-short'" in SCRIPT and "h('summary', { text: '調了會怎樣' })" in SCRIPT


def test_the_review_flow_has_its_fixed_parts():
    """丟文件 → 編輯器（審查意見標在文件上）→ 確認定稿 → 歸檔到資料夾。這裡確認畫面上的零件都在。"""
    home = HTML[HTML.index('<section id="view-home"'):HTML.index('<section id="view-running"')]
    # 首頁：輸入框裡選要存到哪個資料夾；資料夾在左側欄新增，側欄也列出每個資料夾裡的文件
    assert home.index('id="dropzone"') < home.index('id="folder-select"') < home.index('id="send-start"')
    side = HTML[HTML.index('<aside class="sidebar"'):HTML.index("</aside>")]
    assert 'id="folder-new"' in side and 'id="folder-new-row" class="folder-row" hidden' in side
    assert '<a href="#files">檔案空間</a>' in side  # 兩種模式都有（存在瀏覽器裡，伺服器不存）
    editor = HTML[HTML.index('<section id="view-editor"'):HTML.index('<section id="view-archived"')]
    for part in ('id="doc-title"', 'id="doc-rev"', 'id="doc-reviewer"', 'id="doc-paper"', 'id="comment-list"',
                 'id="editor-save"', 'id="editor-finalize"', 'id="finalize-panel" class="card" hidden', ">完整報告</button>",
                 'id="editor-download"', 'id="review-progress"', 'id="doc-toolbar"', 'id="block-style"', 'id="finalize-folder"',
                 'id="finalize-confirm"', 'id="finalize-download"'):
        assert part in editor, part
    assert "必須由具資格的人審閱後才能採用" in editor
    archived = HTML[HTML.index('<section id="view-archived"'):HTML.index('<section id="view-history"')]
    assert ">下載文件</button>" in archived and ">下載審閱紀錄</button>" in archived and 'href="#files"' in archived
    files = HTML[HTML.index('<section id="view-files"'):HTML.index('<section id="view-settings"')]
    assert "不會送到伺服器" in files and 'id="folder-list"' in files and 'id="doc-list"' in files


def test_the_review_script_keeps_the_rules_that_make_it_auditable():
    # 比對跑完直接打開編輯器；拿不到文件內容時才退回只看報告
    assert "return startReview(current);" in SCRIPT and "if (typeof text !== 'string') return showReport(current);" in SCRIPT
    # 審查意見和報告畫面用同一份分類，沒有另外判斷
    assert "return collectItems(report).filter((item) => NEEDS_ACTION.includes(item.kind)).map(" in SCRIPT
    # 只有通過引述核對的文件原句才標在文件上
    assert "document_quote: finding && finding.quote_check.passed ? finding.document_quote : ''," in SCRIPT
    # 標記的規則和後端核對引述一樣：引號、刪節號、空白
    assert "const QUOTE_MARKS = '\"\\'“”‘’「」『』';" in SCRIPT
    assert "text.split(/\\s*(?:…+|\\.{3,})\\s*/)" in SCRIPT
    # 每一則都要處理才能定稿；不採納一定要寫理由；定稿要寫明審閱者
    assert "$('editor-finalize').disabled = open > 0;" in SCRIPT
    # 下載也一樣：全部審查意見都處理過才解鎖
    assert "const locked = !editor.readOnly && open > 0;" in SCRIPT and "$('editor-download').disabled = locked;" in SCRIPT
    assert "if (!editor.readOnly && openCount()) return;  // 還有沒處理的意見：不能下載" in SCRIPT
    assert SCRIPT.count("不採納要寫理由") == 2
    assert "請先在上面填「審閱者」的名字" in SCRIPT
    # 被指出的句子一字沒改就按「已修正」，要先問一次
    assert "被指出的那一句還在文件裡、一個字都沒改。確定要標成「已修正」嗎？" in SCRIPT
    # 系統版本只新增、不覆蓋；離開編輯器時有改過就自動存一版
    assert "}, true);" in SCRIPT and "return idbDone(onlyAdd ? objects.add(value) : objects.put(value));" in SCRIPT
    assert "saveDraft('離開編輯器時自動儲存')" in SCRIPT
    # 檔案空間存在瀏覽器（IndexedDB），不呼叫任何新的後端介面
    assert "window.indexedDB.open(FILES_DB, 1)" in SCRIPT
    assert set(re.findall(r"api\('[A-Z]+', `?'?(/api/[a-z/]+)", SCRIPT)) <= {
        "/api/config", "/api/estimate", "/api/runs", "/api/runs/", "/api/settings", "/api/settings/check", "/api/examples/",
        "/api/word/extract",  # Word 的內文由後端取出（不存檔），比對和編輯器用同一份文字
        "/api/word/annotate"}  # 下載時把改過的段落寫回原本那一份 Word（原檔由頁面送去，後端不存）
    # 下載 Word 只走這兩條：寫回原檔，寫不回去時照文字重新組
    assert set(re.findall(r"post\('(/api/word/[a-z]+)'", SCRIPT)) == {"/api/word/annotate", "/api/word/export"}


def test_the_editor_opens_right_away_and_comments_arrive_while_comparing():
    """送出之後直接打開編輯器，審查意見邊比對邊出現；最後的報告到了再以它為準整理一次。"""
    # 送出之後先打開編輯器（拿不到文件內容時才顯示步驟畫面），再開始讀串流
    run = SCRIPT[SCRIPT.index("async function runComparison(request, extra) {"):SCRIPT.index("function showOutcome(done) {")]
    assert run.index("openLiveEditor(") < run.index("await follow(response)") and "goMain('running')" in run
    # 串流裡的 findings 交給 onFindings；分類和報告、編輯器用的是同一套（commentsFromReport → collectItems、NEEDS_ACTION）
    assert "else if (event === 'findings') onFindings(payload);" in SCRIPT
    live = SCRIPT[SCRIPT.index("function onFindings(payload) {"):SCRIPT.index("function liveProgress(event) {")]
    assert "commentsFromReport(payload)" in live and "editor.live.keys.has(comment.key)" in live
    assert "key: finding ? finding.id : `${entry.source_id}:${entry.clause_id}#failed`," in SCRIPT
    # 跑完：以最後的報告為準，人在比對中做過的處理用同一個 key 接回去
    keep = SCRIPT[SCRIPT.index("function reconcileComments(final, live) {"):SCRIPT.index("async function createReviewDocument(")]
    assert "return final.map(" in keep and "resolution: seen.resolution" in keep and "kept.edited = seen.edited" in keep
    assert "comments: reconcileComments(commentsFromReport(report), live)," in SCRIPT
    # 最上面一行狀態與細的進度條；比對中不能確認、下載，也不能改文件、存草稿
    assert "`正在比對・第 ${live.current}／共 ${live.total} 條`" in SCRIPT
    editor = HTML[HTML.index('<section id="view-editor"'):HTML.index('<section id="view-archived"')]
    assert 'id="live-status" class="live-status" role="status" hidden' in editor and '<progress id="live-bar"' in editor
    locked = SCRIPT[SCRIPT.index("    if (editor.live) {\n      $('editor-finalize').disabled = true;"):]
    assert "$('editor-download').disabled = true;" in locked[:300]
    assert "if (openCount() || state.editor.live) return;" in SCRIPT and "if (editor.live) return;  // 比對還沒跑完" in SCRIPT
    assert "if (!editor || editor.readOnly || editor.live) return null;" in SCRIPT  # 存草稿
    assert "if (editor.readOnly || editor.live) {  // 比對中先不能改" in SCRIPT
    # 沒有跑完：原本的失敗說明（含重跑的按鈕）顯示在編輯器裡
    assert 'id="editor-failure" class="failure" role="alert" hidden' in editor
    assert "const box = clear(live ? $('editor-failure') : $('run-failure'));" in SCRIPT
    # ‹ n / m ›：兩顆真的按鈕，有說明用途的名稱
    assert 'aria-label="上一則意見">‹</button>' in editor and 'aria-label="下一則意見">›</button>' in editor
    assert "$('comment-prev').addEventListener('click', () => stepComment(-1));" in SCRIPT
    # 新進來的意見有一個出現的動畫：寫在 CSS 的類別裡、尊重「減少動態效果」，出現過的不會再播
    motion = CSS[CSS.index("@media (prefers-reduced-motion: no-preference) {"):]
    assert ".comment.is-new { animation: pop-in" in motion[:motion.index("\n}\n")]
    assert "const fresh = !editor.shown.has(comment.id);" in SCRIPT and "editor.shown.add(comment.id);" in SCRIPT


def test_each_comment_has_check_edit_and_a_more_menu():
    """審查意見的三個動作（使用者決定的）：✓ 已處理、✎ 改 AI 的意見、⋯ 更多（不採納要寫理由）。"""
    card = SCRIPT[SCRIPT.index("function commentCard(comment) {"):SCRIPT.index("function cardMenu(comment, items) {")]
    # ✓：打勾就是「已修正」，之後這一則從右邊收起來（預設只顯示未處理的）；句子一字沒改要先問一次（上面的測試守著）
    assert "'aria-label': '已處理，收起這則意見', text: '✓', on: { click: () => markFixed(comment) }" in card
    assert "filter: doc.status === 'finalized' ? 'all' : 'open'" in SCRIPT  # 定稿後只能看，才顯示全部
    assert "[['open', '未處理'], ['all', '全部（含已處理）']]" in SCRIPT     # 「全部」仍看得到處理過的和它的紀錄
    # ✎：改 AI 的意見
    assert "'aria-label': '編輯這則意見', text: '✎', on: { click: () => startEdit(comment) }" in card
    # ⋯：一顆真的按鈕，打開選單；鍵盤按得到（上下鍵、Esc 回到按鈕）
    menu = SCRIPT[SCRIPT.index("function cardMenu(comment, items) {"):SCRIPT.index("function startEdit(comment) {")]
    assert "h('button', {" in menu and "'aria-haspopup': 'menu', 'aria-expanded': String(open)" in menu
    assert "role: 'menu'" in menu and "role: 'menuitem'" in menu
    assert "event.key === 'Escape'" in menu and "event.key === 'ArrowDown'" in menu and "setOpen(false, `#${toggleId}`)" in menu
    # 不採納收在 ⋯ 裡，走原本「要寫理由」的那一條路
    assert "['不採納（要寫理由）', () => { editor.rejecting = comment.id; }]" in card
    assert "<details class=\"card-menu\"" not in SCRIPT and "h('details', { class: 'card-menu' }" not in SCRIPT


def test_editing_a_comment_keeps_the_ai_original_and_needs_a_reviewer():
    edit = SCRIPT[SCRIPT.index("function editBlock(comment) {"):SCRIPT.index("function resolutionBlock(comment) {")]
    # 要先填審閱者（和定稿用同一個檢查）
    assert "const missing = reviewerMissing('改了 AI 的意見要記下是誰改的。');" in edit
    assert "reviewerMissing('定稿紀錄要寫明是誰確認的。')" in SCRIPT and "請先在上面填「審閱者」的名字" in SCRIPT
    # 存的時候 AI 原本的建議與判定留著；再改一次也不會蓋掉
    assert "original_text: before ? before.original_text : (comment.suggestion || '')," in edit
    assert "original_verdict: before ? before.original_verdict : aiVerdictOf(comment)," in edit
    assert "text, verdict, kind:" in edit and "by: reviewerName(), at: nowIso()," in edit
    assert not re.search(r"comment\.(?:suggestion|kind|verdict|requirement) =(?!=)", SCRIPT)  # AI 的原文一律不改
    # 記進操作紀錄；卡片上寫明是誰改的；改過仍是未處理（不碰 resolution）
    assert "logAction(`編輯意見：${comment.id}" in edit and "comment.resolution" not in edit
    assert "`已由 ${comment.edited.by} 編輯（${localTime(comment.edited.at)}）`" in SCRIPT
    # 判定只能從原本那一套名稱裡選
    assert "const EDIT_VERDICTS = ['不符合', '部分符合', '文件未提及', '需人工確認', '符合', '不適用'];" in SCRIPT


def test_exports_show_both_the_ai_original_and_the_human_edit():
    lines = SCRIPT[SCRIPT.index("function editLines(comment) {"):SCRIPT.index("async function openFileSpace() {")]
    assert "`AI 原意見：判定「${edit.original_verdict}」；建議：${edit.original_text || '（沒有建議）'}`" in lines
    assert "`人工修改：判定「${edit.verdict}」；建議：${edit.text}（${edit.by}，${localTime(edit.at)}）`" in lines
    # Word 的註解
    note = SCRIPT[SCRIPT.index("function commentNote(comment) {"):SCRIPT.index("async function downloadDocument(")]
    assert "if (comment.edited) lines.push(...editLines(comment));" in note and "處理：" in note
    # 審閱紀錄（Markdown）
    record = SCRIPT[SCRIPT.index("async function downloadRecord(doc) {"):SCRIPT.index("function inlineEdit(")]
    assert "if (comment.edited) lines.push(...editLines(comment).map((line) => `- ${line}`));" in record
    assert record.index("editLines(comment)") < record.index("- 處理：")
