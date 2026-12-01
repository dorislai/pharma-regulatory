"""已登錄的法源清單。

想多收一部法規，就在這裡多加一筆；沒登錄的法源，工具一律回答「未登錄」。
目前只接兩個有官方 API 的資料提供者：
- 美國 eCFR（Title 21）
- 台灣全國法規資料庫 OpenAPI（先收藥事法、藥物優良製造準則兩部）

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
    sync_scopes: tuple[str, ...] = ()  # 整批同步時預設抓哪些範圍（21 CFR 是 Part 編號）
    pcode: str = ""         # （台灣）法規代碼
    bulk_kind: str = ""     # （台灣）在哪一包開放資料裡："Law" 法律 / "Order" 命令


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
                "整批同步預設收 Part 11（電子紀錄與電子簽章）、Part 210、Part 211（藥品 cGMP）。"
                "其他 Part 可以在 sync_source 或 list_clauses 指定 Part 編號，當場同步。"
            ),
            language="en",
            provider="ecfr",
            provider_name="eCFR（美國聯邦法規電子版）官方 API",
            homepage="https://www.ecfr.gov/current/title-21",
            clause_id_hint="條號（section），例如 211.22",
            scope_hint="Part 編號，例如 211",
            sync_scopes=("11", "210", "211"),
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
