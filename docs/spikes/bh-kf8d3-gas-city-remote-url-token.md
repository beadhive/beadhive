# Spike `bh-kf8d3` — can a token in a Dolt remote URL reach pushed history through Gas City?

**Bead:** `bh-kf8d3` · **Seat:** `dev/gctoken` · **Type:** research-only (no product code)
**Feeds decision on:** the Gas City guidance in
[RUNTIME-INTEGRATION.md](../RUNTIME-INTEGRATION.md#gas-city-keep-credentials-out-of-dolt-remote-urls)
and the first release with the Gas City runtime (`bh-6ypq2`)

Run on 2026-11-27 and 2026-11-28 (UTC) on x86_64 Linux. Every token was fake, every remote lived on
loopback inside a sandbox, no real credential, remote or hive was touched, and no AI model ran.

## Question

The beads 1.4.0-rc.2 changelog (Known issues, `gastownhall/beads#8434`) says that pulls other tools
make on a bd database still use Dolt's own pull, names Gas City's `gc dolt pull`, and says the next
`bd dolt push` publishes the merge commit. A merging pull's message names the remote URL.

Should bh warn Gas City users? That is: with gc 1.5.1, (a) does any normal operation run
`gc dolt pull`, and (b) does a token in a Dolt remote URL reach a pushed commit? Not asked: any
change to product code, and the behaviour of bd 1.4.

## Method

### Versions

| Binary | Version | SHA-256 |
|---|---|---|
| gc release archive `gascity_1.5.1_linux_amd64.tar.gz` | 1.5.1 | `3a405a5455eb6216f7f65d4516a614e4913d83bc8964df8800e0533ab2d40044` (matches the release checksum list) |
| gc binary | 1.5.1, `vcs.revision` `4f698fe2a7eefae49e545c5e38189f1b63fb9b39`, `vcs.modified=false` | `d1577bb3e4acc773577dd774608107852fc89c906b7a4bb8918d390c77410b88` |
| bd (bh's pin) | 1.3.4 | `9185e9798ba044b288e781f7d57f28a48f558654e94572473e49991826e69930` |
| bd (floor) | 1.3.0 | `fb387d28410390eb9f0ef81f242a0c789c632f0024f58fe6a8b02d3f06ea20ef` |
| Dolt | 2.3.5 | `e80cfb6e5952d67751c70bb15f1f0bf4d028767326aca9fce2fc15a1501b3e53` |

bd is 1.3.4 unless a row says otherwise.

### Sandbox

A private copy of the `bh-tc117` Gas City sandbox. gc was unpacked again from the checked archive.
The launcher is `bwrap --unshare-all --clearenv`, with only the sandbox's own folder writable
(also mounted as `$HOME`), `/usr`, `/nix` and `/etc` read-only, `/etc/ssh` masked, no system git
config and no git prompts. Checked from inside before any test: the nonce file written into the
copy was readable at `/sandbox`; `/data`, `/root`, `/var` and `/srv` were absent; the only
interface was `lo`; the IPv4 route table was empty; two outbound TCP connects and a DNS lookup
failed. `claude`, `codex`, `gemini` and `aider` were absent, and stubs that exit 1 covered them.

### The remote

A Dolt **git-protocol remote over HTTP**, the shape a hosted git token takes:
`git+http://x-access-token:<fake token>@127.0.0.1:8899/hq.git`.
[`githttp.py`](artifacts/bh-kf8d3/githttp.py) serves a bare git repository and **requires** the
token as the Basic-auth password. The server saw it accepted (`auth=ok`), so the token was a
working credential and not decoration. Other remote types were not tested: a `file://` URL has no
credential to carry, and TLS, SSH, DoltHub, Dolt's remote API and cloud storage need services or
keys this sandbox does not have.

### The leak search and "another machine"

The search is one query, run on a **fresh clone of the remote** (what anyone with read access
gets) and on the city's own database. It looks at commit messages on the cloned or current branch:

```sql
select count(*) from dolt_log where message like '%FAKE-kf8d3-NOT-A-REAL-TOKEN%'
```

A plain `dolt clone` plays the second machine. It only resets to the remote head, commits one row
into its own table and pushes. A local write in the city afterwards makes the two histories
diverge, which a merge commit needs. If a commit from that second clone ever appears in the city's
history, something pulled or merged.

### How pulls were observed

1. **Query log.** The `dolt sql-server` was started with `log_level: debug`, which logs every
   query from every client, including SQL run inside a gc or bd process and a `dolt pull` CLI that
   forwards to the running server. gc starts its server at `warning`, so a `dolt` shim rewrote
   that one line of the sandbox config just before each server start.
2. **Process arguments.** Shims earlier on `PATH` recorded every `gc`, `bd` and `dolt` call with
   its arguments and parent. They miss calls made by absolute path, which is why the query log and
   history check exist too.
3. **History check.** The second machine's commits in the city's `dolt_log`.

### Three city topologies

| Name here | How it was made | `metadata.json` `dolt_mode` | Who runs the Dolt server |
|---|---|---|---|
| proxied (default) | `gc init`, no transport flag | `proxied-server` | bd, behind its proxy |
| direct | `--beads-target local --beads-transport direct` | `server` | bd |
| gc-managed | `gc init --no-start`, then remove `.beads` and `.gc/scope-ownership.json` before the first `gc start` | `server` (with host and port) | gc |

The gc-managed city is **constructed**. Source says a city with no bd identity and no ownership
journal keeps gc's older managed lifecycle (`cmd/gc/beads_provider_lifecycle.go`, about line
490-505), and gc did publish its managed runtime state for it. No city made by an older gc was
upgraded.

### Source reading

The gc repository was fetched into a new empty folder at exactly the binary's revision and only
read. All 126 files of the `bd` and `core` packs that gc had unpacked into the sandbox were
byte-identical to the same files in that tree.

## Evidence

"Measured" means run here. "Read" means found in gc 1.5.1 source or its shipped scripts.

### 1. Which operations pull

**Read.** In the shipped packs the only code that runs a Dolt pull is
`examples/bd/dolt/commands/pull/run.sh`, the body of `gc dolt pull`: `CALL DOLT_PULL(...)` against
a running server, or `dolt pull <remote> main` without one. Searches of the Go, shell and TOML
files (tests and design documents excluded) found no order, formula or Go call that runs
`gc dolt pull`, `bd dolt pull`, `bd sync`, `DOLT_PULL` or `DOLT_MERGE`, and a search of the
Markdown under `examples/`, `internal/` and `cmd/` found no prompt or skill that says to. The
embedded text of the binary holds one `DOLT_PULL(` call (that script). Its five lines naming
`gc dolt pull` are four from that script and one from `commands/sync/run.sh`, which prints
`pull needed (gc dolt pull)` when the city is only behind. Two shipped timed orders can reach a
Dolt remote: `dolt-remotes-patrol` runs `gc dolt sync` every 15 minutes, a push that skips
anything but a fast-forward or a first push, and `mol-dog-compactor` runs `gc dolt compact` every
2 hours, which does not pull but fetches (`DOLT_FETCH`) and, after flattening a database over its
commit threshold (2000 by default), force-pushes. No run here reached that threshold.

**Measured: no pull seen.**

| Run (diverged unless stated) | Operations | Pull or merge calls |
|---|---|---|
| gc-managed city | `gc dolt sync` (dry run, plain, remote pinned), `gc status`, `bd` list/ready/claim/note/close, `gc doctor` and `--fix`, `gc beads health`, `gc dolt` status/health/health-check/list/logs/sql/restart/recover, `gc order list`/`check`, 20 orders forced with `gc order run` (the 22 listed, except `mol-dog-compactor` and `wisp-compact`), `gc rig add`, `gc sling`, `gc session list`, `gc reload`, `gc restart`, `gc stop`, `gc start`, then 60 s idle | 0 in 29,130 logged queries across the server restarts; 0 pull records in 756 argument records; 0 second-machine commits in the city |
| gc-managed city, **17 minutes idle**, supervisor started with both `GC_DOLT_REMOTE_HQ=origin` and `GC_DOLT_PULL_ALLOW_REMOTE_HQ=1` | the controller's own orders, including `dolt-remotes-patrol` firing on its schedule; then `wisp-compact` forced | 0 in 53,388 logged queries (the log also holds the earlier setup run); 0 second-machine commits. The patrol failed with `diverged (11 ahead / 1 behind) — manual reconcile` |
| proxied city, **with no remote** (see 3) | bead create/claim/close, `gc status`, `gc doctor --fix`, `gc beads health`, forced orders (same two exclusions), `gc sling`, `gc restart`, 60 s idle | 0 in 60,610 logged queries |

`mol-dog-compactor` was not forced because it flattens history. The controller ran it on its own
in earlier starts of these runs (`sh -c gc dolt compact` in the argument log). `wisp-compact` was
left out of the forced lists by an over-broad name filter and was forced during the idle run.

**Positive control for the observation.** One explicit `gc dolt pull` produced both an argument
record and `CALL DOLT_PULL('origin', 'main')` in the query log, and brought the second machine's
commits into the city. `bd dolt pull` ran `dolt pull origin main` as a subprocess, which reached
the log as `call dolt_pull('origin', 'main')`.

This does not prove that nothing can ever pull. Not covered: packs a user adds, hooks, what an AI
agent decides to run, a later scheduled firing of an order whose interval is longer than the idle
run, and branches of shipped scripts that these runs did not enter.

### 2. Does the fake token reach pushed history? (gc-managed city)

**Positive control for the search.** With no gc or bd involved, a diverged `dolt pull origin main`
wrote `Merge branch 'main' of git+http://x-access-token:<token>@127.0.0.1:8899/t1.git into main`.
In the city runs the same query went from 0 to 1, 2 and 3 as each merge was pushed.

| Route | Merge commit holds token | Reached a fresh clone of the remote |
|---|---|---|
| Ordinary operations (section 1) | no merge | no (0 local, 0 pushed) |
| `gc dolt pull` (server running), then `bd dolt push` | **yes** | **yes** |
| `gc dolt pull`, then `gc dolt sync`, no remote override | yes (local) | no: `skipped (no local remote; set GC_DOLT_REMOTE_HQ ...)` |
| the same, then `gc dolt sync` with `GC_DOLT_REMOTE_HQ=origin` | yes | **yes** |
| `gc dolt pull` once by hand, then **nothing**, supervisor started with `GC_DOLT_REMOTE_HQ=origin` and `GC_DOLT_PULL_ALLOW_REMOTE_HQ=1` | yes | **yes**: not pushed through minute 13, pushed at minute 14, by the controller's own `gc dolt sync` (the patrol) |
| `bd dolt pull`, then `bd dolt push`, bd 1.3.4 | **yes** | **yes** |
| the same, bd 1.3.0 | **yes** | **yes** |
| `gc dolt pull` that fast-forwards, then `bd dolt push` | no merge commit (merge count stayed 0, the second machine's commit arrived) | no |

Details, all measured:

- `gc dolt pull` refuses a remote that is not `file://` unless `GC_DOLT_PULL_ALLOW_REMOTE_<DB>=1`.
  The refusal **prints the full URL, token included**. Successful `gc dolt pull` and
  `gc dolt sync` lines print it too. `events.jsonl` held no copy of the token in the runs checked
  (section 2 routes and the proxied run).
- With the server stopped, `gc dolt pull` exits 78 (`cannot resolve runtime port`), also with
  `GC_DOLT_PORT` set in the caller's environment. Run directly with a dead port, the script's CLI
  branch skipped the database (`no remote`): it reads `.dolt/remotes.json`, and Dolt 2.3.5 keeps
  remotes in `repo_state.json`. So that branch never merged here.
- The upstream claim is confirmed for this remote type, and it is wider than "other tools": bd
  1.3.0 and 1.3.4's own server-mode pull leaks too. For a git remote bd 1.3.x runs the `dolt`
  CLI.

### 3. Direct and proxied cities (measured)

- **Proxied (default):** `gc dolt pull` and `gc dolt sync` printed
  `dolt lifecycle is owned by bd for proxied scopes; nothing to do`, exit 0. `bd dolt remote add`,
  `push` and `pull` each failed with `... is not supported in proxied-server mode`. So the chain
  could not be set up through bd. Adding a remote another way (raw SQL) was **not** tried, and the
  proxied observation in section 1 therefore ran without a remote.
- **Direct:** `gc dolt pull` and `gc dolt sync --dry-run` exited 78
  (`cannot resolve runtime port`). Setting up a diverged remote and pulling with `bd` was not run
  in this topology. Section 4 shows bd does configure a remote here.

### 4. A token in the code repository's git `origin` (measured, bd 1.3.4)

`gc rig add` on a git repository whose `origin` was
`http://x-access-token:<token>@127.0.0.1:8899/code.git`:

| City | Rig's `config.yaml` | Commits in the **code repository** whose `.beads/config.yaml` holds the token |
|---|---|---|
| gc-managed | `sync.remote: "git+http://x-access-token:<token>@..."`, and `bd dolt remote list` shows it | **1** (`bd init: initialize beads issue tracking`) |
| direct | the same `sync.remote` | **1** |
| proxied | no `remote:` line | 0 |
| any, `origin` without userinfo | clean URL (gc-managed, direct), none (proxied) | 0 |

No pull is involved. The user never types a Dolt URL, and an ordinary `git push` of that branch
would publish the commit (the push of the code branch itself was not run). The ignore rules for
`.beads/*` do not help in a rig: bd's own commit makes `config.yaml` a tracked file.

### 5. The alternative: a git credential helper (measured)

Same server, gc-managed city, remote `git+http://127.0.0.1:8899/hq.git`.

| | git `store` helper | custom `!` shell helper |
|---|---|---|
| `bd dolt push` with no helper yet | refused: `fatal: could not read Username ...: terminal prompts disabled` | the same |
| `bd dolt push`, merging `gc dolt pull`, merging `bd dolt pull`, `gc dolt sync` | all worked, server saw `auth=ok` | all worked, `auth=ok` |
| Fresh clone of the remote | 3 merge commits, each naming the plain URL; 0 token hits; 0 messages matching `%://%@%` | the same |
| City files holding the full token | none | none |
| Helper removed, `bd dolt push` | refused again | refused again |

Dolt's own error text for the refused push recommends `configure git credentials (credential
helper, token)`. `store` keeps the token in plain text in `~/.git-credentials`. Not tested:
`git+https` (TLS), OS keychains, Git Credential Manager, `gh auth git-credential`, SSH, DoltHub,
Dolt's remote API, cloud storage.

### 6. Cleaning up an affected city (measured, gc-managed city)

After one token-bearing merge had been pushed, with the `store` helper configured, then
`bd dolt remote remove origin` and `bd dolt remote add origin <plain URL>`:

- The next merge commit named the plain URL.
- The old token-bearing commit stayed, locally and in the pushed history.
- `bd sql "SELECT commit_hash, message FROM dolt_log WHERE message LIKE '%://%@%'"` found it
  before and after the switch.
- The full token stayed on disk in `.beads/config.yaml`, in a **commented-out** `# remote:` line
  (the live `sync.remote` held the plain URL), and in the old
  `.beads/dolt/hq/.dolt/git-remote-cache/<hash>/repo.git/config`. It was also in the Dolt log,
  which this sandbox ran at `debug`. In the reproduction runs, which keep gc's default log level,
  the log held none; `config.yaml`, `repo_state.json` and the git remote cache did.
- Removing those copies and rewriting pushed Dolt history were not tried.
- For a rig, `git log --all --oneline -G'://[^/"]*@' -- .beads/config.yaml` listed the leaking
  commit in the gc-managed and direct token rigs and nothing in the clean ones, without printing
  the URL.

### Reproduce

`repro.sh`, kept in [`repro.md`](artifacts/bh-kf8d3/repro.md), builds the gc-managed city and runs
sections 1 (a short form), 2 and the rig check from 4. The script text there is what was run in both
modes, also through the command below. It does not install the shims or raise the log level, and it
does not run the 17-minute idle test, the proxied or direct cities, or the cleanup steps.

It needs gc 1.5.1, bd 1.3.x, Dolt, git, Python 3 and jq. **Run it only in a sandbox with an empty
home, no real stores and loopback as the only network**; it refuses to start otherwise. With
`$BOX` a folder holding `repro/` (`repro.sh`, written out as `repro.md` shows, and
[`githttp.py`](artifacts/bh-kf8d3/githttp.py)), `home/`, `work/` and the gc binary in `dist/`, and
`$TOOLS` the `PATH` entries for bd, Dolt, git and jq:

```bash
for mode in token helper; do
  rm -rf "$BOX/home" && mkdir -p "$BOX/home"
  bwrap --unshare-all --die-with-parent --new-session --clearenv \
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
    --ro-bind /nix /nix --ro-bind /etc /etc --tmpfs /etc/ssh --tmpfs /etc/beadhive \
    --proc /proc --dev /dev --tmpfs /tmp --tmpfs /run \
    --bind "$BOX" /sandbox --bind "$BOX/home" "$HOME" \
    --setenv HOME "$HOME" --setenv GC_HOME "$HOME/.gc" --setenv XDG_RUNTIME_DIR /tmp \
    --setenv LANG C.UTF-8 --setenv TERM dumb --setenv USER sandbox \
    --setenv PATH "/sandbox/dist:$TOOLS:/usr/bin:/bin" \
    bash /sandbox/repro/repro.sh "$mode" "/sandbox/work/$mode"
done
```

(`--ro-bind /nix /nix` is for tools installed with Nix; gc also needs `tmux` and `lsof` on
`PATH`. Mask every folder under `/etc` that holds real configuration or keys; `/etc/beadhive` is
one on a bh host, and `bwrap` rejects that line where the folder does not exist.) gc insists that
`HOME` is the account's real path, which is why the empty folder is bound
over it.

Result of the script:

| | token | helper |
|---|---|---|
| After ordinary operations: pushed token commits | 0 | 0 |
| After `gc dolt pull` + `bd dolt push` | 1 | 0 |
| After `bd dolt pull` + `bd dolt push` | 2 | 0 |
| After `gc dolt pull` + `gc dolt sync` | 3 | 0 |
| Merge commits in the fresh clone | 3, naming the token URL | 3, naming the plain URL |
| Code-repo commits with the token after `gc rig add` | 1 | 0 |

## Verdict — **GO**

Warn users. The token reached pushed history through `gc dolt pull` and through bd 1.3.0 and
1.3.4's own pull, wherever those pulls can run here (a gc-managed city), and `gc rig add` committed
a git-origin token into the code repository on gc-managed and direct cities. No normal gc 1.5.1
operation was found to run `gc dolt pull` by itself, so a Dolt-history leak needs a pull by a
person or a script; publication can then be automatic. A fresh default (proxied) city exposed none
of these routes through `gc` or `bd` commands.

## Recommendation

- Ship the guidance now (done in this bead): no credential in any Dolt remote URL or in the git
  `origin` of a rig; a git credential helper for git-over-HTTP remotes; rotate first if a token was
  ever in a URL.
- Follow up in bh: the leak does not need Gas City (bd 1.3.x's own pull does it), so a general
  warning and a `bh doctor` check for credentials in a hive's remote URLs are worth considering.
- Re-test on bd 1.4 when bh moves to it, including its claim that its own server-mode pulls are
  fixed and `gc dolt pull` is not.

### Not verified

- A city created by an older gc and upgraded (the gc-managed city here was constructed).
- A proxied city with a remote added outside bd, and bd pull/push in a direct city.
- bd 1.4 in any form; Dolt versions other than 2.3.5; bd 1.3.0 for the rig-origin route.
- Every remote type except git over plain HTTP.
- What a compaction flatten and force-push does to a remote that already holds a token-bearing
  commit.
- Agent sessions: no AI model ran, so nothing an agent might type was observed.
- Whether gc, bd or Dolt logs at their default level hold the URL after a failed transfer. Only
  the files named above were searched.
- Other places a URL may travel (backups, `jsonl-export` output pushed elsewhere, telemetry).
