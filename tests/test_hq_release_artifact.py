"""Per-artifact release catalog rows (bh-crgwa7): import from the build provenance, store, read.

No network, no Sigstore, no Dolt server and no clock: the Sigstore boundary is the fake
verifier of ``test_hq_release_catalog``, the SQL route runs the real
:class:`~beadhive.hq_release_catalog.ReleaseCatalogStore` over an in-memory statement fake, and
the api route runs the real :class:`~beadhive.hq_release_catalog_api.ApiReleaseCatalogStore`
against the in-process fake of hq-service. Release data is fixture bytes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import replace

import httpx
import pytest
import typer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tests.harness.fake_hq_service import FakeHqService
from typer.testing import CliRunner

import test_hq_release_catalog as base
from beadhive import hq_control_plane, hq_release_artifact
from beadhive.hq_release_artifact import (
    ArtifactRow,
    active_artifact,
    artifact_catalog,
    artifact_catalogs,
    artifact_of,
    import_release,
    plan_artifact,
    read_artifacts,
)
from beadhive.hq_release_catalog import (
    CATALOG,
    PROVENANCE_PREDICATE_TYPE,
    CatalogConflict,
    CatalogEntry,
    CatalogError,
    CatalogRateLimited,
    CatalogRow,
    ComposedSource,
    FileSource,
    HttpSource,
    ReleaseCatalogStore,
    effective_active,
    measure_wheel,
    plan_append,
)
from beadhive.hq_service_adapter import HqServiceAdapter

COMMIT, POLICY, NOW = base.COMMIT, base.POLICY, base.NOW
VERSION = "0.45.0"  # a release from FIRST_ATTESTED on, as on PyPI today
WHEEL = base._wheel(VERSION)
#: The workflow run that signed 0.45.0's manifest and its provenance (real certificates, OID .21).
RUN = "https://github.com/beadhive/beadhive/actions/runs/47750954557"
PURE = f"beadhive-{VERSION}-py3-none-any.whl"
#: The five files 0.45.0 published to PyPI, as fixture bytes.
FILES = {
    PURE: WHEEL,
    f"beadhive-{VERSION}-py3-none-macosx_11_0_arm64.whl": b"mac platform wheel",
    f"beadhive-{VERSION}-py3-none-manylinux_2_34_x86_64.whl": b"x86_64 platform wheel",
    f"beadhive-{VERSION}-py3-none-manylinux_2_34_aarch64.whl": b"aarch64 platform wheel",
    f"beadhive-{VERSION}.tar.gz": b"sdist",
}
SHAS = {name: hashlib.sha256(data).hexdigest() for name, data in FILES.items()}
EXPECTED = {
    ("wheel-pure", ""): PURE,
    ("wheel", "aarch64-apple-darwin"): f"beadhive-{VERSION}-py3-none-macosx_11_0_arm64.whl",
    ("wheel", "x86_64-unknown-linux-gnu"): (
        f"beadhive-{VERSION}-py3-none-manylinux_2_34_x86_64.whl"
    ),
    ("wheel", "aarch64-unknown-linux-gnu"): (
        f"beadhive-{VERSION}-py3-none-manylinux_2_34_aarch64.whl"
    ),
    ("sdist", ""): f"beadhive-{VERSION}.tar.gz",
}
#: Release assets the provenance also covers but PyPI does not publish.
ASSETS = {"beadhive-installer.sh": "e" * 64, "sha256.sum": "f" * 64}


def _provenance(subjects=None, **statement):
    """A build-provenance statement over every artifact of the run, as attest-artifacts signs."""
    subjects = subjects if subjects is not None else {**SHAS, **ASSETS}
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": n, "digest": {"sha256": s}} for n, s in sorted(subjects.items())],
        "predicateType": PROVENANCE_PREDICATE_TYPE,
        "predicate": {"buildDefinition": {"buildType": "https://actions.github.io/buildtypes"}},
        **statement,
    }


class Verifier(base.FakeVerifier):
    """The Sigstore boundary: the manifest bundle verifies as the manifest statement, and each
    provenance bundle as the attestation the test registered for it."""

    def __init__(self, attestations=None):
        super().__init__()
        self.attestations = attestations or {}

    def verify(self, bundle, *, identity, issuer, trusted_root):
        self.calls.append({"bundle": bundle, "identity": identity, "trusted_root": trusted_root})
        if bundle in self.attestations:
            outcome = self.attestations[bundle]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return _manifest()


def _manifest(**fields):
    fields.setdefault("run_invocation", RUN + "/attempts/1")
    return base._verified(WHEEL, VERSION, **fields)


def _attested(statement=None, **fields):
    return _manifest(statement=statement or _provenance(), **fields)


class Source:
    """A release as the attestation service and PyPI hold it: the manifest bundle, the files
    PyPI lists, and the provenance bundles recorded per sha256."""

    def __init__(self, published=None, provenance=None):
        self.published_files = dict(SHAS if published is None else published)
        self.records = provenance if provenance is not None else {}
        self.asked: list[str] = []

    def bundle(self, version, wheel_sha256):
        return b"manifest-bundle"

    def wheel(self, version):
        return WHEEL

    def published(self, version):
        return self.published_files

    def provenance(self, version, sha256):
        self.asked.append(sha256)
        return list(self.records.get(sha256, []))


def _one_run(bundle=b"run-bundle"):
    """Every published sha256 points at the one multi-subject provenance bundle of the run."""
    return {sha: [bundle] for sha in SHAS.values()}


class Store(base.MemoryStore):
    """``MemoryStore`` with the namespace-aware surface both real stores have."""

    def rows(self, version=None, *, catalog=CATALOG):
        return [r for r in self.table if r.catalog == catalog and version in (None, r.version)]

    def add_many(self, entries, *, plan=plan_append):
        outcomes = []
        for entry in entries:
            outcomes.append("inserted" if plan(self.table, entry) == "insert" else "unchanged")
        for entry, outcome in zip(entries, outcomes, strict=True):
            if outcome == "inserted":
                self.table.append(_catalog_row(entry))
        self.commits += "inserted" in outcomes
        return outcomes


def _catalog_row(entry, status="active"):
    return CatalogRow(
        entry.catalog,
        entry.version,
        entry.measured_digest,
        status,
        entry.algorithm,
        entry.wheel_sha256,
        entry.commit,
        entry.bundle,
        "",
        NOW,
    )


def _import(source, verifier=None, store=None):
    store = store if store is not None else Store()
    verifier = verifier or Verifier({b"run-bundle": _attested()})
    return import_release(VERSION, source=source, verifier=verifier, store=store), store


# ---- the namespaces ----------------------------------------------------------------------------


def test_every_artifact_namespace_is_an_hq_service_catalog_name_and_reads_back():
    rule = re.compile(r"[a-z][a-z0-9-]{0,127}")  # hq-service api/reads.go frameRe
    assert len(artifact_catalogs()) == 5
    for name in artifact_catalogs():
        assert rule.fullmatch(name) and len(name) <= 64  # the catalog column's width
        kind, target = artifact_of(name)
        assert artifact_catalog(kind, target) == name
    assert artifact_of(CATALOG) is None  # the manifest namespace is never an artifact
    assert artifact_catalog("wheel", "aarch64-apple-darwin") == (
        "beadhive-artifact-wheel-aarch64-apple-darwin"
    )
    with pytest.raises(CatalogError, match="not a catalogued"):
        artifact_catalog("shim-archive", "aarch64-apple-darwin")


# ---- import ----------------------------------------------------------------------------------


def test_import_appends_one_row_per_published_artifact_from_the_attested_run():
    result, store = _import(Source(provenance=_one_run()))
    assert result["result"] == "inserted"
    assert {(a["kind"], a["target"]): a["filename"] for a in result["artifacts"]} == EXPECTED
    assert {a["result"] for a in result["artifacts"]} == {"inserted"}
    assert store.commits == 1  # the manifest row and every artifact row land together
    assert result["artifact_warnings"] == []
    rows = read_artifacts(lambda name: store.rows(VERSION, catalog=name), VERSION)
    assert len(rows) == 5
    digest = measure_wheel(WHEEL).digest
    for row in rows:
        assert row.sha256 == SHAS[EXPECTED[row.kind, row.target]]  # the attested sha256
        assert (row.version, row.measured_digest, row.commit) == (VERSION, digest, COMMIT)
        assert row.status == "active"
    # The release's own row is untouched and still the only one a pure-wheel reader sees.
    assert [r.wheel_sha256 for r in store.rows()] == [SHAS[PURE]]
    assert effective_active(store.table, CATALOG, VERSION) == {digest}
    mac = active_artifact(rows, VERSION, "wheel", "aarch64-apple-darwin")
    assert mac is not None and mac.sha256 == hashlib.sha256(b"mac platform wheel").hexdigest()


def test_the_provenance_is_verified_with_the_tag_identity_and_stored_per_row():
    verifier = Verifier({b"run-bundle": _attested()})
    _, store = _import(Source(provenance=_one_run()), verifier)
    assert {call["identity"] for call in verifier.calls} == {POLICY.san(VERSION)}
    # One multi-subject bundle covers the run: verified once, stored on every artifact row.
    assert [c["bundle"] for c in verifier.calls].count(b"run-bundle") == 1
    assert {r.bundle for r in store.table if r.catalog != CATALOG} == {b"run-bundle"}


def test_a_reimport_is_idempotent_and_fills_in_rows_an_earlier_import_lacked():
    store = Store()
    store.add(CatalogEntry(VERSION, measure_wheel(WHEEL).digest, "beadhive-tree-sha256-v1",
                                SHAS[PURE], COMMIT, b"manifest-bundle"))  # fmt: skip
    again, _ = _import(Source(provenance=_one_run()), store=store)
    assert again["result"] == "unchanged"
    assert {a["result"] for a in again["artifacts"]} == {"inserted"}
    third, _ = _import(Source(provenance=_one_run()), store=store)
    assert {a["result"] for a in third["artifacts"]} == {"unchanged"}
    assert len(store.table) == 6


def test_a_source_that_cannot_list_published_files_imports_the_manifest_row_only(tmp_path):
    store = base.MemoryStore()  # an older store without add_many is never asked for it
    (tmp_path / "b").write_bytes(b"{}")
    (tmp_path / "w").write_bytes(WHEEL)
    result = import_release(
        VERSION,
        source=FileSource(tmp_path / "b", tmp_path / "w"),
        verifier=base.FakeVerifier(_manifest()),
        store=store,
    )
    assert "artifacts" not in result and len(store.table) == 1

    class Remote(Source):
        def bundle(self, version, wheel_sha256):
            raise AssertionError("an air-gapped import never asks the remote")

    bundle, wheel = tmp_path / "bundle.json", tmp_path / "w.whl"
    bundle.write_bytes(b"{}")
    wheel.write_bytes(WHEEL)
    gapped = ComposedSource(lambda: Remote(provenance=_one_run()), bundle, wheel)
    assert gapped.published(VERSION) is None and gapped.provenance(VERSION, "a" * 64) == []
    result, store = _import(gapped)
    assert "artifacts" not in result and len(store.table) == 1


def test_a_rehearsal_run_on_the_release_tag_is_not_the_release_run():
    """``workflow_dispatch`` with ``rehearsal`` on the ``v*`` tag signs provenance with the same
    SAN, ref and source digest; only its run differs, and only the manifest's run counts."""
    rehearsal = _attested(
        run_invocation="https://github.com/beadhive/beadhive/actions/runs/1/attempts/1"
    )
    records = {sha: [b"rehearsal", b"run-bundle"] for sha in SHAS.values()}
    verifier = Verifier({b"rehearsal": rehearsal, b"run-bundle": _attested()})
    result, store = _import(Source(provenance=records), verifier)
    assert len(result["artifacts"]) == 5
    assert {r.bundle for r in store.table if r.catalog != CATALOG} == {b"run-bundle"}
    only = {sha: [b"rehearsal"] for sha in SHAS.values()}
    _refused(Source(provenance=only), Verifier({b"rehearsal": rehearsal}), "not signed by the run")
    # A re-run attempt of the release run is the same run.
    retried = _attested(run_invocation=RUN + "/attempts/3")
    result, _ = _import(Source(provenance=_one_run()), Verifier({b"run-bundle": retried}))
    assert len(result["artifacts"]) == 5
    # A manifest certificate without a run invocation cannot bind any provenance.
    unbound = Verifier({b"run-bundle": _attested()})
    unbound.verify = lambda bundle, **kw: (
        _attested() if bundle == b"run-bundle" else _manifest(run_invocation="")
    )
    _refused(Source(provenance=_one_run()), unbound, "not signed by the run")


