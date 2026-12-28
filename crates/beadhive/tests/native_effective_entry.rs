//! The native schema-2 effective-config entry reader against its oracle, the Python
//! payload (bh-rl4txx; Rust ADR Decision 9).
//!
//! A planted trusted `hq.route: api` host (and, for the SQL route, [`World::sql`]): a
//! temp `HOME` and `BH_HOME`, a host `config.yaml` with an `hq` section (outside the
//! strict native subset, R6), an HQ checkout directory (R4), a learned fleet authority
//! mode (R5), an owner-only restore floor and a complete setup cache. The helper
//! (`tests/fixtures/effective_entry_oracle.py`, this checkout's environment through
//! `uv run --locked --offline`, as `tests/native_config_parity.rs` runs its helper) runs
//! each `bh config get` case twice as fresh processes with the wall clock fixed: the
//! first reads a planted HQ snapshot and writes the real schema-2 entry, the second must
//! be served from it. Then the native decision, with the same clock and this checkout as
//! the payload, must be that served answer byte for byte (stdout, stderr with the
//! authority banner, exit status).
//!
//! The same helper pins the shared tables and digests: the selecting, exact-case and
//! refusing variable lists, the input names, the schema and directory, `env_sha256` under
//! several environments (set, set-but-empty, unset, non-ASCII), and `code`, the payload
//! identity the native walk recomputes.
//!
//! A verified hit waives where the config came from, never its shape (review of
//! bh-rl4txx): the merged payload must be a document the strict native subset admits with
//! its `hq` section set aside. One planted world per divergence the gate closes has
//! Python write and serve a real entry (`git_workspace.hive_match` of `triplet` and
//! `prefix`, a `kind: hq` hive, an integer wider than 64 bits), and every read port that
//! takes the payload on a hit (`config get`, `work brief`/`issue`/`list`/`ready --hive`,
//! `hive context`, `worktree path`) must delegate there. In the in-shape world `hive
//! context` and `worktree path` are held to Python's served bytes as `config get` is.
//!
//! The `hq` section is set aside from that gate, so a fleet string there reaches the
//! echo: `click.echo` strips `ESC [ [;?0-9]* <letter>` off a pipe and nothing else, and
//! so does the shim as it writes (bh-6f57nv). A fleet `hq.authority_anchor` holding an
//! escape (a CSI sequence; an OSC and CSI mix) or any other control character has `config
//! get` of it, with and without `--hive`, answer Python's bytes.
//!
//! Python's root callback prints the authority banner to stderr, flushed, before the
//! command body, so a reader of both streams at once (a terminal, `2>&1`, an agent's
//! capture) sees it first (review of bh-rl4txx, B4). The helper serves each case a third
//! time with stderr merged into stdout, and the native answer, in the order the shim
//! writes it, must be those bytes: `config get` (plain, `--hive`), `worktree path` and
//! `hive context`. The native side of that test runs in a child of this test binary
//! whose whole environment is the planted world's (a process it starts goes through the
//! world's own `PATH`), and every world's `PATH` starts at a planted `bd` and a planted
//! `git`. The same cases are served once more with stderr a pipe whose reader has gone
//! (review of bh-rl4txx, round 4): Python's banner `print` fails, click exits 1 and
//! stdout stays empty, and the native answer written as the shim writes it must too.
//!
//! A `bd` read is not free of effects (bd 1.3.4 may print a tip and record it shown), and
//! once the banner is out a native answer can no longer delegate, so on a hit every port
//! that reads `bd` delegates before any process starts (review of bh-rl4txx, rounds 5
//! and 6). The planted `bd` and `git` each append a line to a counter file in their
//! world, and the child counts each case's runs of both in the split, merged and
//! closed-stderr decisions: `work brief` (beads Python answers with stderr noise, a
//! failing `bd`, one a signal ends, an empty object, carriage returns and ANSI escapes,
//! and a title it prints through `str()`) and the forwards (`work issue`, `list`,
//! `ready`, with a `bd` writing to one stream, both or neither) delegate for one exact
//! reason having started neither, where Python starts `bd` once (none with stderr
//! closed, for brief). `hive context` starts `git` once per decision (the planted
//! counter's control): a read-only `rev-parse` the payload repeats when it is handed the
//! invocation.
//!
//! The audit (bh-6f57nv, `docs/NATIVE.md`) adds, on the same planted worlds:
//!
//! - every row of section 6 of `docs/spikes/bh-bevbqq-native-fleet-options.md`: Python
//!   writes one entry, and each row puts the world back, changes it (the clock, an input,
//!   the environment, the entry file, its fields, the payload) and asks both sides;
//!   native answers Python's served bytes or delegates for the row's reason, and the row
//!   records whether Python still hits;
//! - the per-op audit against a merged payload: an `hq` section holding every value shape
//!   (`config get` answers Python's bytes, split and merged, or delegates for a named
//!   reason), out-of-shape worlds for every op, and the ops that never read a payload;
//! - off a hit, every read written as Python writes it, split, merged, with either stream
//!   a closed pipe and with either on `/dev/full`: a `bd` forward in the order Python's
//!   buffers give it, a carriage return, a signal, the payload's refusals, `--version`'s
//!   unflushed `print`, and the residuals that still delegate after `bd` ran; the git
//!   tracing variables, which delegate before git; and a `git` that is on `PATH` but
//!   cannot be started, which the payload raises on;
//! - on a hit, `--version` the same way, and `/dev/full` after the banner, where the shim
//!   leaves out only the payload's timestamped `cli_command_error` event;
//! - the words of a failed write, held to the payload interpreter's `OSError` for every
//!   errno;
//! - the audit tables of `docs/NATIVE.md`, held to the tested rows.
//!
//! Nothing here reads the real home or the real cache: every path is under the temp
//! world, and the helper swaps its own environment for the planted one before it imports
//! the payload. Fail closed: no `uv`, or a helper that fails, fails. It does not run in a
//! `cargo package` tarball (no helper's environment there), which it says.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::BTreeSet;
use std::ffi::OsString;
use std::fs;
use std::io::Write as _;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::os::unix::process::ExitStatusExt as _;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::time::Duration;

use beadhive::native::config::{entry, subset, unpublished};
use beadhive::native::{
    closed_stderr_for_conformance, closed_stdout_for_conformance, decide_bounded_for_conformance,
    decide_for_conformance, decide_merged_for_conformance, partly_writable_for_conformance,
    raised_for_conformance, unwritable_for_conformance,
};
use serde_json::{json, Value};

/// The `bh bd` passthrough on the same planted worlds (bh-29ib4p).
#[cfg(target_os = "linux")]
#[path = "support/entry_passthrough.rs"]
mod passthrough;

const HELPER: &str = "crates/beadhive/tests/fixtures/effective_entry_oracle.py";

/// The planted clock: any fixed instant; both sides read it, nothing sleeps.
const NOW: f64 = 1_000_000.0;

/// `ENOSPC` (28 on Linux and macOS): what every write to `/dev/full` fails with.
const ENOSPC: i32 = 28;

/// `EFBIG` (27 on Linux and macOS): what a write past the file size limit fails with.
const EFBIG: i32 = 27;

const FLEET: &str = "\
schema_version: 1
hq:
  mode: dolt-server
work:
  max_commits: 3
  review_gate: human
managed_repos:
- provider: github
  org: planted
  repo: widgets
  prefix: wd
  kind: org-native
";

/// One command a world runs: its argv, and the working directory under the world's root
/// (`cwd` unless it says otherwise).
#[derive(Clone, Copy, Debug)]
struct Case {
    argv: &'static [&'static str],
    cwd: &'static str,
}

const fn case(argv: &'static [&'static str]) -> Case {
    Case { argv, cwd: "cwd" }
}

/// The planted `bd`: a fixed answer on stdout for `show`, `ready` and `list`, nothing on
/// stderr. Every planted `bd` starts by appending a line to the world's counter file
/// (`@COUNT@`, [`World::with_bd`] fills it in).
const FAKE_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
case " $* " in
*" show "*) printf '[{"id":"wd-1","title":"T","description":"D","acceptance_criteria":"A","status":"open","issue_type":"task"}]\n' ;;
*" ready "*) case " $* " in *" --json "*) printf '[]\n' ;; *) printf 'ready line\n' ;; esac ;;
*" list "*) printf 'list line\n' ;;
esac
exit 0
"#;

/// The registered hive's checkout under `GIT_WORKSPACE`, a git repository.
const REPO: &str = "ws/github/planted/widgets";

/// The counter file under a world's root: one line per run of its planted `bd`.
const BD_RUNS: &str = "bd-runs";

/// The counter file under a world's root: one line per run of its planted `git`.
const GIT_RUNS: &str = "git-runs";

/// The planted `git`: it appends a line to the world's counter file (`@COUNT@`), then
/// runs the system's git (`@GIT@`) with the same arguments.
const COUNTING_GIT: &str = "#!/bin/sh\necho \"$*\" >> '@COUNT@'\nexec '@GIT@' \"$@\"\n";

/// The system git the planted one runs: the first executable `git` on this process's
/// `PATH`.
fn system_git() -> PathBuf {
    let path = std::env::var_os("PATH").unwrap_or_default();
    std::env::split_paths(&path)
        .map(|dir| dir.join("git"))
        .find(|git| {
            fs::metadata(git)
                .is_ok_and(|meta| meta.is_file() && meta.permissions().mode() & 0o111 != 0)
        })
        .expect("no git on PATH for the planted git to run")
}

/// What the in-shape world serves: every case answers natively, byte for byte.
const CASES: [Case; 8] = [
    case(&["config", "get", "work.max_commits"]),
    case(&["config", "get", "work"]),
    case(&["config", "get", "hives.wd.repo"]),
    case(&["config", "get", "work.max_commits", "--hive", "wd"]),
    case(&["config", "get", "hq.route"]),
    case(&["worktree", "path", "--bead", "wd-1", "--hive", "wd"]),
    Case {
        argv: &["hive", "context"],
        cwd: REPO,
    },
    Case {
        argv: &["hive", "context", "--hook-json"],
        cwd: REPO,
    },
];

/// Every read port that takes the merged payload on a hit, as an out-of-shape world must
/// see each of them delegate.
const EVERY_READ_PORT: [Case; 10] = [
    case(&["config", "get", "hives.wd.repo"]),
    case(&["config", "get", "work.max_commits", "--hive", "wd"]),
    case(&["config", "get", "work"]),
    case(&["work", "brief", "wd-1", "--hive", "wd"]),
    case(&["work", "issue", "wd-1", "--hive", "wd"]),
    case(&["work", "list", "--hive", "wd"]),
    case(&["work", "ready", "--hive", "wd"]),
    case(&["worktree", "path", "--bead", "wd-1", "--hive", "wd"]),
    Case {
        argv: &["hive", "context"],
        cwd: REPO,
    },
    Case {
        argv: &["hive", "context", "--hook-json"],
        cwd: REPO,
    },
];

fn checkout_root() -> Option<PathBuf> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let manifest = fs::read_to_string(root.join("Cargo.toml")).ok()?;
    let is_workspace = manifest.contains("[workspace]") && manifest.contains("crates/beadhive");
    is_workspace.then(|| root.canonicalize().unwrap())
}

fn private(path: &Path, bytes: &[u8]) {
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(path)
        .unwrap();
    file.write_all(bytes).unwrap();
}

struct World {
    root: PathBuf,
}

impl Drop for World {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

impl World {
    /// A planted trusted `hq.route: api` host named `name`, its host `config.yaml`
    /// holding `host_extra` after the `hq` section.
    fn new(name: &str, host_extra: &str) -> Self {
        Self::with_bd(name, host_extra, FAKE_BD)
    }

    /// [`World::new`] with `bd` as the planted `bd` script.
    fn with_bd(name: &str, host_extra: &str, bd: &str) -> Self {
        let root = std::env::temp_dir()
            .join(format!(
                "bh-native-effective-entry-{name}-{}",
                std::process::id()
            ))
            .canonicalize_parent();
        let _ = fs::remove_dir_all(&root);
        for dir in [
            "home",
            "bh/state",
            "bh/hq",
            "cwd",
            REPO,
            "wts/github/planted/widgets/wd-1",
        ] {
            fs::create_dir_all(root.join(dir)).unwrap();
        }
        // The hive's checkout is a repository (`hive context` asks git for its top level);
        // git runs in the planted world only.
        let init = Command::new("git")
            .args(["-c", "init.defaultBranch=main", "init", "-q"])
            .arg(root.join(REPO))
            .env_clear()
            .env("HOME", root.join("home"))
            .env("PATH", "/usr/bin:/bin")
            .stdin(Stdio::null())
            .output()
            .unwrap_or_else(|err| panic!("cannot start git ({err})"));
        assert!(
            init.status.success(),
            "git init: {}",
            String::from_utf8_lossy(&init.stderr)
        );
        let floor = root.join("bh/state/api-floor.json");
        private(&floor, b"{\"head\": \"planted\"}");
        private(
            &root.join("bh/state/hq-fleet-authority-mode.json"),
            br#"{"config_head": "cccccccccccccccccccccccccccccccccccccccc", "learned_at": 0, "mode": "trusted", "via": "api"}"#,
        );
        fs::write(
            root.join("bh/config.yaml"),
            format!(
                "hq:\n  route: api\n  authority_mode: trusted\n  api:\n    url: https://hq.test\n    floor_path: {}\n{host_extra}",
                floor.display()
            ),
        )
        .unwrap();
        fs::write(root.join("bh/setup-state.json"), "{\"setup\": true}").unwrap();
        fs::set_permissions(root.join("bh"), fs::Permissions::from_mode(0o700)).unwrap();
        // The world's `bd` and `git` are planted ones, first on its PATH: nothing a world
        // runs (the oracle's processes, a native read in a planted child) reaches an
        // installed bd, and every git it starts is counted.
        fs::create_dir_all(root.join("bin")).unwrap();
        let count = root.join(BD_RUNS);
        fs::write(
            root.join("bin/bd"),
            bd.replace("@COUNT@", count.to_str().unwrap()),
        )
        .unwrap();
        fs::set_permissions(root.join("bin/bd"), fs::Permissions::from_mode(0o755)).unwrap();
        let git_count = root.join(GIT_RUNS);
        fs::write(
            root.join("bin/git"),
            COUNTING_GIT
                .replace("@COUNT@", git_count.to_str().unwrap())
                .replace("@GIT@", system_git().to_str().unwrap()),
        )
        .unwrap();
        fs::set_permissions(root.join("bin/git"), fs::Permissions::from_mode(0o755)).unwrap();
        Self { root }
    }

    fn env(&self) -> Vec<(String, String)> {
        vec![
            ("HOME".into(), self.text("home")),
            ("BH_HOME".into(), self.text("bh")),
            ("PATH".into(), format!("{}:/usr/bin:/bin", self.text("bin"))),
            ("LANG".into(), "C.UTF-8".into()),
            ("GIT_WORKSPACE".into(), self.text("ws")),
            ("BH_WORKTREES".into(), self.text("wts")),
        ]
    }

    fn text(&self, rel: &str) -> String {
        self.root.join(rel).to_str().unwrap().to_string()
    }
}

trait CanonicalParent {
    fn canonicalize_parent(self) -> PathBuf;
}

impl CanonicalParent for PathBuf {
    /// The path with its parent resolved: the entry records resolved paths, and a temp
    /// directory reached through a symlink would otherwise name the HOST file twice.
    fn canonicalize_parent(self) -> PathBuf {
        let name = self.file_name().unwrap().to_owned();
        self.parent().unwrap().canonicalize().unwrap().join(name)
    }
}

fn as_map(pairs: &[(String, String)]) -> Value {
    Value::Object(
        pairs
            .iter()
            .map(|(k, v)| (k.clone(), Value::String(v.clone())))
            .collect(),
    )
}

fn os_pairs(pairs: &[(String, String)]) -> Vec<(OsString, OsString)> {
    pairs.iter().map(|(k, v)| (k.into(), v.into())).collect()
}

fn strings(value: &Value) -> Vec<String> {
    value
        .as_array()
        .unwrap()
        .iter()
        .map(|v| v.as_str().unwrap().to_string())
        .collect()
}

/// `value[key]`, which the test requires to be there.
fn at<'a>(value: &'a Value, key: &str) -> &'a Value {
    value
        .get(key)
        .unwrap_or_else(|| panic!("the oracle's report has no {key}"))
}

/// The environments `env_sha256` is compared under: the world; every selecting name set
/// (one non-ASCII); an empty HOME and an empty `BH_CONFIG`; and nothing but HOME.
fn digest_envs(world: &World) -> Vec<Vec<(String, String)>> {
    let env = world.env();
    let mut every: Vec<(String, String)> = env.clone();
    for name in entry::SELECTING_ENV {
        if !every.iter().any(|(k, _)| k == name) {
            every.push(((*name).to_string(), format!("{name}-värde")));
        }
    }
    every.push(("UNRELATED".into(), "x".into()));
    let mut emptied: Vec<(String, String)> = env
        .iter()
        .map(|(k, v)| {
            (
                k.clone(),
                if k == "HOME" {
                    String::new()
                } else {
                    v.clone()
                },
            )
        })
        .collect();
    emptied.push(("BH_CONFIG".into(), String::new()));
    let only_home = vec![("HOME".to_string(), world.text("home"))];
    vec![env, every, emptied, only_home]
}

/// Runs the oracle helper in `world` with HQ serving `fleet`, each of `cases` written
/// then served; its report.
fn oracle(
    root: &Path,
    world: &World,
    fleet: &str,
    cases: &[Case],
    envs: &[Vec<(String, String)>],
) -> Value {
    oracle_asking(root, world, fleet, cases, envs, &Ask::default())
}

/// What an oracle run asks of the helper besides writing and serving each case.
#[derive(Clone, Debug, Default)]
struct Ask {
    /// Serve each case once more with stderr merged into stdout, and once more with
    /// stderr a closed pipe.
    streams: bool,
    /// Serve each case once more with stdout a closed pipe.
    closed_stdout: bool,
    /// Serve each case twice more, with stdout and then stderr on `/dev/full`.
    full: bool,
    /// When the helper writes the entry.
    writes: Writes,
    /// Whether a service process runs around each write.
    service: Service,
    /// Whether the helper keeps the entry files already there, instead of clearing them
    /// before it writes.
    keep: Keep,
    /// The runs' whole environment, instead of the world's.
    env: Option<Vec<(String, String)>>,
    /// The runs' clock, instead of [`NOW`].
    now: Option<f64>,
    /// The errnos whose `OSError` the helper words (its report's `raised`).
    errnos: Vec<i32>,
    /// Whether each case is served once more at a file size limit.
    limit: Limit,
}

/// Whether an oracle run serves each case once more with stdout a file that takes one
/// byte and then fails every write with `EFBIG` (its report's `efbig_stdout`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum Limit {
    #[default]
    None,
    OneByte,
}

/// Whether an oracle run runs a service process (not a `bh` command) before and after
/// each write (its report's `service_entries`).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum Service {
    #[default]
    None,
    AroundEachWrite,
}

/// Whether an oracle run starts from the entry files an earlier one left.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum Keep {
    #[default]
    Nothing,
    Entries,
}

/// When the helper writes the entry.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum Writes {
    /// Before each case.
    #[default]
    Each,
    /// For the first case only: every case is served from it.
    Once,
    /// Never: each case is served in the world as the test left it.
    Never,
}

/// [`oracle`] as `ask` says.
fn oracle_asking(
    root: &Path,
    world: &World,
    fleet: &str,
    cases: &[Case],
    envs: &[Vec<(String, String)>],
    ask: &Ask,
) -> Value {
    let runs: Vec<Value> = cases
        .iter()
        .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd)}))
        .collect();
    let env = ask.env.clone().unwrap_or_else(|| world.env());
    let spec = json!({
        "env": as_map(&env),
        "cwd": world.text("cwd"),
        "now": ask.now.unwrap_or(NOW),
        "fleet": fleet,
        "runs": runs,
        "digest_envs": envs.iter().map(|e| as_map(e)).collect::<Vec<_>>(),
        "merged": ask.streams,
        "closed_stderr": ask.streams,
        "closed_stdout": ask.closed_stdout,
        "full": ask.full,
        "service": ask.service == Service::AroundEachWrite,
        "keep_entries": ask.keep == Keep::Entries,
        "serve_only": ask.writes == Writes::Never,
        "write_once": ask.writes == Writes::Once,
        "bd_count": world.text(BD_RUNS),
        "errnos": ask.errnos,
        "efbig": (ask.limit == Limit::OneByte).then(|| world.text("efbig-stdout")),
    });
    let spec_path = world.root.join("spec.json");
    fs::write(&spec_path, serde_json::to_vec(&spec).unwrap()).unwrap();
    let out = Command::new("uv")
        .args(["run", "--locked", "--offline", "python"])
        .arg(root.join(HELPER))
        .arg(&spec_path)
        .current_dir(root)
        .stdin(Stdio::null())
        .output()
        .unwrap_or_else(|err| {
            panic!("cannot start uv ({err}): the oracle cannot run, which fails")
        });
    assert!(
        out.status.success(),
        "the oracle helper failed ({}): {}",
        out.status,
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).unwrap()
}

