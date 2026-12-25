//! The schema-2 cross-process effective-config entry, read only (M4 tier 1, option (b) of
//! `docs/spikes/bh-bevbqq-native-fleet-options.md`; bh-rl4txx).
//!
//! On a trusted HQ host (`hq.route: api` or `sql`) Python keeps the effective config it
//! derived from a live, verified HQ read in
//! `<home>/state/hq-effective-config/<name>.json`, and since schema 2 (bh-dxg2hd) stamps
//! each entry with what a native reader needs to prove that Python, run instead, would
//! serve that same entry. The contract is `SHARED_EFFECTIVE_SCHEMA_DOC` in
//! `src/beadhive/config_store.py` (and `docs/HQ.md#config-cache-schema-2`). [`read`]
//! follows it all-or-nothing: a rule that does not hold is a refusal, and a refusal
//! delegates, so a native answer is never one Python would not give. In order:
//!
//! 1. **The native startup gate**, [`Env::startup_doubt`], re-checked first: the rules
//!    below are in addition to it.
//! 2. **Outright refusals from the environment**, before any entry is read: a variable
//!    set under another spelling of a name Python matches case-insensitively
//!    ([`EXACT_CASE_ENV`], compared after lower-casing as `str.lower` does),
//!    `BH_HQ_CONFIG_CACHE` off, and any legacy alias ([`REFUSING_ENV`]) set to a
//!    non-empty value.
//! 3. **The home and the directory**: the first non-empty `BH_HOME`, `WS_HOME`, else
//!    `~/.beadhive`, `~` expanded as `pathlib` does (an empty `HOME` is used as is; an
//!    unset one, which Python resolves through the password database, delegates). The
//!    entry directory must be this uid's real directory with no group or world bits. With
//!    no directory there is no entry ([`NO_ENTRY`]).
//! 4. **Startup Python would print on its own**: a telemetry overlay in the physical
//!    working directory or any directory above it, a pending `~/.ws` migration, `--help`,
//!    `-h`, `--dry-run`, `-V` or `--version` anywhere in argv, the setup gate (a gated
//!    verb needs `<home>/setup-state.json` saying `setup: true`), and the
//!    unpublished-state line (it delegates unless argv silences the line,
//!    `hive.sync.unpublished_after` is `off`, or neither the push log's tail nor the
//!    unpushed markers hold anything it could report).
//! 5. **The entry**: each `<32 hex>.json` file of the directory that is an owner-only
//!    regular file (opened `O_NOFOLLOW`, checked with `fstat`) and parses as a JSON
//!    object of schema 2 is a candidate. It verifies when it sits under the name Python's
//!    own reader computes (`sha256(code|host)[:32]`), is on the `api` or `sql` route in
//!    `trusted` mode, agrees with the route the effective config's `hq` section selects
//!    ([`route_holds`]), is not stale, its writer recorded `0` nudges, its payload is not
//!    editable, `env_sha256` is this environment's, the HOST file and every listed
//!    fleet-state input it names are still at their digests (an input it does not know
//!    refuses), the restore floor is the same owner-only bytes, the payload matches its
//!    digest, the clock is inside its window (at most 300 s), and `code` is the identity
//!    of the payload the shim would exec ([`code_identity`], recomputed from that
//!    payload, never from a path the entry names). The effective config must not turn
//!    telemetry on. A `sql` entry further needs its floor to be the one at
//!    `hq.sql.floor_path` and that floor's `head` to name the entry's revision, as
//!    Python's writer requires before it writes one.
//!
//! The payload is parsed with [`crate::wire::parse`]: an integer wider than 64 bits
//! refuses ([`WIDE_INTEGER`]) rather than reading as a float. What a hit answers with is
//! Python's own payload and the startup lines the entry recorded (the authority banner),
//! which go to stderr ahead of the command's own output. Whether a port may answer from
//! that payload at all is the loader's call ([`super::load_read`] holds it to the strict
//! subset, its `hq` section aside).
//!
//! It never writes: no entry, no floor, no state file, no directory (a test holds this
//! module to that).

use std::ffi::OsStr;
use std::fs::{self, File, Metadata};
use std::io::{Read, Seek, SeekFrom};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use rustix::fs::{Mode, OFlags};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};

use super::{absent, Paths, Refusal};
use crate::native::Env;

/// The entry directory under `<home>/state` (`config_store.SHARED_EFFECTIVE_DIR`).
pub const DIR: &str = "hq-effective-config";

/// The only schema a native reader answers from (`config_store.SHARED_EFFECTIVE_SCHEMA`).
pub const SCHEMA: u64 = 2;

/// `config_store.SHARED_EFFECTIVE_SELECTING_ENV`, in the order `env_sha256` hashes them.
pub const SELECTING_ENV: &[&str] = &[
    "BH_HOME",
    "WS_HOME",
    "BH_CONFIG",
    "WS_CONFIG",
    "BH_HQ",
    "WS_HQ",
    "HOME",
    "BH_HQ_ROUTE",
    "BH_HQ_AUTHORITY_MODE",
    "BH_HQ_AUTHORITY_ENFORCE",
    "BH_HQ_OPERATOR_SETTINGS",
    "BH_HQ_CONFIG_CACHE",
];

/// `config_store.SHARED_EFFECTIVE_EXACT_CASE_ENV`: the names read in their exact spelling
/// only (every alias of `config_paths.Env`, then every digested `BH_*` name).
pub const EXACT_CASE_ENV: &[&str] = &[
    "BH_HOME",
    "WS_HOME",
    "BH_CONFIG",
    "WS_CONFIG",
    "BH_HUB",
    "WS_HUB",
    "BH_HQ",
    "WS_HQ",
    "BH_CACHE",
    "WS_CACHE",
    "BH_WORKTREES",
    "WS_WORKTREES",
    "BH_DEBUG",
    "WS_DEBUG",
    "BH_BD_PASS_ENABLED",
    "WS_BD_PASS_ENABLED",
    "BH_GIT_PASS_ENABLED",
    "WS_GIT_PASS_ENABLED",
    "BH_SKIP_SETUP_CHECK",
    "WS_SKIP_SETUP_CHECK",
    "BH_IMAGE_MANIFEST",
    "BH_PLUGIN_DIR",
    "BH_OPENCODE_SKILLS_HOME",
    "BH_CLAUDE_HOME",
    "BH_CODEX_HOME",
    "BH_HARNESS",
    "BH_ROLE",
    "WS_ROLE",
    "BH_DEV",
    "WS_DEV",
    "BH_CREW",
    "WS_CREW",
    "BH_GENAI_MODEL",
    "WS_GENAI_MODEL",
    "BH_GENAI_SYSTEM",
    "WS_GENAI_SYSTEM",
    "BH_OBSERVALOOP_PROFILE",
    "WS_OBSERVALOOP_PROFILE",
    "BH_HQ_ROUTE",
    "BH_HQ_AUTHORITY_MODE",
    "BH_HQ_AUTHORITY_ENFORCE",
    "BH_HQ_OPERATOR_SETTINGS",
    "BH_HQ_CONFIG_CACHE",
];

/// `config_store.SHARED_EFFECTIVE_REFUSING_ENV`: the legacy aliases under which a reader
/// refuses whenever one is set to a non-empty value.
pub const REFUSING_ENV: &[&str] = &[
    "WS_HOME",
    "WS_CONFIG",
    "WS_HUB",
    "WS_HQ",
    "WS_CACHE",
    "WS_WORKTREES",
    "WS_DEBUG",
    "WS_BD_PASS_ENABLED",
    "WS_GIT_PASS_ENABLED",
    "WS_SKIP_SETUP_CHECK",
    "WS_ROLE",
    "WS_DEV",
    "WS_CREW",
    "WS_GENAI_MODEL",
    "WS_GENAI_SYSTEM",
    "WS_OBSERVALOOP_PROFILE",
];

/// The fleet-state inputs an entry lists (`config_store._native_input_paths`).
pub const INPUTS: &[&str] = &[
    "fleet_authority_mode",
    "fleet_trust_profile",
    "fleet_admission_policy",
];

/// Why a reader with no entry directory at all has nothing to read.
pub(crate) const NO_ENTRY: Refusal = "no effective-config entry directory";

const CACHE_VAR: &str = "BH_HQ_CONFIG_CACHE";
const CACHE_OFF: [&str; 4] = ["0", "off", "false", "no"];
/// `config_store.SHARED_EFFECTIVE_MAX_S`.
const MAX_WINDOW_S: f64 = 300.0;
/// `cli_root._SETUP_GATE_ALLOW`.
const SETUP_GATE_ALLOW: [&str; 5] = ["setup", "config", "doctor", "harness", "dep"];
const SETUP_STATE: &str = "setup-state.json";
/// argv tokens after which Python's startup prints something else (or nothing).
const CHANGES_STARTUP: [&str; 5] = ["--help", "-h", "--dry-run", "-V", "--version"];
/// argv tokens that silence the unpublished-state line
/// (`_warn_unpublished_state_best_effort`).
const SILENCES_UNPUBLISHED: [&str; 4] = ["--json", "-j", "--quiet", "-q"];
/// `state_unpublished.LOG_NAME` under `<home>/logs`, the tail it reads and the bytes
/// every failed-push line it could report holds.
const PUSH_LOG: [&str; 2] = ["logs", "state-push.log"];
const PUSH_LOG_TAIL: u64 = 256 * 1024;
const FAILED_PUSH: &str = "⚠ state push";
/// `state_unpublished.default_marker_dir` and `FLUSH_SUFFIX`.
const PUSH_MARKERS: [&str; 2] = ["run", "state-push"];
const PUSH_MARKER_SUFFIX: &str = ".flush.json";
/// `observaloop_env._ENV_REL` and `_LEGACY_ENV_REL`.
const TELEMETRY_OVERLAYS: [&str; 2] = [".bh/observability/otel.env", ".bh/otel.env"];
/// The writer keeps 16 entries and 8 verdict files; a directory far past that is doubt.
const MAX_DIR_FILES: usize = 256;
/// Larger than any entry or floor the writer produces.
const MAX_FILE_BYTES: u64 = 64 << 20;

