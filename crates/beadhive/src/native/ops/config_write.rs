//! The host-level writes behind `config.set` and `config.unset` (bh-ijbztw): what both
//! ports share, so each handler file stays the one Python function it ports.
//!
//! Python's `bh config set|unset` (`cli.config_set`, `config_edit.set_value` /
//! `unset_value`) takes a per-scope lock, loads the host document with ruamel, changes
//! the tree, validates the whole document against the settings schema and dumps it back
//! atomically. This port answers only the part of that it can prove, and delegates the
//! rest BEFORE anything is printed or written (ADR Decision 4):
//!
//! - **Where.** The host document only: no `--scope fleet`, no fleet-owned `hives.<id>`
//!   write and no key outside `providers`, `passthrough` and `work`, whose shapes the
//!   native subset ([`config::subset`]) holds at least as strictly as the payload's
//!   schema. Everything the loader delegates for a read delegates here too
//!   ([`config::load`]): an HQ checkout (the signed fleet layer), a learned authority
//!   mode, a `~/.ws` home, a `BH_*` variable not on the allow-list, a document outside
//!   the subset. A host that `switch.json` freezes (host runtime ADR Decision 13)
//!   delegates as well.
//! - **What.** A boolean, an integer (`-?\d+`, ASCII, in 64 bits), a plain-safe string or
//!   (`--json`) a non-empty list of them. Anything else, a JSON the shim cannot parse as
//!   Python's does, a float, a null, a map, a non-ASCII or control character in the key
//!   or value, delegates.
//! - **Valid.** The edited document must still be inside the subset, with one exception:
//!   `work.review_gate` is a free string in the payload's schema (a plain `str`), but the
//!   subset lists the four gates `bh work submit` knows, so a plain-safe string there is
//!   checked as if it were one of them. A write that leaves the subset delegates, and the
//!   payload answers (its schema refusal prints a code this port does not reproduce).
//!   `tests/native_config_write.rs` has the payload and the shim write the same cases.
//! - **How.** The text is edited by `yaml-edit` ([`config::edit`]), which refuses every
//!   shape it cannot write byte for byte as ruamel does; the result is read back through
//!   the loader and must hold exactly the value Python's tree edit produces. The write
//!   takes the same advisory lock Python does (`.<name>.lock` beside the file), replaces
//!   the file atomically with its mode kept, and drops the shared effective-config cache
//!   (`<home>/state/hq-effective-config/*.json`) as `save_host` does.
//!
//! - **Who.** The payload's host save refuses a controller seat
//!   (`config_store.guard_hq_registry_controller`: `$BH_DEV` starting with `ctrl/` is
//!   read-only over the registry), so a `BH_DEV` naming one delegates, as does one that
//!   is not UTF-8; any other seat writes as no seat does (bh-8snmro).
//!
//! Python's `unset` of a key whose parent exists but which is itself missing refuses with
//! `✗ <key> is not set`; that is answered here. A missing parent adds a did-you-mean
//! suggestion from the schema's key list, which the shim does not carry: delegated.

use std::path::Path;

use serde_json::{Map, Value};

use crate::native::config::{self, edit, subset};
use crate::native::{Context, Env, Finished, Handled};

/// The top-level keys a native write may touch.
const SECTIONS: [&str; 3] = ["providers", "passthrough", "work"];

/// What the command asks for.
pub(super) enum Request<'a> {
    /// `config set <key> <value> [--json] [--scope host]`.
    Set {
        key: &'a str,
        raw: &'a str,
        as_json: bool,
        scope: &'a str,
    },
    /// `config unset <key> [--scope host]`.
    Unset { key: &'a str, scope: &'a str },
}

/// The result of one planning pass over the document as it is now.
enum Plan {
    /// New bytes for the host file, and what to print.
    Write { text: String, stdout: String },
    /// A refusal Python prints too (nothing is written).
    Refuse { stderr: String },
}

type Refusal = &'static str;

/// Runs the request: plans it with no side effect, then takes the lock, plans again over
/// what is on disk now and, for a write, replaces the file.
pub(super) fn run(request: &Request<'_>, ctx: &Context) -> Handled {
    // Decide everything first, so a delegation never leaves a trace.
    let paths = match plan(request, &ctx.env) {
        Ok((paths, _)) => paths,
        Err(reason) => return Handled::Delegate(reason),
    };
    match commit(request, ctx, &paths) {
        Ok(Plan::Write { stdout, .. }) => Handled::Done(Finished {
            stdout: stdout.into_bytes(),
            ..Finished::default()
        }),
        Ok(Plan::Refuse { stderr }) => Handled::Done(Finished {
            stderr: stderr.into_bytes(),
            code: 1,
            ..Finished::default()
        }),
        Err(reason) => Handled::Delegate(reason),
    }
}

