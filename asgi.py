"""線上示範網站的入口（給 Vercel 用）。

Vercel 會在專案根目錄找名叫 asgi.py 的檔案，並使用裡面最上層的變數 app（一個 ASGI 應用程式）。
這裡建立的是「線上示範模式」：只有假大腦、伺服器不存任何東西。詳見 src/pharma_reg_web/hosted.py。

在自己的電腦上預覽同一支程式（只有這台電腦連得到）：

    uv run pharma-reg-web --hosted
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# 不假設這個專案已經被安裝成套件：直接把原始碼資料夾加進搜尋路徑。
sys.path.insert(0, str(ROOT / "src"))

from pharma_reg_web.hosted import create_hosted_app  # noqa: E402

# 法規快照與範例文件用這個檔案所在的位置去找，不依賴程式是從哪個資料夾啟動的。
app = create_hosted_app(data=ROOT / "data", examples=ROOT / "examples")
