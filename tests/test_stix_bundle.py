"""Tests for the STIX bundle import/export tools module
(src/opencti_mcp/tools/stix_bundle.py):

- stix_export_entity (read)
- stix_export_list (read)
- stix_import_bundle (write, gated on read_only)

Follows the invocation-test style established in tests/test_tool_invocation.py and
tests/test_platform.py: build a fresh FastMCP, call `module.register(...)`, pull the
tool body via `({t.name: t for t in await mcp.list_tools()})[name].fn`, and invoke it against a fake client
that records the kwargs it was called with.
"""

from __future__ import annotations

import json

import pytest
import requests
from fastmcp import FastMCP
from pycti import OpenCTIApiClient

from opencti_mcp import client as client_module
from opencti_mcp import tools as tools_pkg
from opencti_mcp.tools import stix_bundle


class FakeStix2Helper:
    def __init__(self, export_selected_result=None):
        self.calls = {}
        self._export_selected_result = export_selected_result or {"type": "bundle"}

    def get_stix_bundle_or_object_from_entity_id(self, **kw):
        self.calls["get_stix_bundle_or_object_from_entity_id"] = kw
        found = kw["entity_id"] != "missing"
        return {"type": "bundle", "objects": [{"id": kw["entity_id"]}] if found else []}

    def export_selected(self, **kw):
        self.calls["export_selected"] = kw
        return self._export_selected_result

    def import_bundle_from_json(self, **kw):
        """Like pycti: a rejected object is logged, then listed as imported."""
        self.calls["import_bundle_from_json"] = kw
        imported = []
        for item in json.loads(kw["json_data"])["objects"]:
            if item["type"] == "x-unsupported":
                continue  # the splitter drops it
            try:
                self.import_item(item, kw["update"], None, None, "bundle--1")
            except ValueError:
                pass
            imported.append({"id": item["id"], "type": item["type"]})
        return imported, []

    def import_item(self, item, update=False, types=None, work_id=None, bundle_id=None):
        if "error" in item:
            raise ValueError(item["error"])
        if item["type"] != "label":  # pycti ignores what label.create returned
            self.set_in_cache(item["id"], {"id": "internal"})
        if "late_error" in item:
            raise ValueError(item["late_error"])
        return True

    def set_in_cache(self, data_id, data):
        pass


class FakeStixCoreObjectHelper:
    def __init__(self, entities=None):
        self.calls = {}
        self._entities = (
            entities if entities is not None else [{"id": "c1", "entity_type": "Campaign"}]
        )

    def list(self, **kw):
        self.calls["list"] = kw
        return {"entities": self._entities, "pagination": {}}


def _fake_client(export_selected_result=None, entities=None):
    fake = type("C", (), {})()
    fake.stix2 = FakeStix2Helper(export_selected_result=export_selected_result)
    fake.stix_core_object = FakeStixCoreObjectHelper(entities=entities)
    return fake


async def _fn(mcp: FastMCP, tool_name: str):
    tools = {t.name: t for t in await mcp.list_tools()}
    return tools[tool_name].fn


@pytest.mark.asyncio
async def test_read_only_registers_reads_but_not_import(monkeypatch):
    fake_client = _fake_client()
    monkeypatch.setattr(stix_bundle, "get_client", lambda: fake_client)

    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=True)
    names = set(({t.name: t for t in await mcp.list_tools()}).keys())

    assert {"stix_export_entity", "stix_export_list"} <= names
    assert "stix_import_bundle" not in names


@pytest.mark.asyncio
async def test_writable_registers_import(monkeypatch):
    fake_client = _fake_client()
    monkeypatch.setattr(stix_bundle, "get_client", lambda: fake_client)

    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=False)
    names = set(({t.name: t for t in await mcp.list_tools()}).keys())

    assert "stix_import_bundle" in names


@pytest.mark.asyncio
async def test_stix_export_entity_invokes_helper(monkeypatch):
    fake_client = _fake_client()
    monkeypatch.setattr(stix_bundle, "get_client", lambda: fake_client)

    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=True)

    fn = await _fn(mcp, "stix_export_entity")
    fn(entity_type="Malware", entity_id="m1")

    assert fake_client.stix2.calls["get_stix_bundle_or_object_from_entity_id"] == {
        "entity_type": "Malware",
        "entity_id": "m1",
        "mode": "simple",
    }


@pytest.mark.asyncio
async def test_stix_export_entity_refuses_an_empty_bundle(monkeypatch):
    fake_client = _fake_client()
    monkeypatch.setattr(stix_bundle, "get_client", lambda: fake_client)

    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=True)

    fn = await _fn(mcp, "stix_export_entity")
    with pytest.raises(ValueError, match="no malware found with id missing"):
        fn(entity_type="malware", entity_id="missing")