/// Takes the lock Python takes (for a refusal too), plans again over what is on disk now
/// and, for a write, replaces the file. A plan that now delegates delegates (the lock
/// file, which Python makes as well, is all that is left).
fn commit(request: &Request<'_>, ctx: &Context, paths: &config::Paths) -> Result<Plan, Refusal> {
    let _lock = lock(&paths.config)?;
    let (paths, plan) = plan(request, &ctx.env)?;
    if let Plan::Write { text, .. } = &plan {
        write_atomically(&paths.config, text.as_bytes())?;
        drop_shared_effective(&paths.home);
    }
    Ok(plan)
}

/// One planning pass: the loader's decision, the edit, the checks, the output.
fn plan(request: &Request<'_>, env: &Env) -> Result<(config::Paths, Plan), Refusal> {
    not_a_controller(env)?;
    let host = config::load(env)?;
    let paths = host.paths.clone();
    if switch_in_flight(&paths.home)? {
        return Err("a host runtime switch file (the freeze rule is the payload's)");
    }
    if cache_has_non_utf8_names(&paths.home) {
        return Err("a shared-cache file name that is not UTF-8 (Python's glob would remove it)");
    }
    let old_text = config::read_text(&paths.config, env)?;
    if config::parse_text(&old_text)? != host.doc {
        return Err("the host document changed while it was read");
    }
    if symlink(&paths.config)? {
        return Err("a host config that is a symlink");
    }
    let (change_parts, change_value, key, stdout) = match request {
        Request::Set {
            key,
            raw,
            as_json,
            scope,
        } => {
            host_scope(scope)?;
            let parts = split(key)?;
            let (value, repr) = coerce(raw, *as_json)?;
            (parts, Some(value), *key, format!("✓ {key} = {repr}\n"))
        }
        Request::Unset { key, scope } => {
            host_scope(scope)?;
            (split(key)?, None, *key, format!("✓ unset {key}\n"))
        }
    };
    let parts: Vec<&str> = change_parts.iter().map(String::as_str).collect();
    let mut doc = host.doc;
    if let Some(value) = change_value {
        tree_set(&mut doc, &parts, value.clone())?;
        check_valid(&doc)?;
        let text = edit::apply(
            &old_text,
            &edit::Change::Set {
                path: &parts,
                value: &value,
            },
        )?;
        verify(&text, &doc)?;
        return Ok((paths, Plan::Write { text, stdout }));
    }
    if !tree_unset(&mut doc, &parts)? {
        // The parent is there and the key is not: Python's plain refusal.
        return Ok((
            paths,
            Plan::Refuse {
                stderr: format!("✗ {key} is not set\n"),
            },
        ));
    }
    check_valid(&doc)?;
    let text = edit::apply(&old_text, &edit::Change::Unset { path: &parts })?;
    verify(&text, &doc)?;
    Ok((paths, Plan::Write { text, stdout }))
}

/// The seat prefix `guard.is_controller` refuses a host write for.
const CONTROLLER_PREFIX: &str = "ctrl/";

/// `config_store.guard_hq_registry_controller`: the actor is `$BH_DEV` (empty is unset;
/// the `BH_CREW` and `WS_*` fallbacks never reach a native port), and a controller seat's
/// write is the payload's refusal.
fn not_a_controller(env: &Env) -> Result<(), Refusal> {
    let actor = env
        .text("BH_DEV")
        .map_err(|()| "a BH_DEV that is not UTF-8")?
        .unwrap_or_default();
    if actor.starts_with(CONTROLLER_PREFIX) {
        return Err("a controller seat in BH_DEV (the payload refuses its host write)");
    }
    Ok(())
}

/// `--scope` absent or `host`: the host document. Anything else (`fleet`, or a value
/// Python refuses itself) is not this port's.
fn host_scope(scope: &str) -> Result<(), Refusal> {
    match scope {
        "" | "host" => Ok(()),
        "fleet" => Err("--scope fleet publishes the fleet layer"),
        _ => Err("a --scope value Python refuses itself"),
    }
}

