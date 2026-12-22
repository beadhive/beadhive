"""Post-landing probe of every active epic container (bh-bqx9k2), opt-in.

Containers used to refresh only at assign, claim or finish, so a conflict with a landing on main
surfaced hours later, at finish (bh-0c2k1i). When ``work.container_probe.enabled`` is on, every
landing on the canonical integration branch (bead merge, batch merge, molecule finish) ends with
one merge-tree probe per active container, after the merge slot is released:

* ``git merge-tree --write-tree --name-only <integration> <container>``, the same merge-result
  probe the early-warning GHA probe builds (no ref, index or worktree is touched);
* a conflict is ``generated`` when every conflicted path matches a ``generated_globs`` glob (the
  same all-paths fnmatch rule the union tier uses for ``work.conflict.union_globs``), else
  ``code``;
* the result is printed with the landing's own output and, when a container's verdict changes,
  recorded for its dispatcher as the epic's ``refresh-probe`` state and a comment naming the
  conflicted paths;
* with ``auto_refresh`` on, a container that merges cleanly is refreshed through the lifecycle
  refresh (:func:`beadhive.work_logic.refresh_epic_container`, the one ``bh work refresh`` runs),
  which writes the canonical ``chore(merge): refresh <container> from <upstream>`` bubble. A
  conflicting container is never merged; main is never merged into a container by hand.

Only top-level containers (whose integration base is the integration branch itself) are probed:
a nested container refreshes from its parent container, which this landing did not move. The probe
reads the hive clone's local integration ref; under shared integration the lifecycle refresh still
merges the freshly fetched remote tip. The probe never fails the landing: every problem becomes a
warning line.

This module is the policy and the report over injected :class:`Seams`; the root merge shell
(:func:`beadhive.work_merge.post_land_container_probe`) binds git, bd and the lifecycle refresh.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from beadhive_worktrees import all_union_eligible, parse_conflict_paths

SECTION = "container_probe"
#: The epic state dimension a dispatcher reads (``bd state <epic> refresh-probe``).
STATE_DIMENSION = "refresh-probe"
CONTAINER_PREFIX = "wt/bead/epic/"

CURRENT = "current"  # the container already contains the integration tip
CLEAN = "clean"  # behind, and the merge result has no conflict
GENERATED = "generated"  # conflicts, every conflicted path is generated
CODE = "code"  # conflicts on at least one path that is not generated
ERROR = "error"  # the probe itself could not run

_TRUE = {"1", "true", "yes", "on"}
_OID = re.compile(r"[0-9a-f]{40,64}")

Git = Callable[[Sequence[str]], Any]
Echo = Callable[[str], None]


@dataclass(frozen=True)
class ProbeSettings:
    enabled: bool = False
    auto_refresh: bool = False
    generated_globs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ContainerVerdict:
    """One container's probe result. ``refresh`` is the auto-refresh outcome, '' when none ran."""

    epic: str
    branch: str
    verdict: str
    paths: tuple[str, ...] = ()
    detail: str = ""
    refresh: str = ""


@dataclass(frozen=True)
class Seams:
    """The probe's side effects, injected so tests run on fakes (no bd, no real remote)."""

    git: Git
    show: Callable[[str], Mapping | None]
    upstream: Callable[[str], str]
    read_state: Callable[[str], str]
    record: Callable[[str, str, str], None]
    refresh: Callable[[str], Any]


def _flag(value: Any) -> bool:
    return value if isinstance(value, bool) else str(value).strip().lower() in _TRUE


def settings(cfg: Mapping | None, entry: Mapping | None) -> ProbeSettings:
    """``work.container_probe``: each key per hive (``entry['work']``) > global > default."""

    def section(source: Mapping | None) -> Mapping:
        work = (source or {}).get("work") if isinstance(source, Mapping) else None
        raw = work.get(SECTION) if isinstance(work, Mapping) else None
        return raw if isinstance(raw, Mapping) else {}

    hive, glob = section(entry), section(cfg)

    def value(key: str, default: Any) -> Any:
        if key in hive:
            return hive[key]
        return glob.get(key, default)

    globs = value("generated_globs", ()) or ()
    return ProbeSettings(
        enabled=_flag(value("enabled", False)),
        auto_refresh=_flag(value("auto_refresh", False)),
        generated_globs=tuple(str(g) for g in globs),
    )


