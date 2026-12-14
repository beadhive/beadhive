# Spike `bh-l1e6kr` measurement scripts

The four shell scripts the spike ran, kept here verbatim as fenced blocks (shell files under
`docs/spikes/` have no native impact owner, so they are not committed as `.sh`). To re-run one,
save the block under its heading's name and `chmod +x` it. Every script refuses to run
against the live store; `netns-probe.sh` must be started under `unshare -rn` so nothing it
runs can reach the host's live server or any real remote. See
[the spike](../../bh-l1e6kr-push-fsck-options.md) for how each was used.

## `netns-probe.sh`

```bash
#!/usr/bin/env bash
# Spike bh-l1e6kr: run a bd push probe against a STORE COPY inside a private user+network
# namespace, so nothing can reach the live shared server (127.0.0.1:3308 on the host) or any
# real remote. Must be started as:  unshare -rn bash netns-probe.sh <scratch> <bd> <probe...>
#
#   <scratch>  scratch root holding home/.beads/shared-server/dolt/bh (the copy)
#   <bd>       bd binary to probe (1.3.4 from PATH, 1.4.0 from a scratch dir)
#   <probe>    command line run in the scratch workspace with bd on PATH
#
# Inside the namespace: loopback is brought up, a dolt sql-server is started on the COPY at
# 127.0.0.1:3308 (the factory's layout and port, unreachable from the host), the probe runs,
# and the server is stopped by pid.
set -u
S=$1; BD=$2; shift 2
case "$S" in /home/bees/scratch/*|/data/bees/beadhive/scratch-builds/*) ;; *) echo "refusing scratch $S" >&2; exit 2 ;; esac
[ "$(id -u)" = 0 ] && [ "$(wc -l </proc/net/dev)" -le 3 ] || { echo "not in a private netns" >&2; exit 2; }
ip link set lo up
export HOME=$S/home XDG_CONFIG_HOME=$S/home/.config DOLT_ROOT_PATH=$S/doltroot
export BEADS_SHARED_SERVER_DIR=$S/home/.beads/shared-server BEADS_DIR=$S/ws/.beads
mkdir -p "$DOLT_ROOT_PATH" "$S/ws/.beads" "$S/bdbin"
ln -sf "$BD" "$S/bdbin/bd"
export PATH=$S/bdbin:$PATH
dolt config --global --get user.name >/dev/null 2>&1 || {
  dolt config --global --add user.name spike-l1e6kr >/dev/null
  dolt config --global --add user.email spike@invalid >/dev/null
}
cat >"$S/server.yaml" <<YAML
log_level: warning
listener:
  host: 127.0.0.1
  port: 3308
data_dir: $S/home/.beads/shared-server/dolt
YAML
dolt sql-server --config "$S/server.yaml" >"$S/server.log" 2>&1 &
SRV=$!
for _ in $(seq 1 120); do
  dolt --host 127.0.0.1 --port 3308 --no-tls --user root --password "" sql -q "select 1" >/dev/null 2>&1 && break
  sleep 0.5
done
echo "server pid=$SRV info=$(cat "$S/home/.beads/shared-server/dolt/.dolt/sql-server.info" 2>/dev/null)"
cd "$S/ws" && "$@"
rc=$?
kill "$SRV"; wait "$SRV" 2>/dev/null
exit $rc
```

## `route-probe.sh`

```bash
#!/usr/bin/env bash
# Spike bh-l1e6kr: which push route does bd take under a given environment?
# Run ONLY through netns-probe.sh. Usage: route-probe.sh <label> [VAR=value ...]
# BEADS_FSCK_TIMEOUT=1s makes the CLI route fail fast and recognisably ("integrity check
# timed out"): a push that completes in well under a second took the SQL route.
set -u
label=$1; shift
bd create "spike bh-l1e6kr route probe $label" -t task -p 4 >/dev/null 2>&1
bd dolt commit -m "route probe $label" >/dev/null 2>&1
TIMEFORMAT="%R"
{ time env "$@" BEADS_FSCK_TIMEOUT=1s BD_DEBUG=1 bd dolt push --remote scratch >"/tmp/rp.$$" 2>&1; rc=$?; } 2>"/tmp/rpt.$$"
route=$(grep -o 'dolt push route: [A-Z]*' "/tmp/rp.$$" | head -1)
if grep -q 'integrity check timed out' "/tmp/rp.$$"; then verdict="CLI (pre-push fsck ran, timed out at 1s)"
elif [ "$rc" = 0 ]; then verdict="pushed without fsck"
else verdict="failed: $(grep -v '^Debug\|^ *$\|Warning\|/bd$\|first one' "/tmp/rp.$$" | tail -1 | cut -c1-160)"; fi
printf '%s\twall=%ss\trc=%s\tdebug=[%s]\t%s\n' "$label" "$(cat "/tmp/rpt.$$")" "$rc" "${route:-none}" "$verdict"
rm -f "/tmp/rp.$$" "/tmp/rpt.$$"
```

