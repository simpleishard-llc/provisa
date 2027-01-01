# Copyright (c) 2026 Kenneth Stott
# Canary: ba3b65a1-d65e-4113-b8bf-066311af8dae
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A generated view's SQL is not edited (REQ-2281): it is changed at what generated it. The entity
for the entity views and an adopted golden record, the reference library for its documents and
sections tables, and the metrics for a view composed of them (REQ-1318). Its name, its columns'
aliases, masks, readers and row rules, and its refresh stay its steward's.

Every save of a table a person or a client makes asks :func:`generated_sql_refusal` (the update,
the registration, a view's deployment to its database). A generator writes its views through the
repository (``entities.views``, ``reference_library.domain_tables``, ``_metric_views``), which no
request reaches, so nothing a request states lets it through."""

# Requirements: REQ-1318, REQ-2281

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import select

from provisa.api.admin.types import MutationResult
from provisa.core.schema_org import registered_tables

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.models import Table


class Generator(NamedTuple):
    """What a view's SQL is generated from: ``entity`` (one entity's golden record, ``name`` the
    entity), ``entities``, ``library`` or ``metrics``."""

    kind: str
    name: str | None = None


_SAID = {
    "entity": "is generated from the entity {name!r}: change the entity",
    "entities": "is generated from the org's entities: change the entity",
    "library": "is generated from the reference library: change its documents",
    "metrics": "is generated from its metrics: change them, or which of them and which "
    "dimensions it is composed of",
}


def generator_of(row: Mapping[str, Any]) -> Generator | None:
    """What generates the SQL of the registered table ``row``; None for a view of someone's own
    and for every other table."""
    if row["golden_record"]:
        return Generator("entity", row["golden_record"]["entity"])
    kind = row["generated_kind"]
    if kind is not None:
        return Generator("library" if kind.startswith("library_") else "entities")
    return Generator("metrics") if row["view_metrics"] else None


#: The columns that say what generates a view (:func:`generator_of`).
MARKERS = ("golden_record", "view_metrics", "generated_kind")

_ADDRESS = ("source_id", "schema_name", "table_name")

#: A file of an environment's model, by its path (:mod:`provisa.core.env_project`).
_Files = dict[str, dict[str, Any]]


def file_generator(body: Mapping[str, Any]) -> Generator | None:
    """:func:`generator_of` of a table's file, which leaves out what is not set."""
    return generator_of({marker: body.get(marker) for marker in MARKERS})


def written_by_a_load(
    body: Mapping[str, Any], domain_id: str, uncompiled: Collection[tuple[str, str, str]]
) -> bool:
    """Whether a load writes the SQL of the view in this file of ``domain_id`` again from its
    generator (:meth:`provisa.core.generated_views.GeneratedViews.settle`), so what it says is
    replaced. The marker alone does not say so: a library table is written only under the name of
    its domain's, and a view composed of metrics only where it compiles. ``uncompiled``: those that
    did not before the load, by source, schema and table name; one it breaks refuses the load."""
    from provisa.reference_library.domain_tables import written_again

    by = file_generator(body)
    if by is None:
        return False
    if by.kind == "library":
        return written_again(body["generated_kind"], body["table_name"], domain_id)
    return by.kind == "metrics" and tuple(body[k] for k in _ADDRESS) not in uncompiled


def keeping_generated(incoming: _Files, current: _Files) -> tuple[_Files, _Files]:
    """``incoming``, written outside this control plane, with each view ``current`` holds as
    generated still so where its file no longer says it, its SQL the held one's; and those files
    as they came, by path. Text written by hand does not decide that a view is generated no more.
    A removed view is generated no more, as :func:`generated_sql_refusal` has it."""
    came: _Files = {}
    for path, held in current.items():
        body = incoming.get(path)
        if body is None or held.get("retired") or file_generator(held) is None:
            continue
        if file_generator(body) is None and all(body.get(k) == held.get(k) for k in _ADDRESS):
            came[path] = body
    kept = {
        path: {
            **body,
            **{k: current[path][k] for k in (*MARKERS, "view_sql") if k in current[path]},
        }
        for path, body in came.items()
    }
    return {**incoming, **kept}, came


async def replaced_definitions(conn: "Connection", came: _Files) -> list[str]:
    """Of the files ``came`` (:func:`keeping_generated`), the views whose SQL in the file is not
    the one the load stored for them, by name: the person who wrote it reads that it is not used."""
    from provisa.core.repositories.glossary import table_label

    named = []
    for body in came.values():
        row = (
            await conn.execute_core(
                select(
                    registered_tables.c.domain_id,
                    registered_tables.c.table_name,
                    registered_tables.c.alias,
                    registered_tables.c.view_sql,
                ).where(*(registered_tables.c[k] == body[k] for k in _ADDRESS))
            )
        ).one()
        if row.view_sql != body.get("view_sql"):
            named.append(table_label(row.domain_id, row.table_name, row.alias))
    return sorted(named)


def _refusal(view: str, by: Generator) -> MutationResult:
    params = {"view": view} if by.name is None else {"view": view, "entity": by.name}
    return MutationResult(
        success=False,
        message=f"The SQL of view {view!r} {_SAID[by.kind].format(name=by.name)}, or make a view "
        "of your own that reads it",
        code=f"schema.view_sql_from_{by.kind}",
        params=params,
    )


async def generated_sql_refusal(conn: "Connection", model: "Table") -> MutationResult | None:
    """Why this save of ``model`` may not be made, or None: it is a registered view whose SQL is
    generated, and the save gives it other SQL. A view composed of metrics takes another choice of
    them. An adopted golden record is a materialized view, and one no longer materialized would
    follow its entity no more, so it stays one.

    A removed view of either kind is generated no more: what is registered at its name is a view
    of its registrant's own. The entities and the library name their views themselves and write
    them at those names again, over whatever is there, so theirs are refused removed or not."""
    row = (
        await conn.execute_core(
            select(
                registered_tables.c.alias,
                registered_tables.c.table_name,
                registered_tables.c.view_sql,
                registered_tables.c.view_metrics,
                registered_tables.c.golden_record,
                registered_tables.c.generated_kind,
                registered_tables.c.retired,
            ).where(
                registered_tables.c.source_id == model.source_id,
                registered_tables.c.schema_name == model.schema_name,
                registered_tables.c.table_name == model.table_name,
            )
        )
    ).fetchone()
    if row is None:
        return None
    by = generator_of(row._mapping)
    if by is None or (row.retired and by.kind in ("entity", "metrics")):
        return None
    view = row.alias or row.table_name
    if by.kind == "metrics" and model.view_metrics is not None:
        return None
    if model.view_sql != row.view_sql or (by.kind != "metrics" and model.view_metrics is not None):
        return _refusal(view, by)
    if by.kind == "entity" and not model.materialize:
        return MutationResult(
            success=False,
            message=f"View {view!r} holds the golden records of the entity {by.name!r}, so it "
            "stays materialized; remove the view to stop adopting them",
            code="schema.golden_record_materialized",
            params={"view": view, "entity": by.name},
        )
    return None


def deploy_refusal(row: Mapping[str, Any]) -> MutationResult | None:
    """Why the view ``row`` may not be deployed as a view of its database, or None: its SQL is
    generated, and a deployed view's is no longer Provisa's to write."""
    by = generator_of(row)
    return None if by is None else _refusal(row["alias"] or row["table_name"], by)
