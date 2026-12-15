"""The finish-exact shadow bar, S1-S8 (trust ADR Amendment S1B, 1b.6).

Pure: it takes the shadow report's pairs (:class:`~.shadow_report.ShadowPair`, read by
attribute), the shadow finishes' S5 records and the two dates S1 needs, and returns a JSON-able
dict: one row per bar with its count, its threshold and whether it is met, per key rows for S3,
S4 and S6, and the informational figures.  It states facts; moving ``finish-exact`` to
``accept_at`` stays the operator's decision, and this module never reads or writes config.

**Pairing** is the report's: a ``finish-exact`` shadow report against the EXECUTED local verdict
for the same (T_M, key, ``cmd_hash``).  A carried local verdict is not a run and never pairs
(``shadow_report.local_verdict_reader``), so it leaves the pair ``pending``.  Nothing here
counts a ``pending`` or ``unverified`` pair as agreement.

**A finish** is one M.  It comes from its S5 record, from its trust reports (the ledger facts
name M), or both.  ``S2`` reads the finishes oldest first: a finish with a completed remote
run (at least one ingested report) and no contradicted green extends the run; a contradicted
green resets it to 0; a finish with no ingested report (its shadow was suppressed, cancelled,
lost or not yet ingested) is listed as "no completed run" and neither counts nor resets.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Iterable, Sequence

__all__ = ["BAR_IDS", "build_bar", "percentile"]

FINISH_EXACT = "finish-exact"
BAR_IDS: tuple[str, ...] = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8")

# The thresholds are the ADR's (1b.6 table).
S1_DAYS = 14
S2_RUN = 20
S4_TOTAL = 100
S4_FINISH_EXACT = 20
S5_RUN = 20
S6_NUMERATOR, S6_DENOMINATOR = 1, 20  # at most 1 in 20 = 5%
S7_PERCENT = 10
S8_RUNS = 3


def percentile(values: Sequence[float], fraction: float) -> float | None:
    """The nearest-rank percentile of ``values`` (``None`` when empty)."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(fraction * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _moment(value: object) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _row(
    ident: str,
    name: str,
    count: int,
    threshold: str,
    met: bool,
    detail: str = "",
    keys: Iterable[dict] = (),
) -> dict:
    return {
        "id": ident,
        "name": name,
        "count": count,
        "threshold": threshold,
        "met": met,
        "detail": detail,
        "keys": list(keys),
    }


def _finishes(pairs: Sequence, records: Sequence[dict]) -> list[dict]:
    """Every finish (one per M), oldest first, with its S5 record and its finish-exact pairs."""
    found: dict[str, dict] = {}
    for record in records:
        found[record["merge"]] = {
            "merge": record["merge"],
            "epic": record["epic"],
            "at": record["recorded_at"],
            "record": record,
            "pairs": [],
        }
    for pair in pairs:
        if pair.boundary != FINISH_EXACT:
            continue
        ident = pair.merge or f"tree:{pair.tree}"
        held = found.setdefault(
            ident,
            {
                "merge": pair.merge,
                "epic": pair.epic,
                "at": pair.recorded_at,
                "record": None,
                "pairs": [],
            },
        )
        held["pairs"].append(pair)
        if held["record"] is None:
            held["at"] = min(held["at"], pair.recorded_at)
            held["epic"] = held["epic"] or pair.epic
    return sorted(found.values(), key=lambda f: (f["at"], f["merge"] or ""))


def _s1(pairs: Sequence, first_accept: str | None, now: str | None) -> dict:
    stage1 = [p for p in pairs if p.boundary != FINISH_EXACT]
    contradicted = sum(1 for p in stage1 if p.status == "contradicted_green")
    started, current = _moment(first_accept), _moment(now)
    days = max(0, (current - started).days) if started and current else 0
    detail = (
        f"stage 1 first accepted at submit {first_accept}"
        if started
        else "no accepted record at submit yet"
    )
    return _row(
        "S1",
        "stage 1 in accept at submit first",
        days,
        f">= {S1_DAYS} days and 0 contradicted greens",
        days >= S1_DAYS and contradicted == 0,
        f"{detail}; {contradicted} contradicted green(s) at stage 1",
    )


