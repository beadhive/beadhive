# `bh-kf8d3` reproduction script

The script behind the "Reproduce" section of
[the report](../../bh-kf8d3-gas-city-remote-url-token.md). It sits in a Markdown file because the
repository's impact map has no owner for shell files under `docs/`. Write it out next to
[`githttp.py`](githttp.py), from this folder:

```sh
awk '/^```$/{f=0} f; /^```bash$/{f=1}' repro.md > "$BOX/repro/repro.sh" && cp githttp.py "$BOX/repro/"
```

```bash
#!/usr/bin/env bash
# bh-kf8d3 reproduction: does a token in a Dolt remote URL reach pushed history of a Gas City store?
#
# usage: repro.sh token|helper WORKDIR
#   token   the remote URL carries a FAKE token
#   helper  the remote URL has no userinfo; git's `store` credential helper supplies the same token
#
# Run it ONLY in a throwaway sandbox: no host home, no real stores, loopback as the only network.
# It writes git and Dolt config into $HOME and refuses to start if any other interface exists.
# Needs gc 1.5.1, bd 1.3.x, dolt, git, python3 and jq on PATH. githttp.py sits next to this file.
set -uo pipefail
MODE="${1:?token|helper}"
WORK="$(mkdir -p "${2:?work directory}" && cd "$2" && pwd)"
HERE="$(cd "$(dirname "$0")" && pwd)"
ifaces="$(awk -F: 'NR>2{gsub(/ /,"",$1); print $1}' /proc/net/dev | tr '\n' ' ')"
[ "$ifaces" = "lo " ] || { echo "refusing: interfaces other than lo ($ifaces)" >&2; exit 2; }
[ ! -e "$HOME/.gitconfig" ] || { echo "refusing: $HOME already has a .gitconfig" >&2; exit 2; }

TOKEN=FAKE-kf8d3-NOT-A-REAL-TOKEN-93ac1f7e # authenticates only to githttp.py
PORT=8899 CITY="$WORK/city" REMOTES="$WORK/remotes" PEER="$WORK/peer"
export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_NOSYSTEM=1
git config --global user.name sandbox && git config --global user.email sandbox@example.invalid
git config --global init.defaultBranch main
dolt config --global --add user.name sandbox >/dev/null
dolt config --global --add user.email sandbox@example.invalid >/dev/null

case $MODE in
  token) URL="git+http://x-access-token:$TOKEN@127.0.0.1:$PORT/hq.git" ;;
  helper)
    URL="git+http://127.0.0.1:$PORT/hq.git"
    git config --global credential.helper store
    (umask 077 && echo "http://x-access-token:$TOKEN@127.0.0.1:$PORT" >"$HOME/.git-credentials") ;;
  *) echo "unknown mode $MODE" >&2; exit 2 ;;
esac

# A bare git repository behind an HTTP server that requires the token.
git init -q --bare "$REMOTES/hq.git" && git -C "$REMOTES/hq.git" config http.receivepack true
git clone -q "$REMOTES/hq.git" "$WORK/seed" 2>/dev/null
(cd "$WORK/seed" && echo seed >README && git add README && git commit -qm seed && git push -q origin HEAD:main)
python3 -I "$HERE/githttp.py" $PORT "$REMOTES" "$TOKEN" "$WORK/githttp.log" &
SERVER=$!
trap 'cd "$CITY" 2>/dev/null && gc stop >/dev/null 2>&1; kill $SERVER 2>/dev/null' EXIT
sleep 1

# A gc-managed city. gc 1.5.1 treats a city with no bd identity and no ownership journal as the
# older gc-managed kind; a fresh default city is bd-owned and `gc dolt pull` is a no-op there.
gc init "$CITY" --name kf8d3 --template minimal --providers claude --default-provider claude \
  --skip-provider-readiness --no-start >/dev/null
cd "$CITY" || exit 1
rm -rf .beads .gc/scope-ownership.json .gc/scope-ownership.lock
gc start >/dev/null || exit 1
bd dolt remote add origin "$URL" && bd dolt push || exit 1

LIKE="%${TOKEN%-*}%"
HITS="select count(*) from dolt_log where message like '$LIKE'"
sql() { gc dolt sql -r csv -q "USE hq; $1"; }
audit() { rm -rf "$WORK/audit" && dolt clone "$URL" "$WORK/audit" >/dev/null 2>&1; }
counts() {
  audit || { echo "audit clone failed"; exit 1; }
  echo "  token-bearing commit messages: local=$(sql "$HITS" | tail -1)" \
    "pushed=$(cd "$WORK/audit" && dolt sql -r csv -q "$HITS" | tail -1)"
}
# "another machine" commits and pushes; then this city commits, so the two histories diverge.
diverge() {
  [ -d "$PEER" ] || dolt clone "$URL" "$PEER" >/dev/null 2>&1
  (cd "$PEER" && dolt fetch origin >/dev/null 2>&1 && dolt reset --hard remotes/origin/main >/dev/null &&
    dolt sql -q "create table if not exists peer_marks(id varchar(100) primary key); insert into peer_marks values ('$1')" >/dev/null &&
    dolt add -A && dolt commit -m "peer: $1" >/dev/null && dolt push origin main >/dev/null 2>&1) ||
    { echo "peer commit failed"; exit 1; }
  bd create "local $1" -t task >/dev/null 2>&1
  bd dolt commit >/dev/null 2>&1
}

echo "== ordinary operations on a diverged city (nothing should pull)"
diverge ordinary
bd list --limit 3 >/dev/null
gc doctor >/dev/null 2>&1
GC_DOLT_REMOTE_HQ=origin gc dolt sync
echo "  peer commits in local history: $(sql "select count(*) from dolt_log where message like 'peer:%'" | tail -1)"
counts

echo "== gc dolt pull, then bd dolt push"
GC_DOLT_PULL_ALLOW_REMOTE_HQ=1 gc dolt pull
counts
bd dolt push
counts

echo "== bd dolt pull, then bd dolt push"
diverge bd-pull
bd dolt pull && bd dolt push
counts

echo "== gc dolt pull, then gc dolt sync"
diverge gc-sync
GC_DOLT_PULL_ALLOW_REMOTE_HQ=1 gc dolt pull
GC_DOLT_REMOTE_HQ=origin gc dolt sync
counts

echo "== merge commit messages in a fresh clone of the remote"
audit && (cd "$WORK/audit" && dolt sql -r csv -q "select message, count(*) as n from dolt_log where message like 'Merge %' group by message")
echo "== gc rig add on a code repository whose git origin has the same kind of URL"
RIG="$WORK/rig"
git init -q "$RIG" && git -C "$RIG" commit -q --allow-empty -m init
git -C "$RIG" remote add origin "${URL#git+}"
gc rig add "$RIG" >/dev/null || echo "gc rig add failed"
echo "  code-repo commits whose .beads/config.yaml holds the full token: $(
  git -C "$RIG" log --all --format=%h -- .beads/config.yaml |
    while read -r c; do git -C "$RIG" show "$c:.beads/config.yaml" | grep -q -- "$TOKEN" && echo "$c"; done | wc -l
)"

echo "== city files holding the full token (the Dolt log may, at debug level)"
grep -rIl -- "$TOKEN" "$CITY" || echo "  none"
```
