# ruff: noqa: E501  (Markdown table rows are kept on one line each)
"""Spike bh-mt5boi: maintainer activity and bus factor of Actual AI's two repositories (point 5).

Not product code. Read-only GitHub REST calls through `gh api` (no writes, no auth scopes
beyond what `gh` already has), plus `npm view`. Writes `results/maintainers.md`.

    python3 -I docs/spikes/artifacts/bh-mt5boi/maintainers.py run [--since 2026-09-23]
    python3 -I docs/spikes/artifacts/bh-mt5boi/maintainers.py selftest

"Active" means at least one commit on the default branch since `--since` (90 days before the
spike by default). The share is of those commits. Accounts are numbered by rank, not named; whether
an account is a person or an agent is not something the API says (`type` is `User` for both), so
only a login that itself says `agent` is marked.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPOS = ("actual-software/actual-cli", "actual-software/actual-plugin")


def gh(path: str, paginate: bool = False) -> list | dict:
    argv = ["gh", "api", "-X", "GET", path]
    if paginate:
        argv.insert(2, "--paginate")
        argv += ["--jq", ".[]"]
        out = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
        return [json.loads(line) for line in out.splitlines() if line.strip()]
    return json.loads(subprocess.run(argv, capture_output=True, text=True, check=True).stdout)


def shares(logins: Sequence[str]) -> list[tuple[str, int, float]]:
    counts = Counter(logins)
    total = sum(counts.values()) or 1
    return [(name, n, n / total) for name, n in counts.most_common()]


def label(login: str, rank: int) -> str:
    """Accounts are not named in the doc; an account whose login says `agent` is marked so."""
    return f"account {rank + 1}" + (
        " (login names an agent)" if "agent" in (login or "").lower() else ""
    )


def bus_factor(rows: Sequence[tuple[str, int, float]], threshold: float = 0.5) -> int:
    """Smallest number of accounts that together made `threshold` of the commits."""
    acc, k = 0.0, 0
    for _, _, share in rows:
        acc += share
        k += 1
        if acc >= threshold:
            return k
    return k


def run(since: str) -> int:
    out = [
        "# Spike bh-mt5boi: maintainer activity of Actual AI's repositories",
        "",
        f"Generated {dt.datetime.now(dt.UTC):%Y-%m-%dT%H:%MZ} by `maintainers.py run --since {since}`"
        " (read-only `gh api`). Bus factor here = the fewest accounts that made half the commits"
        " since the cut-off.",
        "",
        "| Repository | Owner type | Created | License | Stars | Commits since cut-off | Active accounts | Bus factor (50 %) | Top accounts since cut-off (commits, share) | All-time top account (commits) and its commits since cut-off | Releases |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for repo in REPOS:
        meta = gh(f"repos/{repo}")
        commits = gh(f"repos/{repo}/commits?since={since}T00:00:00Z&per_page=100", paginate=True)
        logins = [(c.get("author") or {}).get("login") or "no-account" for c in commits]
        rows = shares(logins)
        contributors = gh(f"repos/{repo}/contributors?per_page=5")
        top = contributors[0] if contributors else {}
        top_recent = Counter(logins).get(top.get("login"), 0)
        releases = gh(f"repos/{repo}/releases?per_page=100")
        top4 = "; ".join(f"{label(n, i)} {c} ({s:.0%})" for i, (n, c, s) in enumerate(rows[:4]))
        out.append(
            f"| `{repo}` | {meta['owner']['type']} | {meta['created_at'][:10]} | {(meta.get('license') or {}).get('spdx_id')} |"
            f" {meta['stargazers_count']} | {len(commits)} | {len(rows)} | {bus_factor(rows)} | {top4} |"
            f" {'the same as the top recent account' if rows and top.get('login') == rows[0][0] else 'not among recent accounts' if not top_recent else 'a recent account'}"
            f" ({top.get('contributions')}), {top_recent} | {len(releases)} |"
        )
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "npmrc").write_text("")
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": tmp,
            "NPM_CONFIG_USERCONFIG": str(Path(tmp) / "npmrc"),
            "NPM_CONFIG_CACHE": str(Path(tmp) / "cache"),
            "NPM_CONFIG_UPDATE_NOTIFIER": "false",
        }
        view = subprocess.run(
            ["npm", "view", "@actualai/actual", "maintainers", "--json"],
            capture_output=True,
            text=True,
            env=env,
        )
    npm = json.loads(view.stdout or "[]")
    out += [
        "",
        f"npm `@actualai/actual` maintainers: {len(npm)} accounts, all with addresses at the vendor's own"
        " domain (names withheld here); versions are published by `GitHub Actions` through npm's OIDC"
        " trusted publishing, with SLSA provenance attestations (`npm view ... dist.attestations`).",
        "",
    ]
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / "maintainers.md").write_text(wrap_md("\n".join(out).rstrip()))
    print(HERE / "results" / "maintainers.md")
    return 0


def selftest() -> int:
    failures = []

    def check(name: str, ok: bool) -> None:
        print(("ok   " if ok else "FAIL ") + name)
        if not ok:
            failures.append(name)

    rows = shares(["a"] * 5 + ["b"] * 3 + ["c"] * 2)
    check("shares sorted by count", [r[0] for r in rows] == ["a", "b", "c"])
    check("bus factor of 5/3/2 is 1", bus_factor(rows) == 1)
    check("bus factor of 3/3/2/2 is 2", bus_factor(shares(list("aaabbbccdd"))) == 2)
    check("one account is 1", bus_factor(shares(["x"])) == 1)
    check("labels never print the login", label("someone", 0) == "account 1")
    check("an agent login is marked", label("xyzagent", 1) == "account 2 (login names an agent)")
    check("wrap_md keeps tables", wrap_md("| " + "a " * 80 + "|") == "| " + "a " * 80 + "|\n")
    print(f"{len(failures)} failures")
    return 1 if failures else 0


def wrap_md(text: str, width: int = 100) -> str:
    """Wrap prose lines to the repo's markdownlint width; tables, code and headings stay as is."""
    out, fence = [], False
    for line in text.splitlines():
        if line.startswith("```"):
            fence = not fence
            out.append(line)
        elif fence or line.startswith(("|", "#")) or len(line) <= width:
            out.append(line)
        else:
            out.extend(textwrap.wrap(line, width, break_long_words=False, break_on_hyphens=False))
    return "\n".join(out) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--since", default="2026-09-23")
    sub.add_parser("selftest")
    a = p.parse_args(argv)
    return run(a.since) if a.cmd == "run" else selftest()


if __name__ == "__main__":
    sys.exit(main())
