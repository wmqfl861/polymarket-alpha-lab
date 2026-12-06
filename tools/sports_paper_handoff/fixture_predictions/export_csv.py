"""Export the predictions command's JSON as a per-fixture CSV in Beijing time."""
import csv
from datetime import datetime
import json
import sys
from zoneinfo import ZoneInfo


BASIS = {
    "team_model": "球队模型", "attached_team_model": "现役球队模型",
    "registered_research_forecast": "已登记研究模型", "archived_team_model": "封存球队模型输入",
    "archived_registered_research_forecast": "封存研究预测",
    "reconstructed_registered_research_forecast": "按封存原件重建的研究预测",
    "retained_pregame_model": "留存赛前球队预测", "retained_forward_model": "留存前向模型",
    "sealed_pregame_research": "赛后整理的赛前零元研究预测",
    "market_reference": "市场隐含概率", "unavailable": "暂无可核概率",
    "epl_score_research": "英超比分研究概率（0 元）", "verified_domestic_team_model": "经独立赛历核实的现役球队模型",
    "pitchapi_research_xg": "含 PitchAPI 射门 xG 的十变体研究概率（0 元）",
}
REASONS = {
    "independent_fixture_missing": "缺可核对的独立比赛或球队标识",
    "fotmob_unavailable": "赛历或首发来源不可用", "before_formal_review_window": "正式复核尚未开窗",
    "no_completed_formal_review": "尚无已完成的正式判断", "research_only": "当前只供研究",
    "outside_registered_models": "仅发现赛程，尚无登记模型",
    "market_reference_only": "只有市场参考", "scheduled_team_time_identity_unverified": "两队身份与开赛时间未核齐",
    "team_history_sparse": "一方或双方历史样本不足", "college_forecast_missing": "暂无已核实的大学篮球预测",
    "no_recorded_pregame_decision": "未查到当时的正式评估", "no_retained_pregame_forecast": "未查到留存的赛前预测",
    "registered_model_current_ratings": "按最新已封存赛果重算", "gamma_full_game_bid_ask_midpoints": "同批全场买卖中点",
    "formal_paper_record": "有正式模拟记录", "fixture_not_pregame": "比赛已不在赛前状态",
    "team_model_missing": "缺当场球队模型输入", "research_forecast_missing": "缺当场登记研究模型输入",
    "epl_score_research_only": "比分研究只供查询，现役 xG 模型仍缺输入",
    "team_history_unverified": "训练期内本队有未核实赛果", "conflicting_scores": "来源比分冲突",
    "final_score_missing": "缺常规时间终场比分", "score_source_unverified": "比分来源或发布时钟无法核实",
    "calendar_source_paused": "赛历来源已暂停", "expired_source_http_receipt": "来源收件已过期",
    "unmatched_pair": "双方球队未匹配", "unplayed_unverified": "待开赛状态未核实",
    "reschedule_not_verified": "改期情况未核实", "no_verified_calendar_source": "该联赛暂无合格备选赛历",
    "missing_current_revision_evidence": "缺当前赛历版本的依据", "current_revision_evidence_expired": "版本核验已过期",
    "snapshot_not_received": "尚未收到备选赛历", "snapshot_unverified": "备选赛历未通过核验",
    "thresholds_unmet": "已核查的方向未达到入场门槛", "model_forecast_missing": "缺复核时点可核实的正式模型",
    "lineups_unconfirmed": "首发尚未确认", "news_unknown": "赛前新闻状态未知",
    "team_model_history_incomplete": "近期 xG 或上季基线缺失", "team_model_registered_xg_missing": "正式模型缺原口径 xG",
    "pitchapi_xg_research_only": "替代来源的 xG 只供研究", "calendar_unavailable": "赛历来源不可用",
    "pitchapi_unavailable": "PitchAPI 取证未完成", "independent_fixture_unmatched": "独立赛历未匹配",
    "team_model_computation_error": "球队模型计算出错", "pitchapi_research_model_error": "研究模型计算出错",
    "lineup_source_paused": "正式人员数据来源已暂停", "source_state_unavailable": "无法核实来源当前状态",
    "formal_model_unavailable": "本次正式复核缺可用球队模型",
}
DECISIONS = {
    "recommended": "正式模拟推荐", "previously_recommended": "此前有正式模拟推荐",
    "not_recommended": "不推荐", "insufficient_data": "数据不足",
    "partial_evidence": "证据不完整", "blocked": "流程阻塞",
    "awaiting_evaluation": "待评估", "evaluation_incomplete": "评估未完成",
    "not_evaluated": "尚未评估",
    "research_only": "仅研究", "outside_model_scope": "未纳入模型范围",
    "fixture_unavailable": "赛事不可用",
}
STAGES = {
    "formal_model_decision": "正式模型决策", "fixture_status": "赛程状态",
    "formal_review": "正式复核", "formal_review_window": "正式复核窗口",
    "model_scope": "模型范围", "current_team_model": "现役球队模型输入",
    "model_input_source": "模型数据采集", "source_acquisition": "数据采集",
    "t90": "赛前 90 分钟复核", "t30": "赛前 30 分钟复核",
    "research_forecast": "研究预测", "team_model": "球队模型输入",
    "fixture_identity": "赛事身份核验",
}
COVERAGE = {
    "evaluated": "已完成评估", "source_gap": "来源缺口",
    "partial_evidence": "部分证据", "missing_inputs": "输入缺失",
    "not_evaluated": "未评估", "not_started": "尚未开始",
    "out_of_scope": "范围外", "research_only": "仅研究",
    "not_applicable": "不适用", "blocked": "阻塞", "failed": "失败", "error": "错误",
}