@pytest.mark.asyncio
async def test_stix_export_list_invokes_helper(monkeypatch):
    entities = [{"id": "c1", "entity_type": "Campaign"}]
    bundle = {"type": "bundle", "objects": [{"id": "c1"}]}
    fake_client = _fake_client(export_selected_result=bundle, entities=entities)
    monkeypatch.setattr(stix_bundle, "get_client", lambda: fake_client)

    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=True)

    fn = await _fn(mcp, "stix_export_list")
    result = fn(entity_type="Report", first=10, mode="full")

    assert fake_client.stix_core_object.calls["list"] == {
        "types": ["Report"],
        "first": 10,
        "withPagination": True,
        "withFiles": True,
    }
    assert fake_client.stix2.calls["export_selected"] == {
        "entities_list": entities,
        "mode": "full",
    }
    assert result == bundle


@pytest.mark.asyncio
async def test_stix_export_list_simple_mode_passes_with_files_false(monkeypatch):
    entities = [{"id": "c1", "entity_type": "Campaign"}]
    bundle = {"type": "bundle", "objects": [{"id": "c1"}]}
    fake_client = _fake_client(export_selected_result=bundle, entities=entities)
    monkeypatch.setattr(stix_bundle, "get_client", lambda: fake_client)

    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=True)

    fn = await _fn(mcp, "stix_export_list")
    fn(entity_type="Campaign", first=5, mode="simple")

    assert fake_client.stix_core_object.calls["list"] == {
        "types": ["Campaign"],
        "first": 5,
        "withPagination": True,
        "withFiles": False,
    }


@pytest.mark.asyncio
async def test_stix_export_list_returns_note_when_bundle_too_large(monkeypatch):
    entities = [{"id": "c1", "entity_type": "Campaign"}]
    bundle = {"type": "bundle", "objects": [{"id": "c1", "name": "a" * 200}]}
    fake_client = _fake_client(export_selected_result=bundle, entities=entities)
    monkeypatch.setattr(stix_bundle, "get_client", lambda: fake_client)
    monkeypatch.setattr(stix_bundle, "_SIZE_LIMIT", 50)

    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=True)

    fn = await _fn(mcp, "stix_export_list")
    result = fn(entity_type="Campaign", first=25)

    assert "_note" in result
    assert result["object_count"] == 1
    assert result["entity_type"] == "Campaign"
    assert result["first"] == 25
    assert "objects" not in result


async def _import(monkeypatch, fake_client, objects, **kw):
    monkeypatch.setattr(stix_bundle, "get_client", lambda: fake_client)
    mcp = FastMCP(name="t")
    stix_bundle.register(mcp, read_only=False)
    fn = await _fn(mcp, "stix_import_bundle")
    return fn(bundle_json=json.dumps({"type": "bundle", "objects": objects}), **kw)


@pytest.mark.asyncio
async def test_stix_import_bundle_invokes_helper_and_returns_summary(monkeypatch):
    fake_client = _fake_client()
    objects = [{"type": "malware", "id": "malware--1"}, {"type": "tool", "id": "tool--1"}]
    result = await _import(monkeypatch, fake_client, objects, update=True)

    assert fake_client.stix2.calls["import_bundle_from_json"] == {
        "json_data": json.dumps({"type": "bundle", "objects": objects}),
        "update": True,
    }
    assert result == {
        "complete": True,
        "imported_count": 2,
        "failed_count": 0,
        "unknown_count": 0,
        "rejected": [],
        "unknown": [],
    }


_OPENCTI_EXTENSION = "extension-definition--ea279b3e-5c71-4632-ac08-831c66a786ba"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "carrier",
    [
        {"opencti_operation": "delete"},
        {"extensions": {_OPENCTI_EXTENSION: {"opencti_operation": "delete"}}},
    ],
)
async def test_stix_import_bundle_refuses_operations_before_sending_anything(monkeypatch, carrier):
    api = OpenCTIApiClient("http://cti.example.com", "s3cret-token", perform_health_check=False)
    sent = []

    def send(request, **kwargs):
        sent.append(request.body)
        response = requests.Response()
        response.status_code, response._content = 200, b'{"data": {}}'
        return response

    api.session.send = send
    good = {"type": "malware", "id": "malware--00000000-0000-4000-8000-000000000000", "name": "x"}
    bad = {"type": "user", "id": "user--00000000-0000-4000-8000-000000000001", **carrier}
    with pytest.raises(ValueError, match="Nothing was imported.*user--"):
        await _import(monkeypatch, api, [good, bad])
    assert sent == []


@pytest.mark.asyncio
async def test_stix_import_bundle_separates_rejected_and_unknown(monkeypatch):
    result = await _import(
        monkeypatch,
        _fake_client(),
        [
            {"type": "malware", "id": "malware--1"},
            {"type": "malware", "id": "malware--2", "error": "FORBIDDEN_ACCESS"},
            {"type": "label", "id": "label--1"},
            {"type": "x-unsupported", "id": "x-unsupported--1"},
        ],
    )

    assert (result["imported_count"], result["failed_count"], result["unknown_count"]) == (1, 2, 1)
    assert result["complete"] is False
    refused, dropped = result["rejected"]
    assert refused == {
        "id": "malware--2",
        "type": "malware",
        "reason": "ValueError: FORBIDDEN_ACCESS",
    }
    assert dropped["id"] == "x-unsupported--1"
    assert "did not try" in dropped["reason"]
    assert result["unknown"] == [{"id": "label--1", "type": "label"}]