/// bh-hoxky7.4: a service process (a timer unit, the daemon, MCP) never writes the
/// command's entry, so whether that entry is absent, counted or expired, what the native
/// reader is left with is what the next command counted, and a service's own read alone
/// answers nothing.
#[test]
fn a_service_leaves_the_entry_for_the_next_command_to_count() {
    let Some(root) = checkout_root() else {
        skipped();
        return;
    };
    let world = World::new("service", "");
    let cases = CASES.get(..1).unwrap();
    let only = cases.first().unwrap();
    let first = |report: &Value, key: &str| at(report, key).as_array().unwrap().clone();
    let around = |report: &Value| {
        let runs = first(report, "service_entries");
        let pair = runs.first().unwrap().as_array().unwrap().clone();
        (pair.first().unwrap().clone(), pair.get(1).unwrap().clone())
    };
    let run = |keep: Keep, now: f64| {
        let ask = Ask {
            service: Service::AroundEachWrite,
            keep,
            now: Some(now),
            ..Ask::default()
        };
        oracle_asking(&root, &world, FLEET, cases, &[], &ask)
    };

    // Absent: the service writes no entry, the command counts one.
    let absent = run(Keep::Nothing, NOW);
    let (before, after) = around(&absent);
    assert_eq!(before, json!([]), "a service wrote an entry");
    assert_eq!(Some(&after), first(&absent, "entries").first());
    assert!(native(&world, &absent, only, NOW).is_ok());

    // Counted: neither process rewrites it.
    let counted = run(Keep::Entries, NOW + 1.0);
    let (before, after) = around(&counted);
    assert_eq!(before, after, "a service rewrote a counted entry");
    assert_eq!(before, *first(&absent, "entries").first().unwrap());
    assert!(native(&world, &counted, only, NOW + 1.0).is_ok());

    // Expired: the service leaves it expired, the command counts a fresh one.
    let later = NOW + 31.0;
    assert!(native(&world, &counted, only, later).is_err());
    let expired = run(Keep::Entries, later);
    let (before, after) = around(&expired);
    assert_eq!(
        before,
        *first(&absent, "entries").first().unwrap(),
        "a service rewrote an expired entry"
    );
    assert_ne!(before, after, "the command counted no fresh entry");
    assert!(native(&world, &expired, only, later).is_ok());

    // A service's own read is not one the native reader answers from.
    let directory = world.root.join("bh/state").join(entry::DIR);
    for item in fs::read_dir(&directory).unwrap() {
        let item = item.unwrap();
        let name = item.file_name().into_string().unwrap();
        if !name.starts_with("service-") && !name.starts_with("host-") {
            fs::remove_file(item.path()).unwrap();
        }
    }
    assert!(fs::read_dir(&directory).unwrap().any(|item| item
        .unwrap()
        .file_name()
        .to_string_lossy()
        .starts_with("service-")));
    assert!(native(&world, &expired, only, later).is_err());
}

/// The shared tables and digests: both sides name the same variables and inputs, and hash
/// the environment and the payload alike.
fn tables_and_digests_agree(report: &Value, envs: &[Vec<(String, String)>]) {
    let names = at(report, "names");
    assert_eq!(strings(at(names, "selecting")), entry::SELECTING_ENV);
    assert_eq!(strings(at(names, "exact_case")), entry::EXACT_CASE_ENV);
    assert_eq!(strings(at(names, "refusing")), entry::REFUSING_ENV);
    assert_eq!(strings(at(names, "inputs")), entry::INPUTS);
    assert_eq!(at(names, "schema"), &json!(entry::SCHEMA));
    assert_eq!(at(names, "dir"), &json!(entry::DIR));
    let digests = at(report, "digests").as_array().unwrap();
    assert_eq!(digests.len(), envs.len());
    for (python, vars) in digests.iter().zip(envs) {
        assert_eq!(
            python.as_str().unwrap(),
            entry::env_digest_of(&os_pairs(vars)),
            "env_sha256 under {vars:?}"
        );
    }
    let (package, purelib) = payload(report);
    assert_eq!(
        entry::code_identity(&package, &purelib).unwrap(),
        at(report, "code").as_str().unwrap(),
        "the payload's code identity"
    );
}

/// The payload the helper ran: its package directory and purelib.
fn payload(report: &Value) -> (PathBuf, PathBuf) {
    let dir = |key: &str| PathBuf::from(at(report, key).as_str().unwrap());
    (dir("package"), dir("purelib"))
}

/// Python wrote one answerable entry, the same for every case of `cases`.
fn python_wrote_an_answerable_entry(report: &Value, env: &[(String, String)], cases: &[Case]) {
    let entries = at(report, "entries").as_array().unwrap();
    assert_eq!(entries.len(), cases.len());
    let first = entries
        .first()
        .unwrap()
        .as_array()
        .unwrap()
        .first()
        .unwrap();
    for (case, written) in cases.iter().zip(entries) {
        assert_eq!(
            written.as_array().unwrap(),
            std::slice::from_ref(first),
            "{case:?}"
        );
    }
    for (field, want) in [
        ("schema", json!(2)),
        ("route", json!("api")),
        ("nudges", json!(0)),
        ("stale", json!(false)),
        ("editable", json!(false)),
        ("code", at(report, "code").clone()),
        ("env_sha256", json!(entry::env_digest_of(&os_pairs(env)))),
    ] {
        assert_eq!(at(first, field), &want, "the entry's {field}");
    }
}

/// The native decision for `case` in `world` with the clock at `now` and the payload the
/// oracle ran: `Ok((stdout, stderr, code))` or the delegation reason.
fn native(
    world: &World,
    report: &Value,
    case: &Case,
    now: f64,
) -> Result<(Vec<u8>, Vec<u8>, u8), &'static str> {
    let (package, purelib) = payload(report);
    let args: Vec<OsString> = case.argv.iter().map(OsString::from).collect();
    let cwd = world.root.join(case.cwd);
    decide_for_conformance(&args, os_pairs(&world.env()), &cwd, now, &package, &purelib)
}

/// Python's served answers in `report`: each the same as its live (writing) run.
fn served(report: &Value, cases: &[Case]) -> Vec<Value> {
    let served = at(report, "served").as_array().unwrap();
    let writer = at(report, "writer").as_array().unwrap();
    assert_eq!(served.len(), cases.len());
    for ((case, python), wrote) in cases.iter().zip(served).zip(writer) {
        assert_eq!(
            python, wrote,
            "{case:?}: Python served what it printed live"
        );
    }
    served.clone()
}

fn skipped() {
    eprintln!(
        "SKIPPED: {} is not in a repository checkout (a cargo package tarball has no \
         payload environment); the effective-entry oracle runs from the workspace only",
        env!("CARGO_MANIFEST_DIR")
    );
}

impl World {
    /// [`World::new`] made an SQL-route host: its host `config.yaml` and a restore floor
    /// naming the revision the planted snapshot reads.
    fn sql(name: &str) -> Self {
        let world = Self::new(name, "");
        let floor = world.root.join("bh/state/sql-floor.json");
        private(
            &floor,
            format!(
                "{{\"backend\": \"api:planted\", \"generation\": \"planted\", \
                 \"head\": \"{}\", \"sequence\": 1}}",
                "a".repeat(40)
            )
            .as_bytes(),
        );
        fs::write(
            world.root.join("bh/config.yaml"),
            format!(
                "hq:\n  route: sql\n  authority_mode: trusted\n  sql:\n    \
                 enabled: true\n    floor_path: {}\n    backend_identity: planted\n    \
                 generation: planted\n    initial_revision: {}\n    reader:\n      \
                 host: hq.test\n      database: hq\n      user: reader\n      \
                 tls_mode: disabled\n      credential:\n        config_path: {}\n        \
                 profile: planted\n        key: PLANTED\n",
                floor.display(),
                "a".repeat(32),
                world.text("bh/planted-fnox.toml")
            ),
        )
        .unwrap();
        world
    }
}

/// The SQL route (bh-9g9b47): Python writes and serves the entry on a planted SQL host,
/// and `config get` and `worktree path` answer its bytes natively.
#[test]
fn a_verified_sql_route_entry_answers_what_python_serves_from_it() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::sql("sql-hit");
    let report = oracle(&root, &world, FLEET, &CASES, &[]);
    let written = at(&report, "entries")
        .as_array()
        .unwrap()
        .first()
        .and_then(|e| e.as_array()?.first())
        .unwrap();
    assert_eq!(at(written, "route"), &json!("sql"));
    for (case, python) in CASES.iter().zip(served(&report, &CASES)) {
        assert_eq!(at(&python, "code"), &json!(0), "{case:?}: {python}");
        let (stdout, stderr, code) = native(&world, &report, case, NOW)
            .unwrap_or_else(|reason| panic!("{case:?} delegated: {reason}"));
        assert_eq!(
            (
                String::from_utf8(stdout).unwrap(),
                String::from_utf8(stderr).unwrap(),
                json!(code),
            ),
            (
                at(&python, "stdout").as_str().unwrap().to_string(),
                at(&python, "stderr").as_str().unwrap().to_string(),
                at(&python, "code").clone(),
            ),
            "{case:?}"
        );
    }
}

#[test]
fn a_verified_entry_answers_what_python_serves_from_it_and_both_sides_agree_on_its_digests() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("hit", "");
    let env = world.env();
    let envs = digest_envs(&world);
    let report = oracle(&root, &world, FLEET, &CASES, &envs);
    tables_and_digests_agree(&report, &envs);
    python_wrote_an_answerable_entry(&report, &env, &CASES);
    for (case, python) in CASES.iter().zip(served(&report, &CASES)) {
        assert_eq!(at(&python, "code"), &json!(0), "{case:?}: {python}");
        let (stdout, stderr, code) = native(&world, &report, case, NOW)
            .unwrap_or_else(|reason| panic!("{case:?} delegated: {reason}"));
        assert_eq!(
            (
                String::from_utf8(stdout).unwrap(),
                String::from_utf8(stderr).unwrap(),
                i64::from(code)
            ),
            (
                at(&python, "stdout").as_str().unwrap().to_string(),
                at(&python, "stderr").as_str().unwrap().to_string(),
                at(&python, "code").as_i64().unwrap()
            ),
            "{case:?}"
        );
    }
    // A variable the ports are indifferent to (bh-7l8l28) still hits, with the same bytes.
    let (package, purelib) = payload(&report);
    let mut cached = env.clone();
    cached.push(("BH_DURABLE_CACHE_DIR".into(), world.text("planted-cache")));
    for (case, python) in CASES.iter().zip(served(&report, &CASES)) {
        let args: Vec<OsString> = case.argv.iter().map(OsString::from).collect();
        let cwd = world.root.join(case.cwd);
        let (stdout, _, _) =
            decide_for_conformance(&args, os_pairs(&cached), &cwd, NOW, &package, &purelib)
                .unwrap_or_else(|reason| panic!("{case:?} delegated: {reason}"));
        assert_eq!(
            String::from_utf8(stdout).unwrap(),
            at(&python, "stdout").as_str().unwrap(),
            "{case:?}"
        );
    }
    // The hive context names the hive: the answer is not Python's silent exit.
    let python = served(&report, &CASES);
    let context = at(python.get(6).unwrap(), "stdout")
        .as_str()
        .unwrap()
        .to_string();
    assert!(context.contains("This hive: prefix `wd`"), "{context}");
    // The entry's window ends, as Python's does: the native side delegates then.
    let first = CASES.first().unwrap();
    assert_eq!(
        native(&world, &report, first, NOW + 30.0),
        Err("outside the entry's validity window")
    );
}

/// An out-of-shape world: Python writes an answerable entry and serves `cases` from it
/// (each `(argv, Python's exit code)`), and every read port delegates for `reason`.
fn every_read_port_delegates(
    name: &str,
    host_extra: &str,
    fleet: &str,
    cases: &[(Case, i64)],
    reason: &str,
) {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new(name, host_extra);
    let argv: Vec<Case> = cases.iter().map(|(c, _)| *c).collect();
    let report = oracle(&root, &world, fleet, &argv, &[]);
    python_wrote_an_answerable_entry(&report, &world.env(), &argv);
    for ((case, code), python) in cases.iter().zip(served(&report, &argv)) {
        assert_eq!(
            at(&python, "code"),
            &json!(code),
            "{name} {case:?}: {python}"
        );
    }
    for case in &EVERY_READ_PORT {
        assert_eq!(
            native(&world, &report, case, NOW),
            Err(reason),
            "{name} {case:?}"
        );
    }
    // The ops that never read the merged payload do what they do on every HQ host.
    for (case, verdict) in &HOST_ONLY_OPS {
        let got = native(&world, &report, case, NOW);
        match verdict {
            // The passthrough reads the entry, so a payload no reader can parse stops
            // it where it stops the ports, before it looks at its switch.
            Verdict::Delegates(_)
                if reason == entry::WIDE_INTEGER && case.argv.first() == Some(&"bd") =>
            {
                assert_eq!(got, Err(reason), "{name} {case:?}");
            }
            Verdict::Delegates(why) => assert_eq!(got, Err(*why), "{name} {case:?}"),
            Verdict::Answers => assert!(got.is_ok(), "{name} {case:?}: {got:?}"),
        }
    }
    assert_eq!(
        native(&world, &report, &case(&["work", "show", "wd-1"]), NOW),
        Err("not native-owned"),
        "{name}"
    );
}

/// `git_workspace.hive_match: triplet`: Python resolves a hive by `provider/org/repo`
/// alone, so `hives.wd.repo` is its refusal where the flexible match would answer.
#[test]
fn a_hive_match_of_triplet_delegates_every_read_port() {
    every_read_port_delegates(
        "triplet",
        "git_workspace:\n  hive_match: triplet\n",
        FLEET,
        &[
            (case(&["config", "get", "hives.wd.repo"]), 1),
            (
                case(&["config", "get", "hives.github/planted/widgets.repo"]),
                0,
            ),
        ],
        subset::PAYLOAD_OUTSIDE,
    );
}

/// `git_workspace.hive_match: prefix`: Python resolves a hive by its prefix alone, so a
/// triplet or a repo name is its refusal.
#[test]
fn a_hive_match_of_prefix_delegates_every_read_port() {
    every_read_port_delegates(
        "prefix",
        "git_workspace:\n  hive_match: prefix\n",
        FLEET,
        &[
            (case(&["config", "get", "hives.widgets.repo"]), 1),
            (case(&["config", "get", "hives.wd.repo"]), 0),
        ],
        subset::PAYLOAD_OUTSIDE,
    );
}

/// [`factory_shaped`]: everything down to the first hive's `prefix`.
const FACTORY_TOP: &str = "\
schema_version: 1
hq:
  mode: dolt-server
delimiter: ':'
dimensions:
  planted:
    values: [a, b]
dolt:
  backend: none
exclude:
  repos: [github/planted/none]
orgs:
  planted:
    policy: personal
plugins:
  repowise:
    enabled: false
release:
  fix_churn_budget: 4
intake:
  external:
    enabled: false
worktrees:
  max_live: 9
  bead_branch: 'x/{nope}'
hive:
  sync:
    single_pusher: true
work:
  max_commits: 3
  dispatch:
    max_concurrency: 3
  enforce_signing: false
  identity:
    mode: agent
  routing:
    policy: strict
  validation: loose
  validation_broker:
    engine: slots
  validation_slots: 2
  validation_trust:
    planted:
      type: gh-actions
managed_repos:
- provider: github
  org: planted
  repo: widgets
  prefix: wd
";

/// [`factory_shaped`]: the audited keys of the first hive's entry.
const FACTORY_HIVE: &str = "\
\x20 worktree_init:
  - run: dummy
  observaloop:
    enabled: false
  orca:
    enabled: false
  stores:
    internal:
      prefix: wd
  frame_policy:
    config_revision: planted
    evict_after_s: 30
  dolt_remote:
    url: file:///planted
  hive:
    sync:
      single_pusher: true
  work:
    attest:
      drift_check: dummy
    demo_cmd: dummy
    dispatch:
      max_depth: 1
    gate:
      model: legacy
    state_push: background
    validate:
      submit: dummy
    validation: loose
    validation_broker:
      engine: slots
    validation_bypass: false
    validation_remote:
      enabled: false
    validation_routing:
      enabled: false
";

/// [`factory_shaped`]: the fork and the Factory HQ entry.
const FACTORY_OTHERS: &str = "\
- provider: github
  org: planted
  repo: forked
  prefix: fk
  kind: fork
  upstream: planted/upstream
- provider: local
  org: factory
  repo: hq
  prefix: hq
  kind: hq
";

/// A fleet of the factory's shape (bh-col6v0): every audited section and key the
/// factory's merged config holds, with dummy values, a fork and the Factory HQ entry.
/// `widgets` is the hive's lines after its `prefix`.
fn factory_shaped(widgets: &str) -> String {
    format!("{FACTORY_TOP}{widgets}{FACTORY_HIVE}{FACTORY_OTHERS}")
}

const FACTORY_READS: [Case; 18] = [
    case(&["config", "get", "hives.fk.kind"]),
    case(&["config", "get", "intake"]),
    case(&["config", "get", "host"]),
    case(&["config", "get", "hive.sync"]),
    case(&["config", "get", "delimiter"]),
    case(&["config", "get", "dimensions"]),
    case(&["config", "get", "dolt"]),
    case(&["config", "get", "exclude"]),
    case(&["config", "get", "orgs"]),
    case(&["config", "get", "plugins"]),
    case(&["config", "get", "release"]),
    case(&["config", "get", "worktrees"]),
    case(&["config", "get", "work"]),
    case(&["config", "get", "hives.wd.work"]),
    case(&["config", "get", "hives.hq.repo"]),
    case(&["worktree", "path", "--bead", "wd-1", "--hive", "wd"]),
    Case {
        argv: &["hive", "context"],
        cwd: REPO,
    },
    Case {
        argv: &["hive", "context", "--hook-json"],
        cwd: REPO,
    },
];

/// The fork's checkout, the Factory HQ's triplet under the workspace, and `hq_dir()`.
const FORKED_REPO: &str = "ws/github/planted/forked";
const HQ_TRIPLET: &str = "ws/local/factory/hq";
const HQ_DIR: &str = "bh/hq";

/// The lookups made from the Factory HQ's checkouts, which name no hive: they answer.
const HQ_READS: [Case; 2] = [
    Case {
        argv: &["hive", "context"],
        cwd: HQ_TRIPLET,
    },
    Case {
        argv: &["hive", "context"],
        cwd: HQ_DIR,
    },
];

/// The lookups about the fork hive, from its checkout or by name: handed to Python.
const FORK_READS: [Case; 3] = [
    Case {
        argv: &["hive", "context"],
        cwd: FORKED_REPO,
    },
    Case {
        argv: &["worktree", "path", "--bead", "fk-1"],
        cwd: FORKED_REPO,
    },
    case(&["worktree", "path", "--bead", "fk-1", "--hive", "fk"]),
];

/// The audited sections answer as Python does, the footprint included: the entry's own
/// `furnish`, else what its kind implies. The work ports still leave the Factory HQ
/// hive's directory to Python.
#[test]
fn a_factory_shaped_config_answers_as_python() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    for (name, widgets, footprint) in [
        ("shape-own", "  kind: org-native\n  furnish: none\n", "none"),
        ("shape-external", "  kind: external\n", "none"),
        ("shape-blank", "  kind: ''\n", "full"),
        ("shape-full", "  kind: external\n  furnish: full\n", "full"),
    ] {
        let world = World::new(
            name,
            "host:\n  frame_id: planted\n  instance_ref: planted\n",
        );
        for checkout in [FORKED_REPO, HQ_TRIPLET, HQ_DIR] {
            fs::create_dir_all(world.root.join(checkout)).unwrap();
            git_init(&world, checkout);
        }
        fs::create_dir_all(world.root.join("wts/github/planted/forked/fk-1")).unwrap();
        let ask = Ask {
            writes: Writes::Once,
            ..Ask::default()
        };
        let fleet = factory_shaped(widgets);
        let cases: Vec<Case> = FACTORY_READS
            .iter()
            .chain(&HQ_READS)
            .chain(&FORK_READS)
            .copied()
            .collect();
        let report = oracle_asking(&root, &world, &fleet, &cases, &[], &ask);
        python_wrote_an_answerable_entry(&report, &world.env(), &cases);
        let served = at(&report, "served").as_array().unwrap();
        assert_eq!(served.len(), cases.len());
        let answered = cases.len() - FORK_READS.len();
        for (at_case, (case, python)) in cases.iter().zip(served).enumerate() {
            assert_eq!(at(python, "code"), &json!(0), "{name} {case:?}: {python}");
            if at_case < answered {
                answers_as_python(&world, &report, case, python);
            } else {
                assert_eq!(
                    native(&world, &report, case, NOW),
                    Err(UNREAD_KIND),
                    "{name} {case:?}"
                );
            }
        }
        let printed = |cwd: &str| {
            let at_context = cases
                .iter()
                .position(|c| c.argv == ["hive", "context"] && c.cwd == cwd)
                .unwrap();
            at(served.get(at_context).unwrap(), "stdout")
                .as_str()
                .unwrap()
                .to_string()
        };
        for (cwd, expected) in [
            (REPO, footprint),
            (FORKED_REPO, "none"),
            (HQ_TRIPLET, "full"),
        ] {
            let context = printed(cwd);
            assert!(
                context.ends_with(&format!("footprint `{expected}`.\n")),
                "{name} {cwd}: {context}"
            );
        }
        assert_eq!(
            native(
                &world,
                &report,
                &Case {
                    argv: &["worktree", "path", "--bead", "hq-1"],
                    cwd: HQ_TRIPLET,
                },
                NOW
            ),
            Err("the Factory HQ hive (its directory is not under the workspace)"),
            "{name}"
        );
        assert_eq!(
            native(
                &world,
                &report,
                &case(&["worktree", "path", "--bead", "hq-1", "--hive", "hq"]),
                NOW
            ),
            Err("the Factory HQ hive (its directory is not under the workspace)"),
            "{name}"
        );
    }
}