def test_a_rehearsal_bundle_on_a_branch_is_skipped_for_the_tag_runs():
    rehearsal = _attested(ref="refs/heads/release-rehearsal/x", san="https://x")
    records = {sha: [b"rehearsal", b"run-bundle"] for sha in SHAS.values()}
    verifier = Verifier({b"rehearsal": rehearsal, b"run-bundle": _attested()})
    result, store = _import(Source(provenance=records), verifier)
    assert len(result["artifacts"]) == 5
    assert {r.bundle for r in store.table if r.catalog != CATALOG} == {b"run-bundle"}


def _refused(source, verifier, match):
    store = Store()
    with pytest.raises(CatalogError, match=match):
        import_release(VERSION, source=source, verifier=verifier, store=store)
    assert store.table == []  # nothing written, not even the manifest row


@pytest.mark.parametrize(
    ("attestation", "match"),
    [
        (_attested(source_digest="d" * 40), "source digest differs"),
        (_attested(ref="refs/heads/main"), "refs/tags"),
        (_attested(repository_id="1"), "repository ID"),
        (_attested(statement=_provenance(predicateType="https://other/v1")), "build-provenance"),
        (
            _attested(statement=_provenance({**SHAS, PURE: "0" * 64})),
            f"does not attest {re.escape(PURE)}",
        ),
        (CatalogError("bundle verification failed (VerificationError)"), "verification failed"),
    ],
)
def test_a_provenance_that_does_not_verify_refuses_the_whole_import(attestation, match):
    _refused(Source(provenance=_one_run()), Verifier({b"run-bundle": attestation}), match)


