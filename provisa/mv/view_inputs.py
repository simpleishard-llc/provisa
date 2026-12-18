# Copyright (c) 2026 Kenneth Stott
# Canary: 2f28d0ec-f014-474d-9027-3d87a39f4d71
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a materialized view reads, resolved to the registered model — never matched by text.

A view's SQL names its inputs in whatever spelling it was written or lowered in: a semantic
``domain.table`` or bare name as an author writes it, or the catalog-physical
``catalog.schema.table`` the schema build lowers it to. Each reference is resolved here, against
the whole model (every registered table and every materialized view — not the tables one role's
context exposes), to exactly one of:

* a registered table, by its id;
* a materialized view, by its id.

A reference that names nothing, or that two different tables or views answer to, is not resolved:
a view that reads it is refused when it is declared (save, config load —
``readable_inputs.require_readable_inputs``), naming the view and the reference, so it never gets
as far as being wired. A view that meets one later -- left reading a table since deleted -- is
refused alone by the event graph's wiring, named with the reference, and the others are wired.

The one resolution for every consumer: the view-input check at declaration, and the event graph's
edges (``provisa.events.nodes``).
"""

# Requirements: REQ-939, REQ-1674, REQ-1912, REQ-1918

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import physical_tables
from provisa.compiler.view_expand import parsed_view
from provisa.mv.models import TableIdentity


Ref = tuple[str, ...] | TableIdentity  # a name as SQL spells it, or a bound table


@dataclass(frozen=True)
class Resolved:
    """One input of a view: a registered table (``table_id``) or a materialized view (``view``,
    its id). Exactly one is set."""

    ref: str
    table_id: int | None = None
    view: str | None = None


class InputUnresolved(ValueError):
    """A view's SQL names a table the model does not hold, or one several tables answer to."""

    def __init__(self, view: str, ref: str, candidates: list[str]) -> None:
        self.view = view
        self.ref = ref
        self.candidates = candidates
        if candidates:
            why = f"it names more than one table or view ({', '.join(candidates)})"
        else:
            why = "no registered table or materialized view has that name"
        super().__init__(f"materialized view {view!r} reads {ref!r}: {why}")


def table_refs(sql: str | exp.Expr) -> list[tuple[str, ...]]:
    """The table references the view definition ``sql`` makes, each as its name parts
    (``catalog``, ``schema``, ``table`` as written, omitting the parts it leaves out), in
    first-reference order. A CTE defined in the same statement is not a reference. The
    definition, its text or its tree, is read through :func:`parsed_view`: text is parsed once and
    kept by its text (REQ-913)."""
    tree = parsed_view(sql)
    out: list[tuple[str, ...]] = []
    for t in physical_tables(tree):
        # REQ-2226: a command's SQL uses FROM fn(...) AS alias — sqlglot parses the fn as
        # exp.Table(this=exp.Anonymous).  Skip those: they are calls, not table references.
        if not isinstance(t.this, exp.Identifier):
            continue
        parts = tuple(
            p.name
            for p in (t.args.get("catalog"), t.args.get("db"), t.this)
            if p is not None and p.name
        )
        if parts and parts not in out:
            out.append(parts)
    return out


def call_table_refs(sql: str | exp.Expr, commands: Mapping[str, dict]) -> list[tuple[str, ...]]:
    """The tables ``sql``'s calls of registered commands read: each table argument (REQ-2226) of
    each call, as its name parts, in first-reference order. A call reads them as its caller, and
    what it returns is computed from them, so a view over the call reads them as it reads the
    tables its FROM names. ``commands`` are the registered commands by the name a statement calls
    them by (``state.tracked_functions``). A table argument that is not a table name written in
    the statement is refused, naming the command."""
    from provisa.pgwire.minted import table_key

    tree = parsed_view(sql)
    called = called_commands(commands)
    out: list[tuple[str, ...]] = []
    for t in tree.find_all(exp.Table):
        call = t.this
        if not isinstance(call, exp.Anonymous):
            continue
        command = called.get(call.name.lower())
        if command is None:
            continue
        values = list(call.expressions)
        for i, argument in enumerate(command.get("arguments") or []):
            if argument.get("arg_kind") not in _TABLE_ARGUMENTS or i >= len(values):
                continue
            value = values[i]
            if not (isinstance(value, exp.Literal) and value.is_string):
                raise ValueError(
                    f"{call.name}: its table argument {argument['name']!r} is "
                    f"{value.sql(dialect='postgres')}, not a table name"
                )
            parts = table_key(value.this)
            if parts not in out:
                out.append(parts)
    return out


