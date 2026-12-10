#!/usr/bin/env bash
# Usage: test-upgrade.sh FROM_IMAGE TO_IMAGE
#
# Both images must be in the local Docker image store. PG_MAJOR and
# VCHORD_VERSION must be TO_IMAGE's. Starts a CloudNativePG cluster on
# FROM_IMAGE in a new kind cluster, builds a vchordrq index, switches imageName
# to TO_IMAGE and fails unless the server runs PG_MAJOR, vchord updates to
# VCHORD_VERSION, and queries still read the same index files. Deletes the kind
# cluster on exit.
set -euo pipefail
: "${PG_MAJOR:?}" "${VCHORD_VERSION:?}"

# renovate: datasource=github-releases depName=cloudnative-pg/cloudnative-pg extractVersion=^v(?<version>.+)$
CNPG_VERSION=1.31.0

from="$1"
to="$2"
kind_cluster=cnpg-upgrade
pod=vchord-1

archive="$(mktemp)"

diagnose() {
    kubectl get cluster,pods,jobs -o wide
    kubectl get cluster vchord -o yaml
    kubectl get events --sort-by=.lastTimestamp
    for p in $(kubectl get pods -o name); do
        kubectl logs --all-containers --tail=100 "$p"
    done
    kubectl -n cnpg-system logs deployment/cnpg-controller-manager --tail=200
}
on_exit() {
    local status=$?
    if [ "$status" -ne 0 ]; then
        (set +e; diagnose) >&2
    fi
    rm -f "$archive"
    kind delete cluster --name "$kind_cluster"
}
trap on_exit EXIT

kind create cluster --name "$kind_cluster" --wait 180s
platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')"
for image in "$from" "$to"; do
    docker save --platform "$platform" --output "$archive" "$image"
    kind load image-archive --name "$kind_cluster" "$archive"
done
kubectl apply --server-side \
    -f "https://github.com/cloudnative-pg/cloudnative-pg/releases/download/v${CNPG_VERSION}/cnpg-${CNPG_VERSION}.yaml"
kubectl -n cnpg-system rollout status deployment/cnpg-controller-manager --timeout=180s

psql() {
    kubectl exec -i "$pod" -c postgres -- \
        psql --dbname=app --no-psqlrc --quiet --tuples-only --no-align --set=ON_ERROR_STOP=1 "$@"
}

# Waits until the cluster is healthy with every instance running IMAGE.
wait_for_image() {
    local image="$1" deadline=$((SECONDS + 600)) state
    while :; do
        state="$(kubectl get cluster vchord \
            -o jsonpath='{.status.phase}|{.status.image}|{.status.readyInstances}' 2>/dev/null || true)"
        if [ "$state" = "Cluster in healthy state|${image}|1" ] &&
            [ "$(kubectl get pod "$pod" -o jsonpath='{.spec.containers[0].image}' 2>/dev/null)" = "$image" ]; then
            return 0
        fi
        if [ "$SECONDS" -ge "$deadline" ]; then
            echo "cluster did not become healthy on ${image}; last phase|image|ready: ${state}" >&2
            return 1
        fi
        sleep 5
    done
}

kubectl apply -f - <<EOF
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: vchord
spec:
  instances: 1
  imageName: ${from}
  imagePullPolicy: Never
  postgresql:
    shared_preload_libraries:
      - vchord
  storage:
    size: 1Gi
EOF
wait_for_image "$from"

psql <<'SQL'
CREATE EXTENSION vchord CASCADE;
CREATE TABLE items (id integer PRIMARY KEY, embedding vector(3) NOT NULL);
INSERT INTO items
SELECT i, ARRAY[i % 7, i % 11, i % 13]::real[]::vector
FROM generate_series(1, 1000) AS i;
CREATE INDEX items_embedding_idx ON items USING vchordrq (embedding vector_l2_ops);
SQL
index="$(psql --command="SELECT oid || '/' || pg_relation_filenode(oid) FROM pg_class WHERE relname = 'items_embedding_idx'")"
echo "before: $(psql --command="SELECT version()"), vchord $(psql --command="SELECT extversion FROM pg_extension WHERE extname = 'vchord'")"

kubectl patch cluster vchord --type=merge --patch="{\"spec\":{\"imageName\":\"${to}\"}}"
wait_for_image "$to"

psql --command="ALTER EXTENSION vchord UPDATE"
echo "after: $(psql --command="SELECT version()"), vchord $(psql --command="SELECT extversion FROM pg_extension WHERE extname = 'vchord'")"

psql --set=major="$PG_MAJOR" --set=vchord="$VCHORD_VERSION" --set=index="$index" <<'SQL'
SET upgrade_test.major = :'major';
SET upgrade_test.vchord = :'vchord';
SET upgrade_test.index = :'index';
DO $$
DECLARE
    -- No two rows lie at the same distance from this point.
    query constant text := $q$SELECT string_agg(id::text, ',' ORDER BY rank) FROM (
        SELECT id, row_number() OVER () AS rank
        FROM (SELECT id FROM items ORDER BY embedding <-> '[3.1,5.2,7.3]' LIMIT 5) AS n
    ) AS ranked$q$;
    major integer := current_setting('server_version_num')::integer / 10000;
    expected_major integer := current_setting('upgrade_test.major')::integer;
    expected_vchord text := current_setting('upgrade_test.vchord');
    expected_index text := current_setting('upgrade_test.index');
    index text;
    installed text;
    plan text;
    exact text;
    found text;
BEGIN
    IF major <> expected_major THEN
        RAISE EXCEPTION 'expected PostgreSQL %, got %', expected_major, major;
    END IF;
    SELECT extversion INTO installed FROM pg_extension WHERE extname = 'vchord';
    IF installed IS DISTINCT FROM expected_vchord THEN
        RAISE EXCEPTION 'expected vchord %, got %', expected_vchord, installed;
    END IF;
    SELECT oid || '/' || pg_relation_filenode(oid) INTO index
    FROM pg_class WHERE relname = 'items_embedding_idx';
    IF index IS DISTINCT FROM expected_index THEN
        RAISE EXCEPTION 'expected index oid/filenode %, got %', expected_index, index;
    END IF;
    SET LOCAL enable_indexscan = off;
    EXECUTE query INTO exact;
    IF cardinality(string_to_array(exact, ',')) IS DISTINCT FROM 5 THEN
        RAISE EXCEPTION 'expected an exact scan to return 5 ids, got %', exact;
    END IF;
    SET LOCAL enable_indexscan = on;
    SET LOCAL enable_seqscan = off;
    EXECUTE 'EXPLAIN (FORMAT JSON) ' || query INTO plan;
    IF position('items_embedding_idx' IN plan) = 0 THEN
        RAISE EXCEPTION 'expected the query to use items_embedding_idx, plan: %', plan;
    END IF;
    EXECUTE query INTO found;
    IF found IS DISTINCT FROM exact THEN
        RAISE EXCEPTION 'expected the index to return ids %, got %', exact, found;
    END IF;
END
$$;
SQL

echo "upgrade test passed: ${from} to ${to}"
