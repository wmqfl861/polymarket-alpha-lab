\set ON_ERROR_STOP on
\if :{?target_db}
\else
\set target_db pm_shared_sports_pilot
\endif

BEGIN;
SELECT current_database() = :'target_db' AND current_database() IN
    ('pm_shared_sports_pilot', 'pm_shared_sports_pilot_regression') AS target_ok \gset
\if :target_ok
\else
DO $$ BEGIN RAISE EXCEPTION 'Wrong target database for the shared sports pilot'; END $$;
\endif

-- All installers serialize before checking the private namespace.
SELECT pg_catalog.pg_advisory_xact_lock(721013, 202212);
DO $$
DECLARE
    role_count integer;
BEGIN
    SELECT count(*) INTO role_count FROM pg_catalog.pg_roles
    WHERE rolname IN ('sports_share_publisher', 'sports_share_alpha_reader', 'sports_share_peer_reader')
      AND NOT (rolcanlogin OR rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls);
    IF role_count <> 3 THEN
        RAISE EXCEPTION 'Pre-create the three dedicated unprivileged NOLOGIN groups';
    END IF;
END $$;

SELECT pg_catalog.to_regnamespace('sports_share') IS NULL AS first_install \gset
\if :first_install
CREATE SCHEMA sports_share;
COMMENT ON SCHEMA sports_share IS 'OpenFootball 2022/23 shared pilot schema v1';
REVOKE ALL ON SCHEMA sports_share FROM PUBLIC;

-- One registered release is one complete file of this source, league and season.
CREATE TABLE sports_share.approved_release (
    upstream_commit text PRIMARY KEY CHECK (upstream_commit ~ '^[0-9a-f]{40}$'),
    sha256_hex text NOT NULL CHECK (sha256_hex ~ '^[0-9a-f]{64}$'),
    byte_length integer NOT NULL CHECK (byte_length > 0),
    UNIQUE (upstream_commit, sha256_hex)
);
INSERT INTO sports_share.approved_release VALUES
    ('e6744429ee395bc86f247348c6184bb08d4eb361',
     '8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b', 116149);

CREATE TABLE sports_share.payload (
    body bytea NOT NULL,
    sha256_hex text GENERATED ALWAYS AS (pg_catalog.encode(pg_catalog.sha256(body), 'hex')) STORED PRIMARY KEY
);
CREATE TABLE sports_share.receipt (
    batch_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    publisher text NOT NULL DEFAULT 'polymarket861' CHECK (publisher = 'polymarket861'),
    original_receipt_id text NOT NULL CHECK (btrim(original_receipt_id) <> ''),
    upstream_commit text NOT NULL,
    sha256_hex text NOT NULL REFERENCES sports_share.payload,
    upstream_published_at timestamptz CHECK (isfinite(upstream_published_at)),
    producer_observed_at timestamptz CHECK (isfinite(producer_observed_at)),
    supersedes_receipt_id text CHECK (supersedes_receipt_id <> original_receipt_id),
    imported_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (publisher, original_receipt_id),
    FOREIGN KEY (upstream_commit, sha256_hex) REFERENCES sports_share.approved_release (upstream_commit, sha256_hex),
    FOREIGN KEY (publisher, supersedes_receipt_id) REFERENCES sports_share.receipt (publisher, original_receipt_id)
);
CREATE FUNCTION sports_share.reject_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    RAISE EXCEPTION 'Shared pilot archive is append-only' USING ERRCODE = '55000';
END $$;
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON sports_share.approved_release
    FOR EACH STATEMENT EXECUTE FUNCTION sports_share.reject_mutation();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON sports_share.payload
    FOR EACH STATEMENT EXECUTE FUNCTION sports_share.reject_mutation();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON sports_share.receipt
    FOR EACH STATEMENT EXECUTE FUNCTION sports_share.reject_mutation();

