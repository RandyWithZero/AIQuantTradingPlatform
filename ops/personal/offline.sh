#!/bin/sh
set -eu

personal_error() { echo "personal: $*" >&2; exit 1; }
require_file() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ -r "$1" ] && [ -s "$1" ] ||
        personal_error "need a readable nonempty regular file: $1"
}

[ "$#" -eq 1 ] || personal_error "expected build, start-new or start-existing"
case "$1" in
    build) writable=/out ;;
    start-new|start-existing) writable=/work ;;
    *) personal_error "unknown mode" ;;
esac

cd /src
. ./ops/simulator/isolation.sh
awk -v data="$writable" '
    $2 == "/src" { src++ }
    ($2 == "/src" || index($2, "/src/") == 1) && $4 !~ /^ro,/ { bad=1 }
    $2 == data && $4 ~ /^rw,/ { rw++ }
    index($2, data "/") == 1 { bad=1 }
    END { exit !(src == 1 && rw == 1 && !bad) }
' /proc/mounts || personal_error "need read-only /src and separate writable $writable"
[ -w "$writable" ] && [ -x "$writable" ] || personal_error "cannot write $writable"
umask 077

if [ "$1" = build ]; then
    cd apps/web
    bundler=node_modules/@esbuild/linux-x64/bin/esbuild
    require_file "$bundler"
    [ -x "$bundler" ] || personal_error "esbuild not executable"
    require_file personal/index.html
    require_file personal/app.jsx
    require_file node_modules/react/package.json
    require_file node_modules/react-dom/package.json
    unset NODE_PATH
    mkdir /out/dist
    "$bundler" personal/app.jsx --bundle --jsx=automatic --target=chrome149 --outfile=/out/dist/app.js
    require_file /out/dist/app.js
    require_file /out/dist/app.css
    cp personal/index.html /out/dist/index.html
    exit 0
fi

dist=apps/web/personal/dist
[ ! -L "$dist" ] || personal_error "unexpected dist link"
for asset in index.html app.js app.css; do require_file "$dist/$asset"; done
require_file backend/personal/__main__.py
require_file backend/backtest/offline.py
require_file backend/backtest/event_engine.py
require_file backend/backtest/micro.py
db=/work/demo.sqlite3
if [ "$1" = start-new ]; then
    entries=$(find /work -mindepth 1 -print -quit)
    [ -z "$entries" ] || personal_error "new account requires an empty /work"
    db_mode=new
else
    require_file "$db"
    [ -w "$db" ] && [ "$(stat -c %h "$db")" = 1 ] || personal_error "need writable database with one link"
    db_mode=existing
fi

# A fresh cache per process, even when reopening the same account. Reject
# bind aliases of the scratch filesystem (including /work or a /src child).
awk '
    { mounts[$3]++ }
    $5 == "/tmp" {
        count++
        dev=$3
        if ($4 != "/" || $6 !~ /^rw,/ || $(NF-2) != "tmpfs") bad=1
    }
    index($5, "/tmp/") == 1 { bad=1 }
    END { exit !(count == 1 && mounts[dev] == 1 && !bad) }
' /proc/self/mountinfo || personal_error "need a dedicated writable /tmp tmpfs"
scratch=$(mktemp -d /tmp/personal.XXXXXXXXXX) || personal_error "cannot create private cache"
mkdir "$scratch/mpl" "$scratch/cache" "$scratch/config"
unset MATPLOTLIBRC TMP TEMP
export MPLBACKEND=Agg MPLCONFIGDIR="$scratch/mpl" XDG_CACHE_HOME="$scratch/cache"
export HOME="$scratch" TMPDIR="$scratch" XDG_CONFIG_HOME="$scratch/config" PYTHONNOUSERSITE=1
exec python -B -m backend.personal --db "$db" --db-mode "$db_mode"
