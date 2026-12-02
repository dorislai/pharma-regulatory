"""啟動測試頁面。

用法（在專案資料夾裡）：
    uv run pharma-reg-web                 啟動，並用瀏覽器打開 http://127.0.0.1:8765
    uv run pharma-reg-web --port 9000     換一個埠
    uv run pharma-reg-web --no-open       啟動但不自動開瀏覽器
    uv run pharma-reg-web --hosted        在這台電腦上預覽「線上示範模式」（和放到網路上的是同一支程式）

伺服器只綁 127.0.0.1：只有這台電腦連得到，沒有可以改成對外開放的選項。

--hosted 預覽的是放到網路上的那個版本：只有假大腦、伺服器不存任何東西、設定存在瀏覽器裡。
在這裡它一樣只綁 127.0.0.1，只有這台電腦連得到。

頁面預設只有示範用的假大腦（不花錢，判定不是真的）。真的模型要同時滿足兩件事才會出現在頁面上：
啟動時明確加上 --allow-real-brain，而且環境變數 ANTHROPIC_API_KEY 裡有金鑰。金鑰只從環境變數讀，
不能從頁面輸入，也不會寫進任何檔案。**用真的模型會產生費用。**
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path

from pharma_reg_compare.brain_langchain import API_KEY_ENV
from pharma_reg_compare.corpus import Corpus, CorpusError

from .app import DEFAULT_PORT, WebConfig, create_app
from .overrides import DEFAULT_OVERRIDE_FILE

HOST = "127.0.0.1"  # 只綁本機；刻意不提供改成其他位址的選項


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, port))
        except OSError:
            return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pharma-reg-web",
        description="在這台電腦上開一個測試頁面，用瀏覽器手動測試法規比對流程。只有這台電腦連得到。",
    )
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, metavar="埠號", help=f"要用哪個埠（預設 {DEFAULT_PORT}）")
    parser.add_argument("--no-open", action="store_true", help="啟動後不要自動用瀏覽器打開頁面")
    parser.add_argument(
        "--hosted", action="store_true",
        help="預覽線上示範模式（和放到網路上的是同一支程式）：只有假大腦、伺服器不存任何東西、沒有「之前跑過的測試」。"
             "一樣只有這台電腦連得到",
    )
    parser.add_argument(
        "--allow-real-brain", action="store_true",
        help=f"讓頁面可以選用真的模型（會產生費用）。還需要環境變數 {API_KEY_ENV}；沒有加這個旗標時，頁面上只有假大腦",
    )
    parser.add_argument("--data", default="data", metavar="資料夾", help="法規快照的位置（預設是專案的 data）")
    parser.add_argument("--out", default="compare-output", metavar="資料夾", help="報告要寫到哪個資料夾（預設 compare-output）")
    parser.add_argument("--examples", default="examples", metavar="資料夾", help="內建範例的位置（預設是專案的 examples）")
    parser.add_argument("--settings-file", default=DEFAULT_OVERRIDE_FILE, metavar="檔案",
                        help=f"頁面上改過的設定要存到哪個檔案（預設 {DEFAULT_OVERRIDE_FILE}，不進版本庫）")
    args = parser.parse_args(argv)
    if not 1024 <= args.port <= 65535:
        parser.error("--port 要是 1024 到 65535 之間的數字。")
    if args.hosted and args.allow_real_brain:
        parser.error("線上示範模式沒有真的模型，--hosted 不能和 --allow-real-brain 一起用。")

    try:
        Corpus(args.data)
    except CorpusError as exc:
        print(f"無法啟動：{exc}", file=sys.stderr)
        print("請在專案資料夾裡執行這個指令（那裡有 data 資料夾），或用 --data 指定法規快照的位置。", file=sys.stderr)
        return 1
    if not _port_is_free(args.port):
        print(f"無法啟動：{args.port} 這個埠已經有程式在用，可能是已經開著一個測試頁面。", file=sys.stderr)
        print(f"請先關掉它，或換一個埠，例如：uv run pharma-reg-web --port {args.port + 1}", file=sys.stderr)
        return 1

    import uvicorn

    if args.hosted:
        from .hosted import create_hosted_app

        address = f"http://{HOST}:{args.port}"
        print("\n".join([
            f"線上示範模式（在這台電腦上預覽）已啟動：{address}",
            "這和放到網路上的是同一支程式：只有假大腦，伺服器不存任何東西，設定存在瀏覽器裡。",
            "現在只有這台電腦連得到。要關掉，請在這個視窗按 Ctrl+C。",
        ]), flush=True)
        if not args.no_open:
            threading.Timer(0.8, webbrowser.open, args=(address,)).start()
        uvicorn.run(create_hosted_app(data=Path(args.data), examples=Path(args.examples)),
                    host=HOST, port=args.port, log_level="warning")
        return 0

    config = WebConfig(
        data=Path(args.data), out=Path(args.out), examples=Path(args.examples),
        settings_file=Path(args.settings_file), port=args.port, allow_real_brain=args.allow_real_brain,
    )
    address = f"http://{HOST}:{args.port}"
    lines = [f"法規比對測試頁面已啟動：{address}", "只有這台電腦連得到。要關掉，請在這個視窗按 Ctrl+C。"]
    has_key = bool(os.environ.get(API_KEY_ENV))
    if args.allow_real_brain and has_key:
        lines += [
            "⚠️ 這次啟動開放了真的模型：在頁面上選用它會產生費用，文件內容也會送到模型供應商。",
            "   每一次用之前，頁面都會先顯示估算並要求勾選確認。不選它的話，用的還是不花錢的假大腦。",
        ]
    elif args.allow_real_brain:
        lines.append(f"加了 --allow-real-brain，但環境變數 {API_KEY_ENV} 沒有設定，所以頁面上還是只有假大腦。")
    else:
        lines.append("大腦：示範用的假大腦（不花錢、不連網路；判定不是真的）。")
    print("\n".join(lines), flush=True)
    if not args.no_open:
        threading.Timer(0.8, webbrowser.open, args=(address,)).start()

    uvicorn.run(create_app(config), host=HOST, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
