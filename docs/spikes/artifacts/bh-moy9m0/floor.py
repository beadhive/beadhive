#!/usr/bin/env python3
"""The calls of `bh work approve` (common case only), with nothing else of `bh`.

    python3 -I floor.py <bead> <actor>     # cwd: the hive's main clone; lab only

A floor for the calls, NOT a measurement of a Rust binary and NOT a port. Left out: config and hive
resolution (cwd and the hive key are fixed), actor resolution, the setup gate and startup
warnings, the authority banner, forwarding and replica-identity checks, the write policy (the one
`bd sql` it issues is made and ignored), warden, releaser, intake-hold and self-review policy
options, non-human gates, telemetry, every refusal's wording, and byte-exact output rules."""

import http.client
import json
import os
import re
import subprocess
import sys

bead, actor = sys.argv[1], sys.argv[2]
main = os.getcwd()
env = {**os.environ, "BD_DOLT_AUTO_PUSH": "false"}


def fail(text):
    print(text, file=sys.stderr)
    sys.exit(1)


def run(*argv, capture=True):
    return subprocess.run(argv, env=env, text=True, capture_output=capture, check=False)


# the git reads hive resolution makes
run("git", "rev-parse", "--show-toplevel")
run("git", "-C", main, "show-ref", "--verify", "--quiet", f"refs/heads/wt/bead/epic/{bead}")
run("git", "rev-parse", "--show-toplevel")
run("git", "-C", main, "rev-parse", "--git-common-dir", "--is-bare-repository", "--show-toplevel")
run("git", "-C", main, "worktree", "list", "--porcelain")

endpoint = "run/beads-serve/github-demo-lab/endpoint.json"
with open(os.path.join(os.environ["BH_HOME"], endpoint)) as f:
    record = json.load(f)
with open(record["token_file"]) as f:
    token = f.read().strip()
conn = http.client.HTTPConnection(record["address"], record["port"], timeout=30)


def call(method, path, body=None, project=True):
    headers = {"Authorization": f"Bearer {token}", "Bd-Wire-Revision": "2"}
    if project:
        headers["Bd-Project-Id"] = record["project_id"]
    if body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(body)
    conn.request(method, path, body=body, headers=headers)
    reply = conn.getresponse()
    data = reply.read()
    if reply.status != 200:
        fail(f"HTTP {reply.status} on {method} {path}")
    return json.loads(data) if data else None


# one negotiation per command (bh-yhopnq)
call("GET", "/healthz", project=False)
call("GET", "/v0/beads/context", project=False)
call(
    "GET",
    "/v0/beads/ready?include_ephemeral=false&include_deferred=false&sort=priority&limit=1"
    "&brief=false",
)

issue_path = f"/v0/beads/issues/{bead}"
read = issue_path + "?include_comments=false&include_dependents=false&brief_deps=false"
issue = call("GET", read)
if issue["status"] == "closed":
    fail(f"✗ bead {bead} is closed")
rows = json.loads(run("bd", "-C", main, "gate", "list", "--limit", "0", "--all", "--json").stdout)
named = re.compile(rf"(?<![A-Za-z0-9._-]){re.escape(bead)}(?![A-Za-z0-9._-])", re.IGNORECASE)
review = re.compile(r"reason: (?:bh:)?review [0-9a-f]{7,40}\b")
gates = [
    g
    for g in rows
    if g.get("status") == "open"
    and named.search(g.get("description", ""))
    and review.search(g.get("description", "").lower())
]
if not gates:
    fail(f"✗ no open review gate for {bead} — nothing to approve")
if actor.split("/", 1)[-1] == (issue.get("assignee") or "").split("/", 1)[-1]:
    fail(f"✗ {bead}: self-review blocked")
run(
    "bd",
    "-C",
    main,
    "sql",
    "--json",
    "SELECT COUNT(*) AS n FROM information_schema.tables "
    "WHERE table_schema = database() AND table_name = 'bh_writer'",
)
for gate in gates:
    sys.stdout.flush()
    done = run(
        "bd",
        "-C",
        main,
        "--actor",
        actor,
        "gate",
        "resolve",
        gate["id"],
        "--reason",
        f"approved by {actor}",
        capture=False,
    )
    if done.returncode:
        fail(f"✗ failed to resolve review gate {gate['id']} for {bead}")
issue = call("GET", read)
stale = [x for x in issue.get("labels") or [] if x.startswith("review:")]
if stale:
    call(
        "PATCH",
        issue_path,
        {
            "actor": actor,
            "patch": {"remove_labels": stale},
            "expected_version": issue["revision"],
            "force_close_policy": False,
            "force_assignee_transfer": False,
        },
    )
ids = ", ".join(g["id"] for g in gates)
print(f"✓ approved {bead}: resolved review gate(s) {ids} as {actor}")
