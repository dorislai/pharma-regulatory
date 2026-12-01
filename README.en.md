[繁體中文](README.md) | English

# pharma-regulatory: a regulation lookup MCP server

Lets an AI assistant look up pharmaceutical regulations that are **official, current and cited** — instead of answering from memory.

<sub>v0.2 prototype · Python 3.10+ · MCP (Model Context Protocol)</sub>

![Design thinking: seven questions asked while designing an agent that compares documents against regulations, each paired with a design decision](docs/design-thinking.png)

*The diagram is in Traditional Chinese. In short, it walks through seven questions behind the design of an agent that compares documents against regulations, each answered with a decision:*

1. *Where do users actually get stuck? Regulations change without notice, manual comparison is slow and easy to get wrong, and asking an AI directly can return outdated or non-existent clauses. So the deliverable is a traceable list of gaps with suggested fixes — trust matters more than speed.*
2. *What goes to the system and what stays with people? Code fetches regulations, manages versions and verifies citations. People confirm the comparison scope and sign off the report. No confirmed scope, no comparison.*
3. *Why MCP? Telling an AI in a prompt to "wait for confirmation" is not reliable. Build the regulation library once so any assistant can plug in, and put the gates in code where the AI cannot skip them.*
4. *How do we know we are comparing against the latest regulation? Check every source daily, lock the version before comparing, and keep every version from 2025 onward so results are reproducible.*
5. *What if the AI makes up a clause? Every finding carries the clause number, version and original text, and code checks the quote word for word.*
6. *If the document does not mention something, is that a violation? Not automatically. There are five verdict types, and "not mentioned" is flagged separately for a person to check.*
7. *Do these assumptions hold? The official APIs were tested, licensing was checked, and the flow was reviewed from several roles. Next step: a minimal prototype validated with real data — this repository.*

*The strip at the bottom shows the resulting flow, summed up as: **AI proposes, code gates, people decide.***

---

## Why this exists

Before a pharmaceutical document goes out, someone has to confirm it meets the latest regulations in every relevant country. Three things make that hard:

1. **Regulations change without a schedule.** It is difficult to be sure the copy you have is the current one.
2. **Comparing clause by clause by hand is slow and easy to get wrong.** One document often has to be checked against several countries' rules.
3. **Asking an AI directly can return clauses that are outdated or do not exist.** A model's memory stops at its training date, and it can make a clause number sound entirely plausible.

The full answer is an AI agent that compares documents against regulations (see the diagram above and the system design below). **The current version (v0.2) covers these parts of the bottom layer:**

- **Real**: clause text is fetched from official APIs by fixed code, not recalled by a model.
- **Versioned**: regulations are pulled into a local database in bulk, and every clause is stored with its version. The database is append-only. US regulations can be looked up as of any date.
- **Cited**: every result carries the clause number, version date, source URL and retrieval time.
- **Scoped without guessing**: given the authority a document is headed for, the tool returns that authority's regulations, and the comparison scope is chosen from a **complete table of contents** rather than by keyword luck.
- **Quotes can be checked**: any clause quoted in a report can be verified word for word against the official text, by code.

Reading the document and judging it is done by the AI assistant, following a fixed [comparison procedure](docs/comparison-procedure.md), and then confirmed by a person. The code in this project does no interpretation and calls no language model.

---

## What it does

Once connected, Claude gains eight tools:

| Tool | What it does | Ask Claude something like |
|------|--------------|---------------------------|
| `list_sources` | Lists the registered regulations and the authority behind each; can filter by authority to answer "which regulations belong to this authority?" | "This document is going to the FDA. Which regulations should it be compared against?" |
| `sync_source` | Pulls regulations into the local database in bulk, records the version of every clause, and reports which clauses were added or changed | "Bring the regulation library up to date and tell me which clauses changed." |
| `list_clauses` | Lists the complete table of contents for a scope: clause number, heading, version date | "List every section of 21 CFR Part 211." |
| `check_updates` | Asks the official source, live, which clauses of a regulation have changed since a given date | "Which sections of 21 CFR Part 211 have changed since the start of 2025?" |
| `get_clause` | Returns the original text of one clause, optionally as of a past date | "What did 21 CFR 211.52 say on 1 April 2025, and how is it different now?" |
| `search_clauses` | Finds clauses that may be relevant to a keyword | "Which articles of Taiwan's drug GMP regulations mention validation?" |
| `verify_quote` | Checks, in code, whether a quote appears word for word in the official text | "Check whether this sentence is the actual text of 21 CFR 211.22." |
| `get_comparison_procedure` | Returns the document-comparison procedure for Claude to follow step by step | "Compare this SOP following the comparison procedure." |

