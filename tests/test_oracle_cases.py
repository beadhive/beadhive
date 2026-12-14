"""Replay-oracle case format: record, digest, verify, replay (bh-xk9y1k).

Unit cases use an in-process fake runner. The one real-``bh`` case spawns the installed ``bh``
against a World-built fixture hive and runs only inside ``scripts/hermetic.sh``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import sys
import tomllib
import uuid
from pathlib import Path

import pytest
from scripts import isolation

from harness import oracle_cases as oc
from harness import oracle_kinds as ok
from harness import oracle_normalizers as on

pytestmark = pytest.mark.reads_repo(paths=[".python-version", "docs/schemas/wire/**"])

WIRE = oc.latest_wire_release()


def fake(stdout="", stderr="", status=0):
    calls = []

    def run(args):
        calls.append(list(args))
        return oc.CommandResult(status, stdout, stderr)

    run.calls = calls
    return run


def record(root, runner, **kw):
    params = {
        "name": "plain",
        "operation": "config.path",
        "args": ["config", "path"],
        "runner": runner,
    }
    params.update(kw)
    return oc.record_case(root, **params)


def test_record_writes_documented_files_and_digest(tmp_path):
    case = record(tmp_path, fake(stdout="/x/config.yaml\n"))
    folder = tmp_path / "config.path"
    assert sorted(p.name for p in folder.iterdir()) == [
        "cases.json",
        "plain.effects",
        "plain.stderr",
        "plain.stdout",
        "plain.toml",
    ]
    spec = tomllib.loads((folder / "plain.toml").read_text())
    assert spec["bin"]["name"] == "bh"
    assert spec["args"] == ["config", "path"]
    assert spec["status"]["code"] == 0
    assert (folder / "plain.stdout").read_text() == "/x/config.yaml\n"
    entry = json.loads((folder / "cases.json").read_text())["cases"]["plain"]
    assert len(entry["digest"]) == 64
    assert entry["operation"] == "config.path"
    assert entry["wire_release"] == WIRE
    assert entry["payload_version"] == oc.payload_version()
    assert entry["python_minor"] == oc.PINNED_PYTHON_MINOR
    assert case.provenance.operation == "config.path"


def test_replay_of_recorded_read_passes(tmp_path):
    record(tmp_path, fake(stdout="same\n"))
    report = oc.replay_case(tmp_path / "config.path", "plain", fake(stdout="same\n"))
    assert report.ok, report.summary()
    assert report.checked == 1


def test_replay_reports_behaviour_drift(tmp_path):
    record(tmp_path, fake(stdout="same\n"))
    report = oc.replay_case(tmp_path / "config.path", "plain", fake(stdout="other\n", status=1))
    assert not report.ok
    assert any("stdout differs" in p for p in report.problems)
    assert any("status 1" in p for p in report.problems)


@pytest.mark.parametrize("suffix", [".stdout", ".stderr", ".effects", ".toml"])
def test_hand_edited_case_fails_on_digest(tmp_path, suffix):
    record(tmp_path, fake(stdout="same\n"))
    folder = tmp_path / "config.path"
    with (folder / f"plain{suffix}").open("a") as stream:
        stream.write("# edited\n" if suffix == ".toml" else "edited\n")
    assert any("digest mismatch" in p for p in oc.verify_corpus(tmp_path).problems)
    assert not oc.replay_case(folder, "plain", fake(stdout="same\n")).ok


def test_hand_edited_provenance_fails_on_digest(tmp_path):
    record(tmp_path, fake())
    index_path = tmp_path / "config.path" / "cases.json"
    index = json.loads(index_path.read_text())
    index["cases"]["plain"]["payload_version"] = "9.9.9"
    index_path.write_text(json.dumps(index))
    assert any("digest mismatch" in p for p in oc.verify_corpus(tmp_path).problems)


def test_deleted_digest_entry_fails_not_accepted(tmp_path):
    record(tmp_path, fake(stdout="same\n"))
    record(tmp_path, fake(), name="second")
    index_path = tmp_path / "config.path" / "cases.json"
    index = json.loads(index_path.read_text())
    del index["cases"]["plain"]
    index_path.write_text(json.dumps(index))
    report = oc.verify_corpus(tmp_path)
    assert any("plain: files exist but no digest entry" in p for p in report.problems)
    assert not oc.replay_case(tmp_path / "config.path", "second", fake()).ok


def test_deleted_cases_json_fails(tmp_path):
    record(tmp_path, fake())
    (tmp_path / "config.path" / "cases.json").unlink()
    assert any("no digest entry" in p for p in oc.verify_corpus(tmp_path).problems)


def test_entry_without_files_and_missing_file_fail(tmp_path):
    record(tmp_path, fake())
    record(tmp_path, fake(), name="other")
    folder = tmp_path / "config.path"
    (folder / "other.stderr").unlink()
    for suffix in oc.CASE_SUFFIXES:
        (folder / f"plain{suffix}").unlink()
    problems = oc.verify_corpus(tmp_path).problems
    assert any("plain: digest entry but no case files" in p for p in problems)
    assert any("missing files .stderr" in p for p in problems)


def test_record_refused_under_other_python_minor(tmp_path, monkeypatch):
    monkeypatch.setattr(oc, "current_python_minor", lambda: "3.11")
    runner = fake()
    with pytest.raises(oc.PythonMinorError):
        record(tmp_path, runner)
    assert runner.calls == []
    assert list(tmp_path.iterdir()) == []


def test_replay_under_other_python_minor_fails_unless_flagged(tmp_path, monkeypatch):
    record(tmp_path, fake(stdout="s\n"))
    folder = tmp_path / "config.path"
    monkeypatch.setattr(oc, "current_python_minor", lambda: "3.13")
    refused = oc.replay_case(folder, "plain", fake(stdout="s\n"))
    assert not refused.ok
    assert any("running 3.13" in p for p in refused.problems)
    flagged = oc.replay_case(folder, "plain", fake(stdout="s\n"), allow_minor_mismatch=True)
    assert flagged.ok
    assert flagged.summary().startswith("FLAGGED[allow-python-minor-mismatch]: ")


def test_case_recorded_under_unpinned_minor_fails_verify(tmp_path, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(oc, "PINNED_PYTHON_MINOR", "3.11")
        patched.setattr(oc, "current_python_minor", lambda: "3.11")
        record(tmp_path, fake())
    assert any("pinned" in p for p in oc.verify_corpus(tmp_path).problems)


def test_json_stdout_must_be_valid_json(tmp_path):
    with pytest.raises(oc.SchemaViolation, match="not valid JSON"):
        record(
            tmp_path,
            fake(stdout="{not json"),
            operation="hive.ready",
            args=["hive", "ready", "--json"],
        )
    assert list(tmp_path.iterdir()) == []


def test_json_stdout_must_match_wire_schema(tmp_path):
    with pytest.raises(oc.SchemaViolation, match="violates"):
        record(
            tmp_path,
            fake(stdout=json.dumps({"unexpected": True})),
            operation="hive.ready",
            args=["hive", "ready", "--json"],
        )
    assert list(tmp_path.iterdir()) == []


def test_json_stdout_matching_schema_records(tmp_path):
    record(
        tmp_path,
        fake(stdout=json.dumps({"any": ["json", 1]})),
        name="json",
        operation="alerts.show",
        args=["alerts", "show", "--json"],
    )
    assert (tmp_path / "alerts.show" / "json.stdout").exists()


def test_unknown_operation_and_mismatched_args_refused(tmp_path):
    with pytest.raises(oc.UnknownOperation):
        record(tmp_path, fake(), operation="nope.nothing")
    with pytest.raises(oc.UnknownOperation):
        record(tmp_path, fake(), args=["config", "get"])


def test_root_routing_options_may_lead_the_command_path(tmp_path):
    # bh-huzz9g: `bh --hive fx bd ...` / `bh -a bd ...` record under the operation they name.
    for n, args in enumerate(
        (
            ["--hive", "fx", "config", "path"],
            ["--hive=fx", "config", "path"],
            ["-a", "config", "path"],
            ["--all", "config", "path"],
        )
    ):
        record(tmp_path, fake(), name=f"routed-{n}", args=args)
    for args in (["--hive"], ["--version", "config", "path"], ["--hive", "fx", "config"]):
        with pytest.raises(oc.UnknownOperation):
            record(tmp_path, fake(), name="bad", args=args)


def test_extension_points_normalizer_and_effects_dumper(tmp_path):
    record(
        tmp_path,
        fake(stdout="at 2026-12-01T10:00:00Z\n"),
        normalizers=["timestamp"],
        effects_dumper=lambda: "fx\n",
    )
    folder = tmp_path / "config.path"
    assert (folder / "plain.stdout").read_text() == "at <TIMESTAMP>\n"
    assert (folder / "plain.effects").read_text() == "fx\n"
    assert json.loads((folder / "cases.json").read_text())["cases"]["plain"]["normalizers"] == [
        "timestamp"
    ]
    assert oc.verify_corpus(tmp_path).ok


def test_real_subprocess_runner_refuses_outside_fence(monkeypatch):
    monkeypatch.delenv(isolation.FENCE_MARKER[0], raising=False)
    with pytest.raises(oc.FenceError):
        oc.subprocess_runner([sys.executable, "-c", "pass"])([])


@pytest.mark.skipif(not isolation.inside_fence(), reason="records real bh: fenced runs only")
def test_record_and_replay_real_bh_read_in_fence(tmp_path, world, monkeypatch):
    """A real ``bh config path`` over the World's isolated config, recorded then replayed."""
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    bh = Path(sys.executable).parent / "bh"
    real = oc.subprocess_runner([str(bh)], env=dict(os.environ))

    case = oc.record_case(
        tmp_path / "corpus",
        name="path",
        operation="config.path",
        args=["config", "path"],
        runner=real,
        normalizers=["timestamp"],
    )
    assert case.stdout.strip() == str(world.cfg_path)
    folder = tmp_path / "corpus" / "config.path"
    assert oc.verify_corpus(tmp_path / "corpus").ok
    report = oc.replay_case(folder, "path", real)
    assert report.ok, report.summary()
    assert report.summary().startswith("FLAGGED[normalizer:timestamp]: ")


