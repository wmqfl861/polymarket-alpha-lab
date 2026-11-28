"""The fixed WP-P5 two-season scoring functions used by the November cup export.

Only the historically selected fits are scored here. The original coefficient
search, fit-cache writer and optimization CLI are outside this replay.
"""

import importlib.util
import json
import math
import re
import sys
import unicodedata
from hashlib import sha256
from pathlib import Path

MIRROR = Path(__file__).resolve().parents[2] / "docs/paper-sim/server-mirror/tools"


def _load_math(name, expected_digest):
    path = MIRROR / (name + ".py")
    if sha256(path.read_bytes()).hexdigest() != expected_digest:
        raise ValueError("Historical cup mathematics digest mismatch: " + name)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fls = _load_math(
    "fit_league_strength",
    "1e5a3b55e985d3ec97d1174ab1a6811a4d5b5f5f7ac6576d6c0c13c912cb19a8",
)
be = _load_math(
    "backtest_euro", "436fec4c7e99edfd0c917299f85e06164cbed158fb1a31415eb0ccc4d699862b"
)


def norm_date(s):
    """'2025-09-16T16:45Z' or '2025-08-16 11:30:00' -> '2025-09-16T16:45'."""
    return s.strip().replace("Z", "")[:16].replace(" ", "T")


def mult_asof(D, histories):
    """Season-to-date club multipliers using ONLY 2025/26 matches dated < D.
    Same definition as fls.load_multipliers (alpha = club xG/g over the
    team-equal league mean; delta likewise for xGA/g). Teams with 0 prior
    games are omitted (callers treat them as 1.0/1.0 fallback)."""
    mult = {}
    for lg, teams in histories.items():
        per = []
        for title, h in teams:
            sxg = sxa = 0.0
            n = 0
            for dt, xg, xga in h:
                if dt >= D:
                    break  # sorted
                sxg += xg
                sxa += xga
                n += 1
            per.append((title, sxg, sxa, n))
        played = [p for p in per if p[3] > 0]
        if not played:
            continue
        m_att = sum(p[1] / p[3] for p in played) / len(played)
        m_def = sum(p[2] / p[3] for p in played) / len(played)
        for title, sxg, sxa, n in per:
            if n > 0:
                mult[title] = {
                    "league": lg,
                    "alpha": (sxg / n) / m_att,
                    "delta": (sxa / n) / m_def,
                    "games": n,
                }
    return mult


def load_histories(path, season):
    """The FotMob and Understat archives use the same league-season history shape."""
    d = json.loads(path.read_bytes())
    out = {}
    for lg in fls.BIG5:
        blk = d[f"{lg}_{season}"]
        teams = blk["teams"]
        lst = []
        for tid in sorted(teams, key=lambda k: (teams[k]["title"], k)):
            t = teams[tid]
            h = sorted(
                (norm_date(m["date"]), float(m["xG"]), float(m["xGA"]))
                for m in t["history"]
                if m.get("date")
            )
            lst.append((t["title"], h))
        out[lg] = lst
    return out


EVAL_SEASONS = ["2024-25", "2025-26"]


FIRST_EVAL_DAY = {"2024-25": "2024-09-17", "2025-26": "2025-09-16"}


SEASON_CUTOFFS = [("2024-07-01", "2023"), ("2025-07-01", "2024")]


BIG5 = set(fls.BIG5)


BRIDGE_CLAMP = be.BRIDGE_CLAMP


ALIAS_TO_FOTMOB = {
    ("Bundesliga", "RasenBallsport Leipzig"): "rb leipzig",
    ("Bundesliga", "Bayern Munich"): "bayern munchen",  # FotMob 'Bayern München'
}


def norm_title(s):
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return " ".join(t for t in s.split() if not t.isdigit())