/// One section nobody audited is enough, at the top or in a hive: every read port
/// delegates.
#[test]
fn an_unaudited_section_delegates_every_read_port() {
    for (name, fleet) in [
        ("doctor", format!("{FLEET}doctor: {{}}\n")),
        ("hivesection", format!("{FLEET}  harness: claude\n")),
    ] {
        every_read_port_delegates(
            name,
            "",
            &fleet,
            &[(case(&["config", "get", "work.max_commits"]), 0)],
            subset::PAYLOAD_OUTSIDE,
        );
    }
}

/// A hive name outside the subset's characters (a space, a letter outside ASCII), a
/// validation command holding a tab, and a float where the subset reads an integer: each
/// is a value Python accepts and a port's shape does not.
#[test]
fn a_payload_value_outside_its_shape_delegates_every_read_port() {
    for (name, fleet) in [
        (
            "oddname",
            format!(
                "{FLEET}- provider: github\n  org: planted\n  repo: w\u{ef}dgets two\n  prefix: w2\n"
            ),
        ),
        (
            "tabcmd",
            FLEET.replace("  review_gate: human\n", "  review_gate: human\n  validate_cmd: \"a\\tb\"\n"),
        ),
        ("nullkind", FLEET.replace("  kind: org-native\n", "  kind: null\n")),
    ] {
        every_read_port_delegates(
            name,
            "",
            &fleet,
            &[(case(&["config", "get", "work.max_commits"]), 0)],
            subset::PAYLOAD_OUTSIDE,
        );
    }
}

/// An integer wider than 64 bits: `serde_json` would read it as a float, and a container
/// holding it would print `1.8446744073709552e+19` where Python prints the integer.
#[test]
fn a_payload_integer_wider_than_64_bits_delegates_every_read_port() {
    let fleet = FLEET.replace("max_commits: 3", "max_commits: 18446744073709551616");
    every_read_port_delegates(
        "wide",
        "",
        &fleet,
        &[(case(&["config", "get", "work"]), 0)],
        entry::WIDE_INTEGER,
    );
}

/// The `hq` cases an escape world runs: the string itself, as a hive sees it, and the
/// section that holds it (`json.dumps` escapes ESC there).
const ANCHOR_CASES: [Case; 3] = [
    case(&["config", "get", "hq.authority_anchor"]),
    case(&["config", "get", "hq.authority_anchor", "--hive", "wd"]),
    case(&["config", "get", "hq"]),
];

/// The native answer to `case` is Python's served `python`, byte for byte.
fn answers_as_python(world: &World, report: &Value, case: &Case, python: &Value) {
    let (stdout, stderr, code) = native(world, report, case, NOW)
        .unwrap_or_else(|reason| panic!("{case:?} delegated: {reason}"));
    assert_eq!(
        (
            String::from_utf8(stdout).unwrap(),
            String::from_utf8(stderr).unwrap(),
            i64::from(code)
        ),
        (
            at(python, "stdout").as_str().unwrap().to_string(),
            at(python, "stderr").as_str().unwrap().to_string(),
            at(python, "code").as_i64().unwrap()
        ),
        "{case:?}"
    );
}

/// A world whose fleet sets `hq.authority_anchor` to the YAML double-quoted `anchor`
/// (the `hq` section is exempt from the payload gate, so a fleet string reaches the
/// echo): Python serves `printed` for the string, plain and with `--hive`, and so does
/// the native answer, written to a pipe as the shim writes it (`click.echo`'s strip of a
/// CSI sequence off a terminal included). The whole section answers too.
fn an_hq_string_prints_as_click_echo_does(name: &str, anchor: &str, printed: &str) {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new(name, "");
    let fleet = FLEET.replace(
        "  mode: dolt-server\n",
        &format!("  mode: dolt-server\n  authority_anchor: \"{anchor}\"\n"),
    );
    let report = oracle(&root, &world, &fleet, &ANCHOR_CASES, &[]);
    python_wrote_an_answerable_entry(&report, &world.env(), &ANCHOR_CASES);
    let python = served(&report, &ANCHOR_CASES);
    for (case, python) in ANCHOR_CASES.iter().zip(&python).take(2) {
        assert_eq!(at(python, "code"), &json!(0), "{name} {case:?}: {python}");
        assert_eq!(
            at(python, "stdout"),
            &json!(format!("{printed}\n")),
            "{name} {case:?}"
        );
        answers_as_python(&world, &report, case, python);
    }
    let hive = at(python.get(1).unwrap(), "stderr").as_str().unwrap();
    assert!(hive.ends_with("layer: config\n"), "{name}: {hive}");
    answers_as_python(
        &world,
        &report,
        ANCHOR_CASES.last().unwrap(),
        python.last().unwrap(),
    );
}

/// An escape and a CSI sequence after it (review of bh-rl4txx, B3): Python strips the
/// sequence off a pipe, so `a\e[b` prints `a`, and so does the shim (bh-6f57nv).
#[test]
fn an_hq_string_holding_a_csi_sequence_answers_it_stripped() {
    an_hq_string_prints_as_click_echo_does("esc-csi", "a\\e[b", "a");
}

/// Plain text with a CSI reset, an OSC 8 hyperlink and private-mode CSIs: click strips
/// only `ESC [ [;?0-9]* <letter>`, so the OSC sequence and its string terminator (lone
/// escapes) survive, on both sides.
#[test]
fn an_hq_string_mixing_osc_and_csi_sequences_answers_only_the_csi_stripped() {
    an_hq_string_prints_as_click_echo_does(
        "esc-osc",
        "plain\\e[0m \\e]8;;x\\e\\\\link\\e[2K\\e[?25l",
        "plain \u{1b}]8;;x\u{1b}\\link",
    );
}

/// Every other control character goes through click untouched off a terminal (CR, NUL,
/// BEL, TAB, DEL, C1 NEL): the native side prints the same bytes.
#[test]
fn an_hq_string_holding_other_control_characters_answers() {
    an_hq_string_prints_as_click_echo_does(
        "ctl",
        "a\\rb\\0c\\a\\x7f\\td\\x85e",
        "a\rb\0c\u{7}\u{7f}\td\u{85}e",
    );
}

/// What the merged-stream world runs: `config get` (plain, `--hive`, a hive's field),
/// `worktree path` and `hive context` (plain and `--hook-json`), each answered from the
/// entry with the authority banner first.
const MERGED_CASES: [Case; 7] = [
    case(&["config", "get", "work.max_commits"]),
    case(&["config", "get", "hq.route"]),
    case(&["config", "get", "work.max_commits", "--hive", "wd"]),
    case(&["config", "get", "hives.wd.repo"]),
    case(&["worktree", "path", "--bead", "wd-1", "--hive", "wd"]),
    Case {
        argv: &["hive", "context"],
        cwd: REPO,
    },
    Case {
        argv: &["hive", "context", "--hook-json"],
        cwd: REPO,
    },
];

/// The variable that makes [`merged_stream_child`] run (holding its job file's path).
const CHILD_JOB: &str = "NATIVE_EFFECTIVE_ENTRY_MERGED_JOB";

/// The native answers to `cases` in `world`, decided in a child process of this test
/// binary whose whole environment is the world's: `bd` and `git` start through the
/// process's own `PATH` (and with its `HOME`), so only a planted process keeps them on
/// the world's planted ones. Each is `{"stdout", "stderr", "merged", "code",
/// "closed_stdout", "closed_code", "closed_out_stderr", "closed_out_code", "bd_runs",
/// "git_runs"}` (`closed_*` written with stderr a closed pipe, `closed_out_*` with stdout
/// one) or `{"delegated": reason, "bd_runs", "git_runs"}`, `bd_runs` (`git_runs`) holding
/// how many times each of the four decisions (split, merged, stderr closed, stdout
/// closed) started the planted `bd` (`git`).
fn native_in_a_planted_child(world: &World, report: &Value, cases: &[Case]) -> Vec<Value> {
    let runs: Vec<Value> = cases
        .iter()
        .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd)}))
        .collect();
    native_runs_in_a_planted_child(world, report, &runs)
}

/// [`native_in_a_planted_child`] for `runs`, each `{"argv", "cwd"}` and optionally its
/// own decision environment (`"env"`, pairs), clock (`"now"`) or payload (`"package"`,
/// `"purelib"`). A process a decision starts still runs in the world's environment.
fn native_runs_in_a_planted_child(world: &World, report: &Value, runs: &[Value]) -> Vec<Value> {
    native_runs_in_a_child(world, report, runs, &world.env(), false)
}

/// [`native_runs_in_a_planted_child`] in a child whose whole environment is `env`. With
/// `full`, each native answer also has `"full_out"` and `"full_err"`: written with stdout
/// (then stderr) failing every write with `ENOSPC`, as on `/dev/full`, each `{"other":
/// the other stream's bytes, "code"}`, or `{"unwritten": true}` for an answer left
/// unwritten having written nothing (those decisions are not counted in `bd_runs`).
fn native_runs_in_a_child(
    world: &World,
    report: &Value,
    runs: &[Value],
    env: &[(String, String)],
    full: bool,
) -> Vec<Value> {
    native_runs_in_a_child_with(world, report, runs, env, full, false)
}

/// [`native_runs_in_a_child`]; with `partly`, each native answer also has
/// `"partly_out"`: written with a stdout that takes one byte and then fails every write
/// with `EFBIG`, `{"stdout": the byte it took, "stderr", "code"}` (`code` null for an
/// answer left unwritten).
fn native_runs_in_a_child_with(
    world: &World,
    report: &Value,
    runs: &[Value],
    env: &[(String, String)],
    full: bool,
    partly: bool,
) -> Vec<Value> {
    let (package, purelib) = payload(report);
    let job = world.root.join("merged-job.json");
    let out = world.root.join("merged-out.json");
    let spec = json!({
        "env": world.env(),
        "package": package,
        "purelib": purelib,
        "runs": runs,
        "out": out,
        "count": world.text(BD_RUNS),
        "git_count": world.text(GIT_RUNS),
        "full": full,
        "partly": partly,
    });
    fs::write(&job, serde_json::to_vec(&spec).unwrap()).unwrap();
    let done = Command::new(std::env::current_exe().unwrap())
        .args(["--exact", "merged_stream_child", "--test-threads=1"])
        .env_clear()
        .envs(env.iter().cloned())
        .env(CHILD_JOB, &job)
        .current_dir(world.root.join("cwd"))
        .stdin(Stdio::null())
        .output()
        .unwrap();
    assert!(
        done.status.success(),
        "the planted child failed ({}): {}{}",
        done.status,
        String::from_utf8_lossy(&done.stdout),
        String::from_utf8_lossy(&done.stderr)
    );
    serde_json::from_slice::<Vec<Value>>(&fs::read(&out).unwrap()).unwrap()
}

/// The child half of [`native_in_a_planted_child`]: a no-op unless [`CHILD_JOB`] names a
/// job, so it passes untouched in an ordinary run.
#[test]
fn merged_stream_child() {
    let Some(job) = std::env::var_os(CHILD_JOB) else {
        return;
    };
    let spec: Value = serde_json::from_slice(&fs::read(job).unwrap()).unwrap();
    let vars: Vec<(String, String)> = serde_json::from_value(at(&spec, "env").clone()).unwrap();
    let dir = |key: &str| PathBuf::from(at(&spec, key).as_str().unwrap());
    let (package, purelib) = (dir("package"), dir("purelib"));
    let (count, git_count) = (dir("count"), dir("git_count"));
    let lines = |file: &Path| fs::read_to_string(file).map_or(0, |text| text.lines().count());
    let runs_of = || (lines(&count), lines(&git_count));
    let mut answers = Vec::new();
    for run in at(&spec, "runs").as_array().unwrap() {
        let args: Vec<OsString> = strings(at(run, "argv"))
            .into_iter()
            .map(OsString::from)
            .collect();
        let cwd = PathBuf::from(at(run, "cwd").as_str().unwrap());
        let vars: Vec<(String, String)> = run.get("env").map_or_else(
            || vars.clone(),
            |env| serde_json::from_value(env.clone()).unwrap(),
        );
        let now = run.get("now").and_then(Value::as_f64).unwrap_or(NOW);
        let path_of = |key: &str, or: &Path| {
            run.get(key)
                .and_then(Value::as_str)
                .map_or_else(|| or.to_path_buf(), PathBuf::from)
        };
        let (package, purelib) = (path_of("package", &package), path_of("purelib", &purelib));
        let mut counts = vec![runs_of()];
        let split = decide_for_conformance(&args, os_pairs(&vars), &cwd, now, &package, &purelib);
        counts.push(runs_of());
        let merged =
            decide_merged_for_conformance(&args, os_pairs(&vars), &cwd, now, &package, &purelib);
        counts.push(runs_of());
        let closed =
            closed_stderr_for_conformance(&args, os_pairs(&vars), &cwd, now, &package, &purelib);
        counts.push(runs_of());
        let closed_out =
            closed_stdout_for_conformance(&args, os_pairs(&vars), &cwd, now, &package, &purelib);
        counts.push(runs_of());
        let deltas = |pick: fn(&(usize, usize)) -> usize| {
            json!(counts
                .windows(2)
                .map(|w| match w {
                    [before, after] => pick(after) - pick(before),
                    _ => 0,
                })
                .collect::<Vec<_>>())
        };
        let (bd_runs, git_runs) = (deltas(|c| c.0), deltas(|c| c.1));
        let mut answer = match (split, merged, closed, closed_out) {
            (
                Ok((stdout, stderr, code)),
                Ok((merged, again)),
                Ok((closed, closed_code)),
                Ok((closed_err, closed_out_code)),
            ) => {
                assert_eq!(code, again, "{args:?}");
                let text = |bytes: Vec<u8>| String::from_utf8(bytes).unwrap();
                json!({
                    "stdout": text(stdout),
                    "stderr": text(stderr),
                    "merged": text(merged),
                    "code": code,
                    "closed_stdout": text(closed),
                    "closed_code": closed_code,
                    "closed_out_stderr": text(closed_err),
                    "closed_out_code": closed_out_code,
                })
            }
            (Err(reason), Err(again), Err(closed), Err(closed_out)) => {
                assert_eq!(
                    (reason, reason, reason),
                    (again, closed, closed_out),
                    "{args:?}"
                );
                json!({"delegated": reason})
            }
            (split, merged, closed, closed_out) => {
                panic!("{args:?}: {split:?} then {merged:?} then {closed:?} then {closed_out:?}")
            }
        };
        let fields = answer.as_object_mut().unwrap();
        fields.insert("bd_runs".into(), bd_runs);
        fields.insert("git_runs".into(), git_runs);
        if !fields.contains_key("delegated") {
            let decision = (args.as_slice(), vars.as_slice(), cwd.as_path(), now);
            fields.extend(failing_writes(&spec, decision, (&package, &purelib)));
        }
        answers.push(answer);
    }
    fs::write(
        dir("out"),
        serde_json::to_vec(&Value::Array(answers)).unwrap(),
    )
    .unwrap();
}

/// The native answer to `decision` (`args`, `vars`, `cwd`, `now`) with the payload at
/// `payload`, written to failing streams as the child's job asks: `"full_out"` and
/// `"full_err"` ([`on_dev_full`]) when it is `full`, and `"partly_out"`
/// ([`on_a_size_limit`]) when it is `partly`.
fn failing_writes(
    spec: &Value,
    decision: (&[OsString], &[(String, String)], &Path, f64),
    payload: (&Path, &Path),
) -> Vec<(String, Value)> {
    let mut fields = Vec::new();
    if spec.get("full") == Some(&json!(true)) {
        for (key, stdout_fails) in [("full_out", true), ("full_err", false)] {
            fields.push((key.into(), on_dev_full(decision, payload, stdout_fails)));
        }
    }
    if spec.get("partly") == Some(&json!(true)) {
        fields.push(("partly_out".into(), on_a_size_limit(decision, payload)));
    }
    fields
}

/// The native answer to `decision` with the payload at `payload`, written with a stdout
/// that takes one byte and then fails every write with `EFBIG`: `{"stdout": the byte it
/// took, "stderr", "code"}`, `code` null for an answer left unwritten.
fn on_a_size_limit(
    (args, vars, cwd, now): (&[OsString], &[(String, String)], &Path, f64),
    (package, purelib): (&Path, &Path),
) -> Value {
    let vars = os_pairs(vars);
    let (stdout, stderr, code) =
        partly_writable_for_conformance(args, vars, cwd, now, package, purelib, 1, EFBIG)
            .unwrap_or_else(|reason| panic!("{args:?}: the decision changed to {reason}"));
    let text = |bytes: &[u8]| String::from_utf8_lossy(bytes).into_owned();
    json!({"stdout": text(&stdout), "stderr": text(&stderr), "code": code})
}

/// The native answer to `decision` (`args`, `vars`, `cwd`, `now`) with the payload at
/// `payload`, written with stdout (`stdout_fails`) or stderr failing every write with
/// `ENOSPC`: `{"other": the other stream's bytes, "code"}`, or `{"unwritten": true}` for
/// an answer left unwritten having written nothing.
fn on_dev_full(
    (args, vars, cwd, now): (&[OsString], &[(String, String)], &Path, f64),
    (package, purelib): (&Path, &Path),
    stdout_fails: bool,
) -> Value {
    let written = unwritable_for_conformance(
        args,
        os_pairs(vars),
        cwd,
        now,
        package,
        purelib,
        stdout_fails,
        ENOSPC,
    );
    match written {
        Ok((other, Some(code))) => {
            json!({"other": String::from_utf8(other).unwrap(), "code": code})
        }
        Ok((other, None)) => {
            assert!(other.is_empty(), "{args:?}: unwritten after {other:?}");
            json!({"unwritten": true})
        }
        Err(reason) => panic!("{args:?}: the decision changed to {reason}"),
    }
}

/// Python prints the authority banner to stderr, flushed, before the command runs: with
/// stderr merged into stdout (a terminal, `2>&1`, an agent's capture) the banner comes
/// first. The native answer is held to Python's merged bytes as well as to each stream
/// (review of bh-rl4txx, B4), for `config get` (plain, `--hive`), `worktree path` and
/// `hive context`. None of them starts `bd`; `hive context` starts the planted `git`
/// once per decision, the counter's control for the reads that must start none.
#[test]
fn a_verified_entry_writes_the_banner_before_the_answer_as_python_does() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("merged", "");
    let ask = Ask {
        streams: true,
        full: true,
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, FLEET, &MERGED_CASES, &[], &ask);
    python_wrote_an_answerable_entry(&report, &world.env(), &MERGED_CASES);
    let python = served(&report, &MERGED_CASES);
    let merged = at(&report, "merged").as_array().unwrap();
    assert_eq!(merged.len(), MERGED_CASES.len());
    // The banner alone: what `config get` of a plain key prints on stderr.
    let banner = at(python.first().unwrap(), "stderr").as_str().unwrap();
    assert!(!banner.is_empty(), "no authority banner to order");
    let runs: Vec<Value> = MERGED_CASES
        .iter()
        .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd)}))
        .collect();
    let native = native_runs_in_a_child(&world, &report, &runs, &world.env(), true);
    for ((case, python), (both, ours)) in MERGED_CASES
        .iter()
        .zip(&python)
        .zip(merged.iter().zip(&native))
    {
        let (stdout, stderr) = (
            at(python, "stdout").as_str().unwrap(),
            at(python, "stderr").as_str().unwrap(),
        );
        let both_text = at(both, "merged").as_str().unwrap();
        assert_eq!(at(python, "code"), &json!(0), "{case:?}: {python}");
        assert_eq!(at(both, "code"), &json!(0), "{case:?}: {both}");
        assert!(!stdout.is_empty(), "{case:?}: no answer to order");
        assert!(stderr.starts_with(banner), "{case:?}: {stderr:?}");
        // Python: the banner, then the answer; stdout then stderr after it would have been
        // a different order, so this case tells the two apart.
        assert!(both_text.starts_with(banner), "{case:?}: {both_text:?}");
        assert_ne!(both_text, format!("{stdout}{stderr}"), "{case:?}");
        assert!(
            ours.get("delegated").is_none(),
            "{case:?} delegated: {ours}"
        );
        assert_eq!(
            (
                at(ours, "stdout"),
                at(ours, "stderr"),
                at(ours, "code").as_i64()
            ),
            (
                at(python, "stdout"),
                at(python, "stderr"),
                at(python, "code").as_i64()
            ),
            "{case:?}: each stream"
        );
        assert_eq!(at(ours, "merged"), at(both, "merged"), "{case:?}: merged");
        let git = i32::from(case.argv.first() == Some(&"hive"));
        assert_eq!(
            (at(ours, "bd_runs"), at(ours, "git_runs")),
            (&json!([0, 0, 0, 0]), &json!([git, git, git, git])),
            "{case:?}: processes started"
        );
    }
    stderr_closed_as_python(&report, &MERGED_CASES, &native);
    full_device_after_the_banner(&report, &MERGED_CASES, &native);
}

/// The one line Python writes that the shim leaves out: the boundary handler's
/// `cli_command_error` event (it carries a timestamp).
const COMMAND_ERROR_EVENT: &str = "\"event\": \"cli_command_error\"";

