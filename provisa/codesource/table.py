# Copyright (c) 2026 Kenneth Stott
# Canary: f221b57c-e01e-452e-af53-848d88cd0a3c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A read of a code source's table (REQ-1984, REQ-1993): one ``@table`` function of the source,
called in its worker with the statement's arguments, its rows checked against the table's columns.
The caller lands the rows for the engine under those arguments, as a pipeline table's are
(REQ-1980), and a missing required argument was refused before this (REQ-1986).

A code table is named for its function (its ``table_name`` is the function's name). Its parameters
are ``query_arg`` columns, passed to the function in its declared order; one the read gives no
value for is passed as absent, so the function's own default applies.
"""

# Requirements: REQ-1984, REQ-1993, REQ-1375
from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from provisa.codesource.arrow_rows import row_schema, schema_text, table_of
from provisa.codesource.landed import CodeRead
from provisa.codesource.source import CODE_SOURCE_TYPES

if TYPE_CHECKING:
    import pyarrow as pa

    from provisa.core.registration_tags import SuppliedTags
    from provisa.mongodb.pipeline_rows import OutputColumn

QUERY_ARG = "query_arg"


class CodeTableRefused(ValueError):
    """A code table whose definition its source's code does not support, by name."""

    code = "schema.code_table_invalid"

    def __init__(self, table: str, reason: str) -> None:
        super().__init__(f"Table {table!r}: {reason}")
        self.params = {"table": table, "reason": reason}


def is_code_table(table: dict, source_types: dict[str, str]) -> bool:
    """Whether a registered table (a ``state.tables`` row) is a code source's."""
    return source_types.get(table["source_id"]) in CODE_SOURCE_TYPES


def read_in_worker(table: dict, state: Any) -> bool:
    """Whether Provisa reads ``table``, a code table, itself per statement by running its function
    in the worker: the engine does not attach its built host (REQ-2100, the code types'
    ``read_once_per_statement`` hook, REQ-2251)."""
    from provisa.codesource.attach import attached

    return not attached(state, table)


def _get(item: Any, key: str) -> Any:  # a Table model or a state.tables row, or its column
    return item.get(key) if isinstance(item, dict) else getattr(item, key, None)


def export_of(table: Any) -> str:  # a Table model or a state.tables row
    """The function a code table reads: its name is the table's (docs/arch/node-connector.md,
    section 2.2); a steward renames the table's field with its alias."""
    return _get(table, "table_name")


def reads_table(export: Any, table: Any) -> bool:  # an Export; a Table model or a row
    """Whether ``export`` is the function the registered ``table`` reads: the one bound to its
    schema and name (REQ-2486, ``@relation``), else the unbound one of its name."""
    if export.relation is not None:
        return export.relation == (_get(table, "schema_name"), _get(table, "table_name"))
    return export.name == export_of(table)


def table_export(manifest: Any, table: Any, kinds: tuple[str, ...] = ("table",)) -> Any:
    """The export of ``manifest`` of one of ``kinds`` that the registered ``table`` reads
    (:func:`reads_table`); None where none does. Two that read it are refused by name."""
    found = [e for e in manifest.exports if e.kind in kinds and reads_table(e, table)]
    if len(found) > 1:
        raise CodeTableRefused(
            _get(table, "table_name"),
            f"its source's code has two functions reading it: {sorted(e.name for e in found)}",
        )
    return found[0] if found else None


def _no_function(table: Any) -> CodeTableRefused:
    return CodeTableRefused(
        _get(table, "table_name"),
        f"its source's code has no @table function {export_of(table)!r} of schema "
        f"{_get(table, 'schema_name')!r}",
    )


def supplied_by(manifest: Any, table: Any) -> "SuppliedTags":  # a Manifest; a Table model
    """REQ-1375 (amended 2026-12-08, SOURCE-SUPPLIED TAGS): the tags ``table``'s ``@table``
    function names in its metadata (``@table tags=a,b,c``), as its source supplies them: the
    table's own; a code table's columns are given none. A table no ``@table`` function of the
    code reads is refused by name."""
    from provisa.core.registration_tags import SuppliedTags

    export = table_export(manifest, table)
    if export is None:
        raise _no_function(table)
    return SuppliedTags(table=export.tags)


def supplied_tags(table: Any, manifest: Any) -> "SuppliedTags | None":  # a Table; a Manifest
    """The code source's ``supplied_tags`` hook (SourceDescriptor), REQ-1375 (amended 2026-12-09):
    the table's tags from its function's ``@table`` metadata in ``manifest``, the code as the
    registration read it. None: the registration read no code (the seed and a rebuild never
    prepare code); the source's next prepare applies them (:func:`apply_at_first_read`)."""
    if manifest is None:
        _settled.difference_update({k for k in _settled if k[1] == _get(table, "source_id")})
        return None
    return supplied_by(manifest, table)


#: (org, source) whose tables' supplied tags this process has applied, or found applied, since
#: the source was last prepared or a table of it registered without its code read.
_settled: set[tuple[str, str]] = set()


def forget_settled(source_id: str) -> None:
    """The source was edited or deleted: its next prepare looks for tables waiting for tags."""
    _settled.difference_update({k for k in _settled if k[1] == source_id})


async def apply_at_first_read(model_db: Any, org_id: str, source_id: str, manifest: Any) -> None:
    """REQ-1375 (amended 2026-12-09): the first time a code source is prepared (an attach or a
    read), each table of it registered without its code read (by the seed or a rebuild) is given
    the tags its function's ``@table`` metadata names, of origin source, and marked
    (``registered_tables.source_tags_applied``) so they are never applied again: a person's
    removal of one sticks. Each table is claimed by its mark in the transaction that tags it."""
    from sqlalchemy import select

    from provisa.core import model_change
    from provisa.core.registration_tags import apply_supplied, recorded
    from provisa.core.repositories import table as table_repo
    from provisa.core.schema_org import registered_tables

    if (org_id, source_id) in _settled:
        return
    # REQ-1524: a prepare is reached by work that opens no model change (a read over a protocol, a
    # background pin), so the tags open theirs; under a request's they are part of it.
    async with (
        model_change.scope(f"the tags the code of source {source_id} names"),
        model_db.acquire() as conn,
    ):
        waiting = (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.table_name,
                    registered_tables.c.source_tags,
                ).where(
                    registered_tables.c.source_id == source_id,
                    registered_tables.c.source_tags_applied.is_(False),
                )
            )
        ).fetchall()
        for row in waiting:
            async with conn.transaction():
                table = {"source_id": source_id, "table_name": row.table_name}
                supplied = supplied_by(manifest, table)
                # REQ-2282: what its configuration said was removed, recorded until now.
                removed = recorded(row.source_tags)
                if await table_repo.claim_source_tags(
                    conn, row.id, supplied.recorded_with(removed)
                ):
                    await apply_supplied(conn, row.id, source_id, supplied.without(removed), ())
    _settled.add((org_id, source_id))


