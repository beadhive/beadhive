//! The shim forwards argv, stdio and the exit code to the payload MODULE chosen by the
//! invoked name (`python -P -m <module>`, ADR A12), never to a console script. The
//! payload here is the fake one `support` installs (shell stubs), so the checks are
//! deterministic and need no Python. Unix only.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

mod support;

use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::process::{Command, Stdio};

use support::{spawning, stderr, stdout, write_script, writing, Fixture, NAMES};

/// A fixture whose payload is installed already, so later runs are warm (no install
/// chatter on stderr).
fn installed(name: &str) -> Fixture {
    let fx = Fixture::new(name);
    let out = fx.run("bh", &[], &[], "");
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    fx
}

#[test]
fn every_name_forwards_argv_stdio_and_exit_code() {
    let fx = installed("names");
    for name in NAMES {
        let mut direct = fx.direct(name);
        direct
            .args(["--flag", "two words", "-"])
            .env("STUB_EXIT", "3")
            .stdin(Stdio::null());
        let direct = spawning(|| direct.output()).unwrap();
        let via = fx.run(
            name,
            &["--flag", "two words", "-"],
            &[("STUB_EXIT", "3")],
            "",
        );
        assert_eq!(via.status.code(), Some(3), "{name}: exit code");
        assert_eq!(via.stdout, direct.stdout, "{name}: stdout");
        assert_eq!(via.stderr, direct.stderr, "{name}: stderr");
        assert!(stdout(&via).contains(&format!("payload {name} 3")));
    }
}

#[test]
fn every_name_runs_its_module_and_no_console_script() {
    let fx = installed("bymodule");
    let before = fx.module_runs().len();
    for name in NAMES {
        let out = fx.run(name, &["--help"], &[], "");
        assert_eq!(out.status.code(), Some(0), "{name}: {}", stderr(&out));
    }
    let modules: Vec<String> = beadhive::ENTRIES
        .iter()
        .map(|(_, module)| (*module).to_string())
        .collect();
    assert_eq!(fx.module_runs().get(before..).unwrap(), modules);
    assert_eq!(
        fx.console_script_runs(),
        Vec::<String>::new(),
        "a console script ran"
    );
}

#[test]
fn the_payload_learns_the_path_the_shim_was_started_as() {
    let fx = installed("argv0");
    // By path: that path. By bare name from PATH: where the shell found it.
    let by_path = fx.shim.join("bh-mcp");
    fx.run("bh-mcp", &[], &[], "");
    let mut cmd = Command::new("bh");
    cmd.env_clear()
        .env("PATH", format!("{}:/usr/bin:/bin", fx.shim.display()))
        .env("HOME", &fx.root)
        .env("BH_HOME", &fx.home)
        .env("FAKE_LOG_DIR", &fx.logs)
        .stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    let argv0s = fx.argv0s();
    assert_eq!(
        argv0s.get(argv0s.len() - 2..).unwrap(),
        [
            by_path.display().to_string(),
            fx.shim.join("bh").display().to_string()
        ]
    );
}

#[test]
fn stdin_reaches_the_payload() {
    let fx = installed("stdin");
    let out = fx.run("bh-mcp", &[], &[], "hello\n");
    assert!(stdout(&out).contains("stdin:hello"));
}

#[test]
fn a_first_run_keeps_stdout_for_the_payload() {
    // bh-mcp's stdout is a JSON-RPC channel and a hook's stdout is JSON: the install says
    // what it does on stderr only.
    let fx = Fixture::new("coldstdout");
    let out = fx.run("bh-mcp", &["serve"], &[], "");
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert_eq!(stdout(&out), "payload bh-mcp 1\narg:serve\nstdin:\n");
    assert!(stderr(&out).contains("installing the Python payload"));
}

#[test]
fn version_output_passes_the_preflight_parse() {
    // bh-preflight.sh: `bh --version | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1` is the
    // payload version. The shim must not print anything of its own ahead of it. Under
    // `BH_NATIVE=0` the payload answers; otherwise the shim does, with the same version
    // (bh-ormz3p; `tests/native_version.rs`).
    let fx = installed("version");
    fx.set_module("bh", "#!/bin/sh\necho 'bh 0.43.0'\n");
    let out = fx.run("bh", &["--version"], &[("BH_NATIVE", "0")], "");
    assert_eq!(stdout(&out), "bh 0.43.0\n");
}

