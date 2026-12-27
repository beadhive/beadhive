"""The live reads of the claim's pull-skip proof (bh-izfwlg), and ``work.state_pull``.

The rule and the record are :mod:`beadhive.modules.work.application.state_pull`; this binds it
to the writer fence, the local store and HQ."""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

from beadhive import dolt_remote, registry, state_push
from beadhive.config_consumer_ports import work_settings as config
from beadhive.modules.work.application import state_pull

AUTO, ALWAYS = "auto", "always"
#: ``work.state_pull_hq_timeout``'s default: the read takes 1.5 to 3.3 s on a healthy host.
HQ_SECONDS = 5.0


def mode(cfg, entry=None) -> str:
    """``work.state_pull`` for ``entry`` (per hive > global > ``auto``). Any value other than
    ``auto`` reads as ``always``: a typo must never skip a pull."""
    raw = config.work_value(cfg, entry or {}, "state_pull", AUTO)
    return AUTO if str(raw or AUTO).strip().lower() == AUTO else ALWAYS


def hq_seconds(cfg, entry=None) -> float:
    """``work.state_pull_hq_timeout``: the total seconds the HQ lease read may take."""
    raw = config.work_value(cfg, entry or {}, "state_pull_hq_timeout", HQ_SECONDS)
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        return HQ_SECONDS
    return seconds if 0 < seconds <= threading.TIMEOUT_MAX else HQ_SECONDS


def within(call: Callable, seconds: float, *, wait=threading.Event.wait):
    """``call()``'s result, waiting at most ``seconds`` in total; past that, ``TimeoutError``.
    The call is left to finish on a daemon thread, which never delays the process's exit."""
    done = threading.Event()
    out: list[tuple[bool, object]] = []

    def run() -> None:
        try:
            out.append((True, call()))
        except BaseException as exc:  # noqa: BLE001 - re-raised on the caller's thread
            out.append((False, exc))
        finally:
            done.set()

    threading.Thread(target=run, name="bh-state-pull-hq", daemon=True).start()
    if not wait(done, seconds):
        raise TimeoutError(f"no answer from HQ within {seconds:g} s")
    ok, value = out[0]
    if not ok:
        raise value
    return value


# ---- the live reads -------------------------------------------------------------------------


def local_writer(cfg, main: Path) -> state_pull.Writer | None:
    """The hive's ``bh_writer`` when this hive is single-writer and this frame is its writer."""
    from beadhive import engine, fence_data, guard, write_policy

    if engine.forwarded(main):
        return None
    policy = write_policy.for_dir(main, cfg)
    if policy is None or policy.open:
        return None
    fence_data.register()
    state = guard.writer_state(cfg=cfg, hive_dir=main)
    if state is None:
        return None
    prefix, this_frame, row = state
    if not this_frame or row.frame != this_frame:
        return None
    return state_pull.Writer(prefix, this_frame, int(row.epoch), str(row.revision))


def local_head(main: Path, prefix: str, since: str = "", ref: str = "main") -> state_pull.Head:
    """The head of ``ref``, whether it descends from ``since``, and the ``origin`` remote."""
    from beadhive import fence_data_port

    node = fence_data_port.fence_data_for(prefix, main)
    base = f", DOLT_MERGE_BASE('{since}', '{ref}') AS base" if since else ""
    url = "(SELECT url FROM dolt_remotes WHERE name = 'origin') AS url"
    tracking = state_pull.TRACKING
    tracked = f"HASHOF('{tracking}') AS tip, DOLT_MERGE_BASE('{tracking}', '{ref}') AS under"
    row = node.query(f"SELECT HASHOF('{ref}') AS head, {url}, {tracked}{base}")[0]
    return state_pull.Head(
        str(row["head"]),
        not since or str(row["base"]) == since,
        remote_identity(row.get("url")),
        str(row["under"]) == str(row["tip"]),
    )


def host_boot_id(platform: str = sys.platform) -> str:
    """This boot of the host, or ``""`` where it cannot be read (every claim then pulls)."""
    try:
        if platform.startswith("linux"):
            return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        if platform == "darwin":
            read = ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"]
            done = subprocess.run(read, capture_output=True, text=True, timeout=5, check=True)
            return done.stdout.strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return ""


def remote_identity(url) -> str:
    """A remote URL without its credentials; ``""`` when there is none to compare."""
    shown = dolt_remote.redact_url(url) if url else ""
    return "" if shown == "***" else shown


def hq_lease(prefix: str) -> tuple[str, str, int] | None:
    """``(record revision, frame, epoch)`` of the hive's lease at HQ, read over the network."""
    from beadhive import host_lease

    revision, lease = host_lease.read_record("origin", prefix, cwd=config.hq_dir())
    if lease is None or not revision:
        return None
    return str(revision), str(lease.host_id), int(lease.epoch)


def live_reads(seconds: float = HQ_SECONDS) -> state_pull.Reads:
    def lease(prefix: str):
        return within(lambda: hq_lease(prefix), seconds)

    return state_pull.Reads(writer=local_writer, head=local_head, lease=lease, boot=host_boot_id)


def gate(
    cfg, main, *, reads: state_pull.Reads | None = None, force: bool = False
) -> state_pull.Gate:
    """Decide whether this refresh of ``main`` may be skipped. Never raises."""
    pull = state_pull.Gate(skip=False)
    try:
        main = Path(main)
        entry = registry.entry_for_dir(cfg, main)
        if mode(cfg, entry) == ALWAYS:
            return pull
        record = state_push.pull_record_path(main)
        reads = reads or live_reads(hq_seconds(cfg, entry))
    except Exception:  # noqa: BLE001 - an unresolvable hive pulls
        return pull
    return state_pull.gate(cfg, main, record, reads, force=force)


@contextlib.contextmanager
def pushing(cwd, *, head=local_head) -> Iterator[Callable[[bool], None]]:
    """Around one managed push of ``cwd``'s store, under its push lock. Call the yielded
    function with whether the push succeeded. Nothing here fails the push."""
    main = Path.cwd() if cwd is None else Path(cwd)
    record = state_push.pull_record_path(main)
    with state_pull.push_window(record):
        before = ""
        try:
            last = state_pull.read_record(record)
            if last is not None:
                before = head(main, last.prefix).head
        except Exception:  # noqa: BLE001 - unreadable: the record is removed after the push
            before = ""

        def settle(ok: bool) -> None:
            if ok:
                state_pull.push_sent(record, main, head, before)
            else:
                state_pull.forget(record)

        yield settle
