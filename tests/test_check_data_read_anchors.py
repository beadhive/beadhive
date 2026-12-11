"""The data-read guard's static backstop (bh-063kta): unmarked root anchors fail the check."""

from __future__ import annotations

from pathlib import Path

from scripts import check_data_read_anchors as backstop

PENDING = '[pending]\nbead = "bh-x"\nreason = "r"\nmodules = [{modules}]\n'


def _tree(root: Path, files: dict[str, str], allowlist: str = "") -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / backstop.ALLOWLIST).write_text(allowlist, encoding="utf-8")
    return root


ANCHOR = "from pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\n"


def test_a_root_anchored_unmarked_module_fails_with_the_anchor_line(tmp_path: Path) -> None:
    _tree(tmp_path, {"tests/test_x.py": ANCHOR + "def test_a():\n    (ROOT / 'docs').exists()\n"})
    errors = backstop.check(tmp_path)
    assert len(errors) == 1
    assert errors[0].startswith(
        "tests/test_x.py:2: anchors on the repository root (__file__ chain)"
    )
    assert "without a reads_repo marker" in errors[0]


def test_any_reads_repo_declaration_in_the_module_satisfies_it(tmp_path: Path) -> None:
    for i, declaration in enumerate(
        (
            "import pytest\npytestmark = pytest.mark.reads_repo(paths=['docs/**'])\n",
            "import pytest\n@pytest.mark.reads_repo(paths=['docs/**'])\ndef test_b():\n    pass\n",
            "import pytest\nfrom harness.data_read_guard import reads_repo_fixture\n"
            "@pytest.fixture\n@reads_repo_fixture(paths=['docs/**'])\ndef docs():\n    pass\n",
        )
    ):
        root = _tree(tmp_path / str(i), {"tests/test_x.py": ANCHOR + declaration})
        assert backstop.check(root) == [], declaration


def test_fixture_anchors_and_in_tests_anchors_do_not_fire(tmp_path: Path) -> None:
    files = {
        "tests/test_parent.py": "from pathlib import Path\n"
        "FIX = Path(__file__).parent / 'fixtures' / 'a.json'\n",
        "tests/unit/test_deep.py": "from pathlib import Path\n"
        "HERE = Path(__file__).resolve().parents[1]\n",  # tests/, not the root
        "tests/test_root_fixtures.py": "from pathlib import Path\n"
        "FIX = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'x'\n",
        "tests/test_named_fixtures.py": ANCHOR
        + "FIXTURES = ROOT / 'tests' / 'fixtures'\nDATA = FIXTURES / 'a.json'\n",
        "tests/fixtures/test_data_module.py": ANCHOR + "(ROOT / 'docs').exists()\n",
    }
    assert backstop.check(_tree(tmp_path, files)) == []


def test_other_root_anchor_forms_fire(tmp_path: Path) -> None:
    files = {
        "tests/test_parent_chain.py": "from pathlib import Path\n"
        "R = Path(__file__).parent.parent\n",
        "tests/test_dirname.py": "import os\nR = os.path.dirname(os.path.dirname("
        "os.path.abspath(__file__)))\n",
        "tests/unit/modules/test_deep.py": "from pathlib import Path\n"
        "R = Path(__file__).resolve().parents[3] / 'src'\n",
        "tests/test_rootpath.py": "def test_a(pytestconfig):\n"
        "    (pytestconfig.rootpath / 'docs').exists()\n",
        "tests/harness/roots.py": "from pathlib import Path\n"
        "ROOT = Path(__file__).resolve().parents[2]\n",
        "tests/test_imported.py": "from harness.roots import ROOT\n"
        "def test_a():\n    (ROOT / 'x').exists()\n",
        "tests/test_mixed_uses.py": ANCHOR + "A = ROOT / 'tests' / 'fixtures'\nB = ROOT / 'src'\n",
    }
    errors = backstop.check(_tree(tmp_path, files))
    flagged = sorted(e.split(":", 2)[0] + ":" + e.split(":", 2)[1] for e in errors)
    assert flagged == [
        "tests/test_dirname.py:2",
        "tests/test_imported.py:1",
        "tests/test_mixed_uses.py:2",
        "tests/test_parent_chain.py:2",
        "tests/test_rootpath.py:2",
        "tests/unit/modules/test_deep.py:2",
    ]
    assert any("imported tests/harness/roots.py:ROOT" in e for e in errors)


def test_allowlisted_modules_pass_and_stale_entries_fail(tmp_path: Path) -> None:
    files = {"tests/test_x.py": ANCHOR, "tests/test_y.py": ANCHOR}
    allow = '[[allow]]\npath = "tests/test_y.py"\nreason = "loads code only"\n'
    root = _tree(tmp_path, files, allow + PENDING.format(modules='"tests/test_x.py"'))
    assert backstop.check(root) == []

    (root / "tests" / "test_x.py").write_text("x = 1\n")
    errors = backstop.check(root)
    assert errors == [
        f"{backstop.ALLOWLIST.as_posix()}: stale entry tests/test_x.py (no undeclared root "
        "anchor any more); delete it"
    ]

    root2 = _tree(tmp_path / "noreason", files, '[[allow]]\npath = "tests/test_y.py"\n')
    assert any("needs path + reason" in e for e in backstop.check(root2))
