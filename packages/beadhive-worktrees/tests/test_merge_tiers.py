"""Pure fragments of the integration-boundary merge tiers (bh-qdezo.8).

New package-local coverage: these pure functions were previously exercised only indirectly,
through ``tests/test_worktree.py``'s real-git ``try_merge_rebase`` integration tests — there
was no prior root unit test isolating just the parsing/eligibility/rendering/zero-delta logic,
so nothing here replaces a deleted root test (see bh-qdezo.8's NOTES for the accounting).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from beadhive_worktrees import (
    ALL_STAGES,
    REGENERATED_TRAILER,
    RETIRED_TRAILER,
    RefreshTrailers,
    all_union_eligible,
    audit_refresh_tree,
    classify_unmerged,
    has_conflict_markers,
    is_zero_delta_rebase,
    parse_conflict_paths,
    parse_refresh_trailers,
    parse_unmerged_stages,
    paths_outside_globs,
    refresh_message,
    regenerate_environment,
    substitute_resolver_argv,
    union_attributes_text,
)

# ---- parse_conflict_paths ----------------------------------------------------


def test_parse_conflict_paths_splits_nonblank_lines() -> None:
    assert parse_conflict_paths("a.txt\nb/c.txt\n") == ["a.txt", "b/c.txt"]


def test_parse_conflict_paths_drops_blank_lines() -> None:
    assert parse_conflict_paths("a.txt\n\n   \nb.txt\n") == ["a.txt", "b.txt"]


def test_parse_conflict_paths_empty_or_none_yields_empty_list() -> None:
    assert parse_conflict_paths("") == []
    assert parse_conflict_paths(None) == []  # type: ignore[arg-type]


# ---- all_union_eligible ------------------------------------------------------


def test_all_union_eligible_true_when_every_path_matches_a_glob() -> None:
    assert all_union_eligible(["notes.txt", "CHANGELOG.md"], ["*.txt", "*.md"]) is True


def test_all_union_eligible_false_when_any_path_is_unwhitelisted() -> None:
    assert all_union_eligible(["notes.txt", "src/app.py"], ["*.txt"]) is False


def test_all_union_eligible_false_on_empty_paths() -> None:
    """Nothing for the union driver to resolve — never eligible even with a wide-open glob."""
    assert all_union_eligible([], ["*"]) is False


def test_all_union_eligible_false_when_globs_are_empty() -> None:
    assert all_union_eligible(["notes.txt"], []) is False


# ---- union_attributes_text -------------------------------------------------


def test_union_attributes_text_one_line_per_glob_with_trailing_newline() -> None:
    assert union_attributes_text(["*.txt", "CHANGELOG*"]) == (
        "*.txt merge=union\nCHANGELOG* merge=union\n"
    )


def test_union_attributes_text_empty_globs_is_just_a_newline() -> None:
    assert union_attributes_text([]) == "\n"


# ---- is_zero_delta_rebase -----------------------------------------------------


def test_is_zero_delta_rebase_true_when_no_commits_remain() -> None:
    assert is_zero_delta_rebase([]) is True


def test_is_zero_delta_rebase_false_when_commits_remain() -> None:
    assert is_zero_delta_rebase(["deadbeef"]) is False


# ---- regenerate tier (generated-artifacts ADR, Amendment 1) -----------------------------------


@dataclass
class _Spec:
    name: str
    kind: str = "generator"
    paths: list[str] = field(default_factory=lambda: ["gen/*"])


RETIRED = frozenset({"docs/design/module-inventory-v1.json"})


def test_parse_unmerged_stages_groups_the_nul_records_by_path() -> None:
    listing = (
        "100644 aaa 1\tgen/out.txt\x00100644 bbb 2\tgen/out.txt\x00100644 ccc 3\tgen/out.txt\x00"
        "100644 ddd 1\tgone.json\x00100644 eee 2\tgone.json\x00garbage\x00"
    )
    assert parse_unmerged_stages(listing) == {
        "gen/out.txt": frozenset({1, 2, 3}),
        "gone.json": frozenset({1, 2}),
    }
    assert parse_unmerged_stages("") == {}


def test_classify_sorts_every_path_into_one_bucket() -> None:
    entries = [
        _Spec("gen"),
        _Spec("merge", "resolver", ["ledger/*"]),
        _Spec("dup", paths=["gen/x*"]),
    ]
    found = classify_unmerged(
        {
            "gen/out.txt": frozenset({1, 2, 3}),
            "gen/x.txt": frozenset({1, 2, 3}),
            "ledger/a.json": frozenset({2, 3}),
            "f.txt": frozenset({1, 2, 3}),
            "docs/design/module-inventory-v1.json": frozenset({1, 2}),
        },
        entries,
        RETIRED,
    )
    assert found.retired == ("docs/design/module-inventory-v1.json",)
    assert found.eligible == (("gen/out.txt", "gen"),)
    reasons = dict(found.ineligible)
    assert "hand-written" in reasons["f.txt"]
    assert "more than one regenerate entry" in reasons["gen/x.txt"]
    assert "lacks an index stage" in reasons["ledger/a.json"]


def test_a_retired_path_in_any_other_shape_is_classified_like_any_path() -> None:
    path = "docs/design/module-inventory-v1.json"
    for shape in ({1, 3}, {1, 2, 3}, {2, 3}):
        found = classify_unmerged({path: frozenset(shape)}, [], RETIRED)
        assert not found.retired and not found.eligible
        assert found.ineligible[0][1].startswith("a retired path, not an upstream delete, and ")
    covered = classify_unmerged(
        {path: ALL_STAGES}, [_Spec("old", paths=["docs/design/*"])], RETIRED
    )
    assert covered.eligible == ((path, "old"),)


def test_conflict_markers_are_the_seven_character_lines() -> None:
    assert has_conflict_markers(b"a\n<<<<<<< HEAD\nb\n=======\nc\n>>>>>>> main\n")
    assert has_conflict_markers(b">>>>>>> theirs\n")
    assert has_conflict_markers(b"<<<<<<<\nx\n=======\n")  # a lone ======= inside a block
    assert not has_conflict_markers(b"=======\nheading underline\n")
    assert not has_conflict_markers(b"<<<<<<<<< eight is not a marker\nplain\n")
    assert not has_conflict_markers(b"")


def test_paths_outside_globs_allows_conflicted_paths_and_the_ran_globs_only() -> None:
    changed = {"gen/out.txt", "f.txt", "stray.txt", "gone.json"}
    assert paths_outside_globs(changed, {"gone.json"}, ["gen/*"]) == ["f.txt", "stray.txt"]
    assert paths_outside_globs({"gen/out.txt"}, set(), ["gen/*"]) == []


def test_environment_scrubs_sets_and_points_pythonpath_at_the_seat() -> None:
    base = {
        "PATH": "/bin",
        "PYTHONPATH": "/elsewhere",
        "PYTHONHOME": "/py",
        "VIRTUAL_ENV": "/venv",
        "UV_PROJECT_ENVIRONMENT": "/uv",
        "GIT_DIR": "/g",
        "GIT_WORK_TREE": "/w",
        "GIT_INDEX_FILE": "/i",
        "BH_X": "kept",
    }
    env = regenerate_environment(base, "/seat/", ["src", "packages/p/src/"], pathsep=":")
    assert env == {
        "PATH": "/bin",
        "BH_X": "kept",
        "NO_COLOR": "1",
        "OTEL_SDK_DISABLED": "true",
        "UV_FROZEN": "1",
        "PYTHONPATH": "/seat/src:/seat/packages/p/src",
    }
    assert "PYTHONPATH" not in regenerate_environment(base, "/seat", [])


def test_resolver_placeholders_are_substituted_in_every_argument() -> None:
    argv = ["tool", "--merge", "{base}", "{ours}", "{theirs}", "--name={path}"]
    assert substitute_resolver_argv(argv, base="B", ours="O", theirs="T", path="p.json") == [
        "tool",
        "--merge",
        "B",
        "O",
        "T",
        "--name=p.json",
    ]


def test_refresh_message_sorts_trailers_and_is_bare_without_content() -> None:
    subject = "chore(merge): refresh wt/bead/epic/e from main"
    assert refresh_message(subject, [], []) == subject + "\n"
    message = refresh_message(subject, [("gen", "gen/z.txt"), ("gen", "gen/a.txt")], ["b", "a"])
    assert message == (
        f"{subject}\n\n"
        f"{REGENERATED_TRAILER}: gen gen/a.txt\n{REGENERATED_TRAILER}: gen gen/z.txt\n"
        f"{RETIRED_TRAILER}: a\n{RETIRED_TRAILER}: b\n"
    )


def test_trailers_round_trip_and_malformed_values_are_reported() -> None:
    parsed = parse_refresh_trailers(
        "Bh-Regenerated: gen gen/out.txt\nBh-Retired: gone.json\nSigned-off-by: x\n"
        "Bh-Regenerated: nopath\nBh-Regenerated: Bad_Name p\nBh-Retired:\nbh-retired: lower\n"
    )
    assert parsed.regenerated == (("gen", "gen/out.txt"),)
    assert parsed.retired == ("gone.json",)
    assert parsed.malformed == (
        "Bh-Regenerated: nopath",
        "Bh-Regenerated: Bad_Name p",
        "Bh-Retired:",
    )
    assert parsed.named == {"gen/out.txt", "gone.json"}


def _audit(trailers: RefreshTrailers, **kw) -> list[str]:
    defaults = {
        "differing": (),
        "conflicted": (),
        "entry_globs": {"gen": ["gen/*"]},
        "retired_paths": RETIRED,
        "present": frozenset(),
    }
    return audit_refresh_tree("abc1234", trailers, **(defaults | kw))


def test_audit_accepts_a_bubble_equal_to_the_remerge_and_named_differences() -> None:
    assert _audit(RefreshTrailers()) == []
    trailers = RefreshTrailers((("gen", "gen/out.txt"),), ("docs/design/module-inventory-v1.json",))
    assert (
        _audit(
            trailers,
            differing=("gen/out.txt", "docs/design/module-inventory-v1.json"),
            conflicted=("gen/out.txt", "docs/design/module-inventory-v1.json"),
        )
        == []
    )


def test_audit_refuses_unnamed_edits_and_unnamed_conflicts() -> None:
    errors = _audit(RefreshTrailers(), differing=("f.txt",), conflicted=("g.txt",))
    assert errors == [
        "unsafe container refresh abc1234 differs from the clean re-merge at f.txt, which no "
        "trailer names (a hand edit or hand resolution)",
        "unsafe container refresh abc1234 keeps the clean re-merge's conflict at g.txt, which "
        "no trailer names",
    ]


def test_audit_refuses_trailers_the_config_and_tree_do_not_back() -> None:
    trailers = RefreshTrailers(
        (("gen", "f.txt"), ("gone", "gen/out.txt")),
        ("not-retired.json", "docs/design/module-inventory-v1.json"),
        ("Bh-Retired:",),
    )
    errors = _audit(trailers, present=frozenset({"docs/design/module-inventory-v1.json"}))
    assert any("malformed trailer" in e for e in errors)
    assert any("regenerated f.txt, which is outside entry 'gen'" in e for e in errors)
    assert any("names regenerate entry 'gone'" in e for e in errors)
    assert any("retires not-retired.json, which is not a retired" in e for e in errors)
    assert any("but its tree still holds it" in e for e in errors)
    assert all(e.startswith("unsafe container refresh abc1234") for e in errors)
