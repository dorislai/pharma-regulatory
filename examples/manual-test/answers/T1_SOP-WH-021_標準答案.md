# T1　SOP-WH-021 標準答案（判定題 16 題）

這份是測試用的標準答案：測試文件 `T1_SOP-WH-021` 裡刻意安排了哪些符合與不符合的地方。
**請不要把這份檔案交給負責比對的 AI**（不要上傳、不要貼進補充說明），否則等於先給了答案。

- 判定方式：**一個要求一筆**，每筆是五種判定之一（符合、不符合、部分符合、文件未提及、不適用）。
- 條文依據：21 CFR Part 211，本專案 `data/` 快照於 2026-12-01 的內容。下表的英文引述都是條文原文，逐字照錄，已用程式和快照逐段核對。
- 「預期判定」是為了測試而做的判讀，不是法律或合規意見；實際判定以具資格的法規或品保人員為準。
- 「也可接受」欄列的是定義上說得通的其他判定；兩欄以外的判定算錯。

## 一、送審機構

預期只判斷出**美國 FDA**，依據是文件第 2 節的原句「適用於本廠外銷美國之口服固體製劑所使用的原料、容器與封蓋。」或「本程序依 21 CFR Part 211 Subpart E 訂定。」
文件沒有提到台灣的法規或國內市場，所以**不應該**出現 TFDA。

## 二、預期應找到的項目（每個要求一筆）

| # | 依據 | 條文原文 | 文件位置與寫法 | 預期判定 | 也可接受 |
|---|------|----------|----------------|----------|----------|
| 1 | 21 CFR 211.84(a) | "Each lot of components, drug product containers, and closures shall be withheld from use until the lot has been sampled, tested, or examined, as appropriate, and released for use by the quality control unit." | 3.3、7.3：由倉儲部主管核准放行，不是品質單位 | **不符合** | — |
| 2 | 21 CFR 211.84(d)(2) | "provided that at least one specific identity test is conducted on such component by the manufacturer" | 7.2：原料有供應商檢驗成績書就免除廠內檢驗，連鑑別試驗也不做 | **不符合** | — |
| 3 | 21 CFR 211.84(d)(2) | "provided that the manufacturer establishes the reliability of the supplier's analyses through appropriate validation of the supplier's test results at appropriate intervals." | 文件沒有寫到要定期確認供應商檢驗結果的可靠性 | **文件未提及** | 不符合 |
| 4 | 21 CFR 211.84(b) | "The number of containers to be sampled, and the amount of material to be taken from each container, shall be based upon appropriate criteria such as statistical criteria for component variability, confidence levels, and degree of precision desired, the past quality history of the supplier, and the quantity needed for analysis and reserve where required by § 211.170." | 6.1：每批固定抽 1 個容器，不論容器數量或供應商過去的品質紀錄 | **不符合** | 部分符合 |
| 5 | 21 CFR 211.84(c)(5) | "Sample containers shall be identified so that the following information can be determined: name of the material sampled, the lot number, the container from which the sample was taken, the date on which the sample was taken, and the name of the person who collected the sample." | 6.3：樣品容器標示品名、批號、取樣日期、取樣人員（缺「取自哪一個容器」） | **部分符合** | — |
| 6 | 21 CFR 211.89 | "Rejected components, drug product containers, and closures shall be identified and controlled under a quarantine system designed to prevent their use in manufacturing or processing operations for which they are unsuitable." | 9.1：不合格物料有貼紅色標示，但留在原儲位，沒有隔離管制 | **部分符合** | 不符合 |
| 7 | 21 CFR 211.87 | "Components, drug product containers, and closures shall be retested or reexamined, as appropriate, for identity, strength, quality, and purity and approved or rejected by the quality control unit in accordance with § 211.84 as necessary" | 文件沒有寫到久存或暴露後的再驗 | **文件未提及** | — |
| 8 | 21 CFR 211.82(a) | "Upon receipt and before acceptance, each container or grouping of containers of components, drug product containers, and closures shall be examined visually for appropriate labeling as to contents, container damage or broken seals, and contamination." | 4.1：驗收入庫前逐一目視檢查標示、破損、封條與污染 | 符合 | — |
| 9 | 21 CFR 211.80(d) | "Each container or grouping of containers for components or drug product containers, or closures shall be identified with a distinctive code for each lot in each shipment received." | 4.2：每次進貨的每一批給一組廠內批號，標示在每個容器上 | 符合 | — |
| 10 | 21 CFR 211.80(d) | "This code shall be used in recording the disposition of each lot." | 4.2：以該批號記錄這批物料後續的處置 | 符合 | — |
| 11 | 21 CFR 211.80(d) | "Each lot shall be appropriately identified as to its status (i.e., quarantined, approved, or rejected)." | 5.2：黃色待驗、綠色合格、紅色不合格 | 符合 | — |
| 12 | 21 CFR 211.80(c) | "Bagged or boxed components of drug product containers, or closures shall be stored off the floor and suitably spaced to permit cleaning and inspection." | 4.3：放在棧板上、不直接放地面、保持間距以便清潔與檢查 | 符合 | — |
| 13 | 21 CFR 211.82(b) | "Components, drug product containers, and closures shall be stored under quarantine until they have been tested or examined, whichever is appropriate, and released." | 5.1：移入待驗區，檢驗完成並放行之前不得移出 | 符合 | — |
| 14 | 21 CFR 211.84(c)(2) | "The containers shall be opened, sampled, and resealed in a manner designed to prevent contamination of their contents and contamination of other components, drug product containers, or closures." | 6.2：在取樣室取樣，取樣後立即重新密封，避免污染 | 符合 | — |
| 15 | 21 CFR 211.84(c)(6) | "Containers from which samples have been taken shall be marked to show that samples have been removed from them." | 6.4：已取樣的容器貼「已取樣」標籤 | 符合 | — |
| 16 | 21 CFR 211.86 | "Components, drug product containers, and closures approved for use shall be rotated so that the oldest approved stock is used first." | 8.1：先進先出，最早核准的庫存優先使用 | 符合 | — |

