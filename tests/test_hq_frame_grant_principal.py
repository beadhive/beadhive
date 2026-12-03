"""A frame's session principal is the one hq-service registered, never one re-derived from the
current grant (bh-fkuzyn).

hq-service v0.1.9 (bh-hq-2n6v) mints a frame's principal once, at admission, and resolves it from
``hq_principal_registry`` by the full incarnation key; a ``rebind --frame`` moves the grant's
``config_revision`` (which ``sql_principal`` hashes) but not that name. So after such a rebind the
eligibility ``principal`` differs from what the grant derives, and the frame must take it as
served once it is bound to the verified grant: same frame, same signed grant (holder included),
same epoch, the route's signer is the granted key, and (v0.1.9's route carries it) the route's
instance is the grant's.

The eligibility bodies are the three released shapes of ``store/reads.go`` ``EligibilityRead``:
v0.1.7 and v0.1.8 (route ``{carrier, signer_fingerprint}``, principal = the derived name) and
v0.1.9 (route adds ``instance_ref``, principal = the registered name). Pure dict payloads: no
keys, no network, no clock.
"""

from __future__ import annotations

import copy

import pytest

from beadhive.heartbeat_diagnostics import safe_message
from beadhive.hq_frame_grant import frame_grant
from beadhive.hq_port import HqRefused, HqUnavailable
from beadhive.hq_rebind_principal import principal_of

FRAME = "frame-a"
SIGNER = "SHA256:" + "k" * 43
OTHER_SIGNER = "SHA256:" + "o" * 43
AUTHORITY = {
    "frame_id": FRAME,
    "holder_identity": "host-a",
    "instance_ref": "inst-host-a",
    "key_fingerprint": SIGNER,
    "epoch": 3,
    "audience": "yard",
    "config_revision": "cfg-2",  # rebound: the incarnation registered under cfg-1
    "candidate_expires_at": None,
}
#: The name the incarnation was minted under (its grant at admission, on cfg-1), and the one the
#: rebound grant derives now.
REGISTERED = principal_of({**AUTHORITY, "config_revision": "cfg-1"})
DERIVED = principal_of(AUTHORITY)


def _body(shape: str, **changes) -> dict:
    """The adapter's ``read_eligibility`` result (the body plus its verified authority) as an
    hq-service of ``shape`` serves it for the rebound grant."""
    active = {"authority": dict(AUTHORITY), "state": "active", "public_key": "ssh-ed25519 x"}
    route = {"carrier": "service", "signer_fingerprint": SIGNER}
    if shape == "v0.1.9":
        route["instance_ref"] = AUTHORITY["instance_ref"]
    body = {
        "head": "auth-head",
        "config_head": "cfg-head",
        "frame_id": FRAME,
        "active": active,
        # v0.1.7 / v0.1.8 re-derive the name from the current grant; v0.1.9 reads the registry.
        "principal": REGISTERED if shape == "v0.1.9" else DERIVED,
        "epoch": AUTHORITY["epoch"],
        "route": route,
        "liveness": None,
        "release": None,
        "authority": {
            "head": "auth-head",
            "record": {"state": {"frames": {FRAME: {"active": copy.deepcopy(active)}}}},
        },
    }
    body.update(changes)
    return body


def test_the_rebound_frame_takes_the_registered_principal_from_v0_1_9():
    assert REGISTERED != DERIVED  # the rebind moved the derived name
    grant = frame_grant(_body("v0.1.9"), FRAME)
    assert grant.route.principal == grant.anchor.principal == REGISTERED
    assert (grant.anchor.frame, grant.anchor.holder, grant.anchor.instance) == (
        FRAME,
        "host-a",
        "inst-host-a",
    )
    assert (grant.anchor.epoch, grant.anchor.carrier) == (3, "service")
    assert grant.route.signer_fingerprint == SIGNER


@pytest.mark.parametrize("shape", ["v0.1.7", "v0.1.8"])
def test_an_older_service_still_serves_the_derived_name_and_is_accepted(shape):
    """No ``instance_ref`` on the route: the signer alone binds it, as before bh-fkuzyn."""
    grant = frame_grant(_body(shape), FRAME)
    assert grant.route.principal == DERIVED


