from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.issue import Issue


T = TypeVar("T", bound="AdvanceMoleculeResponse")


@_attrs_define
class AdvanceMoleculeResponse:
    """
    Attributes:
        closed_step (Issue): A tracked work item. Property semantics documented here apply to every schema that repeats
            them below.
        complete (bool): Every step of the molecule is closed; `next_step` is then absent.
        claimed (bool): `next_step` was claimed for `actor`, and is the post-claim row.
        molecule_id (str | Unset): The step's molecule root. ABSENT when the step belongs to no molecule, and then
            nothing else below is set.
        next_step (Issue | Unset): A tracked work item. Property semantics documented here apply to every schema that
            repeats them below.
    """

    closed_step: Issue
    complete: bool
    claimed: bool
    molecule_id: str | Unset = UNSET
    next_step: Issue | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        closed_step = self.closed_step.to_dict()

        complete = self.complete

        claimed = self.claimed

        molecule_id = self.molecule_id

        next_step: dict[str, Any] | Unset = UNSET
        if not isinstance(self.next_step, Unset):
            next_step = self.next_step.to_dict()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "closed_step": closed_step,
                "complete": complete,
                "claimed": claimed,
            }
        )
        if molecule_id is not UNSET:
            field_dict["molecule_id"] = molecule_id
        if next_step is not UNSET:
            field_dict["next_step"] = next_step

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.issue import Issue  # noqa: PLC0415

        d = dict(src_dict)
        closed_step = Issue.from_dict(d.pop("closed_step"))

        complete = d.pop("complete")

        claimed = d.pop("claimed")

        molecule_id = d.pop("molecule_id", UNSET)

        _next_step = d.pop("next_step", UNSET)
        next_step: Issue | Unset
        if isinstance(_next_step, Unset):
            next_step = UNSET
        else:
            next_step = Issue.from_dict(_next_step)

        advance_molecule_response = cls(
            closed_step=closed_step,
            complete=complete,
            claimed=claimed,
            molecule_id=molecule_id,
            next_step=next_step,
        )

        advance_molecule_response.additional_properties = d
        return advance_molecule_response

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
