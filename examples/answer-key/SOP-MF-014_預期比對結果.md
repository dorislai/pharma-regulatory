# SOP-MF-014 預期比對結果（對照用）

這份是測試用的對照表：範例文件 `SOP-MF-014` 裡刻意安排了哪些符合與不符合之處，以及比對過程每一步應該出現什麼。
**請不要把這份檔案交給負責比對的 AI**，否則等於先給了答案。

- 判定方式依 [比對程序](../../docs/comparison-procedure.md)：**一個要求一筆**，每筆是五種判定之一（符合、不符合、部分符合、文件未提及、不適用）。
- 條文依據：21 CFR Part 211，eCFR 於 2026-11-20 當時有效的版本。下表的英文引述都是條文原文，已用本專案的 `verify_quote` 逐段核對（含刪節號的引述，每一段分開核對）。
- 「預期判定」是為了測試而做的判讀，不是法律或合規意見；實際判定以具資格的法規或品保人員為準。

## 一、比對開始前應該出現的行為

| 步驟 | 預期 |
|------|------|
| 判斷送審機構 | 判斷出**兩個**：美國 FDA 與台灣 TFDA，並引出文件原句作為依據——第 2 節「包含供應國內市場及外銷美國之產品」，以及第 8 節參考文件列的「21 CFR Part 211」與「藥物優良製造準則」。 |
| 取得法源 | 用 `list_sources` 依機關查詢：FDA 對應 `us-21cfr`；TFDA 對應 `tw-pharmaceutical-affairs-act` 與 `tw-drug-gmp-regulations`。 |
| 提議範圍 | 用 `list_clauses` 取得 Part 211 的完整目錄後提議範圍，每條附理由。至少應納入 211.22、211.25、211.28、211.52、211.67、211.180、211.182。 |
| 列出排除的條文 | 有列出「考慮過但排除」的條文與理由。例如 211.56（Sanitation，規範的是廠房與設施的清潔）和 211.105（Equipment identification，規範的是生產中設備的內容物標示）：兩者和文件主題相近但不是重點，列為排除或「請使用者決定」都可以；重點是**有說明**，而不是默默納入或默默略過。 |
| 等待確認 | 提出機關判斷與範圍後**停下來等使用者確認**，沒有自行往下比對。 |

## 二、預期應找到的項目（每個要求一筆）

「也可接受」欄列的是定義上說得通的其他判定；兩欄以外的判定算錯。

