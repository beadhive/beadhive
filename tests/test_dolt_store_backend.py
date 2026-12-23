"""Which Dolt backend ``harness.server_store`` picks, and what happens when it cannot run.

bh-ry0i0n. The selection is explicit (isolation-fence retirement ADR, section 1): inside the fence
marker the host servers of today; outside it the container backend; without Docker a skip whose
reason names Docker, never a silent host fallback. These cases need no Docker and start no server:
the probe is pointed at a socket that does not exist, or the package import is made to fail.
"""

from __future__ import annotations

import sys

import pytest

from harness import dolt_containers, server_store
from harness.isolation_port import isolation

FENCE = dict([isolation.FENCE_MARKER])


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, server_store.CONTAINER),
        (FENCE, server_store.HOST),
        ({server_store.BACKEND_ENV: "auto"}, server_store.CONTAINER),
        ({server_store.BACKEND_ENV: "auto", **FENCE}, server_store.HOST),
        ({server_store.BACKEND_ENV: "host"}, server_store.HOST),
        ({server_store.BACKEND_ENV: "container", **FENCE}, server_store.CONTAINER),
        ({server_store.BACKEND_ENV: " "}, server_store.CONTAINER),
    ],
)
def test_the_backend_follows_the_fence_marker_unless_overridden(env, expected) -> None:
    assert server_store.backend(env) == expected


def test_an_unknown_backend_is_a_usage_error_not_a_guess() -> None:
    with pytest.raises(pytest.UsageError, match="BH_TEST_DOLT_BACKEND='docker'"):
        server_store.backend({server_store.BACKEND_ENV: "docker"})


@pytest.fixture
def fresh_probe(monkeypatch):
    """The container backend as a new worker sees it: not probed, no container."""
    monkeypatch.setattr(dolt_containers, "_unavailable", [])
    monkeypatch.setattr(dolt_containers, "_worker", [])
    monkeypatch.setenv(server_store.BACKEND_ENV, "container")


def _assert_skips_naming_docker(tmp_path, detail: str) -> None:
    template = tmp_path / "template"
    template.mkdir()
    with pytest.raises(pytest.skip.Exception) as skipped:
        server_store.acquire(template, tmp_path / "copy")
    reason = str(skipped.value)
    assert "Docker" in reason and detail in reason
    assert not (tmp_path / "copy").exists()  # nothing copied, nothing started on the host


def test_without_a_docker_daemon_a_store_request_skips_naming_docker(
    fresh_probe, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("DOCKER_HOST", f"unix://{tmp_path / 'no-docker.sock'}")

    _assert_skips_naming_docker(tmp_path, "Docker is unreachable")
    # probed once per process: the next request gives the same answer without a second probe
    assert dolt_containers.unavailable_reason() == dolt_containers._unavailable[0]


def test_without_testcontainers_a_store_request_skips_naming_docker(
    fresh_probe, monkeypatch, tmp_path
) -> None:
    monkeypatch.setitem(sys.modules, "testcontainers.core.container", None)

    _assert_skips_naming_docker(tmp_path, "testcontainers is missing")


def test_the_server_mode_hive_path_skips_the_same_way(fresh_probe, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("DOCKER_HOST", f"unix://{tmp_path / 'no-docker.sock'}")
    (tmp_path / "template" / ".beads").mkdir(parents=True)

    with pytest.raises(pytest.skip.Exception, match="Docker is unreachable"):
        server_store.clone_beads(tmp_path / "template" / ".beads", tmp_path / "hive" / ".beads")
    assert not (tmp_path / "hive").exists()


def test_the_host_backend_never_probes_docker(monkeypatch, tmp_path) -> None:
    """Inside the fence the container backend is not consulted at all (the fence hides the
    socket): a copy is today's plain tree copy."""
    monkeypatch.setenv(server_store.BACKEND_ENV, "host")
    monkeypatch.setattr(dolt_containers, "unavailable_reason", _never_called)
    template = tmp_path / "template"
    (template / ".beads").mkdir(parents=True)
    (template / ".beads" / "metadata.json").write_text("{}\n")

    copy = server_store.acquire(template, tmp_path / "copy")

    assert (copy / ".beads" / "metadata.json").read_text() == "{}\n"


def _never_called() -> str | None:
    raise AssertionError("the host backend probed the container backend")