class TitleResolver:
    """Resolve (league, league_map key) -> FotMob title for ONE league-season.

    Order: exact normalized match -> unique token-subset match -> explicit
    alias fragment (must be unique) -> unresolved (fail-closed listing).
    """

    def __init__(self, lg, titles):
        self.lg = lg
        self.titles = list(titles)
        self.by_norm = {}
        for t in sorted(self.titles):
            self.by_norm.setdefault(norm_title(t), []).append(t)
        self.audit = {}

    def resolve(self, key):
        if key in self.audit:
            return self.audit[key][0]
        n = norm_title(key)
        hit, method = None, None
        if len(self.by_norm.get(n, [])) == 1:
            hit, method = self.by_norm[n][0], "exact"
        if hit is None:
            toks = set(n.split())
            subs = []
            for cand_norm, cvals in self.by_norm.items():
                if len(cvals) != 1:
                    continue
                ctoks = set(cand_norm.split())
                if toks and (toks <= ctoks or ctoks < toks):
                    subs.append(cvals[0])
            subs = sorted(set(subs))
            if len(subs) == 1:
                hit, method = subs[0], "subset"
        if hit is None and (self.lg, key) in ALIAS_TO_FOTMOB:
            frag = ALIAS_TO_FOTMOB[(self.lg, key)]
            cands = sorted({t for t in self.titles if frag in norm_title(t)})
            if len(cands) == 1:
                hit, method = cands[0], "alias"
        self.audit[key] = (hit, method)
        return hit


class MultSources:
    """Kickoff -> legal season-to-date multiplier dict, per the source map.
    sources: {'2023': 'fotmob'|'placeholder', '2024': same, '2025':
    'understat'|'fotmob'|'placeholder'}.
    key_map: {(season, league): {league_map key -> FotMob title}} - the
    multiplier dicts from FotMob histories are keyed by FOTMOB titles, so
    every lookup key (an Understat/league_map name) must be translated for
    fotmob seasons (Understat lookups need no translation)."""

    def __init__(self, sources, fm_hist=None, understat_hist=None, key_map=None):
        self.sources = dict(sources)
        self.fm = dict(fm_hist or {})
        self.us = understat_hist
        self.key_map = key_map or {}

    @staticmethod
    def season_of(D):
        for cutoff, key in SEASON_CUTOFFS:
            if D < cutoff:
                return key
        return "2025"

    def mult(self, D):
        s = self.season_of(D)
        mode = self.sources[s]
        if mode == "placeholder":
            return {}
        hist = self.us if mode == "understat" else self.fm[s]
        return mult_asof(D, hist)

    def resolve_key(self, D, lg, key):
        s = self.season_of(D)
        if self.sources[s] != "fotmob":
            return key
        return self.key_map.get((s, lg), {}).get(key, key)


def build_matches_ft(results_file):
    results = json.loads(results_file.read_bytes())
    matches, league_map = results["matches"], results["league_map"]
    out = []
    for m in matches:
        if m.get("status") != "STATUS_FULL_TIME":
            continue
        m2 = dict(m)
        m2["dateN"] = norm_date(m["date"])
        m2["league_map_home"] = league_map.get(m["home_name"], {})
        m2["league_map_away"] = league_map.get(m["away_name"], {})
        m2["lg_h"] = (
            m2["league_map_home"].get("league")
            if m2["league_map_home"].get("league") in fls.GROUPS
            else "nuisance"
        )
        m2["lg_a"] = (
            m2["league_map_away"].get("league")
            if m2["league_map_away"].get("league") in fls.GROUPS
            else "nuisance"
        )
        out.append(m2)
    out.sort(key=lambda m: (m["dateN"], m["event_id"]))
    return out, league_map


