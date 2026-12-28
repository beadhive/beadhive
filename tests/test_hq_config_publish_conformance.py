"""hq-service v0.1.14 ``config-publish-*`` cases through the api route (bh-ww127d).

The stub answers with each case's own status, code, ``retryable``, reason and plan fields
(``fixtures/hq_service_contract/config_publish_v0.1.14``). Beside every case stands what bh
does with it. No live service is called.
"""

from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import httpx
import pytest

from beadhive import hq_control_plane
from beadhive.hq_port import HqError, HqRefused, HqUnavailable
from beadhive.hq_service_adapter import PREFIX, adapter_from_config
from beadhive.hq_sql_signatures import AUTHORITY_DOMAIN, canonical
from beadhive.modules.config.domain.ports import FleetConfigDocument
from test_hq_api_route_plane import AUTHORITY, api_host, config_body, no_sql, service

__all__ = ["api_host", "no_sql", "service"]  # fixtures of the api route tests

pytestmark = pytest.mark.reads_repo("tests/fixtures/hq_service_contract/config_publish_v0.1.14/**")

CASES = Path(__file__).parent / "fixtures/hq_service_contract/config_publish_v0.1.14"
PUBLICATION = "0f7a1c2e-5b3d-4e8a-9c1f-2a4b6c8d0e1f"
PLACEHOLDERS = {"$CONFIG_HEAD": "head-1", "$CONFIG_AFTER": "head-2", "$CONFIG_STALE": "head-0"}

#: What ``bh config set`` does with each case: bh passes no operator key on this route yet.
#: ``bh:...`` sends nothing; every other outcome applies nothing unless it says ``published``.
PUBLISH = "published"
UNCHANGED = "unchanged"  # nothing to publish: success, no apply
SIGNATURE = "operator_signature_required"  # refused by bh before the apply
INVALID = "config_invalid"  # the service's plan refusal
LOOSENS = "bh:loosens"  # refused by bh before any POST: it loosens trust
EXPECTED = {
    "apply-adds-and-removes": "bh:refused",
    "apply-base-mismatch": SIGNATURE,
    "apply-changed-documents": SIGNATURE,
    "apply-plan-expired": SIGNATURE,
    "apply-replay": SIGNATURE,
    "apply-service-opt-in-off": SIGNATURE,
    "apply-signed": SIGNATURE,
    "apply-stale-config-head": SIGNATURE,
    "apply-unsigned": SIGNATURE,
    "apply-unsigned-cannot-sign-itself": SIGNATURE,
    "apply-unsigned-cannot-trust-itself": LOOSENS,
    "apply-wrong-key": SIGNATURE,
    "beadyard-changed": INVALID,
    "credential-uri": "bh:refused",
    "drops-held-host": "manifest_in_use",
    "fenced-removed": SIGNATURE,
    "fenced-requires": LOOSENS,
    "fenced-revision": SIGNATURE,
    "fenced-trusted-removed": PUBLISH,
    "fenced-trusted-revision": PUBLISH,
    "fleet-does-not-project": "bh:refused",
    "fleet-json-duplicate-key": INVALID,
    "fleet-json-stale": INVALID,
    "fleet-json": SIGNATURE,
    "hive-anchor": "bh:refused",
    "hive-comment": "bh:refused",
    "hive-custom-tag": "bh:refused",
    "hive-multi-document": "bh:refused",
    "hive-not-a-mapping": "bh:refused",
    "hive-secret-key": "bh:refused",
    "hive-timestamp": "bh:refused",
    "host-not-a-manifest": "bh:refused",
    "host-wrong-id": "bh:refused",
    "invalid-duplicate-path": "bh:refused",
    "invalid-empty": "bh:refused",
    "invalid-missing-base": INVALID,
    "invalid-path-hive-flat": "bh:refused",
    "invalid-path-host-dotted": "bh:refused",
    "invalid-path-workspace-bare": "bh:refused",
    "invalid-path": "bh:refused",
    "no-fleet": "bh:refused",
    "plan-fences-nothing": SIGNATURE,
    "plan-signed": SIGNATURE,
    "secret-key": "bh:refused",
    "stale-base": "stale_revision",
    "trusted-unsigned": PUBLISH,
    "unchanged-documents-not-rejudged": "bh:refused",
    "unchanged": UNCHANGED,
    "workspace-changed": INVALID,
    "wrong-scope": "unavailable",
}

#: The apply of each case a signing operator reaches, through the adapter with a signer.
SIGNED_APPLY = {
    "apply-adds-and-removes": PUBLISH,
    "apply-base-mismatch": "plan_mismatch",
    "apply-changed-documents": "operator_signature_invalid",
    "apply-plan-expired": "plan_expired",
    "apply-replay": "replayed",
    "apply-service-opt-in-off": "operator_apply_disabled",
    "apply-signed": PUBLISH,
    "apply-stale-config-head": "stale_revision",
    "apply-wrong-key": "operator_signature_invalid",
    "fleet-json": PUBLISH,
    "unchanged-documents-not-rejudged": PUBLISH,
    "unchanged": UNCHANGED,
}


def load(name):
    return json.loads((CASES / f"config-publish-{name}.json").read_text(encoding="utf-8"))


def substituted(value):
    text = json.dumps(value)
    placeholders = dict(PLACEHOLDERS)
    body = (value.get("plan") or {}).get("expect", {}).get("body", {})
    if body.get("config_publication", {}).get("publish") is False:
        placeholders["$CONFIG_AFTER"] = placeholders["$CONFIG_HEAD"]  # nothing is committed
    for placeholder, real in placeholders.items():
        text = text.replace(placeholder, real)
    return json.loads(text)


