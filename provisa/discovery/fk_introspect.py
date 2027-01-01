# Copyright (c) 2026 Kenneth Stott
# Canary: 49ba1bbe-25c1-44e9-af30-ac6b60255c43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holders.

"""FK introspection for automatic relationship discovery (Hasura-style).

Reads the FK constraints between a registered table and the other registered tables of its
source -- PostgreSQL's information_schema, or the source kind's own catalog reader
(``declared_keys``: MySQL, SQL Server, SQLite, DuckDB and the rest) -- then inserts BOTH
directions of each relationship with ON CONFLICT DO NOTHING so existing ones are never
overwritten. A key a relationship already joins is skipped, and so is one whose column is not
registered on its table (REQ-2400). So is a key between tables of two domains: a registered
relationship is what lets a role out of its domains (REQ-440, REQ-444), so one is registered by a
person, never by the source's constraint alone.

Relationship IDs:
  many-to-one  fk__{fk_table}__{fk_column}__to__{ref_table}
  one-to-many  fk__{ref_table}__from__{fk_table}__{fk_column}

Alias naming follows Hasura convention:
  many-to-one  → ref_table name  (e.g. "users")
  one-to-many  → fk_table name   (e.g. "orders")
  Disambiguated with _by_{fk_column} when alias would collide, then the table
  (provisa.core.relationship_naming, REQ-415); a derived GraphQL field or Cypher
  type that would collide is pinned under a name told apart the same way.
"""

from __future__ import annotations

from provisa.discovery.declared_keys import READERS, ForeignKey, declared_keys, foreign_keys
from provisa.transpiler.catalog_read import catalog_statement

# complexity-gate: allow-ble=3 reason="best-effort constraint introspection over a pluggable set of RDB drivers whose failure taxonomy is unbounded (unreachable source, missing information_schema/PRAGMA, transient driver error): govdata FK fetch, UNIQUE-constraint introspection (REQ-1093), and per-table FK auto-registration each log and return an empty/zero result so one source's metadata read never fails registration or the introspection of other tables"

import logging
from typing import TYPE_CHECKING

from provisa.core.inflection import plural, singular

if TYPE_CHECKING:
    from provisa.core.database import Connection

_log = logging.getLogger(__name__)


# Requirements: REQ-018, REQ-399, REQ-413, REQ-414, REQ-415, REQ-2400

# ---------------------------------------------------------------------------
# SQL templates per dialect
# ---------------------------------------------------------------------------

# A foreign key's referenced columns are read from the key it references: the constraint's
# row in ``referential_constraints`` names that key (``unique_constraint_schema`` / ``_name``),
# and each foreign-key column's ``position_in_unique_constraint`` is the position of the column
# it is paired with in that key. So a composite key keeps its pairing, column by column, and a
# foreign key listed in another order than the key it references is still paired correctly.
# ``constraint_column_usage`` cannot say this (it lists the referenced columns with no pairing,
# so a two-column key came back as four pairs), and the Calcite pgwire servers do not serve it.
# Standard information_schema only, so one query serves PostgreSQL and every source that speaks
# its wire protocol.
_PG_FK_PAIRS = """
FROM information_schema.table_constraints      AS tc
JOIN information_schema.key_column_usage       AS kcu
    ON kcu.constraint_schema = tc.constraint_schema
   AND kcu.constraint_name   = tc.constraint_name
   AND kcu.table_schema      = tc.table_schema
   AND kcu.table_name        = tc.table_name
JOIN information_schema.referential_constraints AS rc
    ON rc.constraint_schema = tc.constraint_schema
   AND rc.constraint_name   = tc.constraint_name
JOIN information_schema.key_column_usage       AS pk
    ON pk.constraint_schema = rc.unique_constraint_schema
   AND pk.constraint_name   = rc.unique_constraint_name
   AND pk.ordinal_position  = kcu.position_in_unique_constraint
WHERE tc.constraint_type = 'FOREIGN KEY'
"""

