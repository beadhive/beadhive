"""Consumer-side execution of graph-selected attestation keys."""

from __future__ import annotations

import contextlib
import contextvars
import dataclasses
import fnmatch
import hashlib
import io
import json
import os
import re
import shlex
import signal
import subprocess
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path

import typer

from . import config_work_settings as config
from . import identity, validation_ledger, validation_records
from .bootstrap.impact import attest_keys, impact_resolver
from .modules.work.application import check_subset, stateful_probe

Runner = Callable[[str], int]

# A resolver failure is neither a key verdict (75/UNKNOWN) nor a release/decision answer
# (1=refuse, 2=route/half-done, 3=unmeasurable). 76 is sysexits EX_PROTOCOL: the configured
# impact-analysis protocol did not produce an answer strict mode may act on.
UNRESOLVED_IMPACT_EXIT = 76
FULL_GATE_PHASES = ("molecule", "merge-main", "push-main", "postland")
#: ``work.validate.precheck``: an optional cheap command (e.g. a generated-evidence currency
#: check) run before any key, so a tree that cannot pass fails in seconds instead of after a
#: 12-15 minute lane.  Unset (the default) runs nothing extra.
PRECHECK_PHASE = "precheck"
#: Opt-in: stop launching further keys after the first blocking result.  Off by default, which
#: keeps today's behaviour of running and reporting every invalidated key.
FAIL_FAST_ENV = "BH_VALIDATION_FAIL_FAST"
#: ``work.validate.fail_fast``: the config twin of the env opt-in (the env var wins when set).
#: A STRING entry in the free-form ``work.validate`` map, like ``precheck``: not a phase command.
FAIL_FAST_KEY = "fail_fast"
#: The start of every ``attested_green`` ``sources`` line for a key with NO proof at all: no
#: local verdict (current or carried) and, on the release preflight's read, no accepted
#: ``release-exact`` attestation of R.  A local current red never starts with it
#: (:data:`SOURCE_NOT_GREEN`), and :func:`source_without_proof` tells the two apart.
SOURCE_NO_PROOF = "no local verdict"
#: The ``sources`` line for a key whose local current verdict is a measured red.
SOURCE_NOT_GREEN = "local current verdict is not green"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def fail_fast_enabled(cfg, entry, environ: Mapping[str, str] | None = None) -> bool:
    """Whether key execution stops after the first blocking result.

    ``BH_VALIDATION_FAIL_FAST`` wins whenever it is set (truthy opts in, anything else opts out,
    even over a config ``on``).  Unset or empty, the ``work.validate.fail_fast`` string decides
    (per-hive > global, default off); only a truthy string enables it.  A non-string value
    (the loader refuses an unquoted YAML ``true``) is simply off.
    """
    value = (os.environ if environ is None else environ).get(FAIL_FAST_ENV, "").strip()
    if value:
        return value.lower() in _TRUTHY
    per = config.work_value(cfg, entry, "validate", {}) or {}
    if not isinstance(per, Mapping):
        return False
    configured = per.get(FAIL_FAST_KEY)
    return isinstance(configured, str) and configured.strip().lower() in _TRUTHY


def precheck_cmd(cfg, entry) -> str:
    """The configured ``work.validate.precheck`` command, or ``""`` when none is set."""
    per = config.work_value(cfg, entry, "validate", {}) or {}
    if not isinstance(per, Mapping):
        return ""
    return str(per.get(PRECHECK_PHASE) or "").strip()


def historical_costs(entry, keys: Sequence) -> dict[str, float]:
    """Key name -> median wall seconds of its command in this hive's validation ledger.

    A scheduling hint only: any doubt (no hive, unreadable ledger) answers ``{}``, which leaves
    the configured key order untouched.
    """
    if not entry or not keys:
        return {}
    names_by_hash: dict[str, list[str]] = {}
    for key in keys:
        names_by_hash.setdefault(validation_ledger.cmd_hash(key.cmd), []).append(key.name)
    try:
        from . import registry

        durations = validation_records.command_durations(registry.hive_dir(entry), names_by_hash)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return {}
    return {
        name: seconds
        for command_hash, seconds in durations.items()
        for name in names_by_hash.get(command_hash, ())
    }


def cheapest_first(names: Sequence[str], costs: Mapping[str, float]) -> tuple[str, ...]:
    """Order keys so the cheapest measured ones run first.

    A cheap red key then surfaces before an expensive lane is even started.  Keys with no
    measurement follow the measured ones in their configured order, so a hive with no history
    keeps exactly its configured order.
    """
    position = {name: index for index, name in enumerate(names)}
    return tuple(
        sorted(
            names,
            key=lambda name: (name not in costs, costs.get(name, 0.0), position[name]),
        )
    )


def _blocks(key, rc) -> bool:
    """Whether one key result blocks the aggregate (see the policy loop in :func:`run`)."""
    if stateful_probe.nothing_ran(key.name, rc):
        return False  # reported as a skip, never recorded green
    return rc != 0 and not (rc == 75 and key.policy != "required")


def _echo_key(name: str, rc: int, elapsed: float, unaffected: bool) -> None:
    if stateful_probe.nothing_ran(name, rc):
        typer.echo(
            f"  · {name}: nothing to run — the selection collected no test (exit {rc}); "
            f"a skip, not a pass ({elapsed:.3f}s)"
        )
        return
    state = "ran green" if rc == 0 else "unknown" if rc == 75 else f"ran red (exit {rc})"
    mark = "✓" if rc == 0 else "?" if rc == 75 else "✗"
    if unaffected:
        typer.echo(f"  {mark} {name}: {state} (no qualifying source verdict) [{elapsed:.3f}s]")
    else:
        typer.echo(f"  {mark} {name}: {state} ({elapsed:.3f}s)")


def _side_by_side_engine(runner, cfg, entry=None):
    """The local broker engine when it is selected and ``runner`` can run a group, else None.

    Only a runner with ``run_group`` (:class:`~beadhive.validation_key_runner.CheckoutKeyRunner`)
    can share one checkout between keys; any other runner keeps today's sequential path, and so
    does engine ``slots`` (nothing else is read for it).
    """
    if not callable(getattr(runner, "run_group", None)):
        return None
    from . import validation_broker_engine

    return validation_broker_engine.local_engine(
        cfg if isinstance(cfg, dict) else {}, entry, warn=lambda line: typer.echo(line, err=True)
    )


def _run_side_by_side(
    engine,
    runner,
    keys: Sequence,
    costs: Mapping[str, float],
    *,
    entry,
    cfg,
    fail_fast: bool,
    on_result: Callable[[str, int, float], None],
):
    """Every pending key as ONE gate group through ``engine`` (bh-qhrl6), then the report.

    The group finishes: a red key does not stop its siblings, so every key records its own
    verdict, and the caller's aggregate (and the boundary's rollback/bounce rules) applies once.
    ``BH_VALIDATION_FAIL_FAST`` still stops further keys starting. Keys the engine cannot run come
    back in ``fallback`` for the sequential path.
    """
    from . import validation_reservations
    from .validation_side_by_side import GroupKey, summary_lines

    group_keys = [
        GroupKey(
            name=key.name,
            command=key.cmd,
            reservation=validation_reservations.resolve_reservation(key.name, cfg, entry),
            expected_seconds=costs.get(key.name)
            or validation_reservations.expected_seconds(key.name, cfg, entry),
            required=key.policy == "required",
            skip_rc=stateful_probe.NOTHING_RAN if key.name == stateful_probe.PROBE_KEY else None,
        )
        for key in keys
    ]
    typer.echo(
        f"  → running {len(group_keys)} key(s) side by side through the local validation broker"
    )

    def report(outcome) -> None:
        if outcome.rc is not None:
            on_result(outcome.name, outcome.rc, outcome.wall_s)

    result = runner.run_group(
        engine,
        group_keys,
        report=report,
        fail_fast=fail_fast,
        warn=lambda line: typer.echo(line, err=True),
    )
    for line in summary_lines(result):
        typer.echo(line)
    if result.fallback:
        typer.echo(
            f"  ! {len(result.fallback)} key(s) fall back to the sequential slots path: "
            f"{', '.join(result.fallback)}",
            err=True,
        )
    return result


def warn_impact_fallback(reason: str) -> None:
    """Make fail-closed expansion visible even in long validation logs."""
    typer.echo("", err=True)
    typer.echo("!!! WARNING: IMPACT RESOLUTION FALLBACK !!!", err=True)
    typer.echo(f"    {reason}", err=True)
    typer.echo("    Selective carry-forward is disabled; running every attestation key.", err=True)
    typer.echo("", err=True)


def error_unresolved_impact(reason: str) -> None:
    """Report strict-mode refusal without claiming that the all-key fallback will run."""
    typer.echo("", err=True)
    typer.echo("!!! ERROR: IMPACT RESOLUTION UNRESOLVED (STRICT MODE) !!!", err=True)
    typer.echo(f"    {reason}", err=True)
    typer.echo("    No attestation key ran; strict mode refuses the all-key fallback.", err=True)
    typer.echo("", err=True)


def configured(cfg, entry) -> bool:
    return bool(config.attest_config(cfg, entry).keys)


_TREE_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def attested_green(
    entry,
    cfg,
    rev: str,
    phase: str,
    *,
    release_commit: str | None = None,
    sources: dict[str, tuple[bool, str]] | None = None,
) -> bool:
    """Does the ledger prove the project's configured phase profile green for this tree?

    Requires the keys model, a resolved tree, a catalog with no disabled keys, qualifying
    current or carried evidence for every required key, no required current-red key, a clean
    catalog drift check and passing always-run checks. Unset or doubtful profiles require
    every catalog key. Missing or red evidence outside a valid profile does not satisfy that
    key and does not block this boundary. Every exception fails closed.

    ``release_commit`` (trust ADR Amendment RX, RX.3 step 3) is the release preflight's R, and
    only the preflight passes it, having confirmed R is the integration branch's tip and the
    commit ``rev`` resolves to.  A key with NO local verdict (neither current nor carried) is
    then satisfied by an accepted attested record at ``release-exact`` for R, re-verified now:
    the bundle offline, the pins and allow-lists from ``cfg`` (read by the caller now), the
    TTL, and ``counts`` at ``release-exact`` (``accept_keys`` included).  A local current red
    still outvotes any remote green, and the catalog drift and always-run checks stay local.
    ``None`` -- every other caller -- is today's predicate exactly.

    ``sources``, when given, receives each required key's ``(satisfied, source)`` line (RX.3
    step 4: which proof the bump rests on).
    """
    try:
        return _attested_green(
            entry, cfg, rev, phase, release_commit=release_commit, sources=sources
        )
    except Exception as exc:  # fail closed: an unreadable predicate input is never a pass
        typer.echo(
            f"attested_green({phase}) failed closed: {type(exc).__name__}: {exc}"[:300], err=True
        )
        return False


def _attested_green(
    entry,
    cfg,
    rev: str,
    phase: str,
    *,
    release_commit: str | None = None,
    sources: dict[str, tuple[bool, str]] | None = None,
) -> bool:
    if not rev or not phase:
        return False
    if config.gate_model(cfg, entry) != "keys":
        return False
    tree = validation_ledger.tree_of(entry, rev)
    if not _TREE_ID.fullmatch(tree or ""):
        return False
    keys = attest_keys(config.attest_config(cfg, entry))
    if not keys or any(key.is_disabled() for key in keys):
        return False
    keys = required_keys(entry, cfg, phase)
    verdicts = validation_ledger.key_verdicts(entry, tree, keys, cfg=cfg)
    if set(verdicts) != {key.name for key in keys}:
        return False
    states = validation_ledger.KeyVerdictState
    remote = _ReleaseExactRead(entry, cfg, phase, release_commit, tree)
    green = True
    for name in sorted(verdicts):
        verdict = verdicts[name]
        if verdict.state == states.CURRENT and not validation_ledger.is_qualifying_green(
            verdict.record or {}
        ):
            green = False  # current-red (or malformed): a real result no carry can outvote
            _source(sources, name, False, SOURCE_NOT_GREEN)
        elif verdict.state == states.CURRENT:
            _source(sources, name, True, "local current verdict")
        elif verdict.state == states.CARRIED:
            _source(sources, name, True, "local carried verdict")
        elif release_commit is not None and (found := remote.lookup(name, verdict)):
            _source(sources, name, True, found)
        else:
            green = False
            _source(sources, name, False, remote.missing(name))
        if not green and sources is None:
            return False
    if not green:
        return False
    return catalog_ok(entry, cfg, tree) and validation_ledger.always_run_ok(entry, cfg)


def _source(sources, name: str, ok: bool, line: str) -> None:
    if sources is not None:
        sources[name] = (ok, line)


def source_without_proof(line: str) -> bool:
    """Is this ``attested_green`` ``sources`` line a key with no proof at all (no local
    verdict, no accepted ``release-exact`` attestation), rather than a measured red?"""
    return line.startswith(SOURCE_NO_PROOF)


class _ReleaseExactRead:
    """The ``release-exact`` source of :func:`attested_green` (Amendment RX, RX.3 step 3): the
    boundary read filter for the release preflight's R, built once and only when a key has no
    local verdict.  Without ``release_commit`` nothing is ever built or read."""

    def __init__(self, entry, cfg, phase: str, release_commit: str | None, tree: str) -> None:
        self.entry, self.cfg, self.phase = entry, cfg, phase
        self.release_commit = release_commit
        self.tree = tree
        self._filter = None
        self._built = False

    def _reuse(self):
        if not self._built:
            self._built = True
            self._filter = _attested_reuse(
                self.entry,
                self.cfg,
                self.phase,
                config.integration_branch(self.cfg, self.entry),
                release_commit=self.release_commit,
            )
        return self._filter

    def lookup(self, name: str, verdict) -> str:
        """The source line of an accepted, re-verified ``release-exact`` record, or ``""``."""
        if self.release_commit is None:
            return ""
        reuse = self._reuse()
        if reuse is None or reuse.boundary != "release-exact":
            return ""
        try:
            hit = reuse.lookup(name, verdict.command_hash, self.tree)
        except Exception as exc:  # noqa: BLE001 -- fail closed: the key needs local evidence
            typer.echo(f"  · {name}: release-exact lookup failed closed: {type(exc).__name__}")
            return ""
        if hit is None:
            return ""
        binding = hit.binding
        run = binding.run_id if binding is not None else None
        url = (
            f" https://github.com/{binding.repository}/actions/runs/{run}"
            if binding is not None and run is not None and hit.entry.type == "gh-actions"
            else ""
        )
        return f"release-exact attestation ({hit.entry.name} run {run}{url})"

    def missing(self, name: str) -> str:
        if self.release_commit is None:
            return SOURCE_NO_PROOF
        reuse = self._reuse()
        if reuse is None or reuse.boundary != "release-exact":
            return f"{SOURCE_NO_PROOF}, and no trust entry accepts release-exact now"
        return (
            f"{SOURCE_NO_PROOF}, and no release-exact attestation for this commit re-verifies "
            "now (TTL, pins, validator digests or accept_keys)"
        )