def _s2(finishes: Sequence[dict]) -> dict:
    count = 0
    resets: list[dict] = []
    no_run: list[dict] = []
    unverified: list[dict] = []
    for finish in finishes:
        fe_pairs = finish["pairs"]
        if not fe_pairs:
            no_run.append({"epic": finish["epic"], "merge": finish["merge"]})
            continue
        bad = sorted({p.key for p in fe_pairs if p.status == "contradicted_green"})
        if bad:
            count = 0
            resets.extend({"key": k, "epic": finish["epic"], "merge": finish["merge"]} for k in bad)
        elif any(p.status == "unverified" for p in fe_pairs):
            # The pair could not be verified (a required check failed or is missing): it is
            # not a completed run, so it neither counts nor resets.
            unverified.append({"epic": finish["epic"], "merge": finish["merge"]})
        else:
            count += 1
    row = _row(
        "S2",
        "completed finish-exact shadows in a row",
        count,
        f">= {S2_RUN}",
        count >= S2_RUN,
        f"{len(no_run)} finish(es) with no completed run (neither counted nor resetting); "
        f"{len(unverified)} finish(es) with an unverified pair (neither counted nor resetting); "
        f"{len(resets)} contradicted green reset(s)",
    )
    row["resets"] = resets
    row["no_completed_run"] = no_run
    row["unverified"] = unverified
    return row


def _per_key(pairs: Sequence) -> dict[str, list]:
    by_key: dict[str, list] = {}
    for pair in pairs:
        by_key.setdefault(pair.key, []).append(pair)
    return dict(sorted(by_key.items()))


def _s3(pairs: Sequence) -> dict:
    keys = []
    total = 0
    for key, found in _per_key(pairs).items():
        n = sum(1 for p in found if p.status == "contradicted_green")
        fe = sum(
            1 for p in found if p.status == "contradicted_green" and p.boundary == FINISH_EXACT
        )
        total += n
        keys.append(
            {
                "key": key,
                "count": n,
                "threshold": "0",
                "met": n == 0,
                "detail": f"{fe} at finish-exact",
            }
        )
    return _row(
        "S3",
        "contradicted greens (finish-exact and every stage 1 record)",
        total,
        "0",
        total == 0,
        "each needs a closed root-cause bead before counting restarts",
        keys,
    )


def _s4(pairs: Sequence) -> dict:
    keys = []
    for key, found in _per_key(pairs).items():
        agree = [p for p in found if p.status == "agree"]
        fe = sum(1 for p in agree if p.boundary == FINISH_EXACT)
        keys.append(
            {
                "key": key,
                "count": len(agree),
                "finish_exact": fe,
                "threshold": f">= {S4_TOTAL} total, >= {S4_FINISH_EXACT} at finish-exact",
                "met": len(agree) >= S4_TOTAL and fe >= S4_FINISH_EXACT,
                "detail": f"{len(agree)} total, {fe} at finish-exact (executed local runs only)",
            }
        )
    ready = sum(1 for k in keys if k["met"])
    return _row(
        "S4",
        "agreeing pairs per key to be listed in accept_keys",
        ready,
        ">= 1 key meeting its per-key threshold",
        ready >= 1,
        f"{ready} of {len(keys)} keys meet it; the operator lists only the keys that meet it",
        keys,
    )


def _s5(records: Sequence[dict]) -> dict:
    unmoved = [r for r in records if r["base_moved"] is False]
    differing = [r for r in unmoved if r["equal"] is False]
    equal = len(unmoved) - len(differing)
    return _row(
        "S5",
        "exact-tree reproduction (landed tree equals T_M, main unmoved)",
        equal,
        f"{S5_RUN} of {S5_RUN}, no mismatch",
        equal >= S5_RUN and not differing,
        f"{len(differing)} mismatch(es) of {len(unmoved)} unmoved finish(es); "
        f"{len(records) - len(unmoved)} finish(es) with main moved are not counted",
    )


def _decided(found: Sequence) -> tuple[int, int]:
    """(false reds, decided pairs): decided pairs have a remote green or red and a local one."""
    decided = [p for p in found if p.status in ("agree", "disagree", "contradicted_green")]
    return sum(1 for p in decided if p.status == "disagree"), len(decided)


