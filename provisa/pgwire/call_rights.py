# Copyright (c) 2026 Kenneth Stott
# Canary: 4e681e84-0e12-46b9-85a8-cdd29e6607cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a client's statement may call, judged where it enters the one pipeline (REQ-870, REQ-1156,
REQ-1928): the commands the role may use, read from the model in force, and the rule itself
(:mod:`provisa.compiler.called_functions`)."""

# Requirements: REQ-870, REQ-1156, REQ-1928, REQ-1386

from __future__ import annotations

import functools
from collections.abc import Callable, Collection
from typing import Any

import sqlglot.expressions as exp


def commands_judged(state: Any, role_id: str, governance: Callable[[], Any] | None = None) -> Any:
    """The registered commands, and those ``role_id`` may use
    (``mutation_authz.command_reachable``), an agent only where its person is entitled to it."""
    from provisa.agents.as_command import withheld
    from provisa.compiler.called_functions import commands_of
    from provisa.security.mutation_authz import command_reachable

    registries = ("tracked_functions", "tracked_webhooks", "column_transforms")
    # A registry not loaded holds no command, and a name of none is refused.
    functions, webhooks, transforms = (getattr(state, r, None) or {} for r in registries)
    every = [*functions.values(), *webhooks.values()]

    def is_column(name: str) -> bool:
        return governance is not None and any(
            column.lower() == name
            for columns in governance().all_columns.values()
            for column, _ in columns
        )

    if not every:
        return commands_of((), (), transforms, is_column)
    role = state.roles[role_id]
    usable = [c for c in every if command_reachable(c, role) and not withheld(state, role_id, c)]
    return commands_of(every, usable, transforms, is_column)


#: The dialects that read ``(value).name`` as the call ``name(value)`` where it is no field.
_READS_AS_A_CALL = frozenset({"postgres", "redshift"})


def _is_composite(column: dict) -> bool:
    """Whether a registered column's native type is one its PostgreSQL source defines."""
    from provisa.core.ir_types import is_ir_type
    from provisa.core.source_type_descriptor import dialects

    native, platform = column.get("native_type"), column.get("native_platform")
    if not native or dialects().get(platform or "") not in _READS_AS_A_CALL:
        return False
    return not is_ir_type(native.split("[", 1)[0], platform)


def fields_modelled(gov_ctx: Any, state: Any, commands: Any) -> Any:
    """What the model says of what a statement reads fields of (``value_fields.Model``). A column
    may hold some where it is JSON, or of no known type; PostgreSQL's JSON has none, so where it
    may run the statement -- the engine, the table's source, whatever a view reads -- only a
    composite does. A column the role is not served is read of nothing here: V003 refuses it."""
    from provisa.compiler.called_functions import written
    from provisa.compiler.naming import table_id_of
    from provisa.compiler.relation_columns import model_columns
    from provisa.compiler.stage2 import bind_fields, read_name
    from provisa.compiler.value_fields import Model
    from provisa.core.catalog_types import is_json_type
    from provisa.core.models import DERIVED_SOURCE_ID

    def structured(table: exp.Table, name: str) -> bool:
        table_id = table_id_of(table, gov_ctx.table_map)
        assert table_id is not None  # model_columns answered for it
        stored = {name, read_name(gov_ctx, table_id, name).lower()}
        visible = gov_ctx.visible_columns[table_id]
        if visible is not None and not stored & {column.lower() for column in visible}:
            return True
        if not any(
            column.lower() in stored and (not dtype or is_json_type(dtype))
            for column, dtype in gov_ctx.all_columns[table_id]
        ):
            return False
        registered = next(t for t in state.tables if t["id"] == table_id)
        if (
            state.federation_engine.dialect not in _READS_AS_A_CALL
            and registered["source_id"] != DERIVED_SOURCE_ID
            and gov_ctx.dialects.get(table_id) not in _READS_AS_A_CALL
        ):
            return True
        return any(
            c["column_name"].lower() in stored and _is_composite(c) for c in registered["columns"]
        )

    def outputs(call: exp.Expr) -> frozenset[str] | None:
        named = commands.named(written(call)) if isinstance(call, exp.Anonymous) else []
        names = {c["name"].lower() for n in named for c in n.get("output_columns") or ()}
        return frozenset(names) if names else None

    def bound(tree: exp.Expr) -> exp.Expr:
        tree = tree.copy()
        bind_fields(tree, gov_ctx, structured=True)
        return tree

    return Model(model_columns(gov_ctx), structured, outputs, bound)


