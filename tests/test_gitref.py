"""``gitref`` — JSON records at git refs, updated by compare-and-swap (bh-ytbb.6).

These tests pin the two git behaviours the whole multi-host write fence rests on, against a
REAL scratch bare repo (never a mock, never the operator's HQ):

  * ``--force-with-lease=<ref>:<expected>`` rejects a push when the remote moved.
  * ``--force-with-lease=<ref>:`` (empty expected) asserts the ref does NOT exist yet.

If a future git changed either, this file fails rather than the fence silently weakening.

Every remote here is a bare repo under the test's own ``tmp_path``, wired as a plain local
path — no network remote, and nothing that can resolve to ``~/.beadhive/hq``.
"""

from __future__ import annotations

import subprocess

import pytest

from beadhive import gitref


def _git(args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)


@pytest.fixture
def remote(tmp_path):
    """A scratch BARE repo standing in for the HQ/hive remote."""
    path = tmp_path / "remote.git"
    _git(["init", "--bare", "-q", str(path)], tmp_path)
    return str(path)


@pytest.fixture
def clone(tmp_path):
    """A scratch working repo (the object db `hash-object -w` writes into)."""
    path = tmp_path / "clone"
    path.mkdir()
    _git(["init", "-q"], path)
    _git(["config", "user.email", "t@example.invalid"], path)
    _git(["config", "user.name", "t"], path)
    return path


REF = "refs/bh/lease/tt"


# ---- encoding ------------------------------------------------------------------


def test_encode_is_canonical_so_the_sha_is_a_function_of_content():
    a = gitref.encode({"b": 2, "a": 1})
    b = gitref.encode({"a": 1, "b": 2})
    assert a == b == '{"a":1,"b":2}\n'


def test_decode_rejects_a_non_object_record():
    with pytest.raises(ValueError):
        gitref.decode("[1, 2]")


# ---- CAS against a real remote --------------------------------------------------


def test_cas_from_absent_creates_the_ref(remote, clone):
    result = gitref.cas(remote, REF, {"epoch": 1}, expected=gitref.ABSENT, cwd=clone)
    assert result.ok, result.detail
    sha, record = gitref.read_remote(remote, REF, cwd=clone)
    assert sha == result.sha
    assert record == {"epoch": 1}


def test_cas_from_absent_is_rejected_when_the_ref_already_exists(remote, clone):
    first = gitref.cas(remote, REF, {"epoch": 1}, expected=gitref.ABSENT, cwd=clone)
    second = gitref.cas(remote, REF, {"epoch": 99}, expected=gitref.ABSENT, cwd=clone)
    assert first.ok
    assert not second.ok
    # nothing landed: the ref is still the first value
    _sha, record = gitref.read_remote(remote, REF, cwd=clone)
    assert record == {"epoch": 1}


def test_cas_from_the_held_value_succeeds(remote, clone):
    first = gitref.cas(remote, REF, {"epoch": 1}, expected=gitref.ABSENT, cwd=clone)
    second = gitref.cas(remote, REF, {"epoch": 2}, expected=first.sha, cwd=clone)
    assert second.ok, second.detail
    _sha, record = gitref.read_remote(remote, REF, cwd=clone)
    assert record == {"epoch": 2}


def test_cas_from_a_stale_value_is_rejected_and_carries_gits_message(remote, clone):
    first = gitref.cas(remote, REF, {"epoch": 1}, expected=gitref.ABSENT, cwd=clone)
    gitref.cas(remote, REF, {"epoch": 2}, expected=first.sha, cwd=clone)  # someone else moved it
    stale = gitref.cas(remote, REF, {"epoch": 5}, expected=first.sha, cwd=clone)
    assert not stale.ok
    assert "rejected" in stale.detail or "stale info" in stale.detail
    _sha, record = gitref.read_remote(remote, REF, cwd=clone)
    assert record == {"epoch": 2}


def test_read_remote_reports_an_absent_ref_as_none(remote, clone):
    assert gitref.read_remote(remote, REF, cwd=clone) == ("", None)


def test_read_remote_works_from_a_clone_that_never_saw_the_object(remote, clone, tmp_path):
    gitref.cas(remote, REF, {"epoch": 7}, expected=gitref.ABSENT, cwd=clone)
    other = tmp_path / "other"
    other.mkdir()
    _git(["init", "-q"], other)
    _sha, record = gitref.read_remote(remote, REF, cwd=other)
    assert record == {"epoch": 7}


def test_read_remote_leaves_no_local_ref_behind(remote, clone):
    """A READ must not install a local ref a later cache read could mistake for our own
    state — the fetch is by explicit refspec with no destination (FETCH_HEAD only)."""
    gitref.cas(remote, REF, {"epoch": 3}, expected=gitref.ABSENT, cwd=clone)
    gitref.read_remote(remote, REF, cwd=clone)
    refs = _git(["for-each-ref", "--format=%(refname)"], clone).stdout
    assert REF not in refs


