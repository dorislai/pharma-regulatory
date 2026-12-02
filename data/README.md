# data/：法規快照

這個資料夾是法規資料庫的文字版，由每日排程（`.github/workflows/sync-regulations.yml`）自動更新。

**請不要手動編輯這裡的 JSON 檔。** 程式載入時會逐筆核對，被改過的檔案會被整批拒絕。要更新資料，請照專案 README〈法規資料存在哪裡、怎麼保持最新〉一節的方式做。

*English summary at the end of this page.*

## 有哪些檔案

| 檔案 | 內容 |
|------|------|
| `us-21cfr/part-<編號>.json`（263 個） | 美國 21 CFR（Title 21: Food and Drugs），一個 Part 一個檔 |
| `us-21cfr/title.json` | 21 CFR 的分章：每個 Part 屬於哪一個 Chapter、哪一個 Subchapter。設定頁面用它把兩百多個 Part 分組 |
| `tw-<法規代號>.json`（16 個） | 台灣的法規，一部一個檔 |
| `index.json` | 索引：每個檔案的指紋與大小、每個法源有哪些範圍可以選、各有幾條。程式先讀它，再只打開用得到的條文檔 |
| `status.json` | 每個法源最近一次檢查的時間與結果，以及快照裡目前收了多少資料 |

### 收錄了什麼（2026-12-02 抓取）

| 法源 | 代號 | 條文數 | 檔案大小 |
|------|------|-------:|---------:|
| 美國 21 CFR，整個 Title 21（263 個 Part） | `us-21cfr` | 8,437 | 31.1 MB |
| 藥事法 | `tw-pharmaceutical-affairs-act` | 149 | 144 KB |
| 藥物優良製造準則 | `tw-drug-gmp-regulations` | 146 | 154 KB |
| 管制藥品管理條例 | `tw-controlled-drugs-act` | 46 | 44 KB |
| 藥害救濟法 | `tw-drug-injury-relief-act` | 28 | 25 KB |
| 藥事法施行細則 | `tw-pharmaceutical-affairs-act-enforcement-rules` | 56 | 44 KB |
| 管制藥品管理條例施行細則 | `tw-controlled-drugs-act-enforcement-rules` | 31 | 37 KB |
| 藥品查驗登記審查準則 | `tw-drug-registration-review-regulations` | 134 | 217 KB |
| 藥品優良臨床試驗作業準則 | `tw-good-clinical-practice-regulations` | 123 | 111 KB |
| 西藥優良運銷準則 | `tw-western-pharmaceuticals-gdp-regulations` | 12 | 9 KB |
| 再生醫療製劑查驗登記及許可審查準則 | `tw-regenerative-products-registration-regulations` | 13 | 13 KB |
| 再生醫療製劑安全監視管理辦法 | `tw-regenerative-products-safety-surveillance-regulations` | 15 | 17 KB |
| 再生醫療製劑供應來源及流向資料保存辦法 | `tw-regenerative-products-traceability-regulations` | 8 | 9 KB |
| 再生醫療製劑組織細胞提供者合適性判定辦法 | `tw-regenerative-products-donor-eligibility-regulations` | 13 | 14 KB |
| 藥物製造業者檢查辦法 | `tw-drug-manufacturer-inspection-regulations` | 19 | 23 KB |
| 藥品生體可用率及生體相等性試驗作業準則 | `tw-bioavailability-bioequivalence-regulations` | 26 | 35 KB |
| 藥害救濟申請及審議委員會審議辦法 | `tw-drug-injury-relief-review-regulations` | 20 | 18 KB |
| **合計** | 17 個法源 | **9,276** | 約 32 MB（280 個條文檔） |

台灣 16 部合計 839 條。目前的數字請看 `status.json` 的 `stored`，或 `index.json`。

第一次快照（2026-12-01）只有三個法源、368 條（21 CFR 的 Part 11、210、211 共 73 條，藥事法 149 條，藥物優良製造準則 146 條）；那五個條文檔在這次擴充之後逐位元組相同，一筆都沒有動。

全部都是政府公開的法規資料，來源是 eCFR 與全國法規資料庫的官方 API。轉載條件見本頁〈資料來源與轉載條件〉。

### 沒有收錄的東西

條文之外，官方資料裡還有幾種東西這份快照**沒有收**。用它比對時，這些內容查不到、也比不到：

**台灣法規的附件（35 個檔案）。** 全國法規資料庫只提供附件的檔案（PDF，少數是 DOC），這份快照只記下附件的名稱與官方下載連結（附屬紀錄 `_attachments`），沒有收內容。