def classify(paths: Sequence[str], generated_globs: Sequence[str]) -> str:
    """``generated`` when every conflicted path matches a generated glob, else ``code``."""
    return GENERATED if all_union_eligible(list(paths), list(generated_globs)) else CODE


def parse_merge_tree(returncode: int, stdout: str) -> tuple[str, tuple[str, ...]]:
    """``(clean|conflict|error, conflicted paths)`` from ``merge-tree --write-tree --name-only``.

    Exit 0 is a clean merge result and exit 1 a conflicted one; either prints the result tree on
    the first line, then (on conflict) one conflicted path per line. Anything else is an error."""
    lines = (stdout or "").splitlines()
    if returncode not in (0, 1) or not lines or not _OID.fullmatch(lines[0].strip()):
        return ERROR, ()
    if returncode == 0:
        return CLEAN, ()
    paths = tuple(dict.fromkeys(parse_conflict_paths("\n".join(lines[1:]))))
    return "conflict", paths


def _out(result: Any) -> str:
    return str(getattr(result, "stdout", "") or "")


def containers(git: Git) -> list[str]:
    """Every container branch ``wt/bead/epic/<epic>`` in the hive clone, sorted."""
    listed = git(["for-each-ref", "--format=%(refname:short)", f"refs/heads/{CONTAINER_PREFIX}"])
    if getattr(listed, "returncode", 1) != 0:
        return []
    return sorted(b for b in _out(listed).split() if b.startswith(CONTAINER_PREFIX))


def probe_one(git: Git, tip: str, branch: str, generated_globs: Sequence[str]) -> ContainerVerdict:
    """Probe merging the integration ``tip`` into container ``branch`` (no ref is updated)."""
    epic = branch[len(CONTAINER_PREFIX) :]
    if getattr(git(["merge-base", "--is-ancestor", tip, branch]), "returncode", 1) == 0:
        return ContainerVerdict(epic, branch, CURRENT)
    merged = git(["merge-tree", "--write-tree", "--name-only", "--no-messages", tip, branch])
    status, paths = parse_merge_tree(getattr(merged, "returncode", 2), _out(merged))
    if status == ERROR:
        detail = str(getattr(merged, "stderr", "") or "").strip().splitlines()
        return ContainerVerdict(epic, branch, ERROR, detail=detail[0] if detail else "")
    if status == CLEAN:
        return ContainerVerdict(epic, branch, CLEAN)
    return ContainerVerdict(epic, branch, classify(paths, generated_globs), paths=paths)


def comment_text(verdict: ContainerVerdict, base: str, tip: str, binary: str) -> str:
    """The dispatcher-facing comment for a changed verdict."""
    head = f"Container probe after a landing on {base} ({tip[:12]}): {verdict.branch} "
    refresh = f"`{binary} work refresh {verdict.epic}`"
    if verdict.verdict == CURRENT:
        return head + f"already contains the {base} tip."
    if verdict.verdict == CLEAN:
        if verdict.refresh == "refreshed":
            return head + "merged it cleanly and was refreshed through the lifecycle refresh."
        tail = f" ({verdict.detail})" if verdict.detail else ""
        return head + f"merges it cleanly; run {refresh} when convenient{tail}."
    if verdict.verdict == ERROR:
        return head + f"could not be probed: {verdict.detail or 'merge-tree failed'}."
    kind = "generated files only" if verdict.verdict == GENERATED else "code"
    files = "\n".join(f"- {path}" for path in verdict.paths)
    advice = (
        "Regenerate the files with their generators"
        if verdict.verdict == GENERATED
        else "Resolve them"
    )
    return (
        head
        + f"CONFLICTS on {kind}:\n{files}\n{advice} in a reviewed reconcile child that absorbs "
        f"{base}, land it, then run {refresh}. Do not merge {base} into the container by hand."
    )


