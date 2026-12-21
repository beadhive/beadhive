from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from beadhive import hq_sql_runtime
from beadhive.hq_sql_config import SqlFleetConfigRevisionStore
from harness import config_tolerance as tolerance


class _Authority:
    def __init__(self, result):
        self.result = result

    def __call__(self, *args, **kwargs):
        return self

    def load_state(self):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _grant(revision):
    return {"authority": {"config_revision": revision}}


def _state(frames, revisions=None):
    revisions = revisions or {}
    return {
        "frames": {
            f"f{i}": {
                "active": _grant(revisions.get(f"f{i}", ("r0",))[0]),
                "candidate": _grant(revisions[f"f{i}"][1])
                if len(revisions.get(f"f{i}", ())) > 1
                else None,
            }
            for i in range(frames)
        }
    }


def _store(monkeypatch, result, *, runtime=True):
    monkeypatch.setattr(hq_sql_runtime, "SqlRuntimeAuthority", _Authority(result))
    store = SqlFleetConfigRevisionStore({"runtime": {"x": 1}} if runtime else {}, broker=object())
    monkeypatch.setattr(
        store,
        "_publish_snapshot_core",
        lambda documents, **kw: SimpleNamespace(commit_revision="NEWHEAD"),
    )
    return store


def test_unbound_snapshot_prints_generic_command_and_eligible_pointer(monkeypatch, capsys):
    store = _store(monkeypatch, ("AUTHREV", _state(3), ("b", "g", "OLDHEAD"), {}))
    out = store.publish_snapshot((), expected_revision="OLDHEAD")
    assert out.commit_revision == "NEWHEAD"
    err = capsys.readouterr().err
    assert "unbind HQ authority for 3 active frame(s)" in err
    assert "3 active frame(s) are fenced" in err
    assert "OLDHEAD" in err and "NEWHEAD" in err
    assert "bh hq authority rebind --expected-revision AUTHREV --operator-key" in err
    assert "--confirm" in err and "OFF-FRAME" in err
    assert "hq.route: api will not see the new value" in err
    # The frame list is not computable without the bound snapshot: say so, no --frame lines.
    assert "cannot be computed here" in err and "bh host eligible --hive" in err
    assert "rebind --frame AUTHREV" not in err and "rebind --frame f" not in err
    assert "--expected-revision NEWHEAD" not in err
    assert "may unbind" not in err


#: The operator client-cert requirement every rebind instruction carries (bh-vu6vpc).
CLIENT_CERT = (
    "on an hq.route: api operator host the rebind must also present the operator's mTLS "
    "client certificate: set hq.api.operator_cert and hq.api.operator_key"
)


def test_the_degraded_notice_names_the_operator_client_cert(monkeypatch, capsys):
    store = _store(monkeypatch, ValueError("boom"))
    store.publish_snapshot((), expected_revision="OLDHEAD")
    (line,) = capsys.readouterr().err.strip().splitlines()
    assert line.startswith(
        "notice: HQ authority could not be read, so whether this publish fences frames"
    )
    assert CLIENT_CERT in line
    assert 'Gateway answers 403 "principal is not bound to this route"' in line


def test_the_post_publish_notice_names_the_operator_client_cert(monkeypatch, capsys):
    store = _store(monkeypatch, ("AUTHREV", _state(3), ("b", "g", "OLDHEAD"), {}))
    store.publish_snapshot((), expected_revision="OLDHEAD")
    err = capsys.readouterr().err
    lines = err.splitlines()
    rebind = next(i for i, line in enumerate(lines) if "bh hq authority rebind" in line)
    assert lines[rebind + 1].startswith("  note: " + CLIENT_CERT)


def test_silent_without_runtime_authority(monkeypatch, capsys):
    store = _store(monkeypatch, RuntimeError("never"), runtime=False)
    store.publish_snapshot((), expected_revision="OLDHEAD")
    assert capsys.readouterr().err == ""


