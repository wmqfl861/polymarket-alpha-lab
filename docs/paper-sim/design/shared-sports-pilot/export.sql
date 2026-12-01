\set ON_ERROR_STOP on
\pset format unaligned
\pset tuples_only on
-- One read-only statement produces an exact UTF-8 manifest and the bytes it describes.
BEGIN READ ONLY;
SET LOCAL TIME ZONE 'UTC';
WITH selected AS (
    SELECT b.*,
           CASE WHEN prev.batch_id IS NOT NULL
                THEN concat('openfootball/epl/2022-23/', prev.batch_id) END AS previous_publication_id
    FROM sports_share.openfootball_batches b
    LEFT JOIN sports_share.openfootball_batches prev
      ON (prev.publisher, prev.original_receipt_id) = (b.publisher, b.supersedes_receipt_id)
    WHERE b.publisher = 'polymarket861' AND b.original_receipt_id = :'original_receipt_id'
), shaped AS (
    SELECT json_build_object(
        'publication_id', concat('openfootball/epl/2022-23/', batch_id),
        'publisher_project', publisher, 'publisher_receipt_id', original_receipt_id,
        'source_family', lower(source_family), 'season', '2022-23', 'path', source_path,
        'license', license_id, 'upstream_commit', upstream_commit, 'sha256', sha256_hex,
        'bytes', byte_length, 'source_published_at', upstream_published_at,
        'publisher_received_at', producer_observed_at, 'center_received_at', imported_at,
        'center_read_at', statement_timestamp(),
        'supersedes_publication_id', previous_publication_id) AS manifest,
        body
    FROM selected
)
SELECT json_build_object(
    'manifest_b64', replace(encode(convert_to(manifest::text, 'UTF8'), 'base64'), E'\n', ''),
    'manifest', manifest,
    'body_b64', replace(encode(body, 'base64'), E'\n', ''))
FROM shaped;
COMMIT;
