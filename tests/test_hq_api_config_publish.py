"""Fleet config publication on the api route (bh-ww127d, hq-lifecycle-port gap G8).

``/config/{plan,apply}`` of hq-service v0.1.14 against an in-process stub: what bh refuses
before any request, what it refuses before the apply, and what it reports when a reply is lost.
No live service is called; every key and secret here is a planted dummy.
"""

from __future__ import annotations

import base64
import json
import stat
import subprocess
import time

import httpx
import pytest
from typer.testing import CliRunner

from beadhive import hq_authority_enforce, hq_control_plane, hq_trust_profile
from beadhive.cli import app
from beadhive.hq_api_operator import signer as operator_signer
from beadhive.hq_port import HqOutcomeUnknown, HqRefused, HqUnavailable
from beadhive.hq_service_adapter import (
    MAX_CONFIG_REPLY,
    PLAN_WINDOW_S,
    PREFIX,
    HqServiceAdapter,
    PublicationStore,
    Stored,
    adapter_from_config,
    operator_route,
)
from beadhive.hq_sql_signatures import AUTHORITY_DOMAIN, canonical
from beadhive.modules.config.domain.ports import FleetConfigDocument
from test_hq_api_route_plane import (
    AUTHORITY,
    FLEET_YAML,
    _verify,
    api_host,
    config_body,
    no_sql,
    service,
)

__all__ = ["api_host", "no_sql", "service"]  # fixtures of the api route tests

PUBLICATION = "0f7a1c2e-5b3d-4e8a-9c1f-2a4b6c8d0e1f"
AFTER = "after0123456789abcdef"
CHANGED = FLEET_YAML.replace("delimiter: '/'", "delimiter: '-'")


class ConfigStub:
    """The two publication routes and the two reads they are confirmed with."""

    def __init__(self):
        self.documents = [("fleet.yaml", FLEET_YAML)]
        self.config_head, self.authority_head = "head-1", "auth-9"
        self.signature_needed = False
        self.fenced: list = []
        self.lost: list = []  # per apply: "committed" | "dropped" | "garbage" | "huge"
        self.plan_answer = None  # an httpx.Response instead of a plan
        self.apply_answer = None
        self.calls: list = []
        self.committed_body = None

    def authority(self):
        record = {**AUTHORITY["record"], "config_head": self.config_head}
        return {**AUTHORITY, "head": self.authority_head, "record": record}

    def error(self, status, code, reason, retryable=False):
        return httpx.Response(
            status,
            json={
                "error": {
                    "code": code,
                    "message": code,
                    "retryable": retryable,
                    "details": {"reason": reason},
                }
            },
        )

    def __call__(self, request):
        path = request.url.path.removeprefix(PREFIX)
        self.calls.append((request.method, path, request.content))
        if path == "/authority":
            return httpx.Response(200, json=self.authority())
        if path == "/config":
            body = config_body(self.documents)
            return httpx.Response(200, json={**body, "authority": self.authority()})
        body = json.loads(request.content)
        if path == "/config/plan":
            return self.plan_answer or self._plan(body)
        assert path == "/config/apply"
        return self.apply_answer or self._apply(request.content, body)

    def _plan(self, body):
        if body["expected_config_head"] != self.config_head:
            moved = f"the config head is {self.config_head[:12]}, not the expected_config_head"
            return self.error(409, "stale_revision", moved, retryable=True)
        publish = [(d["path"], d["content"]) for d in body["documents"]] != self.documents
        after = AFTER if publish else self.config_head
        record = {"revision": 8, "config_head": after}
        signing = base64.b64encode(AUTHORITY_DOMAIN + canonical(record, limit=1 << 20))
        return httpx.Response(
            200,
            json={
                "outcome": "planned",
                "revision": self.authority_head,
                "config_head": self.config_head,
                "config_head_after": after,
                "record": record,
                "signing_input": signing.decode(),
                "issued_at": 100,
                "expires_at": 1000,
                "signature_needed": self.signature_needed,
                "summary": {"fenced": self.fenced},
                "config_publication": {
                    "publish": publish,
                    "publication_id": PUBLICATION if publish else "",
                },
            },
        )

    def _commit(self, raw, body):
        if raw == self.committed_body:
            if body.get("signature"):
                return httpx.Response(200, json={"outcome": "replayed", "revision": "auth-10"})
            moved = f"the config head is {self.config_head[:12]}, not the expected_config_head"
            return self.error(409, "stale_revision", moved, retryable=True)
        if body["expected_config_head"] != self.config_head:
            moved = f"the config head is {self.config_head[:12]}, not the expected_config_head"
            return self.error(409, "stale_revision", moved, retryable=True)
        self.documents = [(d["path"], d["content"]) for d in body["documents"]]
        self.config_head, self.authority_head = AFTER, "auth-10"
        self.committed_body = raw
        return httpx.Response(200, json={"outcome": "accepted", "revision": "auth-10"})

    def _apply(self, raw, body):
        lost = self.lost.pop(0) if self.lost else None
        if lost == "dropped":
            raise httpx.ReadTimeout("planted")
        answer = self._commit(raw, body)
        if lost == "committed":
            raise httpx.ReadTimeout("planted")
        if lost == "garbage":
            return httpx.Response(200, content=b"<html>planted</html>")
        if lost == "huge":
            return httpx.Response(200, content=b" " * (MAX_CONFIG_REPLY + 1))
        return answer

    def sent(self, path):
        return [content for _, called, content in self.calls if called == path]


