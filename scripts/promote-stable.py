#!/usr/bin/env python3
"""The checks behind `.github/workflows/promote-stable.yml` (release-channels ADR, Decision 1).

`stable` names a released version that has proven itself on `latest`. The supported way to move
it is the operator running the workflow, which runs in the operator-only `stable-channel` GitHub
environment. That environment gates THIS workflow only: `stable` has no ruleset today, so any
token with `contents: write` can still push it directly, outside the workflow. A ruleset on
`stable` is an open operator decision (docs/RELEASE-BUMP.md, "What the environment does not
cover").
Each subcommand is one gate; any refusal exits 1, prints a `::error::` annotation and mirrors
the refusal into the step summary (`$GITHUB_STEP_SUMMARY`), so the guidance under it is visible.

- `gate` refuses when the environment gate is not in effect: the operator variable unset, a
  run not dispatched by the operator or not from `main`, an environment without the operator
  as its only required reviewer, with admin bypass on or deployable from anything but `main`,
  or a run the operator did not approve.
- `soak` refuses a GitHub release that is missing, a draft, a pre-release, for another tag, or
  published less than `SOAK_DAYS` ago with no written waiver.
- `tag` refuses a tag missing on the remote (never released) or lightweight; `promote` re-checks
  that, and refuses a missing `stable` (never created here) and a target that is not a
  fast-forward of `stable`.

The API reads (`gh api`) stay in the workflow; this file only judges what they returned, so the
tests feed it recorded shapes and a scratch repository instead of GitHub.
Standard library only: the workflow runs it with the runner's `python3`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

#: The GitHub environment the promote job runs in. Its required reviewer is the operator.
ENVIRONMENT = "stable-channel"
#: The environment variable (set on that environment) naming the operator's GitHub login.
OPERATOR_VARIABLE = "STABLE_CHANNEL_OPERATOR"
#: The only ref the job may run from, and the only branch the environment may deploy from.
DEPLOY_REF = "refs/heads/main"
DEPLOY_BRANCH = "main"
#: The minimum time between a version's GitHub release `published_at` and its promotion (OD2).
SOAK_DAYS = 7
CHANNEL_BRANCH = "stable"


class Refused(Exception):
    """A gate said no. `headline` is the annotation; `detail` is the guidance under it."""

    def __init__(self, headline: str, detail: str = "") -> None:
        super().__init__(headline)
        self.headline = headline
        self.detail = detail


def _summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Refused(f"could not read {path.name}", str(exc)) from exc


def _cell(text: str) -> str:
    """Free text (an approval comment, a waiver reason) as one Markdown table cell."""
    return " ".join(text.split()).replace("|", "\\|")


def _same_login(left: object, right: str) -> bool:
    # GitHub logins are case-insensitive.
    return isinstance(left, str) and bool(left) and left.casefold() == right.casefold()


# ---- gate ------------------------------------------------------------------------------------


def check_gate(
    *,
    environment: Any,
    branch_policies: Any,
    approvals: Any,
    operator: str,
    actor: str,
    ref: str,
    name: str = ENVIRONMENT,
) -> list[str]:
    """Return the audit lines when the operator-only environment gate is in effect, else refuse.

    GitHub creates an environment named by a job on first use WITH NO PROTECTION RULES, so a
    job that merely says `environment: stable-channel` proves nothing. This reads the
    environment's configuration and this run's approval record and refuses unless both show
    the operator's gate."""
    operator = operator.strip()
    if not operator:
        raise Refused(
            f"the {name} environment is not configured: {OPERATOR_VARIABLE} is unset.",
            f"{OPERATOR_VARIABLE} is an environment variable on the {name} environment naming the\n"
            "operator's GitHub login. Without it this is an unconfigured (auto-created)\n"
            'environment, which gates nothing. See docs/RELEASE-BUMP.md, "Promoting stable".',
        )
    if not _same_login(actor, operator):
        raise Refused(
            f"only the operator dispatches a stable promotion; this run was started by {actor!r}.",
            "An agent may prepare the soak evidence and ask; the operator dispatches and approves.",
        )
    if ref != DEPLOY_REF:
        raise Refused(
            f"a stable promotion runs from {DEPLOY_REF} only; this run is on {ref!r}.",
            "The workflow copy that promotes is main's. Rehearse changes to it on a scratch\n"
            "repository (scripts/promote-stable.py and its tests), not on a branch here.",
        )

    if not isinstance(environment, dict) or environment.get("name") != name:
        raise Refused(f"could not read the {name} environment's configuration.", repr(environment))
    rules = environment.get("protection_rules") or []
    reviewers_rules = [
        r for r in rules if isinstance(r, dict) and r.get("type") == "required_reviewers"
    ]
    if len(reviewers_rules) != 1:
        raise Refused(
            f"the {name} environment has no required-reviewers rule.",
            "A GitHub environment with no required reviewer approves itself. Configure the\n"
            "operator as its only required reviewer (beadhive/infra) before promoting.",
        )
    reviewers = reviewers_rules[0].get("reviewers") or []
    logins = [
        (r.get("type"), (r.get("reviewer") or {}).get("login"))
        for r in reviewers
        if isinstance(r, dict)
    ]
    if len(logins) != 1 or logins[0][0] != "User" or not _same_login(logins[0][1], operator):
        raise Refused(
            f"the {name} environment's required reviewer is not the operator alone.",
            f"expected exactly one User reviewer {operator!r}; found {logins!r}.\n"
            "No team and no second reviewer: only the operator approves a promotion.",
        )
    if environment.get("can_admins_bypass") is not False:
        raise Refused(
            f"the {name} environment lets administrators bypass its protection rules.",
            'Turn off "Allow administrators to bypass configured protection rules".',
        )
    policy = environment.get("deployment_branch_policy")
    if not (
        isinstance(policy, dict)
        and policy.get("protected_branches") is False
        and policy.get("custom_branch_policies") is True
    ):
        raise Refused(
            f"the {name} environment is not limited to deployments from {DEPLOY_BRANCH}.",
            f"Set its deployment branches to selected branches, with {DEPLOY_BRANCH!r} only.\n"
            f"Found {policy!r}.",
        )
    patterns = branch_policies.get("branch_policies") if isinstance(branch_policies, dict) else None
    names = sorted(
        (p.get("type", "branch"), p.get("name")) for p in patterns or [] if isinstance(p, dict)
    )
    if names != [("branch", DEPLOY_BRANCH)]:
        raise Refused(
            f"the {name} environment's deployment rules are not exactly branch {DEPLOY_BRANCH!r}.",
            f"Found {names!r}. No other branch pattern and no tag pattern.",
        )

    approved = [
        a
        for a in approvals or []
        if isinstance(a, dict)
        and a.get("state") == "approved"
        and _same_login((a.get("user") or {}).get("login"), operator)
        and any(isinstance(e, dict) and e.get("name") == name for e in a.get("environments") or [])
    ]
    if not isinstance(approvals, list) or not approved:
        raise Refused(
            f"this run has no approval by {operator!r} for the {name} environment.",
            "The promote job must wait for the operator's approval in GitHub. A run that reached\n"
            "this step unapproved means the environment gate is not in effect.",
        )
    comment = _cell(str(approved[-1].get("comment") or ""))
    return [
        f"| environment | `{name}`: required reviewer `{operator}` only, admin bypass off, "
        f"deploys from `{DEPLOY_BRANCH}` only |",
        f"| dispatched by | `{actor}` from `{ref}` |",
        f"| approved by | `{operator}`" + (f": {comment}" if comment else "") + " |",
    ]