def test_the_principal_is_not_required_to_be_the_derived_one():
    """The pre-bh-fkuzyn check (``principal == sql_principal(grant)``) is gone: any registered
    name bound to the grant's incarnation is taken."""
    other = "frame_" + "0123456789abcdef0123"
    assert frame_grant(_body("v0.1.9", principal=other), FRAME).route.principal == other


@pytest.mark.parametrize("shape", ["v0.1.7", "v0.1.8"])
def test_an_older_service_naming_another_than_the_derived_principal_is_unavailable(shape):
    """A route without ``instance_ref`` is not registry-bound: the name stays the derived one,
    exactly as before bh-fkuzyn, so an older service cannot hand over another name."""
    with pytest.raises(HqUnavailable, match="incarnation"):
        frame_grant(_body(shape, principal=REGISTERED), FRAME)


@pytest.mark.parametrize("shape", ["v0.1.7", "v0.1.8", "v0.1.9"])
def test_a_null_route_is_an_unprovisioned_principal(shape):
    with pytest.raises(HqRefused) as refused:
        frame_grant(_body(shape, route=None), FRAME)
    assert refused.value.code == "unprovisioned_principal"


@pytest.mark.parametrize("shape", ["v0.1.7", "v0.1.8", "v0.1.9"])
def test_a_route_signed_by_another_key_is_an_identity_mismatch(shape):
    body = _body(shape)
    body["route"]["signer_fingerprint"] = OTHER_SIGNER
    with pytest.raises(HqRefused) as refused:
        frame_grant(body, FRAME)
    assert refused.value.code == "identity_mismatch"
    assert "signer" in str(refused.value)


def test_a_v0_1_9_route_of_another_instance_is_an_identity_mismatch():
    body = _body("v0.1.9")
    body["route"]["instance_ref"] = "inst-host-a-old"
    with pytest.raises(HqRefused) as refused:
        frame_grant(body, FRAME)
    assert refused.value.code == "identity_mismatch"
    assert "instance" in str(refused.value)


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"epoch": 4}, "incarnation"),  # another epoch's principal
        ({"principal": None}, "no frame principal"),
        ({"principal": "frame_ABCDEF0123456789abcd"}, "no frame principal"),
        ({"principal": "frame_0123456789abcdef012"}, "no frame principal"),
        ({"principal": "../frame_0123456789abcdef0123"}, "no frame principal"),
        ({"frame_id": "frame-b"}, "this frame's"),
    ],
)
def test_a_principal_not_bound_to_the_grant_is_unavailable(changes, match):
    with pytest.raises(HqUnavailable, match=match):
        frame_grant(_body("v0.1.9", **changes), FRAME)


def test_a_served_grant_of_another_holder_is_unavailable():
    """The holder binds through the grant: the served grant must be the signed one."""
    body = _body("v0.1.9")
    body["active"]["authority"]["holder_identity"] = "host-b"
    with pytest.raises(HqUnavailable, match="verified authority"):
        frame_grant(body, FRAME)


def test_a_signed_grant_of_another_frame_is_unavailable():
    body = _body("v0.1.9")
    body["active"]["authority"]["frame_id"] = "frame-b"
    body["authority"]["record"]["state"]["frames"][FRAME]["active"]["authority"]["frame_id"] = (
        "frame-b"
    )
    with pytest.raises(HqUnavailable, match="not this frame's"):
        frame_grant(body, FRAME)


def test_a_malformed_route_is_unavailable():
    with pytest.raises(HqUnavailable, match="malformed route"):
        frame_grant(_body("v0.1.9", route=["service"]), FRAME)


@pytest.mark.parametrize(
    "changes",
    [
        {"route": None},
        {"route": {"carrier": "service", "signer_fingerprint": OTHER_SIGNER}},
        {"route": {"carrier": "service", "signer_fingerprint": SIGNER, "instance_ref": "x"}},
        {"route": ["service"]},
        {"principal": None},
        {"epoch": 4},
    ],
)
def test_every_refusal_is_printed_whole_by_the_beat_diagnostics(changes):
    """The sender prints only allow-listed fixed messages; a new one would be withheld."""
    with pytest.raises((HqRefused, HqUnavailable)) as refused:
        frame_grant(_body("v0.1.9", **changes), FRAME)
    error = refused.value
    message = error.reason if isinstance(error, HqRefused) else str(error)
    assert safe_message(message) == message