/// With stdout on `/dev/full` after the banner, Python's echo raises `OSError` (`ENOSPC`)
/// past click to its boundary handler: the `cli_command_error` event, `✗ OSError: [Errno
/// 28] No space left on device`, then at exit the interpreter's words for stdout and
/// status 120. The native answer writes all of it but the event line (review of
/// bh-6f57nv, B3: an unresolved divergence, `docs/NATIVE.md` residuals). With stderr on
/// `/dev/full` the banner itself fails, before any byte: native leaves the answer
/// unwritten, for the payload to write.
fn full_device_after_the_banner(report: &Value, cases: &[Case], native: &[Value]) {
    let full_stdout = at(report, "full_stdout").as_array().unwrap();
    assert_eq!(full_stdout.len(), cases.len());
    for ((case, python), ours) in cases.iter().zip(full_stdout).zip(native) {
        let stderr = at(python, "stderr").as_str().unwrap();
        let (events, rest): (Vec<&str>, Vec<&str>) = stderr
            .split_inclusive('\n')
            .partition(|line| line.contains(COMMAND_ERROR_EVENT));
        assert_eq!(events.len(), 1, "{case:?}: Python {stderr:?}");
        assert!(
            stderr.contains("\u{2717} OSError: [Errno 28] No space left on device\n"),
            "{case:?}: Python {stderr:?}"
        );
        assert_eq!(at(python, "code"), &json!(120), "{case:?}");
        let full = at(ours, "full_out");
        assert_eq!(
            (full.get("other"), full.get("code")),
            (Some(&json!(rest.concat())), Some(&json!(120))),
            "{case:?}: stdout on /dev/full"
        );
        assert_eq!(
            at(ours, "full_err"),
            &json!({"unwritten": true}),
            "{case:?}: stderr on /dev/full"
        );
    }
}

/// `bh --version` on a host with a verified entry: Python prints it without a flush
/// before any command tree, so there is no banner, and a stdout that cannot be written
/// fails at exit, 120 in the interpreter's words for the real error (review of
/// bh-6f57nv, B1). The native answer is Python's, split, merged, with either stream a
/// closed pipe and with either on `/dev/full`.
#[test]
fn version_is_written_as_python_prints_it_on_a_hit() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("version-hit", "");
    // The first case writes the entry and shows the world is a hit (its banner).
    let cases = [
        *MERGED_CASES.first().unwrap(),
        Case {
            argv: &["--version"],
            cwd: "cwd",
        },
    ];
    let ask = Ask {
        streams: true,
        closed_stdout: true,
        full: true,
        writes: Writes::Once,
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, FLEET, &cases, &[], &ask);
    let cell = |key: &str, n: usize| at(&report, key).as_array().unwrap().get(n).unwrap().clone();
    assert_ne!(at(&cell("served", 0), "stderr"), &json!(""), "not a hit");
    let runs: Vec<Value> = cases
        .iter()
        .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd)}))
        .collect();
    let native = native_runs_in_a_child(&world, &report, &runs, &world.env(), true);
    let ours = native.get(1).unwrap();
    let python = |key: &str| cell(key, 1);
    assert_eq!(
        (
            at(&python("served"), "stderr"),
            at(&python("served"), "code")
        ),
        (&json!(""), &json!(0))
    );
    let closed_out = python("closed_stdout");
    assert_eq!(at(&closed_out, "code"), &json!(120));
    assert!(at(&closed_out, "stderr")
        .as_str()
        .unwrap()
        .ends_with("\nBrokenPipeError: [Errno 32] Broken pipe\n"));
    let full_out = python("full_stdout");
    assert_eq!(at(&full_out, "code"), &json!(120));
    assert!(at(&full_out, "stderr")
        .as_str()
        .unwrap()
        .ends_with("\nOSError: [Errno 28] No space left on device\n"));
    // Each native field (a path into the answer) against Python's column and field.
    let columns: [(&[&str], &str, &str); 12] = [
        (&["stdout"], "served", "stdout"),
        (&["stderr"], "served", "stderr"),
        (&["code"], "served", "code"),
        (&["merged"], "merged", "merged"),
        (&["closed_stdout"], "closed_stderr", "stdout"),
        (&["closed_code"], "closed_stderr", "code"),
        (&["closed_out_stderr"], "closed_stdout", "stderr"),
        (&["closed_out_code"], "closed_stdout", "code"),
        (&["full_out", "other"], "full_stdout", "stderr"),
        (&["full_out", "code"], "full_stdout", "code"),
        (&["full_err", "other"], "full_stderr", "stdout"),
        (&["full_err", "code"], "full_stderr", "code"),
    ];
    for (path, column, key) in columns {
        let native = path.iter().fold(ours, |value, step| at(value, step));
        assert_eq!(native, at(&python(column), key), "{path:?}: native {ours}");
    }
}

/// With stderr a closed pipe Python's banner `print` fails before the verb runs: click
/// exits 1 and stdout stays empty. Each native answer of `native` (to `cases`), written
/// as the shim writes it, must do the same.
fn stderr_closed_as_python(report: &Value, cases: &[Case], native: &[Value]) {
    let closed = at(report, "closed_stderr").as_array().unwrap();
    assert_eq!(closed.len(), cases.len());
    for ((case, python), ours) in cases.iter().zip(closed).zip(native) {
        assert_eq!(
            python,
            &json!({"stdout": "", "code": 1}),
            "{case:?}: Python with stderr closed"
        );
        if ours.get("delegated").is_some() {
            continue;
        }
        assert_eq!(
            (at(ours, "closed_stdout"), at(ours, "closed_code")),
            (at(python, "stdout"), at(python, "code")),
            "{case:?}: stderr closed"
        );
    }
}

/// The planted `bd` of the forwards world: `show` and `list` print a line with a warning
/// on stderr (`show`'s without its newline); `ready` prints the truncation notice (on
/// stdout, or on stderr under `--json`, as bd does) and `ready -n 5` a line only; `list
/// --status closed` prints on stderr only, without a newline, and `list --status open`
/// prints nothing.
const FORWARDS_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
case " $* " in
*" show wd-9 "*) printf 'Error: no issue found matching "wd-9"\n' >&2; exit 1 ;;
*" show "*) printf 'wd-1 T\n'; printf 'bd-warn: show' >&2 ;;
*" list"*" --status closed "*) printf 'bd-warn: none' >&2 ;;
*" list"*" --status "*) ;;
*" list "*) printf 'list line\n'; printf 'bd-warn: list\n' >&2 ;;
*" ready"*" --json "*) printf '[]\n'; printf 'Showing 2 of 5 ready issues\n' >&2 ;;
*" ready"*" -n "*) printf 'ready line\n' ;;
*" ready --assignee nobody "*) ;;
*" ready "*) printf 'a\nShowing 2 of 5 ready issues\n' ;;
esac
exit 0
"#;

/// The forwards world's reads, with Python's exit status and whether Python prints
/// anything on stdout, and on stderr after the banner: bd's output (with the `work
/// ready` hint) on both streams, on one, or on neither.
const FORWARDS: [(Case, i64, [bool; 2]); 17] = [
    (
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
        0,
        [true, true],
    ),
    (
        case(&["work", "issue", "wd-1", "--hive", "wd", "--json"]),
        0,
        [true, true],
    ),
    (case(&["work", "list", "--hive", "wd"]), 0, [true, true]),
    (
        case(&["work", "list", "--hive", "wd", "--json"]),
        0,
        [true, true],
    ),
    (
        case(&["work", "issue", "wd-9", "--hive", "wd"]),
        1,
        [false, true],
    ),
    (
        case(&["work", "list", "--hive", "wd", "--status", "closed"]),
        0,
        [false, true],
    ),
    (
        case(&["work", "list", "--hive", "wd", "--status", "open"]),
        0,
        [false, false],
    ),
    (case(&["work", "ready", "--hive", "wd"]), 0, [true, true]),
    (
        case(&["work", "ready", "--hive", "wd", "-n", "5"]),
        0,
        [true, false],
    ),
    (
        case(&[
            "work", "ready", "--hive", "wd", "--json", "--sort", "priority",
        ]),
        3,
        [true, true],
    ),
    // No release strategy: `--gated` is bd's own answer, as is a capped `--json`.
    (
        case(&["work", "ready", "--hive", "wd", "--gated"]),
        0,
        [true, true],
    ),
    (
        case(&["work", "ready", "--hive", "wd", "--json", "-n", "5"]),
        0,
        [true, true],
    ),
    // A narrowing flag widens to `-n 0`.
    (
        case(&["work", "ready", "--hive", "wd", "--label", "x"]),
        0,
        [true, false],
    ),
    (
        case(&["work", "ready", "--hive", "wd", "--sort", "priority"]),
        0,
        [true, true],
    ),
    // The hive of the working directory, and no hive at all.
    (
        Case {
            argv: &["work", "ready"],
            cwd: REPO,
        },
        0,
        [true, true],
    ),
    (case(&["work", "ready"]), 0, [true, true]),
    (
        case(&[
            "work",
            "ready",
            "--hive",
            "wd",
            "--assignee",
            "nobody",
            "-n",
            "5",
        ]),
        0,
        [true, false],
    ),
];

/// Why `work ready` hands a `--json` or `--gated` read to a config with a strategy.
const ORDERED: &str = "a release.strategy that orders this read (--json or --gated)";

/// `work ready` on a hit, with and without `release.strategy`: what stays the payload's,
/// decided before `bd` runs, and what answers as Python does.
#[test]
fn work_ready_on_a_hit_delegates_what_python_orders_or_writes() {
    const CLAIM: &str = "--claim or --strategy (the writer fence judges it)";
    const API: &str = "an unbounded --json read (the work.ready.list API route)";
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let unset: [(Case, Verdict); 10] = [
        (case(&["work", "ready", "--hive", "wd"]), Verdict::Answers),
        (
            case(&["work", "ready", "--hive", "wd", "--claim"]),
            Verdict::Delegates(CLAIM),
        ),
        (
            case(&["work", "ready", "--hive", "wd", "--strategy", "ours"]),
            Verdict::Delegates(CLAIM),
        ),
        // The `=` form and a flag taken as another flag's value are judged too.
        (
            case(&["work", "ready", "--hive", "wd", "--claim=true"]),
            Verdict::Delegates(CLAIM),
        ),
        (
            case(&["work", "ready", "--hive", "wd", "--claim=false"]),
            Verdict::Delegates(CLAIM),
        ),
        (
            case(&["work", "ready", "--hive", "wd", "--strategy=ours"]),
            Verdict::Delegates(CLAIM),
        ),
        (
            case(&["work", "ready", "--hive", "wd", "-t", "--claim"]),
            Verdict::Delegates(CLAIM),
        ),
        (
            case(&["work", "ready", "--hive", "wd", "--json", "-n", "0"]),
            Verdict::Delegates(API),
        ),
        (
            case(&["work", "ready", "--hive", "wd", "--json", "--type", "task"]),
            Verdict::Delegates(API),
        ),
        (
            case(&["work", "ready", "--hive", "nope"]),
            Verdict::Delegates("a --hive that resolves to no hive or to several"),
        ),
    ];
    let set: [(Case, Verdict); 4] = [
        (case(&["work", "ready", "--hive", "wd"]), Verdict::Answers),
        (
            case(&["work", "ready", "--hive", "wd", "-n", "5"]),
            Verdict::Answers,
        ),
        (
            case(&[
                "work", "ready", "--hive", "wd", "--json", "--sort", "priority",
            ]),
            Verdict::Delegates(ORDERED),
        ),
        (
            case(&["work", "ready", "--hive", "wd", "--gated"]),
            Verdict::Delegates(ORDERED),
        ),
    ];
    let ordered = format!("{FLEET}release:\n  strategy: stable-versioning\n");
    for (name, fleet, expected) in [
        ("ready-unset", FLEET, &unset[..]),
        ("ready-ordered", ordered.as_str(), &set[..]),
    ] {
        let world = World::with_bd(name, "", FORWARDS_BD);
        let cases: Vec<Case> = expected.iter().map(|(c, _)| *c).collect();
        let ask = Ask {
            streams: true,
            writes: Writes::Once,
            ..Ask::default()
        };
        let report = oracle_asking(&root, &world, fleet, &cases, &[], &ask);
        python_wrote_an_answerable_entry(&report, &world.env(), &cases);
        let python = at(&report, "served").as_array().unwrap().clone();
        let native = native_in_a_planted_child(&world, &report, &cases);
        for (((case, verdict), ours), theirs) in expected.iter().zip(&native).zip(&python) {
            match verdict {
                Verdict::Delegates(reason) => assert_eq!(
                    ours.get("delegated"),
                    Some(&json!(reason)),
                    "{name} {case:?}: {ours}"
                ),
                Verdict::Answers => {
                    for key in ["stdout", "stderr", "code"] {
                        assert_eq!(at(ours, key), at(theirs, key), "{name} {case:?} {key}");
                    }
                }
            }
        }
    }
}

/// How many times each case's runs of `kind` started the planted `bd`, as the oracle
/// counted them.
fn python_runs(report: &Value, kind: &str) -> Vec<i64> {
    at(at(report, "bd_runs"), kind)
        .as_array()
        .unwrap()
        .iter()
        .map(|n| n.as_i64().unwrap())
        .collect()
}

/// On a hit, native against Python for each of `cases`: the same bytes and status, split,
/// merged and with stdout closed, after one `bd` on each side. With stderr closed both
/// exit 1 with nothing on stdout; native has run `bd` once, Python never (accepted,
/// `docs/NATIVE.md`).
fn lookups_answer_as_python(world: &World, cases: &[Case]) -> Vec<Value> {
    let Some(root) = checkout_root() else {
        skipped();
        return Vec::new();
    };
    let ask = Ask {
        streams: true,
        closed_stdout: true,
        full: true,
        env: Some(world.env()),
        ..Ask::default()
    };
    let report = oracle_asking(&root, world, FLEET, cases, &[], &ask);
    python_wrote_an_answerable_entry(&report, &world.env(), cases);
    let python = served(&report, cases);
    let runs: Vec<Value> = cases
        .iter()
        .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd)}))
        .collect();
    let native = native_runs_in_a_child(world, &report, &runs, &world.env(), true);
    let list = |key: &str| at(&report, key).as_array().unwrap().clone();
    let full_err = list("full_stderr");
    let (merged, no_err, no_out) = (list("merged"), list("closed_stderr"), list("closed_stdout"));
    let python_bd = python_runs(&report, "served");
    let no_err_runs = python_runs(&report, "closed_stderr");
    for (i, (case, ours)) in cases.iter().zip(&native).enumerate() {
        assert!(ours.get("delegated").is_none(), "{case:?}: {ours}");
        let theirs = python.get(i).unwrap();
        for key in ["stdout", "stderr", "code"] {
            assert_eq!(at(ours, key), at(theirs, key), "{case:?} {key}");
        }
        assert_eq!(
            at(ours, "merged"),
            at(merged.get(i).unwrap(), "merged"),
            "{case:?}"
        );
        assert_eq!(
            (at(ours, "closed_out_stderr"), at(ours, "closed_out_code")),
            (
                at(no_out.get(i).unwrap(), "stderr"),
                at(no_out.get(i).unwrap(), "code")
            ),
            "{case:?}: stdout closed"
        );
        assert_eq!(
            (at(ours, "closed_stdout"), at(ours, "closed_code")),
            (
                at(no_err.get(i).unwrap(), "stdout"),
                at(no_err.get(i).unwrap(), "code")
            ),
            "{case:?}: stderr closed"
        );
        // stderr on a full device: native can write no byte of the banner, so it hands
        // the command to the payload, which ends with 120.
        assert_eq!(
            (at(ours, "full_err"), at(full_err.get(i).unwrap(), "code")),
            (&json!({"unwritten": true}), &json!(120)),
            "{case:?}: stderr full"
        );
        assert_eq!(
            (python_bd.get(i), no_err_runs.get(i)),
            (Some(&1), Some(&0)),
            "{case:?}: Python's bd"
        );
        assert_eq!(
            at(ours, "bd_runs"),
            &json!([1, 1, 1, 1]),
            "{case:?}: native's bd"
        );
    }
    native
}

/// `work issue` and `work list` on a hit (bh-unho8s): bd's output forwarded after the
/// banner, in Python's order on every stream.
#[test]
fn a_bd_forward_on_a_hit_answers_as_python() {
    let world = World::with_bd("forwards", "", FORWARDS_BD);
    let cases: Vec<Case> = FORWARDS.iter().map(|(c, _, _)| *c).collect();
    lookups_answer_as_python(&world, &cases);
}

/// The planted `bd` of the brief world, by bead: `wd-1` answers with a warning on
/// stderr; `wd-2` fails; a signal ends `wd-3`'s; `wd-4` answers with carriage returns and
/// ANSI escapes (CSI sequences and an OSC one); `wd-5` is an empty object; `wd-6` has a
/// title that is not a string.
const BRIEF_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
case " $* " in
*" show wd-1 --json "*) printf '[{"id":"wd-1","title":"T","description":"D","acceptance_criteria":"A","status":"open","issue_type":"task"}]\n'; printf 'bd-warn: json' >&2 ;;
*" show wd-2 --json "*) printf 'Error: no issue found matching "wd-2"\n' >&2; exit 1 ;;
*" show wd-3 --json "*) kill -9 $$ ;;
*" show wd-4 --json "*) printf '[\r\n{"id":"wd-4","title":"T\\u001b[1mB\\u001b[0m","description":"x\\u001b[2Ky\\u001b]8;;z"}\r\n]\r\n' ;;
*" show wd-5 --json "*) printf '{}\n' ;;
*" show wd-6 --json "*) printf '[{"id":"wd-6","title":7}]\n' ;;
esac
exit 0
"#;

/// The brief world's cases, with Python's exit status: each prints after the banner,
/// and one (`wd-6`) prints a title through `str()`.
const BRIEFS: [(Case, i64); 6] = [
    (case(&["work", "brief", "wd-1", "--hive", "wd"]), 0),
    (case(&["work", "brief", "wd-2", "--hive", "wd"]), 1),
    (case(&["work", "brief", "wd-3", "--hive", "wd"]), 1),
    (case(&["work", "brief", "wd-4", "--hive", "wd"]), 0),
    (case(&["work", "brief", "wd-5", "--hive", "wd"]), 1),
    (case(&["work", "brief", "wd-6", "--hive", "wd"]), 0),
];

/// `work brief` on a hit: the banner, then what Python makes of its one `bd` read: a
/// brief, `no such bead` for a `bd` that failed, was killed or printed an empty object,
/// and `str()` of a title that is not a string.
#[test]
fn work_brief_on_a_hit_answers_as_python() {
    let world = World::with_bd("brief", "", BRIEF_BD);
    let cases: Vec<Case> = BRIEFS.iter().map(|(c, _)| *c).collect();
    let native = lookups_answer_as_python(&world, &cases);
    for ((case, code), ours) in BRIEFS.iter().zip(&native) {
        assert_eq!(at(ours, "code"), &json!(code), "{case:?}: {ours}");
    }
}

/// The reads that delegate after `bd` ran (the study's section 6): native has written
/// nothing by then, so Python prints the banner once and runs `bd` a second time.
const LATE_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
case " $* " in
*" show wd-7 --json "*) printf '[{"id":"wd-7","title":["a"]}]\n' ;;
*" show wd-8 --json "*) printf '[{"id":"wd-8","title":NaN}]\n' ;;
*" show "*) printf '\377\n' ;;
esac
exit 0
"#;

#[test]
fn a_read_native_cannot_print_delegates_after_bd_with_nothing_written() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::with_bd("late", "", LATE_BD);
    let cases = [
        case(&["work", "brief", "wd-7", "--hive", "wd"]),
        case(&["work", "brief", "wd-8", "--hive", "wd"]),
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
    ];
    let report = oracle_asking(
        &root,
        &world,
        FLEET,
        cases.get(..1).unwrap(),
        &[],
        &Ask::default(),
    );
    let native = native_in_a_planted_child(&world, &report, &cases);
    for (case, ours) in cases.iter().zip(&native) {
        let reason = at(ours, "delegated").as_str().unwrap();
        assert!(!reason.is_empty(), "{case:?}");
        assert_eq!(
            at(ours, "bd_runs"),
            &json!([1, 1, 1, 1]),
            "{case:?}: {ours}"
        );
    }
}

/// The answer holds to the last instant of the entry's window and no further, and nothing
/// depends on how long the window is: the native read asks the clock it is given.
#[test]
fn a_lookup_answers_to_the_end_of_the_entry_window() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("edge", "");
    let cases = [
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
        case(&["work", "brief", "wd-1", "--hive", "wd"]),
        case(&["work", "list", "--hive", "wd"]),
    ];
    let report = oracle(&root, &world, FLEET, &cases, &[]);
    // In a child holding the world's PATH: a native answer here starts bd.
    let runs: Vec<Value> = cases
        .iter()
        .flat_map(|c| {
            [NOW + 29.999, NOW + 30.0]
                .map(|now| json!({"argv": c.argv, "cwd": world.text(c.cwd), "now": now}))
        })
        .collect();
    let native = native_runs_in_a_planted_child(&world, &report, &runs);
    for (run, ours) in runs.iter().zip(&native) {
        if at(run, "now") == &json!(NOW + 30.0) {
            assert_eq!(
                at(ours, "delegated"),
                "outside the entry's validity window",
                "{run}"
            );
        } else {
            assert!(ours.get("delegated").is_none(), "{run}: {ours}");
        }
    }
}

/// The planted `bd` that says which `GIT_WORKSPACE` it was given.
const ROOT_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
printf 'root=%s push=%s editor=%s\n' "${GIT_WORKSPACE-unset}" "${BD_DOLT_AUTO_PUSH-unset}" "${GIT_EDITOR-unset}"
"#;