def test_files_this_bh_does_not_know_are_skipped_with_a_warning():
    """A future release that adds a target must not stop an older importer: the unknown file is
    skipped and reported, and staging fails closed on its missing row."""
    stray = f"beadhive-{VERSION}-py3-none-win_amd64.whl"
    records = {**_one_run(), "9" * 64: [b"run-bundle"]}
    result, store = _import(Source({**SHAS, stray: "9" * 64}, records))
    assert len(result["artifacts"]) == 5
    assert [w for w in result["artifact_warnings"] if stray in w]
    doubled = f"beadhive-{VERSION}-py3-none-manylinux_2_28_x86_64.whl"
    records = {**_one_run(), "2" * 64: [b"run-bundle"]}
    result, store = _import(Source({**SHAS, doubled: "2" * 64}, records))
    kinds = {(a["kind"], a["target"]) for a in result["artifacts"]}
    assert ("wheel", "x86_64-unknown-linux-gnu") not in kinds and len(kinds) == 4
    assert [w for w in result["artifact_warnings"] if doubled in w and "more than one" in w]


def test_published_files_outside_the_attested_set_refuse():
    attested = Verifier({b"run-bundle": _attested()})
    partial = {sha: [b"run-bundle"] for name, sha in SHAS.items() if name != PURE}
    _refused(Source(provenance=partial), attested, "carries no build provenance")
    other = {**SHAS, PURE: "1" * 64}
    records = {**_one_run(), "1" * 64: [b"run-bundle"]}
    _refused(Source(other, records), attested, "not the wheel the release manifest attests")


