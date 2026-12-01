"""核對範例對照表裡的每一段英文引述，是否與官方原文逐字一致。

examples/answer-key/ 的對照表引用了 21 CFR 的條文原文。這支腳本把表中每一段引述
交給本專案的 verify_quote（固定程式、逐字比對）核對一遍，確保對照表本身沒有引錯。

執行方式（在專案資料夾裡，會連上 eCFR）：
    uv run python scripts/verify_examples.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from pharma_reg_mcp.config import db_path
from pharma_reg_mcp.http import HttpClient
from pharma_reg_mcp.service import RegulationService
from pharma_reg_mcp.store import Store

ANSWER_KEYS = Path(__file__).parent.parent / "examples" / "answer-key"
CITATION = re.compile(r"21 CFR (\d+\.\d+)")
QUOTE = re.compile(r'"([^"]{15,})"')  # 用直引號包起來、長度足夠的英文引述


def main() -> int:
    service = RegulationService(Store(db_path()), HttpClient())
    checked = failed = 0
    for path in sorted(ANSWER_KEYS.glob("*.md")):
        print(f"\n{path.name}")
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            citation = CITATION.search(line)
            if not citation:
                continue
            for quote in QUOTE.findall(line):
                result = service.verify_quote("us-21cfr", citation.group(1), quote)
                checked += 1
                ok = result.get("verified") is True and result.get("clause_status") == "ok"
                failed += not ok
                version = (result.get("provenance") or {}).get("version_date")
                print(f"  {'✅' if ok else '❌'} 第 {number} 行｜21 CFR {citation.group(1)}（版本 {version}）｜{quote[:70]}…")
                if not ok:
                    print(f"     {result.get('message')}")
                    for fragment in result.get("fragments", []):
                        if not fragment["found"]:
                            print(f"     對不上的片段：{fragment['text'][:80]}｜{fragment.get('problem')}")
    print(f"\n共核對 {checked} 段引述，{checked - failed} 段與官方原文逐字一致，{failed} 段不一致。")
    return 1 if failed or not checked else 0


if __name__ == "__main__":
    sys.exit(main())
