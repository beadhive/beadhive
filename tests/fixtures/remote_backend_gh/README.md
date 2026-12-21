# Recorded GitHub Actions runs for the gh-actions RemoteBackend (bh-ggzzgt.5)

`tests/harness/remote_backend_gh_replay.py` replays these so `tests/test_remote_backend_gh.py`
runs the backend, and the RemoteBackend conformance kit, with no network and no real git.

| Fixture | Run | What it holds |
|---|---|---|
| `run-49073794012` | https://github.com/beadhive/beadhive/actions/runs/49073794012 | bh-ggzzgt.5's real end-to-end run: keys `docs` + `unit` on candidate `882c18bd4174`, pushed through `GhActionsBackend.submit` to `refs/heads/validate/bh-ggzzgt.5-882c18bd4174` (deleted afterwards). Every distinct moment from "no run visible yet" to completed, and every git call the backend made, including the push. |
| `run-49068360796` | https://github.com/beadhive/beadhive/actions/runs/49068360796 | bh-d0q7vs's reference run: `docs`, `unit`, `stateful` x 4 plus its collect job; the stateful shards genuinely fail. Completed when recorded; the push was bh-d0q7vs's, so tests stand in a recorded pusher for it. |

## Layout

- `run.json`: `source` (the run), `ref` (the RunRef before the run is found), `request` (the
  request file W carries), `steps` and `git`.
  - `steps`: oldest first, the JSON body `gh run list --branch --commit --event push --json ...`
    printed and the one `gh run view <id> --json ...,jobs` printed (`null` before the run existed)
    each time either changed. Job `steps` are trimmed; nothing else is.
  - `git`: every git call the backend made (arguments, stdin when given, return code, stdout).
- `artifacts/<artifact>/`: the files `gh run download` wrote, unchanged, except in
  `run-49068360796`'s `junit-stateful-*`: each `pytest-*.xml` is stored as `pytest-*.xml.gz`
  reduced to its bare `<testcase>` elements and their outcome child (`failure` / `error` /
  `skipped`) -- names, times and output dropped, counts unchanged -- and `key.log` and
  `junit-keys.txt.gz` are cut to their first three lines. The replay serves `*.xml.gz` as `*.xml`.

Only the JSON bodies gh printed are kept: no tokens, no HTTP headers. Re-record by driving a run
with `RecordingGh` / `RecordingGit` from the replay module and the backend's real runners.

## Cancel (bh-fax3mh): synthetic, not recorded

`ReplayGh` also answers `gh run cancel <id> -R <repo>`. That answer is NOT a recording: no real
run was cancelled. On a run that is not completed it succeeds with no output and from then on
serves the run as `completed` / `cancelled` (jobs too); on a completed run it refuses with
gh's `Cannot cancel a workflow run that is completed`; `cancel_refusal` forces any other error.
Re-record by cancelling a real validate run through `RecordingGh`.

## Dispatch lookup (bh-rvl3a7): recorded, read-only

`dispatch-49051879321/transcript.json` is the phase-2 dispatch client's run lookup, recorded with
read-only `gh run list` / `gh run view` calls (no run was dispatched to record it) against
bh-dv4eo's real `workflow_dispatch` run
<https://github.com/beadhive/beadhive/actions/runs/49051879321> and the six other dispatches of
the same workflow and branch that share its listing. Each `calls` entry is the exact gh argument
list and the JSON body gh printed. `tests/test_remote_backend_gh_dispatch.py` replays it through
`find_dispatched_run` and `read_dispatched_run`; the dispatch itself (`gh workflow run`, whose
run URL gh 2.97 prints, bh-dv4eo E7) is driven by a scripted fake there, because no phase-2
workflow can be dispatched before it is on the default branch.