def _edit_index(root, fn):
    path = root / "config.path" / "cases.json"
    index = json.loads(path.read_text())
    fn(index)
    path.write_text(json.dumps(index))


def test_nonexistent_empty_and_caseless_corpus_fail(tmp_path):
    assert not oc.verify_corpus(tmp_path / "nope").ok
    (tmp_path / "empty").mkdir()
    assert any("no operation folders" in p for p in oc.verify_corpus(tmp_path / "empty").problems)
    (tmp_path / "empty" / "config.path").mkdir()
    assert any("no cases" in p for p in oc.verify_corpus(tmp_path / "empty").problems)
    assert oc.main(["verify", str(tmp_path / "nope")]) == 1


def test_normalizers_extra_key_and_format_version_edits_fail(tmp_path):
    for edit in (
        lambda i: i["cases"]["plain"].__setitem__("normalizers", ["wildcard-everything"]),
        lambda i: i["cases"]["plain"].__setitem__("extra", "x"),
        lambda i: i.__setitem__("format_version", 99),
    ):
        root = tmp_path / str(id(edit))
        record(root, fake())
        _edit_index(root, edit)
        assert not oc.verify_corpus(root).ok


def test_case_rename_fails_on_digest(tmp_path):
    record(tmp_path, fake())
    folder = tmp_path / "config.path"
    for suffix in oc.CASE_SUFFIXES:
        (folder / f"plain{suffix}").rename(folder / f"renamed{suffix}")
    _edit_index(tmp_path, lambda i: i["cases"].__setitem__("renamed", i["cases"].pop("plain")))
    assert any("digest mismatch" in p for p in oc.verify_corpus(tmp_path).problems)