| 法規 | 沒有收錄的附件 |
|------|----------------|
| 管制藥品管理條例 | 1 個：管制藥品分級及品項 |
| 藥品查驗登記審查準則 | 16 個：附件一（藥品製劑包裝限量表）、附件一之一（處方藥仿單格式表）、附件二至附件十一（各類藥品查驗登記應檢附的資料表與技術性資料表）、附件十二（原料藥技術性資料變更應檢附資料表）、附件十二之一、十二之二（成品製程、批量變更）、附件十三（中藥製劑規格及檢驗方法必須記載之項目及內容表） |
| 西藥優良運銷準則 | 10 個：附表一（品質管理基準）、附表二（組織與人事基準）、附表三（作業場所及設備基準）、附表四（文件基準）、附表五（作業程序基準）、附表六（客戶申訴、退回與回收基準）、附表七（委外作業基準）、附表八（自我查核基準）、附表九（運輸基準）、附表十（名詞定義） |
| 再生醫療製劑查驗登記及許可審查準則 | 2 個：附件一（查驗登記應檢附之資料表）、附件二（查驗登記應檢附之技術性資料表） |
| 再生醫療製劑安全監視管理辦法 | 2 個：附件一（安全性定期報告）、附件二（風險評估及管控計畫） |
| 再生醫療製劑組織細胞提供者合適性判定辦法 | 2 個：附表一（提供者篩選及測試應包含之傳染性病原或疾病項目）、附表二（不得判定為合適提供者的情形） |
| 藥品生體可用率及生體相等性試驗作業準則 | 2 個檔案、同一份附件的兩種格式：溶離相似性（f2 值）之計算方式及結果認定 |

**西藥優良運銷準則要特別留意：** 它只有 12 條：第 2 條到第 11 條各只寫一句「應符合附表幾的規定」，另外兩條是訂定依據與施行日。實際的要求全部寫在那 10 個附表裡。附表沒有收錄，所以目前無法就附表的內容比對。

完整的名稱與下載連結在各法規檔案的 `_attachments` 紀錄，以及 `index.json` 的 `attachments`。

**21 CFR 的附錄（5 個）。** 這份快照以「條（section）」為單位，Part 後面的附錄沒有收：

- Part 101：Appendix A（官方標為保留）、Appendix B（Graphic Enhancements Used by the FDA）、Appendix C（Nutrition Facts for Raw Fruits and Vegetables）、Appendix D（Nutrition Facts for Cooked Fish）
- Part 201：Appendix A（Examples of Graphic Enhancements Used by FDA）

**21 CFR 條文裡的圖（138 張，分布在 24 個 Part）。** 圖片（公式、標示範例、圖表）沒有收，條文的文字照收。其中 131 張在條文裡、7 張在上面那些附錄裡。有圖的 Part 與張數：

Part 10（2）、101（28）、107（2）、109（1）、113（8）、155（1）、172（1）、175（5）、177（15）、178（2）、179（1）、201（18）、343（1）、352（1）、573（3）、800（15）、801（14）、862（1）、866（4）、1000（1）、1020（4）、1040（8）、1230（1）、1271（1）。

是哪幾條有圖，記在每個 Part 的 `_part:` 紀錄（`images_not_included`）與 `index.json`。

### 沒有內文的條文（78 條）

21 CFR 有些條文官方就是沒有內文，這份快照照官方的樣子收錄，不補、不刪：

- **35 條官方標為保留**（標題是 `[Reserved]`）。
- **43 條只有標題**。其中 42 條的內文在它底下編號更細的條文裡（例如 `§ 520.90` 只有標題，內容在 `§ 520.90a`、`§ 520.90b`、`§ 520.90c`）；另外 1 條（`§ 520.620`）官方資料裡就只有標題。

它們分布在這些 Part（括號內是條數）：Part 2（1）、112（1）、201（1）、250（2）、314（1）、317（1）、343（3）、369（1）、510（1）、520（32）、522（5）、524（7）、529（1）、600（1）、610（2）、720（1）、808（2）、812（1）、820（3）、822（1）、880（1）、886（1）、900（2）、1002（1）、1301（2）、1303（1）、1305（1）、1306（1）。Part 11、210、211 裡沒有這種條文。

比對時，這些條文不會送給 AI 判定：程式直接標成「不適用（官方保留／沒有內文）」，報告裡看得到是程式標的。