def test_a_release_without_provenance_is_manifest_only_before_0_44_and_refused_after():
    _refused(Source(provenance={}), Verifier(), "carries no build provenance")
    old = "0.43.0"
    wheel = base._wheel(old)
    pure = f"beadhive-{old}-py3-none-any.whl"

    class Old(Source):
        def wheel(self, version):
            return wheel

    verifier = Verifier()
    verifier.verify = lambda bundle, **kw: base._verified(wheel, old, run_invocation=RUN)
    store = Store()
    published = {pure: hashlib.sha256(wheel).hexdigest(), f"beadhive-{old}.tar.gz": "4" * 64}
    result = import_release(old, source=Old(published, {}), verifier=verifier, store=store)
    assert result["result"] == "inserted" and result["artifacts"] == []
    assert "predates build provenance" in result["artifact_warnings"][0]
    assert [r.catalog for r in store.table] == [CATALOG]


def test_a_second_sha256_for_an_artifact_conflicts_until_revoked():
    entry = CatalogEntry(
        VERSION,
        "sha256:" + "1" * 64,
        "beadhive-tree-sha256-v1",
        "a" * 64,
        COMMIT,
        b"",
        catalog=artifact_catalog("sdist"),
    )
    rows = [_catalog_row(entry)]
    assert plan_artifact(rows, entry) == "noop"
    other = replace(entry, wheel_sha256="b" * 64)
    assert plan_append(rows, other) == "noop"  # the digest alone would hide the second build
    with pytest.raises(CatalogConflict, match="another sha256"):
        plan_artifact(rows, other)
    revoked = [*rows, _catalog_row(entry, status="revoked")]
    with pytest.raises(CatalogConflict, match="revoked"):
        plan_artifact(revoked, other)  # the catalog's rule: a revoked digest stays revoked


def test_a_conflicting_artifact_refuses_the_batch_before_any_row():
    store = Store()
    sdist = artifact_catalog("sdist")
    stale = CatalogEntry(
        VERSION, measure_wheel(WHEEL).digest, "beadhive-tree-sha256-v1", "a" * 64, COMMIT, b""
    )
    store.table.append(_catalog_row(replace(stale, catalog=sdist)))
    with pytest.raises(CatalogConflict):
        _import(Source(provenance=_one_run()), store=store)
    assert [r.catalog for r in store.table] == [sdist]  # not even the manifest row


# ---- reading -----------------------------------------------------------------------------------


def test_rows_read_from_listing_mappings_and_tombstones_shadow():
    _, store = _import(Source(provenance=_one_run()))
    listing = [
        {**{k: getattr(r, k) for k in r.__dataclass_fields__}, "bundle": "x"} for r in store.table
    ]
    revoked = next(r for r in listing if r["catalog"] == artifact_catalog("sdist"))
    listing.append({**revoked, "status": "revoked", "reason": "bad sdist"})
    rows = read_artifacts(lambda name: [r for r in listing if r["catalog"] == name])
    assert len(rows) == 6 and all(isinstance(r, ArtifactRow) for r in rows)
    assert active_artifact(rows, VERSION, "sdist") is None
    assert active_artifact(rows, VERSION, "wheel-pure").sha256 == SHAS[PURE]
    assert active_artifact(rows, "9.9.9", "wheel-pure") is None
    with pytest.raises(CatalogError, match="not the requested namespace"):
        read_artifacts(lambda name: listing)  # a listing that is not the namespace asked for
    with pytest.raises(CatalogError, match="malformed"):
        hq_release_artifact.artifact_row({"catalog": artifact_catalog("sdist")})


# ---- the SQL route: the real store over in-memory statements ---------------------------------


class Statements:
    """The ``runtime_statements`` surface the catalog store uses, over a list of rows."""

    def __init__(self, table):
        self.table, self.commits, self.pending = table, [], []
        self.fail_commit = False

    def identity(self):
        return "catalog_writer@127.0.0.1", "hq", "main", "2.7.7"

    def begin(self):
        self.pending = []

    def status_tables(self):
        return []

    def catalog_rows(self, catalog, version=None):
        return [
            row
            for row in self.table
            if row[0] == catalog and (version is None or row[1] == version)
        ]

    def catalog_insert(self, values):
        assert not any(row[:4] == tuple(values[:4]) for row in self.table), "primary key"
        self.pending.append(tuple(values))

    def commit_table(self, table, message):
        assert table == "hq_release_catalog"
        if self.fail_commit:
            raise RuntimeError("connection lost")  # the Dolt commit never happens
        self.table.extend(self.pending)
        self.commits.append(message)
        self.pending = []


class Connection:
    def __init__(self, sql):
        self.sql = sql

    def cursor(self):
        return self

    def commit(self):
        pass

    def rollback(self):
        self.sql.pending = []

    def close(self):
        pass


@pytest.fixture
def sql_store(monkeypatch):
    from beadhive import hq_storage_composition

    sql = Statements([])
    monkeypatch.setattr(hq_storage_composition, "runtime_statements", lambda _cursor: sql)
    store = ReleaseCatalogStore(
        {"user": "catalog_writer", "database": "hq"},
        broker=object(),
        clock=lambda: NOW,  # mocked clock
        connect=lambda *_a, **_k: Connection(sql),
    )
    return store, sql


