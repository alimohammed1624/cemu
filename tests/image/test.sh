#!/bin/bash
# Checks a cemu image by using it: starts a machine, connects a real headless
# browser, types into it and looks inside for the result.
#
#   tests/image/test.sh podman|docker IMAGE [on|off]
#
# The last argument is the GPU setting (default on). Only containers, volumes
# and folders named cemu-test-* are created, and they are removed at the end.
# ENGINE_CMD may name another command to call instead of podman or docker.
# CHROMIUM names the browser. Google Chrome uses UDP; ungoogled-chromium only TCP.
# SHOT=FILE saves a picture of the desktop as seen in the browser.
# shellcheck disable=SC2016  # quoted programs expand inside the machine
set -uo pipefail
engine=${1:?engine: podman or docker} image=${2:?image name} gpu=${3:-on}
here=$(cd "$(dirname "$0")" && pwd)
cmd=${ENGINE_CMD:-$engine}
name=cemu-test-$engine-$$
work=$(mktemp -d /tmp/cemu-test-XXXXXX)
export CEMU_URL_FILE=$work/url
failed=0

# shellcheck disable=SC2329
cleanup() {
    [ "$failed" = 0 ] || { echo "--- log"; "$cmd" logs "$name" 2>&1 | grep -E '^cemu' | tail -n 40; }
    "$cmd" rm -f "$name" >/dev/null 2>&1
    "$cmd" volume rm "$name" >/dev/null 2>&1
    rm -rf "$work"
}
trap cleanup EXIT
ok() { echo "ok    $*"; }
bad() { echo "FAIL  $*"; failed=1; }
check() { # check TEXT COMMAND...
    local text=$1
    shift
    if "$@" >/dev/null 2>&1; then ok "$text"; else bad "$text"; fi
}
inside() { "$cmd" exec "$name" "$@"; }
run() { "$cmd" exec "$name" cemu-run "$@"; }
status() { inside cemu-status --json 2>/dev/null; }
wait_ready() {
    local end=$((SECONDS + ${1:-40}))
    until status | jq -e '.ready and .gpu.encoder' >/dev/null 2>&1; do
        ((SECONDS < end)) || return 1
        sleep 0.5
    done
}
browse() { node "$here/browser.mjs" "$@" >"$work/browser.json" 2>"$work/browser.err"; }
seen() { jq -e "$1" "$work/browser.json" >/dev/null 2>&1; }

mkdir "$work/shared"
port=$((20000 + RANDOM % 10000)) # the same number is needed for TCP and UDP
flags=(--name "$name" --hostname cemu --shm-size 1g -v "$name:/home" -v "$work/shared:/shared"
    -p "127.0.0.1:$port:7443/tcp" -p "127.0.0.1:$port:7443/udp" -e "CEMU_PUBLISHED=127.0.0.1:$port" -e "GPU=$gpu")
[ "$engine" = podman ] && flags+=("--userns=keep-id:uid=1000,gid=1000" --user 0 --group-add keep-groups)
[ "$engine" = docker ] && flags+=(-e "CEMU_UID=$(id -u)" -e "CEMU_GID=$(id -g)")
[ "$gpu" = on ] && flags+=(--device /dev/dri)

echo "== $engine, $image, GPU=$gpu"
"$cmd" run -d "${flags[@]}" "$image" >/dev/null || { bad "container starts"; exit 1; }
if wait_ready; then ok "ready after $SECONDS s"; else bad "ready"; status; exit 1; fi
find_url() { inside cemu-url >"$CEMU_URL_FILE"; }
find_url
status >"$work/status.json"
if jq -e '.errors == []' "$work/status.json" >/dev/null; then ok "no problems reported"; else bad "problems: $(jq -c .errors "$work/status.json")"; fi
jq -r '"      \(.gpu.name) / \(.gpu.vulkan) / encoder \(.gpu.encoder)"' "$work/status.json"

# Picture and input. The terminal opened here is where the typing must arrive.
run xfce4-terminal --maximize >/dev/null 2>&1 &
sleep 2
token=typed$RANDOM
browse --click 0.5,0.5 --type "touch /tmp/$token" --key Enter ${SHOT:+--shot "$SHOT"}
if seen '.frames > 5 and .state == "connected"'; then
    ok "browser gets video: $(jq -r '"\(.width)x\(.height) \(.codec) \(.fps) fps over \(.pair.protocol), connected in \(.connectMs) ms"' "$work/browser.json")"
else
    bad "browser gets video"; cat "$work/browser.json" "$work/browser.err"