def catalog_payload(entry, cfg) -> list[dict]:
    """The live HQ catalog as the drift-check command's stdin: name, cmd, enabled, by name."""
    keys = config.attest_config(cfg, entry).keys
    return sorted(
        ({"name": key.name, "cmd": key.cmd, "enabled": key.enabled} for key in keys),
        key=lambda item: item["name"],
    )


def catalog_digest(payload: Sequence[Mapping]) -> str:
    """Stable digest of the catalog payload; any HQ catalog edit changes it."""
    canonical = json.dumps(list(payload), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _drift_cache_cmd(digest: str, drift_check: str) -> str:
    """The ledger identity of one drift verdict: (tree, catalog digest, drift-check cmd_hash)."""
    return f"catalog-drift:{digest}:{validation_ledger.cmd_hash(drift_check)}"


def _archive_checkout(entry, rev: str, target: Path) -> None:
    """Materialise ``rev``'s tree under ``target`` without touching the hive checkout."""
    from . import registry

    archive = subprocess.run(
        ["git", "-C", str(registry.hive_dir(entry)), "archive", "--format=tar", rev],
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(target, filter="data")


def _run_bounded(
    argv: list[str],
    *,
    cwd: Path | str | None = None,
    input: str | None = None,
    timeout: float,
) -> subprocess.CompletedProcess:
    """``subprocess.run(argv, input=..., capture_output=True, text=True, timeout=timeout)``
    without the stdlib's sleep-polling reap.  With no ``input`` the child's stdin is
    ``/dev/null``.

    A timed ``subprocess.run`` reaps its child in a busy loop of real ``time.sleep`` calls (1 ms,
    doubling to 50 ms) whenever the child has closed its pipes but is not reaped yet -- a race a
    slow or loaded host loses (bh-qe5hk5.8: the release push's wait path reached a real
    ``time.sleep(0.001)`` on a GitHub runner).  Here a helper thread drains the pipes and reaps
    with a blocking ``communicate()``, and the caller bounds it with ``Thread.join(timeout)``: a
    timed lock wait that reads no Python clock.  The bound stays a real-time one, as it must be
    for a real child.  On timeout the child is killed and reaped and
    :class:`subprocess.TimeoutExpired` is raised, as ``subprocess.run`` does."""
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    outcome: dict[str, object] = {}

    def pump() -> None:
        try:
            outcome["output"] = proc.communicate(input)
        except BaseException as exc:  # noqa: BLE001 - re-raised on the caller's thread
            outcome["error"] = exc

    reaper = threading.Thread(target=pump, name="bh-bounded-run", daemon=True)
    try:
        reaper.start()
        reaper.join(timeout)
    except BaseException:  # as subprocess.run: an interrupted wait never leaves the child running
        proc.kill()
        raise
    if reaper.is_alive():
        proc.kill()
        proc.wait()  # blocking reap of the killed child: no sleep loop
        raise subprocess.TimeoutExpired(argv, timeout)
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    stdout, stderr = outcome["output"]  # type: ignore[misc]
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def catalog_drift(entry, cfg, rev: str, checkout: Path | str | None = None) -> str | None:
    """Why the live HQ catalog cannot be trusted at ``rev``, or ``None`` when it matches.

    Opt-in guard (attest-keys ADR, 3.6). With ``work.attest.drift_check`` unset and the gate
    model not ``keys`` nothing runs and nothing changes. Exit 0 from the opaque command is "no
    drift"; a nonzero exit, a timeout, an unlaunchable command, or an unset command under
    ``model: keys`` is drift. Only a clean verdict is cached, keyed by (tree, catalog digest,
    drift-check cmd_hash), so a red or timed-out check always re-runs.
    """
    attest = config.attest_config(cfg, entry)
    command = attest.drift_check
    if command is None:
        if config.layered(cfg, entry, "work.gate", "model", "legacy") == "keys":
            return "drift check unset: work.attest.drift_check is required under model: keys"
        return None
    payload = catalog_payload(entry, cfg)
    digest = catalog_digest(payload)
    cache_cmd = _drift_cache_cmd(digest, command)
    if validation_ledger.green_verdict(entry, rev, cache_cmd, cfg=cfg) is not None:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="bh-drift-") as scratch:
            cwd = checkout
            if cwd is None:
                cwd = Path(scratch)
                _archive_checkout(entry, rev, cwd)
            result = _run_bounded(
                shlex.split(command),
                cwd=cwd,
                input=json.dumps(payload),
                timeout=attest.drift_check_timeout_seconds,
            )
    except subprocess.TimeoutExpired:
        return f"drift check timed out after {attest.drift_check_timeout_seconds:g}s"
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        return f"drift check could not run: {type(exc).__name__}: {exc}"[:300]
    validation_ledger.record(
        entry, rev, cache_cmd, result.returncode, cfg=cfg, phase="catalog-drift"
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        return f"drift check exited {result.returncode}: {detail}"[:2000]
    return None


def catalog_ok(entry, cfg, rev: str, checkout: Path | str | None = None) -> bool:
    """True when the live HQ catalog matches the repo at ``rev`` (or no check is configured).

    Fails closed: every drift reason from :func:`catalog_drift` is printed and reads False.
    """
    try:
        reason = catalog_drift(entry, cfg, rev, checkout)
    except Exception as exc:  # fail closed: an unreadable check is drift, never a pass
        reason = f"drift check failed: {type(exc).__name__}: {exc}"[:300]
    if reason is not None:
        typer.echo(f"attest catalog drift: {reason}", err=True)
    return reason is None


def record_full_gate_keys(entry, cfg, rev: str, cmd: str, rc: int) -> None:
    """Expand one successful configured full-gate run into current verdicts for its key catalog.

    The catalog recipes are checked as an exact partition of the full gate.  Recording their
    opaque commands here lets later path receipts carry unchanged keys without rerunning them.
    Red runs and ordinary fast/submission commands never create per-key proof.
    """
    if rc != 0:
        return
    attest = config.attest_config(cfg, entry)
    keys = attest_keys(attest)
    if not keys:
        return
    validation = (entry.get("work") or {}).get("validate") or {}
    full_commands = {
        str(validation[phase]).strip() for phase in FULL_GATE_PHASES if phase in validation
    }
    if cmd.strip() not in full_commands:
        return
    # Under `work.gate.model: keys` the partition this expansion assumes is only trusted while
    # the runtime drift check holds; a drifted catalog (including the evaluator's own drift
    # fallback to the legacy command) records no key proof.
    if config.gate_model(cfg, entry) == "keys" and not catalog_ok(entry, cfg, rev):
        return
    for key in keys:
        if not key.is_disabled():
            validation_ledger.record(entry, rev, key.cmd, 0, cfg=cfg, phase="full-gate-key")


#: Three-way triage verdicts, matching the vocabulary this codebase already uses for an
#: honest non-answer (ComplexityResult's UNKNOWN, and exit 75 here). UNKNOWN is a
#: first-class answer, not an error: "I cannot tell" differs from "no", and a
#: fall-through filter must be able to say so rather than guess.
TRIVIAL_YES = "yes"
TRIVIAL_NO = "no"
TRIVIAL_UNKNOWN = "unknown"


def path_verdict(attest, changed_paths: Sequence[str]) -> str:
    """Does the configured glob policy call this change trivial?

    UNKNOWN when the policy is unconfigured or there is nothing to judge -- distinct from NO,
    so an unconfigured hive is never mistaken for one that considered the change and
    rejected it.
    """
    policy = getattr(attest, "trivial", None)
    if policy is None or not policy.enabled or not policy.paths or not policy.keys:
        return TRIVIAL_UNKNOWN
    if not changed_paths:
        return TRIVIAL_UNKNOWN
    if all(
        any(fnmatch.fnmatch(path, pattern) for pattern in policy.paths) for path in changed_paths
    ):
        return TRIVIAL_YES
    return TRIVIAL_NO


def trivial_selection(attest, changed_paths: Sequence[str], keys: Sequence, triage=None):
    """``(selected_keys | None, record)`` -- the keys a trivial change runs, and why.

    TWO INDEPENDENT JUDGES MUST AGREE before anything is skipped:

      * the configured path globs, and
      * an optional semantic ``triage(changed_paths) -> yes | no | unknown``.

    Neither can skip alone. A glob list that is too BROAD is vetoed by a triage answering
    ``no``; a list that is too NARROW simply never fires, and the record says so, which is the
    signal that the config drifted. Misconfiguration is the failure mode this guards, so the
    guard cannot itself be a single config value.

    Every uncertain outcome -- UNKNOWN from either judge, a triage that raises, an empty
    selection -- resolves to the normal route. Running a key that was not needed costs minutes;
    skipping one that was needed ships a regression.
    """
    paths = tuple(changed_paths)
    pv = path_verdict(attest, paths)
    record = {
        "path_verdict": pv,
        "triage_verdict": TRIVIAL_UNKNOWN,
        "applied": False,
        "changed_count": len(paths),
    }

    tv = TRIVIAL_UNKNOWN
    if triage is not None and pv in (TRIVIAL_YES, TRIVIAL_NO):
        try:
            tv = triage(paths)
        except Exception as exc:  # noqa: BLE001 - any failure means "cannot tell"
            tv = TRIVIAL_UNKNOWN
            record["triage_error"] = f"{type(exc).__name__}: {exc}"[:200]
        if tv not in (TRIVIAL_YES, TRIVIAL_NO, TRIVIAL_UNKNOWN):
            record["triage_error"] = f"unknown triage verdict {tv!r}"
            tv = TRIVIAL_UNKNOWN
    record["triage_verdict"] = tv

    # The two disagreement cases are the ones worth naming, because each is a config bug.
    if pv == TRIVIAL_YES and tv == TRIVIAL_NO:
        record["disagreement"] = (
            "globs call this trivial but triage does not — globs may be too broad"
        )
        return None, record
    if pv == TRIVIAL_NO and tv == TRIVIAL_YES:
        record["disagreement"] = (
            "triage calls this trivial but globs do not — globs may be too narrow"
        )
        return None, record
    if pv != TRIVIAL_YES:
        return None, record

    policy = attest.trivial
    wanted = set(policy.keys)
    selected = tuple(key for key in keys if key.name in wanted)
    if not selected:
        # Skipping everything is the one outcome this policy must never produce.
        record["error"] = "trivial.keys matched no configured key"
        return None, record
    record["applied"] = True
    record["ran"] = sorted(key.name for key in selected)
    return selected, record


def _changed_paths_for_policy(repo: str, base_rev: str, head_rev: str) -> tuple[str, ...] | None:
    """Changed paths for the policy check, or ``None`` when git cannot answer.

    ``None`` means the policy does not apply, so an unreadable diff runs the full route.
    """
    try:
        from .adapters.impact_git import GitTreeDiff

        diff = GitTreeDiff()
        base_tree = diff.tree_of(repo, base_rev)
        head_tree = diff.tree_of(repo, head_rev)
        return tuple(change.path for change in diff.changed_paths(repo, base_tree, head_tree))
    except (OSError, RuntimeError, ValueError):
        return None


def semantic_selection(attest, repo: str, base_rev: str, head_rev: str, keys: Sequence):
    """Return ``(selected | None, record)`` from a fail-closed semantic adviser.

    This is policy, never impact evidence.  A valid answer must partition every active key;
    otherwise the normal route remains intact.  Refusing an empty selection prevents an adviser
    from becoming a test-free gate even when its probabilities are badly calibrated.
    """
    policy = getattr(attest, "semantic", None)
    record = {"applied": False}
    if policy is None or not policy.enabled:
        return None, record
    try:
        command = [*shlex.split(policy.command), "--base", base_rev, "--head", head_rev]
        result = subprocess.run(
            command,
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
            timeout=policy.timeout_seconds,
        )
        if result.returncode != 0:
            raise RuntimeError(f"selector exited {result.returncode}")
        payload = json.loads(result.stdout)
        if payload.get("schema") != "jevwrap/select/1" or payload.get("error"):
            raise RuntimeError(str(payload.get("error") or "unsupported selector schema"))
        affected = payload.get("affected")
        unaffected = payload.get("unaffected")
        if not isinstance(affected, list) or not isinstance(unaffected, list):
            raise RuntimeError("selector must return affected and unaffected lists")
        expected = {key.name for key in keys}
        affected_set = set(affected)
        unaffected_set = set(unaffected)
        if affected_set & unaffected_set or affected_set | unaffected_set != expected:
            raise RuntimeError("selector answer does not partition the active attest keys")
        selected = tuple(key for key in keys if key.name in affected_set)
        if not selected:
            raise RuntimeError("selector refused: no attest key selected")
        record.update(applied=True, ran=sorted(affected_set), skipped=sorted(unaffected_set))
        return selected, record
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.TimeoutExpired,
        json.JSONDecodeError,
    ) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"[:300]
        return None, record


def _git_out(repo: str, *args: str) -> str | None:
    """stdout of ``git -C repo args`` or ``None`` on any failure (doubt, never a guess).

    Bounded by :func:`_run_bounded`, not a timed ``subprocess.run``: the release push runs this
    on the thread that then waits for B's remote run on the injected clock, and a timed
    ``subprocess.run`` reaped late reaches the stdlib's real ``time.sleep`` (bh-48qlu1)."""
    try:
        proc = _run_bounded(["git", "-C", repo, *args], timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def version_bump_carry(
    attest,
    repo: str,
    head_rev: str,
    receipt,
    keys: Sequence,
    *,
    parent_green=None,
):
    """``(receipt, record)`` -- the receipt with a version-only bump's behaviour keys moved to
    *unaffected* so the existing receipt carry path (``carry_key_verdict``) transfers the parent's
    green verdicts, recorded as carried with the parent tree and this judge's record.

    Two independent judges must agree (configured path globs AND the parsing content judge,
    ``version_bump_judge``), HEAD must have exactly one parent whose tree is the receipt's base,
    and each carried key needs a green verdict of its own at the parent (``parent_green(key)``).
    Everything else -- a fallback receipt, any doubt, any git failure -- returns the receipt
    unchanged: the normal route, which only ever runs more.
    """
    from . import version_bump_judge as judge

    policy = getattr(attest, "version_bump", None)
    if policy is None or not policy.enabled or not policy.keys or receipt is None:
        return receipt, {"applied": False}
    if receipt.fallback_reason or not receipt.base_tree or receipt.base_tree == receipt.head_tree:
        return receipt, {"applied": False}
    line = _git_out(repo, "rev-list", "--parents", "-n", "1", head_rev)
    parents = line.split()[1:] if line else []
    parent_tree = ""
    if len(parents) == 1:
        parent_tree = (
            _git_out(repo, "rev-parse", "--verify", f"{parents[0]}^{{tree}}") or ""
        ).strip()

    def read(paths):
        out = {}
        for path in paths:
            pair = []
            for rev in (parents[0], head_rev):
                text = _git_out(repo, "show", f"{rev}:{path}")
                pair.append(text)
            out[path] = (pair[0], pair[1])
        return out

    carry, record = judge.decide(
        policy,
        receipt.changed_paths,
        read,
        parents=parents,
        base_tree=receipt.base_tree,
        parent_tree=parent_tree,
    )
    if not carry:
        return receipt, record
    wanted = set(policy.keys)
    eligible = [
        key.name
        for key in keys
        if key.name in wanted
        and key.name in receipt.invalidated_keys
        and (parent_green is None or parent_green(key))
    ]
    if not eligible:
        record.update(applied=False, reason="no named key has a green parent verdict")
        return receipt, record
    from dataclasses import replace

    from .modules.work.domain.impact import KeyEvidence

    record.update(
        carried_keys=sorted(eligible),
        original_backend=receipt.backend,
        original_backend_version=receipt.backend_version,
    )
    evidence = dict(receipt.evidence)
    for name in eligible:
        evidence[name] = KeyEvidence("version-bump")
    rewritten = replace(
        receipt,
        backend="version-bump",
        backend_version="1",
        invalidated_keys=tuple(n for n in receipt.invalidated_keys if n not in eligible),
        unaffected_keys=(*receipt.unaffected_keys, *eligible),
        evidence=evidence,
        judge=record,
    )
    return rewritten, record


def _root_receipt_doubt(root_receipt, root, head_tree: str) -> str:
    """Why a root-to-head receipt cannot carry anything, or ``""`` when it may.

    The receipt must be a real, non-degraded answer about exactly the root tree and exactly the
    head tree; unowned paths and global inputs anywhere in the span invalidate every key.
    """
    if root_receipt is None:
        return "resolver gave no answer"
    if root_receipt.fallback_reason:
        return f"resolver fallback: {root_receipt.fallback_reason}"
    if root_receipt.base_tree != root.tree or root_receipt.head_tree != head_tree:
        return "receipt does not span this root to the head tree"
    if root_receipt.unowned_paths:
        return f"unowned paths in the span: {', '.join(root_receipt.unowned_paths[:3])}"
    if root_receipt.global_inputs_hit:
        return f"global inputs in the span: {', '.join(root_receipt.global_inputs_hit[:3])}"
    return ""


def _root_receipts(resolver, repo: str, head_rev: str, head_tree: str, span_keys: tuple):
    """``root -> receipt`` from that root to the head, or ``None`` when it may carry nothing;
    one resolve per distinct root."""
    receipts: dict[str, object] = {}

    def root_receipt(root):
        if root.tree not in receipts:
            try:
                answer = resolver.resolve(repo, root.rev, head_rev, span_keys)
            except Exception as exc:  # noqa: BLE001 - a root that cannot be resolved is skipped
                typer.echo(
                    f"  · high-water root {root.tree[:12]} skipped: {type(exc).__name__}: {exc}"[
                        :300
                    ]
                )
                answer = None
            doubt = _root_receipt_doubt(answer, root, head_tree)
            if answer is not None and doubt:
                typer.echo(f"  · high-water root {root.tree[:12]} skipped: {doubt}"[:300])
            receipts[root.tree] = None if doubt else answer
        return receipts[root.tree]

    return root_receipt


def high_water_carry(
    entry,
    cfg,
    *,
    resolver,
    repo: str,
    head_rev: str,
    receipt,
    keys: Sequence,
    scope: Sequence = (),
) -> tuple[str, ...]:
    """Carry each of ``keys`` from its root run, returning the names now carried at the head.

    Attest-keys ADR, section 3.5.  ``keys`` are unaffected by ``receipt`` (base to head) but have
    no qualifying run on the base to carry from, typically because the base itself only holds a
    carry.  For each key the candidate roots come from
    :func:`validation_ledger.carry_root_candidates`; every distinct root is resolved once,
    root to head directly and shared across keys, and a key carries only when that whole-span
    receipt lists it unaffected.  :func:`validation_ledger.carry_key_verdict` then re-reads the
    root's current green run as the source and keeps its ``source_tree``, ``source_run_id`` and
    ``at``, so no age or TTL is refreshed.

    ``scope`` is the key set the base-to-head ``receipt`` was resolved over.  Each root span is
    resolved over that same set (plus ``keys``), so a path is unowned in a root span exactly when
    it would be unowned in the base span.  Resolving over ``keys`` alone read every path owned
    only by another key (a docs page, owned by the docs key) as unowned and voided every root of
    a docs-only change (bh-fectxl).

    Every doubt costs a run, never proof: a lookup error drops the key's candidates, a resolver
    error, fallback, unowned path, global input or tree mismatch drops the root, and a key left
    without a carry stays pending.
    """
    head_tree = receipt.head_tree
    if not head_tree or not receipt.base_tree or receipt.is_fallback:
        return ()
    max_roots = config.carry_max_roots(cfg, entry)
    candidates: dict[str, tuple] = {}
    for key in keys:
        try:
            candidates[key.name] = validation_ledger.carry_root_candidates(
                entry,
                receipt.base_tree,
                key,
                max_roots=max_roots,
                exclude=(head_tree,),
                cfg=cfg,
            )
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            candidates[key.name] = ()

    # One resolve per distinct root, over the same key scope as the base receipt.
    span_keys = tuple(scope)
    span_keys += tuple(key for key in keys if key not in span_keys)
    root_receipt = _root_receipts(resolver, repo, head_rev, head_tree, span_keys)

    carried: list[str] = []
    for key in keys:
        for root in candidates[key.name]:
            proof = root_receipt(root)
            if proof is None or not proof.is_unaffected(key.name):
                continue
            if not validation_ledger.carry_key_verdict(entry, key, proof, cfg=cfg):
                continue
            try:
                found = validation_ledger.key_verdict(entry, head_rev, key, cfg=cfg)
            except (KeyError, OSError, ValueError):
                continue
            record = found.record or {}
            if (
                found.state != validation_ledger.KeyVerdictState.CARRIED
                or record.get("source_tree") != root.tree
                or record.get("receipt_digest") != proof.digest
            ):
                continue
            typer.echo(
                f"  ✓ {key.name}: carried from root {root.tree[:12]} "
                f"(run {root.run_id}, high-water past base {receipt.base_tree[:12]}) "
                f"via receipt {proof.digest[:12]}"
            )
            carried.append(key.name)
            break
    return tuple(carried)


def run(
    entry,
    cfg,
    *,
    base_rev: str,
    head_rev: str,
    runner: Runner,
    repo_path: str | None = None,
    full: bool = False,
    receipt_override=None,
    phase: str | None = None,
    main_gate: bool = False,
    legacy_cmd: str | None = None,
    target_ref: str | None = None,
    bead: str | None = None,
    candidate=None,
    outcomes: dict | None = None,
    release_commit: str | None = None,
    routed: bool = True,
    only_keys: Collection[str] | None = None,
    lands_bead: bool = False,
    send_ahead_to: Callable[..., None] | None = None,
) -> int:
    """Resolve impact, carry proven greens, run invalidated keys, and aggregate policy.

    Exit 75 is UNKNOWN.  It blocks required keys and is tolerated for optional keys; every
    other non-zero result blocks regardless of policy.

    ``phase`` (with ``main_gate`` for an op onto the integration branch, resolving
    ``<phase>-main`` first exactly as :func:`config.validate_cmd` does) names the lifecycle
    boundary.  It changes nothing under ``work.gate.model: legacy`` (the default).  Under
    ``keys`` (attest-keys ADR 3.3) the runtime catalog drift check runs first and, on drift,
    the phase's legacy command (``legacy_cmd``, else ``validate_cmd(phase)``) runs instead of
    any key and no key proof is recorded; otherwise only the phase profile's keys are
    evaluated and every other active key is reported ``not required by <phase>``.

    ``target_ref`` (trust ADR section 6) is the ref the validated tree lands on or belongs to,
    passed explicitly by the caller and never derived from ``main_gate``.  It keys the boundary
    read filter at the exact-tree reuse seam: a stored remote attestation is consulted only for
    a key with no local verdict, only at the column ``landing_boundary(phase, target_ref, ...)``
    gives, and only when a trust entry accepts there
    (``bootstrap.attested_validation.reuse_filter``).
    With no accepting trust entry nothing new is read and the run is today's byte for byte.

    Behind ``work.validation_routing.enabled`` (routing ADR item 5, bh-71xzhx) the pending
    keys are placed by the routing executor (:func:`_gate_router`): remote gate keys are
    dispatched first, advisory shadows are sent and never waited on, the local keys run by
    today's loop (a local exit 75 retries on its entry within ``retry_unknown``), and a remote
    key that does not end green-and-accepted runs locally.  ``bead`` names a remote request
    (default: the runner's ``bead``).  Routing off (the default) reads nothing new: today's
    run, byte for byte.

    ``candidate`` (trust ADR Amendment S1B) is a top-level finish's ``FinishCandidate`` (M, P, C):
    it makes the gate's column ``finish-exact`` (``landing_boundary`` row 1a), is threaded to the
    boundary read filter and the routing executor, and is dropped -- the gate then runs as
    today's local finish -- while the route ledger already holds a ``finish-exact`` request for
    the same epic, or when ``head_rev`` is not M or the request is not named for the epic.
    ``None`` (every other caller) changes nothing.

    ``outcomes``, when given, receives every evaluated key's result (``0`` green, a non-zero
    exit, ``None`` not run) once the gate has run its keys: the exact-tree finish re-verifies
    them at use (:func:`reverify_finish`).  It changes nothing about the run.

    ``release_commit`` (trust ADR Amendment RX) is a release gate's R: with phase ``release``
    onto the integration branch it makes the column ``release-exact`` (row 1c), so a key with no
    local verdict may be reused from an accepted, re-verified ``release-exact`` attestation of R.
    It is dropped (today's ``finish`` gate) unless ``head_rev`` is R and the request is named for
    R's release label.  ``routed=False`` places every pending key locally, whatever
    ``work.validation_routing`` says: ``just remote-attest``'s local half, whose remote
    half has already been dispatched.  ``only_keys`` narrows the phase's keys to those named
    (the release push's local-only keys, run while B's remote run is still going, RX.6); every
    other key is reported and neither run nor reused.  The defaults change nothing.

    ``lands_bead`` (trust ADR Amendment PE.4) marks the merge of one bead onto the integration
    branch.  Only such a gate counts or sends anything at ``finish``; a key with a recorded red,
    local or remote, then runs locally and is not sent, and SIGTERM or SIGHUP while a remote
    run is out unwinds the gate so that the run is cancelled.
    """
    # The whole selective run already holds one cfg; the inter-lane verdict/carry/tree reads
    # resolve the workspace root from it rather than re-loading config per git call (bh-931we).
    with (
        identity.config_scope(cfg if isinstance(cfg, Mapping) else None),
        validation_records.manifest_cache(),
    ):
        return _run(
            entry,
            cfg,
            base_rev=base_rev,
            head_rev=head_rev,
            runner=runner,
            repo_path=repo_path,
            full=full,
            receipt_override=receipt_override,
            phase=phase,
            main_gate=main_gate,
            legacy_cmd=legacy_cmd,
            target_ref=target_ref,
            bead=bead,
            candidate=candidate,
            outcomes_out=outcomes,
            release_commit=release_commit,
            routed=routed,
            only_keys=only_keys,
            lands_bead=lands_bead,
            send_ahead_to=send_ahead_to,
        )


#: What the merge of one bead waited for a run sent ahead before its slot (trust ADR Amendment
#: PE.4): the seconds, and whether that was all of ``merge_wait_seconds``.
_MERGE_WAITED: contextvars.ContextVar[tuple[float, bool]] = contextvars.ContextVar(
    "bh_merge_waited", default=(0.0, False)
)


@contextlib.contextmanager
def merge_waited(seconds: float, exhausted: bool):
    """The gates inside share one ``merge_wait_seconds`` with what was already waited."""
    token = _MERGE_WAITED.set((seconds, exhausted))
    try:
        yield
    finally:
        _MERGE_WAITED.reset(token)


def per_key(cfg, entry) -> bool:
    """Whether the hive's gates are selective and per key, the only ones a send-ahead serves."""
    return configured(cfg, entry) and config.gate_model(cfg, entry) == "keys"


def predicted_runs(
    entry, cfg, bead: str, *, collect: bool = False, errors: dict[str, str] | None = None
) -> list:
    """The requests sent ahead for ``bead`` still in the route ledger (Amendment PE.4);
    ``collect`` first runs one orphan pass, which attests and drops those that are done, and
    puts each run it could not read in ``errors`` (job: ``poll`` or ``fetch``)."""
    from .bootstrap import validation_routing as routing

    if collect:
        for done in _reclaim_ahead(entry, cfg):
            if done.error and errors is not None:
                errors[done.job] = done.error
    settings = hive_trust_settings(cfg, entry)
    return routing.predicted_runs(cfg, entry, settings, bead)


def _reclaim_ahead(entry, cfg) -> list:
    from . import registry
    from .bootstrap import validation_routing as routing

    hive = registry.hive_dir(entry)

    def store_advisory(verdict, junit_paths, backend_name):
        return validation_records.ingest_advisory(
            hive, verdict, junit_paths, backend_name=backend_name
        )

    return routing.reclaim_routes(
        cfg,
        entry,
        hive_trust_settings(cfg, entry, create=True),
        store_advisory=store_advisory,
        catalog={key.name: key.cmd for key in attest_keys(config.attest_config(cfg, entry))},
        echo=typer.echo,
        host_work=_host_work(),
    )


def cancel_predicted(entry, cfg, bead: str, *, keep_tree: str = "") -> int:
    """Cancel ``bead``'s requests sent ahead, but those of ``keep_tree``; how many stopped."""
    from .bootstrap import validation_routing as routing

    return routing.cancel_predicted(
        cfg,
        entry,
        hive_trust_settings(cfg, entry),
        bead,
        keep_tree=keep_tree,
        host_work=_host_work(),
    )


class _WouldRun(Exception):
    """A send-ahead reached a command of no key (catalog drift, no catalog): nothing to send."""


def send_budget(seconds: float, clock: Callable[[], float]):
    """The time a send-ahead's ``git`` and ``gh`` calls share (Amendment PE.4)."""
    from .modules.work.application.remote_backend_routed import time_budget

    return time_budget(seconds, clock)


def send_ahead(
    entry,
    cfg,
    *,
    base_rev: str,
    head_rev: str,
    legacy_cmd: str,
    repo_path: str,
    target_ref: str,
    bead: str,
    entries: Collection[str],
    in_flight: Collection[str] = frozenset(),
) -> list[str]:
    """Send the remote keys ``head_rev``, the predicted merge of ``bead``, has no proof of, and
    wait for nothing (trust ADR Amendment PE.4, step 2b); the keys sent.

    The keys are those the merge's own gate would find pending: :func:`run` with its arguments,
    which carries and reuses as any gate does, stopped before anything runs.  They go at
    ``finish`` with the one-bead mark, as gate jobs, on a ``main-with-input`` entry; no identity
    lock, no release-lane wait and no shadow.  Nothing is sent while the release lane is held,
    nor where routing places a key locally (the entry at its job limit, unhealthy, refused).
    Only a key routed to one of ``entries``, those with ``predispatch``, is sent."""
    sent: list[str] = []
    lane = release_lane_for()
    if lane is not None and lane.held() is not None:
        typer.echo("  · predispatch: a release holds the lane; nothing sent", err=True)
        return sent

    def send(*, keys, pending, repo) -> None:
        pending = [key for key in pending if key.name not in in_flight]
        if not pending:
            return
        router = _gate_router(
            entry,
            cfg,
            keys=keys,
            pending=pending,
            phase="merge",
            target_ref=target_ref,
            repo=repo,
            head_rev=head_rev,
            lands_bead=True,
        )
        if router is None or isinstance(router, int) or router.boundary != "finish":
            return
        router.send_only_to = frozenset(entries)
        router.io = dataclasses.replace(
            router.io,
            hold_identity=lambda _tree, _hash: contextlib.nullcontext(),
            admit_release=lambda _commit: None,
        )
        gate = _start_gate(router, entry, repo, head_rev, bead, None, pending, shadows=False)
        try:
            sent.extend(gate.hand_off())
        finally:
            gate.close()

    def nothing(cmd: str) -> int:
        raise _WouldRun(cmd)

    with contextlib.suppress(_WouldRun):
        run(
            entry,
            cfg,
            base_rev=base_rev,
            head_rev=head_rev,
            phase="merge",
            main_gate=True,
            legacy_cmd=legacy_cmd,
            repo_path=repo_path,
            target_ref=target_ref,
            bead=bead,
            lands_bead=True,
            runner=nothing,
            send_ahead_to=send,
        )
    return sent


class _NeedsRun(Exception):
    """A dry gate (:func:`unproven_command`) reached a command it would have to run."""


def unproven_command(entry, cfg, *, head_rev: str, legacy_cmd: str, **gate) -> str | None:
    """The first command this gate would have to run for ``head_rev``, or ``None`` when recorded
    proof already makes it green (bh-fb9e9r).

    The gate is :func:`run` itself, with the caller's own arguments, so its phase profile, key
    selection, carries, attested reuse and policies decide exactly as they do for a real run. Only
    the runner differs: it answers a command with a fresh green verdict at this tree (the reuse a
    clean checkout makes) and stops the gate at the first one without. Nothing is executed and
    nothing is routed. Proofs the gate carries by receipt are recorded, as any gate records them.
    """

    def on_record(cmd: str) -> int:
        if validation_ledger.green_verdict(entry, head_rev, cmd, cfg=cfg) is None:
            raise _NeedsRun(cmd)
        return 0

    try:
        rc = run(
            entry,
            cfg,
            head_rev=head_rev,
            legacy_cmd=legacy_cmd,
            runner=on_record,
            routed=False,
            **gate,
        )
    except _NeedsRun as need:
        return str(need)
    return None if rc == 0 else legacy_cmd


def keys_on_record(entry, cfg, rev: str, phase: str, *, main_gate: bool = False) -> bool:
    """Whether every required key of the phase already has its own green or carried verdict at
    ``rev``: a cheap filter over ledger reads, before :func:`unproven_command` decides."""
    keys = [
        key
        for key in required_keys(entry, cfg, phase, main_gate=main_gate)
        if not key.is_disabled() and key.policy == "required"
    ]
    states = validation_ledger.KeyVerdictState
    verdicts = validation_ledger.key_verdicts(entry, rev, tuple(keys), cfg=cfg)
    return bool(verdicts) and all(
        verdict.state == states.CARRIED
        or (
            verdict.state == states.CURRENT
            and validation_ledger.is_qualifying_green(verdict.record or {})
        )
        for verdict in verdicts.values()
    )


def takes_host_slot(entry, cfg, cmd: str) -> bool:
    """Whether a gate that has to run ``cmd`` certainly asks host admission for it.

    A command that is no catalog key (the precheck, the legacy command after a catalog drift)
    always runs in its own clean checkout. A key does under the ``slots`` engine unless routing
    may place it remotely; the local broker grants its own capacity. False means "not certain"."""
    keys = [k for k in attest_keys(config.attest_config(cfg, entry)) if k.cmd == cmd]
    if not keys:
        return True
    from . import validation_broker_engine

    try:
        if validation_broker_engine.configured_engine(cfg, None, entry) != "slots":
            return False
    except ValueError:
        pass  # an invalid engine name falls back to slots
    remote_for = _remote_entry_for(cfg, entry, keys)
    return all(remote_for(key.name)[0] is None for key in keys)


def hive_trust_settings(cfg, entry, *, create: bool = False):
    """The hive settings the trust seam's edge reads (``HiveTrustSettings``): the integration
    branch, the effective ``work.landing`` / ``work.validation``, the verdict TTL (the shorter
    of the global and the hive's ``work.ledger_ttl``), the repository, its validation root
    (created when ``create``) and the ``bh`` home.  ``shared_land`` (trust ADR Amendment S1B,
    F5, and R5 of Amendment RX) is resolved only when some trust entry lists ``finish-exact`` or
    ``release-exact``; otherwise it stays ``None`` and nothing more is read."""
    import datetime as dt

    from . import registry
    from .bootstrap.attested_validation import HiveTrustSettings, may_accept_at, may_shadow_at
    from .config_consumer_ports import work_settings

    hive = registry.hive_dir(entry)
    work = cfg.get("work") if isinstance(cfg, Mapping) else None
    global_ttl = config.duration_seconds(
        str(
            (work if isinstance(work, Mapping) else {}).get("ledger_ttl", config.DEFAULT_LEDGER_TTL)
        )
    )
    return HiveTrustSettings(
        integration_branch=config.integration_branch(cfg, entry),
        landing=config.work_landing(cfg, entry),
        validation=config.validation_mode(cfg, entry),
        ttl=dt.timedelta(seconds=min(config.ledger_ttl(cfg, entry), global_ttl)),
        repo=hive,
        validation_root=validation_records._validation_root(hive, create=create),
        home=work_settings.home(),
        shared_land=(
            _shared_land(cfg, entry)
            if any(
                may_accept_at(cfg, column) or may_shadow_at(cfg, column)
                for column in ("finish", "finish-exact", "release-exact")
            )
            else None
        ),
    )


def _shared_land(cfg, entry) -> bool | None:
    """Whether a land onto this hive's integration branch is a shared land (``work_merge``'s
    rule: not ``pr`` and shared integration active); ``None`` when it cannot be resolved."""
    try:
        from . import worktree

        if config.work_landing(cfg, entry) == "pr":
            return False
        return bool(worktree.shared_integration_active(cfg, entry))
    except Exception:  # noqa: BLE001 -- unresolved: F5/R5 refuse the exact columns
        return None


def _attested_reuse(
    entry,
    cfg,
    phase: str | None,
    target_ref: str | None,
    candidate=None,
    *,
    release_commit: str | None = None,
    lands_bead: bool = False,
):
    """The boundary read filter for this gate, or ``None`` (fails closed to ``None``).

    The cheap ``may_accept_at`` pre-check runs first: with no trust entry accepting at any
    column, nothing else -- not even the integration branch -- is read.  ``release_commit`` is
    a release gate's R (Amendment RX): the filter is then at ``release-exact`` for R."""
    try:
        from .bootstrap import attested_validation

        if not attested_validation.may_accept_at(cfg, None):
            return None
        return attested_validation.reuse_filter(
            cfg,
            entry,
            phase=phase,
            target_ref=target_ref,
            integration_branch=config.integration_branch(cfg, entry),
            settings=lambda: hive_trust_settings(cfg, entry),
            local_red=_LocalReds(entry, cfg),
            **({"finish": candidate} if candidate is not None else {}),
            **({"release_commit": release_commit} if release_commit is not None else {}),
            **({"lands_bead": True} if lands_bead else {}),
        )
    except Exception as exc:  # an unreadable trust input never makes a remote verdict count
        typer.echo(f"  · attested reuse unavailable: {type(exc).__name__}: {exc}"[:300], err=True)
        return None


class _LocalReds:
    """The local reds of one gate, for shared results (trust ADR Amendment PE.1).

    A red is any retained completed run of the tree and command that failed, whenever it ran:
    a later green run is this host's own proof and needs no shared one, and exit 75 is unknown,
    not red.  The run manifests are read once, on the first question.

    A manifest that cannot be read may be any tree's red, so it bars every shared result of the
    hive, naming the file, while it is younger than ``work.ledger_ttl``: past that age the
    ledger keeps no verdict it could have held, and one broken file does not end sharing."""

    def __init__(self, entry, cfg, *, clock: Callable[[], float] = time.time) -> None:
        self.entry = entry
        self.cfg = cfg
        self.clock = clock
        self._reds: dict[tuple[str, str], str] | None = None
        self._unreadable = ""

    def refresh(self) -> None:
        """Forget what was read: another gate may have run since."""
        self._reds = None

    def __call__(self, tree: str, command_hash: str) -> str:
        try:
            if self._reds is None:
                self._reds, self._unreadable = self._read()
        except Exception as exc:  # fail closed: unreadable history shares nothing
            return f"local reds cannot be read ({type(exc).__name__})"
        return self._unreadable or self._reds.get((tree, command_hash), "")

    def _read(self) -> tuple[dict[tuple[str, str], str], str]:
        from . import registry

        store = validation_records.run_store(registry.hive_dir(self.entry))
        if store is None:
            raise OSError("no run store")
        runs = store.runs()
        unreadable = ""
        # The scan skips what it cannot parse; find those directories.
        seen = {run.get("run_id") for run in runs}
        try:
            with os.scandir(store.runs_dir) as found:
                names = sorted(entry.name for entry in found if entry.is_dir())
        except FileNotFoundError:
            names = []
        for name in names:
            if name in seen:
                continue
            manifest = store.runs_dir / name / "manifest.json"
            try:
                value = json.loads(manifest.read_bytes())
                if not isinstance(value, dict) or value.get("run_id") != name:
                    raise ValueError("not this run's manifest")
                runs.append(value)  # written since the scan
            except FileNotFoundError:
                continue  # claimed, nothing written yet
            except (OSError, ValueError):
                if self.clock() - manifest.stat().st_mtime < config.ledger_ttl(
                    self.cfg, self.entry
                ):
                    unreadable = f"unreadable run manifest {manifest}"
        reds = {
            (run.get("tree"), run.get("command_hash")): f"a local red (run {run['run_id']})"
            for run in runs
            if validation_records.is_completed_verdict(run)
            and run.get("verdict") == "red"
            and run.get("exit_code") != 75
        }
        return reds, unreadable


def finish_in_flight(entry, cfg, epic: str) -> str:
    """Why a finish of ``epic`` may build no candidate now (Amendment S1B, 1b.3 step 3), or
    ``""``: while the route ledger holds a ``finish-exact`` request for the epic under the
    suppression rule's scope, a second finish runs today's local finish.  Routing off reads
    nothing and answers ``""``; a ledger that cannot be read fails closed (a reason)."""
    if not _routing_requested(cfg, entry):
        return ""
    try:
        from .bootstrap import validation_routing as routing

        if routing.finish_in_flight(
            cfg,
            entry,
            epic,
            lambda: hive_trust_settings(cfg, entry),
            host_work=_host_work(),
        ):
            return f"a finish-exact request for {epic} is already in the route ledger"
    except Exception as exc:  # noqa: BLE001 -- unreadable: no candidate, today's local run
        return f"{type(exc).__name__}: {exc}"[:300]
    return ""


def _unless_in_flight(entry, cfg, candidate):
    """A second finish of the same epic builds no candidate (Amendment S1B, 1b.3 step 3): while
    the route ledger holds a ``finish-exact`` request for the epic under the suppression rule's
    scope, the candidate is dropped and today's local finish runs.  ``None`` stays ``None``
    and reads nothing; a ledger that cannot be read fails closed (no candidate)."""
    if candidate is None:
        return candidate
    why = finish_in_flight(entry, cfg, candidate.epic)
    if why:
        typer.echo(
            f"  · finish candidate dropped: {why}; running today's local finish"[:300], err=True
        )
        return None
    return candidate


def _unless_head_is_m(repo: str, head_rev: str, name: str, candidate):
    """The finish candidate only for a gate whose head IS M and whose request is named for the
    epic (Amendment S1B, F1); otherwise ``None`` -- before anything reads the column -- so no
    filter, router or ledger entry of this gate claims M's identity or ``finish-exact``."""
    if candidate is None:
        return None
    commit = (_git_out(repo, "rev-parse", "--verify", f"{head_rev}^{{commit}}") or "").strip()
    if commit != candidate.merge:
        typer.echo("  · finish candidate: the gate's head is not M; no candidate", err=True)
        return None
    if name != candidate.epic:
        typer.echo(
            "  · finish candidate: the gate's request is not named for the epic; no candidate",
            err=True,
        )
        return None
    return candidate


def _unless_head_is_r(repo: str, head_rev: str, name: str, release_commit: str):
    """The release commit only for a gate whose head IS R and whose request is named for R's
    release label (Amendment RX, R1); otherwise ``None`` -- before anything reads the column --
    so no filter, router or ledger entry of this gate claims R or ``release-exact``."""
    from .modules.work.domain.landing_boundary import release_label

    commit = (_git_out(repo, "rev-parse", "--verify", f"{head_rev}^{{commit}}") or "").strip()
    if commit != release_commit:
        typer.echo("  · release commit: the gate's head is not R; no release-exact", err=True)
        return None
    try:
        label = release_label(release_commit)
    except ValueError:
        typer.echo("  · release commit: R is not an object id; no release-exact", err=True)
        return None
    if name != label:
        typer.echo(
            "  · release commit: the gate's request is not named for R's release label; "
            "no release-exact",
            err=True,
        )
        return None
    return release_commit


def reverify_finish(
    entry,
    cfg,
    *,
    head_rev: str,
    tree: str,
    target_ref: str,
    candidate,
    outcomes: Mapping[str, int | None],
) -> list[str]:
    """Re-verify a validated finish candidate at use (Amendment S1B, 1b.3 step 7); ``[]`` when
    every green key still stands, else one problem per key that does not.

    ``cfg`` is the configuration read NOW (the pins, allow-lists and trust modes re-read), and
    ``outcomes`` the run's key results on M (:func:`run`'s ``outcomes``).  For each key that
    ended ``0``: a local exact-tree verdict for M's tree (current and qualifying, or carried)
    stands; a key with no local verdict stands only on a stored ``finish-exact`` attestation
    that the boundary read filter re-verifies now, against this candidate (F1, F2, the TTL and
    the pins as configured now).  No green key at all is a problem: nothing would back the land.
    Reads only; fails closed."""
    if not any(rc == 0 for rc in outcomes.values()):
        return ["no key of the run on M ended green"]
    try:
        keys = {key.name: key for key in attest_keys(config.attest_config(cfg, entry))}
    except Exception as exc:  # noqa: BLE001 -- unreadable catalog: nothing re-verifies
        return [f"the attest catalog cannot be read: {type(exc).__name__}"]
    attested = None
    reuse_built = False
    problems: list[str] = []
    for name, rc in sorted(outcomes.items()):
        if rc != 0:
            continue
        key = keys.get(name)
        if key is None or key.is_disabled():
            problems.append(f"{name}: no longer an active key of the catalog")
            continue
        try:
            verdict = validation_ledger.key_verdict(entry, head_rev, key, cfg=cfg)
        except (KeyError, OSError, ValueError) as exc:
            problems.append(f"{name}: its verdict cannot be read ({type(exc).__name__})")
            continue
        if verdict.tree != tree:
            problems.append(f"{name}: {head_rev} is not M's tree")
            continue
        if verdict.state == validation_ledger.KeyVerdictState.CARRIED or (
            verdict.state == validation_ledger.KeyVerdictState.CURRENT
            and validation_ledger.is_qualifying_green(verdict.record or {})
        ):
            continue
        if verdict.state != validation_ledger.KeyVerdictState.ABSENT:
            problems.append(f"{name}: its local verdict for M's tree is not green")
            continue
        if not reuse_built:
            attested = _attested_reuse(entry, cfg, "molecule", target_ref, candidate)
            reuse_built = True
        if attested is None or attested.boundary != "finish-exact":
            problems.append(f"{name}: no trust entry accepts finish-exact now")
            continue
        try:
            hit = attested.lookup(name, verdict.command_hash, tree)
        except Exception as exc:  # noqa: BLE001 -- fail closed
            problems.append(f"{name}: re-verification failed closed ({type(exc).__name__})")
            continue
        if hit is None:
            problems.append(f"{name}: its finish-exact attestation does not re-verify now")
    return problems


def _reuse_attested(attested, key, verdict, outcomes: dict) -> bool:
    """Count a re-verified remote attestation for ``key`` at this gate's column (no local
    verdict exists).  Writes nothing to the local ledger (routing ADR D4 invariant)."""
    if key.is_disabled():
        return False
    why: list[str] = []
    try:
        hit = attested.lookup(
            key.name,
            verdict.command_hash,
            verdict.tree,
            **({"why": why} if getattr(attested, "sharing", False) else {}),
        )
    except Exception as exc:  # fail closed: the key runs locally
        typer.echo(
            f"  · {key.name}: attested lookup failed closed: {type(exc).__name__}"[:300], err=True
        )
        return False
    if hit is None:
        _not_shared(key.name, verdict.tree, why)
        return False
    run = hit.binding.run_id if hit.binding is not None else None
    typer.echo(
        f"  ✓ {key.name}: remote attestation reused ({hit.entry.name} run {run}, "
        f"verified at {attested.boundary})"
    )
    outcomes[key.name] = 0
    return True


def _not_shared(name: str, tree: str, why: Sequence[str]) -> None:
    """Say why a shared result at ``tree`` was not used (Amendment PE); silent without one."""
    if why:
        typer.echo(f"  · {name}: shared result at {tree[:12]} not used: {'; '.join(why)}"[:300])


def _shared_red(attested, key, verdict) -> None:
    """A key with a local red at the head: say so when a shared result exists beside it."""
    if getattr(attested, "sharing", False) and attested.store.holds_record(
        verdict.tree, verdict.command_hash
    ):
        _not_shared(key.name, verdict.tree, ("a local red for this tree stands",))


def shared_carry(
    attested,
    entry,
    cfg,
    *,
    resolver,
    repo: str,
    head_rev: str,
    receipt,
    keys: Sequence,
    scope: Sequence = (),
) -> tuple[str, ...]:
    """Carry each of ``keys`` from a shared remote result (trust ADR Amendment PE.2), returning
    the names it proves at the head.

    The source is an accepted record at ``receipt``'s base tree, or at one of the newest
    ``work.gate.carry.max_roots`` attested trees of the key's command (with
    ``work.gate.carry.high_water`` on), whose span to the head lists the key unaffected.  It is
    re-verified here and **nothing is written**, locally or in the attested store: no carried
    result can become a source, and a revoked record stops counting at the next read.  A red for
    the head, the base or the source wins.  Every doubt costs a run, never proof."""
    head_tree = receipt.head_tree
    if not head_tree or not receipt.base_tree or receipt.base_tree == head_tree:
        return ()
    if receipt.is_fallback or not attested.sharing:
        return ()
    span_keys = tuple(scope)
    span_keys += tuple(key for key in keys if key not in span_keys)
    root_receipt = _root_receipts(resolver, repo, head_rev, head_tree, span_keys)

    def source(key, command_hash: str, tree: str) -> tuple[object, object]:
        """``(hit, proof)`` for a carry of ``key`` from ``tree``, or ``(None, None)``."""
        why: list[str] = []
        hit = attested.lookup(key.name, command_hash, tree, source=True, why=why)
        if hit is None:
            _not_shared(key.name, tree, why)
            return None, None
        if tree == receipt.base_tree:
            return hit, receipt
        commit = validation_ledger.root_commit(
            entry, hit.binding.commit if hit.binding is not None else None, tree
        )
        if commit is None:
            return None, None
        root = validation_ledger.CarryRoot(tree, commit, str(hit.binding.run_id), "attested")
        proof = root_receipt(root)
        if proof is None or not proof.is_unaffected(key.name):
            return None, None
        return hit, proof

    def one(key) -> bool:
        if key.is_disabled() or not receipt.is_unaffected(key.name):
            return False
        verdict = validation_ledger.key_verdict(entry, head_rev, key, cfg=cfg)
        if verdict.state != validation_ledger.KeyVerdictState.ABSENT or verdict.tree != head_tree:
            return False
        command_hash = verdict.command_hash
        # A red at the head or at the base is a doubt no older or newer source may route around.
        for tree in (head_tree, receipt.base_tree):
            if red := attested.red(key.name, command_hash, tree):
                _not_shared(key.name, tree, (red,))
                return False
        trees = [receipt.base_tree]
        if config.carry_high_water(cfg, entry):
            trees += attested.recent_trees(
                command_hash,
                exclude=(head_tree, receipt.base_tree),
                limit=config.carry_max_roots(cfg, entry),
            )
        for tree in trees:
            hit, proof = source(key, command_hash, tree)
            if hit is None:
                continue
            run = hit.binding.run_id if hit.binding is not None else None
            typer.echo(
                f"  ✓ {key.name}: carried from shared result at {tree[:12]} "
                f"({hit.entry.name} run {run}) via receipt {proof.digest[:12]}"
            )
            return True
        return False

    carried: list[str] = []
    for key in keys:
        try:
            if one(key):
                carried.append(key.name)
        except Exception as exc:  # fail closed: the key runs
            typer.echo(
                f"  · {key.name}: shared carry failed closed: {type(exc).__name__}"[:300], err=True
            )
    return tuple(carried)


def _routing_requested(cfg, entry) -> bool:
    """Cheap pre-check: does the global or the hive layer set ``work.validation_routing.enabled``
    to true?  When neither does, routing is off and nothing else is read or imported (routing
    ADR D1: off is today's run byte for byte)."""
    for document in (cfg, entry):
        work = document.get("work") if isinstance(document, Mapping) else None
        section = work.get("validation_routing") if isinstance(work, Mapping) else None
        if isinstance(section, Mapping) and section.get("enabled") is True:
            return True
    return False


#: The host layer to use when host.yaml exists but cannot be read: routing off (the one value a
#: host may set), since an unreadable file might be the one switching it off.
_HOST_ROUTING_OFF = {"validation_routing": {"enabled": False}}


def _host_work() -> Mapping | None:
    """This host's own ``work`` layer (host.yaml), read only when routing is requested: its
    ``validation_routing.enabled: false`` turns routing off whatever a hive sets (routing ADR
    D1).  ``None`` when there is no host.yaml; routing OFF when one exists but cannot be read
    (or does not validate): an unreadable host layer never lets a hive turn routing on."""
    try:
        from .config_consumer_ports import work_settings

        host = work_settings.load_host()
    except FileNotFoundError:
        return None  # no host layer: no host override
    except Exception as exc:  # noqa: BLE001 -- an unreadable host layer fails safe: routing off
        typer.echo(
            f"  · validation routing off: this host's config cannot be read ({type(exc).__name__})",
            err=True,
        )
        return _HOST_ROUTING_OFF
    work = host.get("work") if isinstance(host, Mapping) else None
    return work if isinstance(work, Mapping) else None


def _route_durations(entry, cfg, keys: Sequence):
    """The router's expected-wall sources (routing ADR D5): the hive's measured medians by
    ``cmd_hash`` and each key's declared ``resources.expected_s``; never the seed table."""
    from .modules.work.application.validation_routing import Durations

    names_by_hash: dict[str, list[str]] = {}
    for key in keys:
        names_by_hash.setdefault(validation_ledger.cmd_hash(key.cmd), []).append(key.name)
    try:
        from . import registry

        history = validation_records.command_durations(registry.hive_dir(entry), names_by_hash)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        history = {}
    declared = {
        key.name: key.resources.expected_s
        for key in config.attest_config(cfg, entry).keys
        if key.resources is not None and key.resources.expected_s is not None
    }
    return Durations(history=dict(history), declared=declared)


def _remote_entry_for(cfg, entry, keys: Sequence = ()) -> Callable[[str], tuple[str | None, str]]:
    """``key -> (remote entry name, "")`` when the entry submit's router would try first for
    the key is remote, else ``(None, why)`` (bh-xx29pj).  The routing table is this hive's
    ``work.validation_routing`` (its section over the global one, then this host's one-way
    ``enabled: false``), walked in priority order with the router's static and duration skips
    (``first_eligible``: ``accepts.keys``, ``max_expected_s`` against the key's measured or
    declared duration), so a local entry listed first, or a remote whose ``max_expected_s``
    excludes the key, runs the full key at check.  Health, capacity and trust are the submit
    gate's runtime facts, and whichever placement it then takes runs the key's full command.
    ``keys`` are the keys the gate runs, for their command hashes and durations.  Routing off
    reads nothing beyond :func:`_routing_requested`."""
    if not _routing_requested(cfg, entry):
        return lambda key: (None, f"{key} is routed local only (validation routing is off)")
    from .bootstrap import validation_routing as routing
    from .modules.work.application.validation_routing import RouteJob, first_eligible

    try:
        table = routing.routing_table(cfg, entry, host_work=_host_work())
    except ValueError:
        return lambda _key: (None, "work.validation_routing does not validate")
    if not table.enabled:
        return lambda key: (None, f"{key} is routed local only (routing is off on this host)")
    hashes = {key.name: validation_ledger.cmd_hash(key.cmd) for key in keys}
    read: list = []  # the durations, read on the first lookup only

    def remote_for(key: str) -> tuple[str | None, str]:
        if not read:
            read.append(_route_durations(entry, cfg, keys))
        job = RouteJob(key=key, boundary="submit", cmd_hash=hashes.get(key))
        backend, skipped = first_eligible(job, table, read[0])
        if backend is not None and backend.is_remote:
            return backend.name, ""
        passed = "; ".join(f"{skip.name}: {skip.reason}" for skip in skipped)
        passed = f"; passed over {passed}" if passed else ""
        if backend is None:
            return None, f"{key} is routed local only (no enabled routing entry takes it{passed})"
        return None, (
            f"{key} is routed local only (local entry {backend.name!r} takes it first at "
            f"submit{passed})"
        )

    return remote_for


def _justfile_at(repo: str, rev: str) -> str | None:
    """``git show <rev>:justfile`` in ``repo``, or ``None`` when it cannot be read."""
    try:
        shown = subprocess.run(  # noqa: S603
            ["git", "-C", repo, "show", f"{rev}:justfile"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return shown.stdout if shown.returncode == 0 else None


def _check_subset(
    entry, cfg, phase, keys: Sequence, repo: str, base_rev: str, head_rev: str
) -> dict[str, check_subset.Decision]:
    """The check-phase subset decisions for the keys this gate must run (bh-xx29pj), printed.
    Nothing is read, and nothing printed, at any other phase or for a hive whose justfile
    defines no subset recipe."""
    if phase != check_subset.CHECK_PHASE or not keys:
        return {}
    text = _justfile_at(repo, head_rev)
    if not text:
        return {}
    settings = check_subset.Settings(
        enabled=config.layered(cfg, entry, check_subset.SECTION, "enabled", True) is not False,
        recipe_prefix=check_subset.recipe_prefix(
            config.layered(cfg, entry, check_subset.SECTION, "recipe_prefix", None)
        ),
        keys_model=config.gate_model(cfg, entry) == "keys",
        submit_keys=config.gate_profile(cfg, entry, check_subset.SUBMIT_PHASE),
    )
    decisions = check_subset.plan(
        settings,
        phase=phase,
        keys=keys,
        base_rev=base_rev,
        has_recipe=lambda recipe: check_subset.justfile_defines(text, recipe),
        remote_for=_remote_entry_for(cfg, entry, keys),
    )
    for line in check_subset.lines(decisions, {key.name: key.cmd for key in keys}):
        typer.echo(line)
    return decisions


def _gate_router(
    entry,
    cfg,
    *,
    keys: Sequence,
    pending: Sequence,
    phase,
    target_ref,
    candidate=None,
    repo: str | None = None,
    head_rev: str | None = None,
    release_commit: str | None = None,
    pacing=None,
    lands_bead: bool = False,
):
    """The routing executor for this gate (routing ADR item 5), ``None`` when routing is off,
    or ``2`` when an enabled routing configuration is refused (printed; no key runs).

    ``repo`` and ``head_rev`` name the candidate whose recipes decide which sharded keys can be
    sharded (bh-ep351k); without them no key is shardable.  ``pacing`` paces the remote polls
    (``None``: the router's default :class:`Pacing`)."""
    if not _routing_requested(cfg, entry):
        return None
    # Only now, with routing requested, is the routed path imported (bh-6l46wa.6): this module
    # names no broker or backend package, and routing off imports nothing new.
    from .bootstrap import validation_routing as routing

    if routing.nested_request():
        return None  # a nested request is served from its parent's grant, never routed (D2)
    if config.gate_model(cfg, entry) != "keys":
        typer.echo(
            "  · work.validation_routing applies to work.gate.model: keys only; running unrouted",
            err=True,
        )
        return None
    from . import registry
    from .validation_admission_port import remote_placement

    hive = registry.hive_dir(entry)

    def store_advisory(verdict, junit_paths, backend_name):
        return validation_records.ingest_advisory(
            hive, verdict, junit_paths, backend_name=backend_name
        )

    try:
        found = routing.gate_router(
            cfg,
            entry,
            phase=phase or "validation",
            target_ref=target_ref,
            settings=lambda: hive_trust_settings(cfg, entry, create=True),
            keys=[_gate_key(key) for key in pending],
            catalog={key.name: key.cmd for key in keys},
            store_advisory=store_advisory,
            durations=_route_durations(entry, cfg, pending),
            echo=typer.echo,
            warn=lambda line: typer.echo(line, err=True),
            host_work=_host_work(),
            hold_identity=lambda tree, cmd_hash: remote_placement(hive, tree, cmd_hash),
            admit_release=_release_lane_admission(),
            **({"candidate": candidate} if candidate is not None else {}),
            **({"release_commit": release_commit} if release_commit is not None else {}),
            **({"pacing": pacing} if pacing is not None else {}),
            **({"lands_bead": True} if lands_bead else {}),
            recipe_shardability=(
                routing.recipe_shardability(repo, head_rev) if repo and head_rev else None
            ),
        )
    except Exception as exc:  # noqa: BLE001 -- a local run is always the safe placement
        typer.echo(
            f"  ! validation routing unavailable ({type(exc).__name__}: {exc}"[:300]
            + "); running every key locally",
            err=True,
        )
        return None
    if isinstance(found, routing.RoutingRefused):
        typer.echo("✗ validation routing refused before any key ran:", err=True)
        for problem in found.problems:
            typer.echo(f"    {problem}", err=True)
        return 2
    return found


def release_lane(*, echo: Callable[[str], None] | None = None, enabled_only: bool = True):
    """This frame's release lane (bh-7yqvzp), or ``None`` when ``release.lane`` is off on this
    host (``enabled_only``; ending a lane taken while it was on passes ``False``)."""
    from . import config_release
    from .modules.work.application.release_lane import ReleaseLane

    if enabled_only and not config_release.release_lane_enabled():
        return None
    return ReleaseLane(
        root=config_release.release_lane_root(),
        echo=echo or typer.echo,
        max_hold_s=float(config_release.release_lane_max_hold_seconds()),
    )


def _release_lane_admission() -> Callable[[str | None], object] | None:
    """The router's release-lane admission for this gate (bh-7yqvzp), or ``None`` when the lane
    is off (every dispatch goes at once, as before).

    While it waits, a gate running under a lifecycle host permit (``bh work check``) gives the
    permit back and takes one again after, so a wait for the release never holds a host slot.
    A wait is recorded for the run manifests this gate then starts
    (:func:`validation_records.note_release_lane_wait`)."""
    import contextlib

    try:
        lane = release_lane_for()
    except Exception as exc:  # noqa: BLE001 -- an unreadable lane never blocks a dispatch
        typer.echo(f"  · release lane unreadable ({type(exc).__name__}); not waiting", err=True)
        return None
    if lane is None:
        return None
    from .validation_admission_port import held_host_permit

    def waiting():
        permit = held_host_permit()
        if permit is None or not permit.holding or permit.owner != threading.get_ident():
            return contextlib.nullcontext()
        return permit.released()

    def admit(commit: str | None):
        wait = lane.admit(commit, while_waiting=waiting)
        if wait is not None:
            validation_records.note_release_lane_wait(wait.to_json())
        return wait

    return admit


#: The release-lane builder the gate composition uses (tests replace it with a lane under a
#: temporary directory, on an injected clock and sleep).
release_lane_for: Callable[[], object] = release_lane


def _gate_key(key):
    from .modules.work.application.validation_router import GateKey

    return GateKey(
        name=key.name,
        cmd_hash=validation_ledger.cmd_hash(key.cmd),
        required=key.policy == "required",
    )


def _start_gate(
    router,
    entry,
    repo: str,
    head_rev: str,
    bead,
    runner,
    keys: Sequence,
    candidate=None,
    release_commit: str | None = None,
    *,
    shadows: bool = True,
):
    """Route and dispatch the gate's pending keys (remote first, then shadows).
    ``release_commit`` is a release gate's R (Amendment RX): the request then carries R."""
    from .bootstrap import validation_routing as routing
    from .modules.work.application.validation_router import Candidate

    name = bead or (getattr(runner, "kwargs", None) or {}).get("bead") or ""
    commit = (_git_out(repo, "rev-parse", "--verify", f"{head_rev}^{{commit}}") or "").strip()
    tree = validation_ledger.tree_of(entry, head_rev)
    if not name or not commit or not tree:
        routing.unnamed_bead_health(
            router, "this gate has no bead, commit or tree to name a remote request"
        )
    if candidate is not None and commit != candidate.merge:
        # The gate's head is not M: nothing here may claim M's identity (F1 would refuse it).
        typer.echo("  · finish candidate: the gate's head is not M; no candidate sent", err=True)
        candidate = None
    release = release_commit if release_commit is not None and commit == release_commit else None
    candidate = Candidate(
        tree=tree or "", commit=commit, bead=str(name), finish=candidate, release=release
    )
    return router.start(
        [_gate_key(key) for key in keys],
        candidate,
        **({} if shadows else {"shadows": False}),
    )


def dispatch_finish_shadow(
    entry, cfg, *, head_rev: str, target_ref: str, candidate, repo_path: str | None = None
) -> str:
    """Send a finish candidate M as a ``shadow`` request and return without waiting (trust ADR
    Amendment S1B, 1b.3 "In ``shadow``"); the one-line outcome, for the finish to print.

    The ``molecule`` profile's keys are routed at ``finish-exact`` with the candidate: under
    ``shadow_at`` no remote entry counts there, so each key's advisory shadow is the M request
    (ledger purpose ``shadow``, boundary ``finish-exact``, M, P and C recorded).  No key runs
    here, nothing is waited on, and anything a remote entry took as a gate job is cancelled:
    the local finish stays today's.  Routing off sends nothing."""
    from . import registry

    repo = repo_path or str(registry.hive_dir(entry))
    candidate = _unless_head_is_m(repo, head_rev, candidate.epic, candidate)
    candidate = _unless_in_flight(entry, cfg, candidate)
    if candidate is None:
        return "no shadow of M sent (no candidate)"
    if not _routing_requested(cfg, entry):
        return "no shadow of M sent (validation routing is off)"
    keys = attest_keys(config.attest_config(cfg, entry))
    pending = [key for key in required_keys(entry, cfg, "molecule") if not key.is_disabled()]
    if not pending:
        return "no shadow of M sent (the molecule profile selects no active key)"
    router = _gate_router(
        entry,
        cfg,
        keys=keys,
        pending=pending,
        phase="molecule",
        target_ref=target_ref,
        candidate=candidate,
        repo=repo,
        head_rev=head_rev,
    )
    if router is None or isinstance(router, int):
        return "no shadow of M sent (no router for this gate)"
    gate = _start_gate(router, entry, repo, head_rev, candidate.epic, None, pending, candidate)
    try:
        sent = [
            entry.ref.ref
            for entry in gate.shadows
            if getattr(entry, "boundary", None) == ("finish-exact")
        ]
    finally:
        gate.close()  # releases the shadows (ingested once terminal); cancels any gate run
    if not sent:
        return "no shadow of M sent (no remote entry took it)"
    return f"shadow of M sent ({', '.join(sent)}); not waiting"


def release_exact_configured(cfg, entry) -> bool:
    """May ``just remote-attest`` (:func:`beadhive.release.attest_remote`) dispatch for this
    hive (trust ADR Amendment RX, RX.3 step 1)?  Validation routing is requested and a routed
    ``gh-actions`` entry with ``dispatch: main-with-input`` lists ``release-exact`` in its
    ``shadow_at`` or ``accept_at`` under a live mode.  A config read only; anything unreadable
    is ``False`` (nothing is dispatched).  Not configured -- the default -- reads nothing past
    the routing switch."""
    if not _routing_requested(cfg, entry):
        return False
    try:
        from .bootstrap import attested_validation

        return bool(attested_validation.release_exact_entries(cfg, entry, accept=False))
    except Exception:  # noqa: BLE001 -- unreadable config: nothing is dispatched
        return False


def release_exact_accepted(cfg, entry) -> bool:
    """Does the config ACCEPT ``release-exact`` for this hive (trust ADR Amendment RX, RX.5)?

    ``release-exact`` is in the ``accept_at`` of a routed ``gh-actions`` entry with ``dispatch:
    main-with-input`` and ``mode: accept``, and the hive meets R5: it lands locally, its
    effective ``work.validation`` is ``relaxed`` and its land is known not to be shared.  That is
    a config read and nothing else: no attestation, route ledger entry or ``release-exact``
    verdict is read, and ``landing_boundary`` is never asked with a candidate.  It keys the
    preflight's candidate, the bump-parent check's relaxation and the bump tree's background
    gate; anything unreadable is ``False`` (today's behaviour)."""
    if not _routing_requested(cfg, entry):
        return False
    try:
        from .bootstrap import attested_validation

        if not attested_validation.release_exact_entries(cfg, entry, accept=True):
            return False
        settings = hive_trust_settings(cfg, entry)
    except Exception:  # noqa: BLE001 -- unreadable config: today's behaviour
        return False
    return (
        settings.landing == "local"
        and settings.validation == "relaxed"
        and settings.shared_land is False
    )


def release_push_accepted(cfg, entry) -> bool:
    """Is step 2 of trust ADR Amendment RX (RX.6) on for this hive: may the release push read
    ``release-exact`` attestations of the bump commit B?

    Its own switch, ``work.validation_trust.<entry>.release_push``, distinct from step 1's: it
    holds only when every routed entry accepting ``release-exact`` sets it
    (:func:`attested_validation.release_push_entries`) **and** step 1 holds
    (:func:`release_exact_accepted`, R5 included).  A config read and nothing else; with the
    switch set nowhere (the default) nothing past the routing switch and the raw trust section
    is read, and anything unreadable is ``False``: the release push gate stays local."""
    if not _routing_requested(cfg, entry):
        return False
    try:
        from .bootstrap import attested_validation

        if not attested_validation.release_push_entries(cfg, entry):
            return False
    except Exception:  # noqa: BLE001 -- unreadable config: the push gate stays local
        return False
    return release_exact_accepted(cfg, entry)


@dataclasses.dataclass(frozen=True)
class ReleaseDispatch:
    """What ``just remote-attest``'s remote half did (trust ADR Amendment RX, RX.3).

    ``accepted`` are the keys accepted at ``release-exact`` for R (each written to the attested
    store only); ``keys`` every release key the dispatch covered; ``refused`` why nothing was
    dispatched (``""`` when the gate ran); ``sent`` the requests that went out."""

    keys: tuple[str, ...] = ()
    accepted: frozenset[str] = frozenset()
    refused: str = ""
    #: The validate refs of the requests sent, gate runs first, then shadows.
    sent: tuple[str, ...] = ()
    #: Gate runs left in GitHub's queue past the entry's ``queue_timeout``, not cancelled, as
    #: JSON (``validation_router.LeftRun``): a later release re-observes them by run id
    #: (:func:`reobserve_release`, bh-1ny163).
    left: tuple[dict, ...] = ()


#: The longest gap between two polls of a ``release-exact`` run (bh-34saje).  The default pacing
#: grows to 60 s, so B's run was noticed up to a minute after GitHub finished it, and the release
#: push waits on that.  One release run every release: the extra ~25 polls of a ~10 min run are
#: cheap.  Only the pacing changes; every deadline and the accept read are the default ones.
RELEASE_POLL_MAX_DELAY = 15.0


def _release_router(entry, cfg, *, commit: str, repo_path: str | None):
    """R's ``release-exact`` router, as ``(router, repo, label, pending keys)``, or the
    :class:`ReleaseDispatch` refusal: one build for :func:`dispatch_release` and
    :func:`reobserve_release`, its polls capped at :data:`RELEASE_POLL_MAX_DELAY`."""
    from . import registry
    from .modules.work.application.validation_router import Pacing
    from .modules.work.domain.landing_boundary import release_label

    repo = repo_path or str(registry.hive_dir(entry))
    try:
        label = release_label(commit)
    except ValueError:
        return ReleaseDispatch(refused="R is not a 40/64-hex commit id")
    keys = attest_keys(config.attest_config(cfg, entry))
    pending = [key for key in required_keys(entry, cfg, "release") if not key.is_disabled()]
    if not pending:
        return ReleaseDispatch(refused="the release profile selects no active key")
    router = _gate_router(
        entry,
        cfg,
        keys=keys,
        pending=pending,
        phase="release",
        target_ref=config.integration_branch(cfg, entry),
        repo=repo,
        head_rev=commit,
        release_commit=commit,
        pacing=Pacing(max_delay=RELEASE_POLL_MAX_DELAY),
    )
    if router is None or isinstance(router, int):
        return ReleaseDispatch(refused="no router for this gate (routing refused or off)")
    if router.boundary != "release-exact":
        return ReleaseDispatch(refused=f"the gate's column is {router.boundary}, not release-exact")
    return router, repo, label, pending


def dispatch_release(entry, cfg, *, commit: str, repo_path: str | None = None) -> ReleaseDispatch:
    """Dispatch R = ``commit`` as a ``release-exact`` run and wait for it (trust ADR Amendment
    RX, RX.3 steps 1-2); the caller has checked R is the integration branch's tip.

    Every active key the ``release`` profile selects is routed at ``release-exact`` with R as
    the candidate and R's release label as the request's bead, whatever local evidence it has:
    a key the trust seam counts there goes out as a ``gate`` job, a key the entry admits but
    does not count rides that request as evidence (or, with nothing to ride, gets an advisory
    ``shadow`` request), so keys not yet accepted still collect evidence.  The remote gate runs
    are waited on within each entry's ``timeout``; their results go through ``attest`` at
    ``release-exact`` and only an ``Accepted`` one is written, to the attested store.  No key
    runs locally here (a remote red or advisory key is merely not accepted), and nothing is
    written to ``runs/``, ``verdicts/`` or ``carried/``.  Shadows are released for a later
    reclaim pass to ingest once terminal.  A gate run still in GitHub's queue past its entry's
    ``queue_timeout`` is left running and returned in ``left`` (bh-1ny163), for
    :func:`reobserve_release`."""
    built = _release_router(entry, cfg, commit=commit, repo_path=repo_path)
    if isinstance(built, ReleaseDispatch):
        return built
    router, repo, label, pending = built
    names = tuple(key.name for key in pending)
    not_here: list[str] = []

    def run_local(name: str) -> int:
        not_here.append(name)
        typer.echo(f"  · {name}: not accepted remotely; it needs local evidence")
        return 1

    gate = _start_gate(router, entry, repo, commit, label, None, pending, None, commit)
    try:
        sent = (
            *(remote.entry.ref.ref for remote in gate.remote),
            *(shadow.ref.ref for shadow in gate.shadows),
        )
        results = dict(gate.results)
        results.update(gate.finish(run_local))
    finally:
        gate.close()
    accepted = frozenset(name for name, rc in results.items() if rc == 0 and name not in not_here)
    left = tuple(run.to_json() for run in gate.left)
    return ReleaseDispatch(keys=names, accepted=accepted, sent=sent, left=left)


def reobserve_release(
    entry, cfg, *, commit: str, runs: Sequence[Mapping], repo_path: str | None = None
) -> ReleaseDispatch:
    """Re-observe R = ``commit``'s ``release-exact`` gate runs an earlier dispatch left in
    GitHub's queue (``runs``: :attr:`ReleaseDispatch.left` records), by run id, instead of
    dispatching a new run (bh-1ny163).

    The router is built as :func:`dispatch_release` builds it; each run is adopted
    (``ValidationRouter.adopt``: its ledger entry back under this process, its title proven at
    the poll) and polled ONCE.  A completed run's keys go through ``attest`` at
    ``release-exact`` and only an ``Accepted`` one is written, to the attested store, exactly as
    for a run this process dispatched.  A run not complete yet, or whose poll or result fetch
    fails (bh-8bqi9a), is released again (never cancelled) and returned in ``left``; a run that
    cannot be adopted, is refused as foreign, or that completed, is dropped.  Nothing is
    dispatched and no key runs locally."""
    from .modules.work.application.validation_router import Candidate, LeftRun

    built = _release_router(entry, cfg, commit=commit, repo_path=repo_path)
    if isinstance(built, ReleaseDispatch):
        return built
    router, _repo, label, pending = built
    tree = validation_ledger.tree_of(entry, commit) or ""
    candidate = Candidate(tree=tree, commit=commit, bead=label, release=commit)
    gate_keys = [_gate_key(key) for key in pending]
    accepted: set[str] = set()
    left: list[dict] = []
    for record in runs:
        try:
            run = LeftRun.from_json(record)
        except (KeyError, TypeError, ValueError) as exc:
            typer.echo(f"  ! a recorded release-exact run is unreadable ({type(exc).__name__})")
            continue
        adopted = router.adopt(gate_keys, candidate, run)
        if isinstance(adopted, str):
            typer.echo(f"  ! run {run.run_id} cannot be re-observed: {adopted}")
            continue
        typer.echo(f"  → re-observing run {run.run_id} on {run.entry.name} ({run.entry.ref.ref})")
        try:
            results = adopted.observe()
            left.extend(still.to_json() for still in adopted.left)
        finally:
            adopted.close()
        accepted.update(name for name, rc in results.items() if rc == 0)
    names = tuple(key.name for key in pending)
    return ReleaseDispatch(keys=names, accepted=frozenset(accepted), left=tuple(left))


def _stateful_probe_plan(
    entry,
    cfg,
    *,
    phase: str | None,
    keys: Sequence,
    active_keys: Sequence,
    resolver,
    repo: str,
    base_rev: str,
    head_rev: str,
) -> stateful_probe.Plan:
    """This gate's stateful probe (bh-k4g7z0), or a :class:`stateful_probe.Plan` with no key.

    ``work.gate.stateful_probe`` decides whether the phase runs it; the gate's own impact
    ``resolver`` (over the whole active catalog, so an unowned path still expands fail-closed)
    decides whether the change invalidates the stateful key; the validated tree's manifest decides
    what to run. Any git doubt about which selected paths exist runs them all; git doubt about
    the manifest itself is a red probe, never a skip (bh-v8umvw)."""
    enabled, phases, manifest_path = config.gate_stateful_probe(cfg, entry)
    if not enabled or phase not in phases:
        return stateful_probe.Plan(key=None)

    def listed(rev: str) -> bool | None:
        """Whether ``rev`` has the manifest; ``None`` when git cannot say."""
        out = _git_out(repo, "ls-tree", "--full-tree", "--name-only", rev, "--", manifest_path)
        return None if out is None else manifest_path in out.splitlines()

    def read_manifest() -> str | None:
        text = _git_out(repo, "show", f"{head_rev}:{manifest_path}")
        if text is not None:
            return text
        has = listed(head_rev)
        if has is None:
            raise stateful_probe.ManifestUnreadable(f"git cannot list tree {head_rev[:12]}")
        if has:
            raise stateful_probe.ManifestUnreadable(f"git cannot read it at {head_rev[:12]}")
        return None  # the tree has no manifest

    def invalidated(catalog):
        receipt = resolver.resolve(repo, base_rev, head_rev, tuple(catalog))
        return receipt.invalidated_keys, receipt.changed_paths, receipt.fallback_reason

    def present(paths):
        if not paths:
            return set()
        out = _git_out(repo, "ls-tree", "-r", "--name-only", head_rev, "--", *paths)
        return set(paths) if out is None else set(out.splitlines())

    def full_key_seconds(key):
        return historical_costs(entry, [key]).get(key.name)

    return stateful_probe.plan(
        enabled=enabled,
        phases=phases,
        manifest_path=manifest_path,
        phase=phase,
        catalog=tuple(keys),
        active=tuple(active_keys),
        read_manifest=read_manifest,
        invalidated=invalidated,
        present=present,
        full_key_seconds=full_key_seconds,
        base_has_manifest=lambda: listed(base_rev),
    )


def _profile_keys(entry, cfg, keys: Sequence, phase: str | None, main_gate: bool):
    """The phase profile's key names under ``model: keys``, or ``None`` for every active key.

    A profile naming any key absent from the catalog is doubt, and doubt runs every key.
    """
    names = config.gate_profile(cfg, entry, phase, main_gate=main_gate)
    if names is None:
        return None
    unknown = sorted(set(names) - {key.name for key in keys})
    if unknown:
        typer.echo(f"  · {phase} profile names unknown key(s) {unknown} — running every active key")
        return None
    return frozenset(names)


def required_keys(entry, cfg, phase: str, *, main_gate: bool = False) -> tuple:
    """The phase's catalog keys; an unset or doubtful profile requires the full catalog."""
    keys = attest_keys(config.attest_config(cfg, entry))
    profile = _profile_keys(entry, cfg, keys, phase, main_gate)
    if profile is None:
        return tuple(keys)
    return tuple(key for key in keys if key.name in profile) or tuple(keys)


def _run(
    entry,
    cfg,
    *,
    base_rev: str,
    head_rev: str,
    runner: Runner,
    repo_path: str | None,
    full: bool,
    receipt_override,
    phase: str | None,
    main_gate: bool,
    legacy_cmd: str | None,
    target_ref: str | None = None,
    bead: str | None = None,
    candidate=None,
    outcomes_out: dict | None = None,
    release_commit: str | None = None,
    routed: bool = True,
    only_keys: Collection[str] | None = None,
    lands_bead: bool = False,
    send_ahead_to: Callable[..., None] | None = None,
) -> int:
    if release_commit is not None:
        from . import registry

        name = bead or (getattr(runner, "kwargs", None) or {}).get("bead") or ""
        release_commit = _unless_head_is_r(
            repo_path or str(registry.hive_dir(entry)), head_rev, str(name), release_commit
        )
    release = {"release_commit": release_commit} if release_commit is not None else {}
    if candidate is not None:
        from . import registry

        name = bead or (getattr(runner, "kwargs", None) or {}).get("bead") or ""
        candidate = _unless_head_is_m(
            repo_path or str(registry.hive_dir(entry)), head_rev, str(name), candidate
        )
    candidate = _unless_in_flight(entry, cfg, candidate)
    if lands_bead:  # with finish listed nowhere this is today's merge, byte for byte
        from .bootstrap.attested_validation import may_accept_at

        lands_bead = may_accept_at(cfg, "finish")
    attest = config.attest_config(cfg, entry)
    keys = attest_keys(attest)
    if not keys:
        return runner(config.validate_cmd(cfg, entry))
    profile = None
    if config.gate_model(cfg, entry) == "keys":
        if not catalog_ok(entry, cfg, head_rev):
            fallback = (
                legacy_cmd
                if legacy_cmd is not None
                else config.validate_cmd(cfg, entry, phase, main_gate=main_gate)
            )
            typer.echo(
                f"  ! {phase or 'validation'}: attest catalog drift — running the legacy "
                f"command {fallback!r}; no key proof is recorded"
            )
            return runner(fallback)
        profile = _profile_keys(entry, cfg, keys, phase, main_gate)
    active_keys = tuple(key for key in keys if not key.is_disabled())
    for key in keys:
        if key.is_disabled():
            expiry = f" (until {key.disabled_until.isoformat()})" if key.disabled_until else ""
            typer.echo(f"  · {key.name}: DISABLED — {key.disabled_reason}{expiry}")
    if profile is not None:
        required = tuple(key for key in active_keys if key.name in profile)
        if required:
            for key in active_keys:
                if key.name not in profile:
                    typer.echo(f"  · {key.name}: not required by {phase}")
            active_keys = required
        else:
            typer.echo(f"  · {phase} profile names no active key — running every active key")
    if only_keys is not None:
        for key in active_keys:
            if key.name not in only_keys:
                typer.echo(f"  · {key.name}: not run here (its proof is read separately)")
        active_keys = tuple(key for key in active_keys if key.name in only_keys)
    from . import registry

    repo = repo_path or str(registry.hive_dir(entry))
    changed_for_policy = _changed_paths_for_policy(repo, base_rev, head_rev)
    semantic_selected, semantic_record = semantic_selection(
        attest, repo, base_rev, head_rev, active_keys
    )
    if semantic_record.get("error"):
        typer.echo(
            "  · semantic key selection unavailable: "
            f"{semantic_record['error']} — running normal route"
        )
    if semantic_selected is not None:
        chosen = {key.name for key in semantic_selected}
        for key in active_keys:
            if key.name not in chosen:
                typer.echo(
                    f"  · {key.name}: SKIPPED — semantic selection policy "
                    f"(no proof carried; this revision is not fully attested)"
                )
        active_keys = semantic_selected
    selected, trivial_record = (
        trivial_selection(attest, changed_for_policy, active_keys)
        if changed_for_policy is not None
        else (None, {"path_verdict": TRIVIAL_UNKNOWN, "applied": False})
    )
    if trivial_record.get("disagreement"):
        typer.echo(f"  · trivial-change triage: {trivial_record['disagreement']}")
    if trivial_record.get("triage_error"):
        typer.echo(f"  · trivial-change triage unavailable: {trivial_record['triage_error']}")
    if selected is not None:
        chosen = {key.name for key in selected}
        for key in active_keys:
            if key.name not in chosen:
                typer.echo(
                    f"  · {key.name}: SKIPPED — trivial-change policy "
                    f"(no proof carried; this revision is not fully attested)"
                )
        active_keys = selected

    # Bootstrap collects the configured backend from enabled `build.impact` plugins.
    plugin_kernel = cfg.get("plugin_kernel") if isinstance(cfg, Mapping) else None
    resolver = impact_resolver(attest, repo=repo, plugin_kernel=plugin_kernel)
    if full:
        from .adapters.impact_git import GitTreeDiff
        from .modules.work.application.impact import NativeFullResolver

        resolver = NativeFullResolver(GitTreeDiff())
    receipt = receipt_override or resolver.resolve(repo, base_rev, head_rev, active_keys)
    if receipt_override is None and not full:

        def _parent_green(key) -> bool:
            try:
                verdict = validation_ledger.key_verdict(entry, base_rev, key, cfg=cfg)
            except (KeyError, OSError, ValueError):
                return False
            return verdict.state == validation_ledger.KeyVerdictState.CURRENT and (
                validation_ledger.is_qualifying_green(verdict.record or {})
            )

        receipt, bump_record = version_bump_carry(
            attest, repo, head_rev, receipt, active_keys, parent_green=_parent_green
        )
        if bump_record.get("applied"):
            typer.echo(
                "  · version-bump judge: carrying "
                f"{', '.join(bump_record['carried_keys'])} from parent tree "
                f"{str(bump_record['parent_tree'])[:12]} (path+content judges agree)"
            )
        elif bump_record.get("reason") and bump_record.get("path_verdict") == TRIVIAL_YES:
            typer.echo(f"  · version-bump judge: not applied — {bump_record['reason']}")
    if receipt.fallback_reason:
        if attest.impact.on_unresolved == "strict":
            error_unresolved_impact(receipt.fallback_reason)
            return UNRESOLVED_IMPACT_EXIT
        warn_impact_fallback(receipt.fallback_reason)

    probe = (
        _stateful_probe_plan(
            entry,
            cfg,
            phase=phase,
            keys=keys,
            active_keys=active_keys,
            resolver=resolver,
            repo=repo,
            base_rev=base_rev,
            head_rev=head_rev,
        )
        if only_keys is None
        else stateful_probe.Plan(key=None)
    )
    for line in probe.lines:
        typer.echo(line)
    gate_keys = active_keys if probe.key is None else (*active_keys, probe.key)

    by_name = {key.name: key for key in gate_keys}
    outcomes: dict[str, int | None] = {}
    validation_started = time.perf_counter()

    landing = {"lands_bead": True} if lands_bead else {}
    attested = _attested_reuse(entry, cfg, phase, target_ref, candidate, **release, **landing)

    def red_stands(key, verdict) -> str:
        """Why the merge of one bead must run ``key`` itself (PE.4), or ``""``.  A filter
        that cannot be built cannot answer, and counts as a red."""
        if not lands_bead:
            return ""
        if attested is None:
            return "recorded results cannot be read"
        return attested.red(key.name, verdict.command_hash, verdict.tree)

    def red_on_arrival(name: str) -> str:
        """:func:`red_stands` asked again when a remote green arrives: another gate may have
        run the key here, and failed, during the wait."""
        try:
            if isinstance(reds := getattr(attested, "local_red", None), _LocalReds):
                reds.refresh()
            verdict = validation_ledger.key_verdict(entry, head_rev, by_name[name], cfg=cfg)
            return red_stands(by_name[name], verdict)
        except Exception as exc:  # noqa: BLE001 -- unreadable: run it here
            return f"its history cannot be read ({type(exc).__name__})"

    def reuse_exact_tree(key) -> bool:
        """Reuse only an already-qualifying verdict for this exact tree and command."""
        try:
            verdict = validation_ledger.key_verdict(entry, head_rev, key, cfg=cfg)
        except (KeyError, OSError, ValueError):
            return False
        if verdict.state == validation_ledger.KeyVerdictState.CARRIED or (
            verdict.state == validation_ledger.KeyVerdictState.CURRENT
            and validation_ledger.is_qualifying_green(verdict.record or {})
        ):
            typer.echo(f"  ✓ {key.name}: exact-tree verdict reused")
            outcomes[key.name] = 0
            return True
        if attested is not None and verdict.state == validation_ledger.KeyVerdictState.ABSENT:
            if why := red_stands(key, verdict):
                _not_shared(key.name, verdict.tree, (why,))
                return False
            return _reuse_attested(attested, key, verdict, outcomes)
        if attested is not None and verdict.state == validation_ledger.KeyVerdictState.CURRENT:
            _shared_red(attested, key, verdict)
        return False

    # (name, ran-for-want-of-a-source-verdict) for every key that must execute.
    pending: list[tuple[str, bool]] = []
    uncarried: list[str] = []
    for name in receipt.unaffected_keys:
        key = by_name[name]
        if reuse_exact_tree(key):
            continue
        carried = validation_ledger.carry_key_verdict(entry, key, receipt, cfg=cfg)
        verdict = validation_ledger.key_verdict(entry, head_rev, key, cfg=cfg)
        if carried or verdict.state == validation_ledger.KeyVerdictState.CARRIED:
            record = verdict.record or {}
            typer.echo(
                f"  ✓ {name}: carried from {record.get('source_tree', receipt.base_tree)[:12]} "
                f"via receipt {receipt.digest[:12]}"
            )
            outcomes[name] = 0
        else:
            uncarried.append(name)

    if uncarried and config.carry_high_water(cfg, entry):
        for name in high_water_carry(
            entry,
            cfg,
            resolver=resolver,
            repo=repo,
            head_rev=head_rev,
            receipt=receipt,
            keys=[by_name[name] for name in uncarried],
            scope=active_keys,
        ):
            outcomes[name] = 0

    if uncarried and getattr(attested, "sharing", False):
        for name in shared_carry(
            attested,
            entry,
            cfg,
            resolver=resolver,
            repo=repo,
            head_rev=head_rev,
            receipt=receipt,
            keys=[by_name[name] for name in uncarried if name not in outcomes],
            scope=active_keys,
        ):
            outcomes[name] = 0

    for name in uncarried:
        if name in outcomes:
            continue
        if by_name[name].policy == "required":
            pending.append((name, True))
        else:
            typer.echo(f"  ? {name}: unknown (no qualifying source verdict)")
            outcomes[name] = None

    for name in receipt.invalidated_keys:
        if not reuse_exact_tree(by_name[name]):
            pending.append((name, False))
    if probe.broken:
        outcomes[stateful_probe.PROBE_KEY] = 1  # a manifest that does not parse is red
    elif probe.key is not None and not reuse_exact_tree(probe.key):
        pending.append((probe.key.name, False))

    # The check-phase subset (bh-xx29pj): a key routed remotely at submit may run a cheaper
    # recipe here, locally and never routed; its verdict is under its own command, so submit
    # still runs the full key.  Every other phase and key is unchanged.
    # The stateful probe never routes, so it has no remote full run a subset could stand in for.
    subset_local = _check_subset(
        entry,
        cfg,
        phase,
        [by_name[name] for name, _ in pending if name != stateful_probe.PROBE_KEY],
        repo,
        base_rev,
        head_rev,
    )
    if subset_local:
        by_name = check_subset.apply(by_name, subset_local)

    if send_ahead_to is not None:  # nothing runs: the pending keys are only sent (PE.4)
        absent = []
        for name, _ in pending:
            if name == stateful_probe.PROBE_KEY:
                continue
            verdict = validation_ledger.key_verdict(entry, head_rev, by_name[name], cfg=cfg)
            if not red_stands(by_name[name], verdict):
                absent.append(by_name[name])
        if absent:
            send_ahead_to(keys=keys, pending=absent, repo=repo)
        return 0

    def dispatch(pending: list[tuple[str, bool]]) -> int:
        """Route, precheck and run the pending keys (the gate's routing snapshot); a wait for
        the release lane is stamped on the run manifests it begins (bh-7yqvzp)."""
        stop = _unwind_on_signal() if lands_bead else contextlib.nullcontext()
        with validation_records.release_lane_scope(), stop:
            return _dispatch(pending)

    def _dispatch(pending: list[tuple[str, bool]]) -> int:
        # A check-subset key runs here, never routed (its full command is what routes), and so
        # does the stateful probe.
        local_only = {name for name, decision in subset_local.items() if decision.subset}
        local_only.add(stateful_probe.PROBE_KEY)
        if lands_bead and _MERGE_WAITED.get()[1]:
            typer.echo("  · not sent: the merge has waited merge_wait_seconds; running here")
            local_only.update(name for name, _ in pending)
        if lands_bead:
            for name, _ in pending:
                try:
                    verdict = validation_ledger.key_verdict(entry, head_rev, by_name[name], cfg=cfg)
                    why = red_stands(by_name[name], verdict)
                except Exception as exc:  # noqa: BLE001 -- unreadable: run it here
                    why = f"its history cannot be read ({type(exc).__name__})"
                if why:
                    typer.echo(f"  · {name}: not sent: {why}; running it here"[:300])
                    local_only.add(name)
        routable = [name for name, _ in pending if name not in local_only]
        router = (
            _gate_router(
                entry,
                cfg,
                keys=keys,
                pending=[by_name[name] for name in routable],
                phase=phase,
                target_ref=target_ref,
                candidate=candidate,
                repo=repo,
                head_rev=head_rev,
                **release,
                **landing,
            )
            if routable and routed
            else None
        )
        if isinstance(router, int):
            return router  # routing refused before any key ran (exit 2)
        if router is not None and lands_bead:
            router.waited = _MERGE_WAITED.get()[0]

        fail_fast = fail_fast_enabled(cfg, entry)
        stopped_after = ""
        precheck_red = False
        precheck = precheck_cmd(cfg, entry) if pending else ""
        if precheck:
            started = time.perf_counter()
            rc = runner(precheck)
            elapsed = time.perf_counter() - started
            if rc == 0:
                typer.echo(f"  ✓ precheck: ran green ({elapsed:.3f}s)")
            else:
                precheck_red = True
                typer.echo(f"  ✗ precheck: ran red (exit {rc}) ({elapsed:.3f}s)")
                typer.echo(
                    f"    `{precheck}` found this tree cannot pass: re-run the generator it names "
                    "above, commit the result, and validate again."
                )
                if fail_fast:
                    stopped_after = "precheck"

        unaffected_run = dict(pending)
        names = [name for name, _ in pending]
        gate = None
        if router is not None and not stopped_after:
            try:
                gate = _start_gate(
                    router,
                    entry,
                    repo,
                    head_rev,
                    bead,
                    runner,
                    [by_name[n] for n in routable],
                    candidate,
                    release_commit,
                )
            except Exception as exc:  # noqa: BLE001 -- a local run is always the safe placement
                typer.echo(
                    f"  ! validation routing failed ({type(exc).__name__}: {exc}"[:300]
                    + "); running every key locally",
                    err=True,
                )
            if gate is not None:
                outcomes.update(gate.results)
                placed_local = set(gate.local) | local_only
                names = [name for name in names if name in placed_local]
        try:
            return _run_keys(
                entry,
                cfg,
                runner,
                by_name=by_name,
                names=names,
                active_keys=gate_keys,
                outcomes=outcomes,
                unaffected_run=unaffected_run,
                fail_fast=fail_fast,
                stopped_after=stopped_after,
                precheck_red=precheck_red,
                validation_started=validation_started,
                gate=gate,
                group_fallback=lands_bead,
                red_on_arrival=red_on_arrival if lands_bead else None,
            )
        finally:
            if outcomes_out is not None:
                outcomes_out.update(outcomes)
            if gate is not None:
                gate.close()

    from .validation_admission_port import held_host_permit, hold_identities

    if not pending or held_host_permit() is None:
        return dispatch(pending)
    # Identity before host slot (bh-3rag90.4): this gate runs under a lifecycle permit (`bh work
    # check`), so it takes every identity it may run, precheck included, before it dispatches
    # anything, without waiting under the permit (the port gives it back for a wait).  After a
    # wait another gate of this tree has just finished: re-observe, so its verdict is reused
    # instead of routing and running from the snapshot taken before the wait.
    precheck = precheck_cmd(cfg, entry)
    hashes = [validation_ledger.cmd_hash(by_name[name].cmd) for name, _ in pending]
    if precheck:
        hashes.append(validation_ledger.cmd_hash(precheck))
    tree = validation_ledger.tree_of(entry, head_rev)
    with hold_identities(registry.hive_dir(entry), tree, hashes) as waited:
        if waited:
            if isinstance(reds := getattr(attested, "local_red", None), _LocalReds):
                reds.refresh()
            typer.echo(
                "  · waited for another gate's run of this tree; re-observing before dispatch"
            )
            pending = [(name, why) for name, why in pending if not reuse_exact_tree(by_name[name])]
        return dispatch(pending)


@contextlib.contextmanager
def _unwind_on_signal():
    """While the merge of one bead may be waiting on a remote run (trust ADR Amendment PE.4),
    turn SIGTERM and SIGHUP into ``SystemExit`` so that the gate unwinds: its remote runs are
    cancelled and the merge slot is released on the way out, where the slot's own handler would
    end the process at once and leave a run going.  A second signal ends it at once.  An ignored
    signal stays ignored; off the main thread nothing is installed."""
    previous: dict[int, object] = {}

    def stop(signum, _frame):
        for sig in previous:
            signal.signal(sig, signal.SIG_DFL)
        raise SystemExit(128 + signum)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        try:
            if signal.getsignal(sig) is signal.SIG_IGN:
                continue
            previous[sig] = signal.signal(sig, stop)
        except (ValueError, OSError):
            break  # not the main thread
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler if handler is not None else signal.SIG_DFL)


def _run_keys(
    entry,
    cfg,
    runner: Runner,
    *,
    by_name,
    names: list[str],
    active_keys,
    outcomes: dict,
    unaffected_run: dict,
    fail_fast: bool,
    stopped_after: str,
    precheck_red: bool,
    validation_started: float,
    gate=None,
    group_fallback: bool = False,
    red_on_arrival: Callable[[str], str] | None = None,
) -> int:
    """Run the local keys (today's loop), then the routed gate's remote results, then the
    policy aggregate.  ``gate`` is ``None`` unless routing is enabled.  ``group_fallback`` (the
    merge of one bead, Amendment PE.4): the keys that fall back from a remote run also go to the
    local side-by-side group, since the merge slot is held while they run.  ``red_on_arrival``
    (the same gate) says why a remote green no longer stands; that key then runs here."""

    ran_here: set[str] = set()

    def run_key(key) -> tuple[int, float]:
        ran_here.add(key.name)
        started = time.perf_counter()
        return runner(key.cmd), time.perf_counter() - started

    def retried(name: str, rc: int) -> int:
        if gate is None or rc != 75:
            return rc
        return gate.retry_local(name, rc, lambda: run_key(by_name[name])[0])

    costs = historical_costs(entry, [by_name[n] for n in names])
    ordered = cheapest_first(names, costs)
    engine = None if stopped_after or not ordered else _side_by_side_engine(runner, cfg, entry)
    if engine is not None:
        group = _run_side_by_side(
            engine,
            runner,
            [by_name[name] for name in ordered],
            costs,
            entry=entry,
            cfg=cfg,
            fail_fast=fail_fast,
            on_result=lambda name, rc, elapsed: _echo_key(name, rc, elapsed, unaffected_run[name]),
        )
        for outcome in group.outcomes.values():
            outcomes[outcome.name] = outcome.rc
            if outcome.rc == 75 and gate is not None:
                outcomes[outcome.name] = retried(outcome.name, outcome.rc)
                if outcomes[outcome.name] != 75:
                    _echo_key(
                        outcome.name, outcomes[outcome.name], 0.0, unaffected_run[outcome.name]
                    )
            if outcome.rc is None:
                typer.echo(
                    f"  · {outcome.name}: not run — fail-fast after {group.stopped_after} "
                    f"({FAIL_FAST_ENV})"
                )
        stopped_after = group.stopped_after
        ordered = tuple(group.fallback)  # what the local engine could not run: today's path
    for name in ordered:
        key = by_name[name]
        if stopped_after:
            typer.echo(f"  · {name}: not run — fail-fast after {stopped_after} ({FAIL_FAST_ENV})")
            outcomes[name] = None
            continue
        rc, elapsed = run_key(key)
        rc = retried(name, rc)
        outcomes[name] = rc
        _echo_key(name, rc, elapsed, unaffected_run[name])
        if fail_fast and _blocks(key, rc):
            stopped_after = name

    if gate is not None:

        def run_local(name: str) -> int:
            nonlocal stopped_after
            rc, elapsed = run_key(by_name[name])
            rc = retried(name, rc)
            _echo_key(name, rc, elapsed, unaffected_run[name])
            if fail_fast and _blocks(by_name[name], rc):
                stopped_after = name
            return rc

        def run_group(rerouted: list[str]) -> dict[str, int | None]:
            nonlocal stopped_after
            engine = _side_by_side_engine(runner, cfg, entry)
            if engine is None:
                return {}
            expected = historical_costs(entry, [by_name[n] for n in rerouted])
            group = _run_side_by_side(
                engine,
                runner,
                [by_name[n] for n in cheapest_first(rerouted, expected)],
                expected,
                entry=entry,
                cfg=cfg,
                fail_fast=fail_fast,
                on_result=lambda name, rc, elapsed: _echo_key(
                    name, rc, elapsed, unaffected_run[name]
                ),
            )
            stopped_after = stopped_after or group.stopped_after
            ran_here.update(group.outcomes)
            return {outcome.name: outcome.rc for outcome in group.outcomes.values()}

        def on_red(name: str, rc: int) -> None:
            # A red decided under on_remote_red: fail (trust ADR Amendment RR.2): the gate's
            # fail-fast takes effect inside the wait, not after it.
            nonlocal stopped_after
            if fail_fast and not stopped_after and _blocks(by_name[name], rc):
                stopped_after = name

        for name, rc in gate.finish(
            run_local,
            stopped=lambda: bool(stopped_after),
            on_red=on_red,
            **({"run_group": run_group} if group_fallback else {}),
        ).items():
            if rc == 0 and red_on_arrival is not None and name not in ran_here:
                if why := red_on_arrival(name):
                    typer.echo(f"  · {name}: {why}; running it here"[:300])
                    rc = None if stopped_after else run_local(name)
            outcomes[name] = rc
            if rc is None:
                typer.echo(
                    f"  · {name}: not run — fail-fast after {stopped_after} ({FAIL_FAST_ENV})"
                )

    blocked = precheck_red
    for key in active_keys:
        outcome = outcomes.get(key.name)
        if outcome == 0 or stateful_probe.nothing_ran(key.name, outcome):
            continue
        if outcome is None or outcome == 75:
            if key.policy == "required":
                blocked = True
            else:
                typer.echo(f"  · {key.name}: not required (optional unknown)")
        else:
            blocked = True
    typer.echo(f"  selective validation total: {time.perf_counter() - validation_started:.3f}s")
    return 1 if blocked else 0


__all__ = [
    "FAIL_FAST_ENV",
    "FULL_GATE_PHASES",
    "PRECHECK_PHASE",
    "SOURCE_NOT_GREEN",
    "SOURCE_NO_PROOF",
    "UNRESOLVED_IMPACT_EXIT",
    "attested_green",
    "cheapest_first",
    "configured",
    "dispatch_finish_shadow",
    "dispatch_release",
    "error_unresolved_impact",
    "fail_fast_enabled",
    "finish_in_flight",
    "high_water_carry",
    "shared_carry",
    "historical_costs",
    "hive_trust_settings",
    "keys_on_record",
    "precheck_cmd",
    "run",
    "record_full_gate_keys",
    "release_exact_accepted",
    "release_exact_configured",
    "release_push_accepted",
    "required_keys",
    "reverify_finish",
    "source_without_proof",
    "takes_host_slot",
    "unproven_command",
    "warn_impact_fallback",
]
