//! The workspace root and the worktree root as the payload resolves them (bh-unho8s), for
//! a shell that names neither `$GIT_WORKSPACE` nor `$BH_WORKTREES`.
//!
//! - **Workspace** (`identity.workspace_root`, `$GIT_WORKSPACE` blank): config
//!   `git_workspace` (a document holding one delegates: its modes are not ported), else
//!   `~/workspace` when it holds clones, else `<home>/ws`. "Holds clones" is
//!   `identity._legacy_workspace_populated`: a `*/*/*/.git` below it (the walk stops at
//!   the first), or a registered hive whose `<root>/<provider>/<org>/<repo>/.git` is a
//!   directory. The payload hands the result to every child as `GIT_WORKSPACE`, and so
//!   does a port that starts `bd`.
//! - **Worktrees** (`config_paths.worktrees_root`, `$BH_WORKTREES` empty, Linux):
//!   `<temp>/bh-worktrees` in ephemeral mode (the default) when `worktrees.allow_tmpfs`
//!   opts in, when `<temp>` is not memory-backed (`statfs(2)` of its nearest existing
//!   ancestor is neither tmpfs nor ramfs), or when it already holds worktrees; else
//!   `worktrees.path`, else `<home>/worktrees`.
//!
//! Anything a probe cannot tell delegates.

use std::path::{Path, PathBuf};
use std::{fs, io};

use serde_json::{Map, Value};

use crate::native::config::Refusal;
use crate::native::Env;

/// `statfs(2)` `f_type` of the memory-backed file systems
/// (`config_paths.MEMORY_BACKED_MAGICS`).
const MEMORY_BACKED: [u32; 2] = [0x0102_1994, 0x8584_58f6];

/// Python's `str.isspace`: Unicode whitespace and the four ASCII separators.
fn blank(text: &str) -> bool {
    text.chars()
        .all(|c| c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c))
}

/// Whether the payload would fill `GIT_WORKSPACE` in its children's environment
/// (`run._set`): the variable is unset or blank.
pub(super) fn workspace_unset(env: &Env) -> Result<bool, Refusal> {
    Ok(env
        .text("GIT_WORKSPACE")
        .map_err(|()| "a GIT_WORKSPACE that is not UTF-8")?
        .is_none_or(blank))
}

/// `identity.workspace_root()`: resolved, as text. `home` is `config.home()`, `doc` the
/// effective config.
pub(super) fn workspace_root(env: &Env, home: &Path, doc: &Value) -> Result<String, Refusal> {
    if workspace_unset(env)? {
        return derived(env, home, doc);
    }
    let raw = env
        .text("GIT_WORKSPACE")
        .map_err(|()| "a GIT_WORKSPACE that is not UTF-8")?
        .unwrap_or_default();
    if raw.trim() != raw || raw.chars().any(char::is_control) {
        return Err("a GIT_WORKSPACE with surrounding blanks or a control character");
    }
    if raw.starts_with('~') {
        return Err("a GIT_WORKSPACE that needs `~` expanded");
    }
    resolved(Path::new(raw)).ok_or("a GIT_WORKSPACE that does not resolve")
}

/// `str(Path(p).resolve())` for a path that exists and is UTF-8.
fn resolved(path: &Path) -> Option<String> {
    let real = fs::canonicalize(path).ok()?;
    real.to_str().map(str::to_string)
}

/// The root with no `$GIT_WORKSPACE`.
fn derived(env: &Env, home: &Path, doc: &Value) -> Result<String, Refusal> {
    let section = doc.get("git_workspace");
    if section.is_some_and(|v| !(v.is_null() || v.as_object().is_some_and(Map::is_empty))) {
        return Err("a git_workspace section (the payload resolves the root from it)");
    }
    let legacy = user_home(env)?.join("workspace");
    let root = if holds_clones(&legacy)? || holds_a_hive(&legacy, doc)? {
        legacy
    } else {
        home.join("ws")
    };
    resolved(&root).ok_or("a derived workspace root that does not resolve")
}

/// `Path.home()`, from an absolute `$HOME`.
fn user_home(env: &Env) -> Result<PathBuf, Refusal> {
    env.text("HOME")
        .map_err(|()| "a HOME that is not UTF-8")?
        .map(PathBuf::from)
        .filter(|home| home.is_absolute())
        .ok_or("no absolute HOME")
}

/// Whether a probe's error shows the path is not there.
fn absent(err: &io::Error) -> bool {
    matches!(
        err.kind(),
        io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
    )
}

