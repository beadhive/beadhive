"""bh-jq2d7v prototype plugin: today's ``beadlog.readers`` entry points (docs, git, planning),
served out of process over bh-plugin/1.

Readers are found by the real ``beadlog_sources.readers.discover_readers`` and loaded with
``load_reader``; each ``read`` streams ``Artifact.to_json()`` records (the bdlg-evidence-v1 shape
the readers already write to disk) in ``reader/items`` batches.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from bhplugin_sdk import PluginServer, ServedReader  # noqa: E402

from beadlog_sources.readers import ReadRequest, discover_readers, load_reader  # noqa: E402


def build() -> PluginServer:
    server = PluginServer(
        plugin_id="spike-beadlog-readers",
        plugin_version="0.1.0",
        manifest_path=HERE / "manifests" / "spike-beadlog-readers.json",
    )
    # Serve exactly the readers this plugin's manifest declares (beadlog.reader.<name>@1); a
    # reader another distribution registers (tracker-github's ``github``) is that plugin's.
    manifest = json.loads(server.manifest_path.read_bytes())
    declared = {c["id"].rsplit(".", 1)[1] for c in manifest["capabilities"]["provides"]}
    for name, registration in discover_readers().items():
        if name not in declared:
            continue
        server.readers[name] = ServedReader(
            reader=load_reader(registration),
            make_request=lambda root, options, cursor: ReadRequest(root, options, cursor),
        )
    return server


if __name__ == "__main__":
    raise SystemExit(build().serve())