def _within(false_reds: int, decided: int) -> bool:
    return decided > 0 and false_reds * S6_DENOMINATOR <= decided * S6_NUMERATOR


def _s6(pairs: Sequence) -> dict:
    keys = []
    for key, found in _per_key(pairs).items():
        fe_red, fe_n = _decided([p for p in found if p.boundary == FINISH_EXACT])
        all_red, all_n = _decided(found)
        keys.append(
            {
                "key": key,
                "count": fe_red,
                "threshold": "<= 1 in 20 at finish-exact, <= 5% overall",
                "met": _within(fe_red, fe_n) and _within(all_red, all_n),
                "detail": (
                    f"{fe_red} of {fe_n} at finish-exact, {all_red} of {all_n} overall "
                    "(remote red, local green)"
                ),
            }
        )
    total = sum(k["count"] for k in keys)
    return _row(
        "S6",
        "false reds per key (remote red, local green)",
        total,
        "<= 1 in 20 per key at finish-exact and <= 5% overall",
        bool(keys) and all(k["met"] for k in keys),
        "a key above it stays out of accept_keys",
        keys,
    )


def _s7(pairs: Sequence) -> dict:
    runs = [p for p in pairs if p.boundary == FINISH_EXACT]
    failed = [p for p in runs if p.status == "unverified"]
    identity = [p for p in runs if p.identity_refused]
    lags = [p.lag_seconds for p in runs if p.lag_seconds is not None]
    pct = (100 * len(failed) // len(runs)) if runs else 0
    p50, worst = percentile(lags, 0.5), (max(lags) if lags else None)
    lag = "no lag recorded" if p50 is None else f"ingest lag p50 {p50:.0f}s, max {worst:.0f}s"
    row = _row(
        "S7",
        "verification health (completed finish-exact runs advisory for a check failure)",
        len(failed),
        f"<= {S7_PERCENT}% of runs and 0 identity refusals",
        bool(runs) and len(failed) * 100 <= S7_PERCENT * len(runs) and not identity,
        f"{len(failed)} of {len(runs)} run(s) ({pct}%); {len(identity)} identity refusal(s) "
        f"(each must be explained on the bead); {lag}, beside the TTL (as of completion), "
        "never counted as a failure",
    )
    row["ingest_lag"] = {"p50_s": p50, "max_s": worst}
    row["identity_refusals"] = len(identity)
    return row


def _s8() -> dict:
    return _row(
        "S8",
        "rehearsal of the accept path on a scratch hive",
        0,
        f">= {S8_RUNS} runs",
        False,
        "recorded by the operator on the implementation bead; no hive file holds it, so this "
        "report cannot count it",
    )


def _info(finishes: Sequence[dict], records: Sequence[dict]) -> dict:
    walls = []
    for finish in finishes:
        record = finish["record"]
        started = _moment(record.get("candidate_at")) if record else None
        done = [m for m in (_moment(p.completed_at) for p in finish["pairs"]) if m is not None]
        if started is not None and done:
            walls.append((max(done) - started).total_seconds())
    stale = [f for f in finishes if f["record"] and f["record"]["base_moved"]]
    stale_unpaired = [
        {"epic": f["epic"], "merge": f["merge"]}
        for f in stale
        if not any(p.local is not None for p in f["pairs"])
    ]
    return {
        "wall_p50_s": percentile(walls, 0.5),
        "wall_p90_s": percentile(walls, 0.9),
        "wall_samples": len(walls),
        "stale_finishes": len(stale),
        "finishes_recorded": len(records),
        "stale_share": (len(stale) / len(records)) if records else None,
        "stale_without_executed_pair": stale_unpaired,
    }


def build_bar(
    pairs: Sequence,
    records: Sequence[dict],
    *,
    stage1_first_accept: str | None = None,
    now: str | None = None,
) -> dict:
    """The bar: ``{"rows": [S1..S8], "informational": {...}}`` (module docstring)."""
    finishes = _finishes(pairs, records)
    return {
        "rows": [
            _s1(pairs, stage1_first_accept, now),
            _s2(finishes),
            _s3(pairs),
            _s4(pairs),
            _s5(records),
            _s6(pairs),
            _s7(pairs),
            _s8(),
        ],
        "informational": _info(finishes, records),
    }
