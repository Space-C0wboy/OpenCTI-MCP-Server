from __future__ import annotations

import re
from collections.abc import Callable
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from ..client import is_mutation_document, run_raw_query
from ._common import READ, WRITE

# shortcut: matches names only, so a GraphQL alias, or a secret inside a URL or a JSON string, still
# gets through. This stops an accidental leak; the API token's own permissions limit a deliberate one.
# Threat data must stay visible: User-Account `credential`, X.509 `private_key_usage_period_*`.
_SECRET_NAME = re.compile(
    r"^pass$|passw(?!ord_policy)|passphrase|pwd|secret|credentials|token$|authorization|bearer|cookie"
    r"|authentication[\W_]?value|(api|access|private|signing|encryption)[\W_]?key(?!_usage)",
    re.IGNORECASE,
)
# Only for the name in a name/value pair, where MISP_KEY or DB_CREDENTIAL is a setting, not a field.
_SECRET_LABEL = re.compile(r"(?<!^registry)(?<!^primary)_key$|_credential$", re.IGNORECASE)
# {name: "stolen_credentials", value: 3} is a metric. "pass" is not a plural.
_COUNT_LABEL = re.compile(r"[^s]s$|(?<!ac)count$|^total", re.IGNORECASE)
_TOKEN_LIST = re.compile(r"tokens$", re.IGNORECASE)


def _is_secret(name: str, value: Any) -> bool:
    if _TOKEN_LIST.search(name):  # OpenCTI also lists token *objects* (id, name): those stay
        return not isinstance(value, dict) and not (
            isinstance(value, list) and any(isinstance(v, dict) for v in value)
        )
    return bool(_SECRET_NAME.search(name))


def _redact(value: Any, secret: bool = False) -> Any:
    """Blank what is stored under a secret name, or in ``value`` beside a secret ``name``/``key``."""
    if isinstance(value, dict):
        number = isinstance(value.get("value"), int | float)
        pair = any(
            isinstance(n := value.get(k), str)
            and (_is_secret(n, "") or _SECRET_LABEL.search(n))
            and not (number and _COUNT_LABEL.search(n))
            for k in ("name", "key")
        )
        return {
            k: _redact(v, secret or _is_secret(k, v) or (pair and k == "value"))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(v, secret) for v in value]
    # None, "" and true/false reveal nothing worth hiding.
    keep = value is None or value == "" or isinstance(value, bool)
    return "[redacted]" if secret and not keep else value


def _make_query_callable(*, read_only: bool) -> Callable:
    async def _graphql_query(
        query: str,
        variables: dict[str, Any] | None = None,
    ) -> Any:
        if read_only and is_mutation_document(query):
            raise ValueError(
                "Server is in read-only mode; GraphQL mutations, and documents that cannot be "
                "parsed, are rejected. So are block strings (triple quotes): pass the text as a "
                "variable or in an ordinary string. "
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
            "covered by the typed domain tools. Mutations and block strings (triple quotes) are "
            "rejected in read-only mode. "
            "Values are replaced with [redacted] when their field name, or the name/key beside "
            "them, looks like a secret (password, token, API key). Secrets inside URLs or other "
            "text are not detected."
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
