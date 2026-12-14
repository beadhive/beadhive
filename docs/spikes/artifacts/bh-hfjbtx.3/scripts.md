# Spike `bh-hfjbtx.3` measurement scripts and raw output

The two shell scripts the spike ran, kept verbatim as fenced blocks (shell files under
`docs/spikes/` have no impact owner, so they are not committed as `.sh`). To re-run one, save the
block under its heading's name. `netns-run.sh` refuses any scratch path outside
`/home/bees/scratch-builds/` and refuses to run outside a private user+network namespace
(`unshare -rn`), so nothing it starts can reach the live shared server or a real remote. The
copy's `origin` was a scratch `file://` remote. See
[the spike](../../bh-hfjbtx.3-push-less-often.md) for how each leg was used.

Invocations:

```bash
S=/home/bees/scratch-builds/bh-hfjbtx-3/run      # scratch root; the copy is under $S/home
C=$S/home/.beads/shared-server/dolt/bh           # the store copy
unshare -rn bash netns-run.sh $S no bash -c "cd $C && dolt push origin main"   # seed, 254 s
unshare -rn bash netns-run.sh $S yes bash autopush.sh $C base default again json kill
unshare -rn bash netns-run.sh $S yes bash autopush.sh $C raised
unshare -rn bash netns-run.sh $S yes bash autopush.sh $C conc
```

## `netns-run.sh`

```bash
#!/usr/bin/env bash
# Spike bh-hfjbtx.3: run a command against the STORE COPY inside a private user+network
# namespace. Start as:  unshare -rn bash netns-run.sh <scratch> <server:yes|no> <cmd...>
set -u
S=$1; SERVE=$2; shift 2
case "$S" in /home/bees/scratch-builds/*) ;; *) echo "refusing scratch $S" >&2; exit 2 ;; esac
[ "$(id -u)" = 0 ] && [ "$(wc -l </proc/net/dev)" -le 3 ] || { echo "not in a private netns" >&2; exit 2; }
ip link set lo up
export HOME=$S/home XDG_CONFIG_HOME=$S/home/.config DOLT_ROOT_PATH=$S/doltroot
export BEADS_SHARED_SERVER_DIR=$S/home/.beads/shared-server BEADS_DIR=$S/ws/.beads
unset BD_DOLT_AUTO_PUSH BD_DOLT_AUTO_PUSH_INTERVAL BD_DOLT_AUTO_PUSH_TIMEOUT BEADS_FSCK_TIMEOUT
mkdir -p "$DOLT_ROOT_PATH" "$S/ws/.beads"
dolt config --global --get user.name >/dev/null 2>&1 || {
  dolt config --global --add user.name spike-hfjbtx3 >/dev/null
  dolt config --global --add user.email spike@invalid >/dev/null
}
SRV=""
if [ "$SERVE" = yes ]; then
  cat >"$S/server.yaml" <<YAML
log_level: warning
listener:
  host: 127.0.0.1
  port: 3308
data_dir: $S/home/.beads/shared-server/dolt
YAML
  dolt sql-server --config "$S/server.yaml" >"$S/server.log" 2>&1 &
  SRV=$!
  for _ in $(seq 1 240); do
    dolt --host 127.0.0.1 --port 3308 --no-tls --user root --password "" sql -q "select 1" >/dev/null 2>&1 && break
    sleep 0.5
  done
  echo "server pid=$SRV"
fi
cd "$S/ws" && "$@"
rc=$?
[ -n "$SRV" ] && { kill "$SRV"; wait "$SRV" 2>/dev/null; }
exit $rc
```

## `autopush.sh`

