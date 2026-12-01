//! bh-1avl8r spike: a minimal bootstrapper for the exact-version Python payload, on uv.
//!
//! Warm path: read one small stamp file, compare package+wire with the embedded values, then
//! exec (Unix) or spawn-and-wait the payload's console script. Cold path: create the payload
//! environment with uv (online, or offline from an embedded bundle), verify, write the stamp.
//! Refusals use distinct exit codes (70..74); there is deliberately no variable that skips them.

include!(concat!(env!("OUT_DIR"), "/embedded.rs"));

use std::{
    env, fs,
    path::{Path, PathBuf},
    process::{exit, Command, Stdio},
};

const EX_PKG_MISMATCH: i32 = 70;
const EX_WIRE_MISMATCH: i32 = 71;
const EX_WIRE_DEPRECATED: i32 = 72;
const EX_UNVERIFIABLE: i32 = 73;
const EX_INSTALL_FAILED: i32 = 74;

// ---- platform layer (ADR Decision 2.2): nothing below concatenates a hard-coded "/" or "bin" ----
fn bh_home() -> PathBuf {
    if let Some(h) = env::var_os("BH_HOME") {
        return PathBuf::from(h);
    }
    let home = env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).expect("no home directory");
    PathBuf::from(home).join(".beadhive")
}
fn payload_root() -> PathBuf {
    // spike-only test seam so a fidelity run can keep the payload away from the real BH_HOME
    // (the payload itself also reads BH_HOME); not part of any proposed surface
    match env::var_os("BHSHIM_PAYLOAD_ROOT") {
        Some(p) => PathBuf::from(p),
        None => bh_home().join("payload"),
    }
}
fn env_dir() -> PathBuf {
    payload_root().join(PKG_VERSION)
}
fn venv_bin(venv: &Path, name: &str) -> PathBuf {
    if cfg!(windows) {
        venv.join("Scripts").join(format!("{name}.exe"))
    } else {
        venv.join("bin").join(name)
    }
}
fn venv_python(venv: &Path) -> PathBuf {
    venv_bin(venv, "python")
}
fn stamp_path(venv: &Path) -> PathBuf {
    venv.join(".bh-stamp")
}

// ---- stamp: package, wire, content hash (ADR Decision 6) ----
struct Stamp {
    package: String,
    wire: String,
    hash: String,
}
fn read_stamp(venv: &Path) -> Option<Stamp> {
    let s = fs::read_to_string(stamp_path(venv)).ok()?;
    let (mut package, mut wire, mut hash) = (None, None, None);
    for l in s.lines() {
        match l.split_once('=') {
            Some(("package", v)) => package = Some(v.to_string()),
            Some(("wire", v)) => wire = Some(v.to_string()),
            Some(("hash", v)) => hash = Some(v.to_string()),
            _ => {}
        }
    }
    Some(Stamp { package: package?, wire: wire?, hash: hash.unwrap_or_default() })
}
fn payload_hash(venv: &Path) -> String {
    use sha2::{Digest, Sha256};
    let lib = if cfg!(windows) { venv.join("Lib") } else { venv.join("lib") };
    let mut found = None;
    if let Ok(rd) = fs::read_dir(&lib) {
        for e in rd.flatten() {
            let p = e.path().join("site-packages").join(format!("beadhive-{PKG_VERSION}.dist-info")).join("RECORD");
            if p.is_file() {
                found = Some(p);
            }
        }
        if found.is_none() {
            let p = lib.join("site-packages").join(format!("beadhive-{PKG_VERSION}.dist-info")).join("RECORD");
            if p.is_file() {
                found = Some(p);
            }
        }
    }
    match found.and_then(|p| fs::read(p).ok()) {
        Some(b) => Sha256::digest(&b).iter().map(|x| format!("{x:02x}")).collect(),
        None => String::new(),
    }
}
fn write_stamp(venv: &Path) {
    let s = format!("package={PKG_VERSION}\nwire={WIRE_VERSION}\nhash={}\n", payload_hash(venv));
    let tmp = venv.join(".bh-stamp.tmp");
    fs::write(&tmp, s).and_then(|_| fs::rename(&tmp, stamp_path(venv))).expect("cannot write stamp");
}

fn refuse(code: i32, what: &str, repair: &Path) -> ! {
    eprintln!(
        "bh: refusing to run the payload: {what}\n  shim: package {PKG_VERSION}, wire {WIRE_VERSION}\n  payload environment: {}\n  repair: remove that directory and run bh again to reinstall the exact payload",
        repair.display()
    );
    exit(code)
}