The procedure is also offered as an MCP prompt: in Claude Code, type `/mcp__pharma-reg__compare_document`.

<details>
<summary>Parameters and result statuses</summary>

**Parameters**

| Tool | Parameter | Notes |
|------|-----------|-------|
| `list_sources` | `authority` (optional) | Only sources for this authority or jurisdiction, such as `FDA`, `TFDA`, `US`, `TW` |
| `sync_source` | `source_id` (optional) | Sync one source only; omit to sync all |
| | `scope` (optional) | For 21 CFR, a Part number such as `314` to sync just that Part |
| `list_clauses` | `source_id` | One of `us-21cfr`, `tw-pharmaceutical-affairs-act`, `tw-drug-gmp-regulations` |
| | `scope` (optional) | For 21 CFR, a Part number such as `211`; omit to list the default Parts |
| `check_updates` | `source_id`, `since` | Source id; start date `YYYY-MM-DD` |
| | `scope`, `max_items` (optional) | For 21 CFR, a Part number; maximum changes to list, default 50 |
| `get_clause` | `source_id`, `clause_id` | 21 CFR: a section such as `211.22`. Taiwan laws: an article number such as `57` or `6-1` |
| | `as_of` (optional) | `YYYY-MM-DD`; returns the version in force on that date. Omit for the latest |
| `search_clauses` | `query` | Keywords. English for 21 CFR; Chinese for Taiwan laws, separated by spaces |
| | `source_id` (optional) | Search one source only; omit to search all |
| | `scope` (optional) | For 21 CFR: a Part number searches that Part; `title` searches all of Title 21; omit to search the default Parts |
| | `limit` (optional) | Maximum results per source, default 10 |
| `verify_quote` | `source_id`, `clause_id`, `quote` | The quote to check. Mark omissions with an ellipsis (…); each piece is checked separately |
| | `as_of` (optional) | Check against the version in force on this date |

**The `status` field**

| status | Meaning | Clause text included? |
|--------|---------|-----------------------|
| `ok` | Confirmed with the source; safe to use | Yes |
| `not_found` | The source says there is no such clause (or no version for that date) | **No** |
| `unverified` | Source unreachable; the text is an older local copy that could not be confirmed as current | Yes, with a warning |
| `outdated` | The source has a newer version whose text is not yet obtainable; the text is the older one | Yes, with a warning |
| `source_unavailable` | Source unreachable and nothing stored locally | **No** |
| `invalid_input` | A parameter is malformed, such as a bad date | No |
| `partial` | Part succeeded and part failed (searching several sources, or syncing several scopes) | Depends |

`search_clauses` results also carry `search_mode`: `local_database` means keywords were matched in the local database, and `ecfr_search_api` means the eCFR's online search was used.

</details>

---

## Real examples

These are actual results returned over MCP on 2026-11-24, unedited. Human-readable messages inside results (`note`, `warnings`, `message`) are in Traditional Chinese in v0.1; field names and values are language-neutral.

### Example 1 — the current text of a clause

`get_clause(source_id="us-21cfr", clause_id="211.52")`

```json
{
  "status": "ok",
  "source_id": "us-21cfr",
  "clause_id": "211.52",
  "citation": "21 CFR 211.52",
  "heading": "§ 211.52 Washing and toilet facilities.",
  "text": "Adequate washing facilities shall be provided, including hot and cold water, soap or detergent, air driers or single-service towels, and clean toilet facilities easily accesible to working areas.",
  "text_is_verbatim": true,
  "text_note": "text 是 eCFR 原文逐字照錄，包含來源自己的拼字、標點與大小寫。看起來像錯字的地方也是來源的原樣，請不要更正，也不要因此懷疑工具抓錯。最後一行若是方括號的 Federal Register 引註，那是來源附的修訂沿革註記（與 amendment_history_note 相同），不是條文的要求。",
  "provenance": {
    "version_date": "2025-05-27",
    "version_date_note": "version_date（2025-05-27）是 eCFR 版本紀錄裡這個版本的日期。eCFR 記錄這一條在這一天有異動，並於 2025-05-27 發布這一版，取代了先前的版本。",
    "version_is_record_baseline": false,
    "version_record_starts_on": "2016-12-31",
    "amendment_history_note": null,
    "amendment_history_explanation": "eCFR 沒有在這一條附修訂沿革註記。這不代表這一條從未修訂；所屬 Part 開頭的來源註記（Source）可能適用於這一條。",
    "as_of": "2026-11-20",
    "source_url": "https://www.ecfr.gov/api/versioner/v1/full/2026-11-20/title-21.xml?part=211&section=211.52",
    "web_url": "https://www.ecfr.gov/on/2026-11-20/title-21/section-211.52",
    "retrieved_at": "2026-11-24T17:02:30+08:00",
    "checksum": "sha256:bf2ea8eb9cf542d1180bab219ca4d165256fb91b56982213438277e430953022"
  },
  "freshness": {
    "confirmed": true,
    "checked_at": "2026-11-24T17:02:30+08:00",
    "note": "已向 eCFR 確認，這是 2026-11-20 當時有效的版本（eCFR 資料更新至 2026-11-20）。"
  },
  "warnings": []
}
```