@pytest.fixture
def stub():
    return ConfigStub()


@pytest.fixture
def home(api_host, stub, monkeypatch):
    def port(host_config):
        return adapter_from_config(
            host_config, verifier=_verify, transport=httpx.MockTransport(stub)
        )

    monkeypatch.setattr(hq_control_plane, "_api_port", port)
    return api_host[0]


def _publications(home):
    return sorted((home / "state" / "hq-publications").glob("*"))


def _publish(content=CHANGED, head="head-1"):
    store = hq_control_plane.control_plane().config_store()
    return store.publish_snapshot(
        (FleetConfigDocument("fleet.yaml", content),), expected_revision=head
    )


def test_one_changed_key_is_published_and_read_back(home, stub):
    snapshot = _publish()
    assert snapshot.commit_revision == AFTER
    assert [d.content for d in snapshot.documents if d.path == "fleet.yaml"] == [CHANGED]
    plan = json.loads(stub.sent("/config/plan")[0])
    assert plan["expected_config_head"] == "head-1" and "can_sign" not in plan
    assert [d["path"] for d in plan["documents"]] == ["fleet.yaml", "fleet.json"]
    assert "signature" not in json.loads(stub.sent("/config/apply")[0])
    assert _publications(home) == []


def test_config_set_on_an_api_host_publishes_over_the_route(home, stub):
    result = CliRunner().invoke(app, ["config", "set", "delimiter", "-", "--scope", "fleet"])
    assert result.exit_code == 0, result.output
    assert "delimiter: '-'" in stub.documents[0][1] or "delimiter: -" in stub.documents[0][1]


def test_config_routes_present_the_operator_certificate():
    assert operator_route("POST", "/config/plan") and operator_route("POST", "/config/apply")
    assert not operator_route("GET", "/config")


def test_a_needed_signature_is_refused_before_the_apply(home, stub):
    stub.signature_needed = True
    with pytest.raises(HqRefused, match="nothing was changed.*BH_HQ_ROUTE=sql"):
        _publish()
    assert stub.sent("/config/apply") == [] and stub.documents == [("fleet.yaml", FLEET_YAML)]
    assert _publications(home) == []


