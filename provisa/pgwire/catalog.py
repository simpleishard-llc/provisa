# Copyright (c) 2026 Kenneth Stott
# Canary: 88e0dfd5-5252-4cb3-83c0-4fa63effc0d4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's catalog on a Provisa connection (REQ-2190): which statements are the catalog's, and
their answers. SET, SHOW and transaction control are the session's, answered here; any other is
addressed to the meta domain (catalog_route) and governed as a read of it."""

# Requirements: REQ-127, REQ-128, REQ-363

# complexity-gate: allow-ble=1 reason="classify() fail-opens on unparseable SQL (REQ-127) to a regex-based catalog-name scan so a malformed introspection query is still intercepted rather than crashing the pgwire session"

from __future__ import annotations

import dataclasses
import datetime
import logging
import re
import threading
from collections.abc import Mapping
from typing import Any

from provisa.pgcatalog_core.statements import CATALOG_NAMES, CATALOG_SCHEMAS, reads_catalog
from provisa.pgwire.catalog_route import (
    RESOLVED_REGS,
    CatalogRequest,
    address,
    govern_addressed,
    next_txid,
)
from provisa.pgwire.cast_types import record_text
from provisa.pgwire.client_statement import ClientStatement, kept_per_text
from provisa.pgwire.catalog_data import (
    _KNOWN_SETTINGS,
    _TYPEINFO_COL_TYPES,
    _TYPEINFO_COLS,
    typeinfo,
)
from provisa.pgcatalog_core.pg17 import PROC_NAMES, TYPES
from provisa.pgwire.constant_arguments import evaluable_node, is_constant
from provisa.pgwire.session_zone import (
    SessionZone,
    set_config_call,
    set_config_text,
    set_config_word,
)
from provisa.pgwire.catalog_server_answers import ANSWERED as _SERVER_ANSWERED
from provisa.pgwire.catalog_server_answers import REWRITTEN
from provisa.core.pg_error import PostgresError, from_engine, postgres_error
from provisa.transpiler.metadata_functions import (
    FORMS,
    READS_THE_SERVER,
    RELATION_FORMS,
    MetadataFunctionRefused,
)
from provisa.transpiler.metadata_settings import relation_names_literal

log = logging.getLogger(__name__)

_SET_RE = re.compile(r"^\s*SET\b", re.IGNORECASE)
_SHOW_RE = re.compile(r"^\s*SHOW\b", re.IGNORECASE)
_SHOW_ZONE_RE = re.compile(r"^\s*SHOW\s+(?:\"?TimeZone\"?|TIME\s+ZONE)\s*$", re.IGNORECASE)
_SHOWS_ZONE_RE = re.compile(r"^\s*SHOW\s+(?:ALL\b|\"?TimeZone\b|TIME\s+ZONE\b)", re.IGNORECASE)
_TXN_RE = re.compile(
    r"^\s*(BEGIN|START\s+TRANSACTION|START|COMMIT|END|ROLLBACK|ABORT|DISCARD|RESET|DEALLOCATE|SAVEPOINT|RELEASE)\b",
    re.IGNORECASE,
)

_SHOW_MIN_PARTS = 2

#: A call sqlglot reads as syntax of its own (provisa.transpiler.pg_functions.readable).
_UNPARSED_CALL = re.compile(r"\b(convert|json_object)\s*\(")

# REQ-2167: a statement that only sleeps, as PostgreSQL's pg_sleep(seconds) does, answering void.
_SLEEP_CALLS = frozenset({"pg_sleep", "pg_sleep_for", "pg_sleep_until"})
#: The functions a statement that only calls one (no argument, no alias) is answered here with.
_SCALAR_CALLS = frozenset(
    {
        "current_user",
        "session_user",
        "current_database",
        "current_schema",
        "version",
        "pg_backend_pid",
        "pg_is_in_recovery",
        "txid_current",
        "pg_advisory_unlock_all",
    }
)


def _only_call(tree) -> tuple[str, Any, str] | None:
    """What a statement that is only ``SELECT [pg_catalog.]f(...) [AS a]`` calls, read on its tree:
    the function's name, its call and the alias (empty for none); None for any other statement."""
    import sqlglot.expressions as exp

    if not isinstance(tree, exp.Select) or len(tree.selects) != 1:
        return None
    if any(tree.args.get(k) for k in tree.args if k != "expressions"):
        return None
    projection = tree.selects[0]
    call = projection.unalias()
    if isinstance(call, exp.Dot) and call.this.name.lower() == "pg_catalog":
        call = call.expression
    named = {
        exp.CurrentUser: "current_user",
        exp.SessionUser: "session_user",
        exp.CurrentDatabase: "current_database",
        exp.CurrentSchema: "current_schema",
        exp.CurrentVersion: "version",
    }.get(type(call))
    if named is None and isinstance(call, exp.Anonymous):
        named = call.name.lower()
    return None if named is None else (named, call, projection.alias)


def _scalar_call(tree) -> str | None:
    """The scalar function (``_SCALAR_CALLS``) a statement only calls, with no argument and no
    alias; None for any other statement."""
    import sqlglot.expressions as exp

    only = _only_call(tree)
    if only is None:
        return None
    name, call, alias = only
    if alias or name not in _SCALAR_CALLS:
        return None
    return None if isinstance(call, exp.Anonymous) and call.expressions else name


