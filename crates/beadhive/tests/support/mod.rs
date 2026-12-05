//! Shared fixtures for the shim's integration tests. Unix only: the fakes are `sh`
//! scripts.
//!
//! A [`Fixture`] is a scratch `BH_HOME` plus a FAKE uv (`BH_UV`). The fake "installs" a
//! payload of shell stubs: a fake `python` that answers the shim's version probe and runs
//! the five payload MODULES (`python -P -m <module>`: print who they are, their argv and
//! stdin, write to stderr, exit `STUB_EXIT`), a dist-info `RECORD`, and the five console
//! scripts, which the shim must never run (they log to `console.log` and exit 99). Every
//! uv call is logged to `uv.log`, every probe start to `python.log` and every module run
//! to `module.log` (with the `BH_SHIM_ARGV0` it got in `argv0.log`), which is how the
//! tests see what ran: instrumentation, not timing. Nothing touches the network or the
//! real `~/.beadhive`: children get a cleared environment.
#![allow(dead_code)] // each test binary uses a subset

use std::fs;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::{PoisonError, RwLock};

pub(crate) const NAMES: [&str; 5] = [
    "bh",
    "bh-mcp",
    "bh-host-daemon",
    "beadlog",
    "beadhive-frame-bridge",
];

/// ETXTBSY guard. A child forked while another test thread holds a fixture open for
/// writing inherits that descriptor until its own exec, and exec'ing a file with a writer
/// fails with "Text file busy". Fixture writes take the write lock; every spawn takes the
/// read lock, so a fork can never overlap a write (spawns still run concurrently with
/// each other).
static FIXTURE_LOCK: RwLock<()> = RwLock::new(());

pub(crate) fn writing<T>(f: impl FnOnce() -> T) -> T {
    let _guard = FIXTURE_LOCK.write().unwrap_or_else(PoisonError::into_inner);
    f()
}

pub(crate) fn spawning<T>(f: impl FnOnce() -> T) -> T {
    let _guard = FIXTURE_LOCK.read().unwrap_or_else(PoisonError::into_inner);
    f()
}

/// Writes an executable script under the fixture write lock.
pub(crate) fn write_script(path: &Path, body: &str) {
    writing(|| {
        fs::write(path, body)?;
        fs::set_permissions(path, fs::Permissions::from_mode(0o755))
    })
    .unwrap();
}

const FAKE_UV: &str = r#"#!/bin/sh
# A stand-in for uv (see tests/support/mod.rs). FAKE_REPORT_PACKAGE / FAKE_REPORT_WIRE make
# the installed python report other versions; FAKE_UV_GATE names a FIFO the install blocks on;
# FAKE_UV_ENTERED names a FIFO it writes one line to first, once inside `pip install`.
set -eu
echo "$*" >> "$FAKE_LOG_DIR/uv.log"
for last in "$@"; do :; done
case "$1" in
--version) echo "uv ${FAKE_UV_VERSION:-0.0.0} (fake)" ;;
venv)
    mkdir -p "$last/bin"
    echo "home = /nonexistent" > "$last/pyvenv.cfg"
    ;;
pip)
    py=""; prev=""
    for arg in "$@"; do
        if [ "$prev" = "--python" ]; then py="$arg"; fi
        prev="$arg"
    done
    if [ -n "${FAKE_UV_ENTERED:-}" ]; then echo in > "$FAKE_UV_ENTERED"; fi
    if [ -n "${FAKE_UV_GATE:-}" ]; then read -r _ < "$FAKE_UV_GATE"; fi
    env="${py%/bin/python}"
    version="${last#beadhive==}"
    dist="$env/lib/python3.12/site-packages/beadhive-$version.dist-info"
    mkdir -p "$dist"
    printf 'beadhive-%s.dist-info/RECORD,,\n' "$version" > "$dist/RECORD"
    cat > "$env/bin/python" <<EOF
#!/bin/sh
if [ "\$1" = -P ] && [ "\$2" = -m ]; then
    # The shim runs the payload BY MODULE (ADR A12): log the module and the argv[0] the
    # shim handed over, then behave as that entry point.
    module="\$3"; shift 3
    echo "\$module" >> '$FAKE_LOG_DIR/module.log'
    echo "\${BH_SHIM_ARGV0-unset}" >> '$FAKE_LOG_DIR/argv0.log'
    case "\$module" in
    beadhive) name=bh ;;
    beadhive.bootstrap.mcp) name=bh-mcp ;;
    beadhive.bootstrap.host) name=bh-host-daemon ;;
    beadlog_sources.cli) name=beadlog ;;
    beadhive.bootstrap.frame_bridge) name=beadhive-frame-bridge ;;
    *) echo "fake python: No module named \$module" >&2; exit 1 ;;
    esac
    # A test replaces a module's behaviour with a script of its own (Fixture::set_module).
    if [ -e '$env/modules/'"\$name" ]; then exec '$env/modules/'"\$name" "\$@"; fi
    echo "payload \$name \$#"
    for a in "\$@"; do echo "arg:\$a"; done
    read -r line; echo "stdin:\$line"
    echo "err \$name" >&2
    exit "\${STUB_EXIT:-0}"