def beijing(value):
    return datetime.fromisoformat(value).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S") if value else ""


def label(value):
    return REASONS.get(value, value or "")


def calendar_columns(calendar):
    primary = calendar.get("primary") or {}
    state = {"active": "采集开启", "paused": "已暂停", "unavailable": "状态未核实"}.get(primary.get("status"), "")
    if primary.get("http_status") is not None:
        state = f"{state}（HTTP {primary['http_status']}）"
    sources = []
    for name, source in sorted(calendar.get("sources", {}).items()):
        title = {"openfootball": "OpenFootball", "openligadb": "OpenLigaDB"}.get(name, name)
        status = {"fresh": "当期合格", "historical": "仅供历史核对", "unchecked": "未核实"}.get(source.get("state"), "未核实")
        details = [label(reason) for reason in source.get("reasons", ())]
        received = (source.get("receipt") or {}).get("http_received_at")
        if received:
            details.append("来源实收 " + beijing(received))
        sources.append(f"{title} {status}" + (f"（{'，'.join(details)}）" if details else ""))
    return [state, beijing(primary.get("since_utc")), "；".join(sources) or label(calendar.get("reason"))]


def export(report, stream):
    writer = csv.writer(stream)
    writer.writerow(["核对时间（北京）", "开赛时间（北京）", "运动", "联赛", "主队", "客队", "范围", "预测依据",
                     "主胜%", "平局%", "客胜%", "大2.5球%", "小2.5球%", "模型版本", "输入或行情时间（北京）",
                     "市场参考有效至（北京）", "正式结论", "决策阶段", "评估覆盖", "正式原因",
                     "预测缺项或来源说明", "最近一次市场核查",
                     "最近已过期概率",
                     "零元重点方向", "平台回执", "比赛编号", "修订", "完赛状态", "主队终场得分", "客队终场得分",
                     "赛果依据", "赛果取证时间（北京）", "赛果补记时间（北京）", "赛果来源缺项", "研究赛果跟踪",
                     "比分研究发布时间（北京）", "比分研究缺哪场赛果", "联赛代码", "重点盘口", "重点含费十进制赔率",
                     "重点报价（北京）", "重点报价截止（北京）", "重点报价状态",
                     "主赛历状态", "暂停起始（北京）", "备选赛历核验与实收（北京）",
                     "备选来源首发状态", "主队首发人数", "客队首发人数", "阵容收件（北京）", "发现或采集说明"])
    for row in report["fixtures"]:
        forecast, decision = row["forecast"], row["decision"]
        probabilities = forecast["probabilities"]
        models = forecast.get("models", [])
        primary = next((m for m in models if m.get("probabilities") == probabilities), {})
        at = forecast.get("quoted_at") or forecast.get("observed_at") or primary.get("observed_at")
        outcome = DECISIONS.get(decision["status"], decision["status"])
        watch = row.get("zero_stake_watch", {})
        previous = row.get("last_available_forecast") or {}
        previous_values = previous.get("probabilities")
        watch_state = {"accepted": "平台已受理", "unconfirmed": "平台受理未确认",
                       "no_submission_at_cutoff": "截至本次核对尚无交寄"}.get(watch.get("platform_state"), "")
        final = row.get("final_result", {})
        score = forecast.get("score_reference") or {}
        tracking = row.get("research_result_tracking", {})
        result_state = {"not_started": "尚未开赛", "no_verified_final": "尚无可核终场比分",
                        "final": "已核实终场", "conflict": "终场比分来源冲突",
                        "archive_unavailable": "研究归档暂不可用", "archive_invalid": "研究原件未通过核验",
                        "scheduled": "来源仍列为待开赛", "in_progress": "比赛进行中",
                        "no_binding": "缺赛前比赛或双方身份绑定", "source_failure": "赛果来源不可用",
                        "cancelled": "已取消", "postponed": "已延期"}.get(final.get("state"), "")
        causes = dict.fromkeys(label(c) for c in [forecast.get("team_model_reason"), forecast.get("reason"),
                               score.get("reason"),
                               forecast.get("research_archive_reason"), forecast.get("archive_reason")] if c)
        causes.update(dict.fromkeys(label(code) for code in decision.get("reason_codes", [])))
        failure = decision.get("source_failure")
        if failure:
            causes[" ".join(str(value) for value in (
                failure["provider"], failure.get("category"), failure.get("http_status"), beijing(failure.get("observed_at"))
            ) if value)] = None
        lineup = row.get("lineup_observation", {})
        lineup_label = {"confirmed": "双方已确认", "predicted": "双方预测首发", "partial": "部分阵容证据",
                        "unpublished": "尚未发布", "unconfirmed": "首发待确认", "source_error": "阵容取证失败"}
        writer.writerow([beijing(report["as_of"]), beijing(row["kickoff"]), {"football": "足球", "basketball": "篮球"}[row["sport"]],
                         row.get("league_name") or row["league"], row["home"], row["away"], "参考或建模" if row["scope"] == "reference" else "仅发现赛程",
                         BASIS.get(forecast["basis"], forecast["basis"]) + ("（仅部分方向）" if forecast.get("partial") else ""),
                         *(f"{100 * probabilities[k]:.2f}" if k in probabilities else ""
                           for k in ("home", "draw", "away", "over_2_5", "under_2_5")),
                         " / ".join(m["model_version"] for m in models if m.get("model_version")) or forecast.get("model_version", ""),
                         beijing(at), beijing((forecast.get("market_reference") or {}).get("valid_until")
                                               if forecast["basis"] == "epl_score_research" else forecast.get("valid_until")),
                         outcome, STAGES.get(decision.get("stage"), decision.get("stage", "")),
                         COVERAGE.get(decision.get("coverage"), decision.get("coverage", "")),
                         label(decision["reason"]), "；".join(causes),
                         row.get("market_check", {}).get("reason", ""),
                         json.dumps({"observed_at": previous.get("quoted_at") or previous.get("observed_at"),
                                     "probabilities": previous_values}, ensure_ascii=False) if previous_values else "",
                         watch.get("direction", ""),
                         watch_state, row["fixture_id"], row["revision"], result_state,
                         final.get("home_score", ""), final.get("away_score", ""),
                         final.get("basis") or " / ".join(final.get("sources", [])),
                         beijing(final.get("observed_at")), beijing(final.get("recorded_at")),
                         " / ".join(dict.fromkeys(reason for reason in
                             [final.get("reason"), *(issue["reason"] for issue in final.get("source_issues", []))]
                             if reason)), tracking.get("description", ""), beijing(score.get("published_at")),
                         "；".join(f"{g['home']} – {g['away']}（{'、'.join(label(r) for r in g['reasons'])}）"
                                  for g in score.get("missing", [])), row["league"], watch.get("market_label", ""),
                         f"{watch['decimal_odds_with_fee']:.3f}" if "decimal_odds_with_fee" in watch else "",
                         beijing(watch.get("quoted_at")), beijing(watch.get("valid_until")),
                         {"current": "有效", "expired": "已过期", "unverified": "时刻未核实"}.get(watch.get("quote_state"), ""),
                         *calendar_columns(row.get("approved_calendar") or {}), lineup_label.get(lineup.get("status"), ""),
                         lineup.get("home", {}).get("starter_count", ""), lineup.get("away", {}).get("starter_count", ""),
                         beijing(lineup.get("observed_at")), row.get("discovery_reason", "")])


if __name__ == "__main__":
    export(json.load(sys.stdin), sys.stdout)
