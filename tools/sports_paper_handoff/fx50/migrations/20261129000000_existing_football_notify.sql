SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;


CREATE SCHEMA football_notify;


SET default_table_access_method = heap;


CREATE TABLE football_notify.attempt (
    key text NOT NULL,
    stage_key text NOT NULL,
    body_variant text NOT NULL,
    body_digest text NOT NULL,
    submitted_at timestamp with time zone NOT NULL,
    deadline timestamp with time zone NOT NULL,
    lease_until timestamp with time zone NOT NULL,
    state text NOT NULL,
    reason text,
    recovered_at timestamp with time zone,
    confirmed_at timestamp with time zone,
    receipt_digest text,
    native_session_digest text,
    native_session_verified boolean DEFAULT false NOT NULL,
    CONSTRAINT attempt_body_digest_check CHECK ((body_digest ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT attempt_body_variant_check CHECK ((body_variant = ANY (ARRAY['primary'::text, 'fallback'::text]))),
    CONSTRAINT attempt_key_check CHECK ((key ~ '^[0-9a-f]{32}$'::text)),
    CONSTRAINT attempt_native_session_digest_check CHECK ((native_session_digest ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT attempt_receipt_digest_check CHECK ((receipt_digest ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT attempt_state_check CHECK ((state = ANY (ARRAY['submitted'::text, 'unknown'::text, 'accepted'::text])))
);



CREATE TABLE football_notify.basketball_daily_study (
    study_day date NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    report jsonb NOT NULL
);



CREATE TABLE football_notify.basketball_forward_result (
    study_key text NOT NULL,
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    market_id text NOT NULL,
    token_id text NOT NULL,
    contract_digest text NOT NULL,
    sample_id bigint NOT NULL,
    league text NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    result text NOT NULL,
    evidence jsonb NOT NULL,
    CONSTRAINT basketball_forward_result_evidence_check CHECK ((jsonb_typeof(evidence) = 'object'::text)),
    CONSTRAINT basketball_forward_result_result_check CHECK ((result = ANY (ARRAY['win'::text, 'loss'::text, 'split'::text])))
);



CREATE TABLE football_notify.basketball_forward_result_retry (
    study_key text NOT NULL,
    sample_id bigint NOT NULL,
    token_id text NOT NULL,
    next_at timestamp with time zone NOT NULL,
    reason_code text NOT NULL
);



CREATE TABLE football_notify.basketball_forward_snapshot (
    sample_id bigint NOT NULL,
    study_key text NOT NULL,
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    league text NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    phase text NOT NULL,
    started_at timestamp with time zone NOT NULL,
    captured_at timestamp with time zone NOT NULL,
    complete boolean NOT NULL,
    reason_code text NOT NULL,
    fixture jsonb NOT NULL,
    observations jsonb NOT NULL,
    CONSTRAINT basketball_forward_snapshot_check CHECK ((started_at <= captured_at)),
    CONSTRAINT basketball_forward_snapshot_check1 CHECK ((((phase = 'forward'::text) AND (started_at >= (kickoff - '00:30:00'::interval)) AND (captured_at < (kickoff - '00:20:00'::interval))) OR ((phase = 'closing'::text) AND (started_at >= (kickoff - '00:03:00'::interval)) AND (captured_at < kickoff)))),
    CONSTRAINT basketball_forward_snapshot_fixture_check CHECK ((jsonb_typeof(fixture) = 'object'::text)),
    CONSTRAINT basketball_forward_snapshot_fixture_revision_check CHECK ((fixture_revision > 0)),
    CONSTRAINT basketball_forward_snapshot_observations_check CHECK ((jsonb_typeof(observations) = 'array'::text)),
    CONSTRAINT basketball_forward_snapshot_phase_check CHECK ((phase = ANY (ARRAY['forward'::text, 'closing'::text])))
);



ALTER TABLE football_notify.basketball_forward_snapshot ALTER COLUMN sample_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME football_notify.basketball_forward_snapshot_sample_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);



CREATE TABLE football_notify.basketball_forward_study (
    study_key text NOT NULL,
    registered_at timestamp with time zone NOT NULL,
    protocol jsonb NOT NULL
);



CREATE TABLE football_notify.binding (
    singleton boolean DEFAULT true NOT NULL,
    target_digest text NOT NULL,
    marker_digest text NOT NULL,
    legacy_receipt_prefix text NOT NULL,
    activated_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT binding_legacy_receipt_prefix_check CHECK ((legacy_receipt_prefix ~ '^[0-9a-f]{16}$'::text)),
    CONSTRAINT binding_marker_digest_check CHECK ((marker_digest ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT binding_singleton_check CHECK (singleton),
    CONSTRAINT binding_target_digest_check CHECK ((target_digest ~ '^[0-9a-f]{64}$'::text))
);



CREATE TABLE football_notify.college_basketball_day (
    league text NOT NULL,
    day date NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    scores jsonb NOT NULL
);



CREATE TABLE football_notify.college_basketball_forecast (
    model_version text NOT NULL,
    fixture_key text NOT NULL,
    revision integer NOT NULL,
    league text NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    official_id text NOT NULL,
    home_id text NOT NULL,
    away_id text NOT NULL,
    neutral boolean NOT NULL,
    ratings_through date NOT NULL,
    home_probability double precision NOT NULL,
    source_url text NOT NULL,
    market jsonb,
    result jsonb,
    CONSTRAINT college_basketball_forecast_check CHECK ((observed_at < kickoff)),
    CONSTRAINT college_basketball_forecast_home_probability_check CHECK (((home_probability >= (0)::double precision) AND (home_probability <= (1)::double precision)))
);



CREATE TABLE football_notify.digest_day (
    local_day date NOT NULL,
    window_start timestamp with time zone NOT NULL,
    window_end timestamp with time zone NOT NULL,
    created_at timestamp with time zone NOT NULL,
    catch_up boolean NOT NULL,
    partial boolean NOT NULL,
    fixture_count integer NOT NULL
);



CREATE TABLE football_notify.fixture (
    id text NOT NULL,
    revision integer NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    fixture_state text NOT NULL,
    info jsonb NOT NULL,
    watch boolean NOT NULL,
    highlight boolean NOT NULL,
    first_seen timestamp with time zone NOT NULL,
    last_seen timestamp with time zone NOT NULL,
    missing_scans smallint DEFAULT 0 NOT NULL,
    legacy_id text,
    CONSTRAINT fixture_fixture_state_check CHECK ((fixture_state = ANY (ARRAY['scheduled'::text, 'cancelled'::text, 'postponed'::text, 'started'::text]))),
    CONSTRAINT fixture_missing_scans_check CHECK (((missing_scans >= 0) AND (missing_scans <= 2))),
    CONSTRAINT fixture_revision_check CHECK ((revision > 0))
);



CREATE TABLE football_notify.fixture_alias (
    source_id text NOT NULL,
    fixture_key text NOT NULL
);



CREATE TABLE football_notify.football_admission_history (
    id bigint NOT NULL,
    scope_key text NOT NULL,
    evaluated_at timestamp with time zone NOT NULL,
    decision_sha256 text NOT NULL,
    decision jsonb NOT NULL
);



ALTER TABLE football_notify.football_admission_history ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME football_notify.football_admission_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);



CREATE TABLE football_notify.football_admission_state (
    scope_key text NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    decision_sha256 text NOT NULL,
    decision jsonb NOT NULL,
    CONSTRAINT football_admission_state_decision_check CHECK (((decision ->> 'status'::text) = ANY (ARRAY['existing_approved'::text, 'market_admitted'::text, 'shadow'::text, 'conditional'::text, 'restricted'::text])))
);



CREATE TABLE football_notify.football_admission_study (
    study_key text NOT NULL,
    league text NOT NULL,
    model_version text NOT NULL,
    season integer NOT NULL,
    registered_at timestamp with time zone NOT NULL,
    last_kickoff timestamp with time zone NOT NULL,
    calendar_source text NOT NULL,
    calendar_sha256 text NOT NULL,
    calendar_observed_at timestamp with time zone NOT NULL,
    plan jsonb NOT NULL
);



CREATE TABLE football_notify.football_domestic_study (
    study_day date NOT NULL,
    completed_at timestamp with time zone NOT NULL,
    report jsonb NOT NULL
);



CREATE TABLE football_notify.football_forward_chat_watch (
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    market_id text NOT NULL,
    outcome text NOT NULL,
    model_version text NOT NULL,
    source_id text NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    quoted_at timestamp with time zone NOT NULL,
    published_at timestamp with time zone NOT NULL,
    recorded_at timestamp with time zone NOT NULL,
    price double precision,
    model_probability double precision,
    simulated_stake numeric DEFAULT 0 NOT NULL,
    evidence jsonb NOT NULL,
    CONSTRAINT football_forward_chat_watch_check CHECK (((quoted_at <= published_at) AND (published_at < kickoff) AND (published_at <= recorded_at))),
    CONSTRAINT football_forward_chat_watch_model_probability_check CHECK (((model_probability >= (0)::double precision) AND (model_probability <= (1)::double precision))),
    CONSTRAINT football_forward_chat_watch_price_check CHECK (((price > (0)::double precision) AND (price < (1)::double precision))),
    CONSTRAINT football_forward_chat_watch_simulated_stake_check CHECK ((simulated_stake = (0)::numeric))
);



CREATE TABLE football_notify.football_forward_close (
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    market_id text NOT NULL,
    outcome text NOT NULL,
    model_version text NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    price double precision NOT NULL,
    price_basis text NOT NULL,
    bid_price double precision NOT NULL,
    ask_price double precision NOT NULL,
    entry_price double precision,
    evidence jsonb NOT NULL,
    CONSTRAINT football_forward_close_check CHECK ((observed_at < kickoff)),
    CONSTRAINT football_forward_close_price_check CHECK (((price > (0)::double precision) AND (price < (1)::double precision)))
);



CREATE TABLE football_notify.football_forward_contract (
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    market_id text NOT NULL,
    outcome text NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    league text NOT NULL,
    fixture_id text NOT NULL,
    team_ids text[] NOT NULL,
    provider_league_id text NOT NULL,
    market_kind text NOT NULL,
    side text NOT NULL,
    line double precision,
    team_side text,
    matchweek integer,
    condition_id text NOT NULL,
    token_id text NOT NULL,
    rule text NOT NULL,
    source_url text NOT NULL,
    evidence jsonb NOT NULL,
    CONSTRAINT football_forward_contract_market_kind_check CHECK ((market_kind = ANY (ARRAY['total'::text, 'team_total'::text, 'btts'::text, 'match_winner'::text])))
);



CREATE TABLE football_notify.football_forward_observation (
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    market_id text NOT NULL,
    outcome text NOT NULL,
    model_version text NOT NULL,
    league text NOT NULL,
    market_kind text NOT NULL,
    side text NOT NULL,
    line double precision,
    team_side text,
    matchweek integer,
    full_matchweek boolean,
    cohort text NOT NULL,
    decision text NOT NULL,
    reason_codes text[] NOT NULL,
    executable boolean NOT NULL,
    counterfactual_pass boolean NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    model_observed_at timestamp with time zone,
    book_observed_at timestamp with time zone,
    model_probability double precision,
    baseline_probability double precision,
    min_probability double precision,
    market_price double precision,
    market_price_basis text,
    bid_price double precision,
    ask_price double precision,
    entry_price double precision,
    fee_rate double precision,
    net_edge double precision,
    worst_edge double precision,
    adjusted_edge double precision,
    evidence jsonb NOT NULL,
    CONSTRAINT football_forward_observation_baseline_probability_check CHECK (((baseline_probability >= (0)::double precision) AND (baseline_probability <= (1)::double precision))),
    CONSTRAINT football_forward_observation_check CHECK ((observed_at < kickoff)),
    CONSTRAINT football_forward_observation_check1 CHECK (((model_observed_at IS NULL) OR (model_observed_at <= observed_at))),
    CONSTRAINT football_forward_observation_check2 CHECK (((book_observed_at IS NULL) OR (book_observed_at <= observed_at))),
    CONSTRAINT football_forward_observation_check3 CHECK (((NOT executable) OR (entry_price IS NOT NULL))),
    CONSTRAINT football_forward_observation_check4 CHECK (((decision <> 'accepted'::text) OR ((cohort = 'official'::text) AND executable AND counterfactual_pass))),
    CONSTRAINT football_forward_observation_cohort_check CHECK ((cohort = ANY (ARRAY['official'::text, 'shadow'::text]))),
    CONSTRAINT football_forward_observation_decision_check CHECK ((decision = ANY (ARRAY['accepted'::text, 'rejected'::text, 'unavailable'::text]))),
    CONSTRAINT football_forward_observation_market_price_check CHECK (((market_price > (0)::double precision) AND (market_price < (1)::double precision))),
    CONSTRAINT football_forward_observation_min_probability_check CHECK (((min_probability >= (0)::double precision) AND (min_probability <= (1)::double precision))),
    CONSTRAINT football_forward_observation_model_probability_check CHECK (((model_probability >= (0)::double precision) AND (model_probability <= (1)::double precision)))
);



CREATE TABLE football_notify.football_forward_recommendation (
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    market_id text NOT NULL,
    outcome text NOT NULL,
    model_version text NOT NULL,
    stage text NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    issued_at timestamp with time zone NOT NULL,
    book_observed_at timestamp with time zone NOT NULL,
    valid_until timestamp with time zone NOT NULL,
    entry_price double precision NOT NULL,
    model_probability double precision NOT NULL,
    net_edge double precision NOT NULL,
    worst_edge double precision NOT NULL,
    adjusted_edge double precision NOT NULL,
    evidence jsonb NOT NULL,
    CONSTRAINT football_forward_recommendation_check CHECK (((book_observed_at <= issued_at) AND (issued_at < valid_until) AND (valid_until <= kickoff))),
    CONSTRAINT football_forward_recommendation_entry_price_check CHECK (((entry_price > (0)::double precision) AND (entry_price < (1)::double precision))),
    CONSTRAINT football_forward_recommendation_model_probability_check CHECK (((model_probability >= (0)::double precision) AND (model_probability <= (1)::double precision)))
);



CREATE TABLE football_notify.football_forward_result (
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    market_id text NOT NULL,
    outcome text NOT NULL,
    model_version text NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    state text NOT NULL,
    won boolean,
    home_goals smallint,
    away_goals smallint,
    source_url text NOT NULL,
    evidence jsonb NOT NULL,
    CONSTRAINT football_forward_result_check CHECK ((observed_at > kickoff)),
    CONSTRAINT football_forward_result_check1 CHECK ((((state = 'resolved'::text) AND (won IS NOT NULL) AND (home_goals IS NOT NULL) AND (away_goals IS NOT NULL) AND (home_goals >= 0) AND (away_goals >= 0)) OR ((state = 'void'::text) AND (won IS NULL) AND (home_goals IS NULL) AND (away_goals IS NULL)))),
    CONSTRAINT football_forward_result_state_check CHECK ((state = ANY (ARRAY['resolved'::text, 'void'::text])))
);



CREATE TABLE football_notify.football_forward_work (
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    phase text NOT NULL,
    next_at timestamp with time zone,
    reason text NOT NULL,
    attempts integer NOT NULL
);



CREATE TABLE football_notify.football_learning_study (
    study_day date NOT NULL,
    started_at timestamp with time zone NOT NULL,
    completed_at timestamp with time zone NOT NULL,
    report jsonb NOT NULL
);



CREATE VIEW football_notify.football_prediction_feedback AS
 WITH predictions AS (
         SELECT 'window'::text AS source,
            football_forward_observation.fixture_key,
            football_forward_observation.fixture_revision,
            football_forward_observation.market_id,
            football_forward_observation.outcome,
            football_forward_observation.model_version,
            football_forward_observation.kickoff,
            football_forward_observation.observed_at AS issued_at,
            football_forward_observation.model_probability,
            football_forward_observation.market_price AS midpoint,
            football_forward_observation.entry_price
           FROM football_notify.football_forward_observation
        UNION ALL
         SELECT 'weixin_shortlist'::text,
            football_forward_recommendation.fixture_key,
            football_forward_recommendation.fixture_revision,
            football_forward_recommendation.market_id,
            football_forward_recommendation.outcome,
            football_forward_recommendation.model_version,
            football_forward_recommendation.kickoff,
            football_forward_recommendation.issued_at,
            football_forward_recommendation.model_probability,
            NULL::double precision,
            football_forward_recommendation.entry_price
           FROM football_notify.football_forward_recommendation
        UNION ALL
         SELECT 'chat_watch'::text,
            football_forward_chat_watch.fixture_key,
            football_forward_chat_watch.fixture_revision,
            football_forward_chat_watch.market_id,
            football_forward_chat_watch.outcome,
            football_forward_chat_watch.model_version,
            football_forward_chat_watch.kickoff,
            football_forward_chat_watch.published_at,
            football_forward_chat_watch.model_probability,
            NULL::double precision,
            football_forward_chat_watch.price
           FROM football_notify.football_forward_chat_watch
        )
 SELECT p.source,
    p.fixture_key,
    p.fixture_revision,
    p.market_id,
    p.outcome,
    p.model_version,
    p.kickoff,
    p.issued_at,
    p.model_probability,
    p.midpoint,
    p.entry_price,
    c.league,
    c.market_kind,
    c.line,
    c.team_side,
    c.side,
    r.state AS result_state,
    r.won,
    r.home_goals,
    r.away_goals,
    r.observed_at AS result_at,
    q.price AS closing_midpoint,
    power((p.model_probability - ((r.won)::integer)::double precision), (2)::double precision) AS model_brier,
    power((p.midpoint - ((r.won)::integer)::double precision), (2)::double precision) AS market_brier
   FROM (((predictions p
     LEFT JOIN football_notify.football_forward_contract c USING (fixture_key, fixture_revision, market_id, outcome, kickoff))
     LEFT JOIN football_notify.football_forward_result r USING (fixture_key, fixture_revision, market_id, outcome, model_version, kickoff))
     LEFT JOIN football_notify.football_forward_close q USING (fixture_key, fixture_revision, market_id, outcome, model_version, kickoff));



CREATE TABLE football_notify.job (
    key text NOT NULL,
    fixture_key text,
    revision integer,
    stage text NOT NULL,
    local_day date,
    starts_at timestamp with time zone NOT NULL,
    deadline timestamp with time zone NOT NULL,
    next_try timestamp with time zone NOT NULL,
    state text NOT NULL,
    detail jsonb NOT NULL,
    lease_token text,
    lease_until timestamp with time zone,
    attempt_key text,
    tries integer DEFAULT 0 NOT NULL,
    accepted_at timestamp with time zone,
    reason text,
    CONSTRAINT job_check CHECK ((starts_at < deadline)),
    CONSTRAINT job_check1 CHECK (((fixture_key IS NULL) = (revision IS NULL))),
    CONSTRAINT job_check2 CHECK (((local_day IS NOT NULL) = (stage = 'digest'::text))),
    CONSTRAINT job_stage_check CHECK ((stage = ANY (ARRAY['digest'::text, 'advance'::text, 't90'::text, 't30'::text, 'safety'::text, 'change'::text, 'note'::text]))),
    CONSTRAINT job_state_check CHECK ((state = ANY (ARRAY['pending'::text, 'leased'::text, 'submitted'::text, 'accepted'::text, 'unknown'::text, 'expired'::text, 'suppressed'::text])))
);



CREATE TABLE football_notify.legacy_acceptance (
    fixture_id text NOT NULL,
    lead smallint NOT NULL,
    confirmed_at timestamp with time zone NOT NULL,
    receipt_digest text NOT NULL,
    CONSTRAINT legacy_acceptance_lead_check CHECK ((lead = ANY (ARRAY[90, 30]))),
    CONSTRAINT legacy_acceptance_receipt_digest_check CHECK ((receipt_digest ~ '^[0-9a-f]{64}$'::text))
);



CREATE TABLE football_notify.native_binding (
    singleton boolean DEFAULT true NOT NULL,
    session_id text NOT NULL,
    bound_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT native_binding_session_id_check CHECK ((session_id ~ '^sess_[A-Za-z0-9-]{1,96}$'::text)),
    CONSTRAINT native_binding_singleton_check CHECK (singleton)
);



CREATE TABLE football_notify.paper_book_response (
    response_sha256 text NOT NULL,
    raw_body bytea NOT NULL,
    first_received_at timestamp with time zone NOT NULL,
    CONSTRAINT paper_book_response_check CHECK ((encode(sha256(raw_body), 'hex'::text) = response_sha256)),
    CONSTRAINT paper_book_response_response_sha256_check CHECK ((response_sha256 ~ '^[0-9a-f]{64}$'::text))
);



CREATE TABLE football_notify.pregame_round (
    key text NOT NULL,
    dispatch_at timestamp with time zone NOT NULL,
    member_count integer NOT NULL,
    completed_at timestamp with time zone,
    displayed_count smallint,
    reason text,
    attempt_key text,
    CONSTRAINT pregame_round_displayed_count_check CHECK (((displayed_count >= 0) AND (displayed_count <= 5))),
    CONSTRAINT pregame_round_member_count_check CHECK ((member_count > 0))
);



CREATE TABLE football_notify.scan_state (
    singleton boolean DEFAULT true NOT NULL,
    started_at timestamp with time zone NOT NULL,
    finished_at timestamp with time zone NOT NULL,
    last_success_at timestamp with time zone,
    last_complete_at timestamp with time zone,
    result text NOT NULL,
    summary jsonb NOT NULL,
    CONSTRAINT scan_state_result_check CHECK ((result = ANY (ARRAY['complete'::text, 'partial'::text, 'failed'::text]))),
    CONSTRAINT scan_state_singleton_check CHECK (singleton)
);



CREATE TABLE football_notify.source_cache (
    cache_key text NOT NULL,
    payload jsonb NOT NULL
);



CREATE TABLE football_notify.sports_portfolio_account (
    restart_key text NOT NULL,
    started_at timestamp with time zone NOT NULL,
    opening_cash_fen bigint NOT NULL,
    CONSTRAINT sports_portfolio_account_opening_cash_fen_check CHECK ((opening_cash_fen > 0))
);



CREATE TABLE football_notify.sports_portfolio_position (
    restart_key text NOT NULL,
    round_key text NOT NULL,
    round_order integer NOT NULL,
    sport text NOT NULL,
    fixture_key text NOT NULL,
    fixture_revision integer NOT NULL,
    model_version text NOT NULL,
    market_id text NOT NULL,
    condition_id text NOT NULL,
    outcome text NOT NULL,
    direction text,
    token_id text NOT NULL,
    kickoff timestamp with time zone NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    valid_until timestamp with time zone NOT NULL,
    opened_at timestamp with time zone NOT NULL,
    settlement_evidence jsonb NOT NULL,
    model_probability numeric NOT NULL,
    price numeric NOT NULL,
    fee_rate numeric NOT NULL,
    confidence text NOT NULL,
    stake_fen bigint NOT NULL,
    fee_fen bigint NOT NULL,
    units numeric NOT NULL,
    result text,
    payout_fen bigint,
    resolved_at timestamp with time zone,
    result_evidence jsonb,
    CONSTRAINT sports_portfolio_position_check CHECK (((fee_fen >= 0) AND (fee_fen < stake_fen))),
    CONSTRAINT sports_portfolio_position_check1 CHECK (((observed_at <= opened_at) AND (opened_at < LEAST(valid_until, kickoff)))),
    CONSTRAINT sports_portfolio_position_check2 CHECK (((result IS NULL) = (payout_fen IS NULL))),
    CONSTRAINT sports_portfolio_position_check3 CHECK (((result IS NULL) = (resolved_at IS NULL))),
    CONSTRAINT sports_portfolio_position_check4 CHECK (((result IS NULL) = (result_evidence IS NULL))),
    CONSTRAINT sports_portfolio_position_check5 CHECK ((resolved_at >= opened_at)),
    CONSTRAINT sports_portfolio_position_check6 CHECK (((result <> ALL (ARRAY['win'::text, 'loss'::text])) OR (resolved_at > kickoff))),
    CONSTRAINT sports_portfolio_position_check7 CHECK (((result <> 'refund'::text) OR (payout_fen = stake_fen))),
    CONSTRAINT sports_portfolio_position_check8 CHECK (((result <> 'loss'::text) OR (payout_fen = 0))),
    CONSTRAINT sports_portfolio_position_confidence_check CHECK ((confidence = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text]))),
    CONSTRAINT sports_portfolio_position_fee_rate_check CHECK (((fee_rate >= (0)::numeric) AND (fee_rate <= (1)::numeric))),
    CONSTRAINT sports_portfolio_position_fixture_revision_check CHECK ((fixture_revision > 0)),
    CONSTRAINT sports_portfolio_position_model_probability_check CHECK (((model_probability >= (0)::numeric) AND (model_probability <= (1)::numeric))),
    CONSTRAINT sports_portfolio_position_payout_fen_check CHECK ((payout_fen >= 0)),
    CONSTRAINT sports_portfolio_position_price_check CHECK (((price > (0)::numeric) AND (price < (1)::numeric))),
    CONSTRAINT sports_portfolio_position_result_check CHECK ((result = ANY (ARRAY['win'::text, 'loss'::text, 'refund'::text, 'split'::text]))),
    CONSTRAINT sports_portfolio_position_result_evidence_check CHECK ((jsonb_typeof(result_evidence) = 'object'::text)),
    CONSTRAINT sports_portfolio_position_round_order_check CHECK ((round_order > 0)),
    CONSTRAINT sports_portfolio_position_settlement_evidence_check CHECK ((jsonb_typeof(settlement_evidence) = 'object'::text)),
    CONSTRAINT sports_portfolio_position_sport_check CHECK ((sport = ANY (ARRAY['football'::text, 'basketball'::text]))),
    CONSTRAINT sports_portfolio_position_stake_fen_check CHECK ((stake_fen > 0)),
    CONSTRAINT sports_portfolio_position_units_check CHECK ((units > (0)::numeric))
);



ALTER TABLE ONLY football_notify.attempt
    ADD CONSTRAINT attempt_pkey PRIMARY KEY (key);



ALTER TABLE ONLY football_notify.basketball_daily_study
    ADD CONSTRAINT basketball_daily_study_pkey PRIMARY KEY (study_day);



ALTER TABLE ONLY football_notify.basketball_forward_result
    ADD CONSTRAINT basketball_forward_result_pkey PRIMARY KEY (study_key, fixture_key, fixture_revision, market_id, token_id, contract_digest);



ALTER TABLE ONLY football_notify.basketball_forward_result_retry
    ADD CONSTRAINT basketball_forward_result_retry_pkey PRIMARY KEY (study_key, sample_id, token_id);



ALTER TABLE ONLY football_notify.basketball_forward_snapshot
    ADD CONSTRAINT basketball_forward_snapshot_pkey PRIMARY KEY (sample_id);



ALTER TABLE ONLY football_notify.basketball_forward_snapshot
    ADD CONSTRAINT basketball_forward_snapshot_study_key_fixture_key_fixture_r_key UNIQUE (study_key, fixture_key, fixture_revision, phase, started_at);



ALTER TABLE ONLY football_notify.basketball_forward_study
    ADD CONSTRAINT basketball_forward_study_pkey PRIMARY KEY (study_key);



ALTER TABLE ONLY football_notify.binding
    ADD CONSTRAINT binding_pkey PRIMARY KEY (singleton);



ALTER TABLE ONLY football_notify.college_basketball_day
    ADD CONSTRAINT college_basketball_day_pkey PRIMARY KEY (league, day);



ALTER TABLE ONLY football_notify.college_basketball_forecast
    ADD CONSTRAINT college_basketball_forecast_pkey PRIMARY KEY (model_version, fixture_key, revision);



ALTER TABLE ONLY football_notify.digest_day
    ADD CONSTRAINT digest_day_pkey PRIMARY KEY (local_day);



ALTER TABLE ONLY football_notify.fixture_alias
    ADD CONSTRAINT fixture_alias_pkey PRIMARY KEY (source_id);



ALTER TABLE ONLY football_notify.fixture
    ADD CONSTRAINT fixture_pkey PRIMARY KEY (id);



ALTER TABLE ONLY football_notify.football_admission_history
    ADD CONSTRAINT football_admission_history_pkey PRIMARY KEY (id);



ALTER TABLE ONLY football_notify.football_admission_state
    ADD CONSTRAINT football_admission_state_pkey PRIMARY KEY (scope_key);



ALTER TABLE ONLY football_notify.football_admission_study
    ADD CONSTRAINT football_admission_study_pkey PRIMARY KEY (study_key);



ALTER TABLE ONLY football_notify.football_domestic_study
    ADD CONSTRAINT football_domestic_study_pkey PRIMARY KEY (study_day);



ALTER TABLE ONLY football_notify.football_forward_chat_watch
    ADD CONSTRAINT football_forward_chat_watch_pkey PRIMARY KEY (source_id, fixture_key, fixture_revision, market_id, outcome);



ALTER TABLE ONLY football_notify.football_forward_close
    ADD CONSTRAINT football_forward_close_pkey PRIMARY KEY (fixture_key, fixture_revision, market_id, outcome, model_version);



ALTER TABLE ONLY football_notify.football_forward_contract
    ADD CONSTRAINT football_forward_contract_pkey PRIMARY KEY (fixture_key, fixture_revision, market_id, outcome);



ALTER TABLE ONLY football_notify.football_forward_observation
    ADD CONSTRAINT football_forward_observation_pkey PRIMARY KEY (fixture_key, fixture_revision, market_id, outcome, model_version);



ALTER TABLE ONLY football_notify.football_forward_recommendation
    ADD CONSTRAINT football_forward_recommendation_pkey PRIMARY KEY (fixture_key, fixture_revision, market_id, outcome, model_version, stage, book_observed_at);



ALTER TABLE ONLY football_notify.football_forward_result
    ADD CONSTRAINT football_forward_result_pkey PRIMARY KEY (fixture_key, fixture_revision, market_id, outcome, model_version);



ALTER TABLE ONLY football_notify.football_forward_work
    ADD CONSTRAINT football_forward_work_pkey PRIMARY KEY (fixture_key, fixture_revision, phase);



ALTER TABLE ONLY football_notify.football_learning_study
    ADD CONSTRAINT football_learning_study_pkey PRIMARY KEY (study_day);



ALTER TABLE ONLY football_notify.job
    ADD CONSTRAINT job_pkey PRIMARY KEY (key);



ALTER TABLE ONLY football_notify.legacy_acceptance
    ADD CONSTRAINT legacy_acceptance_pkey PRIMARY KEY (fixture_id, lead);



ALTER TABLE ONLY football_notify.native_binding
    ADD CONSTRAINT native_binding_pkey PRIMARY KEY (singleton);



ALTER TABLE ONLY football_notify.paper_book_response
    ADD CONSTRAINT paper_book_response_pkey PRIMARY KEY (response_sha256);



ALTER TABLE ONLY football_notify.pregame_round
    ADD CONSTRAINT pregame_round_attempt_key_key UNIQUE (attempt_key);



ALTER TABLE ONLY football_notify.pregame_round
    ADD CONSTRAINT pregame_round_pkey PRIMARY KEY (key);



ALTER TABLE ONLY football_notify.scan_state
    ADD CONSTRAINT scan_state_pkey PRIMARY KEY (singleton);



ALTER TABLE ONLY football_notify.source_cache
    ADD CONSTRAINT source_cache_pkey PRIMARY KEY (cache_key);



ALTER TABLE ONLY football_notify.sports_portfolio_account
    ADD CONSTRAINT sports_portfolio_account_pkey PRIMARY KEY (restart_key);



ALTER TABLE ONLY football_notify.sports_portfolio_position
    ADD CONSTRAINT sports_portfolio_position_pkey PRIMARY KEY (restart_key, sport, fixture_key);



ALTER TABLE ONLY football_notify.sports_portfolio_position
    ADD CONSTRAINT sports_portfolio_position_restart_key_market_id_key UNIQUE (restart_key, market_id);



ALTER TABLE ONLY football_notify.sports_portfolio_position
    ADD CONSTRAINT sports_portfolio_position_restart_key_round_key_round_order_key UNIQUE (restart_key, round_key, round_order);



CREATE INDEX basketball_forward_fixture_window ON football_notify.basketball_forward_snapshot USING btree (study_key, fixture_key, fixture_revision, phase, captured_at);



CREATE INDEX college_basketball_pending ON football_notify.college_basketball_forecast USING btree (kickoff) WHERE (result IS NULL);



CREATE INDEX football_attempt_native_lease ON football_notify.attempt USING btree (native_session_digest, lease_until) WHERE (state = ANY (ARRAY['submitted'::text, 'unknown'::text]));



CREATE INDEX football_fixture_window ON football_notify.fixture USING btree (kickoff);



CREATE INDEX football_forward_contract_kickoff ON football_notify.football_forward_contract USING btree (kickoff);



CREATE INDEX football_forward_recommendation_kickoff ON football_notify.football_forward_recommendation USING btree (kickoff);



CREATE INDEX football_job_attempt ON football_notify.job USING btree (attempt_key) WHERE (attempt_key IS NOT NULL);



CREATE INDEX football_job_day ON football_notify.job USING btree (local_day) WHERE (local_day IS NOT NULL);



CREATE INDEX football_job_due ON football_notify.job USING btree (next_try, deadline) WHERE (state = 'pending'::text);



CREATE INDEX football_job_fixture ON football_notify.job USING btree (fixture_key, revision, stage);



CREATE INDEX football_job_round ON football_notify.job USING btree (((detail ->> 'pregame_round'::text))) WHERE (detail ? 'pregame_round'::text);



CREATE INDEX football_round_dispatch ON football_notify.pregame_round USING btree (dispatch_at DESC);



CREATE INDEX sports_portfolio_open_by_kickoff ON football_notify.sports_portfolio_position USING btree (restart_key, kickoff) WHERE (result IS NULL);



ALTER TABLE ONLY football_notify.basketball_forward_result_retry
    ADD CONSTRAINT basketball_forward_result_retry_sample_id_fkey FOREIGN KEY (sample_id) REFERENCES football_notify.basketball_forward_snapshot(sample_id);



ALTER TABLE ONLY football_notify.basketball_forward_result_retry
    ADD CONSTRAINT basketball_forward_result_retry_study_key_fkey FOREIGN KEY (study_key) REFERENCES football_notify.basketball_forward_study(study_key);



ALTER TABLE ONLY football_notify.basketball_forward_result
    ADD CONSTRAINT basketball_forward_result_sample_id_fkey FOREIGN KEY (sample_id) REFERENCES football_notify.basketball_forward_snapshot(sample_id);



ALTER TABLE ONLY football_notify.basketball_forward_result
    ADD CONSTRAINT basketball_forward_result_study_key_fkey FOREIGN KEY (study_key) REFERENCES football_notify.basketball_forward_study(study_key);



ALTER TABLE ONLY football_notify.basketball_forward_snapshot
    ADD CONSTRAINT basketball_forward_snapshot_study_key_fkey FOREIGN KEY (study_key) REFERENCES football_notify.basketball_forward_study(study_key);



ALTER TABLE ONLY football_notify.fixture_alias
    ADD CONSTRAINT fixture_alias_fixture_key_fkey FOREIGN KEY (fixture_key) REFERENCES football_notify.fixture(id);



ALTER TABLE ONLY football_notify.football_admission_history
    ADD CONSTRAINT football_admission_history_scope_key_fkey FOREIGN KEY (scope_key) REFERENCES football_notify.football_admission_state(scope_key);



ALTER TABLE ONLY football_notify.football_forward_close
    ADD CONSTRAINT football_forward_close_fixture_key_fixture_revision_market_fkey FOREIGN KEY (fixture_key, fixture_revision, market_id, outcome) REFERENCES football_notify.football_forward_contract(fixture_key, fixture_revision, market_id, outcome);



ALTER TABLE ONLY football_notify.football_forward_observation
    ADD CONSTRAINT football_forward_observation_fixture_key_fixture_revision__fkey FOREIGN KEY (fixture_key, fixture_revision, market_id, outcome) REFERENCES football_notify.football_forward_contract(fixture_key, fixture_revision, market_id, outcome);



ALTER TABLE ONLY football_notify.football_forward_result
    ADD CONSTRAINT football_forward_result_fixture_key_fixture_revision_marke_fkey FOREIGN KEY (fixture_key, fixture_revision, market_id, outcome) REFERENCES football_notify.football_forward_contract(fixture_key, fixture_revision, market_id, outcome);



ALTER TABLE ONLY football_notify.job
    ADD CONSTRAINT job_attempt_key_fkey FOREIGN KEY (attempt_key) REFERENCES football_notify.attempt(key);



ALTER TABLE ONLY football_notify.job
    ADD CONSTRAINT job_fixture_key_fkey FOREIGN KEY (fixture_key) REFERENCES football_notify.fixture(id);



ALTER TABLE ONLY football_notify.job
    ADD CONSTRAINT job_local_day_fkey FOREIGN KEY (local_day) REFERENCES football_notify.digest_day(local_day);



ALTER TABLE ONLY football_notify.native_binding
    ADD CONSTRAINT native_binding_singleton_fkey FOREIGN KEY (singleton) REFERENCES football_notify.binding(singleton);



ALTER TABLE ONLY football_notify.pregame_round
    ADD CONSTRAINT pregame_round_attempt_key_fkey FOREIGN KEY (attempt_key) REFERENCES football_notify.attempt(key);



ALTER TABLE ONLY football_notify.sports_portfolio_position
    ADD CONSTRAINT sports_portfolio_position_restart_key_fkey FOREIGN KEY (restart_key) REFERENCES football_notify.sports_portfolio_account(restart_key);
