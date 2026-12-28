"""Unit tests for `ws escalate`.

Acceptance criteria covered:
  * Writes an hq-native bead with ``origin:escalation`` + ``intake:untriaged`` — EXACTLY ONE.
  * Captures ``--tool`` + free-text title as metadata.
  * Tags the raiser's role derived from ``--as`` / seat prefix (dev/ → developer, etc.).
  * A host that has or had an HQ and finds none → exits 1 with the recovery command.
  * A host that never had one → nothing filed, no offer, exit 1, no error to repair (bh-2zogmu).
  * ``origin:escalation`` is a valid value in STATE_DIMENSIONS (validated clean; bogus origin
    values are still rejected).
  * The ``role_from_seat`` prefix map covers all declared seat types.

Stubbing strategy: mirrors ``test_report.py`` — monkeypatch ``report.run`` + the registry
seams so no real bd binary is needed.  HQ is simulated by a tmp .beads dir.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import unicodedata
from collections import namedtuple

import pytest

from beadhive import escalate, registry, report, state
from beadhive.state import ORIGIN_ESCALATION, STATE_DIMENSIONS

Completed = namedtuple("Completed", "returncode stdout stderr")

# ---- helpers ----------------------------------------------------------------

_HQ_ENTRY = {
    "provider": registry.HQ_PROVIDER,
    "org": registry.HQ_ORG,
    "repo": registry.HQ_REPO,
    "prefix": registry.HQ_PREFIX,
    "kind": registry.HQ_KIND,
}


def _cfg_with_hq():
    return {"managed_repos": [dict(_HQ_ENTRY)]}


def _cfg_without_hq():
    return {"managed_repos": []}


class _Recorder:
    """Fake ``report.run`` that records every bd invocation and returns canned responses."""

    def __init__(self, new_id="hq-esc-1"):
        self.new_id = new_id
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        rest = cmd[3:]  # drop ["bd", "-C", "<dir>"]
        if rest[:1] == ["--actor"]:
            rest = rest[2:]
        if rest[:1] == ["--json"]:
            rest = rest[1:]
        verb = rest[0] if rest else ""
        if verb == "create":
            return Completed(0, json.dumps({"id": self.new_id}), "")
        return Completed(0, "", "")

    def all_tokens(self) -> list[str]:
        return [tok for cmd in self.calls for tok in cmd]

    def has_verb(self, *verb_tokens) -> bool:
        vt = list(verb_tokens)
        return any(any(cmd[i : i + len(vt)] == vt for i in range(len(cmd))) for cmd in self.calls)

    def set_state_values(self) -> list[str]:
        """All ``<dim>=<value>`` args ever passed to ``bd set-state``."""
        values = []
        for cmd in self.calls:
            for i, tok in enumerate(cmd):
                if tok == "set-state" and i + 2 < len(cmd):
                    values.append(cmd[i + 2])  # cmd[i+1]=bead_id, cmd[i+2]=dim=value
        return values


def _wire(monkeypatch, rec, tmp_path, *, hq_present=True):
    """Point escalate + report at a fake bd and a tmp HQ store."""
    # Both report creation and escalation metadata now meet at the shared bd subprocess seam.
    monkeypatch.setattr(report.bd, "_run", rec)
    # Intake validates only the NEW bead's labels; default them clean.
    monkeypatch.setattr(report.validate, "bead_violations", lambda *a, **kw: [])

    hq_dir = tmp_path / "hq"
    if hq_present:
        (hq_dir / ".beads").mkdir(parents=True)

    monkeypatch.setattr(report.registry, "hive_dir", lambda e: hq_dir)
    monkeypatch.setattr(report.registry, "resolve_hive", lambda cfg, hive: dict(_HQ_ENTRY))

    return hq_dir


# ---- state.py: escalation in STATE_DIMENSIONS ------------------------------


def test_escalation_is_valid_origin_value():
    """``origin:escalation`` must be in the closed STATE_DIMENSIONS vocabulary."""
    assert "escalation" in STATE_DIMENSIONS["origin"]


def test_origin_escalation_constant_matches_dimension():
    """The ``ORIGIN_ESCALATION`` constant must agree with STATE_DIMENSIONS."""
    assert ORIGIN_ESCALATION == "origin:escalation"
    dim, val = ORIGIN_ESCALATION.split(":", 1)
    assert val in STATE_DIMENSIONS[dim]


def test_bogus_origin_value_not_in_dimensions():
    """A bogus origin value must NOT be accepted (closed dimension)."""
    assert "bogus" not in STATE_DIMENSIONS["origin"]


def test_is_escalation_origin_predicate():
    assert state.is_escalation_origin(["origin:escalation"])
    assert not state.is_escalation_origin(["origin:report"])
    assert not state.is_escalation_origin([])


# ---- role_from_seat ---------------------------------------------------------


@pytest.mark.parametrize(
    "seat,expected_role",
    [
        ("dev/dev1", "developer"),
        ("disp/alpha", "dispatcher"),
        # control-plane split (superintendent → four seats)
        ("super/hq", "supervisor"),
        ("dir/ops", "director"),
        ("cust/keys", "custodian"),
        ("ctrl/gauge", "controller"),
        ("merge/owner", "merger"),
        ("review/bot", "reviewer"),
        # Assurance / roadmap seats
        ("warden/sec", "warden"),
        ("release/cut", "releaser"),
        ("ops/deploy", "operator"),
        ("unknown/x", "unknown/x"),  # unrecognised prefix → pass through
        ("contrib/up", "contrib/up"),  # contributor prefix intentionally unmapped → pass through
        ("", ""),  # empty → no role label
    ],
)
def test_role_from_seat(seat, expected_role):
    assert escalate.role_from_seat(seat) == expected_role


# ---- file_escalation: no HQ registered (bh-ufne consent-prompted auto-init) ----


def _wire_no_hq(monkeypatch, *, interactive, consent=None):
    """Drive the no-HQ path deterministically: TTY-ness + the typer.confirm answer."""
    monkeypatch.setattr(escalate, "_is_interactive", lambda: interactive)
    if consent is None:

        def _no_prompt(*a, **kw):
            pytest.fail("typer.confirm must not be called in a non-interactive context")

        monkeypatch.setattr(escalate.typer, "confirm", _no_prompt)
    else:
        monkeypatch.setattr(escalate.typer, "confirm", lambda *a, **kw: consent)


def _hive_here(monkeypatch, entry):
    """What `registry.current_hive` finds for the cwd."""
    monkeypatch.setattr(registry, "current_hive", lambda cfg: entry)


_WIDGET = {"provider": "github", "org": "acme", "repo": "widget", "prefix": "widget"}


def _printed_command(output: str) -> str:
    return output[output.index("bh report ") : output.index("\n  Carry on")]


@pytest.mark.parametrize(
    "message, expected",
    [
        ("""it's "quoted" $(touch made) `touch made` ; touch made #""", None),
        ("-rf is read as a flag\n$HOME !! \\", None),
        # control characters are shown, never sent: a pasted ESC can end a bracketed paste
        ("a\x1b[201~\rtouch made\x07\tb\u202ec", "a\\x1b[201~\\rtouch made\\x07\\tb\\u202ec"),
    ],
)
def test_the_printed_command_is_safe_to_paste(monkeypatch, capsys, tmp_path, message, expected):
    _wire_no_hq(monkeypatch, interactive=False)
    cfg = {"managed_repos": [dict(_WIDGET)]}
    _hive_here(monkeypatch, cfg["managed_repos"][0])
    expected = message if expected is None else expected

    escalate.file_escalation(message, tool="t\x1b", seat="dev/d1", cfg=cfg)

    err = capsys.readouterr().err
    assert not [c for c in err if c != "\n" and unicodedata.category(c) in ("Cc", "Cf")], repr(err)
    ran = subprocess.run(
        ["bash", "-c", "bh() { printf '%s\\0' \"$@\"; }\n" + _printed_command(err)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    argv = ran.stdout.split("\0")[:-1]
    assert argv[argv.index("-m") + 1] == f"{expected}\n\ntool: t\\x1b"
    assert argv[-2:] == ["widget", escalate.derive_title(expected)]
    assert list(tmp_path.iterdir()) == []  # nothing in the message ran


def _an_hq_folder(tmp_path, monkeypatch):
    """An HQ this host has on disk and has not registered."""
    (tmp_path / "hq").mkdir()
    (tmp_path / "hq" / "fleet.yaml").write_text("{}\n")
    monkeypatch.setenv("BH_HQ", str(tmp_path / "hq"))


@pytest.mark.parametrize("interactive", [False, True])
def test_without_an_hq_nothing_offers_or_suggests_one(monkeypatch, capsys, interactive):
    """One machine, never an HQ: nothing is filed, nothing asks, nothing fails (bh-2zogmu)."""
    _wire_no_hq(monkeypatch, interactive=interactive)  # no consent: a prompt fails the test
    cfg = {"managed_repos": [dict(_WIDGET)]}
    _hive_here(monkeypatch, cfg["managed_repos"][0])
    message = "bd gate is broken: it says 'no'\nsecond line"

    result = escalate.file_escalation(message, tool="bd gate", seat="dev/d1", cfg=cfg)

    assert result == (1, "", "")  # not filed, and no error line telling anyone to repair it
    err = capsys.readouterr().err
    assert "NOT filed" in err and "none is needed on one machine" in err
    assert "hq init" not in err and "hq clone" not in err
    assert message in err and "bd gate" in err and "developer" in err
    assert "the person or agent who gave you the work" in err
    assert err.rstrip().endswith("tell the person or agent who gave you the work.")
    command = shlex.split(_printed_command(err))
    assert command == [
        "bh", "report", "--type", "chore", "--as", "dev/d1",
        "-m", f"{message}\n\ntool: bd gate", "widget", "bd gate is broken: it says 'no'",
    ]  # fmt: skip


@pytest.mark.parametrize("entry", [None, dict(_WIDGET)])
def test_without_a_registered_hive_no_report_command_is_named(monkeypatch, capsys, entry):
    _wire_no_hq(monkeypatch, interactive=False)
    _hive_here(monkeypatch, entry)  # an unregistered repo cannot take a report

    assert escalate.file_escalation("x", cfg=_cfg_without_hq()) == (1, "", "")

    err = capsys.readouterr().err
    assert "bh report" not in err and "the person or agent who gave you the work" in err


@pytest.mark.parametrize("interactive", [False, True])
def test_a_configured_but_absent_hq_points_at_joining_it(monkeypatch, capsys, interactive):
    """With hq.remote set, a new local HQ is neither offered nor suggested (bh-73dtoo)."""
    _wire_no_hq(monkeypatch, interactive=interactive)  # no consent: a prompt fails the test
    cfg = {**_cfg_without_hq(), "hq": {"remote": "acme/our-hq"}}

    code, error, new_id = escalate.file_escalation("test problem", cfg=cfg)

    assert (code, new_id) == (1, "")
    for text in (error, capsys.readouterr().err):
        assert "hq clone" in text and "docs/JOIN-HQ.md" in text and "hq init" not in text


def test_no_hq_consent_inits_hq_and_files_there(tmp_path, monkeypatch):
    """Interactive consent path: the ``hq init`` core runs (direct call, no subprocess) and
    the escalation then files into the fresh HQ normally."""
    from beadhive import hq as hq_mod

    rec = _Recorder(new_id="hq-esc-9")
    _an_hq_folder(tmp_path, monkeypatch)
    _wire(monkeypatch, rec, tmp_path, hq_present=True)
    _wire_no_hq(monkeypatch, interactive=True, consent=True)
    inited: list[bool] = []
    monkeypatch.setattr(hq_mod, "init_store", lambda: inited.append(True) or [])
    # init_store registers the HQ; the post-init config reload must see it.
    monkeypatch.setattr(escalate.config, "load", lambda *a, **kw: _cfg_with_hq())

    code, error, new_id = escalate.file_escalation("bd create is broken", cfg=_cfg_without_hq())

    assert inited == [True]
    assert (code, error, new_id) == (0, "", "hq-esc-9")
    # The bead landed in HQ (one create) — never in the local rig.
    assert len([cmd for cmd in rec.calls if "create" in cmd]) == 1
    assert "intake=untriaged" in rec.set_state_values()


def test_no_hq_decline_prints_content_with_warning_and_fails(tmp_path, monkeypatch, capsys):
    """Decline path: the FULL escalation content (title, tool, actor/role) is printed with a
    WARNING that it was NOT filed anywhere, and the call exits nonzero."""
    from beadhive import hq as hq_mod

    _an_hq_folder(tmp_path, monkeypatch)
    _wire_no_hq(monkeypatch, interactive=True, consent=False)
    monkeypatch.setattr(
        hq_mod, "init_store", lambda: pytest.fail("declined — init_store must not run")
    )

    code, error, new_id = escalate.file_escalation(
        "bd gate is broken", tool="bd gate", seat="dev/d1", cfg=_cfg_without_hq()
    )

    assert code != 0
    assert new_id == ""
    assert "NOT filed" in error
    err = capsys.readouterr().err
    assert "WARNING" in err and "NOT filed" in err
    assert "bd gate is broken" in err  # title
    assert "bd gate" in err  # tool
    assert "dev/d1" in err  # actor
    assert "developer" in err  # derived role
    assert "hq init" in err  # recovery pointer


def test_no_hq_non_interactive_behaves_like_decline(tmp_path, monkeypatch, capsys):
    """Non-interactive context: no prompt is ever raised; content + WARNING + nonzero exit."""
    _an_hq_folder(tmp_path, monkeypatch)
    _wire_no_hq(monkeypatch, interactive=False)

    code, error, new_id = escalate.file_escalation("silent loss test", cfg=_cfg_without_hq())

    assert code != 0
    assert new_id == ""
    err = capsys.readouterr().err
    assert "WARNING" in err and "NOT filed" in err
    assert "silent loss test" in err


def test_with_hq_no_prompt_and_files_normally(tmp_path, monkeypatch):
    """The existing with-HQ path is unchanged: no confirm prompt, bead files as before."""
    rec = _Recorder(new_id="hq-esc-77")
    _wire(monkeypatch, rec, tmp_path, hq_present=True)
    monkeypatch.setattr(
        escalate.typer,
        "confirm",
        lambda *a, **kw: pytest.fail("HQ present — no prompt expected"),
    )

    code, error, new_id = escalate.file_escalation("normal path", cfg=_cfg_with_hq())

    assert (code, error, new_id) == (0, "", "hq-esc-77")


# ---- file_escalation: self-check (exactly one origin:escalation / intake:untriaged bead) ---


def test_escalate_lands_exactly_one_origin_escalation_bead(tmp_path, monkeypatch):
    """Self-check: a single escalate call with no hive creates EXACTLY ONE bead stamped
    ``origin:escalation`` + ``intake:untriaged`` in HQ."""
    rec = _Recorder(new_id="hq-esc-42")
    _wire(monkeypatch, rec, tmp_path, hq_present=True)

    code, error, new_id = escalate.file_escalation("bd create is broken", cfg=_cfg_with_hq())

    assert (code, error, new_id) == (0, "", "hq-esc-42")

    # Exactly one create call.
    create_calls = [cmd for cmd in rec.calls if "create" in cmd]
    assert len(create_calls) == 1

    # origin=escalation must be stamped (not origin=report).
    sv = rec.set_state_values()
    assert "origin=escalation" in sv
    assert "origin=report" not in sv

    # intake=untriaged must be stamped.
    assert "intake=untriaged" in sv


def test_escalate_stamps_tool_label(tmp_path, monkeypatch):
    """``--tool <name>`` is recorded as a ``tool=<name>`` set-state on the bead."""
    rec = _Recorder()
    _wire(monkeypatch, rec, tmp_path, hq_present=True)

    code, error, _ = escalate.file_escalation("ws bd broke", tool="ws bd", cfg=_cfg_with_hq())

    assert code == 0
    assert "tool=ws bd" in rec.set_state_values()


def test_escalate_stamps_role_from_seat(tmp_path, monkeypatch):
    """Seat prefix ``dev/`` is translated to ``role=developer`` and stamped."""
    rec = _Recorder()
    _wire(monkeypatch, rec, tmp_path, hq_present=True)

    code, error, _ = escalate.file_escalation(
        "tool failure", seat="dev/dev-escalate", cfg=_cfg_with_hq()
    )

    assert code == 0
    assert "role=developer" in rec.set_state_values()


def test_escalate_stamps_dispatcher_role(tmp_path, monkeypatch):
    """Seat prefix ``disp/`` maps to ``role=dispatcher``."""
    rec = _Recorder()
    _wire(monkeypatch, rec, tmp_path, hq_present=True)

    code, error, _ = escalate.file_escalation(
        "disp tool issue", seat="disp/lead", cfg=_cfg_with_hq()
    )

    assert code == 0
    assert "role=dispatcher" in rec.set_state_values()


def test_escalate_no_source_system_overload(tmp_path, monkeypatch):
    """The retired ``source_system=report`` overload must NOT appear — born-native only."""
    rec = _Recorder()
    _wire(monkeypatch, rec, tmp_path, hq_present=True)

    escalate.file_escalation("any problem", cfg=_cfg_with_hq())

    # Check only positional/flag tokens (not directory path arguments which may contain
    # arbitrary substrings like "source_system" from the pytest tmp dir name).
    flag_tokens = [
        tok
        for cmd in rec.calls
        for tok in cmd
        if not tok.startswith("/") and not tok.startswith("~")
    ]
    assert "source_system" not in " ".join(flag_tokens)
    assert not rec.has_verb("import")


def test_escalate_files_as_chore(tmp_path, monkeypatch):
    """Escalations are always filed as ``chore`` (control-plane signal, not bug/feature)."""
    rec = _Recorder()
    _wire(monkeypatch, rec, tmp_path, hq_present=True)

    escalate.file_escalation("some problem", cfg=_cfg_with_hq())

    # Find the --type / -t argument in the create call.
    for cmd in rec.calls:
        if "create" in cmd:
            for i, tok in enumerate(cmd):
                if tok in ("-t", "--type") and i + 1 < len(cmd):
                    assert cmd[i + 1] == "chore"
                    return
    pytest.fail("no --type argument found in create call")


def test_escalate_targets_hq_triplet(tmp_path, monkeypatch):
    """The bead is stamped with the synthetic HQ triplet (local/factory/hq)."""
    rec = _Recorder()
    _wire(monkeypatch, rec, tmp_path, hq_present=True)

    escalate.file_escalation("problem", cfg=_cfg_with_hq())

    all_tokens = " ".join(rec.all_tokens())
    assert "provider:local" in all_tokens
    assert "org:factory" in all_tokens
    assert "repo:hq" in all_tokens


# ---- report.file_report: origin parameter backward compat -------------------


def test_file_report_origin_defaults_to_report(tmp_path, monkeypatch):
    """Existing ``file_report`` callers without the ``origin`` kwarg still get origin=report."""
    rec = _Recorder(new_id="wid-legacy")
    monkeypatch.setattr(report.bd, "_run", rec)
    monkeypatch.setattr(report.validate, "bead_violations", lambda *a, **kw: [])
    hive_dir = tmp_path / "hive"
    (hive_dir / ".beads").mkdir(parents=True)
    monkeypatch.setattr(report.registry, "hive_dir", lambda e: hive_dir)
    monkeypatch.setattr(
        report.registry,
        "resolve_hive",
        lambda cfg, hive: {"provider": "github", "org": "acme", "repo": "wid", "prefix": "wid"},
    )

    code, _error, new_id = report.file_report(
        "wid", "old call site", "bug", "crew/old", cfg={"managed_repos": []}
    )

    sv = []
    for cmd in rec.calls:
        for i, tok in enumerate(cmd):
            if tok == "set-state" and i + 2 < len(cmd):
                sv.append(cmd[i + 2])

    assert "origin=report" in sv
    assert "origin=escalation" not in sv


# ---- long messages: short title, full description, intact bd error (bh-3egoy) -------------

BD_TITLE_LIMIT = 500


def _create_args(rec):
    (cmd,) = [c for c in rec.calls if "create" in c]
    title = cmd[cmd.index("create") + 1]
    desc = cmd[cmd.index("-d") + 1] if "-d" in cmd else ""
    return title, desc


_MULTI = (
    'First line says "quoted" things and it\'s fine.\n\n'
    "Second paragraph: repro `bh x` with $HOME and 'single' quotes.\n"
    'Third line with "double" quotes.\n' + "tail " * 150
)


@pytest.mark.parametrize(
    "message",
    ["a" * 200, "b" * 500, "c" * 2000, "word " * 400, _MULTI],
    ids=["200", "500", "2000", "2000-words", "multi-paragraph"],
)
def test_escalate_long_message_short_title_full_description(tmp_path, monkeypatch, message):
    rec = _Recorder(new_id="hq-esc-9")
    _wire(monkeypatch, rec, tmp_path)

    code, error, new_id = escalate.file_escalation(message, cfg=_cfg_with_hq())

    assert (code, error, new_id) == (0, "", "hq-esc-9")
    title, desc = _create_args(rec)
    assert 0 < len(title) <= escalate.TITLE_MAX <= BD_TITLE_LIMIT
    assert "\n" not in title
    assert desc == message


def test_derive_title_prefers_first_line_and_sentence():
    assert escalate.derive_title(_MULTI) == 'First line says "quoted" things and it\'s fine.'
    long_sentence = "Something broke badly in the gate. " + "x" * 300
    assert escalate.derive_title(long_sentence) == "Something broke badly in the gate."
    assert escalate.derive_title("\n\n  hello  \nworld") == "hello"


def test_escalate_short_message_has_no_redundant_description(tmp_path, monkeypatch):
    rec = _Recorder()
    _wire(monkeypatch, rec, tmp_path)
    escalate.file_escalation("bd create is broken", cfg=_cfg_with_hq())
    assert _create_args(rec) == ("bd create is broken", "")


def test_escalate_surfaces_bd_error_intact(tmp_path, monkeypatch):
    payload = json.dumps(
        {"error": "validation failed: title must be 500 characters or less (got 600)"}, indent=2
    )

    def failing(cmd, **kwargs):
        return Completed(1, payload, "") if "create" in cmd else Completed(0, "", "")

    _wire(monkeypatch, failing, tmp_path)
    code, error, new_id = escalate.file_escalation("x" * 600, cfg=_cfg_with_hq())

    assert code != 0 and new_id == ""
    assert "title must be 500 characters or less (got 600)" in error
    assert error.strip() != "bd create failed: {"