## `push-routes.sh`

```bash
#!/usr/bin/env bash
# Spike bh-l1e6kr: time one small state push three ways against the STORE COPY.
# Run ONLY through netns-probe.sh (private netns, copy-backed server on 127.0.0.1:3308):
#   unshare -rn bash netns-probe.sh <scratch> <bd> bash push-routes.sh <copy-dir> [<fsck-timeout>]
# Each leg first makes one small bead write (as a lifecycle verb would), commits it, then
# pushes it to the scratch file:// remote `scratch` (seeded beforehand; never a real remote):
#   cli-bd   `bd dolt push --remote scratch`   bd's CLI route: pre-push `dolt fsck` + dolt push
#   sql      `CALL DOLT_PUSH('scratch','main')` the SQL route: the push inside the server
#   cli-raw  `dolt push scratch main` in the served copy dir: the CLI route minus the fsck
set -u
COPY=$1; FSCK=${2:-15m}
TIMEFORMAT="%R %U %S"
sqlc() { dolt --host 127.0.0.1 --port 3308 --no-tls --user root --password "" --use-db bh sql -q "$1"; }
write() {
  bd create "spike bh-l1e6kr probe $1" -t task -p 4 >/dev/null 2>&1 || echo "write $1 failed" >&2
  bd dolt commit -m "spike probe $1" >/dev/null 2>&1 || true
}
leg() {
  local name=$1; shift
  write "$name"
  { time "$@" >"/tmp/leg.$$" 2>&1; rc=$?; } 2>"/tmp/legt.$$"
  read -r w u s <"/tmp/legt.$$"
  printf '%s\twall=%ss\tuser=%ss\tsys=%ss\trc=%s\tload=%s\n' "$name" "$w" "$u" "$s" "$rc" "$(cut -d' ' -f1 /proc/loadavg)"
  tr '\r' '\n' <"/tmp/leg.$$" | grep -v 'Uploading\|^ *$\|^Debug\|metrics\|Warning: multiple\|/bd$\|first one' | tail -4 | sed 's/^/  | /'
  rm -f "/tmp/leg.$$" "/tmp/legt.$$"
}
leg cli-raw bash -c "cd '$COPY' && dolt push scratch main"
leg sql sqlc "CALL DOLT_PUSH('scratch','main')"
leg cli-bd env BEADS_FSCK_TIMEOUT="$FSCK" BD_DEBUG=1 bd dolt push --remote scratch
```

## `timed.sh`

```bash
#!/usr/bin/env bash
# Usage: timed.sh <label> <dir> <cmd...>
# Runs <cmd> in <dir> (a STORE COPY, never the live shared server) and prints one
# line: label, wall/user/sys seconds, exit code, 1-minute load at start.
# Spike bh-l1e6kr measurement helper; no product code.
set -u
label=$1; dir=$2; shift 2
case "$dir" in
  /data/bees/beads/*|"$HOME"/.beads/*) echo "refusing: $dir looks like a live store" >&2; exit 2 ;;
esac
load=$(cut -d' ' -f1 /proc/loadavg)
TIMEFORMAT="%R %U %S"
cd "$dir" || exit 2
{ time "$@" >"/tmp/timed.$$.out" 2>&1; rc=$?; } 2>"/tmp/timed.$$.t"
read -r wall user sys <"/tmp/timed.$$.t"
printf '%s\twall=%ss\tuser=%ss\tsys=%ss\trc=%s\tload=%s\n' "$label" "$wall" "$user" "$sys" "${rc:-?}" "$load"
tr "\r" "\n" <"/tmp/timed.$$.out" | grep -v "Uploading\|^ *$" | tail -20 | sed "s/^/  | /"
rm -f "/tmp/timed.$$.out" "/tmp/timed.$$.t"
```
