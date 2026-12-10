#!/usr/bin/env bash
# Usage: test-cluster.sh IMAGE
#
# IMAGE must be in the local Docker image store. PG_MAJOR and VCHORD_VERSION
# must be IMAGE's. PG_VERSION, FLAVOUR, OS and PG_DIGEST name the
# CloudNativePG operand image. Starts a cluster as in the README in a new kind
# cluster, with IMAGE as an image volume extension, and fails unless vchord is
# loaded from that volume at VCHORD_VERSION on PG_MAJOR and a query uses a
# vchordrq index. Deletes the kind cluster on exit.
set -euo pipefail
: "${PG_MAJOR:?}" "${VCHORD_VERSION:?}" "${PG_VERSION:?}" "${FLAVOUR:?}" "${OS:?}" "${PG_DIGEST:?}"

# renovate: datasource=github-releases depName=cloudnative-pg/cloudnative-pg extractVersion=^v(?<version>.+)$
CNPG_VERSION=1.30.3

image="$1"
operand="ghcr.io/cloudnative-pg/postgresql:${PG_VERSION}-${FLAVOUR}-${OS}@${PG_DIGEST}"
kind_cluster=vchord-ext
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
docker save --platform "$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')" --output "$archive" "$image"
kind load image-archive --name "$kind_cluster" "$archive"
kubectl apply --server-side \
    -f "https://github.com/cloudnative-pg/cloudnative-pg/releases/download/v${CNPG_VERSION}/cnpg-${CNPG_VERSION}.yaml"
kubectl -n cnpg-system rollout status deployment/cnpg-controller-manager --timeout=180s

kubectl apply -f - <<EOF
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata:
  name: vchord
spec:
  instances: 1
  imageName: ${operand}
  postgresql:
    extensions:
      - name: vchord
        image:
          reference: ${image}
          pullPolicy: Never
    shared_preload_libraries:
      - vchord
  bootstrap:
    initdb:
      postInitApplicationSQL:
        - CREATE EXTENSION IF NOT EXISTS vchord CASCADE;
  storage:
    size: 1Gi
EOF

deadline=$((SECONDS + 600))
until [ "$(kubectl get cluster vchord -o jsonpath='{.status.phase}|{.status.readyInstances}' 2>/dev/null)" = "Cluster in healthy state|1" ]; do
    if [ "$SECONDS" -ge "$deadline" ]; then
        echo "cluster did not become healthy" >&2
        exit 1
    fi
    sleep 5
done

kubectl exec -i "$pod" -c postgres -- \
    psql --dbname=app --no-psqlrc --quiet --set=ON_ERROR_STOP=1 \
    --set=major="$PG_MAJOR" --set=vchord="$VCHORD_VERSION" <<'SQL'
SET cluster_test.major = :'major';
SET cluster_test.vchord = :'vchord';
CREATE TABLE items (id integer PRIMARY KEY, embedding vector(3) NOT NULL);
INSERT INTO items
SELECT i, ARRAY[i % 7, i % 11, i % 13]::real[]::vector
FROM generate_series(1, 1000) AS i;
CREATE INDEX items_embedding_idx ON items USING vchordrq (embedding vector_l2_ops);
DO $$
DECLARE
    query constant text := $q$SELECT id FROM items ORDER BY embedding <-> '[3,5,7]' LIMIT 5$q$;
    major integer := current_setting('server_version_num')::integer / 10000;
    expected_major integer := current_setting('cluster_test.major')::integer;
    expected_vchord text := current_setting('cluster_test.vchord');
    shipped text;
    installed text;
    plan text;
    found integer;
BEGIN
    IF major <> expected_major THEN
        RAISE EXCEPTION 'expected PostgreSQL %, got %', expected_major, major;
    END IF;
    SELECT setting || '/vchord.so' INTO shipped FROM pg_config WHERE name = 'PKGLIBDIR';
    IF pg_stat_file(shipped, true) IS NOT NULL THEN
        RAISE EXCEPTION '% exists, so vchord may not come from the image volume', shipped;
    END IF;
    IF pg_stat_file('/extensions/vchord/lib/vchord.so', true) IS NULL THEN
        RAISE EXCEPTION 'expected the image volume at /extensions/vchord';
    END IF;
    SELECT extversion INTO installed FROM pg_extension WHERE extname = 'vchord';
    IF installed IS DISTINCT FROM expected_vchord THEN
        RAISE EXCEPTION 'expected vchord %, got %', expected_vchord, installed;
    END IF;
    SET LOCAL enable_seqscan = off;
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

echo "cluster test passed: ${image} on ${operand}"
