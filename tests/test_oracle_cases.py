"""Replay-oracle case format: record, digest, verify, replay (bh-xk9y1k).

Unit cases use an in-process fake runner. The one real-``bh`` case spawns the installed ``bh``
against a World-built fixture hive and runs only inside ``scripts/hermetic.sh``.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path

import pytest

from harness import oracle_cases as oc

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


def test_extension_points_normalizer_and_effects_dumper(tmp_path):
    class Upper:
        name = "upper"

        def __call__(self, text):
            return text.upper()

    record(tmp_path, fake(stdout="abc\n"), normalizers=[Upper()], effects_dumper=lambda: "fx\n")
    folder = tmp_path / "config.path"
    assert (folder / "plain.stdout").read_text() == "ABC\n"
    assert (folder / "plain.effects").read_text() == "fx\n"
    assert json.loads((folder / "cases.json").read_text())["cases"]["plain"]["normalizers"] == [
        "upper"
    ]
    assert oc.verify_corpus(tmp_path).ok


def test_real_subprocess_runner_refuses_outside_fence(monkeypatch):
    monkeypatch.delenv("BH_HERMETIC_FENCE", raising=False)
    with pytest.raises(oc.FenceError):
        oc.subprocess_runner([sys.executable, "-c", "pass"])([])


@pytest.mark.skipif(
    os.environ.get("BH_HERMETIC_FENCE") != "1", reason="records real bh: fenced runs only"
)
def test_record_and_replay_real_bh_read_in_fence(tmp_path, world, monkeypatch):
    """A real ``bh config path`` over the World's isolated config, recorded then replayed."""
    monkeypatch.setenv("BH_SKIP_SETUP_CHECK", "1")
    bh = Path(sys.executable).parent / "bh"
    real = oc.subprocess_runner([str(bh)], env=dict(os.environ))

    def runner(args):
        # bh logs a timestamped config warning on stderr. Named normalizers (bh-7fq9mp) will own
        # that noise; until they exist this test compares status and stdout only.
        # TODO(bh-7fq9mp): drop this wrapper once the timestamp normalizer exists.
        result = real(args)
        return oc.CommandResult(result.status, result.stdout, "")

    case = oc.record_case(
        tmp_path / "corpus",
        name="path",
        operation="config.path",
        args=["config", "path"],
        runner=runner,
    )
    assert case.stdout.strip() == str(world.cfg_path)
    folder = tmp_path / "corpus" / "config.path"
    assert oc.verify_corpus(tmp_path / "corpus").ok
    assert oc.replay_case(folder, "path", runner).ok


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
        fake(stderr="boom\n", status=1),
        operation="hive.ready",
        args=["hive", "ready", "--json"],
    )
    assert oc.verify_corpus(tmp_path).ok
