from __future__ import annotations

import inspect
import json
import logging
import re
import threading
from typing import Any

import requests
from pycti import OpenCTIApiClient

from .config import get_config

_client: OpenCTIApiClient | None = None
_client_lock = threading.Lock()  # tools run in worker threads


def _without(value: Any, secret: str) -> Any:
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, list):
        return [_without(v, secret) for v in value]
    if isinstance(value, dict):
        return {_without(k, secret): _without(v, secret) for k, v in value.items()}
    return value


def _hide_token(session: requests.Session, token: str) -> None:
    """Blank our token in replies and network errors: pycti raises and logs their text."""
    # urllib3's warning about a malformed header quotes the reply. pycti's constructor resets the level.
    logging.getLogger("urllib3").setLevel(logging.ERROR)
    original_send = session.send

    def send(request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        try:
            response = original_send(request, **kwargs)
        except Exception as e:
            # from None: a chained traceback would log the original text
            raise requests.RequestException(_without(str(e), token)) from None
        # A GET downloads a file, which stays as it is unless the download failed.
        if request.method == "POST" or not response.ok:
            # The plain copy first: a wrongly guessed encoding or a repeated JSON key would hide it.
            if token.encode() in response.content:
                response._content = response.content.replace(token.encode(), b"[redacted]")
            # Then decoded, so an escaped or UTF-16 copy of the token is found too.
            try:
                body = response.json()
            except ValueError:
                body = response.text
            if (clean := _without(body, token)) != body:
                text = clean if isinstance(clean, str) else json.dumps(clean)
                response._content, response.encoding = text.encode(), "utf-8"
        return response

    session.send = send


def new_client() -> OpenCTIApiClient:
    """Build a client without contacting OpenCTI."""
    cfg = get_config()
    # pycti 6.1.4 rejects requests_timeout; pycti 7 has it.
    accepted = inspect.signature(OpenCTIApiClient).parameters
    timeout = {"requests_timeout": cfg.timeout} if "requests_timeout" in accepted else {}
    client = OpenCTIApiClient(
        cfg.url,
        cfg.token,
        ssl_verify=cfg.ssl_verify,
        log_level=cfg.log_level.lower(),
        perform_health_check=False,  # done in get_client, once the token is hidden
        **timeout,
    )
    _hide_token(client.session, cfg.token)
    return client


def get_client() -> OpenCTIApiClient:
    global _client
    with _client_lock:
        if _client is None:
            client = new_client()
            if not client.health_check():
                raise ValueError(
                    "OpenCTI API is not reachable. Check OPENCTI_URL and OPENCTI_TOKEN."
                )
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
# string it rejects can run as code. That is also why the newer \u{...} escape is refused, and every
# block string: servers disagree about where one ends.
_GRAPHQL_TOKEN = re.compile(
    r"""
      (?P<skip> [ \t\r\n,\ufeff]+
              | \#[^\r\n\u2028\u2029]*
              # string: one line, not a block string, and only the escapes every server knows
              | "(?!"")(?:\\(?:["\\/bfnrt]|u[0-9A-Fa-f]{4})
                       |[^"\\\x00-\x08\x0a-\x1f\u2028\u2029])*"
              | [0-9.+\-!$&:=@|]+ )
    | (?P<open> [({\[] )
    | (?P<close> [)}\]] )
    | (?P<name> [A-Za-z_][A-Za-z0-9_]* )
    """,
    re.VERBOSE,
)


def is_mutation_document(query: str) -> bool:
    """Return True unless every definition in the GraphQL document is known not to be a mutation.

    Read-only mode refuses such a document, so this fails closed: one that does not tokenise, has
    unbalanced brackets, or holds a block string or an unknown kind of definition counts too.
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
