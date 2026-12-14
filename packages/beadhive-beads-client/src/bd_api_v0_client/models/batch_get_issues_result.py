from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.batch_get_issue import BatchGetIssue


T = TypeVar("T", bound="BatchGetIssuesResult")


@_attrs_define
class BatchGetIssuesResult:
    """The issues that resolved, hydrated, plus the ids that did not — both read from the SAME snapshot. Never a `404`: an
    id naming no stored row is reported in `missing`, not refused, the same set-read answer `DependencyEdges` and
    `EdgeCounts` give.

        Attributes:
            issues (list[BatchGetIssue]): One entry per requested id that resolved, in the REQUEST's order (the caller's
                first mention of each distinct id), never the storage engine's natural order. Each issue carries its current
                `revision`, so a caller that goes on to write one back has the optimistic-concurrency token a lifecycle write
                wants without a second round trip. Empty array (never null) when nothing resolved.

                HYDRATION IS LABELS ONLY: no dependencies, dependents or comments — use `GET /v0/beads/issues/{id}`
                (`IssueDetails`) for those.
            missing (list[str]): The requested ids that resolved to no stored row, in the same first-mention order as the
                request. An id here contributes no entry to `issues`, and the two arrays' lengths always sum to the number of
                DISTINCT ids the request named. Empty array (never null) when every named id resolved.
    """

    issues: list[BatchGetIssue]
    missing: list[str]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        issues = []
        for issues_item_data in self.issues:
            issues_item = issues_item_data.to_dict()
            issues.append(issues_item)

        missing = self.missing

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "issues": issues,
                "missing": missing,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.batch_get_issue import BatchGetIssue  # noqa: PLC0415

        d = dict(src_dict)
        issues = []
        _issues = d.pop("issues")
        for issues_item_data in _issues:
            issues_item = BatchGetIssue.from_dict(issues_item_data)

            issues.append(issues_item)

        missing = cast(list[str], d.pop("missing"))

        batch_get_issues_result = cls(
            issues=issues,
            missing=missing,
        )

        batch_get_issues_result.additional_properties = d
        return batch_get_issues_result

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
