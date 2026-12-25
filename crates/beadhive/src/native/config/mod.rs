//! The native config loader: the host layer and the hive layer (the host document's
//! `managed_repos` registry), read the way the Python payload resolves them, or a reason
//! to delegate.
//!
//! What it mirrors (`config_paths.py`, `config_store.py`, `registry.py`):
//!
//! - **Paths.** The home is `$BH_HOME`, else `~/.beadhive`; the host file is
//!   `$BH_CONFIG`, else `<home>/config.yaml`; the HQ checkout is `$BH_HQ`, else
//!   `<home>/hq` (a host `hq.path` would relocate it, but a host with an `hq` section is
//!   outside the subset). Empty values count as unset and `~` expands from `$HOME`, as
//!   pydantic-settings and `Path.expanduser` do. A legacy `WS_*` spelling, a lower-case
//!   `bh_*` one or any other `BH_*` variable the ports do not implement delegates
//!   ([`super::Env::startup_doubt`]); there is no `BH_<SECTION>__<KEY>` value overlay on
//!   this read path, in Python or here.
//! - **The signed fleet layer.** The effective config deep-merges HQ's `fleet.yaml` under
//!   the host document, validates the merge and refuses host overrides of fleet keys; on
//!   a central HQ it is a verified snapshot. Any of that can decide a key's value or the
//!   command's outcome, so while the HQ authority verification port (M4 tier 1) is not
//!   native, the loader delegates whenever the fleet layer can take part at all: an HQ
//!   checkout exists ([`Paths::fleet_may_take_part`]), or the host selects a central HQ
//!   (an `hq` section, outside the subset).
//! - **What startup would say.** Python's startup migrates `~/.ws`, migrates legacy keys,
//!   warns about a stale `schema_version`, a missing `fleet.yaml`, out-of-range literals
//!   and retired settings, prints the trusted-authority banner and refuses a host
//!   document that does not validate. The loader delegates on each condition that could
//!   lead there: a `~/.ws` with no `BH_HOME`, a learned fleet authority mode
//!   (`<home>/state/hq-fleet-authority-mode.json`), and any host document outside the
//!   strict [`subset`].
//! - **A verified entry instead** ([`load_read`], read-only ports only). On a trusted HQ
//!   host (`hq.route: api` or `sql`) Python caches the effective config it derived from a
//!   live, verified read in a schema-2 entry stamped with every digest a native reader
//!   needs ([`entry`], M4 tier 1 option (b)). When the host layer is refused, a read-only
//!   port answers from that entry if and only if it verifies: the HQ checkout (R4), the
//!   learned authority mode (R5) and the strict subset (R6) are waived for that hit
//!   alone, and the entry's startup lines (the authority banner) print first, on stderr
//!   and flushed ahead of the answer's stdout as well as its stderr. The merged payload
//!   itself must still be a document the subset admits once its `hq` section is set aside
//!   ([`subset::payload_refusal`]), so every port reads the same shapes on a hit as on
//!   the host layer. With no entry directory the refusal above stands.
//!
//! - **Probes fail closed.** Each of those existence checks reads a path as absent only
//!   when the probe says it is (`NotFound`, or `NotADirectory` for a file in the way);
//!   any other error, such as a directory it may not search, delegates ([`absent`]):
//!   Python's `Path.is_file` / `is_dir` raise on those, so only the payload may answer.
//!
//! What it does not do: write anything. Python keeps its effective-config entries and its
//! validated host-document verdicts under `<home>/state/hq-effective-config/`; the native
//! read only reads them.

use std::fs::Metadata;
use std::io;
use std::path::{Path, PathBuf};

use serde_json::Value;

use super::argv::Invocation;
use super::{Context, Env};

pub mod edit;
#[cfg(unix)]
pub mod entry;
pub mod subset;
#[cfg(unix)]
pub mod unpublished;
mod yaml;

/// Off Unix there is no entry reader (it needs `O_NOFOLLOW` and the owning uid): every
/// command the host layer cannot answer delegates, as before.
#[cfg(not(unix))]
pub mod entry {
    use std::path::Path;

    use super::{Paths, Refusal};
    use crate::native::Env;

    pub(crate) const NO_ENTRY: Refusal = "no effective-config entry reader off Unix";

    /// Nothing to fix off Unix.
    #[derive(Debug, Clone, Default)]
    pub(crate) struct Inputs;

    impl Inputs {
        pub(crate) fn fixed(_now: f64, _package: &Path, _purelib: &Path) -> Self {
            Self
        }

