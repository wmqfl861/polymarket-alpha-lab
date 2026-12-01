\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
    IF current_database() <> 'pm_shared_sports_pilot_regression' THEN
        RAISE EXCEPTION 'Fixtures require the separately named disposable regression database';
    END IF;
    IF EXISTS (SELECT FROM sports_share.receipt) OR EXISTS (SELECT FROM sports_share.payload)
       OR (SELECT count(*) FROM sports_share.approved_release) <> 1 THEN
        RAISE EXCEPTION 'Use an empty regression installation';
    END IF;
END $$;

-- Only the owner can register revisions. All test changes roll back together.
INSERT INTO sports_share.approved_release
SELECT revision, encode(sha256(body), 'hex'), octet_length(body)
FROM (VALUES (repeat('1', 40), convert_to('{"matches":[]}', 'UTF8')),
             (repeat('2', 40), convert_to('{"matches":[], "revision":2}', 'UTF8'))) AS fixtures(revision, body);

SET LOCAL ROLE sports_share_publisher;
DO $$
DECLARE
    first_body bytea := convert_to('{"matches":[]}', 'UTF8');
    corrected_body bytea := convert_to('{"matches":[], "revision":2}', 'UTF8');
    initial bigint;
    observed_again bigint;
    corrected bigint;
BEGIN
    initial := sports_share.ingest_openfootball('test/original', repeat('1',40), first_body);
    IF sports_share.ingest_openfootball('test/original', repeat('1',40), first_body) <> initial THEN
        RAISE EXCEPTION 'Duplicate delivery changed the batch';
    END IF;
    observed_again := sports_share.ingest_openfootball('test/later-observation', repeat('1',40), first_body,
        NULL, '2026-12-01 00:00:00+00');
    corrected := sports_share.ingest_openfootball('test/revision', repeat('2',40), corrected_body,
        NULL, NULL, 'test/original');
    IF NOT (initial < observed_again AND observed_again < corrected) THEN
        RAISE EXCEPTION 'Distinct receipts did not receive increasing cursors';
    END IF;
    BEGIN
        PERFORM sports_share.ingest_openfootball('test/original', repeat('2',40), corrected_body);
        RAISE EXCEPTION 'Conflicting bytes or revision accepted for original receipt';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    BEGIN
        PERFORM sports_share.ingest_openfootball('test/original', repeat('1',40), first_body, now());
        RAISE EXCEPTION 'Conflicting timing accepted for original receipt';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    BEGIN
        PERFORM sports_share.ingest_openfootball('test/partial', repeat('1',40), substring(first_body FOR 5));
        RAISE EXCEPTION 'Partial batch accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
    BEGIN
        PERFORM sports_share.ingest_openfootball('test/unapproved', repeat('3',40), first_body);
        RAISE EXCEPTION 'Unregistered source revision accepted';
    EXCEPTION WHEN invalid_parameter_value THEN NULL; END;
    BEGIN
        PERFORM sports_share.ingest_openfootball('test/missing-parent', repeat('2',40), corrected_body,
            NULL, NULL, 'test/absent');
        RAISE EXCEPTION 'Revision without its original receipt accepted';
    EXCEPTION WHEN foreign_key_violation THEN NULL; END;
    BEGIN
        PERFORM 1 FROM sports_share.payload;
        RAISE EXCEPTION 'Publisher has direct access to raw storage';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;

SET LOCAL ROLE sports_share_alpha_reader;
DO $$
BEGIN
    IF (SELECT count(*) FROM sports_share.openfootball_batches) <> 3 OR NOT EXISTS (
        SELECT FROM sports_share.openfootball_batches WHERE original_receipt_id = 'test/original'
          AND upstream_published_at IS NULL AND producer_observed_at IS NULL AND supersedes_receipt_id IS NULL
          AND imported_at BETWEEN transaction_timestamp() AND clock_timestamp()
          AND encode(sha256(body),'hex') = sha256_hex AND byte_length = octet_length(body)
    ) OR NOT EXISTS (
        SELECT FROM sports_share.openfootball_batches WHERE original_receipt_id = 'test/revision'
          AND supersedes_receipt_id = 'test/original' AND body = convert_to('{"matches":[], "revision":2}', 'UTF8')
    ) THEN
        RAISE EXCEPTION 'Consumer evidence, null clocks or correction link does not match';
    END IF;
    BEGIN
        PERFORM sports_share.ingest_openfootball('test/reader', repeat('1',40), convert_to('{"matches":[]}','UTF8'));
        RAISE EXCEPTION 'Consumer can ingest';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
    BEGIN
        PERFORM 1 FROM sports_share.receipt;
        RAISE EXCEPTION 'Consumer has direct access to raw storage';
    EXCEPTION WHEN insufficient_privilege THEN NULL; END;
END $$;
RESET ROLE;
SET LOCAL ROLE sports_share_peer_reader;
DO $$ BEGIN
    IF (SELECT count(DISTINCT sha256_hex) FROM sports_share.openfootball_batches) <> 2 THEN
        RAISE EXCEPTION 'Peer projection or content deduplication failed';
    END IF;
END $$;
RESET ROLE;
DO $$ BEGIN
    IF (SELECT count(*) FROM sports_share.payload) <> 2 OR (SELECT count(*) FROM sports_share.receipt) <> 3 THEN
        RAISE EXCEPTION 'Partial or duplicate rows persisted';
    END IF;
    BEGIN
        UPDATE sports_share.receipt SET upstream_published_at = now() WHERE original_receipt_id = 'test/original';
        RAISE EXCEPTION 'An existing receipt was mutable';
    EXCEPTION WHEN SQLSTATE '55000' THEN NULL; END;
END $$;
ROLLBACK;
DO $$ BEGIN
    IF EXISTS (SELECT FROM sports_share.receipt) OR EXISTS (SELECT FROM sports_share.payload)
       OR (SELECT count(*) FROM sports_share.approved_release) <> 1 THEN
        RAISE EXCEPTION 'Regression left stored evidence behind';
    END IF;
END $$;
\echo shared sports pilot transactional regression passed
