"""The validation-admission port's root wiring (bh-62a5yj).

* Architecture: no module but the seam ``beadhive.validation_admission_port`` imports the flock
  adapter module ``beadhive.validation_admission``, so every host_slot/identity_lock call site
  goes through the typed port and a later adapter is swapped in one place.
* The default adapter is today's flock host slots, sized by ``BH_VALIDATION_SLOTS`` over
  ``work.validation_slots``; its lock-file behaviour is ``tests/test_validation_admission.py``'s.
* The call sites (``bh work check``, the clean-checkout gate, the broker's slots engine) take
  their admission from whatever adapter the seam answers, including the in-memory fake.
"""

from __future__ import annotations

import ast
import contextlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from beadhive import (
    hq_authority_expiry,
    validation_admission,
    validation_admission_port,
    work_submission,
    worktree_verify,
)
from beadhive.modules.work.application.validation_admission_fake import InMemoryAdmission
from beadhive.modules.work.contracts.validation_admission import Permit, ValidationAdmission
from beadhive.validation_broker_slots import SlotsEngine

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = "beadhive.validation_admission"
SEAM = "src/beadhive/validation_admission_port.py"


def _module_name(path: Path, source_root: Path) -> tuple[str, bool]:
    parts = path.relative_to(source_root).with_suffix("").parts
    is_package = parts[-1] == "__init__"
    return ".".join(parts[:-1] if is_package else parts), is_package


def _imported(tree: ast.AST, module: str, is_package: bool) -> set[str]:
    """Every module name an import statement in ``tree`` can bind, relative imports resolved."""
    package = module.split(".") if is_package else module.split(".")[:-1]
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            stem = ".".join([*base, *(node.module.split(".") if node.module else [])])
            names.add(stem)
            names.update(f"{stem}.{alias.name}" for alias in node.names)
    return names


