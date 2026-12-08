"""Per-artifact release catalog rows (bh-crgwa7; host runtime ADR Decision 10 / D14, Rust ADR A12).

The release catalog's ``beadhive`` rows bind a version to the measured digest of its PURE wheel.
A platform wheel carries the Rust ``bh`` (which runs ``bh-host-launch``) beside the same payload,
so its own sha256 was covered by build provenance only, never by the catalog. These rows close
that gap: one row per published distribution (the pure wheel, each platform wheel and the
sdist), holding ``(version, target, kind, sha256)``, taken from the build-provenance attestation
the release run's ``attest-artifacts`` job signed.

**Storage: a namespace of ``hq_release_catalog``, not a new table.** The logical
``hq_release_artifact`` row is a ``hq_release_catalog`` row whose ``catalog`` column names the
artifact, ``beadhive-artifact-<kind>[-<target>]`` (:func:`artifact_catalog`):

======================  ===================================================================
column                  per-artifact meaning
======================  ===================================================================
``catalog``             the artifact's namespace; ``kind`` and ``target`` are read back from it
``version``             the release
``wheel_sha256``        the artifact's own sha256 (a wheel's or the sdist's)
``measured_digest``     the release's measured digest (the manifest row's; equal for every
                        artifact, since all carry the same ``beadhive/`` bytes)
``algorithm``           ``beadhive-tree-sha256-v1``, as the manifest row
``commit``              the tagged commit, equal to the manifest's and the certificate's
``bundle``              the build-provenance bundle that attests the sha256
``status``/``reason``   ``active`` or a ``revoked`` tombstone, the catalog's own rules
======================  ===================================================================

Why a namespace: every 0.44.x and 0.45.0 reader's restore floor (the SQL route's
``hq_sql_runtime`` and hq-service's ``store/floor_provision.go``) accepts a same-sequence commit
only when it appends rows to ``hq_release_catalog``; a commit creating or appending to a new table
would make every such frame refuse its runtime head. Every existing reader filters by
``catalog``, so rows in other namespaces are invisible to it, and the api route's catalog check
(``hq_service_verifier``) folds only the ``beadhive`` namespace. hq-service already serves and
imports any catalog name (``GET /release-catalog/{catalog}``, ``POST .../import/{plan,apply}``),
one active row per ``(catalog, version)``, which is exactly one row per artifact. So neither the
schema nor any route changes, and both routes read the rows with the calls they already have.

**Import** (:func:`import_release`, which ``bh hq release-catalog import`` and the auto-import
run). Everything is verified before anything is written. For each file PyPI lists for the
version, the attestation service's build-provenance bundles for its sha256 are verified with
the catalog's identity policy (the release workflow at ``refs/tags/v<version>``, repository name
and ID). The certificate's source digest must equal the manifest's commit, its workflow run
(attempt ignored) must be the run that signed the release manifest, so a rehearsal of
``release.yml`` on the same tag never counts, and the statement must name that file at that
sha256. PyPI only says which files exist; the sha256 is the attested run's. The pure wheel's must
equal the manifest row's. A file whose target this ``bh`` does not know is skipped with a warning
(staging fails closed on a missing row). A release before :data:`FIRST_ATTESTED` has no build
provenance and imports its manifest row only; a later one without it is refused.

**Writes.** On the SQL route the manifest row and every artifact row are ONE commit. On the api
route each row is one signed import, manifest first and the pure wheel's artifact row last, so
that row marks a complete set: a re-run of ``import``, and the auto-import's opt-in backfill
(``hq.release_catalog.backfill``, :func:`needs_artifacts`), fill in what an interrupted import
left out.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.version import Version

from .hq_release_catalog import (
    CATALOG,
    PROVENANCE_PREDICATE_TYPE,
    STATEMENT_TYPE,
    BundleVerifier,
    CatalogConflict,
    CatalogEntry,
    CatalogError,
    CatalogRow,
    IdentityPolicy,
    ReleaseSource,
    VerifiedAttestation,
    _text,
    check_identity,
    effective_active,
    plan_append,
    run_id,
    verified_manifest,
)
from .release_artifacts import TARGETS, expected_artifacts

__all__ = [
    "ARTIFACT_CATALOG_PREFIX",
    "FIRST_ATTESTED",
    "PUBLISHED_KINDS",
    "ArtifactEntry",
    "AttestedArtifacts",
    "ArtifactRow",
    "active_artifact",
    "artifact_catalog",
    "artifact_catalogs",
    "artifact_of",
    "artifact_row",
    "attested_artifacts",
    "check_provenance",
    "import_release",
    "needs_artifacts",
    "plan_artifact",
    "read_artifacts",
]

ARTIFACT_CATALOG_PREFIX = "beadhive-artifact-"
#: The release artifacts PyPI publishes (``release_artifacts.Artifact.kind``). The standalone
#: archives, installer, checksum list and bottles carry build provenance from the same run but
#: are not catalogued: staging installs wheels.
PUBLISHED_KINDS = ("wheel-pure", "wheel", "sdist")
#: The first release whose run signed build provenance for every artifact (``attest-artifacts``).
#: An older release imports its manifest row only; a later one without provenance is refused.
FIRST_ATTESTED = Version("0.44.0")
#: Most provenance bundles tried per artifact (a rehearsal on the same tag can add one).
_MAX_CANDIDATES = 8
_log = logging.getLogger(__name__)


def artifact_catalog(kind: str, target: str = "") -> str:
    """The namespace of one artifact: ``beadhive-artifact-wheel-x86-64-unknown-linux-gnu``.

    Lower-case letters, digits and ``-`` only, at most 64 characters: hq-service's catalog
    name rule and the column's width."""
    name = ARTIFACT_CATALOG_PREFIX + kind + (f"-{target.replace('_', '-')}" if target else "")
    if (kind, target) not in _KNOWN:
        raise CatalogError(f"{kind} {target or '(any)'} is not a catalogued release artifact")
    return name


