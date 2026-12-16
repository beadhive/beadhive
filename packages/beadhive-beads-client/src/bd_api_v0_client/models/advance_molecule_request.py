from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from attrs import define as _attrs_define

from ..types import UNSET, Unset

T = TypeVar("T", bound="AdvanceMoleculeRequest")


@_attrs_define
class AdvanceMoleculeRequest:
    """
    Attributes:
        actor (str): Who advances, and with `auto_claim` the claimed step's assignee. `ClaimRequest.actor`'s rules
            exactly.
        auto_claim (bool | Unset): Claim the next ready step for `actor`. Without it the operation writes nothing and
            only names the step. Default: False.
    """

    actor: str
    auto_claim: bool | Unset = False

    def to_dict(self) -> dict[str, Any]:
        actor = self.actor

        auto_claim = self.auto_claim

        field_dict: dict[str, Any] = {}

        field_dict.update(
            {
                "actor": actor,
            }
        )
        if auto_claim is not UNSET:
            field_dict["auto_claim"] = auto_claim

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        actor = d.pop("actor")

        auto_claim = d.pop("auto_claim", UNSET)

        advance_molecule_request = cls(
            actor=actor,
            auto_claim=auto_claim,
        )

        return advance_molecule_request
