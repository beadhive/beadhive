"""The phase-2 ``main-with-input`` dispatch client of the gh-actions backend (bh-rvl3a7).

No network: a scripted fake ``gh`` drives the dispatch and both lookups, and the run lookup is
replayed against a recorded transcript of a real ``workflow_dispatch`` run
(``tests/fixtures/remote_backend_gh/dispatch-49051879321``).  Tokens are planted dummies only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
import yaml

from beadhive.modules.work.application import remote_backend_gh as ghb
from beadhive.modules.work.contracts.remote_backend import RemoteBackendError, RunRef
from beadhive.modules.work.domain.remote_validation import validate_ref_name

ROOT = Path(__file__).resolve().parents[1]
TRANSCRIPT = ROOT / "tests" / "fixtures" / "remote_backend_gh" / "dispatch-49051879321"
REPOSITORY = "example/example"
CANDIDATE = "c" * 40
WRAPPER = "d" * 40
MAIN_SHA = "a" * 40
CORR = "0f6b6c1e-3c1d-4c43-9a43-1b1d0c7e5a10"
TITLE = f"bh-validate {CORR}"
TOKEN = "ghp_DUMMYTOKENDUMMYTOKEN0123456789"  # planted, never real
RUN_ID = 4242


def _ref() -> RunRef:
    return RunRef(
        backend="gh-actions",
        repository=REPOSITORY,
        ref=validate_ref_name("bh-x", CANDIDATE),
        head_sha=WRAPPER,
        commit=CANDIDATE,
        tree="e" * 40,
        bead="bh-x",
    )


def _run(**changes) -> dict:
    run = {
        "databaseId": RUN_ID,
        "workflowName": ghb.DISPATCH_WORKFLOW_NAME,
        "status": "queued",
        "conclusion": "",
        "attempt": 1,
        "headSha": MAIN_SHA,
        "headBranch": "main",
        "event": "workflow_dispatch",
        "displayTitle": TITLE,
    }
    run.update(changes)
    return run


class FakeGh:
    """Answers ``workflow run``, ``run list`` and ``run view`` from scripted results."""

    def __init__(
        self,
        *,
        dispatch: ghb.GhResult,
        listings: Sequence[list] = (),
        view: dict | None = None,
        views: Sequence[object] = (),
    ) -> None:
        self.dispatch = dispatch
        self.listings = list(listings)
        self.view = view if view is not None else _run()
        self.views = list(views)  # answered in turn before ``view``
        self.calls: list[list[str]] = []

    def __call__(self, args: Sequence[str]) -> ghb.GhResult:
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["workflow", "run"]:
            return self.dispatch
        if args[:2] == ["run", "list"]:
            listing = self.listings.pop(0) if self.listings else []
            return ghb.GhResult(0, json.dumps(listing))
        if args[:2] == ["run", "view"]:
            view = self.views.pop(0) if self.views else self.view
            if isinstance(view, ghb.GhResult):
                return view
            return ghb.GhResult(0, json.dumps(view))
        raise AssertionError(f"unexpected gh call {args}")


def _printed(run_id: int = RUN_ID, repository: str = REPOSITORY) -> ghb.GhResult:
    return ghb.GhResult(0, f"https://github.com/{repository}/actions/runs/{run_id}\n")


def _dispatch(gh, **changes):
    sleeps: list[float] = []
    arguments = {"corr": CORR, "backend": "gh-fast", "gh": gh, "sleep": sleeps.append}
    arguments.update(changes)
    return ghb.dispatch_main_with_input(_ref(), **arguments), sleeps


# ---- dispatch, then the run from gh's printed URL ---------------------------------------------


def test_dispatch_runs_the_workflow_on_main_with_the_candidate_as_input():
    gh = FakeGh(dispatch=_printed())
    found, sleeps = _dispatch(gh, sign=True)
    assert gh.calls[0] == [
        "workflow",
        "run",
        "validate-dispatch.yml",
        "-R",
        REPOSITORY,
        "--ref",
        "main",
        "-f",
        f"sha={CANDIDATE}",
        "-f",
        f"wrapper={WRAPPER}",
        "-f",
        "bead=bh-x",
        "-f",
        f"corr={CORR}",
        "-f",
        "backend=gh-fast",
        "-f",
        "sign=true",
    ]
    assert gh.calls[1][:3] == ["run", "view", str(RUN_ID)]
    assert len(gh.calls) == 2 and sleeps == []  # 0 list polls (bh-dv4eo E7)
    assert found == ghb.DispatchedRun(
        run=_ref().with_run(RUN_ID, 1),
        corr=CORR,
        backend="gh-fast",
        sign=True,
        branch="main",
        workflow_sha=MAIN_SHA,
        found_by="dispatch-output",
    )


def test_sign_defaults_to_false():
    gh = FakeGh(dispatch=_printed())
    found, _ = _dispatch(gh)
    assert "sign=false" in gh.calls[0] and found.sign is False


def test_a_printed_url_of_another_repository_is_not_taken():
    gh = FakeGh(dispatch=_printed(1, "other/repo"), listings=[[_run()]])
    found, _ = _dispatch(gh)
    assert found.found_by == "run-list" and found.run.run_id == RUN_ID


# ---- the run-name fallback ---------------------------------------------------------------------


def test_without_a_printed_url_the_run_is_found_by_its_run_name():
    unrelated = _run(databaseId=1, displayTitle="bh-validate 11111111-1111-4111-8111-111111111111")
    gh = FakeGh(dispatch=ghb.GhResult(0, ""), listings=[[unrelated], [unrelated, _run()]])
    found, sleeps = _dispatch(gh, lookup=ghb.DispatchLookup(attempts=5, delay=2.5))
    listing = gh.calls[1]
    assert listing[:2] == ["run", "list"]
    for flag, value in {
        "--workflow": "validate-dispatch.yml",
        "--event": "workflow_dispatch",
        "--branch": "main",
    }.items():
        assert listing[listing.index(flag) + 1] == value
    assert sleeps == [2.5]
    assert (found.found_by, found.run.run_id) == ("run-list", RUN_ID)


def test_a_run_never_found_fails_closed_after_the_lookups():
    gh = FakeGh(dispatch=ghb.GhResult(0, ""), listings=[[]] * 3)
    with pytest.raises(RemoteBackendError, match="after 3 lookups; failing closed"):
        _dispatch(gh, lookup=ghb.DispatchLookup(attempts=3, delay=1.0))
    assert len([call for call in gh.calls if call[:2] == ["run", "list"]]) == 3


def test_two_runs_with_one_correlation_id_are_refused():
    gh = FakeGh(dispatch=ghb.GhResult(0, ""), listings=[[_run(), _run(databaseId=RUN_ID + 1)]])
    with pytest.raises(RemoteBackendError, match="more than one dispatched run"):
        _dispatch(gh)


# ---- the run found must be the dispatched run ---------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"event": "push"},
        {"headBranch": "validate/bh-x-cccccccccccc"},
        {"workflowName": "validate"},
        {"displayTitle": "bh-validate 11111111-1111-4111-8111-111111111111"},
        {"databaseId": RUN_ID + 1},
        {"headSha": "main"},
        {"attempt": 0},
    ],
)
def test_a_run_that_is_not_the_dispatched_one_is_refused(changes):
    gh = FakeGh(dispatch=_printed(), view=_run(**changes))
    with pytest.raises(RemoteBackendError):
        _dispatch(gh)


# ---- a just-dispatched run is re-read until it is ours (bh-mgia49) ------------------------------


def _views(gh: FakeGh) -> int:
    return len([call for call in gh.calls if call[:2] == ["run", "view"]])


@pytest.mark.parametrize(
    "early",
    [
        {"displayTitle": ghb.DISPATCH_WORKFLOW_NAME},  # GitHub's default title, before run-name
        {"attempt": None},
    ],
)
def test_a_transient_mismatch_is_re_read_until_the_run_is_observed(early):
    gh = FakeGh(dispatch=_printed(), views=[_run(**early), _run(**early)])
    found, sleeps = _dispatch(gh, lookup=ghb.DispatchLookup(attempts=5, delay=1.5))
    assert _views(gh) == 3 and sleeps == [1.5, 1.5]
    assert found.found_by == "dispatch-output" and found.run == _ref().with_run(RUN_ID, 1)
    assert found.run.run_id == RUN_ID and found.workflow_sha == MAIN_SHA


def test_a_persistent_mismatch_is_refused_after_the_bounded_reads_naming_what_gh_answered():
    stuck = _run(displayTitle=ghb.DISPATCH_WORKFLOW_NAME, attempt=None, headBranch="dev")
    gh = FakeGh(dispatch=_printed(), view=stuck)
    with pytest.raises(RemoteBackendError) as raised:
        _dispatch(gh, lookup=ghb.DispatchLookup(attempts=3, delay=2.0))
    assert _views(gh) == 3
    reason = str(raised.value)
    assert f"run {RUN_ID} refused after 3 reads, observed displayTitle=" in reason
    assert f"not the {ghb.DISPATCH_WORKFLOW_NAME} workflow_dispatch run {TITLE!r} on main" in reason
    for observed in (
        f"displayTitle={ghb.DISPATCH_WORKFLOW_NAME!r}",
        f"workflowName={ghb.DISPATCH_WORKFLOW_NAME!r}",
        "event='workflow_dispatch'",
        "headBranch='dev'",
        "attempt=None",
        f"headSha={MAIN_SHA[:12]!r}",
    ):
        assert observed in reason
    assert MAIN_SHA not in reason  # the head sha is short


def test_a_refusal_never_sleeps_after_the_last_read():
    gh = FakeGh(dispatch=_printed(), view=_run(attempt=None))
    sleeps: list[float] = []
    with pytest.raises(RemoteBackendError, match="after 2 reads"):
        ghb.read_dispatched_run(
            gh,
            REPOSITORY,
            RUN_ID,
            title=TITLE,
            branch="main",
            lookup=ghb.DispatchLookup(attempts=2, delay=4.0),
            sleep=sleeps.append,
        )
    assert _views(gh) == 2 and sleeps == [4.0]


def test_read_dispatched_run_reads_once_by_default():
    gh = FakeGh(dispatch=_printed(), view=_run(displayTitle="other"))

    def no_sleep(_seconds: float) -> None:
        raise AssertionError("a default read never sleeps")

    with pytest.raises(RemoteBackendError, match="after 1 read, observed displayTitle='other'"):
        ghb.read_dispatched_run(gh, REPOSITORY, RUN_ID, title=TITLE, branch="main", sleep=no_sleep)
    assert _views(gh) == 1


def test_a_view_that_is_not_an_object_is_refused_naming_what_it_was():
    gh = FakeGh(dispatch=_printed(), views=[[]])
    with pytest.raises(RemoteBackendError, match="observed a list, not a run object"):
        ghb.read_dispatched_run(gh, REPOSITORY, RUN_ID, title=TITLE, branch="main")


def test_an_observed_title_carrying_credentials_is_redacted():
    gh = FakeGh(dispatch=_printed(), view=_run(displayTitle=f"https://x:{TOKEN}@github.com/"))
    with pytest.raises(RemoteBackendError) as raised:
        ghb.read_dispatched_run(gh, REPOSITORY, RUN_ID, title=TITLE, branch="main")
    assert TOKEN not in str(raised.value) and "***@github.com" in str(raised.value)


def test_credentials_whose_at_sign_lies_past_the_truncation_are_still_redacted():
    # A ghs_ token is 40 chars: the userinfo alone pushes the ``@`` past the 60-char cut.
    secret = "ghs_" + "PLANTEDDUMMY" * 3 + "0123"  # planted, never real
    title = f"https://x-access-token:{secret}@github.com/o/r"
    assert title.index("@") > ghb._OBSERVED_CHARS
    gh = FakeGh(dispatch=_printed(), view=_run(displayTitle=title))
    with pytest.raises(RemoteBackendError) as raised:
        ghb.read_dispatched_run(gh, REPOSITORY, RUN_ID, title=TITLE, branch="main")
    reason = str(raised.value)
    assert "displayTitle='https://***@github.com/o/r'" in reason
    assert "x-access-token" not in reason and "ghs_" not in reason and "PLANTEDDUMMY" not in reason


# ---- inputs, refusals and tokens ----------------------------------------------------------------


#: Planted seed pins (trust ADR Amendment LC): the entry's seed_identity and root pin.
SEED = ghb.SeedPins(
    "https://github.com/o/r/.github/workflows/validate-seed.yml@refs/heads/main", "a" * 64
)


def test_a_dispatch_with_seed_pins_sends_them_and_one_without_sends_nothing_new():
    gh = FakeGh(dispatch=_printed())
    _dispatch(gh, seed=SEED)
    fields = [arg for arg in gh.calls[0] if "=" in arg]
    assert fields[-2:] == [f"seed_identity={SEED.identity}", f"seed_trusted_root_sha256={'a' * 64}"]
    plain = FakeGh(dispatch=_printed())
    _dispatch(plain)
    assert not [arg for arg in plain.calls[0] if arg.startswith("seed_")]


@pytest.mark.parametrize(
    "seed",
    [
        ghb.SeedPins("https://github.com/o/r/.github/workflows/s.yml@refs/heads/feature", "a" * 64),
        ghb.SeedPins("https://github.com/o/r/s.yml@refs/heads/x@refs/heads/main", "a" * 64),
        ghb.SeedPins("http://github.com/o/r/s.yml@refs/heads/main", "a" * 64),
        ghb.SeedPins("https://github.com/o/r/s.yml@refs/heads/main -f x=y", "a" * 64),
        ghb.SeedPins(SEED.identity, "A" * 64),
        ghb.SeedPins(SEED.identity, ""),
    ],
)
def test_malformed_seed_pins_are_refused_before_any_gh_call(seed):
    gh = FakeGh(dispatch=_printed())
    with pytest.raises(RemoteBackendError):
        _dispatch(gh, seed=seed)
    assert gh.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {"corr": "not-a-uuid"},
        {"corr": CORR.upper()},
        {"backend": "two words"},
        {"sign": "true"},
        {"purpose": "review"},
    ],
)
def test_malformed_inputs_are_refused_before_any_gh_call(changes):
    gh = FakeGh(dispatch=_printed())
    with pytest.raises(RemoteBackendError):
        _dispatch(gh, **changes)
    assert gh.calls == []


def test_a_found_run_is_not_dispatched_again():
    gh = FakeGh(dispatch=_printed())
    with pytest.raises(RemoteBackendError, match="not found yet"):
        ghb.dispatch_main_with_input(_ref().with_run(1, 1), corr=CORR, backend="gh", gh=gh)
    assert gh.calls == []


def test_a_refused_dispatch_surfaces_redacted_and_never_carries_a_token():
    refusal = ghb.GhResult(1, "", f"HTTP 403 from https://x:{TOKEN}@api.github.com/")
    gh = FakeGh(dispatch=refusal)
    with pytest.raises(RemoteBackendError) as raised:
        _dispatch(gh)
    assert TOKEN not in str(raised.value) and "***@api.github.com" in str(raised.value)
    # The client passes no credential of its own: gh's own auth is the only auth.
    assert not any("token" in part.lower() for part in gh.calls[0])


def test_the_client_never_reads_a_token_from_the_environment(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    gh = FakeGh(dispatch=_printed())
    found, _ = _dispatch(gh)
    assert TOKEN not in repr(gh.calls) and TOKEN not in repr(found)


# ---- the recorded transcript --------------------------------------------------------------------


def _replay() -> tuple[dict, Callable[[Sequence[str]], ghb.GhResult], list]:
    transcript = json.loads((TRANSCRIPT / "transcript.json").read_text(encoding="utf-8"))
    calls: list[list[str]] = []

    def gh(args: Sequence[str]) -> ghb.GhResult:
        calls.append(list(args))
        for call in transcript["calls"]:
            if call["args"] == list(args):
                return ghb.GhResult(call["returncode"], json.dumps(call["stdout"]))
        raise AssertionError(f"not in the transcript: {list(args)}")

    return transcript, gh, calls


@pytest.mark.reads_repo(paths=["tests/fixtures/remote_backend_gh/dispatch-49051879321/**"])
def test_the_lookup_finds_the_one_recorded_dispatch_run_among_its_siblings():
    transcript, gh, calls = _replay()
    lookup = {
        "title": transcript["title"],
        "branch": transcript["branch"],
        "workflow": transcript["workflow"],
        "workflow_name": transcript["workflow_name"],
    }
    found = ghb.find_dispatched_run(gh, "beadhive/beadhive", **lookup)
    assert found is not None and found["databaseId"] == 49051879321
    assert len(transcript["calls"][0]["stdout"]) == 7  # six other dispatches share the listing
    view = ghb.read_dispatched_run(
        gh,
        "beadhive/beadhive",
        found["databaseId"],
        title=transcript["title"],
        branch=transcript["branch"],
        workflow_name=transcript["workflow_name"],
    )
    assert view["headSha"] == "ac33956232675ca95817907f9db82ea6946b7e16"
    assert [call[:2] for call in calls] == [["run", "list"], ["run", "view"]]
    # Another title, or a run read back under another title, is not that run.
    assert (
        ghb.find_dispatched_run(gh, "beadhive/beadhive", **{**lookup, "title": "dv4eo x"}) is None
    )
    with pytest.raises(RemoteBackendError):
        ghb.read_dispatched_run(
            gh,
            "beadhive/beadhive",
            49051879321,
            title="dv4eo other",
            branch=transcript["branch"],
            workflow_name=transcript["workflow_name"],
        )


@pytest.mark.reads_repo(paths=[".github/workflows/validate-dispatch.yml"])
def test_the_client_names_the_workflow_as_the_workflow_names_itself():
    text = (ROOT / ghb.DISPATCH_WORKFLOW).read_text(encoding="utf-8")
    document = yaml.safe_load(text)
    assert document["name"] == ghb.DISPATCH_WORKFLOW_NAME
    assert document["run-name"] == ghb.DISPATCH_RUN_NAME.format(corr="${{ inputs.corr }}")
    inputs = document[True]["workflow_dispatch"]["inputs"]  # YAML 1.1 reads `on` as True
    sent = ghb.dispatch_inputs(
        _ref(), corr=CORR, backend="b", sign=False, purpose="shadow", seed=SEED
    )
    assert set(inputs) == set(sent)
    # A gate dispatch omits ``purpose`` (the workflow's default), so a workflow that predates
    # the input still takes it (bh-gbbdbz); one with no seed pins omits both seed inputs, whose
    # workflow defaults are empty (bh-envkyx: no seed_identity, the legs run as before).
    gate = ghb.dispatch_inputs(_ref(), corr=CORR, backend="b", sign=False)
    assert set(sent) - set(gate) == {"purpose", "seed_identity", "seed_trusted_root_sha256"}
    assert inputs["purpose"]["default"] == "gate"
    assert inputs["seed_identity"]["default"] == inputs["seed_trusted_root_sha256"]["default"] == ""


# ---- a not-found read of a just-dispatched run is re-read (bh-oceipf) ---------------------------

NOT_FOUND = ghb.GhResult(
    1, "", "HTTP 404: Not Found (https://api.github.com/repos/o/r/actions/runs/1)"
)


def test_a_not_found_then_the_dispatched_run_is_found():
    gh = FakeGh(dispatch=_printed(), views=[NOT_FOUND, NOT_FOUND])
    found, sleeps = _dispatch(gh, lookup=ghb.DispatchLookup(attempts=5, delay=2.0))
    assert _views(gh) == 3 and sleeps == [2.0, 2.0]
    assert found.run.run_id == RUN_ID


def test_a_not_found_on_every_read_is_refused_naming_the_reads():
    gh = FakeGh(dispatch=_printed(), views=[NOT_FOUND] * 3)
    with pytest.raises(RemoteBackendError, match="after 3 reads"):
        _dispatch(gh, lookup=ghb.DispatchLookup(attempts=3, delay=1.0))
    assert _views(gh) == 3


def test_a_not_found_then_default_title_then_the_dispatched_run_is_found():
    early = _run(displayTitle=ghb.DISPATCH_WORKFLOW_NAME)
    gh = FakeGh(dispatch=_printed(), views=[NOT_FOUND, early])
    found, sleeps = _dispatch(gh, lookup=ghb.DispatchLookup(attempts=5, delay=1.0))
    assert _views(gh) == 3 and sleeps == [1.0, 1.0]
    assert found.run.run_id == RUN_ID


@pytest.mark.parametrize(
    "changes",
    [{"databaseId": RUN_ID + 1}, {"workflowName": "other"}, {"headBranch": "dev"}],
)
def test_a_not_found_then_another_run_is_refused(changes):
    gh = FakeGh(dispatch=_printed(), views=[NOT_FOUND], view=_run(**changes))
    with pytest.raises(RemoteBackendError):
        _dispatch(gh, lookup=ghb.DispatchLookup(attempts=2, delay=1.0))


@pytest.mark.parametrize("stderr", ["HTTP 401: Bad credentials", "HTTP 502: Bad Gateway"])
def test_a_non_not_found_gh_error_is_raised_on_the_first_read(stderr):
    gh = FakeGh(dispatch=_printed(), views=[ghb.GhResult(1, "", stderr)])
    with pytest.raises(RemoteBackendError, match="gh run view failed"):
        _dispatch(gh, lookup=ghb.DispatchLookup(attempts=5, delay=1.0))
    assert _views(gh) == 1


def test_the_default_lookup_is_more_than_one_read():
    assert ghb.DispatchLookup().attempts > 1 and ghb.DispatchLookup().delay > 0