/// An agent shell names neither root: the workspace is `~/workspace` when it holds
/// clones, the worktree root comes from the temp directory and its file system, `bd` is
/// handed the derived `GIT_WORKSPACE`, and `GIT_EDITOR` changes nothing.
#[test]
fn a_shell_without_the_roots_answers_as_python() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::with_bd("bare", "", ROOT_BD);
    std::os::unix::fs::symlink(world.root.join("ws"), world.root.join("home/workspace")).unwrap();
    fs::create_dir_all(world.root.join("tmp")).unwrap();
    let cwd = "bh/worktrees/github/planted/widgets/wd-1";
    fs::create_dir_all(world.root.join(cwd)).unwrap();
    // The temp directory's file system decides the worktree root: both places exist.
    fs::create_dir_all(
        world
            .root
            .join("tmp/bh-worktrees/github/planted/widgets/wd-9"),
    )
    .unwrap();
    let mut env = world.env();
    env.retain(|(k, _)| k != "GIT_WORKSPACE" && k != "BH_WORKTREES");
    env.push(("TMPDIR".into(), world.text("tmp")));
    env.push(("GIT_EDITOR".into(), "true".into()));
    let cases = [
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
        case(&["work", "list", "--hive", "wd"]),
        at_dir(&["work", "list"], REPO),
        at_dir(&["hive", "context"], REPO),
        case(&["worktree", "path", "--bead", "wd-9", "--hive", "wd"]),
    ];
    let ask = Ask {
        env: Some(env.clone()),
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, FLEET, &cases, &[], &ask);
    let python = served(&report, &cases);
    let runs: Vec<Value> = cases
        .iter()
        .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd), "env": env}))
        .collect();
    let native = native_runs_in_a_child(&world, &report, &runs, &env, false);
    for ((case, theirs), ours) in cases.iter().zip(&python).zip(&native) {
        assert!(ours.get("delegated").is_none(), "{case:?}: {ours}");
        for key in ["stdout", "stderr", "code"] {
            assert_eq!(at(ours, key), at(theirs, key), "{case:?} {key}");
        }
    }
    let issue = at(native.first().unwrap(), "stdout").as_str().unwrap();
    let given = format!("root={} push=false editor=true\n", world.text("ws"));
    assert_eq!(issue, given);
}

/// What native hands over before `bd` starts, with nothing written, each for its reason.
#[test]
fn a_lookup_in_doubt_delegates_before_bd() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("before", "");
    let cases = [
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
        case(&["work", "brief", "wd-1", "--hive", "wd"]),
        case(&["work", "list", "--hive", "wd"]),
    ];
    let report = oracle(&root, &world, FLEET, &cases, &[]);
    let (package, purelib) = payload(&report);
    let bd_runs = || fs::read_to_string(world.root.join(BD_RUNS)).map_or(0, |t| t.lines().count());
    let delegated = |case: &Case, more: Value, reason: &str| {
        let before = bd_runs();
        let (_, ours) = one_lookup_with(&world, case, (&package, &purelib), &more);
        assert_eq!(ours, Some(json!({"delegated": reason})), "{case:?} {more}");
        assert_eq!(bd_runs(), before, "{case:?} {more}: bd ran");
    };
    let mut c_locale = world.env();
    c_locale.retain(|(k, _)| k != "LANG");
    c_locale.push(("LANG".into(), "C".into()));
    let overlay = world.root.join("cwd/.bh/otel.env");
    for case in &cases {
        delegated(
            case,
            json!({"env": c_locale}),
            "a C or POSIX locale (the payload adds LC_CTYPE to bd's environment)",
        );
        delegated(
            case,
            json!({"inherit": true}),
            "a descriptor bd would inherit (the payload closes it; this cannot)",
        );
        fs::create_dir_all(overlay.parent().unwrap()).unwrap();
        fs::write(&overlay, "").unwrap();
        delegated(
            case,
            json!({}),
            "a worktree telemetry overlay startup would load",
        );
        fs::remove_file(&overlay).unwrap();
    }
    let marker = world.root.join(REPO).join(".git/bh");
    fs::create_dir_all(&marker).unwrap();
    fs::write(marker.join("forward.json"), "{}").unwrap();
    for case in &cases {
        delegated(case, json!({}), "a forward marker (bd goes to the primary)");
    }
    fs::remove_dir_all(&marker).unwrap();
    // A checkout git cannot read: its error line is the payload's to print.
    fs::rename(
        world.root.join(REPO).join(".git"),
        world.root.join("set-aside"),
    )
    .unwrap();
    let unreadable = "a hive checkout git cannot read (git's own words are the payload's)";
    delegated(&cases[1], json!({}), unreadable);
    fs::remove_dir_all(world.root.join(REPO)).unwrap();
    delegated(&cases[1], json!({}), unreadable);
    fs::remove_file(world.root.join("bin/bd")).unwrap();
    for ours in native_in_a_planted_child(&world, &report, &cases) {
        assert!(at(&ours, "delegated").is_string(), "{ours}");
    }
}

/// Without HQ too, `work brief` hands a checkout git cannot read to the payload.
#[test]
fn off_a_hit_a_brief_of_a_missing_checkout_delegates() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = plain_world("no-checkout", FAKE_BD);
    let cases = [case(&["work", "brief", "wd-1", "--hive", "wd"])];
    let ask = Ask {
        writes: Writes::Never,
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, FLEET, &cases, &[], &ask);
    fs::remove_dir_all(world.root.join(REPO)).unwrap();
    let native = native_in_a_planted_child(&world, &report, &cases);
    assert_eq!(
        at(native.first().unwrap(), "delegated"),
        "a hive checkout git cannot read (git's own words are the payload's)"
    );
}

/// The planted `git` whose `show-ref` does what `@DOES@` says; everything else is git's.
const ANSWERING_GIT: &str = r#"#!/bin/sh
case " $* " in *" show-ref "*) @DOES@ ;; esac
exec '@GIT@' "$@"
"#;

fn plant_git(world: &World, does: &str) {
    let script = ANSWERING_GIT
        .replace("@DOES@", does)
        .replace("@GIT@", system_git().to_str().unwrap());
    fs::write(world.root.join("bin/git"), script).unwrap();
}

/// `work brief` answers only when git said yes or no and printed nothing, and asks it as
/// the payload does: without the caller's `GIT_*` variables.
#[test]
fn a_brief_answers_only_when_git_printed_nothing() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("show-ref", "");
    let cases = [case(&["work", "brief", "wd-1", "--hive", "wd"])];
    let report = oracle(&root, &world, FLEET, &cases, &[]);
    let (package, purelib) = payload(&report);
    let decided = || {
        let (_, ours) = one_lookup(&world, &cases[0], (&package, &purelib));
        ours.unwrap()
    };
    let unreadable = json!(
        {"delegated": "a hive checkout git cannot read (git's own words are the payload's)"}
    );
    for does in ["echo said; exit 1", "echo said >&2; exit 1", "exit 2"] {
        plant_git(&world, does);
        assert_eq!(decided(), unreadable, "{does}");
    }
    // It fails when a `GIT_*` variable reaches it.
    plant_git(&world, "env | grep -q '^GIT_' && exit 2; exit 1");
    let mut env = world.env();
    env.push(("GIT_DIR".into(), world.text("nowhere")));
    let more = json!({"env": env});
    let (_, ours) = one_lookup_with(&world, &cases[0], (&package, &purelib), &more);
    assert_eq!(at(&ours.unwrap(), "code"), &json!(0));
}

/// The planted `bd` that interrupts the process that started it and then, a moment later,
/// ends by itself, leaving a mark.
const ENDING_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
kill -INT $PPID
sleep 0.05
echo done > '@COUNT@.mark'
"#;

/// A caught signal does not kill `bd` outright: one that ends within the grace gets to
/// finish. The `bd` pauses so that a kill without grace would cut it off before its mark;
/// the grace is set to a minute, so a slow host cannot.
#[test]
fn an_interrupted_bd_that_ends_within_the_grace_finishes() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::with_bd("grace", "", ENDING_BD);
    let writer = [case(&["config", "get", "work.max_commits"])];
    let report = oracle(&root, &world, FLEET, &writer, &[]);
    let (package, purelib) = payload(&report);
    let lookup = case(&["work", "list", "--hive", "wd"]);
    let more = json!({"grace_ms": 60_000});
    let (_, ours) = one_lookup_with(&world, &lookup, (&package, &purelib), &more);
    assert_eq!(at(&ours.unwrap(), "code"), &json!(130));
    assert!(world.root.join(format!("{BD_RUNS}.mark")).exists());
}

/// The planted `bd` that never ends.
const STUCK_BD: &str = "#!/bin/sh\necho \"$*\" >> '@COUNT@'\nexec sleep 150\n";

/// A `bd` past its bound is the engine's timeout result, here with the bound shortened:
/// the words still name the 120 s. (The full wait against Python is the opt-in test.)
#[test]
fn an_overrun_bd_is_the_engines_timeout_result() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::with_bd("overrun", "", STUCK_BD);
    let cases = [
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
        case(&["work", "brief", "wd-1", "--hive", "wd"]),
    ];
    // The entry alone is wanted, written by a read that starts no `bd`.
    let writer = [case(&["config", "get", "work.max_commits"])];
    let report = oracle(&root, &world, FLEET, &writer, &[]);
    let (package, purelib) = payload(&report);
    for (case, code, last) in [
        (&cases[0], 124, "bd show wd-1 timed out after 120s"),
        (&cases[1], 1, "\u{2717} no such bead: wd-1\n"),
    ] {
        let more = json!({"limit_ms": 200});
        let (_, ours) = one_lookup_with(&world, case, (&package, &purelib), &more);
        let ours = ours.unwrap();
        assert_eq!(at(&ours, "code"), &json!(code), "{case:?}: {ours}");
        let stderr = at(&ours, "stderr").as_str().unwrap();
        assert!(stderr.ends_with(last), "{case:?}: {stderr:?}");
    }
}

/// The interrupts are let go once `bd` has ended: a later signal acts by default.
#[test]
fn a_signal_after_bd_ended_acts_by_default() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("released", "");
    let cases = [case(&["work", "issue", "wd-1", "--hive", "wd"])];
    let report = oracle(&root, &world, FLEET, &cases, &[]);
    let (package, purelib) = payload(&report);
    let more = json!({"then": "TERM"});
    let (done, ours) = one_lookup_with(&world, &cases[0], (&package, &purelib), &more);
    assert_eq!(at(&ours.unwrap(), "code"), &json!(0));
    assert_eq!(done.status.signal(), Some(15), "the signal was swallowed");
}

// ---- Interrupts while bd runs (bh-unho8s)
// ----------------------------------------------

/// The planted `bd` that signals the process that started it, then would run on: `list
/// --status <signal>`. It records its own process id.
const SIGNALLING_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
echo $$ > '@COUNT@.pid'
for last in "$@"; do :; done
kill -"$last" $PPID
exec sleep 60
"#;

const ONE_JOB: &str = "NATIVE_EFFECTIVE_ENTRY_ONE_JOB";

/// The child half: one native decision, its answer on stdout as JSON. A no-op unless
/// [`ONE_JOB`] names a job.
#[test]
fn one_lookup_child() {
    let Some(job) = std::env::var_os(ONE_JOB) else {
        return;
    };
    let spec: Value = serde_json::from_slice(&fs::read(job).unwrap()).unwrap();
    let vars: Vec<(String, String)> = serde_json::from_value(at(&spec, "env").clone()).unwrap();
    let dir = |key: &str| PathBuf::from(at(&spec, key).as_str().unwrap());
    let args: Vec<OsString> = strings(at(&spec, "argv"))
        .into_iter()
        .map(OsString::from)
        .collect();
    // A descriptor a child of this process would inherit.
    let _inherited = spec.get("inherit").map(|_| {
        let file = fs::File::open(dir("out").with_file_name("one-job.json")).unwrap();
        rustix::io::fcntl_setfd(&file, rustix::io::FdFlags::empty()).unwrap();
        file
    });
    let (cwd, package, purelib) = (dir("cwd"), dir("package"), dir("purelib"));
    let millis = |key: &str| {
        spec.get(key)
            .and_then(Value::as_u64)
            .map(Duration::from_millis)
    };
    let answer = match (millis("limit_ms"), millis("grace_ms")) {
        (None, None) => {
            decide_for_conformance(&args, os_pairs(&vars), &cwd, NOW, &package, &purelib)
        }
        // The one not named keeps the port's own: 120 s, and a quarter of a second.
        (limit, grace) => decide_bounded_for_conformance(
            &args,
            os_pairs(&vars),
            &cwd,
            NOW,
            &package,
            &purelib,
            (
                limit.unwrap_or(Duration::from_mins(2)),
                grace.unwrap_or(Duration::from_millis(250)),
            ),
        ),
    };
    let answer = match answer {
        Ok((stdout, stderr, code)) => json!({
            "stdout": String::from_utf8(stdout).unwrap(),
            "stderr": String::from_utf8(stderr).unwrap(),
            "code": code,
        }),
        Err(reason) => json!({"delegated": reason}),
    };
    fs::write(dir("out"), answer.to_string()).unwrap();
    // A signal after the port is done with it: it must end this process.
    if spec.get("then").is_some() {
        rustix::process::kill_process(rustix::process::getpid(), rustix::process::Signal::TERM)
            .unwrap();
        std::thread::sleep(Duration::from_secs(30));
    }
}

/// One native decision for `case` in a child holding the world's environment: how the
/// child ended, and the answer it wrote (`None` when it died first).
fn one_lookup(world: &World, case: &Case, payload: (&Path, &Path)) -> (Output, Option<Value>) {
    one_lookup_with(world, case, payload, &json!({}))
}

/// [`one_lookup`] with more of the job: an `env` for the decision, `inherit`, `limit_ms`,
/// `grace_ms`, or `then` ([`one_lookup_child`]).
fn one_lookup_with(
    world: &World,
    case: &Case,
    payload: (&Path, &Path),
    more: &Value,
) -> (Output, Option<Value>) {
    let (job, out) = (
        world.root.join("one-job.json"),
        world.root.join("one-out.json"),
    );
    let _ = fs::remove_file(&out);
    let mut spec = json!({
        "env": world.env(), "argv": case.argv, "cwd": world.text(case.cwd),
        "package": payload.0, "purelib": payload.1, "out": out,
    });
    for (key, value) in more.as_object().unwrap() {
        spec.as_object_mut()
            .unwrap()
            .insert(key.clone(), value.clone());
    }
    fs::write(&job, spec.to_string()).unwrap();
    // The process holds the job's variables, so that what it starts inherits them.
    let vars: Vec<(String, String)> = serde_json::from_value(at(&spec, "env").clone()).unwrap();
    let done = Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "one_lookup_child",
            "--test-threads=1",
            "--nocapture",
        ])
        .env_clear()
        .envs(vars)
        .env(ONE_JOB, &job)
        .current_dir(world.root.join("cwd"))
        .stdin(Stdio::null())
        .output()
        .unwrap();
    let answer = fs::read(&out)
        .ok()
        .map(|bytes| serde_json::from_slice(&bytes).unwrap());
    (done, answer)
}

/// The planted `bd` that answers the writer's run and hangs from then on.
const HANGING_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
[ "$(wc -l < '@COUNT@')" -gt 1 ] && exec sleep 150
printf '[{"id":"wd-1","title":"T"}]\n'
"#;

/// A `bd` that hangs ends on both sides at the 120 s bound, with the same words. It waits
/// that bound out four times, so it is run by name, not in the suite.
#[test]
#[ignore = "waits out the 120 s bd bound four times (about 8 minutes)"]
fn a_hanging_bd_ends_as_python_ends_it() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::with_bd("hang", "", HANGING_BD);
    let cases = [
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
        case(&["work", "brief", "wd-1", "--hive", "wd"]),
    ];
    let ask = Ask {
        writes: Writes::Once,
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, FLEET, &cases, &[], &ask);
    let python = at(&report, "served").as_array().unwrap().clone();
    let (package, purelib) = payload(&report);
    for (case, theirs) in cases.iter().zip(&python) {
        let (_, ours) = one_lookup(&world, case, (&package, &purelib));
        let ours = ours.unwrap();
        for key in ["stdout", "stderr", "code"] {
            assert_eq!(at(&ours, key), at(theirs, key), "{case:?} {key}");
        }
    }
}

/// `SIGINT` to `bh` alone ends as Python ends: 130, the banner, nothing else, and no `bd`
/// left. Any other signal is died of after the banner, `bd` killed first.
#[test]
fn a_signal_while_bd_runs_ends_it_and_prints_the_banner() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::with_bd("signals", "", SIGNALLING_BD);
    let cases = [
        case(&["work", "list", "--hive", "wd", "--status", "INT"]),
        case(&["work", "list", "--hive", "wd", "--status", "TERM"]),
        case(&["work", "list", "--hive", "wd", "--status", "HUP"]),
        case(&["work", "list", "--hive", "wd", "--status", "QUIT"]),
    ];
    let report = oracle(&root, &world, FLEET, &cases, &[]);
    let python = at(&report, "served").as_array().unwrap().clone();
    let (package, purelib) = payload(&report);
    let pid_file = world.root.join(format!("{BD_RUNS}.pid"));
    for (i, case) in cases.iter().enumerate() {
        let (done, ours) = one_lookup(&world, case, (&package, &purelib));
        let banner = at(python.get(i).unwrap(), "stderr").as_str().unwrap();
        let bd: u32 = fs::read_to_string(&pid_file)
            .unwrap()
            .trim()
            .parse()
            .unwrap();
        assert!(
            !Path::new(&format!("/proc/{bd}")).exists(),
            "{case:?}: bd left running"
        );
        if i == 0 {
            let ours = ours.unwrap();
            for key in ["stdout", "stderr", "code"] {
                assert_eq!(
                    at(&ours, key),
                    at(python.get(i).unwrap(), key),
                    "{case:?} {key}"
                );
            }
            assert_eq!(at(&ours, "code"), &json!(130), "{case:?}");
        } else {
            let signal = [0, 15, 1, 3].get(i).copied().unwrap();
            assert_eq!(done.status.signal(), Some(signal), "{case:?}");
            assert_eq!(
                at(python.get(i).unwrap(), "code"),
                &json!(-signal),
                "{case:?}"
            );
            assert_eq!(String::from_utf8_lossy(&done.stderr), banner, "{case:?}");
        }
    }
}

// ---- Section 6: every row, Python against native (bh-6f57nv) -------------------------

/// The one entry file Python wrote in `world` (32 hex digits and `.json`).
fn entry_file(world: &World) -> PathBuf {
    let dir = world.root.join("bh/state").join(entry::DIR);
    let mut found: Vec<PathBuf> = fs::read_dir(&dir)
        .unwrap()
        .map(|item| item.unwrap().path())
        .filter(|path| {
            path.file_name()
                .and_then(|n| n.to_str())
                .and_then(|n| n.strip_suffix(".json"))
                .is_some_and(|stem| stem.len() == 32 && !stem.starts_with("host-"))
        })
        .collect();
    assert_eq!(found.len(), 1, "one entry in {}", dir.display());
    found.pop().unwrap()
}

/// `from` copied to `to` (which must not exist): directories, files with their modes, and
/// symbolic links as links.
fn copy_tree(from: &Path, to: &Path) {
    let meta = fs::symlink_metadata(from).unwrap();
    if meta.file_type().is_symlink() {
        std::os::unix::fs::symlink(fs::read_link(from).unwrap(), to).unwrap();
    } else if meta.is_dir() {
        fs::create_dir(to).unwrap();
        for item in fs::read_dir(from).unwrap() {
            let item = item.unwrap();
            copy_tree(&item.path(), &to.join(item.file_name()));
        }
        fs::set_permissions(to, meta.permissions()).unwrap();
    } else {
        fs::copy(from, to).unwrap();
    }
}

/// The world's `BH_HOME` put back as `pristine` holds it.
fn restore(world: &World, pristine: &Path) {
    let home = world.root.join("bh");
    let _ = fs::set_permissions(&home, fs::Permissions::from_mode(0o700));
    let entries = home.join("state").join(entry::DIR);
    let _ = fs::set_permissions(&entries, fs::Permissions::from_mode(0o700));
    fs::remove_dir_all(&home).unwrap();
    copy_tree(pristine, &home);
}

/// The entry rewritten with `field` set to `value` (its mode kept).
fn set_entry_field(world: &World, field: &str, value: Value) {
    let path = entry_file(world);
    let mut doc: Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    doc.as_object_mut().unwrap().insert(field.into(), value);
    fs::write(&path, serde_json::to_vec(&doc).unwrap()).unwrap();
}

/// The world's environment with `name` set to `value`.
fn with_var(world: &World, name: &str, value: &str) -> Vec<(String, String)> {
    let mut env = world.env();
    env.retain(|(k, _)| k != name);
    env.push((name.into(), value.into()));
    env
}

/// One row of the section 6 tables of `docs/spikes/bh-bevbqq-native-fleet-options.md`:
/// how the test changes the world after Python wrote its entry, the decision's
/// environment and clock, and what each side does then.
struct Row {
    name: &'static str,
    change: fn(&World),
    env: fn(&World) -> Vec<(String, String)>,
    now: f64,
    /// The native decision runs against another payload (another release's code).
    other_payload: bool,
    /// `None`: native answers, byte for byte Python's served answer. `Some(reason)`: it
    /// delegates for that reason.
    native: Option<&'static str>,
    /// Whether Python serves the entry (`Some(true)`), reads live instead
    /// (`Some(false)`), or cannot be run against the row (`None`).
    python_hits: Option<bool>,
}

fn unchanged(_: &World) {}