## 條文檔的格式

```json
{
  "format": "pharma-reg-mcp/clauses/1",
  "source_id": "us-21cfr",
  "scope": "211",
  "records": [
    {
      "clause_id": "211.67",
      "versions": [
        {
          "id": 61,
          "version_date": "2016-11-29",
          "citation": "21 CFR 211.67",
          "heading": "§ 211.67 Equipment cleaning and maintenance.",
          "checksum": "sha256:16dcb58fb5723fb1cd3faa081a99c4e90ff888d4b0e1e37a27295cc3b6943366",
          "source_url": "https://www.ecfr.gov/api/versioner/v1/full/2026-11-27/title-21.xml?part=211",
          "fetched_at": "2026-12-01T02:00:57+00:00",
          "content_lines": [
            "(a) Equipment and utensils shall be cleaned, maintained, and, …",
            "…",
            "[43 FR 45077, Sept. 29, 1978, as amended at 73 FR 51931, Sept. 8, 2008]"
          ]
        }
      ]
    }
  ]
}
```

（上面的 `content_lines` 為了版面省略了中間幾行；實際檔案裡是完整的原文。）

| 欄位 | 意思 |
|------|------|
| `format` | 格式版本。程式只讀它認得的版本 |
| `source_id` | 法源代號（和 MCP 工具用的一樣） |
| `scope` | 這個檔收的範圍：21 CFR 是 Part 編號；台灣法規整部一個檔，所以是 `null`（`us-21cfr/title.json` 也是 `null`） |
| `records` | 一條一筆，照條號的數字大小排列（211.67 排在 211.110 前面） |
| `clause_id` | 條號。以 `_` 開頭的是附屬紀錄，見下一節 |
| `versions` | 這一條存過的每個版本，由舊到新。法規改版時這裡會多一筆，舊的不會被改掉 |
| `id` | 資料庫的流水號，代表存入的先後。同一條、同一個版本日期如果存了兩種內容，`id` 大的是後來抓到的 |
| `version_date` | 版本日期。**不一定是修訂日**，見下面的說明 |
| `citation` | 完整的引用寫法 |
| `heading` | 條文標題（21 CFR），或所在的編／章／節（台灣法規） |
| `checksum` | 內容指紋：`sha256(heading + 換行 + 原文)`，UTF-8 編碼。任何人都可以自己重算來驗證 |
| `source_url` | 這段原文是從哪個官方網址抓的。21 CFR 的網址帶著抓取當時 eCFR 的資料日期；整個 Title 一起下載的，網址就是整個 Title 的那一個 |
| `fetched_at` | 何時抓的（UTC） |
| `content_lines` | 條文原文，逐字照錄，一行一個元素。用換行把各行接起來就是完整原文 |

關於 `version_date`：

- **21 CFR**：是 eCFR 版本紀錄裡該版本的日期。eCFR 的版本紀錄從 2016-12-31 那一期開始，所以很多條文的日期是 2016-11-29 或 2016-12-29——那只代表「有版本紀錄以來內容沒變」，不代表當天有修訂。每一條是不是這種情況，記在它的附屬紀錄 `_meta:` 的 `is_record_baseline`；真正的修訂沿革看 `amendment_history_note`。
- **台灣法規**：是整部法規最近一次修正的日期，不代表每一條都在那天修正。

## 附屬紀錄

`clause_id` 以 `_` 開頭的不是條文，而是工具回傳時會用到的補充資料。除了 `_history`、`_attachments`、`_title:structure` 之外，它們的 `content_lines` 只有一行。

| `clause_id` | 內容 |
|-------------|------|
| `_part:211` | （21 CFR）這個 Part 的目錄：有哪些條、Part 開頭的法源依據與來源註記。這個 Part 有附錄或圖沒有收錄時，另外記在 `appendices_not_included`、`images_not_included`。內容是 JSON |
| `_meta:211.67` | （21 CFR）這一條的補充資訊：來源附的修訂沿革註記、所屬 Subpart、是不是版本紀錄的起算版本。內容是 JSON |
| `_history` | （台灣法規）官方的沿革原文 |
| `_effective_note` | （台灣法規）官方的「生效內容」註記，有的法規才有 |
| `_attachments` | （台灣法規）官方附件的清單，有附件的法規才有。一行一個附件：名稱、一個 Tab、官方下載連結。**只有清單，沒有附件的內容** |
| `_title:structure` | （21 CFR，放在 `us-21cfr/title.json`）整個 Title 的分章，一行一個 Part 的 JSON：Part 編號與名稱、所屬的 Chapter 與 Subchapter、這個 Part 目前有沒有條文 |

