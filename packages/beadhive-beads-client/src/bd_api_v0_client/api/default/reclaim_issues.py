from http import HTTPStatus
from typing import Any

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.problem import Problem
from ...models.reclaim_issues_request import ReclaimIssuesRequest
from ...models.reclaim_issues_result import ReclaimIssuesResult
from ...types import Response


def _get_kwargs(
    *,
    body: ReclaimIssuesRequest,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/v0/beads/issues:reclaim",
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> Problem | ReclaimIssuesResult | None:
    if response.status_code == 200:
        response_200 = ReclaimIssuesResult.from_dict(response.json())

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
) -> Response[Problem | ReclaimIssuesResult]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    body: ReclaimIssuesRequest,
) -> Response[Problem | ReclaimIssuesResult]:
    """Revert stale leases back to ready

     Reverts every in-progress issue whose LEASE has gone stale back to ready: the lease row is deleted,
    `status` becomes `open`, the assignee and `started_at` are cleared, and a recovery event naming the
    former holder is recorded. It is the operation behind `issueops.LeaseReclaimer` and `bd reclaim`,
    and the caller it is for is a CLOCK — a supervisor reaping the work of workers that died without
    releasing it — rather than the worker that held the claim, which releases its own with `POST
    /v0/beads/issues/{id}:release`.

    A lease is stale when its expiry is more than `older_than_seconds` in the past. A lease a worker is
    still heartbeating is never eligible, whatever the request names.

    ## Scope narrows, never widens

    Every scope member narrows the sweep and they AND-combine: `ids`, `assignees`, `labels` (all of
    them), `labels_any` (at least one) and `exclude_labels` (none of them). A request with no scope
    member sweeps every stale lease this server granted. `any_replica` is the one member that WIDENS: it
    disarms the granting-replica guard, so a lease another replica granted is reverted too. It is an
    operator escape hatch for a replica that is gone for good, never a normal setting.

    AN ID THAT IS NOT A STALE LEASE IS NOT AN ERROR. An id naming no row, or a row whose lease is live,
    or a row nobody holds, is simply absent from `reclaimed`; scoping by id narrows a sweep, it does not
    assert that every named id was reclaimable. There is no `404` on this operation.

    ## A new revision per reverted row

    Every reverted row's `revision` is minted fresh by the revert, and each entry of `reclaimed` carries
    it. A holder that wakes up after its lease was reclaimed and writes with the revision its claim
    handed it gets `412 precondition_failed`, so it cannot land over work another worker may already
    have taken.

    The whole sweep is ONE transaction. A lease a heartbeat rescues between the snapshot that found it
    and its row's revert is skipped, not reported.

    Available when the server advertises the `issues.reclaim` capability.

    Args:
        body (ReclaimIssuesRequest): One sweep of stale leases. Every member but `actor` is
            optional, and every scope member NARROWS the sweep; see the operation.

            `additionalProperties: false`, so an unknown member is a `400` naming the member — a
            narrowing term this server silently ignored would widen what is reverted.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Problem | ReclaimIssuesResult]
    """

    kwargs = _get_kwargs(
        body=body,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    *,
    client: AuthenticatedClient,
    body: ReclaimIssuesRequest,
) -> Problem | ReclaimIssuesResult | None:
    """Revert stale leases back to ready

     Reverts every in-progress issue whose LEASE has gone stale back to ready: the lease row is deleted,
    `status` becomes `open`, the assignee and `started_at` are cleared, and a recovery event naming the
    former holder is recorded. It is the operation behind `issueops.LeaseReclaimer` and `bd reclaim`,
    and the caller it is for is a CLOCK — a supervisor reaping the work of workers that died without
    releasing it — rather than the worker that held the claim, which releases its own with `POST
    /v0/beads/issues/{id}:release`.

    A lease is stale when its expiry is more than `older_than_seconds` in the past. A lease a worker is
    still heartbeating is never eligible, whatever the request names.

    ## Scope narrows, never widens

    Every scope member narrows the sweep and they AND-combine: `ids`, `assignees`, `labels` (all of
    them), `labels_any` (at least one) and `exclude_labels` (none of them). A request with no scope
    member sweeps every stale lease this server granted. `any_replica` is the one member that WIDENS: it
    disarms the granting-replica guard, so a lease another replica granted is reverted too. It is an
    operator escape hatch for a replica that is gone for good, never a normal setting.

    AN ID THAT IS NOT A STALE LEASE IS NOT AN ERROR. An id naming no row, or a row whose lease is live,
    or a row nobody holds, is simply absent from `reclaimed`; scoping by id narrows a sweep, it does not
    assert that every named id was reclaimable. There is no `404` on this operation.

    ## A new revision per reverted row

    Every reverted row's `revision` is minted fresh by the revert, and each entry of `reclaimed` carries
    it. A holder that wakes up after its lease was reclaimed and writes with the revision its claim
    handed it gets `412 precondition_failed`, so it cannot land over work another worker may already
    have taken.

    The whole sweep is ONE transaction. A lease a heartbeat rescues between the snapshot that found it
    and its row's revert is skipped, not reported.

    Available when the server advertises the `issues.reclaim` capability.

    Args:
        body (ReclaimIssuesRequest): One sweep of stale leases. Every member but `actor` is
            optional, and every scope member NARROWS the sweep; see the operation.

            `additionalProperties: false`, so an unknown member is a `400` naming the member — a
            narrowing term this server silently ignored would widen what is reverted.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Problem | ReclaimIssuesResult
    """

    return sync_detailed(
        client=client,
        body=body,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    body: ReclaimIssuesRequest,
) -> Response[Problem | ReclaimIssuesResult]:
    """Revert stale leases back to ready

     Reverts every in-progress issue whose LEASE has gone stale back to ready: the lease row is deleted,
    `status` becomes `open`, the assignee and `started_at` are cleared, and a recovery event naming the
    former holder is recorded. It is the operation behind `issueops.LeaseReclaimer` and `bd reclaim`,
    and the caller it is for is a CLOCK — a supervisor reaping the work of workers that died without
    releasing it — rather than the worker that held the claim, which releases its own with `POST
    /v0/beads/issues/{id}:release`.

    A lease is stale when its expiry is more than `older_than_seconds` in the past. A lease a worker is
    still heartbeating is never eligible, whatever the request names.

    ## Scope narrows, never widens

    Every scope member narrows the sweep and they AND-combine: `ids`, `assignees`, `labels` (all of
    them), `labels_any` (at least one) and `exclude_labels` (none of them). A request with no scope
    member sweeps every stale lease this server granted. `any_replica` is the one member that WIDENS: it
    disarms the granting-replica guard, so a lease another replica granted is reverted too. It is an
    operator escape hatch for a replica that is gone for good, never a normal setting.

    AN ID THAT IS NOT A STALE LEASE IS NOT AN ERROR. An id naming no row, or a row whose lease is live,
    or a row nobody holds, is simply absent from `reclaimed`; scoping by id narrows a sweep, it does not
    assert that every named id was reclaimable. There is no `404` on this operation.

    ## A new revision per reverted row

    Every reverted row's `revision` is minted fresh by the revert, and each entry of `reclaimed` carries
    it. A holder that wakes up after its lease was reclaimed and writes with the revision its claim
    handed it gets `412 precondition_failed`, so it cannot land over work another worker may already
    have taken.

    The whole sweep is ONE transaction. A lease a heartbeat rescues between the snapshot that found it
    and its row's revert is skipped, not reported.

    Available when the server advertises the `issues.reclaim` capability.

    Args:
        body (ReclaimIssuesRequest): One sweep of stale leases. Every member but `actor` is
            optional, and every scope member NARROWS the sweep; see the operation.

            `additionalProperties: false`, so an unknown member is a `400` naming the member — a
            narrowing term this server silently ignored would widen what is reverted.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[Problem | ReclaimIssuesResult]
    """

    kwargs = _get_kwargs(
        body=body,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    body: ReclaimIssuesRequest,
) -> Problem | ReclaimIssuesResult | None:
    """Revert stale leases back to ready

     Reverts every in-progress issue whose LEASE has gone stale back to ready: the lease row is deleted,
    `status` becomes `open`, the assignee and `started_at` are cleared, and a recovery event naming the
    former holder is recorded. It is the operation behind `issueops.LeaseReclaimer` and `bd reclaim`,
    and the caller it is for is a CLOCK — a supervisor reaping the work of workers that died without
    releasing it — rather than the worker that held the claim, which releases its own with `POST
    /v0/beads/issues/{id}:release`.

    A lease is stale when its expiry is more than `older_than_seconds` in the past. A lease a worker is
    still heartbeating is never eligible, whatever the request names.

    ## Scope narrows, never widens

    Every scope member narrows the sweep and they AND-combine: `ids`, `assignees`, `labels` (all of
    them), `labels_any` (at least one) and `exclude_labels` (none of them). A request with no scope
    member sweeps every stale lease this server granted. `any_replica` is the one member that WIDENS: it
    disarms the granting-replica guard, so a lease another replica granted is reverted too. It is an
    operator escape hatch for a replica that is gone for good, never a normal setting.

    AN ID THAT IS NOT A STALE LEASE IS NOT AN ERROR. An id naming no row, or a row whose lease is live,
    or a row nobody holds, is simply absent from `reclaimed`; scoping by id narrows a sweep, it does not
    assert that every named id was reclaimable. There is no `404` on this operation.

    ## A new revision per reverted row

    Every reverted row's `revision` is minted fresh by the revert, and each entry of `reclaimed` carries
    it. A holder that wakes up after its lease was reclaimed and writes with the revision its claim
    handed it gets `412 precondition_failed`, so it cannot land over work another worker may already
    have taken.

    The whole sweep is ONE transaction. A lease a heartbeat rescues between the snapshot that found it
    and its row's revert is skipped, not reported.

    Available when the server advertises the `issues.reclaim` capability.

    Args:
        body (ReclaimIssuesRequest): One sweep of stale leases. Every member but `actor` is
            optional, and every scope member NARROWS the sweep; see the operation.

            `additionalProperties: false`, so an unknown member is a `400` naming the member — a
            narrowing term this server silently ignored would widen what is reverted.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Problem | ReclaimIssuesResult
    """

    return (
        await asyncio_detailed(
            client=client,
            body=body,
        )
    ).parsed
