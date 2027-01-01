# Copyright (c) 2026 Kenneth Stott
# Canary: 39b8bbe4-ed29-48f4-8b10-f9f3503e5b49
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL catalog constraint population.

Builds pg_constraint (PK/FK) rows from the compilation context plus the
information_schema table_constraints / key_column_usage projections.
"""

# Requirements: REQ-128, REQ-363

from __future__ import annotations

import re

from provisa.compiler.sql_where import META_QUERY_NAME
from provisa.pgcatalog_core.relations import create_relation, insert_rows

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from provisa.pgwire.catalog_populate import CatalogIndex


def _build_pk_constraint_rows(
    ctx,
    idx: CatalogIndex,
    con_oid_start: int,
) -> tuple[list[tuple], int]:
    from provisa.compiler.sql_rewrite import semantic_table_name

    rows: list[tuple] = []
    con_oid = con_oid_start
    seen_table_ids: set[int] = set()
    for _, tm in ctx.tables.items():
        if tm.table_id in seen_table_ids:
            continue
        toid_pk = idx.table_id_to_oid.get(tm.table_id)
        if toid_pk is None:
            continue
        pk_cols = ctx.pk_columns.get(tm.table_id, [])
        if not pk_cols:
            continue
        seen_table_ids.add(tm.table_id)
        ns_oid_pk = idx.ns_map.get(idx.toid_to_table[toid_pk][1], 2200)
        conkey = [idx.col_attnum.get((toid_pk, c), 0) for c in pk_cols]
        rows.append(
            (
                con_oid,
                f"pk_{semantic_table_name(tm)}",
                ns_oid_pk,
                "p",
                False,
                False,
                True,
                toid_pk,
                0,
                0,
                0,
                0,
                " ",  # confupdtype: a key has no action, which PostgreSQL writes as a space
                " ",  # confdeltype
                " ",  # confmatchtype
                True,
                0,
                True,
                conkey,
                None,
                None,
                None,
                None,
                None,
                None,
                None,
            )
        )
        con_oid += 1
    return rows, con_oid


def _build_unique_constraint_rows(  # REQ-1093
    ctx,
    idx: CatalogIndex,
    con_oid_start: int,
) -> tuple[list[tuple], int]:
    """One pg_constraint row (contype 'u') per declared UNIQUE constraint.

    conkey is the ordered attnum list; there is no referenced table (confrelid=0).
    PK columns are already emitted as contype 'p'; these are the non-PK unique keys.
    """
    rows: list[tuple] = []
    con_oid = con_oid_start
    seen_table_ids: set[int] = set()
    used_names: set[str] = set()
    for _, tm in ctx.tables.items():
        if tm.table_id in seen_table_ids:
            continue
        toid = idx.table_id_to_oid.get(tm.table_id)
        if toid is None:
            continue
        uniques = ctx.unique_constraints.get(tm.table_id, [])
        if not uniques:
            continue
        seen_table_ids.add(tm.table_id)
        ns_oid = idx.ns_map.get(idx.toid_to_table[toid][1], 2200)
        for uc_name, uc_cols in uniques:
            conkey = [idx.col_attnum.get((toid, c), 0) for c in uc_cols]
            if any(a == 0 for a in conkey):
                continue  # a column is not in this projection — skip the whole constraint
            con_name = uc_name if uc_name not in used_names else f"{uc_name}_{con_oid}"
            used_names.add(con_name)
            rows.append(
                (
                    con_oid,
                    con_name,
                    ns_oid,
                    "u",
                    False,
                    False,
                    True,
                    toid,
                    0,
                    0,
                    0,
                    0,
                    " ",  # confupdtype: a key has no action, which PostgreSQL writes as a space
                    " ",  # confdeltype
                    " ",  # confmatchtype
                    True,
                    0,
                    True,
                    conkey,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
            )
            con_oid += 1
    return rows, con_oid


def _fk_row(
    con_oid: int,
    con_name: str,
    ns_oid_fk: int,
    src_toid: int,
    tgt_toid: int,
    conkey: list[int],
    confkey: list[int],
) -> tuple:
    """One pg_constraint FK tuple. conkey/confkey are parallel attnum arrays."""
    return (
        con_oid,
        con_name,
        ns_oid_fk,
        "f",
        False,
        False,
        True,
        src_toid,
        0,
        0,
        0,
        tgt_toid,
        "a",
        "a",
        "s",
        True,
        0,
        True,
        conkey,
        confkey,
        None,
        None,
        None,
        None,
        None,
        None,
    )


# A composite FK requires the target to have a multi-column PK; a single-column
# target PK can only back single-column FKs, so grouping never applies there.
_MIN_COMPOSITE_KEY_COLS = 2


def _build_fk_constraint_rows(
    ctx,
    idx: CatalogIndex,
    con_oid_start: int,
) -> tuple[list[tuple], int]:
    """Emit pg_constraint FK rows, reconstructing composite FKs.

    A relationship over several columns (each end a comma-separated list) is one FK, its
    columns in the relationship's order. A composite FK stored as N single-column joins
    with no shared constraint identifier is reconstructed from the FK→PK invariant:
    joins between the same table pair whose target columns together cover the target's
    composite PK are one FK. Any other joins (single-column FKs, partial coverage,
    independent multi-FKs to the same table) fall through to one single-column row each.
    """
    from provisa.compiler.sql_rewrite import semantic_table_name
    from provisa.compiler.naming import apply_sql_name

    # Pass 1: resolve every eligible join to its attnums, grouped by table pair.
    seen_joins: set[tuple] = set()
    groups: dict[tuple[int, int], list[dict]] = {}
    meta_links: list[tuple] = []
    # A relationship over several columns: one foreign key, its columns in the relationship's
    # order (meta.table_keys has it so). Its pairs are no join of one column each.
    stored: list[dict] = []
    stored_pairs: set[tuple[int, int, int, int]] = set()
    for (src_type, join_field), jm in ctx.joins.items():
        if not jm.target_column:
            continue
        if jm.cardinality not in ("many-to-one", "one-to-one"):
            continue
        src_tm = next((tm for tm in ctx.tables.values() if tm.type_name == src_type), None)
        if src_tm is None:
            continue
        dedup_key = (src_tm.table_id, jm.source_column, jm.target.table_id, jm.target_column)
        if dedup_key in seen_joins:
            continue
        seen_joins.add(dedup_key)
        src_toid = idx.table_id_to_oid.get(src_tm.table_id)
        tgt_toid = idx.table_id_to_oid.get(jm.target.table_id)
        if src_toid is None or tgt_toid is None:
            continue
        if jm.source_column == _META_LINK_SOURCE:
            # A table's link to its registration: its (_domain_, _name_) pair against
            # meta.registered_tables' (domain_id, table_query_name) key.
            link = _meta_link(idx, src_toid, tgt_toid)
            if link is not None:
                meta_links.append((src_tm, src_toid, tgt_toid, *link))
            continue
        is_synthetic = (
            jm.source_constant is not None
            or jm.source_expr is not None
            or jm.source_column.startswith("__")
        )
        composite = None if is_synthetic else _stored_composite(jm, idx, src_toid, tgt_toid)
        if composite is not None:
            src_attnums, tgt_attnums = composite
            stored.append(
                {
                    "src_tm": src_tm,
                    "tgt": jm.target,
                    "src_toid": src_toid,
                    "tgt_toid": tgt_toid,
                    "src_attnums": src_attnums,
                    "tgt_attnums": tgt_attnums,
                }
            )
            stored_pairs.update(
                (src_toid, tgt_toid, s, t) for s, t in zip(src_attnums, tgt_attnums, strict=True)
            )
            continue
        src_col_sql = apply_sql_name(jm.source_column)
        tgt_col_sql = apply_sql_name(jm.target_column)
        attnum_col = "_name_" if jm.source_column.startswith("__") else src_col_sql
        src_attnum = idx.col_attnum.get((src_toid, attnum_col), 0)
        tgt_attnum = idx.col_attnum.get((tgt_toid, tgt_col_sql), 0)
        if src_attnum == 0:
            continue
        groups.setdefault((src_toid, tgt_toid), []).append(
            {
                "src_tm": src_tm,
                "tgt": jm.target,
                "tgt_table_id": jm.target.table_id,
                "col_label": join_field if is_synthetic else src_col_sql,
                "tgt_col_sql": tgt_col_sql,
                "src_attnum": src_attnum,
                "tgt_attnum": tgt_attnum,
            }
        )

    # Pass 2: emit each relationship over several columns, then of the rest a composite where the
    # group covers the target PK, else one row each.
    rows: list[tuple] = []
    con_oid = con_oid_start
    used_names: set[str] = set()
    for e in stored:
        base_name = _composite_fk_name(e["src_tm"], e["tgt"])
        con_name = base_name if base_name not in used_names else f"{base_name}_{con_oid}"
        used_names.add(con_name)
        ns_oid_fk = idx.ns_map.get(idx.toid_to_table[e["src_toid"]][1], 2200)
        rows.append(
            _fk_row(
                con_oid,
                con_name,
                ns_oid_fk,
                e["src_toid"],
                e["tgt_toid"],
                e["src_attnums"],
                e["tgt_attnums"],
            )
        )
        con_oid += 1
    for (src_toid, tgt_toid), joined in groups.items():
        # A join of one column whose pair a relationship over several columns joins is that key's.
        entries = [
            e
            for e in joined
            if (src_toid, tgt_toid, e["src_attnum"], e["tgt_attnum"]) not in stored_pairs
        ]
        if not entries:
            continue
        ns_oid_fk = idx.ns_map.get(idx.toid_to_table[src_toid][1], 2200)
        tgt_table_id = entries[0]["tgt_table_id"]
        pk_cols = ctx.pk_columns.get(tgt_table_id, [])
        # REQ-2190: the joins covering the target's composite key are one foreign key, as
        # meta.table_keys has them, whatever else joins the same two tables: the rest fall through
        # to one row each. The first join on a key column is the key's.
        by_tgt: dict[str, dict] = {}
        for e in entries:
            by_tgt.setdefault(e["tgt_col_sql"], e)
        is_composite = len(pk_cols) >= _MIN_COMPOSITE_KEY_COLS and set(pk_cols) <= set(by_tgt)
        remaining = entries
        if is_composite:
            # Order both key arrays by the target PK column order so conkey[i]
            # pairs with confkey[i].
            ordered = [by_tgt[c] for c in pk_cols]
            remaining = [e for e in entries if not any(e is k for k in ordered)]
            base_name = _composite_fk_name(entries[0]["src_tm"], entries[0]["tgt"])
            con_name = base_name if base_name not in used_names else f"{base_name}_{con_oid}"
            used_names.add(con_name)
            rows.append(
                _fk_row(
                    con_oid,
                    con_name,
                    ns_oid_fk,
                    src_toid,
                    tgt_toid,
                    [e["src_attnum"] for e in ordered],
                    [e["tgt_attnum"] for e in ordered],
                )
            )
            con_oid += 1
        for e in remaining:
            src_sem_name = semantic_table_name(e["src_tm"])
            tgt_sem_name = semantic_table_name(e["tgt"])
            base_name = f"fk_{src_sem_name}__{e['col_label']}"
            con_name = base_name if base_name not in used_names else f"{base_name}__{tgt_sem_name}"
            used_names.add(con_name)
            rows.append(
                _fk_row(
                    con_oid,
                    con_name,
                    ns_oid_fk,
                    src_toid,
                    tgt_toid,
                    [e["src_attnum"]],
                    [e["tgt_attnum"]],
                )
            )
            con_oid += 1
    for src_tm, src_toid, tgt_toid, conkey, confkey in meta_links:
        con_name = f"fk_{semantic_table_name(src_tm)}___meta"
        con_name = con_name if con_name not in used_names else f"{con_name}_{con_oid}"
        used_names.add(con_name)
        ns_oid_fk = idx.ns_map.get(idx.toid_to_table[src_toid][1], 2200)
        rows.append(_fk_row(con_oid, con_name, ns_oid_fk, src_toid, tgt_toid, conkey, confkey))
        con_oid += 1
    return rows, con_oid


def _composite_fk_name(src_tm, tgt) -> str:
    """The name of a foreign key over several columns from table ``src_tm`` to table ``tgt``."""
    from provisa.compiler.sql_rewrite import semantic_table_name

    return f"fk_{semantic_table_name(src_tm)}__{semantic_table_name(tgt)}"


def _stored_composite(
    jm, idx: CatalogIndex, src_toid: int, tgt_toid: int
) -> tuple[list[int], list[int]] | None:
    """The attnums of a relationship over several columns, each end a comma-separated list of as
    many columns (``key_list``), in its order: None for a relationship of one column, one whose
    ends list different numbers (one column whose own name holds a comma), or one a column of which
    the catalog does not list."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.compiler.sql_types import key_list

    sources, targets = key_list(jm.source_column), key_list(jm.target_column)
    if len(sources) < _MIN_COMPOSITE_KEY_COLS or len(sources) != len(targets):
        return None
    src = [idx.col_attnum.get((src_toid, apply_sql_name(c)), 0) for c in sources]
    tgt = [idx.col_attnum.get((tgt_toid, apply_sql_name(c)), 0) for c in targets]
    if 0 in src or 0 in tgt:
        return None
    return src, tgt