def test_a_signer_signs_the_record_the_plan_names(tmp_path, stub):
    key = tmp_path / "planted-operator-key"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "planted", "-f", str(key)],
        check=True,
    )
    stub.signature_needed = True
    adapter = _adapter(tmp_path, stub)
    result = adapter.publish_config(
        (FleetConfigDocument("fleet.yaml", CHANGED),),
        expected_revision="head-1",
        signer=operator_signer(key),
        deadline=time.monotonic() + 30,
    )
    assert result["outcome"] == "accepted"
    assert json.loads(stub.sent("/config/plan")[0])["can_sign"] is True
    signature = json.loads(stub.sent("/config/apply")[0])["signature"]
    assert len(base64.b64decode(signature, validate=True)) == 64  # Ed25519


def test_a_signing_input_that_is_not_the_record_is_refused_unsigned(tmp_path, stub):
    planned = stub._plan({"expected_config_head": "head-1", "documents": []}).json()
    stub.plan_answer = httpx.Response(200, json={**planned, "signing_input": "cGxhbnRlZA=="})

    def never(record):
        raise AssertionError("signed a record that does not match its signing input")

    with pytest.raises(HqUnavailable, match="signing_input"):
        _adapter(tmp_path, stub).publish_config(
            (FleetConfigDocument("fleet.yaml", CHANGED),),
            expected_revision="head-1",
            signer=never,
            deadline=time.monotonic() + 30,
        )
    assert stub.sent("/config/apply") == []


@pytest.mark.parametrize(
    "extra",
    [
        "otel:\n  token: planted-dummy-value\n",
        "note: https://user:planted-dummy-value@host.invalid/x\n",
        "  route: api\n",
    ],
    ids=["secret-key", "credential-uri", "host-only"],
)
def test_secret_and_host_only_values_send_nothing_and_are_not_printed(home, stub, extra):
    with pytest.raises(hq_control_plane.ControlPlaneError, match="nothing was sent") as raised:
        _publish(CHANGED + extra)
    assert "planted-dummy-value" not in str(raised.value)
    assert [call for call in stub.calls if call[0] == "POST"] == []


def test_the_service_refusal_of_a_document_is_shown(home, stub):
    stub.plan_answer = stub.error(400, "config_invalid", "fleet.yaml is outside the YAML allowed")
    with pytest.raises(HqRefused, match="config_invalid.*outside the YAML allowed"):
        _publish()
    assert stub.sent("/config/apply") == []


def test_a_head_someone_else_published_is_refused_before_any_request(home, stub):
    with pytest.raises(hq_control_plane.ControlPlaneError, match="read it|Read it"):
        _publish(head="head-0")
    assert [call for call in stub.calls if call[0] == "POST"] == []


def test_a_pinned_head_behind_the_latest_names_the_rebind(home, stub):
    stub.plan_answer = stub.error(409, "stale_revision", "the config head is another")
    with pytest.raises(HqRefused, match="bh hq authority rebind"):
        _publish()


def test_a_service_without_the_route_says_so_and_applies_nothing(home, stub):
    stub.plan_answer = httpx.Response(404, json={"error": "no such route"})
    with pytest.raises(HqUnavailable, match="v0.1.14.*nothing was applied"):
        _publish()
    assert stub.sent("/config/apply") == []


def test_a_non_json_plan_reply_applies_nothing(home, stub):
    stub.plan_answer = httpx.Response(200, content=b"<html>planted</html>")
    with pytest.raises(HqUnavailable, match="non-JSON.*nothing was applied"):
        _publish()
    assert stub.sent("/config/apply") == []


def test_a_definite_refusal_of_the_apply_removes_the_body(home, stub):
    stub.apply_answer = stub.error(409, "plan_expired", "the plan outlived its window")
    with pytest.raises(HqRefused, match="plan_expired"):
        _publish()
    assert len(stub.sent("/config/apply")) == 1 and _publications(home) == []


