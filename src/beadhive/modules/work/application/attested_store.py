"""The attested store and the trust reports: where the trust seam's results persist (trust ADR 6c).

Two sibling trees under the hive's ``<git-private>/validation`` root, neither of which any local
reader (``runs/``, ``verdicts/``, ``carried/``, ``advisory/``) ever looks in:

* ``attested/<tree>/<cmd_hash>/<backend>-<run_id>.json`` (``<backend>-<run_id>-finish-exact.json``
  at ``finish-exact``, ``-release-exact`` at ``release-exact``) -- one record per ACCEPTED key
  attestation (section 6c), written only for an ``Accepted`` report.  Beside it the exact bytes
  the verification read: ``.attestation.json`` (the signed subject), ``.sigstore.jsonl`` (the
  bundle) and, when the run had one, ``.junit.xml`` (the merged report it digests).  The record
  keeps the attestation document (the v2 provenance of section 6b), the client's
  :class:`~.trust_policy.Binding`, the column it was accepted at, the ``signature`` and
  ``verification`` objects of section 6c and the sha256 of each retained file.
* ``trust-reports/<tree>/<cmd_hash>/<backend>-<run_id>.json`` -- every other report of a
  ``shadow`` or ``accept`` entry: the result of every check (``shadow`` "verified records with
  all checks").  Never read by a gate.

:class:`AttestedStore` is the recorder ``attest`` writes through and the reader the boundary
read filter re-verifies from (:meth:`AttestedStore.find`).  A record is only ever a candidate:
:meth:`~.trust_policy.ConfiguredTrustPolicy.reverify` decides at every use.

**finish-exact** (trust ADR Amendment S1B, F2).  Every record keeps the column it was accepted
at.  :meth:`AttestedStore.find` given the reader's column compares it: a reader at
``finish-exact`` sees only records accepted at ``finish-exact``, and a reader at any other
column never sees one, even for an equal tree (T_M often equals an already-attested T_C).  A
``finish-exact`` record also keeps the route ledger facts F1 matched (``ledger``), and a shadow
evaluation's report its ``shadow`` facts; neither key is written for any other record.

**release-exact** (trust ADR Amendment RX, R2).  The same rule, with the column a reader asks
for: a reader at ``release-exact`` sees only records accepted at ``release-exact`` (not even a
``finish-exact`` one), and a reader at any other column, ``finish-exact`` included, never sees a
``release-exact`` record.

**Shared results** (trust ADR Amendment PE.3).  A reader whose trust entry sets ``share`` asks
:meth:`AttestedStore.find` with no column, lists the newest trees of a command with
:meth:`AttestedStore.attested_trees` (where to look, never proof) and asks
:meth:`AttestedStore.red_reported` for a remote red this host recorded, in its trust reports
or its advisory records.

Files are written atomically (temp file + rename); a store that cannot be written raises
``OSError`` to the caller, never a silent pass.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from ..contracts.trust_seam import BackendEntry, LedgerFacts
from ..domain.remote_validation import is_name, is_object_id
from .trust_policy import EXACT_COLUMNS, Binding, RetainedMaterial, TrustReport

__all__ = [
    "ATTESTED_DIR",
    "ATTESTED_KIND",
    "RECORD_SCHEMA",
    "TRUST_REPORTS_DIR",
    "AttestedRecord",
    "AttestedStore",
]

ATTESTED_DIR = "attested"
TRUST_REPORTS_DIR = "trust-reports"
#: ``validation_records.ADVISORY_DIR``: read only to refuse a shared result.
ADVISORY_DIR = "advisory"
ATTESTED_KIND = "attested"
TRUST_REPORT_KIND = "trust-report"
RECORD_SCHEMA = 1

_CMD_HASH = re.compile(r"[0-9a-f]{16}")
_SUFFIXES = {
    "attestation": ".attestation.json",
    "bundle": ".sigstore.jsonl",
    "junit": ".junit.xml",
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _json(value: dict) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


@dataclass(frozen=True)
class AttestedRecord:
    """One stored attested record, as read back: its file, document and retained bytes.

    ``boundary`` is the column it was accepted at (``None`` when the record names none) and
    ``ledger`` the route ledger facts a ``finish-exact`` record kept (``None`` otherwise)."""

    path: Path
    record: dict
    entry_name: str
    signed_at: dt.datetime
    binding: Binding
    material: RetainedMaterial
    digests: dict[str, str | None]
    boundary: str | None = None
    ledger: LedgerFacts | None = None


class AttestedStore:
    """The two trees under ``root`` (``<git-private>/validation``); see the module docstring."""

    def __init__(self, root: Path, *, clock: Callable[[], dt.datetime] | None = None) -> None:
        self.root = Path(root)
        self.clock = clock or (lambda: dt.datetime.now(dt.UTC))

    # ---- paths ---------------------------------------------------------------------------

    def _folder(self, kind_dir: str, tree: str, cmd_hash: str) -> Path:
        if not is_object_id(tree) or not _CMD_HASH.fullmatch(cmd_hash):
            raise ValueError("an attested record is keyed by a tree object id and a cmd_hash")
        return self.root / kind_dir / tree / cmd_hash

    @staticmethod
    def _stem(report: TrustReport) -> str:
        """``<entry>-<run>``; a ``finish-exact`` or ``release-exact`` report adds ``-<column>``
        (Amendments S1B and RX), so a record or report of that column never shares a file name
        with another column's.
        Every other stem is unchanged, and readers glob every name, so old files still read."""
        run = report.binding.run_id if report.binding is not None else None
        stem = f"{report.entry.name}-{run if run is not None else 'norun'}"
        return f"{stem}-{report.boundary}" if report.boundary in EXACT_COLUMNS else stem

    # ---- the recorder --------------------------------------------------------------------

    def record(self, report: TrustReport) -> None:
        """``AttestationRecorder``: an accepted report to the attested store, any other report
        of a ``shadow`` / ``accept`` entry to the trust reports."""
        if report.accepted and report.verified is not None and report.material is not None:
            self.write_attested(report)
        else:
            self.write_report(report)

    def write_report(self, report: TrustReport) -> Path:
        path = (
            self._folder(TRUST_REPORTS_DIR, report.tree, report.cmd_hash)
            / f"{self._stem(report)}.json"
        )
        body = {
            "kind": TRUST_REPORT_KIND,
            "schema": RECORD_SCHEMA,
            "entry": _entry_json(report.entry),
            "key": report.key,
            "boundary": report.boundary,
            "tree": report.tree,
            "cmd_hash": report.cmd_hash,
            "mode": report.mode,
            "accepted": report.accepted,
            "reason": report.reason,
            "checks": [check.to_json() for check in report.checks],
            "binding": report.binding.to_json() if report.binding else None,
            "recorded_at": self.clock().isoformat(),
        }
        if report.ledger is not None:
            body["ledger"] = report.ledger.to_json()
        if report.shadow is not None:
            body["shadow"] = report.shadow.to_json()
        if report.remote_red_policy is not None:
            # Amendment RR.2: additive, written only on a decided red refused under fail; the
            # record's schema stays 1 and an older reader ignores the field.
            body["remote_red_policy"] = report.remote_red_policy
        _atomic_write(path, _json(body))
        return path

    def write_attested(self, report: TrustReport) -> Path:
        """Write an ACCEPTED report's record and its retained bytes (section 6c)."""
        verified, material, binding = report.verified, report.material, report.binding
        if not report.accepted or verified is None or material is None or binding is None:
            raise ValueError("only an accepted, verified report is written to the attested store")
        folder = self._folder(ATTESTED_DIR, report.tree, report.cmd_hash)
        stem = self._stem(report)
        files = {
            "attestation": material.attestation,
            "bundle": material.bundle,
            "junit": material.junit,
        }
        for name, data in files.items():
            if data is not None:
                _atomic_write(folder / f"{stem}{_SUFFIXES[name]}", data)
        record = {
            "kind": ATTESTED_KIND,
            "schema": RECORD_SCHEMA,
            "entry": _entry_json(report.entry),
            "key": report.key,
            "tree": report.tree,
            "cmd_hash": report.cmd_hash,
            "boundary": report.boundary,
            "attestation": dict(verified.attestation),
            "binding": binding.to_json(),
            "files": {
                name: (
                    {"file": f"{stem}{_SUFFIXES[name]}", "sha256": _sha256(data)}
                    if data is not None
                    else None
                )
                for name, data in files.items()
            },
            "signature": {
                "format": verified.signature_format,
                "bundle_file": f"{stem}{_SUFFIXES['bundle']}",
                "bundle_sha256": verified.bundle_sha256,
                "rekor_log_index": verified.rekor_log_index,
                "attestation_id": None,
                "trusted_root_sha256": verified.trusted_root_sha256,
                "public_key_sha256": None,
                "signed_at": verified.signed_at.isoformat(),
            },
            "verification": {
                "verifier": verified.verifier,
                "verifier_version": verified.verifier_version,
                "verified_at": self.clock().isoformat(),
                "pins_digest": verified.pins_digest,
            },
            "checks": [check.to_json() for check in report.checks],
        }
        if report.ledger is not None:
            record["ledger"] = report.ledger.to_json()
        path = folder / f"{stem}.json"
        _atomic_write(path, _json(record))
        return path

    # ---- the reader ----------------------------------------------------------------------

    def attested_trees(self, cmd_hash: str) -> list[str]:
        """Trees holding a record file of ``cmd_hash``, newest written first.

        A discovery hint for carry sources (Amendment PE.2), never evidence: it orders by file
        time, reads no record, and every tree it names is read and re-verified by the caller."""
        if not _CMD_HASH.fullmatch(cmd_hash):
            return []
        found: list[tuple[float, str]] = []
        try:
            trees = list((self.root / ATTESTED_DIR).iterdir())
        except OSError:
            return []
        for folder in trees:
            if not is_object_id(folder.name):
                continue
            try:
                times = [
                    path.stat().st_mtime
                    for path in (folder / cmd_hash).glob("*.json")
                    if not path.name.endswith(_SUFFIXES["attestation"])
                ]
            except OSError:
                continue
            if times:
                found.append((max(times), folder.name))
        return [tree for _time, tree in sorted(found, reverse=True)]

    def holds_record(self, tree: str, cmd_hash: str) -> bool:
        """Whether any record file, readable or not, exists for ``(tree, cmd_hash)``."""
        try:
            folder = self._folder(ATTESTED_DIR, tree, cmd_hash)
        except ValueError:
            return False
        return any(
            not path.name.endswith(_SUFFIXES["attestation"]) for path in folder.glob("*.json")
        )

    def red_reported(self, tree: str, cmd_hash: str, key: str) -> str:
        """Why what this host recorded of remote runs bars a shared result of ``key`` at
        ``(tree, cmd_hash)``, or ``""`` (Amendment PE.1).

        Two records are read, neither ever proof: the trust reports of this tree and command
        (the ``green`` check's answer about a read document) and the advisory shard records of
        this tree and key, signed or not, whose command is not recorded.  Any outcome other than
        ``pass`` bars.  A record that cannot be read bars too, naming the file: it may be the
        red.  Both can only cost a run."""
        try:
            reports = self._folder(TRUST_REPORTS_DIR, tree, cmd_hash)
        except ValueError:
            return ""
        for path, report in self._history(reports):
            try:
                if report is None:
                    return f"unreadable trust report {path.relative_to(self.root)}"
                if report["key"] != key:
                    continue
                for check in report["checks"]:
                    # "outcome ..." is the green check's own answer about a read document;
                    # a check that could not be evaluated says so instead.
                    if (
                        check["name"] == "green"
                        and check["ok"] is False
                        and str(check["detail"]).startswith("outcome ")
                    ):
                        return f"a remote red is recorded ({path.relative_to(self.root)})"
            except (KeyError, TypeError):
                return f"unreadable trust report {path.relative_to(self.root)}"
        advisory = self.root / ADVISORY_DIR / tree
        for path, record in self._history(advisory):
            if path != advisory and path.name.rsplit(".shard-", 1)[0] != key:
                continue
            outcome = record.get("outcome") if record is not None else None
            if record is None or record.get("tree") != tree or not isinstance(outcome, str):
                return f"unreadable advisory record {path.relative_to(self.root)}"
            if outcome != "pass":
                return f"a remote red is recorded ({path.relative_to(self.root)})"
        return ""

    @staticmethod
    def _history(folder: Path) -> Iterator[tuple[Path, dict | None]]:
        """``(file, document)`` for each ``*.json`` of a history ``folder``; ``None`` for one
        that cannot be read or is no object, and ``(folder, None)`` for a folder that cannot
        be listed.  A missing folder or a file removed meanwhile is nothing."""
        try:
            paths = sorted(path for path in folder.iterdir() if path.name.endswith(".json"))
        except FileNotFoundError:
            return
        except OSError:
            yield folder, None
            return
        for path in paths:
            try:
                value = json.loads(path.read_bytes())
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                value = None
            yield path, value if isinstance(value, dict) else None

    def find(
        self, tree: str, cmd_hash: str, key: str, *, boundary: str | None = None
    ) -> Iterator[AttestedRecord]:
        """Every readable attested record for ``(tree, cmd_hash)`` naming ``key``, newest first.

        A record that does not parse, names another tree, command or key, has no
        timezone-aware ``signature.signed_at``, or whose retained files are missing is skipped:
        it can never count, and it never stops another record of the key being read.  Reading
        is all this does; whether a record counts is the policy's ``reverify``.

        ``boundary`` is the reader's column (F2, module docstring): given, a record on the other
        side of ``finish-exact`` is skipped.  ``None`` reads every record, as before.
        """
        try:
            folder = self._folder(ATTESTED_DIR, tree, cmd_hash)
        except ValueError:
            return
        if not folder.is_dir():
            return
        found = []
        for path in folder.glob("*.json"):
            if path.name.endswith(_SUFFIXES["attestation"]):
                continue
            read = _read_record(path, tree=tree, cmd_hash=cmd_hash, key=key)
            if read is not None and (boundary is None or _same_side(boundary, read.boundary)):
                found.append(read)
        found.sort(key=lambda r: (r.signed_at, r.path.name))
        yield from reversed(found)


