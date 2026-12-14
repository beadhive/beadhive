from http import HTTPStatus
from typing import Any

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.batch_get_issues_request import BatchGetIssuesRequest
from ...models.batch_get_issues_result import BatchGetIssuesResult
from ...models.problem import Problem
from ...types import Response


def _get_kwargs(
    *,
    body: BatchGetIssuesRequest,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/v0/beads/issues:batchGet",
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> BatchGetIssuesResult | Problem | None:
    if response.status_code == 200:
        response_200 = BatchGetIssuesResult.from_dict(response.json())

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
) -> Response[BatchGetIssuesResult | Problem]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    body: BatchGetIssuesRequest,
) -> Response[BatchGetIssuesResult | Problem]:
    """Read many issues by id in one snapshot

     Reads every issue the request NAMES, hydrated, in ONE snapshot. It is the operation behind
    `issueops.BatchGetter`, and exists because the obvious way to read N issues — `GET
    /v0/beads/issues/{id}` repeated N times — costs N round trips to answer a question a caller already
    knows the shape of: "which of these ids exist, and what do they look like right now."

    A POST rather than a `GET` with a repeated query parameter: the request names up to 1000 ids, which
    does not fit a query string reliably, and `issues:delete` beside it makes the same choice for the
    same reason.

    ## What a miss means

    AN ID THAT NAMES NO STORED ROW IS NOT AN ERROR. It is reported in `missing`, in the order it was
    first named, beside whatever else resolved — the same answer `GET /v0/beads/dependencies` and `GET
    /v0/beads/dependencies:count` give a miss on their own anchors, and the opposite of `GET
    /v0/beads/issues/{id}`, which answers ONE id with the issue or a `404`. There is no `404` on this
    operation: a batch read that discarded the ids that DID resolve because one did not would be
    strictly worse than reporting both.

    DUPLICATES COLLAPSE. A request naming the same id twice gets it back once, in `issues` or in
    `missing`, in the position of its FIRST mention — never both. `issues` and `missing` partition the
    DISTINCT ids the request named; their lengths always sum to that count.

    An empty `ids` is legal and answers with both arrays empty — the same empty-request answer
    `EdgeCountRequest.ids` documents, because "no ids" is a legitimate thing to ask for 0 issues about.

    ## One snapshot

    The existence check and the hydration share ONE transaction, so a response never reports an id
    missing while a concurrent write was creating it, or hands back a row for an id a concurrent write
    had already deleted. Each returned issue carries its current `revision`, so a caller that goes on to
    write one back has the optimistic-concurrency token a lifecycle write wants without a second round
    trip.

    ## No HTTP client leg yet

    This operation ships a server and a library role on every leg (dolt, embedded dolt, the unit-of-work
    provider), but no generated HTTP CLIENT method. A caller on the wrong side of that door reaches it
    through the raw request this document describes rather than through a typed client call, until the
    client generator lands.

    Args:
        body (BatchGetIssuesRequest): Which issues to read, in one snapshot. There is no predicate
            here — the caller already knows the ids — which is `DeleteIssuesRequest`'s own reason for
            carrying none.

            `additionalProperties: false`, so an unknown member is a `400` naming the member.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[BatchGetIssuesResult | Problem]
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
    body: BatchGetIssuesRequest,
) -> BatchGetIssuesResult | Problem | None:
    """Read many issues by id in one snapshot

     Reads every issue the request NAMES, hydrated, in ONE snapshot. It is the operation behind
    `issueops.BatchGetter`, and exists because the obvious way to read N issues — `GET
    /v0/beads/issues/{id}` repeated N times — costs N round trips to answer a question a caller already
    knows the shape of: "which of these ids exist, and what do they look like right now."

    A POST rather than a `GET` with a repeated query parameter: the request names up to 1000 ids, which
    does not fit a query string reliably, and `issues:delete` beside it makes the same choice for the
    same reason.

    ## What a miss means

    AN ID THAT NAMES NO STORED ROW IS NOT AN ERROR. It is reported in `missing`, in the order it was
    first named, beside whatever else resolved — the same answer `GET /v0/beads/dependencies` and `GET
    /v0/beads/dependencies:count` give a miss on their own anchors, and the opposite of `GET
    /v0/beads/issues/{id}`, which answers ONE id with the issue or a `404`. There is no `404` on this
    operation: a batch read that discarded the ids that DID resolve because one did not would be
    strictly worse than reporting both.

    DUPLICATES COLLAPSE. A request naming the same id twice gets it back once, in `issues` or in
    `missing`, in the position of its FIRST mention — never both. `issues` and `missing` partition the
    DISTINCT ids the request named; their lengths always sum to that count.

    An empty `ids` is legal and answers with both arrays empty — the same empty-request answer
    `EdgeCountRequest.ids` documents, because "no ids" is a legitimate thing to ask for 0 issues about.

    ## One snapshot

    The existence check and the hydration share ONE transaction, so a response never reports an id
    missing while a concurrent write was creating it, or hands back a row for an id a concurrent write
    had already deleted. Each returned issue carries its current `revision`, so a caller that goes on to
    write one back has the optimistic-concurrency token a lifecycle write wants without a second round
    trip.

    ## No HTTP client leg yet

    This operation ships a server and a library role on every leg (dolt, embedded dolt, the unit-of-work
    provider), but no generated HTTP CLIENT method. A caller on the wrong side of that door reaches it
    through the raw request this document describes rather than through a typed client call, until the
    client generator lands.

    Args:
        body (BatchGetIssuesRequest): Which issues to read, in one snapshot. There is no predicate
            here — the caller already knows the ids — which is `DeleteIssuesRequest`'s own reason for
            carrying none.

            `additionalProperties: false`, so an unknown member is a `400` naming the member.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        BatchGetIssuesResult | Problem
    """

    return sync_detailed(
        client=client,
        body=body,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    body: BatchGetIssuesRequest,
) -> Response[BatchGetIssuesResult | Problem]:
    """Read many issues by id in one snapshot

     Reads every issue the request NAMES, hydrated, in ONE snapshot. It is the operation behind
    `issueops.BatchGetter`, and exists because the obvious way to read N issues — `GET
    /v0/beads/issues/{id}` repeated N times — costs N round trips to answer a question a caller already
    knows the shape of: "which of these ids exist, and what do they look like right now."

    A POST rather than a `GET` with a repeated query parameter: the request names up to 1000 ids, which
    does not fit a query string reliably, and `issues:delete` beside it makes the same choice for the
    same reason.

    ## What a miss means

    AN ID THAT NAMES NO STORED ROW IS NOT AN ERROR. It is reported in `missing`, in the order it was
    first named, beside whatever else resolved — the same answer `GET /v0/beads/dependencies` and `GET
    /v0/beads/dependencies:count` give a miss on their own anchors, and the opposite of `GET
    /v0/beads/issues/{id}`, which answers ONE id with the issue or a `404`. There is no `404` on this
    operation: a batch read that discarded the ids that DID resolve because one did not would be
    strictly worse than reporting both.

    DUPLICATES COLLAPSE. A request naming the same id twice gets it back once, in `issues` or in
    `missing`, in the position of its FIRST mention — never both. `issues` and `missing` partition the
    DISTINCT ids the request named; their lengths always sum to that count.

    An empty `ids` is legal and answers with both arrays empty — the same empty-request answer
    `EdgeCountRequest.ids` documents, because "no ids" is a legitimate thing to ask for 0 issues about.

    ## One snapshot

    The existence check and the hydration share ONE transaction, so a response never reports an id
    missing while a concurrent write was creating it, or hands back a row for an id a concurrent write
    had already deleted. Each returned issue carries its current `revision`, so a caller that goes on to
    write one back has the optimistic-concurrency token a lifecycle write wants without a second round
    trip.

    ## No HTTP client leg yet

    This operation ships a server and a library role on every leg (dolt, embedded dolt, the unit-of-work
    provider), but no generated HTTP CLIENT method. A caller on the wrong side of that door reaches it
    through the raw request this document describes rather than through a typed client call, until the
    client generator lands.

    Args:
        body (BatchGetIssuesRequest): Which issues to read, in one snapshot. There is no predicate
            here — the caller already knows the ids — which is `DeleteIssuesRequest`'s own reason for
            carrying none.

            `additionalProperties: false`, so an unknown member is a `400` naming the member.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[BatchGetIssuesResult | Problem]
    """

    kwargs = _get_kwargs(
        body=body,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    body: BatchGetIssuesRequest,
) -> BatchGetIssuesResult | Problem | None:
    """Read many issues by id in one snapshot

     Reads every issue the request NAMES, hydrated, in ONE snapshot. It is the operation behind
    `issueops.BatchGetter`, and exists because the obvious way to read N issues — `GET
    /v0/beads/issues/{id}` repeated N times — costs N round trips to answer a question a caller already
    knows the shape of: "which of these ids exist, and what do they look like right now."

    A POST rather than a `GET` with a repeated query parameter: the request names up to 1000 ids, which
    does not fit a query string reliably, and `issues:delete` beside it makes the same choice for the
    same reason.

    ## What a miss means

    AN ID THAT NAMES NO STORED ROW IS NOT AN ERROR. It is reported in `missing`, in the order it was
    first named, beside whatever else resolved — the same answer `GET /v0/beads/dependencies` and `GET
    /v0/beads/dependencies:count` give a miss on their own anchors, and the opposite of `GET
    /v0/beads/issues/{id}`, which answers ONE id with the issue or a `404`. There is no `404` on this
    operation: a batch read that discarded the ids that DID resolve because one did not would be
    strictly worse than reporting both.

    DUPLICATES COLLAPSE. A request naming the same id twice gets it back once, in `issues` or in
    `missing`, in the position of its FIRST mention — never both. `issues` and `missing` partition the
    DISTINCT ids the request named; their lengths always sum to that count.

    An empty `ids` is legal and answers with both arrays empty — the same empty-request answer
    `EdgeCountRequest.ids` documents, because "no ids" is a legitimate thing to ask for 0 issues about.

    ## One snapshot

    The existence check and the hydration share ONE transaction, so a response never reports an id
    missing while a concurrent write was creating it, or hands back a row for an id a concurrent write
    had already deleted. Each returned issue carries its current `revision`, so a caller that goes on to
    write one back has the optimistic-concurrency token a lifecycle write wants without a second round
    trip.

    ## No HTTP client leg yet

    This operation ships a server and a library role on every leg (dolt, embedded dolt, the unit-of-work
    provider), but no generated HTTP CLIENT method. A caller on the wrong side of that door reaches it
    through the raw request this document describes rather than through a typed client call, until the
    client generator lands.

    Args:
        body (BatchGetIssuesRequest): Which issues to read, in one snapshot. There is no predicate
            here — the caller already knows the ids — which is `DeleteIssuesRequest`'s own reason for
            carrying none.

            `additionalProperties: false`, so an unknown member is a `400` naming the member.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        BatchGetIssuesResult | Problem
    """

    return (
        await asyncio_detailed(
            client=client,
            body=body,
        )
    ).parsed
