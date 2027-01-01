# Copyright (c) 2026 Kenneth Stott
# Canary: 0c7e4b2a-5d91-4f63-a8e2-71b9d40f6c38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the Power BI APIs answer, as the source's rows and as BI models (REQ-2495).

Three answers are read, each as Microsoft documents it:

- the admin scanner's result (``GET admin/workspaces/scanResult/{scanId}``, asked for with
  ``datasetSchema``, ``datasetExpressions``, ``datasourceDetails`` and ``lineage``): workspaces,
  their semantic models (``datasets``) with tables, columns, measures (their DAX) and source
  expressions, their reports and dashboards, and the data source instances;
- each semantic model's definition in TMSL (Fabric ``getDefinition?format=TMSL``, its
  ``model.bim`` part): its relationships, and each column's description and source column. The
  scanner's own ``relationships`` is not read: Microsoft does not document its shape;
- the activity log (``GET admin/activityevents``): one event per action, each with the Power BI
  user who took it.

A model table's backing table is read from its source expression (Power Query M): a connector call
naming a server and a database (``Sql.Database("server", "db")``, likewise PostgreSQL, MySQL and
Oracle) and the navigation step naming the schema and the item. A step that refers to a shared
expression of the model is read through it. Anything else -- a native query, a file, a web call
-- leaves the table unresolved, with why.
"""

# Requirements: REQ-2495
from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from provisa.discovery.bi_model import (
    Backing,
    BICardinality,
    BIColumn,
    BIMeasure,
    BIModel,
    BIRelationship,
    BITable,
)

#: The served tables, each its columns as (name, Python type name) in order, and its key.
TABLES: Mapping[str, tuple[tuple[tuple[str, str], ...], tuple[str, ...]]] = {
    "workspaces": (
        (
            ("id", "str"),
            ("name", "str"),
            ("type", "str"),
            ("state", "str"),
            ("description", "str"),
            ("capacity_id", "str"),
        ),
        ("id",),
    ),
    "semantic_models": (
        (
            ("id", "str"),
            ("workspace_id", "str"),
            ("name", "str"),
            ("description", "str"),
            ("configured_by", "str"),
            ("target_storage_mode", "str"),
            ("created_at", "datetime"),
        ),
        ("id",),
    ),
    "model_tables": (
        (
            ("semantic_model_id", "str"),
            ("name", "str"),
            ("description", "str"),
            ("is_hidden", "bool"),
            ("source_expression", "str"),
            ("backing_server", "str"),
            ("backing_database", "str"),
            ("backing_schema", "str"),
            ("backing_table", "str"),
            ("unresolved", "str"),
        ),
        ("semantic_model_id", "name"),
    ),
    "model_columns": (
        (
            ("semantic_model_id", "str"),
            ("table_name", "str"),
            ("name", "str"),
            ("data_type", "str"),
            ("description", "str"),
            ("source_column", "str"),
            ("is_hidden", "bool"),
        ),
        ("semantic_model_id", "table_name", "name"),
    ),
    "measures": (
        (
            ("semantic_model_id", "str"),
            ("table_name", "str"),
            ("name", "str"),
            ("expression", "str"),
            ("description", "str"),
            ("is_hidden", "bool"),
        ),
        ("semantic_model_id", "table_name", "name"),
    ),
    "relationships": (
        (
            ("semantic_model_id", "str"),
            ("name", "str"),
            ("from_table", "str"),
            ("from_column", "str"),
            ("to_table", "str"),
            ("to_column", "str"),
            ("cardinality", "str"),
            ("cross_filtering", "str"),
            ("is_active", "bool"),
        ),
        ("semantic_model_id", "name"),
    ),
    "reports": (
        (
            ("id", "str"),
            ("workspace_id", "str"),
            ("semantic_model_id", "str"),
            ("name", "str"),
            ("report_type", "str"),
            ("created_at", "datetime"),
            ("modified_at", "datetime"),
            ("modified_by", "str"),
        ),
        ("id",),
    ),
    "dashboards": (
        (
            ("id", "str"),
            ("workspace_id", "str"),
            ("name", "str"),
            ("is_read_only", "bool"),
        ),
        ("id",),
    ),
    "activity_events": (
        (
            ("id", "str"),
            ("creation_time", "datetime"),
            ("operation", "str"),
            ("activity", "str"),
            ("user_id", "str"),
            ("workspace_id", "str"),
            ("item_name", "str"),
            ("dataset_id", "str"),
            ("report_id", "str"),
            ("artifact_kind", "str"),
            ("is_success", "bool"),
        ),
        ("id",),
    ),
}

#: The served tables' columns that are prose (REQ-2282): the descriptions people wrote.
PROSE: Mapping[str, tuple[str, ...]] = {
    "workspaces": ("description",),
    "semantic_models": ("description",),
    "model_tables": ("description",),
    "model_columns": ("description",),
    "measures": ("description",),
}

#: The relationships between the served tables: (name, from table, column, to table, column).
RELATIONSHIPS: tuple[tuple[str, str, str, str, str], ...] = (
    ("semantic_model_workspace", "semantic_models", "workspace_id", "workspaces", "id"),
    ("report_workspace", "reports", "workspace_id", "workspaces", "id"),
    ("report_semantic_model", "reports", "semantic_model_id", "semantic_models", "id"),
    ("dashboard_workspace", "dashboards", "workspace_id", "workspaces", "id"),
    ("model_table_semantic_model", "model_tables", "semantic_model_id", "semantic_models", "id"),
    ("model_column_semantic_model", "model_columns", "semantic_model_id", "semantic_models", "id"),
    ("measure_semantic_model", "measures", "semantic_model_id", "semantic_models", "id"),
    ("relationship_semantic_model", "relationships", "semantic_model_id", "semantic_models", "id"),
    ("activity_workspace", "activity_events", "workspace_id", "workspaces", "id"),
)

#: An M connector call naming a server and a database, and the connector's name.
_CONNECTOR = re.compile(
    r'\b(?P<kind>Sql|PostgreSQL|MySQL|Oracle)\.Database\(\s*"(?P<server>[^"]+)"\s*,\s*'
    r'"(?P<database>[^"]+)"'
)
#: An M navigation step naming a schema and an item.
_NAVIGATION = re.compile(
    r'\{\s*\[\s*Schema\s*=\s*"(?P<schema>[^"]+)"\s*,\s*Item\s*=\s*"(?P<item>[^"]+)"'
)
#: An M step that is a name: ``Source = Revenues``, or ``Source = #"Shared Name"``.
_REFERENCE = re.compile(r'=\s*(?:#"(?P<quoted>[^"]+)"|(?P<bare>[A-Za-z_]\w*))\s*[,\n]')


class AnswerRefused(ValueError):
    """An answer of a Power BI API that lacks what its documentation says it holds."""


@dataclass(frozen=True)
class Snapshot:
    """One read of the Power BI APIs: each served table's rows, and each semantic model."""

    rows: dict[str, list[dict[str, Any]]]
    models: tuple[BIModel, ...]


