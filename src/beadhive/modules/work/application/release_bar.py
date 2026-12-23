"""The release-exact shadow bar, X1-X10 (trust ADR Amendment RX, RX.8).

Pure, like :mod:`.shadow_bar` (whose row builder it shares): it takes the shadow report's pairs
(:class:`~.shadow_report.ShadowPair`, read by attribute), the accepted ``release-exact``
records, the real bumps and the two dates X1 needs, and returns a JSON-able dict: one row per
bar with its count, its threshold and whether it is met, per key rows for X3, X4, X5 and X10,
and the informational figures.  It states facts; moving ``release-exact`` to ``accept_at``
(step 1) or the release push's readers to it (step 2) stays the operator's decision, and this
module never reads or writes config.

**Pairing** is the report's: a ``release-exact`` shadow report against the EXECUTED local
verdict for the same (tree, key, ``cmd_hash``).  A carried local verdict is not a run and never
pairs, so it leaves the pair ``pending``; nothing here counts a ``pending`` or ``unverified``
pair as agreement.

**A run** is one commit R (or B): every ``release-exact`` pair that names it.  ``X2`` reads the
runs oldest first.  A run whose pairs are all decided (agree, disagree or contradicted) and carry
no contradicted green extends the count; a contradicted green resets it to 0; a run with an
unverified or pending pair has no completed result and neither counts nor resets.

A **real bump** is a commit R that is the parent of a ``bump:`` commit B on the integration
branch (``bumps`` maps R to B).  Which commits those are is the caller's git read, injected.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from . import shadow_bar
from .shadow_bar import percentile

__all__ = ["BAR_IDS", "RELEASE_EXACT", "build_bar"]

RELEASE_EXACT = "release-exact"
EXACT = (RELEASE_EXACT, "finish-exact")
BAR_IDS: tuple[str, ...] = tuple(f"X{n}" for n in range(1, 11))

# The thresholds are the ADR's (RX.8 tables).
X1_DAYS = 14
X2_RUNS = 10
X2_REAL_BUMPS = 3
X4_TOTAL = 100
X4_RELEASE_EXACT = 10
X5_NUMERATOR, X5_DENOMINATOR = 1, 10  # at most 1 in 10 at release-exact
X5_OVERALL_NUMERATOR, X5_OVERALL_DENOMINATOR = 1, 20  # and at most 5% overall
X6_PERCENT = 10
X7_RUNS = 3
X8_RELEASES = 5
X8_DAYS = 30
# X10 is S1B's S3 and S4 for every key: 100 agreeing pairs, 20 at finish-exact.
X10_FINISH_EXACT = 20

_row = shadow_bar._row
_per_key = shadow_bar._per_key
_moment = shadow_bar._moment


def _release(pairs: Sequence) -> list:
    return [p for p in pairs if p.boundary == RELEASE_EXACT]


def _stage1(pairs: Sequence) -> list:
    return [p for p in pairs if p.boundary not in EXACT]


def _x1(pairs: Sequence, first_accept: str | None, now: str | None) -> dict:
    contradicted = sum(1 for p in _stage1(pairs) if p.status == "contradicted_green")
    started, current = _moment(first_accept), _moment(now)
    days = max(0, (current - started).days) if started and current else 0
    detail = (
        f"stage 1 first accepted at submit {first_accept}"
        if started
        else "no accepted record at submit yet"
    )
    return _row(
        "X1",
        "stage 1 in accept at submit first",
        days,
        f">= {X1_DAYS} days and 0 contradicted greens",
        days >= X1_DAYS and contradicted == 0,
        f"{detail}; {contradicted} contradicted green(s) at stage 1",
    )


def _runs(pairs: Sequence) -> list[tuple[str, list]]:
    """Every release-exact run (one per commit), oldest first, with its pairs."""
    found: dict[str, list] = {}
    for pair in _release(pairs):
        found.setdefault(pair.commit or f"tree:{pair.tree}", []).append(pair)
    return sorted(found.items(), key=lambda item: (min(p.recorded_at for p in item[1]), item[0]))


def _x2(pairs: Sequence, bumps: Mapping[str, str]) -> dict:
    count = 0
    real = 0
    resets: list[dict] = []
    incomplete: list[dict] = []
    for commit, found in _runs(pairs):
        bad = sorted({p.key for p in found if p.status == "contradicted_green"})
        if bad:
            count, real = 0, 0
            resets.extend({"key": key, "commit": commit} for key in bad)
        elif any(p.status in ("unverified", "pending") for p in found):
            incomplete.append({"commit": commit})
        else:
            count += 1
            real += commit in bumps
    row = _row(
        "X2",
        "completed release-exact shadow runs, each paired with an executed local run",
        count,
        f">= {X2_RUNS} on distinct tips, >= {X2_REAL_BUMPS} on the R of a real bump",
        count >= X2_RUNS and real >= X2_REAL_BUMPS,
        f"{real} on the R of a real bump; {len(incomplete)} run(s) with no completed result "
        f"(neither counted nor resetting); {len(resets)} contradicted green reset(s)",
    )
    row["real_bumps"] = real
    row["resets"] = resets
    row["no_completed_run"] = incomplete
    return row


def _x3(pairs: Sequence) -> dict:
    keys = []
    total = 0
    for key, found in _per_key(pairs).items():
        bad = [p for p in found if p.status == "contradicted_green"]
        total += len(bad)
        at = sum(1 for p in bad if p.boundary == RELEASE_EXACT)
        keys.append(
            {
                "key": key,
                "count": len(bad),
                "threshold": "0",
                "met": not bad,
                "detail": f"{at} at release-exact",
            }
        )
    return _row(
        "X3",
        "contradicted greens (release-exact and every stage 1 and stage 1b record)",
        total,
        "0",
        total == 0,
        "each needs a closed root-cause bead before counting restarts",
        keys,
    )


def _x4(pairs: Sequence) -> dict:
    keys = []
    for key, found in _per_key(pairs).items():
        agree = [p for p in found if p.status == "agree"]
        at = sum(1 for p in agree if p.boundary == RELEASE_EXACT)
        keys.append(
            {
                "key": key,
                "count": len(agree),
                "release_exact": at,
                "threshold": f">= {X4_TOTAL} total, >= {X4_RELEASE_EXACT} at release-exact",
                "met": len(agree) >= X4_TOTAL and at >= X4_RELEASE_EXACT,
                "detail": f"{len(agree)} total, {at} at release-exact (executed local runs only)",
            }
        )
    ready = sum(1 for k in keys if k["met"])
    return _row(
        "X4",
        "agreeing pairs per key to be listed in accept_keys",
        ready,
        ">= 1 key meeting its per-key threshold",
        ready >= 1,
        f"{ready} of {len(keys)} keys meet it; the operator lists only the keys that meet it",
        keys,
    )


def _within(false_reds: int, decided: int, num: int, den: int) -> bool:
    return decided > 0 and false_reds * den <= decided * num


def _x5(pairs: Sequence) -> dict:
    keys = []
    for key, found in _per_key(pairs).items():
        at_red, at_n = shadow_bar._decided([p for p in found if p.boundary == RELEASE_EXACT])
        all_red, all_n = shadow_bar._decided(found)
        keys.append(
            {
                "key": key,
                "count": at_red,
                "threshold": "<= 1 in 10 at release-exact, <= 5% overall",
                "met": _within(at_red, at_n, X5_NUMERATOR, X5_DENOMINATOR)
                and _within(all_red, all_n, X5_OVERALL_NUMERATOR, X5_OVERALL_DENOMINATOR),
                "detail": (
                    f"{at_red} of {at_n} at release-exact, {all_red} of {all_n} overall "
                    "(remote red, local green)"
                ),
            }
        )
    return _row(
        "X5",
        "false reds per key (remote red, local green)",
        sum(k["count"] for k in keys),
        "<= 1 in 10 per key at release-exact and <= 5% overall",
        bool(keys) and all(k["met"] for k in keys),
        "a key above it stays out of accept_keys",
        keys,
    )


def _x6(pairs: Sequence) -> dict:
    runs = _release(pairs)
    failed = [p for p in runs if p.status == "unverified"]
    identity = [p for p in runs if p.identity_refused]
    lags = [p.lag_seconds for p in runs if p.lag_seconds is not None]
    pct = (100 * len(failed) // len(runs)) if runs else 0
    p50, worst = percentile(lags, 0.5), (max(lags) if lags else None)
    lag = "no lag recorded" if p50 is None else f"ingest lag p50 {p50:.0f}s, max {worst:.0f}s"
    row = _row(
        "X6",
        "verification health (completed release-exact runs advisory for a check failure)",
        len(failed),
        f"<= {X6_PERCENT}% of runs and 0 unexplained identity refusals",
        bool(runs) and len(failed) * 100 <= X6_PERCENT * len(runs) and not identity,
        f"{len(failed)} of {len(runs)} run(s) ({pct}%); {len(identity)} identity refusal(s) "
        f"(each must be explained on the bead); {lag}, never counted as a failure",
    )
    row["ingest_lag"] = {"p50_s": p50, "max_s": worst}
    row["identity_refusals"] = len(identity)
    return row


def _x7() -> dict:
    return _row(
        "X7",
        "rehearsal of the accept path on a scratch hive",
        0,
        f">= {X7_RUNS} runs",
        False,
        "recorded by the operator on the implementation bead; no hive file holds it, so this "
        "report cannot count it",
    )


def _released(accepts: Sequence[dict], bumps: Mapping[str, str]) -> list[dict]:
    """The accepted release-exact records on the R of a real bump, one per commit (earliest)."""
    held: dict[str, dict] = {}
    for record in accepts:
        commit = record["commit"]
        if commit in bumps and (
            commit not in held or record["signed_at"] < held[commit]["signed_at"]
        ):
            held[commit] = record
    return sorted(held.values(), key=lambda r: (r["signed_at"], r["commit"]))


def _x8(accepts: Sequence[dict], bumps: Mapping[str, str], now: str | None) -> dict:
    releases = _released(accepts, bumps)
    started, current = _moment(releases[0]["signed_at"]) if releases else None, _moment(now)
    days = max(0, (current - started).days) if started and current else 0
    return _row(
        "X8",
        "step 1 in accept: real releases",
        len(releases),
        f">= {X8_RELEASES} real releases and >= {X8_DAYS} days",
        len(releases) >= X8_RELEASES and days >= X8_DAYS,
        f"{days} day(s) since the first release accepted at release-exact; each release is a "
        "bump whose R has an accepted release-exact record",
    )


def _x9(pairs: Sequence, accepts: Sequence[dict], bumps: Mapping[str, str]) -> dict:
    releases = _released(accepts, bumps)
    by_commit = dict(_runs(pairs))
    agreed, missing, bad = 0, [], []
    for record in releases:
        found = by_commit.get(bumps[record["commit"]], [])
        if any(p.status == "contradicted_green" for p in found):
            bad.append(bumps[record["commit"]])
        elif found and all(p.status == "agree" for p in found):
            agreed += 1
        else:
            missing.append(bumps[record["commit"]])
    return _row(
        "X9",
        "bump-tree pairs: B's release-exact run and B's local gate agree, key by key",
        agreed,
        "every counted release, 0 contradicted greens on any B",
        bool(releases) and agreed == len(releases) and not bad,
        f"{agreed} of {len(releases)} release(s) with an agreeing B; {len(missing)} without a "
        f"completed pair; {len(bad)} with a contradicted green",
    )


def _x10(pairs: Sequence) -> dict:
    base = [p for p in pairs if p.boundary != RELEASE_EXACT]
    keys = []
    for key, found in _per_key(base).items():
        bad = sum(1 for p in found if p.status == "contradicted_green")
        agree = [p for p in found if p.status == "agree"]
        fe = sum(1 for p in agree if p.boundary == "finish-exact")
        keys.append(
            {
                "key": key,
                "count": len(agree),
                "threshold": (
                    f"0 contradicted greens, >= {X4_TOTAL} agreeing, >= {X10_FINISH_EXACT} at "
                    "finish-exact"
                ),
                "met": bad == 0 and len(agree) >= X4_TOTAL and fe >= X10_FINISH_EXACT,
                "detail": f"{len(agree)} agreeing, {fe} at finish-exact, {bad} contradicted",
            }
        )
    ready = sum(1 for k in keys if k["met"])
    return _row(
        "X10",
        "keys already meeting S1B's per-key bars (S3 and S4) before the release push",
        ready,
        "every key to be accepted at the release push",
        bool(keys) and ready == len(keys),
        f"{ready} of {len(keys)} keys meet them; the operator lists only keys that do",
        keys,
    )


def _info(pairs: Sequence) -> dict:
    lags = [p.lag_seconds for p in _release(pairs) if p.lag_seconds is not None]
    return {
        "ingest_lag_p50_s": percentile(lags, 0.5),
        "ingest_lag_p90_s": percentile(lags, 0.9),
        "lag_samples": len(lags),
        "dispatch_wall": "not recorded: no dispatch record exists for a release-exact run",
        "moved_main_share": "not recorded: no preflight record names a moved main",
    }


def build_bar(
    pairs: Sequence,
    accepts: Sequence[dict] = (),
    *,
    bumps: Callable[[], Mapping[str, str]] | Mapping[str, str] = dict,
    stage1_first_accept: str | None = None,
    now: str | None = None,
) -> dict:
    """The bar: ``{"rows": [X1..X10], "informational": {...}}`` (module docstring).

    ``accepts`` are the accepted ``release-exact`` records (``{"commit", "signed_at"}``);
    ``bumps`` maps the R of each real bump to its B (a callable is read once, here)."""
    real = dict(bumps() if callable(bumps) else bumps)
    return {
        "rows": [
            _x1(pairs, stage1_first_accept, now),
            _x2(pairs, real),
            _x3(pairs),
            _x4(pairs),
            _x5(pairs),
            _x6(pairs),
            _x7(),
            _x8(accepts, real, now),
            _x9(pairs, accepts, real),
            _x10(pairs),
        ],
        "informational": _info(pairs),
    }