#: The source column of a table's synthetic ``_meta`` join (compiler/context.py).
_META_LINK_SOURCE = "__table_id__"
_META_LINK = (("_domain_", "domain_id"), ("_name_", META_QUERY_NAME))


def _meta_link(
    idx: CatalogIndex, src_toid: int, tgt_toid: int
) -> tuple[list[int], list[int]] | None:
    """The attnums of a table's ``_meta`` link: (_domain_, _name_) and the registration's
    (domain_id, table_query_name); None where either side does not list them."""
    conkey = [idx.col_attnum.get((src_toid, s), 0) for s, _ in _META_LINK]
    confkey = [idx.col_attnum.get((tgt_toid, t), 0) for _, t in _META_LINK]
    if 0 in conkey or 0 in confkey:
        return None
    return conkey, confkey


def catalog_constraint_rows(ctx, idx: CatalogIndex) -> list[tuple]:
    """The role's key constraints as pg_constraint rows: primary keys, unique keys and the foreign
    keys that reference one. The catalog every SQL surface lists keys from (pgwire's pg_constraint
    and information_schema, Flight SQL's key commands, REQ-2175)."""
    constraint_rows: list[tuple] = []
    if ctx:
        pk_rows, next_oid = _build_pk_constraint_rows(ctx, idx, 20000)
        constraint_rows.extend(pk_rows)
        uq_rows, next_oid = _build_unique_constraint_rows(ctx, idx, next_oid)  # REQ-1093
        constraint_rows.extend(uq_rows)
        fk_rows, _ = _build_fk_constraint_rows(ctx, idx, next_oid)
        # A PostgreSQL foreign key always references a primary or unique key of its target. A
        # relationship whose target columns are no declared key of the target table is a
        # semantic join, not a foreign key, so it is not published as one: clients reading the
        # catalog (information_schema.referential_constraints, SQLAlchemy reflection) require
        # every FK to name the key it references.
        keys = _key_constraints(constraint_rows)
        constraint_rows.extend(r for r in fk_rows if (r[11], frozenset(r[19])) in keys)
    return constraint_rows


