from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.heartbeat_issue_request import HeartbeatIssueRequest
from ...models.heartbeat_issue_response import HeartbeatIssueResponse
from ...models.problem import Problem
from ...types import Response


def _get_kwargs(
    id: str,
    *,
    body: HeartbeatIssueRequest,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/v0/beads/issues/{id}:heartbeat".format(
            id=quote(str(id), safe=""),
        ),
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> HeartbeatIssueResponse | Problem | None:
    if response.status_code == 200:
        response_200 = HeartbeatIssueResponse.from_dict(response.json())

        return response_200

    if response.status_code == 400:
        response_400 = Problem.from_dict(response.json())

        return response_400

    if response.status_code == 401:
        response_401 = Problem.from_dict(response.json())

        return response_401

    if response.status_code == 404:
        response_404 = Problem.from_dict(response.json())

        return response_404

    if response.status_code == 409:
        response_409 = Problem.from_dict(response.json())

        return response_409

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
) -> Response[HeartbeatIssueResponse | Problem]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    id: str,
    *,
    client: AuthenticatedClient,
    body: HeartbeatIssueRequest,
) -> Response[HeartbeatIssueResponse | Problem]:
    """Refresh the claim lease on an issue the actor holds

     What `bd heartbeat` spells. It pushes the lease forward by the server's lease TTL and stamps
    `heartbeat_at`, and a refresh writes ONLY the lease. The issue row is untouched: `revision` is NOT
    reminted (a following `expected_version` guard written against the pre-heartbeat revision still
    wins), the versioned-history revision does not advance, `updated_at` does not move, and no event or
    events-journal entry is written (`events.list` / `events.watch` see nothing).

    FENCED ON THE HOLDER AND THE LIVE CLAIM: `actor` must hold the claim, and the issue must be
    `in_progress` under it when the lease is refreshed. A holder that is `in_progress` with no lease row
    (a claim hand-doled through `updateIssue`) is re-armed and reported `rearmed: true`; a refresh of an
    existing lease row never is. A re-arm is recorded as a mutation, a refresh is not: the re-arm
    remints `revision`, moves `updated_at` and records an event (once, so that it collides with a
    release or close racing it rather than leaving a lease on an issue that is no longer claimed); re-
    read the issue before a guarded write after `rearmed: true`. `heartbeat_at` and `lease_expires_at`
    are whole seconds, the values stored. Wisps hold no lease and are refused. Safe to repeat: a repeat
    only moves the expiry forward. The request carries no TTL, as the claim carries none: lease policy
    is the server's, and `lease_expires_at` reports the result so a worker can see its margin.

    There is no `expected_version` member, deliberately: the fence is the holder, and the revision
    changes on unrelated edits by the holder itself, so a revision-fenced heartbeat would fail
    spuriously.

    Available when the server advertises the `issues.heartbeat` capability.

    Args:
        id (str):
        body (HeartbeatIssueRequest):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[HeartbeatIssueResponse | Problem]
    """

    kwargs = _get_kwargs(
        id=id,
        body=body,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    id: str,
    *,
    client: AuthenticatedClient,
    body: HeartbeatIssueRequest,
) -> HeartbeatIssueResponse | Problem | None:
    """Refresh the claim lease on an issue the actor holds

     What `bd heartbeat` spells. It pushes the lease forward by the server's lease TTL and stamps
    `heartbeat_at`, and a refresh writes ONLY the lease. The issue row is untouched: `revision` is NOT
    reminted (a following `expected_version` guard written against the pre-heartbeat revision still
    wins), the versioned-history revision does not advance, `updated_at` does not move, and no event or
    events-journal entry is written (`events.list` / `events.watch` see nothing).

    FENCED ON THE HOLDER AND THE LIVE CLAIM: `actor` must hold the claim, and the issue must be
    `in_progress` under it when the lease is refreshed. A holder that is `in_progress` with no lease row
    (a claim hand-doled through `updateIssue`) is re-armed and reported `rearmed: true`; a refresh of an
    existing lease row never is. A re-arm is recorded as a mutation, a refresh is not: the re-arm
    remints `revision`, moves `updated_at` and records an event (once, so that it collides with a
    release or close racing it rather than leaving a lease on an issue that is no longer claimed); re-
    read the issue before a guarded write after `rearmed: true`. `heartbeat_at` and `lease_expires_at`
    are whole seconds, the values stored. Wisps hold no lease and are refused. Safe to repeat: a repeat
    only moves the expiry forward. The request carries no TTL, as the claim carries none: lease policy
    is the server's, and `lease_expires_at` reports the result so a worker can see its margin.

    There is no `expected_version` member, deliberately: the fence is the holder, and the revision
    changes on unrelated edits by the holder itself, so a revision-fenced heartbeat would fail
    spuriously.

    Available when the server advertises the `issues.heartbeat` capability.

    Args:
        id (str):
        body (HeartbeatIssueRequest):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        HeartbeatIssueResponse | Problem
    """

    return sync_detailed(
        id=id,
        client=client,
        body=body,
    ).parsed