def test_remote_sha_raises_when_the_remote_is_unreachable(clone, tmp_path):
    with pytest.raises(gitref.RemoteUnreachable):
        gitref.remote_sha(str(tmp_path / "nope.git"), REF, cwd=clone)


# ---- local cache ----------------------------------------------------------------


def test_local_ref_round_trips(remote, clone):
    result = gitref.cas(remote, REF, {"epoch": 4}, expected=gitref.ABSENT, cwd=clone)
    gitref.set_local(REF, result.sha, cwd=clone)
    sha, record = gitref.read_local(REF, cwd=clone)
    assert (sha, record) == (result.sha, {"epoch": 4})
    gitref.delete_local(REF, cwd=clone)
    assert gitref.read_local(REF, cwd=clone) == ("", None)


def test_read_local_reports_an_absent_ref_as_none(clone):
    assert gitref.read_local(REF, cwd=clone) == ("", None)


# ---- commit-valued records (GitHub rejects blob-valued refs) ---------------------


_REJECT_NON_COMMIT_HOOK = """#!/bin/sh
# Stand-in for GitHub since 2026-11-27: refuse any ref update whose new value is not a commit,
# and any update or delete of a ref whose current value is not a commit.
zero=0000000000000000000000000000000000000000
while read old new ref; do
  for sha in "$old" "$new"; do
    [ "$sha" = "$zero" ] && continue
    if [ "$(git cat-file -t "$sha")" != commit ]; then
      echo "fatal error in commit_refs_rules" >&2
      exit 1
    fi
  done
done
"""


@pytest.fixture
def github_like_remote(tmp_path):
    """A scratch bare repo whose pre-receive hook rejects blob-valued refs, like GitHub."""
    path = tmp_path / "github-like.git"
    _git(["init", "--bare", "-q", str(path)], tmp_path)
    hook = path / "hooks" / "pre-receive"
    hook.write_text(_REJECT_NON_COMMIT_HOOK)
    hook.chmod(0o755)
    return str(path)


def _legacy_blob(record, cwd):
    """A record as bh before #171 wrote it: a bare blob."""
    out = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        cwd=str(cwd),
        input=gitref.encode(record),
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def test_contract_cas_succeeds_against_a_remote_that_rejects_blob_refs(github_like_remote, clone):
    """[contract] The fence and the lease must be pushable to GitHub, which refuses refs that
    point at blobs (``fatal error in commit_refs_rules``)."""
    first = gitref.cas(github_like_remote, REF, {"epoch": 1}, expected=gitref.ABSENT, cwd=clone)
    assert first.ok, first.detail
    second = gitref.cas(github_like_remote, REF, {"epoch": 2}, expected=first.sha, cwd=clone)
    assert second.ok, second.detail
    _sha, record = gitref.read_remote(github_like_remote, REF, cwd=clone)
    assert record == {"epoch": 2}


def test_contract_written_record_is_a_parentless_commit_holding_the_json(clone):
    sha = gitref.write_object({"epoch": 3}, cwd=clone)
    assert _git(["cat-file", "-t", sha], clone).stdout.strip() == "commit"
    assert _git(["rev-list", "--parents", "-n", "1", sha], clone).stdout.split() == [sha]
    shown = _git(["cat-file", "-p", f"{sha}:{gitref.RECORD_FILE}"], clone).stdout
    assert shown == gitref.encode({"epoch": 3})


def test_contract_record_sha_is_a_function_of_content_across_hosts(clone, tmp_path):
    """Two hosts writing the same record write the same object, whatever their git identity,
    clock, commit encoding or signing config, so a CAS expectation can still be stated as a sha."""
    other = tmp_path / "other"
    other.mkdir()
    _git(["init", "-q"], other)
    _git(["config", "user.name", "someone else"], other)
    _git(["config", "user.email", "else@example.invalid"], other)
    _git(["config", "i18n.commitEncoding", "ISO-8859-1"], other)
    _git(["config", "commit.gpgSign", "true"], other)
    assert gitref.write_object({"b": 2, "a": 1}, cwd=clone) == gitref.write_object(
        {"a": 1, "b": 2}, cwd=other
    )
    assert gitref.write_object({"a": 1}, cwd=clone) != gitref.write_object({"a": 2}, cwd=clone)


def test_contract_write_object_needs_no_git_identity(clone, tmp_path, monkeypatch):
    """A host with no git identity at all (user.useConfigOnly, no global config) can still
    write a record, and writes the same object as a configured host."""
    expected = gitref.write_object({"epoch": 1}, cwd=clone)
    bare = tmp_path / "noident"
    bare.mkdir()
    _git(["init", "-q"], bare)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    _git(["config", "user.useConfigOnly", "true"], bare)
    assert gitref.write_object({"epoch": 1}, cwd=bare) == expected