## 寫法是固定的

同樣的資料，寫出來的條文檔逐位元組相同：UTF-8、中文不轉義、縮排兩格、欄位順序固定、檔尾一個換行；條文照條號排、版本照日期排。所以沒有變動的檔案不會出現在提交的差異裡，有變動時差異只會是「多了哪幾筆」。

## 只增不減

- 既有的紀錄不會被修改或刪除。法規改版是多一筆版本；被來源移除的條文，過去的版本仍然留著。
- 匯出時會先確認資料夾裡原有的每一筆紀錄都原封不動還在，否則中止、什麼都不寫。
- 同步時，來源給的內容不對勁就不會寫入，要等人確認；這樣假的「改版」才不會進到這裡。「不對勁」指的是官方的版本紀錄解釋不了的異常：條文突然少很多、原本有內文的條文變成空的、大量條文同時不一樣、整個 Title 抓回來是空的或少了一大半。官方版本紀錄明講的修訂與移除（例如某個 Part 被改成保留）照實收錄，不會擋。
- 匯入時每一筆都會重新計算 `checksum`，和檔案裡記的不一致就整批拒絕。檔案的寫法和程式會寫出來的樣子不同（例如被重新排版，或紀錄被搬到別的檔案）也會被拒絕。

一個要知道的限制：台灣的官方開放資料只提供「整部法規的現行版」。所以台灣法規改版時，每一條都會多一筆新版本日期的紀錄，連沒有修改的條文也是。實際改了哪幾條，請看那一次的提交訊息與排程的執行摘要。

## status.json 的格式

```json
{
  "format": "pharma-reg-mcp/status/1",
  "sources": {
    "us-21cfr": {
      "last_check": {
        "checked_at": "2026-12-02T06:49:01+00:00",
        "result": "ok",
        "changed_since_previous_check": false,
        "source_last_amended_on": "2026-11-30",
        "detail": "整批同步。整個 Title 21：263 個 Part、8,437 條現行條文（eCFR 資料更新至 2026-11-30）；條文都和資料庫一致，沒有變更"
      },
      "last_successful_check": { "…": "同上的五個欄位" },
      "failing_since": null,
      "unconfirmed_days": 0,
      "last_change_detected": null,
      "stored": {
        "clauses": 8437,
        "clause_versions": 8437,
        "supporting_records": 8701,
        "newest_version_date": "2026-11-30",
        "last_added_at": "2026-12-02T06:38:28+00:00",
        "files": ["us-21cfr/part-1.json", "us-21cfr/part-10.json", "…（共 264 個）"]
      }
    }
  }
}
```

| 欄位 | 意思 |
|------|------|
| `last_check` | 最近一次檢查 |
| `last_successful_check` | 最近一次成功的檢查（沒有成功過就是 `null`） |
| `failing_since` | 目前這一輪「沒有成功確認」是從哪一次檢查開始的（最近一次成功之後的第一筆不成功的檢查）；最近一次成功時是 `null` |
| `unconfirmed_days` | 已經連續幾天沒有成功確認：從 `failing_since` 到 `last_check`，頭尾都算，以 UTC 日期計。最近一次成功就是 0。到 3 天，每日排程會開 Issue 通知 |
| `last_change_detected` | 最近一次發現「來源公告的最後修訂日」和前一次不同的檢查（沒有就是 `null`） |
| `checked_at` | 檢查的時間（UTC） |
| `result` | `ok`：連上來源並確認過。`source_unavailable`：連不上（或只連上一部分），無法確認是否最新。`suspicious`：連上了，但這次抓到的資料沒有通過入庫前的檢查，沒有收錄，需要人工確認（原因寫在 `detail`，以「可疑，需要人工確認」開頭） |
| `changed_since_previous_check` | 來源公告的最後修訂日和前一次成功檢查時相比有沒有變。`null` 表示無從比較（第一次檢查，或這次沒連上）——**不是「沒有變」** |
| `source_last_amended_on` | 來源自己公告的最後修訂日。21 CFR 的這個日期是整個 Title 21 的 |
| `detail` | 那次檢查的說明或錯誤訊息。21 CFR 是一句摘要：幾個 Part、幾條、幾個 Part 有變動（最多點名 12 個，其餘只寫總數），不會一個 Part 寫一句 |
| `stored.clauses`、`clause_versions` | 快照裡有幾條、共幾個版本（不含附屬紀錄；官方保留與只有標題的條文也算在內） |
| `stored.supporting_records` | 附屬紀錄有幾筆 |
| `stored.newest_version_date` | 收錄的條文裡最新的版本日期 |
| `stored.last_added_at` | 最近一次收進新紀錄的時間（UTC）。要知道「資料上次真的有變是什麼時候」，看這一欄 |
| `stored.files` | 這個法源的條文檔 |

