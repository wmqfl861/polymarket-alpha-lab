"""Render the registered weekly assessment using the counts in its two source archives."""

from polymarket_alpha_lab.papersim.sports_capture_windows import WINDOWS


# Display names used in the published W48 coverage table. The evaluator owns league membership.
LEAGUE_NAMES = {
    "aseanc": "东盟俱乐部赛", "bel1": "比甲", "bkbbl": "德国 BBL", "bkcl": "篮球冠军联赛",
    "bkeurocup": "欧洲篮球杯", "bkfr1": "法国篮甲", "bkfr2": "法国篮乙", "bkligend": "西班牙 ACB",
    "bkseriea": "意大利篮甲", "bkvtb": "VTB 联赛", "bra": "巴西甲", "bun": "德甲", "cbb": "NCAA 男篮",
    "col2": "哥伦比亚乙", "cwbb": "NCAA 女篮", "elc": "英冠", "epl": "英超", "ere": "荷甲",
    "euroleague": "欧洲篮球联赛", "fl1": "法甲", "lal": "西甲", "nba": "NBA", "nor": "挪超",
    "por": "葡超", "scop": "苏超", "sea": "意甲", "tur": "土超", "ucl": "欧冠", "uel": "欧联",
    "uru1": "乌拉圭甲", "uzb1": "乌兹别克超",
}
STATUS = {
    "PASSED": "达标", "BELOW_TARGET": "未达标", "NO_GAMES": "当周无比赛", "INSUFFICIENT_EVIDENCE": "证据不足",
}


def _window_counts(source, window):
    cells = []
    for field in ("books_received", "same_batch_complete"):
        counts = source.get(field)
        value = counts.get(window) if isinstance(counts, dict) else None
        cells.append(str(value) if type(value) is int and value >= 0 else "—")
    return " / ".join(cells)


def render(assessment, archives):
    lines = [
        "# 两个完整 UTC 周的盘口覆盖",
        "",
        f"验收结果为**{STATUS[assessment['status']]}**。逐联赛、逐周的登记目标为 "
        f"{assessment['target_fraction']}。三个时点的数字依次为收到同批盘口的场数与其中齐全的场数。",
    ]
    for week, archive in zip(assessment["weeks"], archives, strict=True):
        label = STATUS[week["status"]]
        lines.extend(("", f"## {week['week_start_utc']} 开始的一周（{label}）", ""))
        if "leagues" not in week:
            lines.append(f"缺少该周可用于验收的封存表（`{week['reason']}`）。")
            continue
        lines.extend((
            f"归档封存于 {week['sealed_at_utc']}。",
            "",
            "| 联赛 | 应采场数 | 首发后 | 前向 | 收盘 | 同场三窗均齐全 | 周判定 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ))
        for league, measured in sorted(week["leagues"].items()):
            cells = [LEAGUE_NAMES.get(league, league)]
            verdict = STATUS[measured["status"]]
            if measured["status"] == "INSUFFICIENT_EVIDENCE":
                cells.extend(["—"] * 5)
                verdict += f"（`{measured['reason']}`）"
            else:
                source = archive["leagues"][league]["leagues"][league]
                cells.append(str(measured["scheduled"]))
                cells.extend(_window_counts(source, window) for window in WINDOWS)
                cells.append(str(measured["all_three_complete"]))
            cells.append(verdict)
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)