_KNOWN = {("wheel-pure", ""), ("sdist", ""), *(("wheel", target) for target in TARGETS)}
_BY_CATALOG = {
    ARTIFACT_CATALOG_PREFIX + kind + (f"-{target.replace('_', '-')}" if target else ""): (
        kind,
        target,
    )
    for kind, target in sorted(_KNOWN)
}


def artifact_catalogs() -> tuple[str, ...]:
    """Every artifact namespace, sorted."""
    return tuple(sorted(_BY_CATALOG))


def artifact_of(catalog: str) -> tuple[str, str] | None:
    """``(kind, target)`` of an artifact namespace, ``None`` for any other catalog."""
    return _BY_CATALOG.get(catalog)


# =============================================================================================
# Rows (read side; the same on the SQL and api routes)
# =============================================================================================


@dataclass(frozen=True)
class ArtifactRow:
    catalog: str
    version: str
    kind: str
    target: str
    sha256: str
    measured_digest: str
    status: str
    commit: str
    reason: str
    recorded_at: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "kind": self.kind,
            "target": self.target,
            "sha256": self.sha256,
            "measured_digest": self.measured_digest,
            "status": self.status,
            "commit": self.commit,
            "reason": self.reason,
            "recorded_at": self.recorded_at,
            "catalog": self.catalog,
        }


def _field(row: Any, name: str) -> Any:
    return row[name] if isinstance(row, Mapping) else getattr(row, name)


def artifact_row(row: CatalogRow | Mapping[str, Any]) -> ArtifactRow | None:
    """The per-artifact view of one catalog row (a :class:`CatalogRow` from a store, or a column
    mapping from a frame's listing or hq-service), ``None`` when it is not in an artifact
    namespace."""
    try:
        catalog = _text(_field(row, "catalog"))
        known = artifact_of(catalog)
        if known is None:
            return None
        return ArtifactRow(
            catalog,
            _text(_field(row, "version")),
            known[0],
            known[1],
            _text(_field(row, "wheel_sha256")),
            _text(_field(row, "measured_digest")),
            _text(_field(row, "status")),
            _text(_field(row, "commit")),
            _text((row.get("reason") if isinstance(row, Mapping) else row.reason) or ""),
            float(_field(row, "recorded_at")),
        )
    except (KeyError, AttributeError, TypeError, ValueError):
        raise CatalogError("release catalog artifact row is malformed") from None