`status.json` 每個法源最多只保留這四筆檢查，不會無限長大；每一天的檢查結果留在這個檔案的提交紀錄裡。

## index.json 的格式

快照有兩百多個檔案、約 32 MB。為了不必每次都把全部讀進來，匯出時會另外寫一份索引。程式先讀索引，再只打開這次用得到的條文檔，並拿索引裡的指紋核對那個檔案。

```json
{
  "format": "pharma-reg-mcp/index/1",
  "fingerprint": "sha256:…",
  "files": {
    "us-21cfr/part-211.json": {
      "sha256": "sha256:…", "bytes": 162626, "source_id": "us-21cfr", "clauses": 60, "records": 121
    }
  },
  "sources": {
    "us-21cfr": {
      "clauses": 8437,
      "version_date": null,
      "options": [
        {
          "scope": "211",
          "label": "Part 211：CURRENT GOOD MANUFACTURING PRACTICE FOR FINISHED PHARMACEUTICALS",
          "clauses": 60,
          "without_text": 0,
          "group": "SUBCHAPTER C—DRUGS: GENERAL",
          "file": "us-21cfr/part-211.json",
          "appendices_not_included": [],
          "images_not_included": {}
        }
      ],
      "attachments": []
    }
  }
}
```

（上面的數字是示意；實際的值請看檔案。）

| 欄位 | 意思 |
|------|------|
| `fingerprint` | 整份快照的指紋：由每個條文檔的路徑與內容算出來。比對報告會記下它，之後可以確認報告用的是哪一份資料 |
| `files` | 每個條文檔的指紋（`sha256`）、大小、屬於哪個法源、有幾條、共幾筆紀錄 |
| `sources.<代號>.clauses` | 這個法源現行有幾條 |
| `sources.<代號>.version_date` | （台灣法規）整部法規的版本日期；21 CFR 每條各有日期，所以是 `null` |
| `options` | 可以勾選的比對範圍：21 CFR 一個 Part 一個；台灣法規一章一個（沒有分章的法規沒有） |
| `options[].clauses`、`without_text` | 這個範圍有幾條；其中幾條沒有內文（官方保留或只有標題） |
| `options[].group` | （21 CFR）所屬的 Subchapter；Chapter II、III 沒有 Subchapter，就用 Chapter 的名稱 |
| `options[].file` | 這個範圍的條文在哪個檔 |
| `appendices_not_included`、`images_not_included` | 這個範圍裡沒有收錄的附錄名稱；哪幾條有圖沒有收、各幾張 |
| `attachments` | （台灣法規）沒有收錄的附件：名稱與官方下載連結 |

索引和條文檔對不起來（檔案被改過、少了、多了）時，程式會拒絕使用這份快照並說明是哪個檔案。資料夾裡沒有 `index.json`（舊的快照）也能用，只是會退回「全部讀進來」的做法。

## 資料來源與轉載條件

這個資料夾裡的條文都是政府公開的法規原文，由程式從官方 API 逐字抓取，沒有改寫。兩個來源的使用條件不同：

| 來源 | 內容 | 使用條件 |
|------|------|----------|
| 美國 eCFR（`ecfr.gov`，由美國政府出版局 GPO 與聯邦公報辦公室 OFR 維護） | 21 CFR，Title 21 的全部 Part | 美國聯邦政府的著作屬於公有領域，可以自由轉載。eCFR 是持續更新的線上版本，不是 CFR 的法定正式版 |
| 中華民國全國法規資料庫（`law.moj.gov.tw`，法務部維護） | 台灣的 16 部法規 | 依「政府資料開放授權條款－第 1 版」提供，可以轉載、改作，但**要註明出處**。資料庫的內容如果和各主管機關公布的不同，以主管機關公布的為準 |

轉載這個資料夾的內容時，請保留每筆紀錄的 `source_url` 與 `fetched_at`（它們就是出處），並註明台灣法規的資料來源是全國法規資料庫。

