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
# 這兩條「比例」規則，對 21 CFR 只算官方版本紀錄解釋不了的部分（見下面「收錄整個 Title 21 之後加的規則」）。

# 上一次有的條文，這次有兩成以上不見了 → 可疑。
# 上述各 Part 從有版本紀錄以來，沒有任何一期移除過條文；資料被截斷時則會一次少掉一大片。
# 真實世界裡也有一次少很多的情況：整個 Part 改寫（例如 2026 年 2 月 Part 820 一次移除了 75% 的條文）。
# 21 CFR 有逐條的版本紀錄，官方明講移除的不算在這條規則裡（見下面），所以那種改寫會照實收錄；
# 台灣的官方資料沒有這種紀錄，同樣規模的變動仍然會被擋下來，請人看過再收錄。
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

# ── 收錄整個 Title 21（263 個 Part）之後加的規則 ────────────────────
# 依據：2026-11-30 版的整個 Title 21（8,437 條）與它從 2016-12-31 起算的版本紀錄（15,090 筆）。

# 上面兩條規則只算「官方版本紀錄解釋不了」的部分（只有 21 CFR 有版本紀錄，台灣法規照舊全部都算）：
# - 版本紀錄明講「這一條在某一天移除了」，全文裡也真的沒有 → 是官方的移除，不是抓壞了。
#   整個 Part 被官方改成保留（Reserved）就是這種情況：它會被收錄、列進變更清單，不會擋住其他 Part。
# - 版本紀錄說「這一條有新版本」，內文也真的不一樣 → 是官方的修訂。
# 會被擋下的是對不起來的情況：版本紀錄沒說移除卻不見了、版本日期沒變內文卻不同（來源格式改變、內容被截斷）。

# 沒有內文的條文：這個 Part 新抓到的條文裡，超過四分之一（而且至少 2 條）只有標題、沒有內文 → 可疑。
# 官方的全文裡本來就有一些「只有標題」的條文：動物用藥的 Part 520、522、524、529 共有 43 條是這樣
# （例如 § 520.38 是 520.38a、520.38b 的總標題），其中比例最高的 Part 520 是 9.7%，其次 Part 524 是 6.6%。
# 另有 35 條標示為保留（Reserved），那些本來就沒有內文、不算在內。
# 不論比例：上一次有內文、這次變成空的，一條就擋。
MAX_EMPTY_SHARE = 0.25
MIN_EMPTY_TO_FLAG = 2

# 整個 Title 的檢查（在下載全文之前，先看版本紀錄本身對不對勁；不對勁就整個 Title 都不寫入）：
# 上一次有的條文，在這次的版本紀錄裡不見了、版本紀錄又沒有說它被移除 → 正常應該是 0。
# 取「至少 20 條，而且超過上一次總數的 2%」：留一點空間給來源的小誤差，但少掉一大片一定擋得住。
TITLE_MAX_UNEXPLAINED_GONE_SHARE = 0.02
TITLE_MIN_UNEXPLAINED_GONE = 20
# 上一次有的條文裡，超過一半同時換了版本日期（至少 100 條）→ 來源可能整批重編了版本紀錄，先請人看過。
# 版本紀錄裡單一期異動最多的一次，動到的條文不到整個 Title 的一成。
TITLE_MAX_REDATED_SHARE = 0.50
TITLE_MIN_REDATED = 100
# 下載到的全文，條文數不到版本紀錄所列現行條文的八成 → 全文不完整，整個 Title 都不寫入。
TITLE_MIN_TEXT_SHARE = 0.80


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
    *,
    removed_officially: set[str] | None = None,
    revised_officially: set[str] | None = None,
) -> list[str]:
    """檢查一個範圍這次抓到的條文。回傳疑點的清單；空清單代表沒有發現問題。

    previous  上一次存的現行條文 {條號: 內文}；第一次收錄時是 None
    incoming  這次抓到的條文 {條號: (標題, 內文)}
    declared  來源另外聲明「現行有效」的條號（eCFR 的版本紀錄）；沒有這種資訊時是 None
    removed_officially  來源的版本紀錄明講「已經移除」的條號；沒有這種資訊時是 None（不見的全部都算）
    revised_officially  來源的版本紀錄說「有新版本」的條號；沒有這種資訊時是 None（不一樣的全部都算）
    """
    if not incoming:
        if previous and removed_officially is not None and previous.keys() <= removed_officially:
            return []  # 上一次的每一條，版本紀錄都明講移除了：整個範圍被官方清空（例如整個 Part 改成保留）
        before = f"（上一次有 {len(previous)} 條）" if previous else ""
        return [f"來源回傳的內容解析後沒有任何條文{before}"]

    reasons: list[str] = []
    empty = [
        clause for clause, (heading, text) in incoming.items()
        if not text.strip() and "reserved" not in heading.lower()  # 標示為保留（Reserved）的條文本來就沒有內文
    ]
    emptied = [clause for clause in empty if previous and previous.get(clause, "").strip()]
    if emptied:
        reasons.append(f"有 {len(emptied)} 條上一次有內文、這次變成空的（{_brief(emptied)}）")
    blank = [clause for clause in empty if clause not in emptied]
    if len(blank) >= MIN_EMPTY_TO_FLAG and len(blank) / len(incoming) > MAX_EMPTY_SHARE:
        reasons.append(
            f"這次的 {len(incoming)} 條裡有 {len(blank)} 條只有標題、沒有內文"
            f"（{len(blank) / len(incoming):.0%}，門檻 {MAX_EMPTY_SHARE:.0%}：{_brief(blank)}）"
        )

    missing = set(declared or ()) - incoming.keys()
    if missing:
        reasons.append(
            f"來源的版本紀錄列為現行有效的 {len(missing)} 條，在下載到的全文裡找不到（{_brief(missing)}）"
        )

    if previous:
        # 版本紀錄明講移除的、明講有新版本的，是官方的變動，不算疑點；只算解釋不了的
        gone = (previous.keys() - incoming.keys()) - (removed_officially or set())
        if len(gone) >= MIN_REMOVED_TO_FLAG and len(gone) / len(previous) >= MAX_REMOVED_SHARE:
            unexplained = "，而且來源的版本紀錄沒有說它們被移除" if removed_officially is not None else ""
            reasons.append(
                f"上一次的 {len(previous)} 條裡有 {len(gone)} 條不見了{unexplained}（{len(gone) / len(previous):.0%}，"
                f"門檻 {MAX_REMOVED_SHARE:.0%}：{_brief(gone)}）"
            )
        both = previous.keys() & incoming.keys()
        changed = [
            clause for clause in both
            if previous[clause] != incoming[clause][1] and clause not in (revised_officially or set())
        ]
        if len(changed) >= MIN_CHANGED_TO_FLAG and len(changed) / len(both) > MAX_CHANGED_SHARE:
            unexplained = "，而且來源的版本紀錄沒有說它們有新版本" if revised_officially is not None else ""
            reasons.append(
                f"兩次都有的 {len(both)} 條裡，有 {len(changed)} 條的內文同時不一樣{unexplained}"
                f"（{len(changed) / len(both):.0%}，門檻 {MAX_CHANGED_SHARE:.0%}）"
            )
    return reasons