def test_fenced_frames_are_printed_before_the_apply(home, stub, capsys):
    stub.fenced = [{"frame_id": "frame-1", "slot": "active", "prefix": "bh", "reason": "revision"}]
    stub.apply_answer = stub.error(409, "plan_expired", "stopped at the apply")
    with pytest.raises(HqRefused):
        _publish()
    err = capsys.readouterr().err
    assert "frame frame-1 (active) on hive bh: revision" in err
    assert "bh hq authority rebind --frame" in err


@pytest.mark.parametrize("signed", [True, False], ids=["replayed", "confirmed-by-read"])
@pytest.mark.parametrize("lost", ["committed", "garbage", "huge"])
def test_a_lost_or_unreadable_reply_of_a_committed_apply(tmp_path, stub, signed, lost):
    stub.lost = [lost]
    result = _adapter(tmp_path, stub).publish_config(
        (FleetConfigDocument("fleet.yaml", CHANGED),),
        expected_revision="head-1",
        signer=(lambda record: "planted-signature") if signed else None,
        deadline=time.monotonic() + 30,
    )
    assert result["outcome"] == ("replayed" if signed else "confirmed")
    assert len(set(stub.sent("/config/apply"))) == 1  # the same bytes every time
    assert not list((tmp_path / "publications").glob("*"))


def test_an_unresolved_apply_is_unknown_and_keeps_an_owner_only_body(home, stub):
    stub.lost = ["dropped"] * 3
    with pytest.raises(hq_control_plane.ControlPlaneError) as raised:
        _publish()
    message = str(raised.value)
    assert PUBLICATION in message and "outcome is unknown" in message
    assert "bh config get" in message
    [kept] = _publications(home)
    assert kept.name == f"{PUBLICATION}.json"
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert stat.S_IMODE(kept.parent.stat().st_mode) == 0o700


def test_a_body_that_cannot_be_stored_stops_before_the_apply(tmp_path, stub):
    (tmp_path / "publications").write_text("a file where the directory belongs")
    with pytest.raises(HqUnavailable, match="could not be stored"):
        _adapter(tmp_path, stub).publish_config(
            (FleetConfigDocument("fleet.yaml", CHANGED),),
            expected_revision="head-1",
            deadline=time.monotonic() + 30,
        )
    assert stub.sent("/config/apply") == []


def test_each_send_gets_only_its_share_of_the_deadline(tmp_path, stub):
    given = []

    def record(request):
        if request.url.path.endswith("/config/apply"):
            given.append(int(request.headers["X-Beadhive-Deadline-Ms"]))
        return stub(request)

    stub.lost = ["dropped"] * 3
    with pytest.raises(HqOutcomeUnknown):
        _adapter(tmp_path, record).publish_config(
            (FleetConfigDocument("fleet.yaml", CHANGED),),
            expected_revision="head-1",
            deadline=time.monotonic() + 400,
        )
    # A share of 400 s, not all of it: the resends and the comparison keep theirs.
    assert len(given) == 3 and given[0] <= 100_000


# -- recover_publication ------------------------------------------------------------------


def _adapter(tmp_path, stub, clock=lambda: 1000.0):
    client = httpx.Client(transport=httpx.MockTransport(stub), base_url="http://hq")
    return HqServiceAdapter(
        client,
        verifier=_verify,
        clock=clock,
        publication_store=lambda: PublicationStore(tmp_path / "publications"),
    )


def _stored(tmp_path, saved_at=1000.0):
    body = {
        "documents": [{"path": "fleet.yaml", "content": CHANGED}],
        "expected_config_head": "head-1",
    }
    store = PublicationStore(tmp_path / "publications")
    store.save(Stored(PUBLICATION, "head-1", saved_at, json.dumps(body)))
    return store


def _recover(adapter):
    return adapter.recover_publication(
        PUBLICATION, expected_revision="head-1", deadline=time.monotonic() + 30
    )


def test_recover_sends_a_stored_body_inside_the_plan_window(tmp_path, stub):
    store = _stored(tmp_path)
    assert _recover(_adapter(tmp_path, stub))["outcome"] == "accepted"
    assert store.load(PUBLICATION) is None and stub.config_head == AFTER


