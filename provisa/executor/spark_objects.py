# Copyright (c) 2026 Kenneth Stott
# Canary: 5c0d7e92-41b8-4f36-a7d3-e19b86f2c054
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What can be run on a Spark cluster's objects (REQ-2275).

A Spark source offers, schema by schema and found in the cluster's catalog:

- Delta's maintenance statements on each Delta table: ``optimize.<table>``, ``vacuum.<table>`` and
  ``restore.<table>``;
- Iceberg's system procedures on each Iceberg table, those the catalog lists in its ``system``
  namespace: ``expire_snapshots.<table>``, ``rewrite_data_files.<table>`` and the like, the
  procedure's ``table`` parameter fixed to the table;
- the procedures the schema itself holds: ``call.<procedure>``.

Offered table by table, so a role holding a command holds it on that table and no other. Each takes
typed parameters. A value is converted to its parameter's type and written into the statement as a
literal node, and a name as an identifier node; an argument left out is left out of the statement.

A catalog does not say whether a procedure reads, so every one is a mutation. Iceberg's procedures
that create a table or a view (migrate, snapshot, register_table, create_changelog_view) are not
offered, a Spark source taking no DDL (REQ-2272), nor is add_files, which brings in another table's
files by a name or path nothing here governs.
"""

# Requirements: REQ-2275

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import sqlglot.expressions as exp

from provisa.api.errors import ApiError
from provisa.core.parameter_values import ParameterValueRefused, convert
from provisa.executor.result import QueryResult
from provisa.transpiler.sqlglot_nodes import DialectForm

SPARK = "spark"
DELTA = "delta"
ICEBERG = "iceberg"
#: The verb of a procedure the schema itself holds.
CALL = "call"
#: The namespace Iceberg's catalogs hold their procedures in.
SYSTEM = "system"
#: How many tables' formats are read from the cluster at once.
_DESCRIBED_AT_ONCE = 8

#: The types a parameter's value is converted to (``core.parameter_values``), by its Spark type.
#: An ARRAY or a MAP is given as JSON, each element converted to the type it declares.
_VALUE_TYPES = {
    "TINYINT": "smallint",
    "SMALLINT": "smallint",
    "INT": "integer",
    "BIGINT": "bigint",
    "FLOAT": "float",
    "DOUBLE": "double",
    "DECIMAL": "numeric",
    "BOOLEAN": "boolean",
    "STRING": "text",
    "DATE": "date",
    "TIMESTAMP": "timestamp",
    "ARRAY": "json",
    "MAP": "json",
}


@dataclass(frozen=True)
class Parameter:
    """One typed parameter: its name, its type as Spark writes it, and whether a call may leave it
    out."""

    name: str
    spark_type: str
    optional: bool = True

    @property
    def value_type(self) -> str:
        """The type a command declares the argument with; KeyError for one no value is given as."""
        return _VALUE_TYPES[re.split(r"[(<]", self.spark_type, maxsplit=1)[0]]

    def argument(self) -> dict[str, Any]:
        """The parameter as a command's argument: one a call may leave out defaults to null."""
        declared: dict[str, Any] = {"name": self.name, "type": self.value_type}
        return {**declared, "default": None} if self.optional else declared


@dataclass(frozen=True)
class Runnable:
    """One thing that can be run: its operation name, its parameters (the required ones first, as
    a call by position leaves out only the last), and the table it is run on (None for a procedure
    of the schema's own)."""

    name: str
    parameters: tuple[Parameter, ...]
    table: str | None

    @property
    def verb(self) -> str:
        return self.name.partition(".")[0]

    @property
    def object_name(self) -> str:
        return self.name.partition(".")[2]


def _required(name: str, spark_type: str) -> Parameter:
    return Parameter(name, spark_type, optional=False)


_TEXT_MAP = "MAP<STRING, STRING>"

#: Delta's maintenance statements, by verb.
DELTA_STATEMENTS: dict[str, tuple[Parameter, ...]] = {
    "optimize": (Parameter("zorder_by", "ARRAY<STRING>"), Parameter("full", "BOOLEAN")),
    "vacuum": (Parameter("retain_hours", "INT"), Parameter("dry_run", "BOOLEAN")),
    "restore": (Parameter("version", "BIGINT"), Parameter("timestamp", "TIMESTAMP")),
}