def _required(entry: Mapping[str, Any], key: str, what: str) -> Any:
    if key not in entry:
        raise AnswerRefused(f"{what} holds no {key}")
    return entry[key]


def _backing_in(expression: str, shared: Mapping[str, str], seen: frozenset[str]) -> Backing | str:
    connector = _CONNECTOR.search(expression)
    navigation = _NAVIGATION.search(expression)
    if connector is not None and navigation is not None:
        return Backing(
            f"{connector.group('kind')}.Database",
            connector.group("server"),
            connector.group("database"),
            navigation.group("schema"),
            navigation.group("item"),
        )
    if "Value.NativeQuery" in expression:
        return "its source is a native query, which names no one table"
    for found in _REFERENCE.finditer(expression):
        name = found.group("bare") if found.group("quoted") is None else found.group("quoted")
        if name in shared and name not in seen:
            return _backing_in(shared[name], shared, seen | {name})
    if connector is not None:
        return "its source names a database but no schema and item in it"
    return "its source expression names no database table"


def backing(expression: str, shared: Mapping[str, str]) -> Backing | str:
    """The table behind a source ``expression``, or why it names none. ``shared``: the model's
    shared expressions by name."""
    return _backing_in(expression, shared, frozenset())


def _cardinality(relationship: Mapping[str, Any]) -> BICardinality:
    # TMSL: fromCardinality defaults to "many" and toCardinality to "one" (the Tabular Object
    # Model's SingleColumnRelationship defaults); a definition omits a property at its default.
    start = relationship.get("fromCardinality", "many")
    end = relationship.get("toCardinality", "one")
    pair = (start, end)
    if pair == ("many", "one"):
        return "many-to-one"
    if pair == ("one", "many"):
        return "one-to-many"
    if pair == ("one", "one"):
        return "one-to-one"
    if pair == ("many", "many"):
        return "many-to-many"
    raise AnswerRefused(f"a relationship's cardinality {start}-to-{end} is none TMSL states")


