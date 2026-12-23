from __future__ import annotations

import re
from collections.abc import Callable
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from ..client import is_mutation_document, run_raw_query
from ._common import READ, WRITE

# shortcut: matches field names only, so a GraphQL alias still gets a value through. This stops an
# accidental leak; the API token's own permissions are what limit a deliberate one.
_SECRET_KEY = re.compile(
    r"^pass$|passw|passphrase|secret|credential|token$|authentication_?value|(api|access|private)_?key",
    re.IGNORECASE,
)


def _redact(value: Any, secret: bool = False) -> Any:
    """Blank every string stored under a secret-named key, at any depth."""
    if isinstance(value, dict):
        return {k: _redact(v, secret or bool(_SECRET_KEY.search(k))) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v, secret) for v in value]
    return "[redacted]" if secret and isinstance(value, str) and value else value


def _make_query_callable(*, read_only: bool) -> Callable:
    async def _graphql_query(
        query: str,
        variables: dict[str, Any] | None = None,
    ) -> Any:
        if read_only and is_mutation_document(query):
            raise ValueError(
                "Server is in read-only mode; GraphQL mutations, and documents that cannot be "
                "parsed, are rejected. "
                "Set OPENCTI_READ_ONLY=false to enable writes."
            )
        return _redact(run_raw_query(query, variables))

    return _graphql_query


def register(mcp: FastMCP, *, read_only: bool) -> None:
    impl = _make_query_callable(read_only=read_only)

    @mcp.tool(
        name="graphql_query",
        description=(
            "Run a raw GraphQL query against the OpenCTI API. Use for operations not "
            "covered by the typed domain tools. Mutations are rejected in read-only mode. "
            "Values of secret-named fields (passwords, tokens, keys) come back as [redacted]."
        ),
        annotations=READ if read_only else WRITE,
    )
    async def graphql_query(
        query: Annotated[str, Field(description="A GraphQL query document")],
        variables: Annotated[
            dict[str, Any] | None, Field(description="Optional variables object")
        ] = None,
    ) -> Any:
        return await impl(query, variables)
