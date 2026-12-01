# `rust/host-wasm/wit/plugin.wit` (bh-jq2d7v spike source)

Stored as markdown (the native impact map owns only `.py`, `.md` and `.json` here);
`materialize.py` writes it to `host-wasm/wit/plugin.wit`, and the componentize-py guest build
reads the same file. The payload stays the bh-plugin/1 JSON-RPC message as a string so the
comparison with the stdio protocol is like for like; a typed-WIT variant would replace the
string with records per port.

```wit
package bh:plugin@0.1.0;

interface port {
  /// One bh-plugin/1 JSON-RPC request in, its response out (both as JSON text).
  call: func(request: string) -> string;
}

world plugin {
  export port;
}
```
