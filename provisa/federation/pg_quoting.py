# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a2c51-9d4e-4b7a-a1c6-5e2d8f0b7c94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How a value is written into a statement the PostgreSQL engine runs: the one place.

Every statement given to the PostgreSQL engine that carries a registered value -- a source's
host, port, database, user, credential or path, a table's schema or name, a column's name -- writes
it through :func:`pg_lit` (a string literal) or :func:`pg_ident` (an identifier). A text handed to
``cursor.execute`` with no parameters runs every statement in it, so a value written any other way
is a statement of its author's choosing (tests/unit/federation/test_engine_ddl_quoting.py holds
each site to this).

The engine's server runs with ``standard_conforming_strings`` on (PostgreSQL's default since 9.1):
a backslash in a literal is an ordinary character.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from provisa.compiler.sql_literals import sql_literal

if TYPE_CHECKING:
    from collections.abc import Sequence

    import sqlglot.expressions as exp


def pg_lit(value: str | int) -> str:
    """``value`` as a PostgreSQL string literal. A NUL character has no literal and is refused
    (``sql_literals.UnencodableLiteral``)."""
    return sql_literal(str(value), "postgres")


def pg_ident(*parts: str) -> str:
    """``parts`` as a quoted, dot-joined PostgreSQL identifier: ``pg_ident("s", "t")`` is
    ``"s"."t"``. A NUL character has no place in a name and is refused."""
    if not parts:
        raise ValueError("an identifier has at least one part")
    if any("\x00" in part for part in parts):
        raise ValueError("an identifier cannot hold a NUL character")
    return ".".join('"' + part.replace('"', '""') + '"' for part in parts)


# -- statements: SQLGlot builders, and the SQL/MED writers ---------------------------------------
#
# REQ-913 (amended 2026-12-02): Provisa's statements to its engines are SQLGlot trees, every
# configured name an identifier node. SQLGlot has no node for the SQL/MED statements (it reads
# CREATE SERVER, CREATE USER MAPPING and IMPORT FOREIGN SCHEMA only as commands), so each of those
# is one writer here, its names written by pg_ident and its values by pg_lit.


def pg_create_schema(schema: str) -> str:
    """``CREATE SCHEMA IF NOT EXISTS "schema"``: SQLGlot's Create node, written for PostgreSQL."""
    import sqlglot.expressions as exp

    pg_ident(schema)  # refuses a NUL
    named = exp.Table(this=exp.to_identifier(schema, quoted=True))
    return exp.Create(this=named, kind="SCHEMA", exists=True).sql("postgres")


def _pg_options(options: "Sequence[tuple[str, str | int]]") -> str:
    """`` OPTIONS (key 'value', ...)``, or nothing for no options. A key is the wrapper's own
    option name, written by the code; every value is a literal."""
    if not options:
        return ""
    return " OPTIONS (" + ", ".join(key + " " + pg_lit(value) for key, value in options) + ")"


def fdw_server_ddl(
    server: str,
    wrapper: str,
    options: "Sequence[tuple[str, str | int]]" = (),
    *,
    server_type: str | None = None,
) -> str:
    """``CREATE SERVER IF NOT EXISTS "server" [TYPE 'type'] FOREIGN DATA WRAPPER wrapper
    OPTIONS (...)``. ``wrapper`` is an extension's wrapper name, written by the code."""
    typed = "" if server_type is None else " TYPE " + pg_lit(server_type)
    # REQ-913: writer, SQLGlot reads CREATE SERVER only as a command; names and values quoted here.
    return (
        f"CREATE SERVER IF NOT EXISTS {pg_ident(server)}{typed} FOREIGN DATA WRAPPER {wrapper}"
        + _pg_options(options)
    )


def comment_on_server_ddl(server: str, comment: str) -> str:
    """``COMMENT ON SERVER "server" IS 'comment'``."""
    # REQ-913: writer, SQLGlot reads COMMENT ON SERVER only as a command; name and value quoted here.
    return f"COMMENT ON SERVER {pg_ident(server)} IS {pg_lit(comment)}"


def move_server_ddl(server: str, host: str, port: str) -> str:
    """``ALTER SERVER "server" OPTIONS (SET host '...', SET port '...')``: what was imported
    through it stays, read at the new address."""
    # REQ-913: writer, SQLGlot reads ALTER SERVER only as a command; name and values quoted here.
    return f"ALTER SERVER {pg_ident(server)} OPTIONS (SET host {pg_lit(host)}, SET port {pg_lit(port)})"


