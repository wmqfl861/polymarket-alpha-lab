"""Render the registered weekly assessment using the counts in its two source archives."""

from datetime import UTC, date, datetime, time, timedelta
import json
from pathlib import Path
import subprocess
import sys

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


def fx67_line(week, study_root=None, report=None):
    """Publish the registered eligible count at this closed week's cutoff, independently of coverage."""
    if week < date(2026, 11, 30):
        return ""
    cutoff = datetime.combine(week + timedelta(weeks=1), time(), UTC) - timedelta(microseconds=1)
    if cutoff >= datetime.now(UTC):
        return "FX-67 登记之后已合格场数待周末截止。"
    # The registered FX-67 reader closes its cohort at this UTC deadline.
    cutoff = min(cutoff, datetime(2027, 3, 15, 23, 59, 59, 999999, tzinfo=UTC))
    if study_root is not None:
        command = [sys.executable, "-B", "-m", "tools.analysis.news_forward_fx67", "report",
                   "--study", str(study_root.resolve()), "--as-of", cutoff.isoformat()]
        result = subprocess.run(command, cwd=Path(__file__).resolve().parents[2], capture_output=True)
        if result.returncode:
            raise ValueError("FX-67 registered report failed")
        report = json.loads(result.stdout)
    if report is None:
        return f"FX-67 登记之后已合格场数待核（截至 {cutoff.isoformat()}，缺少该周的研究读回）。"
    # The date and registration bind a portable companion to the same measure and week.
    receipt = Path(__file__).resolve().parents[2] / "docs/paper-sim/research/news-forward-fx67-20261130/publication.json"
    if (not isinstance(report, dict) or report.get("registration_commit") != json.loads(receipt.read_bytes())["registration_commit"]
            or datetime.fromisoformat(report["as_of_utc"]) != cutoff
            or type(report.get("eligible_at_cutoff")) is not int or report["eligible_at_cutoff"] < 0):
        raise ValueError("FX-67 report has a different registration, cutoff or invalid count")
    return f"FX-67 登记之后已合格 {report['eligible_at_cutoff']} 场（截至 {cutoff.isoformat()}）。"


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