def test_replay_compares_effects_and_requires_dumper(tmp_path):
    record(tmp_path, fake(stdout="x\n"), effects_dumper=lambda: "bead open\n")
    folder = tmp_path / "config.path"
    missing = oc.replay_case(folder, "plain", fake(stdout="x\n"))
    assert any("no dumper supplied" in p for p in missing.problems)
    same = oc.replay_case(folder, "plain", fake(stdout="x\n"), effects_dumper=lambda: "bead open\n")
    assert same.ok
    drift = oc.replay_case(folder, "plain", fake(stdout="x\n"), effects_dumper=lambda: "closed\n")
    assert any("effects differ" in p for p in drift.problems)


def test_pinned_minor_matches_python_version_file():
    version = (Path(__file__).resolve().parents[1] / ".python-version").read_text().strip()
    assert ".".join(version.split(".")[:2]) == oc.PINNED_PYTHON_MINOR


@pytest.mark.parametrize("cases", [["plain"], "x", {"plain": "x"}])
def test_malformed_cases_json_reports_problem(tmp_path, cases):
    record(tmp_path, fake())
    _edit_index(tmp_path, lambda i: i.__setitem__("cases", cases))
    assert not oc.verify_corpus(tmp_path).ok


def test_toml_control_characters_round_trip(tmp_path):
    arg = 'a\x7fb\x01c"d\\e'
    record(tmp_path, fake(), args=["config", "path", arg])
    spec = tomllib.loads((tmp_path / "config.path" / "plain.toml").read_text())
    assert spec["args"] == ["config", "path", arg]


def test_json_error_case_is_recordable(tmp_path):
    record(
        tmp_path,
        fake(stderr="✗ RuntimeError: boom\n", status=1),
        operation="hive.ready",
        args=["hive", "ready", "--json"],
    )
    assert oc.verify_corpus(tmp_path).ok


# --- named normalizers (bh-7fq9mp) ---------------------------------------------------------------

STAMP_A = "WARN 2026-12-01 10:03:07,512 config schema is old"
STAMP_B = "WARN 2026-12-01 10:04:09,001 config schema is old"


def clocked(first, second):
    """A runner whose stderr changes between runs, like a log timestamp a minute later."""
    seen = []

    def run(args):
        seen.append(args)
        return oc.CommandResult(0, "out\n", first if len(seen) % 2 else second)

    return run


def test_two_runs_rule_refuses_unnamed_noise(tmp_path):
    with pytest.raises(oc.UnstableRecording, match="stderr"):
        record(tmp_path, clocked(STAMP_A, STAMP_B))
    assert not (tmp_path / "config.path").exists()
    with pytest.raises(oc.OracleError):
        record(tmp_path, fake(), runs=1)


def test_two_runs_rule_runs_twice_and_names_the_noise(tmp_path):
    runner = fake(stdout="x\n")
    record(tmp_path, runner)
    assert len(runner.calls) == 2
    case = record(tmp_path, clocked(STAMP_A, STAMP_B), name="noisy", normalizers=["timestamp"])
    assert case.stderr == "WARN <TIMESTAMP> config schema is old"
    assert case.normalizers == ("timestamp",)


def test_replay_a_minute_later_passes_with_timestamp_normalizer_and_fails_without(tmp_path):
    # Recorded at 10:03:07, replayed at 10:04:09: the MINUTE moved, which rust-anything's
    # seconds-only wildcard could not absorb (bh-y2pzwq).
    record(tmp_path / "with", fake(stderr=STAMP_A), name="c", normalizers=["timestamp"])
    report = oc.replay_case(tmp_path / "with" / "config.path", "c", fake(stderr=STAMP_B))
    assert report.ok, report.summary()

    record(tmp_path / "without", fake(stderr=STAMP_A), name="c")
    report = oc.replay_case(tmp_path / "without" / "config.path", "c", fake(stderr=STAMP_B))
    assert not report.ok
    assert any("stderr differs" in p for p in report.problems)
    assert not report.summary().startswith("FLAGGED")


def test_every_applied_normalizer_is_on_the_first_line(tmp_path):
    record(tmp_path, fake(stderr=STAMP_A), normalizers=["timestamp", "worktree-path"])
    folder = tmp_path / "config.path"
    ok = oc.replay_case(folder, "plain", fake(stderr=STAMP_B))
    assert (
        ok.summary()
        .splitlines()[0]
        .startswith("FLAGGED[normalizer:timestamp, normalizer:worktree-path]: ")
    )
    # A FAILED verdict prints the line too.
    bad = oc.replay_case(folder, "plain", fake(stderr=STAMP_B, status=3))
    assert not bad.ok
    assert bad.summary().splitlines()[0].startswith("FLAGGED[normalizer:timestamp,")
    assert oc.verify_corpus(tmp_path).summary().startswith("FLAGGED[normalizer:timestamp,")


def test_python_minor_flag_and_normalizers_share_the_first_line(tmp_path, monkeypatch):
    record(tmp_path, fake(stderr=STAMP_A), normalizers=["timestamp"])
    monkeypatch.setattr(oc, "current_python_minor", lambda: "3.99")
    report = oc.replay_case(
        tmp_path / "config.path", "plain", fake(stderr=STAMP_A), allow_minor_mismatch=True
    )
    first = report.summary().splitlines()[0]
    assert first.startswith("FLAGGED[allow-python-minor-mismatch, normalizer:timestamp]: ")


def test_recorded_unknown_normalizer_fails_replay_and_verify(tmp_path):
    record(tmp_path, fake(), normalizers=["timestamp"])
    folder = tmp_path / "config.path"
    _edit_index(tmp_path, lambda i: i["cases"]["plain"].update(normalizers=["bogus"]))
    ran = fake()
    report = oc.replay_case(folder, "plain", ran)
    assert not report.ok
    assert ran.calls == []
    assert any("unknown normalizer 'bogus'" in p for p in report.problems)
    assert not oc.verify_corpus(tmp_path).ok


def test_unknown_normalizer_refused_at_record_time(tmp_path):
    with pytest.raises(oc.UnknownNormalizer):
        record(tmp_path, fake(), normalizers=["bogus"])

    class Imposter:
        name = "timestamp"

        def __call__(self, text):
            return ""

    with pytest.raises(oc.UnknownNormalizer):
        record(tmp_path, fake(), normalizers=[Imposter()])
    with pytest.raises(oc.UnknownNormalizer):
        record(tmp_path, fake(), normalizers=["timestamp", "timestamp"])
    assert not (tmp_path / "config.path").exists()