def model_bim(definition: Mapping[str, Any]) -> dict[str, Any]:
    """The ``model.bim`` of a TMSL definition answer, decoded."""
    parts = _required(
        _required(definition, "definition", "a definition answer"), "parts", "a definition"
    )
    found = [p for p in parts if p.get("path") == "model.bim"]
    if len(found) != 1:
        raise AnswerRefused("a TMSL definition holds no one model.bim part")
    return json.loads(base64.b64decode(found[0]["payload"]))


def _tmsl_columns(bim: Mapping[str, Any]) -> dict[tuple[str, str], Mapping[str, Any]]:
    model = _required(bim, "model", "model.bim")
    return {
        (t["name"], c["name"]): c
        for t in _required(model, "tables", "model.bim's model")
        for c in t.get("columns", ())
    }


def _model(
    source_id: str,
    dataset: Mapping[str, Any],
    bim: Mapping[str, Any],
    rows: dict[str, list[dict[str, Any]]],
) -> BIModel:
    dataset_id = _required(dataset, "id", "a semantic model")
    name = _required(dataset, "name", f"semantic model {dataset_id}")
    shared = {e["name"]: e["expression"] for e in dataset.get("expressions", ())}
    tmsl = _tmsl_columns(bim)
    tables: list[BITable] = []
    measures: list[BIMeasure] = []
    for t in _required(dataset, "tables", f"semantic model {name}"):
        sources = t.get("source", ())
        expression = sources[0]["expression"] if sources else None
        backed: Backing | str = (
            "it has no source expression" if expression is None else backing(expression, shared)
        )
        columns = []
        for c in t.get("columns", ()):
            # A column the definition does not hold (a calculated one) has no description or
            # source column there: both are not carried.
            defined = tmsl.get((t["name"], c["name"]))
            column = BIColumn(
                c["name"],
                c.get("dataType"),
                None if defined is None else defined.get("description"),
                None if defined is None else defined.get("sourceColumn"),
            )
            columns.append(column)
            rows["model_columns"].append(
                {
                    "semantic_model_id": dataset_id,
                    "table_name": t["name"],
                    "name": c["name"],
                    "data_type": column.data_type,
                    "description": column.description,
                    "source_column": column.source_column,
                    "is_hidden": c.get("isHidden", False),
                }
            )
        held = backed if isinstance(backed, Backing) else None
        reason = backed if isinstance(backed, str) else None
        tables.append(
            BITable(
                t["name"],
                t.get("description"),
                tuple(columns),
                held,
                reason,
            )
        )
        rows["model_tables"].append(
            {
                "semantic_model_id": dataset_id,
                "name": t["name"],
                "description": t.get("description"),
                "is_hidden": t.get("isHidden", False),
                "source_expression": expression,
                "backing_server": None if held is None else held.server,
                "backing_database": None if held is None else held.database,
                "backing_schema": None if held is None else held.schema,
                "backing_table": None if held is None else held.table,
                "unresolved": reason,
            }
        )
        for m in t.get("measures", ()):
            measures.append(
                BIMeasure(m["name"], t["name"], m["expression"], "dax", m.get("description"))
            )
            rows["measures"].append(
                {
                    "semantic_model_id": dataset_id,
                    "table_name": t["name"],
                    "name": m["name"],
                    "expression": m["expression"],
                    "description": m.get("description"),
                    "is_hidden": m.get("isHidden", False),
                }
            )
    relationships = []
    for r in _required(bim, "model", "model.bim").get("relationships", ()):
        cardinality = _cardinality(r)
        relationships.append(
            BIRelationship(
                r["fromTable"], r["fromColumn"], r["toTable"], r["toColumn"], cardinality, r["name"]
            )
        )
        rows["relationships"].append(
            {
                "semantic_model_id": dataset_id,
                "name": r["name"],
                "from_table": r["fromTable"],
                "from_column": r["fromColumn"],
                "to_table": r["toTable"],
                "to_column": r["toColumn"],
                "cardinality": cardinality,
                # TMSL: crossFilteringBehavior defaults to oneDirection, isActive to true.
                "cross_filtering": r.get("crossFilteringBehavior", "oneDirection"),
                "is_active": r.get("isActive", True),
            }
        )
    return BIModel(source_id, name, tuple(tables), tuple(relationships), tuple(measures))