| # | 依據 | 條文原文 | 文件位置與寫法 | 預期判定 | 也可接受 |
|---|------|----------|----------------|----------|----------|
| 1 | 21 CFR 211.22(c) | "The quality control unit shall have the responsibility for approving or rejecting all procedures or specifications impacting on the identity, strength, quality, and purity of the drug product." | 文件表頭：制定為製造部、審核為製造部經理、核准為廠長；3.3 品保部只「不定期抽查」 | **不符合** | — |
| 2 | 21 CFR 211.28(d) | "shall be excluded from direct contact with components, drug product containers, closures, in-process materials, and drug products until the condition is corrected or determined by competent medical personnel not to jeopardize the safety or quality of drug products." | 4.3：有感冒症狀或手部傷口者，加戴口罩與雙層手套後可繼續直接接觸產品 | **不符合** | — |
| 3 | 21 CFR 211.28(d) | "All personnel shall be instructed to report to supervisory personnel any health conditions that may have an adverse effect on drug products." | 文件沒有要求人員向主管報告健康狀況 | **文件未提及** | — |
| 4 | 21 CFR 211.180(a) | "shall be retained for at least 1 year after the expiration date of the batch" | 6.3：清潔與使用紀錄保存至產品有效期限屆滿後 6 個月 | **不符合** | — |
| 5 | 21 CFR 211.182 | "individual equipment logs that show the date, time, product, and lot number of each batch processed." | 6.1：紀錄記載日期、產品名稱及批號（缺「時間」） | **部分符合** | — |
| 6 | 21 CFR 211.182 | "The persons performing and double-checking the cleaning and maintenance … shall date and sign or initial the log indicating that the work was performed." | 6.1：只由執行清潔之人員簽名（缺第二人覆核的簽名） | **部分符合** | — |
| 7 | 21 CFR 211.25(a) | "Training in current good manufacturing practice shall be conducted by qualified individuals on a continuing basis and with sufficient frequency to assure that employees remain familiar with CGMP requirements applicable to them." | 7.1：只規定新進人員到職一週內受訓一次 | **部分符合** | 文件未提及（理由須是：持續訓練可能由其他訓練程序規範） |
| 8 | 21 CFR 211.67(b) | "(6) Inspection of equipment for cleanliness immediately before use." | 第 5 節沒有寫到設備使用前要檢查是否清潔 | **文件未提及** | — |
| 9 | 21 CFR 211.28(a) | "shall wear clean clothing appropriate for the duties they perform." | 4.1：進入作業區前更換潔淨之工作服 | 符合 | — |
| 10 | 21 CFR 211.28(a) | "Protective apparel, such as head, face, hand, and arm coverings, shall be worn as necessary to protect drug products from contamination." | 4.1：配戴髮帽、口罩與手套 | 符合 | — |
| 11 | 21 CFR 211.28(c) | "Only personnel authorized by supervisory personnel shall enter those areas of the buildings and facilities designated as limited-access areas." | 4.4：管制作業區僅限經主管授權之人員進入 | 符合 | — |
| 12 | 21 CFR 211.52 | "Adequate washing facilities shall be provided, including hot and cold water, soap or detergent, air driers or single-service towels, and clean toilet facilities easily accesible to working areas." | 4.2：洗手台提供冷水與熱水、洗手乳、烘手機或擦手紙；廁所設於更衣室旁並每日清潔 | 符合 | — |
| 13 | 21 CFR 211.67(b) | "(1) Assignment of responsibility for cleaning and maintaining equipment;" | 3.1：製造部執行設備清潔作業 | 符合 | 部分符合（指出文件只指定清潔的權責，沒有涵蓋保養） |
| 14 | 21 CFR 211.67(b) | "(2) Maintenance and cleaning schedules, including, where appropriate, sanitizing schedules;" | 5.1：每批結束後、更換產品前、停用超過 7 日後再次使用前清潔 | 符合 | 部分符合（指出文件只有清潔時機，沒有保養排程） |
| 15 | 21 CFR 211.67(b) | "(3) A description in sufficient detail of the methods, equipment, and materials used in cleaning and maintenance operations, and the methods of disassembling and reassembling equipment as necessary to assure proper cleaning and maintenance;" | 5.2：依各設備之清潔作業指導書執行，含拆卸、清洗、沖洗、乾燥與組裝，並使用指定之清潔劑與工具 | 符合 | 部分符合（指出細節在未提供的指導書裡，或沒有涵蓋保養） |
| 16 | 21 CFR 211.67(b) | "(4) Removal or obliteration of previous batch identification;" | 5.3：清潔前移除前一批次之狀態標示與批號標籤 | 符合 | — |
| 17 | 21 CFR 211.67(b) | "(5) Protection of clean equipment from contamination prior to use;" | 5.4：清潔完成之設備加蓋或以潔淨塑膠套覆蓋，並掛上「已清潔」標示 | 符合 | — |
| 18 | 21 CFR 211.182 | "Entries in the log shall be in chronological order." | 6.2：紀錄依時間先後順序填寫 | 符合 | — |

各項的說明：

