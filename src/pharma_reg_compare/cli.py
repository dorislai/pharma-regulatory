"""命令列：拿一份文件跑完比對流程，不需要任何對話。

用法（在專案資料夾裡）：
    uv run pharma-reg-compare 文件.md --brain fake
    uv run pharma-reg-compare 文件.md --brain fake --agency FDA --note "這份只供外銷美國"
    uv run pharma-reg-compare 文件.md --estimate            只估算會呼叫模型幾次，不呼叫任何模型

--brain 一定要指定，沒有預設值：
    fake       示範用的假大腦。固定規則、完全離線、不花錢；判定不是真的。
    anthropic  真的語言模型。需要環境變數 ANTHROPIC_API_KEY 與選用的相依套件，**會產生費用**。

結束碼：0 完成（報告裡可能有需要人工確認的項目）；1 流程無法完成；2 參數有問題。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import estimate as estimating
from . import pipeline
from .brain import BrainError, FakeBrain
from .corpus import Corpus, CorpusError
from .pipeline import Job, PipelineError
from .report import render_markdown
from .settings import SettingsError, load_settings


def _agencies(values: list[str] | None) -> tuple[str, ...] | None:
    """--agency 可以寫好幾次，也可以用逗號分開。auto（或沒寫）代表由大腦從文件判斷。"""
    codes = [part.strip() for value in values or [] for part in value.split(",") if part.strip()]
    if not codes or [code.lower() for code in codes] == ["auto"]:
        return None
    if any(code.lower() == "auto" for code in codes):
        raise PipelineError("--agency 的 auto 不能和指定的機構一起用。")
    return tuple(code.upper() for code in codes)


def pick_engine(choice: str):
    """決定用什麼把六個步驟串起來。auto：有裝 LangGraph 就用它，沒有就用普通的 Python。"""
    if choice == "plain":
        return pipeline.run
    try:
        from . import graph
    except ImportError as exc:
        if choice == "langgraph":
            raise PipelineError("沒有安裝 LangGraph。請先執行：uv sync --extra agent（或改用 --engine plain）") from exc
        return pipeline.run
    return graph.run


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pharma-reg-compare",
        description="拿一份文件對照法規，跑完固定的六個步驟，輸出比對報告。過程不需要對話。",
    )
    parser.add_argument("document", metavar="文件", help="要比對的文件（純文字或 Markdown，UTF-8）")
    parser.add_argument("--brain", choices=("fake", "anthropic"),
                        help="用哪個大腦做判定。必填，沒有預設值：fake 不花錢但判定不是真的；anthropic 是真的模型，會產生費用")
    parser.add_argument("--agency", action="append", metavar="機構",
                        help="送審機構：auto（預設，由大腦從文件判斷）或直接指定，例如 FDA、TFDA；可以寫好幾次")
    parser.add_argument("--note", default="", metavar="文字",
                        help="補充說明：給判定參考的背景，例如「這份只在台灣販售」。它不是指令，不能改變判定規則")
    parser.add_argument("--note-file", metavar="檔案", help="從檔案讀補充說明（和 --note 擇一）")
    parser.add_argument("--out", default="compare-output", metavar="資料夾", help="報告要寫到哪個資料夾（預設 compare-output）")
    parser.add_argument("--data", default="data", metavar="資料夾", help="法規快照的位置（預設是專案的 data）")
    parser.add_argument("--config", metavar="檔案", help="流程設定檔（預設用內建的 pipeline.toml）")
    parser.add_argument("--engine", choices=("auto", "plain", "langgraph"), default="auto",
                        help="用什麼把步驟串起來：auto（有裝 LangGraph 就用）、plain（普通的 Python）、langgraph")
    parser.add_argument("--estimate", action="store_true", help="只估算會呼叫模型幾次、每次多大；不呼叫任何模型，也不寫報告")
    parser.add_argument("--quiet", action="store_true", help="不逐行印出進度")
    args = parser.parse_args(argv)
    if args.note and args.note_file:
        parser.error("--note 和 --note-file 只能用一個。")
    if not args.estimate and args.brain is None:
        parser.error(
            "必須用 --brain 指定大腦，沒有預設值：fake（示範用的假大腦，不花錢，判定不是真的）"
            "或 anthropic（真的語言模型，會產生費用）。"
        )

    try:
        settings = load_settings(args.config)
        path = Path(args.document)
        try:
            text = path.read_bytes().decode("utf-8-sig")
        except OSError as exc:
            raise PipelineError(f"讀不到文件 {path.name}：{exc.strerror or exc}") from exc
        except UnicodeDecodeError as exc:
            raise PipelineError(f"{path.name} 不是 UTF-8 的純文字檔。目前只支援純文字與 Markdown。") from exc
        note = Path(args.note_file).read_text(encoding="utf-8") if args.note_file else args.note
        agencies = _agencies(args.agency)
        corpus = Corpus(args.data)

        if args.estimate:
            unknown = [code for code in agencies or () if code not in settings.agencies]
            if unknown:
                raise PipelineError(f"指定的送審機構「{'、'.join(unknown)}」不在設定檔裡。")
            print(estimating.render(estimating.estimate(settings, corpus, text, note, agencies)))
            return 0

        if args.brain == "fake":
            brain = FakeBrain()
        else:
            from .brain_langchain import build_anthropic_brain

            brain = build_anthropic_brain(settings)
        job = Job(
            document_name=path.name, document_text=text, settings=settings, brain=brain, corpus=corpus,
            note=note, agencies=agencies,
            on_event=(lambda event: None) if args.quiet else (lambda event: print(event.line(), file=sys.stderr)),
        )
        report = pick_engine(args.engine)(job)
    except (SettingsError, CorpusError, PipelineError, BrainError) as exc:
        print(f"無法完成比對：{exc}", file=sys.stderr)
        return 1

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    written = [out / f"{path.stem}.compare-report.json"]
    written[0].write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if settings.write_markdown:
        written.append(out / f"{path.stem}.compare-report.md")
        written[1].write_text(render_markdown(report), encoding="utf-8")

    summary = report["summary"]
    print("比對完成。")
    for warning in report["warnings"]:
        print(f"⚠️ {warning}")
    print("、".join(f"{verdict} {count}" for verdict, count in summary["by_verdict"].items())
          + f"；引述核對未通過 {summary['quote_check_failed']} 筆；判定失敗 {summary['judgement_failed_clauses']} 條")
    for item in written:
        print(f"報告：{item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
