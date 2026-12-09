# Copyright (c) 2026 Kenneth Stott
# Canary: 7f2c9a04-3b81-4d67-9e52-1a6c8d0f4b73
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Projection of registered tracked_functions into the pgwire SQL catalog (REQ-872).

The tracked_functions registry is the single source of truth; this projects it into
the pgwire emulation's pg_proc and information_schema.routines/parameters so a SQL
client (psql \\df, DBeaver, Explore) can DISCOVER registered functions. Invocation and
the command admission are the shared executor's at call time, not catalog visibility.
"""

from __future__ import annotations

_FN_TYPE_TO_SQL = {
    "text": "character varying",
    "string": "character varying",
    "varchar": "character varying",
    "integer": "integer",
    "int": "integer",
    "bigint": "bigint",
    "float": "double precision",
    "number": "double precision",
    "numeric": "numeric",
    "boolean": "boolean",
    "jsonb": "jsonb",
    "json": "json",
    "uuid": "uuid",
    "timestamp": "timestamp without time zone",
    "timestamptz": "timestamp with time zone",  # REQ-2050
    "date": "date",
}

_PUBLIC_NS_OID = 2200  # pg_namespace oid of the public schema
_FN_OID_BASE = 40000  # starting synthetic oid for projected functions


def _fn_sql_type(provisa_type: str | None) -> str:
    return _FN_TYPE_TO_SQL.get((provisa_type or "").lower(), "character varying")


def _fn_visible(fn: dict, role_id: str) -> bool:
    """A tracked function is discoverable to a role its ``visible_to`` names (REQ-2154)."""
    return role_id in (fn.get("visible_to") or ())


def _dedupe_functions(fns: dict) -> list[dict]:
    """One entry per underlying function (the registry keys it by bare name + prefixed alias)."""
    seen: set = set()
    unique: list[dict] = []
    for fn in fns.values():
        key = fn.get("id") if fn.get("id") is not None else fn.get("name")
        if key in seen:
            continue
        seen.add(key)
        unique.append(fn)
    return unique


def populate_functions(db, state, role_id: str, database: str) -> None:  # REQ-872
    """Project role-visible tracked_functions into pg_proc / routines / parameters, listed under
    ``database``, the served database (REQ-588)."""
    fns = getattr(state, "tracked_functions", None)
    if not isinstance(fns, dict):
        return
    oid = _FN_OID_BASE
    for fn in sorted(_dedupe_functions(fns), key=lambda f: f.get("name") or ""):
        from provisa.compiler.operation_function import is_operation_function, offers_sql_form

        # REQ-1986, ONE FIELD: a read with its table on is no SQL function; its table is listed.
        if not _fn_visible(fn, role_id) or not offers_sql_form(fn, "sql"):
            continue
        name = fn.get("name") or ""
        args = fn.get("arguments") or []

        # REQ-1986: a source operation's function returns the rows of its table.
        returns_rows = is_operation_function(fn)
        set_returns = bool(fn.get("return_schema")) or returns_rows
        ret_sql = (
            "USER-DEFINED"
            if returns_rows
            else "record"
            if set_returns
            else _fn_sql_type(fn.get("returns"))
        )
        specific = f"{name}_{oid}"

        db.execute(
            "INSERT INTO _pg_proc (oid, proname, pronamespace, proowner, prokind, "
            "prosecdef, proleakproof, proisstrict, proretset, provolatile, proparallel, "
            "pronargs, pronargdefaults, prorettype, prosrc) "
            "VALUES (?, ?, ?, 10, 'f', false, false, false, ?, 'v', 'u', ?, 0, 0, ?)",
            [oid, name, _PUBLIC_NS_OID, set_returns, len(args), name],
        )
        db.execute(
            "INSERT INTO _is_routines (specific_catalog, specific_schema, specific_name, "
            "routine_catalog, routine_schema, routine_name, routine_type, data_type, "
            "routine_body, external_language, is_deterministic, sql_data_access, security_type) "
            "VALUES (?, 'public', ?, ?, 'public', ?, 'FUNCTION', ?, "
            "'EXTERNAL', 'EXTERNAL', 'NO', 'MODIFIES', 'INVOKER')",
            [database, specific, database, name, ret_sql],
        )
        for pos, arg in enumerate(args, 1):
            db.execute(
                "INSERT INTO _is_parameters (specific_catalog, specific_schema, specific_name, "
                "ordinal_position, parameter_mode, is_result, parameter_name, data_type) "
                "VALUES (?, 'public', ?, ?, 'IN', 'NO', ?, ?)",
                [database, specific, pos, arg.get("name"), _fn_sql_type(arg.get("type"))],
            )
        oid += 1
