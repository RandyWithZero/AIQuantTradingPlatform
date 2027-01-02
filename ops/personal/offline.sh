#!/bin/sh
set -eu

personal_error() { echo "personal: $*" >&2; exit 1; }
require_file() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ -r "$1" ] && [ -s "$1" ] ||
        personal_error "need a readable nonempty regular file: $1"
}

# Hash the byte-sorted list of sha256sum rows, including names and final LF.
check_manifest() {
    pin=$1
    shift
    rows=$(sha256sum "$@")
    sum=$(printf '%s\n' "$rows" | sha256sum)
    [ "${sum%% *}" = "$pin" ] || personal_error "manifest mismatch: $1"
}

check_cjk() {
    unexpected=$(find . ! -type d ! -type f -print -quit)
    [ -z "$unexpected" ] || personal_error "unexpected font entry: $unexpected"
    for font in opentype/noto/*.ttc; do require_file "$font"; done
    check_manifest 7a448bbc3ae8a8bf180c1671965701d8284e0e37a3fbe4c10c33dea333d007c1 opentype/noto/*.ttc
    echo '93a23ba073996edb8b42d6c89ebc2ec5fd2101ce82cb65ba0db358dabf55ca22  /etc/fonts/fonts.conf' |
        sha256sum --strict -c -
    for rule in /etc/fonts/conf.d/*.conf; do
        target=/usr/share/fontconfig/conf.avail/${rule##*/}
        [ "$(readlink "$rule")" = "$target" ] && [ "$(readlink -e "$rule")" = "$target" ] ||
            personal_error "bad link: $rule"
        require_file "$target"
        [ "$target" -ef "/rt/libroot$target" ] || personal_error "bad target: $target"
    done
    check_manifest e7ddaa68eda30e1f2bdc19b1942366c07f2228d4b0de5222d04b814b0f9d05c5 /etc/fonts/conf.d/*.conf
    [ ! -e /etc/fonts/local.conf ] && [ ! -L /etc/fonts/local.conf ] ||
        personal_error "unexpected local font configuration"
    for dir in /usr/local/share/fonts /var/cache/fontconfig; do
        [ ! -L "$dir" ] || personal_error "unexpected link: $dir"
        [ -e "$dir" ] || continue
        extra=$(find "$dir" ! -type d -print -quit)
        [ -z "$extra" ] || personal_error "unexpected input: $dir"
    done
    cd /src
    awk '$2 == "/src/apps/web/personal/dist" && $4 ~ /^ro,/ {ro++}
         index($2, "/src/apps/web/personal/dist/") == 1 {bad=1}
         END {exit !(ro == 1 && !bad)}' /proc/mounts ||
        personal_error "need a separate read-only dist mount"
    assets=$(find apps/web/personal/dist ! -type d -printf x)
    [ "${#assets}" = 3 ] || personal_error "unexpected dist count"
    for asset in apps/web/personal/dist/*; do require_file "$asset"; done
    check_manifest 3a2dd12fce9704b6aa70d45c828df88d7c38bf64dace257ed2207982120e5cc5 apps/web/personal/dist/*
}

check_capture_dir() {
    # Compare bind roots, not just mount points. Siblings may share a device.
    awk '
        { dev[NR]=$3; root[NR]=($4 == "/" ? "/" : $4 "/") }
        $5 == "/out" { if (out || $6 !~ /^rw,/) bad=1; out=NR }
        $5 == "/work" { work++ }
        index($5, "/out/") == 1 { bad=1 }
        END {
            if (!out || work != 1 || bad) exit 1
            for (i=1; i<=NR; i++)
                if (i != out && dev[i] == dev[out] &&
                    (index(root[i], root[out]) == 1 || index(root[out], root[i]) == 1))
                    exit 1
        }
    ' /proc/self/mountinfo || personal_error "need a separate writable /out mount"
    [ -d /out ] && [ ! -L /out ] && [ -r /out ] && [ -w /out ] && [ -x /out ] &&
        [ "$(stat -c %u:%a /out)" = "$(id -u):700" ] || personal_error "need private /out"
    first=$(find /out -mindepth 1 -print -quit)
    [ -z "$first" ] || personal_error "need empty /out"
}

profile=
case "${1:-}" in
    build) writable=/out ;;
    start-new|start-existing) writable=/work ;;
    browser|browser-cjk) writable=/tmp; profile=$1 ;;
    *) personal_error "unknown mode" ;;
esac
[ -n "$profile" ] || [ "$#" -eq 1 ] || personal_error "unexpected arguments"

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

if [ -n "$profile" ]; then
    shift
    [ "$#" -gt 0 ] || personal_error "missing browser case"
    if [ "$profile" = browser-cjk ]; then
        # Authorization and same-batch material checks belong to the outer launcher.
        [ -z "${NODE_OPTIONS+x}${NODE_PATH+x}" ] || personal_error "unexpected Node environment"
        [ "$1" = NAVIGATION ] || personal_error "expected browser-cjk NAVIGATION"
        if [ "$#" -ne 1 ]; then
            [ "$#" -eq 3 ] && [ "$2" = --screenshots ] && [ "$3" = /out/nav ] ||
                personal_error "expected --screenshots /out/nav"
            check_capture_dir
        fi
    fi
    for dir in /rt /usr/share/fonts /etc/fonts /usr/share/fontconfig; do
        awk -v dir="$dir" '
            $2 == dir && $4 ~ /^ro,/ { ro++ }
            index($2, dir "/") == 1 { bad=1 }
            END { exit !(ro == 1 && !bad) }
        ' /proc/mounts || personal_error "need read-only B2 mount: $dir"
        [ "$dir" = /rt ] || [ "$dir" -ef "/rt/libroot$dir" ] ||
            personal_error "wrong B2 mount source: $dir"
    done
    # The absolute conf.d links must resolve inside the container.
    require_file /etc/fonts/fonts.conf
    for rule in /etc/fonts/conf.d/*.conf; do
        [ -f "$rule" ] && [ -r "$rule" ] && [ -s "$rule" ] ||
            personal_error "unreadable Fontconfig rule: $rule"
    done
    (
        cd /usr/share/fonts
        export LC_ALL=C
        entries=$(find . ! -type d -printf x)
        if [ "$profile" = browser-cjk ]; then
            [ "${#entries}" = 16 ] || personal_error "unexpected CJK font count"
        else
            [ "${#entries}" = 12 ] || personal_error "unexpected B2 font count"
        fi
        for font in truetype/liberation/*.ttf; do require_file "$font"; done
        check_manifest 624bbc37f90ed4f42c6165dbef48fa13bbeb956a6ddcf64a53f87a72b6fd044d truetype/liberation/*.ttf
        echo "B2 Liberation: 12 files, read-only"
        if [ "$profile" = browser-cjk ]; then
            check_cjk
            echo "CJK: 4 TTC, Fontconfig and dist verified"
        fi
    )
    HOME=$(mktemp -d /tmp/browser.XXXXXXXXXX)
    export HOME
    export CHROME_PATH=/src/ops/personal/chrome.sh
    libs=/rt/libroot/usr/lib/x86_64-linux-gnu
    export CHROME_LIBS="/rt/chrome-headless-shell-linux64:$libs:$libs/pulseaudio:/rt/libroot/lib/x86_64-linux-gnu"
    cd apps/web
    exec /rt/bin/node personal/browser.mjs "$@"
fi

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