        /// No installed payload is looked for off Unix.
        pub(crate) fn payload_site(&self) -> Option<std::path::PathBuf> {
            None
        }
    }

    /// Never a hit.
    #[derive(Debug)]
    pub(crate) struct Hit {
        pub(crate) paths: Paths,
        pub(crate) doc: serde_json::Value,
        pub(crate) stderr: Vec<u8>,
    }

    pub(crate) fn read(
        _env: &Env,
        _cwd: &Path,
        _verb: &str,
        _argv: &[String],
        _inputs: &Inputs,
    ) -> Result<Hit, Refusal> {
        Err(NO_ENTRY)
    }
}

pub use subset::sample_documents;

/// Why the loader will not answer natively.
pub(crate) type Refusal = &'static str;

/// The learned fleet authority mode (`hq_authority_enforce.FLEET_STATE`): its presence
/// can make the payload print the trusted-authority banner on every command.
const FLEET_AUTHORITY_STATE: &str = "hq-fleet-authority-mode.json";

/// Where the config layers live.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct Paths {
    /// `$BH_HOME` or `~/.beadhive`.
    pub(crate) home: PathBuf,
    /// The host document: `$BH_CONFIG` or `<home>/config.yaml`.
    pub(crate) config: PathBuf,
    /// The HQ checkout, whose `fleet.yaml` is the fleet layer: `$BH_HQ` or `<home>/hq`.
    pub(crate) hq: PathBuf,
    /// Whether `BH_HOME` was given (the `~/.ws` migration runs only when it is not).
    home_given: bool,
}

/// `Path(value).expanduser()` with `$HOME`; `Err` where Python would consult the password
/// database (`~user`, or no `$HOME`).
fn expand_user(value: &str, env: &Env) -> Result<PathBuf, Refusal> {
    let Some(rest) = value.strip_prefix('~') else {
        return Ok(PathBuf::from(value));
    };
    if !(rest.is_empty() || rest.starts_with('/')) {
        return Err("a `~user` path");
    }
    let home = env
        .text("HOME")
        .map_err(|()| "a HOME that is not UTF-8")?
        .ok_or("no HOME to expand `~` with")?;
    let joined = format!("{}{rest}", home.trim_end_matches('/'));
    Ok(PathBuf::from(if joined.is_empty() { "/" } else { &joined }))
}

impl Paths {
    /// The paths `env` selects, as the payload resolves them.
    pub(crate) fn resolve(env: &Env) -> Result<Self, Refusal> {
        let var = |name: &str| {
            env.text(name)
                .map_err(|()| "a path variable that is not UTF-8")
        };
        let home_given = var("BH_HOME")?.is_some();
        let home = expand_user(var("BH_HOME")?.unwrap_or("~/.beadhive"), env)?;
        let config = match var("BH_CONFIG")? {
            Some(path) => expand_user(path, env)?,
            None => home.join("config.yaml"),
        };
        let hq = match var("BH_HQ")? {
            Some(path) => expand_user(path, env)?,
            None => home.join("hq"),
        };
        Ok(Self {
            home,
            config,
            hq,
            home_given,
        })
    }

    /// Whether the signed fleet layer can take part in the effective config: an HQ
    /// checkout (or anything else) exists where the payload looks for `fleet.yaml`, or
    /// the probe cannot tell (`Err`).
    pub(crate) fn fleet_may_take_part(&self) -> Result<bool, Refusal> {
        Ok(present(self.hq.symlink_metadata())?.is_some())
    }
}

/// Whether a failed probe shows the path is absent: only `NotFound`, and
/// `NotADirectory` (a file where a parent directory would be). Python's `Path.is_file`
/// and `is_dir` also pass over `EBADF` and `ELOOP` but raise on everything else (a
/// directory that may not be searched raises `PermissionError`), so any other kind is
/// doubt, and doubt delegates.
fn absent(kind: io::ErrorKind) -> bool {
    matches!(kind, io::ErrorKind::NotFound | io::ErrorKind::NotADirectory)
}

/// A probe's metadata, `None` when the path is [`absent`], or a refusal when the probe
/// failed some other way.
fn present(probe: io::Result<Metadata>) -> Result<Option<Metadata>, Refusal> {
    match probe {
        Ok(meta) => Ok(Some(meta)),
        Err(error) if absent(error.kind()) => Ok(None),
        Err(_) => Err("a config path the loader cannot probe"),
    }
}

