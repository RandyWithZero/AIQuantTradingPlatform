. /ops/isolation.sh
postgres --version
# Bypass the image's root entrypoint. Only the local OS identity can bootstrap.
initdb -U postgres --auth-local=peer --auth-host=reject --locale=C --encoding=UTF8 >/dev/null
cat > "$PGDATA/pg_hba.conf" <<'HBA'
local postgres postgres peer
local data01_test data01_test trust
HBA
exec postgres -c listen_addresses= -c unix_socket_directories="$PGHOST" \
    -c timezone=UTC -c shared_buffers=32MB
