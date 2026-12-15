//! `config.get`: `bh config get <key> [--scope fleet|host] [--hive <hive>]` (bh-kuaoyd).
//!
//! The host and hive layers are answered here; the signed fleet layer is not (operator
//! answer 2: delegate whenever it takes part, until the HQ authority verification port,
//! M4 tier 1, lands). It mirrors `cli.config_get`, `config_edit.get_value` and
//! `backfill_effective.effective_view`:
//!
//! - The config is loaded first ([`config::load_read`]: the host layer, else the
//!   effective config of a verified schema-2 entry held to the same strict subset, its
//!   `hq` section aside); every refusal there delegates, because Python's startup reads
//!   the same config before the command body runs.
//! - `--hive` with `--scope` is refused (`✗ --hive and --scope cannot be combined`, exit
//!   1), and a `--scope` other than `fleet`/`host` is refused with Python's wording.
//!   `--scope fleet` reads the fleet layer: it delegates.
//! - The dotted key splits on `.` (empty parts dropped). Without `--scope host`, a
//!   `hives.<hive>.<rest>` key reads `<rest>` from that hive's registry entry (the hive
//!   layer).
//! - With `--hive`, a key under `plugins` or `backfill` delegates (they have per-hive
//!   views); any other key reads the effective config, and stderr names the layer
//!   (`layer: config`).
//! - A key that is not set delegates: Python's refusal suggests the closest known key
//!   (`difflib` over the schema's key list), which the shim does not carry.
//! - The value prints as `_echo_value` prints it: `true`/`false`, a string or an integer
//!   as is, anything else as `json.dumps` (ASCII, `", "` and `": "` separators).
//! - The answer is echoed: `typer.echo` strips what looks like an ANSI CSI sequence (`ESC
//!   [ [;?0-9]* <letter>`) when the stream is not a terminal, and the shim does the same
//!   as it writes ([`crate::native::pyio`]): the `hq` section a verified entry carries is
//!   free text (review of bh-rl4txx). Every other character, control characters, CR and
//!   NUL included, is written as is; a `json.dumps` container escapes ESC (`\u001b`).
//! - Under a locale that is not UTF-8 an answer holding text outside ASCII delegates.

use serde_json::Value;

use crate::native::argv::Invocation;
use crate::native::config::{self, HostConfig};
use crate::native::{Context, Finished, Handled};
use crate::wire::Dumps;

const SCOPE_FLEET: &str = "fleet";
const SCOPE_HOST: &str = "host";

/// Answers `bh config get`, or delegates.
pub(crate) fn handle(invocation: &Invocation, ctx: &Context) -> Handled {
    let host = match config::load_read(invocation, ctx) {
        Ok(host) => host,
        Err(reason) => return Handled::Delegate(reason),
    };
    let Some(key) = invocation.text("key") else {
        return Handled::Delegate("no key");
    };
    let scope = invocation.text("scope").unwrap_or_default();
    let hive = invocation.text("hive").unwrap_or_default();
    let answer = if hive.is_empty() {
        get(&host, key, scope)
    } else if !scope.is_empty() {
        Ok(refusal("--hive and --scope cannot be combined"))
    } else {
        as_hive_sees_it(&host, key, hive)
    };
    match answer {
        Ok(finished) if finished.is_ascii() || ctx.env.utf8_locale() => Handled::Done(finished),
        Ok(_) => Handled::Delegate("non-ASCII output under a non-UTF-8 locale"),
        Err(reason) => Handled::Delegate(reason),
    }
}

impl Finished {
    fn is_ascii(&self) -> bool {
        self.stdout.is_ascii() && self.stderr.is_ascii()
    }
}

/// `✗ <message>` on stderr, exit 1.
fn refusal(message: &str) -> Finished {
    Finished {
        stderr: format!("✗ {message}\n").into_bytes(),
        code: 1,
        ..Finished::default()
    }
}