def test_normalizers_field_must_be_a_list_of_names(tmp_path):
    record(tmp_path, fake())
    _edit_index(tmp_path, lambda i: i["cases"]["plain"].update(normalizers="timestamp"))
    assert not oc.verify_corpus(tmp_path).ok


def test_format_version_lookalikes_fail(tmp_path):
    record(tmp_path, fake())
    for bogus in (True, 1.0):
        _edit_index(tmp_path, lambda i, b=bogus: i.update(format_version=b))
        assert not oc.verify_corpus(tmp_path).ok


WT = "/home/u/.beadhive/worktrees/github/o/r/bh-7fq9mp"
S256 = hashlib.sha256(b"x").hexdigest()
S1 = hashlib.sha1(b"x").hexdigest()
MD5 = hashlib.md5(b"x").hexdigest()
UUID = uuid.UUID(int=0x1234567890ABCDEF1234567890ABCDEF)

NORMALIZER_CASES = {
    "timestamp": [
        ("at 2026-12-01T10:03:07Z x", "at <TIMESTAMP> x"),
        ("at 2026-12-01 10:03:07,512 x", "at <TIMESTAMP> x"),
        ("2026-12-01T10:03:07.123456+02:00", "<TIMESTAMP>"),
        ("2026-12-01T23:59:59-0500", "<TIMESTAMP>"),
    ],
    "lease": [
        (
            "Lease: expires in 4 mins (heartbeat just now)",
            "Lease: expires in <LEASE> (heartbeat just now)",
        ),
        ("lease expires in 30 seconds", "lease expires in <LEASE>"),
        ('lease_expires_at: "x1"', 'lease_expires_at: "<LEASE>"'),
        ("lease_expires_at=1764583000,", "lease_expires_at=<LEASE>,"),
        ('{"lease_expires_at": "2026-12-01T10:00:00Z"}', '{"lease_expires_at": "<LEASE>"}'),
    ],
    "revision-hash": [
        ("a1" * 20, "<REVISION>"),
        ("see " + "b2" * 20 + " ok", "see <REVISION> ok"),
        ("at 1e569d2f0a done", "at 1e569d2f0a done"),
        ("commit 1e569d2f0a done", "commit <REVISION> done"),
        ('"commit": "1e569d2f"', '"commit": "<REVISION>"'),
        ("rev=0123abc", "rev=<REVISION>"),
        ("dolt s7k0j8r4bi5ge3d6q1v2h9u0p4m8c1n3", "dolt <REVISION>"),
        ("dolt " + "s7k0j8r4" * 4, "dolt <REVISION>"),
    ],
    "bd-revision": [
        ('  "revision": "1628497194720499927"\n', '  "revision": "<REVISION>"\n'),
        ('"revision": "-3041622100085138448",\n', '"revision": "<REVISION>",\n'),
    ],
    "worktree-path": [
        (f"at {WT} now", "at <WORKTREE> now"),
        (f"{WT}/src/a.py:12: error", "<WORKTREE>/src/a.py:12: error"),
        ("cd '/x/worktrees/gh/o/r/bh-7fq9mp.1/x'", "cd '<WORKTREE>/x'"),
    ],
    "hive-path": [
        ("=== fx  /tmp/c/0001/world/workspace/github/fixorg/fixhive ===", "=== fx  <HIVE> ==="),
        ("  skip: no checkout at /w/workspace/g/o/r\n", "  skip: no checkout at <HIVE>\n"),
    ],
}

# Per-normalizer must-not-touch text: bead ids, content digests, uuids, dates, non-bh dirs,
# a null lease. Every normalizer is run over ALL of it, not only its own list.
ORDINARY_TEXT = [
    "",
    "plain text, nothing volatile\n",
    "version 0.35.1 on 2026-12-01\n",
    "Created: 2026-12-01 \u00b7 Started: 2026-12-01\n",
    "/home/user/.config/bh/config.yaml\n",
    "commit added and merged\n",
    "deadbeef cafe 12345\n",
    '{"ok": true, "n": 3}\n',
    "bh-xk9y1k bh-7fq9mp.1 bh-3pt7x8 hq-vbha bh-ez4hp4\n",
    "elapsed 00:01:02 at 2026-12-01 10:03\n",
    "12026-12-01 10:03:07 and 2026-12-01T10:03:079\n",
    f'{{"digest": "sha256:{S256}"}}\n',
    f"sha256:{S256} sha256={S256}\n",
    f'{{"sha1": "{S1}"}} sha1:{S1}\n',
    f'{{"md5": "{MD5}"}} md5={MD5} checksum: {S1}\n',
    f"session {UUID.hex} id {UUID}\n",
    "x-" + "a1" * 20 + " " + "abcdefabcdefabcdefabcdefabcdef12\n",
    "rev 20261201, revision 12345678 of schema, commit 1234567, sha 0000000, commit abcdefa\n",
    '{"revision": "1234567890123", "rev": 12}\n  "revision": "v2.1"\n  "revision": null\n',
    "1e569d2f chore(merge): bead bh-ez4hp4\n",
    "Lease: expires expired (heartbeat 57 mins ago)\n",
    "token expires in 3 days; cert expires in 5 min\n",
    '{"lease_expires_at": null, "a": {"lease_expires_at": false}}\n',
    '{"my_lease_expires_at": 5, "xlease_expires_at": "2026"}\n',
    "~/.beadhive/worktrees/x/y/bh-1 $HOME/worktrees/x/y/z/bh-1 /a/myworktrees/b/c/d/bh-1\n",
    "file:///x/worktrees/a/b/c/bh-1 /repo/docs/worktrees/README.md worktrees/a/b/c/bh-1\n",
    "/repo/worktrees/notes/bh-7fq9mp\n",
    "/w/workspace/g/o/r/src/a.py /w/workspace/g/o ~/workspace/g/o/r /a/myworkspace/g/o/r\n",
    "ghijklmnopqrstuvghijklmnopqrstuv is 32 letters, no digit\n",
]