def build_obs(matches_ft, msrc, resolvers=None):
    """One obs per FT match; multipliers legal at the obs own kickoff.
    Per club side: adjusted / nonbig5 / nogames_or_uncovered / unresolved
    (the last two only occur for Big-5 sides; 'unresolved' means the club
    could not be matched inside the season's FotMob titles at all)."""
    obs = []
    side_counts = {
        "big5_adjusted": 0,
        "big5_nogames": 0,
        "big5_unresolved": 0,
        "nonbig5_fallback": 0,
    }
    unresolved_names = {}
    for m in matches_ft:
        D = m["dateN"]
        mult = msrc.mult(D)
        season_src = msrc.season_of(D)
        fotmob_season = msrc.sources.get(season_src) == "fotmob"
        rec = {
            "comp": m["comp"],
            "season": m["season_bucket"],
            "lg_h": m["lg_h"],
            "lg_a": m["lg_a"],
            "date": D,
            "y_h": float(m["score_home"]),
            "y_a": float(m["score_away"]),
        }
        for s in ("home", "away"):
            big5_side = m["lg_" + s[0]] in BIG5
            key = m["league_map_" + s].get("understat_name") or m[s + "_name"]
            mm = mult.get(msrc.resolve_key(D, m["lg_" + s[0]], key))
            if mm:
                alpha, delta = mm["alpha"], mm["delta"]
                status = "adjusted"
                if big5_side:
                    side_counts["big5_adjusted"] += 1
                else:
                    side_counts["nonbig5_fallback"] += 1
            else:
                alpha, delta = 1.0, 1.0
                if big5_side:
                    reason = "nogames_or_uncovered"
                    if resolvers is not None and fotmob_season:
                        rsv = resolvers.get((season_src, m["lg_" + s[0]]))
                        if rsv is not None and rsv.resolve(key) is None:
                            reason = "unresolved"
                    if reason == "unresolved":
                        side_counts["big5_unresolved"] += 1
                        k = (m["lg_" + s[0]], key)
                        unresolved_names[k] = unresolved_names.get(k, 0) + 1
                    else:
                        side_counts["big5_nogames"] += 1
                    status = reason
                else:
                    side_counts["nonbig5_fallback"] += 1
                    status = "nonbig5"
            rec["alpha_" + s[0]] = alpha
            rec["delta_" + s[0]] = delta
            rec["side_status_" + s[0]] = status
        rec["lc_h"] = math.log(rec["alpha_h"] * rec["delta_a"])
        rec["lc_a"] = math.log(rec["alpha_a"] * rec["delta_h"])
        rec["adjusted"] = bool(
            rec["side_status_h"] == "adjusted" or rec["side_status_a"] == "adjusted"
        )
        obs.append(rec)
    return obs, side_counts, unresolved_names


def conditional_base(obs, kappa):
    """Closed-form Poisson MLE base rates with kappa FIXED at the table
    (identical to revalidate.conditional_base)."""
    out = {}
    for comp in ("UCL", "UEL"):
        sub = [o for o in obs if o["comp"] == comp]
        if not sub:
            out[comp] = (1.5, 1.2)
            continue
        se_h = sum(
            math.exp(o["lc_h"] + kappa[o["lg_h"]] - kappa[o["lg_a"]]) for o in sub
        )
        se_a = sum(
            math.exp(o["lc_a"] + kappa[o["lg_a"]] - kappa[o["lg_h"]]) for o in sub
        )
        out[comp] = (
            sum(o["y_h"] for o in sub) / se_h,
            sum(o["y_a"] for o in sub) / se_a,
        )
    return out


def prepare_eval_rows(eval_matches, league_map, msrc):
    prepared = []
    for m in eval_matches:
        D = m["dateN"]
        mult_ev = msrc.mult(D)
        hn, an = m["home_name"], m["away_name"]
        hl, al = league_map[hn]["league"], league_map[an]["league"]
        hkey = m["league_map_home"].get("understat_name") or hn
        akey = m["league_map_away"].get("understat_name") or an
        mh = mult_ev.get(msrc.resolve_key(D, hl, hkey))
        ma = mult_ev.get(msrc.resolve_key(D, al, akey))
        sh, sa = m["score_home"], m["score_away"]
        prepared.append(
            {
                "day": D[:10],
                "comp": m["comp"],
                "home": hn,
                "away": an,
                "lg_h": hl,
                "lg_a": al,
                "lgh": hl if hl in fls.GROUPS else "nuisance",
                "lga": al if al in fls.GROUPS else "nuisance",
                "lc_h": math.log(
                    (mh["alpha"] if mh else 1.0) * (ma["delta"] if ma else 1.0)
                ),
                "lc_a": math.log(
                    (ma["alpha"] if ma else 1.0) * (mh["delta"] if mh else 1.0)
                ),
                "sh": sh,
                "sa": sa,
                "games_a": ma["games"] if ma else None,
                "big5_pair_cross": (hl in BIG5 and al in BIG5 and hl != al),
                "event_id": m["event_id"],
                "date": m["date"],
            }
        )
    return prepared