#: The parameters of Iceberg's procedures beside ``table``, as Iceberg 1.12 declares them
#: (org.apache.iceberg.spark.procedures). Which of them a cluster has is read from its catalog;
#: their parameters are held here because Spark's DESCRIBE PROCEDURE states a procedure's
#: parameters only for a SimpleProcedure, and Iceberg's are not. A cluster of another Iceberg
#: version refuses by name a parameter its own procedure does not take.
ICEBERG_PROCEDURES: dict[str, tuple[Parameter, ...]] = {
    "ancestors_of": (Parameter("snapshot_id", "BIGINT"),),
    "cherrypick_snapshot": (_required("snapshot_id", "BIGINT"),),
    "compute_partition_stats": (Parameter("snapshot_id", "BIGINT"),),
    "compute_table_stats": (
        Parameter("snapshot_id", "BIGINT"),
        Parameter("columns", "ARRAY<STRING>"),
    ),
    "expire_snapshots": (
        Parameter("older_than", "TIMESTAMP"),
        Parameter("retain_last", "INT"),
        Parameter("max_concurrent_deletes", "INT"),
        Parameter("stream_results", "BOOLEAN"),
        Parameter("snapshot_ids", "ARRAY<BIGINT>"),
        Parameter("clean_expired_metadata", "BOOLEAN"),
    ),
    "fast_forward": (_required("branch", "STRING"), _required("to", "STRING")),
    "publish_changes": (_required("wap_id", "STRING"),),
    "remove_orphan_files": (
        Parameter("older_than", "TIMESTAMP"),
        Parameter("location", "STRING"),
        Parameter("dry_run", "BOOLEAN"),
        Parameter("max_concurrent_deletes", "INT"),
        Parameter("file_list_view", "STRING"),
        Parameter("equal_schemes", _TEXT_MAP),
        Parameter("equal_authorities", _TEXT_MAP),
        Parameter("prefix_mismatch_mode", "STRING"),
        Parameter("prefix_listing", "BOOLEAN"),
        Parameter("stream_results", "BOOLEAN"),
    ),
    "rewrite_data_files": (
        Parameter("strategy", "STRING"),
        Parameter("sort_order", "STRING"),
        Parameter("options", _TEXT_MAP),
        Parameter("where", "STRING"),
        Parameter("branch", "STRING"),
    ),
    "rewrite_manifests": (
        Parameter("use_caching", "BOOLEAN"),
        Parameter("spec_id", "INT"),
        Parameter("sort_by", "ARRAY<STRING>"),
    ),
    "rewrite_position_delete_files": (
        Parameter("options", _TEXT_MAP),
        Parameter("where", "STRING"),
    ),
    "rewrite_table_path": (
        _required("source_prefix", "STRING"),
        _required("target_prefix", "STRING"),
        Parameter("start_version", "STRING"),
        Parameter("end_version", "STRING"),
        Parameter("staging_location", "STRING"),
        Parameter("create_file_list", "BOOLEAN"),
    ),
    "rollback_to_snapshot": (_required("snapshot_id", "BIGINT"),),
    "rollback_to_timestamp": (_required("timestamp", "TIMESTAMP"),),
    "set_current_snapshot": (Parameter("snapshot_id", "BIGINT"), Parameter("ref", "STRING")),
}


# -- the statements -------------------------------------------------------------------------------