def _sleep_call(tree) -> str | None:
    """The sleep function a statement only calls; None for any other statement."""
    only = _only_call(tree)
    return only[0] if only is not None and only[0] in _SLEEP_CALLS else None


def _parse_typeinfo_oids(statement: ClientStatement) -> list[int] | None:
    """The OIDs asyncpg's type introspection asks for: the array its ``ANY($1::oid[])`` was bound
    to, read on the tree (REQ-2167); None while the ``$1`` is unbound (Describe)."""
    import sqlglot.expressions as exp

    for any_ in statement.required().find_all(exp.Any):
        bound = any_.this
        while isinstance(bound, (exp.Cast, exp.Paren)):
            bound = bound.this
        if isinstance(bound, exp.Literal) and bound.is_string:
            raw = bound.name.strip().removeprefix("{").removesuffix("}")
            return [int(x) for x in raw.split(",") if x.strip()]
    return None


def _handle_typeinfo_tree(oids: list[int]):
    from provisa.executor.result import QueryResult

    rows = []
    _ti = typeinfo()
    for oid in oids:
        info = _ti.get(oid)
        if info is None:
            continue
        ns, name, kind, basetype, elemtype, elemdelim, range_subtype = info
        elem_name = _ti[elemtype][1] if elemtype and elemtype in _ti else None
        base_name = _ti[basetype][1] if basetype and basetype in _ti else None
        range_name = _ti[range_subtype][1] if range_subtype and range_subtype in _ti else None
        rows.append(
            (
                oid,
                ns,
                name,
                kind,
                basetype,
                elemtype,
                elemdelim,
                range_subtype,
                None,
                None,
                0,
                base_name,
                elem_name,
                range_name,
            )
        )
    return QueryResult(rows=rows, column_names=_TYPEINFO_COLS, column_types=_TYPEINFO_COL_TYPES)


_SCALAR_NAMES = frozenset(
    {
        "current_user",
        "session_user",
        "current_database",
        "current_schema",
        "version",
        "pg_backend_pid",
        "pg_is_in_recovery",
        "txid_current",
    }
)


# REQ-2167 (PGWIRE'S CATALOG FUNCTIONS): the catalog functions clients call (psql describe.c,
# pgAdmin, DBeaver) that are answered with their form. Called on its own, in a statement reading no
# table, the statement is the engine's once written in the form (REQ-2190).
_STANDALONE_CATALOG_FUNCTIONS = frozenset(
    {
        "pg_encoding_to_char",
        "has_table_privilege",
        # REQ-2190: left to the engine, DuckDB's own answers TRUE for a column the role is not served.
        "has_column_privilege",
        "has_any_column_privilege",
        "pg_get_function_arguments",
        "pg_get_function_identity_arguments",
        "pg_get_function_result",
        "pg_get_function_sqlbody",
        "pg_get_functiondef",
        "pg_get_indexdef",
        "pg_get_partition_constraintdef",
        "pg_get_partkeydef",
        "pg_get_ruledef",
        "pg_get_serial_sequence",
        "pg_get_statisticsobjdef_columns",
        "pg_get_statisticsobjdef_expressions",
        "pg_get_triggerdef",
        "pg_get_userbyid",
        "pg_relation_is_publishable",
        "pg_tablespace_location",
        "quote_ident",
        "format_type",
        "pg_table_is_visible",
        "pg_relation_size",
        "pg_total_relation_size",
        "pg_indexes_size",
        # Decision 2b: answered by the catalog's macros (catalog_macros) or its rewrite.
        "getdatabaseencoding",
        "pg_char_to_encoding",
        "pg_database_size",
        "pg_table_size",
        "pg_tablespace_size",
        "pg_column_size",
        "quote_literal",
        "pg_statistics_obj_is_visible",
        "aclexplode",
        "pg_options_to_table",
        "pg_partition_tree",
        "pg_partition_ancestors",
        "pg_show_all_settings",
        "pg_describe_object",
        "pg_identify_object",
        "acldefault",
        "oidvectortypes",
        "pg_cursor",
        "pg_sequence_last_value",
        "bpchar",
        "has_type_privilege",
        "pg_available_extensions",
        "json_to_record",
        "pg_blocking_pids",
        "pg_current_logfile",
        "pg_get_keywords",
        "pg_get_replica_identity_index",
        "pg_get_viewdef",
        "pg_stat_reset_single_table_counters",
        "ts_token_type",
        "pg_partition_root",
        # REQ-2190: left to the engine, its own built-ins answer these whatever the model says.
        "has_database_privilege",
        "has_foreign_data_wrapper_privilege",
        "has_function_privilege",
        "has_language_privilege",
        "has_schema_privilege",
        "has_sequence_privilege",
        "has_server_privilege",
        "has_tablespace_privilege",
        "pg_has_role",
        "pg_collation_is_visible",
        "pg_conversion_is_visible",
        "pg_function_is_visible",
        "pg_opclass_is_visible",
        "pg_operator_is_visible",
        "pg_opfamily_is_visible",
        "pg_ts_config_is_visible",
        "pg_ts_dict_is_visible",
        "pg_ts_parser_is_visible",
        "pg_ts_template_is_visible",
        "pg_type_is_visible",
        "pg_get_constraintdef",
        "pg_get_expr",
        "pg_is_other_temp_schema",
        "col_description",
        "obj_description",
        "shobj_description",
        *_SERVER_ANSWERED,
        *REWRITTEN,
    }
)


