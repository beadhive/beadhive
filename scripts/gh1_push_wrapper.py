#!/usr/bin/env python3
"""Push the phase-2 wrapper W for candidate C to its validate ref (GH1 runbook step 2).

There is no `bh` verb that drives a phase-2 dispatch outside a gate: the router does it inside
`bh work submit` / `merge`.  GH1 needs one run dispatched by hand with signing on, so this is the
same client the router uses (``RoutedGhActionsBackend.submit`` for a ``main-with-input`` entry):
it builds W (C plus the request file, message ``[skip ci]``), verifies W against C, and pushes
exactly one ref, ``<ref base><bead>-<first 12 hex of C>`` (default base
``refs/heads/bh/validate/``, the ``work.validation_remote.ref_base`` default; ``--ref-base``
names another, under the same hard limits).  It prints the run reference as JSON (``ref``,
``head_sha`` = W, ``commit`` = C, ``tree``) and dispatches nothing.

    uv run python scripts/gh1_push_wrapper.py --repository beadhive/beadhive --bead bh-6l46wa \\
        --commit "$(git rev-parse HEAD)" --key docs

``--remote`` overrides the push target (default ``https://github.com/<repository>.git``; use a
local bare repository to rehearse).  Exit 0 pushed; 1 refused or failed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from beadhive.modules.config.contracts import REMOTE_VALIDATION_REF_BASE, GhActionsRoutingBackend
from beadhive.modules.work.application.remote_backend_routed import (
    EntryPushConfig,
    RoutedGhActionsBackend,
)
from beadhive.modules.work.contracts.remote_backend import RemoteBackendError
from beadhive.modules.work.domain.remote_validation import KeyRequest, RemoteRequest


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repository", required=True, help="owner/name that receives the ref")
    parser.add_argument("--bead", required=True)
    parser.add_argument("--commit", required=True, help="the candidate C")
    parser.add_argument("--key", action="append", default=[], help="attest key (repeatable)")
    parser.add_argument("--repo", type=Path, default=Path("."), help="local clone holding C")
    parser.add_argument("--remote", help="push target (default: github.com/<repository>)")
    parser.add_argument(
        "--ref-base",
        default=REMOTE_VALIDATION_REF_BASE,
        help=f"validate-ref base the ref is pushed under (default {REMOTE_VALIDATION_REF_BASE})",
    )
    args = parser.parse_args(argv)
    try:
        commit = _git(args.repo, "rev-parse", "--verify", f"{args.commit}^{{commit}}")
        tree = _git(args.repo, "rev-parse", "--verify", f"{commit}^{{tree}}")
        entry = GhActionsRoutingBackend(
            name="gh-actions",
            type="gh-actions",
            repository=args.repository,
            dispatch="main-with-input",
            ref_base=args.ref_base,
        )
        request = RemoteRequest(
            tree=tree,
            commit=commit,
            bead=args.bead,
            requester="bh",
            keys=tuple(KeyRequest(key, 1) for key in args.key or ["docs"]),
            max_parallel=entry.max_parallel,
        )
        with tempfile.TemporaryDirectory(prefix="gh1-") as workdir:
            backend = RoutedGhActionsBackend(
                config=EntryPushConfig(entry),
                repo=args.repo,
                workdir=Path(workdir),
                remote=args.remote,
            )
            ref = backend.submit(request)
    except (RemoteBackendError, subprocess.CalledProcessError, ValueError, OSError) as exc:
        print(f"not pushed: {type(exc).__name__}: {exc}"[:400], file=sys.stderr)
        return 1
    print(
        json.dumps(
            {"ref": ref.ref, "head_sha": ref.head_sha, "commit": ref.commit, "tree": ref.tree},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