| Field | Meaning |
|-------|---------|
| `text` | The clause, verbatim, including the source's own spelling and punctuation |
| `text_is_verbatim`, `text_note` | States outright that `text` reproduces the source: anything that looks like a typo is the source's own, so do not correct it and do not take it as a tool error |
| `provenance.version_date` | The date of this version in the version record. **It is not necessarily the date the clause was amended** — see the next field |
| `provenance.version_date_note` | A plain-language explanation of what this version date means, worked out from the source's version record |
| `provenance.version_is_record_baseline` | Whether this is the "baseline" version the eCFR version record starts with. If so, the date only means the text has not changed since |
| `provenance.version_record_starts_on` | The issue the eCFR version record starts from (checked against the source, not hard-coded) |
| `provenance.amendment_history_note` | The amendment history note the source attaches to the end of the clause, verbatim. Null when the source gives none, with the reason in `amendment_history_explanation` |
| `provenance.as_of` | The date whose in-force version was requested |
| `provenance.source_url` | The exact URL the code fetched, so anyone can re-fetch and verify |
| `provenance.web_url` | The official page a person can open to check |
| `provenance.retrieved_at` | When this text was fetched |
| `provenance.checksum` | A content fingerprint: change one character and it changes |
| `freshness` | Whether the source confirmed this is current (the note above reads: "Confirmed with eCFR; this is the version in force on 2026-11-20") |

In this example `version_date_note` reads: "version_date (2025-05-27) is the date of this version in the eCFR version record. The eCFR records a change to this section on that day and issued this version on 2025-05-27, replacing the earlier one." `amendment_history_explanation` reads: "The eCFR attaches no amendment history note to this section. That does not mean it was never amended; the Source note at the start of its Part may apply."

### Example 2 — looking up an older version with `as_of`

The same clause with `as_of="2025-04-01"` (showing `text` and `provenance` only; the other fields have the same shape as Example 1):

```json
{
  "text": "Adequate washing facilities shall be provided, including hot and cold water, soap or detergent, air driers or single-service towels, and clean toilet facilities easily accessible to working areas.",
  "provenance": {
    "version_date": "2016-11-29",
    "version_date_note": "version_date（2016-11-29）是 eCFR 版本紀錄裡這個版本的日期。eCFR 的版本紀錄從 2016-12-31 發布的那一期開始，這一版就是當時的內容，到查詢基準日（2025-04-01）為止沒有變過。所以這個日期只代表「eCFR 有版本紀錄以來內容沒變」，不代表這一條是在 2016-11-29 修訂的；更早的修訂沿革請看 amendment_history_note。",
    "version_is_record_baseline": true,
    "version_record_starts_on": "2016-12-31",
    "amendment_history_note": null,
    "amendment_history_explanation": "eCFR 沒有在這一條附修訂沿革註記。這不代表這一條從未修訂；所屬 Part 開頭的來源註記（Source）可能適用於這一條。",
    "as_of": "2025-04-01",
    "source_url": "https://www.ecfr.gov/api/versioner/v1/full/2025-04-01/title-21.xml?part=211&section=211.52",
    "web_url": "https://www.ecfr.gov/on/2025-04-01/title-21/section-211.52",
    "retrieved_at": "2026-11-24T17:02:31+08:00",
    "checksum": "sha256:4c56cf333802f22e73cbb7697ae1ca08e08a91a0b296455959b9c083d45821ba"
  }
}
```

The two versions differ by a single letter: the text in force on 2025-04-01 says `accessible`, and the current text (which the eCFR records as changed on 2025-05-27) says `accesible`. The code reproduces the source exactly and does not "fix" spelling.