def test_the_sql_route_appends_every_artifact_row_in_one_catalog_commit(sql_store):
    store, sql = sql_store
    result, _ = _import(Source(provenance=_one_run()), store=store)
    assert len(result["artifacts"]) == 5
    # The manifest row and every artifact row are ONE commit: they land together or not at all.
    assert sql.commits == [f"release catalog: import {VERSION}"]
    # Only rows of hq_release_catalog, so a 0.44.x/0.45.0 restore floor accepts the commit; the
    # pure-wheel reader's namespace still holds exactly the manifest row.
    assert [r.catalog for r in store.rows()] == [CATALOG]
    rows = read_artifacts(lambda name: store.rows(VERSION, catalog=name), VERSION)
    assert {(r.kind, r.target): r.sha256 for r in rows} == {
        key: SHAS[name] for key, name in EXPECTED.items()
    }
    again, _ = _import(Source(provenance=_one_run()), store=store)
    assert {a["result"] for a in again["artifacts"]} == {"unchanged"}
    assert len(sql.commits) == 1  # nothing new: no commit


def test_a_failed_sql_commit_writes_neither_the_manifest_nor_any_artifact_row(sql_store):
    store, sql = sql_store
    sql.fail_commit = True
    with pytest.raises(CatalogError, match="unconfirmed"):
        _import(Source(provenance=_one_run()), store=store)
    assert sql.table == [] and sql.commits == []
    sql.fail_commit = False  # the retry (or the next auto-import tick) writes the whole release
    result, _ = _import(Source(provenance=_one_run()), store=store)
    assert result["result"] == "inserted" and len(sql.table) == 6


def test_the_sql_route_batch_takes_one_version_and_one_entry_per_namespace(sql_store):
    store, _ = sql_store
    entry = CatalogEntry(VERSION, "sha256:" + "1" * 64, "a", "a" * 64, COMMIT, b"", "beadhive-x")
    with pytest.raises(CatalogError, match="one version"):
        store.add_many([entry, entry])
    with pytest.raises(CatalogError, match="one version"):
        store.add_many([entry, replace(entry, version="0.28.6", catalog="beadhive-y")])
    assert store.add_many([]) == []


# ---- the api route: the real store against the hq-service fake -----------------------------


@pytest.fixture
def api(tmp_path):
    private = Ed25519PrivateKey.generate()
    path = tmp_path / "operator"
    path.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.OpenSSH,
            serialization.NoEncryption(),
        )
    )
    path.chmod(0o600)
    fake = FakeHqService(clock=lambda: 1793000000.0)
    fake.operator_key = (
        private.public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode()
    )
    client = httpx.Client(transport=fake.transport(), base_url="http://hq")
    plane = hq_control_plane.ApiControlPlane(HqServiceAdapter(client))
    from beadhive.hq_release_catalog_api import ApiReleaseCatalogStore

    return fake, plane, ApiReleaseCatalogStore(plane.port, operator_key=str(path))


def test_the_api_route_imports_each_artifact_row_into_its_namespace(api):
    fake, plane, store = api
    result, _ = _import(Source(provenance=_one_run()), store=store)
    assert {a["result"] for a in result["artifacts"]} == {"inserted"}
    plans = [r[1] for r in fake.requests if r[0] == "POST" and r[1].endswith("/import/plan")]
    order = sorted(EXPECTED, key=lambda key: (key[0] == "wheel-pure", *key))
    assert plans == [  # manifest first, the pure wheel's artifact row last (it marks a full set)
        "/release-catalog/beadhive/import/plan",
        *(f"/release-catalog/{artifact_catalog(*key)}/import/plan" for key in order),
    ]
    # Readable through the store and through the port a frame holds (the same GET route).
    through_store = read_artifacts(lambda name: store.rows(VERSION, catalog=name), VERSION)
    through_port = read_artifacts(
        lambda name: plane.port.read_release_catalog(name, deadline=1e12), VERSION
    )
    assert [r.as_dict() for r in through_store] == [r.as_dict() for r in through_port]
    assert {(r.kind, r.target): r.sha256 for r in through_port} == {
        key: SHAS[name] for key, name in EXPECTED.items()
    }
    # A 0.44.x/0.45.0 reader lists the beadhive namespace only: exactly the manifest row.
    assert [r["wheel_sha256"] for r in plane.port.read_release_catalog(CATALOG, deadline=1e12)] == [
        SHAS[PURE]
    ]
    again, _ = _import(Source(provenance=_one_run()), store=store)
    assert {a["result"] for a in again["artifacts"]} == {"unchanged"}


def test_the_api_route_omits_an_artifact_bundle_above_the_service_bound(api):
    fake, _plane, store = api
    big = json.dumps({"bundle": "x" * 20_000}).encode()
    verifier = Verifier({big: _attested()})
    result, _ = _import(Source(provenance=_one_run(big)), verifier, store)
    bundles = {r["catalog"]: r["bundle"] for r in fake.catalog_rows}
    assert bundles[CATALOG] == "manifest-bundle"  # the manifest row is sent whole, as before
    assert {bundles[name] for name in artifact_catalogs()} == {""}
    # Never silent: each row says so, and the import result carries a warning per file.
    assert {a["result"] for a in result["artifacts"]} == {"inserted-without-bundle"}
    assert len([w for w in result["artifact_warnings"] if "above hq-service's limit" in w]) == 5


