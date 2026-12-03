"""bh-ej1845: duplicate `bh` on PATH, tested over planted fake files (never the real PATH/home)."""

from __future__ import annotations

import os
import stat

import pytest

from beadhive import doctor
from beadhive import path_duplicates as pd
from beadhive import setup as setup_mod

ELF = b"\x7fELF" + b"\0" * 16
SCRIPT = b"#!/usr/bin/env python\nprint('x')\n"


def _plant(root, rel, body, version, link_from=None, receipt=False):
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(body)
    f.chmod(f.stat().st_mode | stat.S_IXUSR)
    (f.parent / "version").write_text(version)
    if receipt:
        (f.parent.parent / "uv-receipt.toml").write_text("")
    if link_from is not None:
        link_from.parent.mkdir(parents=True, exist_ok=True)
        link_from.unlink(missing_ok=True)
        link_from.symlink_to(f)
        return link_from
    return f


def _probes(calls=None):
    """Fake probes: the version is read from a planted file; nothing is ever executed."""

    def version(p, channel):
        if calls is not None:
            calls.append(p)
        v = p.resolve().parent / "version"
        return v.read_text() if v.exists() else None

    return pd.Probes(identity=pd._identity, kind=pd._kind, tool_env=pd._tool_env, version=version)


@pytest.fixture
def host(tmp_path):
    return tmp_path


def _wheel(host, body=ELF, version="bh 0.43.0"):
    return _plant(
        host, "share/uv/tools/beadhive/bin/bh", body, version, host / "local/bin/bh", receipt=True
    )


def _shim(host, version="bh 0.43.0"):
    return _plant(host, "dl/bh-archive/bh", ELF, version)


def test_single_bh_is_silent(host):
    rep = pd.detect([_wheel(host)], _probes())
    assert not rep.duplicate and not rep.warn
    assert pd.render_lines(rep) == []


def test_no_version_probe_for_a_single_candidate(host):
    calls = []
    pd.detect([_wheel(host)], _probes(calls))
    assert calls == []


def test_tool_env_is_detected_by_receipt_not_by_path_name(host):
    odd = _plant(host, "custom-tools/xyz/bin/bh", ELF, "bh 1", receipt=True)
    assert pd.detect([odd], _probes()).winner.channel == pd.WHEEL_RUST


def test_real_version_probe_reads_files_and_never_executes(host):
    env = host / "tools/beadhive"
    (env / "lib/python3.12/site-packages/beadhive-0.43.0.dist-info").mkdir(parents=True)
    wheel = _plant(host, "tools/beadhive/bin/bh", b"#!/bin/sh\nexit 99\n", "x", receipt=True)
    assert pd._version(wheel, pd.WHEEL_PYTHON) == "0.43.0"
    brew = _plant(host, "opt/homebrew/Cellar/beadhive/0.42.1/bin/bh", b"#!/bin/sh\nexit 99\n", "x")
    assert pd._version(brew, pd.HOMEBREW_SHIM) == "0.42.1"
    assert pd._version(_shim(host), pd.STANDALONE_SHIM) is None


def test_unreadable_path_dir_is_skipped(host):
    w = _wheel(host)
    locked = host / "locked"
    locked.mkdir()
    (locked / "bh").write_bytes(ELF)
    locked.chmod(0)
    try:
        found = pd.path_candidates(os.pathsep.join([str(locked), str(w.parent)]))
    finally:
        locked.chmod(0o700)
    assert found == [w]


def test_callers_survive_a_scan_that_raises(monkeypatch):
    def boom(*a, **k):
        raise PermissionError("nope")

    monkeypatch.setattr(pd, "detect_on_path", boom)
    assert doctor._duplicate_bh_warnings() == []
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: {})
    monkeypatch.setattr(setup_mod, "dolt_server_advisory", lambda: None)
    body = setup_mod.check_payload(None, probed=True)
    body = body.get("data", body)
    assert all(a["id"] != "duplicate-bh" for a in body["advisories"])


def test_same_file_via_two_path_entries_is_one(host):
    w = _wheel(host)
    other = host / "other"
    other.mkdir()
    (other / "bh").symlink_to(w)
    rep = pd.detect([w, other / "bh"], _probes())
    assert not rep.duplicate


def test_channels(host):
    assert pd.detect([_wheel(host)], _probes()).winner.channel == pd.WHEEL_RUST
    py = pd.detect([_wheel(host, body=SCRIPT)], _probes()).winner
    assert py.channel == pd.WHEEL_PYTHON
    assert pd.detect([_shim(host)], _probes()).winner.channel == pd.STANDALONE_SHIM
    brew = _plant(host, "opt/homebrew/Cellar/beadhive/0.43.0/bin/bh", ELF, "bh 0.43.0")
    assert pd.detect([brew], _probes()).winner.channel == pd.HOMEBREW_SHIM
    stray = _plant(host, "venv/bin/bh", SCRIPT, "bh 0.43.0")
    assert pd.detect([stray], _probes()).winner.channel == pd.OTHER


def test_shim_wins_over_wheel_warns_and_says_how_to_fix(host):
    shim, wheel = _shim(host), _wheel(host)
    rep = pd.detect([shim, wheel], _probes())
    assert rep.duplicate and rep.warn
    assert rep.winner.path == shim
    assert str(shim) in rep.message and "wins" in rep.message
    assert rep.fixes == [f"{shim}: rm {shim}"]
    text = "\n".join(pd.render_lines(rep))
    assert "⚠" in text and "fix:" in text