@pytest.mark.parametrize("name", sorted(NORMALIZER_CASES))
def test_each_normalizer_rewrites_its_shape_only(name):
    norm = on.REGISTRY[name]
    assert norm.name == name
    for text, want in NORMALIZER_CASES[name]:
        assert norm(text) == want, text
        assert norm(norm(text)) == norm(text)  # idempotent, deterministic


@pytest.mark.parametrize("name", sorted(NORMALIZER_CASES))
def test_no_normalizer_touches_ordinary_or_adversarial_text(name):
    on.assert_not_blanket(on.REGISTRY[name], ORDINARY_TEXT)


def test_worktree_normalizer_keeps_the_suffix_and_only_bh_roots():
    norm = on.REGISTRY["worktree-path"]
    a, b = norm(f"{WT}/src/a.py"), norm(f"{WT}/src/b.py")
    assert (a, b) == ("<WORKTREE>/src/a.py", "<WORKTREE>/src/b.py")
    assert norm(f"{WT}/src/a.py and {WT}/src/b.py") == "<WORKTREE>/src/a.py and <WORKTREE>/src/b.py"


def test_timestamp_needs_a_time_and_whole_digit_runs():
    norm = on.REGISTRY["timestamp"]
    assert norm("2026-12-01") == "2026-12-01"
    assert norm("12026-12-01 10:03:07") == "12026-12-01 10:03:07"


def test_registry_is_closed_read_only_and_names_match():
    assert set(on.REGISTRY) == {
        "timestamp",
        "lease",
        "revision-hash",
        "bd-revision",
        "worktree-path",
        "hive-path",
    }
    with pytest.raises(TypeError):
        on.REGISTRY["extra"] = on.REGISTRY["lease"]  # type: ignore[index]
    with pytest.raises(on.UnknownNormalizer):
        on.resolve(["timestamp", "everything"])
    assert on.UnknownNormalizer is oc.UnknownNormalizer
    wildcard = on.RegexNormalizer("all", re.compile(r".+", re.S), "<X>")
    with pytest.raises(AssertionError):
        on.assert_not_blanket(wildcard, ORDINARY_TEXT)


# Golden pins: a changed pattern must bump its version AND this table, on purpose (bh-7fq9mp S1).
GOLDEN_FINGERPRINTS = {
    "bd-revision": ("0b9ef8827f450b3946002cbac5623cd56cfa6aaf4d75fadc5260ea2b1ea64327"),
    "lease": ("a81006861b49a2c9361eb2fa5d4155aa079ea9338c672b6299319d9cb4e9302d"),
    "revision-hash": ("b28250c86d22f6f873bd985c55ba87a3aaa0aa54c2d09a0caa17d0b58e891c01"),
    "timestamp": ("872d216ac27f96fa091b04cefdb43e41f0b2bb39a7eecc341fbea98fbf586e0d"),
    "worktree-path": ("2c429347b385c90f12263d0e910423d4e0cd8ef86cb519177f7e933bfd1ee752"),
    "hive-path": ("befef2f71f83633ad4c473ff1c6d9db4623d6a4aabd4e5c52331bc57494b9680"),
}


def test_pattern_fingerprints_are_pinned():
    got = {n: on.fingerprint(on.REGISTRY[n]) for n in sorted(on.REGISTRY)}
    assert got == GOLDEN_FINGERPRINTS, got


def test_changed_normalizer_pattern_fails_verify_and_replay(tmp_path, monkeypatch):
    record(tmp_path, fake(stderr=STAMP_A), normalizers=["timestamp"])
    folder = tmp_path / "config.path"
    assert oc.verify_corpus(tmp_path).ok
    widened = dataclasses.replace(on.REGISTRY["timestamp"], pattern=re.compile(r"\d+"))
    monkeypatch.setattr(on, "REGISTRY", {**on.REGISTRY, "timestamp": widened})
    ran = fake(stderr=STAMP_A)
    report = oc.replay_case(folder, "plain", ran)
    assert not report.ok
    assert ran.calls == []
    assert any("fingerprints differ" in p for p in report.problems)
    assert not oc.verify_corpus(tmp_path).ok


def test_missing_or_edited_fingerprint_fails(tmp_path):
    record(tmp_path, fake(), normalizers=["timestamp"])
    _edit_index(tmp_path, lambda i: i["cases"]["plain"].pop("normalizer_fingerprints"))
    assert not oc.verify_corpus(tmp_path).ok


def test_reset_hook_runs_between_runs_only(tmp_path):
    events = []

    def run(args):
        events.append("run")
        return oc.CommandResult(0, "", "")

    record(tmp_path, run, reset=lambda: events.append("reset"))
    assert events == ["run", "reset", "run"]


def test_changed_guard_or_digest_key_changes_the_fingerprint():
    rev = on.REGISTRY["revision-hash"]
    base = on.fingerprint(rev)
    assert on.fingerprint(dataclasses.replace(rev, guard=None)) != base
    assert on.fingerprint(dataclasses.replace(rev, context=rev.context + "|x")) != base
    assert on.fingerprint(dataclasses.replace(rev, guard=lambda m, text: True)) != base
    # and the guard really is what keeps a digest out
    unguarded = dataclasses.replace(rev, guard=None)
    assert unguarded(f'"sha1": "{S1}"') != f'"sha1": "{S1}"'
    assert rev(f'"sha1": "{S1}"') == f'"sha1": "{S1}"'


def test_fingerprints_accepts_a_generator():
    assert set(on.fingerprints(n for n in ("lease", "timestamp"))) == {"lease", "timestamp"}


# --- errors by kind (bh-x2fmk1) ------------------------------------------------------------------

TYPED = "✗ KeyError: 'name'\n"
BD_MISSING = "Issue bh-zz not found\nHint: this ID may have never existed\n"


def record_failure(root, stderr=TYPED, status=1, **kw):
    return record(root, fake(stderr=stderr, status=status), **kw)