def review_title(
    previous: set[str],
    current: set[str],
    removed_officially: set[str],
    redated: set[str],
) -> list[str]:
    """（21 CFR 整個 Title）下載全文之前，先看這次的版本紀錄本身對不對勁。回傳疑點；空清單代表沒有問題。

    previous  上一次存的全部現行條號（第一次收錄時是空的）
    current   這次的版本紀錄列為現行有效的條號
    removed_officially  版本紀錄明講已經移除的條號
    redated   兩次都有、但版本日期和上一次存的不一樣的條號
    """
    if not previous:
        return [] if current else ["來源的版本紀錄裡沒有任何現行條文"]
    if not current:
        return [f"來源的版本紀錄裡沒有任何現行條文（上一次有 {len(previous):,} 條）"]
    reasons: list[str] = []
    gone = (previous - current) - removed_officially
    if len(gone) >= TITLE_MIN_UNEXPLAINED_GONE and len(gone) / len(previous) > TITLE_MAX_UNEXPLAINED_GONE_SHARE:
        reasons.append(
            f"上一次的 {len(previous):,} 條裡有 {len(gone):,} 條不在這次的版本紀錄裡，版本紀錄也沒有說它們被移除"
            f"（{len(gone) / len(previous):.0%}，門檻 {TITLE_MAX_UNEXPLAINED_GONE_SHARE:.0%}：{_brief(gone)}）"
        )
    if len(redated) >= TITLE_MIN_REDATED and len(redated) / len(previous) > TITLE_MAX_REDATED_SHARE:
        reasons.append(
            f"上一次的 {len(previous):,} 條裡有 {len(redated):,} 條同時換了版本日期"
            f"（{len(redated) / len(previous):.0%}，門檻 {TITLE_MAX_REDATED_SHARE:.0%}）"
        )
    return reasons


def review_title_text(declared: int, found: int) -> list[str]:
    """（21 CFR 整個 Title）下載到的全文完不完整：條文數和版本紀錄所列的現行條文數差太多就擋。"""
    if declared and found < declared * TITLE_MIN_TEXT_SHARE:
        return [
            f"下載到的全文裡只有 {found:,} 條，版本紀錄列為現行有效的有 {declared:,} 條"
            f"（不到 {TITLE_MIN_TEXT_SHARE:.0%}）"
        ]
    return []


def _natural(text: str) -> tuple[tuple[int, Any], ...]:
    return tuple((0, int(part)) if part.isdigit() else (1, part) for part in re.findall(r"\d+|\D+", text))


def _brief(clauses: Any, keep: int = 8) -> str:
    """把條號照順序列出來；太多時只列前幾個。"""
    ordered = sorted(clauses, key=_natural)
    shown = "、".join(ordered[:keep])
    return shown if len(ordered) <= keep else f"{shown} …等共 {len(ordered)} 條"