def _reads_only_meta(tree) -> bool:
    """Whether every table ``tree`` reads is meta's: such a statement runs on the control plane."""
    import sqlglot.expressions as exp

    tables = list(tree.find_all(exp.Table))
    return bool(tables) and all((t.db or "").lower() == "meta" for t in tables)


#: What is written in its form in a statement on the control plane.
_FORM_NAMES = frozenset({*(name for name, _ in (*FORMS, *RELATION_FORMS)), *READS_THE_SERVER})


def _calls_a_catalog_function_alone(tree) -> bool:
    import sqlglot.expressions as exp

    # A set-returning one read in FROM is a table only in form.
    if any(
        not (
            isinstance(t.this, exp.Anonymous)
            and t.this.name.lower() in _STANDALONE_CATALOG_FUNCTIONS
        )
        for t in tree.find_all(exp.Table)
    ):
        return False
    return any(
        fn.name.lower() in _STANDALONE_CATALOG_FUNCTIONS for fn in tree.find_all(exp.Anonymous)
    )


def _names_a_catalog_object(tree) -> bool:
    """A cast to an object identifier type the model resolves (``'orders'::regclass``): its form is
    a read of meta, as to_regclass's is, or for a number the oid it is, then the engine's."""
    import sqlglot.expressions as exp

    from provisa.transpiler.node_names import pg_type_name

    return any(
        pg_type_name(cast.to, sized=True).removeprefix("pg_catalog.").removesuffix("[]")
        in RESOLVED_REGS
        for cast in tree.find_all(exp.Cast)
    )


@kept_per_text
def classify(statement: ClientStatement) -> str:  # REQ-127, REQ-128, REQ-363
    """Return 'INTERCEPT' or 'PASS_THROUGH'. A function of the statement text alone — asked on
    every execution of a statement, so the answer is kept per text (kept_per_text). The tree read
    is the statement's own, read where it arrived (REQ-913)."""
    stripped = statement.text.strip()
    # REQ-913: client-utility -- SET, SHOW and transaction control, read once as commands: sqlglot
    # reads SHOW and SET TIME ZONE only as commands, and misreads START TRANSACTION and ABORT
    if _SET_RE.match(stripped) or _SHOW_RE.match(stripped) or _TXN_RE.match(stripped):
        return "INTERCEPT"
    try:
        import sqlglot.expressions as exp

        # REQ-2167: read as the transpiler reads it; ``::cstring[]`` is no subscript (pg_syntax).
        tree = statement.required()
        if _scalar_call(tree) is not None or _sleep_call(tree) is not None:
            return "INTERCEPT"
        if reads_catalog(tree):
            return "INTERCEPT"
        for func in tree.find_all(exp.Anonymous):
            fn = func.name.lower()
            if "current_setting" in fn or "set_config" in fn:
                return "INTERCEPT"
            if fn in _SCALAR_NAMES or (fn in _FORM_NAMES and _reads_only_meta(tree)):
                return "INTERCEPT"  # REQ-2190: left in, it would answer about the control plane
            if any(
                x in fn
                for x in (
                    "obj_description",
                    "col_description",
                    "shobj_description",
                    "pg_get_expr",
                    "pg_stat_get",
                )
            ):
                return "INTERCEPT"
        for col in tree.find_all(exp.Column):
            if col.name.lower() in _SCALAR_NAMES:
                return "INTERCEPT"
        if _calls_a_catalog_function_alone(tree) or _names_a_catalog_object(tree):
            return "INTERCEPT"
        for node in tree.walk():
            if type(node).__name__ in (
                "CurrentUser",
                "SessionUser",
                "CurrentDatabase",
                "CurrentSchema",
                "CurrentCatalog",
            ):
                return "INTERCEPT"
    except Exception:
        lower = stripped.lower()
        # REQ-913: client-statement -- a statement sqlglot cannot read has no tree; it is routed by
        # the names it mentions to the catalog database, whose own parser reads it
        if _UNPARSED_CALL.search(lower) and " from " not in lower:
            return "INTERCEPT"  # REQ-2167: sqlglot reads it as syntax; the catalog DB as a call
        for name in CATALOG_NAMES:
            # REQ-913: client-statement -- unreadable by sqlglot, routed by name (as above)
            if re.search(r"\b" + re.escape(name) + r"\b", lower):
                return "INTERCEPT"
        for schema in CATALOG_SCHEMAS:
            if schema in lower:
                return "INTERCEPT"
    return "PASS_THROUGH"