def test_silent_when_authority_not_bound_to_this_head(monkeypatch, capsys):
    store = _store(monkeypatch, ("AUTHREV", _state(2), ("b", "g", "NEWHEAD"), {}))
    store.publish_snapshot((), expected_revision="OLDHEAD")
    assert capsys.readouterr().err == ""


def test_authority_read_error_degrades_and_never_fails_publish(monkeypatch, capsys):
    store = _store(monkeypatch, ValueError("boom"))
    out = store.publish_snapshot((), expected_revision="OLDHEAD")
    assert out.commit_revision == "NEWHEAD"
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1 and "could not be read" in err[0]
    assert "cannot be determined" in err[0] and "fail hive_policy_bound" in err[0]
    assert "--expected-revision <authority head>" in err[0]


# bh-3h6al: the notice uses the same tolerance check as the frames.
NOW = 1_000_000.0
EXPIRES = NOW + 86400


def _binding_store(
    monkeypatch, latest_fleet=tolerance.FLEET, *, latest=tolerance.H0, revisions=None
):
    policies = tolerance.signed_policies(expires_at=EXPIRES, now=NOW)
    state = {**_state(3, revisions), "expires_at": EXPIRES}
    monkeypatch.setattr(
        hq_sql_runtime,
        "SqlRuntimeAuthority",
        _Authority(("AUTHREV", state, tolerance.CROSSREF, policies)),
    )
    current = tolerance.snapshot(latest, latest_fleet, now=NOW)
    store = tolerance.binding_store(monkeypatch, current, now=NOW)
    store.settings["runtime"] = {"x": 1}
    monkeypatch.setattr(
        store,
        "_publish_snapshot_core",
        lambda documents, **kw: SimpleNamespace(commit_revision="c" * 32),
    )
    return store


@pytest.mark.parametrize("latest", [tolerance.H0, tolerance.H1], ids=["exact", "tolerated"])
@pytest.mark.parametrize("fleet", [tolerance.FLEET, tolerance.BYPASS_FLEET])
def test_frame_irrelevant_publish_announces_nothing(monkeypatch, capsys, latest, fleet):
    store = _binding_store(monkeypatch, latest=latest)
    out = store.publish_snapshot(tolerance.documents(fleet), expected_revision=latest)
    assert out.commit_revision == "c" * 32
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "published",
    [
        tolerance.documents(tolerance.POLICY_FLEET),
        tolerance.documents(host=tolerance.HOST + "label: x\n"),
    ],
    ids=["frame_policy", "host-manifest"],
)
@pytest.mark.parametrize("latest", [tolerance.H0, tolerance.H1], ids=["exact", "tolerated"])
def test_frame_relevant_publish_still_announces(monkeypatch, capsys, published, latest):
    store = _binding_store(monkeypatch, tolerance.BYPASS_FLEET, latest=latest)
    store.publish_snapshot(published, expected_revision=latest)
    err = capsys.readouterr().err
    assert "unbind HQ authority for 3 active frame(s)" in err
    assert "3 active frame(s) are fenced" in err
    assert "bh hq authority rebind --frame f0 --expected-revision AUTHREV" in err


def test_binding_read_failure_keeps_exact_head_notices(monkeypatch, capsys):
    store = _binding_store(monkeypatch)
    monkeypatch.setattr(
        store, "authority_binding", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
    )
    store.publish_snapshot(
        tolerance.documents(tolerance.BYPASS_FLEET), expected_revision=tolerance.H0
    )
    err = capsys.readouterr().err
    assert "unbind HQ authority" in err and "are fenced" in err