fi
echo "\$1 \$2" >> '$FAKE_LOG_DIR/python.log'
printf 'package=%s\nwire=%s\npython=3.12\nrecord=%s\n' '${FAKE_REPORT_PACKAGE:-$version}' '${FAKE_REPORT_WIRE:-$FAKE_WIRE}' '$dist/RECORD'
EOF
    chmod +x "$env/bin/python"
    # The console scripts a real install also lays down. The shim must never run one.
    for name in bh bh-mcp bh-host-daemon beadlog beadhive-frame-bridge; do
        cat > "$env/bin/$name" <<EOF
#!/bin/sh
echo "\$0" >> '$FAKE_LOG_DIR/console.log'
echo "console script $name ran" >&2
exit 99
EOF
        chmod +x "$env/bin/$name"
    done
    ;;
*) echo "fake uv: unexpected $*" >&2; exit 2 ;;
esac
"#;

/// A scratch `BH_HOME`, a fake uv, logs, and links to the shim under every entry name.
#[derive(Debug)]
pub(crate) struct Fixture {
    pub(crate) root: PathBuf,
    pub(crate) home: PathBuf,
    pub(crate) logs: PathBuf,
    pub(crate) uv: PathBuf,
    pub(crate) shim: PathBuf,
}

impl Fixture {
    pub(crate) fn new(name: &str) -> Self {
        let root = Path::new(env!("CARGO_TARGET_TMPDIR"))
            .join(format!("shim-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let (home, logs, tools, shim) = (
            root.join("home"),
            root.join("logs"),
            root.join("tools"),
            root.join("shim"),
        );
        for dir in [&home, &logs, &tools, &shim] {
            fs::create_dir_all(dir).unwrap();
        }
        let uv = tools.join("uv");
        write_script(&uv, FAKE_UV);
        for entry in NAMES {
            symlink(env!("CARGO_BIN_EXE_bh"), shim.join(entry)).unwrap();
        }
        Self {
            root,
            home,
            logs,
            uv,
            shim,
        }
    }

    /// The installed environment for the shim's embedded version.
    pub(crate) fn env_dir(&self) -> PathBuf {
        self.home.join("payload").join(beadhive::PACKAGE_VERSION)
    }

    /// The shim invoked as `name`, in a cleared environment pointing at this fixture.
    pub(crate) fn command(&self, name: &str) -> Command {
        let mut cmd = Command::new(self.shim.join(name));
        cmd.env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("HOME", &self.root)
            .env("BH_HOME", &self.home)
            .env("BH_UV", &self.uv)
            .env("FAKE_LOG_DIR", &self.logs)
            .env("FAKE_WIRE", beadhive::WIRE_RELEASE);
        cmd
    }

    /// Runs the shim as `name` with `args`, extra `envs` and `stdin`.
    pub(crate) fn run(
        &self,
        name: &str,
        args: &[&str],
        envs: &[(&str, &str)],
        stdin: &str,
    ) -> Output {
        use std::io::Write;
        let mut cmd = self.command(name);
        cmd.args(args)
            .envs(envs.iter().copied())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = spawning(|| cmd.spawn()).unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(stdin.as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    }

    /// Runs the fake uv directly to lay down a payload environment at `env`, as an
    /// editable checkout's `uv sync` would have.
    pub(crate) fn fake_install(&self, env: &Path, version: &str, envs: &[(&str, &str)]) {
        for args in [
            vec!["venv".to_string(), env.display().to_string()],
            vec![
                "pip".into(),
                "install".into(),
                "--python".into(),
                env.join("bin").join("python").display().to_string(),
                format!("beadhive=={version}"),
            ],
        ] {
            let status = spawning(|| {
                Command::new(&self.uv)
                    .args(args)
                    .env("FAKE_LOG_DIR", &self.logs)
                    .env("FAKE_WIRE", beadhive::WIRE_RELEASE)
                    .envs(envs.iter().copied())
                    .status()
            })
            .unwrap();
            assert!(status.success());
        }
    }

    fn log(&self, name: &str) -> Vec<String> {
        fs::read_to_string(self.logs.join(name))
            .unwrap_or_default()
            .lines()
            .map(str::to_string)
            .collect()
    }

    /// Every uv call so far, one argv per line.
    pub(crate) fn uv_calls(&self) -> Vec<String> {
        self.log("uv.log")
    }

    /// Every start of a payload's python to PROBE it so far (its first two arguments).
    /// Runs of the payload itself (`-P -m`) are [`Self::module_runs`].
    pub(crate) fn python_starts(&self) -> Vec<String> {
        self.log("python.log")
    }

    /// Every payload module the fake python ran, in order.
    pub(crate) fn module_runs(&self) -> Vec<String> {
        self.log("module.log")
    }

    /// The `BH_SHIM_ARGV0` each module run got (`unset` when it had none).
    pub(crate) fn argv0s(&self) -> Vec<String> {
        self.log("argv0.log")
    }

    /// Every console script that ran (there must never be one).
    pub(crate) fn console_script_runs(&self) -> Vec<String> {
        self.log("console.log")
    }

    /// Where the fake python finds a test's own script for entry point `name`.
    pub(crate) fn module(&self, name: &str) -> PathBuf {
        self.env_dir().join("modules").join(name)
    }

    /// Makes entry point `name`'s module run `body` (a script, with its shebang).
    pub(crate) fn set_module(&self, name: &str, body: &str) {
        let path = self.module(name);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        write_script(&path, body);
    }

    /// The payload's python, run directly as the shim runs it: the reference a shim run
    /// is compared with.
    pub(crate) fn direct(&self, name: &str) -> Command {
        let module = beadhive::payload_module(name);
        let mut cmd = Command::new(self.env_dir().join("bin").join("python"));
        cmd.args(["-P", "-m", module])
            .env_clear()
            .env("PATH", "/usr/bin:/bin")
            .env("HOME", &self.root)
            .env("BH_HOME", &self.home)
            .env("FAKE_LOG_DIR", &self.logs);
        cmd
    }

    /// Makes a FIFO at `path`.
    pub(crate) fn mkfifo(path: &Path) {
        let made = spawning(|| Command::new("mkfifo").arg(path).status()).unwrap();
        assert!(made.success());
    }

    /// The install marker beside the environment.
    pub(crate) fn marker(&self) -> PathBuf {
        self.home
            .join("payload")
            .join(format!("{}.installing", beadhive::PACKAGE_VERSION))
    }

    /// The installed environment's stamp, as text.
    pub(crate) fn stamp(&self) -> String {
        fs::read_to_string(self.env_dir().join(".bh-stamp")).unwrap()
    }

    /// Replaces the stamp's `key=` line with `key=value`.
    pub(crate) fn edit_stamp(&self, key: &str, value: &str) {
        let prefix = format!("{key}=");
        let replaced = format!("{key}={value}");
        let text = self
            .stamp()
            .lines()
            .map(|l| if l.starts_with(&prefix) { &replaced } else { l })
            .collect::<Vec<_>>()
            .join("\n");
        writing(|| fs::write(self.env_dir().join(".bh-stamp"), text)).unwrap();
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        if !std::thread::panicking() {
            let _ = fs::remove_dir_all(&self.root);
        }
    }
}

/// Stdout as text.
pub(crate) fn stdout(out: &Output) -> String {
    String::from_utf8_lossy(&out.stdout).into_owned()
}

/// Stderr as text.
pub(crate) fn stderr(out: &Output) -> String {
    String::from_utf8_lossy(&out.stderr).into_owned()
}

/// A local address nothing listens on: connections to it are refused at once.
#[cfg(feature = "uv-download")]
#[allow(dead_code)]
pub(crate) fn dead_url() -> String {
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    format!("http://{}", listener.local_addr().unwrap())
}

/// Answers every request on 127.0.0.1 with `body` and 200 until `connections` have been
/// served; returns the base URL and the requests' first lines.
#[cfg(feature = "uv-download")]
#[allow(dead_code)]
pub(crate) fn serve(
    body: Vec<u8>,
    connections: usize,
) -> (String, std::thread::JoinHandle<Vec<String>>) {
    use std::io::{BufRead, Write};
    let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    let handle = std::thread::spawn(move || {
        let mut requested = Vec::new();
        for _ in 0..connections {
            let (mut conn, _) = listener.accept().unwrap();
            let mut reader = std::io::BufReader::new(conn.try_clone().unwrap());
            let mut first = String::new();
            reader.read_line(&mut first).unwrap();
            requested.push(first.trim().to_string());
            let mut line = String::new();
            while reader.read_line(&mut line).unwrap() > 2 {
                line.clear();
            }
            write!(
                conn,
                "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            )
            .unwrap();
            conn.write_all(&body).unwrap();
        }
        requested
    });
    (base, handle)
}