def _handle_show(sql: str, settings: Mapping[str, str]):
    """Answer SHOW commands without DuckDB."""
    from provisa.executor.result import QueryResult

    normalized = sql.strip().rstrip(";")
    # REQ-913: client-utility -- SHOW is read only as a command, once
    if re.match(r"^\s*SHOW\s+TRANSACTION\s+ISOLATION\s+LEVEL\s*$", normalized, re.IGNORECASE):
        return QueryResult(rows=[("read committed",)], column_names=["transaction_isolation"])
    # REQ-913: client-utility -- SHOW is read only as a command, once
    if _SHOW_ZONE_RE.match(normalized):
        return QueryResult(rows=[(settings["timezone"],)], column_names=["TimeZone"])
    parts = normalized.split()
    if len(parts) < _SHOW_MIN_PARTS:
        return QueryResult(rows=[], column_names=[])
    setting = parts[1].lower()
    if setting == "all":
        rows = [(k, v) for k, v in settings.items()]
        return QueryResult(rows=rows, column_names=["name", "setting"])
    value = settings.get(setting, "")
    return QueryResult(rows=[(value,)], column_names=[setting])


#: The schema a session is in, as current_schema() answers it (Flight SQL's GetSessionOptions
#: answers the same, REQ-2175).
CURRENT_SCHEMA = "public"


def _handle_scalar(sql: str, role_id: str, state):
    from provisa.executor.result import QueryResult

    s = sql.strip().lower()
    if "current_user" in s or "session_user" in s:
        return QueryResult(rows=[(role_id,)], column_names=["current_user"])
    if "current_database" in s:
        from provisa.pgwire.catalog_data import served_database_name

        return QueryResult(rows=[(served_database_name(state),)], column_names=["current_database"])
    if "version()" in s:
        return QueryResult(rows=[("PostgreSQL 14.0 on Provisa",)], column_names=["version"])
    if "current_schema()" in s:
        return QueryResult(rows=[(CURRENT_SCHEMA,)], column_names=["current_schema"])
    if "pg_backend_pid()" in s:
        return QueryResult(rows=[(0,)], column_names=["pg_backend_pid"])
    if "pg_is_in_recovery()" in s:
        # Provisa is never a replica.
        return QueryResult(rows=[(False,)], column_names=["pg_is_in_recovery"])
    if "txid_current()" in s:
        return QueryResult(rows=[(next_txid(),)], column_names=["txid_current"])
    if "pg_advisory_unlock_all()" in s:
        # asyncpg's pool connection-release reset query (Connection.get_reset_query()) always
        # includes this. A connection's own call releases its locks in the server
        # (server._advisory_answer); answered here it has none: one row, one NULL column, same as
        # _handle_scalar's other functions.
        return QueryResult(rows=[(None,)], column_names=["pg_advisory_unlock_all"])
    return None


def _handle_txid(sql: str):
    """Answer the JDBC/DataGrip status probe combining pg_is_in_recovery + txid_current.

    `SELECT CASE WHEN pg_is_in_recovery() THEN NULL ELSE CAST(...txid_current()...) END
    AS current_txid` resolves to a single-column bigint without reaching the engine.
    """
    from provisa.executor.result import QueryResult

    lower = sql.lower()
    if "pg_is_in_recovery" not in lower or "txid_current" not in lower:
        return None
    m = re.search(r"\bAS\s+(\w+)\s*$", sql.strip(), re.IGNORECASE)
    col = m.group(1) if m else "current_txid"
    return QueryResult(rows=[(next_txid(),)], column_names=[col], column_types=["BIGINT"])


def _set_config_value(call, settings: Mapping[str, str]) -> str | None:
    """What set_config(name, value, is_local) answers (``call``, its node): the value it set, as
    PostgreSQL does, and of TimeZone the name it read that as. None where the name or the value is
    not a string literal."""
    args = call.expressions
    name = set_config_text(args[0]) if args else None
    value = set_config_text(args[1]) if len(args) > 1 else None
    if name is None or value is None:
        return None
    if name.lower() == "timezone":
        return settings["timezone"]
    return value


def _handle_current_setting(statement: ClientStatement, settings: Mapping[str, str]):
    """Answer a statement that is only SELECT current_setting('x') [AS a] [, set_config(...) [AS b]]
    without DuckDB. Any other statement that mentions current_setting is None: the catalog read
    answers it with the rest of the statement intact (REQ-2167, REQ-2204). A statement that cannot
    be read is None too."""
    import sqlglot.expressions as exp
    from provisa.executor.result import QueryResult

    if "current_setting" not in statement.text.lower():
        return None
    tree = statement.tree()
    if not isinstance(tree, exp.Select) or any(
        tree.args.get(k) for k in tree.args if k not in ("expressions", "kind")
    ):
        return None

    names: list[str] = []
    values: list[str | None] = []
    for projection in tree.expressions:
        alias = projection.alias if isinstance(projection, exp.Alias) else ""
        call = projection.this if isinstance(projection, exp.Alias) else projection
        if not isinstance(call, exp.Anonymous):
            return None
        fn = call.name.lower()
        args = call.expressions
        if fn == "current_setting" and len(args) == 1 and _is_string_literal(args[0]):
            names.append(alias or "current_setting")
            values.append(settings.get(args[0].name.lower(), ""))
        elif fn == "set_config" and names:  # only after a current_setting
            names.append(alias or "set_config")
            values.append(_set_config_value(call, settings))
        else:
            return None
    return QueryResult(rows=[tuple(values)], column_names=names)