def refused(expect):
    error = {
        "code": expect["code"],
        "message": expect["code"],
        "retryable": expect["retryable"],
        "details": {"reason": expect["reason"]},
    }
    return httpx.Response(expect["status"], json={"error": error})


class CaseStub:
    """One case's service: its committed config, its plan answer and its apply answer."""

    def __init__(self, case):
        self.case = substituted(case)
        config = (self.case["given"].get("config") or {}).get("documents") or []
        self.documents = [(d["path"], d["content"]) for d in config]
        self.config_head = "head-1"
        self.sends: list = []  # (path, content) of every POST
        self.lose_first_reply = bool((self.case.get("apply") or {}).get("twice"))

    def authority(self):
        return {**AUTHORITY, "record": {**AUTHORITY["record"], "config_head": self.config_head}}

    def __call__(self, request):
        path = request.url.path.removeprefix(PREFIX)
        if path == "/authority":
            return httpx.Response(200, json=self.authority())
        if path == "/config":
            body = config_body(self.documents)
            return httpx.Response(200, json={**body, "authority": self.authority()})
        self.sends.append((path, request.content))
        body = json.loads(request.content)
        if path == "/config/plan":
            return self.plan()
        # The plan-only cases have no apply of their own: the service accepts theirs.
        apply = self.case.get("apply") or {"expect": {"outcome": "accepted"}}
        expect = apply["expect"]
        if "code" in expect:
            return refused(expect)
        sent = [(d["path"], d["content"]) for d in body["documents"]]
        self.documents, self.config_head = sent, "head-2"
        if self.lose_first_reply:
            self.lose_first_reply = False
            raise httpx.ReadTimeout("planted")
        replayed = apply.get("twice")
        outcome = "replayed" if replayed else "accepted"
        return httpx.Response(200, json={"outcome": outcome, "revision": "auth-10"})

    def plan(self):
        expect = self.case["plan"]["expect"]
        if "code" in expect:
            return refused(expect)
        planned = dict(expect["body"])
        publication = dict(planned["config_publication"])
        publication["publication_id"] = PUBLICATION if publication["publish"] else ""
        record = {"revision": 8, "config_head": planned["config_head_after"]}
        signing = base64.b64encode(AUTHORITY_DOMAIN + canonical(record, limit=1 << 20))
        return httpx.Response(
            200,
            json={
                **planned,
                "outcome": "planned",
                "revision": "auth-9",
                "config_publication": publication,
                "record": record,
                "signing_input": signing.decode(),
                "issued_at": 100,
            },
        )

    def posted(self, path):
        return [content for called, content in self.sends if called == path]


def documents_of(case):
    body = json.loads(substituted(case)["plan"]["body"])
    return tuple(FleetConfigDocument(d["path"], d["content"]) for d in body["documents"])


@pytest.fixture
def serve(api_host, monkeypatch):
    def install(stub):
        def port(host_config):
            return adapter_from_config(
                host_config, verifier=lambda _m, p: p, transport=httpx.MockTransport(stub)
            )

        monkeypatch.setattr(hq_control_plane, "_api_port", port)
        return hq_control_plane.control_plane()

    return install


def test_every_case_has_an_expected_outcome():
    names = {p.stem.removeprefix("config-publish-") for p in CASES.glob("*.json")}
    assert names == set(EXPECTED)
    signing = {n for n in names if (load(n).get("apply") or {}).get("sign") not in (None, "none")}
    assert signing == set(SIGNED_APPLY)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_bh_publication_of_each_case(serve, name):
    case, expected = load(name), EXPECTED[name]
    stub = CaseStub(case)
    store = serve(stub).config_store()
    if expected in (PUBLISH, UNCHANGED):
        store.publish_snapshot(documents_of(case), expected_revision="head-1")
        assert len(stub.posted("/config/apply")) == (1 if expected == PUBLISH else 0)
        return
    with pytest.raises((HqError, hq_control_plane.ControlPlaneError)) as raised:
        store.publish_snapshot(documents_of(case), expected_revision="head-1")
    assert stub.posted("/config/apply") == []
    message = str(raised.value)
    if expected == LOOSENS:
        assert stub.sends == [] and "loosens trust" in message
        return
    if expected == "bh:refused":
        assert stub.sends == [] and "nothing was sent" in message
        return
    assert len(stub.posted("/config/plan")) == 1
    if expected == "unavailable":
        assert isinstance(raised.value, HqUnavailable) and "nothing was applied" in message
        return
    assert isinstance(raised.value, HqRefused) and raised.value.code == expected
    if expected == "stale_revision":
        assert "bh hq authority rebind" in message


@pytest.mark.parametrize("name", sorted(SIGNED_APPLY))
def test_signed_publication_of_each_signed_case(serve, api_host, name):
    case, expected = load(name), SIGNED_APPLY[name]
    stub = CaseStub(case)
    port = serve(stub).port

    def publish():
        return port.publish_config(
            documents_of(case),
            expected_revision="head-1",
            signer=lambda _record: "planted-signature",
            deadline=time.monotonic() + 30,
        )

    kept = api_host[0] / "state" / "hq-publications"
    if expected in (PUBLISH, UNCHANGED, "replayed"):
        outcome = publish()["outcome"]
        assert outcome == {PUBLISH: "accepted"}.get(expected, expected)
        assert bool(stub.posted("/config/apply")) == (expected != UNCHANGED)
    else:
        with pytest.raises(HqRefused) as raised:
            publish()
        assert raised.value.code == expected
        assert len(stub.posted("/config/apply")) == 1  # a refusal is never resent
        if expected == "stale_revision":
            assert "Nothing was changed" in str(raised.value)
            assert "bh hq authority rebind" in str(raised.value)
    assert not list(kept.glob("*"))