def model_definition(view: str, sql: str, ctx: Any, commands: Mapping[str, dict]) -> str:
    """The definition ``sql`` of the view ``view`` with every table it names -- in a FROM, and as
    the table argument of a call of one of ``commands`` -- named as the model ``ctx`` holds it:
    catalog, schema and table, under the name its columns are qualified by. Its columns are as
    written.

    The one form of a definition its readers are given (``view_read._definitions``): whatever
    resolves it finds the table the view is built from, not what the reader's session holds under
    that name, nor a CTE of the statement it is read into, and in whatever letter case its author
    wrote it. It is resolved when it is read, not when it is saved: the catalog a table is under
    is its org's and environment's, and the view is shown and compared as its author wrote it.

    A name the model has not is left as written: no registered table is named, and the statement
    is refused as one reading it. One that several tables have is :class:`InputUnresolved`."""
    from provisa.compiler.sql_rewrite import context_derived

    said = sql.lower()
    called = {
        name: tuple(
            i
            for i, argument in enumerate(command.get("arguments") or [])
            if argument.get("arg_kind") in _TABLE_ARGUMENTS
        )
        for name, command in sorted(called_commands(commands).items())
        if name in said
    }
    key = ("model_definition", view, sql, tuple(called.items()))
    return context_derived(ctx, key, lambda model: _named_by_model(view, sql, model, called))


def _named_by_model(view: str, sql: str, ctx: Any, called: Mapping[str, tuple[int, ...]]) -> str:
    """:func:`model_definition`, resolved; ``called``, the places of each command's table
    arguments."""
    from provisa.compiler.cte_utils import names_a_cte_in_scope
    from provisa.compiler.sql_rewrite import bind_schema_qualified_columns, tables_named

    def registered(table: exp.Table) -> exp.Table | None:
        found = tables_named(ctx, table)
        if len(found) > 1:
            raise InputUnresolved(view, table.sql(dialect="postgres"), [".".join(t) for t in found])
        if not found:
            return None
        catalog, schema, name = found[0]
        return exp.table_(name, db=schema, catalog=catalog, quoted=True)

    # REQ-913: the administrator's SQL, read once and kept by its text (parsed_view).
    tree = parsed_view(sql)
    # The alias given below hides the schema a column may be qualified by.
    bind_schema_qualified_columns(tree)
    for table in list(tree.find_all(exp.Table)):
        if isinstance(table.this, exp.Anonymous):
            values = table.this.expressions
            for i in called.get(table.this.name.lower(), ()):
                if i < len(values) and isinstance(values[i], exp.Literal) and values[i].is_string:
                    given = registered(exp.to_table(values[i].this, dialect="postgres"))
                    if given is not None:
                        values[i].set("this", given.sql(dialect="postgres"))
            continue
        if not isinstance(table.this, exp.Identifier) or names_a_cte_in_scope(table):
            continue
        named = registered(table)
        if named is None:
            continue
        if not table.alias:
            table.set("alias", exp.TableAlias(this=table.this.copy()))
        for part in ("this", "db", "catalog"):
            table.set(part, named.args[part])
    # Function names as written: a column transform is matched by its registered name.
    return tree.sql(dialect="postgres", normalize_functions=False)


def called_commands(commands: Mapping[str, dict]) -> dict[str, dict]:
    """``commands`` by the lower-cased name a statement calls each by. A function name is folded
    to lower case as PostgreSQL folds it, so a call matches whatever case a statement spells it in
    -- a view's SQL lowered to the engine's prints it upper-cased (``CLIPS_ON_THE_CLUSTER(...)``)."""
    return {name.lower(): command for name, command in commands.items()}


def calls_command(sql: str, commands: Iterable[str]) -> bool:
    """Whether the view definition ``sql`` reads a call of one of ``commands`` (their names, as a
    statement calls them, in any case) as a relation of its FROM (REQ-2249)."""
    names = {name.lower() for name in commands}
    if not names or not any(name in sql.lower() for name in names):
        return False
    return any(
        isinstance(t.this, exp.Anonymous) and t.this.name.lower() in names
        for t in parsed_view(sql).find_all(exp.Table)
    )


#: The argument kinds that name a table the call reads (models.FunctionArgument.arg_kind).
_TABLE_ARGUMENTS = frozenset({"table_ref", "result_set"})


def _keys(parts: Iterable[str]) -> str:
    return ".".join(p.lower() for p in parts)