/// What the reader takes from outside the environment: the wall clock and the payload
/// whose code an entry must match. The real ones unless a conformance test fixed them.
#[derive(Debug, Clone, Default)]
pub(crate) struct Inputs {
    now: Option<f64>,
    payload: Option<(PathBuf, PathBuf)>,
}

impl Inputs {
    /// The clock fixed at `now` and the payload at `package` (its resolved directory) and
    /// `purelib`.
    pub(crate) fn fixed(now: f64, package: &Path, purelib: &Path) -> Self {
        Self {
            now: Some(now),
            payload: Some((package.to_path_buf(), purelib.to_path_buf())),
        }
    }

    /// Python's `time.time()`.
    fn now(&self) -> Result<f64, Refusal> {
        match self.now {
            Some(now) => Ok(now),
            None => SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|since| since.as_secs_f64())
                .map_err(|_| "a wall clock before the epoch"),
        }
    }

    /// A directory of the payload the shim would exec that names the interpreter it runs
    /// on (`.../python3.<minor>/...`): the fixed `purelib`, else
    /// [`crate::payload_interpreter_dir`].
    pub(crate) fn payload_site(&self) -> Option<PathBuf> {
        match &self.payload {
            Some((_, purelib)) => Some(purelib.clone()),
            None => crate::payload_interpreter_dir(),
        }
    }

    /// The code identity of the payload the shim would exec.
    fn code(&self) -> Result<String, Refusal> {
        if let Some((package, purelib)) = &self.payload {
            return code_identity(package, purelib);
        }
        let site = crate::payload_site_packages()
            .ok_or("no installed payload the shim would run as it is")?;
        let module = fs::canonicalize(site.join("beadhive").join("config_store.py"))
            .map_err(|_| "a payload without its config module")?;
        let package = module.parent().ok_or("a payload without a package")?;
        code_identity(package, &site)
    }
}

/// A verified entry: the effective config Python, run instead, would serve, and the
/// startup lines it would print first.
#[derive(Debug)]
pub(crate) struct Hit {
    pub(crate) paths: Paths,
    pub(crate) doc: Value,
    pub(crate) stderr: Vec<u8>,
}

/// Reads the entry for a command whose top-level word is `verb` and whose whole argv is
/// `argv`, in `env` and the physical working directory `cwd`, or says why not.
pub(crate) fn read(
    env: &Env,
    cwd: &Path,
    verb: &str,
    argv: &[String],
    inputs: &Inputs,
) -> Result<Hit, Refusal> {
    if let Some(doubt) = env.startup_doubt() {
        return Err(doubt);
    }
    refuse_outright(env)?;
    let home = home(env)?;
    let dir = home.join("state").join(DIR);
    match dir.symlink_metadata() {
        Err(error) if absent(error.kind()) => return Err(NO_ENTRY),
        Err(_) => return Err("an entry directory the reader cannot probe"),
        Ok(meta) if !owner_only(&meta, true) => {
            return Err("an entry directory that is not this uid's, a symlink, or open to others")
        }
        Ok(_) => {}
    }
    no_telemetry_overlay(cwd)?;
    no_home_migration(env)?;
    if argv.iter().any(|a| CHANGES_STARTUP.contains(&a.as_str())) {
        return Err("--help, -h, --dry-run or --version, which change what startup prints");
    }
    if !SETUP_GATE_ALLOW.contains(&verb) {
        setup_complete(&home, env)?;
    }
    let (doc, lines, host_path) = scan(&dir, &env_digest(env), inputs)?;
    telemetry_off(&doc)?;
    if !argv
        .iter()
        .any(|a| SILENCES_UNPUBLISHED.contains(&a.as_str()))
    {
        nothing_unpublished(&home, &doc)?;
    }
    let stderr: Vec<u8> = lines
        .iter()
        .flat_map(|l| [l.as_bytes(), b"\n"])
        .flatten()
        .copied()
        .collect();
    if !stderr.is_ascii() && !env.utf8_locale() {
        return Err("a non-ASCII startup line under a non-UTF-8 locale");
    }
    let home_given = ["BH_HOME", "WS_HOME"]
        .iter()
        .any(|name| env.get(name).is_some_and(|v| !v.is_empty()));
    let hq = match env
        .text("BH_HQ")
        .map_err(|()| "a BH_HQ that is not UTF-8")?
    {
        Some(value) => expand_user(value, env)?,
        None => home.join("hq"),
    };
    Ok(Hit {
        paths: Paths {
            home,
            config: host_path,
            hq,
            home_given,
        },
        doc,
        stderr,
    })
}

/// `env_sha256`: one `NAME=value\n` (the raw value bytes, empty included) or `NAME\n`
/// (unset) line per [`SELECTING_ENV`] name, in order, hashed. For the conformance test.
#[doc(hidden)]
#[must_use]
pub fn env_digest_of(vars: &[(std::ffi::OsString, std::ffi::OsString)]) -> String {
    env_digest(&Env::from_vars(vars.to_vec()))
}

fn env_digest(env: &Env) -> String {
    let mut hasher = Sha256::new();
    for name in SELECTING_ENV {
        hasher.update(name.as_bytes());
        if let Some(value) = env.get(name) {
            hasher.update(b"=");
            hasher.update(value.as_bytes());
        }
        hasher.update(b"\n");
    }
    hex(&hasher.finalize())
}

/// `config_store._code_identity` over the payload whose resolved package directory is
/// `package` and whose interpreter's `purelib` is `purelib`: the sha256 of the sorted
/// `|`-joined parts, which are the package directory, one
/// `<path>:<st_size>:<st_mtime_ns>` per `*.py` below it (`os.scandir` paths, `lstat`;
/// symlinked directories are not followed and `__pycache__` is skipped), and
/// `<realpath(purelib)>:<st_mtime_ns>`.
///
/// # Errors
///
/// Anything Python's walk would fail on (it then caches nothing), and a name that is not
/// UTF-8.
pub fn code_identity(package: &Path, purelib: &Path) -> Result<String, Refusal> {
    const WALK: Refusal = "a payload tree the reader cannot walk";
    let root = fs::canonicalize(package).map_err(|_| WALK)?;
    let mut parts = vec![utf8(&root)?.to_string()];
    let mut pending = vec![root];
    while let Some(dir) = pending.pop() {
        for item in fs::read_dir(&dir).map_err(|_| WALK)? {
            let item = item.map_err(|_| WALK)?;
            let name = item.file_name();
            let name = name
                .to_str()
                .ok_or("a payload file name that is not UTF-8")?;
            let path = dir.join(name);
            if item.file_type().map_err(|_| WALK)?.is_dir() {
                if name != "__pycache__" {
                    pending.push(path);
                }
            } else if py_source(name) {
                let meta = item.metadata().map_err(|_| WALK)?;
                parts.push(format!(
                    "{}:{}:{}",
                    utf8(&path)?,
                    meta.size(),
                    mtime_ns(&meta)
                ));
            }
        }
    }
    let purelib = fs::canonicalize(purelib).map_err(|_| WALK)?;
    let meta = fs::metadata(&purelib).map_err(|_| WALK)?;
    parts.push(format!("{}:{}", utf8(&purelib)?, mtime_ns(&meta)));
    parts.sort();
    Ok(hex(&Sha256::digest(parts.join("|").as_bytes())))
}

/// `str.endswith(".py")`: case-sensitive, as Python's walk is (`X.PY` is not source).
#[allow(clippy::case_sensitive_file_extension_comparisons)]
fn py_source(name: &str) -> bool {
    name.ends_with(".py")
}

fn utf8(path: &Path) -> Result<&str, Refusal> {
    path.to_str().ok_or("a payload path that is not UTF-8")
}

/// `st_mtime_ns`.
fn mtime_ns(meta: &Metadata) -> i128 {
    i128::from(meta.mtime()) * 1_000_000_000 + i128::from(meta.mtime_nsec())
}

fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write as _;
    bytes.iter().fold(String::with_capacity(64), |mut out, b| {
        let _ = write!(out, "{b:02x}");
        out
    })
}

fn sha256_hex(bytes: &[u8]) -> String {
    hex(&Sha256::digest(bytes))
}

/// Python's `str.isspace`: Unicode whitespace and the four ASCII separators Rust omits.
fn py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// The refusals the environment alone decides, before any entry is read.
fn refuse_outright(env: &Env) -> Result<(), Refusal> {
    for (name, value) in env.pairs() {
        let name = name.to_str().ok_or("a variable name that is not UTF-8")?;
        let lower = name.to_lowercase();
        let same = |n: &str| n.to_ascii_lowercase() == lower;
        if EXACT_CASE_ENV
            .iter()
            .find(|n| same(n))
            .is_some_and(|exact| name != *exact)
        {
            return Err("another spelling of a name Python matches case-insensitively");
        }
        if !value.is_empty() && REFUSING_ENV.iter().any(|n| same(n)) {
            return Err("a legacy WS_* alias Python warns about");
        }
    }
    if let Some(value) = env.get(CACHE_VAR) {
        let value = value
            .to_str()
            .ok_or("a BH_HQ_CONFIG_CACHE that is not UTF-8")?;
        if CACHE_OFF.contains(&value.trim_matches(py_space).to_lowercase().as_str()) {
            return Err("BH_HQ_CONFIG_CACHE turns the effective-config cache off");
        }
    }
    Ok(())
}