/// `config.split_key`, for the keys this port writes: printable ASCII, the non-empty
/// dot-separated parts, the first one a section the port knows.
fn split(key: &str) -> Result<Vec<String>, Refusal> {
    if !key.chars().all(|c| (' '..='~').contains(&c)) {
        return Err("a key with a character the port does not echo");
    }
    let parts: Vec<String> = key
        .split('.')
        .filter(|p| !p.is_empty())
        .map(str::to_string)
        .collect();
    match parts.first() {
        Some(first) if SECTIONS.contains(&first.as_str()) => Ok(parts),
        _ => Err("a key outside the sections the port writes (fleet-owned, hq, plugins, ...)"),
    }
}

/// `config_edit.coerce_value` and the `repr` the command prints, for the values the port
/// writes.
fn coerce(raw: &str, as_json: bool) -> Result<(Value, String), Refusal> {
    if !raw.chars().all(|c| (' '..='~').contains(&c)) {
        return Err("a value with a character the port does not echo");
    }
    let value = if as_json {
        serde_json::from_str::<Value>(raw).map_err(|_| "JSON the port does not read")?
    } else if raw.eq_ignore_ascii_case("true") {
        Value::Bool(true)
    } else if raw.eq_ignore_ascii_case("false") {
        Value::Bool(false)
    } else if is_decimal(raw) {
        Value::from(raw.parse::<i64>().map_err(|_| "an integer past 64 bits")?)
    } else {
        Value::String(raw.to_string())
    };
    let repr = py_repr(&value).ok_or("a value whose Python repr the port does not write")?;
    Ok((value, repr))
}

/// `re.fullmatch(r"-?\d+", raw)`, ASCII (the caller refused everything else).
fn is_decimal(raw: &str) -> bool {
    let digits = raw.strip_prefix('-').unwrap_or(raw);
    !digits.is_empty() && digits.chars().all(|c| c.is_ascii_digit())
}

/// Python's `repr` of a value of the kinds the port writes.
fn py_repr(value: &Value) -> Option<String> {
    match value {
        Value::Bool(true) => Some("True".to_string()),
        Value::Bool(false) => Some("False".to_string()),
        Value::Number(n) => n.as_i64().map(|i| i.to_string()),
        Value::String(s) if edit::plain_safe(s) => Some(format!("'{s}'")),
        Value::Array(items) if !items.is_empty() => {
            let shown: Option<Vec<String>> = items
                .iter()
                .map(|item| match item {
                    Value::String(_) => py_repr(item),
                    _ => None,
                })
                .collect();
            Some(format!("[{}]", shown?.join(", ")))
        }
        _ => None,
    }
}

/// `config_edit._set_in`'s tree edit: missing (or null) parents become mappings, a scalar
/// on the way is Python's own refusal.
fn tree_set(doc: &mut Value, parts: &[&str], value: Value) -> Result<(), Refusal> {
    let Some((leaf, parents)) = parts.split_last() else {
        return Err("an empty key");
    };
    let mut node = doc
        .as_object_mut()
        .ok_or("a document that is not a mapping")?;
    for part in parents {
        let child = node
            .entry((*part).to_string())
            .or_insert_with(|| Value::Object(Map::new()));
        if child.is_null() {
            *child = Value::Object(Map::new());
        }
        node = child
            .as_object_mut()
            .ok_or("a scalar on the key path (Python refuses with its own wording)")?;
    }
    node.insert((*leaf).to_string(), value);
    Ok(())
}

/// `config_edit._unset_in`'s tree edit: `Ok(true)` when the key was removed (and the
/// mappings it emptied), `Ok(false)` when its parent is there and it is not.
fn tree_unset(doc: &mut Value, parts: &[&str]) -> Result<bool, Refusal> {
    fn remove(node: &mut Map<String, Value>, parts: &[&str]) -> Result<bool, Refusal> {
        match parts {
            [] => Err("an empty key"),
            [leaf] => Ok(node.shift_remove(*leaf).is_some()),
            [first, rest @ ..] => {
                let child = node
                    .get_mut(*first)
                    .and_then(Value::as_object_mut)
                    .ok_or("a parent that is not there (Python suggests a close key)")?;
                let found = remove(child, rest)?;
                if found && child.is_empty() {
                    node.shift_remove(*first);
                }
                Ok(found)
            }
        }
    }
    remove(
        doc.as_object_mut()
            .ok_or("a document that is not a mapping")?,
        parts,
    )
}