這份快照不是法規的正式版本：它是某個時間點從官方來源抓下來的副本，每筆紀錄都記著是何時、從哪個網址抓的。要引用於正式文件時，請以官方公布的版本為準。

---

## English summary

This folder is a plain-text snapshot of the regulation database, refreshed by a daily scheduled job. Do not edit the JSON files by hand: every record is verified on load and an altered file is rejected.

**What it holds (fetched 2026-12-02):** 17 sources, 9,276 clauses, 280 clause files, about 32 MB.

- **US 21 CFR, the whole of Title 21**: 263 Parts, 8,437 sections, one file per Part (`us-21cfr/part-*.json`), plus `us-21cfr/title.json` with the Chapter and Subchapter of every Part.
- **16 Taiwan regulations** (839 articles), one file each (`tw-*.json`), in Chinese: the Pharmaceutical Affairs Act (藥事法) and its enforcement rules, the Controlled Drugs Act (管制藥品管理條例) and its enforcement rules, the Drug Injury Relief Act (藥害救濟法), and regulations on GMP, drug registration, good clinical practice, good distribution practice, regenerative medicinal products (four), manufacturer inspections, bioavailability and bioequivalence, and drug injury relief review. The official Chinese titles are in the table above; the English here only describes them.

**What it does not hold:**

- **Attachments to Taiwan regulations (35 files, PDF or DOC).** Only their names and official links are recorded (`_attachments`). The good distribution practice regulation for western pharmaceuticals (西藥優良運銷準則) has 12 articles, ten of which only say "shall comply with table N" (the other two give the legal basis and the effective date); the actual requirements are in the 10 attached tables and cannot be compared yet.
- **Appendices to 21 CFR Parts (5)**: Appendices A to D to Part 101 and Appendix A to Part 201.
- **Images inside 21 CFR sections (138, in 24 Parts).** The text is kept.
- 78 sections of 21 CFR have no text in the official data (35 marked `[Reserved]`, 43 with a heading only). They are stored as they are; a comparison marks them "not applicable" by rule, without asking the model.

**Files:**

- **Clause files** hold every stored clause version with all of its fields: `id`, `version_date`, `citation`, `heading`, `checksum`, `source_url`, `fetched_at`, and the verbatim text as `content_lines` (one element per line; join with a newline to get the full text). `checksum` is `sha256(heading + newline + text)`.
- **Records whose `clause_id` starts with `_`** are supporting data, not clauses: the table of contents of a Part (`_part:`), per-section notes such as the source's amendment note (`_meta:`), the official history of a Taiwan regulation (`_history`), the list of its attachments (`_attachments`), and the structure of Title 21 (`_title:structure`).
- **`index.json`** lists every clause file with its fingerprint and size, and every selectable scope with its clause count. Programs read it first and then open only the clause files a comparison needs.
- **`status.json`** records, for each source, the latest check, the latest successful check, the check at which the current run of unsuccessful checks began, the latest check that saw the source's own "last amended" date change, and what the snapshot currently holds. All times are UTC. `result` is `ok`, `source_unavailable` (could not be reached) or `suspicious` (reached, but the data failed the pre-storage checks and was not stored); neither is ever recorded as "no change". `failing_since` and `unconfirmed_days` show how long a source has gone unconfirmed.

**Rules:**

- **Deterministic output**: the same data always produces byte-identical clause files, so an unchanged file never shows up in a diff.
- **Append-only**: existing records are never modified or removed. An export aborts if any record already in this folder would disappear or change, and an import rejects any record whose text does not match its checksum.
- `version_date` is not necessarily an amendment date. For 21 CFR, eCFR's version record begins with the issue of 2016-12-31, so a 2016 date often just means "unchanged since the record began" (see `is_record_baseline` in the `_meta:` record). For Taiwan regulations it is the date the whole regulation was last amended.

**Sources and reuse:**

- **21 CFR** comes from the official eCFR API (`ecfr.gov`). Works of the US federal government are in the public domain. eCFR is a continuously updated online version, not the official legal edition of the CFR.
- **Taiwan regulations** come from the official API of the Laws & Regulations Database of the Republic of China (Taiwan) (`law.moj.gov.tw`), provided under the Open Government Data License, version 1.0: reuse is allowed with attribution. Where the database differs from what the competent authority has published, the authority's publication prevails.

When reusing this data, keep each record's `source_url` and `fetched_at`, and credit the Laws & Regulations Database for the Taiwan regulations. This snapshot is a dated copy, not an official edition.
