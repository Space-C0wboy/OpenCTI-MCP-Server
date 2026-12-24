"""Security behaviour, reached the way a client reaches it: tool calls and a running HTTP server."""

import http.client
import http.server
import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time

import pytest
from fastmcp import Client
from pycti import OpenCTIApiClient

from opencti_mcp import client as client_module
from opencti_mcp import config
from opencti_mcp.errors import ConfigError
from opencti_mcp.server import build_server

# Each one is a single-operation document a GraphQL server would run as a mutation.
MUTATIONS = {
    "plain": "mutation { a }",
    "leading comment": "# x\nmutation { a }",
    "comment ended by a lone CR": "#\rmutation { a }",
    "leading comma": ",mutation { a }",
    "invalid escape": 'fragment F on Mutation { b(q: "\\q1)} mutation {...F} #") }',
    "short unicode escape": r'{ a(q: "\u12") }',
    "braced unicode escape": r'{ a(q: "\u{1F600}") }',
    "U+2028 in a string": '{ a(q: "\u2028") }',
    "U+2029 in a string": '{ a(q: "\u2029") }',
    "control character in a string": '{ a(q: "\x01") }',
    "comment ended by U+2028": "#x\u2028mutation { a }",
    "comment ended by U+2029": "#x\u2029mutation { a }",
    "leading BOM": "\ufeffmutation { a }",
    "fragment first": "fragment F on T { x }\nmutation { a { ...F } }",
    "hash inside strings": 'fragment F on Q { x(q: "#a") }\nmutation { a(q: "#b") { ...F }\n}',
    "escaped quote": 'fragment F on Q { x(q: "\\" { ") }\nmutation { a }',
}
UNSCANNABLE = {
    "unterminated string": '{ a(q: "x) }',
    "block string": '{ a(q: """x""") }',
    "empty block string": '{ a(q: """""") }',
    "unterminated block string": '{ a(q: """x) }',
    "unbalanced braces": "{ a } }",
    "illegal character": "{ a ; b }",
    "closing before opening": "{ a } } {",
    "unclosed brace": "{ a",
    "unclosed parenthesis": "{ a } query (",
    "type extension": "extend type T { a }",
    "schema definition": "schema { query: Q }",
}
QUERIES = {
    "shorthand": "{ a }",
    "leading BOM": "\ufeff{ a }",
    "every valid escape": r'{ a(q: "\" \\ \/ \b \f \n \r \t \u00e9 \uD83D\uDE00") }',
    "tab and non-ASCII in a string": '{ a(q: "\t\u00e9\U0001f600") }',
    "empty strings": '{ a(q: "", r: ["" "x"]) }',
    "triple quotes in a comment": '# """\n{ a }',
    "operation named mutation": "query mutation { a }",
    "commented-out mutation": "# mutation { a }\nquery { a }",
    "keyword in a string": 'query { a(q: "} mutation {") }',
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


async def test_refusal_says_what_to_do_about_a_block_string(api):
    result = await _graphql(UNSCANNABLE["block string"])
    assert "pass the text as a variable" in result.content[0].text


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


async def _redacted(monkeypatch, data):
    monkeypatch.setattr(FakeApi, "response", {"data": data})
    return json.loads((await _graphql("{ a }")).content[0].text)["data"]


@pytest.mark.parametrize("label", ["name", "key"])
@pytest.mark.parametrize(
    "secret_name",
    [
        "MISP_KEY",
        "DB_CREDENTIAL",
        "AZURE_COSMOS_PRIMARY_KEY",
        "DOCKER_REGISTRY_KEY",
        "registry_credential",
        "Authorization",
        "API_KEY",
        "X-Api-Key",
        "Set-Cookie",
        "bearer",
        "misp_token",
        "db pwd",
    ],
)
async def test_value_next_to_a_secret_name_is_redacted(api, monkeypatch, label, secret_name):
    data = {"config": [{label: secret_name, "value": "s3cret"}]}
    assert await _redacted(monkeypatch, data) == {
        "config": [{label: secret_name, "value": "[redacted]"}]
    }


@pytest.mark.parametrize(
    "pair",
    [
        {"key": "password", "value": ["s3cret"]},
        {"key": "api_token", "value": {"v": "s3cret"}},
        {"name": "MISP_KEY", "value": ["s3cret"]},
        {"name": "credentials", "value": ["s3cret"]},
        {"name": "password", "value": 73519},
        {"name": "pass", "value": 73519},
        {"name": "account_password", "value": 73519},
    ],
)
async def test_value_next_to_a_secret_name_is_redacted_whatever_its_type(api, monkeypatch, pair):
    shown = json.dumps(await _redacted(monkeypatch, pair))
    assert "[redacted]" in shown
    assert "s3cret" not in shown and "73519" not in shown


@pytest.mark.parametrize(
    "field",
    [
        "passphrase",
        "private_key",
        "authorization",
        "bearer",
        "cookie",
        "db_pwd",
        "signing_key",
        "encryptionKey",
        "credentials",
    ],
)
@pytest.mark.parametrize("value", ["s3cret", 1234, 1, 0.5, ["s3cret"], {"x": "s3cret"}])
async def test_secret_named_field_is_redacted_whatever_its_type(api, monkeypatch, field, value):
    assert "[redacted]" in json.dumps(await _redacted(monkeypatch, {field: value}))
    assert "s3cret" not in json.dumps(await _redacted(monkeypatch, {field: value}))


async def test_list_of_token_strings_is_redacted(api, monkeypatch):
    assert await _redacted(monkeypatch, {"tokens": ["s3cret"]}) == {"tokens": ["[redacted]"]}


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(
            {"entity_type": "User-Account", "credential": "leaked", "credential_last_changed": "d"},
            id="user account credential",
        ),
        pytest.param(
            {
                "private_key_usage_period_not_before": "2026-01-01",
                "private_key_usage_period_not_after": "2027-01-01",
            },
            id="x509 private key usage period",
        ),
        pytest.param({"entity_type": "Credential", "value": "leaked"}, id="credential observable"),
        pytest.param({"config": [{"name": "url", "value": "https://x/"}]}, id="ordinary pair"),
        pytest.param({"metrics": [{"name": "stolen_credentials", "value": 3}]}, id="metric"),
        pytest.param({"name": "password_count", "value": 3}, id="count"),
        pytest.param({"misp_key": "x"}, id="_key outside a pair"),
        pytest.param({"name": "registry_key", "value": "HKLM"}, id="registry key"),
        pytest.param({"name": "primary_key", "value": "id"}, id="primary key"),
        pytest.param({"password_policy_min_length": 8, "has_password": True}, id="settings"),
        pytest.param({"encryption_algorithm": "AES-256"}, id="encryption algorithm"),
    ],
)
async def test_threat_data_and_settings_stay_visible(api, monkeypatch, data):
    assert await _redacted(monkeypatch, data) == data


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


