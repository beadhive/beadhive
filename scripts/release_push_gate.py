#!/usr/bin/env python3
"""Step 2 of trust ADR Amendment RX (RX.6): the release push reads ``release-exact`` for the bump
commit B, behind its own switch (``work.validation_trust.<entry>.release_push``, default off).

Usage:
  scripts/release_push_gate.py prepare TAG [--hive HIVE] [--gate CMD] [--timeout S] [--poll S]
  scripts/release_push_gate.py hook SHA TAG [--hive HIVE] [--gate CMD]

``prepare`` is ``just release``'s step before the push: it runs the release keys B's own
release-exact run can never prove while that run goes on, waits for it, runs locally only the
routed keys it did not prove, and arms the pre-push hook for this one push.  Exit 0 armed, 5
refused (a release key of B is still without proof: nothing is pushed), anything else -- 4
when step 2 is off, which prints nothing -- means today's push.

``hook`` is ``scripts/main-push-gate.sh``'s read for that push: exit 0 skips the hook's local
gate, anything else runs it.  Read only: no key runs and nothing is dispatched.

A script and not a ``bh`` flag: a new verb or flag changes the published operation catalog.
It runs this tree's own code.  See :func:`beadhive.release.release_push_prepare` and
:func:`beadhive.release.release_push_hook`."""

from __future__ import annotations

import argparse

from beadhive import config, release


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_push_gate.py")
    verbs = parser.add_subparsers(dest="verb", required=True)
    prepare = verbs.add_parser("prepare")
    prepare.add_argument("tag")
    # Unset: the step-2 entries' queue_timeout + timeout plus a margin (bh-8bqi9a).
    prepare.add_argument("--timeout", type=float, default=None)
    prepare.add_argument("--poll", type=float, default=2.0)
    hook = verbs.add_parser("hook")
    hook.add_argument("sha")
    hook.add_argument("tag")
    for sub in (prepare, hook):
        sub.add_argument("--hive", default="")
        sub.add_argument("--gate", default="")
    args = parser.parse_args(argv)
    # One effective-config load per invocation, as every one-shot `bh` verb does (bh-pc9rf): on
    # a SQL-HQ host each load re-qualifies the fleet snapshot, and the hook's read loaded it ~200
    # times (bh-34saje).  The memo's own TTL and file signatures still re-read a changed config.
    with config.process_load_memo():
        if args.verb == "prepare":
            return release.release_push_prepare(
                args.tag, args.hive, args.gate, timeout=args.timeout, poll=args.poll
            )
        return release.release_push_hook(args.sha, args.tag, args.hive, args.gate)


if __name__ == "__main__":
    raise SystemExit(main())
