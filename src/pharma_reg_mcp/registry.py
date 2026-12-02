"""已登錄的法源清單。

想多收一部法規，就在這裡多加一筆；沒登錄的法源，工具一律回答「未登錄」。
目前只接兩個有官方 API 的資料提供者：
- 美國 eCFR（Title 21 的全部 Part）
- 台灣全國法規資料庫 OpenAPI（16 部和藥品有關的法律與命令）

台灣法規的名稱照官方開放資料裡的寫法登錄；同步時會再對一次，官方改了名稱會在結果裡提醒。

每個法源都標明「管轄地」與「主管機關」。文件要送哪個機關審查，是讀文件的人或模型判斷的；
這張表只負責回答「這個機關對應哪些法源」。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    id: str                 # 工具參數用的代號
    name: str               # 給人看的名稱
    jurisdiction: str       # 管轄地代碼（US、TW）
    jurisdiction_name: str  # 管轄地名稱
    authority: str          # 主管機關簡稱（FDA、TFDA）
    authority_name: str     # 主管機關全名
    authority_aliases: tuple[str, ...]  # 這個機關的其他常見寫法（查詢時要完全相符才算）
    applies_when: str       # 一句話說明什麼情況下適用
    coverage_note: str      # 老實說明目前收錄到哪裡
    language: str           # 條文語言
    provider: str           # 走哪個轉接頭："ecfr" 或 "twlaw"
    provider_name: str      # 資料提供者名稱
    homepage: str           # 人可以直接打開看的官方頁面
    clause_id_hint: str     # 條號怎麼寫
    scope_hint: str         # scope 參數怎麼用
    sync_scopes: tuple[str, ...] = ()  # 整批同步時抓哪些範圍（21 CFR："*" 是整個 Title，或 Part 編號）
    pcode: str = ""         # （台灣）法規代碼
    bulk_kind: str = ""     # （台灣）在哪一包開放資料裡："Law" 法律 / "Order" 命令
    # （21 CFR）列目錄、本機搜尋沒有指定 Part 時看哪幾個。整個 Title 有八千多條，不指定就全列太多了
    default_scopes: tuple[str, ...] = ()


_TFDA = "衛生福利部食品藥物管理署（Taiwan FDA）"
_FDA_ALIASES = ("US FDA", "USFDA", "U.S. FDA", "美國 FDA", "美國食品藥物管理局",
                "Food and Drug Administration", "U.S. Food and Drug Administration")
_TFDA_ALIASES = ("Taiwan FDA", "台灣 FDA", "食藥署", "食品藥物管理署", "衛福部食藥署",
                 "衛生福利部食品藥物管理署", "Taiwan Food and Drug Administration")

SOURCES: dict[str, Source] = {
    source.id: source
    for source in (
        Source(
            id="us-21cfr",
            name="美國聯邦法規 21 CFR（Title 21: Food and Drugs）",
            jurisdiction="US",
            jurisdiction_name="美國",
            authority="FDA",
            authority_name="U.S. Food and Drug Administration（美國食品藥物管理局）",
            authority_aliases=_FDA_ALIASES,
            applies_when="藥品要在美國上市、銷售或輸往美國，或文件要送交 FDA 審查、接受 FDA 查核時適用。",
            coverage_note=(
                "收錄 Title 21 的全部 Part（有條文的約 263 個）的現行條文（英文）。"
                "沒有收錄：Part 後面的附錄（Appendix，目前 5 個，在 Part 101 與 Part 201）、條文裡的圖片（例如化學結構式、標示範例）。"
                "標示為保留（Reserved）與只有標題的條文照來源原樣收錄，它們沒有內文。"
                "list_clauses 與本機搜尋不指定 Part 時只看 Part 11、210、211；其他 Part 請指定編號。"
            ),
            language="en",
            provider="ecfr",
            provider_name="eCFR（美國聯邦法規電子版）官方 API",
            homepage="https://www.ecfr.gov/current/title-21",
            clause_id_hint="條號（section），例如 211.22",
            scope_hint="Part 編號，例如 211",
            sync_scopes=("*",),
            default_scopes=("11", "210", "211"),
        ),
        Source(
            id="tw-pharmaceutical-affairs-act",
            name="藥事法",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="藥品要在台灣製造、輸入或販賣，或文件要送交台灣主管機關審查、接受其查核時適用。",
            coverage_note="收錄整部法規的現行條文（中文）。",
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030001",
            clause_id_hint="條號，例如 57 或 6-1（即第 6 條之 1）",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030001",
            bulk_kind="Law",
        ),
        Source(
            id="tw-drug-gmp-regulations",
            name="藥物優良製造準則",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及在台灣製造藥物（或輸入台灣之藥物的國外製造廠）的製造與品質管理時適用。",
            coverage_note=(
                "收錄整部準則的現行條文（中文）。注意：依第 3 條，西藥的具體要求另見主管機關"
                "參照 PIC/S 訂定的西藥藥品優良製造規範，那份規範本工具尚未收錄，無法比對。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030073",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030073",
            bulk_kind="Order",
        ),
        # ── 以下 14 部是 2026-12 加的。名稱照官方開放資料的寫法 ──
        Source(
            id="tw-controlled-drugs-act",
            name="管制藥品管理條例",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及管制藥品（成癮性麻醉藥品、影響精神藥品等）在台灣的輸入、輸出、製造、販賣、使用或調劑時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。這部法規另有 1 個附件（表格、附表；官方只提供 PDF 檔），"
                "附件沒有收錄，目前無法就附件的內容比對；附件的名稱與官方下載連結有記下來。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030010",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030010",
            bulk_kind="Law",
        ),
        Source(
            id="tw-drug-injury-relief-act",
            name="藥害救濟法",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及在台灣因正當使用合法藥物而受害的救濟（徵收金、申請與給付）時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030023",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030023",
            bulk_kind="Law",
        ),
        Source(
            id="tw-pharmaceutical-affairs-act-enforcement-rules",
            name="藥事法施行細則",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件要依藥事法辦理時，連同這部細則一起適用：它補充藥事法各條的執行細節（例如許可證、標示、廣告的申請與認定），和藥事法一起適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030002",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030002",
            bulk_kind="Order",
        ),
        Source(
            id="tw-controlled-drugs-act-enforcement-rules",
            name="管制藥品管理條例施行細則",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件要依管制藥品管理條例辦理時，連同這部細則一起適用：它補充登記、簿冊、申報、銷燬等執行細節，和管制藥品管理條例一起適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030011",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030011",
            bulk_kind="Order",
        ),
        Source(
            id="tw-drug-registration-review-regulations",
            name="藥品查驗登記審查準則",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件是要向台灣主管機關申請藥品查驗登記、變更或展延（含西藥、中藥）時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。這部法規另有 16 個附件（表格、附表；官方只提供 PDF 檔），"
                "附件沒有收錄，目前無法就附件的內容比對；附件的名稱與官方下載連結有記下來。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030057",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030057",
            bulk_kind="Order",
        ),
        Source(
            id="tw-good-clinical-practice-regulations",
            name="藥品優良臨床試驗作業準則",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及在台灣執行藥品臨床試驗（受試者保護、試驗委託者與主持人的責任、紀錄）時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030056",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030056",
            bulk_kind="Order",
        ),
        Source(
            id="tw-western-pharmaceuticals-gdp-regulations",
            name="西藥優良運銷準則",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及西藥在台灣的批發、輸入、輸出等運銷作業的品質管理（GDP）時適用。",
            coverage_note=(
                "收錄整部準則的現行條文（中文），共 12 條。注意：其中 10 條只寫「應符合附表幾的規定」（另外兩條是訂定依據與施行日），"
                "實際的要求全部寫在 10 個附表裡（官方只提供 PDF 檔）。附表沒有收錄，目前無法就附表的內容比對。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030086",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030086",
            bulk_kind="Order",
        ),
        Source(
            id="tw-regenerative-products-registration-regulations",
            name="再生醫療製劑查驗登記及許可審查準則",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件是要向台灣主管機關申請再生醫療製劑的查驗登記或有附款許可時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。這部法規另有 2 個附件（表格、附表；官方只提供 PDF 檔），"
                "附件沒有收錄，目前無法就附件的內容比對；附件的名稱與官方下載連結有記下來。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030147",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030147",
            bulk_kind="Order",
        ),
        Source(
            id="tw-regenerative-products-safety-surveillance-regulations",
            name="再生醫療製劑安全監視管理辦法",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及再生醫療製劑在台灣上市後的安全監視與通報時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。這部法規另有 2 個附件（表格、附表；官方只提供 PDF 檔），"
                "附件沒有收錄，目前無法就附件的內容比對；附件的名稱與官方下載連結有記下來。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030143",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030143",
            bulk_kind="Order",
        ),
        Source(
            id="tw-regenerative-products-traceability-regulations",
            name="再生醫療製劑供應來源及流向資料保存辦法",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及再生醫療製劑在台灣的供應來源與流向資料的建立與保存時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030144",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030144",
            bulk_kind="Order",
        ),
        Source(
            id="tw-regenerative-products-donor-eligibility-regulations",
            name="再生醫療製劑組織細胞提供者合適性判定辦法",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及再生醫療製劑所用人體組織、細胞的提供者合適性判定時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。這部法規另有 2 個附件（表格、附表；官方只提供 PDF 檔），"
                "附件沒有收錄，目前無法就附件的內容比對；附件的名稱與官方下載連結有記下來。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030148",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030148",
            bulk_kind="Order",
        ),
        Source(
            id="tw-drug-manufacturer-inspection-regulations",
            name="藥物製造業者檢查辦法",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及台灣主管機關對藥物製造業者（含國外製造廠）的 GMP 檢查與後續管理時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030009",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030009",
            bulk_kind="Order",
        ),
        Source(
            id="tw-bioavailability-bioequivalence-regulations",
            name="藥品生體可用率及生體相等性試驗作業準則",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及在台灣申請藥品時所附的生體可用率、生體相等性或溶離曲線比對試驗時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。這部法規另有 2 個附件（表格、附表；官方只提供 PDF 檔），"
                "附件沒有收錄，目前無法就附件的內容比對；附件的名稱與官方下載連結有記下來。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030065",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030065",
            bulk_kind="Order",
        ),
        Source(
            id="tw-drug-injury-relief-review-regulations",
            name="藥害救濟申請及審議委員會審議辦法",
            jurisdiction="TW",
            jurisdiction_name="台灣",
            authority="TFDA",
            authority_name=_TFDA,
            authority_aliases=_TFDA_ALIASES,
            applies_when="文件涉及藥害救濟的申請文件與審議程序時適用。",
            coverage_note=(
                "收錄整部法規的現行條文（中文）。"
            ),
            language="zh-Hant",
            provider="twlaw",
            provider_name="全國法規資料庫 OpenAPI",
            homepage="https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=L0030141",
            clause_id_hint="條號，例如 3",
            scope_hint="不適用（整部法規就是一個範圍）",
            sync_scopes=("",),
            pcode="L0030141",
            bulk_kind="Order",
        ),
    )
}


def authorities() -> list[str]:
    """目前登錄了哪些主管機關。"""
    return sorted({source.authority for source in SOURCES.values()})


def sources_for(authority: str | None) -> list[Source]:
    """某個主管機關（或管轄地）對應哪些法源。不指定就回全部。

    可以用機關簡稱（FDA、TFDA）、表中列出的別名，或管轄地（US、美國、TW、台灣）來查。
    必須完全相符才算——「FDA」不會因為「Taiwan FDA」裡也有這三個字母就對到台灣的法源。
    """
    if not authority or not authority.strip():
        return list(SOURCES.values())
    wanted = _key(authority)
    return [
        source
        for source in SOURCES.values()
        if wanted in {
            _key(name)
            for name in (source.authority, source.jurisdiction, source.jurisdiction_name,
                         *source.authority_aliases)
        }
    ]


def _key(text: str) -> str:
    """比對用：不分大小寫、忽略空白與句點。"""
    return "".join(text.casefold().replace(".", "").split())
