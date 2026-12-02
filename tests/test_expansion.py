"""法源擴充（台灣 16 部＋整個 Title 21）之後才有的行為，各自的測試。全部離線。

- 台灣的 14 部新法規：同步、附件清單、整包資料只下載一次、匯出與匯入。
- 快照的索引（index.json）：比對只讀用得到的條文檔；設定頁面列範圍時不讀任何條文檔。
- 官方全文裡沒有內文的條文：不送給大腦，由程式直接標成「不適用」。
- 附錄、圖片、附件沒有收錄：寫進報告的限制。
- 關心清單：只有清單裡的範圍有變更才開 Issue。
- 線上示範網站：一次比對的條文上限。
- 對官方網站的禮貌：請求之間留間隔、被限流時退讓。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from conftest import (
    ACT, COMPARE_SETTINGS, FIRST_THREE, US, Browser, FakeHttp, FakeTitle, ScriptedBrain, compare_job, compare_settings,
    read_stream, tw_bulk_zip, tw_law, tw_page,
)
from pharma_reg_compare import estimate as estimating
from pharma_reg_compare import pipeline
from pharma_reg_compare.corpus import Corpus, CorpusError
from pharma_reg_compare.pipeline import NO_TEXT_REASON, PipelineError
from pharma_reg_compare.report import render_markdown
from pharma_reg_mcp import notify, registry, snapshot
from pharma_reg_mcp import http as http_module
from pharma_reg_mcp.http import HttpClient, SourceUnavailable
from pharma_reg_mcp.service import ATTACHMENTS_ID, RegulationService
from pharma_reg_mcp.store import Store
from pharma_reg_mcp.watchlist import Watchlist, WatchlistError, load_watchlist, parse_watchlist
from pharma_reg_web import hosted
from pharma_reg_web.app import WebConfig, create_app
from pharma_reg_web.hosted import create_hosted_app
from pharma_reg_web.overrides import LARGE_SCOPE_REMINDER

ROOT = Path(__file__).parent.parent
SITE = "https://demo.example"
GDP = "tw-western-pharmaceuticals-gdp-regulations"

pytestmark = pytest.mark.usefixtures("clock")


# ══ 台灣的 14 部新法規 ═══════════════════════════════════════════


def taiwan_site(http: FakeHttp, **changed_names: str) -> None:
    """假的全國法規資料庫：16 部法規各有法規頁，法律與命令各一包整包資料。內容是測試用的虛構條文。"""
    packs: dict[str, list[dict]] = {"Law": [], "Order": []}
    for source in registry.SOURCES.values():
        if source.provider != "twlaw":
            continue
        http.add(f"LawAll.aspx?pcode={source.pcode}", tw_page(114, 12, 4))
        articles = [("C", "", "   第 一 章 總則"), ("A", "第 1 條", f"{source.name}第一條的測試內容。"),
                    ("A", "第 2 條", "應符合附表一之規定。")]
        law = tw_law(pcode=source.pcode, name=changed_names.get(source.pcode, source.name), modified="20251204",
                     articles=articles, histories="1.中華民國一百十四年十二月四日訂定發布全文 2 條")
        if source.id == GDP:
            law["LawAttachements"] = [
                {"FileName": "附表一：品質管理基準.PDF", "FileURL": "https://law.moj.gov.tw/LawClass/LawGetFile.ashx?FileId=1"},
                {"FileName": "附表二：組織與人事基準.PDF", "FileURL": "https://law.moj.gov.tw/LawClass/LawGetFile.ashx?FileId=2"},
            ]
        packs[source.bulk_kind].append(law)
    http.add("api/Ch/Law/JSON", tw_bulk_zip(packs["Law"]))
    http.add("api/Ch/Order/JSON", tw_bulk_zip(packs["Order"]))


def whole_world(tmp_path: Path, name: str = "world.db") -> tuple[Store, RegulationService, FakeHttp, FakeTitle]:
    """17 個法源全部同步好的資料庫：假的 Title 21（四個 Part）加上 16 部台灣法規。"""
    title = FakeTitle().add_part("11", 4).add_part("210", 3, subchapter="C").add_part("211", 6, subchapter="C")
    title.add_part("520", 8, subchapter="C")
    http = FakeHttp()
    title.install(http)
    taiwan_site(http)
    store = Store(tmp_path / name)
    service = RegulationService(store, http)  # type: ignore[arg-type]
    return store, service, http, title


def test_all_seventeen_sources_sync_and_the_taiwan_bulk_files_are_downloaded_once_each(tmp_path: Path):
    store, service, http, _ = whole_world(tmp_path)
    result = service.sync_source()
    assert result["status"] == "ok" and len(result["results"]) == 17
    assert [item["source_id"] for item in result["results"]] == list(registry.SOURCES)
    assert all(item["status"] == "ok" for item in result["results"])
    # 16 部法規，法律那一包、命令那一包各只下載一次（不是每一部法規下載一次）
    assert sum("api/Ch/Law/JSON" in url for url in http.calls) == 1
    assert sum("api/Ch/Order/JSON" in url for url in http.calls) == 1
    assert sum("LawAll.aspx?pcode=" in url for url in http.calls) == 16  # 每一部各看一次法規頁上的修正日期
    assert service._tw_bulk_cache is None  # 上百 MB 的整包資料同步完就丟掉，不留在記憶體裡
    for source in registry.SOURCES.values():
        if source.provider == "twlaw":
            assert store.count_versions(source.id) == 2
            row = store.get_version(source.id, "1")
            assert row["citation"] == f"{source.name} 第 1 條" and row["version_date"] == "2025-12-04"
            assert row["source_url"] == f"https://law.moj.gov.tw/api/Ch/{source.bulk_kind}/JSON"
    assert "新增 53 條" in result["message"]  # 21 + 16 × 2

    # 沒有變更的一天：不下載任何整包資料
    http.calls.clear()
    again = service.sync_source()
    assert again["status"] == "ok" and "沒有新增或變更" in again["message"]
    assert not any("/JSON" in url for url in http.calls)


def test_attachments_are_listed_by_name_and_link_but_their_content_is_not_collected(tmp_path: Path):
    store, service, http, _ = whole_world(tmp_path)
    service.sync_source()
    row = store.get_version(GDP, ATTACHMENTS_ID)
    assert row["content"].split("\n") == [
        "附表一：品質管理基準.PDF\thttps://law.moj.gov.tw/LawClass/LawGetFile.ashx?FileId=1",
        "附表二：組織與人事基準.PDF\thttps://law.moj.gov.tw/LawClass/LawGetFile.ashx?FileId=2",
    ]
    assert row["citation"] == "西藥優良運銷準則 附件清單" and row["version_date"] == "2025-12-04"
    assert store.get_version(ACT, ATTACHMENTS_ID) is None  # 沒有附件的法規不會多一筆空的紀錄
    listed = {item["source_id"]: item for item in service.list_sources(authority="TFDA")["sources"]}
    assert listed[GDP]["attachments_not_included"] == ["附表一：品質管理基準.PDF", "附表二：組織與人事基準.PDF"]
    assert listed[ACT]["attachments_not_included"] == []
    assert "附表沒有收錄，目前無法就附表的內容比對" in listed[GDP]["coverage_note"]


def test_a_law_renamed_by_the_authority_is_still_collected_with_a_reminder(tmp_path: Path):
    title = FakeTitle().add_part("11", 2)
    http = FakeHttp()
    title.install(http)
    taiwan_site(http, L0030009="藥物製造業者檢查及管理辦法")  # 官方改了名稱（虛構的例子）
    service = RegulationService(Store(tmp_path / "renamed.db"), http)  # type: ignore[arg-type]
    result = service.sync_source("tw-drug-manufacturer-inspection-regulations")
    item = result["results"][0]
    assert item["status"] == "ok" and item["scopes"][0]["clauses_total"] == 2
    assert any("官方資料裡這部法規的名稱是「藥物製造業者檢查及管理辦法」" in warning and "藥物製造業者檢查辦法" in warning
               for warning in item["warnings"])


def test_the_whole_snapshot_exports_imports_and_re_exports_identically(tmp_path: Path):
    store, service, http, title = whole_world(tmp_path)
    service.sync_source()
    data = tmp_path / "data"
    report = snapshot.export_snapshot(store, data)
    paths = snapshot.clause_file_paths(data)
    assert len(paths) == 4 + 1 + 16  # 四個 Part、一個 title.json、16 部台灣法規
    assert "us-21cfr/title.json" in paths and f"{GDP}.json" in paths
    assert report["index"] == {"path": "index.json", "bytes": (data / "index.json").stat().st_size, "written": True}
    status = json.loads((data / "status.json").read_text(encoding="utf-8"))
    assert list(status["sources"]) == list(registry.SOURCES) and status["sources"][GDP]["stored"]["clauses"] == 2
    files_before = {path: (data / path).read_bytes() for path in [*paths, "index.json"]}

    # 匯入到全新的資料庫，再匯出：條文檔與索引逐位元組相同
    fresh = Store(tmp_path / "fresh.db")
    imported = snapshot.import_snapshot(fresh, data)
    assert imported["versions_added"] == len(store.all_versions()) and imported["files_read"] == 21
    assert fresh.all_versions() == store.all_versions()
    again = snapshot.export_snapshot(fresh, tmp_path / "data-2")
    assert {path: (tmp_path / "data-2" / path).read_bytes() for path in files_before} == files_before
    assert not again["changes"]["changes"] or again["changes"]["first_export"]

    # 別人（例如每日排程）更新過 status.json 之後，再匯入、同步、匯出：條文檔不變，只有 status.json 往前走
    rerun = Store(tmp_path / "rerun.db")
    snapshot.import_snapshot(rerun, data)
    assert RegulationService(rerun, http).sync_source()["status"] == "ok"  # type: ignore[arg-type]
    third = snapshot.export_snapshot(rerun, data)
    assert {path: (data / path).read_bytes() for path in files_before} == files_before
    assert third["new_clause_versions"] == 0 and third["changes"]["verdict"] == "no_changes"
    assert third["index"]["written"] is False
    assert [item["path"] for item in third["files"] if item["written"]] == ["status.json"]


def test_a_status_file_that_only_knows_the_first_sources_is_completed_by_the_next_sync(tmp_path: Path):
    """推上去之前常見的情況：條文檔是新的（17 個法源），status.json 卻是別人那份只有最早三個法源的。"""
    from pharma_reg_mcp.cli import render_export

    store, service, http, title = whole_world(tmp_path)
    service.sync_source()
    data = tmp_path / "data"
    snapshot.export_snapshot(store, data)
    paths = [*snapshot.clause_file_paths(data), "index.json"]
    files_before = {path: (data / path).read_bytes() for path in paths}
    status = json.loads((data / "status.json").read_text(encoding="utf-8"))
    status["sources"] = {source_id: status["sources"][source_id] for source_id in FIRST_THREE}
    (data / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    newer = [source_id for source_id in registry.SOURCES if source_id not in FIRST_THREE]

    # 只匯入、不同步就匯出：條文一筆不少，但要講清楚新法源還沒有檢查紀錄，而不是說快照裡沒有它
    fresh = Store(tmp_path / "fresh.db")
    snapshot.import_snapshot(fresh, data)
    report = snapshot.export_snapshot(fresh, data)
    assert {path: (data / path).read_bytes() for path in paths} == files_before
    assert report["never_checked_sources"] == newer and report["never_checked_with_records"] == sorted(newer)
    text = render_export(report)
    assert f"{GDP} 的條文已經在快照裡，但還沒有檢查紀錄；請同步一次再匯出。" in text
    assert "快照裡沒有它的資料" not in text

    # 同步一次再匯出：17 個法源都有檢查紀錄，條文檔與索引仍然逐位元組相同
    assert RegulationService(fresh, http).sync_source()["status"] == "ok"  # type: ignore[arg-type]
    done = snapshot.export_snapshot(fresh, data)
    assert done["never_checked_sources"] == [] and done["never_checked_with_records"] == []
    assert {path: (data / path).read_bytes() for path in paths} == files_before
    assert list(json.loads((data / "status.json").read_text(encoding="utf-8"))["sources"]) == list(registry.SOURCES)


# ══ 索引：只讀用得到的檔案 ══════════════════════════════════════


def test_the_index_lists_every_file_with_its_fingerprint_and_every_selectable_scope(tmp_path: Path):
    store, service, http, title = whole_world(tmp_path)
    title.parts["520"]["sections"]["520.3"] = ("§ 520.3 Some oral dosage forms.", "")  # 只有標題
    title.parts["211"]["appendices"] = ["Appendix A to Part 211—Test"]
    title.parts["211"]["images"] = {"211.2": 3}
    service.sync_source()
    data = tmp_path / "data"
    snapshot.export_snapshot(store, data)
    index = json.loads((data / "index.json").read_text(encoding="utf-8"))
    assert index["format"] == "pharma-reg-mcp/index/1"
    assert list(index["files"]) == snapshot.clause_file_paths(data)  # 不含 status.json 與它自己
    for path, info in index["files"].items():
        assert info["sha256"] == snapshot.digest_of((data / path).read_bytes())
        assert info["bytes"] == (data / path).stat().st_size
    assert index["fingerprint"] == snapshot.fingerprint_of({path: info["sha256"] for path, info in index["files"].items()})
    us = index["sources"][US]
    assert us["clauses"] == 21 and [option["scope"] for option in us["options"]] == ["11", "210", "211", "520"]
    by_part = {option["scope"]: option for option in us["options"]}
    assert by_part["520"] == {
        "scope": "520", "label": "Part 520：TEST PART 520", "clauses": 8, "without_text": 1,
        "group": "SUBCHAPTER C—DRUGS: GENERAL", "file": "us-21cfr/part-520.json",
        "appendices_not_included": [], "images_not_included": {},
    }
    assert by_part["11"]["group"] == "SUBCHAPTER A—GENERAL"
    assert by_part["211"]["appendices_not_included"] == ["Appendix A to Part 211—Test"]
    assert by_part["211"]["images_not_included"] == {"211.2": 3}
    gdp = index["sources"][GDP]
    assert gdp["clauses"] == 2 and gdp["version_date"] == "2025-12-04"
    assert [item["name"] for item in gdp["attachments"]] == ["附表一：品質管理基準.PDF", "附表二：組織與人事基準.PDF"]
    assert gdp["options"][0]["scope"] == "第 一 章 總則" and gdp["options"][0]["file"] == f"{GDP}.json"
    # 索引完全由條文檔決定：再匯出一次，逐位元組相同
    before = (data / "index.json").read_bytes()
    snapshot.export_snapshot(store, data)
    assert (data / "index.json").read_bytes() == before


def fda_only(scopes: str) -> Any:
    """測試用的設定，把 FDA 的比對範圍換掉。scopes 是設定檔裡的那一行，例如 'scopes = ["211"]'。"""
    return compare_settings(**{'scopes = ["11", "210"]': scopes})


def test_a_comparison_reads_only_the_files_it_needs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store, service, http, _ = whole_world(tmp_path)
    service.sync_source()
    data = tmp_path / "data"
    snapshot.export_snapshot(store, data)
    opened: list[str] = []
    real = snapshot.read_clause_file
    monkeypatch.setattr(snapshot, "read_clause_file",
                        lambda folder, relative, expected=None: opened.append(relative) or real(folder, relative, expected))

    corpus = Corpus(data)
    assert opened == []  # 打開快照只讀索引與狀態檔，一個條文檔都沒有讀
    assert len(corpus.files) == 21 and corpus.fingerprint.startswith("sha256:")
    settings = fda_only('scopes = ["211"]')
    assert len(corpus.clauses_for(settings.agencies["FDA"])) == 6
    assert opened == ["us-21cfr/part-211.json"]  # 只讀了這一個
    assert corpus.files_read == {"us-21cfr/part-211.json": corpus.files["us-21cfr/part-211.json"]}
    corpus.clauses_for(settings.agencies["FDA"])
    assert opened == ["us-21cfr/part-211.json"]  # 同一個檔只讀一次

    # 更直接的證明：把用不到的條文檔全部換成讀不懂的內容，預設範圍的比對照常完成
    for path in snapshot.clause_file_paths(data):
        if path != "us-21cfr/part-211.json":
            (data / path).write_bytes(b"not a clause file")
    index = json.loads((data / "index.json").read_text(encoding="utf-8"))  # 索引沒有動
    assert Corpus(data).fingerprint == index["fingerprint"]
    assert len(Corpus(data).clauses_for(settings.agencies["FDA"])) == 6
    # 但只要比對用到被動過的檔案，就會被擋下來
    with pytest.raises(CorpusError, match="和索引（index.json）記的指紋不一樣"):
        Corpus(data).clauses_for(fda_only('scopes = ["11"]').agencies["FDA"])


def test_selectable_scopes_come_from_the_index_without_reading_any_clause_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store, service, http, _ = whole_world(tmp_path)
    service.sync_source()
    data = tmp_path / "data"
    snapshot.export_snapshot(store, data)

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("列出可以勾選的範圍時不應該讀條文檔")

    monkeypatch.setattr(snapshot, "read_clause_file", refuse)
    corpus = Corpus(data)
    assert corpus.available_scopes(US) == [
        {"scope": "11", "label": "Part 11：TEST PART 11", "clauses": 4, "group": "SUBCHAPTER A—GENERAL"},
        {"scope": "210", "label": "Part 210：TEST PART 210", "clauses": 3, "group": "SUBCHAPTER C—DRUGS: GENERAL"},
        {"scope": "211", "label": "Part 211：TEST PART 211", "clauses": 6, "group": "SUBCHAPTER C—DRUGS: GENERAL"},
        {"scope": "520", "label": "Part 520：TEST PART 520", "clauses": 8, "group": "SUBCHAPTER C—DRUGS: GENERAL"},
    ]
    assert corpus.available_scopes(GDP) == [{"scope": "第 一 章 總則", "label": "第 一 章 總則", "clauses": 2, "group": ""}]
    assert corpus.available_scopes("no-such-source") == []
    assert corpus.clause_count(US, ("211", "520")) == 14 and corpus.clause_count(US, ("999",)) is None
    assert corpus.clause_count(GDP, ("*",)) == 2 and corpus.clause_count(GDP, ("第 一 章",)) == 2
    assert corpus.attachments(GDP)[0] == {
        "name": "附表一：品質管理基準.PDF", "url": "https://law.moj.gov.tw/LawClass/LawGetFile.ashx?FileId=1",
    }
    # 設定頁面的資料也一樣：不讀任何條文檔
    app = create_hosted_app(data=data, examples=ROOT / "examples")
    described = Browser(app, SITE).get("/api/settings").json()
    fda = next(agency for agency in described["agencies"] if agency["code"] == "FDA")
    assert [option["scope"] for option in fda["sources"][0]["options"]] == ["11", "210", "211", "520"]
    assert described["scope"]["sizes"] == {"FDA": 6, "TFDA": None}  # 這份假快照的台灣法規沒有預設要的那幾章


def test_a_folder_without_an_index_still_works_by_reading_everything(snapshot_dir: Path):
    indexed = Corpus(snapshot_dir)
    (snapshot_dir / "index.json").unlink()
    plain = Corpus(snapshot_dir)
    assert plain.fingerprint == indexed.fingerprint and plain.files == indexed.files
    assert plain.available_scopes(US) == indexed.available_scopes(US)
    settings = compare_settings()
    assert [c.key for c in plain.clauses_for(settings.agencies["TFDA"])] == [
        c.key for c in indexed.clauses_for(settings.agencies["TFDA"])
    ]


def test_the_report_records_the_files_it_read_and_the_size_of_the_whole_snapshot(snapshot_dir: Path):
    report = pipeline.run(compare_job(snapshot_dir, agencies=("FDA",)))
    assert set(report["snapshot"]["files"]) == {"us-21cfr/part-11.json", "us-21cfr/part-210.json"}
    assert report["snapshot"]["file_count"] == 4
    assert report["snapshot"]["fingerprint"] == Corpus(snapshot_dir).fingerprint  # 指紋涵蓋整份快照
    markdown = render_markdown(report)
    assert "這次比對讀取並核對過的條文檔與它們的指紋（整份快照共 4 個條文檔，完整的清單在快照的 `index.json`）" in markdown
    assert "- `us-21cfr/part-11.json`：`sha256:" in markdown and "tw-drug-gmp-regulations.json" not in markdown


# ══ 沒有內文的條文：不送給大腦，由程式標成不適用 ══════════════════


def text_less_snapshot(tmp_path: Path) -> Path:
    title = FakeTitle().add_part("11", 5).add_part("210", 3, subchapter="C")
    title.parts["11"]["sections"]["11.2"] = ("§ 11.2 [Reserved]", "")
    title.parts["11"]["sections"]["11.4"] = ("§ 11.4 Some oral dosage forms.", "")
    title.parts["11"]["appendices"] = ["Appendix A to Part 11—Test appendix"]
    title.parts["11"]["images"] = {"11.3": 2}
    http = FakeHttp()
    title.install(http)
    store = Store(tmp_path / "text-less.db")
    assert RegulationService(store, http).sync_source(US)["status"] == "ok"  # type: ignore[arg-type]
    folder = tmp_path / "text-less"
    snapshot.export_snapshot(store, folder)
    return folder


def test_clauses_without_text_are_marked_not_applicable_by_the_program_and_never_sent_to_the_brain(tmp_path: Path):
    folder = text_less_snapshot(tmp_path)
    brain = ScriptedBrain()
    job = compare_job(folder, brain=brain, settings=fda_only('scopes = ["11"]'), agencies=("FDA",))
    report = pipeline.run(job)
    sent = [clause.clause_id for request in brain.judge_requests for clause in request.clauses]
    assert sent == ["11.1", "11.3", "11.5"]  # 保留的 11.2 與只有標題的 11.4 沒有送出去
    by_id = {entry["clause_id"]: entry for entry in report["clauses"]}
    assert list(by_id) == ["11.1", "11.2", "11.3", "11.4", "11.5"]  # 照官方的樣子都在報告裡，沒有被丟掉
    for clause_id, heading in (("11.2", "§ 11.2 [Reserved]"), ("11.4", "§ 11.4 Some oral dosage forms.")):
        entry = by_id[clause_id]
        assert entry["decided_by"] == "program" and entry["status"] == "judged" and entry["attempts"] == 0
        [finding] = entry["findings"]
        assert finding["verdict"] == "不適用" and finding["reason"] == NO_TEXT_REASON
        assert finding["reason"].startswith("不適用（官方保留／沒有內文）") and "沒有經過 AI 判定" in finding["reason"]
        assert finding["clause_quote"] == heading and finding["quote_check"]["passed"] is True
        assert finding["document_quote"] == "" and finding["suggestion"] == ""
    assert by_id["11.1"]["decided_by"] == "brain"
    assert report["summary"]["clauses"] == 5 and report["summary"]["judgement_failed_clauses"] == 0
    assert report["snapshot"]["sources"][0]["clauses"] == 5
    assert report["snapshot"]["sources"][0]["clauses_without_text"] == 2
    assert any("有 2 條在官方全文裡沒有內文（標示為保留，或只有標題）" in line and "由程式直接標成「不適用」" in line
               for line in report["limitations"])
    progress = [event for event in report["progress"] if event["step"] == "judge" and event["status"] == "progress"]
    assert progress[0]["message"] == "2 條沒有內文，由程式標為不適用" and progress[0]["current"] == 2
    assert progress[-1]["current"] == progress[-1]["total"] == 5
    assert "不適用（官方保留／沒有內文）" in render_markdown(report)
    # 估算真的模型要呼叫幾次時，這兩條也不算在內
    plan = estimating.estimate(job.settings, Corpus(folder), job.document_text, "", ("FDA",))
    assert plan["clauses"] == 3


def test_appendices_and_images_that_are_not_collected_are_named_in_the_limitations(tmp_path: Path):
    folder = text_less_snapshot(tmp_path)
    report = pipeline.run(compare_job(folder, settings=fda_only('scopes = ["11", "210"]'), agencies=("FDA",)))
    missing = report["snapshot"]["sources"][0]["not_included"]
    assert missing == {"appendices": ["Appendix A to Part 11—Test appendix"], "images": {"11.3": 2}}
    limits = "\n".join(report["limitations"])
    assert "有 1 個附錄（Appendix）沒有收錄，所以沒有比對：Appendix A to Part 11—Test appendix。" in limits
    assert "有 2 張圖沒有收錄（在 § 11.3）" in limits and "圖裡的內容（例如標示範例、化學結構式）沒有比對" in limits
    # 範圍裡沒有這些東西時，報告不會多出這幾句
    plain = pipeline.run(compare_job(folder, settings=fda_only('scopes = ["210"]'), agencies=("FDA",)))
    assert not any("附錄" in line or "張圖" in line or "沒有內文" in line for line in plain["limitations"])
    assert plain["snapshot"]["sources"][0]["not_included"] == {"appendices": [], "images": {}}


def test_attachments_that_are_not_collected_are_named_in_the_limitations(tmp_path: Path):
    store, service, http, _ = whole_world(tmp_path)
    service.sync_source()
    data = tmp_path / "data"
    snapshot.export_snapshot(store, data)
    text = COMPARE_SETTINGS.split("[agencies.TFDA]")[0] + (
        '[agencies.TFDA]\nname = "衛生福利部食品藥物管理署（TFDA）"\n\n'
        f'[[agencies.TFDA.sources]]\nsource_id = "{GDP}"\nscopes = ["*"]\n'
    )
    job = compare_job(data, settings=compare_settings(text, **{'scopes = ["11", "210"]': 'scopes = ["211"]'}),
                      agencies=("TFDA",))
    report = pipeline.run(job)
    source = report["snapshot"]["sources"][0]
    assert source["source_id"] == GDP and source["attachments_not_included"] == [
        "附表一：品質管理基準.PDF", "附表二：組織與人事基準.PDF",
    ]
    assert any(
        line.startswith("《西藥優良運銷準則》另有 2 個附件（表格、附表），官方只提供 PDF 檔，沒有收錄，所以沒有比對：")
        and "附表一：品質管理基準.PDF、附表二：組織與人事基準.PDF" in line and "實際內容在這些附件裡" in line
        for line in report["limitations"]
    )


# ══ 關心清單 ════════════════════════════════════════════════════


def entry(source_id: str, clause_id: str, scope: str, kind: str = "changed") -> dict:
    name = "21 CFR" if source_id == US else registry.SOURCES[source_id].name
    return {
        "source_id": source_id, "source": name, "clause_id": clause_id, "scope": scope,
        "citation": f"{name} {clause_id}", "heading": "Test heading.", "kind": kind,
        "old_version_date": "2025-12-18", "old_checksum": "sha256:" + "a" * 64,
        "new_version_date": "2026-11-19", "new_checksum": "sha256:" + "b" * 64,
        "source_url": "https://www.ecfr.gov/api/versioner/v1/full/2026-11-20/title-21.xml",
        "web_url": f"https://www.ecfr.gov/on/2026-11-20/title-21/section-{clause_id}",
    }


def change_list(entries: list[dict]) -> dict:
    def info(source_id: str, name: str) -> dict:
        own = [item for item in entries if item["source_id"] == source_id]
        return {
            "name": name, "result": "ok", "confirmed": True, "checked_at": "2026-12-05T21:23:10+00:00",
            "last_successful_check_at": "2026-12-05T21:23:10+00:00", "failing_since": None, "unconfirmed_days": 0,
            "detail": "整批同步。", "redated": 0, "backfilled": 0,
            **{kind: sum(item["kind"] == kind for item in own) for kind in ("changed", "added", "removed")},
        }

    sources = {US: info(US, "21 CFR"), GDP: info(GDP, "西藥優良運銷準則")}
    return {
        "format": "pharma-reg-mcp/changes/1", "checked_on": "2026-12-05", "first_export": False,
        "verdict": "changes" if entries else "no_changes", "summary": "（測試）", "unconfirmed_sources": [],
        "sources": sources, "total": len(entries), "changes": entries,
    }


def test_the_built_in_watch_list_holds_the_agreed_parts_and_all_sixteen_taiwan_laws():
    watch = load_watchlist()
    assert watch.scopes[US] == (
        "11", "203", "205", "210", "211", "212", "312", "314", "320", "600", "601",
        "1301", "1302", "1303", "1304", "1305", "1306", "1307", "1308",
    )
    taiwan = [source.id for source in registry.SOURCES.values() if source.provider == "twlaw"]
    assert len(taiwan) == 16 and all(watch.scopes[source_id] == ("*",) for source_id in taiwan)
    assert set(watch.scopes) == {US, *taiwan}
    assert watch.watches(US, "211") and watch.watches(US, "1305") and watch.watches(GDP)
    assert not watch.watches(US, "73") and not watch.watches(US, "") and not watch.watches("unknown")
    assert (Path(notify.__file__).parent / "watchlist.toml").is_file()  # 放在專案裡，可以直接改


def test_only_changes_on_the_watch_list_open_an_issue(tmp_path: Path):
    watch = load_watchlist()
    listed = change_list([
        entry(US, "211.22", "211"), entry(US, "73.1", "73"), entry(US, "73.2", "73"), entry(US, "892.1", "892", "added"),
        entry(GDP, "2", ""),
    ])
    actions = notify.plan(changes=listed, push_outcome="success", today="2026-12-05", watchlist=watch)
    [label, create] = actions
    assert (label.kind, create.kind, create.label) == ("label", "create", "regulation-change")
    assert create.title == "法規變更 2026-12-05：21 CFR 有 1 條出現新版本；西藥優良運銷準則 有 1 條出現新版本"
    assert "21 CFR 211.22" in create.body and "西藥優良運銷準則 2" in create.body
    assert "73.1" not in create.body and "892.1" not in create.body  # 不在清單裡的沒有逐筆列出
    assert "另有 3 筆變更不在關心清單裡，沒有列在這裡（21 CFR Part 73（2 筆）、21 CFR Part 892（1 筆））" in create.body
    assert "src/pharma_reg_mcp/watchlist.toml" in create.body

    # 有變更，但都不在關心清單裡：不開 Issue
    quiet = change_list([entry(US, "73.1", "73"), entry(US, "101.9", "101")])
    assert notify.plan(changes=quiet, push_outcome="success", today="2026-12-05", watchlist=watch) == []

    # 沒有帶 scope 的舊格式變更清單：照條號算出它屬於哪個 Part
    old_style = change_list([{key: value for key, value in entry(US, "314.50", "314").items() if key != "scope"}])
    assert len(notify.plan(changes=old_style, push_outcome="success", today="2026-12-05", watchlist=watch)) == 2


def test_the_run_summary_says_when_changes_were_left_out_of_the_notification(tmp_path: Path, capsys):
    listing = tmp_path / "changes.json"
    listing.write_text(json.dumps(change_list([entry(US, "73.1", "73"), entry(US, "101.9", "101")]), ensure_ascii=False),
                       encoding="utf-8")
    summary = tmp_path / "summary.md"
    code = notify.main(["--out", str(tmp_path / "plan"), "--changes", str(listing), "--push-outcome", "success",
                        "--summary", str(summary)])
    assert code == 0 and (tmp_path / "plan" / "plan.tsv").read_text(encoding="utf-8") == ""
    text = summary.read_text(encoding="utf-8")
    assert "這次不需要通知。" in text
    assert "這次有 2 筆變更不在關心清單裡（21 CFR Part 73（1 筆）、21 CFR Part 101（1 筆）），所以沒有為它們開 Issue" in text

    # 自己的關心清單：把 Part 73 加進去，同一份變更清單就會開 Issue
    own = tmp_path / "watch.toml"
    own.write_text('version = "mine"\n\n[sources.us-21cfr]\nscopes = ["73"]\n', encoding="utf-8")
    assert notify.main(["--out", str(tmp_path / "plan-2"), "--changes", str(listing), "--push-outcome", "success",
                        "--watchlist", str(own)]) == 0
    plan = (tmp_path / "plan-2" / "plan.tsv").read_text(encoding="utf-8")
    assert plan.count("create\tregulation-change\t法規變更 2026-12-05：21 CFR 有 1 條出現新版本") == 1


def test_unreachable_and_needs_review_notifications_ignore_the_watch_list():
    """「來源連不上」「把關擋下」這兩種通知照舊：就算那個範圍不在關心清單裡也通知。"""
    nothing = Watchlist("empty", {})
    flagged = {"status": "suspicious", "results": [{"source_id": US, "status": "suspicious", "scopes": [
        {"scope": "73", "status": "suspicious", "message": "可疑，需要人工確認：…", "reasons": ["測試原因"]},
    ]}]}
    actions = notify.plan(sync_result=flagged, today="2026-12-05", watchlist=nothing)
    assert [action.kind for action in actions] == ["label", "create"] and actions[1].label == "needs-review"
    assert "21 CFR Part 73" in actions[1].body

    down = change_list([])
    down["sources"][US].update(result="source_unavailable", confirmed=False, unconfirmed_days=3,
                               failing_since="2026-12-03T21:23:10+00:00")
    down["unconfirmed_sources"] = [US]
    actions = notify.plan(changes=down, push_outcome="success", today="2026-12-05", watchlist=nothing)
    assert [action.label for action in actions if action.kind == "create"] == ["source-unreachable"]


@pytest.mark.parametrize(("text", "problem"), [
    ('[sources.us-21cfr]\nscopes = ["211"]\n', "缺少 version"),
    ('version = "1"\n\n[sources.no-such-source]\nscopes = ["*"]\n', "沒有登錄代號為「no-such-source」的法源"),
    ('version = "1"\n\n[sources.us-21cfr]\nscopes = ["Part 211"]\n', "要寫 Part 編號"),
    ('version = "1"\n\n[sources.us-21cfr]\nscopes = []\n', "要是非空的文字清單"),
    ('version = "1"\n\n[sources.tw-drug-gmp-regulations]\nscopes = ["第 一 編"]\n', '請寫 ["*"]'),
    ('version = "1"\nnotify = true\n', "不認得的項目：notify"),
    ('version = "1"\n\n[sources.us-21cfr]\nscopes = ["211"]\nextra = 1\n', "只能有 scopes 這一項"),
    ("version = ", "不是合法的 TOML"),
])
def test_a_watch_list_with_a_mistake_is_refused_with_the_reason(text: str, problem: str, tmp_path: Path):
    with pytest.raises(WatchlistError, match=problem.replace("[", r"\[").replace("]", r"\]").replace("*", r"\*")):
        parse_watchlist(text.encode("utf-8"))
    bad = tmp_path / "watch.toml"
    bad.write_text(text, encoding="utf-8")
    assert notify.main(["--out", str(tmp_path / "plan"), "--watchlist", str(bad)]) == 2  # 清單有問題就不產生通知計畫
    assert not (tmp_path / "plan").exists()


# ══ 線上示範網站：一次比對的條文上限 ══════════════════════════════


def big_snapshot(tmp_path: Path) -> Path:
    """一份有大 Part 的假快照：Part 211（60 條）、Part 500（250 條）、Part 520（300 條），加上 16 部台灣法規。"""
    title = FakeTitle().add_part("211", 60, subchapter="C").add_part("500", 250, subchapter="C").add_part("520", 300, subchapter="C")
    http = FakeHttp()
    title.install(http)
    taiwan_site(http)
    store = Store(tmp_path / "big.db")
    assert RegulationService(store, http).sync_source()["status"] == "ok"  # type: ignore[arg-type]
    folder = tmp_path / "big"
    snapshot.export_snapshot(store, folder)
    return folder


def visitor_settings(browser: Browser, fda_scopes: list[str]) -> dict:
    document = browser.get("/api/settings").json()["values"]
    document["agencies"]["FDA"]["sources"][0]["scopes"] = fda_scopes
    document["agencies"]["TFDA"]["sources"] = [{"source_id": GDP, "scopes": ["*"]}]
    return document


def post(browser: Browser, path: str, body: Any):
    return browser.post(path, body, headers={"Origin": browser.origin})


def test_the_hosted_site_caps_how_many_clauses_one_comparison_may_cover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert hosted.MAX_CLAUSES == 400
    data = big_snapshot(tmp_path)
    browser = Browser(create_hosted_app(data=data, examples=ROOT / "examples"), SITE)
    assert browser.get("/api/config").json()["max_clauses"] == 400
    described = browser.get("/api/settings").json()
    assert described["scope"]["max_clauses"] == 400 and described["scope"]["sizes"]["FDA"] == 60

    # 在上限以內：照常比對（Part 211 加 Part 520，一共 360 條）
    document = "# 測試文件\n\n本程序適用於外銷美國之產品，依 21 CFR Part 211 辦理。\n"
    body = {"document": {"kind": "text", "name": "t.md", "text": document}, "agencies": ["FDA"],
            "settings": visitor_settings(browser, ["211", "520"])}
    progress, done = read_stream(post(browser, "/api/compare", body))
    assert done["status"] == "finished" and done["report"]["summary"]["clauses"] == 360

    # 超過上限：停在「取出條文」那一步，用白話說明並請他縮小範圍；而且不必把條文讀進來才知道
    opened: list[str] = []
    real = snapshot.read_clause_file
    monkeypatch.setattr(snapshot, "read_clause_file",
                        lambda folder, relative, expected=None: opened.append(relative) or real(folder, relative, expected))
    body["settings"] = visitor_settings(browser, ["211", "500", "520"])  # 610 條
    progress, done = read_stream(post(browser, "/api/compare", body))
    assert done["status"] == "failed" and done["report"] is None
    assert done["error"] == (
        "這次要比對 610 條條文，超過一次最多 400 條的上限。"
        "請到右上角的「設定」，把「對照哪些法規」勾選的範圍縮小之後再試一次。"
    )
    failed = [event for event in progress if event["status"] == "failed"]
    assert [event["step"] for event in failed] == ["load_clauses"] and failed[0]["message"] == done["error"]
    assert opened == []  # 只看索引就拒絕了，沒有讀任何條文檔
    monkeypatch.undo()

    # 存設定的時候就先說：光是對照一個機構就超過上限的範圍，存不進去
    refused = post(browser, "/api/settings/check", {"settings": visitor_settings(browser, ["211", "500", "520"])})
    assert refused.status_code == 422
    assert refused.json()["error"] == (
        "設定沒有通過檢查：對照 FDA 勾選的範圍共有 610 條條文，超過這個網站一次最多比對 400 條的上限。請少勾幾個範圍再儲存。"
    )
    accepted = post(browser, "/api/settings/check", {"settings": visitor_settings(browser, ["211", "520"])})
    assert accepted.status_code == 200 and accepted.json()["scope"]["sizes"] == {"FDA": 360, "TFDA": 2}

    # 估算也一樣擋
    estimate = post(browser, "/api/estimate", {**body, "settings": visitor_settings(browser, ["211", "500", "520"])})
    assert estimate.status_code == 422 and "超過這個網站一次最多 400 條的上限" in estimate.json()["error"]

    # 兩個機構各自都在上限以內、加起來才超過的，比對時一樣擋（文件同時指向兩個機構時會發生）
    monkeypatch.setattr(hosted, "MAX_CLAUSES", 361)  # FDA 360 條、TFDA 2 條
    assert post(browser, "/api/settings/check", {"settings": visitor_settings(browser, ["211", "520"])}).status_code == 200
    both = {**body, "agencies": ["FDA", "TFDA"], "settings": visitor_settings(browser, ["211", "520"])}
    progress, done = read_stream(post(browser, "/api/compare", both))
    assert done["status"] == "failed" and done["error"].startswith("這次要比對 362 條條文，超過一次最多 361 條的上限。")


def test_the_local_page_has_no_cap_but_tells_the_page_when_to_remind(tmp_path: Path):
    data = big_snapshot(tmp_path)
    config = WebConfig(data=data, examples=ROOT / "examples", out=tmp_path / "out",
                       settings_file=tmp_path / "pipeline.local.toml", port=8765)
    browser = Browser(create_app(config, environment={}))
    assert browser.get("/api/config").json()["max_clauses"] is None
    described = browser.get("/api/settings").json()
    assert described["scope"]["max_clauses"] is None and described["scope"]["large_scope_reminder"] == LARGE_SCOPE_REMINDER == 300
    fda = next(agency for agency in described["agencies"] if agency["code"] == "FDA")
    assert {option["scope"]: option["group"] for option in fda["sources"][0]["options"]} == {
        "211": "SUBCHAPTER C—DRUGS: GENERAL", "500": "SUBCHAPTER C—DRUGS: GENERAL", "520": "SUBCHAPTER C—DRUGS: GENERAL",
    }
    gdp = next(source for agency in described["agencies"] if agency["code"] == "TFDA"
               for source in agency["sources"] if source["source_id"] == GDP)
    assert gdp["attachments_not_included"] == ["附表一：品質管理基準.PDF", "附表二：組織與人事基準.PDF"]
    # 流程本身：沒有設上限時，再大的範圍都照跑
    job = compare_job(data, settings=fda_only('scopes = ["211", "500", "520"]'), agencies=("FDA",))
    assert pipeline.run(job)["summary"]["clauses"] == 610
    with pytest.raises(PipelineError, match="這次要比對 610 條條文，超過一次最多 100 條的上限。請縮小範圍。"):
        pipeline.run(compare_job(data, settings=fda_only('scopes = ["211", "500", "520"]'), agencies=("FDA",),
                                 max_clauses=100, too_many_clauses_hint="請縮小範圍。"))


def test_the_settings_page_script_groups_filters_and_totals_the_scopes():
    script = (ROOT / "src" / "pharma_reg_web" / "static" / "app.js").read_text(encoding="utf-8")
    assert "function groupedScopes(options, source, scopes) {" in script and "function filterScopes(box, text) {" in script
    assert "已勾選的（${picked.length} 個）" in script                       # 已勾選的排在最上面
    assert "const name = option.group || '其他';" in script                  # 其餘照分章收合
    assert "placeholder: '用編號或名稱篩選，例如 314 或 biologics'" in script
    assert "超過這個網站一次最多 ${scope.max_clauses.toLocaleString()} 條的上限，請少勾幾個範圍。" in script
    assert "範圍很大：比對會跑比較久" in script
    # 附件沒有收錄的法規：把來源說明（裡面寫明「目前無法就附件的內容比對」）放在那一部法規底下
    assert "'data-role': 'attachment-note', text: source.coverage_note" in script
    assert "if (note) note.className = include ? 'notice is-warning' : 'help';" in script
    assert "if (event.target.dataset.role === 'scope-filter') return;" in script  # 篩選框不是設定，不會被存起來


# ══ 對官方網站的禮貌 ════════════════════════════════════════════


class FakeTransport:
    """假的連線：照劇本回應，並記下每一次請求。"""

    def __init__(self, script: list[httpx.Response | Exception]) -> None:
        self.script, self.urls = list(script), []

    def get(self, url: str, timeout: float | None = None) -> httpx.Response:
        self.urls.append(url)
        answer = self.script.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def client(script: list, **options: Any) -> tuple[HttpClient, FakeTransport, list[float], list[float]]:
    now, naps = [100.0], []

    def sleep(seconds: float) -> None:
        naps.append(round(seconds, 3))
        now[0] += seconds

    made = HttpClient(sleep=sleep, clock=lambda: now[0], **options)
    transport = FakeTransport(script)
    made._client = transport  # type: ignore[assignment]
    return made, transport, naps, now


def ok(body: bytes = b"ok") -> httpx.Response:
    return httpx.Response(200, content=body)


def test_requests_to_the_same_site_are_spaced_out():
    assert http_module.MIN_SECONDS_BETWEEN_REQUESTS == 0.4
    made, transport, naps, now = client([ok(), ok(), ok(), ok()])
    made.get("https://www.ecfr.gov/a")
    made.get("https://www.ecfr.gov/b")            # 馬上接著打同一個網站：先等 0.4 秒
    made.get("https://law.moj.gov.tw/c")          # 另一個網站：不用等
    now[0] += 5
    made.get("https://www.ecfr.gov/d")            # 已經隔了很久：不用等
    assert naps == [0.4]
    assert made._client is transport and len(transport.urls) == 4


def test_the_client_backs_off_when_told_it_is_asking_too_often():
    busy = httpx.Response(429, headers={"Retry-After": "7"})
    made, transport, naps, _ = client([busy, httpx.Response(503), ok(b"finally")], min_interval=0)
    assert made.get("https://www.ecfr.gov/a") == b"finally"
    assert naps == [7.0, 4.0]  # 來源說等 7 秒就等 7 秒；沒說的話每次加倍（2、4、8 秒）
    # 來源要求等很久：最多等 60 秒；一直不行就照實回報連不上，不會無止境地試
    forever = [httpx.Response(429, headers={"Retry-After": "3600"})] * 4
    made, transport, naps, _ = client(forever, min_interval=0)
    with pytest.raises(SourceUnavailable, match="來源回應 HTTP 429"):
        made.get("https://www.ecfr.gov/a")
    assert naps == [60.0, 60.0, 60.0] and len(transport.urls) == 4
    # 不是暫時性的錯誤（例如 403）不重試
    made, transport, naps, _ = client([httpx.Response(403)], min_interval=0)
    with pytest.raises(SourceUnavailable, match="HTTP 403"):
        made.get("https://www.ecfr.gov/a")
    assert naps == [] and len(transport.urls) == 1


def test_the_user_agent_names_only_the_tool():
    from pharma_reg_mcp.config import USER_AGENT

    assert USER_AGENT == "pharma-reg-mcp (public regulation lookup)"
    assert "@" not in USER_AGENT and "http" not in USER_AGENT  # 沒有任何人的聯絡方式或網址
    assert HttpClient()._client.headers["User-Agent"] == USER_AGENT


def test_the_fixed_now_used_by_compare_jobs_is_after_the_fake_sync(clock: list[datetime]):
    assert clock[0] < datetime(2026, 12, 2, 8, 0, 0, tzinfo=timezone.utc)
