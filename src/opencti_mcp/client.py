from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from typing import Any

import requests
from pycti import OpenCTIApiClient

from .config import get_config

_client: OpenCTIApiClient | None = None


def _hide_token(token: str) -> Callable[..., None]:
    """Blank our token in responses: an error may repeat it, and pycti raises and logs that text."""

    def hook(response: requests.Response, **_: Any) -> None:
        if token.encode() in response.content:
            response._content = response.content.replace(token.encode(), b"[redacted]")

    return hook


def get_client() -> OpenCTIApiClient:
    global _client
    if _client is None:
        cfg = get_config()
        # pycti 6.1.4 rejects requests_timeout; pycti 7 has it.
        accepted = inspect.signature(OpenCTIApiClient).parameters
        timeout = {"requests_timeout": cfg.timeout} if "requests_timeout" in accepted else {}
        client = OpenCTIApiClient(
            cfg.url,
            cfg.token,
            ssl_verify=cfg.ssl_verify,
            log_level=cfg.log_level.lower(),
            perform_health_check=False,  # done below, once the token is hidden
            **timeout,
        )
        client.session.hooks["response"].append(_hide_token(cfg.token))
        if not client.health_check():
            raise ValueError("OpenCTI API is not reachable. Check OPENCTI_URL and OPENCTI_TOKEN.")
        _client = client
    return _client


def reset_client_cache() -> None:
    global _client
    _client = None


# One pass over GraphQL's lexical tokens. Strings and comments have to be recognised together:
# a "#" inside a string is not a comment, and a quote inside a comment is not a string. A comment
# ends at LF *or* a lone CR (GraphQL spec, LineTerminator). graphql-java before v14 also ended one at
# U+2028 and U+2029, so a comment holding either is left unmatched and the document is refused.
# Strings are as strict: an old lexer drops what it cannot read and carries on, so the text of a
# string it rejects can run as code. That is also why the newer \u{...} escape is refused.
_GRAPHQL_TOKEN = re.compile(
    r'''
      (?P<skip> [ \t\r\n,\ufeff]+
              | \#[^\r\n\u2028\u2029]*
              # block string; \""" is its only escape
              | """(?:\\"""|(?!\\?""")[^\x00-\x08\x0b\x0c\x0e-\x1f])*"""
              # ordinary string: one line, and only the escapes every server knows
              | "(?!"")(?:\\(?:["\\/bfnrt]|u[0-9A-Fa-f]{4})
                       |[^"\\\x00-\x08\x0a-\x1f\u2028\u2029])*"
              | [0-9.+\-!$&:=@|]+ )
    | (?P<open> [({\[] )
    | (?P<close> [)}\]] )
    | (?P<name> [A-Za-z_][A-Za-z0-9_]* )
    ''',
    re.VERBOSE | re.DOTALL,
)


def is_mutation_document(query: str) -> bool:
    """Return True unless every definition in the GraphQL document is known not to be a mutation.

    Read-only mode refuses such a document, so this fails closed: one that does not tokenise, has
    unbalanced brackets, or holds an unknown kind of definition counts as a mutation too.
    Every definition is checked, because fragments may precede the operation.

    The Reliaquest-Greymatter-MCP-Server repo carries a copy of this scanner
    (``greymatter_mcp/tools/_common.py``): fix both.
    """
    pos = depth = 0
    at_definition = True  # the next top-level token starts a new definition
    while pos < len(query):
        token = _GRAPHQL_TOKEN.match(query, pos)
        if token is None:
            return True
        pos = token.end()
        if token["open"]:
            depth += 1
            at_definition = False  # "{" here is the anonymous query shorthand
        elif token["close"]:
            depth -= 1
            if depth < 0:
                return True
            # Only a selection set's "}" ends a definition; variables and directives sit in "(...)".
            at_definition = depth == 0 and token["close"] == "}"
        elif token["name"] and depth == 0 and at_definition:
            if token["name"] not in ("query", "subscription", "fragment"):
                return True
            at_definition = False
    return depth != 0


def run_raw_query(query: str, variables: dict[str, Any] | None = None) -> Any:
    return get_client().query(query, variables or {})
