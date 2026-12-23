"""Guard tests/ against new wall-clock waits (bh-zbn8a, epic bh-vcx4i).

A test never waits on real time to make time pass (docs/TEST_PROCESS_POLICY.md, "Time in
tests"). This stdlib-AST check flags, in `tests/**/*.py`:

- `sleep` — a call to `time.sleep` / `asyncio.sleep` (or a bare `sleep` imported from either)
  whose first argument is not the literal `0`;
- `elapsed-assert` — an `assert` comparing a measured wall duration (a `time.monotonic()` /
  `time.time()` / `time.perf_counter()` difference, directly or through a local assigned from
  one) to a bound. The local may be bound by tuple unpacking, and the difference may arrive as
  the return value of a function defined earlier in the file, including one passed to a runner
  (`elapsed = run(measure)`). Plain timestamps (`time.time()` as "now" for an expiry fixture) are
  not flagged; and
- `child-deadline` — `subprocess.run` / `call` / `check_call` / `check_output` with a literal
  `timeout=` of 5 seconds or less. Starting an interpreter and importing the product costs
  whatever the host charges, so a short bound measures load, not behaviour (bh-1ub41g). Remove the
  bound: pytest-timeout names a test that really hangs. Raising it is not a fix.

A function (or class) decorated `@pytest.mark.perf` is exempt: such tests are deselected from
every gate lane and run only on a quiet host (`-m perf` or `BH_PERF_TESTS=1`).

Code inside string literals (e.g. `python -c "time.sleep(300)"` child programs) is not parsed, and
an `asyncio.wait_for` / `Event.wait` timeout used as a latency bound is not flagged.
A finding is accepted only when `tests/wall_clock_allowlist.toml` has an `[[allow]]` entry whose
`path` and `anchor` (the enclosing function qualname, or `<module>`) match and whose `kind`
matches, with a non-empty `reason`. Stale allowlist entries (no matching finding) also fail, so
the list shrinks as sleeps are removed.
"""

from __future__ import annotations

import ast
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = Path("tests") / "wall_clock_allowlist.toml"
KINDS = ("sleep", "elapsed-assert", "child-deadline")
_CHILD_RUNNERS = {"run", "call", "check_call", "check_output"}
_SHORT_CHILD_DEADLINE_SECONDS = 5
_SLEEP_MODULES = {"time", "asyncio", "real_time", "_time"}
_CLOCK_CALLS = {"monotonic", "time", "perf_counter", "monotonic_ns", "time_ns"}
_CLOCK_MODULES = {"time", "real_time", "_time"}


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    anchor: str
    kind: str

    def render(self) -> str:
        return (
            f"{self.path}:{self.line}: un-allowlisted wall-clock {self.kind} in {self.anchor} "
            "(use FakeClock / a readiness handshake, or add a reasoned entry to "
            f"{ALLOWLIST.as_posix()})"
        )


def _is_short_child_deadline(node: ast.Call, runner_names: set[str]) -> bool:
    func = node.func
    is_runner = (
        isinstance(func, ast.Attribute)
        and func.attr in _CHILD_RUNNERS
        and isinstance(func.value, ast.Name)
        and func.value.id == "subprocess"
    ) or (isinstance(func, ast.Name) and func.id in runner_names)
    return is_runner and any(
        k.arg == "timeout"
        and isinstance(k.value, ast.Constant)
        and isinstance(k.value.value, int | float)
        and k.value.value <= _SHORT_CHILD_DEADLINE_SECONDS
        for k in node.keywords
    )


def _is_clock_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _CLOCK_CALLS
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in _CLOCK_MODULES
    )


def _has_clock(node: ast.AST) -> bool:
    return any(_is_clock_call(n) for n in ast.walk(node))


def _measures_duration(node: ast.AST, tainted: set[str]) -> bool:
    """True if `node` holds a clock difference (`monotonic() - start`) or a local holding one."""
    for n in ast.walk(node):
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub) and _has_clock(n):
            return True
        if isinstance(n, ast.Name) and n.id in tainted:
            return True
    return False


# Which parts of a value hold a duration: `None` for the value as a whole, otherwise the
# positions of a tuple. An empty set means none of it.
_Positions = frozenset[int] | None
_CLEAN: _Positions = frozenset()


def _merge(left: _Positions, right: _Positions) -> _Positions:
    return None if left is None or right is None else left | right


def _tuple_positions(node: ast.expr, tainted: set[str]) -> _Positions:
    if isinstance(node, ast.Tuple):
        return frozenset(i for i, e in enumerate(node.elts) if _measures_duration(e, tainted))
    return None if _measures_duration(node, tainted) else _CLEAN


def _target_names(target: ast.expr, positions: _Positions) -> set[str]:
    """The names in `target` that receive a duration from a value tainted at `positions`."""
    if positions is not None:
        if not positions:
            return set()
        unpacks = isinstance(target, ast.Tuple | ast.List) and not any(
            isinstance(e, ast.Starred) for e in target.elts
        )
        if unpacks:
            target = ast.Tuple([e for i, e in enumerate(target.elts) if i in positions])
    return {
        n.id for n in ast.walk(target) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    }


