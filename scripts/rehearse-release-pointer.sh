#!/usr/bin/env bash
# Rehearse the host release pointer end to end on a SCRATCH BH_HOME (bh-b88bh8, epic bh-noaszc).
#
#   scripts/rehearse-release-pointer.sh ROOT TRANSCRIPT
#
# ROOT is a scratch directory owned by this account. Everything the rehearsal writes is under
# it: HOME, BH_HOME, every XDG directory, the uv cache and Python, the wheels, a planted fake
# `systemctl`, `loginctl` and `sudo`, and the logs. ROOT/run must not exist yet (a fresh
# rehearsal); ROOT/cache (wheels, uv cache, uv Python) is reused when present.
#
# Every rehearsal command runs through `sx`: `env -i` with HOME, BH_HOME and XDG_* under ROOT,
# asserted before each command, and a PATH whose first entry holds the fake supervisor tools, so
# no command can reach the real ~/.beadhive, the real systemd managers, sudo or a running daemon.
# The real host is only *read* (stat and sha256 of the real BH_HOME layout entries, the real
# daemon unit files and the real bin links) before and after, to show nothing changed.
#
# The transcript (markdown, ROOT shown as $SCRATCH) is rendered into TRANSCRIPT: between its
# `<!-- transcript:begin -->` and `<!-- transcript:end -->` markers when it has them (the
# committed runbook), else as a new file. A failed rehearsal leaves only ROOT/run/logs. Real
# 0.49.x platform wheels come from PyPI, checked against PyPI's sha256, staged with --wheel.
set -euo pipefail

OLD=${REHEARSE_OLD:-0.49.3}       # the running install before adopt; the forced-failure target
NEW=${REHEARSE_NEW:-0.49.4}       # switched to and confirmed
SPARE=${REHEARSE_SPARE:-0.49.2}   # staged only so prune has an unprotected release to delete
PLATFORM_TAG=${REHEARSE_PLATFORM_TAG:-manylinux_2_34_x86_64}

die() { printf 'rehearse: %s\n' "$*" >&2; exit 1; }