def _is_string_literal(node) -> bool:
    import sqlglot.expressions as exp

    return isinstance(node, exp.Literal) and node.is_string


#: An object identifier value a statement reads with its name, its oid and name held together.
_NAMED_VALUES = frozenset({"regclass", "regnamespace"})


def _pg_types(statement: ClientStatement, names: list[str]) -> list[str]:
    """Each column's type as PostgreSQL 17 declares it, by position or else by name; "" for one it
    does not. Read on the statement's one tree (REQ-913)."""
    from provisa.pgwire.catalog_types import result_types

    declared = result_types(statement)
    if len(declared) == len(names):
        return [pg_type for _, pg_type in declared]
    by_name = dict(reversed(declared))
    return [by_name.get(name, "") for name in names]


def _declared_types(
    statement: ClientStatement, names: list[str], served: list[str]
) -> list[str]:  # REQ-2167
    """Each column's type as PostgreSQL 17 declares it where the served value has that type's
    wire form (a catalog column served as text that PostgreSQL declares name keeps its text, sent
    as name); otherwise the type it is served with. Columns pair up by position, or by name where
    the served relation's columns are not PostgreSQL's."""
    from provisa.pgwire.catalog_types import CATALOG_TYPE_OIDS
    from provisa.pgwire.server import same_wire_form

    pg_types = _pg_types(statement, names)
    return [
        pg_type
        if pg_type
        and (
            pg_type == "record"
            or pg_type in CATALOG_TYPE_OIDS
            or pg_type in _NAMED_VALUES
            # A read of an undeclared numeric is floating point (REQ-1961); a catalog's is exact.
            or pg_type == "decimal"
            or same_wire_form(pg_type, duck_type)
        )
        else duck_type
        for pg_type, duck_type in zip(pg_types, served)
    ]


_EVALUATOR_LOCK = threading.Lock()
_EVALUATOR: Any = None


def _constant_evaluator():
    """The one DuckDB a constant argument is evaluated on, opened once: opening a database per
    statement cost ~14 ms, which a driver's pool timing counts against the statement (psycopg's
    test_queue wants 0.2 s sleeps done within 0.24 s). Each evaluation runs on its own cursor."""
    global _EVALUATOR
    with _EVALUATOR_LOCK:
        if _EVALUATOR is None:
            from provisa.core import engine_memory

            _EVALUATOR = engine_memory.connect()
        return _EVALUATOR


def _handle_pg_sleep(statement: ClientStatement, name: str):  # REQ-2167
    """pg_sleep(seconds), pg_sleep_for(interval) or pg_sleep_until(timestamp with time zone):
    sleeps that long and answers void (empty text); strict, so a NULL argument answers NULL
    without sleeping. A sleep longer than the request has left ends with
    the request's timeout."""
    import sqlglot.expressions as exp
    from sqlglot.errors import SqlglotError

    from provisa.executor.result import QueryResult

    refused = NotImplementedError(
        f"{name}: an argument that is not a constant expression is not supported"
    )
    try:
        # The sleep is answered here and never enters the pipeline.
        tree = statement.required()
    except SqlglotError as exc:
        raise refused from exc
    if not isinstance(tree, exp.Select) or len(tree.selects) != 1:
        raise refused
    column = tree.selects[0].alias or name
    call = tree.selects[0].unalias()
    if isinstance(call, exp.Dot):
        call = call.expression
    args = call.expressions if isinstance(call, exp.Anonymous) else []
    if len(args) != 1 or not is_constant(args[0]):
        raise refused
    arg = exp.Paren(this=evaluable_node(args[0]))
    seconds = {
        "pg_sleep": lambda: exp.cast(
            arg, exp.DataType.build("DOUBLE PRECISION", dialect="postgres")
        ),
        "pg_sleep_for": lambda: exp.Extract(this=exp.var("EPOCH"), expression=arg),
        "pg_sleep_until": lambda: exp.Sub(
            this=exp.Extract(this=exp.var("EPOCH"), expression=arg),
            expression=exp.Extract(this=exp.var("EPOCH"), expression=exp.CurrentTimestamp()),
        ),
    }[name]()
    seconds_sql = exp.Select(expressions=[seconds]).sql(dialect="duckdb")
    con = _constant_evaluator().cursor()
    try:
        ((seconds,),) = con.execute(seconds_sql).fetchall()
    finally:
        con.close()
    if seconds is not None and seconds > 0:
        # Within the request's own budget (REQ-1905): the sleep is a wait the deadline's cancel
        # wakes, so a CancelRequest or the request timeout ends it early, as it ends a driver's
        # statement; the deadline's own error (57014) follows.
        from provisa.core import request_deadline

        woken = threading.Event()
        with request_deadline.cancel_on_deadline(woken.set):
            woken.wait(seconds)
        request_deadline.check()
    return QueryResult(
        rows=[(None if seconds is None else "",)],
        column_names=[column],
        column_types=["void"],
    )