fi
check "clicking and typing reach the terminal" run test -e "/tmp/$token"
run pkill -x xfce4-terminal >/dev/null 2>&1
run foot sh -c 'while :; do date +%N; sleep 0.05; done' >/dev/null 2>&1 &
run sh -c 'head -c 1500000 /dev/urandom >/tmp/noise.raw; timeout 25 paplay --raw --rate=48000 --channels=2 --format=s16le /tmp/noise.raw; timeout 25 paplay --raw --rate=48000 --channels=2 --format=s16le /tmp/noise.raw' >/dev/null 2>&1 &
sleep 1
browse --wait 2
if seen '.differentFrames >= 4'; then ok "the picture changes"; else bad "the picture changes"; fi
if seen '.audioEnergy > 0.001'; then ok "sound reaches the browser"; else bad "sound reaches the browser"; fi

# Graphics.
gl=$(run eglinfo -B 2>/dev/null | grep -m1 'renderer:')
vk=$(run vulkaninfo --summary 2>/dev/null | grep -m1 deviceName)
encoder=$(jq -r .gpu.encoder "$work/status.json")
if [ "$gpu" = on ]; then
    if [ -n "$gl" ] && ! [[ $gl =~ llvmpipe|softpipe ]]; then ok "OpenGL uses the card"; else bad "OpenGL uses the card: $gl"; fi
    if [ -n "$vk" ] && ! [[ $vk =~ llvmpipe ]]; then ok "Vulkan uses the card"; else bad "Vulkan uses the card: $vk"; fi
    if [[ $encoder =~ ^(vaapi|nvenc)$ ]]; then ok "video is encoded by the card ($encoder)"; else bad "video is encoded by the card: $encoder"; fi
else
    if [[ $gl =~ llvmpipe ]]; then ok "OpenGL falls back to software"; else bad "OpenGL falls back to software: $gl"; fi
    if [ -n "$encoder" ] && ! [[ $encoder =~ vaapi|nvenc|null ]]; then ok "encoder falls back to $encoder"; else bad "encoder falls back: $encoder"; fi
fi

# A normal machine: files, sudo, packages, browser.
run touch /shared/from-inside "/home/cemu/kept"
if [ "$(stat -c %u "$work/shared/from-inside" 2>/dev/null)" = "$(id -u)" ]; then ok "files in /shared belong to you"; else bad "files in /shared belong to you"; fi
if [ "$(run sudo -n id -u 2>/dev/null)" = 0 ]; then ok "sudo works"; else bad "sudo works"; fi
check "programs do not run as root" run sh -c '[ "$(id -u)" != 0 ]'
if [ -z "${SKIP_PACKAGES:-}" ]; then
    check "the package manager installs a program" timeout 90 "$cmd" exec "$name" cemu-run sh -c \
        'if command -v pacman; then sudo pacman -Sy --noconfirm tree; else sudo apt-get update && sudo apt-get install -y tree; fi && tree --version'
fi
# The engine adds one system call filter; Firefox adds a second to its pages.
run firefox --new-window about:blank >/dev/null 2>&1 &
check "the web browser runs, with its sandbox" run timeout 25 sh -c \
    'until p=$(pgrep -f -- "-contentproc.* tab$" | head -n 1) && [ "$(sed -n "s/^Seccomp_filters:\t//p" /proc/$p/status)" -ge 2 ]; do sleep 0.5; done'

# Secrets.
code=$(sed 's#.*/##' "$CEMU_URL_FILE")
if [ "${#code}" -ge 6 ] && ! { "$cmd" inspect "$name"; "$cmd" logs "$name"; status; } 2>&1 | grep -qF "$code"; then
    ok "the access code is not in inspect, logs or status"
else
    bad "the access code is not in inspect, logs or status"
fi
if [ "$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/api/status")" = 401 ]; then ok "no access without the code"; else bad "no access without the code"; fi

# Repair and restart.
run pkill -x labwc
sleep 2
if wait_ready 20; then ok "a crashed desktop comes back"; else bad "a crashed desktop comes back"; status; fi
t=$(date +%s%N)
"$cmd" stop -t 10 "$name" >/dev/null
slow=$("$cmd" logs "$name" 2>&1 | grep 'cemu: still running' | tail -n 1)
ms=$((($(date +%s%N) - t) / 1000000))
if [ $ms -lt 9000 ] && [ "$("$cmd" inspect -f '{{.State.ExitCode}}' "$name")" = 0 ]; then ok "stops cleanly in $ms ms"; else bad "stops cleanly ($ms ms) $slow"; fi
"$cmd" start "$name" >/dev/null
if wait_ready; then
    find_url
    if [ "$code" = "$(sed 's#.*/##' "$CEMU_URL_FILE")" ]; then ok "a restart keeps the access code"; else bad "a restart keeps the access code"; fi
    check "a restart keeps files" run test -e /home/cemu/kept
    browse
    code=$?
    if [ $code = 0 ]; then
        ok "the browser connects again"
    else
        bad "the browser connects again (exit code $code)"; cat "$work/browser.json" "$work/browser.err"
    fi
else
    bad "starts again"; status
fi
if [ $failed = 0 ]; then echo "== all passed in $SECONDS s"; else echo "== FAILED"; fi
exit $failed
