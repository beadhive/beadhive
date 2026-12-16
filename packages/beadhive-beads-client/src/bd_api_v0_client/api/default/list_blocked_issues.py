from http import HTTPStatus
from typing import Any

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.blocked_page import BlockedPage
from ...models.problem import Problem
from ...types import UNSET, Response, Unset


def _get_kwargs(
    *,
    parent: str | Unset = UNSET,
    label: list[str] | Unset = UNSET,
    label_any: list[str] | Unset = UNSET,
    exclude_label: list[str] | Unset = UNSET,
) -> dict[str, Any]:

    params: dict[str, Any] = {}

    params["parent"] = parent

    json_label: list[str] | Unset = UNSET
    if not isinstance(label, Unset):
        json_label = label

    params["label"] = json_label

    json_label_any: list[str] | Unset = UNSET
    if not isinstance(label_any, Unset):
        json_label_any = label_any

    params["label_any"] = json_label_any

    json_exclude_label: list[str] | Unset = UNSET
    if not isinstance(exclude_label, Unset):
        json_exclude_label = exclude_label

    params["exclude_label"] = json_exclude_label

    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}

    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/v0/beads/blocked",
        "params": params,
    }

    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> BlockedPage | Problem | None:
    if response.status_code == 200:
        response_200 = BlockedPage.from_dict(response.json())

        return response_200

    if response.status_code == 400:
        response_400 = Problem.from_dict(response.json())

        return response_400

    if response.status_code == 401:
        response_401 = Problem.from_dict(response.json())

        return response_401

    if response.status_code == 500:
        response_500 = Problem.from_dict(response.json())

        return response_500

    if response.status_code == 503:
        response_503 = Problem.from_dict(response.json())

        return response_503

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> Response[BlockedPage | Problem]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    parent: str | Unset = UNSET,
    label: list[str] | Unset = UNSET,
    label_any: list[str] | Unset = UNSET,
    exclude_label: list[str] | Unset = UNSET,
) -> Response[BlockedPage | Problem]:
    """List blocked issues

     The blocked issues, each with the blockers bd names for it: what `bd blocked --json` prints, from
    the same role (`issueops.BlockedLister`). Items are `BlockedIssue`, the element type that command
    emits, so the two surfaces carry one shape.

    THE SET IS SEEDED FROM THE STORED, TRANSITIVE `is_blocked` FLAG on both planes (durable and
    ephemeral), with closed and pinned-status rows excluded and NO type exclusions, then NARROWED to
    rows bd can name a blocker for: an active `blocks`, `waits-for` or `conditional-blocks` target
    resident in this workspace that is neither closed nor pinned, else the parent. A row whose flag is
    set but which has neither is not listed. Where the server applies the external-dependency policy
    (`policy.external_dependencies`), an unsatisfied `external:` blocker is added to the row's
    `blocked_by`, and a row blocked only by such refs (neither closed nor pinned) is listed too,
    narrowed by the same `parent` and label filters as every other row.

    Ordered by priority ascending, then `created_at` descending, then id.

    THERE IS NO `limit` AND NO CURSOR, like the local command, and `has_more` is therefore always false
    in v0. The whole listing is one response body, and this server bounds it by nothing but the blocked
    set itself, so a client's own response-size limit is the effective bound (bd's HTTP client refuses a
    body over 32 MiB, loudly, rather than reading part of it). A client MUST refuse an answer with
    `has_more` true rather than treat it as the whole listing: a later server may bound the answer and
    say so there, and with no cursor there is nothing to page with. Available when the server advertises
    `blocked.list`.

    Args:
        parent (str | Unset):
        label (list[str] | Unset):
        label_any (list[str] | Unset):
        exclude_label (list[str] | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[BlockedPage | Problem]
    """

    kwargs = _get_kwargs(
        parent=parent,
        label=label,
        label_any=label_any,
        exclude_label=exclude_label,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    *,
    client: AuthenticatedClient,
    parent: str | Unset = UNSET,
    label: list[str] | Unset = UNSET,
    label_any: list[str] | Unset = UNSET,
    exclude_label: list[str] | Unset = UNSET,
) -> BlockedPage | Problem | None:
    """List blocked issues

     The blocked issues, each with the blockers bd names for it: what `bd blocked --json` prints, from
    the same role (`issueops.BlockedLister`). Items are `BlockedIssue`, the element type that command
    emits, so the two surfaces carry one shape.

    THE SET IS SEEDED FROM THE STORED, TRANSITIVE `is_blocked` FLAG on both planes (durable and
    ephemeral), with closed and pinned-status rows excluded and NO type exclusions, then NARROWED to
    rows bd can name a blocker for: an active `blocks`, `waits-for` or `conditional-blocks` target
    resident in this workspace that is neither closed nor pinned, else the parent. A row whose flag is
    set but which has neither is not listed. Where the server applies the external-dependency policy
    (`policy.external_dependencies`), an unsatisfied `external:` blocker is added to the row's
    `blocked_by`, and a row blocked only by such refs (neither closed nor pinned) is listed too,
    narrowed by the same `parent` and label filters as every other row.

    Ordered by priority ascending, then `created_at` descending, then id.

    THERE IS NO `limit` AND NO CURSOR, like the local command, and `has_more` is therefore always false
    in v0. The whole listing is one response body, and this server bounds it by nothing but the blocked
    set itself, so a client's own response-size limit is the effective bound (bd's HTTP client refuses a
    body over 32 MiB, loudly, rather than reading part of it). A client MUST refuse an answer with
    `has_more` true rather than treat it as the whole listing: a later server may bound the answer and
    say so there, and with no cursor there is nothing to page with. Available when the server advertises
    `blocked.list`.

    Args:
        parent (str | Unset):
        label (list[str] | Unset):
        label_any (list[str] | Unset):
        exclude_label (list[str] | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        BlockedPage | Problem
    """

    return sync_detailed(
        client=client,
        parent=parent,
        label=label,
        label_any=label_any,
        exclude_label=exclude_label,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    parent: str | Unset = UNSET,
    label: list[str] | Unset = UNSET,
    label_any: list[str] | Unset = UNSET,
    exclude_label: list[str] | Unset = UNSET,
) -> Response[BlockedPage | Problem]:
    """List blocked issues

     The blocked issues, each with the blockers bd names for it: what `bd blocked --json` prints, from
    the same role (`issueops.BlockedLister`). Items are `BlockedIssue`, the element type that command
    emits, so the two surfaces carry one shape.

    THE SET IS SEEDED FROM THE STORED, TRANSITIVE `is_blocked` FLAG on both planes (durable and
    ephemeral), with closed and pinned-status rows excluded and NO type exclusions, then NARROWED to
    rows bd can name a blocker for: an active `blocks`, `waits-for` or `conditional-blocks` target
    resident in this workspace that is neither closed nor pinned, else the parent. A row whose flag is
    set but which has neither is not listed. Where the server applies the external-dependency policy
    (`policy.external_dependencies`), an unsatisfied `external:` blocker is added to the row's
    `blocked_by`, and a row blocked only by such refs (neither closed nor pinned) is listed too,
    narrowed by the same `parent` and label filters as every other row.

    Ordered by priority ascending, then `created_at` descending, then id.

    THERE IS NO `limit` AND NO CURSOR, like the local command, and `has_more` is therefore always false
    in v0. The whole listing is one response body, and this server bounds it by nothing but the blocked
    set itself, so a client's own response-size limit is the effective bound (bd's HTTP client refuses a
    body over 32 MiB, loudly, rather than reading part of it). A client MUST refuse an answer with
    `has_more` true rather than treat it as the whole listing: a later server may bound the answer and
    say so there, and with no cursor there is nothing to page with. Available when the server advertises
    `blocked.list`.

    Args:
        parent (str | Unset):
        label (list[str] | Unset):
        label_any (list[str] | Unset):
        exclude_label (list[str] | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[BlockedPage | Problem]
    """

    kwargs = _get_kwargs(
        parent=parent,
        label=label,
        label_any=label_any,
        exclude_label=exclude_label,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    parent: str | Unset = UNSET,
    label: list[str] | Unset = UNSET,
    label_any: list[str] | Unset = UNSET,
    exclude_label: list[str] | Unset = UNSET,
) -> BlockedPage | Problem | None:
    """List blocked issues

     The blocked issues, each with the blockers bd names for it: what `bd blocked --json` prints, from
    the same role (`issueops.BlockedLister`). Items are `BlockedIssue`, the element type that command
    emits, so the two surfaces carry one shape.

    THE SET IS SEEDED FROM THE STORED, TRANSITIVE `is_blocked` FLAG on both planes (durable and
    ephemeral), with closed and pinned-status rows excluded and NO type exclusions, then NARROWED to
    rows bd can name a blocker for: an active `blocks`, `waits-for` or `conditional-blocks` target
    resident in this workspace that is neither closed nor pinned, else the parent. A row whose flag is
    set but which has neither is not listed. Where the server applies the external-dependency policy
    (`policy.external_dependencies`), an unsatisfied `external:` blocker is added to the row's
    `blocked_by`, and a row blocked only by such refs (neither closed nor pinned) is listed too,
    narrowed by the same `parent` and label filters as every other row.

    Ordered by priority ascending, then `created_at` descending, then id.

    THERE IS NO `limit` AND NO CURSOR, like the local command, and `has_more` is therefore always false
    in v0. The whole listing is one response body, and this server bounds it by nothing but the blocked
    set itself, so a client's own response-size limit is the effective bound (bd's HTTP client refuses a
    body over 32 MiB, loudly, rather than reading part of it). A client MUST refuse an answer with
    `has_more` true rather than treat it as the whole listing: a later server may bound the answer and
    say so there, and with no cursor there is nothing to page with. Available when the server advertises
    `blocked.list`.

    Args:
        parent (str | Unset):
        label (list[str] | Unset):
        label_any (list[str] | Unset):
        exclude_label (list[str] | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        BlockedPage | Problem
    """

    return (
        await asyncio_detailed(
            client=client,
            parent=parent,
            label=label,
            label_any=label_any,
            exclude_label=exclude_label,
        )
    ).parsed
