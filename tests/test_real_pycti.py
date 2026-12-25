"""Run every tool against the surface of the installed pycti, not a fake that accepts anything.

The client is a real ``OpenCTIApiClient`` (built offline) wrapped by ``create_autospec``, so a
helper or method that pycti lacks raises AttributeError. Arguments are checked only where pycti
declares them: most of its methods take **kwargs, and this test cannot see a wrong one there.
"""

from __future__ import annotations

import sys
from unittest.mock import create_autospec

from fastmcp import FastMCP
from pycti import OpenCTIApiClient

from opencti_mcp import client
from opencti_mcp.tools import _common, register_all

_ARGUMENTS = {"string": "x", "integer": 1, "array": [], "object": {}}


async def test_every_tool_calls_only_what_pycti_has(monkeypatch):
    real = OpenCTIApiClient("http://cti.example.com", "t", perform_health_check=False)
    api = create_autospec(real, instance=True)
    api.stix2.import_bundle_from_json.return_value = ([], [])
    mcp = FastMCP(name="t")
    register_all(mcp, read_only=False)
    for name, module in list(sys.modules.items()):
        if name.startswith("opencti_mcp.") and hasattr(module, "get_client"):
            monkeypatch.setattr(module, "get_client", lambda: api)
    assert client.get_client() is api

    failed = {}
    for tool in await mcp.list_tools():
        arguments = {
            key: _ARGUMENTS[tool.parameters["properties"][key]["type"]]
            for key in tool.parameters.get("required", [])
        }
        if "bundle_json" in arguments:
            arguments["bundle_json"] = '{"type": "bundle", "objects": []}'
        # _update and _delete stop before writing unless the object has the tool's type
        types = _common._ENTITY_TYPES.get(tool.name.rsplit("_", 1)[0], ("",))
        api.stix_domain_object.read.return_value = {"entity_type": types[0]}
        try:
            tool.fn(**arguments)
        except Exception as e:
            failed[tool.name] = f"{type(e).__name__}: {e}"
    assert failed == {}