def test_contract_legacy_blob_valued_ref_still_reads_remote_and_local(remote, clone):
    """A fence or lease written by an older bh is a blob; reading it must keep working until
    the next CAS replaces it."""
    blob = _legacy_blob({"epoch": 8}, clone)
    assert _git(["push", remote, f"{blob}:{REF}"], clone).returncode == 0
    assert gitref.read_remote(remote, REF, cwd=clone) == (blob, {"epoch": 8})
    gitref.set_local(REF, blob, cwd=clone)
    assert gitref.read_local(REF, cwd=clone) == (blob, {"epoch": 8})


def test_contract_cas_replaces_a_legacy_blob_with_a_commit(remote, clone):
    blob = _legacy_blob({"epoch": 8}, clone)
    assert _git(["push", remote, f"{blob}:{REF}"], clone).returncode == 0
    result = gitref.cas(remote, REF, {"epoch": 9}, expected=blob, cwd=clone)
    assert result.ok, result.detail
    sha, record = gitref.read_remote(remote, REF, cwd=clone)
    assert (sha, record) == (result.sha, {"epoch": 9})
    assert _git(["cat-file", "-t", sha], clone).stdout.strip() == "commit"


def test_contract_read_local_of_a_commit_without_a_record_file_is_present_but_none(clone):
    """Hostile input: a commit at the ref that does not carry the record is reported as
    present with no record, never as absent and never as an empty record (an empty lease
    would read as 'nobody holds this'). Callers such as the heartbeat liveness check
    distinguish 'absent' from 'present but unreadable'."""
    empty_tree = _git(["mktree"], clone).stdout.strip()
    stray = subprocess.run(
        ["git", "commit-tree", empty_tree, "-m", "stray"],
        cwd=str(clone),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    gitref.set_local(REF, stray, cwd=clone)
    # Present but not a record: the sha is reported (the ref exists), the record is not.
    assert gitref.read_local(REF, cwd=clone) == (stray, None)


def test_read_local_of_a_corrupt_record_is_none_not_empty(clone):
    tree_blob = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        cwd=str(clone),
        input="[]\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    tree = subprocess.run(
        ["git", "mktree"],
        cwd=str(clone),
        input=f"100644 blob {tree_blob}\t{gitref.RECORD_FILE}\n",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    commit = subprocess.run(
        ["git", "commit-tree", tree, "-m", "bad"],
        cwd=str(clone),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    gitref.set_local(REF, commit, cwd=clone)
    assert gitref.read_local(REF, cwd=clone) == (commit, None)


def _record_commit(cwd, text, *, parent=None, extra=False):
    blob = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        cwd=str(cwd),
        input=text,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    entries = f"100644 blob {blob}\t{gitref.RECORD_FILE}\n"
    if extra:
        entries += f"100644 blob {blob}\textra.json\n"
    tree = subprocess.run(
        ["git", "mktree"], cwd=str(cwd), input=entries, capture_output=True, text=True, check=True
    ).stdout.strip()
    args = ["git", "commit-tree", tree, "-m", "r"] + (["-p", parent] if parent else [])
    return subprocess.run(
        args, cwd=str(cwd), capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.mark.parametrize("shape", ["parent", "extra-entry"])
def test_contract_a_record_commit_with_a_parent_or_extra_entry_is_not_a_record(
    clone, remote, shape
):
    base = gitref.write_object({"epoch": 1}, cwd=clone)
    odd = _record_commit(
        clone,
        gitref.encode({"epoch": 2}),
        parent=base if shape == "parent" else None,
        extra=shape == "extra-entry",
    )
    gitref.set_local(REF, odd, cwd=clone)
    assert gitref.read_local(REF, cwd=clone) == (odd, None)
    assert _git(["push", remote, f"{odd}:{REF}"], clone).returncode == 0
    with pytest.raises(ValueError):
        gitref.read_remote(remote, REF, cwd=clone)


def test_contract_a_github_like_remote_refuses_a_cas_over_a_legacy_blob(github_like_remote, clone):
    """Pins why docs/UPGRADING.md says existing blob-valued refs must be converted through the
    REST API first: on such a remote even a correct CAS from the blob is refused."""
    bare = github_like_remote
    # Plant a legacy blob-valued ref directly in the remote (the push itself would be refused).
    blob = subprocess.run(
        ["git", "-C", bare, "hash-object", "-w", "--stdin"],
        input=gitref.encode({"epoch": 8}),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", bare, "update-ref", REF, blob], check=True)
    result = gitref.cas(bare, REF, {"epoch": 9}, expected=blob, cwd=clone)
    assert not result.ok
    assert "rejected" in result.detail
    assert gitref.remote_sha(bare, REF, cwd=clone) == blob
