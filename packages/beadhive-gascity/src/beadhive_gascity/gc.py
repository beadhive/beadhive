"""The few `gc` commands the runtime runs, behind one injectable runner.

Only these, all against the configured city: `gc session new <template> --no-attach --alias
<alias>`, `gc session close <alias>` and `gc session list --json`. Nothing here starts, stops or
configures the city, adds a rig, or touches a bead store: `gc start` and `gc rig add` run
`bd recompute-blocked` by themselves (docs/RUNTIME-INTEGRATION.md), and that is the operator's
step, never the runtime's.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

__all__ = ["GcClient", "GcError", "GcResult", "Runner", "subprocess_runner"]


@dataclass(frozen=True)
class GcResult:
    returncode: int
    stdout: str
    stderr: str


#: ``runner(argv, timeout) -> GcResult``; raises ``OSError`` when the program cannot start and
#: ``TimeoutError`` when it outlives *timeout*.
Runner = Callable[[Sequence[str], float], GcResult]


class GcError(RuntimeError):
    """A gc command failed. The message names the command and its exit status, plus the last
    line gc printed on stderr (gc's own words, which hold no setting value of ours)."""


def subprocess_runner(argv: Sequence[str], timeout: float) -> GcResult:
    try:
        done = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"{argv[0]} {' '.join(argv[1:3])} took over {timeout:g}s") from exc
    return GcResult(done.returncode, done.stdout or "", done.stderr or "")


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:300] if lines else ""


class GcClient:
    def __init__(
        self, *, binary: str, city: str, timeout: float, runner: Runner = subprocess_runner
    ):
        self.binary = binary
        self.city = city
        self.timeout = timeout
        self._run = runner

    def _gc(self, *args: str) -> GcResult:
        argv = [self.binary, *args, "--city", self.city]
        try:
            return self._run(argv, self.timeout)
        except (OSError, TimeoutError) as exc:
            raise GcError(f"gc {' '.join(args[:2])}: {exc}") from exc

    def _checked(self, *args: str) -> GcResult:
        res = self._gc(*args)
        if res.returncode != 0:
            detail = _last_line(res.stderr) or _last_line(res.stdout)
            raise GcError(f"gc {' '.join(args[:2])} exited {res.returncode}: {detail}")
        return res

    def new_session(self, template: str, alias: str) -> None:
        self._checked("session", "new", template, "--no-attach", "--alias", alias)

    def close_session(self, alias: str) -> None:
        self._checked("session", "close", alias)

    def live_sessions(self, alias: str) -> list[dict]:
        """The open sessions gc lists under *alias* (a closed session is not listed)."""
        res = self._checked("session", "list", "--json")
        try:
            doc = json.loads(res.stdout or "{}")
        except json.JSONDecodeError as exc:
            raise GcError("gc session list --json printed something that is not JSON") from exc
        rows = doc.get("sessions") if isinstance(doc, dict) else None
        return [
            row
            for row in rows or []
            if isinstance(row, dict) and row.get("alias") == alias and not row.get("closed")
        ]
