"""A key-less (unsigned) authority on ``hq.route: api``, in both host authority modes.

* bh-tat5i: a signed-mode host refuses an UNSIGNED hq-service authority with a message that
  names ``hq.authority_mode: trusted`` and the docs section, and learns nothing from it (the
  verifier unit tests are in ``test_hq_service_verifier``).
* bh-obx3g: a host pinned ``hq.authority_mode: trusted`` adopts the trusted fleet default from
  the config that unsigned authority binds, so ``bh hq authority join`` open-admits it with no
  hand-seeded ``hq-fleet-authority-mode.json``. What it learns this way counts only while the
  trusted pin holds.

The join runs end to end against the in-process fake hq-service of ``test_hq_api_join`` (its
SQL tripwires stay armed). The signed host uses the real response verifier.
"""

from __future__ import annotations

import json

import pytest

import test_hq_api_join as api_join
from beadhive import (
    config,
    hq_authority_enforce,
    hq_control_plane,
    hq_operator_settings,
)
from beadhive import fleet_roster as roster
from beadhive.hq_service_adapter import adapter_from_config
from beadhive.hq_service_verifier import ServiceResponseVerifier
from beadhive.modules.config.domain.ports import FleetConfigDocument, FleetConfigSnapshot

ae = hq_authority_enforce
# The fake hq-service, the SQL tripwires and the frame key of the route=api join suite.
service, tripwires, frame_key = api_join.service, api_join.tripwires, api_join.frame_key
UNSIGNED = ae.UNSIGNED_SIGNATURE


@pytest.fixture(autouse=True)
def _baseline(monkeypatch, tmp_path):
    for name in (ae.MODE_ENV, ae.ENFORCE_ENV, hq_operator_settings.ENV, "BH_CONFIG", "WS_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bh-home"))
    monkeypatch.setattr(ae, "_banner_emitted", False)
    ae.reset_cache()
    yield
    ae.reset_cache()


def _state_path():
    return config.home() / "state" / ae.FLEET_STATE


def _snapshot(default: str) -> FleetConfigSnapshot:
    fleet = f"schema_version: 1\nhq:\n  default_authority_mode: {default}\nmanaged_repos: []\n"
    return FleetConfigSnapshot(
        backend_identity="svc:hq",
        commit_revision="c" * 32,
        generation="g1",
        fetched_at=0.0,
        valid_until=3600.0,
        documents=(FleetConfigDocument("fleet.yaml", fleet),),
    )


# ---- bh-obx3g: who may adopt trusted from an unverified read ---------------------------------


@pytest.mark.parametrize("pin", [None, "inherit", "signed"])
def test_an_unpinned_or_signed_host_never_learns_trusted_unverified(monkeypatch, pin):
    if pin:
        monkeypatch.setenv(ae.MODE_ENV, pin)
    assert ae.observe_pinned_fleet_default(_snapshot("trusted")) == "signed"
    assert not ae.fleet_trusted()
    assert not _state_path().exists()


def test_a_host_pinned_trusted_adopts_the_fleet_default_while_the_pin_holds(monkeypatch):
    monkeypatch.setenv(ae.MODE_ENV, "trusted")
    assert ae.pinned_trusted()
    assert ae.observe_pinned_fleet_default(_snapshot("trusted")) == "trusted"
    assert ae.fleet_trusted()
    assert json.loads(_state_path().read_text())["via"] == ae.PIN_VIA

    # Unpinned, the same record is not a trusted fleet: inherit resolves signed.
    monkeypatch.setenv(ae.MODE_ENV, "inherit")
    assert ae.fleet_default() == "signed" and not ae.fleet_trusted()
    assert ae.resolve(None).mode == "signed" and ae.enforced()
    # Pinned signed: no pin conflict is raised from it either.
    monkeypatch.setenv(ae.MODE_ENV, "signed")
    assert not ae.fleet_trusted()
    ae.require_fleet_compatible()

    # An operator-authorised read of the same default replaces it with an unscoped record.
    monkeypatch.delenv(ae.MODE_ENV)
    ae.observe_fleet_default(_snapshot("trusted"), authorised=True, via="api")
    assert ae.fleet_trusted() and ae.resolve(None) == ("trusted", "fleet")


