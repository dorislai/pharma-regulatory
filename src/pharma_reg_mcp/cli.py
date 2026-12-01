"""命令列的整批同步：不必開 Claude，也能把法規抓進本機資料庫。

用法（在專案資料夾裡）：
    uv run pharma-reg-sync                       同步全部已登錄的法源
    uv run pharma-reg-sync --source us-21cfr     只同步一個法源
    uv run pharma-reg-sync --source us-21cfr --scope 314    只同步 21 CFR 的某個 Part

做的事情和 MCP 工具 sync_source 完全一樣，只是把結果印成人看的文字。
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from .config import db_path
from .http import HttpClient
from .registry import SOURCES
from .service import RegulationService
from .store import Store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pharma-reg-sync",
        description="把登錄範圍內的法規條文連同版本資訊，整批同步到本機資料庫（只新增、不覆蓋）。",
    )
    parser.add_argument("--source", help=f"只同步這個法源；不指定就同步全部。可用的代號：{'、'.join(SOURCES)}")
    parser.add_argument("--scope", help="（21 CFR）只同步這個 Part，例如 211；要搭配 --source")
    parser.add_argument("--json", action="store_true", help="改為輸出完整的 JSON 結果")
    args = parser.parse_args(argv)

    service = RegulationService(Store(db_path()), HttpClient())
    result = service.sync_source(args.source, args.scope)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(render(result))
    return 0 if result["status"] == "ok" else 1


def render(result: dict[str, Any]) -> str:
    """把同步結果整理成人看的文字。"""
    lines = [f"資料庫：{db_path()}"]
    for item in result.get("results", []):
        source = SOURCES.get(item["source_id"])
        lines.append(f"\n{source.name if source else item['source_id']}（{item['source_id']}）— {item['status']}")
        if item.get("source_last_amended_on"):
            lines.append(f"  來源最後修訂日：{item['source_last_amended_on']}；檢查時間：{item.get('checked_at')}")
        for scope in item.get("scopes", []):
            label = f"Part {scope['scope']}" if scope.get("scope") else "整部法規"
            lines.append(f"  {label}：{scope['message']}")
            if scope.get("added"):
                lines.append(f"    新增：{_brief(scope['added'])}")
            for change in scope.get("changed", []):
                lines.append(
                    f"    變更：{change['clause_id']}"
                    f"（{change['previous_version_date']} → {change['version_date']}）"
                )
            if scope.get("removed"):
                lines.append(f"    移除：{_brief(scope['removed'])}")
        if not item.get("scopes"):
            lines.append(f"  {item.get('message', '')}")
        for warning in item.get("warnings", []):
            lines.append(f"  注意：{warning}")
    lines.append(f"\n{result.get('message', '')}")
    return "\n".join(lines)


def _brief(items: list[str], keep: int = 8) -> str:
    """清單太長時只列前幾個。"""
    shown = "、".join(items[:keep])
    return shown if len(items) <= keep else f"{shown} …等共 {len(items)} 條"


if __name__ == "__main__":
    raise SystemExit(main())