/// A host document a native port may read, or the effective config of a verified schema-2
/// entry.
#[derive(Debug)]
pub(crate) struct HostConfig {
    /// The paths it was read through.
    pub(crate) paths: Paths,
    /// The document, keys in file order. It is also the effective config: either the
    /// fleet layer does not take part (or the load would have been refused), or it is
    /// the merged payload Python cached ([`HostConfig::from_entry`]).
    pub(crate) doc: Value,
    /// Whether `doc` is a verified entry's effective config rather than the host layer
    /// itself: a read of the host layer alone (`config get --scope host`) delegates then.
    pub(crate) from_entry: bool,
}

impl HostConfig {
    /// The hives (`managed_repos`), in file order.
    pub(crate) fn hives(&self) -> &[Value] {
        self.doc
            .get("managed_repos")
            .and_then(Value::as_array)
            .map_or(&[], Vec::as_slice)
    }
}

/// Loads the host layer for a read-only port, or says why the port must delegate.
pub(crate) fn load(env: &Env) -> Result<HostConfig, Refusal> {
    if let Some(doubt) = env.startup_doubt() {
        return Err(doubt);
    }
    let paths = Paths::resolve(env)?;
    if !paths.home_given {
        // `home_migration.migrate_home_if_needed`: moves a pre-rebrand `~/.ws`.
        // `Path.is_dir` follows a symlink, so the probe does too.
        let legacy = expand_user("~/.ws", env)?;
        if present(std::fs::metadata(legacy))?.is_some_and(|meta| meta.is_dir()) {
            return Err("a ~/.ws home the payload would migrate");
        }
    }
    if paths.fleet_may_take_part()? {
        return Err("the fleet layer may take part (an HQ checkout exists)");
    }
    let state = paths.home.join("state").join(FLEET_AUTHORITY_STATE);
    if present(state.symlink_metadata())?.is_some() {
        return Err("a learned fleet authority mode");
    }
    let doc = read_host(&paths.config, env)?;
    if let Some(refusal) = subset::refusal(&doc) {
        return Err(refusal);
    }
    Ok(HostConfig {
        paths,
        doc,
        from_entry: false,
    })
}

/// The config a read-only command answers from: the host layer when [`load`] accepts it,
/// else the effective config of a verified schema-2 entry ([`entry::read`]), which waives
/// the HQ checkout (R4), the learned authority mode (R5) and the strict host subset (R6)
/// for that hit only. The payload is still held to the subset with its `hq` section set
/// aside ([`subset::payload_refusal`]): R6 is waived for the host file Python read, not
/// for the shape of what a port answers from. On a hit the entry's startup lines (the
/// authority banner) are noted on `ctx`; [`super::decide`] hands them on with the answer,
/// to be written to stderr, flushed, before its stdout and stderr. A host with no entry
/// directory keeps [`load`]'s refusal, so it delegates exactly as before.
///
/// Write ports never come here: native never writes on a host Python reads through an
/// entry ([`load`] refuses an `hq` section).
pub(crate) fn load_read(invocation: &Invocation, ctx: &Context) -> Result<HostConfig, Refusal> {
    let strict = match load(&ctx.env) {
        Ok(host) => return Ok(host),
        Err(refusal) => refusal,
    };
    match entry::read(
        &ctx.env,
        &ctx.cwd,
        invocation.verb(),
        &invocation.argv,
        &ctx.entry,
    ) {
        Ok(hit) => {
            // The waiver covers where the config came from, never its shape: the merged
            // payload must be one the strict subset admits, its `hq` section aside. A
            // `git_workspace.hive_match`, a `kind: hq` hive or any section no port
            // implements would make Python answer differently, so it delegates.
            if let Some(refusal) = subset::payload_refusal(&hit.doc) {
                return Err(refusal);
            }
            // Set once per invocation; a second read of the same entry notes the same lines.
            let _ = ctx.startup.set(hit.stderr);
            Ok(HostConfig {
                paths: hit.paths,
                doc: hit.doc,
                from_entry: true,
            })
        }
        Err(entry::NO_ENTRY) => Err(strict),
        Err(miss) => Err(miss),
    }
}

/// The host document at `path`, parsed, or a refusal.
fn read_host(path: &Path, env: &Env) -> Result<Value, Refusal> {
    parse_text(&read_text(path, env)?)
}

/// The text of the host document at `path`, or a refusal: a file the loader reads, as
/// UTF-8 without a byte-order mark or control characters. The editing ports (`config
/// set`, `unset`) read the text itself, under their lock, and edit it.
pub(crate) fn read_text(path: &Path, env: &Env) -> Result<String, Refusal> {
    if !path.is_file() {
        return Err("no host config file");
    }
    let bytes = std::fs::read(path).map_err(|_| "an unreadable host config")?;
    if !bytes.is_ascii() && !env.utf8_locale() {
        return Err("a non-ASCII host config under a non-UTF-8 locale");
    }
    let text = String::from_utf8(bytes).map_err(|_| "a host config that is not UTF-8")?;
    if text.starts_with('\u{feff}')
        || text
            .chars()
            .any(|c| c.is_control() && c != '\n' || c == '\u{2028}' || c == '\u{2029}')
    {
        return Err("a byte-order mark, a tab, a carriage return or a control character");
    }
    Ok(text)
}

