//! The native schema-2 effective-config entry reader against its oracle, the Python
//! payload (bh-rl4txx; Rust ADR Decision 9).
//!
//! A planted trusted `hq.route: api` host: a temp `HOME` and `BH_HOME`, a host
//! `config.yaml` with an `hq` section (outside the strict native subset, R6), an HQ
//! checkout directory (R4), a learned fleet authority mode (R5), an owner-only restore
//! floor and a complete setup cache. The helper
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
//! echo: `click.echo` strips `ESC [ [;?0-9]* <letter>` off a pipe and nothing else. A
//! fleet `hq.authority_anchor` holding an escape (a CSI sequence; an OSC and CSI mix) has
//! `config get` of it, with and without `--hive`, delegate where Python prints the
//! stripped text; one holding every other control character answers byte for byte.
//!
//! Nothing here reads the real home or the real cache: every path is under the temp
//! world, and the helper swaps its own environment for the planted one before it imports
//! the payload. Fail closed: no `uv`, or a helper that fails, fails. It does not run in a
//! `cargo package` tarball (no helper's environment there), which it says.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::ffi::OsString;
use std::fs;
use std::io::Write as _;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use beadhive::native::config::{entry, subset};
use beadhive::native::decide_for_conformance;
use serde_json::{json, Value};

const HELPER: &str = "crates/beadhive/tests/fixtures/effective_entry_oracle.py";

/// The planted clock: any fixed instant; both sides read it, nothing sleeps.
const NOW: f64 = 1_000_000.0;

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

/// The registered hive's checkout under `GIT_WORKSPACE`, a git repository.
const REPO: &str = "ws/github/planted/widgets";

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
        Self { root }
    }

    fn env(&self) -> Vec<(String, String)> {
        vec![
            ("HOME".into(), self.text("home")),
            ("BH_HOME".into(), self.text("bh")),
            ("PATH".into(), "/usr/bin:/bin".into()),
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
    let runs: Vec<Value> = cases
        .iter()
        .map(|c| json!({"argv": c.argv, "cwd": world.text(c.cwd)}))
        .collect();
    let spec = json!({
        "env": as_map(&world.env()),
        "cwd": world.text("cwd"),
        "now": NOW,
        "fleet": fleet,
        "runs": runs,
        "digest_envs": envs.iter().map(|e| as_map(e)).collect::<Vec<_>>(),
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

/// A `kind: hq` hive is the Factory HQ singleton the registry special-cases (its own
/// directory, left out of "every hive").
#[test]
fn a_factory_hq_hive_delegates_every_read_port() {
    let fleet = format!(
        "{FLEET}- provider: github\n  org: planted\n  repo: hqrepo\n  prefix: hq\n  kind: hq\n"
    );
    every_read_port_delegates(
        "kindhq",
        "",
        &fleet,
        &[(case(&["config", "get", "hives.hq.repo"]), 0)],
        subset::PAYLOAD_OUTSIDE,
    );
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

/// What `click.echo` gives up on: the reason a native echo delegates on an escape.
const ANSI_ESCAPE: &str = "an ANSI escape (click.echo strips it off a terminal)";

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
/// echo): Python serves `printed` for the string, plain and with `--hive`; the native
/// side delegates on an escape (`escaped`) and otherwise prints the same bytes. The whole
/// section answers either way.
fn an_hq_string_prints_as_click_echo_does(name: &str, anchor: &str, printed: &str, escaped: bool) {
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
        if escaped {
            assert_eq!(
                native(&world, &report, case, NOW),
                Err(ANSI_ESCAPE),
                "{name} {case:?}"
            );
        } else {
            answers_as_python(&world, &report, case, python);
        }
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
/// sequence off a pipe, so `a\e[b` prints `a`.
#[test]
fn an_hq_string_holding_a_csi_sequence_delegates() {
    an_hq_string_prints_as_click_echo_does("esc-csi", "a\\e[b", "a", true);
}

/// Plain text with a CSI reset, an OSC 8 hyperlink and private-mode CSIs: click strips
/// only `ESC [ [;?0-9]* <letter>`, so the OSC sequence and its string terminator (lone
/// escapes) survive. Either way the native side delegates.
#[test]
fn an_hq_string_mixing_osc_and_csi_sequences_delegates() {
    an_hq_string_prints_as_click_echo_does(
        "esc-osc",
        "plain\\e[0m \\e]8;;x\\e\\\\link\\e[2K\\e[?25l",
        "plain \u{1b}]8;;x\u{1b}\\link",
        true,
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
        false,
    );
}