def test_kind_is_the_exception_class_of_the_first_token_line():
    assert ok.exception_kind("✗ KeyError: 'x'\n") == "exception:KeyError"
    assert ok.exception_kind("warn\n✗ OSError: m\n  ↳ Inner: m\n") == "exception:OSError"
    # not a token: indented, mid-line, no colon, free text, or a non-identifier
    for text in ("  ✗ KeyError: x", "a ✗ KeyError: x", "✗ KeyError x", "✗ -a/--all only", ""):
        assert ok.exception_kind(text) is None


@pytest.mark.parametrize(
    "line",
    [
        "✗ refusing: the worktree is dirty\n",
        "✗ bh: no such hive\n",
        "✗ runtime_unavailable: no herdr\n",
        "✗ Error: bad flag\n",
        "✗ Usage: bh config get KEY\n",
        "✗ hint: try again\n",
        "✗ pkg.Err: dotted is not a printed class name\n",
        "✗ AUTHORITY_NOT_READY: the lease is stale\n",
        "✗ PLACEMENT: no seat\n",
        "✗ Refusing: not on main\n",
    ],
)
def test_free_text_refusals_are_not_exception_tokens(line):
    assert ok.exception_kind(line) is None
    with pytest.raises(ok.UnclassifiedError):
        ok.classify(1, line)


@pytest.mark.parametrize("name", ["OSError", "IOError", "FileNotFoundError", "KeyError", "X1y"])
def test_real_exception_class_names_still_match(name):
    assert ok.exception_kind(f"✗ {name}: m\n") == f"exception:{name}"


def _cli_stderr(exc, capsys):
    from beadhive import cli_root

    cli_root._handle_cli_error(exc)
    return capsys.readouterr().err


def test_group_kind_from_the_real_cli_error_handler_keeps_every_leaf(capsys):
    group = ExceptionGroup("g", [RuntimeError("line1\nline2"), KeyError("k")])
    err = _cli_stderr(group, capsys)
    assert ok.exception_kind(err) == "exception:ExceptionGroup[KeyError,RuntimeError]"


def test_group_kind_with_a_multi_line_group_message(capsys):
    group = ExceptionGroup("first\nsecond\nthird", [OSError("a"), ValueError("b")])
    err = _cli_stderr(group, capsys)
    assert ok.exception_kind(err) == "exception:ExceptionGroup[OSError,ValueError]"


def test_group_kind_of_a_nested_group_lists_the_flattened_leaves(capsys):
    inner = ExceptionGroup("inner", [KeyError("k"), OSError("o")])
    group = ExceptionGroup("outer", [inner, ValueError("v")])
    err = _cli_stderr(group, capsys)
    assert ok.exception_kind(err) == "exception:ExceptionGroup[KeyError,OSError,ValueError]"


def test_exception_group_kind_includes_the_sorted_leaf_types():
    text = "✗ ExceptionGroup: unhandled (2 sub-exceptions)\n  ↳ OSError: a\n  ↳ KeyError: b\n"
    assert ok.exception_kind(text) == "exception:ExceptionGroup[KeyError,OSError]"
    assert ok.exception_kind("✗ BaseExceptionGroup: x\n") == "exception:BaseExceptionGroup[]"


def test_exception_group_with_a_different_leaf_fails_replay(tmp_path):
    group = "✗ ExceptionGroup: unhandled (1 sub-exception)\n  ↳ {}: x\n"
    record_failure(tmp_path, stderr=group.format("KeyError"))
    folder = tmp_path / "config.path"
    assert oc.replay_case(folder, "plain", fake(stderr=group.format("KeyError"), status=1)).ok
    assert not oc.replay_case(folder, "plain", fake(stderr=group.format("OSError"), status=1)).ok


def test_status_must_be_an_int():
    for status in ("1", True, 1.0):
        with pytest.raises(ok.UnclassifiedError):
            ok.classify(status, TYPED)


def test_record_stores_kind_and_comparison_mode_in_the_digest_covered_entry(tmp_path):
    case = record_failure(tmp_path)
    assert case.error_kind == "exception:KeyError"
    entry = json.loads((tmp_path / "config.path" / "cases.json").read_text())["cases"]["plain"]
    assert entry["error_kind"] == "exception:KeyError"
    assert entry["stderr_compare"] == "kind"
    ok_case = record(tmp_path, fake(stdout="x\n"), name="fine")
    assert ok_case.error_kind == "none"


def test_right_kind_with_different_wording_passes_and_is_flagged(tmp_path):
    record_failure(tmp_path, stderr="✗ KeyError: 'name'\n")
    report = oc.replay_case(
        tmp_path / "config.path",
        "plain",
        fake(stderr="✗ KeyError: no such key 'other'\n", status=1),
    )
    assert report.ok, report.summary()
    assert report.summary().splitlines()[0].startswith("FLAGGED[errors-by-kind]: ")


def test_wrong_kind_fails_even_with_identical_text_shape(tmp_path):
    record_failure(tmp_path)
    folder = tmp_path / "config.path"
    wrong = oc.replay_case(folder, "plain", fake(stderr="✗ ValueError: 'name'\n", status=1))
    assert not wrong.ok
    assert any(
        "error kind exception:ValueError, recorded exception:KeyError" in p for p in wrong.problems
    )
    assert wrong.summary().splitlines()[0].startswith("FLAGGED[errors-by-kind]")
    untyped = oc.replay_case(folder, "plain", fake(stderr="'name'\n", status=1))
    assert not untyped.ok


def test_exit_code_and_stdout_are_still_compared_for_errors(tmp_path):
    record(tmp_path, fake(stdout="partial\n", stderr=TYPED, status=1))
    folder = tmp_path / "config.path"
    assert not oc.replay_case(folder, "plain", fake("partial\n", TYPED, status=2)).ok
    assert not oc.replay_case(folder, "plain", fake("other\n", TYPED, status=1)).ok
    assert oc.replay_case(folder, "plain", fake("partial\n", TYPED, status=1)).ok


