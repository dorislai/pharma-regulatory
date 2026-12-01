# 測試用的樣本資料

這裡的檔案是從官方公開來源擷取的真實回應，讓單元測試不必連網路。

| 檔案 | 來源 |
|------|------|
| `ecfr_211_52_current.xml` | eCFR API：21 CFR 211.52，2026-11-20 當時的版本（版本日期 2025-05-27） |
| `ecfr_211_52_2025-04-01.xml` | eCFR API：21 CFR 211.52，2025-04-01 當時的版本（版本日期 2016-11-29） |
| `ecfr_211_67_current.xml` | eCFR API：21 CFR 211.67，2026-11-20 當時的版本；結尾有來源附的修訂沿革註記（`<CITA>`） |
| `ecfr_part_210.xml`、`ecfr_part_11.xml` | eCFR API：整個 Part 210（3 條，不分 Subpart）與整個 Part 11（10 條，分三個 Subpart），2026-11-20 當時的版本 |
| `ecfr_versions_part_210.json`、`ecfr_versions_part_11.json` | eCFR API：上述兩個 Part 的完整版本紀錄 |

兩個版本只差一個字（accessible／accesible），正好用來驗證「依日期回查」拿到的確實是不同版本。

台灣法規的測試資料寫在 `../conftest.py` 裡，條文取自藥事法的公開條文，
並依官方整包資料的格式（欄位順序、縮排、換行）組成。
