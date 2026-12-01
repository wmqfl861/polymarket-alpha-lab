\set ON_ERROR_STOP on
\if :{?upstream_commit}
\else
\set upstream_commit e6744429ee395bc86f247348c6184bb08d4eb361
\endif
\if :{?upstream_published_at}
\else
\set upstream_published_at ''
\endif
\if :{?producer_observed_at}
\else
\set producer_observed_at ''
\endif
\if :{?supersedes_receipt_id}
\else
\set supersedes_receipt_id ''
\endif
-- Supply original_receipt_id from the publisher and body_b64 from a client-side binary read.
-- The database checks both the content hash and the exact byte length before inserting.
BEGIN;
SET LOCAL TIME ZONE 'UTC';
SELECT sports_share.ingest_openfootball(
    :'original_receipt_id', :'upstream_commit', pg_catalog.decode(:'body_b64', 'base64'),
    NULLIF(:'upstream_published_at', '')::timestamptz, NULLIF(:'producer_observed_at', '')::timestamptz,
    NULLIF(:'supersedes_receipt_id', '')
) AS batch_id;
COMMIT;