/// `config.home()`: the first non-empty `BH_HOME`, `WS_HOME`, else `~/.beadhive`.
fn home(env: &Env) -> Result<PathBuf, Refusal> {
    let mut chosen = None;
    for name in ["BH_HOME", "WS_HOME"] {
        if let Some(value) = env
            .text(name)
            .map_err(|()| "a home variable that is not UTF-8")?
        {
            chosen = Some(value);
            break;
        }
    }
    let home = expand_user(chosen.unwrap_or("~/.beadhive"), env)?;
    if !home.is_absolute() {
        return Err("a relative home (Python resolves it against the working directory)");
    }
    Ok(home)
}

/// `Path(value).expanduser()`: a leading `~` component becomes `os.path.expanduser("~")`,
/// which is `$HOME` with trailing slashes removed (`/` when nothing is left) whenever
/// `HOME` is set, even to the empty string. `~user`, and `~` with `HOME` unset, are the
/// password database's: delegate.
fn expand_user(value: &str, env: &Env) -> Result<PathBuf, Refusal> {
    let path = Path::new(value);
    let mut parts = path.components();
    match parts.next() {
        Some(Component::Normal(first)) if first.as_bytes().starts_with(b"~") => {
            if first != OsStr::new("~") {
                return Err("a `~user` path (Python asks the password database)");
            }
            let home = env
                .get("HOME")
                .ok_or("no HOME to expand `~` with (Python asks the password database)")?;
            let home = home.to_str().ok_or("a HOME that is not UTF-8")?;
            let trimmed = home.trim_end_matches('/');
            let expanded = if trimmed.is_empty() { "/" } else { trimmed };
            if expanded.starts_with('~') {
                return Err("a HOME Python cannot expand");
            }
            Ok(Path::new(expanded).join(parts.as_path()))
        }
        _ => Ok(path.to_path_buf()),
    }
}

/// A regular file (or, `dir`, a real directory) of this uid with no group or world bits.
fn owner_only(meta: &Metadata, dir: bool) -> bool {
    let kind = if dir { meta.is_dir() } else { meta.is_file() };
    // `st_mode & 0o077`, as the writer and Python's reader test it.
    #[allow(clippy::verbose_bit_mask)]
    let private = meta.mode() & 0o077 == 0;
    kind && private && meta.uid() == rustix::process::getuid().as_raw()
}