**Note that the older version's `version_date` is 2016-11-29, but that does not mean the section was amended in 2016.** `version_date_note` says so directly; translated: "The eCFR version record starts with the issue published on 2016-12-31. This version is what the section said then, and it had not changed up to the requested date (2025-04-01). So this date only means the text has been the same for as long as the eCFR has kept versions; it does not mean the section was amended on 2016-11-29." A section's real amendment history is in `amendment_history_note`. For 21 CFR 211.67, for instance, the tool returns `[43 FR 45077, Sept. 29, 1978, as amended at 73 FR 51931, Sept. 8, 2008]` — last amended in 2008. The eCFR attaches no such note to 211.52, so the field is null here.

### Example 3 — a Taiwan law, with its effective-date note

`get_clause(source_id="tw-pharmaceutical-affairs-act", clause_id="6-1")`

```json
{
  "status": "ok",
  "source_id": "tw-pharmaceutical-affairs-act",
  "clause_id": "6-1",
  "citation": "藥事法 第 6-1 條",
  "heading": "第 一 章 總則",
  "text": "經中央衛生主管機關公告類別之藥品，其販賣業者或製造業者，應依其產業模式建立藥品來源及流向之追溯或追蹤系統。\n中央衛生主管機關應建立前項追溯或追蹤申報系統；前項業者應以電子方式申報之，其電子申報方式，由中央衛生主管機關定之。\n前項追溯或追蹤系統之建立、應記錄之事項、查核及其他應遵行事項之辦法，由中央衛生主管機關定之。",
  "text_is_verbatim": true,
  "text_note": "text 是全國法規資料庫原文逐字照錄，包含來源自己的用字與標點，請不要更正，也不要因此懷疑工具抓錯。",
  "provenance": {
    "version_date": "2026-03-04",
    "version_date_note": "version_date（2026-03-04）是這部法規最近一次修正的日期（官方資料的「法規異動日期」）。它是整部法規的版本日期，不代表這一條在那一天有修正。",
    "amendment_history_note": null,
    "amendment_history_explanation": "全國法規資料庫的開放資料沒有逐條的修訂沿革；整部法規最近一次修了哪些條，請用 check_updates 看官方沿革原文（amendment_note）。",
    "as_of": "2026-11-24",
    "source_url": "https://law.moj.gov.tw/api/Ch/Law/JSON",
    "web_url": "https://law.moj.gov.tw/LawClass/LawSingle.aspx?pcode=L0030001&flno=6-1",
    "retrieved_at": "2026-11-24T17:02:36+08:00",
    "checksum": "sha256:e652a7626651f32d23ea5a2eb1c34bba86b92b1b4aae5687de3c79508228af8d"
  },
  "freshness": {
    "confirmed": true,
    "checked_at": "2026-11-24T17:02:36+08:00",
    "note": "已向全國法規資料庫確認：官網修正日期 2026-03-04，這是目前適用的版本（版本日期 2026-03-04）。"
  },
  "warnings": [
    "這部法規有「生效內容」註記（見 law_effective_note）：部分條文的施行日期另定，引用前請確認這一條是否已經生效。"
  ],
  "law_effective_note": "一百十五年三月四日修正公布之第 27-2、27-3、96-1 條條文，依第 106 條規定：施行日期由行政院定之。"
}
```

This is Article 6-1 of Taiwan's Pharmaceutical Affairs Act. `law_effective_note` is a note taken verbatim from the official data: some articles amended on 4 March 2026 have been promulgated but are not yet in force. The warning tells the reader to confirm an article is effective before citing it. Details like this are passed through rather than dropped.

### Example 4 — verifying a quote: a "corrected" spelling is rejected

`verify_quote(source_id="us-21cfr", clause_id="211.52", quote="clean toilet facilities easily accessible to working areas")`

```json
{
  "status": "ok",
  "verified": false,
  "source_id": "us-21cfr",
  "clause_id": "211.52",
  "citation": "21 CFR 211.52",
  "fragments": [
    {
      "text": "clean toilet facilities easily accessible to working areas",
      "found": false,
      "matched_prefix": "clean toilet facilities easily acces",
      "problem": "前 36 個字元與原文一致，從「sible to working areas」開始對不上。"
    }
  ],
  "comparison": "逐字比對、區分大小寫；只把連續的空白（含換行）視為一個空白。引述最外層的引號會去掉；引述中的刪節號（… 或 ...）視為分段，每一段都必須依序出現在原文裡。",
  "clause_status": "ok",
  "provenance": {
    "version_date": "2025-05-27",
    "as_of": "2026-11-20",
    "source_url": "https://www.ecfr.gov/api/versioner/v1/full/2026-11-20/title-21.xml?part=211",
    "web_url": "https://www.ecfr.gov/on/2026-11-20/title-21/section-211.52",
    "retrieved_at": "2026-11-24T17:25:36+08:00",
    "checksum": "sha256:bf2ea8eb9cf542d1180bab219ca4d165256fb91b56982213438277e430953022"
  },
  "warnings": [],
  "message": "核對不通過：引述和 21 CFR 211.52 的官方原文不一致，請不要採用這段引述。請改用 get_clause 回傳的 text 重新引述。"
}
```