async def refuse_calls(
    tree: exp.Expr,
    text: str,
    role_id: str,
    state: Any,
    governance: Callable[[], Any] | None = None,
    ctx: Any = None,
    names_written: Collection[str] = (),
) -> Any:
    """Refuse the statement ``tree``, read from ``text``, where it calls a function ``role_id`` may
    not: V009 or V007 for each, recorded as a denial. ``tree`` is as its caller wrote it.
    ``governance`` gives the role's governance, and ``ctx`` is its surface's; None for a statement of
    the system catalog, which reads the fields of no registered table. ``names_written``: the
    functions Provisa wrote calls of into it (``ClientStatement.names_written``).

    Answers what the statement names of its sources (``source_names.OfSources``), each written in
    ``tree`` as what the source registers it as: the statement is given so to the pipeline, which
    holds it to where it runs (:func:`refuse_elsewhere`)."""
    from provisa.compiler.source_names import OfSources

    if tree.find(exp.Func, exp.Dot, exp.Operator, exp.Column, exp.DataType) is None:
        return OfSources()
    from provisa.compiler.called_functions import refused_calls, refused_fields
    from provisa.compiler.row_types import row_types_named
    from provisa.compiler.source_names import refused_types, types_named, write_enums
    from provisa.compiler.value_fields import NO_MODEL

    commands = commands_judged(state, role_id, governance)
    casts = [] if ctx is None else row_types_named(tree, ctx)
    refused = refused_calls(
        tree,
        commands,
        lambda: state.federation_engine.dialect,
        casts,
        of_the_catalog=ctx is None,
        names_written=names_written,
    )
    model = functools.cache(
        lambda: NO_MODEL if governance is None else fields_modelled(governance(), state, commands)
    )
    refused += refused_fields(tree, model)
    enum = _enums(state, functools.cache(lambda: _sources_read(tree, state, governance)))
    if ctx is not None:
        refused += refused_types(tree, casts, lambda: state.federation_engine.dialect, enum)
    await _refuse(refused, text, role_id, state)
    if ctx is None:
        return OfSources()  # Provisa's own forms answer it, on no source
    write_enums(tree, enum)
    # What its caller names: a command's argument may be of any type of its source.
    types = frozenset(named for _, named in types_named(tree))
    return OfSources(await _write_calls(tree, commands, text, role_id, state, governance), types)


def _enum_of(state: Any, source_id: str, said: tuple[str | None, str]) -> Any:
    """The enum of ``source_id`` a type's name is of: with no schema, public's before another's, as
    the source itself reads the name."""
    from provisa.core.pg_enum import named

    _, enums = state.pg_enums_by_source.get(source_id, (None, {}))
    schema, name = said
    public = enums.get(("public", name)) if schema is None else None
    return public or named(enums, schema, name)


def _enums(
    state: Any, read: Callable[[], Collection[str]]
) -> Callable[[tuple[str | None, str]], Any]:
    """The enum a type's name is of: one of a source the statement reads (``read``), before one of
    any other, which is refused where the statement runs (:func:`refuse_elsewhere`)."""

    def enum(said: tuple[str | None, str]) -> Any:
        sources = sorted(state.pg_enums_by_source, key=lambda source: source not in read())
        return next((e for s in sources if (e := _enum_of(state, s, said)) is not None), None)

    return enum


async def _write_calls(
    tree: exp.Expr,
    commands: Any,
    text: str,
    role_id: str,
    state: Any,
    governance: Callable[[], Any] | None,
) -> frozenset[Any]:
    """Each call ``tree`` makes of a source's function, in place, as the one its command registers;
    refused where its source does not say which that is, or that one does not take what the call
    gives it. What they are of."""
    from provisa.api.org_runtime import sources_of
    from provisa.compiler.called_functions import names_written_by
    from provisa.compiler.source_names import Function, arguments, fits, source_calls, write_as
    from provisa.compiler.sql_validator import ValidationViolation
    from provisa.core.command_bindings import binding_name
    from provisa.executor.called_function import signature

    functions = set()
    # Inside out: each is written with the calls it holds as they are written by then.
    for call, of in reversed(source_calls(tree, commands)):
        if len(of) > 1:
            read = _sources_read(tree, state, governance)
            of = [c for c in of if c["source_id"] in read] or of
        if len(of) > 1:
            said = names_written_by(call)[0]
            of = [c for c in of if said.means(binding_name(c, "sql") or c["name"])] or of
        command, name = of[0], of[0]["function_name"]
        wrong = "names more than one command here" if len(of) > 1 else None
        found, alone = None, False
        pool = state.source_pools
        source = command["source_id"]
        if wrong is None and pool.has(source) and pool.dialect_for(source) == "postgres":
            held = await signature(pool.of(sources_of(state)), command)
            if held is None:
                wrong = "names more than one function of its source, or none it declares"
            else:
                found, alone = held
                # One given fewer than it takes may be another's whole call.
                whole = alone or (len(arguments(call)) == len(found.types) and not found.variadic)
                if not fits(call, found) or not whole:
                    wrong = f"takes {len(found.types)} argument(s), each of its declared type"
        if wrong is not None:
            refusal = ValidationViolation("V009", f"Function {name!r} is not served: it {wrong}")
            await _refuse([refusal], text, role_id, state)
        function = Function(source, command["schema_name"], name)
        write_as(call, function, found, alone)
        functions.add(function)
    return frozenset(functions)


