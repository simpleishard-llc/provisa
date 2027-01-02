# Copyright (c) 2026 Kenneth Stott
# Canary: 8ca01ac7-606d-4fd7-8150-53d0a088fe35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281, AN ADOPTED VIEW FOLLOWS ITS ENTITY: the materialized views domains adopted an entity's
golden records as, each written again from the entity.

The SQL of an adopted view is the entity's golden record's, whole: no one edits it. The columns it
registers are the adopter's choice of them, so what they left out stays out and what they named,
masked or granted stays so. A column is new to the view when the entity did not offer it at the last
sync and the adopter did not leave it out, which the view's ``golden_record`` records
(``GoldenRecord.columns``). One its entity lost and offers again is the same column: it returns with
the readers, masks and name it had. No column takes a name the view holds: another column's, a
computed column's, or a retired column's.

A view follows what feeds its columns too: a source its entity gained since gives its rules, once,
to the columns it feeds (REQ-1922, :func:`provisa.mv.source_rules.copy_source_rules`)."""

# Requirements: REQ-1922, REQ-2281

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

import sqlglot
from sqlalchemy import select
from sqlglot import exp

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.core.models import Table
    from provisa.core.repositories.integrity import Dependent
    from provisa.entities.views import Declared

log = logging.getLogger(__name__)


def with_kept(sql: str, kept: Iterable[str]) -> str:
    """``sql`` with each column of ``kept``, which the entity gives no value of, as NULL."""
    names = list(kept)
    if not names:
        return sql
    # REQ-913: writer -- the definition's own SQL, as the declaration rendered it.
    tree = sqlglot.parse_one(sql, read="postgres")
    assert isinstance(tree, exp.Select)
    empty = [exp.alias_(exp.cast(exp.null(), "text"), name, quoted=True) for name in names]
    return tree.select(*empty).sql(dialect="postgres")


async def column_users(
    conn: "Connection", table_id: int, column: str
) -> "tuple[list[Dependent], list[str]]":
    """What uses ``column`` of the view, as a save dropping it is refused for: the objects that
    refer to it, and the view's own computed columns that read it."""
    from provisa.compiler.computed_expand import inputs
    from provisa.core.repositories.computed_column import computed_reads
    from provisa.core.repositories.integrity import column_dependents

    reads = await computed_reads(conn, {table_id})
    return (
        await column_dependents(conn, table_id, column),
        [name for (_, name), read in reads.items() if column in inputs(read.expression)],
    )


async def kept_columns(conn: "Connection", table_id: int) -> list[str]:
    """The columns of the adopted view its entity no longer has, kept empty for what uses them."""
    from provisa.core.repositories import table as table_repo

    stored = await table_repo.get(conn, table_id)
    assert stored is not None  # listed by the caller in this transaction
    offered = stored["golden_record"].get("columns")
    if offered is None:
        return []  # not written from its entity yet: nothing has been kept
    return [c["column_name"] for c in stored["columns"] if c["column_name"] not in offered]


async def with_own_record(conn: "Connection", table: "Table") -> "Table":
    """``table``, as a configuration declares it, recording what this org's entity offered it: what
    the view registered here records, and nothing for one that is not registered. The file's own
    record is of the org it was written from."""
    from sqlalchemy import and_

    from provisa.core.schema_org import registered_tables as rt

    if table.golden_record is None:
        return table
    held = (
        await conn.execute_core(
            select(rt.c.golden_record).where(
                and_(
                    rt.c.source_id == table.source_id,
                    rt.c.schema_name == table.schema_name,
                    rt.c.table_name == table.table_name,
                    rt.c.retired.is_(False),
                )
            )
        )
    ).scalar_one_or_none()
    known = None
    if held is not None and held["entity"] == table.golden_record.entity:
        known = held.get("columns")
    record = table.golden_record.model_copy(update={"columns": known})
    return table.model_copy(update={"golden_record": record})