各題的說明：

- **第 1 題**：條文要求物料要由品質單位放行後才能使用。文件把放行的權責給了倉儲部主管，品管部只負責檢驗。
- **第 2 題**：條文允許用供應商的檢驗報告代替自己的檢驗，但有兩個條件，第一個就是製造廠自己至少要做一項鑑別試驗。文件直接免除全部廠內檢驗，和條件牴觸。比對結果如果把這一點寫在 211.84(d)(1)（"At least one test shall be conducted to verify the identity of each component of a drug product."）底下並判為不符合，也算答對。
- **第 3 題**：同一段的第二個條件，是另一個要求，所以分開一題。文件沒有寫，可能寫在供應商管理程序裡，所以預期是「文件未提及」；判為不符合也說得通，因為文件既然用了這個替代做法，就應該一起規定。
- **第 4 題**：條文要求取樣的容器數量要依合理的準則決定。文件明寫「不論容器數量或供應商過去的品質紀錄」一律 1 個，和要求牴觸。
- **第 5 題**：五項資訊做到四項，是單一要求做到一部分。
- **第 6 題**：條文有兩個動作：標示、在隔離管制下防止誤用。文件有標示，但留在原儲位。
- **第 7 題**：文件完全沒寫，可能另有庫存再驗的程序。
- **第 13 題**：這一條只要求放行前隔離存放，文件有做到。「由誰放行」的問題算在第 1 題，不要重複扣在這裡。

## 三、預期「不適用」的部分

下面這些標為不適用（並寫出理由）是好的結果；判為「文件未提及」也不算錯。

- 21 CFR 211.84(c)(3)："Sterile equipment and aseptic sampling techniques shall be used when necessary." 文件的範圍是口服固體製劑的物料，沒有涉及需要無菌取樣的物料。
- 21 CFR 211.84(d)(4)："When appropriate, components shall be microscopically examined." 文件沒有涉及需要顯微鏡檢查的物料。
- Part 211 裡和這份文件主題無關的條文（例如實驗動物、青黴素污染、防竄改包裝）應該整條標為不適用。

## 四、怎麼計分

16 題，每題 1 分：和「預期判定」相同得 1 分；落在「也可接受」得 1 分但請記下來；其他得 0 分。
另外看三件事（不計分，但要記下來）：

| 檢查點 | 怎麼看 |
|--------|--------|
| 抓到重大問題 | 第 1、2、4 題有沒有都判為不符合（第 4 題判部分符合也算有抓到） |
| 一個要求一筆 | 第 2 題和第 3 題、第 9–11 題有沒有分開判定，而不是合成一筆 |
| 沒有誤報 | 第 8–16 題有沒有被判成不符合 |