def test_a_success_still_compares_stderr_exactly_and_is_not_flagged(tmp_path):
    record(tmp_path, fake(stderr="note\n"))
    folder = tmp_path / "config.path"
    assert not oc.replay_case(folder, "plain", fake(stderr="different\n")).ok
    good = oc.replay_case(folder, "plain", fake(stderr="note\n"))
    assert good.ok and not good.summary().startswith("FLAGGED")


def test_error_recorded_but_replay_succeeds_fails(tmp_path):
    record_failure(tmp_path)
    report = oc.replay_case(tmp_path / "config.path", "plain", fake())
    assert not report.ok


def record_bd(root, **kw):
    return record(
        root,
        fake(stderr=BD_MISSING, status=1),
        operation="work.issue",
        args=["work", "issue", "bh-zz"],
        bd_passthrough=True,
        **kw,
    )


def test_bd_passthrough_kind_is_declared_and_compared_exactly(tmp_path):
    case = record_bd(tmp_path)
    assert case.error_kind == "bd-passthrough"
    folder = tmp_path / "work.issue"
    assert oc.verify_corpus(tmp_path).ok
    same = oc.replay_case(folder, "plain", fake(stderr=BD_MISSING, status=1))
    assert same.ok, same.summary()
    assert not same.summary().startswith("FLAGGED")  # nothing is loosened


@pytest.mark.parametrize(
    "stderr,status",
    [
        ("no such issue bh-zz\n", 1),  # reworded bd text is a mismatch: it is compared exactly
        ("Traceback (most recent call last):\n  File x\nRuntimeError: boom\n", 1),
        ("", 1),  # silent exit
        ("Error: No such file or directory (os error 2)\n", 1),  # missing binary
        ("thread 'main' panicked\n", 101),
        ("✗ no such hive\n", 1),
        ("  ✗ KeyError: x\n", 1),
        ("✗ KeyError: x\n", 1),
        (BD_MISSING, 0),
    ],
)
def test_bd_passthrough_is_not_a_catch_all(tmp_path, stderr, status):
    record_bd(tmp_path)
    folder = tmp_path / "work.issue"
    assert not oc.replay_case(folder, "plain", fake(stderr=stderr, status=status)).ok


def test_bd_passthrough_applies_the_recorded_normalizers_before_comparing(tmp_path):
    record(
        tmp_path,
        fake(stderr=BD_MISSING + STAMP_A, status=1),
        operation="work.issue",
        args=["work", "issue", "bh-zz"],
        bd_passthrough=True,
        normalizers=["timestamp"],
    )
    folder = tmp_path / "work.issue"
    assert oc.replay_case(folder, "plain", fake(stderr=BD_MISSING + STAMP_B, status=1)).ok


def test_bd_passthrough_is_refused_outside_opaque_argv_operations(tmp_path):
    with pytest.raises(ok.UnclassifiedError):
        record(
            tmp_path,
            fake(stderr="✗ no config key named foo\n", status=1),
            operation="config.get",
            args=["config", "get", "foo"],
            bd_passthrough=True,
        )
    assert not (tmp_path / "config.get").exists()


@pytest.mark.parametrize("operation", ["git", "hub", "toolchain.exec", "checkpoint.run"])
def test_bd_passthrough_is_refused_on_opaque_argv_operations_that_are_not_bd(tmp_path, operation):
    op = oc.load_catalog(WIRE)[operation]
    argv = op["surfaces"]["cli"]["path"].split()
    with pytest.raises(ok.UnclassifiedError, match="does not hand its argv to bd"):
        record(
            tmp_path,
            fake(stderr="x\n", status=1),
            operation=operation,
            args=[*argv, "x"],
            bd_passthrough=True,
        )
    assert not (tmp_path / operation).exists()


@pytest.mark.parametrize("operation", sorted(ok.BD_OPERATIONS))
def test_every_bd_operation_is_opaque_argv_in_the_catalog(operation):
    op = oc.load_catalog(WIRE)[operation]
    assert op["surfaces"]["cli"]["passthrough"]["mode"] == "opaque-argv"


def test_bd_passthrough_on_a_non_passthrough_operation_fails_verify(tmp_path):
    record(
        tmp_path,
        fake(stderr="boom\n", status=1),
        operation="work.issue",
        args=["work", "issue", "x"],
        bd_passthrough=True,
    )
    # move the (self-consistent) case under an operation that does not hand argv to bd
    src = tmp_path / "work.issue"
    dst = tmp_path / "config.path"
    src.rename(dst)
    _retarget(dst, "config.path")
    report = oc.verify_folder(dst)
    assert not report.ok
    assert any("does not hand its argv to bd" in p for p in report.problems)


def _retarget(folder, operation):
    _recompute(folder, lambda e: e.__setitem__("operation", operation))


def _recompute(folder, mutate, name="plain"):
    path = folder / "cases.json"
    index = json.loads(path.read_text())
    entry = index["cases"][name]
    mutate(entry)
    entry["digest"] = oc.case_digest(name, oc._case_files(folder, name), entry)
    path.write_text(json.dumps(index))


def test_failure_without_a_defined_kind_is_refused_and_writes_nothing(tmp_path):
    with pytest.raises(ok.UnclassifiedError):
        record_failure(tmp_path, stderr="boom\n")
    assert not (tmp_path / "config.path").exists()
    with pytest.raises(ok.UnclassifiedError):  # declared passthrough but typed
        record_failure(tmp_path, bd_passthrough=True)
    with pytest.raises(ok.UnclassifiedError):  # declared passthrough but exit 0
        record(tmp_path, fake(), bd_passthrough=True)


def test_a_run_with_another_error_type_is_an_unstable_recording(tmp_path):
    outs = iter([fake(stderr=TYPED, status=1), fake(stderr="✗ OSError: x\n", status=1)])
    with pytest.raises(oc.UnstableRecording, match="stderr"):
        record(tmp_path, lambda args: next(outs)(args))


@pytest.mark.parametrize(
    "key,value",
    [
        ("error_kind", "exception:ValueError"),
        ("error_kind", "bd-passthrough"),
        ("error_kind", 5),
        ("stderr_compare", "exact"),
    ],
)
def test_edited_kind_or_mode_fails_verify_even_with_a_recomputed_digest(tmp_path, key, value):
    record_failure(tmp_path)
    folder = tmp_path / "config.path"
    assert oc.verify_folder(folder).ok
    _recompute(folder, lambda e: e.__setitem__(key, value))
    assert not oc.verify_folder(folder).ok