/// `bh config get <key> [--scope ...]`.
fn get(host: &HostConfig, key: &str, scope: &str) -> Result<Finished, &'static str> {
    let host_only = match scope {
        "" => false,
        // Python reads the host layer alone (`load_host`); a verified entry holds the
        // merged effective config, not that layer.
        SCOPE_HOST if host.from_entry => return Err("--scope host reads the host layer alone"),
        SCOPE_HOST => true,
        SCOPE_FLEET => return Err("--scope fleet reads the fleet layer"),
        other => {
            let shown = py_str_repr(other).ok_or("a --scope value Python would escape")?;
            return Ok(refusal(&format!(
                "--scope must be '{SCOPE_FLEET}' or '{SCOPE_HOST}', got {shown}"
            )));
        }
    };
    let value = get_value(host, key, host_only)?;
    Ok(Finished {
        stdout: echo(value)?,
        ..Finished::default()
    })
}

/// `bh config get <key> --hive <hive>`.
fn as_hive_sees_it(host: &HostConfig, key: &str, hive: &str) -> Result<Finished, &'static str> {
    // `effective_view` resolves the hive first, whatever the key.
    config::resolve_hive(host.hives(), hive).ok_or("a hive that is not exactly one entry")?;
    let parts = split_key(key)?;
    if matches!(parts.first(), Some(&("plugins" | "backfill"))) {
        return Err("a key with a per-hive view");
    }
    let value = get_value(host, key, false)?;
    Ok(Finished {
        stdout: echo(value)?,
        stderr: b"layer: config\n".to_vec(),
        ..Finished::default()
    })
}

/// `config.split_key`: the non-empty dot-separated parts.
fn split_key(key: &str) -> Result<Vec<&str>, &'static str> {
    let parts: Vec<&str> = key.split('.').filter(|p| !p.is_empty()).collect();
    if parts.is_empty() {
        return Err("an empty key");
    }
    Ok(parts)
}

/// `config_edit.get_value` over the effective config (`host_only`: `--scope host`, which
/// skips the `hives.` lookup).
fn get_value<'a>(
    host: &'a HostConfig,
    key: &str,
    host_only: bool,
) -> Result<&'a Value, &'static str> {
    let mut parts = split_key(key)?;
    let mut node = &host.doc;
    if parts.len() > 2 && parts.first() == Some(&"hives") && !host_only {
        let id = parts.get(1).copied().unwrap_or_default();
        node =
            config::resolve_hive(host.hives(), id).ok_or("a hive that is not exactly one entry")?;
        parts.drain(..2);
    }
    for part in parts {
        node = node
            .as_object()
            .and_then(|map| map.get(part))
            .ok_or("a key that is not set (Python suggests a close key)")?;
    }
    Ok(node)
}

/// `cli._echo_value` plus `typer.echo`'s newline.
fn echo(value: &Value) -> Result<Vec<u8>, &'static str> {
    let text = match value {
        Value::Bool(true) => "true".to_string(),
        Value::Bool(false) => "false".to_string(),
        Value::String(s) => s.clone(),
        Value::Number(n) if n.is_i64() => n.to_string(),
        Value::Number(_) => return Err("a non-integer number"),
        Value::Null | Value::Array(_) | Value::Object(_) => Dumps::COMPACT
            .dumps(value)
            .map_err(|_| "a value json.dumps would write differently")?,
    };
    Ok(format!("{text}\n").into_bytes())
}