/// `path.stat()`, `None` when it is not there.
fn stat(path: &Path) -> Result<Option<fs::Metadata>, Refusal> {
    match fs::metadata(path) {
        Ok(meta) => Ok(Some(meta)),
        Err(err) if absent(&err) => Ok(None),
        Err(_) => Err("a root probe the port cannot read"),
    }
}

fn is_dir(path: &Path) -> Result<bool, Refusal> {
    Ok(stat(path)?.is_some_and(|meta| meta.is_dir()))
}

/// The directories in `dir` (symlinks followed, as `glob` follows them).
fn subdirectories(dir: &Path) -> Result<Vec<PathBuf>, Refusal> {
    const UNREAD: Refusal = "a root the port cannot list";
    let mut found = Vec::new();
    for entry in fs::read_dir(dir).map_err(|_| UNREAD)? {
        let path = entry.map_err(|_| UNREAD)?.path();
        if is_dir(&path)? {
            found.push(path);
        }
    }
    Ok(found)
}

/// `root.is_dir() and any(root.glob("*/*/*/.git"))`.
fn holds_clones(root: &Path) -> Result<bool, Refusal> {
    if !is_dir(root)? {
        return Ok(false);
    }
    for provider in subdirectories(root)? {
        for org in subdirectories(&provider)? {
            for repo in subdirectories(&org)? {
                // The payload finds `.git` by listing the folder: one that can be entered
                // and not listed is skipped there, and a link leading nowhere is listed.
                fs::read_dir(&repo).map_err(|_| "a root the port cannot list")?;
                let git = repo.join(".git");
                if stat(&git)?.is_some() {
                    return Ok(true);
                }
                if git.symlink_metadata().is_ok() {
                    return Err("a .git link that leads nowhere");
                }
            }
        }
    }
    Ok(false)
}

/// Whether a registered hive has a clone below `root` (`managed_repo_path`).
fn holds_a_hive(root: &Path, doc: &Value) -> Result<bool, Refusal> {
    const SHAPE: Refusal = "a managed_repos the port cannot read";
    let hives = match doc.get("managed_repos") {
        None | Some(Value::Null) => return Ok(false),
        Some(value) => value.as_array().ok_or(SHAPE)?,
    };
    for hive in hives {
        let hive = hive.as_object().ok_or(SHAPE)?;
        let mut path = root.to_path_buf();
        for key in ["provider", "org", "repo"] {
            match hive.get(key) {
                None => {}
                Some(value) => path.push(value.as_str().ok_or(SHAPE)?),
            }
        }
        if is_dir(&path.join(".git"))? {
            return Ok(true);
        }
    }
    Ok(false)
}

/// An absolute path `str(Path(value))` prints unchanged.
fn normal(path: &str) -> bool {
    path.strip_prefix('/').is_some_and(|rest| {
        !rest.is_empty()
            && rest
                .split('/')
                .all(|part| !part.is_empty() && part != "." && part != "..")
            && !path.contains('\0')
    })
}

/// `config.worktrees_root()`, the one root on Linux, as text `Path` prints unchanged.
pub(super) fn worktrees_root(env: &Env, home: &Path, doc: &Value) -> Result<String, Refusal> {
    if !cfg!(target_os = "linux") {
        return Err("worktree roots off Linux (the payload weighs a macOS legacy root)");
    }
    let var = |name: &str| {
        env.text(name)
            .map_err(|()| "a path variable that is not UTF-8")
    };
    if var("WS_WORKTREES")?.is_some() {
        return Err("a WS_WORKTREES the payload refuses");
    }
    let root = match var("BH_WORKTREES")?.filter(|v| !v.is_empty()) {
        Some(root) => root.to_string(),
        None => default_root(env, home, doc)?,
    };
    if normal(&root) {
        Ok(root)
    } else {
        Err("a worktree root that Path would rewrite")
    }
}

/// The root with no `$BH_WORKTREES`.
fn default_root(env: &Env, home: &Path, doc: &Value) -> Result<String, Refusal> {
    const SHAPE: Refusal = "a worktrees section the port cannot read";
    let section = match doc.get("worktrees") {
        None | Some(Value::Null) => None,
        Some(value) => Some(value.as_object().ok_or(SHAPE)?),
    };
    let flag = |key: &str, default: bool| match section.and_then(|s| s.get(key)) {
        None => Ok(default),
        Some(value) => value.as_bool().ok_or(SHAPE),
    };
    let text = |path: PathBuf| {
        path.to_str()
            .map(str::to_string)
            .ok_or("a worktree root that is not UTF-8")
    };
    if flag("ephemeral", true)? {
        let temp = temp_dir(env)?.join("bh-worktrees");
        // `$BH_WORKTREES_ALLOW_TMPFS` opts in too; no port runs with it set
        // ([`Env::startup_doubt`]).
        if flag("allow_tmpfs", false)? || !memory_backed(&temp)? || in_use(&temp)? {
            return text(temp);
        }
    }
    match section.and_then(|s| s.get("path")) {
        None | Some(Value::Null) => text(home.join("worktrees")),
        Some(value) => match value.as_str().ok_or(SHAPE)? {
            "" => text(home.join("worktrees")),
            path if path.starts_with('~') => Err("a worktrees.path that needs `~` expanded"),
            path => Ok(path.to_string()),
        },
    }
}

