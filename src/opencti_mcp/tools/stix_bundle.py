from __future__ import annotations

import copy
import json
import threading
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from ..client import get_client
from ._common import _SIZE_LIMIT, READ, WRITE

_MAX_LISTED = 100  # rejected or unknown objects named in one result
_MAX_REASON = 500  # characters
# Imports share pycti's object cache and retry header, which are not thread-safe.
_IMPORT_LOCK = threading.Lock()


def _refuse_operations(objects: list[dict]) -> None:
    """pycti obeys `opencti_operation` (delete, merge, share, send_email, ...) instead of importing."""
    found = [
        str(item.get("id"))[:100]
        for item in objects
        if any(
            "opencti_operation" in part
            for part in (item, *(item.get("extensions") or {}).values())
            if part is not None
        )
    ]
    if found:
        raise ValueError(
            f"Nothing was imported: {len(found)} object(s) carry an `opencti_operation`, which would "
            "make OpenCTI delete, merge, share or otherwise act on data instead of importing it. "
            f"First: {', '.join(found[:5])}"
        )


def _import_bundle(stix2: Any, bundle_json: str, update: bool) -> dict[str, Any]:
    """Import a bundle and report what became of each object.

    pycti's own return value cannot be used for that: it lists a rejected object as imported and
    leaves out the ones it drops. So watch the two methods that know, on a copy of the shared helper:
    import_item raises the reason, and set_in_cache is given the object's id once OpenCTI has
    returned the stored object.
    """
    _refuse_operations(json.loads(bundle_json).get("objects", []))
    stix2 = copy.copy(stix2)
    import_item, set_in_cache = stix2.import_item, stix2.set_in_cache
    errors: dict[str, str] = {}
    stored: set[str] = set()

    def watched_import_item(item: dict, *args: Any, **kwargs: Any) -> Any:
        errors.pop(item["id"], None)  # pycti retries some errors: the last attempt counts
        try:
            result = import_item(item, *args, **kwargs)
        except Exception as e:
            errors[item["id"]] = f"{type(e).__name__}: {e}"[:_MAX_REASON]
            raise
        if result is False:  # pycti 6.8 returns this instead of raising
            errors[item["id"]] = "pycti gave no reason"
        return result

    def watched_set_in_cache(data_id: str, data: Any) -> None:
        stored.add(data_id)
        set_in_cache(data_id, data)

    stix2.import_item, stix2.set_in_cache = watched_import_item, watched_set_in_cache
    listed, _ = stix2.import_bundle_from_json(json_data=bundle_json, update=update)
    listed_ids = {item["id"] for item in listed}

    imported_count = 0
    rejected, unknown = [], []
    objects = {item["id"]: item["type"] for item in json.loads(bundle_json)["objects"]}
    for id_, type_ in objects.items():
        if id_ in errors:
            partly = "stored, but not completely: " if id_ in stored else ""
            rejected.append({"id": id_, "type": type_, "reason": partly + errors[id_]})
        elif id_ in stored:
            imported_count += 1
        elif id_ in listed_ids:
            unknown.append({"id": id_, "type": type_})
        else:
            reason = "pycti did not try to import it: unsupported type or missing reference"
            rejected.append({"id": id_, "type": type_, "reason": reason})

    result = {
        "complete": not rejected and not unknown,
        "imported_count": imported_count,
        "failed_count": len(rejected),
        "unknown_count": len(unknown),
        "rejected": rejected[:_MAX_LISTED],
        "unknown": unknown[:_MAX_LISTED],
    }
    if max(len(rejected), len(unknown)) > _MAX_LISTED:
        result["_note"] = (
            f"Only the first {_MAX_LISTED} objects of each list are shown; the counts are complete."
        )
    return result


def register(mcp: FastMCP, *, read_only: bool) -> None:
    @mcp.tool(
        name="stix_export_entity",
        description="Export a single entity as a STIX 2 bundle/object.",
        annotations=READ,
    )
    def _stix_export_entity(
        entity_type: Annotated[
            str, Field(description="Entity type, e.g. 'Malware', 'Indicator', 'Report'")
        ],
        entity_id: Annotated[str, Field(description="Entity id")],
        mode: Annotated[
            str, Field(description="'simple' or 'full' (full includes related files)")
        ] = "simple",
    ) -> Any:
        bundle = get_client().stix2.get_stix_bundle_or_object_from_entity_id(
            entity_type=entity_type, entity_id=entity_id, mode=mode
        )
        # pycti only logs a miss or an unknown type, and returns an empty bundle
        if not bundle.get("objects"):
            raise ValueError(
                f"Nothing to export: no {entity_type} found with id {entity_id}. Check the id and "
                "the entity type, which is case-sensitive (e.g. 'Malware', not 'malware')."
            )
        return bundle

    @mcp.tool(
        name="stix_export_list",
        description=(
            "Export up to `first` entities of a given type as a STIX 2 bundle. "
            "If the resulting bundle would exceed the response size limit, returns a "
            "small note (with object_count) instead of the oversized bundle."
        ),
        annotations=READ,
    )
    def _stix_export_list(
        entity_type: Annotated[
            str, Field(description="Entity type, e.g. 'Malware', 'Indicator', 'Report'")
        ],
        first: Annotated[
            int, Field(description="Max entities to include in the bundle (1-500)", ge=1, le=500)
        ] = 25,
        mode: Annotated[
            str, Field(description="'simple' or 'full' (full includes related files)")
        ] = "simple",
    ) -> Any:
        client = get_client()
        entities = client.stix_core_object.list(
            types=[entity_type],
            first=first,
            withPagination=True,
            withFiles=(mode == "full"),
        )["entities"]
        bundle = client.stix2.export_selected(entities_list=entities, mode=mode)
        if len(json.dumps(bundle, default=str)) > _SIZE_LIMIT:
            return {
                "_note": (
                    f"Export of '{entity_type}' exceeds the response size limit even at first={first}. "
                    "Lower `first`, narrow the entity_type, or use stix_export_entity for a single entity."
                ),
                "entity_type": entity_type,
                "first": first,
                "object_count": len(bundle.get("objects", [])),
            }
        return bundle

    if read_only:
        return

    @mcp.tool(
        name="stix_import_bundle",
        description=(
            "Import a STIX 2 bundle into OpenCTI. This CREATES/updates data in OpenCTI: "
            "a bulk write that can add or modify many entities and relationships. "
            "A bundle with an `opencti_operation` on any object is refused whole. "
            "It succeeded only if `complete` is true. Otherwise `rejected` names the objects that "
            "failed, with the reason, and `unknown` those whose outcome pycti does not report."
        ),
        annotations=WRITE,
    )
    def _stix_import_bundle(
        bundle_json: Annotated[str, Field(description="A STIX bundle as a JSON string")],
        update: Annotated[
            bool,
            Field(
                description=(
                    "Does not protect existing entities: OpenCTI always upserts them, even when false. "
                    "True also allows force-merging existing entities when one object matches several."
                )
            ),
        ] = False,
    ) -> Any:
        with _IMPORT_LOCK:
            return _import_bundle(get_client().stix2, bundle_json, update)