def _same_side(reader: str, recorded: str | None) -> bool:
    """F2: whether a record accepted at ``recorded`` may be read at ``reader`` at all."""
    if reader in EXACT_COLUMNS:
        return recorded == reader  # R2: not even the other exact column's record
    return recorded not in EXACT_COLUMNS


def _entry_json(entry: BackendEntry) -> dict:
    return {"name": entry.name, "type": entry.type, "dispatch_shape": entry.dispatch_shape}


def _read_record(path: Path, *, tree: str, cmd_hash: str, key: str) -> AttestedRecord | None:
    try:
        record = json.loads(path.read_bytes())
        if not (
            isinstance(record, dict)
            and record.get("kind") == ATTESTED_KIND
            and record.get("schema") == RECORD_SCHEMA
            and record.get("tree") == tree
            and record.get("cmd_hash") == cmd_hash
            and record.get("key") == key
        ):
            return None
        name = record["entry"]["name"]
        if not is_name(name):
            return None
        signed_at = _aware(record["signature"]["signed_at"])
        if signed_at is None:
            return None
        binding = Binding.from_json(record["binding"])
        data: dict[str, bytes | None] = {}
        digests: dict[str, str | None] = {}
        for part in ("attestation", "bundle", "junit"):
            entry = record["files"][part]
            if entry is None:
                data[part], digests[part] = None, None
                continue
            file_name = str(entry["file"])
            if "/" in file_name or file_name.startswith("."):
                return None
            data[part] = (path.parent / file_name).read_bytes()
            digests[part] = str(entry["sha256"])
        if data["attestation"] is None or data["bundle"] is None:
            return None
        boundary = record.get("boundary")
        if not isinstance(boundary, str | None):
            return None
        ledger = record.get("ledger")
        facts = LedgerFacts.from_json(ledger) if isinstance(ledger, dict) else None
        return AttestedRecord(
            path=path,
            record=record,
            entry_name=name,
            signed_at=signed_at,
            binding=binding,
            material=RetainedMaterial(
                attestation=data["attestation"], bundle=data["bundle"], junit=data["junit"]
            ),
            digests=digests,
            boundary=boundary,
            ledger=facts,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _aware(value: object) -> dt.datetime | None:
    """``value`` as a timezone-aware instant (RFC 3339 / ISO 8601 text), else ``None``."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(dt.UTC)
