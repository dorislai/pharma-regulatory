# data/：法規快照

這個資料夾是法規資料庫的文字版，由每日排程（`.github/workflows/sync-regulations.yml`）自動更新。

**請不要手動編輯這裡的 JSON 檔。** 程式載入時會逐筆核對，被改過的檔案會被整批拒絕。要更新資料，請照專案 README〈法規資料存在哪裡、怎麼保持最新〉一節的方式做。

*English summary at the end of this page.*

## 有哪些檔案

| 檔案 | 內容 |
|------|------|
| `us-21cfr/part-11.json`、`us-21cfr/part-210.json`、`us-21cfr/part-211.json` | 美國 21 CFR，一個 Part 一個檔 |
| `tw-pharmaceutical-affairs-act.json` | 台灣《藥事法》，整部一個檔 |
| `tw-drug-gmp-regulations.json` | 台灣《藥物優良製造準則》，整部一個檔 |
| `status.json` | 每個法源最近一次檢查的時間與結果，以及快照裡目前收了多少資料 |

第一次快照（2026-12-01）共收 368 條：21 CFR 73 條、藥事法 149 條、藥物優良製造準則 146 條。目前的數字請看 `status.json` 的 `stored`。

全部都是政府公開的法規資料，來源是 eCFR 與全國法規資料庫的官方 API。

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
| `scope` | 這個檔收的範圍：21 CFR 是 Part 編號；台灣法規整部一個檔，所以是 `null` |
| `records` | 一條一筆，照條號的數字大小排列（211.67 排在 211.110 前面） |
| `clause_id` | 條號。以 `_` 開頭的是附屬紀錄，見下一節 |
| `versions` | 這一條存過的每個版本，由舊到新。法規改版時這裡會多一筆，舊的不會被改掉 |
| `id` | 資料庫的流水號，代表存入的先後。同一條、同一個版本日期如果存了兩種內容，`id` 大的是後來抓到的 |
| `version_date` | 版本日期。**不一定是修訂日**，見下面的說明 |
| `citation` | 完整的引用寫法 |
| `heading` | 條文標題（21 CFR），或所在的編／章／節（台灣法規） |
| `checksum` | 內容指紋：`sha256(heading + 換行 + 原文)`，UTF-8 編碼。任何人都可以自己重算來驗證 |
| `source_url` | 這段原文是從哪個官方網址抓的 |
| `fetched_at` | 何時抓的（UTC） |
| `content_lines` | 條文原文，逐字照錄，一行一個元素。用換行把各行接起來就是完整原文 |

關於 `version_date`：

- **21 CFR**：是 eCFR 版本紀錄裡該版本的日期。eCFR 的版本紀錄從 2016-12-31 那一期開始，所以很多條文的日期是 2016-11-29 或 2016-12-29——那只代表「有版本紀錄以來內容沒變」，不代表當天有修訂。每一條是不是這種情況，記在它的附屬紀錄 `_meta:` 的 `is_record_baseline`；真正的修訂沿革看 `amendment_history_note`。
- **台灣法規**：是整部法規最近一次修正的日期，不代表每一條都在那天修正。

## 附屬紀錄

`clause_id` 以 `_` 開頭的不是條文，而是工具回傳時會用到的補充資料。它們的 `content_lines` 只有一行。

| `clause_id` | 內容 |
|-------------|------|
| `_part:211` | （21 CFR）這個 Part 的目錄：有哪些條、Part 開頭的法源依據與來源註記。內容是 JSON |
| `_meta:211.67` | （21 CFR）這一條的補充資訊：來源附的修訂沿革註記、所屬 Subpart、是不是版本紀錄的起算版本。內容是 JSON |
| `_history` | （台灣法規）官方的沿革原文 |
| `_effective_note` | （台灣法規）官方的「生效內容」註記，有的法規才有 |

## 寫法是固定的

同樣的資料，寫出來的條文檔逐位元組相同：UTF-8、中文不轉義、縮排兩格、欄位順序固定、檔尾一個換行；條文照條號排、版本照日期排。所以沒有變動的檔案不會出現在提交的差異裡，有變動時差異只會是「多了哪幾筆」。

## 只增不減