def test_an_api_import_interrupted_between_rows_is_filled_in_by_import_and_auto_import(api):
    from beadhive import release_catalog_auto_import as auto
    from beadhive.hq_release_catalog_api import ApiReleaseCatalogStore

    fake, _plane, store = api
    original, calls = ApiReleaseCatalogStore.add, []

    def flaky(self, entry, **kwargs):
        calls.append(entry.catalog)
        if len(calls) == 3:
            raise CatalogError("release catalog import refused: hq-service unavailable")
        return original(self, entry, **kwargs)

    store.add = flaky.__get__(store)
    with pytest.raises(CatalogError, match="unavailable"):
        _import(Source(provenance=_one_run()), store=store)
    assert len(fake.catalog_rows) == 2  # the manifest row and one artifact row
    assert hq_release_artifact.needs_artifacts(store, [VERSION]) == [VERSION]
    del store.add
    importer = auto.AutoImporter(
        store,
        Source(provenance=_one_run()),
        Verifier({b"run-bundle": _attested()}),
        lambda: [VERSION],  # nothing newer: only the backfill can fill it
        interval=3600.0,
        backfill_enabled=True,
    )
    assert importer.pending() == [] and importer.backfill() == [VERSION]
    assert importer.tick() == [VERSION]
    assert len(fake.catalog_rows) == 6
    assert hq_release_artifact.needs_artifacts(store, [VERSION]) == []
    assert importer.tick() == []  # complete: nothing to fill


def test_the_service_verifier_of_older_frames_folds_only_the_manifest_namespace(api):
    """An api-route frame's same-sequence catalog check (hq_service_verifier) lists the
    ``beadhive`` namespace and asks a verdict per row; artifact rows never reach it."""
    from beadhive.hq_service_verifier import ServiceResponseVerifier

    fake, plane, store = api
    _import(Source(provenance=_one_run()), store=store)
    asked = []
    verifier = ServiceResponseVerifier(floor_path="/nonexistent", initial_revision="r0")

    def read(name, **kwargs):
        asked.append(name)
        return plane.port._read_catalog(name, **kwargs)

    verifier.bind_catalog(read)
    verifier._check_catalog("a" * 32, "b" * 32)  # no refusal
    assert set(asked) == {CATALOG}


# ---- HttpSource: PyPI's listing and the attestation service, mocked ---------------------------


def _attestation(statement):
    payload = base64.b64encode(json.dumps(statement).encode()).decode()
    return {"bundle": {"dsseEnvelope": {"payload": payload}, "tag": statement["predicateType"]}}


def test_http_source_lists_published_files_and_their_provenance():
    def handler(request):
        if request.url.host == "pypi.org":
            urls = [
                {"packagetype": "bdist_wheel" if n.endswith(".whl") else "sdist", "filename": n,
                 "digests": {"sha256": s}, "url": "https://files.example/x"}
                for n, s in SHAS.items()
            ]  # fmt: skip
            return httpx.Response(200, json={"urls": urls})
        if request.url.path.endswith(f"sha256:{SHAS[PURE]}"):
            return httpx.Response(
                200,
                json={
                    "attestations": [
                        _attestation(base._statement(WHEEL)),
                        _attestation(_provenance()),
                        {"bundle": "garbage"},
                    ]
                },
            )
        if request.url.path.endswith("sha256:" + "4" * 64):
            # What GitHub answers for a digest nothing attests (real, 0.43.0's sdist).
            return httpx.Response(404, json={"message": "Not Found", "status": "404"})
        return httpx.Response(200, json={"attestations": []})

    calls = []
    transport = httpx.MockTransport(lambda r: calls.append(r.url.host) or handler(r))
    source = HttpSource(httpx.Client(transport=transport))
    assert source.published(VERSION) == SHAS
    assert source.published(VERSION) == SHAS
    assert calls.count("pypi.org") == 1  # the listing is fetched once per version
    (found,) = source.provenance(VERSION, SHAS[PURE])
    assert json.loads(found)["tag"] == PROVENANCE_PREDICATE_TYPE
    assert json.loads(source.bundle(VERSION, SHAS[PURE]))["tag"] == base.PREDICATE_TYPE
    assert source.provenance(VERSION, "0" * 64) == []
    assert source.provenance(VERSION, "4" * 64) == []  # a 404 is "nothing attested"
    with pytest.raises(CatalogError, match="no release-manifest attestation"):
        source.bundle(VERSION, "4" * 64)


def test_http_source_refuses_a_malformed_pypi_listing():
    for urls in (
        [{"packagetype": "sdist", "filename": "x.tar.gz", "digests": {"sha256": "zz"}}],
        [{"packagetype": "sdist", "filename": "x.tar.gz", "digests": {"sha256": "a" * 64}}] * 2,
    ):
        reply = httpx.Response(200, json={"urls": urls})
        transport = httpx.MockTransport(lambda _request, reply=reply: reply)
        with pytest.raises(CatalogError, match="malformed or duplicate"):
            HttpSource(httpx.Client(transport=transport)).published(VERSION)


# ---- the CLI ---------------------------------------------------------------------------------


def test_cli_artifacts_lists_the_rows(monkeypatch):
    from beadhive import hq_release_catalog_cli as cli

    _, store = _import(Source(provenance=_one_run()))
    monkeypatch.setattr(cli, "_store", lambda _settings: store)
    monkeypatch.setattr(cli, "_api_route", lambda: False)
    app = typer.Typer()
    app.command("rc")(cli.release_catalog_cmd)
    app.command("noop")(lambda: None)
    run = CliRunner().invoke
    listed = run(app, ["rc", "artifacts", VERSION])
    assert listed.exit_code == 0, listed.output
    rows = json.loads(listed.output)["artifacts"]
    assert {(r["kind"], r["target"]): r["sha256"] for r in rows} == {
        key: SHAS[name] for key, name in EXPECTED.items()
    }
    assert len(json.loads(run(app, ["rc", "artifacts"]).output)["artifacts"]) == 5
    assert json.loads(run(app, ["rc", "artifacts", "9.9.9"]).output)["artifacts"] == []
    assert run(app, ["rc", "artifacts", "--all"]).exit_code == 1
    assert run(app, ["rc", "artifacts", "v1"]).exit_code == 1  # not a canonical version