/// Checks the stamp against the embedded versions. Err = a refusal exit code with a message.
fn check_stamp(venv: &Path, st: &Stamp) {
    if st.package != PKG_VERSION {
        refuse(EX_PKG_MISMATCH, &format!("payload package {} != shim package {PKG_VERSION}", st.package), venv);
    }
    if DEPRECATED_WIRE.contains(&st.wire.as_str()) {
        refuse(EX_WIRE_DEPRECATED, &format!("payload wire release {} is deprecated", st.wire), venv);
    }
    if st.wire != WIRE_VERSION {
        refuse(EX_WIRE_MISMATCH, &format!("payload wire release {} != shim wire release {WIRE_VERSION}", st.wire), venv);
    }
}

// ---- install ----
fn run_quiet(c: &mut Command, what: &str) {
    eprintln!("bh: {what}");
    match c.stdin(Stdio::null()).stdout(Stdio::null()).status() {
        Ok(s) if s.success() => {}
        _ => {
            eprintln!("bh: {what} failed");
            exit(EX_INSTALL_FAILED)
        }
    }
}
/// Extracts the embedded offline bundle (uv + python + wheelhouse) once; returns its directory.
fn extract_bundle() -> Option<PathBuf> {
    let data = BUNDLE?;
    let dir = payload_root().join(format!("runtime-{PKG_VERSION}"));
    if dir.join(".done").is_file() {
        return Some(dir);
    }
    let _ = fs::remove_dir_all(&dir);
    fs::create_dir_all(&dir).ok()?;
    eprintln!("bh: unpacking the embedded runtime (offline)");
    let gz = flate2::read::GzDecoder::new(data);
    let mut ar = tar::Archive::new(gz);
    ar.set_preserve_permissions(true);
    ar.unpack(&dir).expect("cannot unpack the embedded bundle");
    fs::write(dir.join(".done"), "").ok()?;
    Some(dir)
}
fn install(venv: &Path) {
    // Console-script shebangs hold absolute paths, so the environment is built in place; an
    // `.installing` marker (removed after the stamp is written) tells the next run that a previous
    // install was interrupted, and the half-built directory is wiped and rebuilt.
    let parent = venv.parent().unwrap();
    fs::create_dir_all(parent).expect("cannot create payload dir");
    let _ = fs::remove_dir_all(venv);
    let bundle = extract_bundle();
    let uv = match &bundle {
        Some(b) => b.join(if cfg!(windows) { "uv.exe" } else { "uv" }),
        None => PathBuf::from(env::var_os("BH_UV").unwrap_or_else(|| "uv".into())),
    };
    let mut venv_cmd = Command::new(&uv);
    venv_cmd.arg("venv").arg("-q").arg("--no-config").arg(venv);
    match &bundle {
        Some(b) => {
            let py = if cfg!(windows) { b.join("python").join("python.exe") } else { b.join("python").join("bin").join("python3") };
            venv_cmd.arg("--python").arg(py).arg("--no-python-downloads");
        }
        None => {
            venv_cmd.arg("--python").arg("3.12");
        }
    }
    run_quiet(&mut venv_cmd, "creating the payload environment");
    let _ = fs::write(venv.join(".installing"), "");
    let mut pip = Command::new(&uv);
    pip.args(["pip", "install", "-q", "--no-config", "--python"]).arg(venv_python(venv));
    if let Some(b) = &bundle {
        pip.args(["--offline", "--no-index", "--find-links"]).arg(b.join("wheelhouse"));
    }
    pip.arg(format!("beadhive=={PKG_VERSION}"));
    run_quiet(&mut pip, &format!("installing beadhive=={PKG_VERSION}"));
    // the first run after an install asks the payload itself (ADR Decision 6)
    verify_with_payload(venv, venv);
    write_stamp(venv);
    let _ = fs::remove_file(venv.join(".installing"));
}
/// Asks the payload (not the stamp) for its package version.
fn verify_with_payload(run_from: &Path, report_as: &Path) {
    let out = Command::new(venv_python(run_from))
        .args(["-c", "import importlib.metadata as m;print(m.version('beadhive'))"])
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output();
    let got = match out {
        Ok(o) if o.status.success() => String::from_utf8_lossy(&o.stdout).trim().to_string(),
        _ => refuse(EX_UNVERIFIABLE, "no stamp and the payload cannot report its version", report_as),
    };
    if got != PKG_VERSION {
        refuse(EX_PKG_MISMATCH, &format!("payload reports package {got} != shim package {PKG_VERSION}"), report_as);
    }
}

