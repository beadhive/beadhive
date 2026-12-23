"""Bead rows of the 2026-12-21 retrospective molecules, captured from the live hive.

Only the fields the measures read are kept. ``bh-0c2k1i`` is the retro's seventh molecule; the
retro predates its ``.5`` leaf (created 2026-12-22T08:59Z), so the replay is ``as_of``
``RETRO_AS_OF``.
"""

RETRO_AS_OF = "2026-12-22T08:00:00Z"

ROWS = {
    "bh-jur4jg": {
        "epic": {
            "id": "bh-jur4jg",
            "title": "refactor(validation): a run-record store port — filesystem "
            "adapter today, an opt-in SQLite index adapter so proof reads "
            "stop scanning ~21.5k run directories",
            "issue_type": "epic",
            "created_at": "2026-12-20T22:15:53Z",
            "started_at": "2026-12-20T22:21:21Z",
            "closed_at": "2026-12-22T01:42:04Z",
        },
        "children": [
            {
                "id": "bh-987m0n",
                "title": "refactor(validation): extract a run-record store port; "
                "today's directory-of-manifests code becomes the filesystem "
                "adapter (behaviour-preserving)",
                "issue_type": "task",
                "created_at": "2026-12-20T22:15:53Z",
                "started_at": "2026-12-20T22:22:29Z",
                "closed_at": "2026-12-20T23:08:13Z",
            },
            {
                "id": "bh-jur4jg.1",
                "title": "State change: kickoff → pending",
                "issue_type": "event",
                "created_at": "2026-12-20T22:15:58Z",
                "closed_at": "2026-12-20T22:15:59Z",
            },
            {
                "id": "bh-jur4jg.2",
                "title": "State change: kickoff → approved",
                "issue_type": "event",
                "created_at": "2026-12-20T22:20:17Z",
                "closed_at": "2026-12-20T22:20:18Z",
            },
            {
                "id": "bh-jur4jg.3",
                "title": "chore(config): reconcile bh-jur4jg with main: regenerate "
                "config ledger evidence for work.validation_run_store",
                "issue_type": "task",
                "created_at": "2026-12-21T20:56:16Z",
                "started_at": "2026-12-21T21:09:07Z",
                "closed_at": "2026-12-21T21:47:32Z",
            },
            {
                "id": "bh-jur4jg.4",
                "title": "fix(tests): make run-store index and doctor tests pass the "
                "stateful data-read guard",
                "issue_type": "task",
                "created_at": "2026-12-21T21:56:47Z",
                "started_at": "2026-12-21T22:26:00Z",
                "closed_at": "2026-12-22T01:31:43Z",
            },
            {
                "id": "bh-p65vt6",
                "title": "perf(validation): opt-in SQLite index adapter for the "
                "run-record store — verified on read, falls back to the "
                "scan, rebuildable",
                "issue_type": "feature",
                "created_at": "2026-12-20T22:15:53Z",
                "started_at": "2026-12-20T23:09:28Z",
                "closed_at": "2026-12-21T05:22:04Z",
            },
            {
                "id": "bh-yogi05",
                "title": "docs(validation): the run-record store port, its adapters "
                "and how to switch; a bh doctor check that the index matches "
                "the manifests",
                "issue_type": "task",
                "created_at": "2026-12-20T22:15:54Z",
                "started_at": "2026-12-21T05:23:06Z",
                "closed_at": "2026-12-21T05:36:10Z",
            },
        ],
    },
    "bh-7sfaiq": {
        "epic": {
            "id": "bh-7sfaiq",
            "title": "fix(validation): 0.54.4 — a release that adds a validator file "
            "no longer refuses its own remote verdicts (verify with the run's "
            "path set)",
            "issue_type": "epic",
            "created_at": "2026-12-21T22:27:02Z",
            "started_at": "2026-12-22T01:38:17Z",
            "closed_at": "2026-12-22T02:31:39Z",
        },
        "children": [
            {
                "id": "bh-7sfaiq.1",
                "title": "State change: kickoff → pending",
                "issue_type": "event",
                "created_at": "2026-12-21T22:27:05Z",
                "closed_at": "2026-12-21T22:27:06Z",
            },
            {
                "id": "bh-7sfaiq.2",
                "title": "State change: kickoff → approved",
                "issue_type": "event",
                "created_at": "2026-12-22T01:37:42Z",
                "closed_at": "2026-12-22T01:37:43Z",
            },
            {
                "id": "bh-x66bre",
                "title": "fix(validation): the keyless verifier recomputes the "
                "validator digest at workflow_sha over the run's attested "
                "path set",
                "issue_type": "bug",
                "created_at": "2026-12-21T22:27:02Z",
                "started_at": "2026-12-22T01:39:34Z",
                "closed_at": "2026-12-22T02:07:43Z",
            },
        ],
    },
    "bh-ecvn5w": {
        "epic": {
            "id": "bh-ecvn5w",
            "title": "perf(release): a release's own Actions run is never queued "
            "behind other runs from the same frame (release lane)",
            "issue_type": "epic",
            "created_at": "2026-12-21T20:43:13Z",
            "started_at": "2026-12-21T22:24:52Z",
            "closed_at": "2026-12-22T03:46:27Z",
        },
        "children": [
            {
                "id": "bh-7yqvzp",
                "title": "perf(release): hold other remote dispatches from this frame "
                "while a release's release-exact run is in flight",
                "issue_type": "task",
                "created_at": "2026-12-21T20:43:13Z",
                "started_at": "2026-12-21T22:26:00Z",
                "closed_at": "2026-12-22T02:23:06Z",
            },
            {
                "id": "bh-ecvn5w.1",
                "title": "State change: kickoff → pending",
                "issue_type": "event",
                "created_at": "2026-12-21T20:43:17Z",
                "closed_at": "2026-12-21T20:43:18Z",
            },
            {
                "id": "bh-ecvn5w.2",
                "title": "State change: kickoff → approved",
                "issue_type": "event",
                "created_at": "2026-12-21T22:24:10Z",
                "closed_at": "2026-12-21T22:24:11Z",
            },
            {
                "id": "bh-ecvn5w.3",
                "title": "State change: review → changes-requested",
                "issue_type": "event",
                "created_at": "2026-12-22T02:34:15Z",
                "closed_at": "2026-12-22T02:34:16Z",
            },
            {
                "id": "bh-ecvn5w.4",
                "title": "chore(release): reconcile the release-lane container with main",
                "issue_type": "task",
                "created_at": "2026-12-22T02:35:44Z",
                "started_at": "2026-12-22T02:51:41Z",
                "closed_at": "2026-12-22T03:05:15Z",
            },
            {
                "id": "bh-ecvn5w.5",
                "title": "fix(tests): declare the repo read in test_recover_apply_ends_the_lane",
                "issue_type": "bug",
                "created_at": "2026-12-22T03:24:00Z",
                "started_at": "2026-12-22T03:30:40Z",
                "closed_at": "2026-12-22T03:36:43Z",
            },
        ],
    },
    "bh-00n4zk": {
        "epic": {
            "id": "bh-00n4zk",
            "title": "feat(validation): seeded, signed rust leg cache — candidate legs "
            "restore main's verified target/ snapshot and the verdict still "
            "counts (option (c), Amendment LC)",
            "issue_type": "epic",
            "created_at": "2026-12-21T00:02:16Z",
            "started_at": "2026-12-21T00:09:37Z",
            "closed_at": "2026-12-22T05:55:16Z",
        },
        "children": [
            {
                "id": "bh-00n4zk.1",
                "title": "State change: kickoff → pending",
                "issue_type": "event",
                "created_at": "2026-12-21T00:02:23Z",
                "closed_at": "2026-12-21T00:02:24Z",
            },
            {
                "id": "bh-00n4zk.2",
                "title": "State change: kickoff → approved",
                "issue_type": "event",
                "created_at": "2026-12-21T00:08:36Z",
                "closed_at": "2026-12-21T00:08:37Z",
            },
            {
                "id": "bh-00n4zk.3",
                "title": "fix(validation): reconcile bh-00n4zk container with main "
                "(validate-dispatch.yml and trust ADR conflicts)",
                "issue_type": "task",
                "created_at": "2026-12-21T20:56:39Z",
                "started_at": "2026-12-21T21:19:48Z",
                "closed_at": "2026-12-21T21:47:26Z",
            },
            {
                "id": "bh-00n4zk.4",
                "title": "fix(tests): declare the checkout read of the spawned "
                "leg-seed CLI in the data-read guard",
                "issue_type": "bug",
                "created_at": "2026-12-22T01:36:53Z",
                "started_at": "2026-12-22T01:38:30Z",
                "closed_at": "2026-12-22T01:47:07Z",
            },
            {
                "id": "bh-00n4zk.5",
                "title": "fix(config): absorb main into the leg-cache container and "
                "regenerate the conflicting generated artifacts",
                "issue_type": "bug",
                "created_at": "2026-12-22T01:48:24Z",
                "started_at": "2026-12-22T01:52:10Z",
                "closed_at": "2026-12-22T02:11:26Z",
            },
            {
                "id": "bh-00n4zk.6",
                "title": "fix(config): absorb v0.54.4 main into the leg-cache "
                "container and regenerate generated artifacts",
                "issue_type": "bug",
                "created_at": "2026-12-22T05:14:08Z",
                "started_at": "2026-12-22T05:15:38Z",
                "closed_at": "2026-12-22T05:33:16Z",
            },
            {
                "id": "bh-17yfzl",
                "title": "ci(validation): seed workflow on main builds the rust "
                "target/ snapshot, saves it by exact key, and a separate job "
                "signs its manifest under seed_identity",
                "issue_type": "feature",
                "created_at": "2026-12-21T00:02:17Z",
                "started_at": "2026-12-21T05:29:47Z",
                "closed_at": "2026-12-21T06:23:11Z",
            },
            {
                "id": "bh-3wuq9z",
                "title": "docs(adr): accept Amendment LC (LC.1-LC.5) to the "
                "remote-verdict trust ADR — the seeded leg cache; LC.6 "
                "recorded as proposed, not accepted",
                "issue_type": "task",
                "created_at": "2026-12-21T00:02:16Z",
                "started_at": "2026-12-21T00:11:01Z",
                "closed_at": "2026-12-21T00:23:32Z",
            },
            {
                "id": "bh-envkyx",
                "title": "feat(validation): rust legs restore the seed only after "
                "verifying its signed manifest and content digest "
                "(restore-verified), else run cold; the verifier counts "
                "restore-verified",
                "issue_type": "feature",
                "created_at": "2026-12-21T00:02:17Z",
                "started_at": "2026-12-21T06:24:20Z",
                "closed_at": "2026-12-21T22:21:19Z",
            },
            {
                "id": "bh-jai6x3",
                "title": "ci(validation): validate-dispatch declares cache-mode read "
                "for every job that runs candidate code, and a probe proves "
                "a direct cache save is refused",
                "issue_type": "task",
                "created_at": "2026-12-21T00:02:16Z",
                "started_at": "2026-12-21T00:24:54Z",
                "closed_at": "2026-12-21T05:28:10Z",
            },
            {
                "id": "bh-uhczkw",
                "title": "ci(release): the release build's setup-uv cache cannot be "
                "seeded from candidate-writable scope (re-verify or turn "
                "enable-cache off)",
                "issue_type": "task",
                "created_at": "2026-12-21T00:02:17Z",
                "started_at": "2026-12-21T05:29:41Z",
                "closed_at": "2026-12-21T06:01:48Z",
            },
            {
                "id": "bh-yorvtd",
                "title": "docs(validation): seeded leg cache runbook — enabling "
                "seed_identity, refreshing seeds at release pushes, "
                "verifying, rolling back",
                "issue_type": "task",
                "created_at": "2026-12-21T00:02:18Z",
                "started_at": "2026-12-21T22:22:20Z",
                "closed_at": "2026-12-21T22:37:12Z",
            },
        ],
    },
    "bh-qxzifj": {
        "epic": {
            "id": "bh-qxzifj",
            "title": "perf(validation): 0.54.4 — stateful-only failures surface at "
            "submit, not at finish (impact-selected stateful tests when a "
            "change touches tests or the guards)",
            "issue_type": "epic",
            "created_at": "2026-12-21T22:27:15Z",
            "started_at": "2026-12-22T01:38:48Z",
            "closed_at": "2026-12-22T06:19:45Z",
        },
        "children": [
            {
                "id": "bh-k4g7z0",
                "title": "perf(validation): check/submit runs impact-selected "
                "stateful tests under the enforcing guard plus the "
                "repo-policy tests when a change touches tests or guarded "
                "paths",
                "issue_type": "task",
                "created_at": "2026-12-21T22:27:15Z",
                "started_at": "2026-12-22T01:39:46Z",
                "closed_at": "2026-12-22T02:52:08Z",
            },
            {
                "id": "bh-qxzifj.1",
                "title": "State change: kickoff → pending",
                "issue_type": "event",
                "created_at": "2026-12-21T22:27:18Z",
                "closed_at": "2026-12-21T22:27:19Z",
            },
            {
                "id": "bh-qxzifj.2",
                "title": "State change: kickoff → approved",
                "issue_type": "event",
                "created_at": "2026-12-22T01:38:15Z",
                "closed_at": "2026-12-22T01:38:16Z",
            },
            {
                "id": "bh-qxzifj.3",
                "title": "reconcile(validation): absorb main v0.54.4 into bh-qxzifj "
                "(selective_validation.py + generated artifacts)",
                "issue_type": "task",
                "created_at": "2026-12-22T04:32:17Z",
                "started_at": "2026-12-22T04:38:22Z",
                "closed_at": "2026-12-22T05:17:06Z",
            },
            {
                "id": "bh-qxzifj.4",
                "title": "fix(validation): fleet reader floor for work.gate.stateful_probe keys",
                "issue_type": "task",
                "created_at": "2026-12-22T05:28:56Z",
                "started_at": "2026-12-22T05:43:29Z",
                "closed_at": "2026-12-22T05:58:35Z",
            },
            {
                "id": "bh-qxzifj.5",
                "title": "reconcile(validation): absorb main f8b77bd83 into bh-qxzifj "
                "(generated artifacts only)",
                "issue_type": "task",
                "created_at": "2026-12-22T05:59:06Z",
                "started_at": "2026-12-22T06:01:00Z",
                "closed_at": "2026-12-22T06:10:19Z",
            },
        ],
    },
    "bh-vlifoe": {
        "epic": {
            "id": "bh-vlifoe",
            "title": "spike(validation): question every committed generated artifact; "
            "delete, generate on demand, or make it conflict-free",
            "issue_type": "epic",
            "created_at": "2026-12-22T02:14:28Z",
            "started_at": "2026-12-22T04:32:17Z",
            "closed_at": "2026-12-22T07:03:20Z",
        },
        "children": [
            {
                "id": "bh-pragwl",
                "title": "Spike: a conflict-free refresh for generated artifacts that "
                "stay committed (merge driver vs refresh regeneration vs "
                "content redesign)",
                "issue_type": "task",
                "created_at": "2026-12-22T02:14:29Z",
                "started_at": "2026-12-22T05:16:30Z",
                "closed_at": "2026-12-22T06:11:38Z",
            },
            {
                "id": "bh-vlifoe.1",
                "title": "State change: kickoff → pending",
                "issue_type": "event",
                "created_at": "2026-12-22T02:14:34Z",
                "closed_at": "2026-12-22T02:14:35Z",
            },
            {
                "id": "bh-vlifoe.2",
                "title": "State change: kickoff → approved",
                "issue_type": "event",
                "created_at": "2026-12-22T04:31:27Z",
                "closed_at": "2026-12-22T04:31:28Z",
            },
            {
                "id": "bh-vzvy5c",
                "title": "Decision: generated artifacts: which go, which become "
                "build-time, and how the rest merge without reconcile leaves",
                "issue_type": "task",
                "created_at": "2026-12-22T02:14:29Z",
                "started_at": "2026-12-22T06:12:35Z",
                "closed_at": "2026-12-22T06:21:47Z",
            },
            {
                "id": "bh-y6kiac",
                "title": "Spike: who reads each generated artifact, and does it need "
                "to be committed?",
                "issue_type": "task",
                "created_at": "2026-12-22T02:14:29Z",
                "started_at": "2026-12-22T04:33:46Z",
                "closed_at": "2026-12-22T05:15:27Z",
            },
        ],
    },
    "bh-0c2k1i": {
        "epic": {
            "id": "bh-0c2k1i",
            "title": "perf(validation): the local rust check drops from 9-13 min to "
            "under 4: cheaper native parity/replay, a check-phase subset, "
            "verified sccache hits",
            "issue_type": "epic",
            "created_at": "2026-12-22T02:14:40Z",
            "started_at": "2026-12-22T04:32:17Z",
            "closed_at": "2026-12-22T10:02:33Z",
        },
        "children": [
            {
                "id": "bh-0c2k1i.1",
                "title": "State change: kickoff → pending",
                "issue_type": "event",
                "created_at": "2026-12-22T02:14:46Z",
                "closed_at": "2026-12-22T02:14:47Z",
            },
            {
                "id": "bh-0c2k1i.2",
                "title": "State change: kickoff → approved",
                "issue_type": "event",
                "created_at": "2026-12-22T04:31:38Z",
                "closed_at": "2026-12-22T04:31:39Z",
            },
            {
                "id": "bh-0c2k1i.3",
                "title": "State change: review → changes-requested",
                "issue_type": "event",
                "created_at": "2026-12-22T07:57:53Z",
                "closed_at": "2026-12-22T07:57:54Z",
            },
            {
                "id": "bh-0c2k1i.4",
                "title": "chore(validation): absorb main 7f0058cc2 into the bh-0c2k1i "
                "container and reconcile conflicts",
                "issue_type": "task",
                "created_at": "2026-12-22T07:58:25Z",
                "started_at": "2026-12-22T08:03:55Z",
                "closed_at": "2026-12-22T08:28:22Z",
            },
            {
                "id": "bh-0c2k1i.5",
                "title": "fix(tests): declare the checkout reads of the sccache-pin "
                "and rust-check-subset tests for the data-read guard",
                "issue_type": "task",
                "created_at": "2026-12-22T08:59:04Z",
                "started_at": "2026-12-22T09:11:12Z",
                "closed_at": "2026-12-22T09:25:45Z",
            },
            {
                "id": "bh-pxwg1m",
                "title": "perf(tests): find and cut the cost of native_replay (233 s) "
                "and native_config_write (65 s) without dropping a case",
                "issue_type": "task",
                "created_at": "2026-12-22T02:14:40Z",
                "started_at": "2026-12-22T04:33:46Z",
                "closed_at": "2026-12-22T05:51:06Z",
            },
            {
                "id": "bh-rn5oyv",
                "title": "chore(rust): verify sccache hits across worktrees on the "
                "factory and stop a stray 10 GiB server from capping the "
                "cache",
                "issue_type": "task",
                "created_at": "2026-12-22T02:14:41Z",
                "started_at": "2026-12-22T05:52:09Z",
                "closed_at": "2026-12-22T06:12:09Z",
            },
            {
                "id": "bh-xx29pj",
                "title": "perf(validation): bh work check runs a fast rust subset "
                "locally when the gate runs the full rust key remotely at "
                "submit",
                "issue_type": "task",
                "created_at": "2026-12-22T02:14:41Z",
                "started_at": "2026-12-22T06:13:21Z",
                "closed_at": "2026-12-22T07:57:26Z",
            },
        ],
    },
}