@pytest.mark.parametrize("damage", ["missing", "truncated"])
def test_recover_without_a_readable_body_is_unknown_and_sends_nothing(tmp_path, stub, damage):
    if damage == "truncated":
        path = _stored(tmp_path).path(PUBLICATION)
        path.write_text(path.read_text()[:40])
    with pytest.raises(HqOutcomeUnknown, match="missing or unreadable"):
        _recover(_adapter(tmp_path, stub))
    assert stub.calls == []


@pytest.mark.parametrize("committed", [True, False])
def test_recover_after_the_plan_window_only_compares(tmp_path, stub, committed):
    store = _stored(tmp_path)
    if committed:
        stub.documents = [("fleet.yaml", CHANGED)]
    adapter = _adapter(tmp_path, stub, clock=lambda: 1000.0 + PLAN_WINDOW_S)
    if committed:
        assert _recover(adapter)["outcome"] == "confirmed"
        assert store.load(PUBLICATION) is None
    else:
        with pytest.raises(HqOutcomeUnknown, match="older than 15 minutes.*not the one it"):
            _recover(adapter)
        assert store.load(PUBLICATION) is not None
    assert stub.sent("/config/apply") == []


def test_recover_after_the_plan_window_says_when_the_config_was_not_read(tmp_path):
    stub = _BoundButUnreadable()
    stub.committed_body = b"planted"  # the reads fail from the start
    store = _stored(tmp_path)
    adapter = _adapter(tmp_path, stub, clock=lambda: 1000.0 + PLAN_WINDOW_S)
    with pytest.raises(HqOutcomeUnknown) as raised:
        _recover(adapter)
    assert "could not be read" in str(raised.value)
    assert "not the one it carried" not in str(raised.value)
    assert store.load(PUBLICATION) is not None and stub.sent("/config/apply") == []


def test_recover_refused_on_resend_is_not_reported_as_nothing_written(tmp_path, stub):
    store = _stored(tmp_path)
    stub.apply_answer = stub.error(409, "stale_revision", "the config head moved")
    with pytest.raises(HqOutcomeUnknown, match="stale_revision.*on a resend"):
        _recover(_adapter(tmp_path, stub))
    assert store.load(PUBLICATION) is not None


# -- refusals that can follow the config commit ---------------------------------------------


class _CommittedUnbound(ConfigStub):
    """The config commits, the authority does not: the apply is refused and the reads still
    serve the authority's own head, while the plan judges against the latest one."""

    def __init__(self, code, retryable, ours=True):
        super().__init__()
        self.code, self.retryable, self.ours, self.latest = code, retryable, ours, None

    def _plan(self, body):
        if self.latest is None:
            return super()._plan(body)
        moved = f"the config head is {self.latest[:12]}, not the expected_config_head head-1"
        return self.error(409, "stale_revision", moved, retryable=True)

    def _apply(self, raw, body):
        self.latest = AFTER if self.ours else "someoneelses0000"
        return self.error(409, self.code, "planted", retryable=self.retryable)


REFUSALS = [("stale_revision", True), ("working_set_dirty", False)]


@pytest.mark.parametrize("code, retryable", REFUSALS)
def test_a_refusal_after_the_config_commit_says_it_is_committed(tmp_path, code, retryable):
    stub = _CommittedUnbound(code, retryable)
    with pytest.raises(HqOutcomeUnknown) as raised:
        _publish_through(tmp_path, stub)
    message = str(raised.value)
    assert f"IS committed (config head {AFTER})" in message and code in message
    assert "bh hq authority rebind" in message and "nothing was" not in message.lower()
    assert len(stub.sent("/config/apply")) == 1
    assert not list((tmp_path / "publications").glob("*"))


