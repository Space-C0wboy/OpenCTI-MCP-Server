"""Security behaviour, reached the way a client reaches it: tool calls and a running HTTP server."""

import http.client
import json
import os
import socket
import subprocess
import sys
import time

import pytest
from fastmcp import Client
from pycti import OpenCTIApiClient

from opencti_mcp import client as client_module
from opencti_mcp import config
from opencti_mcp.errors import ConfigError
from opencti_mcp.server import build_server

BLOCK = '"""'
# Each one is a single-operation document a GraphQL server would run as a mutation.
MUTATIONS = {
    "plain": "mutation { a }",
    "leading comment": "# x\nmutation { a }",
    "comment ended by a lone CR": "#\rmutation { a }",
    "leading comma": ",mutation { a }",
    "leading BOM": "\ufeffmutation { a }",
    "fragment first": "fragment F on T { x }\nmutation { a { ...F } }",
    "hash inside strings": 'fragment F on Q { x(q: "#a") }\nmutation { a(q: "#b") { ...F }\n}',
    "hash inside block strings": (
        f"fragment F on Q {{ x(q: {BLOCK}#a{BLOCK}) }}\nmutation {{ a(q: {BLOCK}#b{BLOCK}) }}"
    ),
    "escaped block quote": (
        f"fragment F on Q {{ x(q: {BLOCK}\\{BLOCK} {{ {BLOCK}) }}\nmutation {{ a }}"
    ),
    "escaped quote": 'fragment F on Q { x(q: "\\" { ") }\nmutation { a }',
}
UNSCANNABLE = {
    "unterminated string": '{ a(q: "x) }',
    "unterminated block string": f"{{ a(q: {BLOCK}x) }}",
    "unbalanced braces": "{ a } }",
    "illegal character": "{ a ; b }",
}
QUERIES = {
    "shorthand": "{ a }",
    "operation named mutation": "query mutation { a }",
    "commented-out mutation": "# mutation { a }\nquery { a }",
    "keyword in a block string": f"query {{ a(q: {BLOCK}\n}} mutation {{\n{BLOCK}) }}",
    "object default value": "query Q($f: F = {a: [1, -2.5e3]}) @d(x: {y: $f}) { a(f: $f) { ...F } }",
}


class FakeApi(OpenCTIApiClient):
    """The installed pycti client, real constructor included, that sends nothing."""

    response = {"data": {"a": 1}}
    sent: list = []

    def health_check(self):
        return True

    def query(self, query, variables=None, **kwargs):
        self.sent.append(query)
        return self.response


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no stray .env
    monkeypatch.setenv("OPENCTI_URL", "https://cti.example.com/")
    monkeypatch.setenv("OPENCTI_TOKEN", "test-token\n")
    monkeypatch.setenv("OPENCTI_READ_ONLY", "true")
    monkeypatch.setattr(FakeApi, "sent", [])
    monkeypatch.setattr(client_module, "OpenCTIApiClient", FakeApi)
    config.reset_config_cache()
    client_module.reset_client_cache()
    yield client_module.get_client
    config.reset_config_cache()
    client_module.reset_client_cache()


async def _graphql(query):
    async with Client(build_server()) as client:
        return await client.call_tool("graphql_query", {"query": query}, raise_on_error=False)


@pytest.mark.parametrize("query", [*MUTATIONS.values(), *UNSCANNABLE.values()])
async def test_read_only_never_sends(api, query):
    result = await _graphql(query)
    assert api().sent == []
    assert result.is_error


@pytest.mark.parametrize("query", QUERIES.values(), ids=QUERIES.keys())
async def test_read_only_still_sends_queries(api, query):
    result = await _graphql(query)
    assert not result.is_error
    assert api().sent == [query]


async def test_raw_query_results_are_redacted(api, monkeypatch):
    secrets = {
        "pass": "s3cret",
        "Password": "s3cret",
        "api_token": "s3cret",
        "plaintext_token": "s3cret",
        "secretKey": "s3cret",
        "access_key": "s3cret",
        "authentication_value": "s3cret",
    }
    kept = {
        "id": "1",
        "user": "u",
        "token_id": "t1",
        "api_tokens": [{"id": "t1", "name": "ci"}],
        "kill_chain_key": "k",
        "passive": True,
        "password": None,
    }
    response = {"data": {"connectors": [{"config": {"connection": {**secrets, **kept}}}]}}
    monkeypatch.setattr(FakeApi, "response", response)
    result = await _graphql("{ connectors { id } }")
    text = result.content[0].text
    assert "s3cret" not in text
    connection = json.loads(text)["data"]["connectors"][0]["config"]["connection"]
    assert {k: connection[k] for k in kept} == kept
    assert {connection[k] for k in secrets} == {"[redacted]"}


async def test_token_is_stripped_before_it_reaches_a_header(api):
    # requests puts the whole Authorization value in its "invalid header" error, and pycti logs it.
    assert api().request_headers["Authorization"] == "Bearer test-token"


@pytest.mark.parametrize("token", ["s3cret\nrest", "s3cret\x07", "s3cret\u00e9", "\ufeffs3cret"])
async def test_token_that_cannot_be_a_header_is_refused_unseen(api, monkeypatch, caplog, token):
    monkeypatch.setenv("OPENCTI_TOKEN", token)
    with pytest.raises(ConfigError, match="OPENCTI_TOKEN") as error:
        build_server()
    assert "s3cret" not in str(error.value) + caplog.text


async def test_clients_can_tell_reads_from_writes(api, monkeypatch):
    async with Client(build_server()) as client:
        assert all(
            t.annotations and t.annotations.read_only_hint for t in await client.list_tools()
        )
    monkeypatch.setenv("OPENCTI_READ_ONLY", "false")
    config.reset_config_cache()
    async with Client(build_server()) as client:
        tools = {t.name: t.annotations for t in await client.list_tools()}
    assert all(tools.values())
    writes = {n for n, a in tools.items() if not a.read_only_hint}
    assert all(tools[n].destructive_hint for n in writes)
    assert writes == {
        n
        for n in tools
        if n.endswith(("_create", "_update", "_delete"))
        or n in ("graphql_query", "stix_import_bundle", "entity_ask_enrichment")
    }


async def test_instructions_say_returned_text_is_untrusted(api):
    assert "untrusted" in build_server().instructions


@pytest.fixture(scope="module")
def http_port(tmp_path_factory):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "OPENCTI_URL": "http://127.0.0.1:9/", "OPENCTI_TOKEN": "test-token"}
    server = subprocess.Popen(
        [sys.executable, "-m", "opencti_mcp.server", "--transport", "http", "--port", str(port)],
        env=env,
        cwd=tmp_path_factory.mktemp("http"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert server.poll() is None and time.monotonic() < deadline, "server did not start"
                time.sleep(0.2)
        yield port
    finally:
        server.terminate()
        server.wait()


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 200),
        ({"Host": "attacker.example"}, 421),
        ({"Origin": "http://attacker.example"}, 403),
    ],
)
def test_http_transport_refuses_foreign_host_and_origin(http_port, headers, status):
    # DNS rebinding: a web page can point its own hostname at 127.0.0.1 and call the tools.
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "t", "version": "1"},
        },
    }
    accept = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    connection = http.client.HTTPConnection("127.0.0.1", http_port, timeout=30)
    connection.request("POST", "/mcp", json.dumps(body), {**accept, **headers})
    assert connection.getresponse().status == status
    connection.close()