- 既有的紀錄不會被修改或刪除。法規改版是多一筆版本；被來源移除的條文，過去的版本仍然留著。
- 匯出時會先確認資料夾裡原有的每一筆紀錄都原封不動還在，否則中止、什麼都不寫。
- 同步時，來源給的內容不對勁（條文突然少很多、內文是空的、大量條文同時變更）就不會寫入，要等人確認；這樣假的「改版」才不會進到這裡。
- 匯入時每一筆都會重新計算 `checksum`，和檔案裡記的不一致就整批拒絕。檔案的寫法和程式會寫出來的樣子不同（例如被重新排版，或紀錄被搬到別的檔案）也會被拒絕。

一個要知道的限制：台灣的官方開放資料只提供「整部法規的現行版」。所以台灣法規改版時，每一條都會多一筆新版本日期的紀錄，連沒有修改的條文也是。實際改了哪幾條，請看那一次的提交訊息與排程的執行摘要。

## status.json 的格式

```json
{
  "format": "pharma-reg-mcp/status/1",
  "sources": {
    "us-21cfr": {
      "last_check": {
        "checked_at": "2026-12-01T02:00:57+00:00",
        "result": "ok",
        "changed_since_previous_check": null,
        "source_last_amended_on": "2026-11-25",
        "detail": "整批同步。Part 11：…"
      },
      "last_successful_check": { "…": "同上的五個欄位" },
      "failing_since": null,
      "unconfirmed_days": 0,
      "last_change_detected": null,
      "stored": {
        "clauses": 73,
        "clause_versions": 73,
        "supporting_records": 76,
        "newest_version_date": "2025-12-18",
        "last_added_at": "2026-12-01T02:00:57+00:00",
        "files": ["us-21cfr/part-11.json", "us-21cfr/part-210.json", "us-21cfr/part-211.json"]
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
| `source_last_amended_on` | 來源自己公告的最後修訂日。21 CFR 的這個日期是整個 Title 21 的，不只收錄的幾個 Part |
| `detail` | 那次檢查的說明或錯誤訊息 |
| `stored.clauses`、`clause_versions` | 快照裡有幾條、共幾個版本（不含附屬紀錄） |
| `stored.supporting_records` | 附屬紀錄有幾筆 |
| `stored.newest_version_date` | 收錄的條文裡最新的版本日期 |
| `stored.last_added_at` | 最近一次收進新紀錄的時間（UTC）。要知道「資料上次真的有變是什麼時候」，看這一欄 |
| `stored.files` | 這個法源的條文檔 |

`status.json` 每個法源最多只保留這四筆檢查，不會無限長大；每一天的檢查結果留在這個檔案的提交紀錄裡。

---

## English summary

This folder is a plain-text snapshot of the regulation database, refreshed by a daily scheduled job. Do not edit the JSON files by hand: every record is verified on load and an altered file is rejected.

- **Clause files** (`us-21cfr/part-*.json`, one per 21 CFR Part; one file per Taiwan regulation) hold every stored clause version with all of its fields: `id`, `version_date`, `citation`, `heading`, `checksum`, `source_url`, `fetched_at`, and the verbatim text as `content_lines` (one element per line; join with a newline to get the full text). `checksum` is `sha256(heading + newline + text)`.
- **Records whose `clause_id` starts with `_`** are supporting data, not clauses: the table of contents of a Part (`_part:`), per-section notes such as the source's amendment note (`_meta:`), and the official history of a Taiwan regulation (`_history`).
- **`status.json`** records, for each source, the latest check, the latest successful check, the check at which the current run of unsuccessful checks began, the latest check that saw the source's own "last amended" date change, and what the snapshot currently holds. All times are UTC. `result` is `ok`, `source_unavailable` (could not be reached) or `suspicious` (reached, but the data failed the pre-storage checks and was not stored); neither is ever recorded as "no change". `failing_since` and `unconfirmed_days` show how long a source has gone unconfirmed.
- **Deterministic output**: the same data always produces byte-identical clause files, so an unchanged file never shows up in a diff.
- **Append-only**: existing records are never modified or removed. An export aborts if any record already in this folder would disappear or change, and an import rejects any record whose text does not match its checksum.
- `version_date` is not necessarily an amendment date. For 21 CFR, eCFR's version record begins with the issue of 2016-12-31, so a 2016 date often just means "unchanged since the record began" (see `is_record_baseline` in the `_meta:` record). For Taiwan regulations it is the date the whole regulation was last amended.

All content is public regulatory text from the official eCFR and Laws & Regulations Database of the Republic of China (Taiwan) APIs.