@dataclasses.dataclass(frozen=True)
class CatalogSession:
    """The connection a catalog statement is answered for: what pg_stat_activity lists of it
    (REQ-2167). ``backend_start`` is when the connection was made."""

    pid: int
    application_name: str = ""
    backend_start: datetime.datetime | None = None
    system_user: str | None = None
    time_zone: str | None = None
    zone: SessionZone | None = None
    #: The org whose advisory locks pg_locks lists (advisory_locks.LOCKS keys them by org).
    org_id: str | None = None
    #: What the connection's own set_config(name, value, false) set (the connection's dict, which
    #: a set_config here writes): current_setting reads it back. Never a catalog view's setting.
    client_settings: dict[str, str] | None = None
    #: The cursors pg_cursors lists of the connection: its DECLAREd ones and the open portal.
    cursors: tuple[dict, ...] = ()
    #: The client's end of the connection, (host, port), which pg_stat_activity lists.
    client_end: tuple = ()
    #: The statements the connection has run, this one with them: pg_stat_database's xact_commit.
    queries: int = 0


def _reads_zone(statement: ClientStatement) -> bool:
    """Whether ``statement`` reads TimeZone: a SHOW of it (or of ALL), or current_setting('timezone')
    read on its tree."""
    import sqlglot.expressions as exp

    # REQ-913: client-utility -- SHOW is read only as a command, once
    if _SHOWS_ZONE_RE.match(statement.text):
        return True
    if "current_setting" not in statement.text.lower():  # REQ-913: walk-test, spares the walk
        return False
    tree = statement.tree()
    return tree is not None and any(
        fn.name.lower() == "current_setting"
        and fn.expressions
        and _is_string_literal(fn.expressions[0])
        and fn.expressions[0].name.lower() == "timezone"
        for fn in tree.find_all(exp.Anonymous)
    )


def _session_settings(
    statement: ClientStatement, session: CatalogSession | None
) -> Mapping[str, str]:
    """The settings as this session has them, what it set itself over the server's. A statement
    that reads TimeZone in a session whose zone cannot be told is refused; any other is
    answered."""
    zone = None if session is None else session.zone
    own = (session.client_settings if session is not None else None) or {}
    if zone is None:
        return {**_KNOWN_SETTINGS, **own}
    if _reads_zone(statement):
        return {**_KNOWN_SETTINGS, **own, "timezone": zone.named()}
    return {
        **_KNOWN_SETTINGS,
        **own,
        "timezone": zone.shown() or _KNOWN_SETTINGS["timezone"],
    }


def _keep_set_config(call, session: CatalogSession | None) -> None:
    """A set_config(name, value, false) (``call``, its node) is the session's from then on, as
    PostgreSQL keeps it; one local to a transaction ends with it, and TimeZone is the session
    zone's to keep."""
    if session is None or session.client_settings is None:
        return
    args = call.expressions
    if len(args) != 3:
        return
    name, value, local = (
        set_config_text(args[0]),
        set_config_text(args[1]),
        set_config_word(args[2]),
    )
    if name is None or value is None or local is None or local.lower() not in ("false", "f", "off"):
        return
    if name.lower() != "timezone":
        session.client_settings[name.lower()] = value


def _list_session(cur, role_id: str, session: CatalogSession, sql: str) -> None:
    """Make ``session`` the one row of pg_stat_activity, for this statement's cursor alone: a
    temporary table of the same name shadows the shared, empty one, and goes with the cursor
    (REQ-2167). The row is the session as PostgreSQL shows a backend running a statement."""
    cur.execute(
        "CREATE TEMPORARY TABLE _pg_stat_activity AS SELECT * FROM main._pg_stat_activity LIMIT 0"
    )
    cur.execute(
        "INSERT INTO _pg_stat_activity (datid, datname, pid, usesysid, usename, application_name, "
        "backend_start, xact_start, query_start, state_change, state, query, backend_type) "
        "SELECT d.oid, d.datname, ?, (SELECT r.oid FROM _pg_roles r WHERE r.rolname = ?), ?, ?, ?, "
        "now(), now(), now(), 'active', ?, 'client backend' FROM _pg_database d",
        [session.pid, role_id, role_id, session.application_name, session.backend_start, sql],
    )


#: regproc's oid, a value of which a driver hands over as the function's name.
_REGPROC_OID = 24
_PROC_OIDS = {name: oid for oid, name in PROC_NAMES.items()}
#: PostgreSQL's oids of a value it sends in text as a vector of numbers.
_VECTOR_OIDS = frozenset({22, 30})


