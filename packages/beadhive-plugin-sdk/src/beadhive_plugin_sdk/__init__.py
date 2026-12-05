"""Stdlib-only SDK for writing a ``bh-plugin/1`` process plugin (bh-yogyfo).

A plugin is an executable that speaks newline-delimited JSON-RPC on stdin and stdout. This
package is everything a Python plugin needs and nothing else::

    from beadhive_plugin_sdk import PluginServer, ServedPort, serve_stdio

    server = PluginServer(
        plugin_id="my-plugin",
        plugin_version="1.0.0",
        manifest=Path(__file__).with_name("manifest.json"),
        capabilities={PORT.ref: ServedPort(PORT, MyExistingProvider())},
    )
    raise SystemExit(serve_stdio(server))

The provider is the class that serves the port in process today, unchanged. ``PORT`` is the
:class:`PortSpec` the host and the published payload schema are built from.

* :mod:`beadhive_plugin_sdk.wire` is the codec both sides share: framing, the canonical path
  escape, the payload codec and the full-duplex reader. The product host uses the same module.
* :mod:`beadhive_plugin_sdk.ports` describes a port.
* :mod:`beadhive_plugin_sdk.server` is the plugin loop.

The package imports nothing outside the standard library, and never ``beadhive``. The rules
it keeps are in ``docs/schemas/wire/README.md`` under "bh-plugin/1".
"""

from beadhive_plugin_sdk.ports import PortSpec
from beadhive_plugin_sdk.server import (
    HostCallError,
    PluginServer,
    ReadRequest,
    ServedMethods,
    ServedPort,
    serve_stdio,
)

__all__ = [
    "HostCallError",
    "PluginServer",
    "PortSpec",
    "ReadRequest",
    "ServedMethods",
    "ServedPort",
    "serve_stdio",
]
