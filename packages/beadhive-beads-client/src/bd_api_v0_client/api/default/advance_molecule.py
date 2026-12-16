from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import httpx

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.advance_molecule_request import AdvanceMoleculeRequest
from ...models.advance_molecule_response import AdvanceMoleculeResponse
from ...models.problem import Problem
from ...types import Response


def _get_kwargs(
    id: str,
    *,
    body: AdvanceMoleculeRequest,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/v0/beads/issues/{id}:advanceMolecule".format(
            id=quote(str(id), safe=""),
        ),
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx.Response
) -> AdvanceMoleculeResponse | Problem | None:
    if response.status_code == 200:
        response_200 = AdvanceMoleculeResponse.from_dict(response.json())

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
) -> Response[AdvanceMoleculeResponse | Problem]:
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
    body: AdvanceMoleculeRequest,
) -> Response[AdvanceMoleculeResponse | Problem]:
    """Advance a molecule to its next ready step

     The operation behind `bd close --continue`: after the step this path names closed, find where its
    molecule stands and, with `auto_claim`, claim the next ready step for `actor`.

    A step is READY when it is open and no open step of the same molecule blocks it (blocks,
    conditional-blocks or waits-for). The claim is a real claim — the step's assignee becomes `actor` —
    and a step another actor holds is skipped, never taken: a ready step lost that way, or one moved out
    of a claimable status since it was read, falls through to the next ready step. When every ready step
    is lost nothing is claimed and `next_step` names the first.

    A step in no molecule answers 200 with no `molecule_id`. A step id that names nothing is `404`.

    Args:
        id (str):
        body (AdvanceMoleculeRequest):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[AdvanceMoleculeResponse | Problem]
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
    body: AdvanceMoleculeRequest,
) -> AdvanceMoleculeResponse | Problem | None:
    """Advance a molecule to its next ready step

     The operation behind `bd close --continue`: after the step this path names closed, find where its
    molecule stands and, with `auto_claim`, claim the next ready step for `actor`.

    A step is READY when it is open and no open step of the same molecule blocks it (blocks,
    conditional-blocks or waits-for). The claim is a real claim — the step's assignee becomes `actor` —
    and a step another actor holds is skipped, never taken: a ready step lost that way, or one moved out
    of a claimable status since it was read, falls through to the next ready step. When every ready step
    is lost nothing is claimed and `next_step` names the first.

    A step in no molecule answers 200 with no `molecule_id`. A step id that names nothing is `404`.

    Args:
        id (str):
        body (AdvanceMoleculeRequest):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        AdvanceMoleculeResponse | Problem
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
    body: AdvanceMoleculeRequest,
) -> Response[AdvanceMoleculeResponse | Problem]:
    """Advance a molecule to its next ready step

     The operation behind `bd close --continue`: after the step this path names closed, find where its
    molecule stands and, with `auto_claim`, claim the next ready step for `actor`.

    A step is READY when it is open and no open step of the same molecule blocks it (blocks,
    conditional-blocks or waits-for). The claim is a real claim — the step's assignee becomes `actor` —
    and a step another actor holds is skipped, never taken: a ready step lost that way, or one moved out
    of a claimable status since it was read, falls through to the next ready step. When every ready step
    is lost nothing is claimed and `next_step` names the first.

    A step in no molecule answers 200 with no `molecule_id`. A step id that names nothing is `404`.

    Args:
        id (str):
        body (AdvanceMoleculeRequest):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[AdvanceMoleculeResponse | Problem]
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
    body: AdvanceMoleculeRequest,
) -> AdvanceMoleculeResponse | Problem | None:
    """Advance a molecule to its next ready step

     The operation behind `bd close --continue`: after the step this path names closed, find where its
    molecule stands and, with `auto_claim`, claim the next ready step for `actor`.

    A step is READY when it is open and no open step of the same molecule blocks it (blocks,
    conditional-blocks or waits-for). The claim is a real claim — the step's assignee becomes `actor` —
    and a step another actor holds is skipped, never taken: a ready step lost that way, or one moved out
    of a claimable status since it was read, falls through to the next ready step. When every ready step
    is lost nothing is claimed and `next_step` names the first.

    A step in no molecule answers 200 with no `molecule_id`. A step id that names nothing is `404`.

    Args:
        id (str):
        body (AdvanceMoleculeRequest):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        AdvanceMoleculeResponse | Problem
    """

    return (
        await asyncio_detailed(
            id=id,
            client=client,
            body=body,
        )
    ).parsed