def snapshot(
    source_id: str,
    scan: Mapping[str, Any],
    definitions: Mapping[str, Mapping[str, Any]],
    events: Iterable[Mapping[str, Any]],
) -> Snapshot:
    """The rows and models of one read: the scanner's ``scan`` result, each semantic model's
    TMSL ``definitions`` answer by its id, and the activity log's ``events``."""
    rows: dict[str, list[dict[str, Any]]] = {name: [] for name in TABLES}
    models: list[BIModel] = []
    for w in _required(scan, "workspaces", "a scan result"):
        rows["workspaces"].append(
            {
                "id": w["id"],
                "name": w.get("name"),
                "type": w.get("type"),
                "state": w.get("state"),
                "description": w.get("description"),
                "capacity_id": w.get("capacityId"),
            }
        )
        for d in w.get("datasets", ()):
            if d["id"] not in definitions:
                raise AnswerRefused(f"semantic model {d['id']} was read without its definition")
            rows["semantic_models"].append(
                {
                    "id": d["id"],
                    "workspace_id": w["id"],
                    "name": d["name"],
                    "description": d.get("description"),
                    "configured_by": d.get("configuredBy"),
                    "target_storage_mode": d.get("targetStorageMode"),
                    "created_at": d.get("createdDate"),
                }
            )
            models.append(_model(source_id, d, model_bim(definitions[d["id"]]), rows))
        for r in w.get("reports", ()):
            rows["reports"].append(
                {
                    "id": r["id"],
                    "workspace_id": w["id"],
                    "semantic_model_id": r.get("datasetId"),
                    "name": r.get("name"),
                    "report_type": r.get("reportType"),
                    "created_at": r.get("createdDateTime"),
                    "modified_at": r.get("modifiedDateTime"),
                    "modified_by": r.get("modifiedBy"),
                }
            )
        for b in w.get("dashboards", ()):
            rows["dashboards"].append(
                {
                    "id": b["id"],
                    "workspace_id": w["id"],
                    "name": b.get("displayName"),
                    "is_read_only": b.get("isReadOnly"),
                }
            )
    for e in events:
        rows["activity_events"].append(
            {
                "id": _required(e, "Id", "an activity event"),
                "creation_time": _required(e, "CreationTime", "an activity event"),
                "operation": e.get("Operation"),
                "activity": e.get("Activity"),
                "user_id": e.get("UserId"),
                "workspace_id": e.get("WorkspaceId"),
                "item_name": e.get("ItemName"),
                "dataset_id": e.get("DatasetId"),
                "report_id": e.get("ReportId"),
                "artifact_kind": e.get("ArtifactKind"),
                "is_success": e.get("IsSuccess"),
            }
        )
    return Snapshot(rows, tuple(models))