class _Visitor(ast.NodeVisitor):
    def __init__(self, rel: str, sleep_names: set[str], runner_names: set[str]) -> None:
        self.rel = rel
        self.sleep_names = sleep_names
        self.runner_names = runner_names
        self.scope: list[str] = []
        self.taint: list[set[str]] = [set()]
        # Per scope: functions defined there that return a duration, and what of it does.
        self.returners: list[dict[str, _Positions]] = [{}]
        self.returned: list[_Positions] = [_CLEAN]
        self.perf = 0
        self._found: list[Finding] = []

    @property
    def findings(self) -> list[Finding]:
        return self._found

    def _add(self, finding: Finding) -> None:
        # `@pytest.mark.perf` tests are deselected from every gate lane (harness/perf_marker.py).
        if not self.perf:
            self._found.append(finding)

    def _anchor(self) -> str:
        return ".".join(self.scope) or "<module>"

    def _scoped(self, node: ast.AST, name: str, *, fn: bool) -> None:
        perf = any(
            ast.unparse(d).endswith("mark.perf") for d in getattr(node, "decorator_list", ())
        )
        self.scope.append(name)
        self.perf += perf
        if fn:
            self.taint.append(set())
            self.returners.append({})
            self.returned.append(_CLEAN)
        self.generic_visit(node)
        if fn:
            self.taint.pop()
            self.returners.pop()
            returned = self.returned.pop()
            if returned != _CLEAN:
                self.returners[-1][name] = returned
        self.perf -= perf
        self.scope.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scoped(node, node.name, fn=False)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scoped(node, node.name, fn=True)

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Return(self, node: ast.Return) -> None:
        if node.value is not None:
            positions = _tuple_positions(node.value, self.taint[-1])
            self.returned[-1] = _merge(self.returned[-1], positions)
        self.generic_visit(node)

    def _value_positions(self, value: ast.expr) -> _Positions:
        positions = _tuple_positions(value, self.taint[-1])
        if positions != _CLEAN:
            return positions
        # A duration-returning function that is called, or handed to a runner that calls it.
        for call in (n for n in ast.walk(value) if isinstance(n, ast.Call)):
            for ref in (call.func, *call.args):
                if isinstance(ref, ast.Name):
                    for scope in reversed(self.returners):
                        if ref.id in scope:
                            positions = _merge(positions, scope[ref.id])
                            break
        return positions

    def visit_Assign(self, node: ast.Assign) -> None:
        positions = self._value_positions(node.value)
        for target in node.targets:
            self.taint[-1].update(_target_names(target, positions))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        is_sleep = (
            isinstance(func, ast.Attribute)
            and func.attr == "sleep"
            and isinstance(func.value, ast.Name)
            and func.value.id in _SLEEP_MODULES
        ) or (isinstance(func, ast.Name) and func.id in self.sleep_names)
        if is_sleep:
            first = node.args[0] if node.args else None
            if not (isinstance(first, ast.Constant) and first.value == 0):
                self._add(Finding(self.rel, node.lineno, self._anchor(), "sleep"))
        if _is_short_child_deadline(node, self.runner_names):
            self._add(Finding(self.rel, node.lineno, self._anchor(), "child-deadline"))
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        for sub in ast.walk(node.test):
            if isinstance(sub, ast.Compare) and _measures_duration(sub, self.taint[-1]):
                self._add(Finding(self.rel, node.lineno, self._anchor(), "elapsed-assert"))
                break
        self.generic_visit(node)


def _bare_names(tree: ast.Module, modules: set[str], wanted: set[str]) -> set[str]:
    """The local names under which `tree` imports any of `wanted` from any of `modules`."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in modules:
            names.update(a.asname or a.name for a in node.names if a.name in wanted)
    return names


def scan(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in sorted((root / "tests").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        visitor = _Visitor(
            rel,
            _bare_names(tree, {"time", "asyncio"}, {"sleep"}),
            _bare_names(tree, {"subprocess"}, _CHILD_RUNNERS),
        )
        visitor.visit(tree)
        findings.extend(visitor.findings)
    return sorted(set(findings))


def load_allowlist(root: Path) -> tuple[set[tuple[str, str, str]], list[str]]:
    data = tomllib.loads((root / ALLOWLIST).read_text(encoding="utf-8"))
    keys: set[tuple[str, str, str]] = set()
    errors: list[str] = []
    for index, entry in enumerate(data.get("allow", [])):
        where = f"{ALLOWLIST.as_posix()} entry {index + 1}"
        if entry.get("kind") not in KINDS:
            errors.append(f"{where}: kind must be one of {KINDS}")
        for field in ("path", "anchor", "reason"):
            if not str(entry.get(field, "")).strip():
                errors.append(f"{where}: missing {field}")
        keys.add((entry.get("path", ""), entry.get("anchor", ""), entry.get("kind", "")))
    return keys, errors


def check(root: Path = ROOT) -> list[str]:
    allowed, errors = load_allowlist(root)
    findings = scan(root)
    seen = {(f.path, f.anchor, f.kind) for f in findings}
    errors.extend(f.render() for f in findings if (f.path, f.anchor, f.kind) not in allowed)
    errors.extend(
        f"{ALLOWLIST.as_posix()}: stale entry {key} matches no finding; remove it"
        for key in sorted(allowed - seen)
    )
    return errors


def main() -> int:
    errors = check()
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