[[ $# -eq 2 ]] || die "usage: $0 ROOT TRANSCRIPT"
[[ $1 == /* ]] || die "ROOT must be an absolute path"
[[ $(id -u) != 0 ]] || die "refusing to run as root"
ROOT=$(realpath -m "$1")   # resolved before anything is created, so the guards see the real path
TRANSCRIPT=$(realpath -m "$2")
[[ $ROOT != / ]] || die "ROOT must not be /"

# The real account, from the password database (not $HOME, which a caller may have changed).
REAL_HOME=$(getent passwd "$(id -u)" | cut -d: -f6)
REAL_BH=$(realpath -m "$REAL_HOME/.beadhive")
inside() { [[ $1 == "$2" || $1 == "$2"/* ]]; }
for real in "$REAL_HOME" "$REAL_BH"; do
    inside "$real" "$ROOT" && die "ROOT ($ROOT) contains the real $real"
    inside "$ROOT" "$real" && [[ $real == "$REAL_BH" ]] && die "ROOT is inside the real BH_HOME"
done
[[ $ROOT != "$REAL_HOME" ]] || die "ROOT is the real HOME"
mkdir -p "$ROOT"

RUN=$ROOT/run
CACHE=$ROOT/cache
[[ ! -e $RUN ]] || die "$RUN exists: remove it (or pick another ROOT) for a fresh rehearsal"
mkdir -p "$RUN" "$CACHE/wheels" "$CACHE/uv" "$CACHE/uv-python"

S_HOME=$RUN/home
S_BH=$S_HOME/.beadhive
TOOLS=$RUN/tools
LOGS=$RUN/logs
SYSUNITS=$RUN/etc/systemd/system
mkdir -p "$S_BH" "$TOOLS" "$LOGS" "$SYSUNITS" "$RUN/xdg-runtime" \
    "$S_HOME/.config" "$S_HOME/.local/share" "$S_HOME/.local/state" "$S_HOME/.cache" "$S_HOME/.local/bin"
chmod 0700 "$RUN/xdg-runtime"

# ---------------------------------------------------------------- planted tools

UV_REAL=$(command -v uv) || die "uv is not on PATH"
cp "$UV_REAL" "$TOOLS/uv"   # a copy: the rehearsal PATH names nothing outside ROOT but /usr/bin:/bin

cat >"$TOOLS/systemctl" <<'EOF'
#!/bin/sh
# Planted fake systemctl (rehearsal): records the call, reaches no systemd manager.
printf 'systemctl %s\n' "$*" >>"$REHEARSAL_LOGS/systemctl.log"
case " $* " in *" --user "*) ;; *) echo "fake systemctl: refusing a SYSTEM manager call" >&2; exit 1;; esac
case " $* " in
  *" show-environment "*) echo "PATH=/usr/bin:/bin"; exit 0;;
  *" is-active "*) echo "inactive"; exit 3;;
  *" is-enabled "*) echo "enabled"; exit 0;;
esac
exit 0
EOF
cat >"$TOOLS/loginctl" <<'EOF'
#!/bin/sh
# Planted fake loginctl (rehearsal): Linger comes from REHEARSAL_LINGER (default yes).
printf 'loginctl %s\n' "$*" >>"$REHEARSAL_LOGS/systemctl.log"
echo "${REHEARSAL_LINGER:-yes}"
EOF
cat >"$TOOLS/sudo" <<'EOF'
#!/bin/sh
# Planted fake sudo (rehearsal): records the call and refuses; nothing here may need root.
printf 'sudo %s\n' "$*" >>"$REHEARSAL_LOGS/sudo.log"
echo "fake sudo: refused in the rehearsal" >&2
exit 1
EOF
chmod 0755 "$TOOLS/systemctl" "$TOOLS/loginctl" "$TOOLS/sudo"
: >"$LOGS/systemctl.log"
: >"$LOGS/sudo.log"

# ---------------------------------------------------------------- the scratch environment

# sx [VAR=value...] -- CMD...: run CMD with a scratch-only environment (env -i). HOME and
# BH_HOME default to the main scratch home; a step may name another scratch home, never one
# outside RUN.
sx() {
    local home=$S_HOME bh=$S_BH extra=()
    while [[ $# -gt 0 && $1 != -- ]]; do
        case $1 in
            HOME=*) home=${1#HOME=} ;;
            BH_HOME=*) bh=${1#BH_HOME=} ;;
            *) extra+=("$1") ;;
        esac
        shift
    done
    [[ ${1:-} == -- ]] && shift
    inside "$home" "$RUN" || die "sx: HOME $home is not under $RUN"
    inside "$bh" "$RUN" || die "sx: BH_HOME $bh is not under $RUN"
    local launch=(env -i)
    # SX_EXEC=1 (a background job's subshell): exec, so $! is the command's own pid.
    [[ ${SX_EXEC:-0} == 1 ]] && launch=(exec env -i)
    "${launch[@]}" \
        PATH="$TOOLS:/usr/bin:/bin" \
        HOME="$home" BH_HOME="$bh" \
        XDG_CONFIG_HOME="$home/.config" XDG_DATA_HOME="$home/.local/share" \
        XDG_STATE_HOME="$home/.local/state" XDG_CACHE_HOME="$home/.cache" \
        XDG_RUNTIME_DIR="$RUN/xdg-runtime" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=$RUN/xdg-runtime/no-bus" \
        UV_CACHE_DIR="$CACHE/uv" UV_PYTHON_INSTALL_DIR="$CACHE/uv-python" UV_NO_CONFIG=1 \
        UV_PYTHON_DOWNLOADS=automatic \
        LANG=C.UTF-8 NO_COLOR=1 TERM=dumb COLUMNS=120 \
        REHEARSAL_LOGS="$LOGS" BH_SKIP_SETUP_CHECK=1 \
        "${extra[@]}" "$@"
}

# ---------------------------------------------------------------- the transcript

HOSTNAME_TEXT=$(hostname)
RAW=$LOGS/transcript.raw.md   # rendered into TRANSCRIPT only when the rehearsal completes
scrub() { sed -e "s#$ROOT#\$SCRATCH#g" -e "s#$REAL_HOME#~#g" -e "s#$HOSTNAME_TEXT#{host}#g" -e '/^ [+-] [A-Za-z0-9_.-]*==/d'; }
out() { printf '%s\n' "$*" | scrub >>"$RAW"; }
heading() { printf '\n### %s\n\n' "$*" >>"$RAW"; printf '== %s\n' "$*" >&2; }
note() { printf '%s\n\n' "$*" | scrub >>"$RAW"; }

# run EXPECTED [VAR=value...] -- CMD...: show the command, its output and exit code; abort the
# rehearsal when the exit code is not EXPECTED ("any" accepts every code).
run() {
    local expected=$1; shift
    local shown=() seen_dashes=0 rc=0 arg
    for arg in "$@"; do
        if [[ $seen_dashes == 1 ]]; then shown+=("$arg"); fi
        [[ $arg == -- ]] && seen_dashes=1
    done
    {
        printf '```console\n'
        printf '$ %s\n' "${shown[*]}"
    } | scrub >>"$RAW"
    sx "$@" >"$LOGS/step.out" 2>&1 || rc=$?
    scrub <"$LOGS/step.out" | grep -v '^⚠ ' >>"$RAW" || true
    printf '[exit %s]\n```\n\n' "$rc" >>"$RAW"
    if [[ $expected != any && $rc != "$expected" ]]; then
        printf '**Rehearsal aborted: expected exit %s.**\n' "$expected" >>"$RAW"
        die "step failed (exit $rc, expected $expected): ${shown[*]}"
    fi
    return 0
}

# check DESCRIPTION -- CMD...: an assertion the rehearsal makes; shown as PASS or aborts.
check() {
    local what=$1; shift; [[ $1 == -- ]] && shift
    if "$@" >/dev/null 2>&1; then
        out "- PASS: $what"
    else
        out "- FAIL: $what"
        die "check failed: $what"
    fi
}

json_get() {  # json_get FILE EXPR  (EXPR is a python expression over `d`)
    python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); v=eval(sys.argv[2]); print(v if isinstance(v, str) else json.dumps(v))' "$1" "$2"
}

# ---------------------------------------------------------------- the real host, read only

real_fingerprint() {
    # The pointer layout entries a rehearsal leak would create in the real BH_HOME, the real
    # daemon units, the real bin links and the real uv tool env: existence, inode, mtime and
    # content hash. Read only: stat and sha256, no systemctl, no sudo.
    local entry
    for entry in releases current previous switch.json switch.lock runtime.json \
        start-history.json launcher adopt bin; do
        stat -c "real-bh/$entry %F %i %Y" "$REAL_BH/$entry" 2>/dev/null || echo "real-bh/$entry absent"
    done
    for entry in /etc/systemd/system/beadhive-host.service \
        /etc/systemd/system/beadhive-frame-bridge@.service; do
        if [[ -f $entry ]]; then
            echo "$entry $(sha256sum <"$entry" | cut -c1-16) $(stat -c %Y "$entry")"
        else
            echo "$entry absent"
        fi
    done
    for entry in "$REAL_HOME"/.config/systemd/user/beadhive-*; do
        [[ -e $entry ]] && echo "$entry $(sha256sum <"$entry" | cut -c1-16)"
    done
    for entry in bh bh-mcp bh-host-daemon beadlog beadhive-frame-bridge; do
        stat -c "$REAL_HOME/.local/bin/$entry %F %i %Y" "$REAL_HOME/.local/bin/$entry" 2>/dev/null \
            || echo "$REAL_HOME/.local/bin/$entry absent"
    done
    stat -c "$REAL_HOME/.local/share/uv/tools/beadhive %F %i %Y" \
        "$REAL_HOME/.local/share/uv/tools/beadhive" 2>/dev/null \
        || echo "$REAL_HOME/.local/share/uv/tools/beadhive absent"
    # Running host daemons and frame bridges not started by the rehearsal: pid and start time.
    local pid
    for pid in $(pgrep -f 'bh-host-daemon|beadhive-frame-bridge|frame_bridge_factory|_service host-daemon' || true); do
        local cmd
        cmd=$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null) || continue
        [[ $cmd == *"$ROOT"* ]] && continue
        echo "process $pid started $(stat -c %Y "/proc/$pid" 2>/dev/null)"
    done
}

# ---------------------------------------------------------------- helpers over the scratch home

seal_field() { json_get "$S_BH/releases/$1/.bh-release" "$2"; }
record_field() { json_get "$S_BH/switch.json" "$1"; }
link_text() { readlink "$1" 2>/dev/null || echo "(absent)"; }
sha16() { sha256sum <"$1" | cut -c1-16; }

show_pointers() {
    out '```text'
    out "current  -> $(link_text "$S_BH/current")"
    out "previous -> $(link_text "$S_BH/previous")"
    if [[ -f $S_BH/switch.json ]]; then
        out "switch.json: state=$(record_field 'd["state"]') reason=$(record_field 'd["reason"]') from=$(record_field 'd["from"]') to=$(record_field 'd["to"]') attempt=$(record_field 'd["attempt"]["n"]')/$(record_field 'd["attempt"]["ready"]') failures=$(record_field 'd["failures"]')"
    else
        out "switch.json: absent"
    fi
    if [[ -f $S_BH/launcher/bh-host-launch ]]; then
        local v which=unknown
        for v in "$OLD" "$NEW" "$SPARE"; do
            if [[ -f $S_BH/releases/$v/bin/bh ]] && cmp -s "$S_BH/launcher/bh-host-launch" "$S_BH/releases/$v/bin/bh"; then
                which="releases/$v/bin/bh"
            fi
        done
        out "launcher/bh-host-launch = $which (sha256 $(sha16 "$S_BH/launcher/bh-host-launch"))"
    else
        out "launcher/bh-host-launch: absent"
    fi
    if [[ -f $S_BH/launcher/bh-host-launch.previous ]]; then
        out "launcher/bh-host-launch.previous sha256 $(sha16 "$S_BH/launcher/bh-host-launch.previous")"
    fi
    out "launcher/promoted: $(cat "$S_BH/launcher/promoted" 2>/dev/null || echo absent)"
    out "releases: $(cd "$S_BH/releases" 2>/dev/null && ls -d */ 2>/dev/null | tr -d / | tr '\n' ' ')"
    out '```'
    out ''
}

show_file() {  # show_file LABEL PATH
    out "\`$1\`:"
    out ''
    out '```text'
    if [[ -f $2 ]]; then scrub <"$2" >>"$RAW"; else out "(absent)"; fi
    out '```'
    out ''
}

show_supervisor_log() {  # what the fake systemctl/loginctl/sudo saw since the last call
    out 'Supervisor calls (planted fake `systemctl`/`loginctl`) and `sudo` calls since the last look:'
    out ''
    out '```text'
    if [[ -s $LOGS/systemctl.log ]]; then scrub <"$LOGS/systemctl.log" >>"$RAW"; else out "(none)"; fi
    if [[ -s $LOGS/sudo.log ]]; then scrub <"$LOGS/sudo.log" >>"$RAW"; else out "sudo: (none)"; fi
    out '```'
    out ''
    : >"$LOGS/systemctl.log"
}

user_unit() { ls "$1"/.config/systemd/user/*.service 2>/dev/null | head -n1; }

LAUNCHER_PID=""
DAEMON_LOG=""
cleanup() {
    # Kill only the launcher this script started, and its children, by pid.
    if [[ -n $LAUNCHER_PID ]] && kill -0 "$LAUNCHER_PID" 2>/dev/null; then
        local child
        for child in $(pgrep -P "$LAUNCHER_PID" || true); do kill -TERM "$child" 2>/dev/null || true; done
        kill -TERM "$LAUNCHER_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT

# wait_for SECONDS DESCRIPTION -- CMD...: poll CMD every second until it succeeds (bounded).
wait_for() {
    local limit=$1 what=$2; shift 2; [[ $1 == -- ]] && shift
    local i
    for ((i = 0; i < limit; i++)); do
        if "$@" >/dev/null 2>&1; then return 0; fi
        sleep 1
    done
    die "timed out after ${limit}s waiting for: $what"
}

start_launcher() {  # start the unit's program as the supervisor would (in the background)
    DAEMON_LOG=$LOGS/launcher-$1.log
    SX_EXEC=1 sx BH_UNIT_BIN_DIR="$S_BH/bin" -- "$S_BH/launcher/bh-host-launch" >"$DAEMON_LOG" 2>&1 &
    LAUNCHER_PID=$!
}

# ================================================================ the rehearsal

: >"$RAW"
note "Generated by \`scripts/rehearse-release-pointer.sh\` on $(date -u +%Y-%m-%dT%H:%M:%SZ) with $OLD, $NEW and $SPARE; do not edit by hand. \`$ROOT\` is the rehearsal root; \`~\` is the real account's home, only read (stat and sha256) before and after."

heading "0. Safety: the scratch environment and the real host before"
note "Every command below runs through \`sx\` (\`env -i\`): HOME, BH_HOME and every XDG directory are under \`$RUN\`, asserted before each command. PATH is the planted tools (fake \`systemctl\`, \`loginctl\`, \`sudo\`, a copy of \`uv\`), then /usr/bin:/bin. \`BH_SKIP_SETUP_CHECK=1\` skips the \`bh host\` setup probe (docker, git-workspace), which a scratch home cannot pass."
cat >"$TOOLS/show-env.sh" <<'EOF'
# The variables the rehearsal points into the scratch root (names and paths only).
printf 'HOME=%s\nBH_HOME=%s\n' "$HOME" "$BH_HOME"
printf 'XDG_CONFIG_HOME=%s\nXDG_DATA_HOME=%s\n' "$XDG_CONFIG_HOME" "$XDG_DATA_HOME"
printf 'XDG_STATE_HOME=%s\nXDG_CACHE_HOME=%s\n' "$XDG_STATE_HOME" "$XDG_CACHE_HOME"
printf 'XDG_RUNTIME_DIR=%s\n' "$XDG_RUNTIME_DIR"
for tool in systemctl loginctl sudo uv; do printf '%s -> %s\n' "$tool" "$(command -v "$tool")"; done
EOF
run 0 -- sh "$TOOLS/show-env.sh"
check "HOME and BH_HOME start with $RUN" -- sx -- sh -c "case \"\$HOME:\$BH_HOME\" in '$RUN'/*:'$RUN'/*) exit 0;; esac; exit 1"
check "systemctl, loginctl and sudo resolve to the planted fakes" -- sx -- sh -c "[ \"\$(command -v systemctl)\" = '$TOOLS/systemctl' ] && [ \"\$(command -v sudo)\" = '$TOOLS/sudo' ] && [ \"\$(command -v loginctl)\" = '$TOOLS/loginctl' ]"
real_fingerprint >"$LOGS/real-before.txt"
out "The real host's fingerprint is recorded now and compared at the end (section 12)."

heading "1. Real platform wheels from PyPI"
cat >"$TOOLS/fetch_wheels.py" <<'EOF'
import hashlib, json, sys, urllib.request
dest, tag, versions = sys.argv[1], sys.argv[2], sys.argv[3:]
for version in versions:
    with urllib.request.urlopen(f"https://pypi.org/pypi/beadhive/{version}/json", timeout=60) as r:
        files = json.load(r)["urls"]
    (item,) = [f for f in files if f["filename"].endswith(f"-py3-none-{tag}.whl")]
    path = f"{dest}/{item['filename']}"
    try:
        with open(path, "rb") as f:
            body = f.read()
    except FileNotFoundError:
        with urllib.request.urlopen(item["url"], timeout=300) as r:
            body = r.read()
    digest = hashlib.sha256(body).hexdigest()
    if digest != item["digests"]["sha256"]:
        sys.exit(f"{item['filename']}: sha256 {digest} is not PyPI's")
    with open(path, "wb") as f:
        f.write(body)
    print(f"{item['filename']} sha256 {digest} (matches PyPI)")
EOF
run 0 -- python3 -I "$TOOLS/fetch_wheels.py" "$CACHE/wheels" "$PLATFORM_TAG" "$OLD" "$NEW" "$SPARE"
wheel() { echo "$CACHE/wheels/beadhive-$1-py3-none-$PLATFORM_TAG.whl"; }

heading "2. The pre-adopt install: $OLD as a uv-tool-style env, bin links and a daemon unit"
note "This mirrors today's factory: a venv holding $OLD (like \`uv tool install\`), \`~/.local/bin/<name>\` links into it, and a daemon unit written by \`bh host daemon install\`. A SYSTEM-style unit like the factory's is planted at \`$SYSUNITS\` (section 11 asks what adopt does with it)."
BOOT=$RUN/tool-env
run 0 -- uv venv --quiet --python 3.12 "$BOOT"
run 0 -- uv pip install --quiet --python "$BOOT/bin/python" "beadhive @ $(wheel "$OLD")"
for name in bh bh-mcp bh-host-daemon beadlog beadhive-frame-bridge; do
    [[ -e $BOOT/bin/$name ]] && ln -s "$BOOT/bin/$name" "$S_HOME/.local/bin/$name"
done
BH=$S_HOME/.local/bin/bh
run 0 -- "$BH" --version
PORT=$(python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
run 0 -- "$BH" config init
run 0 -- "$BH" config set host.daemon.port "$PORT"
cat >"$TOOLS/provision_verifier.py" <<'PYEOF'
import sys, time
from pathlib import Path
from beadhive.daemon_auth import provision_credential_file
from beadhive.daemon_contract import AuthScope
# A throwaway scratch verifier (docs/HOST-DAEMON.md recipe); the one-time bearer is discarded,
# never printed or stored.
provision_credential_file(Path(sys.argv[1]), credential_id="rehearsal", audience="beadhive-host",
    principal="operator:local", scopes=(AuthScope.OPERATOR_READ,), expires_at=int(time.time()) + 86400)
print(f"provisioned an owner-only verifier at {sys.argv[1]} (bearer discarded)")
PYEOF
run 0 -- "$BOOT/bin/python" -I "$TOOLS/provision_verifier.py" "$S_BH/daemon-verifier.json"
run 0 -- "$BH" config set host.daemon.auth.credential_file "$S_BH/daemon-verifier.json"
run 0 -- "$BH" config set host.daemon.enabled true
run 0 -- "$BH" host daemon install
UNIT=$(user_unit "$S_HOME")
[[ -n $UNIT ]] || die "bh host daemon install wrote no user unit"
show_file "pre-adopt user unit $(basename "$UNIT")" "$UNIT"
PRE_ADOPT_UNIT_SHA=$(sha16 "$UNIT")
cat >"$SYSUNITS/beadhive-host.service" <<EOF
# Planted SYSTEM unit with the factory's shape (beadhive-host.service), never loaded anywhere.
[Unit]
Description=Beadhive host daemon (system unit, rehearsal plant)
[Service]
Type=simple
User=$(id -un)
Environment=BH_HOME=$S_BH
ExecStart=$S_HOME/.local/bin/bh-host-daemon
Restart=on-failure
RestartSec=3s
[Install]
WantedBy=multi-user.target
EOF
SYSUNIT_SHA=$(sha16 "$SYSUNITS/beadhive-host.service")
show_supervisor_log

heading "3. Stage $OLD, $NEW and $SPARE (platform wheels, --wheel)"
for v in "$OLD" "$NEW" "$SPARE"; do
    run 0 -- "$BH" host runtime stage "$v" --wheel "$(wheel "$v")"
done
for v in "$OLD" "$NEW" "$SPARE"; do
    out "- seal of $v: artifact_verified=$(seal_field "$v" 'd["artifact_verified"]') allow_unverified_launcher=$(seal_field "$v" 'd.get("allow_unverified_launcher")') catalog_row=$(seal_field "$v" 'd["catalog_row"]')"
done
out ''
check "stage wrote no pointer, record or launcher" -- test ! -e "$S_BH/current" -a ! -e "$S_BH/switch.json" -a ! -e "$S_BH/launcher"
run 0 -- "$BH" host runtime status

heading "4. Adopt"
note "Without the flag adopt refuses: the seals are artifact_verified false (no catalog on this host)."
run 1 -- "$BH" host runtime adopt
run 0 -- "$BH" host runtime adopt --allow-unverified-launcher
show_pointers
show_file "adopt/adopt.json" "$S_BH/adopt/adopt.json"
show_file "launcher-fronted user unit $(basename "$UNIT")" "$UNIT"
show_supervisor_log
out "- links: $S_HOME/.local/bin/bh -> $(link_text "$S_HOME/.local/bin/bh"); $S_BH/bin/bh -> $(link_text "$S_BH/bin/bh"); the tool env's link moved aside: $S_HOME/.local/bin/bh.pre-adopt -> $(link_text "$S_HOME/.local/bin/bh.pre-adopt")"
check "the unit runs the launcher and restarts unconditionally" -- grep -qE "^ExecStart=$S_BH/launcher/bh-host-launch\$" "$UNIT"
check "Restart=always" -- grep -qx "Restart=always" "$UNIT"
check "the planted system unit is untouched" -- test "$(sha16 "$SYSUNITS/beadhive-host.service")" = "$SYSUNIT_SHA"
check "adopt ran no sudo" -- test ! -s "$LOGS/sudo.log"
note "A second adopt is a repair: idempotent, it keeps the first unit backup and reloads the unit."
run 0 -- "$BH" host runtime adopt --allow-unverified-launcher
show_supervisor_log

BH=$S_BH/bin/bh   # from now on, the adopted entry point (current's bin/bh)
run 0 -- "$BH" --version

heading "5. Switch to $NEW and confirm"
run 0 -- "$BH" host runtime switch "$NEW"
show_pointers
run 0 -- "$BH" host runtime status
run 0 -- "$BH" host runtime confirm
show_pointers
check "previous names $OLD" -- test "$(link_text "$S_BH/previous")" = "releases/$OLD"
note "The confirm skipped the launcher promotion: $NEW was staged before adopt, so its seal does not carry allow_unverified_launcher (stage carries the flag only from current's seal at staging time). A repair adopt records it in $NEW's seal, and reconcile's confirmed row then promotes the launcher."
run 0 -- "$BH" host runtime adopt --allow-unverified-launcher
run 0 -- "$S_BH/launcher/bh-host-launch" reconcile
show_pointers
check "the launcher is now $NEW's bin/bh" -- cmp -s "$S_BH/launcher/bh-host-launch" "$S_BH/releases/$NEW/bin/bh"
check "launcher/bh-host-launch.previous is $OLD's bin/bh" -- cmp -s "$S_BH/launcher/bh-host-launch.previous" "$S_BH/releases/$OLD/bin/bh"
show_supervisor_log

heading "6. Switch back to $OLD; a forced health-gate failure rolls it back automatically"
note "The launcher (the unit's program) runs as the supervisor would start it. Before it starts, the conformance cache holds a passing run of $NEW (the baseline the gate captures). Once $OLD's daemon reports ready, a run of $OLD with one check failing that passed on $NEW is written: a conformance regression, the gate's explicit failure."
run 0 -- "$BH" host runtime switch "$OLD"
show_pointers
note "While the switch is unconfirmed the host config is frozen (from must still read it for a rollback):"
run 1 -- "$BH" config set host.daemon.port "$PORT"
cat >"$TOOLS/conformance.py" <<'EOF'
import json, os, sys, time
path, release, failing = sys.argv[1], sys.argv[2], sys.argv[3:]
os.makedirs(os.path.dirname(path), exist_ok=True)
doc = {
    "format": "beadhive/heartbeat-conformance/v1",
    "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + 1)),
    "duration_seconds": 0.1,
    "checks": [{"id": c, "status": "fail" if c in failing else "pass"}
               for c in ("host-config-partition", "hives-ready")],
    "release": release,
}
tmp = path + ".rehearsal"
with open(tmp, "w") as f:
    json.dump(doc, f)
os.replace(tmp, path)
print(json.dumps(doc))
EOF
CONF=$S_BH/heartbeat/conformance.json
run 0 -- python3 -I "$TOOLS/conformance.py" "$CONF" "$NEW"
start_launcher gate
out "Launcher started (the unit's ExecStart, BH_UNIT_BIN_DIR=\$BH_HOME/bin)."
wait_for 240 "$OLD's daemon to report ready" -- sh -c "[ \"\$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))[\"attempt\"][\"ready\"])' '$S_BH/switch.json')\" = ready ]"
show_pointers
run 0 -- python3 -I "$TOOLS/conformance.py" "$CONF" "$OLD" hives-ready
wait_for 240 "the launcher to exit after the gate's rollback" -- sh -c "! kill -0 $LAUNCHER_PID"
GATE_RC=0
wait "$LAUNCHER_PID" || GATE_RC=$?
LAUNCHER_PID=""
out "Launcher exited with status $GATE_RC (75 = EX_TEMPFAIL: the supervisor restarts it, now on from)."
out ''
out 'Daemon and launcher log, gate and launcher lines:'
out '```text'
grep -E 'health gate|rollback|rolled|bh-host-launch|launcher|attempt|exit' "$DAEMON_LOG" | grep -v '^⚠ ' | tail -n 40 | scrub >>"$RAW" || true
out '```'
out ''
show_pointers
check "the record is rolled-back, reason conformance-regression" -- test "$(record_field 'd["state"]'):$(record_field 'd["reason"]')" = "rolled-back:conformance-regression"
check "current is $NEW again (the previous release)" -- test "$(link_text "$S_BH/current")" = "releases/$NEW"
check "the launcher ended with 75" -- test "$GATE_RC" = 75
run 0 -- "$BH" host runtime status

note "Restart=always: the supervisor starts the unit's program again. Outside a switch the launcher execs current's daemon ($NEW); it is stopped again with TERM, by pid."
start_launcher restart
wait_for 120 "$NEW's daemon control record" -- sh -c "ls '$S_BH'/run/host-daemon/daemon-*.json"
RUNNING=$(tr '\0' ' ' <"/proc/$LAUNCHER_PID/cmdline" | scrub)
out "- pid $LAUNCHER_PID runs: $RUNNING"
check "the restarted daemon is $NEW's" -- grep -q "releases/$NEW/" "/proc/$LAUNCHER_PID/cmdline"
kill -TERM "$LAUNCHER_PID"
wait "$LAUNCHER_PID" || true
LAUNCHER_PID=""
show_supervisor_log

heading "7. Prune"
note "runtime.json keep 0: prune keeps only the protected releases (current, previous)."
printf '{"keep": 0}\n' >"$S_BH/runtime.json"
run 0 -- cat "$S_BH/runtime.json"
run 0 -- "$BH" host runtime prune --dry-run
run 0 -- "$BH" host runtime prune
show_pointers
check "$SPARE is pruned" -- test ! -e "$S_BH/releases/$SPARE"
check "$OLD and $NEW are kept (previous and current)" -- test -d "$S_BH/releases/$OLD" -a -d "$S_BH/releases/$NEW"

heading "8. launcher-restore"
run 0 -- "$BH" host runtime launcher-restore
show_pointers
check "the launcher is $OLD's bin/bh again" -- cmp -s "$S_BH/launcher/bh-host-launch" "$S_BH/releases/$OLD/bin/bh"
run 0 -- "$S_BH/launcher/bh-host-launch" status

heading "9. Unadopt"
run 0 -- "$BH" host runtime unadopt
show_supervisor_log
show_file "restored user unit $(basename "$UNIT")" "$UNIT"
check "the unit is byte-identical to the pre-adopt unit" -- test "$(sha16 "$UNIT")" = "$PRE_ADOPT_UNIT_SHA"
check "$S_HOME/.local/bin/bh points at the tool env again" -- test "$(link_text "$S_HOME/.local/bin/bh")" = "$BOOT/bin/bh"
check "adopt/ is gone" -- test ! -e "$S_BH/adopt"
check "\$BH_HOME/bin (created by adopt) is gone" -- test ! -e "$S_BH/bin"
BH=$S_HOME/.local/bin/bh
run 0 -- "$BH" --version
show_pointers

heading "10. A frame host: adopt and switch refuse"
note "The factory is enrolled as a frame (host.frame_id). Planted in the scratch host config, the same scratch home refuses both verbs."
run 0 -- "$BH" config set host.frame_id rehearsal-frame
run 1 -- "$BH" host runtime adopt --allow-unverified-launcher
run 5 -- "$S_BH/launcher/bh-host-launch" switch "$OLD"
run 0 -- "$BH" config unset host.frame_id

heading "11. A system-level daemon unit (the factory's shape)"
note "A second scratch home whose daemon runs only from the planted SYSTEM unit (no user unit), like beadhive-host.service on the factory. Adopt is run from the tool env, as on the factory."
F_HOME=$RUN/factory-home
F_BH=$F_HOME/.beadhive
mkdir -p "$F_BH" "$F_HOME/.local/bin" "$F_HOME/.config"
for name in bh bh-mcp bh-host-daemon beadlog beadhive-frame-bridge; do
    [[ -e $BOOT/bin/$name ]] && ln -s "$BOOT/bin/$name" "$F_HOME/.local/bin/$name"
done
sed -e "s#$S_BH#$F_BH#g" -e "s#$S_HOME/#$F_HOME/#g" "$SYSUNITS/beadhive-host.service" >"$SYSUNITS/beadhive-host-factory.service"
F_SYS_SHA=$(sha16 "$SYSUNITS/beadhive-host-factory.service")
show_file "planted system unit" "$SYSUNITS/beadhive-host-factory.service"
FB=$F_HOME/.local/bin/bh
run 0 HOME="$F_HOME" BH_HOME="$F_BH" -- "$FB" config init
run 0 HOME="$F_HOME" BH_HOME="$F_BH" -- "$FB" host runtime stage "$OLD" --wheel "$(wheel "$OLD")"
note "Linger off (no boot-persistent user manager): adopt refuses at the unit step."
run any HOME="$F_HOME" BH_HOME="$F_BH" REHEARSAL_LINGER=no -- "$FB" host runtime adopt --allow-unverified-launcher
show_supervisor_log
show_pointers_for() { local S_BH=$1; show_pointers; }
show_pointers_for "$F_BH"
out "- the refusal came after the first pointer, the launcher and the links: $F_HOME/.local/bin/bh-host-daemon -> $(link_text "$F_HOME/.local/bin/bh-host-daemon")"
note "Linger on: adopt succeeds, but on a user unit it creates; the system unit is not looked at."
run 0 HOME="$F_HOME" BH_HOME="$F_BH" -- "$FB" host runtime adopt --allow-unverified-launcher
show_supervisor_log
show_file "adopt/adopt.json" "$F_BH/adopt/adopt.json"
F_UNIT=$(user_unit "$F_HOME")
show_file "the user unit adopt created ($(basename "$F_UNIT"))" "$F_UNIT"
check "adopt recorded no unit backup (it saw no daemon unit)" -- test "$(json_get "$F_BH/adopt/adopt.json" 'd["unit"]["backup"]')" = null
check "adopt's backend is systemd-user" -- test "$(json_get "$F_BH/adopt/adopt.json" 'd["unit"]["backend"]')" = systemd-user
check "the planted system unit is byte-identical" -- test "$(sha16 "$SYSUNITS/beadhive-host-factory.service")" = "$F_SYS_SHA"
check "adopt ran no sudo" -- test ! -s "$LOGS/sudo.log"
out "- the system unit's ExecStart ($F_HOME/.local/bin/bh-host-daemon) now resolves through: $(link_text "$F_HOME/.local/bin/bh-host-daemon") -> $(link_text "$F_BH/bin/bh-host-daemon")"
out ''
run 0 HOME="$F_HOME" BH_HOME="$F_BH" -- "$F_BH/bin/bh" host runtime unadopt
show_supervisor_log
check "unadopt removed the user unit adopt created" -- test -z "$(user_unit "$F_HOME")"

heading "12. Safety: the real host after"
real_fingerprint >"$LOGS/real-after.txt"
out '```text'
scrub <"$LOGS/real-after.txt" >>"$RAW"
out '```'
out ''
check "the real BH_HOME layout entries, daemon units, bin links, uv tool env and running daemons are unchanged" -- cmp -s "$LOGS/real-before.txt" "$LOGS/real-after.txt"
check "no rehearsal command ran sudo" -- test ! -s "$LOGS/sudo.log"
out ''
out "Rehearsal complete."

# ---------------------------------------------------------------- render the transcript

cat >"$TOOLS/render_transcript.py" <<'EOF'
"""Normalise the raw transcript for markdownlint (blank lines around fences, lists and headings,
prose wrapped at 98 columns) and splice it between the target's transcript markers."""
import re, sys, textwrap

raw, target = sys.argv[1], sys.argv[2]
BEGIN, END = "<!-- transcript:begin -->", "<!-- transcript:end -->"
out, fence = [], False

def blank():
    if out and out[-1] != "":
        out.append("")

for line in open(raw).read().split("\n"):
    if line.startswith("```"):
        if not fence:
            blank()
        out.append(line)
        if fence:
            out.append("")
        fence = not fence
    elif fence:
        out.append(line)
    elif not line.strip():
        blank()
    elif line.startswith("#"):
        blank()
        out += [line, ""]
    else:
        item = line.startswith("- ")
        if out and out[-1] and (out[-1].startswith(("- ", "  ")) != item):
            blank()
        out += textwrap.wrap(line, 98, subsequent_indent="  " if item else "",
                             break_long_words=False, break_on_hyphens=False)
body = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n")
block = f"{BEGIN}\n\n{body}\n\n{END}"
try:
    doc = open(target).read()
except FileNotFoundError:
    doc = ""
if BEGIN in doc and END in doc:
    doc = re.sub(re.escape(BEGIN) + ".*?" + re.escape(END), lambda _: block, doc, flags=re.S)
else:
    doc = f"# Release pointer rehearsal transcript\n\n## Transcript\n\n{block}\n"
open(target, "w").write(doc)
EOF
python3 -I "$TOOLS/render_transcript.py" "$RAW" "$TRANSCRIPT"
printf 'rehearse: transcript written to %s\n' "$TRANSCRIPT" >&2