def test_wheel_wins_same_version_is_a_note_not_a_warning(host):
    wheel, shim = _wheel(host), _shim(host)
    rep = pd.detect([wheel, shim], _probes())
    assert rep.duplicate and not rep.warn
    assert rep.fixes == [f"{shim}: rm {shim}"]
    assert pd.render_lines(rep)[0].startswith("note:")


def test_stale_uv_tool_install_behind_newer_shim(host):
    old = _wheel(host, version="bh 0.40.0")
    brew = _plant(host, "opt/homebrew/Cellar/beadhive/0.43.0/bin/bh", ELF, "bh 0.43.0")
    rep = pd.detect([old, brew], _probes())
    assert rep.warn and "stale" in rep.message
    assert any("brew uninstall beadhive" in f for f in rep.fixes)


def test_three_copies_list_a_fix_for_every_non_wheel_copy(host):
    shim = _shim(host)
    brew = _plant(host, "opt/homebrew/Cellar/beadhive/0.43.0/bin/bh", ELF, "bh 0.43.0")
    rep = pd.detect([shim, _wheel(host), brew], _probes())
    assert len(rep.fixes) == 2 and ".;" not in rep.message and ")." not in rep.message


def test_wheel_in_front_of_stale_wheel_is_reported_with_uv_fix(host):
    new = _plant(host, "venv/bin/bh", SCRIPT, "bh 0.43.0")
    old = _wheel(host, body=SCRIPT, version="bh 0.40.0")
    rep = pd.detect([new, old], _probes())
    assert rep.warn
    assert len(rep.fixes) == 1 and rep.fixes[0].startswith(f"{new}: remove {new}")


def test_path_candidates_uses_the_given_path_only(host):
    w = _wheel(host)
    (host / "empty").mkdir()
    found = pd.path_candidates(os.pathsep.join([str(host / "empty"), str(w.parent)]))
    assert found == [w]


def _patched_path(monkeypatch, report):
    monkeypatch.setattr(pd, "detect_on_path", lambda *a, **k: report)


def test_setup_check_payload_carries_the_advisory(host, monkeypatch):
    shim, wheel = _shim(host), _wheel(host)
    _patched_path(monkeypatch, pd.detect([shim, wheel], _probes()))
    monkeypatch.setattr(setup_mod, "probe_tools", lambda: {})
    monkeypatch.setattr(setup_mod, "dolt_server_advisory", lambda: None)
    payload = setup_mod.check_payload(None, probed=True)
    body = payload.get("data", payload)
    adv = [a for a in body["advisories"] if a["id"] == "duplicate-bh"]
    assert len(adv) == 1
    assert str(shim) in adv[0]["message"] and "fix:" in adv[0]["message"]


def test_doctor_warning_reports_winner_and_fix(host, monkeypatch):
    shim, wheel = _shim(host), _wheel(host)
    _patched_path(monkeypatch, pd.detect([shim, wheel], _probes()))
    (warning,) = doctor._duplicate_bh_warnings()
    assert str(shim) in warning and "wins" in warning and "fix:" in warning


def test_doctor_silent_when_wheel_wins_with_same_version(host, monkeypatch):
    _patched_path(monkeypatch, pd.detect([_wheel(host), _shim(host)], _probes()))
    assert doctor._duplicate_bh_warnings() == []


def test_doctor_silent_without_duplicates(host, monkeypatch):
    _patched_path(monkeypatch, pd.detect([_wheel(host)], _probes()))
    assert doctor._duplicate_bh_warnings() == []


def test_install_section_reports_a_non_warning_duplicate_in_json_and_text(
    host, monkeypatch, capsys
):
    wheel, shim = _wheel(host), _shim(host)
    _patched_path(monkeypatch, pd.detect([wheel, shim], _probes()))
    data = doctor._data_install({})
    dup = data["duplicate_bh"]
    assert dup["duplicate"] and not dup["warn"]
    assert dup["winner"] == str(wheel)
    assert [c["path"] for c in dup["candidates"]] == [str(wheel), str(shim)]
    assert dup["fixes"] == [f"{shim}: rm {shim}"]
    doctor._render_install(data)
    out = capsys.readouterr().out
    assert "note: duplicate bh on PATH" in out and str(wheel) in out and f"fix: {shim}: rm" in out
    assert "⚠ duplicate" not in out
    assert doctor._duplicate_bh_warnings() == []


def test_install_section_has_no_duplicate_key_value_for_one_bh(host, monkeypatch, capsys):
    _patched_path(monkeypatch, pd.detect([_wheel(host)], _probes()))
    data = doctor._data_install({})
    assert data["duplicate_bh"] is None
    doctor._render_install(data)
    assert "duplicate bh" not in capsys.readouterr().out


def test_highest_dist_info_version_wins_not_name_order(host):
    env = host / "tools/beadhive"
    for v in ("0.9.0", "0.43.0", "0.5.1"):
        (env / f"lib/python3.12/site-packages/beadhive-{v}.dist-info").mkdir(parents=True)
    wheel = _plant(host, "tools/beadhive/bin/bh", b"#!/bin/sh\n", "x", receipt=True)
    assert pd._version(wheel, pd.WHEEL_PYTHON) == "0.43.0"


def test_shadowed_wheel_in_another_tool_dir_gets_uv_tool_dir_prefix(host):
    new = _wheel(host)
    other = _plant(host, "alt-tools/beadhive/bin/bh", ELF, "bh 0.43.0", receipt=True)
    rep = pd.detect([new, other], _probes())
    assert rep.fixes == [f"{other}: UV_TOOL_DIR={host / 'alt-tools'} uv tool uninstall beadhive"]