def server_fetch_size_ddl(server: str, rows: int, held: bool) -> str:
    """``ALTER SERVER "server" OPTIONS (ADD|SET fetch_size '<rows>')`` (REQ-2404): SET when the
    server ``held`` the option already, ADD when it did not."""
    if held:
        # REQ-913: writer, SQLGlot reads ALTER SERVER only as a command; name and value quoted here.
        return f"ALTER SERVER {pg_ident(server)} OPTIONS (SET fetch_size {pg_lit(str(rows))})"
    # REQ-913: writer, SQLGlot reads ALTER SERVER only as a command; name and value quoted here.
    return f"ALTER SERVER {pg_ident(server)} OPTIONS (ADD fetch_size {pg_lit(str(rows))})"


def server_analyze_sampling_ddl(server: str, sampling: str, held: bool) -> str:
    """``ALTER SERVER "server" OPTIONS (ADD|SET analyze_sampling '<sampling>')`` (REQ-2488): SET
    when the server ``held`` the option already, ADD when it did not."""
    if held:
        # REQ-913: writer, SQLGlot reads ALTER SERVER only as a command; name and value quoted here.
        return f"ALTER SERVER {pg_ident(server)} OPTIONS (SET analyze_sampling {pg_lit(sampling)})"
    # REQ-913: writer, SQLGlot reads ALTER SERVER only as a command; name and value quoted here.
    return f"ALTER SERVER {pg_ident(server)} OPTIONS (ADD analyze_sampling {pg_lit(sampling)})"


def drop_server_ddl(server: str) -> str:
    """``DROP SERVER IF EXISTS "server" CASCADE``: with it go its foreign tables and the live
    views over them."""
    # REQ-913: writer, SQLGlot reads DROP SERVER only as a command; the name is pg_ident.
    return f"DROP SERVER IF EXISTS {pg_ident(server)} CASCADE"


def comment_on_view_ddl(schema: str, view: str, comment: str) -> str:
    """``COMMENT ON VIEW "schema"."view" IS 'comment'``."""
    # REQ-913: writer, SQLGlot reads COMMENT ON VIEW only as a command; name and value quoted here.
    return f"COMMENT ON VIEW {pg_ident(schema, view)} IS {pg_lit(comment)}"


def fdw_user_mapping_ddl(server: str, options: "Sequence[tuple[str, str | int]]" = ()) -> str:
    """``CREATE USER MAPPING IF NOT EXISTS FOR CURRENT_USER SERVER "server" OPTIONS (...)``."""
    # REQ-913: writer, SQLGlot reads CREATE USER MAPPING only as a command; values are pg_lit.
    return (
        f"CREATE USER MAPPING IF NOT EXISTS FOR CURRENT_USER SERVER {pg_ident(server)}"
        + _pg_options(options)
    )


def import_foreign_schema_ddl(
    remote: str, server: str, into: str, limit_to: "Sequence[str]" = ()
) -> str:
    """``IMPORT FOREIGN SCHEMA "remote" [LIMIT TO ("t", ...)] FROM SERVER "server" INTO
    "into"``."""
    # REQ-913: writer, the LIMIT TO clause of IMPORT FOREIGN SCHEMA; each name is pg_ident.
    only = " LIMIT TO (" + ", ".join(pg_ident(t) for t in limit_to) + ")" if limit_to else ""
    # REQ-913: writer, SQLGlot cannot parse IMPORT FOREIGN SCHEMA; each name is pg_ident.
    return (
        f"IMPORT FOREIGN SCHEMA {pg_ident(remote)}{only} FROM SERVER {pg_ident(server)} "
        f"INTO {pg_ident(into)}"
    )


def drop_foreign_table_ddl(*parts: str) -> str:
    """``DROP FOREIGN TABLE IF EXISTS "schema"."table"``."""
    # REQ-913: writer, SQLGlot reads DROP FOREIGN TABLE only as a command; the name is pg_ident.
    return "DROP FOREIGN TABLE IF EXISTS " + pg_ident(*parts)


def pg_table(*parts: str) -> "exp.Table":
    """The table named by quoted ``parts`` (schema, table; or catalog, schema, table). A NUL
    character is refused."""
    import sqlglot.expressions as exp

    pg_ident(*parts)
    nodes = [exp.to_identifier(p, quoted=True) for p in parts]
    name = nodes.pop()
    db = nodes.pop() if nodes else None
    catalog = nodes.pop() if nodes else None
    return exp.Table(this=name, db=db, catalog=catalog)
