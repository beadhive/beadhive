"""bh-1e1b9k: the port's capability checks that replace spelling the marker variable in callers."""

from __future__ import annotations

import sys

from scripts import isolation


def test_inside_fence_reads_the_port_marker_from_the_given_environment():
    name, value = isolation.FENCE_MARKER
    assert isolation.inside_fence({name: value}) is True
    assert isolation.inside_fence({name: ""}) is False
    assert isolation.inside_fence({}) is False


def test_inside_fence_defaults_to_this_process(monkeypatch):
    monkeypatch.setenv(*isolation.FENCE_MARKER)
    assert isolation.inside_fence() is True
    monkeypatch.delenv(isolation.FENCE_MARKER[0])
    assert isolation.inside_fence() is False


def test_bwrap_usable_is_false_without_bwrap_on_the_path(tmp_path):
    assert isolation.bwrap_usable({"PATH": str(tmp_path)}) is False


def test_bwrap_usable_is_false_when_the_namespace_probe_fails(tmp_path):
    fake = tmp_path / "bwrap"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    assert isolation.bwrap_usable({"PATH": str(tmp_path)}) is False


def test_bwrap_usable_is_true_when_the_namespace_probe_succeeds(tmp_path):
    fake = tmp_path / "bwrap"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    assert isolation.bwrap_usable({"PATH": str(tmp_path)}) is (sys.platform == "linux")