/// `tempfile.gettempdir()`: the first of `$TMPDIR`, `$TEMP`, `$TMP` and `/tmp`. One that
/// is not a directory this process can write delegates, rather than walk the list on.
fn temp_dir(env: &Env) -> Result<PathBuf, Refusal> {
    temp_dir_with(env, has_room)
}

/// [`temp_dir`] with the room probe handed in.
fn temp_dir_with(env: &Env, room: fn(&Path) -> bool) -> Result<PathBuf, Refusal> {
    let mut chosen = "/tmp";
    for name in ["TMPDIR", "TEMP", "TMP"] {
        let value = env
            .text(name)
            .map_err(|()| "a path variable that is not UTF-8")?;
        if let Some(value) = value.filter(|v| !v.is_empty()) {
            chosen = value;
            break;
        }
    }
    let access = rustix::fs::Access::WRITE_OK | rustix::fs::Access::EXEC_OK;
    let path = Path::new(chosen);
    if normal(chosen) && is_dir(path)? && rustix::fs::access(path, access).is_ok() && room(path) {
        Ok(path.to_path_buf())
    } else {
        Err("a temp directory the payload would pass over")
    }
}

/// Whether a small file can still be made on `path`'s file system: the payload tries, and
/// passes over a full one.
fn has_room(path: &Path) -> bool {
    rustix::fs::statvfs(path).is_ok_and(|v| v.f_bavail > 0 && (v.f_files == 0 || v.f_favail > 0))
}

/// `config.is_memory_backed(path)`.
#[cfg(target_os = "linux")]
fn memory_backed(path: &Path) -> Result<bool, Refusal> {
    let mut probe = path;
    while stat(probe)?.is_none() {
        let Some(parent) = probe.parent() else { break };
        probe = parent;
    }
    let found = rustix::fs::statfs(probe).map_err(|_| "a file system that cannot be read")?;
    // `f_type` is the low 32 bits, as the payload masks it.
    let magic = u32::try_from(i128::from(found.f_type) & 0xffff_ffff).unwrap_or_default();
    Ok(MEMORY_BACKED.contains(&magic))
}

#[cfg(not(target_os = "linux"))]
fn memory_backed(_path: &Path) -> Result<bool, Refusal> {
    Err("a file system type read off Linux")
}