def read_artifacts(
    read: Callable[[str], Iterable[Any]], version: str | None = None
) -> list[ArtifactRow]:
    """Every artifact row (active rows and tombstones) of every namespace, through ``read``.

    ``read(catalog)`` returns one namespace's rows on whichever route the caller has: a store's
    ``rows(version, catalog=...)``, a frame's ``read_release_catalog_listing(head, catalog)`` (SQL
    route) or the port's ``read_release_catalog(catalog, ...)`` (api route)."""
    found = []
    for catalog in artifact_catalogs():
        for raw in read(catalog):
            row = artifact_row(raw)
            if row is None or row.catalog != catalog:
                raise CatalogError("release catalog listing is not the requested namespace")
            if version is None or row.version == version:
                found.append(row)
    return sorted(found, key=lambda r: (r.version, r.catalog, r.status, r.recorded_at))


def active_artifact(
    rows: Sequence[ArtifactRow], version: str, kind: str, target: str = ""
) -> ArtifactRow | None:
    """The one effectively active row for an artifact of ``version`` (``None`` when absent or
    revoked). Two active sha256s for one artifact refuse: the catalog never holds that."""
    catalog = artifact_catalog(kind, target)
    mine = [r for r in rows if (r.catalog, r.version) == (catalog, version)]
    revoked = {r.measured_digest for r in mine if r.status == "revoked"}
    active = [r for r in mine if r.status == "active" and r.measured_digest not in revoked]
    if len({r.sha256 for r in active}) > 1:
        raise CatalogError(f"release {version} has more than one active {kind} {target} row")
    return active[0] if active else None


# =============================================================================================
# Import (write side)
# =============================================================================================


@dataclass(frozen=True)
class ArtifactEntry:
    version: str
    kind: str
    target: str
    filename: str
    sha256: str
    measured_digest: str
    algorithm: str
    commit: str
    bundle: bytes

    @property
    def catalog(self) -> str:
        return artifact_catalog(self.kind, self.target)

    def catalog_entry(self) -> CatalogEntry:
        return CatalogEntry(
            self.version,
            self.measured_digest,
            self.algorithm,
            self.sha256,
            self.commit,
            self.bundle,
            catalog=self.catalog,
        )


