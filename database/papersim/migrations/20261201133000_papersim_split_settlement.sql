-- FX-74. Keep the previous terminal observations and settlement cash reasons.
begin;
alter table papersim.market_outcomes
  drop constraint market_outcomes_outcome_check,
  add constraint market_outcomes_outcome_check
    check (outcome in ('YES','NO','YES-basket','VOIDED','UNKNOWN','SPLIT')),
  add constraint market_outcomes_split_evidence_check check (outcome <> 'SPLIT' or
    (source_kind = 'gamma_close' and source_snapshot_sha256 is not null and source_ref is not null
     and confirmed_at is not null and confirmed_at = observed_at and condition_id is not null
     and market_id is not null and yes_token_id is not null and no_token_id is not null
     and yes_token_id <> no_token_id));

alter table papersim.settlements
  drop constraint settlements_classification_check,
  add constraint settlements_classification_check
    check (classification in ('NATURAL','EXIT','VOIDED_REFUND','SPLIT')),
  add constraint settlements_split_evidence_check check (classification <> 'SPLIT' or
    (outcome_label is not distinct from 'SPLIT' and source_outcome_id is not null
     and exit_price is null and exit_mark_id is null));

alter table papersim.bankroll_events
  drop constraint bankroll_events_reason_check,
  add constraint bankroll_events_reason_check check (reason in
    ('INITIAL','SCAN_ENTRY','SETTLE_NATURAL','SETTLE_EXIT','VOIDED_REFUND','FEE',
     'ADJUSTMENT','REVERSAL','LEGACY_IMPORT','SETTLE_SPLIT'));
commit;
