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
) -> None:
    """Refuse the statement ``tree``, read from ``text``, where it calls a function ``role_id`` may
    not: V009 or V007 for each, recorded as a denial. ``tree`` is as its caller wrote it.
    ``governance`` gives the role's governance, and ``ctx`` is its surface's; None for a statement of
    the system catalog, which reads the fields of no registered table. ``names_written``: the
    functions Provisa wrote calls of into it (``ClientStatement.names_written``)."""
    if tree.find(exp.Func, exp.Dot, exp.Operator, exp.Column) is None:
        return
    from provisa.compiler.called_functions import refused_calls, refused_fields
    from provisa.compiler.row_types import row_types_named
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
    await _refuse(refused, text, role_id, state)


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
