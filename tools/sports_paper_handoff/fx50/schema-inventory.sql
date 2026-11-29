-- Read within a repeatable-read, read-only transaction. Emit catalog counts and a
-- structural digest without returning SQL expressions, role names or table data.
WITH relations AS (
    SELECT c.oid, c.relname::text AS name, c.relkind
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'football_notify'
      AND c.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
), objects (kind, name, subkey, definition) AS (
    SELECT 'relation', r.name, '', r.relkind::text FROM relations AS r
    UNION ALL
    SELECT 'column', r.name, a.attnum::text,
           jsonb_build_array(a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod),
                             a.attnotnull, a.attidentity, a.attgenerated,
                             pg_catalog.pg_get_expr(d.adbin, d.adrelid))::text
    FROM relations AS r
    JOIN pg_catalog.pg_attribute AS a ON a.attrelid = r.oid
    LEFT JOIN pg_catalog.pg_attrdef AS d ON d.adrelid = r.oid AND d.adnum = a.attnum
    WHERE a.attnum > 0 AND NOT a.attisdropped
    UNION ALL
    SELECT 'constraint', r.name, c.conname::text,
           jsonb_build_array(pg_catalog.pg_get_constraintdef(c.oid, false), c.convalidated)::text
    FROM relations AS r JOIN pg_catalog.pg_constraint AS c ON c.conrelid = r.oid
    UNION ALL
    SELECT 'index', r.name, c.relname::text,
           jsonb_build_array(pg_catalog.pg_get_indexdef(i.indexrelid), i.indisvalid)::text
    FROM relations AS r JOIN pg_catalog.pg_index AS i ON i.indrelid = r.oid
    JOIN pg_catalog.pg_class AS c ON c.oid = i.indexrelid
    UNION ALL
    SELECT 'sequence', r.name, '',
           jsonb_build_array(s.seqstart, s.seqincrement, s.seqmin, s.seqmax, s.seqcache, s.seqcycle)::text
    FROM relations AS r JOIN pg_catalog.pg_sequence AS s ON s.seqrelid = r.oid
    UNION ALL
    SELECT 'view', r.name, '', pg_catalog.pg_get_viewdef(r.oid, false)
    FROM relations AS r WHERE r.relkind IN ('v', 'm')
    UNION ALL
    SELECT 'trigger', r.name, t.tgname::text,
           jsonb_build_array(pg_catalog.pg_get_triggerdef(t.oid, false), t.tgenabled)::text
    FROM relations AS r JOIN pg_catalog.pg_trigger AS t ON t.tgrelid = r.oid
    WHERE NOT t.tgisinternal
)
SELECT
    (SELECT count(*) FROM relations WHERE relkind IN ('r','p')) AS tables,
    count(*) FILTER (WHERE kind = 'column') AS catalog_columns,
    count(*) FILTER (WHERE kind = 'constraint') AS constraints,
    count(*) FILTER (WHERE kind = 'index') AS indexes,
    count(*) FILTER (WHERE kind = 'sequence') AS sequences,
    count(*) FILTER (WHERE kind = 'view') AS views,
    count(*) FILTER (WHERE kind = 'trigger') AS user_triggers,
    encode(sha256(convert_to(
        jsonb_agg(jsonb_build_array(kind, name, subkey, definition)
                  ORDER BY kind COLLATE "C", name COLLATE "C", subkey COLLATE "C",
                           definition COLLATE "C")::text,
        'UTF8')), 'hex') AS selected_structure_sha256
FROM objects;