/// A row that changes nothing, at [`NOW`], in the world's environment.
fn row(name: &'static str, native: Option<&'static str>, python_hits: Option<bool>) -> Row {
    Row {
        name,
        change: unchanged,
        env: World::env,
        now: NOW,
        other_payload: false,
        native,
        python_hits,
    }
}

/// Every row, in the order `docs/NATIVE.md` lists them.
fn section_6_rows() -> Vec<Row> {
    [
        window_and_input_rows(),
        environment_rows(),
        entry_rows(),
        entry_field_rows(),
    ]
    .into_iter()
    .flatten()
    .collect()
}

/// The baseline, the window, and the inputs an entry is digested against.
fn window_and_input_rows() -> Vec<Row> {
    let window = Some("outside the entry's validity window");
    vec![
        row("baseline", None, Some(true)),
        Row {
            now: NOW + 29.0,
            ..row(
                "fleet published from another host, inside the window",
                None,
                Some(true),
            )
        },
        Row {
            now: NOW + 30.0,
            ..row(
                "fleet published from another host, after the window",
                window,
                Some(false),
            )
        },
        Row {
            now: NOW - 1.0,
            ..row("a clock behind the entry's fetch", window, Some(false))
        },
        Row {
            change: |w| {
                let path = w.root.join("bh/config.yaml");
                let mut text = fs::read_to_string(&path).unwrap();
                text.push_str("# edited\n");
                fs::write(path, text).unwrap();
            },
            ..row(
                "host config edited (a comment)",
                Some("HOST file bytes that are not the entry's"),
                Some(true),
            )
        },
        Row {
            change: |w| {
                private(
                    &w.root.join("bh/state/api-floor.json"),
                    b"{\"head\": \"moved\"}",
                );
            },
            ..row(
                "restore floor rewritten",
                Some("a restore floor that moved"),
                Some(false),
            )
        },
        Row {
            change: |w| {
                fs::set_permissions(
                    w.root.join("bh/state/api-floor.json"),
                    fs::Permissions::from_mode(0o644),
                )
                .unwrap();
            },
            ..row(
                "restore floor open to others",
                Some("a restore floor that is not an owner-only regular file"),
                Some(false),
            )
        },
        Row {
            change: |w| {
                private(
                    &w.root.join("bh/state/hq-fleet-authority-mode.json"),
                    br#"{"config_head": "cccccccccccccccccccccccccccccccccccccccc", "learned_at": 1, "mode": "trusted", "via": "api"}"#,
                );
            },
            ..row(
                "learned fleet default changed",
                Some("a fleet state input that changed"),
                Some(true),
            )
        },
    ]
}

/// The variables that select, route or switch off the cache.
fn environment_rows() -> Vec<Row> {
    vec![
        Row {
            env: |w| with_var(w, "BH_HQ_AUTHORITY_MODE", "signed"),
            ..row(
                "BH_HQ_AUTHORITY_MODE=signed",
                Some("a BH_* variable the native ports do not implement"),
                Some(false),
            )
        },
        Row {
            env: |w| with_var(w, "BH_HQ_ROUTE", "api"),
            ..row(
                "BH_HQ_ROUTE set",
                Some("a BH_* variable the native ports do not implement"),
                Some(true),
            )
        },
        Row {
            env: |w| with_var(w, "BH_HQ_CONFIG_CACHE", "off"),
            ..row(
                "BH_HQ_CONFIG_CACHE=off",
                Some("a BH_* variable the native ports do not implement"),
                Some(false),
            )
        },
        Row {
            change: |w| {
                fs::copy(w.root.join("bh/config.yaml"), w.root.join("bh/other.yaml")).unwrap();
            },
            env: |w| with_var(w, "BH_CONFIG", &w.text("bh/other.yaml")),
            ..row(
                "another BH_CONFIG",
                Some("an entry written under another selecting environment"),
                Some(true),
            )
        },
    ]
}

/// The entry file and its directory.
fn entry_rows() -> Vec<Row> {
    vec![
        Row {
            change: |w| fs::remove_file(entry_file(w)).unwrap(),
            ..row(
                "same-host config write (entries dropped)",
                Some("no entry in the entry directory"),
                Some(false),
            )
        },
        Row {
            change: |w| fs::write(entry_file(w), "{\"schema\": 2,").unwrap(),
            ..row(
                "entry unparsable",
                Some("an entry that does not parse as a JSON object"),
                Some(false),
            )
        },
        Row {
            change: |w| {
                fs::set_permissions(entry_file(w), fs::Permissions::from_mode(0o644)).unwrap();
            },
            ..row(
                "entry open to others",
                Some("an entry that is not an owner-only regular file"),
                Some(false),
            )
        },
        Row {
            change: |w| {
                let path = entry_file(w);
                let real = path.with_extension("real");
                fs::rename(&path, &real).unwrap();
                std::os::unix::fs::symlink(&real, &path).unwrap();
            },
            ..row(
                "entry a symbolic link",
                Some("an entry that is not an owner-only regular file"),
                Some(false),
            )
        },
        Row {
            change: |w| {
                fs::set_permissions(
                    w.root.join("bh/state").join(entry::DIR),
                    fs::Permissions::from_mode(0o755),
                )
                .unwrap();
            },
            ..row(
                "entry directory open to others",
                Some("an entry directory that is not this uid's, a symlink, or open to others"),
                Some(true),
            )
        },
    ]
}

/// The entry's own fields, the payload it was derived from, and the fallback.
fn entry_field_rows() -> Vec<Row> {
    vec![
        Row {
            change: |w| set_entry_field(w, "stale", json!(true)),
            ..row("stale entry", Some("a stale entry"), Some(true))
        },
        Row {
            change: |w| set_entry_field(w, "editable", json!(true)),
            ..row(
                "editable payload",
                Some("an entry an editable payload wrote"),
                Some(true),
            )
        },
        Row {
            change: |w| set_entry_field(w, "nudges", json!(1)),
            ..row(
                "startup nudges recorded",
                Some("an entry whose writer printed, or has not counted, config diagnostics"),
                Some(true),
            )
        },
        Row {
            change: |w| set_entry_field(w, "payload_sha256", json!("0".repeat(64))),
            ..row(
                "payload digest mismatch",
                Some("a payload that does not match its digest"),
                Some(false),
            )
        },
        Row {
            change: |w| set_entry_field(w, "schema", json!(1)),
            ..row(
                "schema 1 entry",
                Some("an entry of another schema"),
                Some(false),
            )
        },
        Row {
            other_payload: true,
            ..row(
                "payload release changed",
                Some("an entry another payload derived"),
                None,
            )
        },
        Row {
            env: |w| with_var(w, "BH_NATIVE", "0"),
            ..row(
                "BH_NATIVE=0 (the fallback)",
                Some("BH_NATIVE forces the Python payload"),
                Some(true),
            )
        },
    ]
}

/// Every row of the section 6 tables, on one planted world (review of bh-rl4txx; Rust ADR
/// Decision 9): Python writes the entry once, then for each row the world is put back,
/// changed as the row says, and both sides decide. Native answers Python's served bytes
/// or delegates, never anything else, and where it delegates the row says whether Python
/// still hits (native is stricter there) or reads live. The rows are the ones
/// `docs/NATIVE.md` tabulates.
#[test]
fn every_section_6_row_answers_as_python_serves_or_delegates() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("sec6", "");
    let case = case(&["config", "get", "work.max_commits"]);
    let report = oracle(&root, &world, FLEET, &[case], &[]);
    python_wrote_an_answerable_entry(&report, &world.env(), &[case]);
    let baseline = served(&report, &[case]).pop().unwrap();
    assert_eq!(at(&baseline, "stdout"), &json!("3\n"));
    let pristine = world.root.join("pristine-bh");
    copy_tree(&world.root.join("bh"), &pristine);
    // Another release's payload: a package with code of its own.
    let other = world.root.join("other-payload/beadhive");
    fs::create_dir_all(&other).unwrap();
    fs::write(other.join("config_store.py"), "# another release\n").unwrap();
    let mut problems = Vec::new();
    for row in section_6_rows() {
        restore(&world, &pristine);
        (row.change)(&world);
        let env = (row.env)(&world);
        if let Some(hits) = row.python_hits {
            let ask = Ask {
                writes: Writes::Never,
                env: Some(env.clone()),
                now: Some(row.now),
                ..Ask::default()
            };
            let python = oracle_asking(&root, &world, FLEET, &[case], &[], &ask);
            let python = at(&python, "served")
                .as_array()
                .unwrap()
                .first()
                .unwrap()
                .clone();
            if (python == baseline) != hits {
                problems.push(format!("{}: Python served {python}", row.name));
            }
        }
        let mut run = json!({"argv": case.argv, "cwd": world.text(case.cwd), "env": env,
                             "now": row.now});
        if row.other_payload {
            run.as_object_mut()
                .unwrap()
                .insert("package".into(), json!(other));
        }
        let ours = native_runs_in_a_planted_child(&world, &report, &[run])
            .pop()
            .unwrap();
        let answered = || {
            ours.get("delegated").is_none()
                && (at(&ours, "stdout"), at(&ours, "stderr"), at(&ours, "code"))
                    == (
                        at(&baseline, "stdout"),
                        at(&baseline, "stderr"),
                        at(&baseline, "code"),
                    )
        };
        let as_row_says = match row.native {
            None => answered(),
            Some(reason) => ours.get("delegated") == Some(&json!(reason)),
        };
        if !as_row_says {
            problems.push(format!("{}: native {ours}", row.name));
        }
    }
    assert!(problems.is_empty(), "{}", problems.join("\n"));
}

// ---- The per-op shape audit against a merged payload (bh-6f57nv)
// -----------------------

/// A fleet whose `hq` section (the one section of a merged payload a port reads free of
/// the strict subset) holds every value shape `config get` meets: text with non-ASCII,
/// quotes, a backslash, a newline, a tab and a control character; a float, a large float,
/// a null and a boolean; a nested mapping.
const SHAPES_FLEET: &str = "\
schema_version: 1
hq:
  mode: dolt-server
  authority_anchor: \"h\\u00e9llo \\u2713 \\u4e2d 'single' \\\"double\\\" back\\\\slash\"
  remote: \"line one\\nline two\\tafter a tab \\x01 after a control\"
  tenure: 2.5
  tenure_refresh: null
  session_via_port: true
  authority_expiry_recheck_s: 1.0e+16
work:
  max_commits: 3
  review_gate: human
managed_repos:
- provider: github
  org: planted
  repo: widgets
  prefix: wd
  kind: org-native
";

/// What a native decision must come to: Python's served answer, or a delegation for this
/// reason.
#[derive(Clone, Copy, Debug)]
enum Verdict {
    Answers,
    Delegates(&'static str),
}

/// The reason `config get` delegates on a scalar that is not an integer.
const NON_INTEGER: &str = "a non-integer number";

/// The delegation for a hive whose `kind` the ports do not name.
const UNREAD_KIND: &str = "a hive kind the port does not interpret";

/// The shapes world's cases Python serves (none of them writes), with what native does.
const SHAPE_READS: [(Case, Verdict); 17] = [
    (
        case(&["config", "get", "hq.authority_anchor"]),
        Verdict::Answers,
    ),
    (case(&["config", "get", "hq.remote"]), Verdict::Answers),
    (
        case(&["config", "get", "hq.tenure"]),
        Verdict::Delegates(NON_INTEGER),
    ),
    (
        case(&["config", "get", "hq.authority_expiry_recheck_s"]),
        Verdict::Delegates(NON_INTEGER),
    ),
    (
        case(&["config", "get", "hq.tenure_refresh"]),
        Verdict::Answers,
    ),
    (
        case(&["config", "get", "hq.session_via_port"]),
        Verdict::Answers,
    ),
    (case(&["config", "get", "hq.api"]), Verdict::Answers),
    (case(&["config", "get", "hq"]), Verdict::Answers),
    (
        case(&["config", "get", "hq.remote", "--hive", "wd"]),
        Verdict::Answers,
    ),
    (case(&["config", "get", "managed_repos"]), Verdict::Answers),
    (case(&["--version"]), Verdict::Answers),
    (
        case(&["worktree", "path", "--bead", "wd-1", "--hive", "wd"]),
        Verdict::Answers,
    ),
    (
        Case {
            argv: &["hive", "context"],
            cwd: REPO,
        },
        Verdict::Answers,
    ),
    (
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
        Verdict::Answers,
    ),
    (
        case(&["work", "brief", "wd-1", "--hive", "wd"]),
        Verdict::Answers,
    ),
    (case(&["work", "ready", "--hive", "wd"]), Verdict::Answers),
    (
        case(&["work", "show", "wd-1"]),
        Verdict::Delegates("not native-owned"),
    ),
];

/// The native ops the subset does not gate, with what each does on an HQ host whatever
/// the payload holds: the bd passthrough takes only its switch from it (off in these
/// worlds), the host-config writes read the host layer alone (an `hq` section is outside
/// the subset), and `--version` reads no config at all. Python is not run for the writes
/// (it would write).
const HOST_ONLY_OPS: [(Case, Verdict); 4] = [
    (
        case(&["bd", "show", "wd-1"]),
        Verdict::Delegates(
            "the bd passthrough is disabled (the payload's refusal is its own text)",
        ),
    ),
    (
        case(&["config", "set", "work.max_commits", "4"]),
        Verdict::Delegates("the fleet layer may take part (an HQ checkout exists)"),
    ),
    (
        case(&["config", "unset", "work.review_gate"]),
        Verdict::Delegates("the fleet layer may take part (an HQ checkout exists)"),
    ),
    (case(&["--version"]), Verdict::Answers),
];

/// The per-op audit (`docs/NATIVE.md`, "Per-op audit") against a merged payload whose
/// `hq` section holds every value shape: each read answers byte for byte as Python serves
/// it from the entry, split and with both streams merged, or delegates for the reason
/// the audit names; the ops that never read the payload delegate (or, for `--version`,
/// answer) whatever it holds.
#[test]
fn every_op_reads_a_merged_payload_as_python_does_or_delegates() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = World::new("shapes", "");
    let cases: Vec<Case> = SHAPE_READS.iter().map(|(c, _)| *c).collect();
    let ask = Ask {
        streams: true,
        writes: Writes::Once,
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, SHAPES_FLEET, &cases, &[], &ask);
    let python = at(&report, "served").as_array().unwrap().clone();
    let merged = at(&report, "merged").as_array().unwrap().clone();
    let mut all: Vec<Case> = cases.clone();
    all.extend(HOST_ONLY_OPS.iter().map(|(c, _)| *c));
    let native = native_in_a_planted_child(&world, &report, &all);
    let verdicts = SHAPE_READS.iter().chain(&HOST_ONLY_OPS).map(|(_, v)| *v);
    let mut problems = Vec::new();
    for (at_case, ((case, verdict), ours)) in all.iter().zip(verdicts).zip(&native).enumerate() {
        match verdict {
            Verdict::Delegates(reason) => {
                if ours.get("delegated") != Some(&json!(reason)) {
                    problems.push(format!(
                        "{case:?}: native {ours}, not delegated for {reason}"
                    ));
                }
            }
            Verdict::Answers if at_case >= python.len() => {
                // `--version` among the host-only ops: the same answer as among the reads.
                let read = native.get(cases.iter().position(|c| c.argv == case.argv).unwrap());
                if read.map(|r| at(r, "stdout")) != Some(at(ours, "stdout")) {
                    problems.push(format!("{case:?}: native {ours}"));
                }
            }
            Verdict::Answers => {
                let (python, both) = (python.get(at_case).unwrap(), merged.get(at_case).unwrap());
                let split = |v: &Value| {
                    (
                        v.get("stdout").cloned(),
                        v.get("stderr").cloned(),
                        v.get("code").and_then(Value::as_i64),
                    )
                };
                if ours.get("delegated").is_some()
                    || split(ours) != split(python)
                    || ours.get("merged") != both.get("merged")
                {
                    problems.push(format!("{case:?}: native {ours}, Python {python} {both}"));
                }
            }
        }
    }
    assert!(problems.is_empty(), "{}", problems.join("\n"));
    // The shapes reached the payload as planted (the cases are not vacuous).
    let anchor = at(python.first().unwrap(), "stdout").as_str().unwrap();
    assert!(
        anchor.starts_with("héllo ✓ 中 'single' \"double\" back\\slash"),
        "{anchor}"
    );
}

// ---- Off a hit: every read answers as Python writes it (bh-6f57nv)
// ---------------------

/// The planted `bd` of the off-hit world. `list --status <s>` prints, by `s`: a line on
/// each stream (`both`), stderr without its newline (`partial`), 10000 bytes on stdout
/// (`big`), carriage returns (`cr`), a line and then a SIGKILL (`sig`), a byte that is
/// not UTF-8 (`bin`). `ready` prints the truncation notice (on stderr under `--json`) and
/// a warning without a newline. `show` answers each brief bead (`wd-1` plain, `wd-2` not
/// JSON, `wd-3` killed, `wd-4` ANSI escapes and carriage returns, `wd-6` fields that are
/// not text, `wd-7` a list title) and anything else with a line on each stream.
const OFFHIT_BD: &str = r#"#!/bin/sh
echo "$*" >> '@COUNT@'
case " $* " in
*" list"*" --status both "*) printf 'list line\n'; printf 'bd-warn: list\n' >&2 ;;
*" list"*" --status partial "*) printf 'list line\n'; printf 'bd-warn: no newline' >&2 ;;
*" list"*" --status big "*) head -c 10000 /dev/zero | tr '\0' x; printf '\n'; printf 'bd-warn: big\n' >&2 ;;
*" list"*" --status cr "*) printf 'a\r\nb\rc\n' ;;
*" list"*" --status sig "*) printf 'partial\n'; kill -9 $$ ;;
*" list"*" --status bin "*) printf 'bad \377 byte\n' ;;
*" list "*) printf 'list line\n' ;;
*" ready"*" --json "*) printf '[]\n'; printf 'Showing 2 of 5 ready issues\n' >&2 ;;
*" ready "*) printf 'a\nShowing 2 of 5 ready issues\n'; printf 'bd-warn: ready' >&2 ;;
*" show wd-1 --json "*) printf '[{"id":"wd-1","title":"T","description":"D"}]\n' ;;
*" show wd-2 --json "*) printf 'not json\n' ;;
*" show wd-3 --json "*) kill -9 $$ ;;
*" show wd-4 --json "*) printf '[{"id":"wd-4","title":"T\\u001b[1mB\\u001b[0m","description":"x\\r\\ny"}]\r\n' ;;
*" show wd-6 --json "*) printf '[{"id":"wd-6","title":7,"description":null,"design":2.5}]\n' ;;
*" show wd-7 --json "*) printf '[{"id":"wd-7","title":["l"]}]\n' ;;
*" show "*) printf 'wd-1 T\n'; printf 'bd-warn: show\n' >&2 ;;
esac
exit 0
"#;

/// A plain host (no `hq` section, no HQ checkout, no learned authority): the host layer
/// the native loader reads itself.
const PLAIN_HOST: &str = "\
schema_version: 1
work:
  max_commits: 3
managed_repos:
  - provider: github
    org: planted
    repo: widgets
    prefix: wd
    kind: org-native
";

/// An unregistered repository of the plain world, under the workspace.
const OTHER_REPO: &str = "ws/github/planted/other";

/// `git init` of `dir`, in the planted world only.
fn git_init(world: &World, dir: &str) {
    let init = Command::new("git")
        .args(["-c", "init.defaultBranch=main", "init", "-q"])
        .arg(world.root.join(dir))
        .env_clear()
        .env("HOME", world.root.join("home"))
        .env("PATH", "/usr/bin:/bin")
        .stdin(Stdio::null())
        .output()
        .unwrap();
    assert!(init.status.success(), "git init {dir}");
}

/// A world whose host is [`PLAIN_HOST`] and whose `bd` is `bd`.
fn plain_world(name: &str, bd: &str) -> World {
    let world = World::with_bd(name, "", bd);
    fs::write(world.root.join("bh/config.yaml"), PLAIN_HOST).unwrap();
    fs::remove_dir_all(world.root.join("bh/hq")).unwrap();
    fs::remove_file(world.root.join("bh/state/hq-fleet-authority-mode.json")).unwrap();
    fs::create_dir_all(world.root.join(OTHER_REPO)).unwrap();
    git_init(&world, OTHER_REPO);
    world
}

const fn at_dir(argv: &'static [&'static str], cwd: &'static str) -> Case {
    Case { argv, cwd }
}

/// An off-hit read: Python's exit status (`None`: not held, a residual) and what native
/// does.
type OffHit = (Case, Option<i64>, Verdict);

