# Copyright (c) 2026 Kenneth Stott
# Canary: a90e3d71-58c2-47fb-b6e4-3d0f18c7e6a2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a statement's catalog views read of the request (REQ-2190): the settings the admin terminal
sets in the statement's own transaction, and no other way. A view cannot see who is asking; these
are how it is told. Nothing a client writes reaches them: a statement calling set_config on that
terminal is refused (:func:`refuse_client_settings`)."""

# Requirements: REQ-2190

from __future__ import annotations

from collections.abc import Iterable, Mapping

import sqlglot.expressions as exp

#: Every setting a catalog view reads.
NAMES = (
    "role",
    "can_write",
    "database",
    "sql_convention",
    "gql_convention",
    "domain_prefix",
    "pid",
    "application_name",
    "backend_start",
    "client_addr",
    "client_port",
    "queries",
    "system_user",
    "time_zone",
    "query",
    "locks",
    "enums",
    "cursors",
    "row_estimates",
    "scope",
    "asked",
    "masked",
)
_PREFIX = "provisa.catalog"


#: The role every client statement on the control plane runs as: it may read the tables of the
#: admin terminal and call what PostgreSQL gives every role, and it is no member of
#: pg_read_server_files, pg_read_all_stats or anything else. Its grants are written once those
#: tables are (provisa.api.startup_seed).
CLIENT_ROLE = "provisa_catalog_client"


def enter_client_role() -> str:
    """The statement that makes the rest of this transaction's SQL the client role's."""
    role = exp.to_identifier(CLIENT_ROLE).sql(dialect="postgres")
    # REQ-913: writer sqlglot has no node for SET LOCAL ROLE; a Command node writes it
    return exp.Command(this="SET", expression=f"LOCAL ROLE {role}").sql(dialect="postgres")


#: A client statement on the control plane is not compiled to machine code. Its plan inlines the
#: catalog views a form reads, once for each place the form names an argument: thousands of
#: expressions, which PostgreSQL's JIT (on in the control-plane image, off in pgserver's) compiles
#: anew for every statement, and slower than it runs them -- minutes for one privilege function's
#: call, and memory its backend keeps.
WITHOUT_JIT = "SET LOCAL jit = off"


def setting_expr(name: str) -> exp.Expression:  # REQ-913
    """Reading setting ``name``: NULL or empty on a statement that was not given it."""
    assert name in NAMES, name
    told = exp.Anonymous(
        this="CURRENT_SETTING",
        expressions=[exp.Literal.string(f"{_PREFIX}.{name}"), exp.true()],
    )
    return exp.Nullif(this=told, expression=exp.Literal.string(""))


def setting(name: str) -> str:
    """:func:`setting_expr` as SQL, for a catalog view's or function's definition."""
    return setting_expr(name).sql(dialect="postgres")


def in_scope(value: exp.Expression) -> exp.Expression:  # REQ-913, REQ-1132, REQ-1366
    """Whether ``value`` is one of the table ids a role's meta rows are scoped to, told once by
    the statement's settings: a list written into the statement would be parsed, governed and
    planned for each view it reads. Compared with ``= ANY`` of the told array, never a subquery
    unnesting it: a row rule calls no function that returns rows (REQ-1366)."""
    ids = exp.cast(setting_expr("scope"), exp.DataType.build("INT[]", dialect="postgres"))
    # REQ-1132: a statement that was not told the scope reads none of the model's rows: its ids
    # are no ids, so the comparison is false, as one against an empty list of them.
    none = exp.cast(exp.Literal.string("{}"), exp.DataType.build("INT[]", dialect="postgres"))
    told = exp.Coalesce(this=ids, expressions=[none])
    return exp.EQ(this=value, expression=exp.Any(this=exp.paren(told)))


def asked(*names: exp.Expression) -> exp.Expression:  # REQ-913
    """Whether a row with any of ``names`` is one the statement asks about: the relation names a
    statement's pin tells its views (provisa.pgwire.catalog_pin), all of them where none was
    told."""
    told = exp.cast(setting_expr("asked"), exp.DataType.build("TEXT[]", dialect="postgres"))
    test: exp.Expression = exp.Is(this=setting_expr("asked"), expression=exp.Null())
    for name in names:
        match = exp.EQ(this=name.copy(), expression=exp.Any(this=exp.paren(told.copy())))
        test = exp.Or(this=test, expression=match)
    return exp.paren(test)


def asked_sql(*names: exp.Expression) -> str:
    """:func:`asked` as SQL, for a catalog view's definition."""
    return asked(*names).sql(dialect="postgres")