def _importers_of(target: str) -> set[str]:
    roots = [ROOT / "src", *sorted((ROOT / "packages").glob("*/src"))]
    importers = set()
    for source_root in roots:
        for path in sorted(source_root.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if target.rsplit(".", 1)[-1] not in text:
                continue  # cannot name the target in any import form; skip the parse
            module, is_package = _module_name(path, source_root)
            names = _imported(ast.parse(text), module, is_package)
            if any(name == target or name.startswith(f"{target}.") for name in names):
                importers.add(path.relative_to(ROOT).as_posix())
    return importers


@pytest.mark.reads_repo(paths=["src/beadhive/**", "packages/**"])
def test_only_the_seam_imports_the_flock_adapter():
    assert _importers_of(ADAPTER) == {SEAM}, (
        "reach host admission through beadhive.validation_admission_port.admission(), "
        "never by importing beadhive.validation_admission"
    )


def test_the_import_scan_resolves_every_import_form():
    forms = {
        "from . import validation_admission": "beadhive.work",
        "from .validation_admission import host_slot": "beadhive.work",
        "from .. import validation_admission": "beadhive.bootstrap.x",
        "from beadhive import validation_admission": "beadhive.work",
        "import beadhive.validation_admission": "beadhive.work",
    }
    for source, module in forms.items():
        names = _imported(ast.parse(source), module, is_package=False)
        assert ADAPTER in names or f"{ADAPTER}.host_slot" in names, source
    near_miss = _imported(ast.parse("from . import validation_admission_port"), "beadhive.w", False)
    assert ADAPTER not in near_miss


def test_the_default_adapter_is_the_flock_host_slots():
    assert isinstance(validation_admission_port.admission(), validation_admission.FlockHostSlots)
    assert isinstance(validation_admission.FlockHostSlots(), ValidationAdmission)
    assert isinstance(InMemoryAdmission(), ValidationAdmission)
    assert validation_admission.Permit is validation_admission_port.Permit is Permit


def test_use_admission_swaps_the_adapter_and_restores_it():
    default = validation_admission_port.admission()
    outer, inner = InMemoryAdmission(1), InMemoryAdmission(2)
    with validation_admission_port.use_admission(outer):
        assert validation_admission_port.admission() is outer
        with validation_admission_port.use_admission(inner):
            assert validation_admission_port.admission() is inner
        assert validation_admission_port.admission() is outer
    assert validation_admission_port.admission() is default


def test_default_capacity_is_bh_validation_slots_over_work_validation_slots(monkeypatch):
    port = validation_admission_port.admission()
    cfg = {"work": {"validation_slots": 3}}
    monkeypatch.delenv("BH_VALIDATION_SLOTS", raising=False)
    assert port.configured_slots({}) == 1
    assert port.configured_slots(cfg, {"work": {"validation_slots": 9}}) == 3
    monkeypatch.setenv("BH_VALIDATION_SLOTS", "5")
    assert port.configured_slots(cfg) == 5
    monkeypatch.setenv("BH_VALIDATION_SLOTS", "0")
    assert port.configured_slots(cfg) == 0


def test_flock_adapter_delegates_to_todays_functions_with_its_root(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(
        validation_admission,
        "host_slot",
        lambda *a, **k: calls.append(("host", a, k)) or contextlib.nullcontext(Permit(0, 0.0)),
    )
    monkeypatch.setattr(
        validation_admission,
        "identity_lock",
        lambda *a, **k: calls.append(("identity", a, k)) or contextlib.nullcontext(),
    )
    entry = {"prefix": "bh"}

    default = validation_admission.FlockHostSlots()
    with default.host_slot({}, entry, phase="check"), default.identity_lock("/h", "t", "c"):
        pass
    rooted = validation_admission_port.host_slots_at(tmp_path)
    with rooted.host_slot({}, entry, phase="merge"), rooted.identity_lock("/h", "t", "c"):
        pass

    assert calls == [
        ("host", ({}, entry), {"phase": "check"}),
        ("identity", ("/h", "t", "c"), {}),
        ("host", ({}, entry), {"phase": "merge", "root": tmp_path}),
        ("identity", ("/h", "t", "c"), {"root": tmp_path / "identities"}),
    ]


def test_work_check_holds_the_ports_permit_across_its_lifecycle(monkeypatch):
    fake = InMemoryAdmission(1)
    seen = []
    monkeypatch.setattr(hq_authority_expiry, "warn_if_expiring", lambda *a, **k: None)
    monkeypatch.setattr(work_submission.validation_bypass, "enabled", lambda *_: False)
    monkeypatch.setattr(
        work_submission,
        "_impl_check_unadmitted",
        lambda api, bead, hive, *, permit: (
            seen.append((bead, permit, (permit.slot, permit.queue_seconds), fake.held)) or 0
        ),
    )
    api = SimpleNamespace(
        config=SimpleNamespace(load=lambda: {}),
        worktree=SimpleNamespace(locate=lambda *_: ({"prefix": "bh"}, None, None, None)),
    )

    with validation_admission_port.use_admission(fake):
        assert work_submission.impl_check(api, "bh-1", None) == 0

    ((bead, permit, read, held),) = seen
    # A lifecycle lease that reads as the permit it holds (bh-3rag90.4: it can be given back).
    assert (bead, read, held) == ("bh-1", (0, 0.0), 1)
    assert isinstance(permit, validation_admission_port.HostPermit)
    assert permit.permit is None and not permit.holding  # released with the lifecycle
    assert fake.events == [("host-enter", ("check", 0)), ("host-exit", ("check", 0))]


def _clean_checkout_seams(monkeypatch, tmp_path, runs):
    monkeypatch.setattr(worktree_verify, "_branch_sha", lambda *_: "a" * 40)
    monkeypatch.setattr(worktree_verify.registry, "hive_dir", lambda *_: tmp_path)
    monkeypatch.setattr(worktree_verify.validation_ledger, "tree_of", lambda *_: "tree")
    monkeypatch.setattr(worktree_verify.validation_bypass, "maybe_record", lambda *a, **k: None)
    monkeypatch.setattr(
        worktree_verify,
        "_impl_clean_checkout_unadmitted",
        lambda *a, **k: runs.append(k["permit"]) or 0,
    )


def test_clean_checkout_takes_a_host_permit_from_the_port(monkeypatch, tmp_path):
    fake, runs = InMemoryAdmission(1), []
    _clean_checkout_seams(monkeypatch, tmp_path, runs)

    with validation_admission_port.use_admission(fake):
        rc = worktree_verify.impl_clean_checkout({}, "b", "true", cfg={}, phase="merge")

    assert rc == 0 and runs == [Permit(0, 0.0)]
    assert fake.events == [("host-enter", ("merge", 0)), ("host-exit", ("merge", 0))]


def test_clean_checkout_under_a_parent_permit_takes_identity_only(monkeypatch, tmp_path):
    """The nested-hold rule (bh-cesc7) through the port: no second host permit."""
    fake, runs = InMemoryAdmission(1), []
    _clean_checkout_seams(monkeypatch, tmp_path, runs)
    parent = Permit(slot=0, queue_seconds=0.25)

    with validation_admission_port.use_admission(fake):
        with fake.host_slot({}, phase="check"):
            rc = worktree_verify.impl_clean_checkout({}, "b", "true", cfg={}, permit=parent)

    key = (str(tmp_path), "tree", worktree_verify.validation_ledger.cmd_hash("true"))
    assert rc == 0 and runs == [parent]
    assert fake.events == [
        ("host-enter", ("check", 0)),
        ("identity-enter", key),
        ("identity-exit", key),
        ("host-exit", ("check", 0)),
    ]


def test_slots_engine_capacity_comes_from_the_port():
    with validation_admission_port.use_admission(InMemoryAdmission(3)):
        assert SlotsEngine({"work": {"validation_slots": 1}}).status().budget.cpu == 3.0
