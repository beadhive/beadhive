#!/usr/bin/env python3
"""Write the seed workflow's two guard-probe copies (bh-17yfzl; docs/runbooks/validate-seed.md).

Not product code: the runbook runs it in a throwaway worktree and pushes the result to a
``refs/heads/bh/validate/seed-guard-probe-*`` ref.  Both copies are ``validate-seed.yml`` byte for
byte in every seed job (``guard``, ``build``, ``sign``), plus ``probe-job.yml`` as a ``probe`` job:

``--push FILE``      the copy with ``on: push`` narrowed to ``bh/validate/seed-guard-probe-**``
                     (written over ``validate.yml``, whose push trigger already covers that
                     ref): a push run, so the event guard and the ref guard both refuse it.
``--dispatch FILE``  the copy with the seed's own trigger (``workflow_dispatch``, no input),
                     written over ``shim-fidelity.yml``, a default-branch workflow whose own
                     dispatch trigger takes no input either (a dispatch needs the file on the
                     default branch, and runs the ref's copy): dispatched on the probe ref, only
                     the ref (and the workflow path) are wrong, so it is the ref guard that
                     refuses.

Needs PyYAML (the project's dev environment: ``uv run python``).
"""

from __future__ import annotations

import argparse
import copy
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SEED = ROOT / ".github/workflows/validate-seed.yml"
PROBE_JOB = HERE / "probe-job.yml"
PROBE_BRANCHES = ["bh/validate/seed-guard-probe-**"]


class _Dumper(yaml.SafeDumper):
    pass


def _str(dumper: yaml.SafeDumper, value: str):
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _str)


def load_seed(path: Path = SEED) -> dict:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["on"] = document.pop(True)  # YAML 1.1 reads the `on` key as true
    return document


def probe_copy(seed: dict, probe_job: dict, *, push: bool) -> dict:
    document = copy.deepcopy(seed)
    if push:
        document["on"] = {"push": {"branches": list(PROBE_BRANCHES)}}
    document["name"] = f"{seed['name']} guard probe ({'push' if push else 'dispatch'})"
    document["run-name"] = f"bh-validate-seed guard probe ({'push' if push else 'dispatch'})"
    document["jobs"]["probe"] = copy.deepcopy(probe_job)
    return document


def render(document: dict) -> str:
    header = "# THROWAWAY guard probe of validate-seed.yml (make_probe.py); never on main.\n"
    ordered = {"name": document["name"], "run-name": document["run-name"], "on": document["on"]}
    ordered |= {k: v for k, v in document.items() if k not in ordered}
    return header + yaml.dump(ordered, Dumper=_Dumper, sort_keys=False, width=1 << 16)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--push", required=True, help="write the push copy here")
    parser.add_argument("--dispatch", required=True, help="write the dispatch copy here")
    args = parser.parse_args(argv)
    seed = load_seed()
    probe_job = yaml.safe_load(PROBE_JOB.read_text(encoding="utf-8"))
    for target, push in ((args.push, True), (args.dispatch, False)):
        Path(target).write_text(render(probe_copy(seed, probe_job, push=push)), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