@pytest.fixture
def echoing_server():
    """An OpenCTI stand-in whose error repeats the Authorization header it was sent."""

    class Handler(http.server.BaseHTTPRequestHandler):
        healthy = True

        def do_POST(self):
            query = self.rfile.read(int(self.headers["Content-Length"])).decode()
            if self.healthy and "version" in query:
                status, body = 200, b'{"data": {"about": {"version": "6.1.4"}}}'
            else:
                status, body = 400, f"bad header {self.headers['Authorization']}".encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("healthy", [True, False], ids=["tool call", "health check"])
async def test_token_repeated_by_the_server_is_not_shown_or_logged(
    api, monkeypatch, caplog, capfd, echoing_server, healthy
):
    echoing_server.RequestHandlerClass.healthy = healthy
    monkeypatch.setattr(client_module, "OpenCTIApiClient", OpenCTIApiClient)
    monkeypatch.setenv("OPENCTI_URL", f"http://127.0.0.1:{echoing_server.server_port}")
    monkeypatch.setenv("OPENCTI_TOKEN", "s3cret-token")
    result = await _graphql("{ a }")
    assert result.is_error
    shown = result.content[0].text + caplog.text + "".join(capfd.readouterr())
    assert "bad header Bearer" in shown
    assert "s3cret-token" not in shown


def _http(body, status="400 Bad", header="X: y"):
    head = f"HTTP/1.1 {status}\r\n{header}\r\nContent-Length: {len(body)}\r\n\r\n"
    return head.encode() + body


ESCAPED_TOKEN = "".join(f"\\u{ord(c):04x}" for c in "s3cret/token")


@pytest.mark.parametrize("healthy", [True, False], ids=["tool call", "health check"])
@pytest.mark.parametrize(
    "reply",
    [
        pytest.param(b"BAD s3cret/token\r\n\r\n", id="status line"),
        pytest.param(
            b"HTTP/1.1 400 Bad\r\nTransfer-Encoding: chunked\r\n\r\ns3cret/token\r\n",
            id="chunk size",
        ),
        pytest.param(_http(b"", "302 Found", "Location: foo://h/s3cret/token"), id="redirect"),
        pytest.param(_http(b"bad", header="s3cret/token"), id="header line"),
        pytest.param(
            _http(
                "bad s3cret/token".encode("utf-16"),
                header="Content-Type: text/plain; charset=utf-16",
            ),
            id="UTF-16 text",
        ),
        pytest.param(
            _http(f'{{"data": {{"a": "{ESCAPED_TOKEN}"}}}}'.encode(), "200 OK"), id="escaped JSON"
        ),
        pytest.param(_http(b'{"data": {"a": ["s3cret\\/token"]}}', "200 OK"), id="escaped slash"),
        pytest.param(
            _http('{"data": {"s3cret/token": 1}}'.encode("utf-16"), "200 OK"), id="UTF-16 JSON key"
        ),
    ],
)
async def test_token_is_hidden_in_malformed_and_encoded_replies(
    api, monkeypatch, caplog, capfd, reply, healthy
):
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            request = b""
            while b'"variables"' not in request:
                request += self.request.recv(65536)
            ok = healthy and b"version" in request
            self.request.sendall(_http(b'{"data": {}}', "200 OK") if ok else reply)

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setattr(client_module, "OpenCTIApiClient", OpenCTIApiClient)
        monkeypatch.setenv("OPENCTI_URL", f"http://127.0.0.1:{server.server_address[1]}")
        monkeypatch.setenv("OPENCTI_TOKEN", "s3cret/token")
        result = await _graphql("{ a }")
        server.shutdown()
    shown = str(result.content) + str(result.structured_content) + caplog.text
    assert "s3cret" not in shown + "".join(capfd.readouterr())


@pytest.mark.parametrize(
    ("status", "shown"), [(200, b"\x00 test-token"), (401, b"\x00 [redacted]")]
)
async def test_only_a_failed_download_is_cleaned(api, status, shown):
    session = client_module.requests.Session()
    reply = client_module.requests.Response()
    reply.status_code, reply._content = status, b"\x00 test-token"
    session.send = lambda request, **kwargs: reply
    client_module._hide_token(session, "test-token")
    assert session.get("http://cti.example.com/f").content == shown
