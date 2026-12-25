"""A slow OpenCTI reply must not stop the server from answering other calls."""

from __future__ import annotations

import asyncio
import inspect
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from fastmcp import Client, FastMCP

from opencti_mcp import client, config, server
from opencti_mcp.tools import register_all, stix_bundle


async def test_every_tool_runs_in_a_worker_thread():
    mcp = FastMCP(name="t")
    register_all(mcp, read_only=False)
    blocking = [
        t.name
        for t in await mcp.list_tools()
        if inspect.iscoroutinefunction(t.fn) or not t.run_in_thread
    ]
    assert blocking == []


async def test_a_slow_call_does_not_block_another(monkeypatch):
    release = threading.Event()

    def slow_list(**kw):
        assert release.wait(10), "the second call never ran"
        return []

    fake = SimpleNamespace(
        indicator=SimpleNamespace(list=slow_list),
        malware=SimpleNamespace(read=lambda id: release.set() or {"id": id}),
    )
    monkeypatch.setattr("opencti_mcp.tools._common.get_client", lambda: fake)
    mcp = FastMCP(name="t")
    register_all(mcp, read_only=True)
    async with Client(mcp) as c:
        await asyncio.gather(
            c.call_tool("indicators_list", {}), c.call_tool("malware_get", {"id": "m1"})
        )


async def test_bundle_imports_run_one_at_a_time(monkeypatch):
    running, most = 0, 0

    def fake_import(*args):
        nonlocal running, most
        running += 1
        most = max(most, running)
        time.sleep(0.05)
        running -= 1
        return {}

    monkeypatch.setattr(stix_bundle, "get_client", lambda: SimpleNamespace(stix2=None))
    monkeypatch.setattr(stix_bundle, "_import_bundle", fake_import)
    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=False)
    async with Client(mcp) as c:
        await asyncio.gather(
            *(c.call_tool("stix_import_bundle", {"bundle_json": "{}"}) for _ in range(3))
        )
    assert most == 1


@pytest.fixture
def _env(monkeypatch):
    monkeypatch.setenv("OPENCTI_URL", "https://x")
    monkeypatch.setenv("OPENCTI_TOKEN", "t")
    config.reset_config_cache()
    client.reset_client_cache()
    yield
    config.reset_config_cache()
    client.reset_client_cache()


def test_parallel_first_calls_share_one_client(monkeypatch, _env):
    built = []

    def slow_new_client():
        built.append(1)
        time.sleep(0.05)
        return SimpleNamespace(health_check=lambda: True)

    monkeypatch.setattr(client, "new_client", slow_new_client)
    with ThreadPoolExecutor(4) as pool:
        clients = list(pool.map(lambda _: client.get_client(), range(4)))
    assert len(built) == 1
    assert all(c is clients[0] for c in clients)


def test_proxy_certificates_are_set_up_on_the_main_thread(monkeypatch, _env):
    threads = []
    monkeypatch.setenv("HTTPS_CA_CERTIFICATES", "x")
    monkeypatch.setattr(server, "new_client", lambda: threads.append(threading.current_thread()))
    monkeypatch.setattr(FastMCP, "run", lambda self, **kw: None)
    server.main([])
    assert threads == [threading.main_thread()]