def test_first_republish_notice_judges_the_documents_with_fleet_json(monkeypatch, capsys):
    """bh-vrqne: the advisory notice sees the committed documents (fleet.json included) and
    agrees with config_head_tolerated for a first republish (H0 has no fleet.json)."""
    from beadhive import hq_authority_fence_notice as notice
    from beadhive.hq_document_validation import FLEET_JSON_PATH
    from beadhive.hq_hive_policy import config_head_tolerated

    store = _binding_store(monkeypatch)
    # the shared tolerance fixtures are not schema-valid hosts; schema validation is not under test
    monkeypatch.setattr("beadhive.hq_sql_config._validate", lambda documents: None)
    seen = []
    real = notice.announce_before
    monkeypatch.setattr(
        notice,
        "announce_before",
        lambda probe, head, documents=None: (
            seen.append((probe, documents)),
            real(probe, head, documents),
        )[1],
    )
    store.publish_snapshot(tolerance.documents(tolerance.FLEET), expected_revision=tolerance.H0)
    probe, documents = seen[0]
    assert FLEET_JSON_PATH in [d.path for d in documents]
    assert all(d.path != FLEET_JSON_PATH for d in probe.bound_snapshot.documents)
    direct = config_head_tolerated(
        probe.bound_snapshot,
        replace(probe.bound_snapshot, documents=tuple(documents)),
        probe.policies,
        valid_until=probe.expires_at,
        now=min(probe.bound_snapshot.fetched_at, probe.expires_at - 1),
    )
    assert direct is True
    assert capsys.readouterr().err == ""  # and the notice agrees: nothing announced


BUMPED = tolerance.FLEET.replace("desired-7", "desired-8")


def _published(monkeypatch, capsys, fleet, revisions):
    store = _binding_store(monkeypatch, tolerance.BYPASS_FLEET, revisions=revisions)
    store.publish_snapshot(tolerance.documents(fleet), expected_revision=tolerance.H0)
    return capsys.readouterr().err


def test_only_frames_whose_grant_names_an_old_revision_get_frame_lines(monkeypatch, capsys):
    # f0 active old, f1 already current, f2 candidate old (active current): bh-pm26va review.
    err = _published(
        monkeypatch,
        capsys,
        BUMPED,
        {"f0": ("desired-7",), "f1": ("desired-8",), "f2": ("desired-8", "desired-7")},
    )
    lines = [x.strip() for x in err.splitlines() if "bh hq authority rebind" in x]
    assert [x.split()[4:6] for x in lines] == [["--frame", "f0"], ["--frame", "f2"]]
    assert "rebind --frame f1" not in err
    assert "fail hive_policy_bound" in err and "hq.route: api will not see" in err


def test_later_commands_do_not_reuse_the_first_expected_revision(monkeypatch, capsys):
    err = _published(monkeypatch, capsys, BUMPED, {})  # all three grant r0
    lines = [x.strip() for x in err.splitlines() if x.strip().startswith("bh hq authority rebind")]
    assert len(lines) == 3
    assert "--expected-revision AUTHREV " in lines[0]
    for later in lines[1:]:
        assert "AUTHREV" not in later and "bh hq authority status" in later
    # --frame does what the plain rebind does: no plain command precedes them.
    assert all("--frame" in line for line in lines)


def test_fence_without_policy_revision_change_prints_no_frame_lines(monkeypatch, capsys):
    err = _published(
        monkeypatch, capsys, tolerance.POLICY_FLEET, {k: ("desired-7",) for k in ("f0", "f1", "f2")}
    )
    assert "bh hq authority rebind --expected-revision AUTHREV --operator-key" in err
    assert "rebind --frame" not in err
    assert "no --frame rebind is needed" in err


def test_frame_lines_carry_the_route_caveat(monkeypatch, capsys):
    from beadhive.hq_rebind_principal import caveat

    err = _published(monkeypatch, capsys, BUMPED, {})
    assert "caution: " in err
    assert caveat("sql").split(".")[0] in err


def test_mixed_per_hive_revisions_print_no_frame_lines(monkeypatch, capsys):
    mixed = BUMPED + (
        "- provider: github\n  org: bee\n  repo: other\n  prefix: ot\n"
        "  frame_policy:\n    config_revision: desired-9\n"
        "    requires: {max_sessions: 2}\n    evict_after_s: 900\n"
    )
    err = _published(monkeypatch, capsys, mixed, {})
    assert "bh hq authority rebind --expected-revision AUTHREV --operator-key" in err
    assert "rebind --frame" not in err
    assert "no --frame rebind is needed" not in err
    assert "different frame_policy revisions (or none)" in err
