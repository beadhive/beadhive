"""Dolt/bd trigger-semantics canary for the hive write guard (bh-p07dv). Test-only.

ADR ``docs/design/hive-writer-partitioning-adr.md`` binding **condition 9**: the guard keeps the
``bh-sieai`` shape and table set, adopt checks for 44 triggers, and *the Dolt/bd trigger-semantics
tests re-run on every Dolt or bd pin bump*. The guard's shape is not a free choice -- it is
dictated by engine behaviour measured on Dolt 2.3.5 (``bh-sieai`` Evidence 1 / Recommendation 5,
``bh-vje85``, ``bh-jbb6r`` E6, ``bh-wtsrc`` E3). A pin bump that changes any of it can turn the
guard fail-open without one existing test going red. This module holds the canary's shared
pieces; ``tests/test_fence_trigger_canary_int.py`` drives the engines and
``tests/test_fence_trigger_canary_pin.py`` is the fast-gate tripwire that forces a re-run.

How it is selected when the pin moves (documented beside the pins in ``flake.nix``):

* :data:`DEFAULT_RANGES` (overridable via ``BH_FENCE_CANARY_DOLT_RANGE`` /
  ``BH_FENCE_CANARY_BD_RANGE``, PEP 440 specifier sets joined by ``||``, malformed refused) are
  the Dolt and bd versions the canary has been proved on. The fast gate (``just check``) fails
  only when a pin in ``flake.nix`` or the generated ``docker/toolchain-metadata.json`` falls
  OUTSIDE its range, naming ``just fence-canary``; a bd bump inside the range needs no test
  edit. A Dolt pin must also be a version some :data:`DOLT_PROFILES` entry measured exactly
  (bh-i9pfdm), so every Dolt bump, inside the range or not, adds that version after
  ``just fence-canary`` is green on it.
* The canary tests are ``integration`` tests carrying the ``fence_canary`` marker, so the land
  gate's integration pass runs them on every land, and ``docker/**`` (where every pin bump
  regenerates ``toolchain-metadata.json``) selects the ``integration`` attest key.
* The canary asserts the *installed* ``dolt`` / ``bd`` satisfy the ranges and prints the exact
  versions it proved, so widening a range without installing and running the new binaries also
  fails, and a green run still names its binaries. A run whose ``dolt`` is accepted but is not
  the pin (2.3.5, best effort, on a host whose toolchain has not moved) warns with
  :class:`ToolchainPinMismatch` instead of passing silently as evidence for the pin (bh-e11pm).

Every assumption failure raises :class:`AssumptionBroken` with a message naming condition 9 and
the specific assumption, so a red canary says which guard property the new engine broke.

**Per-version expectations** (``bh-rvznw``). Dolt 2.7 fixed several trigger bugs 2.3.5 has, so one
set of assertions cannot hold on both. :data:`DOLT_PROFILES` records, per measured Dolt band, what
the engine does; the canary reads the installed ``dolt``'s profile (:func:`dolt_profile`) and
asserts that band's behaviour, in both directions: a bug fixed on a band where the canary expects
it, or a fix regressing on a band where it expects the fix, turns the canary red. Only the exact
versions a profile was measured on select it (``bh-i9pfdm``): any other version, including an
unrun patch release inside a band or a ``+local`` / ``.postN`` build, is refused outright
(:class:`AssumptionBroken`), whatever the range says.
The invariants the fence depends on are the same on every band and are never relaxed per
version: a non-writer's guarded write is refused, the refusal discards its marks, every accepted
writer statement leaves at least one mark at the writer's epoch, and the guarded/unguarded table
split. Only the NUMBER of marks a multi-row statement leaves differs (one per statement on 2.3,
one per row on 2.7). The guard DDL itself stays the 2.3.5-safe shape on every band, because one
hive's replicas may run different Dolt versions over the same committed triggers.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import os
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from harness import composed_fence as cf
from harness import write_guard as wg

__all__ = [
    "DEFAULT_RANGES",
    "DOLT_PROFILES",
    "RANGE_ENV",
    "COMPOSED_TRIGGER_COUNT",
    "CONDITION",
    "AssumptionBroken",
    "CanaryRange",
    "CanaryRangeError",
    "DoltProfile",
    "DoltRepo",
    "GuardShape",
    "SHAPE_DIGEST",
    "ToolchainPinMismatch",
    "band_interval",
    "check_guard_marks",
    "contrary_profile",
    "dolt_profile",
    "expect",
    "expected_marks",
    "installed_dolt_profile",
    "guard_shape_violations",
    "guard_shapes",
    "canary_ranges",
    "installed_versions",
    "pinned_versions",
    "profile_problems",
    "pin_mismatch",
    "proof_line",
    "range_violations",
    "version_in_range",
]

REPO_ROOT = Path(__file__).resolve().parents[2]
CONDITION = "ADR condition 9 (bh-sieai R5, bh-jbb6r E6)"

#: Default ranges of the Dolt and bd versions the canary has been proved on. Each is overridable
#: by the environment variable below; widen a range ONLY after ``just fence-canary`` is green on
#: the newly installed binaries. A range is one PEP 440 specifier set, or several joined by
#: ``||`` (a version passes when it satisfies any one of them, bh-e11pm).
#:
#: Dolt (bh-e11pm): exactly the two versions anybody ran the canary on, ``2.7.7`` (the pin) and
#: ``2.3.5`` (best effort), as arbitrary-equality (``===``) clauses. Those two strings, and no
#: other, pass: not ``2.3.6`` or ``2.7.8`` (unrun patches), not ``2.3.5+local`` or ``2.3.5.0``
#: (which ``==2.3.5`` would admit) and not ``v2.7.7`` (refused by :func:`version_in_range`).
#: This matches :data:`DOLT_PROFILES`, which also selects by exact measured version only. bd keeps
#: a band plus the one 1.4 release proved (bh-2jtgy2, bh-evydg6): a bd bump inside it needs no
#: edit (bd versions have no per-version profile).
DEFAULT_RANGES: dict[str, str] = {
    "dolt": "===2.3.5 || ===2.7.7",
    "bd": ">=1.3.0,<1.4 || ===1.4.0 || ===1.4.2",
}
RANGE_ENV: dict[str, str] = {
    "dolt": "BH_FENCE_CANARY_DOLT_RANGE",
    "bd": "BH_FENCE_CANARY_BD_RANGE",
}


class CanaryRangeError(ValueError):
    """A configured canary version range is malformed (refused, never ignored or clamped)."""


@dataclass(frozen=True)
class CanaryRange:
    """A union of PEP 440 specifier sets: a version is inside when any one alternative contains
    it. Written ``A || B`` (bh-rvznw's union, bh-e11pm); a single set is a one-alternative union.
    """

    alternatives: tuple[SpecifierSet, ...]

    @classmethod
    def parse(cls, raw: str) -> CanaryRange:
        """Parse ``A || B ...``; an empty range or an empty alternative is
        :class:`~packaging.specifiers.InvalidSpecifier`, never dropped."""
        parts = raw.split("||")
        alternatives = []
        for part in parts:
            if not part.strip():
                raise InvalidSpecifier("empty range" if len(parts) == 1 else "empty alternative")
            alternatives.append(SpecifierSet(part.strip()))
        return cls(tuple(alternatives))

    def contains(self, version: Version | str, prereleases: bool = True) -> bool:
        return any(spec.contains(version, prereleases=prereleases) for spec in self.alternatives)

    def __str__(self) -> str:
        return " || ".join(str(spec) for spec in self.alternatives)


def canary_ranges(env: Mapping[str, str] | None = None) -> dict[str, CanaryRange]:
    """The configured ``{tool: CanaryRange}``: the environment value, else :data:`DEFAULT_RANGES`.

    A set-but-malformed or empty value (or an empty ``||`` alternative) raises
    :class:`CanaryRangeError`; it is never replaced by the default or widened."""
    source = os.environ if env is None else env
    out: dict[str, CanaryRange] = {}
    for tool, default in DEFAULT_RANGES.items():
        name = RANGE_ENV[tool]
        raw = source.get(name, default)
        try:
            out[tool] = CanaryRange.parse(raw)
        except InvalidSpecifier as exc:
            raise CanaryRangeError(
                f"{name}={raw!r} is not a valid PEP 440 version range ({exc}); "
                f"default is {default!r}"
            ) from exc
    return out


def version_in_range(version: str | None, spec: SpecifierSet | CanaryRange) -> bool:
    """Whether ``version`` satisfies ``spec``. A missing or unparsable version does not, and
    neither does a non-canonical spelling (``v2.7.7``, ``02.7.7``, ``2.7.7-rc1`` for ``2.7.7rc1``):
    the version is judged as printed, not as PEP 440 would normalize it (bh-e11pm)."""
    if version is None:
        return False
    try:
        parsed = Version(version)
    except InvalidVersion:
        return False
    return str(parsed) == version and spec.contains(parsed, prereleases=True)


def range_violations(
    versions: Mapping[str, str | None], ranges: Mapping[str, CanaryRange]
) -> list[str]:
    """One message per tool whose version is outside its range."""
    return [
        f"{tool} {versions.get(tool)!r} is outside {str(spec)!r} ({RANGE_ENV[tool]})"
        for tool, spec in ranges.items()
        if not version_in_range(versions.get(tool), spec)
    ]


class ToolchainPinMismatch(UserWarning):
    """The ``dolt`` a run used is not the toolchain pin: its results are evidence for that
    version, not for the pin (bh-e11pm). A warning, not a failure: a host whose installed
    toolchain predates the pin still runs the best-effort version until the operator moves it."""


def pin_mismatch(installed: Mapping[str, str | None], root: Path = REPO_ROOT) -> str | None:
    """A message when the installed ``dolt`` is not the Dolt pinned in ``flake.nix``, else
    ``None``. The canary prints it and warns with :class:`ToolchainPinMismatch`."""
    pin = pinned_versions(root)["flake.nix"]["dolt"]
    seen = installed.get("dolt")
    if seen == pin:
        return None
    return (
        f"the dolt this run used ({seen}) is not the toolchain pin ({pin}): these results are "
        f"evidence for dolt {seen}, not for {pin}. Run the gate on the pinned binary before "
        "citing it for the pin (docs/DOLT.md#supported-dolt-version)."
    )


def proof_line(versions: Mapping[str, str | None], ranges: Mapping[str, CanaryRange]) -> str:
    """``bd 1.4.2 (in <1.4,>=1.3.0 || ===1.4.0 || ===1.4.2), dolt 2.7.7 (in ...)``: the exact
    versions proved."""
    return ", ".join(f"{tool} {versions.get(tool)} (in {ranges[tool]})" for tool in sorted(ranges))


# --------------------------------------------------------------------------------------------
# Per-version engine profiles (bh-rvznw)


@dataclass(frozen=True)
class DoltProfile:
    """What one family of Dolt versions does, for each behaviour that differs by version.

    ``True`` on a ``*_bug`` field means the bug is present. Every field was measured on each
    version in ``measured`` (``docs/spikes/bh-rvznw-write-guard-dolt-2.7.md``), and **only those
    exact version strings select the profile** (``bh-i9pfdm``, fail-closed): a patch release
    nobody ran, a ``+local`` or ``.postN`` build, or any other spelling is refused, even inside
    ``band``. ``band`` is the version family the profile is for: every measured version must lie
    in it, and no two profiles' bands may overlap (:func:`profile_problems`). To accept a new
    patch release, add its exact version string to ``measured`` of the profile it should match
    and run ``just fence-canary`` on that binary: green keeps the entry; a red check names the
    behaviour that differs, which means the version needs its own profile instead.
    """

    band: str
    measured: tuple[str, ...]
    #: bh-sieai R5.2: statements after a ``CALL`` in a trigger body are skipped.
    after_call_skipped: bool
    #: R5.3: DML in a trigger-CALLed procedure is dropped inside an explicit transaction.
    proc_dml_dropped_in_txn: bool
    #: R5.4: after a ``CALL``, later rows of the statement do not run the trigger body, so the
    #: guard leaves one mark per statement; ``False`` means one mark per row.
    first_row_only: bool
    #: R5.7 (sql-server): ``dolt_commit_ancestors WHERE commit_hash = …`` on a merge head fails
    #: ``max1Row``.
    ancestors_max1row_bug: bool
    #: bh-7crof: ``DATETIME(6) - INTERVAL n SECOND`` drops the fractional seconds.
    datetime_interval_rounds_bug: bool

    @property
    def spec(self) -> SpecifierSet:
        return SpecifierSet(self.band)

    @property
    def name(self) -> str:
        return f"dolt {self.band} (measured {', '.join(self.measured)})"


#: One profile per measured family. Add a version (or a profile) only after measuring every
#: field on it (run ``just fence-canary`` on the new binary with the range widened, read each
#: failure, record it here); never by guessing between measured versions. 2.4.x is deliberately
#: absent (dolthub/dolt#12093 breaks bd's next-sequence read, ``bh-2uwj1`` §7).
DOLT_PROFILES: tuple[DoltProfile, ...] = (
    DoltProfile(
        band=">=2.3.5,<2.4",
        measured=("2.3.5",),
        after_call_skipped=True,
        proc_dml_dropped_in_txn=True,
        first_row_only=True,
        ancestors_max1row_bug=True,
        datetime_interval_rounds_bug=True,
    ),
    DoltProfile(
        band=">=2.7.7,<2.8",
        measured=("2.7.7",),
        after_call_skipped=False,
        proc_dml_dropped_in_txn=False,
        first_row_only=False,
        ancestors_max1row_bug=False,
        datetime_interval_rounds_bug=False,
    ),
)


def dolt_profile(
    version: str | None, profiles: tuple[DoltProfile, ...] | None = None
) -> DoltProfile:
    """The profile that measured exactly ``version``; :class:`AssumptionBroken` when none did (an
    unmeasured Dolt is refused, never given a neighbour's expectations, bh-i9pfdm) and when more
    than one claims it or their bands overlap (never the first match)."""
    profiles = DOLT_PROFILES if profiles is None else profiles
    problems = profile_problems(profiles)
    if problems:
        raise AssumptionBroken(
            f"{CONDITION}: the trigger-semantics profiles are inconsistent: " + "; ".join(problems)
        )
    for profile in profiles:
        if version is not None and version in profile.measured:
            return profile
    family = [p.band for p in profiles if version_in_range(version, p.spec)]
    raise AssumptionBroken(
        f"{CONDITION}: no measured trigger-semantics profile for dolt {version!r}"
        + (
            f" (it is in the {family[0]} family, but only its measured versions are accepted)"
            if family
            else ""
        )
        + " (measured: "
        + "; ".join(f"{p.band}: {', '.join(p.measured)}" for p in profiles)
        + "). Add this exact version to the `measured` of the profile it should match in"
        " DOLT_PROFILES (tests/harness/trigger_canary.py) and run `just fence-canary` on it; keep"
        " it only if green (a red check means it needs its own profile). Until then the write"
        " guard is not trusted on it."
    )


_BAND = re.compile(r"^>=(?P<lo>[0-9][0-9.]*),<(?P<hi>[0-9][0-9.]*)$")


def band_interval(band: str) -> tuple[Version, Version]:
    """``(lo, hi)`` of a ``>=lo,<hi`` band, the only form a profile band may take (so overlap is
    decidable); :class:`ValueError` for any other."""
    match = _BAND.match(band.replace(" ", ""))
    if not match:
        raise ValueError(f"profile band {band!r} is not of the form '>=X,<Y'")
    lo, hi = Version(match["lo"]), Version(match["hi"])
    if not lo < hi:
        raise ValueError(f"profile band {band!r} is empty")
    return lo, hi


def profile_problems(profiles: tuple[DoltProfile, ...]) -> list[str]:
    """Every inconsistency in ``profiles``: a band not of the ``>=X,<Y`` form, a measured version
    outside its own band or claimed by two profiles, and any two bands that overlap."""
    problems: list[str] = []
    intervals: list[tuple[DoltProfile, tuple[Version, Version]]] = []
    claimed: dict[str, str] = {}
    for profile in profiles:
        try:
            intervals.append((profile, band_interval(profile.band)))
        except ValueError as exc:
            problems.append(str(exc))
        if not profile.measured:
            problems.append(f"profile {profile.band} has no measured version")
        for version in profile.measured:
            if not version_in_range(version, profile.spec):
                problems.append(f"measured {version} is outside its own band {profile.band}")
            if version in claimed:
                problems.append(
                    f"{version} is measured by both {claimed[version]} and {profile.band}"
                )
            claimed.setdefault(version, profile.band)
    for i, (a, (alo, ahi)) in enumerate(intervals):
        for b, (blo, bhi) in intervals[i + 1 :]:
            if alo < bhi and blo < ahi:
                problems.append(f"bands {a.band} and {b.band} overlap")
    return problems


def contrary_profile(profile: DoltProfile) -> DoltProfile:
    """``profile`` with every behaviour flipped: the expectations of an engine that differs from
    it everywhere. The wrong-profile cross-check hands it to every engine check, which must then
    fail: that shows each check discriminates on at least one of its per-version assertions, not
    that every single assertion does (all fields flip at once, bh-i9pfdm)."""
    flipped = {name: not value for name, value in vars(profile).items() if isinstance(value, bool)}
    return dataclasses.replace(profile, band=f"contrary of {profile.band}", **flipped)


@functools.cache
def installed_dolt_profile() -> DoltProfile:
    """The profile of the ``dolt`` on ``PATH`` (probed once per process)."""
    return dolt_profile(installed_versions()["dolt"])


def expected_marks(profile: DoltProfile, rows: int) -> int:
    """Marks one accepted guarded statement firing on ``rows`` rows leaves on ``profile``."""
    if rows <= 0:
        return 0
    return 1 if profile.first_row_only else rows


#: bh-sieai's 42 guard triggers (14 tables x 3 events) + bh-vje85's two monotonic fence triggers:
#: the composed prototype's script, which guards the v66 table set only. Literal on purpose: it
#: pins the product's v66 count (``fence_schema.TRIGGER_COUNT``), so a change to that table set
#: must be a deliberate edit here too. The product's count on a given store is schema-aware
#: (``fence_schema.trigger_count``: 56 on bd 1.4's v74, ``tests/test_fence_v74_int.py``).
COMPOSED_TRIGGER_COUNT = 44

ISSUE_INSERT = (
    "insert into issues (id, title, description, design, acceptance_criteria, notes) "
    "values ('{id}', '{id}', '', '', '', '')"
)
ISSUES_DDL = (
    "create table issues (id varchar(32) primary key, title text, description text, "
    "design text, acceptance_criteria text, notes text);"
)


class AssumptionBroken(AssertionError):
    """A Dolt/bd trigger behaviour the write guard is built on no longer holds."""


def expect(ok: bool, assumption: str, detail: str = "") -> None:
    """Fail with a message naming condition 9 and ``assumption`` unless ``ok``."""
    if ok:
        return
    raise AssumptionBroken(
        f"{CONDITION} assumption broken: {assumption}"
        + (f" -- {detail}" if detail else "")
        + ". The write guard's shape (tests/harness/write_guard.py) depends on it: re-evaluate"
        " the guard against docs/spikes/bh-sieai-write-guard-and-nonprimary-writes.md before"
        " moving the Dolt/bd pin."
    )


# --------------------------------------------------------------------------------------------
# Pins


def pinned_versions(root: Path = REPO_ROOT) -> dict[str, dict[str, str | None]]:
    """The Dolt and bd versions each pin source names: ``{source: {"dolt": v, "bd": v}}``.

    ``flake.nix`` is the source of truth (the Dolt release archive URL and the per-channel bd
    map: its ``bd`` is the latest toolchain's, ``flake.nix (stable)`` the stable one's);
    ``docker/toolchain-metadata.json`` is generated from it and committed like a lockfile."""
    flake = (root / "flake.nix").read_text()

    def from_url(project: str) -> str | None:
        found = set(re.findall(rf"{project}/releases/download/v([0-9][^/\"]*)/", flake))
        return found.pop() if len(found) == 1 else None

    def channel_bd(channel: str) -> str | None:
        """The bd a channel's toolchain ships (flake.nix `beadsChannel`, bh-evydg6)."""
        block = re.search(r"beadsChannel = \{(.*?)\};", flake, re.DOTALL)
        found = re.search(rf'{channel} = "([0-9][^"]*)";', block.group(1)) if block else None
        return found.group(1) if found else None

    metadata = json.loads((root / "docker" / "toolchain-metadata.json").read_text())
    by_name = {row["name"]: row["version"] for row in metadata}
    dolt = from_url("dolthub/dolt")
    return {
        "flake.nix": {"dolt": dolt, "bd": channel_bd("latest")},
        # the stable toolchain's bd is a second pin the canary range must also cover
        "flake.nix (stable)": {"dolt": dolt, "bd": channel_bd("stable")},
        "docker/toolchain-metadata.json": {"dolt": by_name.get("dolt"), "bd": by_name.get("bd")},
    }


def installed_versions() -> dict[str, str | None]:
    """The ``dolt`` / ``bd`` on ``PATH`` (what the canary actually measures)."""

    def probe(argv: list[str], pattern: str) -> str | None:
        try:
            out = subprocess.run(argv, capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        match = re.search(pattern, out)
        return match.group(1) if match else None

    return {
        "dolt": probe(["dolt", "version"], r"dolt version (\S+)"),
        "bd": probe(["bd", "version"], r"bd version (\S+)"),
    }


# --------------------------------------------------------------------------------------------
# Static guard shape


_TRIGGER = re.compile(r"create trigger (\w+) .*?\nend//", re.DOTALL | re.IGNORECASE)


def guard_shape_violations(ddl: str) -> list[str]:
    """Static check of a guard script: in every ``bh_guard_*`` trigger the mark is inserted
    inline, BEFORE the ``CALL``, the ``CALL`` is the last statement, and no ``@`` variable is
    used (each a measured Dolt 2.3.5 trigger behaviour, bh-sieai Evidence 1)."""
    problems: list[str] = []
    seen = 0
    for match in _TRIGGER.finditer(ddl):
        name, body = match.group(1), match.group(0).lower()
        if not name.startswith("bh_guard_"):
            continue
        seen += 1
        mark = body.find("insert into bh_write_mark")
        call = body.find("call bh_guard_check()")
        if mark < 0:
            problems.append(f"{name}: no inline bh_write_mark insert in the trigger body")
        if call < 0:
            problems.append(f"{name}: no CALL bh_guard_check()")
        if mark >= 0 and call >= 0 and mark > call:
            problems.append(f"{name}: mark insert comes after the CALL (Dolt skips it)")
        if call >= 0:
            tail = re.sub(r"\s+", " ", body[call + len("call bh_guard_check();") :]).strip()
            if tail != "end if; end//":
                problems.append(f"{name}: statements follow the CALL ({tail!r})")
        if "@" in body:
            problems.append(f"{name}: @user variable in a trigger body (fails open)")
    if not seen:
        problems.append("no bh_guard_* triggers in the script")
    return problems


def composed_trigger_total() -> int:
    """``create trigger`` statements in the composed fence + guard script."""
    return len(re.findall(r"^create trigger ", cf.fence_ddl("x", 1), re.MULTILINE | re.I))


# --------------------------------------------------------------------------------------------
# Dolt CLI repo


class DoltRepo:
    """A Dolt CLI repo with its own HOME / DOLT_ROOT_PATH (never the operator's)."""

    def __init__(self, root: Path, name: str = "canary"):
        self.dir = root / name
        self.home = root / f"{name}-home"
        (self.home / ".dolt").mkdir(parents=True)
        (self.home / ".dolt" / "config_global.json").write_text(
            json.dumps(
                {
                    "user.name": name,
                    "user.email": f"{name}@canary.invalid",
                    "metrics.disabled": "true",
                    "versioncheck.disabled": "true",
                }
            )
        )
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "DOLT_ROOT_PATH": str(self.home),
        }
        self.dir.mkdir()
        self.ok("init", "-b", "main")

    def run(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["dolt", *args],
            cwd=self.dir,
            env=self.env,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def ok(self, *args: str, stdin: str | None = None) -> str:
        res = self.run(*args, stdin=stdin)
        assert res.returncode == 0, f"dolt {' '.join(args)}: {res.stdout}{res.stderr}"
        return res.stdout

    def sql(self, script: str) -> subprocess.CompletedProcess:
        return self.run("sql", stdin=script)

    def rows(self, query: str) -> list[dict]:
        out = self.ok("sql", "-r", "json", "-q", query).strip()
        return json.loads(out).get("rows", []) if out else []

    def count(self, query: str) -> int:
        return int(next(iter(self.rows(query)[0].values())))


def refusal(res: subprocess.CompletedProcess) -> str | None:
    """The error text of a refused statement, or ``None`` if it was accepted."""
    return None if res.returncode == 0 else res.stdout + res.stderr


# --------------------------------------------------------------------------------------------
# Guard semantics on the Dolt engine


def writer_statements(prefix: str = "a") -> dict[str, tuple[str, int]]:
    """``{label: (sql, rows the BEFORE triggers fire on)}``: the writer statement matrix --
    autocommit and inside ``BEGIN ... COMMIT`` (bd's ``withRetryTx``), single- and multi-row
    INSERT, then a multi-row UPDATE and DELETE of rows the earlier statements wrote."""
    multi = ISSUE_INSERT.format(id="{a}") + ", ('{b}', '{b}', '', '', '', '')"

    def txn(stmt: str) -> str:
        return f"begin;\n{stmt};\ncommit;"

    p = prefix
    return {
        "autocommit single-row": (ISSUE_INSERT.format(id=f"{p}1"), 1),
        "explicit-transaction single-row": (txn(ISSUE_INSERT.format(id=f"{p}2")), 1),
        "autocommit multi-row": (multi.format(a=f"{p}3", b=f"{p}4"), 2),
        "explicit-transaction multi-row": (txn(multi.format(a=f"{p}5", b=f"{p}6")), 2),
        "explicit-transaction multi-row update": (
            txn(f"update issues set notes = 'u' where id in ('{p}3', '{p}4', '{p}5')"),
            3,
        ),
        "autocommit multi-row delete": (f"delete from issues where id in ('{p}5', '{p}6')", 2),
    }


def nonwriter_statements(prefix: str = "b") -> dict[str, str]:
    """A non-writer's guarded writes (single- and multi-row, autocommit and explicit
    transaction), each of which must be refused."""
    multi = ISSUE_INSERT.format(id=f"{prefix}2") + f", ('{prefix}3', '{prefix}3', '', '', '', '')"
    return {
        "explicit-transaction single-row": "begin;\n"
        + ISSUE_INSERT.format(id=f"{prefix}1")
        + ";\ncommit;",
        "autocommit multi-row": multi,
        "explicit-transaction multi-row update": "begin;\nupdate issues set notes = 'n';\ncommit;",
        "autocommit multi-row delete": "delete from issues",
    }


def check_guard_marks(
    repo: DoltRepo, ddl: str, epoch: int = 7, profile: DoltProfile | None = None
) -> None:
    """Install ``ddl`` (a guard script for ``issues``) and pin what the guard relies on, on the
    installed Dolt's ``profile``: every writer statement (:func:`writer_statements`) is accepted
    and leaves :func:`expected_marks` marks -- one per statement on a first-row-only band, one
    per row otherwise, never zero -- all at the writer's epoch; and every non-writer statement
    (:func:`nonwriter_statements`) is refused with the guard's SIGNAL, leaving neither its rows
    nor its marks behind. The refusal half is identical on every band."""
    profile = profile or installed_dolt_profile()
    repo.ok("sql", stdin=ISSUES_DDL)
    repo.ok("sql", stdin=ddl)
    repo.ok("sql", "-q", f"insert into bh_writer values (1, 'A', {epoch})")
    repo.ok("sql", "-q", "call dolt_commit('-Am', 'guard')")
    repo.ok(
        "sql",
        "-q",
        "create table bh_local_ident (id int primary key, frame varchar(64), role varchar(16)); "
        "insert into bh_local_ident values (1, 'A', 'replica')",
    )
    total = 0
    for label, (stmt, rows) in writer_statements().items():
        before = repo.count("select count(*) from bh_write_mark")
        res = repo.sql(stmt)
        expect(res.returncode == 0, "the writer's own guarded write is accepted", label)
        after = repo.count("select count(*) from bh_write_mark")
        want = expected_marks(profile, rows)
        expect(
            after - before == want,
            "BEFORE-trigger inline mark insert with the CALL last leaves the expected marks "
            f"({'one per statement' if profile.first_row_only else 'one per row'} on "
            f"{profile.name})",
            f"{label}: {after - before} marks, expected {want}",
        )
        total += want
    marks = repo.rows("select epoch, tbl, count(*) n from bh_write_mark group by epoch, tbl")
    expect(
        marks == [{"epoch": epoch, "tbl": "issues", "n": total}],
        "every mark carries the writer's epoch",
        repr(marks),
    )
    repo.ok("sql", "-q", "update bh_local_ident set frame = 'B'")
    for label, stmt in nonwriter_statements().items():
        rows_before = repo.rows("select id, notes from issues order by id")
        refused = refusal(repo.sql(stmt))
        expect(
            refused is not None and wg.GUARD_REFUSAL in refused,
            "the guard's SIGNAL from the CALLed procedure refuses a non-writer's write",
            f"{label}: {refused or 'write accepted'}",
        )
        expect(
            repo.count("select count(*) from bh_write_mark") == total
            and repo.rows("select id, notes from issues order by id") == rows_before,
            "a refusal rolls the statement's rows and every inline mark back with it",
            label,
        )


# --------------------------------------------------------------------------------------------
# Every statement shape against the PRODUCT guard (bh-i9pfdm, promoted from bh-rvznw's probes)


@dataclass(frozen=True)
class GuardShape:
    """One guarded statement shape: ``setup`` (run by the writer first) creates the rows ``sql``
    touches; ``fires`` is how many ``BEFORE`` guard triggers ``sql`` fires on an engine that runs
    every row's trigger body (measured on Dolt 2.7.7, ``bh-rvznw`` §2), so
    :func:`expected_marks` gives its marks on any profile. ``fires == 0`` means the statement
    matches no row: no trigger runs, so it is accepted from anyone and writes nothing."""

    label: str
    setup: tuple[str, ...]
    sql: str
    fires: int


def _issue_rows(ids: list[str]) -> str:
    return (
        ISSUE_INSERT.split(" values ")[0]
        + " values "
        + ", ".join(f"('{i}', '{i}', '', '', '', '')" for i in ids)
    )


def guard_shapes(tag: str) -> tuple[GuardShape, ...]:
    """The ``bh-rvznw`` refusal matrix's nine shapes, with ids prefixed by ``tag`` so one store
    can run them all (once per engine and transaction mode)."""
    t = tag
    cols = "issues (id, title, description, design, acceptance_criteria, notes)"
    return (
        GuardShape("insert 1 row", (), _issue_rows([f"{t}i1"]), 1),
        GuardShape("insert 3 rows", (), _issue_rows([f"{t}i2", f"{t}i3", f"{t}i4"]), 3),
        GuardShape(
            "update 3 rows",
            (_issue_rows([f"{t}u1", f"{t}u2", f"{t}u3"]),),
            f"update issues set notes = 'x' where id like '{t}u%'",
            3,
        ),
        GuardShape(
            "delete 2 rows",
            (_issue_rows([f"{t}d1", f"{t}d2"]),),
            f"delete from issues where id like '{t}d%'",
            2,
        ),
        GuardShape(
            "insert ... select 3 rows",
            (_issue_rows([f"{t}s1", f"{t}s2", f"{t}s3"]),),
            f"insert into {cols} select concat(id, 'c'), title, '', '', '', '' from issues "
            f"where id like '{t}s_'",
            3,
        ),
        GuardShape(
            "replace 2 rows (1 existing)",
            (_issue_rows([f"{t}r1"]),),
            f"replace into {cols} values ('{t}r1', 'n', '', '', '', ''), "
            f"('{t}r2', 'n', '', '', '', '')",
            2,
        ),
        GuardShape(
            # 2 BEFORE INSERT + 1 BEFORE UPDATE (the duplicate) on a per-row engine
            "insert on duplicate key update 2 rows (1 duplicate)",
            (_issue_rows([f"{t}k1"]),),
            f"insert into {cols} values ('{t}k1', 'n', '', '', '', ''), "
            f"('{t}k2', 'n', '', '', '', '') on duplicate key update notes = 'dup'",
            3,
        ),
        GuardShape("update 0 rows", (), "update issues set notes = 'x' where id = 'nope'", 0),
        GuardShape(
            "labels insert 2 rows",
            (),
            f"insert into labels values ('{t}l1', 'a'), ('{t}l2', 'b')",
            2,
        ),
    )


#: What a refused (or row-less) statement must leave unchanged besides the marks: every row of the
#: two tables the shapes write, as one comparable value.
SHAPE_DIGEST = (
    "select (select count(*) from issues) ni, (select coalesce(sum(crc32(concat(id, "
    "coalesce(title, ''), coalesce(notes, '')))), 0) from issues) ci, "
    "(select count(*) from labels) nl, "
    "(select coalesce(sum(crc32(concat(id, coalesce(v, '')))), 0) from labels) cl"
)