/// `config_store._owner_only_bytes`: the bytes of `path` when it is an [`owner_only`]
/// regular file, opened without following a final symlink and checked on the open
/// descriptor.
fn owner_only_bytes(path: &Path) -> Option<Vec<u8>> {
    let flags = OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC;
    let mut file = File::from(rustix::fs::open(path, flags, Mode::empty()).ok()?);
    let meta = file.metadata().ok()?;
    if !owner_only(&meta, false) || meta.len() > MAX_FILE_BYTES {
        return None;
    }
    let mut bytes = Vec::new();
    file.by_ref()
        .take(MAX_FILE_BYTES + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    (bytes.len() as u64 <= MAX_FILE_BYTES).then_some(bytes)
}

/// `config_store._file_digest`: the sha256 of `path`'s bytes, read through symlinks;
/// `None` when it is absent. Any other failure is doubt.
fn file_digest(path: &Path) -> Result<Option<String>, Refusal> {
    match fs::read(path) {
        Ok(bytes) => Ok(Some(sha256_hex(&bytes))),
        Err(error) if absent(error.kind()) => Ok(None),
        Err(_) => Err("an input file the reader cannot digest"),
    }
}

/// No per-worktree telemetry overlay startup would load into its environment: none in
/// `cwd` (the physical working directory, `getcwd`) or any directory above it.
fn no_telemetry_overlay(cwd: &Path) -> Result<(), Refusal> {
    for dir in cwd.ancestors() {
        for overlay in TELEMETRY_OVERLAYS {
            match dir.join(overlay).symlink_metadata() {
                Err(error) if absent(error.kind()) => {}
                Ok(_) => return Err("a worktree telemetry overlay startup would load"),
                Err(_) => return Err("a telemetry overlay path the reader cannot probe"),
            }
        }
    }
    Ok(())
}

/// No pending `~/.ws` home migration: with `BH_HOME` and `WS_HOME` each unset or empty,
/// `~/.ws` (followed through a symlink) is not a directory.
fn no_home_migration(env: &Env) -> Result<(), Refusal> {
    let given = |name: &str| env.get(name).is_some_and(|v| !v.is_empty());
    if given("BH_HOME") || given("WS_HOME") {
        return Ok(());
    }
    match fs::metadata(expand_user("~/.ws", env)?) {
        Ok(meta) if meta.is_dir() => Err("a ~/.ws home Python would migrate first"),
        Ok(_) => Ok(()),
        Err(error) if absent(error.kind()) => Ok(()),
        Err(_) => Err("a ~/.ws the reader cannot probe"),
    }
}

/// The setup gate passes without its bypass: `<home>/setup-state.json` is a JSON object
/// whose `setup` is `true`.
fn setup_complete(home: &Path, env: &Env) -> Result<(), Refusal> {
    const GATE: Refusal = "the setup gate may refuse (no setup cache saying setup: true)";
    let bytes = fs::read(home.join(SETUP_STATE)).map_err(|_| GATE)?;
    if !bytes.is_ascii() && !env.utf8_locale() {
        return Err("a non-ASCII setup cache under a non-UTF-8 locale");
    }
    match serde_json::from_slice::<Value>(&bytes) {
        Ok(Value::Object(cache)) if cache.get("setup") == Some(&Value::Bool(true)) => Ok(()),
        _ => Err(GATE),
    }
}

/// The effective config's `otel.enabled` is absent, `false` or `null`.
fn telemetry_off(doc: &Value) -> Result<(), Refusal> {
    match doc.get("otel") {
        None | Some(Value::Null) => Ok(()),
        Some(Value::Object(otel)) => match otel.get("enabled") {
            None | Some(Value::Null | Value::Bool(false)) => Ok(()),
            Some(_) => Err("telemetry on in the effective config (Python would start it)"),
        },
        Some(_) => Err("an otel section that is not a mapping"),
    }
}

/// Python's startup would print no unpublished-state line: the line is `off`, or nothing
/// it could report exists (no unpushed marker, no failed push in the push log's tail).
fn nothing_unpublished(home: &Path, doc: &Value) -> Result<(), Refusal> {
    const MAY_PRINT: Refusal = "unpublished state Python's startup may report";
    let off = doc
        .pointer("/hive/sync/unpublished_after")
        .and_then(Value::as_str)
        .is_some_and(|v| v.is_ascii() && v.trim_matches(py_space).eq_ignore_ascii_case("off"));
    if off {
        return Ok(());
    }
    match fs::read_dir(
        PUSH_MARKERS
            .iter()
            .fold(home.to_path_buf(), |p, s| p.join(s)),
    ) {
        Err(error) if absent(error.kind()) => {}
        Err(_) => return Err(MAY_PRINT),
        Ok(listing) => {
            for item in listing {
                let name = item.map_err(|_| MAY_PRINT)?.file_name();
                if name
                    .to_str()
                    .is_none_or(|n| n.ends_with(PUSH_MARKER_SUFFIX))
                {
                    return Err(MAY_PRINT);
                }
            }
        }
    }
    let mut log = match File::open(PUSH_LOG.iter().fold(home.to_path_buf(), |p, s| p.join(s))) {
        Err(error) if absent(error.kind()) => return Ok(()),
        Err(_) => return Err(MAY_PRINT),
        Ok(log) => log,
    };
    let size = log.metadata().map_err(|_| MAY_PRINT)?.len();
    log.seek(SeekFrom::Start(size.saturating_sub(PUSH_LOG_TAIL)))
        .map_err(|_| MAY_PRINT)?;
    let mut tail = Vec::new();
    log.read_to_end(&mut tail).map_err(|_| MAY_PRINT)?;
    if tail
        .windows(FAILED_PUSH.len())
        .any(|w| w == FAILED_PUSH.as_bytes())
    {
        return Err(MAY_PRINT);
    }
    Ok(())
}

/// A name the writer gives an entry: 32 lower-case hex digits and `.json`.
fn entry_name(name: &str) -> bool {
    name.strip_suffix(".json").is_some_and(|stem| {
        stem.len() == 32
            && stem
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}

/// The first candidate in `dir` that verifies: its payload, its startup lines and its
/// HOST path. Otherwise the first candidate's refusal.
fn scan(
    dir: &Path,
    env_sha256: &str,
    inputs: &Inputs,
) -> Result<(Value, Vec<String>, PathBuf), Refusal> {
    const LIST: Refusal = "an entry directory the reader cannot list";
    let mut names = Vec::new();
    for (count, item) in fs::read_dir(dir).map_err(|_| LIST)?.enumerate() {
        if count >= MAX_DIR_FILES {
            return Err("more files in the entry directory than the writer keeps");
        }
        let name = item.map_err(|_| LIST)?.file_name();
        if let Some(name) = name.to_str().filter(|n| entry_name(n)) {
            names.push(name.to_string());
        }
    }
    names.sort();
    let now = inputs.now()?;
    let mut code = None;
    let mut first_miss = None;
    for name in names {
        let found = match owner_only_bytes(&dir.join(&name)) {
            None => Err("an entry that is not an owner-only regular file"),
            Some(raw) => match serde_json::from_slice(&raw) {
                Ok(Value::Object(entry)) if entry.get("schema") == Some(&Value::from(SCHEMA)) => {
                    verify(&name, &entry, env_sha256, now, inputs, &mut code)
                }
                Ok(Value::Object(_)) => Err("an entry of another schema"),
                _ => Err("an entry that does not parse as a JSON object"),
            },
        };
        match found {
            Ok(found) => return Ok(found),
            Err(miss) => {
                first_miss.get_or_insert(miss);
            }
        }
    }
    Err(first_miss.unwrap_or("no entry in the entry directory"))
}

/// Every check one schema-2 candidate `entry`, read from the file `name`, must pass.
fn verify(
    name: &str,
    entry: &Map<String, Value>,
    env_sha256: &str,
    now: f64,
    inputs: &Inputs,
    code_memo: &mut Option<String>,
) -> Result<(Value, Vec<String>, PathBuf), Refusal> {
    let text = |key: &str| {
        entry
            .get(key)
            .and_then(Value::as_str)
            .ok_or("an entry field that is missing or not text")
    };
    let number = |key: &str| {
        entry
            .get(key)
            .and_then(Value::as_f64)
            .ok_or("an entry time that is missing or not a number")
    };
    let (code, host) = (text("code")?, text("host")?);
    if name
        != format!(
            "{}.json",
            &sha256_hex(format!("{code}|{host}").as_bytes())[..32]
        )
    {
        return Err("an entry under another name than Python's reader reads");
    }
    let route = text("route")?;
    if !matches!(route, "api" | "sql") || text("authority_mode")? != "trusted" {
        return Err(NOT_THIS_ROUTE);
    }
    if entry.get("stale") != Some(&Value::Bool(false)) {
        return Err("a stale entry");
    }
    if entry.get("nudges") != Some(&Value::from(0u64)) {
        return Err("an entry whose writer printed, or has not counted, config diagnostics");
    }
    if entry.get("editable") != Some(&Value::Bool(false)) {
        return Err("an entry an editable payload wrote");
    }
    if text("env_sha256")? != env_sha256 {
        return Err("an entry written under another selecting environment");
    }
    let host_path = absolute(text("host_path")?)?;
    if file_digest(&host_path)?.as_deref() != Some(text("host_sha256")?) {
        return Err("HOST file bytes that are not the entry's");
    }
    inputs_unchanged(entry.get("inputs"))?;
    let floor = owner_only_bytes(&absolute(text("floor_path")?)?)
        .ok_or("a restore floor that is not an owner-only regular file")?;
    if sha256_hex(&floor) != text("floor")? {
        return Err("a restore floor that moved");
    }
    let payload = text("payload")?;
    if sha256_hex(payload.as_bytes()) != text("payload_sha256")? {
        return Err("a payload that does not match its digest");
    }
    let (fetched_at, valid_until) = (number("fetched_at")?, number("valid_until")?);
    if valid_until - fetched_at > MAX_WINDOW_S || !(fetched_at <= now && now < valid_until) {
        return Err("outside the entry's validity window");
    }
    let lines = entry
        .get("stderr")
        .and_then(Value::as_array)
        .and_then(|lines| {
            lines
                .iter()
                .map(|l| l.as_str().map(str::to_string))
                .collect::<Option<Vec<_>>>()
        })
        .ok_or("startup lines that are not a list of text")?;
    // Last: the walk over the payload is the costliest check.
    if code_memo.is_none() {
        *code_memo = Some(inputs.code()?);
    }
    if code_memo.as_deref() != Some(code) {
        return Err("an entry another payload derived");
    }
    // `wire::parse`, not `serde_json`: an integer wider than 64 bits would come back as a
    // float, and a container holding it would print differently from Python's `int`.
    match crate::wire::parse(payload) {
        Ok(doc @ Value::Object(_)) => {
            route_holds(
                route,
                &doc,
                text("floor_path")?,
                &floor,
                entry.get("revision"),
            )?;
            Ok((doc, lines, host_path))
        }
        Err(crate::wire::ParseError::WideInteger(_)) => Err(WIDE_INTEGER),
        _ => Err("a payload that is not a JSON object"),
    }
}

const NOT_THIS_ROUTE: Refusal = "an entry not on the api route in trusted mode";

/// The entry's route agrees with the one Python would key on for this host, read from the
/// effective config's `hq` section (the HOST layer wins the merge, and `BH_HQ_ROUTE`
/// never reaches here: the startup gate refuses it). A `sql` entry also needs what Python
/// checks for that route: its floor is the one at `hq.sql.floor_path`, and that floor's
/// `head` names the entry's revision.
fn route_holds(
    route: &str,
    doc: &Value,
    floor_path: &str,
    floor: &[u8],
    revision: Option<&Value>,
) -> Result<(), Refusal> {
    let hq = |pointer: &str| doc.get("hq").and_then(|hq| hq.pointer(pointer));
    // `hq_port.configured_route`: `hq.route`, else `api` under `hq.mode: api`, else `sql`.
    let configured = match hq("/route") {
        None | Some(Value::Null) if hq("/mode").and_then(Value::as_str) == Some("api") => {
            Some("api")
        }
        None | Some(Value::Null) => Some("sql"),
        Some(value) => value.as_str(),
    };
    let sql_host = configured == Some("sql") && hq("/sql/enabled") == Some(&Value::Bool(true));
    if route == "api" {
        return if sql_host {
            Err("an api-route entry on an SQL-route host")
        } else {
            Ok(())
        };
    }
    if !sql_host {
        return Err(NOT_THIS_ROUTE);
    }
    if hq("/sql/floor_path").and_then(Value::as_str) != Some(floor_path) {
        return Err("a restore floor the host config does not name");
    }
    let floor = serde_json::from_slice::<Value>(floor).ok();
    let head = floor.as_ref().and_then(|f| f.get("head")?.as_str());
    if head.is_none() || head != revision.and_then(Value::as_str) {
        return Err("a restore floor that does not name the entry's revision");
    }
    Ok(())
}

/// Why a payload holding an integer wider than 64 bits is refused.
pub const WIDE_INTEGER: &str = "a payload integer wider than 64 bits";

fn absolute(path: &str) -> Result<PathBuf, Refusal> {
    let path = PathBuf::from(path);
    if path.is_absolute() {
        Ok(path)
    } else {
        Err("a relative path in the entry")
    }
}

/// Every [`INPUTS`] name listed once, nothing else, and each file still at its digest (or
/// still absent).
fn inputs_unchanged(list: Option<&Value>) -> Result<(), Refusal> {
    const SHAPE: Refusal = "an input list that is not the writer's shape";
    let list = list.and_then(Value::as_array).ok_or(SHAPE)?;
    let mut seen: Vec<&str> = Vec::new();
    for item in list {
        let item = item.as_object().ok_or(SHAPE)?;
        let name = item.get("name").and_then(Value::as_str).ok_or(SHAPE)?;
        if !INPUTS.contains(&name) {
            return Err("an entry listing an input the reader does not know");
        }
        if seen.contains(&name) {
            return Err("an input listed twice");
        }
        seen.push(name);
        let path = absolute(item.get("path").and_then(Value::as_str).ok_or(SHAPE)?)?;
        let want = match item.get("sha256") {
            Some(Value::Null) => None,
            Some(Value::String(digest)) => Some(digest.as_str()),
            _ => return Err(SHAPE),
        };
        if file_digest(&path)?.as_deref() != want {
            return Err("a fleet state input that changed");
        }
    }
    if seen.len() == INPUTS.len() {
        Ok(())
    } else {
        Err("an entry missing an input the reader checks")
    }
}

#[cfg(test)]
mod tests {
    //! One planted world per test (a temp `HOME`, `BH_HOME`, payload tree and entry),
    //! each row of the contract and of the spike's section 6 table, and the read-only
    //! property. The wall clock and the payload are fixed ([`Inputs::fixed`]);
    //! nothing sleeps.
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::ffi::OsString;
    use std::os::unix::fs::{symlink, OpenOptionsExt, PermissionsExt};

    use serde_json::json;

    use super::*;
    use crate::native::{Context, Handled};

    const FETCHED: f64 = 1_000_000.0;
    const NOW: f64 = 1_000_010.0;
    const BANNER: &str = "⚠ planted authority banner";
    const PAYLOAD: &str = r#"{"schema_version":1,"hq":{"route":"api"},"work":{"max_commits":3}}"#;
    const GET: [&str; 3] = ["config", "get", "work.max_commits"];

    /// Writes `bytes` to `path` with mode 0600.
    fn private(path: &Path, bytes: &[u8]) {
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .mode(0o600)
            .open(path)
            .unwrap();
        std::io::Write::write_all(&mut file, bytes).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }

    struct World {
        root: PathBuf,
        vars: Vec<(String, String)>,
    }

    impl Drop for World {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    impl World {
        /// A trusted api host with an HQ checkout (R4), a learned mode (R5), an `hq` host
        /// section (R6) and one answerable entry.
        fn new(name: &str) -> Self {
            let root =
                std::env::temp_dir().join(format!("bh-native-entry-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&root);
            for dir in [
                "home",
                "bh/state",
                "bh/hq",
                "cwd",
                "payload/lib/python3.12/site/beadhive/sub",
                "payload/lib/python3.12/site/beadhive/__pycache__",
            ] {
                fs::create_dir_all(root.join(dir)).unwrap();
            }
            for file in [
                "payload/lib/python3.12/site/beadhive/config_store.py",
                "payload/lib/python3.12/site/beadhive/sub/x.py",
                "payload/lib/python3.12/site/beadhive/__pycache__/y.py",
                "payload/lib/python3.12/site/beadhive/data.json",
            ] {
                fs::write(root.join(file), "x").unwrap();
            }
            fs::write(root.join("bh/config.yaml"), "hq:\n  route: api\n").unwrap();
            fs::write(root.join("bh/setup-state.json"), r#"{"setup": true}"#).unwrap();
            private(&root.join("bh/state/api-floor.json"), b"{\"head\": \"a\"}");
            private(
                &root.join("bh/state/hq-fleet-authority-mode.json"),
                b"{\"mode\": \"trusted\"}",
            );
            let dir = root.join("bh/state").join(DIR);
            fs::create_dir(&dir).unwrap();
            fs::set_permissions(&dir, fs::Permissions::from_mode(0o700)).unwrap();
            let text = |rel: &str| root.join(rel).to_str().unwrap().to_string();
            let vars = vec![
                ("HOME".into(), text("home")),
                ("BH_HOME".into(), text("bh")),
                ("PATH".into(), "/usr/bin:/bin".into()),
                ("LANG".into(), "C.UTF-8".into()),
            ];
            let world = Self { root, vars };
            world.write_entry(&world.entry());
            world
        }

        fn path(&self, rel: &str) -> PathBuf {
            self.root.join(rel)
        }

        fn dir(&self) -> PathBuf {
            self.path("bh/state").join(DIR)
        }

        /// The world's environment with `set` added (or replaced) and `unset` removed.
        fn env_with(&self, set: &[(&str, &str)], unset: &[&str]) -> Env {
            let mut vars: Vec<(OsString, OsString)> = self
                .vars
                .iter()
                .filter(|(k, _)| !unset.contains(&k.as_str()) && !set.iter().any(|(s, _)| s == k))
                .map(|(k, v)| (k.into(), v.into()))
                .collect();
            vars.extend(set.iter().map(|(k, v)| ((*k).into(), (*v).into())));
            Env::from_vars(vars)
        }

        fn env(&self) -> Env {
            self.env_with(&[], &[])
        }

        fn inputs_at(&self, now: f64) -> Inputs {
            Inputs::fixed(
                now,
                &self.path("payload/lib/python3.12/site/beadhive"),
                &self.path("payload/lib/python3.12/site"),
            )
        }

        /// The entry the writer would leave for this world as it is now.
        fn entry(&self) -> Map<String, Value> {
            let path = |rel: &str| self.path(rel).to_str().unwrap().to_string();
            let digest = |rel: &str| file_digest(&self.path(rel)).unwrap();
            let input = |name: &str, rel: &str| json!({"name": name, "path": path(rel), "sha256": digest(rel)});
            let code = code_identity(
                &self.path("payload/lib/python3.12/site/beadhive"),
                &self.path("payload/lib/python3.12/site"),
            );
            let entry = json!({
                "code": code.unwrap(),
                "route": "api",
                "host": "b".repeat(64),
                "authority_mode": "trusted",
                "floor_path": path("bh/state/api-floor.json"),
                "schema": 2,
                "floor": digest("bh/state/api-floor.json"),
                "revision": "a".repeat(40),
                "fetched_at": FETCHED,
                "valid_until": FETCHED + 30.0,
                "payload": PAYLOAD,
                "payload_sha256": sha256_hex(PAYLOAD.as_bytes()),
                "host_sha256": digest("bh/config.yaml"),
                "host_path": path("bh/config.yaml"),
                "env_sha256": env_digest(&self.env()),
                "inputs": [
                    input("fleet_authority_mode", "bh/state/hq-fleet-authority-mode.json"),
                    input("fleet_trust_profile", "bh/state/hq-fleet-trust-profile.json"),
                    input("fleet_admission_policy", "bh/state/hq-fleet-admission-policy.json"),
                ],
                "editable": false,
                "stderr": [BANNER],
                "nudges": 0,
                "stale": false,
            });
            entry.as_object().unwrap().clone()
        }

        /// `entry` under the name Python's reader computes; the file's path.
        fn write_entry(&self, entry: &Map<String, Value>) -> PathBuf {
            let key = format!(
                "{}|{}",
                entry["code"].as_str().unwrap(),
                entry["host"].as_str().unwrap()
            );
            let path = self
                .dir()
                .join(format!("{}.json", &sha256_hex(key.as_bytes())[..32]));
            private(&path, &serde_json::to_vec(entry).unwrap());
            path
        }

        /// Replaces the entry with this world's, changed by `change`.
        fn edit(&self, change: impl FnOnce(&mut Map<String, Value>)) -> PathBuf {
            self.clear();
            let mut entry = self.entry();
            change(&mut entry);
            self.write_entry(&entry)
        }

        fn clear(&self) {
            for item in fs::read_dir(self.dir()).unwrap() {
                fs::remove_file(item.unwrap().path()).unwrap();
            }
        }

        fn read_as(&self, env: &Env, argv: &[&str], now: f64) -> Result<Hit, Refusal> {
            let argv: Vec<String> = argv.iter().map(|a| (*a).to_string()).collect();
            let verb = argv.first().unwrap().clone();
            read(env, &self.path("cwd"), &verb, &argv, &self.inputs_at(now))
        }

        fn read(&self) -> Result<Hit, Refusal> {
            self.read_as(&self.env(), &GET, NOW)
        }

        fn refusal(&self) -> Refusal {
            self.read().unwrap_err()
        }
    }

    #[test]
    fn a_verified_entry_answers_with_the_payload_and_the_recorded_startup_lines() {
        let w = World::new("hit");
        let hit = w.read().unwrap();
        assert_eq!(hit.doc, serde_json::from_str::<Value>(PAYLOAD).unwrap());
        assert_eq!(hit.stderr, format!("{BANNER}\n").into_bytes());
        assert_eq!(hit.paths.home, w.path("bh"));
        assert_eq!(hit.paths.config, w.path("bh/config.yaml"));
        // The window's first instant is inside it.
        assert!(w.read_as(&w.env(), &GET, FETCHED).is_ok());
    }

    // ---- the SQL route: one test per way it delegates -----------------------------------

    const HEAD: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const SQL_FLOOR: &str = "bh/state/sql-floor.json";
    const SQL_HOST: &str = "hq:\n  sql:\n    enabled: true\n";
    const NOT_NAMED: &str = "a restore floor that does not name the entry's revision";

    /// A floor as the SQL store writes one, naming `head`.
    fn sql_floor(head: &str) -> Vec<u8> {
        serde_json::to_vec(&json!({"backend": "b", "generation": "g", "head": head, "sequence": 2}))
            .unwrap()
    }

    impl World {
        /// [`World::new`] made an SQL-route host: its HOST file, floor and entry.
        fn sql(name: &str) -> Self {
            let w = Self::new(name);
            fs::write(w.path("bh/config.yaml"), SQL_HOST).unwrap();
            private(&w.path(SQL_FLOOR), &sql_floor(HEAD));
            w.edit_sql(|_| {});
            w
        }

        /// The entry the writer would leave on an SQL-route host, changed by `change`.
        fn edit_sql(&self, change: impl FnOnce(&mut Map<String, Value>)) {
            let floor = self.path(SQL_FLOOR);
            let floor_path = floor.to_str().unwrap();
            let payload = json!({
                "hq": {"sql": {"enabled": true, "floor_path": floor_path}},
                "work": {"max_commits": 3},
            })
            .to_string();
            self.edit(|e| {
                e.insert("route".into(), json!("sql"));
                e.insert("floor_path".into(), json!(floor_path));
                e.insert("floor".into(), json!(file_digest(&floor).ok().flatten()));
                e.insert(
                    "payload_sha256".into(),
                    json!(sha256_hex(payload.as_bytes())),
                );
                e.insert("payload".into(), json!(payload));
                change(e);
            });
        }
    }

    #[test]
    fn sql_route_a_fresh_entry_answers() {
        let w = World::sql("sql-hit");
        assert_eq!(w.read().unwrap().stderr, format!("{BANNER}\n").into_bytes());
    }

    #[test]
    fn sql_route_a_floor_naming_another_revision_delegates() {
        let w = World::sql("sql-head");
        // The floor moved after the entry was written.
        private(&w.path(SQL_FLOOR), &sql_floor(&"b".repeat(40)));
        assert_eq!(w.refusal(), "a restore floor that moved");
        // An entry that digests that floor still gets no answer from it.
        w.edit_sql(|_| {});
        assert_eq!(w.refusal(), NOT_NAMED);
        // Nor does an entry naming no revision.
        private(&w.path(SQL_FLOOR), &sql_floor(HEAD));
        w.edit_sql(|e| {
            e.insert("revision".into(), Value::Null);
        });
        assert_eq!(w.refusal(), NOT_NAMED);
    }

    #[test]
    fn sql_route_a_missing_or_malformed_floor_delegates() {
        let w = World::sql("sql-floor");
        for body in ["", "{not json", "[1]", "{}", "{\"head\": null}"] {
            private(&w.path(SQL_FLOOR), &sql_floor(HEAD));
            w.edit_sql(|_| {});
            private(&w.path(SQL_FLOOR), body.as_bytes());
            assert_eq!(w.refusal(), "a restore floor that moved", "{body}");
            w.edit_sql(|_| {});
            assert_eq!(w.refusal(), NOT_NAMED, "{body}");
        }
        fs::remove_file(w.path(SQL_FLOOR)).unwrap();
        assert_eq!(
            w.refusal(),
            "a restore floor that is not an owner-only regular file"
        );
    }

    #[test]
    fn sql_route_an_expired_entry_delegates() {
        let w = World::sql("sql-window");
        assert_eq!(
            w.read_as(&w.env(), &GET, FETCHED + 30.0).unwrap_err(),
            "outside the entry's validity window"
        );
    }

    #[test]
    fn sql_route_an_entry_from_another_route_delegates() {
        // An api entry, every digest matching, on an SQL-route host.
        let w = World::sql("sql-route");
        w.edit_sql(|e| {
            e.insert("route".into(), json!("api"));
        });
        assert_eq!(w.refusal(), "an api-route entry on an SQL-route host");
        // An SQL entry on an api-route host.
        let api = World::new("sql-route-api");
        api.edit(|e| {
            e.insert("route".into(), json!("sql"));
        });
        assert_eq!(api.refusal(), NOT_THIS_ROUTE);
        // An SQL entry whose floor is not the one the host config names.
        let other = w.path("bh/state/other-floor.json");
        private(&other, &sql_floor(HEAD));
        w.edit_sql(|e| {
            e.insert("floor_path".into(), json!(other.to_str().unwrap()));
        });
        assert_eq!(w.refusal(), "a restore floor the host config does not name");
    }

    #[test]
    fn sql_route_an_edited_host_file_delegates() {
        let w = World::sql("sql-host");
        fs::write(w.path("bh/config.yaml"), format!("{SQL_HOST}# a comment\n")).unwrap();
        assert_eq!(w.refusal(), "HOST file bytes that are not the entry's");
    }

    #[test]
    fn sql_route_signed_mode_delegates() {
        let w = World::sql("sql-signed");
        w.edit_sql(|e| {
            e.insert("authority_mode".into(), json!("signed"));
        });
        assert_eq!(w.refusal(), NOT_THIS_ROUTE);
        w.edit_sql(|_| {});
        let env = w.env_with(&[("BH_HQ_AUTHORITY_MODE", "signed")], &[]);
        assert!(w.read_as(&env, &GET, NOW).is_err());
        fs::write(
            w.path("bh/state/hq-fleet-authority-mode.json"),
            "{\"mode\": \"signed\"}",
        )
        .unwrap();
        assert_eq!(w.refusal(), "a fleet state input that changed");
    }

    // ---- the spike's section 6 table: one row each -------------------------------------

    #[test]
    fn section6_code_a_payload_edit_or_a_new_dependency_delegates() {
        let w = World::new("code");
        fs::write(
            w.path("payload/lib/python3.12/site/beadhive/sub/x.py"),
            "edited",
        )
        .unwrap();
        assert_eq!(w.refusal(), "an entry another payload derived");
        // A dependency added or upgraded moves purelib's mtime (set here, not waited for).
        let w = World::new("code-purelib");
        File::open(w.path("payload/lib/python3.12/site"))
            .unwrap()
            .set_modified(UNIX_EPOCH + std::time::Duration::from_secs(7))
            .unwrap();
        assert_eq!(w.refusal(), "an entry another payload derived");
        // A file outside `*.py` and anything under `__pycache__` are not part of the code.
        let w = World::new("code-data");
        fs::write(
            w.path("payload/lib/python3.12/site/beadhive/data.json"),
            "changed",
        )
        .unwrap();
        fs::write(
            w.path("payload/lib/python3.12/site/beadhive/__pycache__/y.py"),
            "changed",
        )
        .unwrap();
        assert!(w.read().is_ok());
    }

    #[test]
    fn section6_route_an_entry_not_on_the_api_route_delegates() {
        let w = World::new("route");
        w.edit(|e| {
            e.insert("route".into(), json!("sql"));
        });
        assert_eq!(w.refusal(), "an entry not on the api route in trusted mode");
    }

    #[test]
    fn section6_host_a_comment_edit_of_the_host_file_delegates() {
        let w = World::new("host");
        fs::write(w.path("bh/config.yaml"), "hq:\n  route: api\n# a comment\n").unwrap();
        assert_eq!(w.refusal(), "HOST file bytes that are not the entry's");
        fs::remove_file(w.path("bh/config.yaml")).unwrap();
        assert_eq!(w.refusal(), "HOST file bytes that are not the entry's");
    }

    #[test]
    fn section6_authority_mode_a_changed_learned_mode_or_a_signed_entry_delegates() {
        let w = World::new("mode");
        fs::write(
            w.path("bh/state/hq-fleet-authority-mode.json"),
            "{\"mode\": \"signed\"}",
        )
        .unwrap();
        assert_eq!(w.refusal(), "a fleet state input that changed");
        // An input that appears where the entry recorded none.
        let w = World::new("mode-new");
        fs::write(w.path("bh/state/hq-fleet-trust-profile.json"), "{}").unwrap();
        assert_eq!(w.refusal(), "a fleet state input that changed");
        let w = World::new("mode-signed");
        w.edit(|e| {
            e.insert("authority_mode".into(), json!("signed"));
        });
        assert_eq!(w.refusal(), "an entry not on the api route in trusted mode");
        let env = w.env_with(&[("BH_HQ_AUTHORITY_MODE", "signed")], &[]);
        assert!(w.read_as(&env, &GET, NOW).is_err());
    }

    #[test]
    fn section6_floor_a_rewritten_or_exposed_restore_floor_delegates() {
        let w = World::new("floor");
        private(&w.path("bh/state/api-floor.json"), b"{\"head\": \"b\"}");
        assert_eq!(w.refusal(), "a restore floor that moved");
        private(&w.path("bh/state/api-floor.json"), b"{\"head\": \"a\"}");
        assert!(w.read().is_ok());
        fs::set_permissions(
            w.path("bh/state/api-floor.json"),
            fs::Permissions::from_mode(0o640),
        )
        .unwrap();
        assert_eq!(
            w.refusal(),
            "a restore floor that is not an owner-only regular file"
        );
    }

    #[test]
    fn section6_window_an_expired_early_or_overlong_window_delegates() {
        let w = World::new("window");
        for now in [FETCHED + 30.0, FETCHED + 3600.0, FETCHED - 0.5] {
            assert_eq!(
                w.read_as(&w.env(), &GET, now).unwrap_err(),
                "outside the entry's validity window",
                "{now}"
            );
        }
        w.edit(|e| {
            e.insert("valid_until".into(), json!(FETCHED + 300.5));
        });
        assert_eq!(w.refusal(), "outside the entry's validity window");
    }

    #[test]
    fn section6_payload_and_schema_a_changed_payload_or_another_schema_delegates() {
        let w = World::new("payload");
        w.edit(|e| {
            e.insert("payload".into(), json!(r#"{"work":{"max_commits":9}}"#));
        });
        assert_eq!(w.refusal(), "a payload that does not match its digest");
        // An integer past 64 bits, at the top or inside a container, would read as a float.
        for payload in [
            r#"{"work":{"max_commits":18446744073709551616}}"#,
            r#"{"hq":{"big":[-9223372036854775809]}}"#,
        ] {
            w.edit(|e| {
                e.insert("payload".into(), json!(payload));
                e.insert(
                    "payload_sha256".into(),
                    json!(sha256_hex(payload.as_bytes())),
                );
            });
            assert_eq!(w.refusal(), WIDE_INTEGER, "{payload}");
        }
        // The widest integers that still fit are read exactly.
        let fits = r#"{"hq":{"big":[18446744073709551615,-9223372036854775808]}}"#;
        w.edit(|e| {
            e.insert("payload".into(), json!(fits));
            e.insert("payload_sha256".into(), json!(sha256_hex(fits.as_bytes())));
        });
        assert_eq!(
            w.read().unwrap().doc,
            serde_json::from_str::<Value>(fits).unwrap()
        );
        for schema in [json!(1), json!(3), json!("2"), json!(2.5)] {
            w.edit(|e| {
                e.insert("schema".into(), schema.clone());
            });
            assert_eq!(w.refusal(), "an entry of another schema", "{schema}");
        }
    }

    #[test]
    fn section6_cache_off_bh_hq_config_cache_off_delegates() {
        let w = World::new("cache-off");
        for value in ["0", "off", " OFF ", "False", "no\n"] {
            let env = w.env_with(&[(CACHE_VAR, value)], &[]);
            assert_eq!(
                refuse_outright(&env).unwrap_err(),
                "BH_HQ_CONFIG_CACHE turns the effective-config cache off",
                "{value:?}"
            );
            assert!(w.read_as(&env, &GET, NOW).is_err());
        }
        for value in ["", "on", "1"] {
            assert!(refuse_outright(&w.env_with(&[(CACHE_VAR, value)], &[])).is_ok());
        }
    }

    #[test]
    fn section6_entry_a_dropped_entry_or_directory_delegates() {
        let w = World::new("dropped");
        w.clear();
        assert_eq!(w.refusal(), "no entry in the entry directory");
        fs::remove_dir(w.dir()).unwrap();
        assert_eq!(w.refusal(), NO_ENTRY);
    }

    #[test]
    fn section6_startup_stderr_uncounted_or_counted_nudges_delegate() {
        let w = World::new("nudges");
        for nudges in [Value::Null, json!(1), json!(false), json!(0.0)] {
            w.edit(|e| {
                e.insert("nudges".into(), nudges.clone());
            });
            assert_eq!(
                w.refusal(),
                "an entry whose writer printed, or has not counted, config diagnostics",
                "{nudges}"
            );
        }
        w.edit(|e| {
            e.insert("stderr".into(), json!([1]));
        });
        assert_eq!(w.refusal(), "startup lines that are not a list of text");
        // A non-ASCII banner under a locale Python would not write it in.
        w.edit(|_| {});
        let latin = w.env_with(&[("LANG", "en_US.ISO-8859-1")], &[]);
        w.edit(|e| {
            e.insert("env_sha256".into(), json!(env_digest(&latin)));
        });
        assert_eq!(
            w.read_as(&latin, &GET, NOW).unwrap_err(),
            "a non-ASCII startup line under a non-UTF-8 locale"
        );
    }

    #[test]
    fn section6_env_another_bh_config_or_home_delegates() {
        let w = World::new("env");
        let other = w.path("bh/config.yaml");
        let env = w.env_with(&[("BH_CONFIG", other.to_str().unwrap())], &[]);
        assert_eq!(
            w.read_as(&env, &GET, NOW).unwrap_err(),
            "an entry written under another selecting environment"
        );
        // Set-but-empty is not unset to the digest.
        let env = w.env_with(&[("BH_CONFIG", "")], &[]);
        assert_eq!(
            w.read_as(&env, &GET, NOW).unwrap_err(),
            "an entry written under another selecting environment"
        );
    }

    // ---- the rest of the contract --------------------------------------------------------

    #[test]
    fn an_unparsable_unreadable_or_exposed_entry_delegates() {
        let w = World::new("unparsable");
        let path = w.edit(|_| {});
        private(&path, b"{not json");
        assert_eq!(w.refusal(), "an entry that does not parse as a JSON object");
        private(&path, b"[2]");
        assert_eq!(w.refusal(), "an entry that does not parse as a JSON object");
        let path = w.edit(|_| {});
        for mode in [0o640, 0o604, 0o660] {
            fs::set_permissions(&path, fs::Permissions::from_mode(mode)).unwrap();
            assert_eq!(
                w.refusal(),
                "an entry that is not an owner-only regular file",
                "{mode:o}"
            );
        }
    }

    #[test]
    fn a_symlinked_entry_or_entry_directory_delegates() {
        let w = World::new("symlink");
        let path = w.edit(|_| {});
        let real = w.path("real-entry.json");
        fs::rename(&path, &real).unwrap();
        symlink(&real, &path).unwrap();
        assert_eq!(
            w.refusal(),
            "an entry that is not an owner-only regular file"
        );
        fs::remove_file(&path).unwrap();
        fs::rename(&real, &path).unwrap();
        assert!(w.read().is_ok());
        let moved = w.path("real-dir");
        fs::rename(w.dir(), &moved).unwrap();
        symlink(&moved, w.dir()).unwrap();
        assert_eq!(
            w.refusal(),
            "an entry directory that is not this uid's, a symlink, or open to others"
        );
    }

    #[test]
    fn an_entry_directory_open_to_others_delegates() {
        let w = World::new("dir-mode");
        for mode in [0o750, 0o705, 0o777] {
            fs::set_permissions(w.dir(), fs::Permissions::from_mode(mode)).unwrap();
            assert_eq!(
                w.refusal(),
                "an entry directory that is not this uid's, a symlink, or open to others"
            );
        }
    }

    #[test]
    fn a_stale_editable_or_relative_entry_delegates() {
        let w = World::new("stale");
        w.edit(|e| {
            e.insert("stale".into(), json!(true));
        });
        assert_eq!(w.refusal(), "a stale entry");
        w.edit(|e| {
            e.insert("editable".into(), json!(true));
        });
        assert_eq!(w.refusal(), "an entry an editable payload wrote");
        w.edit(|e| {
            e.insert("host_path".into(), json!("config.yaml"));
        });
        assert_eq!(w.refusal(), "a relative path in the entry");
        w.edit(|e| {
            e.insert("host_path".into(), Value::Null);
        });
        assert_eq!(w.refusal(), "an entry field that is missing or not text");
    }

    #[test]
    fn an_entry_listing_an_unknown_or_missing_input_delegates() {
        let w = World::new("inputs");
        w.edit(|e| {
            let list = e["inputs"].as_array_mut().unwrap();
            list.push(json!({"name": "fleet_other", "path": "/x", "sha256": null}));
        });
        assert_eq!(
            w.refusal(),
            "an entry listing an input the reader does not know"
        );
        w.edit(|e| {
            e["inputs"].as_array_mut().unwrap().pop();
        });
        assert_eq!(w.refusal(), "an entry missing an input the reader checks");
        w.edit(|e| {
            let list = e["inputs"].as_array_mut().unwrap();
            let first = list.first().unwrap().clone();
            *list.get_mut(1).unwrap() = first;
        });
        assert_eq!(w.refusal(), "an input listed twice");
    }

    #[test]
    fn an_entry_under_another_name_than_pythons_delegates() {
        let w = World::new("name");
        let path = w.edit(|_| {});
        fs::rename(&path, w.dir().join(format!("{}.json", "0".repeat(32)))).unwrap();
        assert_eq!(
            w.refusal(),
            "an entry under another name than Python's reader reads"
        );
        // Names the writer never gives an entry are not candidates.
        w.clear();
        for name in [
            "host-0123.json",
            ".entry-1.tmp",
            &format!("{}.json", "A".repeat(32)),
        ] {
            private(
                &w.dir().join(name),
                &serde_json::to_vec(&w.entry()).unwrap(),
            );
        }
        assert_eq!(w.refusal(), "no entry in the entry directory");
    }

    #[test]
    fn a_legacy_alias_or_another_spelling_refuses_outright() {
        let w = World::new("spelling");
        for (name, value) in [
            ("bh_home", "/x"),
            ("Bh_Config", ""),
            ("ws_config", ""),
            ("BH_WOR\u{212a}TREES", "/x"),
            ("bh_hq_config_cache", "on"),
        ] {
            assert_eq!(
                refuse_outright(&w.env_with(&[(name, value)], &[])).unwrap_err(),
                "another spelling of a name Python matches case-insensitively",
                "{name}"
            );
        }
        for name in ["WS_HOME", "WS_DEV", "WS_OBSERVALOOP_PROFILE"] {
            assert_eq!(
                refuse_outright(&w.env_with(&[(name, "x")], &[])).unwrap_err(),
                "a legacy WS_* alias Python warns about"
            );
            assert!(refuse_outright(&w.env_with(&[(name, "")], &[])).is_ok());
            assert!(w
                .read_as(&w.env_with(&[(name, "x")], &[]), &GET, NOW)
                .is_err());
        }
    }

    #[test]
    fn a_telemetry_overlay_in_the_working_directory_or_above_delegates() {
        for (name, rel) in [
            ("overlay-cwd", "cwd/.bh/observability/otel.env"),
            ("overlay-up", ".bh/otel.env"),
        ] {
            let w = World::new(name);
            fs::create_dir_all(w.path(rel).parent().unwrap()).unwrap();
            fs::write(w.path(rel), "").unwrap();
            assert_eq!(
                w.refusal(),
                "a worktree telemetry overlay startup would load"
            );
        }
    }

    #[test]
    fn home_and_tilde_expand_as_pathlib_does() {
        let env = |pairs: &[(&str, &str)]| {
            Env::from_vars(
                pairs
                    .iter()
                    .map(|(k, v)| ((*k).into(), (*v).into()))
                    .collect(),
            )
        };
        assert_eq!(
            home(&env(&[("HOME", "/h/")])).unwrap(),
            Path::new("/h/.beadhive")
        );
        // An empty HOME is used as is: `~` is the root then.
        assert_eq!(
            home(&env(&[("HOME", "")])).unwrap(),
            Path::new("/.beadhive")
        );
        assert_eq!(
            expand_user("~/.ws", &env(&[("HOME", "")])).unwrap(),
            Path::new("/.ws")
        );
        assert_eq!(
            home(&env(&[("HOME", "/h"), ("BH_HOME", "~/b")])).unwrap(),
            Path::new("/h/b")
        );
        // An empty BH_HOME is unset.
        assert_eq!(
            home(&env(&[("HOME", "/h"), ("BH_HOME", "")])).unwrap(),
            Path::new("/h/.beadhive")
        );
        assert!(
            home(&env(&[])).is_err(),
            "unset HOME: the password database's"
        );
        assert!(home(&env(&[("HOME", "/h"), ("BH_HOME", "~bob/x")])).is_err());
        assert!(home(&env(&[("HOME", "rel")])).is_err(), "a relative home");
    }

    #[test]
    fn a_pending_legacy_home_migration_delegates() {
        let w = World::new("ws");
        fs::create_dir(w.path("home/.ws")).unwrap();
        let home = w.path("home");
        for env in [
            w.env_with(&[("HOME", home.to_str().unwrap())], &["BH_HOME"]),
            w.env_with(&[("BH_HOME", "")], &[]),
        ] {
            assert_eq!(
                no_home_migration(&env).unwrap_err(),
                "a ~/.ws home Python would migrate first"
            );
        }
        assert!(
            no_home_migration(&w.env()).is_ok(),
            "BH_HOME given: no migration"
        );
        // Through `read` with BH_HOME empty, the home is ~/.beadhive: the migration refuses
        // before any entry there is looked at.
        fs::create_dir_all(w.path("home/.beadhive/state").join(DIR)).unwrap();
        fs::set_permissions(
            w.path("home/.beadhive/state").join(DIR),
            fs::Permissions::from_mode(0o700),
        )
        .unwrap();
        let env = w.env_with(&[("BH_HOME", "")], &[]);
        assert_eq!(
            w.read_as(&env, &GET, NOW).unwrap_err(),
            "a ~/.ws home Python would migrate first"
        );
    }

    #[test]
    fn a_gated_verb_needs_a_setup_cache_saying_setup_true_whatever_the_bypass() {
        let w = World::new("setup");
        let work = ["work", "brief", "fx-1"];
        assert!(w.read_as(&w.env(), &work, NOW).is_ok());
        for cache in [
            None,
            Some("{\"setup\": false}"),
            Some("[true]"),
            Some("{\"setup\": 1}"),
        ] {
            match cache {
                None => fs::remove_file(w.path("bh/setup-state.json")).unwrap(),
                Some(text) => fs::write(w.path("bh/setup-state.json"), text).unwrap(),
            }
            let skip = w.env_with(&[("BH_SKIP_SETUP_CHECK", "1")], &[]);
            for env in [w.env(), skip] {
                assert_eq!(
                    w.read_as(&env, &work, NOW).unwrap_err(),
                    "the setup gate may refuse (no setup cache saying setup: true)"
                );
            }
            // `config` is exempt from the gate.
            assert!(w.read().is_ok(), "{cache:?}");
        }
    }

    #[test]
    fn telemetry_on_in_the_effective_config_delegates() {
        let w = World::new("otel");
        for (otel, ok) in [
            (json!({"enabled": true}), false),
            (json!({"enabled": "yes"}), false),
            (json!("on"), false),
            (json!({"enabled": false}), true),
            (json!({"enabled": null}), true),
            (json!({}), true),
        ] {
            let mut doc: Map<String, Value> = serde_json::from_str(PAYLOAD).unwrap();
            doc.insert("otel".into(), otel.clone());
            let payload = serde_json::to_string(&doc).unwrap();
            w.edit(|e| {
                e.insert(
                    "payload_sha256".into(),
                    json!(sha256_hex(payload.as_bytes())),
                );
                e.insert("payload".into(), json!(payload));
            });
            assert_eq!(w.read().is_ok(), ok, "{otel}");
        }
    }

    #[test]
    fn argv_that_changes_startup_delegates() {
        let w = World::new("argv");
        for flag in CHANGES_STARTUP {
            assert_eq!(
                w.read_as(&w.env(), &["config", "get", "k", flag], NOW)
                    .unwrap_err(),
                "--help, -h, --dry-run or --version, which change what startup prints"
            );
        }
    }

    #[test]
    fn state_python_may_report_as_unpublished_delegates_unless_silenced() {
        let w = World::new("unpublished");
        fs::create_dir_all(w.path("bh/logs")).unwrap();
        let log = w.path("bh/logs/state-push.log");
        fs::write(
            &log,
            "2026-12-15T00:00:00+00:00 pid=1 ✓ state pushed store=ab\n",
        )
        .unwrap();
        assert!(w.read().is_ok());
        fs::write(
            &log,
            "2026-12-15T00:00:00+00:00 pid=1 ⚠ state push failed store=ab: x\n",
        )
        .unwrap();
        assert_eq!(w.refusal(), "unpublished state Python's startup may report");
        // `--json` (and `-j`, `--quiet`, `-q`) silence the line.
        assert!(w
            .read_as(&w.env(), &["config", "get", "k", "--json"], NOW)
            .is_ok());
        fs::remove_file(&log).unwrap();
        fs::create_dir_all(w.path("bh/run/state-push")).unwrap();
        fs::write(w.path("bh/run/state-push/ab.flush.json"), "{\"since\": 1}").unwrap();
        assert_eq!(w.refusal(), "unpublished state Python's startup may report");
        // `hive.sync.unpublished_after: off` turns the line off.
        let mut doc: Map<String, Value> = serde_json::from_str(PAYLOAD).unwrap();
        doc.insert(
            "hive".into(),
            json!({"sync": {"unpublished_after": " OFF "}}),
        );
        let payload = serde_json::to_string(&doc).unwrap();
        w.edit(|e| {
            e.insert(
                "payload_sha256".into(),
                json!(sha256_hex(payload.as_bytes())),
            );
            e.insert("payload".into(), json!(payload));
        });
        assert!(w.read().is_ok());
    }

    #[test]
    fn a_directory_far_past_what_the_writer_keeps_delegates() {
        let w = World::new("crowded");
        for n in 0..MAX_DIR_FILES {
            fs::write(w.dir().join(format!("host-{n}.json")), "{}").unwrap();
        }
        assert_eq!(
            w.refusal(),
            "more files in the entry directory than the writer keeps"
        );
    }

    #[test]
    fn the_env_digest_hashes_raw_values_set_empty_or_unset() {
        let env = Env::from_vars(vec![
            ("BH_HOME".into(), "/b".into()),
            ("HOME".into(), "".into()),
        ]);
        let text: String = SELECTING_ENV
            .iter()
            .map(|name| match *name {
                "BH_HOME" => "BH_HOME=/b\n".to_string(),
                "HOME" => "HOME=\n".to_string(),
                other => format!("{other}\n"),
            })
            .collect();
        assert_eq!(env_digest(&env), sha256_hex(text.as_bytes()));
    }

    // ---- read only -------------------------------------------------------------------

    /// Every path under `root`, with its size, mode and modification time.
    fn tree(root: &Path) -> Vec<(PathBuf, u64, u32, i128)> {
        let mut found = Vec::new();
        let mut pending = vec![root.to_path_buf()];
        while let Some(dir) = pending.pop() {
            for item in fs::read_dir(&dir).unwrap() {
                let path = item.unwrap().path();
                let meta = path.symlink_metadata().unwrap();
                if meta.is_dir() {
                    pending.push(path.clone());
                }
                found.push((path, meta.len(), meta.mode(), mtime_ns(&meta)));
            }
        }
        found.sort();
        found
    }

    #[test]
    fn the_reader_writes_nothing_on_a_hit_or_a_miss() {
        let w = World::new("read-only");
        let before = tree(&w.root);
        assert!(w.read().is_ok());
        assert!(w.read_as(&w.env(), &GET, FETCHED + 60.0).is_err());
        assert!(w.read_as(&w.env(), &["work", "list"], NOW).is_ok());
        assert_eq!(tree(&w.root), before);
        // And it has no way to: no write, create, rename, remove or permission API.
        let source = include_str!("entry.rs");
        let reader = source.split("#[cfg(test)]").next().unwrap();
        for api in [
            "fs::write",
            "OpenOptions",
            "File::create",
            "create_dir",
            "remove_",
            "rename",
            "set_permissions",
            "write_all",
            "OFlags::CREATE",
            "OFlags::WRONLY",
            "OFlags::RDWR",
            "OFlags::TRUNC",
            "symlink(",
            "hard_link",
            "set_len",
        ] {
            assert!(!reader.contains(api), "the reader names {api}");
        }
    }

    // ---- through the loader and the dispatcher ---------------------------------------

    fn decide(w: &World, words: &[&str], env: Env) -> Handled {
        let mut ctx = Context::new(env, w.path("cwd"));
        ctx.entry = w.inputs_at(NOW);
        let args: Vec<OsString> = words.iter().map(OsString::from).collect();
        crate::native::decide(&args, &ctx)
    }

    #[test]
    fn config_get_answers_from_a_hit_with_the_banner_first_and_waives_r4_r5_r6_only_then() {
        let w = World::new("decide");
        let Handled::Done(done) = decide(&w, &GET, w.env()) else {
            panic!("a verified entry was not answered");
        };
        assert_eq!(done.stdout, b"3\n");
        // The banner is kept apart from the answer's stderr: it is written, flushed, before
        // the answer's stdout, as Python's root callback prints it before the verb runs.
        assert_eq!(done.startup, format!("{BANNER}\n").into_bytes());
        assert!(done.stderr.is_empty());
        assert_eq!(done.code, 0);
        assert_eq!(
            done.merged(),
            Ok((format!("{BANNER}\n3\n").into_bytes(), 0)),
            "the banner, then the answer"
        );
        // A key that is not set: Python's refusal suggests a key; the banner is not printed
        // by a delegation either.
        assert!(matches!(
            decide(&w, &["config", "get", "work.nope"], w.env()),
            Handled::Delegate(_)
        ));
        // `--scope host` reads the host layer alone, which the entry is not.
        assert_eq!(
            decide(
                &w,
                &["config", "get", "work.max_commits", "--scope", "host"],
                w.env()
            ),
            Handled::Delegate("--scope host reads the host layer alone")
        );
        // A miss keeps R4, R5 and R6: the first strict refusal when there is no entry
        // directory, the entry's own reason when there is one.
        w.clear();
        assert_eq!(
            decide(&w, &GET, w.env()),
            Handled::Delegate("no entry in the entry directory")
        );
        fs::remove_dir(w.dir()).unwrap();
        assert_eq!(
            decide(&w, &GET, w.env()),
            Handled::Delegate("the fleet layer may take part (an HQ checkout exists)")
        );
    }
}