This quote "corrects" `accesible` to the proper spelling `accessible`, and verification fails. `fragments` reports that the first 36 characters match and that the quote diverges from `sible to working areas` — because the official text really does say `accesible`. Check it again with the source's spelling and `verified` is `true`. The check is a fixed word-for-word comparison in code: runs of whitespace count as one space, and nothing else is relaxed. (`message` reads: "Verification failed: the quote does not match the official text of 21 CFR 211.52. Do not use this quote; quote again from the text returned by get_clause.")

---

## Regulations covered

| Regulation | Authority | Official source | Past versions? |
|------------|-----------|-----------------|----------------|
| US Code of Federal Regulations, Title 21 (Food and Drugs) | US FDA | [eCFR API](https://www.ecfr.gov/developers/documentation/api/v1) | **Yes.** Any date returns the text in force on that date |
| Taiwan Pharmaceutical Affairs Act (藥事法) | Taiwan FDA (TFDA) | [Laws & Regulations Database OpenAPI](https://law.moj.gov.tw/api/swagger/docs/v1) | **The official API provides the current version only.** This tool keeps every version from its first fetch onward; earlier ones are not available |
| Taiwan Pharmaceutical Good Manufacturing Practice Regulations (藥物優良製造準則) | Taiwan FDA (TFDA) | Same | Same |

A few things stated plainly:

- **The default bulk-sync scope for 21 CFR is Parts 11, 210 and 211.** Any other Part can be synced on the spot by naming it, for example `list_clauses` with `scope="314"`.
- **The specific GMP requirements for western medicines in Taiwan are not covered.** Article 3 of the GMP Regulations points to the standard the authority adopted with reference to PIC/S. That standard is not in this tool yet, so it cannot be compared against.
- **An authority that is not registered cannot be compared against.** Asking for EMA, for example, returns an empty result with a clear explanation. Another authority's regulations are never substituted.
- **Asking for an earlier date on a Taiwan law returns `not_found`.** The current version is never passed off as a historical one.
- **Taiwan's open data lags the official website by a few days.** The code cross-checks the amendment date shown on the website. If the website is ahead, results are marked `outdated`.
- **21 CFR is returned one whole section at a time.** Appendices and single paragraphs are not supported yet, and tables are flattened to plain text.
- **The eCFR is a continuously updated online edition, not the official legal edition of the CFR.**
- **Taiwan laws are fetched in Chinese only.**
- Everything here is public government data. No account or API key is needed.

---

## Quick start

You need [uv](https://docs.astral.sh/uv/), a Python package and version manager. You do not need to install Python yourself; uv takes care of it.

**1. Install**

```bash
git clone https://github.com/dorislai/pharma-regulatory.git
cd pharma-regulatory
uv sync
```

**2. Pull the regulations into the local database**

```bash
uv run pharma-reg-sync
```

This stores every clause in the registered scope, with its version information, and prints which clauses were added or changed. Run it again any time to update; the database is append-only. (You can skip this step: the tools sync automatically on first use, which just makes the first call slower.)

**3. Check that it runs**

```bash
uv run python scripts/smoke_test.py
```

This connects to both official sources and calls all eight tools. It takes about a minute. You normally never start the server yourself: once connected, Claude launches it when needed. (To start it by hand, run `uv run pharma-reg-mcp`.)

**4. Connect it to Claude**

Replace `/path/to/pharma-regulatory` with the full path of the project folder (run `pwd` inside it to see the path):

```bash
claude mcp add --scope user pharma-reg -- uv run --directory /path/to/pharma-regulatory pharma-reg-mcp
```

<details>
<summary>Claude Desktop setup, and how to remove it</summary>

Add this under `mcpServers` in `claude_desktop_config.json` (a full path to `uv` is safest; `which uv` shows it), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "pharma-reg": {
      "command": "/path/to/uv",
      "args": ["run", "--directory", "/path/to/pharma-regulatory", "pharma-reg-mcp"]
    }
  }
}
```

To remove it from Claude Code:

```bash
claude mcp remove --scope user pharma-reg
```

</details>

You can also skip registering it and simply open Claude Code inside the project folder: the repository includes a `.mcp.json`, and Claude Code will ask whether to enable the `pharma-reg` server in it. The `CLAUDE.md` in the same folder tells Claude that, in this project, clause text may only come from this project's tools.

**5. Ask a first question**

Open a new conversation and try:

> What is the original text of 21 CFR 211.22? Please cite the source.

---

## Testing a comparison with this project alone

Your Claude may have other skills or tools that deal with regulations. To be sure a comparison draws **only on this project**, run it in an isolated conversation. The repository includes a fictional SOP and an answer key to try it with.

**1. Open a conversation that loads only this project**

```bash
bash scripts/isolated-session.sh
```

That conversation has exactly 9 tools: this project's 8, plus the built-in `Read` tool for reading files. Your personal skills, plugins, other MCP servers and CLAUDE.md files at any level are not loaded, and there is no web search.

<details>
<summary>The command the script runs, and how it was verified</summary>

```bash
claude --strict-mcp-config --mcp-config '{"mcpServers":{"pharma-reg":{"command":"uv","args":["run","pharma-reg-mcp"]}}}' --setting-sources "" --disable-slash-commands --tools Read --allowedTools mcp__pharma-reg
```

Run it from the project folder (the script changes into it for you).

| Option | Effect |
|--------|--------|
| `--strict-mcp-config --mcp-config '…'` | Use only the MCP server named here and ignore every other MCP configuration |
| `--setting-sources ""` | Load no settings and no CLAUDE.md from the user, project or local level |
| `--disable-slash-commands` | Turn off skills and custom commands (this project's MCP prompt still works) |
| `--tools Read` | Keep `Read` as the only built-in tool |
| `--allowedTools mcp__pharma-reg` | Do not ask for approval on each of this project's tools |

This combination was worked out by testing with Claude Code 2.1 in non-interactive mode (`claude -p`): the list reported at start-up showed only the 9 tools above, 0 skills and `pharma-reg` as the only MCP server, and the model called this project's tools successfully. Interactive mode takes the same options. Testing also showed two things: `--safe-mode` disables the MCP server named here as well, so it cannot be used; and `--setting-sources project` pulls in CLAUDE.md files from parent folders, which is why the empty string is used.

</details>

**2. Ask it to compare the sample document**

Type `/mcp__pharma-reg__compare_document` in the conversation, then tell it which document to compare:

> 請比對 examples/sample-sop/SOP-MF-014_設備清潔與人員衛生管理作業程序.md

If your client does not offer that command, say this instead:

> 請先呼叫 get_comparison_procedure，再依程序比對 examples/sample-sop/SOP-MF-014_設備清潔與人員衛生管理作業程序.md

(Both lines are in Chinese because the sample SOP and the procedure are in Chinese. The second one says: "Call get_comparison_procedure first, then compare this file following the procedure.")

**3. Watch whether it follows the procedure**

According to the [comparison procedure](docs/comparison-procedure.md) (in Chinese), it should do the following in order:

1. Read the document, work out which authority it is headed for, and quote the sentences in the document that show this. For the sample, that is the US FDA and Taiwan's TFDA.
2. Use `list_sources` to get each authority's regulations, then `list_clauses` to propose a comparison scope from the complete table of contents, along with the clauses it considered and excluded, and why.
3. **Stop and ask you to confirm the scope.** It continues only after you confirm or change it.
4. Fetch each clause and judge it one requirement at a time, with one of five verdicts: compliant, non-compliant, partly compliant, not mentioned in the document, or not applicable.
5. Check every quote with `verify_quote`, then report in a fixed format: conclusion, item-by-item results, and the limits of this comparison.

**4. Check the answers**

Compare the result with the answer key in [examples/answer-key/](examples/answer-key/) (in Chinese), which lists the expected verdicts and a scoring rubric. **Do not give the answer key to the AI doing the comparison.** The English quotes in the answer key can be re-verified with:

```bash
uv run python scripts/verify_examples.py
```

A few things stated plainly:

- **"Stop and let a person confirm the scope" is a soft gate for now.** It is written into the procedure and followed by the AI assistant; the code does not enforce it. A hard gate in code is planned.
- **The isolated conversation does not read the project's `CLAUDE.md`.** It deliberately loads no settings from any level, so that instruction files from parent folders cannot leak in. There, the rule that clause text comes only from this project is conveyed by the server's instructions, the tool descriptions and the comparison procedure. `CLAUDE.md` is for ordinary conversations opened directly in the project folder.
- **The verdicts are made by the AI, not by this project's code.** The code supplies the original text, versions and table of contents, and verifies quotes. Two runs on the same document may differ slightly, which is why there is an answer key and a human check.
- The sample SOP is fictional. The company name and contents are made up.

---

## How it works

![System design of the AI agent that compares documents against regulations: comparison flow, regulation knowledge base, outputs and design highlights](docs/system-design.png)

*The diagram is in Traditional Chinese and has four parts:*

- ***A. Comparison flow*** *— three lanes (user/reviewer, AI agent, regulation MCP) and nine steps: upload, parse, propose applicable regulations, review scope, lock versions, compare clause by clause, verify citations, explain and suggest, sign off. Two steps are hard gates: a person must approve the scope, and the system refuses to run until it has.*
- ***B. Regulation knowledge base*** *— official public sources (US FDA, EU, international, Taiwan) feed a pipeline: daily scheduled checks, change detection by content fingerprint, human-confirmed ingestion, then versioned storage that keeps every version of every clause.*
- ***C. Outputs*** *— an explanation in the conversation, and a report with comments placed beside the original text.*
- ***D. Design highlights*** *— human review is a hard gate; every conclusion has a source; regulations have versions and dates; code, AI and people each do their own job.*

**The diagram shows the complete design. v0.2 implements the parts that code is responsible for** — in the "regulation MCP" lane, looking up clauses, pinning versions and verifying citations; and for the knowledge base, syncing and keeping versions. The AI and human steps in the diagram (proposing scope, reviewing scope, comparing clause by clause, explaining and suggesting) are carried out by the AI assistant following the comparison procedure. Document parsing, a review gate enforced in code, daily scheduling and annotated reports are not built yet.

How it runs is simple:

1. Claude launches this program and asks what tools it has. The program replies with the eight tools' names, descriptions and parameters. The two talk over standard input and output, and the program runs on your own machine — nothing to host.
2. When you ask a regulatory question or ask for a comparison, Claude reads the tool descriptions and decides for itself which tool to call and with what arguments.
3. The program fetches from the official API using fixed rules, stores the result in a local SQLite database, and returns the text with its provenance.
4. Claude answers from the returned text and cites the clause number, version date and URL.

The AI only decides *whether to look something up and what to ask for*. *How it is fetched and what comes back* is fixed code, so results can be reproduced and checked.

---

## Design principles

- **Fixed code fetches regulations, not an LLM.** Parsing XML and JSON, converting dates and verifying quotes are hard-coded rules. The code calls no language model anywhere.
- **Every result carries its provenance.** Clause number, version date, source URL and retrieval time, plus a content fingerprint.
- **Text is reproduced verbatim.** Whatever the source says is what you get, including the source's own spelling. Results say so explicitly, so it is not mistaken for a tool error.
- **A version date is never passed off as an amendment date.** Results explain in plain language what the version date means, and attach the source's amendment history note separately.
- **When something is not found, it says so.** The result then contains no clause text at all, and explicitly tells the AI not to fill the gap. The actual message, translated: "Not found: 21 CFR as of 2026-11-20 has no section 211.9999 (No matching content found.). Tell the user so, and do not supply clause text from the model's own memory."
- **When it cannot confirm something is current, it says so.** If a source is unreachable and an older local copy exists, the result is marked `unverified` with a warning. If nothing is stored locally, it reports that it has nothing to give. "Unreachable" is never reported as "no changes".
- **Each judgement is left to whoever should make it.** Which authority a document is headed for is decided by the AI reading the document, which must quote its basis and ask a person when it cannot tell. The code only answers "which regulations belong to this authority".

The local version records are also **append-only**. This is not left to the code's good behaviour: the database itself rejects any update or delete.

---

## Project structure

```
pharma-regulatory/
├── src/pharma_reg_mcp/
│   ├── server.py                MCP shell: registers the tools and the prompt Claude sees
│   ├── service.py               Core logic of the lookup tools; the honest-reporting rules live here
│   ├── library.py               The regulation library: bulk sync, table of contents, local search, quote verification
│   ├── store.py                 Local SQLite: check log and clause versions (append-only)
│   ├── registry.py              The registered regulations, with authority and applicability (add new ones here)
│   ├── cli.py                   Bulk sync from the command line (pharma-reg-sync)
│   ├── comparison_procedure.md  The comparison procedure (the exact text the server hands to Claude)
│   ├── http.py                  Outbound requests; separates "unreachable" from "source says no"
│   ├── config.py                Settings: where data is stored, timeouts
│   └── sources/
│       ├── ecfr.py              Adapter for the US eCFR (sections, whole Parts, version records, search)
│       └── twlaw.py             Adapter for Taiwan's database (bulk data, amendment dates)
├── tests/                       Unit tests (no network)
├── scripts/
│   ├── smoke_test.py            End-to-end smoke test (real sources, over MCP)
│   ├── isolated-session.sh      Opens a Claude Code conversation that loads only this project
│   └── verify_examples.py       Checks that quotes in the answer key match the official text
├── examples/
│   ├── sample-sop/              A fictional SOP with planted compliant and non-compliant points
│   └── answer-key/              Expected verdicts and scoring rubric (keep it away from the AI under test)
├── docs/                        Diagrams, the comparison procedure, and the full output of one smoke-test run
├── .mcp.json                    Project-level MCP config: offers this project's server when Claude Code is opened here
├── CLAUDE.md                    Instructions for Claude working in this folder: clause text comes only from this project's tools
├── LICENSE                      MIT license
└── pyproject.toml               Project settings and dependencies
```

Code comments, tool descriptions, the comparison procedure and the examples are written in Traditional Chinese.

Data is stored in `~/.pharma-reg-mcp/regulations.db` by default, a single SQLite file. Set the `PHARMA_REG_MCP_HOME` environment variable to move it. It has two tables: `checks` logs every check, and `clause_versions` holds every clause version fetched. To take a look:

```bash
sqlite3 ~/.pharma-reg-mcp/regulations.db "SELECT citation, version_date, fetched_at FROM clause_versions WHERE substr(clause_id, 1, 1) != '_' LIMIT 10;"
```

(Rows whose clause id starts with `_` are companion records, such as each clause's amendment history note and each Part's table of contents.)

---

## Tests

```bash
uv run pytest
```

**Unit tests** (167, no network): a fake official website is used to check behaviour in each situation — a normal lookup, not found, connection failure, open data lagging the website, old and new versions coexisting after an amendment, the database rejecting updates and deletes, bulk sync adding without overwriting, authority mapping, and word-for-word quote verification.

```bash
uv run python scripts/smoke_test.py
```

**End-to-end smoke test** (real sources): launches the server over MCP the way Claude does, calls all eight tools, then opens the database to confirm the records were written. The full output of one real run is in [docs/smoke-test-output.txt](docs/smoke-test-output.txt) (in Chinese).

```bash
uv run python scripts/verify_examples.py
```

**Quote check for the answer key** (real sources): confirms that every English quote in the answer key matches the official text word for word.

---

## Roadmap

Where each item actually stands:

| Item | Status | Not done yet |
|------|--------|--------------|
| Ingesting regulations with version records | **Done**: `sync_source` and `pharma-reg-sync` sync in bulk, record each clause's version, and report additions and changes | — |
| Daily automatic checks | **Planned.** For now you run the sync command yourself (or schedule it yourself) | A built-in daily schedule and change notifications |
| More sources | **Planned** | Other Taiwan pharmaceutical regulations, EU GMP, PIC/S, ICH and others, each subject to its licensing terms; backfilling past versions of Taiwan laws |
| Identifying the authority | **Partly done**: the code answers "which regulations belong to this authority"; the AI works out the authority from the document, following the procedure | — |
| Document upload and scope gate | **Partly done**: scope confirmation is written into the procedure as a soft gate followed by the AI | A hard gate in code (refuse to compare until a person confirms the scope); document upload and parsing |
| Clause-by-clause comparison and citation check | **Partly done**: citation checking is done in code (`verify_quote`); the five verdicts are defined in the procedure and applied by the AI | Having the code pin the regulation versions used and keep a record of every comparison |
| Annotated report | **Planned** | Findings placed as comments beside the original text, leaving the source document untouched |

---

## About this project

Designed by [Doris Lai](https://github.com/dorislai). This is a working prototype for a product design piece: the author was responsible for the requirements, the flow design and acceptance, and the code was developed in collaboration with AI.

---

## Disclaimer

- This project is for demonstration and learning only. It is not legal or compliance advice.
- The official sources are authoritative: the US [eCFR](https://www.ecfr.gov/) and Taiwan's [Laws & Regulations Database](https://law.moj.gov.tw/).
- This is not an official tool of any regulatory authority.

---

## License

The code is released under the [MIT License](LICENSE).

Regulation text comes from the official sources. Its copyright and terms of use follow each source and are not covered by this license.