// ---- hand-off ----
fn target_name() -> String {
    let a0 = env::args_os().next().map(PathBuf::from).unwrap_or_default();
    let stem = a0.file_stem().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
    match stem.as_str() {
        "bh-mcp" | "bh-host-daemon" | "beadlog" | "beadhive-frame-bridge" => stem,
        _ => "bh".to_string(),
    }
}

fn main() {
    let venv = env_dir();
    match read_stamp(&venv) {
        Some(st) => check_stamp(&venv, &st),
        None => {
            if venv.join("pyvenv.cfg").is_file() && !venv.join(".installing").is_file() {
                // an environment without a stamp: ask the payload itself, refuse on doubt
                verify_with_payload(&venv, &venv);
                write_stamp(&venv);
            } else {
                install(&venv);
            }
        }
    }
    let exe = venv_bin(&venv, &target_name());
    let args: Vec<_> = env::args_os().skip(1).collect();
    let mut cmd = Command::new(&exe);
    cmd.args(args);
    handoff(cmd, &exe);
}

#[cfg(unix)]
fn handoff(mut cmd: Command, exe: &Path) -> ! {
    use std::os::unix::process::CommandExt;
    if env::var_os("BHSHIM_SPAWN").is_none() {
        let e = cmd.exec();
        eprintln!("bh: cannot exec {}: {e}", exe.display());
        exit(EX_INSTALL_FAILED)
    }
    spawn_wait(cmd, exe)
}
#[cfg(windows)]
fn handoff(cmd: Command, exe: &Path) -> ! {
    spawn_wait(cmd, exe)
}

#[cfg(unix)]
mod sig {
    use std::sync::atomic::{AtomicI32, Ordering};
    pub static CHILD: AtomicI32 = AtomicI32::new(0);
    pub const FWD: [i32; 4] = [libc::SIGINT, libc::SIGTERM, libc::SIGHUP, libc::SIGQUIT];
    extern "C" fn handler(sig: i32, info: *mut libc::siginfo_t, _: *mut libc::c_void) {
        // A terminal-generated signal (Ctrl-C) already reached the child's process group; only a
        // kill(2)-style signal aimed at the shim alone is forwarded.
        // Linux marks a terminal-generated signal SI_KERNEL; macOS has no such constant, so there
        // a signal is forwarded only when kill(2) sent it (SI_USER). bh-jq2kyn: first compiled on
        // macOS by the release dry run; its runtime behaviour there is still untested.
        let code = unsafe { (*info).si_code };
        #[cfg(target_os = "linux")]
        let from_tty = code == libc::SI_KERNEL;
        #[cfg(not(target_os = "linux"))]
        let from_tty = code != 0x10001; // SI_USER on Darwin; the libc crate omits it there
        let c = CHILD.load(Ordering::SeqCst);
        if c > 0 && !from_tty {
            unsafe { libc::kill(c, sig) };
        }
    }
    pub fn install() {
        for s in FWD {
            unsafe {
                let mut sa: libc::sigaction = std::mem::zeroed();
                sa.sa_sigaction = handler as *const () as usize;
                sa.sa_flags = libc::SA_SIGINFO | libc::SA_RESTART;
                libc::sigemptyset(&mut sa.sa_mask);
                libc::sigaction(s, &sa, std::ptr::null_mut());
            }
        }
    }
    pub fn reraise(s: i32) -> ! {
        unsafe {
            libc::signal(s, libc::SIG_DFL);
            libc::raise(s);
        }
        std::process::exit(128 + s)
    }
}

fn spawn_wait(mut cmd: Command, exe: &Path) -> ! {
    #[cfg(unix)]
    sig::install();
    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("bh: cannot start {}: {e}", exe.display());
            exit(EX_INSTALL_FAILED)
        }
    };
    #[cfg(unix)]
    sig::CHILD.store(child.id() as i32, std::sync::atomic::Ordering::SeqCst);
    loop {
        match child.wait() {
            Ok(st) => {
                #[cfg(unix)]
                {
                    use std::os::unix::process::ExitStatusExt;
                    if let Some(s) = st.signal() {
                        sig::reraise(s);
                    }
                }
                exit(st.code().unwrap_or(1));
            }
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(_) => exit(1),
        }
    }
}