# ---- the auto-import's opt-in backfill (bh-crgwa7 re-review) ---------------------------------


def _manifest_row(version, status="active"):
    """The manifest row an earlier (pre-bh-crgwa7) import wrote for ``version``."""
    wheel = base._wheel(version)
    entry = CatalogEntry(version, measure_wheel(wheel).digest, "beadhive-tree-sha256-v1",
                         hashlib.sha256(wheel).hexdigest(), COMMIT, b"manifest-bundle")  # fmt: skip
    return _catalog_row(entry, status=status)


def _filler(store, versions, *, verifier=None, enabled=True, cap=1, listing=None):
    from beadhive import release_catalog_auto_import as auto

    class ByVersion(Source):
        def wheel(self, version):
            return base._wheel(version)

        def published(self, version):
            return {f"beadhive-{version}-py3-none-any.whl": hashlib.sha256(
                base._wheel(version)).hexdigest()}  # fmt: skip

        def provenance(self, version, sha256):
            return [b"run-" + version.encode()]

    class Verify(Verifier):
        def verify(self, bundle, *, identity, issuer, trusted_root):
            version = identity.rsplit("@refs/tags/v", 1)[1]
            self.calls.append(version)
            if bundle == b"manifest-bundle":
                return base._verified(base._wheel(version), version, run_invocation=RUN)
            wheel = base._wheel(version)
            name = f"beadhive-{version}-py3-none-any.whl"
            statement = _provenance({name: hashlib.sha256(wheel).hexdigest()})
            return base._verified(wheel, version, statement=statement, run_invocation=RUN)

    return auto.AutoImporter(
        store,
        ByVersion(),
        verifier or Verify(),
        listing or (lambda: versions),
        interval=3600.0,
        backfill_enabled=enabled,
        backfill_max_versions=cap,
    )


def test_the_backfill_is_off_by_default_and_capped_per_tick_when_on():
    from beadhive import release_catalog_auto_import as auto

    store = Store()
    old = ["0.44.0", "0.44.1", "0.44.2"]
    store.table.extend(_manifest_row(v) for v in old)
    assert hq_release_artifact.needs_artifacts(store, old) == old
    off = auto.AutoImporter(store, Source(), Verifier(), lambda: old, interval=3600.0)
    assert off.backfill() == [] and off.tick() == []  # the default never touches old releases
    assert off.backfill_enabled is False and off.backfill_max_versions == 1
    on = _filler(store, old, cap=2)
    assert on.backfill() == ["0.44.0", "0.44.1"]
    assert on.tick() == ["0.44.0", "0.44.1"]  # at most two per tick, oldest first
    assert hq_release_artifact.needs_artifacts(store, old) == ["0.44.2"]
    assert on.tick() == ["0.44.2"] and on.tick() == []


def test_build_loop_takes_the_backfill_settings_from_the_host_section():
    from beadhive import release_catalog_auto_import as auto

    seams = {"store": Store(), "source": Source(), "verifier": Verifier(), "listing": list}
    plain = auto.build_loop({"hq": {"release_catalog": {"auto_import": True}}},
                            hq_mode="dolt-server", **seams)  # fmt: skip
    assert (plain.backfill_enabled, plain.backfill_max_versions) == (False, 1)
    section = {"auto_import": True, "backfill": True, "backfill_max_versions": 3}
    on = auto.build_loop({"hq": {"release_catalog": section}}, hq_mode="dolt-server", **seams)
    assert (on.backfill_enabled, on.backfill_max_versions) == (True, 3)


def test_the_backfill_settings_are_host_keys_never_fleet_keys():
    """0.45.2 is a patch: it may not carry a new fleet key. The settings live in the HOST
    partition, so `bh config set --scope fleet` refuses them and the fleet reader guard never
    sees them; an older reader of the fleet document is unaffected."""
    from beadhive import fleet_reader_guard
    from beadhive.config_partition import HOST, partition_of
    from beadhive.modules.config.contracts import HqConfig

    config = HqConfig()
    assert config.release_catalog.backfill is False
    assert config.release_catalog.backfill_max_versions == 1
    for key in ("hq.release_catalog.backfill", "hq.release_catalog.backfill_max_versions"):
        assert partition_of(key) == HOST
        assert fleet_reader_guard.minimum_for(key) is None
    for bad in (0, 51):
        with pytest.raises(ValueError):
            HqConfig.model_validate({"release_catalog": {"backfill_max_versions": bad}})


def test_a_revoked_release_is_never_backfilled():
    store = Store()
    store.table.extend([_manifest_row("0.44.0"), _manifest_row("0.44.0", "revoked"),
                        _manifest_row("0.44.1")])  # fmt: skip
    assert hq_release_artifact.needs_artifacts(store, ["0.44.0", "0.44.1", "0.45.9"]) == [
        "0.44.1"  # 0.44.0 is revoked; 0.45.9 has no manifest row at all
    ]
    importer = _filler(store, ["0.44.0", "0.44.1"], cap=5)
    assert importer.backfill() == ["0.44.1"]