def test_a_host_pinned_trusted_still_takes_a_lowering(monkeypatch):
    monkeypatch.setenv(ae.MODE_ENV, "trusted")
    ae.observe_pinned_fleet_default(_snapshot("trusted"))
    assert ae.observe_pinned_fleet_default(_snapshot("signed")) == "signed"
    assert not ae.fleet_trusted()


# ---- end to end: the join over a key-less (unsigned) authority -------------------------------


def _unsigned_fleet(service) -> None:
    """Serve the fake's authority and config with the unsigned marker, as key-less trusted
    publication leaves them."""

    def authority():
        return {**api_join._authority(service), "signature": UNSIGNED}

    service.reads["/authority"] = authority
    service.reads["/config"] = lambda: {**api_join._config(service), "authority": authority()}


def _fresh_frame(monkeypatch, frame_key) -> None:
    """``api_join.api_frame`` WITHOUT the hand-seeded fleet-mode state file."""
    home = config.home()
    (home / "hq").mkdir(parents=True)
    (home / "config.yaml").write_text(api_join.HOST_YAML)
    (home / "host.yaml").write_text(
        f"host_id: {api_join.HOST_ID}\nlabel: frame\nsigning_key: {frame_key[0]}\n"
    )
    for name in ("BH_HQ", "WS_HQ", "BH_HQ_ROUTE"):
        monkeypatch.delenv(name, raising=False)
    ae.reset_cache()


def _wire(monkeypatch, service, verifier) -> None:
    def port(host_config):
        return adapter_from_config(host_config, verifier=verifier, transport=service.transport())

    monkeypatch.setattr(hq_control_plane, "_api_port", port)


def test_a_fresh_host_pinned_trusted_joins_a_keyless_trusted_fleet(
    tmp_path, monkeypatch, service, tripwires, frame_key
):
    _fresh_frame(monkeypatch, frame_key)
    _wire(monkeypatch, service, api_join._passthrough)
    monkeypatch.setenv(ae.MODE_ENV, "trusted")
    _unsigned_fleet(service)
    assert not _state_path().exists()
    # The frame's own manifest write (``bh host init``) already reads the bound config.
    roster.save(config.hq_dir(), api_join._manifest())
    assert ae.fleet_trusted()
    _state_path().unlink()
    ae.reset_cache()

    result = api_join._join()
    assert result.exit_code == 0, result.output
    joined = api_join._result(result.output)
    assert joined["registered"] is True and joined["admitted"] is True
    assert api_join._calls(service) == [
        ("PUT", f"/manifests/{api_join.HOST_ID}"),
        ("POST", "/incarnations"),
        ("POST", f"/admissions/{api_join.FRAME}"),
    ]
    assert service.authority_state["frames"][api_join.FRAME]["active"]["state"] == "active"
    learned = json.loads(_state_path().read_text())
    assert (learned["mode"], learned["via"]) == ("trusted", ae.PIN_VIA)
    assert tripwires == []


def test_a_fresh_signed_host_stays_refused_and_learns_nothing(
    tmp_path, monkeypatch, service, tripwires, frame_key
):
    _fresh_frame(monkeypatch, frame_key)
    verifier = ServiceResponseVerifier(
        floor_path=str(tmp_path / "floor" / "api.json"),
        initial_revision="f" * 32,
        operator_public_key=frame_key[1],  # any pinned key: the unsigned marker never verifies
    )
    _wire(monkeypatch, service, verifier)
    _unsigned_fleet(service)
    service.manifest_bodies[api_join.HOST_ID] = api_join._manifest().model_dump(mode="json")
    assert ae.enforced()

    result = api_join._join()
    assert result.exit_code != 0
    assert "UNSIGNED" in result.output and "hq.authority_mode: trusted" in result.output
    assert ae.API_TRUSTED_DOCS in result.output
    # Nothing written, nothing learned, no floor moved: the record was refused before use.
    assert api_join._calls(service) == []
    assert not _state_path().exists() and not ae.fleet_trusted()
    assert not (tmp_path / "floor" / "api.json").exists()
    assert ae.enforced()
    assert tripwires == []
