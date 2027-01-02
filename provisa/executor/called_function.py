# Copyright (c) 2026 Kenneth Stott
# Canary: 97305a3c-1a14-4880-9318-17463408441a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The function a command registers, as its source's catalog declares it (REQ-870, REQ-1156): a
PostgreSQL database holds several functions of one name, and runs the one that fits a call best.
A command is the one its arguments were registered of."""

# Requirements: REQ-870, REQ-1156

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from provisa.compiler.source_names import Signature

if TYPE_CHECKING:
    from provisa.executor.pool import SourceHandles

#: Each function of one name in one schema: the names and modes of its arguments, and the types it
#: is given. A type is written with its schema, a pseudo-type as NULL: it is settled by the value.
_FUNCTIONS = (
    "SELECT COALESCE(p.proargnames, ARRAY[]::text[]) AS arg_names, "
    "COALESCE(p.proargmodes::text[], ARRAY[]::text[]) AS arg_modes, "
    "ARRAY(SELECT CASE WHEN ty.typtype = 'p' THEN NULL "
    "WHEN tn.nspname = 'pg_catalog' THEN "
    # The one type of PostgreSQL's whose name of two words sqlglot does not read.
    "replace(format_type(ty.oid, -1), 'bit varying', 'varbit') "
    "ELSE quote_ident(tn.nspname) || '.' || quote_ident(ty.typname) END "
    "FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY AS a(oid, at) "
    "JOIN pg_type ty ON ty.oid = a.oid JOIN pg_namespace tn ON tn.oid = ty.typnamespace "
    "ORDER BY a.at) AS arg_types, "
    "p.pronargdefaults::integer AS defaults, p.provariadic <> 0 AS variadic, "
    # A type, or an array's of it, that a value of another is cast to by a function of the source's
    # only where the cast is written (castcontext), and that is given for one of that other unasked.
    "ARRAY(SELECT EXISTS (SELECT 1 FROM pg_cast asked JOIN pg_cast unasked "
    "ON unasked.castsource = asked.casttarget AND unasked.casttarget = asked.castsource "
    "WHERE asked.casttarget IN (ty.oid, ty.typelem) AND asked.castcontext <> 'i' "
    "AND asked.castfunc >= 16384 AND unasked.castcontext = 'i') "
    "FROM unnest(p.proargtypes::oid[]) WITH ORDINALITY AS a(oid, at) "
    "JOIN pg_type ty ON ty.oid = a.oid ORDER BY a.at) AS cast_both_ways "
    "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
    "WHERE n.nspname = $1 AND p.proname = $2 ORDER BY p.oid"
)
#: pg_proc.proargmodes of an argument a call gives.
_GIVEN = frozenset("ibv")

#: What each connected driver's catalog answered, by the command as stored: a source connected
#: again, and a command saved again, is read again. One its catalog does not say is not kept: its
#: function may be made since.
_read: WeakKeyDictionary[Any, dict[str, tuple[Signature, bool]]] = WeakKeyDictionary()


def _signature(row: Any) -> Signature:
    names, modes, types, defaults, variadic, both_ways = row
    if modes:
        names = [n for n, mode in zip(names, modes, strict=True) if mode in _GIVEN]
    return Signature(
        tuple(n or None for n in names) if names else (None,) * len(types),
        tuple(types),
        defaults,
        variadic,
        tuple(both_ways),
    )


def registered(functions: list[Signature], arguments: list[Mapping[str, Any]]) -> Signature | None:
    """The one of ``functions`` a command with the declared ``arguments`` is of: the only one, else
    the only one of those types, as the catalog spells them or as a registration does. None where
    that says none, or more than one."""
    from provisa.api.admin.introspect import _pg_type_to_gql  # noqa: PLC0415

    if len(functions) == 1:
        return functions[0]
    declared = [str(a["type"]) for a in arguments]
    scalars = {"Int", "Float", "Boolean", "String", "DateTime"}
    plain = [t if t in scalars else _pg_type_to_gql(t) for t in declared]
    fitting = [f for f in functions if len(f.types) == len(declared) and None not in f.types]
    exact = [f for f in fitting if list(f.types) == [t.lower() for t in declared]]
    alike = [f for f in fitting if [_pg_type_to_gql(t or "") for t in f.types] == plain]
    named = [f for f in alike if list(f.names) == [a["name"] for a in arguments]]
    for found in (exact, alike, named):
        if len(found) == 1:
            return found[0]
    return None


async def signature(
    pool: SourceHandles, command: Mapping[str, Any]
) -> tuple[Signature, bool] | None:
    """The function ``command`` registers as its PostgreSQL source's catalog declares it, and
    whether it is the only one of its name there; None where the catalog does not say which one
    it is. A catalog that cannot be read raises its source's error, and nothing is called."""
    from provisa.transpiler.catalog_read import catalog_read  # noqa: PLC0415

    source, schema, name = command["source_id"], command["schema_name"], command["function_name"]
    arguments = list(command.get("arguments") or [])
    held = _read.setdefault(pool.get(source), {})
    key = json.dumps([schema, name, arguments], sort_keys=True, default=str)
    if key not in held:
        answer = await pool.execute(source, catalog_read(pool, source, _FUNCTIONS, [schema, name]))
        functions = [_signature(row) for row in answer.rows]
        found = registered(functions, arguments)
        if found is None:
            return None
        held[key] = (found, len(functions) == 1)
    return held[key]