```bash
#!/usr/bin/env bash
# Spike bh-hfjbtx.3: what does bd's PersistentPostRun auto-push block, and for how long?
# Run ONLY through netns-run.sh with server=yes (private netns, copy-backed server on
# 127.0.0.1:3308, the copy's origin = a scratch file:// remote). Usage:
#   unshare -rn bash netns-run.sh <scratch> yes bash autopush.sh <copy-dir> [legs...]
set -u
C=$1; shift
LEGS=${*:-"base default again json raised conc kill"}
PS=$BEADS_DIR/push-state.json
n=0
fsck_pids() {  # dolt fsck processes running in the COPY dir (never anyone else's)
  for p in $(pgrep -x dolt); do
    [ "$(readlink /proc/$p/cwd 2>/dev/null)" = "$C" ] && grep -qa fsck /proc/$p/cmdline 2>/dev/null && echo "$p"
  done
}
heads() {
  printf '  local=%s remote=%s\n' \
    "$(cd "$C" && dolt log -n1 --oneline main 2>/dev/null | cut -c6-17)" \
    "$(cd "$C" && dolt log -n1 --oneline remotes/origin/main 2>/dev/null | cut -c6-17)"
}
leg() {  # leg <label> <env...> -- <bd args...>
  local label=$1; shift; local envs=()
  while [ "$1" != "--" ]; do envs+=("$1"); shift; done; shift
  n=$((n+1))
  local t0=$EPOCHREALTIME
  env "${envs[@]}" bd "$@" "spike hfjbtx3 $label $n" -t task -p 4 >"$S_OUT.$n" 2>"$S_ERR.$n"
  local rc=$?
  local t1=$EPOCHREALTIME
  printf '%s\twall=%.1fs\trc=%s\tload=%s\n' "$label" "$(python3 -I -c "print($t1-$t0)")" "$rc" "$(cut -d' ' -f1 /proc/loadavg)"
  sed 's/^/  stderr| /' "$S_ERR.$n" | grep -v '^  stderr| *$' | cut -c1-260 | head -6
  [ -f "$PS" ] && echo "  push-state: $(tr -d ' \n' <"$PS")"
}
mkdir -p "$BEADS_DIR/../tmp"; S_OUT=$BEADS_DIR/../tmp/ap-out.$$; S_ERR=$BEADS_DIR/../tmp/ap-err.$$
for L in $LEGS; do
  case $L in
  base)    leg base BD_DOLT_AUTO_PUSH=false -- create ;;
  default) rm -f "$PS"; leg default-30s BD_DOLT_AUTO_PUSH=true -- create ;;
  again)   leg throttled BD_DOLT_AUTO_PUSH=true -- create ;;
  json)    leg json-30s BD_DOLT_AUTO_PUSH=true BD_DOLT_AUTO_PUSH_INTERVAL=1s -- create --json ;;
  raised)  sleep 2; leg raised-20m BD_DOLT_AUTO_PUSH=true BD_DOLT_AUTO_PUSH_INTERVAL=1s \
             BD_DOLT_AUTO_PUSH_TIMEOUT=20m BEADS_FSCK_TIMEOUT=20m -- create; heads ;;
  conc)
    sleep 2; rm -f "$PS"
    t0=$(date +%s)
    for i in 1 2; do
      ( env BD_DOLT_AUTO_PUSH=true BD_DOLT_AUTO_PUSH_TIMEOUT=60s bd create "spike hfjbtx3 conc $i" -t task -p 4 \
          >/dev/null 2>"$S_ERR.conc$i"; echo "conc$i rc=$? end=+$(( $(date +%s)-t0 ))s" ) &
    done
    sleep 12; echo "  fsck processes in the copy at +12s: $(fsck_pids | wc -l)"
    wait
    for i in 1 2; do grep -v '^ *$' "$S_ERR.conc$i" | head -2 | cut -c1-200 | sed "s/^/  conc$i| /"; done ;;
  kill)
    # bh runs bd through Python subprocess.run(timeout=...) (src/beadhive/run.py), which kills
    # only the direct child, so reproduce that, not GNU timeout (which signals the group).
    sleep 2; rm -f "$PS"
    t0=$(date +%s)
    python3 -I -c 'import subprocess,sys,os
env=dict(os.environ,BD_DOLT_AUTO_PUSH="true",BD_DOLT_AUTO_PUSH_TIMEOUT="20m",BEADS_FSCK_TIMEOUT="20m")
try:
    subprocess.run(["bd","create","spike hfjbtx3 killed-py-caller","-t","task","-p","4","--json"],env=env,capture_output=True,timeout=20)
    print("bd finished before the 20s timeout")
except subprocess.TimeoutExpired:
    print("bd killed by subprocess.run timeout=20")'
    echo "  caller returned after $(( $(date +%s)-t0 ))s"
    sleep 3
    orphans=$(fsck_pids)
    echo "  orphaned fsck in the copy after the caller was killed: ${orphans:-none}"
    for p in $orphans; do
      echo "  pid $p ppid=$(awk '{print $4}' /proc/$p/stat) running for $(( $(date +%s)-t0 ))s; killing by pid"
      kill "$p"
    done
    echo "  bead written despite kill: $(dolt --host 127.0.0.1 --port 3308 --no-tls --user root --password "" --use-db bh sql -r csv -q "select count(*) from issues where title like '%killed-py-caller%'" | tail -1)" ;;
  esac
done
rm -f "$S_OUT".* "$S_ERR".*
```

## Raw output

bd's metrics banner and its `.beads` permission and `beads.role` warnings are filtered out.

Legs `base`, `default`, `again`, `json`, `kill` (load 11-21):

```text
server pid=383160
base  wall=1.1s  rc=0  load=20.95
default-30s  wall=30.7s  rc=0  load=15.89
  stderr| Warning: dolt auto-push timed out after 30s (remote may be unreachable)
  push-state: {"last_push":"2026-12-14T02:43:21Z","last_commit":""}
throttled  wall=0.5s  rc=0  load=15.89
  push-state: {"last_push":"2026-12-14T02:43:21Z","last_commit":""}
json-30s  wall=30.6s  rc=0  load=13.93
  push-state: {"last_push":"2026-12-14T02:43:52Z","last_commit":""}
bd killed by subprocess.run timeout=20
  caller returned after 20s
  orphaned fsck in the copy after the caller was killed: 390283
  pid 390283 ppid=1 running for 23s; killing by pid
  bead written despite kill: 1
```

Leg `raised`:

```text
server pid=392816
raised-20m  wall=483.7s  rc=0  load=10.71
  push-state: {"last_push":"2026-12-14T02:52:31Z","last_commit":"d8jb8t1h84vkf4atifm30b2cdr2frcnr"}
  local=d8jb8t1h84vk remote=d8jb8t1h84vk
```

Leg `conc` (from the first run, whose per-leg wall times were lost to a missing `bc`; this leg
timed itself with `date +%s`). Both writes returned at +32 s, so their two 30 s fscks ran side by
side; serialized they would have needed at least 60 s:

```text
fsck processes in the copy at +12s: 2
conc1 rc=0 end=+32s
conc2 rc=0 end=+32s
```

The first run's `raised` leg (wall time lost) ended with
`push-state: {"last_push":"2026-12-14T02:41:28Z",…}` after the `json` leg's failure stamp
`02:32:27Z` plus a 2 s sleep: about 539 s at load 17. Its `kill` leg used GNU `timeout -s KILL`,
which signals the whole process group and so also killed bd's fsck child; that is not how bh
bounds bd, so the leg was re-run with Python `subprocess.run(timeout=20)` (above), which left the
fsck orphaned.