def test_a_refused_backfill_does_not_block_a_newer_release_in_the_same_tick():
    store = Store()
    store.table.append(_manifest_row("0.44.0"))
    base_filler = _filler(store, ["0.44.0", "0.45.0"])

    class Refuse044(type(base_filler.verifier)):
        def verify(self, bundle, *, identity, issuer, trusted_root):
            if identity.endswith("v0.44.0"):
                raise CatalogError("bundle verification failed (VerificationError)")
            return super().verify(bundle, identity=identity, issuer=issuer,
                                  trusted_root=trusted_root)  # fmt: skip

    importer = _filler(store, ["0.44.0", "0.45.0"], verifier=Refuse044())
    assert importer.pending() == ["0.45.0"] and importer.backfill() == ["0.44.0"]
    assert importer.tick() == ["0.45.0"]  # the newer release lands; the backfill is refused
    assert importer.attempts == {"0.45.0": 1, "0.44.0": 1}
    assert [r.catalog for r in store.rows("0.45.0")] == [CATALOG]
    assert hq_release_artifact.needs_artifacts(store, ["0.44.0", "0.45.0"]) == ["0.44.0"]


def test_a_rate_limit_is_transient_and_uses_no_attempt():
    store = Store()
    store.table.append(_manifest_row("0.44.0"))
    filler = _filler(store, ["0.44.0", "0.45.0"])

    class Limited(type(filler.source)):
        limited = True

        def provenance(self, version, sha256):
            if self.limited:
                raise CatalogRateLimited("rate limited (403); retrying on a later tick")
            return super().provenance(version, sha256)

    source = Limited()
    importer = _filler(store, ["0.44.0", "0.45.0"])
    importer.source = source
    for _ in range(base.auto.MAX_ATTEMPTS + 2):
        assert importer.tick() == []  # back off: the tick ends, nothing written
    assert importer.attempts == {"0.45.0": 0} and importer.errors == 0
    assert importer.pending() == ["0.45.0"]  # never given up
    source.limited = False
    assert importer.tick() == ["0.45.0", "0.44.0"]


def _clock_that_moves_a_second_per_read(monkeypatch):
    """``zipfile`` reads the wall clock for every member it writes from a str; give it one that
    is a second later on each read, the worst case of a tick straddling a second boundary."""
    import itertools
    import time
    import zipfile

    seconds = itertools.count(1_800_000_000)

    class Clock:
        def __getattr__(self, name):
            return getattr(time, name)

        def time(self):
            return float(next(seconds))

    monkeypatch.setattr(zipfile, "time", Clock())


def test_a_test_wheel_is_the_same_bytes_in_every_second(monkeypatch):
    _clock_that_moves_a_second_per_read(monkeypatch)
    assert base._wheel("0.45.0") == base._wheel("0.45.0")


def test_a_rate_limited_tick_is_not_refused_by_the_clock_moving_between_its_wheels(monkeypatch):
    """bh-mser1m: the wheel the source serves and the one the verifier's statement names were
    built a second apart, so the manifest's wheel_sha256 disagreed, the tick was refused and used
    an attempt: ``{'0.45.0': 1, '0.44.0': 0}``, not the ``{'0.45.0': 0}`` the test expects."""
    _clock_that_moves_a_second_per_read(monkeypatch)
    test_a_rate_limit_is_transient_and_uses_no_attempt()


def test_http_source_reports_a_rate_limit_and_reads_the_pure_wheel_listing_once():
    hits = []
    listing = {"attestations": [_attestation(base._statement(WHEEL, VERSION)),
                                _attestation(_provenance())]}  # fmt: skip

    def handler(request):
        hits.append(request.url.path)
        if request.url.host == "pypi.org":
            urls = [
                {"packagetype": "bdist_wheel" if n.endswith(".whl") else "sdist", "filename": n,
                 "digests": {"sha256": s}, "url": f"https://files.example/{n}"}
                for n, s in SHAS.items()
            ]  # fmt: skip
            return httpx.Response(200, json={"urls": urls})
        if request.url.host == "files.example":
            return httpx.Response(200, content=FILES[request.url.path.lstrip("/")])
        if request.url.path.endswith("sha256:" + "9" * 64):
            return httpx.Response(429, json={"message": "slow down"})
        if request.url.path.endswith("sha256:" + "8" * 64):
            return httpx.Response(403, json={"message": "API rate limit exceeded"})
        return httpx.Response(200, json=listing)

    source = HttpSource(httpx.Client(transport=httpx.MockTransport(handler)))
    for sha in ("9" * 64, "8" * 64):
        with pytest.raises(CatalogRateLimited):
            source.provenance(VERSION, sha)
    hits.clear()
    verifier = Verifier()
    verifier.verify = lambda bundle, **kw: (
        _attested() if json.loads(bundle)["tag"] == PROVENANCE_PREDICATE_TYPE else _manifest()
    )
    result, _ = _import(source, verifier)
    assert len(result["artifacts"]) == 5
    attestation_calls = [h for h in hits if "/attestations/" in h]
    # Five listings for five files: the pure wheel's is read ONCE for both predicates.
    assert len(attestation_calls) == 5 == len(set(attestation_calls))
    assert hits.count("/pypi/beadhive/0.45.0/json") == 1
    hits.clear()
    _import(source, verifier)  # a later import never reuses an earlier one's listings
    assert len([h for h in hits if "/attestations/" in h]) == 5
