"""Protected Git frame leases; legacy non-frame blob leases remain unchanged."""

from __future__ import annotations

import json
import tempfile

DOMAIN = "beadhive-frame-hive-lease-v1"
DOMAIN_V2 = "beadhive-frame-hive-lease-v2"


def _endpoint(plane, git, error):
    revision, state, policy = plane._read()
    remote = plane._remote(policy)
    origin = git(plane.hq_dir, "remote", "get-url", "origin").strip()
    if origin not in {remote, str(policy["client"]["server_root"])}:
        raise error("HQ origin differs from protected authority endpoint")
    return revision, state, policy, remote


def read(plane, prefix, *, git, error, decode, lease_ref, json_decode, holder_identity=None):
    from . import hq_authority_guard as guard

    revision, state, policy, remote = _endpoint(plane, git, error)
    ref = lease_ref(prefix)
    rows = git(plane.hq_dir, "-c", "protocol.ext.allow=always", "ls-remote", remote, ref)
    if not rows.strip():
        return "", None
    sha = rows.split()[0]
    git(plane.hq_dir, "-c", "protocol.ext.allow=always", "fetch", "--no-tags", remote, sha)
    # Frames cannot trust unsigned legacy records as an intake authorization. A legacy record
    # is a blob (bh before #171) or a parentless commit whose tree is exactly one regular file,
    # guard.LEGACY_RECORD_FILE (bh after #171; gitref.RECORD_FILE). The name comes from the
    # guard, not gitref, so this module adds no import edge to gitref.
    record_file = guard.LEGACY_RECORD_FILE
    legacy_text = None
    kind = git(plane.hq_dir, "cat-file", "-t", sha)
    if kind == "blob":
        legacy_text = git(plane.hq_dir, "cat-file", "-p", sha)
    elif kind != "commit":
        raise error("invalid hive lease carrier")
    elif git(plane.hq_dir, "ls-tree", "--name-only", sha) == record_file:
        if git(plane.hq_dir, "show", "-s", "--format=%P", sha) or not guard.is_record_tree(
            git(plane.hq_dir, "ls-tree", sha), record_file
        ):
            raise error("invalid legacy hive lease carrier")
        if int(git(plane.hq_dir, "cat-file", "-s", f"{sha}:{record_file}")) > 4 * 1024 * 1024:
            raise error("invalid legacy hive lease carrier")
        legacy_text = git(plane.hq_dir, "show", f"{sha}:{record_file}")
    if legacy_text is not None:
        if holder_identity is not None:
            return sha, None
        record = json_decode(legacy_text)
        if plane._read()[0] != revision:
            raise error("authority changed during legacy incumbent read")
        return sha, decode(record)
    if (
        git(plane.hq_dir, "show", "-s", "--format=%P", sha)
        or git(plane.hq_dir, "ls-tree", "--name-only", sha) != "hive-lease.json"
    ):
        raise error("invalid frame hive lease carrier")
    envelope = json.loads(git(plane.hq_dir, "show", f"{sha}:hive-lease.json"))
    authority = envelope.get("authority")
    if not isinstance(authority, dict) or envelope.get("prefix") != prefix:
        raise error("frame hive lease domain mismatch")
    if envelope.get("domain") == DOMAIN:
        if "beadyard_id" in authority:
            raise error("legacy frame hive lease cannot carry beadyard identity")
    elif envelope.get("domain") == DOMAIN_V2:
        from .beadyard_identity import parse_id

        try:
            parse_id(authority["beadyard_id"])
        except (KeyError, ValueError):
            raise error("bound frame hive lease identity invalid") from None
    else:
        raise error("frame hive lease domain mismatch")
    matches = [
        (f, r, False)
        for f, r in guard.records(state)
        if authority == {"frame_id": f, **r["authority"]}
    ]
    if not matches and envelope["domain"] == DOMAIN and state["domain"] == guard.DOMAIN_V2:
        matches = [
            (f, r, True)
            for f, r in guard.records(state)
            if guard.same_incumbent_after_binding(authority, {"frame_id": f, **r["authority"]})
        ]
    if len(matches) != 1:
        raise error("frame hive lease incarnation unavailable")
    _, record, historical = matches[0]
    with tempfile.NamedTemporaryFile(mode="w") as signers:
        signers.write("frame " + record["public_key"] + "\n")
        signers.flush()
        git(plane.hq_dir, "-c", f"gpg.ssh.allowedSignersFile={signers.name}", "verify-commit", sha)
    lease = decode(envelope["lease"])
    if lease.host_id and lease.host_id != record["authority"]["holder_identity"]:
        raise error("frame hive lease holder mismatch")
    if plane._read()[0] != revision:
        raise error("authority changed during hive lease read")
    if holder_identity is not None:
        from .frame_emergency import locally_active

        if guard.emergency_review_required(record) and not locally_active(
            record, prefix, plane.clock()
        ):
            return sha, None
        if historical:
            return sha, None
        hive = policy.get("hive_policies", {}).get(prefix)
        # Trusted mode (bh-mk97e): no policy expiry and no config-head binding; state,
        # cordon and hive scope still hold.
        from .hq_authority_enforce import enforced

        bound = enforced()
        if (
            record["state"] != "active"
            or record["cordoned"]
            or lease.host_id != holder_identity
            or hive is None
            or bound
            and (
                plane.clock() >= hive["valid_until"]
                or record["authority"]["config_revision"] != hive["config_revision"]
            )
        ):
            return sha, None
        # Existing config adapter verifies signatures, generation and rollback witnesses.
        config_head, _, _ = plane.config_store()._read()
        if bound and config_head != hive["config_head"]:
            return sha, None
        guard.requirements(hive["requires"], record["desired"]["caps"])
        expiry = record["authority"]["candidate_expires_at"]
        if expiry is not None and plane.clock() >= expiry:
            return sha, None
        # Closes the bracket over the holder qualification's config read above. An unqualified
        # read has no step after the identical closing read before this block, so it does not
        # repeat it back to back (bh-a6cm3).
        if plane._read()[0] != revision:
            raise error("authority changed during hive lease read")
    return sha, lease


