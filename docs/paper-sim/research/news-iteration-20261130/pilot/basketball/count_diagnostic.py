"""Prequential evaluation of one coarse hypothesis on the local deidentified export.

The only fitted term is a nonnegative slope for listed-away-Out minus listed-home-Out.
Each Eastern day's coefficient is frozen before its first captured pregame prediction.
"""
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import math

HERE=Path(__file__).resolve().parent
ET=ZoneInfo("America/New_York")


def logit_offset(p, beta, x):
    score=math.log(p/(1-p))+beta*x
    return 1/(1+math.exp(-score))


def slope(prior):
    # Unit L2 penalty for a single raw-count coefficient, with no intercept or tuning.
    def derivative(b):
        return b+sum(row["x"]*(logit_offset(row["base"],b,row["x"])-row["win"]) for row in prior)
    if derivative(0)>=0:return 0.0
    lo,hi=0,1
    while derivative(hi)<0:hi*=2
    for _ in range(64):
        mid=(lo+hi)/2
        if derivative(mid)<0:lo=mid
        else:hi=mid
    return (lo+hi)/2


def performance(rows):
    def score(which):
        if not rows:return None
        pairs=[(r[which],r["win"]) for r in rows]
        return {"brier":sum((p-y)**2 for p,y in pairs)/len(pairs),
                "log_loss":-sum(math.log(p if y else 1-p) for p,y in pairs)/len(pairs)}
    return {"games":len(rows),"baseline":score("base"),"listed_out_offset":score("adjusted")}


def main():
    source=json.loads((HERE/"forward-coverage.json").read_bytes())
    dates=defaultdict(list)
    for g in source["nba_forward_public_game_rows"]:
        assert g["valid_base_by_same_cut"] and g["clean_news_before_first_forward"]
        tip=datetime.fromisoformat(g["tip_utc"])
        captured=datetime.fromisoformat(g["first_forward_utc"])
        news=datetime.fromisoformat(g["news_observed_at"])
        assert news<=captured<tip
        final=None
        last=[]
        for name,clock in (("clocked_final","observed_at"),("settled_pair","settled_at")):
            if name not in g:continue
            event=g[name]
            label=int(event["home_score"]>event["away_score"])
            if final is not None:assert final==label
            final=label
            last.append(datetime.fromisoformat(event[clock]))
        assert final is not None and tip<min(last)
        n=g["listed_out_by_side"]
        dates[str(tip.astimezone(ET).date())].append({
            "day":str(tip.astimezone(ET).date()),"id":g["espn_game"],"base":g["first_forward_home_p"],
            "cut":captured,"outcome_clock":min(last),"win":final,"both":g["teams_with_listed_status"]==2,
            "x":n["away"]-n["home"]})
    warmup=sorted(dates)[0]
    past=[]; tested=[]; by_day=[]
    for day,batch in sorted(dates.items()):
        cutoff=min(r["cut"] for r in batch)
        train=[r for r in past if r["both"] and r["outcome_clock"]<cutoff]
        assert all(r["day"]<day for r in train)
        if day!=warmup:
            beta=slope(train)
            different=[]
            for r in batch:
                r["adjusted"]=logit_offset(r["base"],beta,r["x"]) if r["both"] else r["base"]
                different.append(r)
                tested.append(r)
            by_day.append({"day_ET":day,"training_outcomes_known":len(train),"earliest_cut":cutoff.isoformat(),
                           "largest_train_result_clock":max(r["outcome_clock"] for r in train).isoformat() if train else None,
                           "fitted_nonnegative_slope":beta,"evaluable_games_this_day":sum(r['both'] for r in batch),
                           "scores":performance([r for r in different if r["both"]])})
        past.extend(batch)
    compared=[r for r in tested if r["both"]]
    out={"research_question":"Whether a simple count of listed ESPN Out rows, regardless of player identity or role, improves an existing home probability; predictive association only.",
         "formula":"logit(p_shadow)=logit(p0)+beta*(away listed Out minus home listed Out). beta>=0. Training loss=sum(log loss)+beta^2/2; only prior dates with outcome published before the current block's earliest prediction. First Eastern date used only as warm-up, and no parameter search.",
         "cohort":len(past),"warm_up_day_ET":warmup,"warm_up_games":len(dates[warmup]),"out_of_sample_dates":len(by_day),
         "with_bilateral_lists_on_all_dates":sum(r['both'] for r in past),"tested_complete_both_sides":performance(compared),
         "tested_all_including_no_change_if_one_sided":performance(tested),
         "different_out_of_sample_probabilities_on_complete":sum(abs(r["adjusted"]-r["base"])>1e-9 for r in compared),
         "days":by_day}
    (HERE/"count-diagnostic.json").write_text(json.dumps(out,indent=2,sort_keys=True)+"\n")
    print(json.dumps({k:v for k,v in out.items() if k!="days"},indent=2))


if __name__=="__main__":main()