CREATE FUNCTION sports_share.ingest_openfootball(
    p_original_receipt_id text, p_upstream_commit text, p_body bytea,
    p_upstream_published_at timestamptz DEFAULT NULL,
    p_producer_observed_at timestamptz DEFAULT NULL,
    p_supersedes_receipt_id text DEFAULT NULL
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    digest_hex text := encode(sha256(p_body), 'hex');
    existing sports_share.receipt%ROWTYPE;
    new_batch bigint;
BEGIN
    IF NOT EXISTS (
        SELECT FROM sports_share.approved_release
        WHERE upstream_commit = p_upstream_commit AND sha256_hex = digest_hex
          AND byte_length = octet_length(p_body)
    ) THEN
        RAISE EXCEPTION 'Bytes or revision do not match a registered OpenFootball season file'
            USING ERRCODE = '22023';
    END IF;
    -- The batch ID is allocated while this writer lock is held until commit.
    -- A later transaction cannot publish a higher cursor before this one finishes.
    LOCK TABLE sports_share.receipt IN SHARE ROW EXCLUSIVE MODE;
    SELECT * INTO existing FROM sports_share.receipt
      WHERE publisher = 'polymarket861' AND original_receipt_id = p_original_receipt_id;
    IF FOUND THEN
        IF (existing.upstream_commit, existing.sha256_hex, existing.upstream_published_at,
            existing.producer_observed_at, existing.supersedes_receipt_id) IS DISTINCT FROM
           (p_upstream_commit, digest_hex, p_upstream_published_at, p_producer_observed_at, p_supersedes_receipt_id) THEN
            RAISE EXCEPTION 'Conflicting evidence for an existing publisher receipt' USING ERRCODE = '23505';
        END IF;
    END IF;
    INSERT INTO sports_share.payload (body) VALUES (p_body) ON CONFLICT (sha256_hex) DO NOTHING;
    IF NOT EXISTS (SELECT FROM sports_share.payload WHERE sha256_hex = digest_hex AND body = p_body) THEN
        RAISE EXCEPTION 'Conflicting original bytes for a registered digest' USING ERRCODE = '23505';
    END IF;
    IF existing.batch_id IS NOT NULL THEN
        RETURN existing.batch_id;
    END IF;
    INSERT INTO sports_share.receipt
        (original_receipt_id, upstream_commit, sha256_hex, upstream_published_at, producer_observed_at, supersedes_receipt_id)
    VALUES
        (p_original_receipt_id, p_upstream_commit, digest_hex, p_upstream_published_at, p_producer_observed_at,
         p_supersedes_receipt_id)
    RETURNING batch_id INTO new_batch;
    RETURN new_batch;
END $$;

CREATE VIEW sports_share.openfootball_batches WITH (security_barrier = true) AS
    SELECT r.batch_id, r.publisher, r.original_receipt_id, 'OpenFootball'::text AS source_family,
           '2022-23/en.1.json'::text AS source_path, 'CC0-1.0'::text AS license_id,
           r.upstream_commit, r.sha256_hex, octet_length(p.body) AS byte_length,
           r.upstream_published_at, r.producer_observed_at, r.imported_at, r.supersedes_receipt_id, p.body
    FROM sports_share.receipt AS r JOIN sports_share.payload AS p USING (sha256_hex);

REVOKE ALL ON ALL TABLES IN SCHEMA sports_share FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA sports_share FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA sports_share FROM PUBLIC;
GRANT USAGE ON SCHEMA sports_share TO sports_share_publisher, sports_share_alpha_reader, sports_share_peer_reader;
GRANT EXECUTE ON FUNCTION sports_share.ingest_openfootball(text,text,bytea,timestamptz,timestamptz,text)
    TO sports_share_publisher;
GRANT SELECT ON sports_share.openfootball_batches TO sports_share_alpha_reader, sports_share_peer_reader;
\endif

-- This also runs on a repeat installation. It makes no change to existing ACLs or objects.
DO $$
DECLARE
    schema_oid oid := 'sports_share'::regnamespace;
    role_name text;
    ingest oid := to_regprocedure('sports_share.ingest_openfootball(text,text,bytea,timestamptz,timestamptz,text)');
    schema_owner oid;
BEGIN
    SELECT nspowner INTO schema_owner FROM pg_catalog.pg_namespace WHERE oid = schema_oid;
    IF obj_description(schema_oid, 'pg_namespace') IS DISTINCT FROM 'OpenFootball 2022/23 shared pilot schema v1'
       OR ingest IS NULL OR to_regclass('sports_share.openfootball_batches') IS NULL
       OR (SELECT count(*) FROM pg_catalog.pg_class WHERE relnamespace = schema_oid AND relkind IN ('r','v')) <> 4
       OR (SELECT count(*) FROM pg_catalog.pg_class WHERE relnamespace = schema_oid AND relkind = 'S') <> 1
       OR (SELECT count(*) FROM pg_catalog.pg_proc WHERE pronamespace = schema_oid) <> 2
       OR (SELECT count(*) FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid
           WHERE c.relnamespace = schema_oid AND c.relkind = 'r' AND t.tgname = 'immutable' AND t.tgenabled = 'O'
             AND t.tgtype = 58 AND t.tgfoid = to_regprocedure('sports_share.reject_mutation()')) <> 3 THEN
        RAISE EXCEPTION 'Occupied or incompatible sports_share namespace';
    END IF;
    IF NOT EXISTS (SELECT FROM sports_share.approved_release
        WHERE upstream_commit = 'e6744429ee395bc86f247348c6184bb08d4eb361' AND byte_length = 116149
        AND sha256_hex = '8d09f0f9846981626cdfec48903e1f21e7c79aabe6f92535c9e092e8e79b808b') THEN
        RAISE EXCEPTION 'Missing pinned pilot release';
    END IF;
    -- Fail on pre-existing default grants to other roles. Never repair their ACLs implicitly.
    IF EXISTS (
        WITH a(kind, owner_id, grants) AS (
            SELECT 'n'::"char", nspowner, nspacl FROM pg_catalog.pg_namespace WHERE oid = schema_oid
            UNION ALL SELECT CASE WHEN relkind = 'S' THEN 'S' ELSE 'r' END::"char", relowner, relacl
                FROM pg_catalog.pg_class WHERE relnamespace = schema_oid AND relkind IN ('r','v','S')
            UNION ALL SELECT 'f'::"char", proowner, proacl FROM pg_catalog.pg_proc WHERE pronamespace = schema_oid
        )
        SELECT FROM a CROSS JOIN LATERAL aclexplode(coalesce(grants, acldefault(kind, owner_id))) AS g
        WHERE owner_id <> schema_owner OR (g.grantee <> owner_id AND (g.is_grantable OR g.grantee NOT IN
            ('sports_share_publisher'::regrole, 'sports_share_alpha_reader'::regrole, 'sports_share_peer_reader'::regrole)))
    ) THEN
        RAISE EXCEPTION 'Unexpected owner or access grant in pilot schema';
    END IF;
    FOREACH role_name IN ARRAY ARRAY['sports_share_publisher', 'sports_share_alpha_reader', 'sports_share_peer_reader'] LOOP
        IF pg_has_role(role_name, schema_owner, 'MEMBER') OR NOT has_schema_privilege(role_name, schema_oid, 'USAGE')
           OR has_schema_privilege(role_name, schema_oid, 'CREATE')
           OR has_function_privilege(role_name, ingest, 'EXECUTE') <> (role_name = 'sports_share_publisher')
           OR has_function_privilege(role_name, 'sports_share.reject_mutation()', 'EXECUTE')
           OR has_table_privilege(role_name, 'sports_share.openfootball_batches', 'SELECT') <> (role_name <> 'sports_share_publisher')
           OR EXISTS (
               SELECT FROM pg_catalog.pg_class WHERE relnamespace = schema_oid AND relkind IN ('r','v')
                 AND (has_table_privilege(role_name, oid, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES,MAINTAIN')
                   OR (relkind = 'r' AND has_table_privilege(role_name, oid, 'SELECT')))
           ) OR has_sequence_privilege(role_name, pg_get_serial_sequence('sports_share.receipt','batch_id'),
                                       'USAGE,SELECT,UPDATE') THEN
            RAISE EXCEPTION 'Incompatible publisher or consumer privileges';
        END IF;
    END LOOP;
END $$;
COMMIT;