class _BoundButUnreadable(ConfigStub):
    """The config commits and binds, then the reads of it fail."""

    def __call__(self, request):
        if self.committed_body is not None and request.url.path.endswith("/config"):
            self.calls.append((request.method, "/config", request.content))
            return self.error(503, "unavailable", "planted", retryable=True)
        return super().__call__(request)


def test_a_committed_publication_with_an_unreadable_binding_is_not_called_unbound(tmp_path):
    stub = _BoundButUnreadable()
    stub.lost = ["committed"]
    with pytest.raises(HqOutcomeUnknown) as raised:
        _publish_through(tmp_path, stub)
    message = str(raised.value)
    assert f"IS committed (config head {AFTER})" in message
    assert "could not be read" in message and "not bound" not in message
    assert len(stub.sent("/config/apply")) == 2


@pytest.mark.parametrize("code, retryable", REFUSALS)
def test_a_refusal_over_a_head_that_moved_elsewhere_cannot_tell(tmp_path, code, retryable):
    with pytest.raises(HqOutcomeUnknown, match="cannot be told.*|.*rebind") as raised:
        _publish_through(tmp_path, _CommittedUnbound(code, retryable, ours=False))
    assert "cannot be told" in str(raised.value) and "IS committed" not in str(raised.value)


@pytest.mark.parametrize("code, retryable", REFUSALS)
def test_a_refusal_over_an_unmoved_head_changed_nothing(tmp_path, stub, code, retryable):
    stub.apply_answer = stub.error(409, code, "planted", retryable=retryable)
    with pytest.raises(HqRefused, match="Nothing was changed.*bh hq authority rebind"):
        _publish_through(tmp_path, stub)
    assert len(stub.sent("/config/apply")) == 1
    assert not list((tmp_path / "publications").glob("*"))


def _publish_through(tmp_path, stub, documents=None):
    return _adapter(tmp_path, stub).publish_config(
        documents or (FleetConfigDocument("fleet.yaml", CHANGED),),
        expected_revision="head-1",
        deadline=time.monotonic() + 30,
    )


def test_a_stale_plan_names_the_rebind(home, stub):
    stub.plan_answer = stub.error(409, "stale_revision", "the config head is x", retryable=True)
    with pytest.raises(HqRefused, match="bh hq authority rebind"):
        _publish()


def test_an_unchanged_snapshot_succeeds_twice_and_applies_nothing(home, stub):
    for _ in range(2):
        result = CliRunner().invoke(app, ["config", "set", "delimiter", "-", "--scope", "fleet"])
        assert result.exit_code == 0, result.output
    assert len(stub.sent("/config/apply")) == 1


# -- nothing reached the service --------------------------------------------------------------


@pytest.mark.parametrize("how", ["connect", "gateway-401", "gateway-403"])
def test_no_send_that_could_be_processed_is_not_unknown(tmp_path, stub, how):
    def answer(request):
        if not request.url.path.endswith("/config/apply"):
            return stub(request)
        if how == "connect":
            raise httpx.ConnectError("planted refused", request=request)
        return httpx.Response(int(how[-3:]), json={"error": "planted"})

    with pytest.raises(HqUnavailable, match="no apply reached hq-service"):
        _publish_through(tmp_path, answer)
    assert not list((tmp_path / "publications").glob("*"))


def test_a_refused_connect_after_a_lost_send_stays_unknown(tmp_path, stub):
    sends = []

    def answer(request):
        if not request.url.path.endswith("/config/apply"):
            return stub(request)
        sends.append(request)
        if len(sends) == 1:
            raise httpx.ReadTimeout("planted", request=request)
        raise httpx.ConnectError("planted refused", request=request)

    with pytest.raises(HqOutcomeUnknown):
        _publish_through(tmp_path, answer)


@pytest.mark.parametrize("how", ["loose", "symlink"])
def test_a_publication_directory_others_can_reach_is_refused(tmp_path, stub, how):
    directory = tmp_path / "publications"
    if how == "loose":
        directory.mkdir()
        directory.chmod(0o750)
    else:
        (tmp_path / "elsewhere").mkdir(mode=0o700)
        directory.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(HqUnavailable, match="mode 0700, not a symlink"):
        _publish_through(tmp_path, stub)
    assert stub.sent("/config/apply") == []
    assert PublicationStore(directory).load(PUBLICATION) is None


