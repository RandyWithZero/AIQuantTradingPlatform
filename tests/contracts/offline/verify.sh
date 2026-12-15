#!/bin/bash
# Run from the checkout root with an empty environment (see simulator-recovery.md).
set -euo pipefail
umask 077
lock=$(realpath tests/contracts/offline)
wheels=$(realpath "${1:?directory with the four wheels}")
out=${2:?new output directory}
mkdir "$out"
out=$(realpath "$out")
sha256sum -c "$lock/host.sha256"
(cd "$wheels" && sha256sum -c "$lock/wheels.sha256")
system=/usr/lib/python3/dist-packages
(cd "$system" && sha256sum --quiet -c "$lock/system-files.sha256")

tmp=$(mktemp -d "$out/work.XXXXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
# pytest uses getpass.getuser for its temporary directory. Avoid a host NSS lookup.
export USER=offline LOGNAME=offline
export HOME="$tmp" TMPDIR="$tmp" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
export PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTEST_ADDOPTS="-p no:cacheprovider"
/usr/bin/python3.12 -I -B -m venv --without-pip "$tmp/env"
export PATH="$tmp/env/bin:/usr/bin:/bin"
site="$tmp/env/lib/python3.12/site-packages"
while read -r hash name; do
    mkdir -p "$site/$(dirname "$name")"
    cp "$system/$name" "$site/$name"
done < "$lock/system-files.sha256"
(cd "$site" && sha256sum --quiet -c "$lock/system-files.sha256")
while read -r hash name; do
    python -I -B -m zipfile -e "$wheels/$name" "$site"
done < "$lock/wheels.sha256"

observe() {
    local label=$1
    shift
    /usr/bin/strace -f -qq -e trace=network -e signal=none -o "$out/$label.network" \
        /usr/bin/python3.12 -I -S -B "$lock/restrict.py" "$@" > "$out/$label.log" 2>&1
    cat "$out/$label.log"
    test ! -s "$out/$label.network"
}
observe imports python "$lock/imports.py"
observe contracts python -m pytest tests/contracts -q
observe history python -m pytest tests/contracts/test_history.py tests/contracts/test_recovery.py -q
