"""The live reads of the claim's pull-skip proof (bh-izfwlg), and ``work.state_pull``.

The rule and the record are :mod:`beadhive.modules.work.application.state_pull`; this binds it
to the writer fence, the local store and HQ."""

from __future__ import annotations

from pathlib import Path

from beadhive import registry, state_push
from beadhive.config_consumer_ports import work_settings as config
from beadhive.modules.work.application import state_pull

AUTO, ALWAYS = "auto", "always"


def mode(cfg, entry=None) -> str:
    """``work.state_pull`` for ``entry`` (per hive > global > ``auto``). Any value other than
    ``auto`` reads as ``always``: a typo must never skip a pull."""
    raw = config.work_value(cfg, entry or {}, "state_pull", AUTO)
    return AUTO if str(raw or AUTO).strip().lower() == AUTO else ALWAYS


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


def local_head(main: Path, prefix: str, since: str = "") -> tuple[str, bool]:
    """``(head of local main, whether it descends from since)``; ``since`` ``""`` asks only for
    the head."""
    from beadhive import fence_data_port

    node = fence_data_port.fence_data_for(prefix, main)
    base = f", DOLT_MERGE_BASE('{since}', 'main') AS base" if since else ""
    row = node.query(f"SELECT HASHOF('main') AS head{base}")[0]
    return str(row["head"]), not since or str(row["base"]) == since


def hq_lease(prefix: str) -> tuple[str, str, int] | None:
    """``(record revision, frame, epoch)`` of the hive's lease at HQ, read over the network."""
    from beadhive import host_lease

    revision, lease = host_lease.read_record("origin", prefix, cwd=config.hq_dir())
    if lease is None or not revision:
        return None
    return str(revision), str(lease.host_id), int(lease.epoch)


def live_reads() -> state_pull.Reads:
    return state_pull.Reads(writer=local_writer, head=local_head, lease=hq_lease)


def gate(cfg, main, *, reads: state_pull.Reads | None = None) -> state_pull.Gate:
    """Decide whether this refresh of ``main`` may be skipped. Never raises."""
    pull = state_pull.Gate(skip=False)
    try:
        main = Path(main)
        if mode(cfg, registry.entry_for_dir(cfg, main)) == ALWAYS:
            return pull
        record = state_push.pull_record_path(main)
    except Exception:  # noqa: BLE001 - an unresolvable hive pulls
        return pull
    return state_pull.gate(cfg, main, record, reads or live_reads())