def _populate_pg_constraint(db, ctx, idx: CatalogIndex) -> list[tuple]:
    create_relation(db, "pg_catalog", "pg_constraint", "_pg_constraint")
    constraint_rows = catalog_constraint_rows(ctx, idx)
    if constraint_rows:
        db.executemany(
            insert_rows("_pg_constraint", 26),
            constraint_rows,
        )
    # What pg_get_constraintdef(oid) answers (catalog_rewrite): each constraint's definition as
    # PostgreSQL writes it. SQLAlchemy reflects a table's foreign keys from it.
    db.execute("CREATE TABLE _pg_constraintdef (oid INTEGER, definition VARCHAR)")
    if constraint_rows:
        db.executemany(
            "INSERT INTO _pg_constraintdef VALUES (?, ?)",
            [(r[0], _constraint_definition(r, idx)) for r in constraint_rows],
        )
    return constraint_rows


_SEARCH_PATH = ("pg_catalog", "public")


def _ident(name: str) -> str:
    """``name`` as PostgreSQL's quote_ident writes it: bare when it is a lowercase identifier."""
    if re.fullmatch(r"[a-z_][a-z0-9_$]*", name):
        return name
    return '"' + name.replace('"', '""') + '"'


def _constraint_definition(row: tuple, idx: CatalogIndex) -> str:
    """``row``'s definition as pg_get_constraintdef writes it: ``PRIMARY KEY (a, b)``,
    ``UNIQUE (a)``, or ``FOREIGN KEY (a) REFERENCES schema.table(b)`` -- the referenced table
    named with its schema unless that schema is on the search path."""
    names = {(toid, attnum): col for (toid, col), attnum in idx.col_attnum.items()}
    contype, conrelid, confrelid, conkey, confkey = row[3], row[7], row[11], row[18], row[19]
    cols = ", ".join(_ident(names[(conrelid, a)]) for a in conkey)
    if contype == "p":
        return f"PRIMARY KEY ({cols})"
    if contype == "u":
        return f"UNIQUE ({cols})"
    _catalog, schema, table = idx.toid_to_table[confrelid]
    target = _ident(table) if schema in _SEARCH_PATH else f"{_ident(schema)}.{_ident(table)}"
    refs = ", ".join(_ident(names[(confrelid, a)]) for a in confkey)
    return f"FOREIGN KEY ({cols}) REFERENCES {target}({refs})"