def test_recover_over_another_head_does_not_claim_nothing_was_written(tmp_path, stub):
    _stored(tmp_path)
    with pytest.raises(HqOutcomeUnknown, match="different config head") as raised:
        _adapter(tmp_path, stub).recover_publication(
            PUBLICATION, expected_revision="head-0", deadline=time.monotonic() + 30
        )
    assert "nothing was" not in str(raised.value).lower() and stub.calls == []


# -- the mode and profile verbs on this route --------------------------------------------------

VERBS = (
    "mode",
    "mode-signed",
    "mode-trusted",
    "profile",
    "profile-open",
    "profile-trusted",
    "profile-verified",
    "profile-attested",
)


@pytest.mark.parametrize("verb", sorted(VERBS))
def test_a_verb_given_a_key_is_refused_before_any_request(home, stub, tmp_path, verb):
    argv = ["hq", "authority", verb, "--confirm", "--operator-key", str(tmp_path / "no-such-key")]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code != 0 and "BH_HQ_ROUTE=sql" in result.output, result.output
    # Only the config read every command makes: the verb itself planned and applied nothing.
    assert [call for call in stub.calls if call[0] != "GET"] == []


@pytest.mark.parametrize("verb", [v for v in VERBS if "-" in v])
def test_a_signed_host_is_sent_to_sql_not_asked_for_a_key(home, stub, verb):
    result = CliRunner().invoke(app, ["hq", "authority", verb, "--confirm"])
    assert result.exit_code != 0 and "BH_HQ_ROUTE=sql" in result.output, result.output
    assert [call for call in stub.calls if call[0] != "GET"] == []


@pytest.mark.parametrize(
    "committed, known, verb",
    [
        ("", "attested", "profile-verified"),
        ("  trust_profile: open\n", "attested", "profile-verified"),
        ("  default_authority_mode: trusted\n", "", "mode-trusted"),
    ],
)
def test_the_learned_setting_check_alone_refuses_a_looser_value(
    home, stub, monkeypatch, committed, known, verb
):
    """The check alone: the config reads that would learn the committed value first are patched
    out. A real trusted host takes that value on any read, so this is not what it does."""
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")  # a signed host is refused earlier
    monkeypatch.setattr(hq_authority_enforce, "fleet_trusted", lambda: False)
    if known:
        monkeypatch.setattr(hq_trust_profile, "current", lambda: known)
    recorded = []
    monkeypatch.setattr(hq_trust_profile, "record", lambda *a, **k: recorded.append(a))
    monkeypatch.setattr(
        hq_authority_enforce, "record_fleet_default", lambda *a, **k: recorded.append(a)
    )
    monkeypatch.setattr(hq_authority_enforce, "observe_fleet_default", lambda *a, **k: None)
    stub.documents = [("fleet.yaml", FLEET_YAML + committed)]
    result = CliRunner().invoke(app, ["hq", "authority", verb, "--confirm"])
    assert result.exit_code != 0 and "BH_HQ_ROUTE=sql" in result.output, result.output
    assert [call for call in stub.calls if call[0] != "GET"] == [] and recorded == []


def test_mode_signed_on_the_api_route_prints_no_git_hq_note(home, stub, monkeypatch):
    monkeypatch.setenv("BH_HQ_AUTHORITY_MODE", "trusted")  # a signed host needs the key
    stub.documents = [("fleet.yaml", FLEET_YAML + "  default_authority_mode: trusted\n")]
    result = CliRunner().invoke(app, ["hq", "authority", "mode-signed", "--confirm"])
    assert result.exit_code == 0, result.output
    assert "Git HQ" not in result.output and '"published": true' in result.output
