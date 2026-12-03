Verbatim copies of the claude-plugin SessionStart hook scripts (`scripts/hive-context.sh`,
`bh-preflight.sh`, `bh-compatibility.sh`, plugin 0.9.0), so the fidelity suite runs the real
scripts against the shim on every runner without the plugin installed. They call `bh` from `PATH`
and nothing else of ours. Refresh them when the plugin's hooks change.