# Offset added to a constraint oid to synthesize its backing index's indexrelid,
# keeping index oids clear of table oids (16384+) and constraint oids (20000+).
_INDEX_OID_OFFSET = 400000


def _populate_pg_index(db, constraint_rows: list[tuple]) -> None:
    """One _pg_index row per PK / UNIQUE constraint.

    Clients (DataGrip) resolve primary-key columns via pg_index.indkey rather than
    pg_constraint, so each key constraint is surfaced as its backing index. indkey
    carries the ordered table attnums; indexrelid is synthesized from the
    constraint oid; its pg_class row is _populate_index_classes'.
    """
    index_rows: list[tuple] = []
    for con_row in constraint_rows:
        contype = con_row[3]
        if contype not in ("p", "u"):
            continue
        indrelid = con_row[7]
        conkey = list(con_row[18] or [])
        if not conkey:
            continue
        n = len(conkey)
        index_rows.append(
            (
                con_row[0] + _INDEX_OID_OFFSET,  # indexrelid — distinct from any table oid
                indrelid,
                n,  # indnatts
                n,  # indnkeyatts
                True,  # indisunique
                False,  # indnullsnotdistinct
                contype == "p",  # indisprimary
                False,  # indisexclusion
                True,  # indimmediate
                False,  # indisclustered
                True,  # indisvalid
                False,  # indcheckxmin
                True,  # indisready
                True,  # indislive
                False,  # indisreplident
                conkey,  # indkey
                [0] * n,  # indcollation
                [0] * n,  # indclass
                [0] * n,  # indoption
                None,  # indexprs
                None,  # indpred
            )
        )
    if index_rows:
        db.executemany(insert_rows("_pg_index", 21), index_rows)


