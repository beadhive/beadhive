from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define

T = TypeVar("T", bound="BatchGetIssuesRequest")


@_attrs_define
class BatchGetIssuesRequest:
    """Which issues to read, in one snapshot. There is no predicate here — the caller already knows the ids — which is
    `DeleteIssuesRequest`'s own reason for carrying none.

    `additionalProperties: false`, so an unknown member is a `400` naming the member.

        Attributes:
            ids (list[str]): The issues to read, exact ids, in either plane. DUPLICATES COLLAPSE: a repeated id is answered
                once, in the position of its first mention. An EMPTY array is legal and answers with both `issues` and `missing`
                empty — it is not refused the way `DeleteIssuesRequest.ids` refuses one, because a read that found nothing to
                read is not a mistake the way a delete that erased nothing usually is.

                The cap is on the REQUEST, counted before deduplication: a caller sending 1500 mentions of 3 distinct ids still
                names a request this operation refuses, because the obligation the cap bounds is reading the request apart, not
                reading the rows it resolves to.
    """

    ids: list[str]

    def to_dict(self) -> dict[str, Any]:
        ids = self.ids

        field_dict: dict[str, Any] = {}

        field_dict.update(
            {
                "ids": ids,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        ids = cast(list[str], d.pop("ids"))

        batch_get_issues_request = cls(
            ids=ids,
        )

        return batch_get_issues_request