def eval_variant(prepared, day_fits, mode, kappa_table=None, haircut=0.0, clamp=None):
    """Score one variant over prepared rows.
    mode 'perday': joint kappa+base refit per day (kappa from day_fits).
    mode 'frozen': frozen kappa table + conditional closed-form base per day.
    Correctors: away haircut exp(-h) on the bridged away lambda; kd clamp."""
    base_cache = {}
    rows = []
    for p in prepared:
        day = p["day"]
        fc = day_fits[day]
        if mode == "perday":
            kappa = fc["kappa"]
            base = fc["base"]
        else:
            kappa = kappa_table
            if day not in base_cache:
                base_cache[day] = conditional_base(fc["train_obs"], kappa)
            base = base_cache[day]
        kd = kappa[p["lgh"]] - kappa[p["lga"]]
        if clamp is not None:
            kd = max(-clamp, min(clamp, kd))
        kd_c = max(-BRIDGE_CLAMP, min(BRIDGE_CLAMP, kd))
        bh, ba = base[p["comp"]]
        uh, ua = fc["ub"][p["comp"]]
        hh, ha = fc["hf"][p["comp"]]
        lc_h, lc_a = p["lc_h"], p["lc_a"]
        lambdas = {
            "bridged": (bh * math.exp(lc_h + kd), ba * math.exp(lc_a - kd - haircut)),
            "bridged_clamped25": (
                bh * math.exp(lc_h + kd_c),
                ba * math.exp(lc_a - kd_c - haircut),
            ),
            "unbridged": (uh * math.exp(lc_h), ua * math.exp(lc_a)),
            "homefield": (hh, ha),
        }
        sh, sa = p["sh"], p["sa"]
        oh, od, oa = sh > sa, sh == sa, sh < sa
        over = sh + sa >= 3
        row = {
            "event_id": p["event_id"],
            "date": p["date"],
            "comp": p["comp"],
            "home": p["home"],
            "away": p["away"],
            "lg_h": p["lg_h"],
            "lg_a": p["lg_a"],
            "score": f"{sh:d}-{sa:d}",
            "outcome": "H" if oh else ("D" if od else "A"),
            "over25": over,
            "big5_pair_cross": p["big5_pair_cross"],
            "cross_league": p["lg_h"] != p["lg_a"],
            "games_a": p["games_a"],
            "models": {},
        }
        for mname, (lh, la) in lambdas.items():
            ph, pd_, pa, pov = be.probs_1x2_over(lh, la)
            row["models"][mname] = {
                "lh": round(lh, 6),
                "la": round(la, 6),
                "pH": round(ph, 6),
                "pD": round(pd_, 6),
                "pA": round(pa, 6),
                "pOver": round(pov, 6),
                "rps": round(be.rps_1x2(ph, pd_, pa, oh, od, oa), 6),
                "over_brier": round((pov - (1.0 if over else 0.0)) ** 2, 6),
            }
        lh_, ld_, la_, lov_ = fc["lg_probs"]
        row["models"]["leagueavg"] = {
            "pH": round(lh_, 6),
            "pD": round(ld_, 6),
            "pA": round(la_, 6),
            "pOver": round(lov_, 6),
            "rps": round(be.rps_1x2(lh_, ld_, la_, oh, od, oa), 6),
            "over_brier": round((lov_ - (1.0 if over else 0.0)) ** 2, 6),
        }
        row["away_selected_bridged"] = row["models"]["bridged"]["pA"] >= max(
            row["models"]["bridged"]["pH"], row["models"]["bridged"]["pD"]
        )
        rows.append(row)
    return rows