_BTREE_AM_OID = 403


def _populate_index_classes(db, constraint_rows: list[tuple]) -> None:  # REQ-2167
    """Each key constraint's index as a pg_class relation (relkind 'i', btree), named after its
    constraint as PostgreSQL names a key's index: pgjdbc's getIndexInfo (DBeaver's index list)
    joins pg_index to pg_class on indexrelid."""
    rows = [
        _index_class_row(con[0] + _INDEX_OID_OFFSET, con[1], con[2], len(con[18]))
        for con in constraint_rows
        if con[3] in ("p", "u") and con[18]
    ]
    if rows:
        db.executemany(insert_rows("_pg_class", 33), rows)


def _index_class_row(oid: int, name: str, namespace: int, natts: int) -> tuple:
    """A key constraint's index as its pg_class row, in _pg_class's column order."""
    return (
        oid,
        name,
        namespace,
        0,  # reltype: an index has no row type
        0,
        10,
        _BTREE_AM_OID,  # relam
        oid,
        0,
        0,  # relpages
        0.0,  # reltuples
        0,
        0,
        False,
        False,
        "p",
        "i",  # relkind
        natts,
        0,
        False,
        False,
        False,
        False,
        False,
        True,
        "n",  # relreplident
        False,
        0,
        0,
        0,
        None,
        None,
        None,
    )


