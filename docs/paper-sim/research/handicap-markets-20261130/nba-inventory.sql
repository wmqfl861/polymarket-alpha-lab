-- The registered first capture of each NBA event in each calendar window.
-- The first JSON array carries normalized discovery contracts, while observations are a different array.
WITH registered_windows(phase, opens, closes) AS (
    VALUES ('forward', interval '30 minutes', interval '20 minutes'),
           ('closing', interval '3 minutes', interval '0 minutes')
), snapshots AS MATERIALIZED (
    SELECT s.* FROM football_notify.basketball_forward_snapshot s
    JOIN registered_windows w ON w.phase=s.phase
    WHERE s.study_key='basketball-forward-20261123-v1' AND s.league='nba'
      AND s.kickoff-w.opens<=s.started_at AND s.started_at<=s.captured_at
      AND s.captured_at<s.kickoff-w.closes AND s.captured_at<=%(cut)s
), first_snapshot AS MATERIALIZED (
    SELECT DISTINCT ON (phase,fixture_key,kickoff) *
    FROM snapshots ORDER BY phase,fixture_key,kickoff,captured_at,sample_id
), listings AS MATERIALIZED (
    SELECT DISTINCT s.phase,s.fixture_key,s.kickoff,v->>'market_id' AS market,
           v->>'team_side' AS favorite,(v->>'line')::numeric AS margin_line,
           v->>'settlement_scope' AS scope,v->>'contract_digest' AS terms,
           v->>'condition_id' AS condition_id
    FROM first_snapshot s CROSS JOIN LATERAL jsonb_array_elements(s.fixture->'basketball_contracts') v
    WHERE v->>'market_kind'='spread'
), sides AS MATERIALIZED (
    SELECT s.phase,s.fixture_key,s.kickoff,v->>'market_kind' AS family,
           v->>'market_id' AS market,v->>'side' AS selected_side,
           coalesce(v->>'direct_contract_verified'='true' AND v->>'book_in_window'='true'
                    AND v->>'market_probability' IS NOT NULL,false) AS verified_mark,
           v->>'model_probability' IS NOT NULL AS priced_model
    FROM snapshots s CROSS JOIN LATERAL jsonb_array_elements(s.observations) v
), phases AS (SELECT DISTINCT phase FROM first_snapshot),
by_phase AS (
  SELECT p.phase,
   (SELECT count(*) FROM snapshots s WHERE s.phase=p.phase) AS snapshot_rows,
   (SELECT count(*) FROM first_snapshot s WHERE s.phase=p.phase) AS distinct_games,
   (SELECT min(kickoff AT TIME ZONE 'UTC') FROM first_snapshot s WHERE s.phase=p.phase) AS first_kickoff_utc,
   (SELECT max(kickoff AT TIME ZONE 'UTC') FROM first_snapshot s WHERE s.phase=p.phase) AS last_kickoff_utc,
   (SELECT array_agg(DISTINCT family ORDER BY family) FROM sides x WHERE x.phase=p.phase) AS observed_families,
   (SELECT count(DISTINCT (fixture_key,kickoff)) FROM listings l WHERE l.phase=p.phase) AS listed_games,
   (SELECT count(DISTINCT (fixture_key,kickoff,market)) FROM listings l WHERE l.phase=p.phase) AS listed_market_lines,
   (SELECT count(DISTINCT (fixture_key,kickoff,market)) FROM listings l WHERE l.phase=p.phase
      AND ((favorite='home' AND margin_line>0) OR (favorite='away' AND margin_line<0))
      AND mod(abs(margin_line),1)=0.5 AND terms ~ '^[0-9a-f]{64}$'
      AND market ~ '^[0-9]+$' AND condition_id ~ '^0x[0-9A-Fa-f]{64}$') AS signed_full_fixture_half_point_lines,
   (SELECT count(DISTINCT (fixture_key,kickoff,market)) FROM listings l WHERE l.phase=p.phase AND scope='overtime_unverified') AS overtime_unverified,
   (SELECT count(DISTINCT (fixture_key,kickoff,market)) FROM listings l WHERE l.phase=p.phase AND scope='full_game_including_overtime') AS explicit_overtime,
   (SELECT count(*) FROM sides x WHERE x.phase=p.phase AND x.family='spread') AS registered_spread_observation_rows,
   (SELECT count(DISTINCT (fixture_key,kickoff)) FROM sides x WHERE x.phase=p.phase AND x.family='spread' AND verified_mark) AS spread_games_with_direct_timed_book,
   (SELECT count(DISTINCT (fixture_key,kickoff)) FROM sides x WHERE x.phase=p.phase AND x.family='spread' AND priced_model) AS spread_games_with_frozen_observation_probability
  FROM phases p
), union_lines AS (
 SELECT fixture_key,kickoff,market,min(favorite) AS favorite,min(margin_line) AS line,
        count(DISTINCT phase) AS phase_count,count(DISTINCT (favorite,margin_line,terms,scope,condition_id)) AS versions
 FROM listings GROUP BY fixture_key,kickoff,market
), settled_markets AS (
 SELECT r.evidence->>'market_kind' AS family,fixture_key,fixture_revision,market_id,
        count(*) AS directional_results,count(DISTINCT token_id) AS distinct_sides
 FROM football_notify.basketball_forward_result r WHERE r.study_key='basketball-forward-20261123-v1'
   AND r.league='nba' AND r.observed_at<=%(cut)s GROUP BY 1,2,3,4
), settlements AS (
 SELECT family,sum(directional_results) AS directional_results,
        count(DISTINCT (fixture_key,fixture_revision)) AS fixture_revisions,count(*) AS distinct_markets,
        count(*) FILTER(WHERE directional_results=2 AND distinct_sides=2) AS markets_with_both_sides
 FROM settled_markets GROUP BY family
)
SELECT (SELECT jsonb_agg(to_jsonb(p) ORDER BY phase) FROM by_phase p) AS windows,
       (SELECT jsonb_build_object('unique_across_both',count(*),'same_market_in_both',count(*) FILTER(WHERE phase_count=2),
                 'unique_home_favorite',count(*) FILTER(WHERE favorite='home' AND line>0),
                 'unique_away_favorite',count(*) FILTER(WHERE favorite='away' AND line<0),
                 'conflicting_terms_or_sides',count(*) FILTER(WHERE versions<>1)) FROM union_lines) AS dedup,
       (SELECT jsonb_agg(to_jsonb(t) ORDER BY family) FROM settlements t) AS settlement_by_family