/// The off-hit world's `bd` forwards.
const OFFHIT_FORWARDS: [OffHit; 10] = [
    (
        case(&["work", "list", "--hive", "wd", "--status", "both"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["work", "list", "--hive", "wd", "--status", "partial"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["work", "list", "--hive", "wd", "--status", "big"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["work", "list", "--hive", "wd", "--status", "cr"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["work", "list", "--hive", "wd", "--status", "sig"]),
        Some(247),
        Verdict::Answers,
    ),
    (
        case(&["work", "list", "--hive", "wd", "--status", "bin"]),
        None,
        Verdict::Delegates("output that is not UTF-8"),
    ),
    (
        case(&["work", "ready", "--hive", "wd"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&[
            "work", "ready", "--hive", "wd", "--json", "--sort", "priority",
        ]),
        Some(3),
        Verdict::Answers,
    ),
    (
        case(&["work", "issue", "wd-1", "--hive", "wd"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        at_dir(&["work", "list", "--status", "both"], REPO),
        Some(0),
        Verdict::Answers,
    ),
];

/// The off-hit world's echoed answers: `work brief`, `worktree path`, `hive context` and
/// `config get`, their refusals included; and `--version`, printed without a flush.
const OFFHIT_ECHOES: [OffHit; 21] = [
    (case(&["--version"]), Some(0), Verdict::Answers),
    (
        case(&["work", "brief", "wd-1", "--hive", "wd"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["work", "brief", "wd-2", "--hive", "wd"]),
        Some(1),
        Verdict::Answers,
    ),
    (
        case(&["work", "brief", "wd-3", "--hive", "wd"]),
        Some(1),
        Verdict::Answers,
    ),
    (
        case(&["work", "brief", "wd-4", "--hive", "wd"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["work", "brief", "wd-6", "--hive", "wd"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["work", "brief", "wd-7", "--hive", "wd"]),
        Some(0),
        Verdict::Delegates("a list or a mapping Python would print through repr()"),
    ),
    (case(&["work", "brief", "wd-1"]), Some(1), Verdict::Answers),
    (
        at_dir(&["worktree", "path", "--bead", "wd-1"], REPO),
        Some(0),
        Verdict::Answers,
    ),
    (
        at_dir(&["worktree", "path", "--bead", "wd-9"], REPO),
        Some(1),
        Verdict::Answers,
    ),
    (
        case(&["worktree", "path", "--bead", "wd-1"]),
        Some(1),
        Verdict::Answers,
    ),
    (
        at_dir(
            &["worktree", "path", "--bead", "wd-1"],
            "wts/github/planted",
        ),
        Some(1),
        Verdict::Answers,
    ),
    (
        at_dir(&["wt", "path", "wd-1"], "wts/github/planted/widgets/wd-1"),
        Some(0),
        Verdict::Answers,
    ),
    (
        at_dir(&["hive", "context"], REPO),
        Some(0),
        Verdict::Answers,
    ),
    (
        at_dir(&["hive", "context", "--hook-json"], REPO),
        Some(0),
        Verdict::Answers,
    ),
    (case(&["hive", "context"]), Some(0), Verdict::Answers),
    (
        at_dir(&["hive", "context", "--hook-json"], OTHER_REPO),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["config", "get", "work.max_commits"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["config", "get", "work.max_commits", "--hive", "wd"]),
        Some(0),
        Verdict::Answers,
    ),
    (
        case(&["config", "get", "work", "--hive", "wd", "--scope", "host"]),
        Some(1),
        Verdict::Answers,
    ),
    (
        case(&["config", "get", "work", "--scope", "nope"]),
        Some(1),
        Verdict::Answers,
    ),
];

/// What [`off_a_hit_reads_answer_as_python_writes_them`] saw: Python's merged answers,
/// and each `(case, stream)` whose native answer was left unwritten with that stream on
/// `/dev/full` (`"stdout"` or `"stderr"`).
#[derive(Default)]
struct OffHitSeen {
    merged: Vec<Value>,
    unwritten: Vec<(Case, &'static str)>,
}

/// Off a verified entry (a host the native loader reads itself) every read of `reads` the
/// shim answers is Python's, byte for byte, read alone or with both streams on one pipe,
/// and with either stream a pipe whose reader has gone (review of bh-rl4txx, items a and
/// d). Every delegation is made before `bd` starts, except the residuals the rows name,
/// and the shim starts `bd` exactly as often as Python does. With either stream on
/// `/dev/full` (`ENOSPC`) a native answer is Python's other stream and status, or is left
/// unwritten having written nothing (review of bh-6f57nv, B3).
fn off_a_hit_reads_answer_as_python_writes_them(name: &str, reads: &[OffHit]) -> OffHitSeen {
    let Some(root) = checkout_root() else {
        skipped();
        return OffHitSeen::default();
    };
    let world = plain_world(name, OFFHIT_BD);
    let cases: Vec<Case> = reads.iter().map(|(c, _, _)| *c).collect();
    let ask = Ask {
        streams: true,
        closed_stdout: true,
        full: true,
        writes: Writes::Never,
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, FLEET, &cases, &[], &ask);
    let kinds = ["served", "merged", "closed_stderr", "closed_stdout"];
    let column = |key: &str| at(&report, key).as_array().unwrap().clone();
    let (python, merged, closed_err, closed_out) = (
        column("served"),
        column("merged"),
        column("closed_stderr"),
        column("closed_stdout"),
    );
    let (full_out, full_err) = (column("full_stdout"), column("full_stderr"));
    let bd_runs: Vec<Vec<i64>> = kinds.iter().map(|k| python_runs(&report, k)).collect();
    let runs: Vec<Value> = cases
        .iter()
        .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd)}))
        .collect();
    let native = native_runs_in_a_child(&world, &report, &runs, &world.env(), true);
    let mut unwritten = Vec::new();
    let mut problems = Vec::new();
    for (n, ((case, code, verdict), ours)) in reads.iter().zip(&native).enumerate() {
        let py = |list: &[Value]| list.get(n).unwrap().clone();
        let python = py(&python);
        if let Some(code) = code {
            if at(&python, "code") != &json!(code) {
                problems.push(format!("{case:?}: Python {python}"));
            }
        }
        let python_bd: Vec<i64> = bd_runs.iter().map(|k| *k.get(n).unwrap()).collect();
        match verdict {
            Verdict::Delegates(reason) => {
                if ours.get("delegated") != Some(&json!(reason)) {
                    problems.push(format!(
                        "{case:?}: native {ours}, not delegated for {reason}"
                    ));
                }
            }
            Verdict::Answers => {
                let (both, err_closed, out_closed) =
                    (py(&merged), py(&closed_err), py(&closed_out));
                let same = |ours_key: &str, theirs: &Value, key: &str| {
                    ours.get(ours_key) == theirs.get(key)
                };
                let held = ours.get("delegated").is_none()
                    && same("stdout", &python, "stdout")
                    && same("stderr", &python, "stderr")
                    && same("code", &python, "code")
                    && same("merged", &both, "merged")
                    && same("closed_stdout", &err_closed, "stdout")
                    && same("closed_code", &err_closed, "code")
                    && same("closed_out_stderr", &out_closed, "stderr")
                    && same("closed_out_code", &out_closed, "code")
                    && at(ours, "bd_runs") == &json!(python_bd);
                if !held {
                    problems.push(format!(
                        "{case:?}: native {ours}\n  Python {python}\n  merged {both}\n  \
                         stderr closed {err_closed}\n  stdout closed {out_closed}\n  \
                         Python bd runs {python_bd:?}"
                    ));
                }
                for (key, stream, other, theirs) in [
                    ("full_out", "stdout", "stderr", py(&full_out)),
                    ("full_err", "stderr", "stdout", py(&full_err)),
                ] {
                    let full = ours.get(key).unwrap_or(&Value::Null);
                    if full.get("unwritten") == Some(&json!(true)) {
                        unwritten.push((*case, stream));
                    } else if full.get("other") != theirs.get(other)
                        || full.get("code") != theirs.get("code")
                    {
                        problems.push(format!(
                            "{case:?}: {stream} on /dev/full: native {full}, Python {theirs}"
                        ));
                    }
                }
            }
        }
    }
    assert!(problems.is_empty(), "{}", problems.join("\n"));
    assert_eq!(closed_out.len(), reads.len());
    OffHitSeen { merged, unwritten }
}

/// The `(argv, stream)` pairs of `seen.unwritten`.
fn unwritten_argvs(seen: &OffHitSeen) -> Vec<(Vec<&'static str>, &'static str)> {
    seen.unwritten
        .iter()
        .map(|(case, stream)| (case.argv.to_vec(), *stream))
        .collect()
}

/// The `bd` forwards: a forward's small stdout waits in Python's buffer until the exit,
/// after all of bd's stderr, and goes out at once from 8192 bytes; a stdout that cannot
/// be flushed at exit exits 120 in the interpreter's words; a carriage return, a signal
/// and output that is not UTF-8 (a residual) are each Python's.
#[test]
fn off_a_hit_a_bd_forward_is_written_as_pythons_buffers_write_it() {
    let seen = off_a_hit_reads_answer_as_python_writes_them("offhit-fwd", &OFFHIT_FORWARDS);
    let merged = &seen.merged;
    if merged.is_empty() {
        return;
    }
    // On /dev/full: a forward's first write that fails before any byte leaves it
    // unwritten (bd's stderr line, or a large stdout); one at exit, after bd's stderr,
    // exits 120 in the interpreter's words for ENOSPC (held above).
    let list = |status: &'static str| vec!["work", "list", "--hive", "wd", "--status", status];
    assert_eq!(
        unwritten_argvs(&seen),
        [
            (list("both"), "stderr"),
            (list("big"), "stdout"),
            (vec!["work", "ready", "--hive", "wd"], "stderr"),
            (
                vec!["work", "ready", "--hive", "wd", "--json", "--sort", "priority"],
                "stderr"
            ),
            (vec!["work", "issue", "wd-1", "--hive", "wd"], "stderr"),
            (vec!["work", "list", "--status", "both"], "stderr"),
        ]
    );
    // The cases tell the orders apart: a small stdout comes after bd's stderr line, a large
    // one before it.
    let both = |n: usize| {
        at(merged.get(n).unwrap(), "merged")
            .as_str()
            .unwrap()
            .to_string()
    };
    assert!(both(0).starts_with("bd-warn: list\n"), "{}", both(0));
    assert!(both(1).starts_with("bd-warn: no newline"), "{}", both(1));
    assert!(both(2).starts_with("xxxx"), "{}", both(2));
}

/// The echoed answers and the payload's refusals (`no --hive given`, `no managed
/// worktree`, `--hive and --scope cannot be combined`, a bad `--scope`), and `hive
/// context`'s silence outside a hive and in an unregistered repository: a failed echo
/// exits 1 and writes nothing after it (`config get --hive`'s layer line). `--version` is
/// a `print` without a flush: a stdout that cannot be written fails at exit, 120 in the
/// interpreter's words. On /dev/full every answer whose first echo fails is left
/// unwritten; `config get --hive` with stderr full has echoed its value first, and exits
/// 120 as Python does.
#[test]
fn off_a_hit_an_echoed_answer_or_refusal_is_pythons() {
    let seen = off_a_hit_reads_answer_as_python_writes_them("offhit-echo", &OFFHIT_ECHOES);
    if seen.merged.is_empty() {
        return;
    }
    let brief = |bead: &'static str| vec!["work", "brief", bead, "--hive", "wd"];
    let path = |bead: &'static str| vec!["worktree", "path", "--bead", bead];
    let get = vec!["config", "get", "work.max_commits"];
    assert_eq!(
        unwritten_argvs(&seen),
        [
            (brief("wd-1"), "stdout"),
            (brief("wd-2"), "stderr"),
            (brief("wd-3"), "stderr"),
            (brief("wd-4"), "stdout"),
            (brief("wd-6"), "stdout"),
            (vec!["work", "brief", "wd-1"], "stderr"),
            (path("wd-1"), "stdout"),
            (path("wd-9"), "stderr"),
            (path("wd-1"), "stderr"),
            (path("wd-1"), "stderr"),
            (vec!["wt", "path", "wd-1"], "stdout"),
            (vec!["hive", "context"], "stdout"),
            (vec!["hive", "context", "--hook-json"], "stdout"),
            (get.clone(), "stdout"),
            (
                get.iter().copied().chain(["--hive", "wd"]).collect(),
                "stdout"
            ),
            (
                vec!["config", "get", "work", "--hive", "wd", "--scope", "host"],
                "stderr"
            ),
            (vec!["config", "get", "work", "--scope", "nope"], "stderr"),
        ]
    );
}

/// The reads [`off_a_hit_a_stdout_that_fails_after_a_byte_leaves_out_only_the_event`]
/// writes to a stdout that takes one byte: an echo alone, an echo with a stderr line
/// after it, and one that runs `git`.
const PARTLY_CASES: [Case; 3] = [
    case(&["config", "get", "work.max_commits"]),
    case(&["config", "get", "work.max_commits", "--hive", "wd"]),
    at_dir(&["worktree", "path", "--bead", "wd-1"], REPO),
];

/// Why every recognised operation but the passthrough delegates, before its port runs,
/// when the payload's exit words are not ones the shim can give.
const UNMEASURED: &str =
    "an interpreter, locale or PYTHON* variable whose exit words the shim cannot give";

/// Off a hit, with no banner: a stdout that takes one byte and then fails with `EFBIG` (a
/// file at its size limit). Python's echo raises past click to its boundary handler: the
/// timestamped `cli_command_error` event, `✗ OSError: [Errno 27] File too large`, the
/// interpreter's two lines for the stdout it cannot flush at exit, status 120. The native
/// answer is every line but the event, byte for byte, and the same status: the residual
/// that needs operator acceptance (review of bh-6f57nv, round 2), any error other than
/// `EPIPE` on stdout after a byte reached either stream. Under a locale that is not
/// UTF-8, or with a payload on an unmeasured interpreter (3.13), the exit's words are not
/// the shim's to give: each read delegates before its port runs, starting neither `bd`
/// nor `git`.
#[test]
fn off_a_hit_a_stdout_that_fails_after_a_byte_leaves_out_only_the_event() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = plain_world("offhit-efbig", OFFHIT_BD);
    let ask = Ask {
        limit: Limit::OneByte,
        writes: Writes::Never,
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, FLEET, &PARTLY_CASES, &[], &ask);
    let python = at(&report, "efbig_stdout").as_array().unwrap();
    assert_eq!(python.len(), PARTLY_CASES.len());
    let run = |c: &Case| json!({"argv": c.argv, "cwd": world.text(c.cwd)});
    let latin = with_var(&world, "LANG", "en_US.ISO-8859-1");
    let unmeasured_site = world.text("payload/lib/python3.13/site-packages");
    let mut runs: Vec<Value> = PARTLY_CASES.iter().map(run).collect();
    for c in &PARTLY_CASES {
        let with = |key: &str, value: Value| {
            let mut changed = run(c);
            changed.as_object_mut().unwrap().insert(key.into(), value);
            changed
        };
        runs.extend([
            with("env", json!(latin)),
            with("purelib", json!(unmeasured_site)),
        ]);
    }
    let native = native_runs_in_a_child_with(&world, &report, &runs, &world.env(), false, true);
    let (answered, unmeasured) = native.split_at(PARTLY_CASES.len());
    let reported = "\u{2717} OSError: [Errno 27] File too large\n";
    for ((case, python), ours) in PARTLY_CASES.iter().zip(python).zip(answered) {
        let stdout = at(python, "stdout").as_str().unwrap();
        let stderr = at(python, "stderr").as_str().unwrap();
        let (events, rest): (Vec<&str>, Vec<&str>) = stderr
            .split_inclusive('\n')
            .partition(|line| line.contains(COMMAND_ERROR_EVENT));
        assert_eq!(at(python, "code"), &json!(120), "{case:?}: Python {python}");
        assert_eq!(stdout.len(), 1, "{case:?}: Python {python}");
        assert_eq!(events.len(), 1, "{case:?}: Python {stderr:?}");
        let rest = rest.concat();
        assert!(rest.starts_with(reported), "{case:?}: Python {stderr:?}");
        assert!(
            rest.ends_with("\nOSError: [Errno 27] File too large\n"),
            "{case:?}: Python {stderr:?}"
        );
        assert_eq!(
            at(ours, "partly_out"),
            &json!({"stdout": stdout, "stderr": rest, "code": 120}),
            "{case:?}: native {ours}"
        );
    }
    assert_eq!(unmeasured.len(), 2 * PARTLY_CASES.len());
    for ours in unmeasured {
        assert_eq!(
            ours,
            &json!({"delegated": UNMEASURED, "bd_runs": [0, 0, 0, 0], "git_runs": [0, 0, 0, 0]}),
        );
    }
}

/// A `git` that may record its runs (a `GIT_TRACE*` target, or configuration given
/// through the environment) has every port that would run `git` and could still delegate
/// after it delegate before it starts (review of bh-rl4txx, item b); so does a `GIT_*`
/// variable that changes which repository `worktree path` finds. Nothing is started.
#[test]
fn a_git_that_may_trace_delegates_before_git_runs() {
    let world = plain_world("gittrace", OFFHIT_BD);
    // The payload is never asked: every decision delegates before any process.
    let report =
        json!({"package": world.text("cwd"), "purelib": "/e/lib/python3.12/site-packages"});
    let trace = world.text("trace.json");
    let mut runs = Vec::new();
    for (var, value) in [
        ("GIT_TRACE2_EVENT", trace.as_str()),
        ("GIT_TRACE", "1"),
        ("GIT_CONFIG_COUNT", "0"),
    ] {
        for (argv, cwd) in [
            (&["worktree", "path", "--bead", "wd-1"][..], REPO),
            (&["hive", "context"], REPO),
            (&["work", "list"], REPO),
            (&["work", "list", "--hive", "wd"], "cwd"),
            (&["work", "brief", "wd-1"], REPO),
        ] {
            runs.push(json!({"argv": argv, "cwd": world.text(cwd),
                             "env": with_var(&world, var, value)}));
        }
    }
    runs.push(
        json!({"argv": ["worktree", "path", "--bead", "wd-1"], "cwd": world.text(REPO),
                     "env": with_var(&world, "GIT_DIR", &world.text("cwd"))}),
    );
    let native = native_runs_in_a_planted_child(&world, &report, &runs);
    for (run, ours) in runs.iter().zip(&native) {
        assert!(ours.get("delegated").is_some(), "{run}: {ours}");
        assert_eq!(
            (at(ours, "bd_runs"), at(ours, "git_runs")),
            (&json!([0, 0, 0, 0]), &json!([0, 0, 0, 0])),
            "{run}: {ours}"
        );
    }
    assert!(!Path::new(&trace).exists());
}

/// The reads that start `git` (`rev-parse --show-toplevel`) to find the working
/// directory's hive, in a hive's checkout, in a managed worktree and outside every hive.
const GIT_FIRST_READS: [Case; 8] = [
    at_dir(&["worktree", "path", "--bead", "wd-1"], REPO),
    at_dir(
        &["worktree", "path", "--bead", "wd-1"],
        "wts/github/planted/widgets/wd-1",
    ),
    case(&["worktree", "path", "--bead", "wd-1"]),
    at_dir(&["work", "list", "--status", "both"], REPO),
    at_dir(&["work", "issue", "wd-1"], REPO),
    at_dir(&["work", "brief", "wd-1"], REPO),
    at_dir(&["hive", "context"], REPO),
    at_dir(&["hive", "context", "--hook-json"], REPO),
];

/// A `git` on `PATH` that cannot be started (review of bh-6f57nv, B2). The payload's
/// `run.run` turns only a missing binary (`FileNotFoundError`) into exit 127; a `git`
/// that is there but not executable (`EACCES`) or not a program (`ENOEXEC`) raises,
/// and the payload reports it (`✗ PermissionError: ...`, exit 1). So `worktree path`
/// (in a hive's checkout, in a managed worktree, outside every hive), the `bd` forwards
/// and `work brief` delegate there, having started neither `bd` nor `git`; `hive
/// context` swallows every failure, and answers Python's silent exit 0.
#[test]
fn a_git_that_cannot_be_started_delegates_where_the_payload_raises() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let mut kinds = vec![(
        "noexec",
        0o644,
        "#!/bin/sh\nexit 0\n",
        "PermissionError: [Errno 13] Permission denied",
    )];
    // `ENOEXEC` as measured on Linux, where the spawn reports it; a libc whose spawn
    // runs such a file through `/bin/sh` is not covered (`docs/NATIVE.md`, residuals).
    if cfg!(target_os = "linux") {
        kinds.push((
            "badexec",
            0o755,
            "not a program\n",
            "OSError: [Errno 8] Exec format error",
        ));
    }
    for (name, mode, program, raised) in kinds {
        let world = plain_world(&format!("git-{name}"), OFFHIT_BD);
        // The only `git` on PATH is this one; `bd` is the planted one.
        let only = world.root.join("only");
        fs::create_dir_all(&only).unwrap();
        fs::copy(world.root.join("bin/bd"), only.join("bd")).unwrap();
        fs::write(only.join("git"), program).unwrap();
        fs::set_permissions(only.join("git"), fs::Permissions::from_mode(mode)).unwrap();
        let env: Vec<(String, String)> = world
            .env()
            .into_iter()
            .map(|(k, v)| match k.as_str() {
                "PATH" => (k, world.text("only")),
                _ => (k, v),
            })
            .collect();
        let ask = Ask {
            env: Some(env.clone()),
            writes: Writes::Never,
            ..Ask::default()
        };
        let report = oracle_asking(&root, &world, FLEET, &GIT_FIRST_READS, &[], &ask);
        let python = at(&report, "served").as_array().unwrap().clone();
        let runs: Vec<Value> = GIT_FIRST_READS
            .iter()
            .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd), "env": env}))
            .collect();
        let native = native_runs_in_a_child(&world, &report, &runs, &env, false);
        for ((case, python), ours) in GIT_FIRST_READS.iter().zip(&python).zip(&native) {
            if case.argv.first() == Some(&"hive") {
                assert_eq!(
                    python,
                    &json!({"stdout": "", "stderr": "", "code": 0}),
                    "{name} {case:?}"
                );
                assert_eq!(
                    (at(ours, "stdout"), at(ours, "stderr"), at(ours, "code")),
                    (&json!(""), &json!(""), &json!(0)),
                    "{name} {case:?}: {ours}"
                );
                continue;
            }
            assert_eq!(at(python, "code"), &json!(1), "{name} {case:?}: {python}");
            assert!(
                at(python, "stderr").as_str().unwrap().contains(raised),
                "{name} {case:?}: {python}"
            );
            assert_eq!(
                ours.get("delegated"),
                Some(&json!(
                    "a git that cannot be started, and is there (the payload raises)"
                )),
                "{name} {case:?}: {ours}"
            );
            assert_eq!(
                (at(ours, "bd_runs"), at(ours, "git_runs")),
                (&json!([0, 0, 0, 0]), &json!([0, 0, 0, 0])),
                "{name} {case:?}"
            );
        }
    }
}

/// The words of a failed write ([`raised_for_conformance`]) are the `OSError` the
/// payload's interpreter raises for each errno: the subclass its errno selects, then
/// `[Errno <n>] <strerror>`. The two the shim does not word are a buffered write's own
/// (`EAGAIN`, `EINTR`).
#[test]
fn a_failed_write_is_worded_as_the_payloads_interpreter_raises_it() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let world = plain_world("raised", OFFHIT_BD);
    let errnos: Vec<i32> = (1..=140).collect();
    let ask = Ask {
        writes: Writes::Never,
        errnos: errnos.clone(),
        ..Ask::default()
    };
    let report = oracle_asking(&root, &world, FLEET, &[], &[], &ask);
    let raised = at(&report, "raised");
    let mut unworded = Vec::new();
    for errno in errnos {
        let python = at(raised, &errno.to_string()).as_str().unwrap();
        match raised_for_conformance(errno) {
            Some(ours) => assert_eq!(ours, python, "errno {errno}"),
            None => unworded.push(python.to_string()),
        }
    }
    assert_eq!(unworded.len(), 2, "{unworded:?}");
    assert!(
        unworded
            .iter()
            .all(|python| python.starts_with("BlockingIOError: ")
                || python.starts_with("InterruptedError: ")),
        "{unworded:?}"
    );
}

