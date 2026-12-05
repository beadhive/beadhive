"""Port codecs for the two slots the bh-jq2d7v prototype carries across bh-plugin/1.

In the proposal these are generated from per-port wire schemas published with the catalog; here
they are written by hand. Each codec maps the port's real Python types (beadhive_worktrees'
WorktreeSpec / WorktreeHandle / WorktreeRemoved, beadlog_sources' Artifact) to plain JSON and
back, and maps the port's typed errors to a JSON-RPC error whose ``data.kind`` is the error's
identity (ADR Decision 9 rule 2: errors match by type, not message).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from beadhive_worktrees.domain import (
    BindingGap,
    WorktreeHandle,
    WorktreeManagerError,
    WorktreeRemoved,
    WorktreeSpec,
)

WORKTREE_MANAGER_REF = "worktree.manager@1"
PORT_ERROR = -32001


# -- worktree.manager@1 ---------------------------------------------------------------------


def spec_to_json(spec: WorktreeSpec) -> dict[str, Any]:
    return {
        "main": str(spec.main),
        "branch": spec.branch,
        "path": str(spec.path),
        "base": spec.base,
        "identity": spec.identity,
    }


def spec_from_json(raw: dict[str, Any]) -> WorktreeSpec:
    return WorktreeSpec(
        Path(raw["main"]), raw["branch"], Path(raw["path"]), raw["base"], raw["identity"]
    )


def handle_to_json(handle: WorktreeHandle) -> dict[str, Any]:
    return {
        "identity": handle.identity,
        "main": str(handle.main),
        "path": str(handle.path),
        "branch": handle.branch,
        "base": handle.base,
        "bindings": dict(handle.bindings),
    }


def handle_from_json(raw: dict[str, Any]) -> WorktreeHandle:
    return WorktreeHandle(
        raw["identity"],
        Path(raw["main"]),
        Path(raw["path"]),
        raw["branch"],
        raw["base"],
        dict(raw["bindings"]),
    )


def removed_to_json(removed: WorktreeRemoved) -> dict[str, Any]:
    return {
        "handle": handle_to_json(removed.handle),
        "gaps": [
            {"presenter": g.presenter, "action": g.action, "detail": g.detail, "code": g.code}
            for g in removed.gaps
        ],
    }


def removed_from_json(raw: dict[str, Any]) -> WorktreeRemoved:
    return WorktreeRemoved(
        handle_from_json(raw["handle"]),
        tuple(BindingGap(g["presenter"], g["action"], g["detail"], g["code"]) for g in raw["gaps"]),
    )


def error_to_json(exc: BaseException) -> dict[str, Any]:
    """A port error as a JSON-RPC error object; unknown exceptions keep their class name."""

    if isinstance(exc, WorktreeManagerError):
        fields = {"path": str(exc.path), "returncode": exc.returncode, "error": exc.error}
        return {
            "code": PORT_ERROR,
            "message": str(exc),
            "data": {"kind": "WorktreeManagerError", "fields": fields},
        }
    return {"code": PORT_ERROR, "message": str(exc), "data": {"kind": type(exc).__name__}}


def error_from_json(error: dict[str, Any]) -> BaseException:
    data = error.get("data") or {}
    if data.get("kind") == "WorktreeManagerError":
        f = data["fields"]
        return WorktreeManagerError(Path(f["path"]), f["returncode"], f["error"])
    return PluginPortError(data.get("kind", "PluginError"), error.get("message", ""))


class PluginPortError(RuntimeError):
    """A port error kind the host has no local class for; the kind survives as an attribute."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(f"{kind}: {message}")
        self.kind = kind


# Method table for worktree.manager@1: name -> (decode args, encode result).
WORKTREE_MANAGER_METHODS = {
    "create": (lambda a: (spec_from_json(a["spec"]),), handle_to_json),
    "attach": (lambda a: (spec_from_json(a["spec"]),), handle_to_json),
    "remove": (lambda a: (handle_from_json(a["handle"]), bool(a["force"])), removed_to_json),
}