/// Whether the edited document is one the payload accepts silently: inside the native
/// subset, `work.review_gate` aside (a free string in the payload's schema).
fn check_valid(doc: &Value) -> Result<(), Refusal> {
    let mut probe = doc.clone();
    if let Some(gate) = probe.get_mut("work").and_then(|w| w.get_mut("review_gate")) {
        if gate.as_str().is_some_and(edit::plain_safe) {
            *gate = Value::from("human");
        }
    }
    match subset::refusal(&probe) {
        None => Ok(()),
        Some(_) => Err("an edit that leaves the native subset (the payload validates it)"),
    }
}

/// The edited text, read back through the loader, must hold exactly the tree Python's
/// edit builds.
fn verify(text: &str, expected: &Value) -> Result<(), Refusal> {
    match config::parse_text(text) {
        Ok(read) if &read == expected => Ok(()),
        _ => Err("an edit that does not read back as the intended document"),
    }
}

/// Whether `$BH_HOME/switch.json` exists (even as a dangling link): the host-config
/// freeze (host runtime ADR Decision 13) is the payload's to apply.
fn switch_in_flight(home: &Path) -> Result<bool, Refusal> {
    match home.join("switch.json").symlink_metadata() {
        Ok(_) => Ok(true),
        Err(e)
            if matches!(
                e.kind(),
                std::io::ErrorKind::NotFound | std::io::ErrorKind::NotADirectory
            ) =>
        {
            Ok(false)
        }
        Err(_) => Err("a switch file the port cannot probe"),
    }
}

/// Whether `path` is a symlink: Python's `os.replace` swaps the link itself for a file,
/// which the port leaves to it.
fn symlink(path: &Path) -> Result<bool, Refusal> {
    path.symlink_metadata()
        .map(|meta| meta.file_type().is_symlink())
        .map_err(|_| "a host config the port cannot stat")
}

/// An exclusive advisory lock on `.<name>.lock` beside `path` (`yaml_store.transaction`),
/// released when dropped.
#[cfg(unix)]
fn lock(path: &Path) -> Result<std::fs::File, Refusal> {
    use std::fs::OpenOptions;

    let (dir, name) = split_path(path)?;
    let file = OpenOptions::new()
        .read(true)
        .append(true)
        .create(true)
        .open(dir.join(format!(".{name}.lock")))
        .map_err(|_| "a lock file the port cannot open")?;
    rustix::fs::flock(&file, rustix::fs::FlockOperation::LockExclusive)
        .map_err(|_| "a lock the port cannot take")?;
    Ok(file)
}

#[cfg(not(unix))]
fn lock(_path: &Path) -> Result<std::fs::File, Refusal> {
    Err("host config writes are Unix-only natively")
}

fn split_path(path: &Path) -> Result<(&Path, &str), Refusal> {
    let dir = path.parent().ok_or("a config path with no directory")?;
    let name = path
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or("a config file name that is not UTF-8")?;
    Ok((dir, name))
}

/// `yaml_store.save_path`: a temporary file beside `path`, written, synced, given the
/// target's mode and renamed over it; a failure before the rename leaves the original
/// untouched and removes the temporary file.
#[cfg(unix)]
fn write_atomically(path: &Path, bytes: &[u8]) -> Result<(), Refusal> {
    use std::io::Write;
    use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};

    let (dir, name) = split_path(path)?;
    let mode = std::fs::metadata(path)
        .map_err(|_| "a host config the port cannot stat")?
        .permissions()
        .mode()
        & 0o777;
    let temporary = dir.join(format!(".{name}.bh-{}", std::process::id()));
    let result = (|| -> std::io::Result<()> {
        let mut file = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&temporary)?;
        file.write_all(bytes)?;
        file.sync_all()?;
        std::fs::set_permissions(&temporary, std::fs::Permissions::from_mode(mode))?;
        std::fs::rename(&temporary, path)
    })();
    if result.is_err() {
        let _ = std::fs::remove_file(&temporary);
        return Err("a write the port could not finish (the original is untouched)");
    }
    // `_fsync_directory`: best effort.
    if let Ok(directory) = std::fs::File::open(dir) {
        let _ = directory.sync_all();
    }
    Ok(())
}

#[cfg(not(unix))]
fn write_atomically(_path: &Path, _bytes: &[u8]) -> Result<(), Refusal> {
    Err("host config writes are Unix-only natively")
}