# ---- soak ------------------------------------------------------------------------------------


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError(f"{value!r} has no timezone")
    return parsed.astimezone(UTC)


def check_soak(
    *, release: Any, tag: str, now: datetime, waiver: str = "", days: int = SOAK_DAYS
) -> list[str]:
    """Return the audit lines when `tag`'s GitHub release has soaked `days`, or is waived."""
    if not isinstance(release, dict) or release.get("tag_name") != tag:
        raise Refused(
            f"no GitHub release for {tag}: that version was never released.",
            f"release record: {release!r}" if release else "",
        )
    if release.get("draft") or release.get("prerelease"):
        raise Refused(
            f"{tag}'s GitHub release is a draft or a pre-release, not a published release.",
            "stable names only published final releases.",
        )
    published_text = release.get("published_at")
    if not isinstance(published_text, str) or not published_text:
        raise Refused(f"{tag}'s GitHub release has no published_at: it is not published.")
    try:
        published = _parse_time(published_text)
    except ValueError as exc:
        raise Refused(f"{tag}'s published_at is unreadable.", str(exc)) from exc
    age = now.astimezone(UTC) - published
    ends = published + timedelta(days=days)
    lines = [f"| published_at | {published.isoformat()} |"]
    if age >= timedelta(days=days):
        lines.append(f"| soak | {age.days} days (minimum {days}) |")
        return lines
    reason = _cell(waiver)
    if not reason:
        raise Refused(
            f"{tag} has soaked {_hours(age)} on latest; stable needs {days} days.",
            f"The soak ends at {ends.isoformat()} (published {published.isoformat()}).\n"
            "Promote then, or re-dispatch with soak_waiver set to a written reason (a fix\n"
            "release that cannot wait).",
        )
    lines.append(f"| soak | WAIVED at {_hours(age)} (minimum {days} days): {reason} |")
    return lines