async def asyncio_detailed(
    id: str,
    *,
    client: AuthenticatedClient,
    body: HeartbeatIssueRequest,
) -> Response[HeartbeatIssueResponse | Problem]:
    """Refresh the claim lease on an issue the actor holds

     What `bd heartbeat` spells. It pushes the lease forward by the server's lease TTL and stamps
    `heartbeat_at`, and a refresh writes ONLY the lease. The issue row is untouched: `revision` is NOT
    reminted (a following `expected_version` guard written against the pre-heartbeat revision still
    wins), the versioned-history revision does not advance, `updated_at` does not move, and no event or
    events-journal entry is written (`events.list` / `events.watch` see nothing).

    FENCED ON THE HOLDER AND THE LIVE CLAIM: `actor` must hold the claim, and the issue must be
    `in_progress` under it when the lease is refreshed. A holder that is `in_progress` with no lease row
    (a claim hand-doled through `updateIssue`) is re-armed and reported `rearmed: true`; a refresh of an
    existing lease row never is. A re-arm is recorded as a mutation, a refresh is not: the re-arm
    remints `revision`, moves `updated_at` and records an event (once, so that it collides with a
    release or close racing it rather than leaving a lease on an issue that is no longer claimed); re-
    read the issue before a guarded write after `rearmed: true`. `heartbeat_at` and `lease_expires_at`
    are whole seconds, the values stored. Wisps hold no lease and are refused. Safe to repeat: a repeat
    only moves the expiry forward. The request carries no TTL, as the claim carries none: lease policy
    is the server's, and `lease_expires_at` reports the result so a worker can see its margin.

    There is no `expected_version` member, deliberately: the fence is the holder, and the revision
    changes on unrelated edits by the holder itself, so a revision-fenced heartbeat would fail
    spuriously.

    Available when the server advertises the `issues.heartbeat` capability.

    Args:
        id (str):
        body (HeartbeatIssueRequest):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[HeartbeatIssueResponse | Problem]
    """

    kwargs = _get_kwargs(
        id=id,
        body=body,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    id: str,
    *,
    client: AuthenticatedClient,
    body: HeartbeatIssueRequest,
) -> HeartbeatIssueResponse | Problem | None:
    """Refresh the claim lease on an issue the actor holds

     What `bd heartbeat` spells. It pushes the lease forward by the server's lease TTL and stamps
    `heartbeat_at`, and a refresh writes ONLY the lease. The issue row is untouched: `revision` is NOT
    reminted (a following `expected_version` guard written against the pre-heartbeat revision still
    wins), the versioned-history revision does not advance, `updated_at` does not move, and no event or
    events-journal entry is written (`events.list` / `events.watch` see nothing).

    FENCED ON THE HOLDER AND THE LIVE CLAIM: `actor` must hold the claim, and the issue must be
    `in_progress` under it when the lease is refreshed. A holder that is `in_progress` with no lease row
    (a claim hand-doled through `updateIssue`) is re-armed and reported `rearmed: true`; a refresh of an
    existing lease row never is. A re-arm is recorded as a mutation, a refresh is not: the re-arm
    remints `revision`, moves `updated_at` and records an event (once, so that it collides with a
    release or close racing it rather than leaving a lease on an issue that is no longer claimed); re-
    read the issue before a guarded write after `rearmed: true`. `heartbeat_at` and `lease_expires_at`
    are whole seconds, the values stored. Wisps hold no lease and are refused. Safe to repeat: a repeat
    only moves the expiry forward. The request carries no TTL, as the claim carries none: lease policy
    is the server's, and `lease_expires_at` reports the result so a worker can see its margin.

    There is no `expected_version` member, deliberately: the fence is the holder, and the revision
    changes on unrelated edits by the holder itself, so a revision-fenced heartbeat would fail
    spuriously.

    Available when the server advertises the `issues.heartbeat` capability.

    Args:
        id (str):
        body (HeartbeatIssueRequest):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        HeartbeatIssueResponse | Problem
    """

    return (
        await asyncio_detailed(
            id=id,
            client=client,
            body=body,
        )
    ).parsed
