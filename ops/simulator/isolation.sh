# Sourced with -eu inside both services before running any test code.
test "$(id -u)" != 0
test "$(ls /sys/class/net)" = lo
test "$(wc -l < /proc/net/route)" -eq 1
test ! -e /var/run/docker.sock
test ! -e /run/secrets
test -z "${OPS_SYNTHETIC_CANARY+x}"
test "$MODE/$ACCOUNT_ID/$LIVE_ENABLED/$ALLOW_OPTIONS" = SIMULATOR/A/false/false
grep -Eq '^CapEff:[[:space:]]+0+$' /proc/self/status
grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status
awk '$2 == "/" && $4 ~ /^ro,/ {ok=1} END {exit !ok}' /proc/mounts
echo "uid=$(id -u) root=ro caps=0 net=lo routes=0 docker_socket=absent secrets=absent canary=absent SIMULATOR/A live=false options=false"