# Outbound: FKs defined ON this table → ref table (many-to-one). REQ-913: its two values are the
# schema ($1) and the table ($2).
_PG_OUTBOUND = (
    """
SELECT
    tc.constraint_name      AS fk_name,
    kcu.column_name          AS fk_column,
    pk.table_name           AS ref_table,
    pk.column_name          AS ref_column
"""
    + _PG_FK_PAIRS
    + """
  AND tc.table_schema    = $1
  AND tc.table_name      = $2
ORDER BY tc.constraint_name, kcu.ordinal_position
"""
)

# Inbound: OTHER tables have FKs pointing TO this table (one-to-many)
_PG_INBOUND = (
    """
SELECT
    kcu.table_name           AS fk_table,
    kcu.column_name          AS fk_column,
    pk.column_name          AS ref_column
"""
    + _PG_FK_PAIRS
    + """
  AND pk.table_schema   = $1
  AND pk.table_name     = $2
ORDER BY kcu.table_name, tc.constraint_name, kcu.ordinal_position
"""
)


#: Source types whose foreign keys are read by the PostgreSQL query above over a pooled driver.
#: MySQL and MariaDB are not among them: they have no ``constraint_column_usage``, so the
#: earlier query never returned a row for them, and their ``referential_constraints`` names
#: every table's primary key ``PRIMARY``, so this query would pair a foreign key with every
#: primary key of the schema. They need a reader of their own (``referenced_table_name``).
_PG_FK_TYPES = ("postgresql", "postgres")


async def _constraint_driver(source_pools, source_type_lower: str, source_id: str):
    """``(driver, close)`` for reading ``source_id``'s declared constraints as PostgreSQL: the
    source's pooled driver, or — for a source read through its bundled Calcite pgwire server
    (its descriptor's ``pgwire_replica``) — a connection to that server, the endpoint the
    engines attach. ``(None, None)`` for a source that is neither. Raises
    ``SourceStillStartingError`` while a server has not begun listening."""
    if source_type_lower in _PG_FK_TYPES:
        if not source_pools.has(source_id):
            return None, None
        return source_pools.get(source_id), None
    from provisa.core.source_type_descriptor import types_with

    if source_type_lower not in types_with("pgwire_replica"):
        return None, None
    import asyncio

    from provisa.api.admin.schema_query import _source_for_introspection
    from provisa.executor.drivers.pgwire_server import PgwireServerDriver
    from provisa.federation.pgwire_endpoint import sign_in_password
    from provisa.federation.pgwire_replica import ensure_endpoint_for_discovery

    source = await _source_for_introspection(source_id)
    if source is None:
        raise LookupError(f"source {source_id!r} is not registered")
    ports = await asyncio.to_thread(ensure_endpoint_for_discovery, source)
    driver = PgwireServerDriver()
    # What the bundled server accepts: one database, signed in with the source's password.
    await driver.connect(
        ports.pgwire_host, ports.pgwire_port, "provisa", "provisa", sign_in_password(source)
    )
    return driver, driver.close


async def _pg_fks(
    driver,
    schema_name: str,
    table_name: str,
) -> list[dict]:  # REQ-018, REQ-413
    """Return normalized FK rows from PostgreSQL information_schema.

    Each dict: fk_table, fk_column, ref_table, ref_column.
    Deduplicates across outbound+inbound so registering either table
    produces the same canonical set.
    """
    seen: set[tuple] = set()
    results: list[dict] = []

    out_rows = await driver.execute(
        catalog_statement(_PG_OUTBOUND, "postgres", driver.bind_style, (schema_name, table_name))
    )
    for row in out_rows.rows:
        _name, fk_col, ref_tbl, ref_col = row
        key = (table_name, fk_col, ref_tbl, ref_col)
        if key not in seen:
            seen.add(key)
            results.append(
                {
                    "fk_table": table_name,
                    "fk_column": fk_col,
                    "ref_table": ref_tbl,
                    "ref_column": ref_col,
                }
            )

    in_rows = await driver.execute(
        catalog_statement(_PG_INBOUND, "postgres", driver.bind_style, (schema_name, table_name))
    )
    for row in in_rows.rows:
        fk_tbl, fk_col, ref_col = row
        key = (fk_tbl, fk_col, table_name, ref_col)
        if key not in seen:
            seen.add(key)
            results.append(
                {
                    "fk_table": fk_tbl,
                    "fk_column": fk_col,
                    "ref_table": table_name,
                    "ref_column": ref_col,
                }
            )

    return results