def check_table(table: Any, manifest: Any = None) -> None:  # a Table model or a row; a Manifest
    """A code table as registered: it has no query (it is the function it is named for); its parameters are ``query_arg`` only and
    every column is typed. With the source's ``manifest``, the function is one of its ``@table``
    functions and the parameters are exactly the function's: each by its name, required by the
    source exactly when the function requires it."""
    from provisa.core.parameters import parameter_name

    name = _get(table, "table_name")
    if _get(table, "query_template"):
        raise CodeTableRefused(name, "a code table is its function; it has no query")
    columns = list(_get(table, "columns") or [])
    kinds = {_get(c, "native_filter_type") for c in columns} - {None}
    if kinds - {QUERY_ARG}:
        raise CodeTableRefused(
            name, f"a code table's parameters are query_arg, not {sorted(kinds - {QUERY_ARG})}"
        )
    untyped = [
        _get(c, "name") or _get(c, "column_name") for c in columns if not _get(c, "data_type")
    ]
    if untyped:
        raise CodeTableRefused(name, f"the columns {untyped} have no data type")
    if manifest is None:
        return
    export = table_export(manifest, table)
    if export is None:
        raise _no_function(table)
    function = export.name
    declared = {parameter_name(c): c for c in columns if _get(c, "native_filter_type") == QUERY_ARG}
    # REQ-2100: the function's parameters are its inputs' fields.
    wanted = {p.name: p for p in export.parameters}
    if set(declared) != set(wanted):
        raise CodeTableRefused(
            name,
            f"its parameters {sorted(declared)} are not {function}'s parameters {sorted(wanted)}",
        )
    for pname, column in declared.items():
        if bool(_get(column, "native_filter_required")) != wanted[pname].required:
            raise CodeTableRefused(
                name,
                f"parameter {pname} is required by the function exactly when it has no default",
            )
    # REQ-2100: the commands its writes are routed to, bound by their input types; two that fit
    # one operation with no tag between them are refused here, at registration.
    from provisa.codesource.mutations import MutationRefused, bindings

    key = [_get(c, "column_name") or _get(c, "name") for c in columns if _get(c, "is_primary_key")]
    try:
        bindings(manifest, function, key)
    except MutationRefused as refused:
        raise CodeTableRefused(name, str(refused).split(": ", 1)[1]) from None


