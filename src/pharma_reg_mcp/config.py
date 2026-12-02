"""集中放設定：資料存哪裡、連線時怎麼自我介紹、最多等幾秒。"""

from __future__ import annotations

import os
from pathlib import Path

# 向官方網站發出請求時的自我介紹。只寫工具名稱，不放任何個人或單位資訊。
USER_AGENT = "pharma-reg-mcp (public regulation lookup)"

# 一般查詢最多等 25 秒（逾時會自動重試）；下載整包法規檔（數十 MB）最多等 180 秒。
HTTP_TIMEOUT_SECONDS = 25.0
BULK_TIMEOUT_SECONDS = 180.0

# 對同一個網站，兩次請求之間至少隔這麼久（秒）。整批同步一天會發出幾十個請求，不能連著打。
MIN_SECONDS_BETWEEN_REQUESTS = 0.4
# 來源說「太頻繁」或暫時忙碌時（HTTP 429、5xx）最多再試幾次；每次等待的時間加倍，
# 來源有說要等多久（Retry-After）就照它說的，但最多等這麼久（秒）。
HTTP_RETRIES = 3
MAX_RETRY_WAIT_SECONDS = 60.0

# 台灣法規：查條文或搜尋時，如果 10 分鐘內才向官網確認過修正日期，就不重複確認
# （回傳裡會如實寫出上次確認的時間）。check_updates 不受此限，永遠即時查。
TW_RECHECK_AFTER_SECONDS = 600

# 21 CFR：列目錄、本機搜尋、核對引述時，同一個 Part 如果 10 分鐘內才向 eCFR 確認過，就不重複確認
# （回傳裡同樣會寫出上次確認的時間）。sync_source、check_updates、get_clause 不受此限。
ECFR_RECHECK_AFTER_SECONDS = 600


def data_dir() -> Path:
    """本機資料夾的位置。

    預設是家目錄下的 `.pharma-reg-mcp`；
    想換地方（例如測試時用暫存資料夾）就設定環境變數 `PHARMA_REG_MCP_HOME`。
    """
    raw = os.environ.get("PHARMA_REG_MCP_HOME")
    path = Path(raw).expanduser() if raw else Path.home() / ".pharma-reg-mcp"
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    """SQLite 資料庫檔案的位置。"""
    return data_dir() / "regulations.db"
