. /ops/isolation.sh
awk '($2=="/src" || $2=="/wheels" || $2=="/run/data01") && $4 ~ /^ro,/ {n++}
     END {exit n!=3}' /proc/mounts
python --version
python -I -B - <<'PY'
import socket
with socket.socket(socket.AF_UNIX) as client:
    client.settimeout(3)
    client.connect("/run/data01/.s.PGSQL.5432")
print("source, wheels and socket mount read-only, Unix socket reachable")
PY
case "$1" in
    selftest) exit 0 ;;
    contracts) lock=/ops/contracts.lock ;;
    data) lock=/src/tests/data/requirements.txt; export DATA01_OPS_TEST=1 ;;
    *) exit 64 ;;
esac
shift
export HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
python -I -m pip --isolated install -q --no-cache-dir --no-index --disable-pip-version-check \
    --find-links=/wheels --only-binary=:all: --require-hashes --target=/tmp/deps -r "$lock"
echo 'offline install OK'
export PYTHONPATH=/tmp/deps
exec "$@"