/// Whether `<home>/state/hq-effective-config/` holds a name that is not UTF-8: Python's
/// glob would unlink a `*.json` among them where the port's drop skips it, so a write
/// that finds one delegates (fail closed) rather than leave it behind.
fn cache_has_non_utf8_names(home: &Path) -> bool {
    let Ok(entries) = std::fs::read_dir(home.join("state").join("hq-effective-config")) else {
        return false;
    };
    entries
        .flatten()
        .any(|entry| entry.file_name().to_str().is_none())
}

/// `config_store._drop_shared_effective`: every `*.json` in
/// `<home>/state/hq-effective-config/`; the first failure ends it, as it does there.
fn drop_shared_effective(home: &Path) {
    let directory = home.join("state").join("hq-effective-config");
    let Ok(entries) = std::fs::read_dir(directory) else {
        return;
    };
    for entry in entries.flatten() {
        let is_json = entry
            .file_name()
            .to_str()
            .is_some_and(|name| name.strip_suffix(".json").is_some());
        if is_json && std::fs::remove_file(entry.path()).is_err() {
            return;
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use std::fs;
    use std::path::PathBuf;

    use serde_json::json;

    use super::*;

    const DOC: &str = "# Fixture\nschema_version: 1\nproviders: [github]\nwork:\n  max_commits: 4\n  review_gate: human   # planted\n  validate_cmd: 'true'\npassthrough:\n  bd_enabled: true\n";

    fn world(name: &str, text: &str) -> (PathBuf, Context) {
        let root =
            std::env::temp_dir().join(format!("bh-native-cfgw-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("home")).unwrap();
        fs::create_dir_all(root.join("bh")).unwrap();
        fs::write(root.join("bh/config.yaml"), text).unwrap();
        let env = Env::of(&[
            ("HOME", root.join("home").to_str().unwrap()),
            ("BH_HOME", root.join("bh").to_str().unwrap()),
        ]);
        (root, Context::new(env, PathBuf::from("/")))
    }

    fn set<'a>(key: &'a str, raw: &'a str, as_json: bool, scope: &'a str) -> Request<'a> {
        Request::Set {
            key,
            raw,
            as_json,
            scope,
        }
    }

    fn done(handled: Handled) -> (String, String, u8) {
        match handled {
            Handled::Done(f) => (
                String::from_utf8(f.stdout).unwrap(),
                String::from_utf8(f.stderr).unwrap(),
                f.code,
            ),
            Handled::Delegate(reason) => panic!("delegated: {reason}"),
        }
    }

    #[test]
    fn values_coerce_as_python_does_and_print_their_repr() {
        let got = |raw: &str, as_json: bool| coerce(raw, as_json);
        assert_eq!(got("true", false).unwrap(), (json!(true), "True".into()));
        assert_eq!(got("FaLsE", false).unwrap(), (json!(false), "False".into()));
        assert_eq!(got("-7", false).unwrap(), (json!(-7), "-7".into()));
        assert_eq!(got("007", false).unwrap(), (json!(7), "7".into()));
        assert_eq!(
            got("agent", false).unwrap(),
            (json!("agent"), "'agent'".into())
        );
        assert_eq!(
            got("[\"a\", \"b\"]", true).unwrap(),
            (json!(["a", "b"]), "['a', 'b']".into())
        );
        assert_eq!(got("5", true).unwrap(), (json!(5), "5".into()));
        for (raw, as_json) in [
            ("1.5", true),
            ("null", true),
            ("{}", true),
            ("[]", true),
            ("[1]", true),
            ("nope", true),
            ("é", false),
            ("a'b", false),
            ("99999999999999999999", false),
        ] {
            assert!(got(raw, as_json).is_err(), "{raw:?}");
        }
        assert_eq!(got("true", true).unwrap(), (json!(true), "True".into()));
    }

    #[test]
    fn a_set_writes_the_edit_and_a_delegation_writes_nothing() {
        let (root, ctx) = world("set", DOC);
        let file = root.join("bh/config.yaml");
        let (out, err, code) = done(run(&set("work.max_commits", "9", false, ""), &ctx));
        assert_eq!(
            (out.as_str(), err.as_str(), code),
            ("✓ work.max_commits = 9\n", "", 0)
        );
        assert_eq!(
            fs::read_to_string(&file).unwrap(),
            DOC.replace("max_commits: 4", "max_commits: 9")
        );
        assert!(root.join("bh/.config.yaml.lock").exists());
        // Every delegation leaves the file as it is and prints nothing.
        let before = fs::read_to_string(&file).unwrap();
        for request in [
            set("work.max_commits", "notanint", false, ""),
            set("work.max_commits", "9", false, "fleet"),
            set("work.max_commits", "9", false, "bogus"),
            set("hives.xy.work.max_commits", "9", false, ""),
            set("hq.route", "api", false, ""),
            set("work.max_commits", "0", false, ""),
            set("work.max_commits", "1.5", true, ""),
            set("work.review_gate", "has: colon", false, ""),
            set("work.validate_cmd", "x", false, ""),
            set("work.max_commits.deeper", "1", false, ""),
            set("", "1", false, ""),
            Request::Unset {
                key: "work.nope.x",
                scope: "",
            },
            Request::Unset {
                key: "work.max_commits",
                scope: "fleet",
            },
            Request::Unset {
                key: "schema_version",
                scope: "",
            },
        ] {
            let handled = run(&request, &ctx);
            assert!(matches!(handled, Handled::Delegate(_)), "{handled:?}");
            assert_eq!(fs::read_to_string(&file).unwrap(), before);
        }
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_free_review_gate_string_is_written_but_a_bad_gate_value_is_not() {
        let (root, ctx) = world("gate", DOC);
        let (out, ..) = done(run(&set("work.review_gate", "agent", false, "host"), &ctx));
        assert_eq!(out, "✓ work.review_gate = 'agent'\n");
        assert!(fs::read_to_string(root.join("bh/config.yaml"))
            .unwrap()
            .contains("review_gate: agent   # planted"));
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn an_unset_removes_the_key_prunes_and_refuses_a_missing_leaf_as_python_does() {
        let (root, ctx) = world("unset", DOC);
        let file = root.join("bh/config.yaml");
        let (out, ..) = done(run(
            &Request::Unset {
                key: "passthrough.bd_enabled",
                scope: "host",
            },
            &ctx,
        ));
        assert_eq!(out, "✓ unset passthrough.bd_enabled\n");
        assert!(!fs::read_to_string(&file).unwrap().contains("passthrough"));
        let before = fs::read_to_string(&file).unwrap();
        let (out, err, code) = done(run(
            &Request::Unset {
                key: "work.integration_branch",
                scope: "",
            },
            &ctx,
        ));
        assert_eq!(
            (out.as_str(), err.as_str(), code),
            ("", "✗ work.integration_branch is not set\n", 1)
        );
        assert_eq!(fs::read_to_string(&file).unwrap(), before);
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_loader_conditions_delegate_a_write_too() {
        // An HQ checkout (the fleet layer may take part), a switch file, a symlinked
        // config, a document outside the subset, a missing file.
        let (root, ctx) = world("loader", DOC);
        let req = set("work.max_commits", "9", false, "");
        fs::create_dir_all(root.join("bh/hq")).unwrap();
        assert!(matches!(run(&req, &ctx), Handled::Delegate(_)));
        fs::remove_dir_all(root.join("bh/hq")).unwrap();
        fs::write(root.join("bh/switch.json"), "{}").unwrap();
        assert!(matches!(run(&req, &ctx), Handled::Delegate(_)));
        fs::remove_file(root.join("bh/switch.json")).unwrap();
        fs::write(root.join("bh/config.yaml"), "schema_version: 1\nhq: {}\n").unwrap();
        assert!(matches!(run(&req, &ctx), Handled::Delegate(_)));
        fs::remove_file(root.join("bh/config.yaml")).unwrap();
        assert!(matches!(run(&req, &ctx), Handled::Delegate(_)));
        assert!(!root.join("bh/config.yaml").exists());
        fs::write(root.join("real.yaml"), DOC).unwrap();
        std::os::unix::fs::symlink(root.join("real.yaml"), root.join("bh/config.yaml")).unwrap();
        assert!(matches!(run(&req, &ctx), Handled::Delegate(_)));
        assert_eq!(fs::read_to_string(root.join("real.yaml")).unwrap(), DOC);
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_controller_seat_delegates_and_any_other_seat_writes() {
        // bh-8snmro: `BH_DEV` is a native variable; only the payload's controller refusal
        // depends on it.
        let (root, mut ctx) = world("seat", DOC);
        let base = [
            ("HOME", root.join("home").display().to_string()),
            ("BH_HOME", root.join("bh").display().to_string()),
        ];
        let with = |seat: &str| {
            let mut pairs: Vec<(&str, &str)> = base.iter().map(|(k, v)| (*k, v.as_str())).collect();
            pairs.push(("BH_DEV", seat));
            Env::of(&pairs)
        };
        for seat in ["ctrl/watch", "ctrl/"] {
            ctx.env = with(seat);
            let req = set("work.max_commits", "9", false, "");
            assert!(matches!(run(&req, &ctx), Handled::Delegate(_)), "{seat}");
            let req = Request::Unset {
                key: "work.max_commits",
                scope: "",
            };
            assert!(matches!(run(&req, &ctx), Handled::Delegate(_)), "{seat}");
            assert_eq!(
                fs::read_to_string(root.join("bh/config.yaml")).unwrap(),
                DOC
            );
        }
        for seat in ["dev/x", "cust/x", " ctrl/x", "CTRL/x", ""] {
            ctx.env = with(seat);
            let (out, err, code) = done(run(&set("work.max_commits", "9", false, ""), &ctx));
            assert_eq!(
                (out.as_str(), err.as_str(), code),
                ("✓ work.max_commits = 9\n", "", 0)
            );
            fs::write(root.join("bh/config.yaml"), DOC).unwrap();
        }
        fs::remove_dir_all(&root).unwrap();
    }

    /// Linux only: APFS refuses to create a name that is not UTF-8 (`EILSEQ`), so the
    /// case cannot arise on macOS.
    #[cfg(target_os = "linux")]
    #[test]
    fn a_non_utf8_cache_name_delegates_the_write_untouched() {
        use std::ffi::OsStr;
        use std::os::unix::ffi::OsStrExt;
        let (root, ctx) = world("nonutf8", DOC);
        let cache = root.join("bh/state/hq-effective-config");
        fs::create_dir_all(&cache).unwrap();
        let odd = cache.join(OsStr::from_bytes(b"caf\xe9.json"));
        fs::write(&odd, "{}").unwrap();
        fs::write(cache.join("a.json"), "{}").unwrap();
        let req = set("work.max_commits", "9", false, "");
        assert!(matches!(run(&req, &ctx), Handled::Delegate(_)));
        assert_eq!(
            fs::read_to_string(root.join("bh/config.yaml")).unwrap(),
            DOC
        );
        assert!(odd.exists() && cache.join("a.json").exists());
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_write_keeps_the_mode_and_drops_the_shared_cache() {
        use std::os::unix::fs::PermissionsExt;
        let (root, ctx) = world("mode", DOC);
        let file = root.join("bh/config.yaml");
        fs::set_permissions(&file, fs::Permissions::from_mode(0o640)).unwrap();
        let cache = root.join("bh/state/hq-effective-config");
        fs::create_dir_all(&cache).unwrap();
        fs::write(cache.join("a.json"), "{}").unwrap();
        fs::write(cache.join("keep.txt"), "x").unwrap();
        done(run(&set("work.max_commits", "9", false, ""), &ctx));
        assert_eq!(
            fs::metadata(&file).unwrap().permissions().mode() & 0o777,
            0o640
        );
        assert!(!cache.join("a.json").exists() && cache.join("keep.txt").exists());
        let leftovers: Vec<_> = fs::read_dir(root.join("bh"))
            .unwrap()
            .flatten()
            .map(|e| e.file_name().to_string_lossy().to_string())
            .filter(|n| n.starts_with(".config.yaml.bh-"))
            .collect();
        assert!(leftovers.is_empty(), "{leftovers:?}");
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn the_tree_edits_follow_python() {
        let mut doc = json!({"a": {"b": {"c": 1}}, "z": 1});
        assert!(tree_unset(&mut doc, &["a", "b", "c"]).unwrap());
        assert_eq!(doc, json!({"z": 1}));
        assert!(!tree_unset(&mut doc, &["z2"]).unwrap());
        assert!(tree_unset(&mut doc, &["q", "r"]).is_err());
        let mut doc = json!({"a": null});
        tree_set(&mut doc, &["a", "b"], json!(1)).unwrap();
        assert_eq!(doc, json!({"a": {"b": 1}}));
        assert!(tree_set(&mut doc, &["a", "b", "c"], json!(1)).is_err());
    }
}
