"""Score each rule source against the hand labels. Reads the three tables beside this file.

Run from anywhere: ``python3 evaluate.py`` prints the scores and every claim on a path that is
not labelled disposable. It reads names only and deletes nothing.
"""

from __future__ import annotations

import fnmatch
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ORDER = ("npkill", "asimov", "projclean", "kondo", "cachedirtag", "claudekit")
STRICT = ("self-identifying",)


def table(name: str) -> list[dict[str, str]]:
    return json.loads((HERE / name).read_text(encoding="utf-8"))


LABELS = table("labels.json")
CONTEXT = {row["id"]: row for row in table("context.json")}
RULES = table("rules.json")


def parts(value: str) -> set[str]:
    return {item for item in value.split(",") if item}


def rule_matches(rule: dict[str, str], path: str, context: dict[str, str]) -> bool:
    if rule["kind"] == "dir" and context["kind"] != "dir":
        return False
    stripped = path.rstrip("/")
    target = rule["target"]
    name = stripped if "/" in target else stripped.rsplit("/", 1)[-1]
    if not (fnmatch.fnmatchcase(name, target) or ("/" in target and name.endswith("/" + target))):
        return False
    if any(n not in parts(context["siblings"]) for n in rule["next_to"].split("+") if n):
        return False
    if rule["contains"] == "CACHEDIR.TAG(genuine)":
        return context["cachedir_tag"] == "genuine"
    return all(n in parts(context["children"]) for n in rule["contains"].split("+") if n)


def claims(sources: tuple[str, ...], guard: str = "none") -> set[str]:
    """Return the ids the sources call disposable, after the optional guard."""
    found = set()
    rules = [rule for rule in RULES if rule["source"] in sources]
    for label in LABELS:
        context = CONTEXT[label["id"]]
        if sources == STRICT:
            if not strict_matches(label["path"], context):
                continue
        elif not any(rule_matches(rule, label["path"], context) for rule in rules):
            continue
        if guard == "any" and context["inside_all"]:
            continue
        if guard in ("hazard", "hazard+ignored") and context["inside_outside_packages"]:
            continue
        if guard in ("ignored", "hazard+ignored") and context["git_ignored"] != "yes":
            continue
        if guard != "none" and context["kind"] == "link":
            continue
        found.add(label["id"])
    return found


def strict_matches(path: str, context: dict[str, str]) -> bool:
    """A folder that identifies itself: a genuine tag, a virtualenv, or bytecode only."""
    if context["kind"] != "dir":
        return False
    name = path.rstrip("/").rsplit("/", 1)[-1]
    if name == "__pycache__":
        return context["only_pyc"] == "yes"
    if name in (".venv", "venv", "env"):
        return "pyvenv.cfg" in parts(context["children"])
    return context["cachedir_tag"] == "genuine"


def score(found: set[str]) -> tuple[int, int, int, int]:
    """(correct, missed, wrong on keep, claimed although unsure)."""
    by = {"disposable": set(), "keep": set(), "unsure": set()}
    for label in LABELS:
        by[label["label"]].add(label["id"])
    return (
        len(found & by["disposable"]),
        len(by["disposable"] - found),
        len(found & by["keep"]),
        len(found & by["unsure"]),
    )


def show(title: str, found: set[str], extra: str = "") -> None:
    correct, missed, wrong, unsure = score(found)
    print(f"| {title} | {correct} | {missed} | {wrong} | {unsure} |{extra}")


def listing(found: set[str]) -> None:
    for label in LABELS:
        if label["id"] in found and label["label"] != "disposable":
            context = CONTEXT[label["id"]]
            print(
                f"  {label['id']} {label['hive']} {label['path']} [{label['label']}] "
                f"inside={context['inside_outside_packages'] or '-'} {label['reason']}"
            )


def main() -> int:
    totals = {
        name: sum(row["label"] == name for row in LABELS)
        for name in ("disposable", "keep", "unsure")
    }
    print("labels", totals, "total", len(LABELS))
    print("\n## Each source alone\n| source | correct | missed | wrong | unsure |")
    for source in (*ORDER, "bh-today"):
        show(source, claims((source,)))
    print(
        "\n## Added one at a time\n| added | correct | missed | wrong | unsure | new correct"
        " | new wrong | new unsure |"
    )
    used: tuple[str, ...] = ()
    before: set[str] = set()
    for source in ORDER:
        used = (*used, source)
        now = claims(used)
        new = now - before
        correct, _, wrong, unsure = score(new)
        show(f"+{source}", now, f" {correct} | {wrong} | {unsure} |")
        before = now
    print("\n## Guards\n| set and guard | correct | missed | wrong | unsure |")
    sets = {
        "all six": ORDER,
        "without claudekit": ORDER[:-1],
        "npkill+asimov+cachedirtag": ("npkill", "asimov", "cachedirtag"),
        "npkill": ("npkill",),
        "npkill+cachedirtag (recommended)": ("npkill", "cachedirtag"),
        "bh-today": ("bh-today",),
        "self-identifying": STRICT,
    }
    for title, sources in sets.items():
        for guard in ("none", "any", "hazard", "ignored", "hazard+ignored"):
            show(f"{title} / {guard}", claims(sources, guard))
    print("\n## Rows with no wrong claim\n| set and guard | correct | missed | wrong | unsure |")
    alone = [(name, (name,)) for name in (*ORDER, "bh-today")]
    for title, sources in (*alone, ("kondo+claudekit", ("kondo", "claudekit"))):
        for guard in ("none", "any", "hazard", "ignored", "hazard+ignored"):
            found = claims(sources, guard)
            if not score(found)[2]:
                show(f"{title} / {guard}", found)
    print("\n## By origin: claimed / all, per label")
    for title, sources, guard in (
        ("all six / none", ORDER, "none"),
        ("recommended / hazard+ignored", ("npkill", "cachedirtag"), "hazard+ignored"),
        ("bh-today / none", ("bh-today",), "none"),
    ):
        found = claims(sources, guard)
        for origin in ("observed", "assumed", "planted"):
            cells = []
            for name in ("disposable", "keep", "unsure"):
                ids = {r["id"] for r in LABELS if r["label"] == name}
                ids = {i for i in ids if CONTEXT[i]["origin"] == origin}
                cells.append(f"{name} {len(ids & found)}/{len(ids)}")
            print(f"  {title} {origin}: {', '.join(cells)}")
    print("\n## Claims on paths not labelled disposable")
    for title, sources in (*((s, (s,)) for s in (*ORDER, "bh-today")),):
        print(title)
        listing(claims(sources))
    for guard in ("any", "hazard", "hazard+ignored"):
        print(f"all six / {guard}")
        listing(claims(ORDER, guard))
    print("recommended / hazard+ignored")
    listing(claims(("npkill", "cachedirtag"), "hazard+ignored"))
    print("self-identifying / hazard")
    listing(claims(STRICT, "hazard"))
    print("\n## Missed by the recommended set with the hazard+ignored guard")
    held = claims(("npkill", "cachedirtag"), "hazard+ignored")
    for label in LABELS:
        if label["label"] == "disposable" and label["id"] not in held:
            print(f"  {label['id']} {label['hive']} {label['path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
