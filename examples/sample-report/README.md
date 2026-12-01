# 範例報告（假大腦）

這個資料夾裡的兩個檔案，是用**示範用的假大腦**跑範例文件 `SOP-MF-014` 產生的比對報告：

- `SOP-MF-014_設備清潔與人員衛生管理作業程序.compare-report.md`：給人看的報告
- `SOP-MF-014_設備清潔與人員衛生管理作業程序.compare-report.json`：同一份內容的結構化資料

**判定不是真的。** 假大腦只依固定的關鍵字規則作答，不會真的讀懂文件。這份報告的用途是讓你看到報告的樣子，
以及確認流程的六個步驟都跑得通；它不能拿來當作任何合規判斷的依據，報告最上面也寫了同樣的提醒。

報告是在產生當時的法規快照上跑的。快照每天更新，所以重新產生時，「版本與設定」那一節的指紋與時間會不同。

重新產生（在專案資料夾裡，不花錢）：

```bash
uv run pharma-reg-compare examples/sample-sop/SOP-MF-014_設備清潔與人員衛生管理作業程序.md --brain fake --note "這份文件同時供應國內市場與外銷美國，請特別注意紀錄保存。" --out examples/sample-report
```

拿對照表替它評分（假大腦的分數沒有意義，只是確認評分程式跑得通）：

```bash
uv run pharma-reg-score examples/sample-report/SOP-MF-014_設備清潔與人員衛生管理作業程序.compare-report.json
```

---

*English: these two files are the comparison report produced by running the sample document with the fake brain, a stand-in that answers by fixed keyword rules. Its verdicts are not real; the files exist to show what a report looks like and that all six steps run.*