async def introspect_fk_constraints(  # REQ-018, REQ-413
    source_pools,
    source_type: str,
    source_id: str,
    schema_name: str,
    table_name: str,
) -> tuple[ForeignKey, ...]:
    """Outbound FK constraints declared directly on one table, read straight from the source's
    own information_schema/PRAGMA over its live driver connection — never the federation engine's
    attached view, which is a plain SELECT and carries no constraint metadata.

    One key per constraint, its columns together; empty when the source exposes none or does not
    support constraint introspection.
    """
    from provisa.federation.pgwire_replica import SourceStillStartingError

    source_type_lower = source_type.lower()
    try:
        pg_driver, close = await _constraint_driver(source_pools, source_type_lower, source_id)
    except SourceStillStartingError:
        # A source whose bundled server has not begun listening offers no candidates yet; the
        # next discovery reads them.
        return ()
    if pg_driver is None:
        return ()
    try:
        rows = await pg_driver.execute(
            catalog_statement(
                _PG_OUTBOUND, "postgres", pg_driver.bind_style, (schema_name, table_name)
            )
        )
        return foreign_keys(rows.rows)
    finally:
        if close is not None:
            await close()


class ForeignKeyReads:
    """The foreign keys each table of a source declares, read from the source once and kept for
    the rest of one pass (issue #428). Tracking a table's keys reads every other registered
    table's keys too (``_declared_fks``), so a pass over n tables without this read n*n of them:
    one start over 300 SQLite tables made about 90,000 catalog reads. A pass is one start
    (``_track_config_foreign_keys``) or one table's save; the next pass reads afresh."""

    def __init__(self) -> None:
        self._read: dict[tuple[str, str, str], tuple[ForeignKey, ...]] = {}

    async def of(
        self,
        source_pools,
        source_type_lower: str,
        source_id: str,
        schema_name: str,
        table_name: str,
    ) -> tuple[ForeignKey, ...]:
        key = (source_id, schema_name, table_name)
        if key not in self._read:
            declared = await declared_keys(
                source_pools, source_type_lower, source_id, schema_name, table_name
            )
            # The caller reads only a kind READERS holds, on a source with a driver in the pool.
            assert declared is not None
            self._read[key] = declared.foreign
        return self._read[key]


async def _declared_fks(  # REQ-2170, REQ-2400
    source_pools,
    source_type_lower: str,
    source_id: str,
    schema_name: str,
    table_name: str,
    config_conn: "Connection",
    reads: ForeignKeyReads,
) -> list[dict]:
    """The foreign keys between ``table_name`` and the other registered tables of its source,
    either way round, read by the source kind's own catalog reader (``declared_keys``): the keys
    declared on the table, and those declared on each other registered table that reference it,
    so a key is found whichever of its two tables is registered second. Each table's keys are
    read once a pass (``reads``). A key of several columns is one row per column: registration
    stores one relationship a column, which the catalog reads back as one key (REQ-1094)."""
    rows = [
        {
            "fk_table": table_name,
            "fk_column": column,
            "ref_table": fk.referenced_table,
            "ref_column": referenced,
        }
        for fk in await reads.of(
            source_pools, source_type_lower, source_id, schema_name, table_name
        )
        for column, referenced in fk.pairs
    ]
    others = await config_conn.fetch(
        "SELECT schema_name, table_name FROM registered_tables"
        " WHERE source_id = $1 AND table_name <> $2",
        source_id,
        table_name,
    )
    for other in others:
        for fk in await reads.of(
            source_pools, source_type_lower, source_id, other["schema_name"], other["table_name"]
        ):
            if fk.referenced_table == table_name:
                rows.extend(
                    {
                        "fk_table": other["table_name"],
                        "fk_column": column,
                        "ref_table": table_name,
                        "ref_column": referenced,
                    }
                    for column, referenced in fk.pairs
                )
    return rows


def _m2o_alias(ref_table: str, hasura_v2_style: bool = False) -> str:  # REQ-415
    """Object relationship alias: ref table name.

    REQ-415: under Hasura V2 style the many-to-one (object) alias is singular.
    """
    if hasura_v2_style:
        return singular(ref_table)
    return ref_table


