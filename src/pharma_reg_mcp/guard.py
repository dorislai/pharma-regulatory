"""入庫前把關：新抓到的資料看起來不對勁時先擋下來等人確認，不讓壞資料被當成「法規改版」存進去。

為什麼需要：紀錄只能新增、不能修改。來源偶爾會回傳不完整的內容（被截斷、格式臨時改變），
如果照單全收，資料庫就會多出「條文被刪掉了」「內文變成空的」這種假的改版，而且永遠留在那裡。

做法：寫入之前，把「這次抓到的」和「上一次存的」比一比。符合下面任何一項，就整個範圍都不寫入，
並回報「可疑，需要人工確認」和原因。這不代表資料一定是錯的——法規真的大幅修訂時也會觸發——
只是程式分辨不出來，所以交給人判斷。人確認屬實之後，用 `pharma-reg-sync --accept-suspicious` 收錄。

全部是固定規則的程式，不使用任何語言模型。
"""

from __future__ import annotations

import re
from typing import Any

from .http import SourceUnavailable

# 這句話會出現在檢查紀錄的開頭；status.json 就是靠它把「可疑」和「連不上」分開記的。
SUSPICIOUS_MARK = "可疑，需要人工確認"

# ── 門檻值 ──────────────────────────────────────────────────────
# 依據：eCFR 官方版本紀錄（2017 年起算，查詢日 2026-12-01）裡 Part 11、58、210、211、312、314、600 的實際異動。

# 上一次有的條文，這次有兩成以上不見了 → 可疑。
# 上述各 Part 從有版本紀錄以來，沒有任何一期移除過條文；資料被截斷時則會一次少掉一大片。
# 會誤判的真實情況：整個 Part 改寫（例如 2026 年 2 月 Part 820 一次移除了 75% 的條文），
# 那種規模的變動本來就值得有人看過再收錄。
MAX_REMOVED_SHARE = 0.20

# 「少了兩成」至少要少 2 條才算數。
# 條文很少的範圍，正常移除一條就會超過兩成（Part 210 只有 3 條，少一條就是 33%）。
# 21 CFR 另有一道更精確的檢查不受這個下限影響：版本紀錄說現行有效、全文裡卻找不到，少一條也會擋。
MIN_REMOVED_TO_FLAG = 2

# 兩次都有的條文裡，超過一半的內文同時不一樣 → 可疑。
# 上述各 Part（不含只有 3 條的 Part 210）同一期最多有 27% 的條文一起異動；
# 來源格式改變或解析出問題時，通常是幾乎每一條都不一樣。門檻取兩者之間。
MAX_CHANGED_SHARE = 0.50

# 「超過一半」至少要有 5 條才算數。
# 條文很少的範圍比例沒有意義：Part 210 只有 3 條，官方紀錄裡就有兩次是一期改了 2 條（67%）。
MIN_CHANGED_TO_FLAG = 5


class SuspiciousData(SourceUnavailable):
    """來源給的資料可疑，這個範圍沒有寫入。

    它是 SourceUnavailable 的一種：對只是要查條文的呼叫端來說，兩者的後果一樣——
    沒辦法確認手上的是不是最新版，只能拿既有的資料並明講。整批同步則會另外標成「可疑」。
    """

    def __init__(self, label: str, reasons: list[str]) -> None:
        self.label = label
        self.reasons = list(reasons)
        super().__init__(f"{SUSPICIOUS_MARK}：{label}這次抓到的資料沒有寫入。" + "；".join(reasons) + "。")


def review(
    previous: dict[str, str] | None,
    incoming: dict[str, tuple[str, str]],
    declared: set[str] | None = None,
) -> list[str]:
    """檢查一個範圍這次抓到的條文。回傳疑點的清單；空清單代表沒有發現問題。

    previous  上一次存的現行條文 {條號: 內文}；第一次收錄時是 None
    incoming  這次抓到的條文 {條號: (標題, 內文)}
    declared  來源另外聲明「現行有效」的條號（eCFR 的版本紀錄）；沒有這種資訊時是 None
    """
    if not incoming:
        before = f"（上一次有 {len(previous)} 條）" if previous else ""
        return [f"來源回傳的內容解析後沒有任何條文{before}"]

    reasons: list[str] = []
    empty = [
        clause for clause, (heading, text) in incoming.items()
        if not text.strip() and "reserved" not in heading.lower()  # 標示為保留（Reserved）的條文本來就沒有內文
    ]
    if empty:
        reasons.append(f"有 {len(empty)} 條的內文是空的（{_brief(empty)}）")

    missing = set(declared or ()) - incoming.keys()
    if missing:
        reasons.append(
            f"來源的版本紀錄列為現行有效的 {len(missing)} 條，在下載到的全文裡找不到（{_brief(missing)}）"
        )

    if previous:
        gone = previous.keys() - incoming.keys()
        if len(gone) >= MIN_REMOVED_TO_FLAG and len(gone) / len(previous) >= MAX_REMOVED_SHARE:
            reasons.append(
                f"上一次的 {len(previous)} 條裡有 {len(gone)} 條不見了（{len(gone) / len(previous):.0%}，"
                f"門檻 {MAX_REMOVED_SHARE:.0%}：{_brief(gone)}）"
            )
        both = previous.keys() & incoming.keys()
        changed = [clause for clause in both if previous[clause] != incoming[clause][1]]
        if len(changed) >= MIN_CHANGED_TO_FLAG and len(changed) / len(both) > MAX_CHANGED_SHARE:
            reasons.append(
                f"兩次都有的 {len(both)} 條裡，有 {len(changed)} 條的內文同時不一樣"
                f"（{len(changed) / len(both):.0%}，門檻 {MAX_CHANGED_SHARE:.0%}）"
            )
    return reasons


def _natural(text: str) -> tuple[tuple[int, Any], ...]:
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in re.findall(r"\d+|\D+", text))


def _brief(clauses: Any, keep: int = 8) -> str:
    """把條號照順序列出來；太多時只列前幾個。"""
    ordered = sorted(clauses, key=_natural)
    shown = "、".join(ordered[:keep])
    return shown if len(ordered) <= keep else f"{shown} …等共 {len(ordered)} 條"