#[test]
fn a_shim_installed_as_the_payload_python_stops_instead_of_looping() {
    let fx = installed("selfentry");
    let python = fx.env_dir().join("bin").join("python");
    let saved = fx.root.join("python.saved");
    writing(|| fs::rename(&python, &saved)).unwrap();

    // A HARDLINK to the shim (same inode): refused before the exec.
    writing(|| fs::hard_link(env!("CARGO_BIN_EXE_bh"), &python)).unwrap();
    let out = fx.run("bh", &[], &[], "");
    assert_eq!(out.status.code(), Some(69));
    assert!(stderr(&out).contains("is this shim"), "{}", stderr(&out));

    // A COPY (another inode): the shim execs it, and the copy finds its own pid in the
    // loop guard. (The stamp's RECORD is untouched, so the warm path still runs.)
    writing(|| {
        fs::remove_file(&python)?;
        fs::copy(env!("CARGO_BIN_EXE_bh"), &python)
    })
    .unwrap();
    let out = fx.run("bh", &[], &[], "");
    assert_eq!(out.status.code(), Some(69));
    assert!(stderr(&out).contains("exec'd itself"), "{}", stderr(&out));
    assert_eq!(fx.console_script_runs(), Vec::<String>::new());
}

#[test]
fn a_shim_that_finds_its_own_pid_in_the_guard_refuses() {
    let fx = Fixture::new("guard");
    // Run the shim through a shell that exports the shell's pid, then execs the shim (same
    // pid).
    let out = spawning(|| {
        Command::new("sh")
            .arg("-c")
            .arg(format!(
                "BH_SHIM_EXEC_PID=$$ exec {}",
                fx.shim.join("bh").display()
            ))
            .env("BH_HOME", &fx.home)
            .output()
    })
    .unwrap();
    assert_eq!(out.status.code(), Some(69));
    assert!(stderr(&out).contains("exec'd itself"));
}

#[test]
fn uv_on_path_must_have_an_exec_bit_and_run() {
    // Without BH_UV, uv comes from PATH, and only one at least the floor version. A uv with
    // no execute bit, one that has the bit but cannot start (as a mode-0700 file owned by
    // someone else cannot), and one older than the floor, are skipped.
    let fx = Fixture::new("uvpath");
    let (noexec, broken, good) = (
        fx.root.join("noexec"),
        fx.root.join("broken"),
        fx.uv.parent().unwrap().to_path_buf(),
    );
    let (wrong_version, wrong_version_log) = (fx.root.join("wrong"), fx.root.join("wrong.log"));
    for dir in [&noexec, &broken] {
        fs::create_dir_all(dir).unwrap();
    }
    writing(|| fs::write(noexec.join("uv"), "#!/bin/sh\nexit 0\n")).unwrap();
    fs::set_permissions(noexec.join("uv"), fs::Permissions::from_mode(0o644)).unwrap();
    write_script(&broken.join("uv"), "#!/nonexistent/interpreter\n");
    fs::create_dir_all(&wrong_version).unwrap();
    // A uv of another version that logs any use beyond `--version`: it must never be used.
    write_script(
        &wrong_version.join("uv"),
        &format!(
            "#!/bin/sh\n[ \"$1\" = --version ] && {{ echo 'uv 0.0.1 (old)'; exit 0; }}\necho \"$*\" >> {}\nexit 1\n",
            wrong_version_log.display()
        ),
    );
    let path = format!(
        "{}:{}:{}:{}:/usr/bin:/bin",
        noexec.display(),
        broken.display(),
        wrong_version.display(),
        good.display()
    );
    let mut cmd = fx.command("bh");
    cmd.env_remove("BH_UV")
        .env("PATH", &path)
        .env("FAKE_UV_VERSION", beadhive::UV_VERSION)
        .stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(out.status.code(), Some(0), "{}", stderr(&out));
    assert!(fx.uv_calls().iter().any(|c| c.starts_with("pip install")));
    assert!(!wrong_version_log.exists(), "the older uv was used");
}

#[cfg(not(feature = "uv-download"))]
#[test]
fn no_uv_is_69_with_an_install_hint_and_downloads_nothing() {
    // No BH_UV and nothing on PATH: the shim says what to install, and goes nowhere near
    // the network (this build has no HTTP client).
    let fx = Fixture::new("nouv");
    let mut cmd = fx.command("beadlog");
    cmd.env_remove("BH_UV").stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(out.status.code(), Some(69));
    let text = stderr(&out);
    assert!(
        text.contains("beadlog: cannot install the Python payload: no uv >= "),
        "{text}"
    );
    assert!(
        text.contains(&format!(
            "install uv >= {}, or set BH_UV",
            beadhive::UV_VERSION
        )),
        "{text}"
    );
    assert!(!fx.home.join("tools").exists());
}

#[cfg(feature = "uv-download")]
#[test]
fn no_uv_and_no_network_is_a_clear_unavailable() {
    // No BH_UV, nothing on PATH, and the download address refuses connections.
    let fx = Fixture::new("nouv");
    let mut cmd = fx.command("beadlog");
    cmd.env_remove("BH_UV")
        .env("BH_UV_BASE_URL", support::dead_url())
        .stdin(Stdio::null());
    let out = spawning(|| cmd.output()).unwrap();
    assert_eq!(out.status.code(), Some(69));
    assert!(
        stderr(&out).contains("beadlog: cannot install the Python payload: cannot download uv"),
        "{}",
        stderr(&out)
    );
}
