//! `work.beads.route`: which route a hive's Beads operations take, resolved the way the
//! Python `beadhive.beads_routing.configured_route` resolves it (per-hive > global >
//! `api`, an unknown value refused loudly, never defaulted).
//!
//! The caller hands in the already-loaded host config document and the hive's
//! `managed_repos` entry (this module does not load config); [`Route::resolve`] does the
//! layering. What each route means for a caller holding a
//! [`crate::bd_api_v0::session::SessionError`]:
//!
//! - [`Route::Cli`]: never open a session; the `bd` route always.
//! - [`Route::Api`] (the default): a session error that
//!   [`is_session_unavailable`](crate::bd_api_v0::session::SessionError::is_session_unavailable)
//!   fails the command closed with [`Route::refusal`]; nothing selects the `bd` route
//!   silently.
//! - [`Route::ApiCliFallback`]: the API when a capable session opens, else the `bd`
//!   route, selected before executing anything (never a retry of a failed call).
//!
//! A [`CliCompatibilityRequired`](crate::bd_api_v0::session::SessionError::CliCompatibilityRequired)
//! error is per operation and takes the operation's CLI route under every route.

use serde_json::Value;

use crate::bd_api_v0::session::SessionError;

/// The config key.
pub const CONFIG_KEY: &str = "work.beads.route";

/// The values the key takes, in the Python order.
pub const CONFIG_ROUTES: [&str; 3] = ["api", "api+cli-fallback", "cli"];

/// A resolved `work.beads.route`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Route {
    /// `api`: the supervised service only.
    #[default]
    Api,
    /// `api+cli-fallback`: the API, else the `bd` route chosen before execution.
    ApiCliFallback,
    /// `cli`: the `bd` route always.
    Cli,
}

/// `section.key` of `root`, walked like the Python `config.layered`: a missing or empty
/// (falsy) level is an empty mapping, so a key is present only under a chain of mappings.
fn layer<'a>(root: Option<&'a Value>, path: &[&str], key: &str) -> Option<&'a Value> {
    let mut node = root?;
    for part in path {
        node = node.get(*part).filter(|next| truthy(next))?;
    }
    node.as_object()?.get(key)
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().is_some_and(|f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

impl Route {
    /// The config spelling.
    #[must_use]
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Api => "api",
            Self::ApiCliFallback => "api+cli-fallback",
            Self::Cli => "cli",
        }
    }

    /// One configured value.
    ///
    /// # Errors
    ///
    /// [`SessionError::RouteConfigInvalid`] for anything but the three spellings
    /// (including a non-string and an explicit `null`).
    pub fn parse(value: &Value) -> Result<Self, SessionError> {
        match value.as_str() {
            Some("api") => Ok(Self::Api),
            Some("api+cli-fallback") => Ok(Self::ApiCliFallback),
            Some("cli") => Ok(Self::Cli),
            _ => {
                let choices: Vec<String> = CONFIG_ROUTES.iter().map(|c| format!("'{c}'")).collect();
                Err(SessionError::RouteConfigInvalid(format!(
                    "{CONFIG_KEY}={value} is not a Beads route; use one of {}",
                    choices.join(", ")
                )))
            }
        }
    }

    /// The hive's route: `hive_entry`'s `work.beads.route` when present (even `null`),
    /// else the host document's (`config`), else `api`.
    ///
    /// # Errors
    ///
    /// [`SessionError::RouteConfigInvalid`] when the winning value is not a route.
    pub fn resolve(
        config: Option<&Value>,
        hive_entry: Option<&Value>,
    ) -> Result<Self, SessionError> {
        let path = ["work", "beads"];
        match layer(hive_entry, &path, "route").or_else(|| layer(config, &path, "route")) {
            Some(value) => Self::parse(value),
            None => Ok(Self::Api),
        }
    }

    /// Whether a no-capable-session error may select the `bd` route for the whole command
    /// (`api+cli-fallback`; `cli` never opens a session in the first place).
    #[must_use]
    pub fn allows_cli_route(self) -> bool {
        self != Self::Api
    }

    /// The fail-closed message under `api` (the Python `BeadsServiceRequired`): `detail`
    /// is the session error's text.
    #[must_use]
    pub fn refusal(hive: &str, detail: &str) -> String {
        format!(
            "no capable Beads session for {hive}: {detail}. {CONFIG_KEY} is 'api', so the bd CLI \
             route is not selected — start the service with `{}`, or set {CONFIG_KEY} to \
             'api+cli-fallback' (or 'cli') for this hive",
            crate::bd_api_v0::discovery::start_command(hive)
        )
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

    use serde_json::json;

    use super::*;

    #[test]
    fn per_hive_beats_global_beats_the_api_default() {
        let global = json!({"work": {"beads": {"route": "api+cli-fallback"}}});
        let hive = json!({"prefix": "bh", "work": {"beads": {"route": "cli"}}});
        let bare = json!({"prefix": "bh"});
        assert_eq!(
            Route::resolve(Some(&global), Some(&hive)).unwrap(),
            Route::Cli
        );
        assert_eq!(
            Route::resolve(Some(&global), Some(&bare)).unwrap(),
            Route::ApiCliFallback
        );
        assert_eq!(
            Route::resolve(Some(&global), None).unwrap(),
            Route::ApiCliFallback
        );
        assert_eq!(
            Route::resolve(Some(&json!({})), Some(&bare)).unwrap(),
            Route::Api
        );
        assert_eq!(Route::resolve(None, None).unwrap(), Route::Api);
        // An empty or null section is an empty mapping: the next layer answers.
        let empty = json!({"work": {"beads": null}});
        assert_eq!(
            Route::resolve(Some(&global), Some(&empty)).unwrap(),
            Route::ApiCliFallback
        );
    }

    #[test]
    fn an_unknown_value_is_refused_never_defaulted() {
        for value in [
            json!("API"),
            json!("http"),
            json!(null),
            json!(1),
            json!(["api"]),
        ] {
            let hive = json!({"work": {"beads": {"route": value}}});
            let error = Route::resolve(None, Some(&hive)).unwrap_err();
            assert!(
                matches!(error, SessionError::RouteConfigInvalid(_)),
                "{value}"
            );
            assert!(!error.is_session_unavailable());
            assert!(
                error.to_string().starts_with("work.beads.route="),
                "{error}"
            );
        }
    }

    #[test]
    fn only_api_fails_closed() {
        assert!(!Route::Api.allows_cli_route());
        assert!(Route::ApiCliFallback.allows_cli_route());
        assert!(Route::Cli.allows_cli_route());
        let message = Route::refusal("github/o/r", "no verified bd serve");
        assert!(
            message.contains("`bh host beads start --hive github/o/r`"),
            "{message}"
        );
        for route in CONFIG_ROUTES {
            assert_eq!(Route::parse(&json!(route)).unwrap().as_str(), route);
        }
    }
}