def publish(
    plane,
    prefix,
    lease,
    *,
    expected,
    operation,
    git,
    error,
    decode,
    lease_ref,
    manifest,
    signing_key,
    json_decode,
    json_encode,
    force=False,
):
    revision, state, policy, remote = _endpoint(plane, git, error)
    if force and policy["client"]["role"] != "operator":
        raise error("frame cannot assert operator forced takeover")
    entry = state.get("frames", {}).get(manifest.frame_id, {})
    record = entry.get("active")
    if (
        record is None
        or record["authority"]["holder_identity"] != manifest.host_id
        or record["authority"]["instance_ref"] != manifest.instance_ref
        or record["authority"].get("beadyard_id") != manifest.beadyard_id
    ):
        raise error("frame hive lease requires exact active incarnation")
    if operation != "release":
        from .frame_emergency import cap_lease

        lease = cap_lease(record, prefix, lease, plane.clock())
    data = dict(
        domain=DOMAIN_V2 if manifest.beadyard_id is not None else DOMAIN,
        authority_revision=revision,
        expected_lease_sha=expected,
        operation=operation,
        prefix=prefix,
        authority={"frame_id": manifest.frame_id, **record["authority"]},
        lease=lease.to_record(),
    )
    blob = git(plane.hq_dir, "hash-object", "-w", "--stdin", data=json_encode(data))
    tree = git(plane.hq_dir, "mktree", data=f"100644 blob {blob}\thive-lease.json\n")
    sha = git(
        plane.hq_dir,
        "-c",
        "gpg.format=ssh",
        "-c",
        f"user.signingkey={signing_key}",
        "commit-tree",
        "-S",
        tree,
        data="Frame hive lease\n",
    )
    git(
        plane.hq_dir,
        "-c",
        "protocol.ext.allow=always",
        "push",
        f"--force-with-lease={lease_ref(prefix)}:{expected}",
        remote,
        f"{sha}:{lease_ref(prefix)}",
    )
    if (
        read(
            plane,
            prefix,
            git=git,
            error=error,
            decode=decode,
            lease_ref=lease_ref,
            json_decode=json_decode,
        )[0]
        != sha
    ):
        raise error("frame hive lease publication readback mismatch")
    return sha