@pytest.mark.asyncio
async def test_stix_import_bundle_forgets_an_error_that_a_retry_fixed(monkeypatch):
    fake_client = _fake_client()
    helper = type(fake_client.stix2)

    def import_twice(self, **kw):
        item = json.loads(kw["json_data"])["objects"][0]
        with pytest.raises(ValueError):
            self.import_item({**item, "error": "LOCK_ERROR"})
        self.import_item(item)
        return [{"id": item["id"], "type": item["type"]}], []

    monkeypatch.setattr(helper, "import_bundle_from_json", import_twice)
    result = await _import(monkeypatch, fake_client, [{"type": "malware", "id": "malware--1"}])
    assert result["complete"] is True
    assert result["imported_count"] == 1


@pytest.mark.asyncio
async def test_stix_import_bundle_says_when_a_failed_object_was_partly_stored(monkeypatch):
    # pycti creates an observable first and its nested references after
    item = {"type": "file", "id": "file--1", "late_error": "MISSING_REFERENCE_ERROR"}
    result = await _import(monkeypatch, _fake_client(), [item])
    assert (result["imported_count"], result["failed_count"]) == (0, 1)
    assert result["rejected"][0]["reason"] == (
        "stored, but not completely: ValueError: MISSING_REFERENCE_ERROR"
    )


@pytest.mark.asyncio
async def test_stix_import_bundle_shortens_long_lists_but_not_the_counts(monkeypatch):
    objects = [{"type": "malware", "id": f"malware--{i}", "error": "x" * 5000} for i in range(1000)]
    result = await _import(monkeypatch, _fake_client(), objects)
    assert result["failed_count"] == 1000
    assert len(result["rejected"]) == 100
    assert "_note" in result
    assert len(json.dumps(result)) < stix_bundle._SIZE_LIMIT


@pytest.mark.asyncio
async def test_stix_import_bundle_with_the_real_pycti(monkeypatch):
    """The outcome is read from pycti's internals, so run the real import over a fake network."""
    api = OpenCTIApiClient("http://cti.example.com", "s3cret-token", perform_health_check=False)

    def send(request, **kwargs):
        body = json.loads(request.body)
        name = (body["variables"].get("input") or {}).get("name")
        if name == "refused":
            error = {"name": "FORBIDDEN_ACCESS", "message": "not allowed for s3cret-token"}
            reply = {"errors": [error]}
        elif "malwareAdd" in body["query"]:
            reply = {"data": {"malwareAdd": {"id": "internal-1", "entity_type": "Malware"}}}
        elif "labelAdd" in body["query"]:
            reply = {"data": {"labelAdd": {"id": "internal-2", "entity_type": "Label"}}}
        else:
            reply = {"data": {"vocabularyCategories": []}}
        response = requests.Response()
        response.status_code, response._content = 200, json.dumps(reply).encode()
        return response

    api.session.send = send
    client_module._hide_token(api.session, "s3cret-token")
    ids = [f"00000000-0000-4000-8000-00000000000{n}" for n in range(5)]
    result = await _import(
        monkeypatch,
        api,
        [
            {"type": "malware", "id": f"malware--{ids[0]}", "name": "stored"},
            {"type": "malware", "id": f"malware--{ids[1]}", "name": "refused"},
            {"type": "malware", "id": f"malware--{ids[2]}"},
            {"type": "label", "id": f"label--{ids[3]}", "value": "x", "color": "#fff"},
            {"type": "x-unsupported", "id": f"x-unsupported--{ids[4]}"},
        ],
    )

    rejected = {r["id"]: r["reason"] for r in result["rejected"]}
    assert result["imported_count"] == 1
    assert "FORBIDDEN_ACCESS" in rejected[f"malware--{ids[1]}"]
    assert "[redacted]" in rejected[f"malware--{ids[1]}"]
    assert "s3cret-token" not in json.dumps(result)
    assert "did not try" in rejected[f"x-unsupported--{ids[4]}"]
    assert rejected[f"malware--{ids[2]}"] == "KeyError: 'name'"
    assert len(rejected) == 3
    assert result["unknown"] == [{"id": f"label--{ids[3]}", "type": "label"}]
    assert result["complete"] is False


def _fake_full_client_with_stix2_helper():
    class Stix2:
        def get_stix_bundle_or_object_from_entity_id(self, **kw):
            return {}

        def export_list(self, **kw):
            return {}

        def import_bundle_from_json(self, **kw):
            return ([], [])

    fake = type("C", (), {})()
    fake.stix2 = Stix2()
    return fake


@pytest.mark.asyncio
async def test_register_all_read_only_includes_stix_export_not_import(monkeypatch):
    from opencti_mcp import client

    monkeypatch.setattr(client, "get_client", lambda: _fake_full_client_with_stix2_helper())
    mcp = FastMCP(name="t")
    tools_pkg.register_all(mcp, read_only=True)
    names = set(({t.name: t for t in await mcp.list_tools()}).keys())

    assert "stix_export_entity" in names
    assert "stix_import_bundle" not in names