def _sources_read(
    tree: exp.Expr, state: Any, governance: Callable[[], Any] | None
) -> frozenset[str]:
    """The sources of the registered tables ``tree`` reads, through the views it names too."""
    from provisa.compiler.naming import table_id_of
    from provisa.compiler.view_expand import parsed_view

    if governance is None:
        return frozenset()
    table_map = governance().table_map
    registered = {t["id"]: t for t in state.tables}
    ids: set[int] = set()
    pending = [tree]
    while pending:
        for table in pending.pop().find_all(exp.Table):
            table_id = table_id_of(table, table_map)
            if table_id is None or table_id not in registered or table_id in ids:
                continue
            ids.add(table_id)
            if view := registered[table_id].get("view_sql"):
                pending.append(parsed_view(view))
    return frozenset(registered[i]["source_id"] for i in ids)


async def refuse_elsewhere(
    tree: exp.Expr, of: Any, source: str | None, text: str, role_id: str, state: Any
) -> None:
    """Refuse the governed statement ``tree`` where it is routed to a place that does not hold what
    its caller named of a source (``of``, :func:`refuse_calls`'s answer): ``source``, None for the
    engine."""
    if not of:
        return
    from provisa.compiler.source_names import refused_where_it_runs

    if source is not None:
        postgres = state.source_pools.dialect_for(source) in _READS_AS_A_CALL

        def holds(named: tuple[str | None, str]) -> bool:
            return not postgres or _enum_of(state, source, named) is not None

    else:
        engines = state.federation_engine.dialect != "postgres"

        def holds(named: tuple[str | None, str]) -> bool:
            return engines  # which has no type of a source's to run a function of

    await _refuse(refused_where_it_runs(tree, of, source, holds), text, role_id, state)


async def refuse_model_calls(
    tree: exp.Expr,
    text: str,
    role_id: str,
    state: Any,
    gov_ctx: Any,
    table_ids: Collection[int],
    *,
    of_the_catalog: bool = False,
) -> None:
    """Refuse the governed statement ``tree`` where SQL the model put in it -- a view's body, a row
    rule, a mask -- calls a function that reads or acts on the engine, or on a source of the tables
    ``table_ids`` (``called_functions.server_calls``), whenever that SQL was saved."""
    if tree.find(exp.Func) is None:
        return
    from provisa.compiler.called_functions import server_calls
    from provisa.compiler.stage2 import read_table_ids

    # Those a view's body and a row rule read among them.
    read = {*table_ids, *read_table_ids(tree, gov_ctx)}
    dialects = {state.federation_engine.dialect}
    dialects |= {gov_ctx.dialects[t] for t in read if t in gov_ctx.dialects}
    commands = every_command(state)
    refused = server_calls(tree, commands, dialects, of_the_catalog=of_the_catalog)
    await _refuse(refused, text, role_id, state)


def model_calls_refused(tree: exp.Expr, source_types: Collection[str], state: Any) -> str | None:
    """Why SQL being saved in the model, ``tree``, may not be (:func:`refuse_model_calls` judges it
    where it is read): the call it makes that reads or acts on the engine, or on a source of
    ``source_types``; None where it makes none."""
    from provisa.compiler.called_functions import may_read_a_server, server_calls
    from provisa.core.source_type_descriptor import dialects

    if not may_read_a_server(tree):
        return None  # on no engine: none is asked for
    read = {state.federation_engine.dialect, *(dialects().get(t, "") for t in source_types)}
    refused = server_calls(tree, every_command(state), read)
    return refused[0].message if refused else None


def every_command(state: Any) -> Any:
    """Every registered command, as the model's own SQL may call it."""
    from provisa.compiler.called_functions import commands_of

    # A registry not loaded holds no command.
    registries = (getattr(state, r, None) or {} for r in ("tracked_functions", "tracked_webhooks"))
    return commands_of([c for registry in registries for c in registry.values()], ())


async def refuse_named_calls(tree: exp.Expr, text: str, role_id: str, state: Any) -> None:
    """Refuse a statement another language was translated to, ``tree``, where it holds a function
    its caller named that no command was put in place of (``refused_names``), as
    :func:`refuse_calls` does a SQL statement's."""
    from provisa.compiler.called_functions import refused_names

    await _refuse(refused_names(tree), text, role_id, state)


async def _refuse(refused: list[Any], text: str, role_id: str, state: Any) -> None:
    if not refused:
        return
    from provisa.audit.pipeline import write_denial
    from provisa.compiler.sql_validator import GovernanceRefused

    await write_denial(text, role_id, None, None, state)
    raise GovernanceRefused(refused)