@dataclass
class AttestedArtifacts:
    """The verified rows to append, in write order (the pure wheel's last), and the files that
    were skipped, each with the reason (reported in the import result and logged)."""

    entries: list[ArtifactEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def check_provenance(
    verified: VerifiedAttestation,
    *,
    version: str,
    filename: str,
    sha256: str,
    commit: str,
    run: str,
    policy: IdentityPolicy,
) -> None:
    """A verified build-provenance bundle vouches for ``filename`` at ``sha256``: the catalog's
    identity policy, the manifest's commit as the certificate's source digest, the manifest's
    workflow ``run`` (:func:`~beadhive.hq_release_catalog.run_id`), an in-toto SLSA provenance
    statement, and a subject naming exactly that file at that sha256."""
    check_identity(verified, version=version, policy=policy)
    if verified.source_digest != commit:
        raise CatalogError("build provenance certificate source digest differs from the commit")
    if not run or run_id(verified.run_invocation) != run:
        raise CatalogError("build provenance was not signed by the run that signed the manifest")
    statement = verified.statement
    if (
        statement.get("_type") != STATEMENT_TYPE
        or statement.get("predicateType") != PROVENANCE_PREDICATE_TYPE
    ):
        raise CatalogError("statement is not a build-provenance attestation")
    subjects = statement.get("subject")
    if not isinstance(subjects, list) or not any(
        isinstance(subject, Mapping)
        and subject.get("name") == filename
        and isinstance(subject.get("digest"), Mapping)
        and subject["digest"].get("sha256") == sha256
        for subject in subjects
    ):
        raise CatalogError(f"build provenance does not attest {filename} at this sha256")


def _classify(version: str, filename: str) -> tuple[str, str] | None:
    owners = [
        artifact
        for artifact in expected_artifacts(version)
        if artifact.kind in PUBLISHED_KINDS and artifact.matches(filename)
    ]
    return (owners[0].kind, owners[0].target) if len(owners) == 1 else None


def _write_order(key: tuple[str, str]) -> tuple[bool, str, str]:
    return (key[0] == "wheel-pure", *key)


def attested_artifacts(
    entry: CatalogEntry,
    *,
    source: Any,
    verifier: BundleVerifier,
    policy: IdentityPolicy,
    run: str,
    trusted_root: Path | None = None,
) -> AttestedArtifacts | None:
    """The verified per-artifact entries of the release ``entry`` (its manifest row) describes;
    ``run`` is the manifest's workflow run.

    ``None`` when the source cannot list the published files (a source without
    :class:`~beadhive.hq_release_catalog.ArtifactSource`, or an air-gapped import). No entries,
    with a warning, for a release before :data:`FIRST_ATTESTED` that carries no build
    provenance. Raises :class:`CatalogError` for anything else that does not verify, so nothing
    is written. A file whose kind or target this release of ``bh`` does not know, or two files
    for one artifact, is skipped with a warning rather than refusing the import."""
    listing = getattr(source, "published", None)
    fetch = getattr(source, "provenance", None)
    if listing is None or fetch is None:
        return None
    published = listing(entry.version)
    if published is None:
        return None
    result = AttestedArtifacts()
    candidates = {
        name: list(fetch(entry.version, sha))[:_MAX_CANDIDATES]
        for name, sha in sorted(published.items())
    }
    if not any(candidates.values()):
        if Version(entry.version) < FIRST_ATTESTED:
            result.warnings.append(
                f"{entry.version} predates build provenance ({FIRST_ATTESTED}): manifest row only"
            )
            return _logged(result)
        raise CatalogError(
            f"release {entry.version} carries no build provenance; every release from "
            f"{FIRST_ATTESTED} must"
        )
    owners: dict[tuple[str, str], list[str]] = {}
    for name in sorted(published):
        key = _classify(entry.version, name)
        if key is None:
            result.warnings.append(f"skipped {name}: not an artifact kind or target this bh knows")
            continue
        owners.setdefault(key, []).append(name)
    for key, names in sorted(owners.items()):
        if len(names) > 1:
            result.warnings.append(f"skipped {', '.join(names)}: more than one file for {key}")
            del owners[key]
    pure = owners.get(("wheel-pure", ""))
    if pure and published[pure[0]] != entry.wheel_sha256:
        raise CatalogError("PyPI's pure wheel is not the wheel the release manifest attests")
    outcomes: dict[bytes, VerifiedAttestation | CatalogError] = {}
    for (kind, target), (name,) in sorted(owners.items(), key=lambda item: _write_order(item[0])):
        sha = published[name]
        if not candidates[name]:
            raise CatalogError(f"{name} carries no build provenance from the release run")
        chosen, problem = None, ""
        for bundle in candidates[name]:
            if bundle not in outcomes:
                try:
                    outcomes[bundle] = verifier.verify(
                        bundle,
                        identity=policy.san(entry.version),
                        issuer=policy.issuer,
                        trusted_root=trusted_root,
                    )
                except CatalogError as exc:
                    outcomes[bundle] = exc
            outcome = outcomes[bundle]
            try:
                if isinstance(outcome, CatalogError):
                    raise outcome
                check_provenance(
                    outcome,
                    version=entry.version,
                    filename=name,
                    sha256=sha,
                    commit=entry.commit,
                    run=run,
                    policy=policy,
                )
            except CatalogError as exc:
                problem = str(exc)
                continue
            chosen = bundle
            break
        if chosen is None:
            raise CatalogError(f"no build provenance for {name} verifies: {problem}")
        result.entries.append(
            ArtifactEntry(
                entry.version,
                kind,
                target,
                name,
                sha,
                entry.measured_digest,
                entry.algorithm,
                entry.commit,
                chosen,
            )
        )
    return _logged(result)


def _logged(result: AttestedArtifacts) -> AttestedArtifacts:
    for warning in result.warnings:
        _log.warning("release catalog artifacts: %s", warning)
    return result


def plan_artifact(rows: Sequence[CatalogRow], entry: CatalogEntry) -> str:
    """:func:`plan_append`, which for an artifact namespace also refuses a second sha256: every
    row of a release shares its measured digest, so the digest alone cannot tell two builds of
    one artifact apart. The manifest namespace keeps :func:`plan_append`'s rule unchanged."""
    if artifact_of(entry.catalog) is not None:
        active = effective_active(rows, entry.catalog, entry.version)
        for row in rows:
            if (
                (row.catalog, row.version) == (entry.catalog, entry.version)
                and row.status == "active"
                and row.measured_digest in active
                and row.wheel_sha256 != entry.wheel_sha256
            ):
                raise CatalogConflict(
                    f"{entry.catalog} {entry.version} already holds another sha256; revoke it first"
                )
    return plan_append(rows, entry)


def needs_artifacts(store: Any, versions: Iterable[str]) -> list[str]:
    """The catalogued ``versions`` from :data:`FIRST_ATTESTED` on that lack their artifact rows,
    oldest first. The pure wheel's row is written last, so its absence means an import never
    finished (or predates bh-crgwa7); the auto-import's opt-in backfill re-imports such a
    version. A version whose manifest row is revoked (or absent) is never listed: its import
    would be refused anyway. ``[]`` for a store without artifact support."""
    if getattr(store, "add_many", None) is None:
        return []
    wanted = set()
    for text in versions:
        try:
            version = Version(text)
        except ValueError:
            continue
        if version >= FIRST_ATTESTED and str(version) == text:
            wanted.add(version)
    if not wanted:
        return []
    manifest = store.rows()
    live = {str(v) for v in wanted if effective_active(manifest, CATALOG, str(v))}
    if not live:
        return []
    done = {
        row.version
        for row in store.rows(None, catalog=artifact_catalog("wheel-pure"))
        if row.status == "active"
    }
    return [str(v) for v in sorted(wanted) if str(v) in live and str(v) not in done]


def import_release(
    version: str,
    *,
    source: ReleaseSource,
    verifier: BundleVerifier,
    store: Any,
    policy: IdentityPolicy | None = None,
    trusted_root: Path | None = None,
) -> dict[str, Any]:
    """:func:`beadhive.hq_release_catalog.import_release` plus the release's per-artifact rows.

    Everything is verified before anything is written: the manifest row, then (with a source that
    lists the published files) every artifact's build provenance, and every row is planned
    against the catalog. Then the manifest row and the artifact rows are appended through the
    store's ``add_many``: one commit on the SQL route; on the api route one signed import each,
    manifest first. ``artifacts`` in the result is absent when the source cannot list the
    published files; ``artifact_warnings`` lists skipped files and dropped bundles. Re-running is
    idempotent and fills in artifact rows an earlier import did not write."""
    policy = policy or IdentityPolicy()
    clear = getattr(source, "clear_cache", None)
    if clear is not None:
        clear()
    entry, verified = verified_manifest(
        version, source=source, verifier=verifier, policy=policy, trusted_root=trusted_root
    )
    attested = attested_artifacts(
        entry,
        source=source,
        verifier=verifier,
        policy=policy,
        run=run_id(verified.run_invocation),
        trusted_root=trusted_root,
    )
    result: dict[str, Any] = {
        "version": entry.version,
        "measured_digest": entry.measured_digest,
        "commit": entry.commit,
    }
    if attested is None or not attested.entries:
        result["result"] = store.add(entry)
        if attested is not None:
            result["artifacts"] = []
            result["artifact_warnings"] = attested.warnings
        return result
    add_many = getattr(store, "add_many", None)
    if add_many is None:
        raise CatalogError("this release catalog store cannot append artifact rows")
    batch = [entry, *(artifact.catalog_entry() for artifact in attested.entries)]
    outcomes = add_many(batch, plan=plan_artifact)
    warnings = list(attested.warnings)
    for artifact, outcome in zip(attested.entries, outcomes[1:], strict=True):
        if outcome == "inserted-without-bundle":
            warnings.append(
                f"{artifact.filename}: provenance bundle above hq-service's limit, stored "
                "without it (re-verify from GitHub's attestation service)"
            )
    _logged(AttestedArtifacts(warnings=warnings[len(attested.warnings) :]))
    result["result"] = outcomes[0]
    result["artifacts"] = [
        {
            "kind": artifact.kind,
            "target": artifact.target,
            "filename": artifact.filename,
            "sha256": artifact.sha256,
            "catalog": artifact.catalog,
            "result": outcome,
        }
        for artifact, outcome in zip(attested.entries, outcomes[1:], strict=True)
    ]
    result["artifact_warnings"] = warnings
    return result
