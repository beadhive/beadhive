#!/usr/bin/env bash
# Run a command inside the validation fence (bh-pxoby, fixing bh-njdxk factor 1).
#
# A THIN SHIM since bh-q41n0z (epic bh-6wwwg3): `scripts/hermetic.sh cmd...` is exactly
# `scripts/isolate --profile gate -- cmd...`. The fence itself, and the reasons behind every part
# of it, now live in the isolation port:
#
#   * scripts/isolation.py             the port: adapter selection, the bwrap and none adapters
#   * scripts/isolation-profiles.toml  the `gate` profile this shim names
#   * scripts/isolate                  the stdlib-only front door
#   * tests/test_isolation_contract.py one test per fence guarantee (G1-G21), run against the
#                                      bwrap adapter, the none adapter, and this shim
#
# What it means, unchanged: the host filesystem is read-only; the checkout (from this script's
# location, not the cwd) and a private scratch TMPDIR are writable; `.git` and `.beads` are
# read-only; $HOME and /tmp are fresh tmpfs; no egress, loopback up; its own PID namespace;
# INT/TERM/HUP tear the whole fenced group down and exit non-zero; the scratch tree is removed on
# every trappable exit; the exit status passes through. The checkout's tracked and untracked
# files are NOT protected: the suite writes there. Since bh-6lzzdj the command inherits only the
# `gate` profile's environment allow-list (fenced or not), and an unwritable TMPDIR fails the run
# by name (exit 125) before the command starts.
#
# ESCAPE HATCHES, both loud: BH_HERMETIC=0 (or BH_ISOLATION=none) runs unfenced, and without
# bwrap on PATH (macOS) the run is unfenced with a warning. BH_ISOLATION=bwrap|container|none
# picks an adapter explicitly and fails closed when it cannot run. Both unfenced paths are the
# `none` adapter, which no longer `exec`s the command: it supervises it in the caller's cwd, in
# its own process group, to remove the private scratch TMPDIR afterwards. That group is not the
# terminal's foreground group, so there is no terminal job control and an interactive
# debugger (pdb, `pytest --pdb`) that reads the terminal is stopped; run those without the wrapper.
#
# The front door needs Python >= 3.11 (stdlib tomllib). The checkout's own .venv interpreter is
# preferred because `uv sync` guarantees its version; a fresh clone falls back to python3. When
# that python3 is older (stock macOS 3.9), scripts/isolate re-executes itself in place under the
# .venv interpreter or an INSTALLED one `uv python find '>=3.11'` names (never a download), and
# fails closed by name (exit 125) only when there is none; see its docstring.
# `-I -S`: the caller's PYTHON* variables and site-packages cannot change the fence (PYTHONPATH,
# which the allow-list passes, still reaches the fenced command unchanged).
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PYTHON="${REPO}/.venv/bin/python"
if [ ! -x "${PYTHON}" ]; then
    PYTHON="$(command -v python3 || true)"
fi
if [ -z "${PYTHON}" ]; then
    echo "isolate: IsolationUnavailable: no Python for scripts/isolate" \
        "(neither ${REPO}/.venv/bin/python nor python3 on PATH)" >&2
    exit 125
fi

# exec keeps this pid, so the fence's --die-with-parent still follows the caller's process.
exec "${PYTHON}" -I -S "${REPO}/scripts/isolate" --profile gate -- "$@"