async def follow(conn: "Connection", golden: Mapping[str, "Declared"]) -> bool:
    """Bring each adopted view to its entity's golden record: ``golden``, by entity. A view whose
    entity declares none (out of service, or two of its values taking one name, which is reported
    where it is declared) is left as it is. True when a view changed."""
    from provisa.core.schema_org import registered_tables as rt
    from provisa.mv.source_rules import copy_source_rules, stored_rules
    from provisa.mv.source_tags import copy_source_tags, derived_columns

    rows = (
        await conn.execute_core(
            select(rt.c.id, rt.c.golden_record)
            .where(rt.c.golden_record.is_not(None), rt.c.retired.is_(False))
            .order_by(rt.c.id)
        )
    ).fetchall()
    following = {
        row.id: declared
        for row in rows
        if (declared := golden.get(row.golden_record["entity"])) is not None
    }
    if not following:
        return False
    # Before the rules are read: a returning column has the record of those it was given, so it is
    # given none of them again over what its owner made of them.
    for table_id, declared in following.items():
        await _restore_returned(conn, table_id, declared)
    before = await stored_rules(conn)
    tags_before = await derived_columns(conn)
    changed = False
    for table_id, declared in following.items():
        changed = await _follow(conn, table_id, declared) or changed
    # Asked of each, written again or not: a source its entity gains for a value it had leaves the
    # view's SQL as it was.
    await copy_source_rules(conn, before, only=set(following))
    await copy_source_tags(conn, tags_before, only=set(following))  # REQ-1375
    after = await stored_rules(conn)
    tags_after = await derived_columns(conn)
    return changed or any(
        after.columns.get(i) != before.columns.get(i)
        or tags_after[i].record != tags_before[i].record
        for i in following
    )


def _offered(declared: "Declared") -> list[str]:
    return [name for name, _type in declared.view.columns]


def _served_name(column: Mapping[str, Any]) -> str:
    return column["alias"] or column["column_name"]


def _known(
    stored: Mapping[str, Any], retired: Iterable[Mapping[str, Any]], offered: list[str]
) -> list[str] | None:
    """The columns that are not new to the view ``stored`` should its entity offer them: those the
    entity offered when it was last written, and those its adopter left out. None for a view that
    waits: it has a column its entity does not offer and its SQL does not give."""
    from provisa.compiler.view_expand import parsed_view
    from provisa.core.models import GoldenRecord

    definition = parsed_view(stored["view_sql"])
    assert isinstance(definition, exp.Query)
    held = {c["column_name"] for c in stored["columns"]}
    recorded = GoldenRecord.model_validate(stored["golden_record"]).columns
    if recorded is not None:
        # One kept empty at the last sync that the view has no more was taken out of it since.
        empty = [
            item.alias
            for item in definition.selects
            if isinstance(item, exp.Alias)
            and isinstance(item.this, exp.Cast)
            and isinstance(item.this.this, exp.Null)
        ]
        return recorded + [n for n in empty if n not in held and n not in recorded]
    # None recorded: adopting writes the entity's whole record, so the SQL gives what it offered
    # then. SQL that does not give the view's own columns is not that record, and what its adopter
    # left out of it is not known: the view is given none of what it lacks.
    given = definition.named_selects
    if not held <= set(given):
        if not held <= set(offered):
            return None
        given = offered
    return list(dict.fromkeys([*given, *(c["column_name"] for c in retired)]))


def _holder(
    name: str,
    columns: Iterable[Mapping[str, Any]],
    computed: Iterable[str],
    retired: Iterable[Mapping[str, Any]],
) -> str | None:
    """What of the view has the name ``name``: of ``columns``, of ``computed``, or of ``retired``,
    whose names stay theirs (REQ-2248). None where it is free."""
    for column in columns:
        if _served_name(column) == name:
            return f"column {column['column_name']!r}"
    if name in computed:
        return f"computed column {name!r}"
    for column in retired:
        if _served_name(column) == name:
            return f"retired column {column['column_name']!r}"
    return None


