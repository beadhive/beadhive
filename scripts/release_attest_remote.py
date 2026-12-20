#!/usr/bin/env python3
"""``just remote-attest``: prove the integration branch's tip R with a ``release-exact`` run (trust
ADR Amendment RX, RX.3), so ``just bump``'s preflight can rest on it.

Usage: scripts/release_attest_remote.py [REV] [--hive HIVE] [--gate CMD] [--no-local]

Every release key goes out for R under R's release label, as ``gate`` or ``shadow`` by the
config (``work.validation_trust.<entry>.accept_at`` / ``shadow_at``), and the gate runs are
waited on; only an accepted remote result is kept, in the attested store, never in the local
ledger.  Then every release key still without a proof is reused, carried or run locally
(``--no-local`` skips that half: ``just bump`` uses it for the bump tree's own run, RX.7).
Refused, with nothing dispatched, when ``release-exact`` is configured nowhere or REV is not the
tip.  Exit 0 when every release key of R has a proof the preflight can read.

Deliberately a script and not a ``bh release attest --remote`` flag (yet): a new verb or flag
changes the published operation catalog and the Typer tree dump.  It runs this tree's own code.
See :func:`beadhive.release.attest_remote`."""

from __future__ import annotations

import argparse

from beadhive import config, release


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_attest_remote.py")
    parser.add_argument("rev", nargs="?", default="HEAD")
    parser.add_argument("--hive", default="")
    parser.add_argument("--gate", default="")
    parser.add_argument("--no-local", action="store_true")
    args = parser.parse_args(argv)
    # One effective-config load per invocation, as every one-shot `bh` verb does (bh-pc9rf); the
    # memo's TTL still re-reads a fleet change during the remote wait (bh-34saje).
    with config.process_load_memo():
        return release.attest_remote(args.rev, args.hive, args.gate, local=not args.no_local)


if __name__ == "__main__":
    raise SystemExit(main())
