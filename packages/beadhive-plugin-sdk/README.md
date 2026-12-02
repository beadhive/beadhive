# beadhive-plugin-sdk

The stdlib-only SDK for writing a `bh-plugin/1` process plugin in Python (`bh-yogyfo`, the P2
step of the [Rust front-end ADR](../../docs/design/rust-front-end-python-payload-adr.md)). A
plugin is an executable that speaks newline-delimited JSON-RPC on stdin and stdout; this package
serves the provider objects you already have, unchanged.

It depends on nothing: no third-party package, no other package in this repository, and it never
imports `beadhive`. It is `Private :: Do Not Upload` until the operator publishes it.

```python
from pathlib import Path

from beadhive_plugin_sdk import PluginServer, ServedPort, serve_stdio

server = PluginServer(
    plugin_id="my-manager",
    plugin_version="1.0.0",
    manifest=Path(__file__).with_name("manifest.json"),  # the exact bytes the host validated
    capabilities={PORT.ref: ServedPort(PORT, ExistingProvider())},
)
raise SystemExit(serve_stdio(server))
```

`tests/fixtures/plugin_sdk/worktree_native_plugin.py` in the repository is a complete plugin:
today's `NativeGitWorktreeManager` served over `worktree.manager@1`. Install it as
`<plugin root>/<id>/<executable>` beside its `manifest.json`
(see `docs/CONFIGURATION.md#out-of-process-plugins`).

## Modules

- `beadhive_plugin_sdk.wire`: the codec both sides share. NDJSON framing, the canonical
  non-UTF-8 path escape, the payload codec (`to_wire`, `from_wire`) and `ReadAhead`, the
  full-duplex reader. The product host (`beadhive.kernel.plugins.process`) imports this same
  module, so a host and a plugin cannot disagree about the wire.
- `beadhive_plugin_sdk.ports`: `PortSpec`, the one description of a port major that the
  published payload schema, the host's typed proxy and `ServedPort` are all built from.
- `beadhive_plugin_sdk.server`: `PluginServer`, `ServedPort`, `ServedMethods` and `serve_stdio`.

## What the server keeps

These are the rules in `docs/schemas/wire/README.md` under "bh-plugin/1".

- **Full duplex.** Input is read by a thread, so a pending write never stops it reading and
  credit and `$/cancel` apply as they arrive.
- **Shutdown.** `shutdown` is answered, then the server waits for EOF and exits 0. EOF at any
  other time also ends it with 0.
- **Valid Unicode.** A reply that holds a lone surrogate is replaced by a -32603 error and never
  reaches the wire. A path leaves as a string, or as `{"bytes": ...}` only when it is not UTF-8.
- **Refusals name the field.** An argument the port does not accept is -32602 with the failing
  member in the message (`job.owner: required`), and it is raised before the provider runs.
- **stdout is protocol only.** `serve_stdio` points file descriptor 1 at stderr for the
  provider's own output and keeps the real stdout for the protocol.
- **Reverse calls.** `PluginServer.reverse("host/judge", {...})` while a host request is being
  served, only for a method the host offered in `initialize`.

## Limits

`PortSpec.refinements` are evaluated for a small closed set of JSON Schema keywords (`if`,
`then`, `else`, `required`, `properties`, `type`, `minLength`, `const`). `ServedPort` refuses a
port that uses any other keyword rather than skip it silently.