def _populate_is_constraints(db, constraint_rows: list[tuple], idx: CatalogIndex) -> None:
    db.execute("""CREATE TABLE _is_table_constraints (
        constraint_catalog VARCHAR, constraint_schema VARCHAR, constraint_name VARCHAR,
        table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR,
        constraint_type VARCHAR, is_deferrable VARCHAR, initially_deferred VARCHAR,
        enforced VARCHAR, nulls_distinct VARCHAR)""")
    db.execute("""CREATE TABLE _is_key_column_usage (
        constraint_catalog VARCHAR, constraint_schema VARCHAR, constraint_name VARCHAR,
        table_catalog VARCHAR, table_schema VARCHAR, table_name VARCHAR,
        column_name VARCHAR, ordinal_position INTEGER, position_in_unique_constraint INTEGER)""")
    if not constraint_rows:
        return
    oid_to_ns: dict[int, str] = {v: k for k, v in idx.ns_map.items()}
    is_tc_rows: list[tuple] = []
    is_kcu_rows: list[tuple] = []
    for con_row in constraint_rows:
        conname_v: str = con_row[1]
        conns_oid_v: int = con_row[2]
        contype_v: str = con_row[3]
        conrelid_v: int = con_row[7]
        c_v, c_sch_v, c_tname_v = idx.toid_to_table.get(conrelid_v, (idx.database, "public", ""))
        con_schema_v = oid_to_ns.get(conns_oid_v, "public")
        ctype_str = {"p": "PRIMARY KEY", "u": "UNIQUE", "f": "FOREIGN KEY"}[contype_v]  # REQ-1093
        is_tc_rows.append(
            (
                idx.database,
                con_schema_v,
                conname_v,
                c_v,
                c_sch_v,
                c_tname_v,
                ctype_str,
                "NO",
                "NO",
                "YES",
                "YES",
            )
        )
        conkeys_raw = con_row[18]
        conkeys_list: list[int] = list(conkeys_raw) if conkeys_raw else []
        for pos, attnum_v in enumerate(conkeys_list, 1):
            col_name_v = idx.attnum_to_col.get((conrelid_v, int(attnum_v)), "")
            if col_name_v:
                is_kcu_rows.append(
                    (
                        idx.database,
                        con_schema_v,
                        conname_v,
                        c_v,
                        c_sch_v,
                        c_tname_v,
                        col_name_v,
                        pos,
                        pos if contype_v == "p" else None,
                    )
                )
    if is_tc_rows:
        db.executemany(
            insert_rows("_is_table_constraints", 11),
            is_tc_rows,
        )
    if is_kcu_rows:
        db.executemany(
            insert_rows("_is_key_column_usage", 9),
            is_kcu_rows,
        )
    is_rc_rows = _build_referential_rows(constraint_rows, oid_to_ns, idx.database)
    if is_rc_rows:
        db.executemany(
            insert_rows("_is_referential_constraints", 9),
            is_rc_rows,
        )


def _key_constraints(constraint_rows: list[tuple]) -> dict[tuple[int, frozenset], tuple[str, int]]:
    """(table oid, key attnums) -> (constraint name, namespace oid) for every primary and unique
    key constraint: the keys a foreign key may reference."""
    return {
        (row[7], frozenset(row[18])): (row[1], row[2])
        for row in constraint_rows
        if row[3] in ("p", "u")
    }


def _build_referential_rows(
    constraint_rows: list[tuple],
    oid_to_ns: dict[int, str],
    database: str,
) -> list[tuple]:
    """One information_schema.referential_constraints row per FK constraint.

    Joins each FK to the key constraint (primary or unique) on the referenced table whose columns
    are the FK's referenced columns. Every published FK references one (_populate_pg_constraint
    publishes no other), so a miss is a defect in the catalog build and fails loud.
    """
    keys = _key_constraints(constraint_rows)
    rc_rows: list[tuple] = []
    for con_row in constraint_rows:
        if con_row[3] != "f":
            continue
        fk_name: str = con_row[1]
        fk_schema: str = oid_to_ns.get(con_row[2], "public")
        referenced = keys.get((con_row[11], frozenset(con_row[19])))
        if referenced is None:
            raise ValueError(
                f"referential_constraints: FK {fk_name!r} references table oid "
                f"{con_row[11]} columns {con_row[19]} that are no key of it"
            )
        uniq_name, ns_oid = referenced
        uniq_schema = oid_to_ns.get(ns_oid, "public")
        rc_rows.append(
            (
                database,
                fk_schema,
                fk_name,
                database,
                uniq_schema,
                uniq_name,
                "NONE",
                "NO ACTION",
                "NO ACTION",
            )
        )
    return rc_rows