async def _restore_returned(conn: "Connection", table_id: int, declared: "Declared") -> None:
    """Restore each retired column of the view that its entity offers again, as it was: its
    readers, masks and name. One its adopter left out stays out, and one whose name something else
    of the view has now stays retired."""
    from provisa.core.repositories import table as table_repo
    from provisa.core.repositories.computed_column import computed_names

    retired = await table_repo.retired_columns(conn, table_id)
    if not retired:
        return
    offered = _offered(declared)
    stored = await table_repo.get(conn, table_id)
    assert stored is not None  # read in this transaction
    known = _known(stored, retired, offered)
    if known is None:
        return
    columns = list(stored["columns"])
    computed = await computed_names(conn, table_id)
    for column in retired:
        name = column["column_name"]
        if name not in offered or name in known:
            continue
        others = [c for c in retired if c["column_name"] != name]
        if _holder(_served_name(column), columns, computed, others) is None:
            await table_repo.restore_column(conn, table_id, name)
            columns.append(column)


async def _follow(conn: "Connection", table_id: int, declared: "Declared") -> bool:
    from provisa.core.models import Column, GoldenRecord, Table
    from provisa.core.repositories import table as table_repo
    from provisa.core.repositories.computed_column import computed_names

    stored = await table_repo.get(conn, table_id)
    assert stored is not None  # read in this transaction
    retired = {c["column_name"]: c for c in await table_repo.retired_columns(conn, table_id)}
    computed_columns = await computed_names(conn, table_id)
    marker = GoldenRecord.model_validate(stored["golden_record"])
    held = {c["column_name"]: c for c in stored["columns"]}
    offered = _offered(declared)
    known = _known(stored, retired.values(), offered)
    if known is None:
        # Declared with a column its entity does not offer: what feeds it may not be registered
        # yet, as at the first load of an org. Nothing its file states of the column is dropped.
        log.info(
            "adopted view %r waits to be written from entity %r, which has no %s",
            stored["table_name"],
            marker.entity,
            ", ".join(name for name in held if name not in offered),
        )
        return False

    said: list[tuple] = []  # told once, when the view is written, not by every model build after it
    gained = []
    for name in offered:
        if name in held or name in known:
            continue
        # A retired column returns under the name it had.
        takes = _served_name(retired[name]) if name in retired else name
        others = [c for c in retired.values() if c["column_name"] != name]
        holder = _holder(takes, stored["columns"], computed_columns, others)
        if holder is not None:
            said.append(
                (
                    "adopted view %r is given no column %r of entity %r: its %s has that name",
                    stored["table_name"],
                    takes,
                    marker.entity,
                    holder,
                )
            )
            continue
        gained.append(name)

    kept = []
    for name in (n for n in held if n not in offered):
        dependents, computed = await column_users(conn, table_id, name)
        if dependents or computed:
            kept.append(name)
            said.append(
                (
                    "adopted view %r keeps column %r, which entity %r no longer has, empty: "
                    "used by %s",
                    stored["table_name"],
                    name,
                    marker.entity,
                    ", ".join([f"{d.ref.kind} {d.label}" for d in dependents] + computed),
                )
            )

    sql = with_kept(declared.sql, kept)
    # One refused its name is not recorded: it is still new when the name is free. One the adopter
    # left out stays recorded though the entity has it no more.
    recorded = [n for n in offered if n in held or n in known or n in gained]
    recorded += [n for n in known if n not in held and n not in offered]
    columns = [n for n in held if n in offered or n in kept] + gained
    if sql == stored["view_sql"] and recorded == marker.columns and columns == list(held):
        return False
    for message in said:
        log.warning(*message)
    stated = Table(
        source_id=stored["source_id"],
        domain_id=stored["domain_id"],
        schema_name=stored["schema_name"],
        table_name=stored["table_name"],
        view_sql=sql,
        materialize=True,
        golden_record=marker.model_copy(update={"columns": recorded}),
        columns=[
            Column(name=n, data_type=held[n]["data_type"], visible_to=held[n]["visible_to"] or [])
            if n in held
            else Column(name=n, data_type="varchar", visible_to=[])
            for n in columns
        ],
    )
    await table_repo.upsert(conn, await table_repo.keep_unstated(conn, stated))
    return True