/// `config_paths._in_use`: a directory with any entry.
fn in_use(root: &Path) -> Result<bool, Refusal> {
    if !is_dir(root)? {
        return Ok(false);
    }
    Ok(fs::read_dir(root)
        .map_err(|_| "a temp worktree root the port cannot list")?
        .next()
        .is_some())
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;

    struct Scratch(PathBuf);

    impl Scratch {
        fn new(name: &str) -> Self {
            let root = std::env::temp_dir().join(format!("bh-roots-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&root);
            fs::create_dir_all(&root).unwrap();
            Self(fs::canonicalize(root).unwrap())
        }

        fn dir(&self, path: &str) -> PathBuf {
            let path = self.0.join(path);
            fs::create_dir_all(&path).unwrap();
            path
        }

        fn text(&self, path: &str) -> String {
            self.0.join(path).to_str().unwrap().to_string()
        }
    }

    impl Drop for Scratch {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn the_workspace_is_the_legacy_one_only_when_it_holds_clones() {
        let world = Scratch::new("workspace");
        let home = world.dir("bh");
        world.dir("bh/ws");
        let user = world.text("user");
        let env = Env::of(&[("HOME", &user), ("GIT_WORKSPACE", "  ")]);
        let root = |doc: &Value| workspace_root(&env, &home, doc);
        let none = json!({});
        // No legacy workspace, and one with no clone in it.
        assert_eq!(root(&none).unwrap(), world.text("bh/ws"));
        world.dir("user/workspace/github/o/r");
        assert_eq!(root(&none).unwrap(), world.text("bh/ws"));
        // A registered hive counts only with a `.git` directory, the walk with any.
        let hives = json!({"managed_repos": [
            {"provider": "local", "org": "o", "repo": "deep/er"}]});
        world.dir("user/workspace/local/o/deep/er/.git");
        assert_eq!(root(&hives).unwrap(), world.text("user/workspace"));
        assert_eq!(root(&none).unwrap(), world.text("bh/ws"));
        fs::write(
            world.0.join("user/workspace/github/o/r/.git"),
            "gitdir: x\n",
        )
        .unwrap();
        assert_eq!(root(&none).unwrap(), world.text("user/workspace"));
        // A git_workspace section is the payload's, unless it is empty.
        assert!(root(&json!({"git_workspace": {"mode": "internal"}})).is_err());
        assert!(root(&json!({"git_workspace": {}})).is_ok());
    }

    #[test]
    fn a_named_workspace_is_taken_as_it_is() {
        let world = Scratch::new("named");
        let named = world.text("ws");
        world.dir("ws");
        let env = Env::of(&[("GIT_WORKSPACE", &named)]);
        assert_eq!(workspace_root(&env, &world.0, &json!({})).unwrap(), named);
        assert!(!workspace_unset(&env).unwrap());
        for bad in [" /w", "~/w", "/no/such/dir"] {
            let env = Env::of(&[("GIT_WORKSPACE", bad)]);
            assert!(
                workspace_root(&env, &world.0, &json!({})).is_err(),
                "{bad:?}"
            );
        }
    }

    #[test]
    fn a_full_temp_file_system_is_passed_over() {
        let world = Scratch::new("room");
        let temp = world.text("");
        let temp = temp.trim_end_matches('/');
        let env = Env::of(&[("TMPDIR", temp)]);
        assert_eq!(temp_dir_with(&env, |_| true).unwrap(), Path::new(temp));
        assert!(temp_dir_with(&env, |_| false).is_err());
        assert!(has_room(&world.0));
        if cfg!(target_os = "linux") {
            // procfs holds no blocks: nothing can be made there.
            assert!(!has_room(Path::new("/proc")));
        }
    }

    #[test]
    fn a_repository_folder_the_payload_reads_otherwise_delegates() {
        use std::os::unix::fs::PermissionsExt as _;
        let world = Scratch::new("doubt");
        let repo = world.dir("w/github/o/r");
        let root = world.0.join("w");
        std::os::unix::fs::symlink("nowhere", repo.join(".git")).unwrap();
        assert!(holds_clones(&root).is_err());
        fs::remove_file(repo.join(".git")).unwrap();
        fs::create_dir(repo.join(".git")).unwrap();
        assert!(holds_clones(&root).unwrap());
        fs::set_permissions(&repo, fs::Permissions::from_mode(0o100)).unwrap();
        // Root lists it anyway.
        if fs::read_dir(&repo).is_err() {
            assert!(holds_clones(&root).is_err());
        }
        fs::set_permissions(&repo, fs::Permissions::from_mode(0o700)).unwrap();
    }

    #[test]
    fn the_worktree_root_follows_the_temp_directory_and_the_section() {
        let world = Scratch::new("worktrees");
        let home = world.dir("bh");
        let temp = world.text("tmp");
        world.dir("tmp");
        let env = Env::of(&[("TMPDIR", &temp)]);
        let root = |doc: Value| worktrees_root(&env, &home, &doc);
        if cfg!(target_os = "linux") {
            // Read on Linux only: the lookup refuses elsewhere.
            let memory = memory_backed(&world.0).unwrap();
            let temp_root = world.text("tmp/bh-worktrees");
            let default = if memory {
                world.text("bh/worktrees")
            } else {
                temp_root.clone()
            };
            assert_eq!(root(json!({})).unwrap(), default);
            assert_eq!(
                root(json!({"worktrees": {"allow_tmpfs": true}})).unwrap(),
                temp_root
            );
            assert_eq!(
                root(json!({"worktrees": {"ephemeral": false, "path": "/w"}})).unwrap(),
                "/w"
            );
            // A temp root already in use keeps resolving.
            world.dir("tmp/bh-worktrees/github");
            assert_eq!(root(json!({})).unwrap(), temp_root);
            for bad in [
                json!({"worktrees": {"ephemeral": "yes"}}),
                json!({"worktrees": {"ephemeral": false, "path": "~/w"}}),
                json!({"worktrees": {"ephemeral": false, "path": "w/"}}),
            ] {
                assert!(root(bad.clone()).is_err(), "{bad}");
            }
            let gone = Env::of(&[("TMPDIR", "/no/such/temp")]);
            assert!(worktrees_root(&gone, &home, &json!({})).is_err());
        } else {
            assert!(root(json!({})).is_err());
        }
    }
}