def _catalog_request(
    statement: ClientStatement, role_id: str, state, session: CatalogSession | None
) -> CatalogRequest:
    from provisa.pgwire.catalog_facts import role_facts, row_counts
    from provisa.pgwire.catalog_data import served_database_name
    from provisa.transpiler.metadata_facts import catalog_facts

    sql = statement.text.strip().rstrip(";")
    held = getattr(state, "pg_source_enums", None)
    enums = tuple(held.values()) if isinstance(held, dict) else ()
    connection: dict[str, str] = {}
    if session is not None:
        connection = {
            "pid": str(session.pid),
            "application_name": session.application_name,
            "backend_start": session.backend_start.isoformat() if session.backend_start else "",
            "queries": str(session.queries),
            **_client_end_told(session.client_end),
            **({"system_user": session.system_user} if session.system_user else {}),
            **({"time_zone": session.time_zone} if session.time_zone else {}),
        }
    return CatalogRequest(
        role_id=role_id,
        database=served_database_name(state),
        # Only the privilege functions read them, and the model is walked for them.
        facts=role_facts(role_id, state)
        if "_privilege" in sql.lower()
        else catalog_facts(role_id, {}),
        settings=_session_settings(statement, session),
        pid=session.pid if session is not None else 0,
        session={
            **connection,
            **({"query": sql} if "pg_stat_activity" in sql.lower() else {}),
            **({"locks": _advisory_locks(session)} if "pg_locks" in sql.lower() else {}),
            **({"enums": _enums_told(enums)} if enums else {}),
            **({"cursors": _cursors_told(session)} if "pg_cursor" in sql.lower() else {}),
            **(
                {"row_estimates": _row_estimates_told(row_counts(role_id, state))}
                if "pg_stat_user_tables" in sql.lower()
                else {}
            ),
        },
        enums=enums,
        reltuples=row_counts(role_id, state) if "reltuples" in sql.lower() else {},
    )


def _client_end_told(end: tuple) -> dict[str, str]:
    """The client's address and port, as pg_stat_activity's view reads them: none where the
    connection's client end is not known."""
    if len(end) < 2:
        return {}
    return {"client_addr": str(end[0]), "client_port": str(end[1])}


def _row_estimates_told(counts: Mapping[int, float]) -> str:
    """The role's row estimates by relation oid, as pg_stat_user_tables' view reads them (JSON):
    a table with none is not in it."""
    import json

    return json.dumps({str(oid): round(rows) for oid, rows in counts.items()})


def _cursors_told(session: CatalogSession | None) -> str:
    """The connection's cursors, as pg_cursors' view reads them (JSON)."""
    import json

    return json.dumps(list(session.cursors) if session is not None else [])


def _enums_told(enums: tuple) -> str:
    """The sources' enums, as pg_type's and pg_enum's views read them (JSON)."""
    import json

    return json.dumps(
        [
            {
                "oid": e.oid,
                "array_oid": e.array_oid,
                "schema": e.schema,
                "name": e.name,
                "labels": list(e.labels),
            }
            for e in enums
        ]
    )


def _advisory_locks(session: CatalogSession | None) -> str:
    """The advisory locks of the asking session's org, as pg_locks' view reads them (JSON)."""
    import json

    from provisa.pgwire import advisory_locks

    if session is None:
        return "[]"
    return json.dumps(advisory_locks.LOCKS.held(session.org_id))


def _served_type(oid: int) -> str:
    """The type PostgreSQL said it sent, by the name the catalog's own list gives it."""
    entry = TYPES.get(oid)
    return entry[-1] if entry is not None else "text"


def _as_declared(statement: ClientStatement, result):
    """``result`` with its columns of the statement as the client wrote it (read on its one tree,
    REQ-913): a catalog relation's columns are PostgreSQL 17's types, which a view holds as what it
    can."""
    from provisa.executor.result import QueryResult

    # An engine answered a statement that reads no table: its own column types, no oids.
    served = [_served_type(oid) for oid in result.column_type_oids or ()] or list(
        result.column_types or ()
    )
    if len(served) != len(result.column_names):
        served = ["text"] * len(result.column_names)
    col_types = _declared_types(statement, result.column_names, served)
    if not result.rows or all(v is None for row in result.rows for v in row):
        # REQ-2171: a NULL has no form of its own, so it is what PostgreSQL declares it.
        col_types = [d or c for d, c in zip(_pg_types(statement, result.column_names), col_types)]
    oids = result.column_type_oids or ()
    vectors = [i for i, oid in enumerate(oids) if oid in _VECTOR_OIDS]
    procs = [i for i, oid in enumerate(oids) if oid == _REGPROC_OID]
    records = [i for i, declared in enumerate(col_types) if declared == "record"]
    rows = result.rows
    if vectors or records or procs:
        rows = [
            tuple(
                record_text(v)
                if i in records
                else [int(n) for n in v.split()]
                if i in vectors and isinstance(v, str)
                else _PROC_OIDS.get(v, 0)
                if i in procs and isinstance(v, str)
                else v
                for i, v in enumerate(row)
            )
            for row in rows
        ]
    return _with_own_oids(
        QueryResult(rows=rows, column_names=result.column_names, column_types=col_types),
        oids,
        served,
    )


def _array_text(value: list) -> str:
    return "{" + ",".join("NULL" if v is None else str(v) for v in value) + "}"