// ---- The audit's tables in docs/NATIVE.md are the tested ones
// --------------------------

/// The part of `doc` under the `## <heading>` line, up to the next `## ` heading.
fn section<'a>(doc: &'a str, heading: &str) -> &'a str {
    let start = doc
        .find(&format!("\n## {heading}"))
        .unwrap_or_else(|| panic!("docs/NATIVE.md has no `## {heading}`"));
    let rest = doc.get(start + 1..).unwrap();
    let end = rest
        .get(3..)
        .and_then(|r| r.find("\n## "))
        .map_or(rest.len(), |at| at + 3);
    rest.get(..end).unwrap()
}

/// The first cell of each table row of `text` (backticks dropped), with the whole row.
fn table_rows(text: &str) -> Vec<(String, String)> {
    text.lines()
        .filter(|line| line.starts_with("| ") && !line.starts_with("| ---"))
        .map(|line| {
            let first = line
                .trim_start_matches("| ")
                .split(" | ")
                .next()
                .unwrap_or_default();
            (first.replace('`', ""), line.replace('`', ""))
        })
        .collect()
}

/// `docs/NATIVE.md` names every native-owned operation (and `--version`) once in its
/// per-op audit, with the delegation reasons the tests above hold the ops to, and lists
/// every section 6 row with what each side does there.
#[test]
fn the_audit_tables_in_the_docs_are_the_tested_ones() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let doc = fs::read_to_string(root.join("docs/NATIVE.md")).unwrap();
    let audit = section(&doc, "Per-op audit");
    let ops: Vec<String> = table_rows(audit).into_iter().map(|(op, _)| op).collect();
    for op in beadhive::catalog::native_owned()
        .iter()
        .copied()
        .chain(["--version"])
    {
        let named = ops
            .iter()
            .filter(|cell| {
                cell.split(|c: char| !(c.is_ascii_alphanumeric() || c == '.' || c == '-'))
                    .any(|word| word == op)
            })
            .count();
        assert_eq!(named, 1, "the per-op audit names {op} once: {ops:?}");
    }
    for reason in [
        subset::PAYLOAD_OUTSIDE,
        ORDERED,
        NON_INTEGER,
        entry::WIDE_INTEGER,
        "not native-owned",
        "the fleet layer may take part (an HQ checkout exists)",
        // `pyio::UNWRITTEN`: `--version`'s one delegation, after the decision.
        "a write that failed before any byte was written, in words the shim cannot give",
        UNMEASURED,
    ] {
        assert!(audit.contains(reason), "the per-op audit names {reason:?}");
    }
    let rows = table_rows(section(&doc, "Section 6"));
    for row in section_6_rows() {
        let (_, line) = rows
            .iter()
            .find(|(name, _)| name.starts_with(row.name))
            .unwrap_or_else(|| panic!("docs/NATIVE.md has no section 6 row {:?}", row.name));
        let python = match row.python_hits {
            Some(true) => "| hits",
            Some(false) => "| reads live",
            None => "| not run",
        };
        assert!(line.contains(python), "{}: {line}", row.name);
        match row.native {
            None => assert!(line.ends_with("| answers |"), "{}: {line}", row.name),
            Some(reason) => assert!(
                line.contains(reason) || line.contains("delegates: the same"),
                "{}: {line}",
                row.name
            ),
        }
    }
}

// ---- the unpublished-state line (bh-hoxky7.3)
// ------------------------------------------------

mod unpublished_line {
    use super::*;

    /// The planted clock as the push log and the markers spell it: `NOW - age` seconds,
    /// for an `age` under a day (`NOW` is 1970-01-12T13:46:40Z).
    fn stamp(age: u64) -> String {
        let at = 13 * 3600 + 46 * 60 + 40 - age;
        format!(
            "1970-01-12T{:02}:{:02}:{:02}+00:00",
            at / 3600,
            at / 60 % 60,
            at % 60
        )
    }

    fn pushed(age: u64, store: &str) -> String {
        format!(
            "{} pid=7 ✓ state pushed in 1.2s for /planted (close) waited=0.0s store={store}\n",
            stamp(age)
        )
    }

    fn failed(age: u64, store: &str) -> String {
        format!(
            "{} pid=7 ⚠ state push failed after 1.2s for /planted (close) waited=0.0s \
             store={store}: planted error\n",
            stamp(age)
        )
    }

    /// Native's two refusals over the push state: Python would print the line, and it
    /// cannot tell whether Python would.
    const MAY_PRINT: &str = "unpublished state Python's startup may report";
    const UNJUDGED: &str = "a push log or marker the reader cannot judge as Python does";

    /// What the lookup does with a planted push state.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    enum Outcome {
        /// Python prints no line, and native answers with its bytes.
        Answers,
        /// Python prints the line, and native delegates.
        Reported,
        /// Python prints no line, but native cannot tell that it will not, and delegates.
        Doubt,
    }

    /// The push log and the markers of one row.
    struct PushState {
        name: &'static str,
        log: Option<Vec<u8>>,
        markers: Vec<(&'static str, String)>,
        outcome: Outcome,
    }

    fn row(
        name: &'static str,
        log: Option<String>,
        markers: &[(&'static str, f64)],
        outcome: Outcome,
    ) -> PushState {
        PushState {
            name,
            log: log.map(String::into_bytes),
            markers: markers
                .iter()
                .map(|(store, age)| (*store, format!("{{\"since\": {}}}", NOW - age)))
                .collect(),
            outcome,
        }
    }

    const PUSH_LOG_TAIL: usize = 256 * 1024;

    /// What native takes from Python's definition of the line (`state_unpublished`): a
    /// change on either side fails here, and the rows below fail on a change of the
    /// rule itself.
    #[test]
    fn the_rule_constants_are_pythons() {
        let Some(root) = checkout_root() else {
            return skipped();
        };
        let world = World::new("push-constants", "");
        let report = oracle(&root, &world, FLEET, &[], &[]);
        assert_eq!(
            at(&report, "unpublished"),
            &json!({
                "log": unpublished::LOG[1],
                "tail_bytes": unpublished::TAIL_BYTES,
                "marker_suffix": unpublished::MARKER_SUFFIX,
                "line": unpublished::PYTHON_LINE,
                "default_after_s": f64::from(unpublished::DEFAULT_AFTER_S),
                "writer_log": unpublished::LOG[1],
                "writer_marker_suffix": unpublished::MARKER_SUFFIX,
                "paths": [unpublished::LOG.join("/"), unpublished::MARKERS.join("/")],
            })
        );
        assert_eq!(u64::try_from(PUSH_LOG_TAIL), Ok(unpublished::TAIL_BYTES));
    }

    /// A log of more than the tail that is read: `head`, then lines of no interest, then
    /// `tail`. The cut falls inside `head`'s last line when `cut_in_head`, else after it.
    fn long_log(head: &str, tail: &str, cut_in_head: bool) -> String {
        let filler = "planted noise\n";
        let want = if cut_in_head {
            // The tail read starts a few bytes into `head`.
            PUSH_LOG_TAIL + 8
        } else {
            PUSH_LOG_TAIL + head.len() + 2 * filler.len()
        };
        let room = want - head.len() - tail.len();
        let mut middle = filler.repeat(room / filler.len() - 1);
        let rest = room - middle.len();
        middle.push_str(&"x".repeat(rest - 1));
        middle.push('\n');
        let log = format!("{head}{middle}{tail}");
        assert_eq!(cut_in_head, log.len() - PUSH_LOG_TAIL < head.len());
        log
    }

    /// The log of a row that plants one nothing can read.
    const UNREADABLE: &[u8] = b"\0unreadable";

    fn plant(world: &World, state: &PushState) {
        let log = world.root.join("bh/logs/state-push.log");
        let markers = world.root.join("bh/run/state-push");
        let _ = fs::remove_file(&log);
        let _ = fs::remove_dir(&log);
        let _ = fs::remove_dir_all(&markers);
        fs::create_dir_all(world.root.join("bh/logs")).unwrap();
        fs::create_dir_all(&markers).unwrap();
        match &state.log {
            // A directory under the log's name: nothing reads it, whoever runs the test.
            Some(bytes) if bytes.as_slice() == UNREADABLE => fs::create_dir(&log).unwrap(),
            Some(bytes) => fs::write(&log, bytes).unwrap(),
            None => {}
        }
        for (store, body) in &state.markers {
            fs::write(markers.join(format!("{store}.flush.json")), body).unwrap();
        }
    }

    /// Plants each row, serves `config get` from one entry on Python, and holds native to
    /// it on the same files: stdout, stderr and exit status where it answers, and a
    /// delegation where Python prints the line.
    fn push_states_answer_as_python_does(name: &str, rows: &[PushState]) {
        let Some(root) = checkout_root() else {
            return skipped();
        };
        let world = World::new(name, "");
        let env = world.env();
        let cases = [case(&["config", "get", "work.max_commits"])];
        let first = oracle(&root, &world, FLEET, &cases, std::slice::from_ref(&env));
        python_wrote_an_answerable_entry(&first, &env, &cases);
        let ask = Ask {
            writes: Writes::Never,
            ..Ask::default()
        };
        let mut problems = Vec::new();
        for state in rows {
            plant(&world, state);
            let report = oracle_asking(&root, &world, FLEET, &cases, &[], &ask);
            let python = at(&report, "served").get(0).unwrap().clone();
            assert_eq!(at(&python, "code"), &json!(0), "{}: {python}", state.name);
            let stderr = at(&python, "stderr").as_str().unwrap();
            let prints = stderr.contains("state unpublished since");
            if prints != (state.outcome == Outcome::Reported) {
                problems.push(format!("{}: Python's stderr is {stderr:?}", state.name));
            }
            let got = native(&world, &first, &cases[0], NOW);
            match (state.outcome, got) {
                (Outcome::Answers, Ok((stdout, errors, code))) => {
                    let got = (
                        String::from_utf8(stdout).unwrap(),
                        String::from_utf8(errors).unwrap(),
                        i64::from(code),
                    );
                    let want = (
                        at(&python, "stdout").as_str().unwrap().to_string(),
                        stderr.to_string(),
                        at(&python, "code").as_i64().unwrap(),
                    );
                    if got != want {
                        problems.push(format!("{}: native {got:?} != {want:?}", state.name));
                    }
                }
                (Outcome::Reported, Err(MAY_PRINT | UNJUDGED))
                | (Outcome::Doubt, Err(UNJUDGED)) => {}
                (outcome, got) => problems.push(format!(
                    "{}: expected {outcome:?}, native {:?}",
                    state.name,
                    got.map(|_| "answered")
                )),
            }
        }
        assert!(problems.is_empty(), "{}", problems.join("\n"));
    }

    /// The acceptance's failure rows: a later success clears a store, the latest failure
    /// of any store is reported once it is as old as Python's threshold (600 s: two 5
    /// m intervals) and not a second younger.
    #[test]
    fn a_push_failure_delegates_only_while_python_would_report_it() {
        use Outcome::{Answers, Reported};
        push_states_answer_as_python_does(
            "push-failures",
            &[
                row(
                    "old failure, later success",
                    Some(failed(9000, "ab") + &pushed(8000, "ab")),
                    &[],
                    Answers,
                ),
                row(
                    "latest is an old failure",
                    Some(failed(9000, "ab")),
                    &[],
                    Reported,
                ),
                row(
                    "another store's success clears nothing",
                    Some(failed(9000, "ab") + &pushed(8000, "cd")),
                    &[],
                    Reported,
                ),
                row(
                    "a failure at the threshold",
                    Some(failed(600, "ab")),
                    &[],
                    Reported,
                ),
                row(
                    "a failure a second younger",
                    Some(failed(599, "ab")),
                    &[],
                    Answers,
                ),
                row(
                    "a streak counts from its first failure",
                    Some(failed(900, "ab") + &failed(5, "ab")),
                    &[],
                    Reported,
                ),
                row(
                    "a success ends the streak a young failure follows",
                    Some(failed(900, "ab") + &pushed(700, "ab") + &failed(5, "ab")),
                    &[],
                    Answers,
                ),
            ],
        );
    }

    /// The marker rows, and the log missing or empty.
    #[test]
    fn a_pending_marker_delegates_only_while_python_would_report_it() {
        use Outcome::{Answers, Reported};
        push_states_answer_as_python_does(
            "push-markers",
            &[
                row("a young marker, no log", None, &[("ab", 599.0)], Answers),
                row("an old marker, no log", None, &[("ab", 600.0)], Reported),
                row("no log, no marker", None, &[], Answers),
                row("an empty log", Some(String::new()), &[], Answers),
                row(
                    "an empty log, an old marker",
                    Some(String::new()),
                    &[("ab", 9000.0)],
                    Reported,
                ),
                row(
                    "an old marker a later success covers",
                    Some(pushed(100, "ab")),
                    &[("ab", 9000.0)],
                    Answers,
                ),
                row(
                    "an old marker newer than the last success",
                    Some(pushed(9500, "ab")),
                    &[("ab", 9000.0)],
                    Reported,
                ),
                row(
                    "a success of another store covers nothing",
                    Some(pushed(100, "cd")),
                    &[("ab", 9000.0)],
                    Reported,
                ),
            ],
        );
    }

    /// A failed push written before the store key was added: `_LINE` needs ` store=`, so
    /// Python reads nothing from it, and native skips it wherever it stands. A damaged
    /// line of any other shape is still doubt.
    #[test]
    fn a_failure_line_without_a_store_is_skipped_as_python_skips_it() {
        use Outcome::{Answers, Doubt, Reported};
        let old = |age: u64| {
            format!(
                "{} pid=7 ⚠ state push failed after 1.2s for /planted (close): planted error\n",
                stamp(age)
            )
        };
        let around = |line: String| old(9500) + &line + &old(8000);
        push_states_answer_as_python_does(
            "push-storeless",
            &[
                row(
                    "old lines alone",
                    Some(old(9500) + &old(8000)),
                    &[],
                    Answers,
                ),
                row(
                    "around a failure of this store",
                    Some(around(failed(9000, "ab"))),
                    &[],
                    Reported,
                ),
                row(
                    "around a failure of another store",
                    Some(around(failed(9000, "cd")) + &pushed(100, "ab")),
                    &[],
                    Reported,
                ),
                row(
                    "around a success of this store after its failure",
                    Some(failed(9800, "ab") + &around(pushed(100, "ab"))),
                    &[],
                    Answers,
                ),
                row(
                    "around a young failure",
                    Some(around(failed(5, "cd"))),
                    &[],
                    Answers,
                ),
                row(
                    "an old line covers no marker",
                    Some(old(100)),
                    &[("ab", 9000.0)],
                    Reported,
                ),
                row(
                    "an old line cut at the start of what is read",
                    Some(long_log(&old(9000), &pushed(100, "cd"), true)),
                    &[],
                    Answers,
                ),
                row(
                    "a damaged store key",
                    Some(old(9500) + &failed(9000, "zz")),
                    &[],
                    Doubt,
                ),
                row(
                    "a damaged stamp and no store",
                    Some(format!("x {}", old(9000))),
                    &[],
                    Doubt,
                ),
                row(
                    "an old line not finished",
                    Some(old(9000).trim_end().to_string()),
                    &[],
                    Doubt,
                ),
            ],
        );
    }

    /// What cannot be judged, and the edges of the part of the log that is read: Python
    /// drops the first line of a tail that does not start the file, and never sees
    /// what is before.
    #[test]
    fn a_push_log_python_reads_otherwise_answers_as_python_or_delegates() {
        use Outcome::{Answers, Doubt, Reported};
        let torn = failed(9000, "ab");
        let torn = torn.get(..torn.len() - 20).unwrap().to_string();
        let other = "Traceback (most recent call last):\nnot a push line\n\n".to_string();
        push_states_answer_as_python_does(
            "push-edges",
            &[
                row(
                    "an unreadable log",
                    Some(String::from_utf8(UNREADABLE.to_vec()).unwrap()),
                    &[],
                    Doubt,
                ),
                PushState {
                    name: "a marker that is not JSON",
                    log: None,
                    markers: vec![("ab", "{".to_string())],
                    outcome: Doubt,
                },
                PushState {
                    name: "a marker time only Python reads",
                    log: None,
                    markers: vec![("ab", "{\"since\": \"9\"}".to_string())],
                    outcome: Reported,
                },
                row("lines that are no push outcome", Some(other), &[], Answers),
                row(
                    "a malformed failure line",
                    Some("yesterday ⚠ state push failed store=ab\n".to_string()),
                    &[],
                    Doubt,
                ),
                row(
                    "a log being written",
                    Some(pushed(100, "cd") + &torn),
                    &[],
                    Doubt,
                ),
                row(
                    "a line not finished yet",
                    Some(pushed(100, "cd") + "1970-01-12T"),
                    &[],
                    Doubt,
                ),
                row(
                    "the failure is cut at the start of what is read",
                    Some(long_log(&failed(9000, "ab"), &pushed(100, "cd"), true)),
                    &[],
                    Answers,
                ),
                row(
                    "the failure lies before what is read",
                    Some(long_log(&failed(9000, "ab"), &pushed(100, "cd"), false)),
                    &[],
                    Answers,
                ),
                row(
                    "an old failure before, a young one inside",
                    Some(long_log(&failed(9000, "ab"), &failed(5, "ab"), false)),
                    &[],
                    Answers,
                ),
                row(
                    "a success cut at the start covers no marker",
                    Some(long_log(&pushed(100, "ab"), &pushed(100, "cd"), true)),
                    &[("ab", 9000.0)],
                    Reported,
                ),
                row(
                    "a carriage return splits lines",
                    Some(format!("git: 10%\r{}", failed(9000, "ab"))),
                    &[],
                    Reported,
                ),
            ],
        );
    }
}

/// The names each row of the audited-sections table gives, split as `subset` splits its
/// lists: top level, `work`, a hive entry, a hive's `work`. The `hive.sync`, `furnish`
/// and `kind` rows have rules of their own, not lists.
#[test]
fn the_audited_sections_table_names_what_the_subset_sets_aside() {
    let Some(root) = checkout_root() else {
        return skipped();
    };
    let doc = fs::read_to_string(root.join("docs/NATIVE.md")).unwrap();
    let (_, table) = doc.split_once("\n### The audited sections").unwrap();
    let table = table.split("\n## ").next().unwrap();
    let mut listed: [BTreeSet<&str>; 4] = Default::default();
    let mut ruled = 0;
    for row in table
        .lines()
        .filter(|line| line.starts_with("| `") || line.starts_with("| a hive's"))
    {
        let cell = row.trim_start_matches("| ").split(" | ").next().unwrap();
        if ["`hive.sync`", "a hive's `furnish`", "a hive's `kind`"]
            .iter()
            .any(|rule| cell.starts_with(rule))
        {
            ruled += 1;
            continue;
        }
        for part in cell.split("; ") {
            let in_hive = part.starts_with("a hive's ");
            // The backticked names are the odd pieces.
            for name in part.split('`').skip(1).step_by(2) {
                let (in_work, name) = match name.strip_prefix("work.") {
                    Some(key) => (true, key),
                    None => (false, name),
                };
                let list = usize::from(in_hive) * 2 + usize::from(in_work);
                listed.get_mut(list).unwrap().insert(name);
            }
        }
    }
    assert_eq!(ruled, 4, "hive.sync twice, furnish, kind: {table}");
    let code: [&[&str]; 4] = [
        &subset::AUDITED_TOP,
        &subset::AUDITED_WORK,
        &subset::AUDITED_HIVE,
        &subset::AUDITED_HIVE_WORK,
    ];
    for (documented, audited) in listed.iter().zip(code) {
        assert_eq!(
            documented,
            &audited.iter().copied().collect::<BTreeSet<_>>()
        );
    }
}