def relation_names_literal(names: Iterable[str]) -> str:
    """``names`` as the array literal :func:`asked_sql` reads."""
    written = (name.replace("\\", "\\\\").replace('"', '\\"') for name in sorted(names))
    return "{" + ",".join(f'"{name}"' for name in written) + "}"


def set_statement(values: Mapping[str, str]) -> tuple[str, tuple[str, ...]]:
    """The statement setting ``values`` for the rest of this transaction, and its arguments."""
    unknown = set(values) - set(NAMES)
    assert not unknown, unknown
    names = sorted(values)
    calls = [
        exp.Anonymous(
            this="SET_CONFIG",
            expressions=[
                exp.Literal.string(f"{_PREFIX}.{n}"),
                exp.Parameter(this=exp.Literal.number(i)),
                exp.true(),
            ],
        )
        for i, n in enumerate(names, 1)
    ]
    return exp.select(*calls).sql(dialect="postgres"), tuple(values[n] for n in names)


def masked_column_key(table_id: str, column: str) -> str:
    """How :func:`masked_columns_literal` names a column, as SQL over a table id and a column name
    (each an SQL expression): what a catalog view compares to the ``masked`` setting."""
    # REQ-913: template a catalog view's expression authored once from constant column names
    return f"CAST({table_id} AS TEXT) || '.' || {column}"


def masked_columns_literal(masked: Iterable[tuple[int, str]]) -> str:
    """``masked`` -- (table id, column) -- as the text array the ``masked`` setting holds."""
    return relation_names_literal(f"{table_id}.{column}" for table_id, column in masked)


def statement_settings(
    role_id: str,
    can_write: bool,
    database: str,
    domain_prefix: bool,
    *,
    masked: Iterable[tuple[int, str]],
    session: Mapping[str, str] | None = None,
    scope: str | None = None,
) -> dict[str, str]:
    """What a statement's catalog views are told: who asks, what database it is on, the naming in
    force, the columns the role reads under a mask (``masked``: table id, column; each listed
    nullable, REQ-2131), where a connection asks, that connection (pid, application_name,
    backend_start, query), and where the role's meta rows are scoped, to which tables."""
    from provisa.compiler.naming import active_gql_convention, active_sql_form

    return {
        "role": role_id,
        "can_write": "true" if can_write else "false",
        "database": database,
        "sql_convention": active_sql_form(),
        "gql_convention": active_gql_convention(),
        "domain_prefix": "true" if domain_prefix else "false",
        "masked": masked_columns_literal(masked),
        **(session or {}),
        **({"scope": scope} if scope is not None else {}),
    }


class ClientSettingRefused(PermissionError):
    """A statement for the admin terminal that sets a setting."""

    code = "query.function_unsupported"

    def __init__(self) -> None:
        self.params = {"function": "set_config", "dialect": "meta"}
        super().__init__("set_config() is not available on a statement reading the meta domain")


class CatalogViewRefused(ValueError):
    """A catalog view on a route other than the admin terminal: only that terminal tells a statement
    who asks, and its row scope and the views read that, so no other route can answer it."""

    code = "query.catalog_view_refused"
    sqlstate = "0A000"  # feature_not_supported

    def __init__(self, view: str) -> None:
        self.params = {"view": view}
        super().__init__(
            f"{view} is a catalog view of the meta domain and cannot be read in one statement with "
            "a table of a data source: read them in two statements"
        )


def refuse_client_settings(tree: exp.Expr) -> None:
    """Raise :class:`ClientSettingRefused` for a statement (``tree``) that calls set_config, by
    any spelling: the settings a view trusts are the terminal's alone. A statement that merely
    holds the word, in a string or an identifier, is not refused."""
    if any(call.name.lower() == "set_config" for call in tree.find_all(exp.Anonymous)):
        raise ClientSettingRefused