def _o2m_alias(fk_table: str, hasura_v2_style: bool = False) -> str:  # REQ-415
    """Array relationship alias: FK table name.

    REQ-415: under Hasura V2 style the one-to-many (array) alias is plural.
    """
    if hasura_v2_style:
        # plural() keeps an already-plural name as written (REQ-194).
        return plural(fk_table)
    return fk_table


async def _registered_table(conn: "Connection", source_id: str, table_name: str):
    return await conn.fetchrow(
        "SELECT id, alias, table_name, domain_id FROM registered_tables"
        " WHERE source_id = $1 AND table_name = $2",
        source_id,
        table_name,
    )


async def _has_column(conn: "Connection", table_id: int, column: str) -> bool:
    row = await conn.fetchrow(
        "SELECT column_name FROM table_columns WHERE table_id = $1 AND column_name = $2",
        table_id,
        column,
    )
    return row is not None


async def auto_register_fk_relationships(  # REQ-018, REQ-399, REQ-413, REQ-415, REQ-2400
    source_pools,
    source_type: str,
    source_id: str,
    schema_name: str,
    table_name: str,
    config_conn: "Connection",
    hasura_v2_relationship_style: bool = False,
) -> int:
    """Introspect FK constraints and insert BOTH relationship directions, for one table's save:
    its pass reads each table's keys once (:class:`ForeignKeyReads`).

    Uses ON CONFLICT DO NOTHING — never overwrites manually configured rels.
    Returns count of newly inserted relationships.
    """
    return await register_fk_relationships(
        source_pools,
        source_type,
        source_id,
        schema_name,
        table_name,
        config_conn,
        ForeignKeyReads(),
        hasura_v2_relationship_style=hasura_v2_relationship_style,
    )


