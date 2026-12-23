"""Security behaviour, reached the way a client reaches it: tool calls and a running HTTP server."""

import pytest
from fastmcp import Client

from opencti_mcp import client as client_module
from opencti_mcp import config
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


class FakeApi:
    """Stands in for pycti's client at the constructor, so everything of ours still runs."""

    response = {"data": {"a": 1}}

    def __init__(self, url, token, **kwargs):
        self.token = token
        self.sent = []

    def query(self, query, variables=None):
        self.sent.append(query)
        return self.response


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no stray .env
    monkeypatch.setenv("OPENCTI_URL", "https://cti.example.com/")
    monkeypatch.setenv("OPENCTI_TOKEN", "test-token\n")
    monkeypatch.setenv("OPENCTI_READ_ONLY", "true")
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
