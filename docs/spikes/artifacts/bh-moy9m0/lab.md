# The lab behind `bh-moy9m0`'s runs

A disposable server-mode hive with its own `HOME`, `bd serve` and `file://` remotes, inside a
loopback-only network namespace, so it cannot reach a live server or HQ. All values are planted.
The shell scripts are kept here as text; the Python scripts beside this file are run through them.

`SPIKE_DIR` is a directory on disk under the real home holding these files, `addhive.py` from
[`bh-fs1xmp`](../bh-fs1xmp/addhive.py) and the Python scripts. `bd` refuses a workspace under
`/home` outside the user's own home, so the namespace keeps the real user:

```sh
unshare -n --map-current-user --keep-caps sh -c 'ip link set lo up; echo $$ > netns.pid; exec sleep 10800'
```

`src-py/` is `git archive 159215202 src packages` (`bh-yhopnq`, which holds `bh-izfwlg`), put on
`PYTHONPATH` over the installed 0.54.13.

```sh
export SPIKE_DIR=... BH_SPIKE_PATH=<directories of bd, dolt, git> BH_SPIKE_BH=<installed bh>
export BH_SPIKE_PY=<the installed release's python>
./lab.sh bash "$SPIKE_DIR/setup.sh"
./lab.sh python3 -I "$SPIKE_DIR/compare.py" 12 "$SPIKE_DIR/approve-pairs.json"
./lab.sh python3 -I "$SPIKE_DIR/race.py"                       # installed bh
./lab.sh python3 -I "$SPIKE_DIR/race.py" "$SPIKE_DIR/src-py"
```

`env.sh`:

```sh
# disposable environment; source inside the network namespace (planted values only)
export L=${SPIKE_DIR:?}/lab
export HOME=$L/home BH_HOME=$L/home/.beadhive GIT_WORKSPACE=$L/home/ws BH_WORKTREES=$L/home/wt
export XDG_CONFIG_HOME=$HOME/.config XDG_CACHE_HOME=$HOME/.cache
export XDG_DATA_HOME=$HOME/.local/share XDG_STATE_HOME=$HOME/.local/state
export GIT_CONFIG_GLOBAL=$HOME/.gitconfig
export PATH=${BH_SPIKE_PATH:?directories with bd, dolt and git}:/usr/bin:/bin
export BH=${BH_SPIKE_BH:?path of the installed bh}
export HIVE=$GIT_WORKSPACE/github/demo/lab
export BH_SKIP_SETUP_CHECK=1 BH_WORKTREES_ALLOW_TMPFS=1 BD_NON_INTERACTIVE=1
```

`lab.sh`:

```sh
#!/bin/bash
# run a command in the disposable env, inside the loopback-only network namespace
J=${SPIKE_DIR:?scratch directory holding these scripts}
exec env -i TERM=dumb LANG=C.UTF-8 USER=lab SPIKE_DIR="$J" \
  BH_SPIKE_PATH="$BH_SPIKE_PATH" BH_SPIKE_BH="$BH_SPIKE_BH" BH_SPIKE_PY="$BH_SPIKE_PY" \
  nsenter -t "$(cat "$J/netns.pid")" -U -n --preserve-credentials \
  bash --norc --noprofile -c '. "$SPIKE_DIR/env.sh"; cd "$HIVE" 2>/dev/null || cd "$SPIKE_DIR"; "$@"' bash "$@"
```

`setup.sh`:

```sh
# build the disposable hive; run through lab.sh
set -eu
mkdir -p "$HOME" "$HIVE" "$BH_WORKTREES" "$L/remote"
git config --global user.name lab
git config --global user.email lab@example.invalid
git config --global init.defaultBranch main
git init -q --bare "$L/remote/lab.git"
cd "$HIVE"
git init -q
git remote add origin "$L/remote/lab.git"
echo lab > README.md
git add README.md
git commit -qm "chore: start"
git push -q origin main
bd init --server -p lb --non-interactive >"$L/bd-init.log" 2>&1
bd dolt remote add origin "file://$L/remote/dolt" >>"$L/bd-init.log" 2>&1
"$BH" config init >"$L/config-init.log" 2>&1
"${BH_SPIKE_PY:?}" -I "$SPIKE_DIR/addhive.py"
"$BH" host beads start --hive lb
```