def _hours(age: timedelta) -> str:
    hours = max(0, int(age.total_seconds() // 3600))
    return f"{hours // 24}d {hours % 24}h"


# ---- promote ---------------------------------------------------------------------------------


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        raise Refused(f"git {' '.join(args)} failed", result.stderr.strip())
    return result


def _remote_sha(repo: Path, remote: str, ref: str) -> str | None:
    """The object `remote` advertises for exactly `ref`, or None when it has no such ref.

    `git ls-remote <remote> <pattern>` matches a pattern against the TAIL of each ref name, so
    `refs/heads/stable` also matches a decoy `refs/heads/a/refs/heads/stable` (which sorts
    first), and `refs/tags/v1` also matches its peeled `refs/tags/v1^{}` line. Only the line
    whose name is exactly `ref` counts; a remote with only decoys has no such ref."""
    result = _git(repo, "ls-remote", "--exit-code", remote, ref, check=False)
    if result.returncode == 2:
        return None
    if result.returncode != 0:
        raise Refused(f"could not ask {remote} for {ref}", result.stderr.strip())
    for line in result.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name == ref:
            return sha
    return None


def verify_tag(repo: Path, remote: str, tag: str) -> str:
    """Return the commit an annotated release tag on `remote` names, else refuse."""
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+([0-9A-Za-z.+-]*)?", tag):
        raise Refused(f"{tag!r} is not a release tag (vMAJOR.MINOR.PATCH).")
    if _remote_sha(repo, remote, f"refs/tags/{tag}") is None:
        raise Refused(
            f"no tag {tag} on {remote}: that version was never released.",
            "Cut it first (`just bump`), let release.yml publish it, then promote.",
        )
    _git(repo, "fetch", "--no-tags", "--quiet", remote, f"+refs/tags/{tag}:refs/tags/{tag}")
    kind = _git(repo, "cat-file", "-t", f"refs/tags/{tag}").stdout.strip()
    if kind != "tag":
        raise Refused(
            f"{tag} is a lightweight tag, not an annotated one.",
            "Every real release tag is annotated (commitizen creates it that way), so this tag\n"
            "was made by something other than the release path. Refusing to point a channel at it.",
        )
    return _git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").stdout.strip()


def promote(
    repo: Path, remote: str, tag: str, *, branch: str = CHANNEL_BRANCH, dry_run: bool = False
) -> list[str]:
    """Fast-forward `branch` on `remote` to `tag`; return the audit lines."""
    tag_sha = verify_tag(repo, remote, tag)
    current = _remote_sha(repo, remote, f"refs/heads/{branch}")
    if current is None:
        raise Refused(
            f"channel branch {branch!r} does not exist on {remote}.",
            "This workflow only fast-forwards an existing channel. Creating or re-creating it\n"
            "is an operator act out of band, recorded as an amendment to the release-channels ADR.",
        )
    lines = [f"| previous {branch} | `{current}` |"]
    if current == tag_sha:
        return [*lines, f"| result | no-op: {branch} already at {tag} (`{tag_sha}`) |"]
    tracking = f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}"
    _git(repo, "fetch", "--no-tags", "--quiet", remote, tracking)
    ancestry = _git(repo, "merge-base", "--is-ancestor", current, tag_sha, check=False)
    if ancestry.returncode != 0:
        raise Refused(
            f"refusing to move {branch!r} to {tag}: that is not a fast-forward.",
            f"{branch} is at {current}, which {tag} does not descend from; this request would\n"
            "REWIND the channel. To back out of a bad release, SHIP A PATCH and promote that\n"
            "(with a soak waiver if it cannot wait). Channels are forward-only.",
        )
    if dry_run:
        return [*lines, f"| result | dry run: would fast-forward {branch} to {tag} (`{tag_sha}`) |"]
    # Never --force. Without it, `git push` itself refuses a non-fast-forward of the `stable`
    # that origin advertises at push time (not the one read above), and the update names that
    # advertised value as the old one, so a `stable` moved by anyone in between is rejected
    # rather than overwritten. That is the client's check plus an atomic compare-and-swap of
    # the ref; origin enforces no fast-forward rule of its own (`stable` has no ruleset).
    pushed = _git(repo, "push", "--quiet", remote, f"{tag_sha}:refs/heads/{branch}", check=False)
    if pushed.returncode != 0:
        raise Refused(f"{remote} refused the fast-forward of {branch}.", pushed.stderr.strip())
    return [*lines, f"| result | promoted {branch}: `{current}` -> `{tag_sha}` ({tag}) |"]


# ---- CLI -------------------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    gate = sub.add_parser("gate", help="refuse unless the operator-only environment gate holds")
    gate.add_argument("--environment-json", type=Path, required=True)
    gate.add_argument("--branch-policies-json", type=Path, required=True)
    gate.add_argument("--approvals-json", type=Path, required=True)
    gate.add_argument("--operator", default="")
    gate.add_argument("--actor", required=True)
    gate.add_argument("--ref", required=True)
    gate.add_argument("--environment", default=ENVIRONMENT)

    soak = sub.add_parser("soak", help="refuse a release younger than the soak, unless waived")
    soak.add_argument("--release-json", type=Path, required=True)
    soak.add_argument("--tag", required=True)
    soak.add_argument("--now", help="ISO-8601 time to measure against (default: now)")
    soak.add_argument("--waiver", default="")

    tag = sub.add_parser("tag", help="refuse a tag that is not an annotated release on the remote")
    tag.add_argument("--repo", type=Path, default=Path.cwd())
    tag.add_argument("--remote", default="origin")
    tag.add_argument("--tag", required=True)

    move = sub.add_parser("promote", help="fast-forward the channel branch to a release tag")
    move.add_argument("--repo", type=Path, default=Path.cwd())
    move.add_argument("--remote", default="origin")
    move.add_argument("--tag", required=True)
    move.add_argument("--branch", default=CHANNEL_BRANCH)
    move.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "gate":
            lines = check_gate(
                environment=_load(args.environment_json),
                branch_policies=_load(args.branch_policies_json),
                approvals=_load(args.approvals_json),
                operator=args.operator,
                actor=args.actor,
                ref=args.ref,
                name=args.environment,
            )
        elif args.command == "soak":
            now = _parse_time(args.now) if args.now else datetime.now(UTC)
            lines = check_soak(
                release=_load(args.release_json),
                tag=args.tag,
                now=now,
                waiver=args.waiver,
            )
        elif args.command == "tag":
            sha = verify_tag(args.repo, args.remote, args.tag)
            lines = [f"| tag | `{args.tag}` -> `{sha}` (annotated, on {args.remote}) |"]
        else:
            lines = promote(
                args.repo, args.remote, args.tag, branch=args.branch, dry_run=args.dry_run
            )
    except Refused as refusal:
        print(f"::error::{refusal.headline}\n{refusal.detail}", file=sys.stderr)
        _summary(
            [
                "### promote-stable refused",
                "",
                refusal.headline,
                "",
                "~~~",
                refusal.detail,
                "~~~",
            ]
        )
        return 1
    print("\n".join(lines))
    _summary(lines)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