def report_line(verdict: ContainerVerdict, base: str) -> str:
    """One stderr line of the landing's post-step output."""
    branch = verdict.branch
    if verdict.verdict == CURRENT:
        return f"  ✓ {branch}: already contains {base}"
    if verdict.verdict == CLEAN:
        if verdict.refresh == "refreshed":
            return f"  ✓ {branch}: merges {base} cleanly; refreshed (auto_refresh)"
        if verdict.refresh:
            return f"  ⚠ {branch}: merges {base} cleanly; not refreshed: {verdict.detail}"
        return f"  ✓ {branch}: merges {base} cleanly (report only)"
    if verdict.verdict == ERROR:
        return f"  ⚠ {branch}: probe failed: {verdict.detail or 'merge-tree failed'}"
    kind = "generated-only" if verdict.verdict == GENERATED else "code"
    return f"  ⚠ {branch}: merging {base} CONFLICTS ({kind}): {', '.join(verdict.paths)}"


def _refreshed(verdict: ContainerVerdict, seams: Seams) -> ContainerVerdict:
    """Run the lifecycle refresh for a clean container; never raises."""
    try:
        outcome = seams.refresh(verdict.epic)
        status = str(getattr(outcome, "status", "") or "")
        detail = str(getattr(outcome, "detail", "") or "")
    except Exception as exc:  # noqa: BLE001 - typer.Exit from a guard refusal included
        status, detail = "refused", str(exc) or type(exc).__name__
    if status == "refreshed":
        return ContainerVerdict(verdict.epic, verdict.branch, CLEAN, refresh="refreshed")
    return ContainerVerdict(
        verdict.epic, verdict.branch, CLEAN, refresh=status or "refused", detail=detail or status
    )


def run(
    policy: ProbeSettings,
    seams: Seams,
    *,
    base: str,
    landed: Iterable[str] = (),
    echo: Echo,
    binary: str = "bh",
) -> list[ContainerVerdict]:
    """Probe every active top-level container against ``base``; report, record, maybe refresh.

    ``landed`` names the epics this landing closed (a finished molecule's own container is not
    probed). Returns the verdicts in branch order."""
    if not policy.enabled:
        return []
    tip_result = seams.git(["rev-parse", "--verify", f"{base}^{{commit}}"])
    tip = _out(tip_result).strip()
    if getattr(tip_result, "returncode", 1) != 0 or not tip:
        echo(f"⚠ container probe skipped: cannot resolve {base} (the landing is unaffected)")
        return []
    skip = set(landed)
    active: list[str] = []
    for branch in containers(seams.git):
        epic = branch[len(CONTAINER_PREFIX) :]
        if epic in skip:
            continue
        data = seams.show(epic)
        if not data or str(data.get("status") or "") == "closed":
            continue
        if seams.upstream(epic) != base:
            continue  # a nested container refreshes from its parent, which did not move
        active.append(branch)
    if not active:
        return []
    echo(f"container probe after landing on {base} ({tip[:12]}): {len(active)} active container(s)")
    verdicts: list[ContainerVerdict] = []
    for branch in active:
        verdict = probe_one(seams.git, tip, branch, policy.generated_globs)
        if verdict.verdict == CLEAN and policy.auto_refresh:
            verdict = _refreshed(verdict, seams)
        echo(report_line(verdict, base))
        state = CURRENT if verdict.refresh == "refreshed" else verdict.verdict
        _record(seams, verdict, state, comment_text(verdict, base, tip, binary), echo)
        verdicts.append(verdict)
    return verdicts


def _record(seams: Seams, verdict: ContainerVerdict, state: str, text: str, echo: Echo) -> None:
    """Write the epic's ``refresh-probe`` state and a comment when the verdict changed."""
    if state == ERROR:
        return
    try:
        prior = seams.read_state(verdict.epic)
        if prior == state or (not prior and verdict.verdict == CURRENT):
            return
        seams.record(verdict.epic, state, text)
    except Exception as exc:  # noqa: BLE001 - reporting is best-effort; the landing stands
        echo(f"⚠ could not record the container probe on {verdict.epic}: {exc}")