def row_spellings(row: dict, catalog: str | None) -> list[tuple[str, ...]]:
    """Every spelling a reference may name the registered table ``row`` by, from the row alone:
    its name (as registered and as the model spells it), qualified by its domain, its schema, its
    source's engine ``catalog`` (when known) and the model's own spelling of that catalog, and its
    alias."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name, source_to_catalog

    out: list[tuple[str, ...]] = []
    original = row["table_name"]
    for name in {original, apply_sql_name(original)}:
        out.append((name,))
        if row.get("domain_id"):
            out.append((domain_to_sql_name(row["domain_id"]), name))
        out.append((row["schema_name"], name))
        if catalog is not None:
            out.append((catalog, row["schema_name"], name))
        # The model's own spelling of the source's catalog, the same in every org and
        # environment: a view written once names it so (the demo config's dim_pet reads
        # "pet_store_sqlite"."pet_store"."pets"), while the physical catalog above is
        # prefixed outside the default org's prod. The compiler binds a schema-qualified
        # name whatever catalog it carries (sql_rewrite); this resolves it the same.
        out.append((source_to_catalog(row["source_id"]), row["schema_name"], name))
    if row.get("alias"):
        out.append((apply_sql_name(row["alias"]),))
    return out


class ModelIndex:
    """Every spelling a reference may use, mapped to what it names. Built from the model the
    process holds after its schema build: the registered tables (``state.tables``), each table's
    semantic names in the compiled contexts of every role (the model's names are the same in all
    of them; a table only one role sees is still found), each source's engine catalog, and the
    materialized views in the registry."""

    def __init__(self, state: Any) -> None:
        from provisa.compiler.naming import domain_to_sql_name
        from provisa.compiler.sql_rewrite import semantic_table_name

        self._names: dict[str, set[tuple[str, Any]]] = {}
        self._rows: dict[int, dict] = {}
        self._ids: dict[TableIdentity, int] = {}
        catalogs = state.source_catalogs
        for row in state.tables:
            table_id = int(row["id"])
            self._rows[table_id] = row
            self._ids[TableIdentity(row["source_id"], row["schema_name"], row["table_name"])] = (
                table_id
            )
            for parts in row_spellings(row, catalogs.get(row["source_id"])):
                self._add(parts, ("table", table_id))
        # The model-wide context names every table, with no role's surface built to read it.
        model = state.view_context
        for meta in model.tables.values() if model is not None else []:
            target = ("table", meta.table_id)
            semantic = semantic_table_name(meta)
            self._add((semantic,), target)
            self._add((domain_to_sql_name(meta.domain_id), semantic), target)
            self._add((meta.catalog_name, meta.schema_name, meta.table_name), target)
        for mv in state.mv_registry.get_enabled():
            target = ("view", mv.id)
            self._add((mv.target_catalog, mv.target_schema, mv.target_table), target)
            self._add((mv.target_schema, mv.target_table), target)

    def _add(self, parts: tuple[str, ...], target: tuple[str, Any]) -> None:
        if all(parts):
            self._names.setdefault(_keys(parts), set()).add(target)

    def row(self, table_id: int) -> dict:
        """The registered table ``table_id`` — every resolved id is one of the model's."""
        return self._rows[table_id]

    def resolve(self, view: str, parts: Ref) -> Resolved:
        """What ``parts`` names — a name as SQL spells it, or a table bound by its identity — or
        :class:`InputUnresolved` naming ``view`` and the reference."""
        if isinstance(parts, TableIdentity):
            table_id = self._ids.get(parts)
            if table_id is None:
                raise InputUnresolved(view, parts.label, [])
            return Resolved(parts.label, table_id=table_id)
        ref = ".".join(parts)
        found = self._names.get(_keys(parts), set())
        if len(found) != 1:
            raise InputUnresolved(view, ref, sorted(f"{kind} {value}" for kind, value in found))
        kind, value = next(iter(found))
        return Resolved(ref, table_id=value) if kind == "table" else Resolved(ref, view=value)


def view_refs(mv: Any, commands: Mapping[str, dict]) -> list[Ref]:
    """The references a view makes: its SQL's, the tables its calls of ``commands`` are given
    (:func:`call_table_refs`), or — for a join-pattern view, which has no SQL of its own — the
    tables it joins, as they were bound when it was declared."""
    if mv.sql:
        # REQ-913: read from the view's tree, the physical plan schema rebuild lowered it to.
        refs: list[Ref] = list(table_refs(mv.tree))
        refs += [p for p in call_table_refs(mv.tree, commands) if p not in refs]
        return refs
    if len(mv.inputs) != len(mv.source_tables):
        raise RuntimeError(
            f"materialized view {mv.id!r} joins {mv.source_tables} but has "
            f"{len(mv.inputs)} bound input(s): a join-pattern view is bound when it is declared"
        )
    return list(mv.inputs)


def resolve_view_inputs(mv: Any, state: Any, index: ModelIndex | None = None) -> list[Resolved]:
    """Every input of ``mv`` resolved against the model (:func:`view_refs`). Raises
    :class:`InputUnresolved` for the first reference that names nothing or several things."""
    index = index if index is not None else ModelIndex(state)
    return [index.resolve(mv.id, ref) for ref in view_refs(mv, state.tracked_functions)]


def read_tables(mv: Any, state: Any) -> list[TableIdentity]:
    """The registered source tables ``mv`` reads directly, by identity — what its refresh asks
    for input-version signals (REQ-862). A join-pattern view's are its bound inputs; a view with
    SQL has its references resolved against the model. Another view, or a view held as a table,
    is not a source table and is left out."""
    from provisa.core.models import DERIVED_SOURCE_ID

    if not mv.sql:
        return [i for i in view_refs(mv, state.tracked_functions) if isinstance(i, TableIdentity)]
    index = ModelIndex(state)
    out: list[TableIdentity] = []
    for resolved in resolve_view_inputs(mv, state, index):
        if resolved.table_id is None:
            continue
        row = index.row(resolved.table_id)
        if row["source_id"] != DERIVED_SOURCE_ID:
            out.append(TableIdentity(row["source_id"], row["schema_name"], row["table_name"]))
    return out
