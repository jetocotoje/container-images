#!/usr/bin/env bash
# Starts a throwaway server that finds vchord only under /extensions/vchord, as
# CloudNativePG configures an image volume extension, preloads it, builds a
# vchordrq index and fails unless a nearest-neighbour query uses it.
set -euo pipefail

ext=/extensions/vchord
shipped="$(pg_config --pkglibdir)/vchord.so"
if [ -e "$shipped" ]; then
    echo "${shipped} exists, so the test would not load vchord from ${ext}" >&2
    exit 1
fi

data="$(mktemp -d)"
cleanup() {
    pg_ctl --pgdata="$data" --mode=immediate stop >/dev/null 2>&1 || true
    rm -rf "$data"
}
trap cleanup EXIT

initdb --pgdata="$data" --auth=trust --username=postgres >/dev/null
if ! pg_ctl --pgdata="$data" --wait --log="$data/server.log" \
    --options="-c extension_control_path='\$system:${ext}/share' -c dynamic_library_path='\$libdir:${ext}/lib' -c shared_preload_libraries=vchord -c listen_addresses='' -c unix_socket_directories=$data" \
    start >/dev/null; then
    cat "$data/server.log" >&2
    exit 1
fi

psql --host="$data" --username=postgres --dbname=postgres --no-psqlrc --quiet \
    --set=ON_ERROR_STOP=1 <<'SQL'
CREATE EXTENSION vchord CASCADE;
CREATE TABLE items (id integer PRIMARY KEY, embedding vector(3) NOT NULL);
INSERT INTO items
SELECT i, ARRAY[i % 7, i % 11, i % 13]::real[]::vector
FROM generate_series(1, 1000) AS i;
CREATE INDEX items_embedding_idx ON items USING vchordrq (embedding vector_l2_ops);
SET enable_seqscan = off;

DO $$
DECLARE
    query constant text := $q$SELECT id FROM items ORDER BY embedding <-> '[3,5,7]' LIMIT 5$q$;
    plan text;
    found integer;
BEGIN
    EXECUTE 'EXPLAIN (FORMAT JSON) ' || query INTO plan;
    IF position('items_embedding_idx' IN plan) = 0 THEN
        RAISE EXCEPTION 'expected the query to use items_embedding_idx, plan: %', plan;
    END IF;
    EXECUTE 'SELECT count(*) FROM (' || query || ') AS nearest' INTO found;
    IF found <> 5 THEN
        RAISE EXCEPTION 'expected 5 rows from the index scan, got %', found;
    END IF;
END
$$;
SQL

echo "vchord test passed"