def _identifier(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


def _relation(schema_name: str, table_name: str) -> exp.Table:
    return exp.Table(this=_identifier(table_name), db=_identifier(schema_name))


def _form(template: str, **holes: exp.Expr) -> DialectForm:
    """A Spark statement SQLGlot reads only as a Command, written once at emission around its
    argument nodes."""
    held = [exp.Alias(this=node, alias=exp.to_identifier(name)) for name, node in holes.items()]
    return DialectForm(this=template, expressions=held, dialect=SPARK, identify=False)


def _scalar(value: Any, data_type: exp.DataType, what: str, parameter: str) -> exp.Expr:
    """``value`` as a literal of ``data_type``."""
    written = data_type.sql(dialect=SPARK)
    converted = convert(
        value,
        _VALUE_TYPES[written.partition("(")[0]],
        table=what,
        parameter=parameter,
    )
    if converted is None or isinstance(converted, (bool, str)):
        return exp.convert(converted)
    if isinstance(converted, date):  # a datetime too
        # A typed literal, TIMESTAMP '...', and not a cast: Spark resolves a cast to a time only
        # after it binds a CALL's arguments, and refuses an Iceberg procedure's call for it ("number
        # of args and params must match after binding"). A time's zone is written, so the session's
        # own zone does not shift it.
        text = converted.isoformat(sep=" ") if isinstance(converted, datetime) else str(converted)
        return _form(written + " {text}", text=exp.Literal.string(text))
    return exp.Cast(this=exp.Literal.string(str(converted)), to=data_type)


def _value(value: Any, parameter: Parameter, what: str) -> exp.Expr:
    """An argument's value as the node its parameter takes: a scalar a literal, an ARRAY or a MAP
    the constructor of its elements' literals."""
    # REQ-913: the type is one this module or the cluster's catalog declares, never a caller's.
    data_type = exp.DataType.build(parameter.spark_type, dialect=SPARK)
    kind = data_type.this
    if kind not in (exp.DataType.Type.ARRAY, exp.DataType.Type.MAP):
        return _scalar(value, data_type, what, parameter.name)
    held = value
    if isinstance(held, str):
        try:
            held = json.loads(held)
        except json.JSONDecodeError as exc:
            raise ParameterValueRefused(what, parameter.name, parameter.spark_type, value) from exc
    if kind is exp.DataType.Type.ARRAY:
        if not isinstance(held, list):
            raise ParameterValueRefused(what, parameter.name, parameter.spark_type, value)
        (element,) = data_type.expressions
        return exp.Anonymous(
            this="ARRAY",
            expressions=[_scalar(v, element.copy(), what, parameter.name) for v in held],
        )
    if not isinstance(held, dict):
        raise ParameterValueRefused(what, parameter.name, parameter.spark_type, value)
    key_type, value_type = data_type.expressions
    return exp.Anonymous(
        this="MAP",
        expressions=[
            node
            for k, v in held.items()
            for node in (
                _scalar(k, key_type.copy(), what, parameter.name),
                _scalar(v, value_type.copy(), what, parameter.name),
            )
        ],
    )


def _given(runnable: Runnable, args: dict[str, Any]) -> dict[str, exp.Expr]:
    """The value nodes of the arguments a call gives, by name; a required one left out, or a value
    that is not of its parameter's type, is refused naming it."""
    missing = [p.name for p in runnable.parameters if not p.optional and args.get(p.name) is None]
    if missing:
        raise ApiError(
            422,
            "functions.argument_missing",
            f"{signature(runnable)}: argument {missing[0]!r} was not given",
            signature=signature(runnable),
            argument=missing[0],
        )
    given: dict[str, exp.Expr] = {}
    for p in runnable.parameters:
        if args.get(p.name) is None:
            continue
        try:
            given[p.name] = _value(args[p.name], p, runnable.name)
        except ParameterValueRefused as exc:
            raise _argument_refused(
                f"{signature(runnable)}: argument {p.name!r} takes a value of type {p.spark_type}"
            ) from exc
    return given


def _argument_refused(said: str) -> ApiError:
    return ApiError(400, "functions.argument_refused", said, reason=said)


def _call(namespace: str, procedure: str, given: dict[str, exp.Expr]) -> DialectForm:
    """``CALL <namespace>.<procedure>(<name> => <value>, ...)``."""
    called = exp.Anonymous(
        this=_identifier(procedure),
        expressions=[exp.Kwarg(this=_identifier(n), expression=v) for n, v in given.items()],
    )
    return _form("CALL {call}", call=exp.Dot.build([_identifier(namespace), called]))


def _optimize(table: exp.Table, args: dict[str, Any], runnable: Runnable) -> DialectForm:
    given = _given(runnable, args)
    template = "OPTIMIZE {table}" + (" FULL" if _on(given.get("full")) else "")
    by = given.get("zorder_by")
    if by is None or not by.expressions:
        return _form(template, table=table)
    # The columns are names: each text an identifier.
    columns = exp.Tuple(expressions=[_identifier(c.name) for c in by.expressions])
    return _form(template + " ZORDER BY {columns}", table=table, columns=columns)


def _vacuum(table: exp.Table, args: dict[str, Any], runnable: Runnable) -> DialectForm:
    given = _given(runnable, args)
    tail = " DRY RUN" if _on(given.get("dry_run")) else ""
    hours = given.get("retain_hours")
    if hours is None:
        return _form("VACUUM {table}" + tail, table=table)
    return _form("VACUUM {table} RETAIN {hours} HOURS" + tail, table=table, hours=_number(hours))


def _restore(table: exp.Table, args: dict[str, Any], runnable: Runnable) -> DialectForm:
    given = _given(runnable, args)
    if len(given) != 1:
        raise _argument_refused(
            f"{signature(runnable)} takes a version or a timestamp, one of the two"
        )
    if "version" in given:
        return _form(
            "RESTORE TABLE {table} TO VERSION AS OF {version}",
            table=table,
            version=_number(given["version"]),
        )
    return _form(
        "RESTORE TABLE {table} TO TIMESTAMP AS OF {timestamp}",
        table=table,
        # The statement's grammar takes the typed literal's text alone.
        timestamp=given["timestamp"].expressions[0].this,
    )


def _on(value: exp.Expr | None) -> bool:
    return isinstance(value, exp.Boolean) and bool(value.this)


def _number(value: exp.Expr) -> exp.Expr:
    """The bare number of an integer argument, where a statement's grammar takes no expression."""
    return exp.Literal.number(value.this.name)


_DELTA_WRITERS = {"optimize": _optimize, "vacuum": _vacuum, "restore": _restore}


def statement(schema_name: str, runnable: Runnable, args: dict[str, Any]) -> DialectForm:
    """The statement ``runnable`` runs with ``args`` (by name), as a node."""
    if runnable.table is None:
        return _call(schema_name, runnable.object_name, _given(runnable, args))
    table = _relation(schema_name, runnable.table)
    writer = _DELTA_WRITERS.get(runnable.verb)
    if writer is not None:
        return writer(table, args, runnable)
    # Iceberg reads the table's name from a text, as Spark writes it.
    named = exp.Literal.string(table.sql(dialect=SPARK))
    return _call(SYSTEM, runnable.verb, {"table": named, **_given(runnable, args)})


def signature(runnable: Runnable) -> str:
    """The operation as it is shown: what it runs on and its typed parameters."""
    shown = ", ".join(
        f"{p.name} {p.spark_type}" + ("" if p.optional else " NOT NULL")
        for p in runnable.parameters
    )
    on = f" on {runnable.table}" if runnable.table is not None else ""
    verb = runnable.object_name if runnable.table is None else runnable.verb
    return f"{verb}({shown}){on}"


# -- the catalog ----------------------------------------------------------------------------------


async def _read(pool: Any, source_id: str, node: exp.Expr) -> QueryResult:
    from provisa.transpiler.catalog_read import catalog_read

    return await pool.execute(source_id, catalog_read(pool, source_id, node))


#: The Spark error classes of a cluster that holds no procedures: its current catalog has none, or
#: (Spark 3) its SQL has no SHOW PROCEDURES.
_NO_PROCEDURES = ("[MISSING_CATALOG_ABILITY.PROCEDURES]", "[PARSE_SYNTAX_ERROR]")


async def _procedures(pool: Any, source_id: str, namespace: str) -> list[str]:
    """The procedures of ``namespace`` in the source's catalog, by SHOW PROCEDURES, whose rows are
    (catalog, namespace, schema, procedure_name)."""
    from provisa.executor.drivers.spark_connect import SparkStatementFailed

    listing = exp.Show(this="PROCEDURES", db=_identifier(namespace))
    try:
        found = await _read(pool, source_id, listing)
    except SparkStatementFailed as refused:
        if any(stated in str(refused) for stated in _NO_PROCEDURES):
            return []
        raise
    at = found.column_names.index("procedure_name")
    return sorted(row[at] for row in found.rows)


async def _format(pool: Any, source_id: str, schema_name: str, table_name: str) -> str:
    from provisa.api.admin.introspect import spark_described_format

    described = exp.Describe(this=_relation(schema_name, table_name), style="EXTENDED")
    return spark_described_format((await _read(pool, source_id, described)).rows)


async def _tables(pool: Any, source_id: str, schema_name: str) -> list[str]:
    """The schema's tables and views: SHOW TABLES' rows are (namespace, tableName, isTemporary)."""
    listing = exp.Show(this="TABLES", db=_identifier(schema_name))
    return [row[1] for row in (await _read(pool, source_id, listing)).rows if not row[2]]


#: One parameter as DESCRIBE PROCEDURE states it: ``IN  days  INT  DEFAULT 7 'how many'``.
_STATED_PARAMETER = re.compile(
    r"(?P<mode>IN|OUT|INOUT)\s+(?P<name>\S+)\s+(?P<type>\w+(?:\s*\([^)]*\)|\s*<.*?>(?=\s|$))?)"
    r"(?P<rest>.*)",
    re.DOTALL,
)


def described_parameters(rows: list[tuple]) -> tuple[Parameter, ...] | None:
    """A procedure's parameters from its DESCRIBE PROCEDURE rows, the required ones first; None
    when the answer states none (no ``Parameters:`` row), or one no value can be given for."""
    lines = [row[0] for row in rows]
    start = next((i for i, line in enumerate(lines) if line.startswith("Parameters:")), None)
    if start is None:
        return None
    stated = [line.removeprefix("Parameters:").strip() for line in lines[start:]]
    if stated == ["()"]:
        return ()
    found: list[Parameter] = []
    for line in stated:
        read = _STATED_PARAMETER.fullmatch(line)
        if read is None or read["mode"] != "IN":
            return None
        parameter = Parameter(
            read["name"], read["type"], optional=read["rest"].lstrip().startswith("DEFAULT ")
        )
        if re.split(r"[(<]", parameter.spark_type, maxsplit=1)[0] not in _VALUE_TYPES:
            return None
        found.append(parameter)
    return tuple(sorted(found, key=lambda p: p.optional))


async def _own_procedure(
    pool: Any, source_id: str, schema_name: str, procedure: str
) -> Runnable | None:
    """A procedure the schema holds; None when the catalog does not state its parameters."""
    described = _form("DESCRIBE PROCEDURE {procedure}", procedure=_relation(schema_name, procedure))
    parameters = described_parameters((await _read(pool, source_id, described)).rows)
    if parameters is None:
        return None
    return Runnable(f"{CALL}.{procedure}", parameters, None)


def _on_table(table: str, table_format: str, system: list[str]) -> list[Runnable]:
    """What runs on ``table``: its format's statements, or the ``system`` procedures it has."""
    if table_format == DELTA:
        offered = DELTA_STATEMENTS
    elif table_format == ICEBERG:
        offered = {p: ICEBERG_PROCEDURES[p] for p in system if p in ICEBERG_PROCEDURES}
    else:
        return []
    return [Runnable(f"{verb}.{table}", takes, table) for verb, takes in offered.items()]


async def runnables(pool: Any, source_id: str, schema_name: str) -> list[Runnable]:
    """Everything ``schema_name`` offers to run."""
    tables = await _tables(pool, source_id, schema_name)
    at_once = asyncio.Semaphore(_DESCRIBED_AT_ONCE)

    async def described(table: str) -> str:
        async with at_once:
            return await _format(pool, source_id, schema_name, table)

    formats = await asyncio.gather(*(described(t) for t in tables))
    system = await _procedures(pool, source_id, SYSTEM) if ICEBERG in formats else []
    found = [
        runnable
        for table, table_format in zip(tables, formats, strict=True)
        for runnable in _on_table(table, table_format, system)
    ]
    for procedure in await _procedures(pool, source_id, schema_name):
        own = await _own_procedure(pool, source_id, schema_name, procedure)
        if own is not None:
            found.append(own)
    return found


async def runnable_named(pool: Any, source_id: str, schema_name: str, name: str) -> Runnable | None:
    """The one ``schema_name`` offers as ``name``, read from the catalog now; None when it offers
    none. Only the object it names is read."""
    verb, _, object_name = name.partition(".")
    if verb == CALL:
        if object_name not in await _procedures(pool, source_id, schema_name):
            return None
        return await _own_procedure(pool, source_id, schema_name, object_name)
    if verb not in DELTA_STATEMENTS and verb not in ICEBERG_PROCEDURES:
        return None
    if object_name not in await _tables(pool, source_id, schema_name):
        return None
    table_format = await _format(pool, source_id, schema_name, object_name)
    system = await _procedures(pool, source_id, SYSTEM) if table_format == ICEBERG else []
    return next((r for r in _on_table(object_name, table_format, system) if r.name == name), None)


# -- a call ---------------------------------------------------------------------------------------


async def run(
    state: Any, source_id: str, schema_name: str, runnable: Runnable, args: dict[str, Any]
) -> list[dict]:
    """Run ``runnable`` with ``args`` on the cluster as the caller, its answer as the rows a command
    returns. A statement the cluster refuses comes back as it stated it. What follows a write to a
    registered table follows this one: a restore or a rollback changes its rows."""
    from provisa.api.org_runtime import sources_of
    from provisa.audit.context import current_audit_identity
    from provisa.executor.drivers.spark_connect import SparkStatementFailed
    from provisa.executor.serialize import result_records
    from provisa.executor.source_operation import _refused, written_table
    from provisa.transpiler.catalog_read import catalog_read

    pool = state.source_pools.of(sources_of(state))
    bound = catalog_read(pool, source_id, statement(schema_name, runnable, args))
    caller = current_audit_identity()
    try:
        # A call with no acting principal (Provisa's own, on a schedule) is the source's.
        result = await (
            pool.execute(source_id, bound)
            if caller is None
            else pool.get(source_id).execute_as(bound, caller.user_id)
        )
    except SparkStatementFailed as refused:
        raise _refused(source_id, runnable.name, None, str(refused)) from refused
    table = (
        written_table(state, source_id, f"{schema_name}.{runnable.table}")
        if runnable.table is not None
        else None
    )
    if table is not None:
        from provisa.api.data.table_written import after_table_written

        await after_table_written(
            state, table_id=table["id"], table_name=table["table_name"], source_id=source_id
        )
    return result_records(result)
