\set ON_ERROR_STOP on
\set QUIET 1
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
SELECT EXISTS (SELECT FROM sports_share.openfootball_batches
               WHERE publisher = 'polymarket861' AND original_receipt_id = :'original_receipt_id') AS found \gset
\if :found
\else
DO $$ BEGIN RAISE EXCEPTION 'Pilot receipt not found'; END $$;
\endif
\if :{?export_base64}
\if :export_base64
\pset tuples_only on
\pset format unaligned
\endif
\else
\set export_base64 false
\endif
\if :export_base64
SELECT replace(pg_catalog.encode(body, 'base64'), E'\n', '')
FROM sports_share.openfootball_batches WHERE publisher = 'polymarket861' AND original_receipt_id = :'original_receipt_id';
\else
WITH recorded AS (
    SELECT * FROM sports_share.openfootball_batches
    WHERE publisher = 'polymarket861' AND original_receipt_id = :'original_receipt_id'
), matches AS (
    SELECT m FROM recorded CROSS JOIN LATERAL jsonb_array_elements(convert_from(body, 'UTF8')::jsonb->'matches') AS m
)
SELECT batch_id, publisher, original_receipt_id, source_family, source_path, license_id, upstream_commit,
       byte_length, sha256_hex, encode(sha256(body), 'hex') AS recomputed_sha256,
       (SELECT count(*) FROM matches) AS matches,
       (SELECT count(DISTINCT m->>'round') FROM matches) AS rounds,
       (SELECT count(*) FROM (SELECT m->>'team1' FROM matches UNION SELECT m->>'team2' FROM matches) AS all_teams(team)
         WHERE team IS NOT NULL) AS teams,
       upstream_published_at, producer_observed_at, imported_at, supersedes_receipt_id
FROM recorded;
\endif
COMMIT;
