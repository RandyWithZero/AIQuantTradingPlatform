#!/bin/sh
set -eu

# Playwright passes its own environment. Keep the resolver policy on the executable.
for arg do
    case "$arg" in
        --host-resolver-rules*|--host-rules*) echo "conflicting Chrome rules" >&2; exit 1 ;;
    esac
done
exec /rt/chrome-headless-shell-linux64/chrome-headless-shell \
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1' "$@"
