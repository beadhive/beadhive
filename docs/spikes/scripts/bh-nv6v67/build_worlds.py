#!/usr/bin/env python3
# ruff: noqa: E501
"""bh-nv6v67: build the planted worlds the timing and classification runs use.

Reuses the replay oracle's own world builder (tests/harness/oracle_corpus.py, template
`hive-fx`): a hive `fx` with four beads, one bead branch + managed worktree (`fx-aaa`), a host
config with `passthrough.bd_enabled: true`.  Every path lives under the scratch root given on the
command line; the real ~/.beadhive, host config and HQ are never read or written.

Worlds (all the same hive-fx seed):
  plain   no HQ checkout, no `hq` section        (the "HQ-less" case)
  hqdir   plain + a planted dummy HQ checkout dir at <bh-home>/hq (with an empty fleet.yaml)
  hqsec   plain + an `hq:` section appended to the host config (planted dummy, no real URL)
  factory plain + both of the above   (run with BH_DEV set at call time: the factory as configured)

usage: build_worlds.py <repo-root> <scratch-root> [name-prefix]
"""

import shutil
import subprocess
import sys
from pathlib import Path

repo, scratch = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
# NOT set here: the harness refuses to build outside a fence (oc.require_fence), so the invoker must
# export BH_HERMETIC_FENCE=1 for this one process.  We build in scratch only, never against the host.
sys.path[:0] = [str(repo / "tests"), str(repo / "tests" / "harness"), str(repo / "scripts")]
import oracle_corpus as oc  # noqa: E402

TEMPLATES = repo / "tests" / "oracle" / "templates"
spec = oc.load_spec(TEMPLATES, "hive-fx")
PREFIX = sys.argv[3] if len(sys.argv) > 3 else ""
for name in ("plain", "hqdir", "hqsec", "factory"):
    dest = scratch / (PREFIX + name)
    if dest.exists():
        shutil.rmtree(dest)
    oc.build_template(TEMPLATES, "hive-fx", dest)
    env = oc.world_env(dest)
    main = oc.hive_main(dest, spec)
    for bead in spec.get("worktrees", []):
        target = dest / "worktrees" / "github" / spec["org"] / spec["repo"] / bead
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "worktree", "add", "-q", str(target), f"wt/bead/issue/{bead}"],
            cwd=main,
            env=env,
            check=True,
            capture_output=True,
        )
    if name in ("hqdir", "factory"):
        hq = dest / "bh-home" / "hq"
        hq.mkdir()
        (hq / "fleet.yaml").write_text("schema_version: 1\n")
    if name in ("hqsec", "factory"):
        with open(dest / "config.yaml", "a") as fh:
            fh.write("hq: {}\n")
    print(name, dest, flush=True)