/// `repr(text)` for a string Python writes in plain single quotes (printable ASCII, no
/// quote or backslash); `None` for anything it would escape or quote differently.
fn py_str_repr(text: &str) -> Option<String> {
    text.chars()
        .all(|c| (' '..='~').contains(&c) && c != '\'' && c != '\\')
        .then(|| format!("'{text}'"))
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;

    fn host(doc: Value) -> HostConfig {
        HostConfig {
            paths: config::Paths::resolve(&crate::native::Env::of(&[("BH_HOME", "/x")])).unwrap(),
            doc,
            from_entry: false,
        }
    }

    fn out(f: &Finished) -> (String, String, u8) {
        (
            String::from_utf8(f.stdout.clone()).unwrap(),
            String::from_utf8(f.stderr.clone()).unwrap(),
            f.code,
        )
    }

    fn doc() -> HostConfig {
        host(json!({
            "schema_version": 1,
            "providers": ["p1", "p2"],
            "passthrough": {"bd_enabled": false},
            "work": {"max_commits": 7, "review_gate": "timer", "validate_cmd": "mk"},
            "managed_repos": [{"provider": "gh", "org": "o", "repo": "r", "prefix": "xy",
                               "work": {"review_gate": "gh:pr"}}],
        }))
    }

    #[test]
    fn values_print_as_python_echoes_them() {
        let h = doc();
        let got = |key: &str| out(&get(&h, key, "").unwrap()).0;
        assert_eq!(got("work.max_commits"), "7\n");
        assert_eq!(got("work.review_gate"), "timer\n");
        assert_eq!(got("passthrough.bd_enabled"), "false\n");
        assert_eq!(got("providers"), "[\"p1\", \"p2\"]\n");
        assert_eq!(
            got("work"),
            "{\"max_commits\": 7, \"review_gate\": \"timer\", \"validate_cmd\": \"mk\"}\n"
        );
        assert_eq!(got(".work..max_commits."), "7\n");
        assert_eq!(got("hives.xy.work.review_gate"), "gh:pr\n");
        assert_eq!(got("hives.o/r.repo"), "r\n");
    }

    #[test]
    fn strings_are_answered_whole_and_stripped_as_they_are_written() {
        let h = host(json!({
            "hq": {"anchor": "a\u{1b}[b", "ctl": "a\rb\u{0}c\u{7}\u{7f}",
                   "osc": "\u{1b}]8;;x\u{1b}\\l"},
            "managed_repos": [{"provider": "gh", "org": "o", "repo": "r", "prefix": "xy"}],
        }));
        // The answer holds the escape; written to a pipe, click's strip removes `ESC [b`.
        let anchor = get(&h, "hq.anchor", "").unwrap();
        assert_eq!(out(&anchor).0, "a\u{1b}[b\n");
        assert_eq!(anchor.split().unwrap().0, b"a\n");
        assert_eq!(
            as_hive_sees_it(&h, "hq.anchor", "xy").unwrap().split(),
            Ok((b"a\n".to_vec(), b"layer: config\n".to_vec(), 0))
        );
        // An OSC sequence is not a CSI one: it survives.
        assert_eq!(
            get(&h, "hq.osc", "").unwrap().split().unwrap().0,
            b"\x1b]8;;x\x1b\\l\n"
        );
        assert_eq!(
            out(&get(&h, "hq.ctl", "").unwrap()).0,
            "a\rb\u{0}c\u{7}\u{7f}\n"
        );
        // json.dumps escapes ESC: a container holding one answers.
        assert_eq!(
            out(&get(&h, "hq", "").unwrap()).0,
            "{\"anchor\": \"a\\u001b[b\", \"ctl\": \"a\\rb\\u0000c\\u0007\\u007f\", \
             \"osc\": \"\\u001b]8;;x\\u001b\\\\l\"}\n"
        );
    }

    #[test]
    fn scope_host_reads_the_host_document_without_the_hives_lookup() {
        let h = doc();
        assert_eq!(out(&get(&h, "work.max_commits", "host").unwrap()).0, "7\n");
        assert!(get(&h, "hives.xy.repo", "host").is_err());
        assert_eq!(
            get(&h, "work", "fleet").unwrap_err(),
            "--scope fleet reads the fleet layer"
        );
    }

    #[test]
    fn refusals_carry_pythons_wording() {
        let h = doc();
        assert_eq!(
            out(&get(&h, "work", "nope").unwrap()),
            (
                String::new(),
                "✗ --scope must be 'fleet' or 'host', got 'nope'\n".into(),
                1
            )
        );
        assert!(get(&h, "work", "it's").is_err());
    }

    #[test]
    fn as_a_hive_sees_it_names_the_layer() {
        let h = doc();
        assert_eq!(
            out(&as_hive_sees_it(&h, "work.max_commits", "xy").unwrap()),
            ("7\n".into(), "layer: config\n".into(), 0)
        );
        assert!(as_hive_sees_it(&h, "work", "zz").is_err());
        assert!(as_hive_sees_it(&h, "backfill.x", "xy").is_err());
        assert!(as_hive_sees_it(&h, "plugins", "xy").is_err());
    }

    #[test]
    fn a_missing_key_or_an_empty_one_delegates() {
        let h = doc();
        for key in [
            "nope",
            "work.nope",
            "providers.0",
            "",
            "..",
            "hives.zz.repo",
        ] {
            assert!(get(&h, key, "").is_err(), "{key:?}");
        }
    }
}