def t_stats(rows, label):
    out = {"label": label, "n_eval": len(rows)}
    sel = [r for r in rows if r["big5_pair_cross"]]
    d = [r["models"]["bridged"]["rps"] - r["models"]["unbridged"]["rps"] for r in sel]
    if d:
        t, p_t = be.ttest_p(d)
        p_s, wins, losses = be.sign_test_p(d)
        out["T1"] = {
            "n": len(d),
            "mean_rps_bridged": round(
                sum(x["models"]["bridged"]["rps"] for x in sel) / len(d), 6
            ),
            "mean_rps_unbridged": round(
                sum(x["models"]["unbridged"]["rps"] for x in sel) / len(d), 6
            ),
            "mean_diff": round(sum(d) / len(d), 6),
            "t_stat": round(t, 4),
            "p_t_normal": round(p_t, 6),
            "sign_wins": wins,
            "sign_losses": losses,
            "p_sign_exact": round(p_s, 6),
            "pass": bool(sum(d) / len(d) < 0),
        }
    else:
        out["T1"] = None
    asel = [r for r in rows if r["away_selected_bridged"]]
    if asel:
        sump = sum(r["models"]["bridged"]["pA"] for r in asel)
        wins = sum(1 for r in asel if r["outcome"] == "A")
        n2 = len(asel)
        out["T2"] = {
            "n": n2,
            "sum_pA": round(sump, 4),
            "away_wins": wins,
            "cal_err": round(abs(sump - wins) / n2, 6),
            "mean_pA": round(sump / n2, 6),
            "freq_away_win": round(wins / n2, 6),
            "pass": bool(abs(sump - wins) / n2 <= 0.08),
        }
    else:
        out["T2"] = None

    def cal(name):
        n = len(rows)
        return (
            sum(r["models"][name]["pOver"] for r in rows) / n
            - sum(1 for r in rows if r["over25"]) / n
        )

    cb, cu = cal("bridged"), cal("unbridged")
    out["T3"] = {
        "cal_bridged": round(cb, 6),
        "cal_unbridged": round(cu, 6),
        "abs_diff": round(abs(cb - cu), 6),
        "pass_preregistered_band": bool(abs(cb - cu) <= 0.015),
        # report.md G2 recommendation: one-sided band (the two-sided band
        # mechanically punishes the bridge when it IMPROVES O/U calibration)
        "pass_onesided_band": bool(abs(cb) <= abs(cu) + 0.015),
    }
    out["eval_all_rps_bridged"] = round(
        sum(r["models"]["bridged"]["rps"] for r in rows) / len(rows), 6
    )
    return out


def make_msrc(sources, fm_hist, us_hist, league_map):
    """MultSources + per-(season, league) resolvers, with the league_map-key
    -> FotMob-title key map wired in for every fotmob season."""
    resolvers, key_map = {}, {}
    for season_key in ("2023", "2024", "2025"):
        if sources.get(season_key) == "fotmob" and season_key in fm_hist:
            for lg in fls.BIG5:
                rsv = TitleResolver(lg, [t for t, _h in fm_hist[season_key][lg]])
                resolvers[(season_key, lg)] = rsv
                m = {}
                for name, info in sorted(league_map.items()):
                    if info.get("league") != lg:
                        continue
                    key = info.get("understat_name") or name
                    t = rsv.resolve(key)
                    if t is not None:
                        m[key] = t
                key_map[(season_key, lg)] = m
    msrc = MultSources(
        sources, fm_hist=fm_hist, understat_hist=us_hist, key_map=key_map
    )
    return msrc, resolvers


def build_everything(results_file, sources, fm_hist, us_hist):
    matches_ft, league_map = build_matches_ft(results_file)
    msrc, resolvers = make_msrc(sources, fm_hist, us_hist, league_map)
    obs_all, side_counts, unresolved = build_obs(matches_ft, msrc, resolvers)
    return matches_ft, league_map, msrc, obs_all, side_counts, unresolved, resolvers


def eval_matches_for(matches_ft, season):
    return [
        m
        for m in matches_ft
        if m["season_bucket"] == season and (m["lg_h"] in BIG5 or m["lg_a"] in BIG5)
    ]