def _arguments(table: dict, given: dict | None) -> dict[str, tuple[Any, str]]:
    """Each declared parameter with its converted value (None where the read gives none) and its
    type, by parameter name."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.parameter_values import convert
    from provisa.core.parameters import parameter_name

    by_canon = {apply_sql_name(k.lstrip("_")): v for k, v in (given or {}).items()}
    out: dict[str, tuple[Any, str]] = {}
    for col in table["columns"]:
        if col["native_filter_type"] != QUERY_ARG:
            continue
        name = parameter_name(col)
        value = by_canon.get(apply_sql_name(name.lstrip("_")))
        out[name] = (
            convert(value, col["data_type"], table=table["table_name"], parameter=name),
            col["data_type"],
        )
    return out


def cache_arguments(table: dict, given: dict | None) -> dict[str, str]:
    """The arguments a read gives, by name, as text: what its landed rows are kept under."""
    return {k: str(v) for k, (v, _) in _arguments(table, given).items() if v is not None}


def call_arguments(table: dict, export: Any, given: dict | None) -> tuple[list, list[str]]:
    """The function's arguments in its declared order, and their names: a value the read gives
    or the table fixes (REQ-2061), else absent. ``export`` is the manifest's entry for the
    function."""
    from provisa.codesource.worker import ABSENT
    from provisa.compiler.naming import apply_sql_name

    values = {name: value for name, (value, _) in _arguments(table, given).items()}
    # REQ-2061: the table's fixed arguments are given on every call; a fixed argument is never a
    # parameter of the table (Table._validate_arguments), so no read gives it. The store holds
    # None for a table that fixes none (repositories.table: ``dict(table.arguments) or None``).
    fixed = {apply_sql_name(k): v for k, v in (table["arguments"] or {}).items()}
    unknown = sorted(set(fixed) - {apply_sql_name(p.name) for p in export.parameters})
    if unknown:
        raise CodeTableRefused(
            table["table_name"],
            f"it fixes argument(s) {', '.join(unknown)} its function {export.name!r} does not "
            f"take (it takes {', '.join(p.name for p in export.parameters) or 'none'})",
        )
    for p in export.parameters:
        if apply_sql_name(p.name) in fixed:
            values[p.name] = fixed[apply_sql_name(p.name)]
    args = [ABSENT if values.get(p.name) is None else values[p.name] for p in export.parameters]
    return args, [p.name for p in export.parameters]


def landed_context(manifest: Any, export: Any) -> dict:
    """REQ-2100: the read context of a landed read -- the engine reads the table where it lands --
    empty but for its columns, every one: such a read asks for the whole table under its inputs."""
    columns = list(row_schema(manifest, export).names)
    return {"filters": [], "order_by": [], "limit": None, "columns": columns, "keys": None}


async def read(state: Any, table: dict, given: dict | None) -> CodeRead:  # the app state
    """Call ``table``'s function with the arguments ``given`` and return its checked rows."""
    return await read_each(state, table, [given])


async def read_each(
    state: Any, table: dict, argument_sets: Sequence[dict | None], *, joined: bool = False
) -> CodeRead:
    """Call ``table``'s function once for each of ``argument_sets`` and return their checked rows
    together, held as Arrow (REQ-2099: a join over a relationship that feeds the table's parameters calls it
    once per distinct set of the parent's values) -- every set in one request to the worker,
    which calls the function per set in its own process. A ``joined`` read of a function that
    takes a ``loader`` (REQ-2100) calls it with the sets as keys, in batches (codesource.loader);
    a read of it with its own arguments calls it without one."""
    from provisa.api.org_runtime import sources_of
    from provisa.codesource.source import context_for, prepare
    from provisa.federation.registry_view import registered_source
    from provisa.mongodb.pipeline_table import landed_columns

    name = table["table_name"]
    source = await registered_source(state, table["source_id"], sources_of(state))
    if source is None:
        raise ValueError(f"Table {name!r}: its source {table['source_id']!r} is not registered")
    prepared = await prepare(source.id, source.type.value, source.mapping, await context_for(state))
    export = table_export(prepared.manifest, table)
    if export is None:
        raise _no_function(table)
    calls = [call_arguments(table, export, given) for given in argument_sets]
    outputs = _outputs(c for c in table["columns"] if c["native_filter_type"] is None)
    columns = landed_columns(state, table["columns"])
    worker = prepared.worker()

    def _run() -> CodeRead:
        if joined and export.loader:
            sent, own = _loaded(name, table, export, worker, argument_sets, prepared)
            return CodeRead(name, sent, outputs, columns, own)
        schema = row_schema(prepared.manifest, export)
        context = landed_context(prepared.manifest, export)
        sent = table_of(
            worker.batches_each(
                export.name,
                calls,
                schema=schema_text(schema),
                takes=export.takes,
                context=context,
            ),
            schema,
        )
        return CodeRead(name, sent, outputs, columns)

    return await asyncio.to_thread(_run)