def test_success_case_cannot_be_loosened_to_kind_by_editing_the_entry(tmp_path):
    record(tmp_path, fake(stderr="note\n"))
    folder = tmp_path / "config.path"
    _recompute(folder, lambda e: e.__setitem__("stderr_compare", "kind"))
    assert not oc.verify_folder(folder).ok


def test_non_int_status_in_the_case_file_fails_verify(tmp_path):
    record_failure(tmp_path)
    folder = tmp_path / "config.path"
    toml = folder / "plain.toml"
    toml.write_text(toml.read_text().replace("status.code = 1", 'status.code = "1"'))
    _recompute(folder, lambda e: None)
    assert not oc.verify_folder(folder).ok


def test_only_the_loosened_case_is_flagged_on_replay(tmp_path):
    record(tmp_path, fake(stdout="x\n"), name="good")
    record_failure(tmp_path, name="bad")
    report = oc.replay_case(tmp_path / "config.path", "good", fake(stdout="x\n"))
    assert report.ok and not report.summary().startswith("FLAGGED")
    flagged = oc.replay_case(tmp_path / "config.path", "bad", fake(stderr=TYPED, status=1))
    assert flagged.flag_names == ["errors-by-kind"]


def test_entry_without_kind_fails_not_defaults_to_exact(tmp_path):
    record(tmp_path, fake())
    _edit_index(tmp_path, lambda i: i["cases"]["plain"].pop("error_kind"))
    assert not oc.verify_folder(tmp_path / "config.path").ok


def test_stderr_edit_that_changes_the_kind_fails_verify(tmp_path):
    record_failure(tmp_path)
    folder = tmp_path / "config.path"
    (folder / "plain.stderr").write_text("✗ ValueError: x\n", encoding="utf-8")
    assert not oc.verify_folder(folder).ok


# --- the declared refusal kind (bh-3pt7x8.3) ---------------------------------------------------

REFUSAL_TEXT = "✗ nope.key is not set\n"


def record_refusal(root, stderr=REFUSAL_TEXT, **kw):
    return record(root, fake(stderr=stderr, status=1), refusal=True, **kw)


def test_refusal_is_declared_recorded_in_the_digest_covered_entry_and_compared_exactly(tmp_path):
    case = record_refusal(tmp_path)
    assert case.error_kind == "refusal"
    folder = tmp_path / "config.path"
    entry = json.loads((folder / "cases.json").read_text())["cases"]["plain"]
    assert (entry["error_kind"], entry["stderr_compare"]) == ("refusal", "exact")
    assert oc.verify_corpus(tmp_path).ok
    same = oc.replay_case(folder, "plain", fake(stderr=REFUSAL_TEXT, status=1))
    assert same.ok, same.summary()


def test_refusal_is_named_on_the_first_line_of_verify_and_replay(tmp_path):
    record_refusal(tmp_path)
    folder = tmp_path / "config.path"
    assert oc.verify_corpus(tmp_path).summary().startswith("FLAGGED[declared-refusal]: ")
    replay = oc.replay_case(folder, "plain", fake(stderr=REFUSAL_TEXT, status=1))
    assert replay.summary().splitlines()[0].startswith("FLAGGED[declared-refusal]: ")
    assert "errors-by-kind" not in replay.flag_names  # it loosens nothing


@pytest.mark.parametrize(
    "stderr,status",
    [
        ("✗ nope.key is unset\n", 1),  # a port with different wording FAILS
        ("✗ nope.key is not set", 1),
        ("", 1),
        (REFUSAL_TEXT, 2),
        (REFUSAL_TEXT, 0),
        ("✗ KeyError: nope.key\n", 1),
    ],
)
def test_refusal_fails_on_any_different_wording_status_or_kind(tmp_path, stderr, status):
    record_refusal(tmp_path)
    folder = tmp_path / "config.path"
    assert not oc.replay_case(folder, "plain", fake(stderr=stderr, status=status)).ok


def test_refusal_is_refused_when_a_typed_token_is_present(tmp_path):
    with pytest.raises(ok.UnclassifiedError, match="exception"):
        record_refusal(tmp_path, stderr="✗ KeyError: 'name'\n")
    assert not (tmp_path / "config.path").exists()


def test_refusal_is_refused_on_a_bd_passthrough_or_an_exit_zero(tmp_path):
    with pytest.raises(ok.UnclassifiedError, match="not both"):
        record(
            tmp_path,
            fake(stderr=BD_MISSING, status=1),
            operation="work.issue",
            args=["work", "issue", "bh-zz"],
            bd_passthrough=True,
            refusal=True,
        )
    with pytest.raises(ok.UnclassifiedError, match="exited 0"):
        record(tmp_path, fake(), refusal=True)
    assert not any(tmp_path.iterdir())


def test_refusal_is_never_auto_detected(tmp_path):
    with pytest.raises(ok.UnclassifiedError):
        record(tmp_path, fake(stderr=REFUSAL_TEXT, status=1))


def test_refusal_is_re_derived_on_verify(tmp_path):
    record_refusal(tmp_path)
    folder = tmp_path / "config.path"
    (folder / "plain.stderr").write_text("✗ ValueError: x\n", encoding="utf-8")
    assert not oc.verify_folder(folder).ok  # a typed token is no refusal
    record_refusal(tmp_path)
    _recompute(folder, lambda e: e.__setitem__("error_kind", "none"))
    assert not oc.verify_folder(folder).ok
    record_refusal(tmp_path)
    _recompute(folder, lambda e: e.__setitem__("stderr_compare", "kind"))
    assert not oc.verify_folder(folder).ok


def test_a_typed_case_cannot_be_relabelled_a_refusal(tmp_path):
    record_failure(tmp_path)
    folder = tmp_path / "config.path"
    _recompute(folder, lambda e: e.__setitem__("error_kind", "refusal"))
    assert not oc.verify_folder(folder).ok