def _with_own_oids(result, oids, served: list[str]):
    """A column of a type the wire has no form of its own for (tsquery, xml[]) is sent as text under
    PostgreSQL's oid, which is what its text form is: the client names it as PostgreSQL does."""
    from provisa.pgwire.server import BVTYPE_TO_OID, _sql_type_to_bvtype

    declared = result.column_types
    own: list[int | None] = [None] * len(declared)
    for i, oid in enumerate(oids):
        if declared[i] == served[i] and BVTYPE_TO_OID[_sql_type_to_bvtype(served[i])] != oid:
            own[i] = oid
            declared[i] = "text"
    if not any(own):
        return result
    result.column_type_oids = own
    result.rows = [
        tuple(
            _array_text(v) if own[i] is not None and isinstance(v, list) else v
            for i, v in enumerate(row)
        )
        for row in result.rows
    ]
    return result


def _unbound(statement: ClientStatement) -> ClientStatement:
    """``statement`` with each $N NULL, on its tree (REQ-2167): a ``$1`` in a string literal is
    its text."""
    if "$" not in statement.text:
        return statement
    import sqlglot.expressions as exp

    def null(node: exp.Expr) -> exp.Expr:
        unbound = isinstance(node, exp.Parameter) and node.name.isdigit()
        return exp.Null() if unbound else node

    return statement.written(statement.required().transform(null))


def _read_meta(
    statement: ClientStatement, role_id: str, state, session: CatalogSession | None, run
):
    """The statement as a read of the meta domain, governed as any read is (REQ-2190): ``run``
    takes the coroutine onto the connection's loop."""
    from provisa.pgwire._pipeline import _execute_plan
    from provisa.pgwire.own_statement import refuse_reserved_names

    sql = statement.text.strip().rstrip(";")
    request = _catalog_request(statement, role_id, state, session)
    # A $N a value was not bound for (Describe of an unbound statement): any value describes it.
    try:
        addressed, asked = address(_unbound(statement), request)
    except MetadataFunctionRefused as exc:
        raise PostgresError("0A000", str(exc)) from exc
    if asked is not None:
        told = {**request.session, "asked": relation_names_literal(asked)}
        request = dataclasses.replace(request, session=told)

    async def read():
        # REQ-266: judged on what the client wrote; the forms written into it hold Provisa's names.
        await refuse_reserved_names(
            statement.required(), sql, role_id, state, statement.names_written()
        )
        plan = await govern_addressed(addressed, role_id, request)
        return await _execute_plan(plan)

    try:
        return _as_declared(statement, run(read()))
    except Exception as exc:
        answered = postgres_error(exc) or from_engine(exc)
        if answered is not None:
            raise answered from exc
        log.error(
            "[CATALOG] sql=%r addressed=%r: %s",
            sql[:200],
            addressed.sql(dialect="postgres")[:200],
            exc,
        )
        raise


def answer(
    statement: ClientStatement,
    role_id: str,
    state,
    session: CatalogSession | None = None,
    *,
    run=None,
):
    """Return a QueryResult for intercepted catalog/SET/SHOW queries (REQ-532). ``session`` is the
    connection asking, which pg_stat_activity lists; a statement with none lists no session.
    ``run`` runs a coroutine to completion on the connection's own loop. ``statement`` is read
    where it arrived (REQ-913): each answer below that reads it by its tree reads that one."""
    from provisa.executor.result import QueryResult

    stripped = statement.text.strip().rstrip(";")

    # REQ-913: client-utility -- SET and transaction control, read once as commands (classify)
    if _TXN_RE.match(stripped) or _SET_RE.match(stripped):
        return QueryResult(rows=[], column_names=[])

    settings = _session_settings(statement, session)
    # REQ-913: client-utility -- SHOW is read only as a command, once
    if _SHOW_RE.match(stripped):
        return _handle_show(stripped, settings)

    tree = statement.tree()
    sleep = _sleep_call(tree)
    if sleep is not None:
        return _handle_pg_sleep(statement, sleep)

    if _scalar_call(tree) is not None:
        result = _handle_scalar(stripped, role_id, state)
        if result is not None:
            return result

    lower_stripped = stripped.lower()
    if "pg_is_in_recovery" in lower_stripped and "txid_current" in lower_stripped:
        result = _handle_txid(stripped)
        if result is not None:
            return result

    if "current_setting" in stripped.lower():
        result = _handle_current_setting(statement, settings)
        if result is not None:
            return result

    if "set_config" in stripped.lower() and "current_setting" not in stripped.lower():
        from provisa.executor.result import QueryResult

        call = set_config_call(statement.tree())
        if call is not None:
            _keep_set_config(call, session)
        return QueryResult(
            rows=[(None if call is None else _set_config_value(call, settings),)],
            column_names=["set_config"],
            column_types=["VARCHAR"],
        )

    # asyncpg type-introspection recursive CTE. During describe ($1 not yet bound)
    # return schema-only. During execute, return rows from _TYPEINFO for the requested OIDs
    # so asyncpg can cache types and stop introspecting.
    if "typeinfo_tree" in stripped.lower():
        oids = _parse_typeinfo_oids(statement)
        if oids is None:
            # Describe phase: $1 still present — return schema, 0 rows
            return QueryResult(
                rows=[], column_names=_TYPEINFO_COLS, column_types=_TYPEINFO_COL_TYPES
            )
        return _handle_typeinfo_tree(oids)

    return _read_meta(statement, role_id, state, session, run)