def _outputs(columns: Iterable[Any]) -> list[OutputColumn]:
    """The registered value ``columns`` as a read's outputs."""
    from provisa.mongodb.pipeline_rows import OutputColumn

    return [
        OutputColumn(
            _get(c, "column_name") or _get(c, "name"), _get(c, "data_type"), _get(c, "path")
        )
        for c in columns
    ]


def _loaded(
    name: str,
    table: dict,
    export: Any,
    worker: Any,
    argument_sets: Sequence[dict | None],
    prepared: Any,
) -> tuple[pa.Table, dict[str, list[Any]]]:
    """REQ-2100: a join's argument sets through the function's ``loader``: their keys hashed and
    de-duplicated, sent in batches, and each set given the rows of its own key
    (:func:`loader.assign`)."""
    import pyarrow as pa

    from provisa.codesource import loader
    from provisa.codesource.worker import ABSENT

    keys = [
        loader.sparse_key({k: v for k, (v, _type) in _arguments(table, given).items()})
        for given in argument_sets
    ]
    hashes = [loader.key_hash(key) for key in keys]
    unique = dict(zip(hashes, keys, strict=True))
    names = [p.name for p in export.parameters]
    batches = loader.chunks(unique, export.loader_batch)
    # Its inputs left out, each batch's keys in its own read context.
    calls = [([ABSENT for _ in names], names) for _ in batches]
    landed = landed_context(prepared.manifest, export)
    contexts = [{**landed, "keys": batch} for batch in batches]
    schema = row_schema(prepared.manifest, export).append(pa.field(loader.KEY, pa.utf8()))
    answered = table_of(
        worker.batches_each(
            export.name,
            calls,
            schema=schema_text(schema),
            keyed=True,
            takes=export.takes,
            contexts=contexts,
        ),
        schema,
    )
    return loader.assign(name, keys, hashes, answered, set(unique))


async def read_whole(
    source: Any, table: Any, columns: list[tuple[str, str]] | None = None
) -> CodeRead:  # a registered Source; a registered table (its model or the registry's view of it)
    """A code table with no parameters read whole, as a replica reads it: its function called
    with no arguments, its rows landing as ``columns`` (None: as they are registered). A table with
    parameters is a function of its arguments and has no whole table."""
    from provisa.api.app import state
    from provisa.codesource.source import context_for, prepare

    name = _get(table, "table_name")
    registered = list(_get(table, "columns") or [])
    if any(_get(c, "native_filter_type") for c in registered):
        raise CodeTableRefused(
            name, "it is read under the arguments of each statement: it has no whole table"
        )
    prepared = await prepare(source.id, source.type.value, source.mapping, await context_for(state))
    export = table_export(prepared.manifest, table)
    if export is None:
        raise _no_function(table)
    outputs = _outputs(registered)
    lands = [(o.name, o.data_type) for o in outputs] if columns is None else columns
    schema = row_schema(prepared.manifest, export)
    worker = prepared.worker()

    def _run() -> CodeRead:
        sent = table_of(
            worker.batches(
                export.name,
                "table",
                [],
                [],
                schema=schema_text(schema),
                takes=export.takes,
                context=landed_context(prepared.manifest, export),
            ),
            schema,
        )
        return CodeRead(name, sent, outputs, lands)

    return await asyncio.to_thread(_run)


def make_code_loader() -> Any:  # an AdapterLoader (events/source_loader.py)
    """The whole-table load of a code table with no parameters (a replica's read): as rows for a
    land that writes rows, and as Arrow for a replica build."""

    async def _load(source: Any, table: Any) -> list[dict]:
        return (await read_whole(source, table)).rows

    def replica_source(source: Any, table: Any, columns: list[tuple[str, str]]) -> Any:
        from provisa.federation.replica_source import ArrowDocumentSource

        async def answer() -> pa.RecordBatch:
            read = await read_whole(source, table, columns)
            return await asyncio.to_thread(read.arrow)

        return ArrowDocumentSource(answer)

    _load.replica_source = replica_source  # pyright: ignore[reportFunctionMemberAccess]
    return _load
