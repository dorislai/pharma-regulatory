# 附帶的第三方程式庫

頁面要把 Word（.docx）照原本的樣子顯示出來（字型、表格、編號、頁面大小、頁首頁尾），用的是下面兩個程式庫。
它們跟著專案一起放在這裡，由這個網站自己送出：頁面不會向任何外部網站載入東西（內容安全政策也不允許）。
只有打開 Word 文件時，頁面才會載入它們。

| 檔案 | 程式庫 | 版本 | 授權 | 來源 |
| --- | --- | --- | --- | --- |
| `docx-preview.min.js` | docx-preview（docxjs） | 0.3.7 | Apache-2.0（`LICENSE-docx-preview.txt`） | npm 套件 `docx-preview@0.3.7` 的 `dist/docx-preview.min.js` |
| `jszip.min.js` | JSZip（內含 pako） | 3.10.1 | MIT 或 GPL-3.0-or-later 擇一，這裡採用 MIT（`LICENSE-jszip.md`） | npm 套件 `jszip@3.10.1` 的 `dist/jszip.min.js` |

兩個檔案都是從 npm 下載的原檔，一個字都沒有改（SHA-256 如下，可以自己核對）：

```
a011a499016a269eb048b8558a3eefc94bc33568ef434235943948ff24a40005  docx-preview.min.js
acc7e41455a80765b5fd9c7ee1b8078a6d160bbbca455aeae854de65c947d59e  jszip.min.js
```

要換版本時：用 `npm pack docx-preview@<版本> jszip@<版本>` 下載，換掉檔案、授權檔與上面的版本和 SHA-256，
再跑一次 `uv run pytest`（有測試核對這裡列的 SHA-256），並在瀏覽器裡打開一份 Word 確認顯示正常。