async def register_fk_relationships(  # REQ-018, REQ-399, REQ-413, REQ-415, REQ-2400
    source_pools,
    source_type: str,
    source_id: str,
    schema_name: str,
    table_name: str,
    config_conn: "Connection",
    foreign_keys: ForeignKeyReads,
    hasura_v2_relationship_style: bool = False,
) -> int:
    """:func:`auto_register_fk_relationships` within a pass over many tables (one start), whose
    tables' keys ``foreign_keys`` keeps once read. Returns count of newly inserted relationships.
    """
    from provisa.federation.pgwire_replica import SourceStillStartingError

    source_type_lower = source_type.lower()

    try:
        pg_driver, close = await _constraint_driver(source_pools, source_type_lower, source_id)
    except SourceStillStartingError:
        # A source whose bundled server has not begun listening has no keys to read yet; its
        # relationships are tracked when the table is saved again. Any other failure raises.
        return 0
    if pg_driver is not None:
        try:
            fk_rows = await _pg_fks(pg_driver, schema_name, table_name)
        finally:
            if close is not None:
                await close()
    elif source_type_lower in READERS and source_pools.has(source_id):
        fk_rows = await _declared_fks(
            source_pools,
            source_type_lower,
            source_id,
            schema_name,
            table_name,
            config_conn,
            foreign_keys,
        )
    else:
        return 0

    if not fk_rows:
        return 0

    from provisa.core.relationship_naming import Generated, unique_names
    from provisa.core.repositories import relationship as rel_repo
    from provisa.core.repositories.relationship_kind import identifies_row

    stored = await config_conn.fetch(
        "SELECT id, source_table_id, source_column, target_table_id, target_column,"
        " via_table_id, via_source_column, via_target_column FROM relationships"
    )
    held = {r["id"] for r in stored}
    # REQ-2400: a key a relationship already joins, either way round and under any id (one the
    # configuration declares, one a person made), is left as it is: no second relationship.
    # A relationship a junction stores joins two keys, each junction column to its end's
    # column, so the junction's own keys are never tracked as relationships of their own.
    joined: set[frozenset] = set()
    for r in stored:
        if r["via_table_id"] is None:
            joined.add(
                frozenset(
                    (
                        (int(r["source_table_id"]), r["source_column"]),
                        (int(r["target_table_id"]), r["target_column"]),
                    )
                )
            )
            continue
        via = int(r["via_table_id"])
        joined.add(
            frozenset(
                ((via, r["via_source_column"]), (int(r["source_table_id"]), r["source_column"]))
            )
        )
        joined.add(
            frozenset(
                ((via, r["via_target_column"]), (int(r["target_table_id"]), r["target_column"]))
            )
        )
    generated: list[Generated] = []
    for fk in fk_rows:
        fk_tbl, fk_col = fk["fk_table"], fk["fk_column"]
        ref_tbl, ref_col = fk["ref_table"], fk["ref_column"]
        fk_row = await _registered_table(config_conn, source_id, fk_tbl)
        ref_row = await _registered_table(config_conn, source_id, ref_tbl)
        if fk_row is None or ref_row is None:
            continue  # created when the missing table is registered
        if fk_row["domain_id"] != ref_row["domain_id"]:
            # REQ-440, REQ-444: registering it would show each table to the other domain's roles
            # (the catalog's one-hop neighbours, the graph's traversal nodes). Discovery proposes
            # it for a person to accept.
            _log.info(
                "Foreign key %s.%s -> %s.%s joins domains %r and %r: no relationship is "
                "registered for it",
                fk_tbl,
                fk_col,
                ref_tbl,
                ref_col,
                fk_row["domain_id"],
                ref_row["domain_id"],
            )
            continue
        fk_id, ref_id = int(fk_row["id"]), int(ref_row["id"])
        if frozenset(((fk_id, fk_col), (ref_id, ref_col))) in joined:
            continue
        # A table may be registered without the key's column. A read of the table serves only its
        # registered columns, so a relationship on that column could never be joined.
        if not (
            await _has_column(config_conn, fk_id, fk_col)
            and await _has_column(config_conn, ref_id, ref_col)
        ):
            continue  # created when the table is saved with the column
        # REQ-2400: the cardinality the key implies. A key column that alone identifies its row
        # (its primary key, or a unique key the source declares, recorded on the model's columns
        # at registration) makes a one-to-one both ways; any other is many-to-one from the key's
        # side and one-to-many back. The kind each is given is suggested from the same shape
        # (insert_discovered, REQ-2371). An operator may change either afterwards.
        one_to_one = await identifies_row(config_conn, fk_id, fk_col)
        forward, back = (
            ("one-to-one", "one-to-one") if one_to_one else ("many-to-one", "one-to-many")
        )
        back_alias = (
            _m2o_alias(fk_tbl, hasura_v2_relationship_style)
            if one_to_one
            else _o2m_alias(fk_tbl, hasura_v2_relationship_style)
        )
        # The key's side → the table it references, and its reverse. An id is unique by
        # construction, so one already registered is this key, tracked before.
        for rel_id, src, tgt, src_col, tgt_col, cardinality, alias, target in (
            (
                f"fk__{fk_tbl}__{fk_col}__to__{ref_tbl}",
                fk_id,
                ref_id,
                fk_col,
                ref_col,
                forward,
                _m2o_alias(ref_tbl, hasura_v2_relationship_style),
                ref_row,
            ),
            (
                f"fk__{ref_tbl}__from__{fk_tbl}__{fk_col}",
                ref_id,
                fk_id,
                ref_col,
                fk_col,
                back,
                back_alias,
                fk_row,
            ),
        ):
            if rel_id in held:
                continue
            held.add(rel_id)
            generated.append(
                Generated(
                    rel_id=rel_id,
                    id_typed=True,
                    source_table_id=src,
                    target_table_id=tgt,
                    source_column=src_col,
                    target_column=tgt_col,
                    cardinality=cardinality,
                    target_name=target["alias"] or target["table_name"],
                    target_table=target["table_name"],
                    alias=alias,
                )
            )

    inserted = 0
    for g, named in zip(generated, await unique_names(config_conn, generated), strict=True):
        if await rel_repo.insert_discovered(
            config_conn,
            g.rel_id,
            g.source_table_id,
            g.target_table_id,
            g.source_column,
            g.target_column,
            g.cardinality,
            named.alias,
            named.graphql_alias,
        ):
            inserted += 1
            _log.info("Auto-tracked FK %s: %s (alias: %s)", g.cardinality, g.rel_id, named.alias)
    if inserted:
        await rel_repo.store_effective_names(config_conn, [g.rel_id for g in generated])
    return inserted