/// `text` read as the loader reads a host document: the audited YAML subset, or a
/// refusal.
pub(crate) fn parse_text(text: &str) -> Result<Value, Refusal> {
    yaml::read(text)
}

/// The registry entry `hive_id` names (`registry.resolve_hive`, `hive_match: flexible`:
/// prefix, then `provider/org/repo`, then `org/repo`, then `repo`); `None` when none or
/// more than one does (the payload reports both itself).
///
/// Only `flexible` is ported: every document a port reads has no `git_workspace` section
/// (the strict [`subset`] refuses it, on the host layer and on an entry's payload alike),
/// so `hive_match` is always its default there.
pub(crate) fn resolve_hive<'a>(hives: &'a [Value], hive_id: &str) -> Option<&'a Value> {
    let field = |entry: &'a Value, key: &str| entry.get(key).and_then(Value::as_str);
    let by = |matches: &dyn Fn(&'a Value) -> bool| -> Vec<&'a Value> {
        hives.iter().filter(|e| matches(e)).collect()
    };
    let rounds: [&dyn Fn(&'a Value) -> bool; 4] = [
        &|e| field(e, "prefix") == Some(hive_id),
        &|e| {
            let (p, o, r) = (field(e, "provider"), field(e, "org"), field(e, "repo"));
            matches!((p, o, r), (Some(p), Some(o), Some(r)) if format!("{p}/{o}/{r}") == hive_id)
        },
        &|e| {
            matches!((field(e, "org"), field(e, "repo")),
                     (Some(o), Some(r)) if format!("{o}/{r}") == hive_id)
        },
        &|e| field(e, "repo") == Some(hive_id),
    ];
    let matches = rounds
        .iter()
        .map(|round| by(*round))
        .find(|found| !found.is_empty())?;
    match matches.as_slice() {
        [one] => Some(one),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::fs;

    use serde_json::json;

    use super::*;

    #[test]
    fn paths_follow_the_variables_and_expand_home() {
        let env = Env::of(&[("HOME", "/h/")]);
        let p = Paths::resolve(&env).unwrap();
        assert_eq!(p.home, PathBuf::from("/h/.beadhive"));
        assert_eq!(p.config, PathBuf::from("/h/.beadhive/config.yaml"));
        assert_eq!(p.hq, PathBuf::from("/h/.beadhive/hq"));
        assert!(!p.home_given);
        let env = Env::of(&[
            ("HOME", "/h"),
            ("BH_HOME", "~/b"),
            ("BH_CONFIG", "/c.yaml"),
            ("BH_HQ", "~"),
        ]);
        let p = Paths::resolve(&env).unwrap();
        assert_eq!(p.home, PathBuf::from("/h/b"));
        assert_eq!(p.config, PathBuf::from("/c.yaml"));
        assert_eq!(p.hq, PathBuf::from("/h"));
        assert!(p.home_given);
        // Empty is unset.
        let env = Env::of(&[("HOME", "/h"), ("BH_HOME", ""), ("BH_CONFIG", "")]);
        assert_eq!(
            Paths::resolve(&env).unwrap().config,
            PathBuf::from("/h/.beadhive/config.yaml")
        );
        assert!(Paths::resolve(&Env::of(&[])).is_err());
        assert!(Paths::resolve(&Env::of(&[("BH_HOME", "~bob/x")])).is_err());
    }

    fn world(name: &str) -> PathBuf {
        let root =
            std::env::temp_dir().join(format!("bh-native-cfg-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("home")).unwrap();
        fs::create_dir_all(root.join("bh")).unwrap();
        root
    }

    fn env_for(root: &Path) -> Env {
        let home = root.join("home");
        let bh = root.join("bh");
        Env::of(&[
            ("HOME", home.to_str().unwrap()),
            ("BH_HOME", bh.to_str().unwrap()),
        ])
    }

    #[test]
    fn the_loader_reads_a_subset_host_and_refuses_the_rest() {
        let root = world("load");
        let env = env_for(&root);
        assert_eq!(load(&env).unwrap_err(), "no host config file");
        fs::write(
            root.join("bh/config.yaml"),
            "schema_version: 1\nwork:\n  max_commits: 3\n",
        )
        .unwrap();
        let host = load(&env).unwrap();
        assert_eq!(
            host.doc,
            json!({"schema_version": 1, "work": {"max_commits": 3}})
        );
        // The fleet layer may take part: an HQ checkout exists.
        fs::create_dir_all(root.join("bh/hq")).unwrap();
        assert!(load(&env).unwrap_err().contains("fleet layer"));
        fs::remove_dir_all(root.join("bh/hq")).unwrap();
        // A learned authority mode.
        fs::create_dir_all(root.join("bh/state")).unwrap();
        fs::write(root.join("bh/state").join(FLEET_AUTHORITY_STATE), "{}").unwrap();
        assert!(load(&env).is_err());
        fs::remove_file(root.join("bh/state").join(FLEET_AUTHORITY_STATE)).unwrap();
        // Outside the subset, or not plain YAML.
        for text in [
            "schema_version: 1\nhq: {}\n",
            "schema_version: 1\n\twork: {}\n",
            "[1]\n",
        ] {
            fs::write(root.join("bh/config.yaml"), text).unwrap();
            assert!(load(&env).is_err(), "{text:?}");
        }
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn only_not_found_and_not_a_directory_read_as_absent() {
        use io::ErrorKind::*;
        for kind in [NotFound, NotADirectory] {
            assert!(absent(kind), "{kind:?}");
            assert!(present(Err(io::Error::from(kind))).unwrap().is_none());
        }
        // EACCES on a parent (`PermissionDenied`), and every other failure, is doubt:
        // Python's `Path.is_file` raises there, so the loader must delegate, not answer.
        for kind in [
            PermissionDenied,
            Interrupted,
            InvalidInput,
            Other,
            Unsupported,
        ] {
            assert!(!absent(kind), "{kind:?}");
            assert_eq!(
                present(Err(io::Error::from(kind))).unwrap_err(),
                "a config path the loader cannot probe"
            );
        }
        let root = world("probe");
        assert!(present(root.symlink_metadata()).unwrap().is_some());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_file_in_the_way_of_a_probed_path_reads_as_absent() {
        let root = world("notdir");
        fs::write(root.join("bh/config.yaml"), "schema_version: 1\n").unwrap();
        // `state` is a file, so the learned-authority probe meets `NotADirectory`.
        fs::write(root.join("bh/state"), "").unwrap();
        let blocker = root.join("blocker");
        fs::write(&blocker, "").unwrap();
        let env = Env::of(&[
            ("HOME", root.join("home").to_str().unwrap()),
            ("BH_HOME", root.join("bh").to_str().unwrap()),
            ("BH_HQ", blocker.join("hq").to_str().unwrap()),
        ]);
        let paths = Paths::resolve(&env).unwrap();
        assert!(!paths.fleet_may_take_part().unwrap());
        assert!(load(&env).is_ok());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_legacy_home_is_left_to_the_payload_when_bh_home_is_unset() {
        let root = world("ws");
        fs::create_dir_all(root.join("home/.ws")).unwrap();
        fs::create_dir_all(root.join("home/.beadhive")).unwrap();
        fs::write(
            root.join("home/.beadhive/config.yaml"),
            "schema_version: 1\n",
        )
        .unwrap();
        let env = Env::of(&[("HOME", root.join("home").to_str().unwrap())]);
        assert_eq!(
            load(&env).unwrap_err(),
            "a ~/.ws home the payload would migrate"
        );
        fs::remove_dir_all(root.join("home/.ws")).unwrap();
        assert!(load(&env).is_ok());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn hives_resolve_by_prefix_then_triplet_then_org_repo_then_repo() {
        let hives = [
            json!({"provider": "github", "org": "o", "repo": "r", "prefix": "fx"}),
            json!({"provider": "gitlab", "org": "o", "repo": "fx", "prefix": "ab"}),
            json!({"provider": "gitlab", "org": "p", "repo": "r", "prefix": "cd"}),
        ];
        let prefix = |id: &str| {
            resolve_hive(&hives, id)
                .and_then(|e| e.get("prefix"))
                .and_then(Value::as_str)
        };
        assert_eq!(prefix("fx"), Some("fx"));
        assert_eq!(prefix("gitlab/p/r"), Some("cd"));
        assert_eq!(prefix("o/fx"), Some("ab"));
        assert_eq!(prefix("o/r"), Some("fx"));
        // Two hives share the repo name `r`: ambiguous.
        assert_eq!(prefix("r"), None);
        assert_eq!(prefix("nope"), None);
    }
}
