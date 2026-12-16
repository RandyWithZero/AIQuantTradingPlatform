#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
ops=ops/simulator
mode=${1:-selftest}
if (( $# )); then shift; fi
case "$mode" in
    config|selftest|sql) (( $# == 0 )) || exit 64 ;;
    contracts|data) (( $# > 0 )) || exit 64 ;;
    *) echo 'usage: run.sh config|selftest|sql|{contracts|data} COMMAND ...' >&2; exit 64 ;;
esac

# Use an independent project and empty Docker client home for every invocation.
[[ -z ${DOCKER_HOST:-} && ${DOCKER_CONTEXT:-default} == default ]] || exit 64
[[ $(hostname) == "${EXPECTED_HOST:?set the approved node name}" ]] || exit 64
[[ $(docker context show) == default && -S /var/run/docker.sock ]] || exit 64
[[ $(docker context inspect default --format '{{.Endpoints.docker.Host}}') == unix:///var/run/docker.sock ]] || exit 64
project=sim-$(cat /proc/sys/kernel/random/uuid)
input=$(mktemp -d "$PWD/.sim.XXXXXXXX")
started=0
local_docker() {
    env -i PATH="$PATH" HOME="$input" INPUT="$input" docker --context default "$@"
}
compose() {
    local_docker compose --env-file /dev/null -f "$ops/compose.yaml" -p "$project" "$@"
}
cleanup() {
    local rc=$?
    trap - EXIT
    if (( started )); then
        if ! compose down --volumes --timeout 5; then
            echo "cleanup failed: $project" >&2
            if (( rc == 0 )); then rc=1; fi
        fi
    fi
    rm -rf -- "$input"
    echo "project=$project rc=$rc"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
[[ $(local_docker info --format '{{.Name}}') == "$EXPECTED_HOST" ]] || exit 64
echo "project=$project node=verified docker=default/local mode=$mode"
mkdir "$input/src" "$input/wheels"
compose config -q
echo 'compose config OK'
if [[ $mode == config ]]; then exit 0; fi

# Export only committed test inputs. Never bind the checkout or a host cache.
if [[ $mode == contracts || $mode == data ]]; then
    rev=$(git rev-parse --verify --end-of-options "${SOURCE_REV:-HEAD}^{commit}")
    echo "source=$rev"
    git ls-tree -r --name-only "$rev" -- contracts tests backend db/migrations |
        grep -E '^(contracts/.*\.json|tests/.*\.(py|json)|backend/.*\.py|db/migrations/.*\.sql|tests/data/requirements\.txt)$' > "$input/files"
    mapfile -t files < "$input/files"
    git --literal-pathspecs archive "$rev" -- "${files[@]}" | tar -x -C "$input/src"
    [[ -z $(find "$input/src" -type l -print -quit) ]] || exit 64
    lock=$ops/contracts.lock
    if [[ $mode == data ]]; then lock="$input/src/tests/data/requirements.txt"; fi
    echo "lock=$(sha256sum < "$lock")"
    for wheel in "${WHEELS:?supply offline wheels}"/*.whl; do
        [[ -f $wheel && ! -L $wheel ]] || exit 64
        digest=$(sha256sum < "$wheel")
        if grep -Fq -- "--hash=sha256:${digest%% *}" "$lock"; then
            install -m 0444 -- "$wheel" "$input/wheels/"
        fi
    done
fi

start_db() {
    started=1
    if ! compose up --wait --wait-timeout 60 --pull never db; then
        compose logs db >&2
        exit 1
    fi
    compose exec -T db sh -eu /ops/isolation.sh
    compose exec -T db psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
CREATE ROLE data01_test LOGIN;
CREATE DATABASE data01_test;
REVOKE ALL ON DATABASE data01_test FROM PUBLIC;
GRANT CONNECT, CREATE, TEMP ON DATABASE data01_test TO data01_test;
SQL
}
client() {
    compose exec -T --user 1000:1000 db "$@"
}
sql() {
    client psql -X -v ON_ERROR_STOP=1 "$@"
}
start_db < /dev/null
case "$mode" in
    sql) sql -f - ;;
    contracts|data) compose run --rm --no-deps -T runner "$mode" "$@" ;;
    selftest)
        compose run --rm --no-deps -T runner selftest
        sql -Atc "SELECT version()"
        [[ $(sql -Atc "SELECT current_user, current_database(), inet_server_addr() IS NULL,
            current_setting('listen_addresses') = '', current_setting('TimeZone'), rolsuper,
            rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname=current_user") == \
            'data01_test|data01_test|t|t|UTC|f|f|f' ]]
        if sql -U postgres -d postgres -c 'SELECT 1' >/dev/null 2>&1; then exit 1; fi
        echo 'socket-only, UTC, limited role, admin denied'
        sql < "$ops/check.sql"
        rows='SELECT id FROM probe.rows ORDER BY id'
        [[ $(sql -Atc "$rows") == 1 ]]
        echo 'committed=1 rolled_back=2 verified on new connection'
        client pg_dump -n probe --no-owner --no-privileges > "$input/probe.sql"
        compose down --volumes
        start_db
        [[ $(sql -Atc "SELECT to_regnamespace('probe') IS NULL") == t ]]
        echo 'recreated database empty'
        sql -q < "$input/probe.sql"
        [[ $(sql -Atc "$rows") == 1 ]]
        echo 'synthetic restore OK'
        ;;
esac
