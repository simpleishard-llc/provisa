# Copyright (c) 2026 Kenneth Stott
# Canary: 9b4d1e73-2c58-4a06-8f17-6e3a0c9d5b82
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a scheduled SQL trigger may run (REQ-1003, REQ-1004, REQ-2001).

A trigger's statement inserts, updates or deletes rows of registered tables, or calls one
registered command (``SELECT name(arguments)``, its arguments values) — nothing else — and runs
as the role the trigger names: a row write through the one write admission, a command call through
the command executor's admission. Creating an object (CREATE
TABLE … AS SELECT, or any other definition) is refused when the trigger is saved and again when it
runs, naming the trigger. Its date tokens supply values only (scheduler/templating.py).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError

from provisa.scheduler.templating import substitute_date_tokens

if TYPE_CHECKING:
    from provisa.compiler.called_functions import Commands

_ROW_WRITES = (exp.Insert, exp.Update, exp.Delete)
_VALUES = (exp.Literal, exp.Boolean, exp.Null, exp.Neg)


def command_call(statement: exp.Expr) -> exp.Anonymous | None:  # pyright: ignore[reportPrivateImportUsage]
    """The command a statement calls when it is one call of one: ``SELECT name(values)``, reading
    no table, its arguments values (REQ-2001). None for any other statement."""
    if (
        not isinstance(statement, exp.Select)
        or statement.args.get("from_")
        or statement.args.get("from")
    ):
        return None
    if len(statement.expressions) != 1:
        return None
    call = statement.expressions[0]
    if isinstance(call, exp.Alias):
        call = call.this
    if not isinstance(call, exp.Anonymous) or not all(
        isinstance(a, _VALUES) for a in call.expressions
    ):
        return None
    return call


def commands_called(
    sql: str, trigger_id: str, commands: Iterable[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """Those of ``commands`` (their rows) the trigger's statement calls, by the names SQL calls
    them by. One :func:`checked_trigger_sql` refuses calls none: its run is refused the same."""
    try:
        rendered = checked_trigger_sql(sql, trigger_id, datetime.now(UTC))
    except TriggerSqlRefused:
        return []
    return _called_in(sqlglot.parse_one(rendered, read="postgres"), _named_among(commands))


def with_those_they_call(
    called: Iterable[Mapping[str, Any]], commands: Iterable[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """The commands ``called``, and those of ``commands`` they call in their own SQL, and those
    call, to the last, each once: a call of a command in a command's SQL runs as the role the
    command was called as."""
    every = _named_among(commands)
    found = list(called)
    for command in found:  # which grows as it is read, and ends at a cycle
        sql = _own_sql(command)
        if sql is not None:
            found += [c for c in _called_in(sql, every) if c not in found]
    return found


def _named_among(commands: Iterable[Mapping[str, Any]]) -> "Commands":
    from provisa.compiler.called_functions import Commands

    return Commands(every=tuple(dict(c) for c in commands), usable=())


def _called_in(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    every: "Commands",
) -> list[Mapping[str, Any]]:
    """Those of ``every`` that ``tree`` calls, each once."""
    from provisa.compiler.called_functions import written

    found: list[Mapping[str, Any]] = []
    for call in tree.find_all(exp.Anonymous):
        found += [c for c in every.named(written(call)) if c not in found]
    return found


def _own_sql(command: Mapping[str, Any]) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
    """The SQL of ``command``'s own that Provisa runs, read as its run reads it; None for a command
    of any other kind. A native query is its source's: no name in it is a command's."""
    from provisa.core.sql_expression import parse_template
    from provisa.core.statement_declaration import KIND, declared

    kind = command.get("impl_kind")  # a webhook has none
    if kind not in (KIND, "sql_expression"):
        return None
    given = (command["name"], command["binding"], [a["name"] for a in command["arguments"]])
    if kind == KIND:
        return sqlglot.parse_one(declared(*given).sql, read="postgres")
    return parse_template(*given)


class TriggerSqlRefused(ValueError):
    """A scheduled statement the trigger may not run, said naming the trigger."""


def checked_trigger_sql(sql: str, trigger_id: str, run_at: datetime) -> str:
    """``sql`` with its date tokens rendered for ``run_at``, once it is shown to be one row write
    or one command call. Raises :class:`TriggerSqlRefused` naming ``trigger_id`` otherwise."""
    try:
        rendered = substitute_date_tokens(sql, run_at)
    except ValueError as exc:
        raise TriggerSqlRefused(f"trigger {trigger_id!r}: {exc}") from exc
    try:
        statements = [s for s in sqlglot.parse(rendered, read="postgres") if s is not None]
    except SqlglotError as exc:
        raise TriggerSqlRefused(f"trigger {trigger_id!r}: its SQL does not parse: {exc}") from exc
    if len(statements) != 1:
        raise TriggerSqlRefused(
            f"trigger {trigger_id!r}: runs one statement; this SQL holds {len(statements)}"
        )
    statement = statements[0]
    if isinstance(statement, exp.Create):
        raise TriggerSqlRefused(
            f"trigger {trigger_id!r}: creates an object ({statement.key.upper()} "
            f"{statement.args.get('kind') or ''}); a scheduled statement only inserts, updates "
            "or deletes rows of registered tables"
        )
    if not isinstance(statement, _ROW_WRITES) and command_call(statement) is None:
        raise TriggerSqlRefused(
            f"trigger {trigger_id!r}: a scheduled statement inserts, updates or deletes rows of "
            f"registered tables, or calls one registered command; this one is "
            f"{statement.key.upper()}"
        )
    return rendered
