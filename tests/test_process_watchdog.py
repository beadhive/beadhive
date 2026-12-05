"""The owner-death watchdog (bh-gp4mf item 7): it rechecks the group right before each signal,
so a group that emptied before it noticed its owner's death is never signalled."""

from __future__ import annotations

import signal

from beadhive import process_watchdog


def _watch(monkeypatch, alive_answers):
    sent = []
    answers = iter(alive_answers)
    monkeypatch.setattr(process_watchdog, "_owner_alive", lambda _pid, _token: False)
    monkeypatch.setattr(process_watchdog, "_group_alive", lambda _pgid: next(answers))
    monkeypatch.setattr(process_watchdog.os, "killpg", lambda pgid, sig: sent.append((pgid, sig)))
    process_watchdog.watch(1, "", 4242)
    return sent


def test_an_empty_group_is_never_signalled_after_the_owner_died(monkeypatch):
    assert _watch(monkeypatch, [False]) == []


def test_a_live_group_still_gets_sigterm_then_nothing_once_it_is_gone(monkeypatch):
    # alive before SIGTERM, gone at the first poll after it
    assert _watch(monkeypatch, [True, False]) == [(4242, signal.SIGTERM)]


def test_a_group_that_ignores_sigterm_gets_sigkill(monkeypatch):
    clock = iter(range(0, 10_000))
    monkeypatch.setattr(process_watchdog.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(process_watchdog.time, "sleep", lambda _s: None)
    # alive before SIGTERM, through its grace, before SIGKILL, then gone
    sent = _watch(monkeypatch, [True, True, True, True, False])
    assert sent == [(4242, signal.SIGTERM), (4242, signal.SIGKILL)]
