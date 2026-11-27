"""Registration evidence on ``hq.route: api`` against what the REAL hq-service answered (bh-igd1m).

``tests/fixtures/hq_service_contract/registration_v0.1.6.json`` is one recorded run of bh's own
client code (``ApiControlPlane.publish_registration`` / ``publish_hive_lease`` through
``HqServiceAdapter``) against the real hq-service v0.1.6 ``api.Handler`` and ``store.Store`` on a
throwaway Dolt server (the harness is described in the fixture's ``provenance``): the request
bodies bh sent and the service's status and body for each. These tests pin bh's side of that
contract without the service: the bytes bh signs are the bytes the service digested and verified,
and each recorded answer maps to the refusal code the service gave.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import httpx
import pytest

from beadhive.hq_port import FrameAnchor
from beadhive.hq_service_adapter import HqServiceAdapter
from beadhive.hq_sql_signatures import canonical, verify_registration

FIXTURE = Path(__file__).parent / "fixtures/hq_service_contract/registration_v0.1.6.json"
RUN = json.loads(FIXTURE.read_text())
EXCHANGES = RUN["exchanges"]
GRANTED = RUN["granted_public_key"]

#: Request fields bh sends for a beadyard-bound incarnation (store/registration.go
#: registrationFields plus beadyard_id).
FIELDS = {
    "domain",
    "request_id",
    "principal",
    "frame_id",
    "holder_identity",
    "instance_ref",
    "epoch",
    "key_fingerprint",
    "audience",
    "authority_revision",
    "manifest",
    "beadyard_id",
}

#: Each recorded refusal and the code hq-service answered it with.
REFUSED = {
    "wrong-signature-key": "authority_failed",
    "tampered-after-signing": "authority_failed",
    "wrong-epoch": "identity_mismatch",
    "wrong-instance": "identity_mismatch",
    "wrong-principal": "identity_mismatch",
    "stale-authority-revision": "identity_mismatch",
    "same-request-id-other-bytes": "identity_mismatch",
    "manifest-release-differs": "desired_mismatch",
    "range-committed-in-range-release": "desired_mismatch",
    "manifest-differs-from-committed": "host_manifest_mismatch",
    "plane-manifest-mismatch": "host_manifest_mismatch",
    "non-ascii-label-signature-verifies": "host_manifest_mismatch",
    "second-registration": "evidence_conflict",
}


def _envelope(name: str) -> dict:
    return json.loads(EXCHANGES[name]["request"])


def _replay(name: str, path: str = "/hq/lifecycle/v0/registrations"):
    """An adapter whose transport answers ``path`` with the recorded status and body."""
    recorded = EXCHANGES[name]
    assert recorded["path"] == path

    def handle(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("POST", path)
        return httpx.Response(
            recorded["status"],
            content=recorded["response"].encode(),
            headers={"Content-Type": "application/json"},
        )

    return HqServiceAdapter(
        httpx.Client(base_url="http://hq.test", transport=httpx.MockTransport(handle))
    )


ANCHOR = FrameAnchor(
    principal="frame_0", frame="frame-a", epoch=3, holder="host-a", instance="inst-host-a"
)


@pytest.mark.parametrize(
    "name", ["publish-host-manifest", "range-committed-reference-release", "replay-identical"]
)
def test_the_service_digest_is_the_canonical_envelope_bh_signed(name):
    """The accepted revision is ``sha256:`` + the service's digest of its own canonical encoding
    of what it decoded; bh's canonical encoding of the same envelope digests the same, and the
    signature verifies under the granted key with bh's verifier, as it did with the service's."""
    envelope = _envelope(name)
    answer = json.loads(EXCHANGES[name]["response"])
    assert answer["outcome"] in {"accepted", "replayed"}
    assert answer["revision"] == "sha256:" + hashlib.sha256(canonical(envelope)).hexdigest()
    request, digest = verify_registration(envelope, granted_public_key=GRANTED)
    assert "sha256:" + digest == answer["revision"]
    assert set(request) == FIELDS
    assert request["domain"] == "beadhive/sql-registration/v2"
    assert request["manifest"]["beadyard_id"] == request["beadyard_id"]


def test_the_identical_bytes_replay_to_the_same_revision():
    accepted, replayed = (
        json.loads(EXCHANGES[n]["response"]) for n in ("publish-host-manifest", "replay-identical")
    )
    assert _envelope("publish-host-manifest") == _envelope("replay-identical")
    assert (replayed["outcome"], replayed["revision"]) == ("replayed", accepted["revision"])


def test_non_ascii_signed_bytes_verified_at_the_service():
    """hq-service refused this one only at the committed-manifest rule, after verifying bh's
    signature over the ``\\u``-escaped canonical encoding."""
    envelope = _envelope("non-ascii-label-signature-verifies")
    body = canonical(envelope["request"])
    assert b"\\u00e9\\u2603\\ud834\\udd1e" in body
    verify_registration(envelope, granted_public_key=GRANTED)


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_each_recorded_refusal_maps_to_the_service_code(name):
    recorded = EXCHANGES[name]
    assert recorded["status"] == 409
    assert json.loads(recorded["response"])["error"]["code"] == REFUSED[name]
    submission = _replay(name).submit_registration(
        ANCHOR, _envelope(name), deadline=time.monotonic() + 15
    )
    assert (submission.outcome, submission.refusal) == ("refused", REFUSED[name])


def test_the_bound_adopt_refusal_and_the_adopt_after_registration():
    """The reported failure (``bound_registration_required``) and, after bh's registration, the
    same adopt accepted, as the real service answered them."""
    before = json.loads(EXCHANGES["adopt-before-registration"]["response"])
    assert before["error"]["code"] == "bound_registration_required"
    submission = _replay(
        "adopt-before-registration", "/hq/lifecycle/v0/hive-leases/hl"
    ).submit_hive_lease(
        ANCHOR,
        "hl",
        json.loads(EXCHANGES["adopt-before-registration"]["request"]),
        deadline=time.monotonic() + 15,
    )
    assert submission.refusal == "bound_registration_required"
    after = json.loads(EXCHANGES["adopt-after-registration"]["response"])
    assert after["outcome"] == "accepted"
    adopt = json.loads(EXCHANGES["adopt-after-registration"]["request"])["request"]
    registered = _envelope("publish-host-manifest")["request"]
    assert (adopt["principal"], adopt["epoch"], adopt["operation"]) == (
        registered["principal"],
        registered["epoch"],
        "adopt",
    )


def test_the_fixture_carries_no_private_key_material():
    text = FIXTURE.read_text()
    assert "PRIVATE KEY" not in text and "Bearer" not in text