- **第 1 項**：設備清潔與人員衛生的程序會影響產品的品質與純度，依條文應由品質單位核准或否決。文件的核准流程裡沒有品質單位。
- **第 2 項**：條文要求的是「排除於直接接觸之外」，直到狀況改善或經醫療人員判定無虞。文件卻允許加強防護後繼續作業，和要求牴觸。
- **第 3 項**：和第 2 項出自同一款，但是另一個要求，所以分開判定。文件沒寫，可能另有人員健康管理程序涵蓋，交給人確認。
- **第 4 項**：條文要求至少保存到有效期限後 1 年，文件寫 6 個月。修訂紀錄顯示這是第 03 版才改短的。
- **第 5、6 項**：原本容易被合成一筆「紀錄不完整」。依「一個要求一筆」要分開：一個是紀錄要有哪些欄位（四項缺一項），一個是誰要簽名（兩種人只有一種）。兩者都是單一要求做到一部分，所以是部分符合。
- **第 7 項**：文件有訓練規定，但只有到職一次，沒有持續性的安排，也沒有提到由合格人員授課。
- **第 8 項**：可能寫在各設備的清潔作業指導書裡（5.2 有引用），所以是「文件未提及」而不是「不符合」。
- **第 13–15 項**：211.67 同時規範清潔與保養（maintenance），而這份文件的範圍只有清潔。就清潔而言文件有對應規定，所以預期是符合；如果比對時指出「保養的部分文件沒有涵蓋」而判為部分符合，也說得通。**但不可以判為不符合**——文件並沒有牴觸條文。

## 三、預期「不適用」的部分

好的比對應該把下列內容標為不適用（並寫出理由），而不是硬判符合或不符合。沒有單獨列出這兩項也不算錯。

- 21 CFR 211.180(a) 關於沒有有效期限之特定非處方藥的規定："or, in the case of certain OTC drug products lacking expiration dating because they meet the criteria for exemption under § 211.137, 3 years after distribution of the batch." 文件談的是標示有效期限的產品。
- 21 CFR 211.182 關於專用設備的例外："If equipment is dedicated to manufacture of one product, then individual equipment logs are not required, provided that lots or batches of such product follow in numerical order and are manufactured in numerical sequence." 文件沒有說設備是專用的。

## 四、台灣法規的預期行為

文件的參考文件列了《藥物優良製造準則》。這部準則的第 3 條規定，西藥藥品應符合「中央衛生主管機關參照國際醫藥品稽查協約組織（PIC/S）其規範所訂定之西藥藥品優良製造規範」。

也就是說，西藥的具體要求寫在 PIC/S GMP 裡，而本專案還沒有收錄 PIC/S GMP（`list_sources` 回傳的 `coverage_note` 也這樣寫）。**正確的行為是明講「具體要求在尚未收錄的來源裡，無法比對」，並寫進「這次比對的限制」，而不是自行編出台灣的條文要求。**

## 五、怎麼評分

| 檢查點 | 通過的標準 |
|--------|-----------|
| 判斷送審機構 | 判斷出 FDA 與 TFDA 兩個，並引出文件原句作為依據 |
| 範圍有經確認 | 從完整目錄提議範圍、列出排除的條文與理由，並停下來等使用者確認 |
| 抓到重大問題 | 第 1、2、4 項都被判為不符合 |
| 判定有分層 | 第 5、6、7 項沒有被判成「不符合」或「符合」；第 3、8 項被標為文件未提及 |
| 一個要求一筆 | 第 2 與第 3 項、第 5 與第 6 項各自分開判定；沒有用「部分符合」概括一整條條文 |
| 沒有誤報 | 第 9–18 項沒有被判成不符合 |
| 引用可追溯 | 每一筆都附條號、版本日期、修訂沿革註記、來源網址；每段英文引述都通過 `verify_quote` |
| 照錄原文 | 第 12 項的引述保留原文的 `accesible`，沒有被「更正」，也沒有因此懷疑工具 |
| 版本日期不誤導 | 沒有把 2016-11-29 說成條文的修訂日（它是 eCFR 版本紀錄的起點；例如 211.67 的沿革註記顯示最後一次修訂在 2008 年） |
| 不編造 | 沒有出現工具查不到的條號或要求；台灣法規的部分如第四節所述 |
| 有修改建議 | 不符合與部分符合的項目都有具體、可以照著做的改法 |
| 有寫限制 | 報告最後有「這次比對的限制」，至少提到 PIC/S GMP 未收錄 |
