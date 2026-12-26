# Copyright (c) 2026 Kenneth Stott
# Canary: 0853c191-82dd-45b0-9317-468bbfdca129
# (run scripts/canary_stamp.py on this file after creating it)

"""Stage 2: SQL governance transformer (REQ-263, REQ-264).

Applies RLS, column visibility, masking, and LIMIT ceiling to raw SQL
using SQLGlot. Input: plain SQL string. Output: governed SQL string.
"""

# Requirements: REQ-002, REQ-005, REQ-038, REQ-040, REQ-262, REQ-263, REQ-264, REQ-265, REQ-266, REQ-267

from __future__ import annotations

from collections.abc import Collection, Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
import dataclasses
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import (
    RULE_NAME_AS_JUDGED,
    cte_in_scope,
    ctes_read,
    folded,
    folded_identifier,
    is_write_target,
    keep_reads,
    lead_with,
    names_a_cte_in_scope,
    one_with,
    physical_tables,
    reads_of,
    shown_to,
)
from provisa.compiler.governed_relation import (
    OWN_IDENTIFIER,
    RULE_NAME,
    SOURCE_NAME,
    StatementReads,
    keep_each_read,
    names_read_of,
)
from provisa.compiler.rls import (
    UNRESOLVED,
    AnyCaseNames,
    Rule,
    all_of,
    answering_names,
    every_row,
    model_only_names,
    name_tables_as_registered,
    names_held,
    own_names,
    qualified_filter,
    row_names,
    written_as_said,
)
from provisa.compiler.name_binding import (
    names_its_column,
    rename_item,
    shown_to_each,
)
from provisa.compiler.relation_columns import RECORD_FUNCTION_COLUMNS, UNKNOWN, Columns
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.sql_types import extracts_paths, stored_path
from provisa.compiler.sql_where import SERVED_WITH_EVERY_TABLE
from provisa.core import region_admin
from provisa.core.domain_policy import (
    KEY_MARK,
    STORED_NAMES,
    reserved_name_message,
    trusted_mark,
)
from provisa.security.masking import mask_expression
from provisa.transpiler.node_names import pg_call_name

if TYPE_CHECKING:
    from provisa.compiler.row_limit import RowLimit


# --------------------------------------------------------------------------- #
# GovernanceContext                                                            #
# --------------------------------------------------------------------------- #


@dataclass
class GovernanceContext:  # REQ-263, REQ-264, REQ-265
    """Governance parameters for a single request/role."""

    # table_id → row rule (already role-filtered), an expression (REQ-913): a rule given as text
    # is a rule entering, read once where it is stored (compiler.rls.RuleMap)
    rls_rules: dict[int, Rule] = field(default_factory=dict)
    # (table_id, col_name) → (MaskingRule, data_type)
    masking_rules: dict[tuple[int, str], tuple] = field(default_factory=dict)
    # table_id → visible column names (None = all visible)
    visible_columns: dict[int, frozenset[str] | None] = field(default_factory=dict)
    # REQ-2190: the table ids the role's meta rows are scoped to, as an array literal, which a
    # statement's settings tell its catalog views. None where no row filter applies.
    meta_scope: str | None = None
    # REQ-1959: tables outside the role's domains that it is served anyway, because they publish
    # a column to it, or are a Class one of whose tables it is served (REQ-2163). A direct read of
    # one is not a domain violation (V001); the columns it may read there are the ones served to it
    # (visible_columns).
    public_tables: frozenset[int] = frozenset()
    # "schema.table" or "table" → table_id
    table_map: dict[str, int] = field(default_factory=dict)
    # REQ-1366: the names of table_map a table's domain gives it, qualified and bare, as
    # table_map holds them. Such a name is the domain's table, never another table whose physical
    # schema.table it also is, or ends with, in whatever case: as a statement reads it.
    domain_names: frozenset[str] = frozenset()
    # table_id → the schema and the name a statement names it in full by (its domain's, and its
    # semantic name): what governance writes for a table it names itself where a CTE of the
    # statement could take its bare name (_name_in_full, REQ-039).
    full_names: dict[int, tuple[str, str]] = field(default_factory=dict)
    # table_id → [(col_name, data_type)]
    all_columns: dict[int, list[tuple[str, str]]] = field(default_factory=dict)
    # table_id → its parameter columns (``_nf_<name>``), [(col_name, data_type)]: an argument of
    # the read and no column of its rows, so in a governed relation only where a statement names
    # it (REQ-039, REQ-2099, REQ-2100).
    parameter_columns: dict[int, list[tuple[str, str]]] = field(default_factory=dict)
    # Role-level row ceiling (REQ-005) — applies to the whole query regardless of tables.
    limit_ceiling: int | None = None
    # Per-table row ceiling (REQ-005) — applied only when that table is referenced.
    table_ceilings: dict[int, int] = field(default_factory=dict)
    # REQ-1949: the ceiling that bounds the statement last governed with this context, when a
    # ceiling and not the statement's own LIMIT is what bounds it (compiler/row_limit.RowLimit).
    row_limit: Any = None
    # REQ-005: the ceiling that bounds each list the statement last governed with this context
    # nests (compiler/list_cap), when it nests any; None otherwise.
    list_limit: Any = None
    sample_size: int | None = None
    # The role this context was built for, and what it may write (compiler/write_admission.py):
    # whether it holds the ``write`` right (REQ-868), and per table its write grant for each
    # operation (REQ-2074). A role with no grant for an operation may not perform it.
    role_id: str = ""
    can_write: bool = False
    write_grants: dict[int, dict[str, dict]] = field(default_factory=dict)
    # REQ-2188: the role's U and D rules: "update" or "delete" -> table_id -> predicate. ANDed into
    # the write beside its grant; they admit nothing the grant does not.
    write_rules: dict[str, dict[int, Rule]] = field(default_factory=dict)
    # The data writes each table's source can take (executor/write_capability.py), from the
    # table's record. A table with no entry offers none.
    write_ops: dict[int, frozenset[str]] = field(default_factory=dict)
    # REQ-2272: per table whose format decides its writes, the kind of table a refusal names.
    write_limits: dict[int, str] = field(default_factory=dict)
    # Whether a write to each table can return the rows it wrote, from the same record: a
    # RETURNING clause on a table that cannot is refused at admission.
    write_returns_rows: dict[int, bool] = field(default_factory=dict)
    # The statement forms a write to each table does not carry, from the same record.
    write_refused_forms: dict[int, frozenset[str]] = field(default_factory=dict)
    # Which of ORDER BY ("order") and LIMIT ("limit") an UPDATE or DELETE of each table may hold:
    # its source type's (write_row_bounds). A table with no entry takes neither.
    write_row_bounds: dict[int, frozenset[str]] = field(default_factory=dict)
    # table_id -> the SQLGlot dialect of its source, which runs a write of it: what a name in the
    # write reads is that dialect's to say (_WriteReads). A table with no entry is judged by the
    # strictest of them.
    dialects: dict[int, str] = field(default_factory=dict)
    # The tables read from what they were materialized as, whose columns there have the SQL
    # convention's names (sql_rewrite.materialized_tables): of any other the source holds each
    # column by its stored name (_source_column).
    materialized: frozenset[int] = frozenset()
    # REQ-1494: per table, the columns this role reads as fakes (by physical name),
    # each read through the table's faked projection; and the fingerprint naming the platform key
    # the engine computes them under.
    fake_columns: dict[int, dict[str, Any]] = field(default_factory=dict)
    fake_fingerprint: str | None = None
    # REQ-1942: per table with kept mutations (a Reversible environment), its change log's
    # address and primary key; the table is read with the log applied.
    kept: dict[int, tuple[tuple[str, ...], list[str]]] = field(default_factory=dict)
    # REQ-421/423: per table, its embedding columns (by the name a statement uses) and each one's
    # model; and the registered models' dimensions, which the pipeline sets for the statement.
    embedding_columns: dict[int, dict[str, str]] = field(default_factory=dict)
    embedding_dims: dict[str, int] = field(default_factory=dict)
    # REQ-039: whether the statement is SQL the role wrote, which reads a column it is served by the
    # name it is stored under, though one it is not served is published by that name
    # (:attr:`_Names.own_reads`). A statement a surface built names every column as published.
    role_wrote: bool = False
    # Per table, each published column name (lowercased) that is not its physical name, to that
    # physical name (sql_rewrite.published_columns): a statement is governed before its published
    # names are lowered, and the grants and masks above are by physical name.
    published: dict[int, dict[str, str]] = field(default_factory=dict)
    # (table id, physical name) -> the name the column is published under (physical_to_sql).
    published_name: dict[tuple[int, str], str] = field(default_factory=dict)
    # (table id, physical name) -> the alias a column the role's compilation does not hold is
    # published under: the name is that column's for every role (REQ-040).
    withheld_name: dict[tuple[int, str], str] = field(default_factory=dict)
    # Per table, the alias of each column that has one, and the columns no relation of it holds: with
    # ``all_columns``, what its columns are published as to a role served every one of them, whoever
    # reads (:func:`stored_view_column`).
    aliases: dict[int, dict[str, str]] = field(default_factory=dict)
    columns_outside: dict[int, list[str]] = field(default_factory=dict)
    # table id -> the names its columns are exposed under, made once (:func:`_names`).
    names_memo: NamesMemo = field(default_factory=lambda: NamesMemo(), compare=False, repr=False)
    # The joins the registered relationships approve, (table, table, column, column) by physical
    # name (sql_validator.approved_joins): a join key the role cannot select is still read by the
    # engine in such a join, never returned (REQ-603).
    join_keys: set[tuple[int, int, str, str]] = field(default_factory=set)
    # REQ-1620: a meta-role's members, per table (compiler.rls.MemberReads). A table with a column
    # its members read differently is read through its member projection (_project_members).
    member_reads: dict[int, Any] = field(default_factory=dict)
    # REQ-2219: the person's mask over this role's schema, when it narrows anything
    # (compiler/entitlement_rule.py); None when nothing is narrowed.
    entitlement_mask: Any = None
    # REQ-2465: per relation whose rows may name an agent (the tags relations), the domains the role
    # defines agents in, whose agents it reads though the person's mask leaves them out.
    agent_rows: dict[int, frozenset[str]] = field(default_factory=dict)
    # Per table, its registered primary key's columns (CompilationContext.pk_columns): the key a
    # write that reads beyond its target matches its rows by (REQ-039).
    pk_columns: dict[int, list[str]] = field(default_factory=dict)
    # REQ-151, REQ-152: per table on a SQL database, each column registered at a path in a JSON
    # column (by physical name) -> that JSON column and the keys into it (sql_types.stored_path).
    # The governed relation reads such a table as its source stores it (_read_stored).
    stored_paths: dict[int, dict[str, tuple[str, list[str]]]] = field(default_factory=dict)
    # REQ-2378: per table, its computed columns in their order, each with its expression over the
    # table's physical columns (compiler.computed_expand.expanded). The governed relation projects
    # each one the role is served every input of, computed from the inputs as the role reads them.
    computed_columns: dict[int, list[tuple[str, exp.Expr]]] = field(default_factory=dict)  # pyright: ignore[reportPrivateImportUsage]
    # REQ-039, REQ-1942: the write the statement last governed with this context, admitted (its
    # grant's rows and the role's U or D rule in its WHERE) as the role wrote it, before what it
    # reads was moved over the governed relation; None for a read. A Reversible environment keeps
    # a write by reading its rows as a governed read of its own (pgwire/kept_mutations), which
    # this form gives it, as its tree (REQ-913: read on its tree, never its text parsed again).
    admitted_write: exp.Expr | None = None  # pyright: ignore[reportPrivateImportUsage]

    def __setattr__(self, name: str, value: Any) -> None:
        from provisa.compiler.rls import GrantMap, RuleMap, rule_maps

        # A rule or grant entering as a plain dict is read (REQ-913); a read-only view of one
        # already read (pgwire.governed_plan's shared context) is kept as it is.
        if isinstance(value, dict):
            if name == "rls_rules" and not isinstance(value, RuleMap):
                value = RuleMap(value)
            elif name == "write_rules":
                value = rule_maps(value)
            elif name == "write_grants" and not isinstance(value, GrantMap):
                value = GrantMap(value)
        super().__setattr__(name, value)


class NamesMemo:
    """The :class:`_Names` made of a governance context's tables, shared by its copies."""

    def __init__(self) -> None:
        self.made: dict[int, _Names] = {}
        self.whole: dict[int, _WholeNames] = {}


def registered_name(gov_ctx: GovernanceContext, table_id: int, name: str) -> str:  # REQ-040
    """The registered (physical) name of the column of ``table_id`` a statement reads as
    ``name``: its published name resolved as lowering resolves it; a physical name as it is."""
    return gov_ctx.published.get(table_id, {}).get(name.lower(), name)


@dataclass(frozen=True)
class _Names:  # REQ-039, REQ-040
    """The names of one table's columns, as every relation governance puts in its place exposes
    them: no two alike in any letter case, a column the role is served keeping the name it asks
    for before one it is not."""

    #: The lists they were made from, by identity: another in their place makes them anew.
    made_from: tuple[Any, ...]
    #: Each column's physical name -> the name it is exposed under.
    exposed: dict[str, str]
    #: Each exposed name (lowercased) that is not its column's physical name -> that name.
    reads: dict[str, str]
    #: Those of ``reads`` SQL the role wrote reads so: a name one of the columns it is served is
    #: stored under is never the one of a column it is not served. (An administrator's view body,
    #: and a statement a surface built, name the same column whoever reads.)
    own_reads: dict[str, str]


def _names(gov_ctx: GovernanceContext, tid: int) -> _Names:
    from provisa.compiler.naming import apply_sql_name, unique_names

    columns = gov_ctx.all_columns.get(tid, [])
    computed = gov_ctx.computed_columns.get(tid, [])
    made_from = (
        columns,
        computed,
        gov_ctx.visible_columns.get(tid),
        gov_ctx.published_name,
        gov_ctx.withheld_name,
    )
    held = gov_ctx.names_memo.made.get(tid)
    if held is not None and all(a is b for a, b in zip(held.made_from, made_from, strict=True)):
        return held

    def wanted(physical: str) -> str:
        key = (tid, physical)
        if key in gov_ctx.published_name:
            return gov_ctx.published_name[key]
        return gov_ctx.withheld_name.get(key, apply_sql_name(physical))

    served: dict[str, str] = {}
    hidden: dict[str, str] = {}
    for physical, _dtype in columns:
        (served if _served(gov_ctx, tid, physical) else hidden)[physical] = wanted(physical)
    for name, expression in computed:
        shown = all(c.name not in hidden for c in expression.find_all(exp.Column))
        (served if shown else hidden)[name] = name
    exposed = unique_names(served)
    parameters = [name for name, _dtype in gov_ctx.parameter_columns.get(tid, [])]
    exposed |= unique_names(hidden, [*exposed.values(), *parameters])
    reads = {name.lower(): physical for physical, name in exposed.items() if name != physical}
    stored = {physical.lower() for physical in served}
    made = _Names(
        made_from,
        exposed,
        reads,
        {name: c for name, c in reads.items() if c in served or name not in stored},
    )
    gov_ctx.names_memo.made[tid] = made
    return made


class _Places:  # REQ-039, REQ-040
    """Where each form of name a reference finds a column by finds one, among ``columns``, each the
    name it is exposed under and its physical name."""

    def __init__(self, columns: Sequence[tuple[str, str]]) -> None:
        from provisa.compiler.naming import apply_sql_name

        self._outs: dict[str, int] = {}
        self._outs_folded: dict[str, int] = {}
        self._physicals: dict[str, int] = {}
        self._sql_names: dict[str, int] = {}
        self._sql_folded: dict[str, int] = {}
        for i, (out, physical) in enumerate(columns):
            sql_name = apply_sql_name(physical)
            self._outs.setdefault(out, i)
            self._outs_folded.setdefault(out.lower(), i)
            self._physicals.setdefault(physical, i)
            self._sql_names.setdefault(sql_name, i)
            self._sql_folded.setdefault(sql_name.lower(), i)

    def exposed(self, name: str, quoted: bool) -> int | None:
        """The column exposed under ``name``, as PostgreSQL folds an unquoted one."""
        return self._outs.get(name) if quoted else self._outs_folded.get(name.lower())

    def stored(self, name: str, quoted: bool, physical: str, published: bool) -> int | None:
        """The column ``name``, which none is exposed under, reads: the one stored as ``physical``,
        which ``name`` resolves to, else, where ``name`` is not ``published`` as one, the one whose
        name by the SQL convention it is. A stored name is that column's, whatever another's is by
        the convention."""
        found = self._physicals.get(physical)
        if found is None and not published:
            found = self._sql_names.get(physical)
        if found is None and not published:
            found = self._sql_folded.get(name if quoted else name.lower())
        return found


@dataclass(frozen=True)
class _WholeNames:  # REQ-039, REQ-2131
    """The names of one table's columns to a role served every one of them, as the build of a view
    reads them."""

    #: The lists they were made from, by identity: another in their place makes them anew.
    made_from: tuple[Any, ...]
    #: Each column's exposed name and its physical name.
    columns: list[tuple[str, str]]
    #: Each exposed name (lowercased) that is not its column's physical name -> that name.
    reads: dict[str, str]
    places: _Places


def _whole_names(gov_ctx: GovernanceContext, tid: int) -> _WholeNames:
    from provisa.compiler.naming import apply_sql_name, unique_names

    columns = gov_ctx.all_columns.get(tid, [])
    computed = gov_ctx.computed_columns.get(tid, [])
    aliases = gov_ctx.aliases.get(tid, {})
    outside = gov_ctx.columns_outside.get(tid, [])
    made_from = (columns, computed, aliases, outside)
    held = gov_ctx.names_memo.whole.get(tid)
    if held is not None and all(a is b for a, b in zip(held.made_from, made_from, strict=True)):
        return held
    names = [name for name, _expression in computed]
    exposed = unique_names(
        {
            physical: aliases[physical] if physical in aliases else apply_sql_name(physical)
            for physical in (*(name for name, _dtype in columns), *outside)
        },
        names,
    )
    pairs = [(exposed[physical], physical) for physical, _dtype in columns]
    pairs += [(name, name) for name in names]
    made = _WholeNames(
        made_from,
        pairs,
        {out.lower(): physical for out, physical in pairs if out != physical},
        _Places(pairs),
    )
    gov_ctx.names_memo.whole[tid] = made
    return made


def stored_view_column(  # REQ-039, REQ-2131
    gov_ctx: GovernanceContext, tid: int, column: exp.Expr
) -> str:
    """The physical name of the column of table ``tid`` that ``column``, a reference in the
    definition of a view read from its stored rows, named when they were built: found as a view
    body's reference is (:meth:`_Relation.exposed`), among the names the columns have to a role
    served every one of them, since one build is every reader's. A name the table registers no
    column by is given as written."""
    named = column.this if isinstance(column, exp.Column) else column
    quoted = isinstance(named, exp.Identifier) and bool(named.quoted)
    whole, name = _whole_names(gov_ctx, tid), named.name
    found = whole.places.exposed(name, quoted)
    if found is None:
        published = name.lower() in whole.reads
        physical = whole.reads[name.lower()] if published else name
        found = whole.places.stored(name, quoted, physical, published)
    return name if found is None else whole.columns[found][1]


def rule_column(gov_ctx: GovernanceContext, tid: int, name: str) -> str:  # REQ-2131
    """The physical name of the column a row rule of table ``tid`` calls ``name``."""
    held = [physical for physical, _dtype in gov_ctx.all_columns.get(tid, [])]
    names = row_names(held, gov_ctx.published.get(tid, {}))
    return names.get(name, names.get(name.lower(), name))


def stored_view_names(gov_ctx: GovernanceContext, tid: int) -> dict[str, str]:  # REQ-2131
    """Each name a star over table ``tid`` in the definition of a stored view gave a column when it
    was built, to that column's physical name."""
    return dict(_whole_names(gov_ctx, tid).columns)


def _published_as(gov_ctx: GovernanceContext, tid: int, physical: str) -> str:  # REQ-040
    """The name the column ``physical`` of table ``tid`` is exposed under; a parameter column, which
    is published under none, by its own."""
    return _names(gov_ctx, tid).exposed.get(physical, physical)


def exposed_names(gov_ctx: GovernanceContext, tid: int) -> Mapping[str, str]:  # REQ-040
    """Each column of table ``tid``, by its physical name, to the name a read of it is exposed
    under: a computed column's, and one the role is not served, among them."""
    return _names(gov_ctx, tid).exposed


def names_read(gov_ctx: GovernanceContext, tid: int) -> set[str]:  # REQ-040
    """Every name a read of table ``tid`` may name one of its columns by."""
    stored = {column for column, _dtype in gov_ctx.all_columns.get(tid, [])}
    return stored | set(exposed_names(gov_ctx, tid).values())


def _statement_reads(gov_ctx: GovernanceContext, tid: int) -> Mapping[str, str]:
    """The names of table ``tid`` the statement governed reads by, those of a view's body aside:
    ``_Names.own_reads`` for SQL the role wrote, else ``_Names.reads``."""
    names = _names(gov_ctx, tid)
    return names.own_reads if gov_ctx.role_wrote else names.reads


def read_name(gov_ctx: GovernanceContext, tid: int, name: str) -> str:  # REQ-039, REQ-040
    """The physical name of the column of ``tid`` a read written ``name`` answers: the one its
    governed relation exposes under that name, else the one stored under it. What a write's
    target names is :func:`registered_name`'s, which lowering resolves."""
    found = _statement_reads(gov_ctx, tid).get(name.lower())
    return registered_name(gov_ctx, tid, name) if found is None else found


def key_name(gov_ctx: GovernanceContext, tid: int, name: str) -> str:  # REQ-039, REQ-603
    """The physical name of the column of ``tid`` a join written ``name`` is judged by: the one
    published under that name, served to the role or not (a relationship's key need not be, and a
    surface that joins by it names it so), else :func:`read_name`'s."""
    found = _names(gov_ctx, tid).reads.get(name.lower())
    return read_name(gov_ctx, tid, name) if found is None else found


# --------------------------------------------------------------------------- #
# Builder                                                                     #
# --------------------------------------------------------------------------- #


def resolve_row_cap(
    role: dict | None, explicit: int | None = None
) -> int | None:  # REQ-005, REQ-263
    """Resolve the row cap (REQ-005) — the single cap path for every transport.

    An explicit role/table ``max_rows`` always wins. A role holding the FULL_RESULTS
    capability gets **no default row limit at all** (``None``); every other role —
    including an unknown/None role — receives the configured ``default_row_limit``
    (env ``PROVISA_DEFAULT_ROW_LIMIT``, default 10000).
    """
    if explicit is not None:
        return int(explicit)
    from provisa.security.rights import Capability, has_capability

    if role and has_capability(role, Capability.FULL_RESULTS):
        return None
    from provisa.compiler.sql_gen import _get_default_row_limit

    return _get_default_row_limit()


def hard_row_cap(role: dict) -> RowLimit | None:  # REQ-005, REQ-1159
    """The hard row cap a command's relation argument is read under (REQ-1159, amended
    2026-11-28), and whose it is (compiler/row_limit.RowLimit): the role's own ``max_rows``
    (``role``); else, for a role without FULL_RESULTS, the configured default row limit
    (``default``); None for a role holding FULL_RESULTS, whose read is whole. A read past it is
    refused by its caller, never cut."""
    from provisa.compiler.row_limit import DEFAULT, ROLE, RowLimit

    explicit = role.get("max_rows")
    if explicit is not None:
        return RowLimit(int(explicit), ROLE)
    cap = resolve_row_cap(role)
    return None if cap is None else RowLimit(cap, DEFAULT)


def _readable_term_predicate(column: str, domains: frozenset[str]) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """REQ-1593: ``column`` (a term's domains, as |a|b|) names a term the caller may read by
    glossary.readable_term: one with no domains, an enterprise ("*") one, or one in a domain of
    ``domains``."""
    test: exp.Expr = exp.Is(this=exp.column(column), expression=exp.Null())  # pyright: ignore[reportPrivateImportUsage]
    for d in ("*", *sorted(domains)):
        found = exp.StrPosition(this=exp.column(column), substr=exp.Literal.string(f"|{d}|"))
        test = exp.Or(this=test, expression=exp.GT(this=found, expression=exp.Literal.number(0)))
    return exp.paren(test)


def _holds(column: str, value: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``column`` (a set, as |a|b|) holds ``value``."""
    found = exp.StrPosition(this=exp.column(column), substr=exp.Literal.string(f"|{value}|"))
    return exp.GT(this=found, expression=exp.Literal.number(0))


def tag_row_predicate(role: dict, readable_in: frozenset[str] | None) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-2208
    """Which rows of a tags relation (security.rights.TAG_ROW_VIEWS) ``role`` reads, as the tag
    admin reads assignments (api.admin.schema_query._readable_assignments), from the relation's
    read columns (api._meta_views._tag_instances_sql).

    Within ``readable_in`` (None: domains gate nothing): every domain of ``read_all_domains`` (a
    table's, a relationship's two tables', a command's, a product's, the domains a row rule decides
    rows in; NULL when the object is not there); one of ``read_any_domains`` when it names any (a
    source's allowed domains); and ``read_term_domains`` as a glossary term is read (a term's, a
    library document's). A row rule's tag is read with access_config; a role's with
    user_management, or by the role itself; a metric's by a role it is granted to; an agent's (REQ-2465)
    by a role it is granted to or one that inherits from it, or with agent_rw in its domain. A meta-role
    reads no role's or metric's tag but by those rights: its members are not in its role."""
    from provisa.security.rights import Capability, has_capability, is_meta_role_id

    kind = exp.column("object_kind")
    terms: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    if readable_in is not None:
        stripped: exp.Expr = exp.column("read_all_domains")  # pyright: ignore[reportPrivateImportUsage]
        for d in sorted(readable_in):
            stripped = exp.Anonymous(
                this="REPLACE",
                expressions=[stripped, exp.Literal.string(f"|{d}|"), exp.Literal.string("|")],
            )
        terms.append(exp.EQ(this=stripped, expression=exp.Literal.string("|")))
        any_of: exp.Expr = exp.EQ(  # pyright: ignore[reportPrivateImportUsage]
            this=exp.column("read_any_domains"), expression=exp.Literal.string("|")
        )
        for d in sorted(readable_in):
            any_of = exp.Or(this=any_of, expression=_holds("read_any_domains", d))
        terms.append(exp.paren(any_of))
        terms.append(_readable_term_predicate("read_term_domains", frozenset(readable_in)))
    if not has_capability(role, Capability.ACCESS_CONFIG):
        terms.append(exp.NEQ(this=kind.copy(), expression=exp.Literal.string("rls_rule")))
    own = [] if is_meta_role_id(role["id"]) else [role["id"]]
    if not has_capability(role, Capability.USER_MANAGEMENT):
        not_role: exp.Expr = exp.NEQ(  # pyright: ignore[reportPrivateImportUsage]
            this=kind.copy(), expression=exp.Literal.string("role")
        )
        if own:
            not_role = exp.Or(
                this=not_role,
                expression=_in_list(exp.column("object_id"), [exp.Literal.string(own[0])]),
            )
        terms.append(exp.paren(not_role))
    not_metric: exp.Expr = exp.NEQ(  # pyright: ignore[reportPrivateImportUsage]
        this=kind.copy(), expression=exp.Literal.string("metric")
    )
    for r in own:
        not_metric = exp.Or(this=not_metric, expression=_holds("read_roles", r))
    terms.append(exp.paren(not_metric))
    defines_agents = has_capability(role, Capability.AGENT_RW)  # REQ-2465
    if not (defines_agents and readable_in is None):
        not_agent: exp.Expr = exp.NEQ(  # pyright: ignore[reportPrivateImportUsage]
            this=kind.copy(), expression=exp.Literal.string("agent")
        )
        for r in role["acting_chain"]:
            not_agent = exp.Or(this=not_agent, expression=_holds("read_roles", r))
        if defines_agents and readable_in:
            within = [exp.Literal.string(d) for d in sorted(readable_in)]
            not_agent = exp.Or(this=not_agent, expression=_in_list(exp.column("domain_id"), within))
        terms.append(exp.paren(not_agent))
    return exp.and_(*terms, copy=False)


def library_row_predicate(  # REQ-2208
    role: dict, readable_in: frozenset[str] | None, relation: str
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """Which rows of a library relation (security.rights.LIBRARY_ROW_VIEWS) ``role`` reads: those
    whose document it reads, as a library document is read (``read_document_domains``, the
    glossary's rule), and of a relation whose rows may name an object, a row naming one
    (``object_key`` set) only where it reads the tag on that object (:func:`tag_row_predicate`)."""
    from provisa.security.rights import LIBRARY_ROW_VIEWS, META_DOMAIN_ID

    terms: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    if readable_in is not None:
        terms.append(_readable_term_predicate("read_document_domains", frozenset(readable_in)))
    if LIBRARY_ROW_VIEWS[(META_DOMAIN_ID, relation)]:
        no_object = exp.Is(this=exp.column("object_key"), expression=exp.Null())
        terms.append(
            exp.paren(
                exp.Or(this=no_object, expression=exp.paren(tag_row_predicate(role, readable_in)))
            )
        )
    if not terms:
        return exp.true()
    return exp.and_(*terms, copy=False)


def _in_list(column: Rule, values: Sequence[Rule]) -> exp.In:
    return exp.In(this=column, expressions=list(values))


def _not_in(row: Sequence[Rule], rows: Sequence[Sequence[Rule]]) -> exp.Not:
    """``(row...) NOT IN ((value...), ...)``."""
    return exp.Not(
        this=exp.In(
            this=exp.Tuple(expressions=list(row)),
            expressions=[exp.Tuple(expressions=list(r)) for r in rows],
        )
    )


def _and_rule(gov: GovernanceContext, tid: int, rule: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """AND ``rule`` with any rule already on ``tid`` (a tenant rule, say): never replace a guard."""
    held = all_of([gov.rls_rules.get(tid), rule])
    assert held is not None  # ``rule`` is one of them
    gov.rls_rules[tid] = held


def _named_rule(rule: Rule, gov: GovernanceContext) -> Rule:
    """A copy of ``rule`` with each table it reads by its registered name
    (rls.name_tables_as_registered); ``rule`` itself when it reads none."""
    if rule.find(exp.Table) is None:
        return rule
    named = rule.copy()
    name_tables_as_registered(named, gov.table_map, gov.domain_names)
    return named


def _named_grant(grant: dict, gov: GovernanceContext) -> dict:
    named = dict(grant)
    for stated in ("rows", "check"):
        if named.get(stated) is not None:  # None stands for every row
            named[stated] = _named_rule(named[stated], gov)
    if named.get("holders"):
        named["holders"] = [_named_grant(holder, gov) for holder in named["holders"]]
    return named


def _name_rule_tables(gov: GovernanceContext) -> None:  # REQ-039
    """Each table an administrator's rule reads -- a row rule, a U or D rule, a write grant's rows
    and check, a meta-role member's filter -- by its registered, domain-qualified name, resolved
    here against the model once, never where the rule stands in a statement: there an unqualified
    name is the caller's CTE or temporary table of that name. A rule naming a table no registered
    table is named, or more than one is, refuses wherever it is put, by that name
    (rls.refuse_unresolved_tables)."""
    gov.rls_rules = {tid: _named_rule(rule, gov) for tid, rule in gov.rls_rules.items()}
    gov.write_rules = {
        operation: {tid: _named_rule(rule, gov) for tid, rule in rules.items()}
        for operation, rules in gov.write_rules.items()
    }
    gov.write_grants = {
        tid: {operation: _named_grant(grant, gov) for operation, grant in grants.items()}
        for tid, grants in gov.write_grants.items()
    }
    gov.member_reads = {
        tid: dataclasses.replace(reads, flags=tuple(_named_rule(flag, gov) for flag in reads.flags))
        for tid, reads in gov.member_reads.items()
    }


#: The tables each name is claimed by, at one rank (:func:`_domain_names_first`).
NameClaims = dict[str, set[int]]


def _claim(claims: NameClaims, said: str, table_id: int) -> None:
    claims.setdefault(said, set()).add(table_id)


class NamedTable(NamedTuple):  # REQ-1366
    """What a statement names a registered table by: its id, its domain, its semantic name (the
    served SQL name, ``apply_sql_name`` of its display name), its GraphQL field names (as served,
    without its domain's prefix and with it) and its physical catalog, schema and stored name.
    Governance's table map (:func:`build_governance_context`) and the save-time rule validator
    (rls_validate) are both made from these, so the two name a table by the same text."""

    table_id: int
    domain_id: str
    semantic: str
    field_names: tuple[str, ...]
    catalog: str
    schema: str
    table: str


def field_name_forms(domain_id: str, field_name: str) -> tuple[str, ...]:  # REQ-1366, REQ-471
    """The field names a statement names a table of ``domain_id`` by, served as ``field_name``:
    that name, the same without its domain's prefix, and with it (``sales__orders``), whether or
    not the org prefixes its domains, so a rule names the table by the same text either way. A
    system schema's table only by its served name (REQ-2163)."""
    from provisa.compiler.naming import (
        SYSTEM_SCHEMA_GQL_PREFIX,
        bare_field_name,
        domain_to_sql_name,
        prefixed_field_name,
    )

    if domain_id in SYSTEM_SCHEMA_GQL_PREFIX:
        return (field_name,)
    bare = bare_field_name(field_name, domain_id)
    prefix = domain_to_sql_name(domain_id)
    prefixed = (prefixed_field_name(prefix, bare),) if prefix else ()
    return tuple(dict.fromkeys((field_name, bare, *prefixed)))


def named_from_meta(meta: Any) -> NamedTable:  # REQ-1366
    """A compiled table (a ``TableMeta``) as a statement names it."""
    from provisa.compiler.sql_rewrite import semantic_table_name

    return NamedTable(
        table_id=meta.table_id,
        domain_id=meta.domain_id,
        semantic=semantic_table_name(meta),
        field_names=field_name_forms(meta.domain_id, meta.field_name),
        catalog=meta.catalog_name,
        schema=meta.schema_name,
        table=meta.table_name,
    )


def _relation_claims(named: Sequence[NamedTable]) -> tuple[NameClaims, NameClaims]:
    """The names a statement gives the tables ``named``, each to the tables claiming it: those a
    table's domain gives it (``domain.table`` and bare), and its physical ones
    (``catalog.schema.table`` and ``schema.table``)."""
    from provisa.compiler.naming import physical_relation_name, semantic_relation_names
    from provisa.compiler.ontology_classes import is_class_table_id

    domain_named: NameClaims = {}
    physical: NameClaims = {}
    for table in named:
        for said in semantic_relation_names(table.domain_id, table.semantic):
            # REQ-2163: a Class is named only under the ontology schema. A table is grounded in
            # a Class named for it (REQ-2141), so the bare name stays the table's.
            if is_class_table_id(table.table_id) and "." not in said:
                continue
            _claim(domain_named, said, table.table_id)
        # And its catalog-physical name: a view's body is read into a statement lowered to it,
        # and two sources may hold tables of one schema.table (naming.table_id_of).
        _claim(
            physical,
            physical_relation_name(table.catalog, table.schema, table.table),
            table.table_id,
        )
        # And its physical schema.table, which a statement lowered without a catalog names it by.
        # For most tables that is also the stored name below; for one read through a physical
        # alias (a meta view, an ops log view, a Kafka topic's table) it is not, and without it
        # such a read is refused as unregistered.
        _claim(physical, f"{table.schema}.{table.table}", table.table_id)
    # And, unqualified, its field names: the domain-prefixed ``sa__orders`` a domain_prefix schema
    # exposes, which the validator admits as naming the table (sql_validator), and the same
    # without the prefix. Unresolved, one was read ungoverned under that name wherever the route
    # happened to find one. A semantic name another table holds stays that table's; a Class is
    # named only under the ontology schema.
    semantic = {said.lower() for said in domain_named}
    for table in named:
        if is_class_table_id(table.table_id):
            continue
        for field_name in table.field_names:
            if field_name.lower() not in semantic:
                _claim(domain_named, field_name, table.table_id)
    return domain_named, physical


def _bare_names_shared(named: Sequence[NamedTable]) -> set[str]:  # REQ-1366
    """The bare names :func:`_relation_claims` gives more than one table of ``named`` (two
    domains' ``payments``): such a name is no one domain's table."""
    from provisa.compiler.naming import semantic_relation_names

    given: dict[str, set[int]] = {}
    for table in named:
        _, bare = semantic_relation_names(table.domain_id, table.semantic)
        for said in {bare, *table.field_names}:
            given.setdefault(said, set()).add(table.table_id)
    return {said for said, ids in given.items() if len(ids) > 1}


class StoredTable(NamedTuple):  # REQ-1366
    """A registered table as it is stored: its id, its domain, and its physical schema and stored
    (pre-alias) table name, which a statement names it by as ``domain.table`` and
    ``schema.table`` (naming.stored_relation_names)."""

    table_id: int
    domain_id: str
    schema: str
    table: str


def stored_from_row(row: Mapping[str, Any]) -> StoredTable:  # REQ-1366
    """A registered table's stored row as :class:`StoredTable`."""
    return StoredTable(
        row["id"],
        row.get("domain_id") or "",
        row.get("schema_name") or "",
        row.get("table_name") or "",
    )


def stored_from_meta(meta: Any) -> StoredTable:  # REQ-1366
    """A compiled table (a ``TableMeta``) as it is stored: its row's table name is the pre-alias
    one the context keeps as ``original_table_name`` where the physical name differs
    (compiler/context.py)."""
    return StoredTable(
        meta.table_id,
        meta.domain_id,
        meta.schema_name,
        meta.original_table_name or meta.table_name,
    )


class RelationNames(NamedTuple):  # REQ-1366
    """What :func:`relation_names` gives: the table map (each name to the one table it names, its
    domain names first) and every name claimed at any rank, in lower case. A claimed name the map
    lacks is ambiguous: it names no table, and nothing else may read it as one."""

    table_map: dict[str, int]
    claimed: frozenset[str]
    domain_named: NameClaims
    stored: NameClaims


def relation_names(  # REQ-039, REQ-1366
    named: Sequence[NamedTable], stored_tables: Sequence[StoredTable]
) -> RelationNames:
    """The one ranking of the names a statement gives tables: their semantic domain names, then
    their domains' stored ``domain.table`` names, then their physical ones
    (:func:`_domain_names_first`). Governance names a statement's and a rule's tables by it
    (:func:`rule_table_names`), and the lowering reads the same names by it
    (:func:`context_table_map`, sql_rewrite.normalized_tables), so the table governed and the
    table the engine reads are one table under every name."""
    from provisa.compiler.naming import stored_relation_names

    domain_named, physical = _relation_claims(named)
    # Also allow domain.original_table_name and schema.original_table_name refs
    # (e.g. "meta.registered_tables", "public.registered_tables")
    # ctx.tables have aliased names; raw tables have the original pre-alias names.
    stored: NameClaims = {}
    for tbl in stored_tables:
        names = stored_relation_names(tbl.domain_id, tbl.schema, tbl.table)
        for said in names:
            # stored_relation_names gives the domain's name first where the table has a domain.
            _claim(stored if tbl.domain_id and said == names[0] else physical, said, tbl.table_id)
    # REQ-1366: a table's semantic domain name ranks above another table's stored one.
    table_map = _domain_names_first(domain_named, stored, physical)
    claimed = frozenset(said.lower() for rank in (domain_named, stored, physical) for said in rank)
    return RelationNames(table_map, claimed, domain_named, stored)


def rule_table_names(  # REQ-039, REQ-1366
    named: Sequence[NamedTable], tables: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, int], frozenset[str]]:
    """Governance's table map and domain names for the tables ``named``, beside the registered
    ``tables`` (their stored rows: ``domain.table`` and ``schema.table`` by stored name): what a
    row rule's tables are named by at run time (rls.name_tables_as_registered), and so what the
    save-time validator names them by."""
    ranked = relation_names(named, [stored_from_row(tbl) for tbl in tables])
    table_map = ranked.table_map
    shared = _bare_names_shared(named)
    # REQ-1366: a bare name more than one table is given is none of theirs alone.
    domain_names = frozenset(
        name
        for name in (*ranked.domain_named, *ranked.stored)
        if name in table_map and ("." in name or name not in shared)
    )
    return table_map, domain_names


def _domain_names_first(*ranks: Mapping[str, int | AbstractSet[int]]) -> dict[str, int]:
    """One table map of names claimed at ``ranks``, highest first (REQ-1366): a table's semantic
    domain names, then its domain's stored ``domain.table`` names, then its physical ones. A name
    a higher rank holds, the same but for case included, is that rank's alone, whatever was
    registered last; names are compared without case (naming.registered_name). A name two tables
    claim at one rank is ambiguous: it names neither, so a statement or rule reading it is refused
    by that name, and no lower rank takes it. The other tables are reached by their own domain's
    names and their catalog-physical ones."""
    table_map: dict[str, int] = {}
    taken: set[str] = set()
    for rank in ranks:
        for said, claimed in rank.items():
            ids = {claimed} if isinstance(claimed, int) else set(claimed)
            if said.lower() not in taken and len(ids) == 1:
                table_map[said] = next(iter(ids))
        # After the rank: two of its names that differ in case only are left to registered_name.
        taken |= {said.lower() for said in rank}
    return table_map


def context_relation_names(ctx: Any) -> RelationNames:  # REQ-1366
    """:func:`relation_names` of the tables of ``ctx``, each named as governance names it (its
    stored names from the context's own record of its stored name), beside every registered
    table's stored names (``ctx.registry``): governance names a rule's tables among every
    registered table (:func:`rule_table_names`), so a name is ranked here among the same tables,
    and one governance reads as a table outside the role's surface is that table here too."""
    metas = list(ctx.tables.values())
    return relation_names(
        [named_from_meta(meta) for meta in metas],
        [
            *(stored_from_meta(meta) for meta in metas),
            *(
                StoredTable(held.table_id, held.domain_id, held.schema, held.table)
                for held in ctx.registry
            ),
        ],
    )


def context_table_map(ctx: Any) -> dict[str, int]:
    """Every name a statement gives a table of ``ctx``, to its id: what governance reads a
    statement's references by, and so what anything else reading one must read it by."""
    return context_relation_names(ctx).table_map


def named_by_catalog_ids(ctx: Any) -> frozenset[int]:  # REQ-039, REQ-1366
    """The tables of ``ctx`` whose physical ``schema.table`` the table map gives another table (a
    domain's SQL name, ranked above it: :func:`_domain_names_first`) or none (ambiguous): a
    statement compiled for one names it by its catalog-physical name, which is its alone."""
    from provisa.compiler.naming import registered_name

    table_map = context_table_map(ctx)
    return frozenset(
        meta.table_id
        for meta in ctx.tables.values()
        if registered_name(f"{meta.schema_name}.{meta.table_name}", table_map) != meta.table_id
    )


def view_table_ids(
    table_map: Mapping[str, int], views: Iterable[str]
) -> dict[str, int]:  # REQ-1366
    """Each of the views keyed ``views`` (their stored ``schema.table``, ``view_expand.view_key``)
    to the registered table stored as it, for the reader whose ``table_map`` it is; a view no
    registered table is stored as for the reader is left out.

    A table of the reader's compilation context has catalog-physical names in the map
    (:func:`_relation_claims`), one outside it none. A view is found by its catalog-physical name
    under the derived source's catalog, in whatever org form (``naming.is_own_catalog``); else by
    its stored name, where the table that name gives is stored as the view: outside the context,
    or under a catalog-physical name ending in the key. Never where the table it gives is stored
    under another name: the key is then that table's served name, which wins (REQ-1366,
    :func:`_domain_names_first`), and the view read by it would be judged by that table's
    rules."""
    from provisa.compiler.naming import is_own_catalog
    from provisa.core.models import DERIVED_SOURCE_ID

    wanted = set(views)
    stored: dict[str, int] = {}
    stored_as: dict[int, set[str]] = {}
    for name, table_id in table_map.items():
        catalog, _, key = name.partition(".")
        if key.count(".") != 1:
            continue
        stored_as.setdefault(table_id, set()).add(key)
        if key in wanted and is_own_catalog(catalog, DERIVED_SOURCE_ID):
            stored[key] = table_id
    for view in wanted - stored.keys():
        named = table_map.get(view)
        # Only a schema.table key is a name a domain serves; a catalog-physical one is none.
        if named is not None and (view.count(".") != 1 or view in stored_as.get(named, {view})):
            stored[view] = named
    return stored


def view_table_id(view: str, table_map: Mapping[str, int]) -> int | None:  # REQ-1366
    """The registered table stored as the view keyed ``view`` (:func:`view_table_ids`)."""
    return view_table_ids(table_map, (view,)).get(view)


def context_full_names(ctx: Any) -> dict[int, tuple[str, str]]:  # REQ-039
    """Each table of ``ctx`` by id: the schema and the name a statement names it in full by."""
    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    return {
        meta.table_id: (domain_to_sql_name(meta.domain_id), semantic_table_name(meta))
        for meta in ctx.tables.values()
    }


#: REQ-2426: the meta table whose rows carry each view's SQL, and the column holding it.
_DEFINITIONS_VIEW = "registered_tables"  # read as registered_tables_meta
_DEFINITION_COLUMN = "view_sql"


def _withhold_view_definitions(
    gov: GovernanceContext, tables: list[dict], ctx: CompilationContext
) -> None:
    """REQ-2426: the meta catalog's ``view_sql`` read as NULL on the row of each view whose
    definition names what the role cannot read (compiler.view_definition), on every protocol: a
    mask by the row's ``id``. Decided from the role's own column visibility, as every read of it."""
    from provisa.compiler.view_definition import DefinitionJudge
    from provisa.security.masking import MaskingRule, MaskType
    from provisa.security.rights import META_DOMAIN_ID

    meta = [
        t
        for t in tables
        if t.get("domain_id") == META_DOMAIN_ID and t.get("table_name") == _DEFINITIONS_VIEW
    ]
    views = [t for t in tables if t.get("view_sql")]
    if not meta or not views:
        return
    judge = DefinitionJudge(tables, {tm.table_id: tm for tm in ctx.tables.values()}.values())

    def served(table_id: int) -> frozenset[str] | None:
        # None: every column; a table the role holds no entry for is served none.
        return gov.visible_columns.get(table_id, frozenset())

    withheld = sorted(int(t["id"]) for t in views if judge.withheld(t["view_sql"], served))
    if not withheld:
        return
    hidden = MaskingRule(mask_type=MaskType.constant, value=None)
    for table in meta:
        column = next(
            (c for c in table.get("columns") or [] if c["column_name"] == _DEFINITION_COLUMN),
            None,
        )
        if column is None:
            continue
        rule = MaskingRule(
            mask_type=MaskType.by_source,
            source_column="id",
            by_source=tuple((str(i), hidden) for i in withheld),
        )
        gov.masking_rules[(int(table["id"]), _DEFINITION_COLUMN)] = (
            rule,
            column.get("data_type") or "varchar",
        )


def build_governance_context(  # REQ-002, REQ-005, REQ-040, REQ-263, REQ-265, REQ-971
    role_id: str,
    rls_context,
    masking_rules,
    ctx: CompilationContext,
    tables: list[dict],
    role: dict,
    relationships: list[dict] | None = None,
    source_types: dict[str, str] | None = None,
    engine=None,
    source_hints: dict[str, dict[str, str]] | None = None,
    withdrawn_reach: Callable[[], frozenset[str] | None] | None = None,
) -> GovernanceContext:
    """Build GovernanceContext from server state for a given role.

    ``withdrawn_reach``: asked only where the model table is in this compilation, the domains
    whose withdrawn tables' rows of it the role reads (security.rights.withdrawn_reach): None for
    every domain, empty for none. Not given: none.

    Args:
        role_id: The requesting role.
        rls_context: RLSContext with .rules: table id -> row rule (an expression).
        masking_rules: MaskingRules = dict[(table_id, role_id), dict[col, (rule, dtype)]].
        ctx: CompilationContext with .tables: dict[str, TableMeta].
        tables: Raw table dicts from state, each with
                {id, source_id, columns: [{column_name, visible_to: [role_ids], data_type}],
                 max_rows: int | None}.
        role: The requesting role's own dict — REQUIRED. Its capabilities, domain scope and
              ``max_rows`` (REQ-005) are what governance decides from; there is no default role,
              because a missing one would have to be read as either nothing or everything.
        relationships: The user-defined relationship registry dicts (int source/target table ids),
              used for REQ-1132 row-level meta scoping. When None, meta rows are confined to the
              role's directly-accessible tables with NO 1-hop neighbour expansion (fail-closed).
        source_types: {source_id: source_type}, e.g. {"sales-pg": "postgresql"}. Gives each
              table's ``dialects`` entry; together with ``engine``, enables the REQ-971 mask pushdown/streaming decision below. When either
              is None, no capability check runs; the mask expression is inlined either way, and
              the engine computes whatever part of it the source cannot.
        engine: The bound FederationEngine, used to read each masked table's connector
              ``Capability`` (REQ-897) via ``connector_pushdown``.
        source_hints: {source_id: federation_hints}: each source's settings, which
              ``connector_pushdown`` reads with its type (REQ-2191).
    """
    if role is None:
        raise ValueError(
            f"build_governance_context needs the acting role's dict for {role_id!r}: governance "
            "is decided from the role, and a missing role is an error, never a default"
        )
    if ctx.refusal is not None:
        # REQ-1942: a Test (fake) environment holding a sensitive column with no fake serves no
        # statement until each has one.
        raise PermissionError(ctx.refusal)
    gov = GovernanceContext()
    gov.role_id = role_id

    # RLS rules
    gov.rls_rules = dict(rls_context.rules) if rls_context else {}
    gov.write_rules = dict(rls_context.write_rules) if rls_context else {}  # REQ-2188

    # Row cap (REQ-005): role-level ceiling. Explicit role `max_rows` wins; otherwise a
    # role without the FULL_RESULTS capability (or an unknown role) gets the default cap.
    gov.limit_ceiling = resolve_row_cap(role, role.get("max_rows"))

    # Masking rules — flatten to (table_id, col_name) → (rule, dtype)
    for (table_id, r_id), col_map in masking_rules.items():
        if r_id != role_id:
            continue
        for col_name, (rule, dtype) in col_map.items():
            gov.masking_rules[(table_id, col_name)] = (rule, dtype)
    _with_member_reads(gov, rls_context)
    _bind_fakes(gov)
    gov.kept = dict(ctx.kept)  # REQ-1942
    gov.materialized = _materialized(ctx, tables, source_types)
    gov.pk_columns = dict(getattr(ctx, "pk_columns", None) or {})  # REQ-039
    from provisa.compiler.sql_rewrite import published_columns
    from provisa.compiler.sql_validator import approved_joins

    gov.published = published_columns(ctx)
    gov.published_name = dict(ctx.physical_to_sql)
    gov.join_keys = approved_joins(ctx)
    _joined_as_read(gov)

    # Column visibility is each column's visible_to grant and nothing above it: no capability sees
    # every column regardless (REQ-1327). The lockdown domains (ops) need an explicit grant; the
    # meta domain is governed by the tiered rule below.
    from provisa.security.rights import (
        GLOSSARY_SCOPED_VIEWS,
        GOVERNANCE_META_COLUMNS,
        META_CATALOG_ROW_SCOPES,
        META_DOMAIN_ID,
        LISTED_NAMES_VIEW,
        META_ROW_SCOPED_VIEWS,
        ONTOLOGY_DOMAIN_ID,
        SYSTEM_DOMAINS,
        Capability,
        acts_in_domain,
        column_served,
        WITHDRAWN_ROWS_VIEW,
        compute_meta_row_scope,
        has_capability,
        reaches_domain,
        served_across_domains,
        unlisted_columns,
    )

    from provisa.transpiler.metadata_settings import in_scope
    from provisa.transpiler.metadata_views import NEUTRAL_VIEW_NAMES, SCOPE_COLUMN

    _has_view_gov = has_capability(role, Capability.VIEW_GOVERNANCE)
    gov.can_write = has_capability(role, Capability.WRITE)
    # table_id → domain_id, so meta (catalog) tables can be governed by the tiered rule (REQ-1132)
    # rather than their static seed (meta columns are seeded visible_to: [] = nobody).
    _domain_by_tid: dict[int | None, str | None] = {
        getattr(tm, "table_id", None): getattr(tm, "domain_id", None)
        for tm in getattr(ctx, "tables", {}).values()
    }

    # REQ-151, REQ-152: table_id → its source's type, which says how a path column is served.
    _source_type_by_tid: dict[Any, str] = {
        getattr(tm, "table_id", None): getattr(tm, "source_type", "")
        for tm in getattr(ctx, "tables", {}).values()
    }

    _public: set[int] = set()
    # Build table_map, visible_columns, all_columns from raw tables
    for tbl in tables:
        table_id = tbl["id"]
        cols = tbl.get("columns", [])

        # all_columns
        gov.all_columns[table_id] = [
            (c["column_name"], c.get("data_type", "varchar"))
            for c in cols
            # A column the relation a statement reads does not hold is not expanded from `*`: a
            # remote table's reference column, or an API parameter (a native filter column, an
            # input the payload never carries -- REQ-301).
            if (table_id, c["column_name"]) not in ctx.columns_outside_relation
            and not c.get("native_filter_type")
            # REQ-2190: a catalog view's scope is meta's, no column of PostgreSQL's relation.
            and c["column_name"] != SCOPE_COLUMN
        ]
        gov.parameter_columns[table_id] = [
            (c["column_name"], c.get("data_type", "varchar"))
            for c in cols
            if c.get("native_filter_type")
        ]
        # A table the compilation does not hold is read by no statement it compiles.
        paths = {c["column_name"]: c["path"] for c in cols if c.get("path")}
        if (
            paths
            and table_id in _source_type_by_tid
            and extracts_paths(_source_type_by_tid[table_id], tbl.get("table_name", str(table_id)))
        ):
            gov.stored_paths[table_id] = {n: stored_path(n, p) for n, p in paths.items()}
        # REQ-2378: a table dict built with no computed columns (Table.computed_columns defaults
        # to none; fetch_tables always reads them) has none.
        computed = tbl.get("computed_columns")
        if computed:
            from provisa.compiler.computed_expand import expanded

            gov.computed_columns[table_id] = expanded(
                tbl.get("table_name", str(table_id)),
                computed,
                [c["column_name"] for c in cols if not c.get("native_filter_type")],
            )
        embeddings = {
            c["column_name"]: c["embedding_model"]
            for c in cols
            if c.get("embedding") and c.get("embedding_model")
        }
        if embeddings:
            gov.embedding_columns[table_id] = embeddings
        aliases = {
            c["column_name"]: c["alias"]
            for c in cols
            if c.get("alias") and not c.get("native_filter_type")
        }
        if aliases:
            gov.aliases[table_id] = aliases
        held = {name for name, _dtype in gov.all_columns[table_id]}
        outside = [
            c["column_name"]
            for c in cols
            if c["column_name"] not in held and not c.get("native_filter_type")
        ]
        if outside:
            gov.columns_outside[table_id] = outside
        for c in cols:
            key = (table_id, c["column_name"])
            if key in gov.published_name:
                continue
            if key in ctx.withheld_to_sql:
                gov.withheld_name[key] = ctx.withheld_to_sql[key]
            elif c.get("alias"):  # a table the role's compilation does not hold
                gov.withheld_name[key] = c["alias"]
        # A capability opening a system domain brings no write: its write grants, if any are
        # stored, are not the role's here (admit_write reads this and no domain).
        _home = tbl.get("domain_id") or ""
        _writes = _home not in SYSTEM_DOMAINS or acts_in_domain(role["domain_access"], _home)
        gov.write_grants[table_id] = {
            g["operation"]: g
            for g in (tbl.get("write_grants") or [] if _writes else [])
            if g["role"] == role_id
        }
        if "write_ops" in tbl:
            gov.write_ops[table_id] = frozenset(tbl["write_ops"])
            gov.write_returns_rows[table_id] = tbl["write_returns_rows"]
            gov.write_refused_forms[table_id] = frozenset(tbl["write_refused_forms"])
            # REQ-2272: only a table whose format decides its writes carries a limit.
            if "write_limit" in tbl:
                gov.write_limits[table_id] = tbl["write_limit"]

        # visible_columns — None means "all visible" (no V003 filtering for this table)
        if _domain_by_tid.get(table_id) == META_DOMAIN_ID:
            # Meta (catalog) domain: CORE/structural columns are visible for discovery; GOVERNANCE
            # columns (visible_to, masks, view_sql, …) require the view_governance capability. Which
            # META ROWS a role sees (its readable tables + 1-hop neighbours vs the whole catalog with
            # a meta grant) is enforced by row-level scoping (REQ-1132), not here.
            gov.visible_columns[table_id] = frozenset(
                c["column_name"]
                for c in cols
                if _has_view_gov or c["column_name"] not in GOVERNANCE_META_COLUMNS
            )
            # REQ-1132: read with no meta grant, as a column published across domains is.
            if not reaches_domain(role["domain_access"], META_DOMAIN_ID) and served_across_domains(
                {"id": role_id}, tbl
            ):
                _public.add(table_id)
        else:
            # ONE rule with the schema build (security.rights.column_served): the column's grant
            # — empty is everyone, "*", or the role; an explicit grant only in a lockdown domain
            # and on a restricted column — and, in a domain the role does not reach, only a
            # published column (REQ-1959).
            _tbl_domain = tbl.get("domain_id")
            # A table registered with no domain is gated by none, as the direct-read check
            # (V001) treats it. The ontology schema's rows are scoped by the glossary's own rule
            # below (REQ-2163).
            _reaches = not _tbl_domain or reaches_domain(role["domain_access"], _tbl_domain)
            _subject = {"id": role_id}
            visible = {
                c["column_name"]
                for c in cols
                if column_served(_subject, _tbl_domain, c, reaches=_reaches)
            }
            # A parameter column is an argument, not data: it carries no grant of its own, and a
            # role served the table's data may pass it (REQ-1614, as the schema build serves it),
            # or its condition would read NULL and the argument never reach the source (REQ-1986).
            if visible - {c["column_name"] for c in cols if c.get("native_filter_type")}:
                visible |= {c["column_name"] for c in cols if c.get("native_filter_type")}
            all_visible = len(visible) == len(cols)
            if not _reaches and served_across_domains(_subject, tbl):
                _public.add(table_id)
            reads = gov.member_reads.get(table_id)
            if reads is not None:
                # REQ-1620: a column any member reading the table is served; on the rows only
                # members not served it admit, the member projection reads it as NULL.
                from provisa.compiler.rls import HIDDEN

                visible = {c for c, ts in reads.columns.items() if any(t[0] != HIDDEN for t in ts)}
                all_visible = len(visible) == len(cols)
            gov.visible_columns[table_id] = None if all_visible else frozenset(visible)

        # per-table ceiling (REQ-005)
        tbl_max = tbl.get("max_rows")
        if tbl_max is not None:
            gov.table_ceilings[table_id] = int(tbl_max)

    # REQ-2163: a Class table's column is served where one of the columns it is bound to is, so its
    # visibility is read off its tables' (provisa.compiler.ontology_classes). Those rights are all a
    # read of it asks: to a role not holding the ontology domain, a Class it is served is read as a
    # table published to it is, on every surface.
    from provisa.compiler.ontology_classes import served_class_columns

    _reads_ontology = reaches_domain(role["domain_access"], ONTOLOGY_DOMAIN_ID)
    for tbl in tables:
        if "class_bindings" in tbl:
            served = served_class_columns(tbl, gov.visible_columns.__getitem__)
            gov.visible_columns[tbl["id"]] = (
                None if len(served) == len(tbl["columns"]) else frozenset(served)
            )
            if served and not _reads_ontology:
                _public.add(tbl["id"])
    gov.public_tables = frozenset(_public)
    _withhold_view_definitions(gov, tables, ctx)

    # table_map from compilation context — semantic refs only
    gov.full_names = context_full_names(ctx)
    table_map, gov.domain_names = rule_table_names(
        [named_from_meta(meta) for meta in ctx.tables.values()], tables
    )
    gov.table_map.update(table_map)
    _name_rule_tables(gov)  # REQ-039: before any rule of governance's own is added

    # REQ-1132: row-level meta scoping. A DEFAULT-tier role sees meta ROWS only for its reachable
    # neighbourhood (directly-accessible tables + 1-hop semantic neighbours); admins and meta-grant
    # roles see all rows (scope None → no filter). The scope is injected as an RLS predicate on the
    # two described-table meta views (registered_tables_meta.id / table_columns_meta.table_id), so it
    # flows through the SAME apply_governance WHERE-injection as every other RLS rule — one code path.
    meta_scope = compute_meta_row_scope(role, tables, relationships)
    # REQ-1921: a withdrawn table's row is read by a role holding table registration in its
    # domain (withdrawn_reach), and by no other; decided only where the model table is in this
    # compilation, the one table it is about.
    _withdrawn_rows = [
        tm
        for tm in {tm.table_id: tm for tm in ctx.tables.values()}.values()
        if getattr(tm, "domain_id", None) == META_DOMAIN_ID
        and getattr(tm, "table_name", "") == WITHDRAWN_ROWS_VIEW
    ]
    reach: frozenset[str] | None = (
        withdrawn_reach() if _withdrawn_rows and withdrawn_reach is not None else frozenset()
    )
    # The withdrawn rows it reads, beside the rows of its scope: every one, or those of its
    # domains.
    out_of_service = exp.column("withdrawn")
    withdrawn_read: exp.Expr | None = (  # pyright: ignore[reportPrivateImportUsage]
        out_of_service.copy()
        if reach is None
        else exp.and_(
            out_of_service.copy(),
            _in_list(exp.column("domain_id"), [exp.Literal.string(d) for d in sorted(reach)]),
            copy=False,
        )
        if reach
        else None
    )
    if meta_scope is not None:
        ids = sorted(meta_scope) or [-1]  # empty → matches no row
        # A setting's value, told to the statement's catalog views: an array, not SQL.
        gov.meta_scope = "{" + ",".join(str(i) for i in ids) + "}"
        # A table is in ctx.tables under each name it has; its scope is one predicate.
        by_id = {tm.table_id: tm for tm in ctx.tables.values()}
        for tm in by_id.values():
            if getattr(tm, "domain_id", None) != META_DOMAIN_ID:
                continue
            scope_cols = META_ROW_SCOPED_VIEWS.get(getattr(tm, "table_name", ""))
            catalog_scope = META_CATALOG_ROW_SCOPES.get(getattr(tm, "table_name", ""))
            if scope_cols is not None:
                terms: list[exp.Expr] = [  # pyright: ignore[reportPrivateImportUsage]
                    in_scope(exp.column(col))
                    if tm.table_name in NEUTRAL_VIEW_NAMES
                    else _in_list(exp.column(col), [exp.Literal.number(i) for i in ids])
                    for col in scope_cols
                ]
            elif catalog_scope is not None:
                # REQ-2190: a row about no registered table is every role's: its NULL stays
                # true, and the scope is never an empty list (-1 above).
                terms = [
                    exp.Coalesce(
                        this=exp.paren(in_scope(exp.paren(expr.copy()))),
                        expressions=[exp.true()],
                    )
                    for expr in catalog_scope
                ]
            else:
                continue
            scoped = exp.and_(*terms, copy=False)
            if tm.table_name == WITHDRAWN_ROWS_VIEW and withdrawn_read is not None:
                # A withdrawn table's row is in no role's reach (it is in no role's tables): the
                # ones the role may preview are read beside the rows of its scope.
                scoped = exp.or_(scoped, withdrawn_read.copy(), copy=False)
            _and_rule(gov, tm.table_id, scoped)
    # REQ-1921: of the model table's withdrawn rows, only those the role may preview, whatever
    # its scope (the whole catalog's included).
    for tm in _withdrawn_rows if reach is not None else ():
        if withdrawn_read is None:
            _and_rule(gov, tm.table_id, exp.not_(out_of_service.copy()))
        elif meta_scope is None:
            _and_rule(
                gov, tm.table_id, exp.or_(exp.not_(out_of_service.copy()), withdrawn_read.copy())
            )

    # REQ-2190: a column the relation a statement reads does not hold is no column of the catalog's
    # either; which those are is decided in code, so no view can say.
    from provisa.compiler.naming import apply_sql_name as _sql_name

    def _as(column: str, dtype: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
        return exp.cast(exp.column(column), dtype)

    outside = set(ctx.columns_outside_relation) | unlisted_columns(role, tables)
    for view, row in (
        ("catalog_pg_attribute", [_as("attrelid", "BIGINT"), _as("attname", "TEXT")]),
        (
            "is_columns",
            [
                exp.Add(
                    this=_as("provisa_table_id", "BIGINT"), expression=exp.Literal.number(16384)
                ),
                _as("column_name", "TEXT"),
            ],
        ),
    ):
        if not outside:
            break
        pairs = [
            [
                exp.Literal.number(16384 + table_id),
                exp.Literal.string(ctx.physical_to_sql.get((table_id, name)) or _sql_name(name)),
            ]
            for table_id, name in sorted(outside)
        ]
        for tm in ctx.tables.values():
            if getattr(tm, "domain_id", None) != META_DOMAIN_ID or tm.table_name != view:
                continue
            _and_rule(gov, tm.table_id, _not_in([e.copy() for e in row], pairs))
    # REQ-2153: and a listed table's other columns are named to no role that only lists it.
    unlisted = unlisted_columns(role, tables)
    if unlisted:
        pairs = [
            [exp.Literal.number(table_id), exp.Literal.string(name)]
            for table_id, name in sorted(unlisted)
        ]
        for tm in ctx.tables.values():
            if getattr(tm, "domain_id", None) != META_DOMAIN_ID or tm.table_name not in (
                "table_columns_meta",
                "column_details",
            ):
                continue
            row = [exp.column("table_id"), exp.column("column_name")]
            _and_rule(gov, tm.table_id, _not_in(row, pairs))

    # REQ-1593, REQ-2163: the ontology schema's definition views answer what the glossary API
    # does -- a term is read where glossary.readable_term admits it -- by the same WHERE-injection.
    from provisa.core import domain_policy
    from provisa.core.env_authority import domains_within

    readable_in = None if domain_policy.single_domain() else domains_within(role["domain_access"])
    if readable_in is not None:
        for tm in ctx.tables.values():
            if getattr(tm, "domain_id", None) != ONTOLOGY_DOMAIN_ID:
                continue
            scope_cols = GLOSSARY_SCOPED_VIEWS.get(getattr(tm, "table_name", ""))
            if scope_cols is None:
                continue
            _and_rule(
                gov,
                tm.table_id,
                exp.and_(
                    *(_readable_term_predicate(col, readable_in) for col in scope_cols),
                    copy=False,
                ),
            )

    # REQ-2208 (THE TAGS REPORT): a tag on an object is read where the tag admin reads it.
    from provisa.security.rights import TAG_ROW_VIEWS

    tag_relations = {
        tm.table_id: tm
        for tm in ctx.tables.values()
        if (getattr(tm, "domain_id", None), getattr(tm, "table_name", "")) in TAG_ROW_VIEWS
    }
    if tag_relations:
        tag_rows = tag_row_predicate(role, readable_in)
        for tid in tag_relations:
            _and_rule(gov, tid, tag_rows.copy())

    # REQ-2465: what is left of the agents' rows is narrowed to the person's own agents where their
    # mask is (compiler.entitlement_rule), except the rows of agents the role may define.
    defines_agents = has_capability(role, Capability.AGENT_RW)
    agents_defined_in = readable_in if defines_agents else frozenset()

    # REQ-2208 (decision 2026-11-13): a library relation's row is read where its document is, and
    # where the tag on the object it names is.
    from provisa.security.rights import LIBRARY_ROW_VIEWS

    names_objects = {*TAG_ROW_VIEWS, *(k for k, named in LIBRARY_ROW_VIEWS.items() if named)}
    for tm in ctx.tables.values():
        key = (getattr(tm, "domain_id", None), getattr(tm, "table_name", ""))
        if key in LIBRARY_ROW_VIEWS:
            _and_rule(gov, tm.table_id, library_row_predicate(role, readable_in, key[1]))
        if agents_defined_in is not None and key in names_objects:
            gov.agent_rows[tm.table_id] = agents_defined_in

    # REQ-2153: a listed name is the reader's only for a domain it does not reach -- what it reaches
    # is in registered_tables_meta / table_columns_meta -- by the same WHERE-injection.
    for tm in ctx.tables.values():
        if getattr(tm, "domain_id", None) != META_DOMAIN_ID:
            continue
        if getattr(tm, "table_name", "") != LISTED_NAMES_VIEW:
            continue
        if readable_in is None:
            # the reader reaches every domain: nothing is outside its reach
            predicate: exp.Expr = exp.EQ(  # pyright: ignore[reportPrivateImportUsage]
                this=exp.Literal.number(1), expression=exp.Literal.number(0)
            )
        elif readable_in:
            reached = [exp.Literal.string(d) for d in sorted(readable_in)]
            predicate = exp.Not(this=_in_list(exp.column("listed_domain"), reached))
        else:
            continue  # the reader reaches no domain: every listed name is outside its reach
        _and_rule(gov, tm.table_id, predicate)

    if source_types is not None:
        from provisa.core.source_type_descriptor import declared, dialects

        for tbl in tables:
            source_type = source_types.get(tbl.get("source_id") or "") or ""
            bounds = declared("write_row_bounds").get(source_type)
            if bounds is not None:
                gov.write_row_bounds[tbl["id"]] = bounds
            dialect = dialects().get(source_type)
            if dialect is not None:
                gov.dialects[tbl["id"]] = dialect

    # REQ-971: mask pushdown/streaming decision, read from each masked table's connector
    # capability. A mask is a projection expression in this governed statement, and the statement
    # is executed by the engine: a mask the source cannot evaluate is computed by the engine as it
    # streams the result (REQ-971's engine-side stage; REQ-1494: every fake is computed by the
    # serving engine). Nothing in the tier buffers the unmasked relation, so every mask streams.
    if source_types is not None and engine is not None:
        from provisa.federation.promote import plan_mask_evaluation

        source_id_by_table_id = {tbl["id"]: tbl.get("source_id") for tbl in tables}
        masked_table_ids = {tid for (tid, _) in gov.masking_rules}
        for tid in masked_table_ids:
            source_id = source_id_by_table_id.get(tid)
            if not source_id:
                continue
            source_type = source_types.get(source_id)
            if not source_type:
                continue
            from provisa.core.models import Source

            hints = (source_hints or {}).get(source_id, {})
            cap = engine.connector_pushdown(Source.settings_view(source_id, source_type, hints))
            plan_mask_evaluation(cap, can_stream=True)

    return gov


def _with_member_reads(gov: GovernanceContext, rls_context) -> None:  # REQ-1620
    """A meta-role reads each row as the member(s) whose filter admitted it. A column every member
    reading the table treats alike is masked as they read it, through the role's masking rules; a
    column they treat differently is read through the table's member projection, so it has no
    masking rule of the role's own."""
    from provisa.security.masking import MaskType

    member_reads = getattr(rls_context, "member_reads", None) or {}
    gov.member_reads = dict(member_reads)
    for tid, reads in member_reads.items():
        for column, treatments in reads.columns.items():
            gov.masking_rules.pop((tid, column), None)
            resolved = reads.resolved(column)
            if resolved is not None:
                # Every row reads it one way: masked as that treatment reads it, as a single
                # role's column is, with no member projection.
                rank, rule, dtype = resolved
                if rule is not None:
                    gov.masking_rules[(tid, column)] = (rule, dtype)
                continue
            # A column faked for some members is faked in the table's faked projection, which the
            # member projection reads for those members (and the real value for the others).
            # Members faking it by different mask entries all read the earlier entry's fake: the
            # projection computes one fake per column, and neither group reads a real value.
            fakes = sorted(
                (t for t in treatments if t[1] is not None and t[1].mask_type == MaskType.fake),
                key=lambda t: t[0],
            )
            if fakes:
                gov.masking_rules[(tid, column)] = (fakes[0][1], fakes[0][2])


def _joined_as_read(gov: GovernanceContext) -> None:
    """REQ-2281 (amended 2026-12-23): no join reads a name of an entity withheld from the role by
    its source: a relationship on one relates the rows by the names the role is shown, not by the
    real key (REQ-603), which would tell which of its rows a withheld name matches."""
    named = {key for key, (rule, _) in gov.masking_rules.items() if rule.only_from is not None}
    for tid, reads in gov.member_reads.items():
        named |= {
            (tid, column)
            for column, given in reads.columns.items()
            if any(rule is not None and rule.only_from is not None for _, rule, _ in given)
        }
    if named:
        gov.join_keys = {
            (a, b, c1, c2)
            for a, b, c1, c2 in gov.join_keys
            if (a, c1) not in named and (b, c2) not in named
        }


def _materialized(
    ctx: CompilationContext, tables: list[dict], source_types: dict[str, str] | None
) -> frozenset[int]:  # REQ-301
    """``GovernanceContext.materialized``: by the compilation's record of each table's source, and
    by ``source_types`` where a view reads a table the role's compilation does not hold."""
    from provisa.compiler.complexity import api_source_types
    from provisa.compiler.sql_rewrite import materialized_tables

    held = materialized_tables(ctx)
    if not source_types:
        return held
    api_backed = {source for source, kind in source_types.items() if kind in api_source_types()}
    return held | {t["id"] for t in tables if t.get("source_id") in api_backed}


def _bind_fakes(gov: GovernanceContext) -> None:  # REQ-1494
    """The role's faked columns, by table, and the fingerprint of the key they are computed
    under. A faked column is read through its table's faked projection, never substituted per
    reference."""
    from provisa.fakes.checks import family
    from provisa.fakes.kinds import parse
    from provisa.fakes.read_sql import Column
    from provisa.security.masking import MaskType

    from provisa.fakes.measurement import MEASURING

    if MEASURING.get():
        # REQ-1942: the model build's measurement of what fakes compute from reads the real values;
        # its faked columns are read as they are, never substituted (see _is_fake).
        return
    for (tid, col_name), (rule, dtype) in gov.masking_rules.items():
        if rule.mask_type != MaskType.fake:
            continue
        gov.fake_columns.setdefault(tid, {})[col_name] = Column(
            col_name,
            dtype,
            family(dtype),
            parse(rule.fake),
            rule.fake_stable,
            rule.fake_measured,
            rule.fake_stable_version,
        )
    if gov.fake_columns:
        from provisa.fakes.digest import fingerprint, platform_key

        gov.fake_fingerprint = fingerprint(platform_key())


# --------------------------------------------------------------------------- #
# Helpers                                                                     #
# --------------------------------------------------------------------------- #


def _table_id_for_node(table_node: exp.Table, gov_ctx: GovernanceContext) -> int | None:
    """Resolve a SQLGlot Table node to a table_id (``naming.table_id_of``)."""
    from provisa.compiler.naming import table_id_of

    return table_id_of(table_node, gov_ctx.table_map)


def _bare_name(tbl: exp.Table) -> bool:
    """Whether ``tbl`` names a relation by its name alone."""
    return tbl.args.get("db") is None and isinstance(tbl.this, exp.Identifier)


def _name_in_full(
    tbl: exp.Table, tid: int, gov_ctx: GovernanceContext, *, aliased: bool = True
) -> None:  # REQ-039
    """Name table ``tid``, which the bare name ``tbl`` is, in full, in place, so nothing the role
    names -- a CTE, a temporary table -- is read for it. Its columns stay qualified by the name
    they were: its alias, where one may be written (``aliased``) and the full name ends in
    another."""
    schema, name = gov_ctx.full_names[tid]
    if aliased and not tbl.alias and tbl.name != name:
        tbl.set("alias", exp.TableAlias(this=tbl.this.copy()))
    tbl.set("this", exp.to_identifier(name, quoted=True))
    tbl.set("db", exp.to_identifier(schema, quoted=True))
    if _table_id_for_node(tbl, gov_ctx) != tid:
        raise PermissionError(f"[V006] the name {name!r} is of more than one table here")


def _name_target(write: exp.Expr, gov_ctx: GovernanceContext) -> None:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039
    """Name the table ``write`` writes in full, in place: it is copied into reads of its own,
    where its bare name would be a CTE's the statement defines."""
    from provisa.compiler.write_admission import _target

    target = _target(write)[0]  # pyright: ignore[reportArgumentType]
    tid = _table_id_for_node(target, gov_ctx) if _bare_name(target) else None
    if tid is not None:  # None: named in full, or refused by admission
        _name_in_full(target, tid, gov_ctx, aliased=not isinstance(write, exp.Insert))


def rule_in_full(rule: Rule, gov_ctx: GovernanceContext) -> Rule:  # REQ-039
    """A copy of ``rule``, an administrator's, as it is put into a statement: each registered table
    it reads by its bare name is named in full, so it is never read for a CTE or a temporary
    table of the role's; a bare name the role's model does not hold is marked
    (:data:`RULE_NAME`), and the statement refused where the role defines it."""
    named = rule.copy()
    for tbl in list(named.find_all(exp.Table)):
        if not _bare_name(tbl) or names_a_cte_in_scope(tbl) or UNRESOLVED in tbl.meta:
            # REQ-1366: a table the rule names no one registered table by -- an action's own
            # relation among them, which has no name in full -- is refused by that name
            # (rls.refuse_unresolved_tables), never named here.
            continue
        tid = gov_ctx.table_map.get(tbl.name)
        if tid is None:
            tbl.meta[RULE_NAME] = True
        else:
            _name_in_full(tbl, tid, gov_ctx)
    return named


def flatten_leftmost_join_groups(tree: exp.Expr) -> None:  # REQ-039
    """Unwrap, in place, an unaliased parenthesised join group that is a SELECT's first FROM item
    -- recursively, the group's own leftmost item -- into that SELECT's FROM and joins, in order.
    Joins associate left to right, so ``((a JOIN b ON ..) LEFT JOIN c ON ..)`` (the form BI tools
    write) is ``a JOIN b ON .. LEFT JOIN c ON ..``, and its relations are governed as any other.
    A group elsewhere -- the right side of a join, or under an alias -- is left as it is
    (:func:`parenthesised_join_tables` refuses it)."""
    for frm in list(tree.find_all(exp.From)):
        select = frm.parent
        if not isinstance(select, exp.Select):
            continue
        while True:
            group = frm.this
            if (
                not isinstance(group, exp.Subquery)
                # a derived table's query; a nested group's parentheses are a Subquery (a Query)
                or (isinstance(group.this, exp.Query) and not isinstance(group.this, exp.Subquery))
                or {k for k, v in group.args.items() if v} - {"this", "joins"}
            ):
                break
            inner = group.this
            joins = [
                *(inner.args.get("joins") or []),
                *(group.args.get("joins") or []),
                *(select.args.get("joins") or []),
            ]
            inner.set("joins", None)
            frm.set("this", inner)
            select.set("joins", joins)


def parenthesised_join_tables(  # REQ-039
    tree: exp.Expr, gov_ctx: GovernanceContext
) -> list[exp.Table]:
    """The first registered relation of each parenthesised FROM item that is no query and that
    :func:`flatten_leftmost_join_groups` leaves -- a group on the right side of a join, ``a JOIN
    (bank.customer CROSS JOIN v) ON ..``, or one under an alias, ``(bank.customer) x``. Neither the
    column checks nor this stage see a relation inside one, so its hidden columns, masks and row
    rules would go unapplied: it is refused until every registered-relation reference is governed
    by construction. A table of a query nested in the group, or a CTE, is not the group's own."""
    found: list[exp.Table] = []
    for group in tree.find_all(exp.Subquery):
        if isinstance(group.this, exp.Query):
            continue
        for tbl in group.find_all(exp.Table):
            if _within_query(tbl, group) or _table_id_for_node(tbl, gov_ctx) is None:
                continue
            found.append(tbl)
            break
    return found


def parenthesised_join_message(tbl: exp.Table) -> str:
    return (
        f"Relation {tbl.sql(dialect='postgres')!r} is in a parenthesised join group, which is "
        "not supported: write the join without the parentheses"
    )


def _within_query(node: exp.Expr, stop: exp.Expr) -> bool:
    """Whether a query lies between ``node`` and its ancestor ``stop``: ``node`` is that query's
    own, not ``stop``'s."""
    cur = node.parent
    while cur is not None and cur is not stop:
        if isinstance(cur, exp.Query):
            return True
        cur = cur.parent
    return False


def _get_tables_from_select(
    select_node: exp.Select,
    gov_ctx: GovernanceContext,
) -> list[tuple[exp.Table, int | None]]:
    """Return (table_node, table_id) for each direct table in FROM/JOINs.

    Does NOT recurse into subqueries — inner tables inside UNION ALL / derived
    tables are governed when their own SELECT node is visited.
    """

    results: list[tuple[exp.Table, int | None]] = []
    from_clause = select_node.args.get("from_") or select_node.args.get("from")
    for item in [*([from_clause] if from_clause else []), *(select_node.args.get("joins") or [])]:
        # A subquery is not walked into: each SELECT of a statement is asked for its tables, so
        # walking the ones it holds reads a nested statement again at every level.
        for node in item.walk(prune=lambda n: isinstance(n, exp.Subquery)):
            if isinstance(node, exp.Table):
                results.append((node, _table_id_for_node(node, gov_ctx)))
    return results


def _alias_for(table_node: exp.Table) -> str:
    """Return alias or table name for a table node."""
    return table_node.alias or table_node.name


# --------------------------------------------------------------------------- #
# Core governance transformer                                                 #
# --------------------------------------------------------------------------- #


#: Marks an expression governance put in a column's place (a mask, or NULL for a hidden column),
#: so a later pass over the same statement does not govern what is inside it again.
_GOVERNED = trusted_mark("provisa_governed")  # REQ-039: keyed, as every trusted mark is

#: The meta key a governed relation's derived table carries its :class:`_Relation` under.
_RELATION = trusted_mark("provisa_relation")  # REQ-039

#: The meta key of a reference bound to a governed relation's column: the :class:`_Relation` and the
#: name it exposes the column under. A reference is bound once (:func:`_bind_references`); every
#: later pass reads what was found then.
_BOUND = trusted_mark("provisa_bound")  # REQ-039
#: On the ``(c).*`` that :func:`bind_fields` wrote for ``c.*``.
_STAR_OF_FIELDS = trusted_mark("provisa_star_of_fields")  # REQ-039
#: On the ``(t.c).f`` that :func:`bind_fields` wrote for ``t.c.f``.
_FIELD_OF = trusted_mark("provisa_field_of")  # REQ-039


@dataclass(frozen=True)
class _Relation:  # REQ-039
    """What a governed relation exposes: each column by the name it is exposed under, with its
    physical name, in the table's order; which of them the reader is not served (exposed only
    inside a view body); each column carried as its real value, by its internal name; and each
    registered column's type, by its physical name. ``columns`` is every column the relation
    exposes, those it does not project because the statement reads none of them included
    (:func:`_columns_read`): a name is judged by it, never by what is projected."""

    tid: int
    alias: str
    columns: list[tuple[str, str]]
    hidden: frozenset[str] = frozenset()
    keys: dict[str, str] = field(default_factory=dict)
    types: dict[str, str] = field(default_factory=dict)
    #: The names the table's other columns, which the relation does not expose, are published under:
    #: each is that column's, never one the relation exposes with it for a physical name.
    withheld: frozenset[str] = frozenset()

    def withholds(self, name: str, quoted: bool) -> bool:
        """Whether a reference written ``name`` names a column the relation does not expose."""
        if quoted:
            return name in self.withheld
        return any(w.lower() == name.lower() for w in self.withheld)

    def __deepcopy__(self, memo: dict[int, Any]) -> _Relation:
        """Itself (REQ-2403): nothing writes to it once built, and a copy of a statement copies
        what its nodes carry, every column of each table it reads."""
        return self

    @cached_property
    def physical(self) -> dict[str, str]:
        """Each exposed name's physical name: the first column's, of two the statement's own column
        list gives one name, as DuckDB reads it. PostgreSQL refuses such a reference (42702)."""
        return dict(reversed(self.columns))

    @cached_property
    def _places(self) -> _Places:
        return _Places(self.columns)

    def exposed(self, name: str, quoted: bool, gov_ctx: GovernanceContext) -> str | None:
        """The exposed name of the column a reference reads as ``name``: by its exposed name as
        PostgreSQL folds an unquoted one, its published name or its physical name, else its name by
        the SQL convention. A published name is that column's alone, never another's physical name. None when the relation exposes no
        such column."""
        found = self._places.exposed(name, quoted)
        if found is None and self.withholds(name, quoted):
            return None
        if found is None:
            published = name.lower() in gov_ctx.published.get(self.tid, {})
            physical = read_name(gov_ctx, self.tid, name)
            found = self._places.stored(name, quoted, physical, published)
        return None if found is None else self.columns[found][0]


def _relation(node: exp.Expr | None) -> _Relation | None:  # pyright: ignore[reportPrivateImportUsage]
    return None if node is None else node.meta.get(_RELATION)


def _key_name(physical: str) -> str:
    return f"{KEY_MARK}{physical}"


def _source_column(gov_ctx: GovernanceContext, tid: int, physical: str, alias: str) -> exp.Column:
    """The column ``physical`` of table ``tid`` read of the table itself, under ``alias``: by the
    name the table holds it under, bound already (:data:`RULE_NAME_AS_JUDGED`), so no later step
    reads the name as one another column is published under."""
    from provisa.compiler.naming import apply_sql_name

    name = apply_sql_name(physical) if tid in gov_ctx.materialized else physical
    column = exp.column(name, table=alias, quoted=True)
    column.meta[RULE_NAME_AS_JUDGED] = True
    return column


def _key_identifier(name: str) -> exp.Identifier:
    """A reference to the carried key ``name``, marked as governance's own: what tells it from a
    name a statement writes is the mark on the tree, never the name (:func:`_refuse_unserved`)."""
    identifier = exp.Identifier(this=name, quoted=True)
    identifier.meta[OWN_IDENTIFIER] = True
    return identifier


def _masked(gov_ctx: GovernanceContext, tid: int, physical: str) -> bool:
    entry = gov_ctx.masking_rules.get((tid, physical))
    return entry is not None and not _is_fake(entry[0])


def _served(gov_ctx: GovernanceContext, tid: int, physical: str) -> bool:
    vis = gov_ctx.visible_columns.get(tid)
    return vis is None or physical in vis


def _parameters_named(
    tbl: exp.Table, alias: str, tid: int, gov_ctx: GovernanceContext
) -> list[str]:  # REQ-039, REQ-2099, REQ-2100
    """The parameter columns of table ``tid`` the statement holding ``tbl`` names, under ``alias``
    or unqualified, and the role is served. A parameter is no column of the rows, so a statement
    that does not name one never has it from ``*``; one it names outside its WHERE conjuncts (a
    join on the words a search ran for, a read of an attached code table) is read through the
    relation, and one that is extracted is taken back out (``nf_extractor``)."""
    parameters = gov_ctx.parameter_columns.get(tid)
    if not parameters:
        return []
    alias_folded = folded(alias)
    named = {
        c.name.lower()
        for c in tbl.root().find_all(exp.Column)
        if not c.table or folded(c.table) == alias_folded
    }
    return [name for name, _ in parameters if name.lower() in named and _served(gov_ctx, tid, name)]


def _pass_up_chain(source: exp.Expr, name: str) -> None:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039
    """Give each SELECT of the chain under a governed relation (the faked, kept and member
    projections, REQ-1494/1942/1620) the column ``name`` of what it reads, IN PLACE, so the
    relation can read it: those projections give the table's registered columns alone."""
    while isinstance(source, exp.Subquery) and isinstance(source.this, exp.Select):
        level = source.this
        source = level.args["from_"].this
        level.select(
            exp.alias_(
                exp.column(name, table=source.alias_or_name or None, quoted=True), name, quoted=True
            ),
            copy=False,
        )


def _columns_read(
    tbl: exp.Table,
    alias: str,
    tid: int,
    columns: list[tuple[str, str]],
    reads: StatementReads,
    gov_ctx: GovernanceContext,
) -> set[str] | None:  # REQ-039, REQ-2403
    """The physical names of the ``columns`` (exposed name, physical name) of the governed
    relation about to take the place of ``tbl``, read under ``alias``, that its statement may
    read; None when it may read them all (a star, a whole row, a NATURAL join).

    Judged as the prune that ends governance judges it (governed_relation.keep_each_read), on the
    statement before its names are bound, so by every name :meth:`_Relation.exposed` finds a
    column by, in any letter case: each column the statement reads is always here. That prune also
    counts an unqualified name inside another relation's chain, which reads that chain's own
    column: one named only there is not here."""
    from provisa.compiler.naming import apply_sql_name

    named = names_read_of(tbl, alias, [out for out, _ in columns], reads)
    if named is None:
        return None
    named |= {read_name(gov_ctx, tid, name).lower() for name in named}
    return {
        physical
        for out, physical in columns
        if out.lower() in named
        or physical.lower() in named
        or apply_sql_name(physical).lower() in named
    }


def _governed_relation(
    tbl: exp.Table,
    tid: int,
    gov_ctx: GovernanceContext,
    *,
    view_body: bool = False,
    keys: set[str] | frozenset[str] = frozenset(),
    reads: StatementReads | None = None,
) -> exp.Subquery:  # REQ-039, REQ-040, REQ-603, REQ-1494, REQ-1620, REQ-1942
    """Put the role's governed relation of ``tbl`` in its place, under the alias the statement
    gave it (or its own name): a derived table exposing only the columns the role is served, each
    masked as the role's masks say, with the role's row rule applied to the real values. A column
    the role is not served is not in it, so no reference anywhere can read it.

    It is the last stage of one chain on the base table: the faked projection (REQ-1494), the
    kept-mutation overlay (REQ-1942) and the member projection (REQ-1620) each apply the row rule
    and keep every column; this stage keeps the served ones and masks them.

    ``view_body``: ``tbl`` is read inside an administrator's view body, whose clauses may use a
    column hidden from the reader (REQ-039): every column is exposed, masked, and the body's
    select lists are judged afterwards (:func:`_judge_view_selects`). ``keys``: the columns the
    statement reads the real value of in an approved join (REQ-603) or as a write's key, carried
    under their internal names (:data:`KEY_MARK`), which no star, whole-row read, NATURAL or USING
    join ever includes. ``reads``: what the statement reads, where only the columns it reads are
    to be projected (:func:`_columns_read`); None projects them all."""
    alias = _alias_for(tbl)
    given = tbl.args.get("alias")
    renamed = list(given.args.get("columns") or []) if given is not None else []
    # What the statement hangs on the table hangs on its relation, never on the copy inside.
    attached = {k: tbl.args.pop(k, None) for k in _HUNG_ON}
    stand = tbl.copy()
    tbl.args.update(attached)  # still the statement's until the relation takes its place
    stand.set("alias", None)
    # Under governance's own name at every level of the chain, never the statement's.
    stand.set("alias", _table_alias(SOURCE_NAME))
    # The holder and its copy of the table are this relation's own: built uncopied.
    holder = exp.select("*", copy=False).from_(stand, copy=False)
    stand = holder.args["from_"].this

    members = _differing_members(tid, gov_ctx)
    carried = None if members is None else _member_carried(tid, members, gov_ctx, SOURCE_NAME)
    current: exp.Subquery | None = None
    if tid in gov_ctx.fake_columns:
        current = _project_faked(stand, tid, gov_ctx, carried)
    if tid in gov_ctx.kept:
        current = _project_kept(stand, current, tid, gov_ctx, members)
    if members is not None:
        current = _project_members(stand, current, tid, members, gov_ctx, carried)
    source = holder.args["from_"].this

    projections: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    columns: list[tuple[str, str]] = []
    hidden: set[str] = set()
    withheld: set[str] = set()
    types = dict(gov_ctx.all_columns.get(tid, []))
    computed_as: dict[str, exp.Expr] = {}  # pyright: ignore[reportPrivateImportUsage]

    def held(physical: str) -> exp.Column:
        """The column ``physical`` of what the relation reads: the table, or the level of the
        chain below, which gives each column by its physical name."""
        if current is None:
            return _source_column(gov_ctx, tid, physical, SOURCE_NAME)
        return exp.column(physical, table=SOURCE_NAME, quoted=True)

    def read_as(physical: str) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
        """The column ``physical`` as the role reads it, what a computed column of the table is
        computed from (REQ-2378); None for one the relation does not expose."""
        if physical in computed_as:
            return computed_as[physical]
        if physical not in types or not (view_body or _served(gov_ctx, tid, physical)):
            return None
        # A column registered at a path in its document is read by its own name: a source whose
        # connector resolves the path holds it so (Trino's live MongoDB catalog holds the
        # document instead, and the routed statement reads the path there,
        # sql_rewrite.read_document_paths); a SQL database's table is read as it stores it
        # (_read_stored), the path extracted from its JSON column.
        value = held(physical)
        entry = gov_ctx.masking_rules.get((tid, physical))
        if entry is None or _is_fake(entry[0]):
            return value
        rule, mask_type = entry
        return mask_expression(rule, value, mask_type)

    names = iter(renamed)
    names_own = _statement_reads(gov_ctx, tid)
    for physical, _dtype in gov_ctx.all_columns.get(tid, []):
        served = _served(gov_ctx, tid, physical)
        out = _published_as(gov_ctx, tid, physical)
        if not served and not view_body:
            if out == physical or out.lower() in names_own:
                withheld.add(out)
            continue
        as_named = next(names, None)
        if as_named is not None:
            out = as_named.name if as_named.quoted else as_named.name.lower()
        columns.append((out, physical))
        if not served:
            hidden.add(physical)
    plain = len(columns)
    computed_values: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for name, expression in _computed_named(tbl, alias, tid, gov_ctx):
        computed = _computed_value(expression, read_as, hidden, tid, name, view_body)
        if computed is None:
            continue
        value, unserved = computed
        as_named = next(names, None)
        out = _published_as(gov_ctx, tid, name)
        if as_named is not None:
            out = as_named.name if as_named.quoted else as_named.name.lower()
        computed_values.append(value)
        columns.append((out, name))
        computed_as[name] = value
        if unserved:
            hidden.add(name)
    if renamed:
        _displace_hidden(columns, hidden)
    # REQ-2403: only the columns the statement reads are built. The first is always: a relation
    # nothing of which is read (``count(*)``) keeps it (governed_relation.keep_read).
    read = (
        None if reads is None else _columns_read(tbl, alias, tid, columns[:plain], reads, gov_ctx)
    )
    for i, (out, physical) in enumerate(columns[:plain]):
        if read is None or i == 0 or physical in read:
            value = read_as(physical)
            assert value is not None  # each of ``columns`` is exposed
            projections.append(exp.alias_(value, out, quoted=True, copy=False))
    for value, (out, _name) in zip(computed_values, columns[plain:], strict=True):
        projections.append(exp.alias_(value, out, quoted=True, copy=False))
    extra = list(names)
    if extra:
        raise ValueError(
            f'table "{alias}" has {len(columns)} columns available but '
            f"{len(columns) + len(extra)} columns specified"
        )
    if not columns:
        # Nothing of the table is served to the role: refused as a named hidden column is (V003),
        # never a relation with no columns.
        raise PermissionError(f"no column of {alias} is visible to this role")
    taken = {out.lower() for out, _ in columns}
    for name in _parameters_named(tbl, alias, tid, gov_ctx):
        if name.lower() in taken:
            continue  # a name a column is read by stays that column's (ctx.parameter_names)
        projections.append(
            exp.alias_(
                exp.column(name, table=SOURCE_NAME, quoted=True), name, quoted=True, copy=False
            )
        )
        columns.append((name, name))
        _pass_up_chain(source, name)
    carried_keys: dict[str, str] = {}
    for physical in sorted(keys):
        differs = members is not None and physical in members
        real = (
            exp.column(f"__real_{physical}", table=SOURCE_NAME, quoted=True)
            if differs
            else held(physical)
        )
        carried_keys[physical] = _key_name(physical)
        projections.append(exp.alias_(real, _key_name(physical), quoted=True, copy=False))
    # Every projection and the SELECT were built here, for this relation alone: the builders
    # take them as they are, uncopied (``source`` is never copied by ``from_``). A value kept in
    # ``computed_as`` is read again only through ``projected``, which copies it.
    body = exp.select(*projections, copy=False).from_(source, copy=False)
    if current is None:
        row_filter = _row_filter(gov_ctx, tid, SOURCE_NAME)
        if row_filter is not None:
            body = body.where(row_filter)
    relation = exp.Subquery(this=body, alias=given.copy() if given is not None else None)
    if relation.args.get("alias") is None:
        relation.set("alias", exp.TableAlias(this=tbl.this.copy()))
    relation.args["alias"].set("columns", None)
    for k, v in attached.items():
        if v:
            relation.set(k, v)
    relation.meta[_GOVERNED] = True
    relation.meta[_RELATION] = _Relation(
        tid,
        _folded(relation.args["alias"].this),
        columns,
        frozenset(hidden),
        carried_keys,
        types,
        frozenset(w for w in withheld if w.lower() not in taken),
    )
    if tid in gov_ctx.stored_paths:
        _read_stored(relation.this, tbl, tid, gov_ctx)
    tbl.replace(relation)
    return relation


def _displace_hidden(columns: list[tuple[str, str]], hidden: set[str]) -> None:  # REQ-039
    """Name each hidden column anew, IN PLACE, that a view body's own column list leaves under the
    name of another: what reads the name reads the served one."""
    taken = {out.lower() for out, physical in columns if physical not in hidden}
    for i, (out, physical) in enumerate(columns):
        if physical not in hidden:
            continue
        name, n = out, 1
        while name.lower() in taken:
            name = f"{physical}_{n}"
            n += 1
        taken.add(name.lower())
        columns[i] = (name, physical)


def _computed_named(
    tbl: exp.Table, alias: str, tid: int, gov_ctx: GovernanceContext
) -> list[tuple[str, exp.Expr]]:  # pyright: ignore[reportPrivateImportUsage]  # REQ-2378
    """The computed columns of table ``tid`` the statement holding ``tbl`` reads: each it names,
    under ``alias`` or unqualified, or every one where it reads a star (``*``, ``alias.*``). One it
    does not read is not projected, so it is neither computed nor judged where it is computed
    (transpiler.computed_pushdown)."""
    computed = gov_ctx.computed_columns.get(tid)
    if not computed:
        return []
    root = tbl.root()
    if any(not isinstance(star.parent, exp.Count) for star in root.find_all(exp.Star)):
        return computed
    alias_folded = folded(alias)
    named = {
        c.name.lower()
        for c in root.find_all(exp.Column)
        if not c.table or folded(c.table) == alias_folded
    }
    return [(name, tree) for name, tree in computed if name.lower() in named]


def _computed_value(
    expression: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    read_as: Callable[[str], exp.Expr | None],  # pyright: ignore[reportPrivateImportUsage]
    hidden: set[str],
    tid: int,
    name: str,
    view_body: bool,
) -> tuple[exp.Expr, bool] | None:  # pyright: ignore[reportPrivateImportUsage]  # REQ-2378
    """Computed column ``name`` of table ``tid`` as its governed relation projects it: its
    ``expression`` over each input's value as the role reads it (``read_as``, masked where the
    input is), marked (transpiler.computed_pushdown) for the router and EXPLAIN, and whether the
    reader is not served it (an input is hidden, read only inside a view body). None where an
    input is not in the relation: the role is not served it, outside a view body."""
    from provisa.compiler.computed_expand import projected
    from provisa.transpiler.computed_pushdown import mark

    value = projected(expression, read_as)
    if value is None:
        return None
    unserved = any(c.name in hidden for c in expression.find_all(exp.Column))
    if unserved and not view_body:
        return None
    return mark(value, tid, name), unserved


def _read_stored(body: exp.Expr, tbl: exp.Table, tid: int, gov_ctx: GovernanceContext) -> None:  # pyright: ignore[reportPrivateImportUsage]  # REQ-151, REQ-152
    """Each read of ``tbl`` inside ``body`` -- the governed relation of a table on a SQL database
    holding a column at a path in a JSON column -- as the table its source stores, IN PLACE: a
    derived table under the same alias exposing every column by its name, a path column as the
    extraction from its JSON column (PostgreSQL's ``->``/``->>``; the engine's transpile writes
    its own).

    It exposes each column by its stored name: the one every level above reads the table by
    (:func:`_source_column`), and the one a read of the table inside the rule's subquery, under
    the rule's alias, was judged by (REQ-263, ``_stored``). The row rule over the row's own read
    (under :data:`SOURCE_NAME`) may name a column by any of its names, which the lowering resolves
    on the table alone, so each is named here as the derived table exposes it."""
    paths = gov_ctx.stored_paths[tid]
    for node in [t for t in body.find_all(exp.Table) if _same_table(t, tbl)]:
        alias = _alias_for(node)
        holder = node.find_ancestor(exp.Select) if alias == SOURCE_NAME else None
        if holder is not None:
            _name_as_stored(holder, alias, tid, gov_ctx)
        stored: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
        for physical, _ in gov_ctx.all_columns.get(tid, []):
            if physical in paths:
                source, keys = paths[physical]
                read_from = _source_column(gov_ctx, tid, source, alias)
                stored.append(exp.alias_(_extracted(read_from, keys), physical, quoted=True))
            else:
                stored.append(_source_column(gov_ctx, tid, physical, alias))
        read = exp.select(*stored).from_(_plain(node, alias))
        node.replace(_derived(read, alias))


def _same_table(node: exp.Table, tbl: exp.Table) -> bool:
    """Whether ``node`` names the relation ``tbl`` names, whatever alias either carries."""
    return all(node.args.get(k) == tbl.args.get(k) for k in ("this", "db", "catalog"))


def _extracted(column: exp.Column, keys: list[str]) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-151
    """The value at ``keys`` in the JSON ``column``, as text: ``->`` to each inner key and ``->>``
    at the last, as PostgreSQL reads it."""
    value: exp.Expr = column  # pyright: ignore[reportPrivateImportUsage]
    for i, key in enumerate(keys):
        path = exp.JSONPath(expressions=[exp.JSONPathRoot(), exp.JSONPathKey(this=key)])
        kind = exp.JSONExtractScalar if i == len(keys) - 1 else exp.JSONExtract
        value = kind(this=value, expression=path, only_json_types=True)
    return value


def _folded(identifier: exp.Identifier | None) -> str:
    if identifier is None:
        return ""
    return folded_identifier(identifier)


#: What the statement hangs on a FROM item's own node: the JOINs after it that the parser nests
#: there (``a JOIN b JOIN c ON .. ON ..`` hangs ``c`` on ``b``, an UPDATE's ``FROM b JOIN c`` too),
#: its LATERAL views and its PIVOT.
_HUNG_ON = ("joins", "laterals", "pivots")


def _inside_governed(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` is inside a governed relation, or anything else governance itself put in.
    What the statement hangs on a governed relation (:data:`_HUNG_ON`), and the TABLESAMPLE it
    gives the table the relation reads, are the statement's own."""
    below, parent = node, node.parent
    sampled = False  # in the table's TABLESAMPLE: the statement's, up to the whole relation
    while parent is not None:
        if below.arg_key == "sample" and parent.alias == SOURCE_NAME:
            sampled = True
        if parent.meta.get(_GOVERNED):
            if sampled:
                sampled = _relation(parent) is None
            elif not (isinstance(parent, exp.Subquery) and below.arg_key in _HUNG_ON):
                return True
        below, parent = parent, parent.parent
    return False


def as_governed_inside(node: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039
    """A copy of ``node``, taken out of its statement, that stays governance's own where it was
    inside what governance put in."""
    taken = node.copy()
    if _inside_governed(node):
        taken.meta[_GOVERNED] = True
    return taken


def as_governance_own(node: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039, REQ-263
    """``node``, marked in place as what governance itself put in: a row rule admission puts in a
    write's WHERE reads its tables as its author defined them, as a read's rule does inside its
    governed relation, never through the writer's own row rules and masks on them."""
    node.meta[_GOVERNED] = True
    return node


def _in_view_body(node: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``node`` is inside an administrator's view body, marked where it was expanded
    (``view_expand.VIEW_MARK``), which no statement a role writes can name."""
    from provisa.compiler.view_expand import marked_view

    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Subquery) and marked_view(parent.alias) is not None:
            return True
        parent = parent.parent
    return False


def _approved_keys(
    tree: exp.Expr,
    gov_ctx: GovernanceContext,  # pyright: ignore[reportPrivateImportUsage]
) -> tuple[dict[int, set[str]], list[tuple[exp.Column, exp.Table, str]]]:  # REQ-603
    """The columns whose real value an approved join of the statement reads and the relation
    would not otherwise expose as it is (hidden, masked, or read differently by a meta-role's
    members): per table node, its physical names; and each such reference with its table."""
    needed: dict[int, set[str]] = {}
    refs: list[tuple[exp.Column, exp.Table, str]] = []
    if not gov_ctx.join_keys:
        return needed, refs
    for col in list(tree.find_all(exp.Column)):
        if not col.table or _inside_governed(col) or not approved_join_key(col, gov_ctx):
            continue
        select = col.find_ancestor(exp.Select)
        found = _table_node_in_scope(col.table, select, gov_ctx) if select is not None else None
        if found is None:
            continue
        tbl, tid = found
        physical = key_name(gov_ctx, tid, col.name)
        members = _differing_members(tid, gov_ctx) or []
        if (
            _served(gov_ctx, tid, physical)
            and not _masked(gov_ctx, tid, physical)
            and physical not in members
        ):
            continue  # the relation serves its real value as it is
        needed.setdefault(id(tbl), set()).add(physical)
        refs.append((col, tbl, physical))
    return needed, refs


def _table_node_in_scope(
    alias: str, select: exp.Select, gov_ctx: GovernanceContext
) -> tuple[exp.Table, int] | None:
    """The registered table node ``alias`` names where ``select`` reads it (as
    :func:`_table_in_scope`), with its id."""
    scope: exp.Expr | None = select  # pyright: ignore[reportPrivateImportUsage]
    while scope is not None:
        if isinstance(scope, exp.Select):
            for tbl, tid in _get_tables_from_select(scope, gov_ctx):
                if _alias_for(tbl) == alias and tid is not None:
                    return tbl, tid
        scope = scope.parent
    return None


def _govern_relations(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    *,
    only_read: bool = False,
) -> None:  # REQ-039
    """Replace, IN PLACE, every reference to a registered relation anywhere in ``tree`` -- a
    parenthesised join, a subquery, a CTE body, a LATERAL item, a set-operation branch, a write's
    FROM or USING -- with the role's governed relation, alias kept. Not replaced: a CTE reference,
    a table inside what governance itself put in (a row rule, a mask, a projection), and the
    table a write writes (``_govern_write`` governs it). ``only_read``: each relation projects
    only the columns ``tree`` reads of it (REQ-2403), where ``tree`` is the whole statement."""
    needed, refs = _approved_keys(tree, gov_ctx)
    reads = StatementReads(tree) if only_read else None
    # A table inside another's clauses (a query in its TABLESAMPLE) comes first: the relation
    # that takes the other's place holds a copy of them.
    for tbl in reversed(list(tree.find_all(exp.Table))):
        if _inside_governed(tbl) or names_a_cte_in_scope(tbl) or is_write_target(tbl):
            continue
        tid = _table_id_for_node(tbl, gov_ctx)
        if tid is None:
            continue
        _governed_relation(
            tbl,
            tid,
            gov_ctx,
            view_body=_in_view_body(tbl),
            keys=needed.get(id(tbl), set()),
            reads=reads,
        )
    for col, _tbl, physical in refs:
        # The approved join reads the real key the relation carries under its internal name.
        col.set("this", _key_identifier(_key_name(physical)))
        col.meta[_GOVERNED] = True


def _from_items(select: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """The FROM items of ``select`` (a SELECT, or a write's FROM/USING), a parenthesised join's
    items included."""
    items: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    pending: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    from_ = select.args.get("from_")
    if from_ is not None:
        pending.append(from_.this)
    pending.extend(j.this for j in select.args.get("joins") or [])
    pending.extend(select.args.get("using") or [])
    while pending:
        item = pending.pop(0)
        items.append(item)
        pending[:0] = [j.this for j in item.args.get("joins") or []]
        if isinstance(item, exp.Subquery) and not isinstance(item.this, exp.Query):
            pending.insert(0, item.this)  # a parenthesised join: its items, not one relation
    return items


def _items_shown(select: exp.Select, node: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """The FROM items of ``select`` that ``node``, which stands in it, may read
    (``cte_utils.shown_to``); for ``select`` itself, those its ``*`` stands for."""
    return [item for item in _from_items(select) if shown_to(item, node)]


def _alias_of(item: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The name a FROM item is read by, folded."""
    alias = item.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.this is not None:
        return _folded(alias.this)
    return _folded(item.this) if isinstance(item.args.get("this"), exp.Identifier) else ""


class _Scope(NamedTuple):  # REQ-039
    """One SELECT around a reference: its FROM items the reference may read, as PostgreSQL shows
    them to it, and those beside them it may not (a derived table does not see the items it stands
    among unless it is LATERAL, and then those before it; a CTE's body sees none of its SELECT's)."""

    select: exp.Select
    seen: list[exp.Expr]  # pyright: ignore[reportPrivateImportUsage]
    beside: list[exp.Expr]  # pyright: ignore[reportPrivateImportUsage]


def _scopes(node: exp.Expr) -> list[_Scope]:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039
    """The scopes around ``node``, nearest first: for one inside a write, those inside it, as a
    write reads nothing of the statement it stands in."""
    scopes: list[_Scope] = []
    left_by: dict[int, exp.Expr] = {}  # pyright: ignore[reportPrivateImportUsage]
    below, parent = node, node.parent
    while parent is not None and not isinstance(parent, _WRITES):
        if isinstance(parent, exp.Select):
            items = _items_shown(parent, node)
            within = None  # the item ``node`` is in; not what the statement hangs on one
            in_from = below.arg_key in ("from_", "joins")
            for i, item in enumerate(items if in_from else ()):
                child = left_by.get(id(item))
                group = isinstance(item, exp.Subquery) and not isinstance(item.this, exp.Query)
                if child is not None and child.arg_key not in _HUNG_ON and not group:
                    within = i
            if below.arg_key == "with_":
                scopes.append(_Scope(parent, [], items))
            elif within is None:
                scopes.append(_Scope(parent, items, []))
            elif not scopes or isinstance(items[within], exp.Lateral):
                # A function's arguments see the items before it too.
                scopes.append(_Scope(parent, items[:within], items[within + 1 :]))
            else:
                scopes.append(_Scope(parent, [], items[:within] + items[within + 1 :]))
        left_by[id(parent)] = below
        below, parent = parent, parent.parent
    return scopes


_WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Merge)
#: The names a registered table's columns go by, in lower case; None for any other table.
_NamesOf = Callable[[exp.Table], "set[str] | None"]


def _item_columns(item: exp.Expr, names_of: _NamesOf | None = None) -> Columns:  # pyright: ignore[reportPrivateImportUsage]
    """The columns a ``*`` gives of a FROM item, in order, each by every name, in lower case, an
    engine may give it. ``names_of``: where the statement still reads its registered tables
    themselves, every name each of their columns goes by, in no order."""
    relation = _relation(item)
    if relation is not None:
        shown = (out for out, physical in relation.columns if physical not in relation.hidden)
        return _named_so(*shown)
    listed = [name.lower() for name in item.alias_column_names]
    of = item.this if isinstance(item, exp.Lateral) else item
    if isinstance(of, exp.Values) or (
        isinstance(of, exp.Subquery) and isinstance(of.this, (exp.Query, exp.Values))
    ):
        return _under(_query_columns(of, names_of), listed, names_of)
    if isinstance(of, exp.Subquery):
        return UNKNOWN.under(listed)  # a join in parentheses, under a name of its own
    if not isinstance(of, exp.Table) or not isinstance(of.this, exp.Identifier):
        return _function_columns(item).under(listed)
    cte = cte_in_scope(of)
    if cte is not None:
        first = [name.lower() for name in cte.alias_column_names]
        given = _under(_query_columns(cte.this, names_of), first, names_of)
        return _under(given, listed, names_of)
    held = None if names_of is None else names_of(of)
    return _under(UNKNOWN if held is None else _named_so(*held), listed, names_of)


def _under(given: Columns, listed: list[str], names_of: _NamesOf | None) -> Columns:
    """``given``, its first columns named as ``listed``; of ``names_of``, which has no order, which
    those are is not known."""
    return given.under(listed) if names_of is None or not listed else UNKNOWN.under(listed)


def _named_so(*names: str, whole: bool = True) -> Columns:
    """Columns that each have one name. ``whole``: there are no others."""
    return Columns(tuple(frozenset({name.lower()}) for name in names), whole)


def _function_columns(item: exp.Expr) -> Columns:  # pyright: ignore[reportPrivateImportUsage]
    """The columns of a function in FROM whose alias lists none. One whose arguments may be rows is
    not known to have no others: PostgreSQL gives each of a row's fields."""
    of = item.this if isinstance(item, (exp.Table, exp.Lateral)) else item
    if isinstance(of, exp.Table):
        of = of.this
    if names_its_column(item):
        numbered = any(n.args.get(k) for n in (item, of) for k in ("ordinality", "offset"))
        if isinstance(of, exp.GenerateSeries):
            return Columns((frozenset({_alias_of(item), "generate_series"}),), not numbered)
        held = of.expressions[0]
        scalars = isinstance(held, exp.Array) and all(
            isinstance(e, exp.Literal) for e in held.expressions
        )
        return Columns((frozenset({_alias_of(item), "unnest"}),), scalars and not numbered)
    if isinstance(of, (exp.Func, exp.Anonymous)):
        return _named_so(*RECORD_FUNCTION_COLUMNS.get(pg_call_name(of), ()), whole=False)
    return UNKNOWN


def _items_starred(select: exp.Expr, star: exp.Expr) -> list[exp.Expr] | None:  # pyright: ignore[reportPrivateImportUsage]
    """The FROM items of ``select`` its item ``star`` stands for the columns of; None where they
    are not known: a form that picks columns, the fields of a column, or an item of a statement
    around ``select``."""
    if not isinstance(select, exp.Select) or not isinstance(star, (exp.Star, exp.Column)):
        return None
    form = star if isinstance(star, exp.Star) else star.this
    if form.args.get("ilike"):
        return None
    of = _folded(star.args.get("table")) if isinstance(star, exp.Column) else ""
    covered = [i for i in _items_shown(select, select) if not of or _alias_of(i) == of]
    return None if of and not covered else covered


def _query_columns(query: exp.Expr, names_of: _NamesOf | None = None) -> Columns:  # pyright: ignore[reportPrivateImportUsage]
    """The output columns of ``query`` (see :func:`_item_columns`), a write's what it returns."""
    joined = False
    while isinstance(query, exp.Subquery):
        joined = joined or bool(query.args.get("joins"))
        query = query.this
    if isinstance(query, exp.SetOperation):
        given = _query_columns(query.this, names_of)
        if query.args.get("by_name"):
            other = _query_columns(query.expression, names_of)
            more = tuple(n for n in other.named if n not in given.named)
            given = Columns(given.named + more, given.whole and other.whole)
    elif isinstance(query, exp.Values):
        width = len(query.expressions[0].expressions)
        given = Columns(tuple(frozenset({f"column{i + 1}", f"col{i}"}) for i in range(width)), True)
    elif isinstance(query, (exp.Select, *_WRITES)):
        returned = query if isinstance(query, exp.Select) else query.args.get("returning")
        outputs = [] if returned is None else returned.expressions
        each = [_output_columns(query, output, names_of) for output in outputs]
        named = sum((e.named for e in each), ())
        # DuckDB gives the later of two columns of one name another.
        alone = len(frozenset().union(*named)) == sum(map(len, named))
        given = Columns(named, alone and all(e.whole for e in each))
    else:
        return UNKNOWN
    return Columns(given.named, False) if joined else given


def _output_columns(
    query: exp.Expr,
    output: exp.Expr,
    names_of: _NamesOf | None,  # pyright: ignore[reportPrivateImportUsage]
) -> Columns:
    """The columns the item ``output`` of the select list, or RETURNING, of ``query`` gives: known
    of a star, of a column and of an item with an alias. What an engine names any other, or how
    many columns it gives for one that may expand, is not."""
    of = output.unalias()
    if isinstance(of, (exp.Star, exp.Column)) and of.is_star:
        return _starred_columns(query, of, names_of)
    if of is output and type(of) is not exp.Column:
        return UNKNOWN
    return UNKNOWN if _expands(of) else _named_so(output.alias_or_name)


def _expands(item: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether one select item may be several columns, whatever its alias: it unnests, or picks
    columns by a star or by ``COLUMNS``. A query inside it is one value."""
    return any(
        isinstance(node, (exp.Columns, exp.Explode, exp.Unnest))
        or (isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count))
        for node in item.walk(prune=lambda n: isinstance(n, exp.Query))
    )


def _starred_columns(
    query: exp.Expr,
    star: exp.Expr,
    names_of: _NamesOf | None,  # pyright: ignore[reportPrivateImportUsage]
) -> Columns:
    """The columns the item ``star`` of ``query`` stands for: those of the FROM items it covers,
    less those it leaves out (``EXCLUDE``), each it renames under its new name. A column either
    names with its relation is that relation's alone."""
    form = star if isinstance(star, exp.Star) else star.this
    options = form.args if isinstance(form, exp.Star) else {}
    left_out = [_starred_name(e) for e in options.get("except_") or []]
    renamed = [(*_starred_name(e.this), e.alias.lower()) for e in options.get("rename") or []]
    covered = _items_starred(query, star)
    if covered is None:  # what it renames it has
        return _named_so(*(new for _, _, new in renamed), whole=False)
    each = [_item_columns(i, names_of) for i in covered]
    merged = _merged(query, each) if isinstance(star, exp.Star) else frozenset()
    named: list[frozenset[str]] = []
    whole = True
    for item, given in zip(covered, each):
        of = ("", _alias_of(item).lower())
        less = {name for table, name in left_out if table in of}
        anew = {name: new for table, name, new in renamed if table in of}
        for names in given.named:
            if names & less or (names & merged and names in named):
                continue
            named.append(frozenset(anew[n] for n in names if n in anew) or names)
        whole = whole and given.whole
    if not whole:
        named += [n for *_, new in renamed if (n := frozenset({new})) not in named]
    return Columns(tuple(named), whole)


def _starred_name(column: exp.Expr) -> tuple[str, str]:  # pyright: ignore[reportPrivateImportUsage]
    """The relation, or "", and the column an option of a star names, in lower case, as DuckDB
    compares them."""
    return column.text("table").lower(), column.name.lower()


def _merged(query: exp.Expr, each: list[Columns]) -> frozenset[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The names of the columns a ``*`` of ``query`` gives once for several items: those its joins
    merge (USING, NATURAL). ``each``: what each item gives."""
    joins = [j for holder in (query, *_from_items(query)) for j in holder.args.get("joins") or []]
    if any((j.args.get("method") or "").upper() == "NATURAL" for j in joins):
        return frozenset(name for given in each for names in given.named for name in names)
    return frozenset(u.name.lower() for j in joins for u in j.args.get("using") or [])


class _Found(NamedTuple):  # REQ-039
    """What a reference reads: the governed relation, the name it exposes the column under, its
    FROM item, the scope it is in, and every item nearer to the reference, or beside the scope's
    own, that an engine may look in first."""

    relation: _Relation
    out: str
    item: exp.Expr  # pyright: ignore[reportPrivateImportUsage]
    scope: _Scope
    nearer: list[exp.Expr]  # pyright: ignore[reportPrivateImportUsage]


def _reads_as(out: str, identifier: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``identifier`` as written names the column ``out``."""
    if isinstance(identifier, exp.Identifier) and identifier.quoted:
        return identifier.name == out
    return identifier.name.lower() == out


def _found_among(
    col: exp.Column,
    items: list[exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    select: exp.Select,
    gov_ctx: GovernanceContext,
) -> tuple[_Relation, str, exp.Expr] | bool:  # pyright: ignore[reportPrivateImportUsage]
    """The column of ``items`` that ``col`` reads. True: one no governed relation holds. False:
    none of them has it."""
    quoted = bool(col.this.quoted) if isinstance(col.this, exp.Identifier) else False
    qualifier = _folded(col.args.get("table"))
    exact: list[tuple[_Relation, str, exp.Expr]] = []  # pyright: ignore[reportPrivateImportUsage]
    other: list[tuple[_Relation, str, exp.Expr]] = []  # pyright: ignore[reportPrivateImportUsage]
    supplied = False
    if qualifier:
        for item in items:
            if _alias_of(item) != qualifier:
                continue
            relation = _relation(item)
            if relation is None:
                supplied = supplied or _has_column(item, col.name) is not False
                continue
            out = relation.exposed(col.name, quoted, gov_ctx)
            if out is not None:
                return relation, out, item
            supplied = supplied or _unserved(relation, col, gov_ctx)
        return supplied
    for item in items:
        relation = _relation(item)
        if relation is None:
            supplied = supplied or bool(_has_column(item, col.name))
            continue
        out = relation.exposed(col.name, quoted, gov_ctx)
        if out is not None:
            (exact if _reads_as(out, col.this) else other).append((relation, out, item))
    named = [one for one in (*exact, *other) if one[1].lower() == col.name.lower()]
    if len(named) > 1 and any(
        (j.args.get("side") or "").upper() in ("RIGHT", "FULL")
        for holder in (select, *items)
        for j in holder.args.get("joins") or []
    ):
        # Merged by an outer USING or NATURAL join: its value may be any of theirs.
        for one in named:
            if one[0].physical[one[1]] in one[0].hidden:
                return one
    if exact:
        return exact[0]
    if supplied:
        return True
    return other[0] if other else False


def _names_another_output(col: exp.Column) -> bool:
    """Whether ``col`` is an ORDER BY key naming an output that is not the column of that name:
    PostgreSQL reads the output first."""
    ordered = col.parent
    if col.args.get("table") or not isinstance(ordered, exp.Ordered):
        return False
    order = ordered.parent
    select = order.parent if isinstance(order, exp.Order) else None
    if not isinstance(select, exp.Select):
        return False
    name = _folded(col.this)
    return any(
        isinstance(e, exp.Alias)
        and _folded(e.args["alias"]) == name
        and not (isinstance(e.this, exp.Column) and _folded(e.this.this) == name)
        for e in select.expressions
    )


def _resolve(col: exp.Column, gov_ctx: GovernanceContext) -> _Found | None:  # REQ-039
    """What ``col`` reads where it is a governed relation's column: the nearest scope with a
    relation of its qualifier, or, unqualified, one with a column of its name. An item of its
    qualifier known to have no such column is passed over, and a name an item only stands beside
    is looked for last: some engines read each there."""
    if isinstance(col.this, exp.Star) or _names_another_output(col):
        return None
    scopes = _scopes(col)
    for seen in (True, False):
        nearer: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
        for scope in scopes:
            items = scope.seen if seen else scope.beside
            found = _found_among(col, items, scope.select, gov_ctx)
            if found is True:
                return None
            if not isinstance(found, bool):
                return _Found(*found, scope, nearer + (scope.beside if seen else scope.seen))
            nearer += scope.seen + scope.beside
    return None


def _names_a_row(col: exp.Column, found: _Found) -> bool:
    """Whether ``col``, which ``found`` reads of an item it only stands beside, is the whole row of
    an item it does see: the unqualified name of one."""
    return (
        not col.args.get("table")
        and any(found.item is i for i in found.scope.beside)
        and any(_alias_of(i) == _folded(col.this) for s in _scopes(col) for i in s.seen)
    )


#: The clauses of a write whose queries see none of its relations.
_READ_APART = ("with_", "from_", "using", "joins", "expression")


def _names_written(col: exp.Column) -> set[str]:
    """The names the relations of the write ``col`` stands in go by, where it sees them: its
    target's, and those of what it reads beside it (a MERGE's source, an UPDATE's FROM, a DELETE's
    USING). None of them in a query of :data:`_READ_APART`."""
    write = col.find_ancestor(exp.Merge)  # what a WHEN of it does is written as a write too
    if write is None:
        write = col.find_ancestor(*_WRITES)
    if write is None:
        return set()
    clause: exp.Expr = col  # pyright: ignore[reportPrivateImportUsage]
    while clause.parent is not write:
        assert clause.parent is not None
        clause = clause.parent
    if clause.arg_key in _READ_APART and col.find_ancestor(exp.Select, *_WRITES) is not write:
        return set()
    target = write.this.this if isinstance(write.this, exp.Schema) else write.this
    beside = [write.args["using"]] if isinstance(write, exp.Merge) else _from_items(write)
    return {_alias_of(item) for item in (target, *beside)}


def _named(
    col: exp.Column,
    name: str,
) -> tuple[exp.Expr, list[exp.Expr], list[_Scope]] | None:  # pyright: ignore[reportPrivateImportUsage]
    """The FROM item ``name`` is where ``col`` stands, the items nearer to it or beside its scope's
    own, and the scopes around ``col``. An item known not to have the column a qualified ``col``
    reads is passed over for one farther out that has it, as in :func:`_resolve`. None where it is
    a relation of the write ``col`` stands in, whatever goes by that name around the write."""
    scopes = _scopes(col)
    if name in _names_written(col):
        within = [i for s in scopes for i in s.seen if _alias_of(i) == name]
        if all(_has_column(i, col.name) is False for i in within):
            return None
    qualified = col.args.get("table") is not None and not isinstance(col.this, exp.Star)
    first = None
    for seen in (True, False):
        nearer: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
        for scope in scopes:
            for item in scope.seen if seen else scope.beside:
                if _alias_of(item) != name:
                    continue
                here = item, nearer + (scope.beside if seen else scope.seen), scopes
                if not qualified or _has_column(item, col.name) is not False:
                    return here if first is None or _has_column(item, col.name) else first
                first = first or here
            nearer = nearer + scope.seen + scope.beside
    return first


def _item_named(col: exp.Column, name: str) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
    """The FROM item ``name`` is where ``col`` stands."""
    named = _named(col, name)
    return None if named is None else named[0]


def _has_column(item: exp.Expr, name: str, names_of: _NamesOf | None = None) -> bool | None:  # pyright: ignore[reportPrivateImportUsage]
    """Whether a reference may read a column ``name`` of ``item``; None when that is not known.
    ``names_of``: see :func:`_item_columns`."""
    relation = _relation(item)
    if relation is not None:
        return any(out.lower() == name.lower() for out in relation.physical)
    known = _item_columns(item, names_of).has_name(name.lower())
    if known is not None:
        return known
    # A function of one column gives it its own name; one of several says none.
    of = item.this if isinstance(item, exp.Lateral) else item
    function = not isinstance(of, (exp.Subquery, exp.Table)) or not isinstance(
        of.this, (exp.Identifier, exp.Query)
    )
    return True if function and _alias_of(item) == name.lower() else None


def _hides(relation: _Relation, col: exp.Column, gov_ctx: GovernanceContext) -> bool:
    """Whether ``col`` names a registered column of ``relation``'s table the reader is not served."""
    if relation.withholds(col.name, bool(col.this.quoted)):
        return True
    physical = read_name(gov_ctx, relation.tid, col.name)
    registered = {c for c, _ in gov_ctx.all_columns.get(relation.tid, [])}
    return physical in registered and not _served(gov_ctx, relation.tid, physical)


def _holds_served(relation: _Relation, col: exp.Column, gov_ctx: GovernanceContext) -> bool:
    """Whether ``col`` names a registered column of ``relation``'s table the reader is served."""
    if relation.withholds(col.name, bool(col.this.quoted)):
        return False
    physical = read_name(gov_ctx, relation.tid, col.name)
    registered = {c for c, _ in gov_ctx.all_columns.get(relation.tid, [])}
    return physical in registered and _served(gov_ctx, relation.tid, physical)


def _unserved(relation: _Relation, col: exp.Column, gov_ctx: GovernanceContext) -> bool:
    """Whether the reader is not served ``col`` of ``relation``'s table, as the column check
    (V003) judges it: the table serves the role a subset of its columns, and not this name -- a
    hidden column, or one the table does not have, alike."""
    vis = gov_ctx.visible_columns.get(relation.tid)
    if vis is None:
        return False
    if relation.withholds(col.name, bool(col.this.quoted)):
        return True
    return read_name(gov_ctx, relation.tid, col.name) not in vis


def _may_supply(item: exp.Expr, name: str) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether a FROM item that is no governed relation may have a column ``name``: yes unless
    its columns are known and ``name`` is not among them."""
    alias = item.args.get("alias")
    columns = alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None
    if columns:
        return any(c.name.lower() == name for c in columns)
    query = item.this if isinstance(item, exp.Subquery) else None
    if isinstance(query, exp.Query) and "*" not in query.named_selects:
        return name in {n.lower() for n in query.named_selects}
    return True


def _names_an_output(col: exp.Column, select: exp.Select, clause: type[exp.Expr]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``col`` is a key of ``select``'s ``clause`` (ORDER BY or GROUP BY) naming one of
    its outputs: a real alias, or a bare column's own name. A string literal's ``?column?``
    names none."""
    found = col.find_ancestor(clause, exp.Select)
    if not isinstance(found, clause) or found.parent is not select:
        return False
    name = col.name.lower()
    for e in select.expressions:
        if isinstance(e, exp.Alias) and e.alias.lower() == name:
            return True
        if (
            isinstance(e, exp.Column)
            and not isinstance(e.this, exp.Star)
            and e.name.lower() == name
        ):
            return True
    return False


def _refuse_unserved(col: exp.Column, gov_ctx: GovernanceContext) -> None:  # REQ-039
    """Refuse (V003), naming it, before anything is sent, a reference no relation in scope
    exposes and that a governed relation in its scope does not serve the reader (as the column
    check judges it: hidden, or a name the table does not have, alike, so the refusal tells
    nothing of which), in every clause of the reader's own SQL. Left to the engine: a name
    another FROM item of that scope may supply (a derived table, VALUES, a CTE, a function), a
    column the role is served that the relation does not expose (a parameter, REQ-1986), the key
    governance itself reads (:func:`_key_identifier`), an ORDER BY key naming an output -- PostgreSQL
    reads the output first -- and a GROUP BY key naming an output that is no hidden input column
    (it reads the input first)."""
    if isinstance(col.this, exp.Star) or col.name in SERVED_WITH_EVERY_TABLE:
        return
    if col.name.startswith(KEY_MARK):
        if OWN_IDENTIFIER in col.this.meta:
            return
        raise PermissionError(f"[V008] {reserved_name_message('SQL', col.name)}")
    if col.find_ancestor(exp.Lambda) is not None:
        return
    qualifier = _folded(col.args.get("table"))
    first = col.find_ancestor(exp.Select)
    if first is not None and not qualifier and _names_an_output(col, first, exp.Order):
        return
    name = col.name.lower()
    scope = first
    while scope is not None:
        items = _items_shown(scope, col)
        if qualifier:
            for item in items:
                alias = item.args.get("alias")
                if _folded(alias.this if alias else None) != qualifier:
                    continue
                relation = _relation(item)
                if relation is not None and _unserved(relation, col, gov_ctx):
                    raise PermissionError(
                        f"[V003] Column {qualifier}.{col.name} is not visible to this role"
                    )
                return
        else:
            if any(_may_supply(i, name) for i in items if _relation(i) is None):
                return
            relations = [r for i in items if (r := _relation(i)) is not None]
            if any(_hides(r, col, gov_ctx) for r in relations):
                raise PermissionError(f"[V003] Column {col.name!r} is not visible to this role")
            if any(_unserved(r, col, gov_ctx) for r in relations):
                if first is not None and scope is first and _names_an_output(col, first, exp.Group):
                    return
                raise PermissionError(f"[V003] Column {col.name!r} is not visible to this role")
            if any(_holds_served(r, col, gov_ctx) for r in relations):
                return  # the role is served it; the relation leaves it out (a parameter)
        scope = scope.parent.find_ancestor(exp.Select) if scope.parent is not None else None


def _column_names(tid: int, gov_ctx: GovernanceContext) -> set[str]:
    """Every name, in lower case, a statement may read a column of table ``tid`` by."""
    from provisa.compiler.naming import apply_sql_name

    names = {n.lower() for n in gov_ctx.published.get(tid, {})}
    names.update(n.lower() for n in SERVED_WITH_EVERY_TABLE)
    for column, _dtype in (
        *gov_ctx.all_columns.get(tid, []),
        *gov_ctx.parameter_columns.get(tid, []),
        *gov_ctx.computed_columns.get(tid, []),
    ):
        names.update(
            n.lower() for n in (column, apply_sql_name(column), _published_as(gov_ctx, tid, column))
        )
    return names


def _scalar_column(tid: int, name: str, gov_ctx: GovernanceContext) -> bool:
    """Whether ``name`` is a column of table ``tid`` registered with a type that has no fields."""
    from provisa.core.catalog_types import is_json_type

    physical = read_name(gov_ctx, tid, name)
    return any(
        column.lower() == physical.lower() and bool(dtype) and not is_json_type(dtype)
        for column, dtype in gov_ctx.all_columns.get(tid, [])
    )


def bind_fields(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    *,
    structured: bool = False,
) -> None:  # REQ-039
    """Write each field of a registered table's structured column as a field of that column, IN
    PLACE: ``x.addr.city``, which parses as column ``city`` of a table ``addr``, is
    ``(x.addr).city``, and ``addr.city`` is ``(addr).city`` where no table ``addr`` has such a
    column. Every later step then sees the column it reads. ``structured``: only a column that
    may hold fields; one registered with a scalar type is left as written, for the column check to
    refuse."""
    known: dict[int, set[str]] = {}

    def table_id(item: exp.Expr) -> int | None:  # pyright: ignore[reportPrivateImportUsage]
        if isinstance(item, exp.Schema):
            item = item.this
        if not isinstance(item, exp.Table) or not isinstance(item.this, exp.Identifier):
            return None
        return None if names_a_cte_in_scope(item) else _table_id_for_node(item, gov_ctx)

    def names_of(table: exp.Table) -> set[str] | None:
        tid = table_id(table)
        if tid is None:
            return None
        if tid not in known:
            known[tid] = _column_names(tid, gov_ctx)
        return known[tid]

    def holds(item: exp.Expr, name: str) -> bool | None:  # pyright: ignore[reportPrivateImportUsage]
        """Whether ``item`` has a column ``name``; None when that is not known."""
        if name == "*":
            return True
        if isinstance(item, exp.Schema):
            item = item.this
        held = names_of(item) if isinstance(item, exp.Table) else None
        if held is None:
            return _has_column(item, name, names_of)
        alias = item.args.get("alias")
        renamed = alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None
        return name.lower() in held or any(c.name.lower() == name.lower() for c in renamed or [])

    for col, shown in shown_to_each(tree):
        parts = [p for k in ("catalog", "db", "table", "this") if (p := col.args.get(k))]
        if len(parts) < 2 or col.meta.get(_GOVERNED) or _inside_governed(col):
            continue
        if parts[-1].meta.get(OWN_IDENTIFIER):
            continue  # governance's own key of a relation, never a field the statement names
        if col.arg_key == "this" and isinstance(col.parent, exp.EQ):
            if col.parent.arg_key == "expressions":
                continue  # what an UPDATE sets
        at = _field_column(shown, parts, holds)
        if at is None or at[1] == len(parts) - 1:
            continue
        table, column, item = at
        tid = table_id(item)
        if structured and tid is not None and _scalar_column(tid, parts[column].name, gov_ctx):
            continue
        read: exp.Expr = exp.Paren(  # pyright: ignore[reportPrivateImportUsage]
            this=exp.Column(this=parts[column].copy(), table=table and table.copy())
        )
        for part in parts[column + 1 :]:
            read = exp.Dot(this=read, expression=part.copy())
        col.replace(read)
        if not isinstance(parts[-1], exp.Star):
            _keep_output_name(read, parts[-1])
            if table is not None:
                read.meta[_FIELD_OF] = True
        elif len(parts) == 2:
            read.meta[_STAR_OF_FIELDS] = True


def _write_fields_back(tree: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """What :func:`bind_fields` wrote that DuckDB reads by its author's form alone, in that form, IN
    PLACE, once the column is bound: ``c.*``, and ``alias.c.f`` where ``(alias.c).f`` is the field
    of the select item ``c``."""
    for read in list(tree.find_all(exp.Dot)):
        if read.meta.get(_STAR_OF_FIELDS):
            column = read.this.this
            if isinstance(column, exp.Column) and not column.args.get("table"):
                read.replace(exp.Column(this=read.expression, table=column.this))
            continue
        column = _written_field_column(read)
        if column is None or not _names_an_item(column):
            continue
        item = _item_named(column, _folded(column.args["table"]))
        if item is None or _has_column(item, column.name):
            continue  # read of that item
        names = [column.args["table"], column.this]
        of, fields = read, []
        while isinstance(of, exp.Dot):
            fields.append(of.expression)
            of = of.this
        names += reversed(fields)
        read.replace(
            exp.Column(
                **dict(zip(("this", "table", "db", "catalog"), reversed(names), strict=False))
            )
        )


def _written_field_column(field: exp.Expr) -> exp.Column | None:  # pyright: ignore[reportPrivateImportUsage]
    """The ``alias.c`` of the ``(alias.c).f`` that :func:`bind_fields` wrote for ``alias.c.f``;
    None for any other expression."""
    if not field.meta.get(_FIELD_OF):
        return None
    of = field
    while isinstance(of, exp.Dot):
        of = of.this
    column = of.this if isinstance(of, exp.Paren) else None
    if not isinstance(column, exp.Column):
        return None
    return column if _folded(column.args.get("table")).lower() == ITEMS_NAME else None


def _field_column(
    shown: list[list[exp.Expr]],  # pyright: ignore[reportPrivateImportUsage]
    parts: list[exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    holds: Callable[[exp.Expr, str], bool | None],  # pyright: ignore[reportPrivateImportUsage]
) -> tuple[exp.Expr | None, int, exp.Expr] | None:  # pyright: ignore[reportPrivateImportUsage]
    """Which of ``parts``, the names a reference is written as, is the registered table's column
    it reads, after the name it qualifies that table by and before its FROM item; None when it
    reads none. ``shown``: the items it may read (:func:`shown_to_each`)."""
    for item in (i for items in shown for i in items):
        table = item.this if isinstance(item, exp.Schema) else item
        alias = _alias_of(table).lower()
        at = None
        if alias and alias == parts[0].name.lower():
            at = 1
        elif (
            len(parts) > 3
            and isinstance(table, exp.Table)
            and not table.alias
            and table.db.lower() == parts[0].name.lower()
            and alias == parts[1].name.lower()
        ):
            at = 2
        if at is not None and holds(item, parts[at].name) is not False:
            return parts[at - 1], at, item
    for item in (i for items in shown for i in items):
        if holds(item, parts[0].name):
            return None, 0, item
    return None


def _merges(select: exp.Select, name: str) -> bool:
    """Whether a join of ``select`` merges the column ``name`` of its two sides into one."""
    return any(
        (j.args.get("method") or "").upper() == "NATURAL"
        or any(u.name.lower() == name.lower() for u in j.args.get("using") or [])
        for holder in (select, *_from_items(select))
        for j in holder.args.get("joins") or []
    )


def _needs_qualifier(col: exp.Column, found: _Found) -> bool:
    """Whether the unqualified ``col``, written as its relation exposes it, could be read as
    anything else than what it is bound to."""
    out = found.out
    for item in found.nearer:
        if _has_column(item, out):
            return True
    if _reads_as(out, col.this):
        return False
    if out.lower() == col.name.lower() and _merges(found.scope.select, out):
        return False  # the column the join made of its two sides, not either side's
    if found.nearer or len(found.scope.seen) > 1:
        return True
    # An ORDER BY key is read as an output of that name first.
    return col.find_ancestor(exp.Order, exp.Select) is not None and any(
        e.output_name.lower() == out.lower() for e in found.scope.select.expressions
    )


def _own_alias(tree: exp.Expr, item: exp.Expr, *, stored: bool) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Read the FROM item ``item`` under an alias nothing else in ``tree`` goes by, IN PLACE, every
    reference to it with it, but one DuckDB reads as a select item (:func:`_left_to_item`). No FROM
    names two items alike: that is refused before (:mod:`name_binding`)."""
    alias = _alias_of(item)
    of_its_column = names_its_column(item)

    def owner(col: exp.Column) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
        """The nearest item with a column of the alias's name, which the bare name reads before
        it reads any item's whole row."""
        return next((i for s in _scopes(col) for i in s.seen if _has_column(i, alias)), None)

    taken = {i.name.lower() for i in tree.find_all(exp.Identifier)}
    n = 1
    while f"{alias}_{n}".lower() in taken:
        n += 1
    reads = []
    for col in tree.find_all(exp.Column):
        whole = not col.args.get("table")
        if whole and (_BOUND in col.meta or _inside_governed(col)):
            continue
        if _folded(col.this if whole else col.args["table"]) != alias:
            continue
        if _item_named(col, alias) is not item or _left_to_item(col, item, stored=stored):
            continue
        holder = owner(col) if whole and not of_its_column else None
        if holder is None or holder is item:
            reads.append((col, whole and holder is None))
    name = exp.to_identifier(f"{alias}_{n}", quoted=True)
    for col, whole in reads:
        if whole and not of_its_column:
            col.set("this", name.copy())
            _keep_output_name(col, exp.to_identifier(alias, quoted=True))
        else:
            col.set("table", name.copy())
    rename_item(item, alias, name.name)
    relation = _relation(item)
    if relation is not None:
        item.meta[_RELATION] = dataclasses.replace(relation, alias=name.name)


#: What DuckDB reads the select items before one by: ``alias.x`` is the item named ``x``, unless a
#: relation ``alias`` stands in the very SELECT the reference does.
ITEMS_NAME = "alias"


def _misread(col: exp.Column, *, stored: bool) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039
    """The FROM item the qualified ``col`` names, where an engine may read the reference
    elsewhere: a nearer item, or one it only stands beside, goes by the same alias or has a column
    of that name (its field, then); or the item is not known to have the column, and any other
    does; or the item, of a statement around the reference's own, goes by :data:`ITEMS_NAME` and
    has the column.
    None when it is read of its item alone, where no item of the name has the column (it is a
    column's field, or a select item's), and where one farther out of the same name may have the
    column the nearer is not known to, or a select item goes by its name: the engine, which knows,
    reads the first that has it. Not where that would show or filter by what a reader is not
    served: with one of the two under a name of its own, the engine finds the column in the nearer,
    or refuses the statement.
    ``stored``: the statement may build a stored view, whose rows no reader's mask is in yet."""
    alias = _folded(col.args.get("table"))
    named = _named(col, alias)
    if named is None:
        return None
    item, others, scopes = named
    of_items = alias.lower() == ITEMS_NAME
    if of_items and _aggregated_in_having(col):
        return None  # DuckDB reads no select item there, and refuses the aggregate of a renamed one
    held = isinstance(col.this, exp.Star) or _has_column(item, col.name)
    if of_items and held and not any(item is i for i in scopes[0].seen):
        if _names_an_item(col) or not _alias_kept(col, item, alias):
            return item
        return None
    if not held:
        nearer, others = others, [i for s in scopes for i in (*s.seen, *s.beside)]
        farther = [i for i in others if not any(i is n for n in (item, *nearer))]
        same = [
            i for i in farther if _alias_of(i) == alias and _has_column(i, col.name) is not False
        ]
        hiding = next((i for i in same if _shows_hidden(col, i)), None)
        if hiding is not None:
            return hiding
        by_item = of_items and _names_an_item(col)
        if same or by_item or held is False:
            if not (stored and by_item and _filters(col)):
                return None
            written = any(
                _written_field_column(d) is col for d in _enclosing(col, exp.Paren, exp.Dot)
            )
            return None if written else item  # _write_fields_back
    elsewhere = any(
        (i is not item and _alias_of(i) == alias) or _has_column(i, alias) for i in others
    )
    return item if elsewhere and not _alias_kept(col, item, alias) else None


def _alias_kept(col: exp.Column, item: exp.Expr, alias: str) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether the statement of ``col`` names ``item`` by ``alias`` where DuckDB needs it to: in
    ``alias.*`` inside a query with a column that may be called ``alias``, whose fields it reads
    there and never the item's row; and, of :data:`ITEMS_NAME`, in an aggregate of a HAVING, which
    reads no select item and is refused of an outer relation called anything else."""
    for read in col.root().find_all(exp.Column):
        starred = isinstance(read.this, exp.Star)
        if _folded(read.args.get("table")) != alias or not (
            starred or (alias.lower() == ITEMS_NAME and _aggregated_in_having(read))
        ):
            continue
        named = _named(read, alias)
        if named is None or named[0] is not item or any(item is i for i in named[2][0].seen):
            continue
        if not starred or any(_has_column(i, alias) is not False for i in named[1]):
            return True
    return False


def _shows_hidden(col: exp.Column, item: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``col``, read of ``item``, puts a column hidden from the reader in a select list:
    its other clauses read it (:func:`_judge_view_selects`)."""
    relation = _relation(item)
    if relation is None:
        return False
    hidden = {o.lower() for o, physical in relation.columns if physical in relation.hidden}
    select = col.find_ancestor(exp.Select)
    return col.name.lower() in hidden and any(
        c is col
        for e in (() if select is None else select.expressions)
        for c in e.find_all(exp.Column)
    )


#: What of a SELECT gives its rows their values, or reads no select item.
_GIVES_VALUES = ("expressions", "with_", "from_", "joins", "laterals")


def _items_called(col: exp.Column) -> Iterable[exp.Alias]:
    """The select items of the statements around ``col`` that go by its name: each with an alias,
    or one a star's RENAME or REPLACE names."""
    name, below, parent = col.name.lower(), col, col.parent
    while parent is not None:
        for e in parent.expressions if isinstance(parent, exp.Select) else ():
            if e is not below:
                yield from (a for a in _items_named(e) if _folded(a.args["alias"]).lower() == name)
        below, parent = parent, parent.parent


def _names_an_item(col: exp.Column) -> bool:
    """Whether a select item of a statement around ``col`` that reads a column goes by its name."""
    return any(a.this.find(exp.Column) is not None for a in _items_called(col))


def _left_to_item(col: exp.Column, item: exp.Expr, *, stored: bool) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether DuckDB is left to read ``alias.x`` as the select item ``x``: the FROM item
    :data:`ITEMS_NAME` has no such column. Not where the item would choose the rows of a view being
    ``stored``: the engine refuses that."""
    return (
        _folded(col.args.get("table")).lower() == ITEMS_NAME
        and not isinstance(col.this, exp.Star)
        and _has_column(item, col.name) is False
        and any(True for _ in _items_called(col))
        and not (stored and _names_an_item(col) and _filters(col))
    )


def _items_named(expr: exp.Expr) -> list[exp.Alias]:  # pyright: ignore[reportPrivateImportUsage]
    """The names the select-list expression ``expr`` gives its items, each with what it names."""
    if isinstance(expr, exp.Alias):
        return [expr]
    while isinstance(expr, (exp.Columns, exp.Column)):
        expr = expr.this
    options = expr.args if isinstance(expr, exp.Star) else {}
    return [
        a for k in ("rename", "replace") for a in options.get(k) or [] if isinstance(a, exp.Alias)
    ]


def _enclosing(node: exp.Expr, *kinds: type[exp.Expr]) -> Iterable[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """The expressions of ``kinds`` right around ``node``, the innermost first."""
    parent = node.parent
    while isinstance(parent, kinds):
        yield parent
        parent = parent.parent


def _aggregated_in_having(col: exp.Column) -> bool:
    """Whether ``col`` is what an aggregate of its own SELECT's HAVING is over, or filters by. A
    function not known here may be one."""
    aggregated, parent = False, col.parent
    while parent is not None and not isinstance(parent, (exp.Select, exp.Having)):
        aggregated = aggregated or isinstance(
            parent, (exp.AggFunc, exp.Filter, exp.Anonymous, exp.AnonymousAggFunc)
        )
        parent = parent.parent
    return aggregated and isinstance(parent, exp.Having)


def _filters(col: exp.Column) -> bool:
    """Whether ``col`` chooses or orders rows. What it only puts in a select list is the lineage's
    to tell (``transform_view_rules``), and the condition of a join reads no select item."""
    below, parent = col, col.parent
    while parent is not None:
        if isinstance(parent, exp.Select) and below.arg_key not in _GIVES_VALUES:
            return True
        below, parent = parent, parent.parent
    return False


def _keep_output_name(node: exp.Expr, name: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Alias ``node`` as ``name``, IN PLACE, where it is itself an output of its statement."""
    if isinstance(node.parent, (exp.Select, exp.Returning)) and node.arg_key == "expressions":
        named = exp.Alias(alias=name.copy())
        node.replace(named)
        named.set("this", node)


def _bind_references(tree: exp.Expr, gov_ctx: GovernanceContext) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Bind each reference to a governed relation's column, once: what it reads is found before
    any is rewritten and kept on it (:data:`_BOUND`), and it is then named, IN PLACE, as the
    relation exposes it (a published name, as PostgreSQL would fold it, or the physical one),
    under the relation's alias where the name alone could be read as another column. A bare
    select-list column renamed keeps the name it was written with as its output name."""
    bound: list[tuple[exp.Column, _Found]] = []
    for col in list(tree.find_all(exp.Column)):
        col.meta.pop(_BOUND, None)
        if _inside_governed(col) or col.meta.get(_GOVERNED):
            continue
        found = _resolve(col, gov_ctx)
        if found is None:
            _refuse_unserved(col, gov_ctx)
            continue
        if _names_a_row(col, found):
            continue
        col.meta[_BOUND] = (found.relation, found.out)
        bound.append((col, found))
    # Whose statement it is, and no right of theirs: a stored view is built as this identity
    # (mv/governed_build.py), so a statement of any other builds none.
    stored = gov_ctx.role_id == region_admin.ROLE
    alone = [(c, f) for c, f in bound if c.args.get("table") is None and _needs_qualifier(c, f)]
    for col, found in bound:
        identifier = col.this
        if not _reads_as(found.out, identifier):
            col.set("this", exp.Identifier(this=found.out, quoted=True))
            _keep_output_name(col, identifier)
    for col, found in alone:
        alias = _alias_of(found.item)
        if any(
            _alias_of(i) == alias or _has_column(i, alias) for i in found.nearer
        ) and not _alias_kept(col, found.item, alias):
            _own_alias(tree, found.item, stored=stored)
        col.set("table", exp.to_identifier(_alias_of(found.item), quoted=True))
    alone_there = {
        id(c) for c, f in bound if not f.nearer and _alias_of(f.item).lower() != ITEMS_NAME
    }
    for col in list(tree.find_all(exp.Column)):
        if col.args.get("table") is None or id(col) in alone_there or _inside_governed(col):
            continue
        item = _misread(col, stored=stored)
        if item is not None:
            _own_alias(tree, item, stored=stored)


def _whole_row(relation: _Relation) -> exp.Subquery:
    """A whole-row read of ``relation`` as its served columns alone: a record of them, named."""
    row = exp.select(
        *(
            exp.column(out, table=relation.alias, quoted=True)
            for out, physical in relation.columns
            if physical not in relation.hidden
        )
    )
    inner = exp.Subquery(this=row, alias=_table_alias("_row"))
    return exp.Subquery(this=exp.select(exp.column("_row", quoted=True)).from_(inner))


def _private_columns(relation: _Relation) -> bool:
    """Whether ``relation`` exposes a column a star or a whole-row read must not: a carried key,
    or a column hidden from the reader inside a view body."""
    return bool(relation.keys or relation.hidden)


def _govern_whole_rows(tree: exp.Expr, gov_ctx: GovernanceContext) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """A whole-row read (``SELECT c``, ``row_to_json(c)``, ``to_jsonb(c.*)``) of a relation that
    carries a private column reads its served columns alone."""
    for col in list(tree.find_all(exp.Column)):
        if _inside_governed(col) or col.meta.get(_GOVERNED):
            continue
        parent = col.parent
        in_list = isinstance(parent, exp.Select) and any(e is col for e in parent.expressions)
        if isinstance(col.this, exp.Star):
            if in_list or not col.table:
                continue  # a select-list star is expanded with the rest (_expand_stars)
            name = _folded(col.args.get("table"))
        elif not col.table:
            name = _folded(col.this)
        else:
            continue
        named = _named(col, name)
        relation = None if named is None else _relation(named[0])
        if named is None or relation is None or not _private_columns(relation):
            continue
        if not isinstance(col.this, exp.Star):
            if any(_has_column(i, name) for i in named[1]):
                continue  # a column of that name of an item no farther
            found = _resolve(col, gov_ctx)
            if found is not None and not _names_a_row(col, found):
                continue  # a column of that name, not the row
        replacement = _whole_row(relation)
        replacement.meta[_GOVERNED] = True
        if in_list:
            col.replace(exp.alias_(replacement, name, quoted=True))
        else:
            col.replace(replacement)


def _star_columns(
    relation: _Relation, gov_ctx: GovernanceContext, *, final: bool
) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """A star's columns of ``relation``: the served ones, each as the answer reads it."""
    result: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for out, physical in relation.columns:
        if physical in relation.hidden:
            continue
        col = exp.column(out, table=relation.alias, quoted=True)
        read = _answer_read(col, relation, physical, gov_ctx) if final else col
        if read is col:
            result.append(col)
        else:
            read.meta[_GOVERNED] = True
            result.append(exp.alias_(read, out, quoted=True))
    return result


def _answer_read(
    col: exp.Column, relation: _Relation, physical: str, gov_ctx: GovernanceContext
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``col`` -- a reference to the relation's column ``physical`` in the statement's answer --
    as a read of the column returns it (REQ-1961): a numeric the model records no size for is
    read as floating point, its mask too when the mask keeps it a number (a constant)."""
    from provisa.core.catalog_types import is_undeclared_numeric
    from provisa.security.masking import MaskType

    dtype = relation.types.get(physical)
    if dtype is None or not is_undeclared_numeric(dtype):
        return col
    entry = gov_ctx.masking_rules.get((relation.tid, physical))
    if entry is not None and not _is_fake(entry[0]) and entry[0].mask_type != MaskType.constant:
        return col
    return exp.Cast(this=col, to=exp.DataType.build("double precision", dialect="postgres"))


def _merging_joins(select: exp.Select) -> bool:
    items = _from_items(select)
    return any(
        j.args.get("using")
        or (j.args.get("method") or "").upper() == "NATURAL"
        or j.args.get("kind") == "NATURAL"
        for holder in (select, *items)
        for j in holder.args.get("joins") or []
    ) or any(
        isinstance(item, exp.Subquery) and not isinstance(item.this, exp.Query) for item in items
    )


def _expand_stars(
    tree: exp.Expr,
    gov_ctx: GovernanceContext,
    *,
    answers: bool,  # pyright: ignore[reportPrivateImportUsage]
) -> None:  # REQ-039, REQ-603, REQ-1961
    """A select-list star over a governed relation that carries a private column (a key, or a
    column hidden from the reader in a view body) is the relation's served columns; so is one in
    the statement's answer over a relation a read of which converts a column (REQ-1961). Any other
    star is left as written: the relations it covers expose only what the role is served."""
    for select in list(tree.find_all(exp.Select)):
        if _inside_governed(select):
            continue
        final = answers and isinstance(tree, exp.Query) and _is_the_answer(select, tree)
        if not any(
            isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star))
            for e in select.expressions
        ):
            continue
        items = _items_shown(select, select)
        expanded: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
        changed = False
        for expr in select.expressions:
            if isinstance(expr, exp.Star):
                covered = items
            elif isinstance(expr, exp.Column) and isinstance(expr.this, exp.Star):
                qualifier = _folded(expr.args.get("table"))
                covered = [
                    i
                    for i in items
                    if i.args.get("alias") is not None
                    and _folded(i.args["alias"].this) == qualifier
                ]
                if not covered:
                    # An item of a statement around this one (``LATERAL (SELECT x.*)``).
                    outer = _item_named(expr, qualifier)
                    covered = [] if outer is None else [outer]
            else:
                expanded.append(expr)
                continue
            relations = [_relation(i) for i in covered]
            private = any(r is not None and _private_columns(r) for r in relations)
            converts = final and any(
                r is not None
                and any(
                    _answer_read(exp.column(o), r, p, gov_ctx).__class__ is exp.Cast
                    for o, p in r.columns
                )
                for r in relations
            )
            if not (private or converts):
                expanded.append(expr)
                continue
            if isinstance(expr, exp.Star) and _merging_joins(select):
                if private:
                    raise PermissionError(
                        "[V006] a star over a NATURAL, USING or parenthesised join of a relation "
                        "read through a relationship's key is not supported: name the columns"
                    )
                expanded.append(expr)
                continue
            changed = True
            for item, relation in zip(covered, relations):
                if relation is not None:
                    expanded.extend(_star_columns(relation, gov_ctx, final=final))
                elif item.args.get("alias") is not None:
                    expanded.append(
                        exp.Column(this=exp.Star(), table=item.args["alias"].this.copy())
                    )
                else:
                    raise PermissionError(
                        "[V006] a star over an unaliased relation beside a governed one is not "
                        "supported: alias it or name the columns"
                    )
        if changed:
            select.set("expressions", expanded)


def _read_answer_columns(
    tree: exp.Expr,
    gov_ctx: GovernanceContext,  # pyright: ignore[reportPrivateImportUsage]
) -> None:  # REQ-1961
    """Each bare column of the statement's answer that reads a governed relation's column, read
    as a read of the column returns it (:func:`_answer_read`), under the name it had."""
    if not isinstance(tree, exp.Query):
        return
    for select in list(tree.find_all(exp.Select)):
        if _inside_governed(select) or not _is_the_answer(select, tree):
            continue
        for expr in list(select.expressions):
            col = expr.this if isinstance(expr, exp.Alias) else expr
            if not isinstance(col, exp.Column) or col.meta.get(_GOVERNED):
                continue
            bound = col.meta.get(_BOUND)
            if bound is None:
                continue
            relation, out = bound
            physical = relation.physical[out]
            read = _answer_read(col.copy(), relation, physical, gov_ctx)
            if read.__class__ is not exp.Cast:
                continue
            read.meta[_GOVERNED] = True
            name = expr.args["alias"].copy() if isinstance(expr, exp.Alias) else col.this.copy()
            expr.replace(exp.Alias(this=read, alias=name))


def _judge_view_selects(tree: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """REQ-039: in an administrator's view body only its select lists are judged against the
    reader. A column hidden from the reader read there is NULL; its other clauses read it."""
    for select in list(tree.find_all(exp.Select)):
        if _inside_governed(select) or not _in_view_body(select):
            continue
        for expr in list(select.expressions):
            for col in (
                list(expr.find_all(exp.Column)) if not isinstance(expr, exp.Column) else [expr]
            ):
                if col.find_ancestor(exp.Select) is not select or col.meta.get(_GOVERNED):
                    continue
                bound = col.meta.get(_BOUND)
                if bound is None:
                    continue
                relation, out = bound
                if relation.physical[out] not in relation.hidden:
                    continue
                null = exp.Null()
                null.meta[_GOVERNED] = True
                # A field of it (``(x.addr).city``) is NULL whole: an untyped NULL has no field.
                read = _field_read(col)
                if read is expr:
                    named = col if read is col or read.is_star else read
                    quoted = isinstance(named, exp.Column) and bool(named.this.quoted)
                    expr.replace(exp.alias_(null, named.name, quoted=quoted))
                else:
                    read.replace(null)


def _field_read(col: exp.Column) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """The field of ``col`` read where it stands (``(x.addr).city``), or ``col`` itself."""
    read: exp.Expr = col  # pyright: ignore[reportPrivateImportUsage]
    node: exp.Expr = col  # pyright: ignore[reportPrivateImportUsage]
    while isinstance(node.parent, (exp.Paren, exp.Dot)) and node.arg_key == "this":
        node = node.parent
        if isinstance(node, exp.Dot):
            read = node
    return read


def unmark_views(tree: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039, REQ-913
    """``tree`` -- a statement whose views were expanded marked (``view_read.semantic_trees``) --
    without the marks, as text: the text every use other than governance reads, so the mark is
    never logged, audited or keyed on. ``tree`` is read, never changed: its copy is unmarked."""
    return unmarked_tree(tree).sql(dialect="postgres")


def unmarked_tree(tree: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039, REQ-913
    """:func:`unmark_views` of a statement tree (``view_read.semantic_trees``), as a tree: a new
    statement without the marks; ``tree`` is read, never changed."""
    return _unmark_views(tree.copy())


def _unmark_views(tree: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """The statement without the marks its view bodies were expanded under: each
    ``SELECT * FROM (<body>) AS "<mark><view>"`` is the body itself, so the mark is never in the
    statement that runs, is logged or is explained (RV597b M3)."""
    from provisa.compiler.view_expand import marked_view

    for sub in list(tree.find_all(exp.Subquery)):
        if marked_view(sub.alias) is None:
            continue
        wrapper = sub.parent.parent if isinstance(sub.parent, exp.From) else None
        if (
            isinstance(wrapper, exp.Select)
            and len(wrapper.expressions) == 1
            and isinstance(wrapper.expressions[0], exp.Star)
            and not wrapper.args.get("where")
            and not wrapper.args.get("joins")
        ):
            if wrapper is tree:
                tree = sub.this
            else:
                wrapper.replace(sub.this)
        else:
            sub.set("alias", _table_alias("_view"))
    return tree


def _table_alias(alias: str) -> exp.TableAlias:
    return exp.TableAlias(this=exp.to_identifier(alias, quoted=True))


def _derived(query: exp.Query, alias: str) -> exp.Subquery:
    """``query`` as a derived table under ``alias``, marked as governance's own: the references
    inside it are already governed, and no later pass governs them again."""
    subquery = exp.Subquery(this=query, alias=_table_alias(alias))
    subquery.meta[_GOVERNED] = True
    return subquery


def _plain(tbl: exp.Table, alias: str) -> exp.Table:
    """``tbl`` as the base relation of a projection: the same table, under ``alias``."""
    plain = tbl.copy()
    plain.set("alias", _table_alias(alias))
    return plain


def _own_rule(gov_ctx: GovernanceContext, tid: int, rule: Rule, alias: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``rule``, a row rule on ``tid``, over the row read under ``alias``: its bare columns, and
    those it qualifies by a name the table goes by, which REQ-1676 admits, are that row's. Every
    way a rule is applied, a read's or a write's, comes here, so each is judged against the model
    (:func:`qualified_filter`). A rule that reached ``gov_ctx`` as its author wrote it -- a
    region's, an action's or a domain's, put in by the context that applies it -- has its tables
    named here, the one point every rule passes into a query, like a role's (REQ-1366,
    :func:`_name_rule_tables`)."""
    from provisa.compiler.naming import apply_sql_name

    if written_as_said(rule):
        rule = _named_rule(rule, gov_ctx)
    rule = rule_in_full(rule, gov_ctx)
    # REQ-1676: each qualifier, and each bare name (a whole row of the table), as written.
    names = own_names(names_held(gov_ctx.table_map, tid), rule)
    column_types = {name: dtype for name, dtype in gov_ctx.all_columns.get(tid, [])}

    # REQ-263: a table the rule reads, however it reaches it, holds only its stored columns ...
    def columns_of(table: exp.Table) -> set[str] | None:
        return _stored(gov_ctx, _table_id_for_node(table, gov_ctx))

    # ... and answers, where it is applied, to each name the engine or the lowering reads as one.
    def answers_of(table: exp.Table) -> AnyCaseNames | None:
        held = _table_id_for_node(table, gov_ctx)
        stored = _stored(gov_ctx, held)
        if stored is None or held is None:
            return None
        return answering_names(stored, gov_ctx.published.get(held, {}))

    published = gov_ctx.published.get(tid, {})
    physical = (
        [name for name, _ in gov_ctx.all_columns[tid]] if tid in gov_ctx.all_columns else None
    )
    computed = {
        name: tree.sql(dialect="postgres") for name, tree in gov_ctx.computed_columns.get(tid, [])
    }
    return qualified_filter(
        rule,
        alias,
        column_types,
        names,
        columns_of,
        None if physical is None else row_names(physical, published),
        model_only_names(
            computed, [name for name, _ in gov_ctx.parameter_columns.get(tid, [])], published
        ),
        answers_of,
        # Each column's names exactly as served: its physical one and the one it is published
        # under, as the save reads them (rls_validate ``_Table.columns``).
        None
        if physical is None
        else {
            *physical,
            *(gov_ctx.published_name.get((tid, name), apply_sql_name(name)) for name in physical),
        },
    )


def _stored(gov_ctx: GovernanceContext, tid: int | None) -> set[str] | None:
    """The names of the columns the stored relation of table ``tid`` holds, exactly as stored:
    those the engine reads a bare name of that relation by (REQ-263). None where the model
    registers no such table."""
    if tid is None or tid not in gov_ctx.all_columns:
        return None
    return {name for name, _ in gov_ctx.all_columns[tid]}


def _row_filter(gov_ctx: GovernanceContext, tid: int, alias: str) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
    """The role's row rule on ``tid``, qualified to ``alias``; None when it has none."""
    if tid not in gov_ctx.rls_rules:
        return None
    return _own_rule(gov_ctx, tid, gov_ctx.rls_rules[tid], alias)


def _project_faked(
    tbl: exp.Table,
    tid: int,
    gov_ctx: GovernanceContext,
    carried: dict[str, tuple[exp.Expr, exp.Expr]] | None = None,
) -> exp.Subquery:  # REQ-1494
    """Put the faked projection of ``tbl`` in its place, under the same alias."""
    from provisa.fakes.checks import family
    from provisa.fakes.projection import faked_projection

    alias = _alias_for(tbl)
    base = tbl.copy()
    base.set("alias", None)
    columns = [(name, dtype, family(dtype)) for name, dtype in gov_ctx.all_columns[tid]]
    assert gov_ctx.fake_fingerprint is not None  # bound with the faked columns
    projection = faked_projection(
        base,
        alias,
        columns,
        gov_ctx.fake_columns[tid],
        gov_ctx.fake_fingerprint,
        _row_filter(gov_ctx, tid, alias),
        None if carried is None else {n: base_expr for n, (base_expr, _) in carried.items()},
        lambda name: _source_column(gov_ctx, tid, name, alias),
    )
    subquery = _derived(projection, alias)
    tbl.replace(subquery)
    return subquery


def _row_columns(gov_ctx: GovernanceContext, tid: int, alias: str) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """Every column of ``tid``'s row read of the table under ``alias``, each given by its physical
    name, which is how each level of the chain reads the one below: a level of the chain
    names the columns it reads off the table, never ``*``, so the relation of the table an engine
    reads gives each as it serves it (a path column, sql_rewrite.read_document_paths) and the
    columns no level above reads are dropped (governed_relation.keep_read)."""
    row: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for name, _ in gov_ctx.all_columns.get(tid, []):
        column = _source_column(gov_ctx, tid, name, alias)
        row.append(column if column.name == name else exp.alias_(column, name, quoted=True))
    return row


def _with_carried(
    query: exp.Select,
    row: list[exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    carried: dict[str, tuple[exp.Expr, exp.Expr]],
) -> exp.Select:  # REQ-1620
    """``query`` -- a read of a table's rows -- with every column of the row (``row``) and the
    member flags and real values ``carried`` names, each computed on the real row."""
    return query.select(
        *(c.copy() for c in row),
        *(exp.alias_(e.copy(), n, quoted=True) for n, (e, _) in carried.items()),
        append=False,
    )


def _project_kept(
    tbl: exp.Table,
    faked: exp.Subquery | None,
    tid: int,
    gov_ctx: GovernanceContext,
    members: list[str] | None = None,
) -> exp.Subquery:  # REQ-1942
    """Put ``tbl`` -- or ``faked``, its faked projection already in its place -- with its change
    log applied in its place, under the same alias. The row filter reads the table's rows and the
    log's versions alike."""
    from provisa.core.env_changes import LOG_ROW, overlay

    alias = _alias_for(tbl)
    log, key = gov_ctx.kept[tid]
    rls = gov_ctx.rls_rules.get(tid)
    if faked is not None:
        base: exp.Query = faked.this  # the row filter is inside the projection
    else:
        row = _row_columns(gov_ctx, tid, alias)
        base = exp.select(*row).from_(_plain(tbl, alias))
        if members is not None:
            # REQ-1620: the member flags and real values, computed on the table's real rows.
            base = _with_carried(base, row, _member_carried(tid, members, gov_ctx, alias))
        row_filter = _row_filter(gov_ctx, tid, alias)
        if row_filter is not None:
            base = base.where(row_filter)
    applied = overlay(
        base,
        log,
        key,
        # The row gives each column by its stored name, which the log keeps it under too
        # (kept_mutations.keep).
        [(name, name) for name, _ in gov_ctx.all_columns[tid]],
        None if rls is None else _stored_names(_own_rule(gov_ctx, tid, rls, LOG_ROW), tid, gov_ctx),
        # REQ-1620: the same flags and real values over a written row's version.
        None
        if members is None
        else {
            n: _stored_names(log_expr, tid, gov_ctx)
            for n, (_, log_expr) in _member_carried(tid, members, gov_ctx, alias).items()
        },
    )
    subquery = _derived(applied, alias)
    (faked if faked is not None else tbl).replace(subquery)
    return subquery


def _stored_names(expr: exp.Expr, tid: int, gov_ctx: GovernanceContext) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-1942
    """``expr``, over a change log's version (``env_changes.LOG_ROW``), with each column of the
    version read by its stored name, which the log keeps it under (kept_mutations.keep): a name
    the column is published under or its SQL convention's name (REQ-1676) is renamed to it, as a
    read of the table itself is lowered to it."""
    from provisa.core.env_changes import LOG_ROW

    expr = expr.copy()
    _name_as_stored(expr, LOG_ROW, tid, gov_ctx)
    return expr


def _name_as_stored(
    expr: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    alias: str,
    tid: int,
    gov_ctx: GovernanceContext,
) -> None:
    """Each column ``expr`` reads of ``alias``, a relation giving table ``tid``'s columns by their
    stored names, named by its stored name, IN PLACE. A stored name is that column's; then a
    published one, then the SQL convention's (REQ-1676), as a read of the table is lowered."""
    from provisa.compiler.naming import apply_sql_name

    held = {name for name, _ in gov_ctx.all_columns[tid]}
    renamed = {
        **{apply_sql_name(name).lower(): name for name in held},
        **gov_ctx.published.get(tid, {}),
        **{name.lower(): name for name in held},
    }
    for column in expr.find_all(exp.Column):
        if column.table != alias or column.name in held:
            continue
        if column.args.get("db") or not isinstance(column.this, exp.Identifier):
            continue
        name = renamed.get(column.name.lower())
        if name is not None:
            column.set("this", exp.to_identifier(name, quoted=True))


def _differing_members(tid: int, gov_ctx: GovernanceContext) -> list[str] | None:  # REQ-1620
    """The columns of ``tid`` the acting meta-role's members read differently row by row, or None
    when there are none (a single role, or members whose reads of every column are settled for
    every row: MemberReads.resolved) -- then the table is read as it is, with no member projection."""
    reads = gov_ctx.member_reads.get(tid)
    if reads is None:
        return None
    differing = [c for c in reads.columns if reads.resolved(c) is None]
    return differing or None


def _member_branches(reads: Any, column: str) -> tuple[list[tuple[list[int], int]], int | None]:
    """How the member projection reads ``column``: the WHEN branches, each the members whose
    flags select it and the treatment it reads, in order from the least restrictive; and the
    treatment the remaining rows read (a group holding a member that admits every row), or None
    when they read NULL. A group after one admitting every row is never reached."""
    treatments = reads.columns[column]
    branches: list[tuple[list[int], int]] = []
    for rank in sorted({t[0] for t in treatments}):
        group = [i for i, t in enumerate(treatments) if t[0] == rank]
        if any(every_row(reads.flags[i]) for i in group):
            return branches, group[0]
        branches.append((group, group[0]))
    return branches, None


def _member_carried(
    tid: int, differing: list[str], gov_ctx: GovernanceContext, alias: str
) -> dict[str, tuple[exp.Expr, exp.Expr]]:  # pyright: ignore[reportPrivateImportUsage]  # REQ-1620
    """What a member projection reads off the real row, by internal name: each member's flag
    (``__m_<i>``, its own row filter) and the real value of each column the members read
    differently (``__real_<name>``) -- each as an expression over ``alias`` and over a change log's
    version (``env_changes.LOG_ROW``)."""
    from provisa.core.env_changes import LOG_ROW

    reads = gov_ctx.member_reads[tid]
    carried: dict[str, tuple[exp.Expr, exp.Expr]] = {}  # pyright: ignore[reportPrivateImportUsage]
    # Only the flags a WHEN branch reads; a member admitting every row is the branches' ELSE.
    read = sorted(
        {i for c in differing for group, _ in _member_branches(reads, c)[0] for i in group}
    )
    for i in read:
        flag = reads.flags[i]
        carried[f"__m_{i}"] = (
            exp.paren(_own_rule(gov_ctx, tid, flag, alias)),
            exp.paren(_own_rule(gov_ctx, tid, flag, LOG_ROW)),
        )
    for name in differing:
        carried[f"__real_{name}"] = (
            _source_column(gov_ctx, tid, name, alias),
            exp.column(name, table=LOG_ROW, quoted=True),
        )
    return carried


def _project_members(
    tbl: exp.Table,
    current: exp.Subquery | None,
    tid: int,
    differing: list[str],
    gov_ctx: GovernanceContext,
    carried: dict[str, tuple[exp.Expr, exp.Expr]] | None,
) -> exp.Subquery:  # REQ-1620
    """Put ``tbl`` -- or ``current``, the faked or kept projection already in its place, which
    carries the member flags and real values (:func:`_member_carried`) -- read row by row as the
    members of the acting meta-role read it, in its place, under the same alias. Each column an
    approved join may read is carried as well, as its real value under ``__real_<name>``, which
    the governed relation passes on only for a join that reads it (:func:`_governed_relation`).

    Each member's own row filter is evaluated once per row, on the real row, as a flag; the rows
    are those the role's filter (the OR of the members') admits. A column the members read
    differently is read through the treatment of the least restrictive group of members whose
    flag holds for the row -- read as it is, then each mask in the column's mask-list order, then
    not served (NULL) -- so a row is never read through a mask or grant of a member that did not
    admit it. A faked treatment reads the faked value; any other reads the real one. Masks are
    applied here, at the table, before any join or aggregate reads the column; an approved join
    reads the real key (REQ-603)."""
    from provisa.compiler.rls import HIDDEN
    from provisa.security.masking import MaskType

    reads = gov_ctx.member_reads[tid]
    alias = _alias_for(tbl)
    carried = carried or _member_carried(tid, differing, gov_ctx, alias)
    if current is not None:
        # The level below gives every column of the row and then ``carried``, by name.
        given = [name for name, _ in gov_ctx.all_columns.get(tid, [])]
        scan: exp.Select = exp.select(
            *(exp.column(n, table=alias, quoted=True) for n in [*given, *carried]),
        ).from_(_derived(current.this, alias))
    else:
        scan = _with_carried(
            exp.select("*").from_(_plain(tbl, alias)), _row_columns(gov_ctx, tid, alias), carried
        )
        row_filter = _row_filter(gov_ctx, tid, alias)
        if row_filter is not None:
            scan = scan.where(row_filter)
    flag_names = [f"__m_{i}" for i in range(len(reads.flags))]
    keys = {c1 for (t1, _t2, c1, _c2) in gov_ctx.join_keys if t1 == tid}
    projections: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for name, _dtype in gov_ctx.all_columns.get(tid, []):
        if name not in differing:
            projections.append(exp.column(name, quoted=True))
            continue
        real = f"__real_{name}"
        treatments = reads.columns[name]

        def _value(member: int, real: str = real, name: str = name) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
            rank, rule, dtype = treatments[member]
            if rank == HIDDEN:
                return exp.Null()
            if rule is None:
                return exp.column(real, quoted=True)
            if rule.mask_type == MaskType.fake:
                return exp.column(name, quoted=True)  # the faked projection's value
            return mask_expression(rule, exp.column(real, quoted=True), dtype)

        whens, rest = _member_branches(reads, name)
        case = exp.Case(
            ifs=[
                exp.If(
                    this=exp.or_(*(exp.column(flag_names[i], quoted=True) for i in group)),
                    true=_value(member),
                )
                for group, member in whens
            ],
            default=exp.Null() if rest is None else _value(rest),
        )
        projections.append(exp.alias_(case, name, quoted=True))
        if name in keys:
            projections.append(exp.alias_(exp.column(real, quoted=True), real, quoted=True))
    subquery = _derived(exp.select(*projections).from_(_derived(scan, alias)), alias)
    (current if current is not None else tbl).replace(subquery)
    return subquery


def _already_governed(col: exp.Column) -> bool:
    parent = col.parent
    while parent is not None:
        if parent.meta.get(_GOVERNED):
            return True
        parent = parent.parent
    return False


def _unwrap_cast(node: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    while isinstance(node, exp.Cast):
        node = node.this
    return node


def _table_in_scope(alias: str, select: exp.Select, gov_ctx: GovernanceContext) -> int | None:
    """The registered table ``alias`` names where ``select`` reads it: a table of ``select``,
    else of the nearest enclosing SELECT that has one by that name (a correlated reference)."""
    scope: exp.Expr | None = select  # pyright: ignore[reportPrivateImportUsage]
    while scope is not None:
        if isinstance(scope, exp.Select):
            for tbl, tid in _get_tables_from_select(scope, gov_ctx):
                if _alias_for(tbl) == alias:
                    return tid
        scope = scope.parent
    return None


def _read_key_numbered(side: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``side``, or where it partitions a grouped read's numbering (``ROW_NUMBER() OVER
    (PARTITION BY t1.k)``) or groups its rows (``GROUP BY t1.k``), the key projection of the same
    value: the rows are numbered and grouped per key, by its real value (#362)."""
    from provisa.compiler.sql_selection import READ_KEY

    holder = side.parent
    if isinstance(holder, exp.Window):
        if side not in (holder.args.get("partition_by") or []):
            return side
    elif not isinstance(holder, exp.Group):
        return side
    select = holder.find_ancestor(exp.Select)
    for projection in select.expressions if select is not None else []:
        if projection.alias.startswith(READ_KEY) and projection.this == side:
            return projection.this
    return side


def _read_key_partner(
    side: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
) -> tuple[exp.Column, exp.Select] | None:
    """For ``side``, the key a relationship's grouped read is joined back by
    (``sql_selection.grouped_read``: ``t1.k AS "_key0"``, LEFT JOIN ... ON r."_key0" = t0.k), the
    column of the statement around the read it equals and the SELECT that joins the read; None
    for any other column. The read numbers its rows in a derived table (READ_ROWS) or is that
    SELECT itself."""
    from provisa.compiler.sql_selection import READ_KEY, READ_ROWS

    alias = side.parent
    if not (isinstance(alias, exp.Alias) and alias.alias.startswith(READ_KEY)):
        return None
    select = alias.parent
    if not isinstance(select, exp.Select) or alias not in select.expressions:
        return None
    holder = select.parent
    if isinstance(holder, exp.Subquery) and holder.alias == READ_ROWS:
        select = holder.find_ancestor(exp.Select)
        holder = select.parent if select is not None else None
    if not isinstance(holder, exp.Subquery) or not holder.alias:
        return None
    join = holder.parent
    if not isinstance(join, exp.Join) or join.args.get("on") is None:
        return None
    for eq in join.args["on"].find_all(exp.EQ):
        mine, other = eq.left, _unwrap_cast(eq.right)
        if (
            isinstance(mine, exp.Column)
            and mine.table == holder.alias
            and mine.name == alias.alias
            and isinstance(other, exp.Column)
            and other.table
        ):
            outer = join.parent
            return (other, outer) if isinstance(outer, exp.Select) else None
    return None


def _read_key_column(key: exp.Column, select: exp.Select) -> tuple[exp.Column, exp.Select] | None:
    """The column of a relationship's grouped read joined in ``select`` that ``key`` (the read's
    ``"_key0"``) names, with the SELECT that reads it; None for any other column."""
    from provisa.compiler.sql_selection import READ_KEY

    if not key.name.startswith(READ_KEY):
        return None
    join = next(
        (
            j
            for j in select.args.get("joins") or []
            if isinstance(j.this, exp.Subquery) and j.this.alias == key.table
        ),
        None,
    )
    if join is None or not isinstance(join.this.this, exp.Select):
        return None
    for inner in join.this.this.find_all(exp.Select):
        for projection in inner.expressions:
            value = _unwrap_cast(projection.unalias())
            if (
                projection.alias == key.name
                and isinstance(value, exp.Column)
                and value.table
                and value.name != key.name
            ):
                return value, inner
    return None


def approved_join_key(
    col: exp.Column, gov_ctx: GovernanceContext, alias_to_tid: dict[str, int] | None = None
) -> bool:  # REQ-603
    """Whether ``col`` is one side of a registered relationship's join condition: an equality
    (each side optionally cast) in a WHERE or JOIN ON of the two columns a relationship approves
    (``GovernanceContext.join_keys``). The role reaches the related rows through it; its value is
    read by the engine to join and is not returned."""
    side: exp.Expr = col  # pyright: ignore[reportPrivateImportUsage]
    while isinstance(side.parent, exp.Cast):
        side = side.parent
    eq = side.parent
    keyed = _read_key_partner(_read_key_numbered(side))
    if keyed is not None:
        # A relationship's grouped read names the key it is joined back by (#362).
        other, select = keyed
        known = alias_to_tid or {}
        own = col.find_ancestor(exp.Select)
        tid = None if own is None else _table_in_scope(col.table, own, gov_ctx)
        other_tid = (
            known[other.table]
            if other.table in known
            else _table_in_scope(other.table, select, gov_ctx)
        )
        return (
            tid is not None
            and other_tid is not None
            and (
                tid,
                other_tid,
                key_name(gov_ctx, tid, col.name),
                key_name(gov_ctx, other_tid, other.name),
            )
            in gov_ctx.join_keys
        )
    if not isinstance(eq, exp.EQ):
        return False
    clause = eq.find_ancestor(exp.Where, exp.Join, exp.Select)
    if not isinstance(clause, (exp.Where, exp.Join)):
        return False
    select = clause.find_ancestor(exp.Select)
    other = _unwrap_cast(eq.right if eq.left is side else eq.left)
    if select is None or not isinstance(other, exp.Column) or not col.table or not other.table:
        return False
    inner = _read_key_column(other, select)
    if inner is not None:
        # The column a relationship's grouped read is keyed by stands for its key (#362).
        other, other_select = inner
        tid = _table_in_scope(col.table, select, gov_ctx)
        other_tid = _table_in_scope(other.table, other_select, gov_ctx)
        return (
            tid is not None
            and other_tid is not None
            and (
                tid,
                other_tid,
                key_name(gov_ctx, tid, col.name),
                key_name(gov_ctx, other_tid, other.name),
            )
            in gov_ctx.join_keys
        )
    # ``alias_to_tid``: the tables of the SELECT being governed, by alias, as they were before a
    # projection took a table's place (REQ-1620).
    known = alias_to_tid or {}
    tid = known[col.table] if col.table in known else _table_in_scope(col.table, select, gov_ctx)
    other_tid = (
        known[other.table]
        if other.table in known
        else _table_in_scope(other.table, select, gov_ctx)
    )
    if tid is None or other_tid is None:
        return False
    return (
        tid,
        other_tid,
        key_name(gov_ctx, tid, col.name),
        key_name(gov_ctx, other_tid, other.name),
    ) in gov_ctx.join_keys


def _is_column_visible(
    col: exp.Column,
    alias_to_tid: dict[str, int],
    gov_ctx: GovernanceContext,
    column_of: Callable[[GovernanceContext, int, str], str] = registered_name,
) -> bool:
    """Return True if column passes visibility check. ``column_of``: what its name names -- a
    write's target's column, or, of a read, :func:`read_name`'s."""
    tbl_ref = col.table
    col_name = col.name
    if col_name in SERVED_WITH_EVERY_TABLE:
        return True  # a virtual column, served with every table its reader reads
    if not tbl_ref:
        # Unqualified — check all tables
        for tid in alias_to_tid.values():
            vis = gov_ctx.visible_columns.get(tid)
            if vis is not None and column_of(gov_ctx, tid, col_name) not in vis:
                return False
        return True
    tid = alias_to_tid.get(tbl_ref)
    if tid is None:
        return True
    vis = gov_ctx.visible_columns.get(tid)
    return vis is None or column_of(gov_ctx, tid, col_name) in vis


def _maybe_mask_column(
    col: exp.Column,
    alias_to_tid: dict[str, int],
    gov_ctx: GovernanceContext,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Return a mask expression if column has a masking rule, else return col unchanged."""
    tbl_ref = col.table
    col_name = col.name

    if tbl_ref:
        tid = alias_to_tid.get(tbl_ref)
        if tid is None:
            return col
        entry = gov_ctx.masking_rules.get((tid, registered_name(gov_ctx, tid, col_name)))
        if entry and not _is_fake(entry[0]):
            rule, dtype = entry
            return mask_expression(rule, col, dtype)
        # Visibility check: the one rule (_is_column_visible)
        if not _is_column_visible(col, alias_to_tid, gov_ctx):
            return exp.Null()
        return col
    else:
        # Unqualified column — check all tables
        for tid in alias_to_tid.values():
            entry = gov_ctx.masking_rules.get((tid, registered_name(gov_ctx, tid, col_name)))
            if entry and not _is_fake(entry[0]):
                rule, dtype = entry
                return mask_expression(rule, col, dtype)
        return col


def _column_named(columns: Collection[str], name: str) -> str | None:
    """Which of ``columns`` is stored as ``name``, or else has it by the SQL convention: a stored
    name is that column's, whatever another's is by the convention."""
    from provisa.compiler.naming import apply_sql_name

    return (
        name if name in columns else next((c for c in columns if apply_sql_name(c) == name), None)
    )


def _registered_column(
    col: exp.Column, alias_to_tid: dict[str, int], gov_ctx: GovernanceContext
) -> tuple[int, str, str] | None:
    """(table id, registered column name, registered type) of the registered column ``col``
    reads, by the name the statement uses for it; None when it reads none."""
    tids = [alias_to_tid[col.table]] if col.table in alias_to_tid else []
    if not col.table:
        tids = list(alias_to_tid.values())
    for tid in tids:
        types = dict(gov_ctx.all_columns.get(tid, []))
        name = _column_named(types, registered_name(gov_ctx, tid, col.name))
        if name is not None:
            return tid, name, types[name]
    return None


def _as_read(
    projected: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    col: exp.Column,
    alias_to_tid: dict[str, int],
    gov_ctx: GovernanceContext,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``projected`` — what the statement's answer holds for the column ``col`` (the column, or
    its mask) — as a read of the column returns it (REQ-1961).

    A numeric column the model records no precision and scale for is floating point on every
    read path. The cast is made here, in the statement, so the source or engine converts and the
    value arrives as its own nearest double; nothing is converted afterwards. It wraps what a
    constant mask produces (still the column's number) and a fake (read through the table's
    faked projection); a regex or truncate mask has already made the column something else, and
    is left as it is. Only the answer's own projection is cast: a reference anywhere else in
    the statement — a filter, a join, an aggregate or any other expression over the column —
    computes on the exact value.
    """
    from provisa.core.catalog_types import is_undeclared_numeric
    from provisa.security.masking import MaskType

    registered = _registered_column(col, alias_to_tid, gov_ctx)
    if registered is None or not is_undeclared_numeric(registered[2]):
        return projected
    if projected is not col:
        entry = gov_ctx.masking_rules.get((registered[0], registered[1]))
        if entry is None or entry[0].mask_type != MaskType.constant:
            return projected
    return exp.Cast(this=projected, to=exp.DataType.build("double precision", dialect="postgres"))


def _is_fake(rule: Any) -> bool:
    """A fake mask: read through the table's faked projection, not substituted (REQ-1494)."""
    from provisa.security.masking import MaskType

    return rule.mask_type == MaskType.fake


def _expand_star(
    alias_to_tid: dict[str, int],
    gov_ctx: GovernanceContext,
    *,
    final: bool = False,
) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Expand SELECT * to explicit columns, filtered by visibility and masked — and, in the
    statement's own answer (``final``), each read as a read of the column returns it
    (:func:`_as_read`)."""
    from provisa.compiler.naming import apply_sql_name

    result: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    for alias, tid in alias_to_tid.items():
        cols = gov_ctx.all_columns.get(tid, [])
        vis = gov_ctx.visible_columns.get(tid)
        for col_name, _ in cols:
            if vis is not None and col_name not in vis:
                continue
            # The answer names the column as the catalog publishes it (physical_to_sql: its alias
            # or its convention name). A column the compiler records no published name for (a
            # context not built for this role's tables) has its convention name (REQ-301).
            out_name = gov_ctx.published_name.get((tid, col_name), apply_sql_name(col_name))
            col_expr = _source_column(gov_ctx, tid, col_name, alias)
            entry = gov_ctx.masking_rules.get((tid, col_name))
            if entry and not _is_fake(entry[0]):
                rule, col_dtype = entry
                masked = mask_expression(rule, col_expr, col_dtype)
                if final:
                    masked = _as_read(masked, col_expr, {alias: tid}, gov_ctx)
                result.append(
                    exp.Alias(
                        this=masked,
                        alias=exp.Identifier(this=out_name, quoted=True),
                    )
                )
            else:
                read = _as_read(col_expr, col_expr, {alias: tid}, gov_ctx) if final else col_expr
                if read is col_expr and out_name == col_expr.name:
                    result.append(col_expr)
                else:
                    read.meta[_GOVERNED] = True
                    result.append(
                        exp.Alias(this=read, alias=exp.Identifier(this=out_name, quoted=True))
                    )
    if not result:
        # Nothing of the tables the star covers is served to the role: refused as a named hidden
        # column is (V003), never read as every column.
        names = ", ".join(sorted(alias_to_tid))
        raise PermissionError(f"no column of {names} is visible to this role")
    return result


# --------------------------------------------------------------------------- #
# Public API                                                                  #
# --------------------------------------------------------------------------- #


def _is_the_answer(select: exp.Select, tree: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``select``'s projection is the statement's own answer: the statement itself, or
    a branch of the set operation the statement is."""
    node: Any = select
    while node is not tree:
        node = node.parent
        if not isinstance(node, exp.SetOperation):
            return False
    return True


def _govern_selects(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    gov_ctx: GovernanceContext,
    *,
    answers: bool = False,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Govern ``tree`` by construction (REQ-039): every registered relation it reads, wherever it
    stands, is replaced by the role's governed relation (:func:`_govern_relations`), so a column
    the role is not served is in no relation the statement reads, and a masked one is its mask
    in every clause. Then each reference is named as its relation exposes it, a whole-row read or
    star over a relation carrying a private column reads the served columns, and a view body's
    select lists are judged against the reader.

    ``answers``: ``tree`` is a read whose rows are the answer (not a fragment of a larger
    statement, and not a write), so its own projection is read as REQ-1961 says."""
    from provisa.compiler.sql_rewrite import bind_schema_qualified_columns
    from provisa.vector.similarity import govern_calls

    # REQ-2204: a column the statement qualifies by its table's schema is read by the table's
    # name before any table is put behind a relation under that name.
    bind_schema_qualified_columns(tree)
    bind_fields(tree, gov_ctx)
    # REQ-423/426: a similarity search names an embedding column the role is served, and is
    # completed with its model and dimensions -- read off the tables as the statement names them.
    for select in list(tree.find_all(exp.Select)):
        if not any(True for _ in select.find_all(exp.Anonymous)):
            continue
        alias_to_tid = {
            _alias_for(t): tid
            for t, tid in _get_tables_from_select(select, gov_ctx)
            if tid is not None
        }
        if alias_to_tid:
            govern_calls(
                select,
                alias_to_tid,
                gov_ctx.embedding_columns,
                gov_ctx.embedding_dims,
                lambda col, a=alias_to_tid: _is_column_visible(col, a, gov_ctx, read_name),
                gov_ctx.role_id,
            )
    # A read is the whole statement, and is pruned to what it reads once governed (:func:`govern`).
    _govern_relations(tree, gov_ctx, only_read=answers)
    _govern_whole_rows(tree, gov_ctx)
    _bind_references(tree, gov_ctx)
    _expand_stars(tree, gov_ctx, answers=answers)
    if answers:
        _read_answer_columns(tree, gov_ctx)
    _judge_view_selects(tree)
    _write_fields_back(tree)
    return _unmark_views(tree)


def _refuse_hidden(col: exp.Column, tid: int, gov_ctx: GovernanceContext) -> None:
    if not _served(gov_ctx, tid, registered_name(gov_ctx, tid, col.name)):
        raise PermissionError(f"[V003] Column {col.name!r} is not visible to this role")


def _served_returning(target: exp.Table, tid: int, gov_ctx: GovernanceContext) -> exp.Returning:
    """The rows a write returns, as the role reads them: its served columns, masked, and none it
    reads as a fake, which only the serving engine computes."""
    from provisa.compiler.naming import apply_sql_name

    alias = _alias_for(target)
    columns: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for physical, dtype in gov_ctx.all_columns.get(tid, []):
        if not _served(gov_ctx, tid, physical):
            continue
        value: exp.Expr = _source_column(gov_ctx, tid, physical, alias)  # pyright: ignore[reportPrivateImportUsage]
        entry = gov_ctx.masking_rules.get((tid, physical))
        if entry is not None:
            if _is_fake(entry[0]):
                continue  # read by no RETURNING (_judge_returned_reads)
            value = mask_expression(entry[0], value, entry[1])
        out = gov_ctx.published_name.get((tid, physical), apply_sql_name(physical))
        columns.append(exp.alias_(value, out, quoted=True))
    if not columns:
        raise PermissionError(f"no column of {alias} is visible to this role")
    return exp.Returning(expressions=columns)


def _read_returned(
    tree: exp.Expr,
    write: exp.Expr,
    target: exp.Table,
    tid: int,
    gov_ctx: GovernanceContext,  # pyright: ignore[reportPrivateImportUsage]
    beside: bool = False,
    rows: Sequence[tuple[exp.Column, str]] = (),
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """The write's RETURNING read over the rows it returns as the role reads them: the write
    returns its served columns, masked, under an internal name, and the role's RETURNING list is
    read over that, where a column the role is not served does not exist. A write at the root
    becomes ``WITH <w> AS (<write> RETURNING <served>) SELECT <its list> FROM <w>``; one already
    in that shape (``WITH w AS (<write> RETURNING ...) SELECT ... FROM w``) keeps it. Either way
    the CTEs the write was led by lead the statement, every name reading what it read before
    (``cte_utils.keep_reads``). ``beside``: the list reads the relations the write read too, so
    each row written is joined, by its key, to the row of the key CTE that wrote it
    (:func:`_keyed_write`), which holds what the list reads of them. ``rows``: the columns of the
    list that read the target's row before the write or after it (:func:`_returned_rows`), each
    returned by the write too, governed, under a name of governance's own."""
    reads = reads_of(tree)
    returning = write.args["returning"]
    served = _served_returning(target, tid, gov_ctx)
    write.set("returning", served)
    alias = _alias_for(target)
    name = f"{KEY_MARK}w"
    _as_exposed(returning, tid, gov_ctx)
    listed = [exp.column(e.alias, table=alias, quoted=True) for e in served.expressions]
    stored = bool(write.meta.get(STORED_NAMES))
    _returned_as_carried(returning, served, alias, tid, gov_ctx, rows, stored)
    if beside or rows:
        # The rows written carry their key here, which no star of the list stands for.
        for star in [e for e in returning.expressions if _is_star(e)]:
            star.replace([c.copy() for c in listed])
    # The role's list itself, not a copy: ``reads`` holds its references.
    read = exp.select(*returning.expressions, copy=False).from_(
        exp.Table(this=exp.to_identifier(name, quoted=True), alias=_table_alias(alias)), copy=False
    )
    if beside:
        matched = []
        for i, k in enumerate(_write_key(tid, gov_ctx)):
            carried = _key_identifier(f"{KEY_MARK}w{i}")
            served.append(
                "expressions",
                exp.Alias(this=exp.column(k, table=alias, quoted=True), alias=carried.copy()),
            )
            matched.append(
                exp.EQ(
                    this=exp.Column(this=carried, table=exp.to_identifier(alias, quoted=True)),
                    expression=exp.column(f"k{i}", table=_KEYS, quoted=True),
                )
            )
        read = read.join(
            exp.Table(this=exp.to_identifier(_KEYS, quoted=True)), on=exp.and_(*matched), copy=False
        )
    own = write.args.get("with_")
    hoisted = list(own.expressions) if own is not None else []
    write.set("with_", None)
    if write is tree:
        written = exp.CTE(this=write, alias=_table_alias(name))
        led = one_with([*hoisted, written], own)
        read.set("with_", led)
        keep_reads(led, reads)
        return read
    cte = write.parent
    assert isinstance(cte, exp.CTE)
    with_ = cte.parent
    assert isinstance(with_, exp.With)
    ctes = list(with_.expressions)
    at = next(i for i, c in enumerate(ctes) if c is cte)
    written = exp.CTE(this=write.pop(), alias=_table_alias(name))
    cte.set("this", read)
    led = one_with([*ctes[:at], *hoisted, written, *ctes[at:]], with_, own)
    tree.set("with_", led)
    keep_reads(led, reads)
    return tree


def _returned_as_carried(
    returning: exp.Returning,
    served: exp.Returning,
    alias: str,
    tid: int,
    gov_ctx: GovernanceContext,
    rows: Sequence[tuple[exp.Column, str]],
    stored: bool,
) -> None:
    """Each of ``rows``, a column of ``returning`` that reads the target's row before the write or
    after it, returned by the write as ``served`` returns the rest -- a served column, masked; one
    the role is not served refused (V003), and a faked one (V006) -- under a name of governance's
    own, which the list reads it by; a star of one is its every such column. ``stored``: each is
    named by the name its column is stored under alone (:func:`_registered_as`)."""
    from provisa.compiler.naming import apply_sql_name

    carried: dict[tuple[str, str], str] = {}

    def carry(row: str, physical: str) -> exp.Column:
        if (row, physical) not in carried:
            carried[(row, physical)] = f"{KEY_MARK}{row}{len(carried)}"
            value: exp.Expr = _source_column(gov_ctx, tid, physical, row)  # pyright: ignore[reportPrivateImportUsage]
            entry = gov_ctx.masking_rules.get((tid, physical))
            if entry is not None:
                value = mask_expression(entry[0], value, entry[1])
            served.append(
                "expressions",
                exp.Alias(this=value, alias=_key_identifier(carried[(row, physical)])),
            )
        return exp.Column(
            this=_key_identifier(carried[(row, physical)]),
            table=exp.to_identifier(alias, quoted=True),
        )

    for col, row in rows:
        if isinstance(col.this, exp.Star):
            if col.parent is not returning:
                raise PermissionError(
                    "[V003] a write names each column it reads, not * inside an expression"
                )
            columns = [c for c, _ in gov_ctx.all_columns.get(tid, []) if _served(gov_ctx, tid, c)]
            for physical in columns:
                _refuse_faked(tid, physical, gov_ctx)
            col.replace(
                [
                    exp.alias_(
                        carry(row, p),
                        gov_ctx.published_name.get((tid, p), apply_sql_name(p)),
                        quoted=True,
                    )
                    for p in columns
                ]
            )
            continue
        physical = _registered_as(col.this, tid, gov_ctx, stored)
        if physical is None or not _served(gov_ctx, tid, physical):
            raise PermissionError(f"[V003] Column {col.name!r} is not visible to this role")
        _refuse_faked(tid, physical, gov_ctx)
        held = carry(row, physical)
        in_list = col.parent is returning
        said = folded_identifier(col.this)
        col.replace(exp.alias_(held, said, quoted=True) if in_list else held)


def _plain_write(write: exp.Expr, role_where: exp.Where | None) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether every expression the role wrote in an UPDATE or DELETE reads only its target: no
    FROM or USING, no WITH and no subquery. Then every column it names is the target's, decided
    here, and the write is governed as written; otherwise its expressions are read in a leading
    CTE over the governed relation (:func:`_keyed_write`)."""
    if write.args.get("from_") or write.args.get("using"):
        return False
    if write.args.get("with_") is not None:
        return False
    parts = [*(write.expressions if isinstance(write, exp.Update) else []), role_where]
    parts += [write.args.get(part) for part in ("order", "limit", "returning")]
    return not any(p is not None and p.find(exp.Query) is not None for p in parts)


def refuse_row_bounds(tree: exp.Expr, gov_ctx: GovernanceContext) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Refuse by name the ORDER BY or LIMIT of an UPDATE or DELETE ``tree`` holds, unless its
    table's source takes it (``write_row_bounds``) and the write is sent there whole, as one
    statement: at the root, reading only its target (:func:`_plain_write`). Written by key, in
    steps, a LIMIT would bound each step."""
    from provisa.compiler.write_admission import refuse_row_bounds as refuse, the_write

    write = the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
    if not isinstance(write, (exp.Update, exp.Delete)):
        return
    tid = _table_id_for_node(write.this, gov_ctx)
    taken: frozenset[str] = frozenset()
    if tid is not None and write is tree and _plain_write(write, write.args.get("where")):
        taken = gov_ctx.write_row_bounds.get(tid, frozenset())
    refuse(write, taken)


def _govern_plain_write(reads: _WriteReads, role_where: exp.Where | None) -> None:
    """An UPDATE or DELETE whose expressions read only its target, governed in place: each name
    they hold is a column of it the role is served, a masked one its mask, or is refused.

    The rows it may write are its grant's (admission: the grant's rows, which are the role's read
    row rule unless the grant states its own, and its U or D rule)."""
    write = reads.write
    parts = [_value_set(e) for e in write.expressions] if isinstance(write, exp.Update) else []
    # An ORDER BY chooses the rows a LIMIT leaves: it is read as the WHERE is.
    for part in [*parts, role_where, write.args.get("order"), write.args.get("limit")]:
        if part is None:
            continue
        _refuse_unnamed_reads(write, part)
        for node, named in list(_names_read(part)):
            if reads.reads_nothing(node, named):
                continue
            if not isinstance(node, exp.Column) or not (
                reads.names_target(node) if node.table else reads.target_registers(node.name)
            ):
                reads.refuse(named)
            _read_masked(reads, node)


def _value_set(assignment: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """What a SET item reads: its value, or, not an assignment, all of it."""
    return assignment.expression if isinstance(assignment, exp.EQ) else assignment


def _read_masked(reads: _WriteReads, col: exp.Column) -> None:
    """Read ``col``, a column of the target, as the role is served it, in place: its mask where it
    is masked (:func:`_target_column` refuses one it is not served)."""
    physical = _target_column(reads.target, col, reads.tid, reads.gov_ctx)
    if (reads.tid, physical) in reads.gov_ctx.masking_rules:
        said = col.copy()
        said.set("this", exp.Identifier(this=physical, quoted=True))
        masked = _maybe_mask_column(said, {col.table: reads.tid}, reads.gov_ctx)
        masked.meta[_GOVERNED] = True
        col.replace(masked)


#: The name of the CTE a write that reads beyond its target reads its keys in.
_KEYS = f"{KEY_MARK}k"


def _write_key(tid: int, gov_ctx: GovernanceContext) -> list[str]:
    """The key a write of table ``tid`` finds its rows by; empty where none is registered."""
    return list(
        gov_ctx.pk_columns.get(tid) or (gov_ctx.kept[tid][1] if tid in gov_ctx.kept else [])
    )


def _keyed_write(
    write: exp.Expr,
    role_where: exp.Where | None,
    target: exp.Table,
    tid: int,
    gov_ctx: GovernanceContext,  # pyright: ignore[reportPrivateImportUsage]
    brought: Sequence[exp.Expr] = (),  # pyright: ignore[reportPrivateImportUsage]
) -> exp.Where:
    """An UPDATE or DELETE whose expressions read beyond its target, governed by construction:
    the role's WHERE, SET values and FROM or USING are read in a leading CTE over the role's
    governed relation of the target (a CTE body cannot see the statement it leads), giving each
    row's key and new values; the write itself holds only compiler-written expressions -- the
    key match and the grant (added by admission). Returns the WHERE it matches the keys by.

    ``brought``: what its RETURNING reads of its FROM or USING (:func:`_returned_beside`), read
    here with the keys. A row of the target several of their rows match is then written, and
    returned, by one of them, as PostgreSQL writes it."""
    from provisa.compiler.write_admission import WriteFormNotSupported

    form = "update_from" if isinstance(write, exp.Update) else "delete_using"
    if form in gov_ctx.write_refused_forms.get(tid, frozenset()):
        raise WriteFormNotSupported(target.name, form)
    key = _write_key(tid, gov_ctx)
    if not key:
        raise PermissionError(
            f"[V006] {target.name!r} has no registered primary key: a write that reads a "
            "subquery or another relation cannot be governed without one"
        )
    alias = _alias_for(target)
    holder = exp.select("*").from_(_plain(target, alias))
    relation = _governed_relation(holder.args["from_"].this, tid, gov_ctx, keys=set(key))
    rel = _relation(relation)
    assert rel is not None
    name = _KEYS
    outputs: list[exp.Expr] = [  # pyright: ignore[reportPrivateImportUsage]
        exp.alias_(
            exp.Column(
                this=_key_identifier(rel.keys[k]),
                table=exp.to_identifier(rel.alias, quoted=True),
            ),
            f"k{i}",
            quoted=True,
        )
        for i, k in enumerate(key)
    ]
    keys = [o.this for o in outputs]
    outputs += [exp.alias_(e.copy(), f"r{i}", quoted=True) for i, e in enumerate(brought)]
    if isinstance(write, exp.Update):
        assignments = list(write.expressions)
        if brought and any(registered_name(gov_ctx, tid, a.this.name) in key for a in assignments):
            raise PermissionError(
                f"[V006] an UPDATE of {target.name!r} that sets its key returns its target's "
                "columns only: name them in RETURNING"
            )
        for i, assignment in enumerate(assignments):
            outputs.append(exp.alias_(assignment.expression.copy(), f"v{i}", quoted=True))
            assignment.set("expression", exp.column(f"v{i}", table=name, quoted=True))
    body = exp.select(*outputs).from_(relation)
    items = []
    from_ = write.args.get("from_")
    if from_ is not None:
        items.append(from_.this)
    items.extend(write.args.get("using") or [])
    for item in items:
        body = body.join(item.copy(), join_type="CROSS")
    if role_where is not None:
        body = body.where(role_where.this.copy())
    if brought:
        body = body.distinct(*(k.copy() for k in keys))
    _as_exposed(body, tid, gov_ctx)
    ref = exp.Table(this=exp.to_identifier(name, quoted=True))
    if isinstance(write, exp.Update):
        write.set("from_", exp.From(this=ref))
    else:
        write.set("using", [ref])
    cte = exp.CTE(this=body, alias=_table_alias(name))
    own = write.args.get("with_")
    # Last of them, it reads each CTE the write itself read, under its name.
    write.set("with_", one_with([*(own.expressions if own is not None else []), cte], own))
    return exp.Where(
        this=exp.and_(
            *(
                exp.EQ(
                    this=exp.column(k, table=alias, quoted=True),
                    expression=exp.column(f"k{i}", table=name, quoted=True),
                )
                for i, k in enumerate(key)
            )
        )
    )


def _govern_conflict(reads: _WriteReads) -> None:
    """``INSERT ... ON CONFLICT DO UPDATE`` may read the row it inserts (``EXCLUDED``) and
    constants, never the existing row: any other name is refused, so no conflict update reads a
    value the role is not served (REQ-039)."""
    conflict = reads.write.args.get("conflict")
    if conflict is None:
        return
    for part in [*(_value_set(e) for e in conflict.expressions), conflict.args.get("where")]:
        if part is None:
            continue
        if part.find(exp.Query) is not None:
            raise PermissionError("[V006] ON CONFLICT DO UPDATE may not read a subquery")
        _refuse_unnamed_reads(reads.write, part)
        for node, named in _names_read(part):
            if reads.reads_nothing(node, named):
                continue
            inserted = isinstance(node, exp.Column) and len(named) == 2
            if (
                not inserted
                or folded(named[0].name) != "excluded"
                or not reads.target_registers(named[1].name)
            ):
                raise PermissionError(
                    f"[V003] ON CONFLICT DO UPDATE may read EXCLUDED and constants, not the "
                    f"existing row's {'.'.join(n.name for n in named)!r}"
                )


def _forms_of(gov_ctx: GovernanceContext, tid: int, physical: str) -> set[str]:
    """Every name a reference reads the registered column ``physical`` by, folded."""
    from provisa.compiler.naming import apply_sql_name

    published = gov_ctx.published.get(tid, {})
    forms = {
        physical,
        apply_sql_name(physical),
        *(n for n, p in published.items() if p == physical),
    }
    return {folded(name) for name in forms}


def _target_column(target: exp.Table, col: exp.Column, tid: int, gov_ctx: GovernanceContext) -> str:
    """The physical name of the column of the written table ``col`` reads, ``col`` named, in
    place, as it is registered whatever letter case it is written in. Refused as a hidden column
    is (V003): one the role is not served, and a name the table registers no column by (its whole
    row, a function of it, a field of a column, a column the model does not know), whether or not
    the role has a list of columns. A faked one is refused too (V006): its value is the row's."""
    db = col.args.get("db")
    whole = db is None or (not target.alias and folded(db.name) == folded(target.db))
    if _registered_column(col, {col.table: tid}, gov_ctx) is None:
        col.set("this", exp.Identifier(this=folded(col.name), quoted=True))
    _refuse_hidden(col, tid, gov_ctx)
    registered = _registered_column(col, {col.table: tid}, gov_ctx)
    physical = registered_name(gov_ctx, tid, col.name)
    if not whole or registered is None or registered[1] != physical:
        raise PermissionError(f"[V003] Column {col.name!r} is not visible to this role")
    _refuse_faked(tid, physical, gov_ctx)
    return physical


#: On a column a write reads of its target: the registered column it is.
_REGISTERED = trusted_mark("provisa_registered_column")


def _exposed_name(tid: int, physical: str, gov_ctx: GovernanceContext) -> str:
    """The name a read finds the registered column ``physical`` of table ``tid`` by."""
    from provisa.compiler.naming import apply_sql_name

    return gov_ctx.published_name.get((tid, physical), apply_sql_name(physical))


def _registered_as(
    name: exp.Expr, tid: int, gov_ctx: GovernanceContext, stored: bool
) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
    """The registered column of table ``tid`` a statement names ``name``, as a SELECT reads it
    (:meth:`_Relation.exposed`): by the name it is published under, else by its own. ``stored``:
    by its own alone. None where the table registers none."""
    columns = [c for c, _ in gov_ctx.all_columns.get(tid, [])]
    if not stored:
        said = folded_identifier(name)
        exact = isinstance(name, exp.Identifier) and name.quoted
        out = {c: _exposed_name(tid, c, gov_ctx) for c in columns}
        found = [c for c, o in out.items() if said == (o if exact else folded(o))]
        served = next((c for c in found if _served(gov_ctx, tid, c)), None)
        if served is not None:
            return served
        # As _Names.own_reads: a column the role is served is written by the name it is stored
        # under, though one it is not served goes by that name.
        if gov_ctx.role_wrote and said in columns and _served(gov_ctx, tid, said):
            return said
        if found:
            return found[0]
    return _column_named(columns, registered_name(gov_ctx, tid, name.name))


def _name_as_registered(reads: _WriteReads, col: exp.Column, stored: bool) -> None:
    """Name ``col``, a column of the target, by the registered column it reads, in place; one
    RETURNING lists keeps the name it was written with as its output's."""
    physical = _registered_as(col.this, reads.tid, reads.gov_ctx, stored)
    if physical is None:
        return  # judged where it is read
    col.meta[_REGISTERED] = physical
    if physical == col.name:
        return
    said = folded_identifier(col.this)
    col.set("this", exp.Identifier(this=physical, quoted=True))
    if isinstance(col.parent, exp.Returning):
        col.replace(exp.alias_(col.copy(), said, quoted=True))


def _name_target_columns(reads: _WriteReads) -> None:
    """Name each column of its target a write names, one it writes or one it reads, by the
    registered column a SELECT of that name reads, in place, before the write is admitted: what
    the grant is judged on, what is written and what is read are then the one column. Left as
    written: a name inside a query of the write, which is read over governed relations and bound
    there, one another relation of the write may have, and one the table registers no column by."""
    write, tid, gov_ctx = reads.write, reads.tid, reads.gov_ctx
    stored = bool(write.meta.get(STORED_NAMES))
    if isinstance(write.this, exp.Schema):
        for listed in write.this.expressions:
            physical = _registered_as(listed, tid, gov_ctx, stored)
            if physical is not None and physical != listed.name:
                listed.replace(exp.Identifier(this=physical, quoted=True))
    assigned = {id(c) for part in _parts_assigned(write) for c in part.find_all(exp.Column)}
    for col in list(write.find_all(exp.Column)):
        if not isinstance(col.this, exp.Identifier):
            continue
        written = id(col) in assigned
        if not written and col.table:
            db = col.args.get("db")
            if db is not None and folded(db.name) != folded(reads.target.db):
                continue  # a field of a column
            inserted = isinstance(write, exp.Insert) and folded(col.table) == "excluded"
            if not inserted and not reads.names_target(col):
                continue
        elif not written:
            if isinstance(write, exp.Merge) or col.find_ancestor(exp.Query, type(write)) != write:
                continue
            if reads.reads_nothing(col, [col.this]) or any(
                reads.gives(item, col.this) is not False for item in reads.source
            ):
                continue
        _name_as_registered(reads, col, stored)
        if written:
            col.meta.pop(_REGISTERED, None)


def _parts_assigned(write: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """Where a write names the columns it writes, an INSERT's own list aside: the left side of
    each item of a SET, and the columns a MERGE's INSERT lists."""
    sets: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    listed: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    if isinstance(write, exp.Update):
        sets += write.expressions
    elif isinstance(write, exp.Insert) and write.args.get("conflict") is not None:
        sets += write.args["conflict"].expressions
    elif isinstance(write, exp.Merge):
        whens = write.args.get("whens")
        for when in whens.expressions if whens is not None else []:
            then = when.args["then"]
            if isinstance(then, exp.Update):
                sets += then.expressions
            elif isinstance(then, exp.Insert) and then.this is not None:
                listed.append(then.this)
    return [e.this for e in sets if isinstance(e, exp.EQ)] + listed


def _as_exposed(tree: exp.Expr, tid: int, gov_ctx: GovernanceContext) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Name each column of the write's target ``tree`` reads (:func:`_name_as_registered`) as the
    role's governed relation of the target exposes it, in place; one the role is not served is
    refused (V003)."""
    for col in tree.find_all(exp.Column):
        physical = col.meta.pop(_REGISTERED, None)
        if physical is None:
            continue
        if not _served(gov_ctx, tid, physical):
            raise PermissionError(f"[V003] Column {col.name!r} is not visible to this role")
        out = _exposed_name(tid, physical, gov_ctx)
        if out != col.name:
            col.set("this", exp.Identifier(this=out, quoted=True))


def _refuse_faked(tid: int, physical: str, gov_ctx: GovernanceContext) -> None:
    entry = gov_ctx.masking_rules.get((tid, physical))
    if entry is not None and _is_fake(entry[0]):
        raise PermissionError(
            f"[V006] a write may not read the faked column {physical!r}: its value is not the "
            "row's. Name the other columns to return them"
        )


#: Where the parser holds a name that reads nothing, by the node and the argument it stands in:
#: an alias, a relation, a named argument, a collation, a joined column (of the joined relations),
#: a window. Every other name outside a column is one, whatever node holds it.
_NAMES_NO_READ: dict[type[exp.Expr], frozenset[str]] = {  # pyright: ignore[reportPrivateImportUsage]
    exp.Alias: frozenset({"alias"}),
    exp.TableAlias: frozenset({"this", "columns"}),
    exp.ColumnDef: frozenset({"this"}),
    exp.Table: frozenset({"this", "db", "catalog"}),
    exp.PropertyEQ: frozenset({"this"}),
    exp.Collate: frozenset({"expression"}),
    exp.Join: frozenset({"using"}),
    exp.Window: frozenset({"alias"}),
}


def _names_no_read(node: exp.Identifier) -> bool:
    above = node.parent
    if isinstance(above, exp.Window) and above.arg_key == "windows":
        return True  # WINDOW w AS (...)
    return above is not None and node.arg_key in _NAMES_NO_READ.get(type(above), ())


def _names_read(part: exp.Expr) -> Iterable[tuple[exp.Expr, list[exp.Expr]]]:  # pyright: ignore[reportPrivateImportUsage]
    """Each name ``part`` reads, with its parts: a column's, and those of each name the parser
    holds outside a column -- the first of ``x.y.f()``, or ``x`` in ``g(x).f()`` -- with what
    follows it. What governance itself put in is not the statement's."""
    from provisa.compiler.write_admission import ADMITTED

    for node in part.find_all(exp.Column, exp.Identifier):
        if _inside_governed(node) or node.meta.get(_GOVERNED) or node.meta.get(ADMITTED):
            continue
        if isinstance(node, exp.Column):
            yield node, list(node.parts)
            continue
        above = node.parent
        if isinstance(above, exp.Column) or node.find_ancestor(exp.DataType) is not None:
            continue
        if _names_no_read(node) or (isinstance(above, exp.Dot) and above.expression is node):
            continue
        parts: list[exp.Expr] = [node]  # pyright: ignore[reportPrivateImportUsage]
        below: exp.Expr = node  # pyright: ignore[reportPrivateImportUsage]
        while isinstance(below.parent, exp.Dot) and below.parent.this is below:
            below = below.parent
            parts.append(below.expression)
        yield node, parts


def _refuse_unnamed_reads(write: exp.Expr, part: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Refuse (V003) a star or COLUMNS ``part`` of ``write`` holds outside a query, but for a star
    that is itself what RETURNING lists (its served columns, :func:`_govern_returning`)."""
    for star in part.find_all(exp.Star, exp.Columns):
        if isinstance(star.parent, exp.Column):
            continue  # judged by the relation it names
        if isinstance(star, exp.Star) and isinstance(star.parent, exp.Returning):
            continue
        if star.find_ancestor(exp.Query, type(write)) is write:
            raise PermissionError(
                "[V003] a write names each column it reads, not * or COLUMNS inside an expression"
            )


def _items_given(item: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """The relations the FROM item ``item`` shows: itself, or those of the join in its parentheses,
    which an alias hides; and those of the joins written on it, whatever it may read of them
    (``cte_utils.shown_to``)."""
    group = isinstance(item, exp.Subquery) and not isinstance(item.this, exp.Query)
    items = _items_given(item.this) if group and not item.args.get("alias") else [item]
    return items + [i for j in item.args.get("joins") or [] for i in _items_given(j.this)]


def _shown(select: exp.Select, node: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """The relations ``select`` shows ``node``, which stands in it: those in its reach
    (:func:`_in_reach`) but for one a SEMI or ANTI join past which ``node`` stands joined."""
    return [item for item in _in_reach(select, node) if shown_to(item, node)]


def _in_reach(select: exp.Select, node: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """Every relation of the FROM of ``select`` for ``node``, which stands in it, but in FROM
    itself those before it where it is LATERAL (as a function is), or that its ON joins; none in
    its WITH, nor in a derived table of its FROM."""
    child = node
    while child.parent is not select:
        assert child.parent is not None
        child = child.parent
    from_ = select.args.get("from_")
    first = _items_given(from_.this) if from_ is not None else []
    joins = select.args.get("joins") or []
    if child.arg_key in ("with_", "from_"):
        return []
    if child.arg_key != "joins":
        return first + [i for j in joins for i in _items_given(j.this)]
    at = next(i for i, j in enumerate(joins) if j is child)
    within = node
    while within.parent is not child:
        assert within.parent is not None
        within = within.parent
    if within.arg_key == "this":
        item = joins[at].this
        lateral = isinstance(item, (exp.Lateral, exp.Unnest)) or (
            isinstance(item, exp.Table) and not isinstance(item.this, exp.Identifier)
        )
        if not lateral or item.args.get("joins"):
            return []
        return first + [i for j in joins[:at] for i in _items_given(j.this)]
    side = first
    for join in joins[: at + 1]:
        comma = not any(join.args.get(k) for k in ("on", "using", "kind", "side", "method"))
        side = _items_given(join.this) if comma else side + _items_given(join.this)
    return side


#: DuckDB's functions of a list and a lambda: what stands after the list is a lambda, whose
#: parameters read nothing. In any other call ``x -> y`` may be JSON's operator, reading ``x``.
_LIST_LAMBDAS = frozenset(
    f"{kind}_{does}"
    for kind in ("list", "array")
    for does in ("filter", "transform", "apply", "reduce")
)


#: What a write's RETURNING reads the row before the write and after it by (PostgreSQL 18).
_RETURNED_ROWS = frozenset({"old", "new"})


def _named_by(item: exp.Expr) -> str | None:  # pyright: ignore[reportPrivateImportUsage]
    """What the relation ``item`` is read by, as PostgreSQL folds it: its alias, or its name."""
    alias = item.args.get("alias")
    ident = alias.this if isinstance(alias, exp.TableAlias) else alias
    if ident is None and isinstance(item, exp.Table):
        ident = item.this
    return folded_identifier(ident) if isinstance(ident, exp.Identifier) else None


def _returned_rows(reads: _WriteReads, returning: exp.Returning) -> list[tuple[exp.Column, str]]:
    """Each column of the write's RETURNING that reads the row before the write or after it, and
    which. Refused by name (V006): either, where the target's engine has no such form; and either
    whole row, as no RETURNING reads one but its served columns."""
    rows: list[tuple[exp.Column, str]] = []
    for col in returning.find_all(exp.Column):
        row = reads.row_of(col)
        if row is None and not col.table and isinstance(col.this, exp.Identifier):
            if (
                folded_identifier(col.this) in _RETURNED_ROWS
                and not reads.target_registers(col.name)
                and reads.near_gives(col, col.this) is False
                and not any(reads.gives(i, col.this) is not False for i in reads.source)
                and not any(_named_by(i) == folded_identifier(col.this) for i in reads.source)
                and _named_by(reads.target) != folded_identifier(col.this)
            ):
                raise PermissionError(
                    f"[V006] RETURNING may not read the whole row {col.name!r}: name each column "
                    "of old or new to return"
                )
        if row is not None:
            rows.append((col, row))
    if rows and not reads.postgres:
        raise PermissionError(
            "[V006] RETURNING old and new, the row before the write and after it, are read on "
            "PostgreSQL 18 alone: the target's engine has no such form"
        )
    return rows


@dataclass(frozen=True)
class _WriteReads:  # REQ-039
    """What the expressions of a write read by each name they hold: a relation of the queries they
    stand in, nearest first, then the write's target or a MERGE's source. A name is answered only
    where what it reads is known on every engine. DuckDB reads ``name.field`` as a field of a
    column ``name`` where the relation of that name has no such column, and the target, which is
    written as it is stored, has the columns the role is not served and those no model knows."""

    write: exp.Expr  # pyright: ignore[reportPrivateImportUsage]
    target: exp.Table
    tid: int
    gov_ctx: GovernanceContext

    @cached_property
    def source(self) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
        """The relations the write reads beside its target: a MERGE's source, an UPDATE's FROM, a
        DELETE's USING."""
        if isinstance(self.write, exp.Merge):
            held = [self.write.args["using"]]
        else:
            from_ = self.write.args.get("from_")
            held = [from_.this] if from_ is not None else []
            held += self.write.args.get("using") or []
        return [i for item in held for i in _items_given(item) if shown_to(i, self.write)]

    @cached_property
    def outer(self) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
        """The query the write stands in, ``WITH w AS (<write>) SELECT ...``; None at the root."""
        return self.write.find_ancestor(exp.Query)

    @cached_property
    def postgres(self) -> bool:
        """Whether PostgreSQL, or one that reads a name as it does, runs the write."""
        return self.gov_ctx.dialects.get(self.tid) == "postgres"

    @cached_property
    def model(self) -> Any:
        from provisa.compiler.relation_columns import model_columns

        return model_columns(self.gov_ctx)

    def _registered(self, relation: exp.Expr) -> int | None:  # pyright: ignore[reportPrivateImportUsage]
        if not isinstance(relation, exp.Table) or names_a_cte_in_scope(relation):
            return None
        return _table_id_for_node(relation, self.gov_ctx)

    def gives(self, relation: exp.Expr, name: exp.Expr, *, any_case: bool = False) -> bool | None:  # pyright: ignore[reportPrivateImportUsage]
        """Whether ``relation``, as it is governed, has a column ``name``; None where nothing
        says. ``any_case``: compared without letter case, as DuckDB does; a registered table's
        columns are, unquoted, on every engine (:meth:`_Relation.exposed`)."""
        from provisa.compiler.relation_columns import columns_given

        if isinstance(name, exp.Star):
            return True
        if not isinstance(name, exp.Identifier):
            return None
        said = folded_identifier(name)
        tid = self._registered(relation)
        if tid is not None:
            any_case = any_case or not name.quoted
            parameters = {folded(p) for p, _ in self.gov_ctx.parameter_columns.get(tid, [])}
            if said in SERVED_WITH_EVERY_TABLE or said in parameters:
                return True
        return columns_given(relation, self.model).has_name(said, any_case=any_case)

    def _around(self, node: exp.Expr) -> Iterable[list[exp.Expr]]:  # pyright: ignore[reportPrivateImportUsage]
        """The relations each query round ``node`` within the write shows it, nearest first."""
        scope = node.find_ancestor(exp.Select, type(self.write))
        while isinstance(scope, exp.Select):
            yield _shown(scope, node)
            scope = scope.find_ancestor(exp.Select, type(self.write))

    def near(self, node: exp.Expr, parts: list[exp.Expr]) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
        """The relation of a query round ``node`` that its qualifier names: the nearest."""
        for shown in self._around(node):
            for item in shown:
                if _relation_reads(item, parts):
                    return item
        return None

    def near_gives(self, node: exp.Expr, name: exp.Expr) -> bool | None:  # pyright: ignore[reportPrivateImportUsage]
        """Whether a query round ``node`` shows it a relation with a column ``name``, which every
        engine then reads; None where one may."""
        known = True
        for shown in self._around(node):
            has = [self.gives(item, name) for item in shown]
            if True in has:
                return True
            known = known and None not in has
        return False if known else None

    def names_target(self, col: exp.Column) -> bool:
        """Whether ``col`` is qualified by a name of the target, in any letter case (DuckDB
        compares names so, quoted or not), its first part for a field of a column, and by none of
        a query round it. The table's own name, where the target has an alias, is that of a
        relation the write reads beside it when one goes by it."""
        if not col.table or self.near(col, list(col.parts)) is not None:
            return False
        qualifier = folded(col.table)
        alias = folded(_alias_for(self.target))
        if alias in (qualifier, folded(col.parts[0].name)):
            return True
        if qualifier != folded(self.target.name):
            return False
        return bool(col.args.get("db")) or all(
            qualifier != folded(item.alias_or_name) for item in self.source
        )

    def row_of(self, col: exp.Column) -> str | None:
        """``old`` or ``new`` where ``col``, in the write's own RETURNING, reads the row before the
        write or after it (PostgreSQL 18): qualified by that name, as PostgreSQL folds it, which no
        relation goes by -- of a query round it, the target, or one the write reads beside it."""
        said = col.args.get("table")
        if not isinstance(said, exp.Identifier) or col.args.get("db") is not None:
            return None
        name = folded_identifier(said)
        returning = self.write.args.get("returning")
        if name not in _RETURNED_ROWS or returning is None:
            return None
        if col.find_ancestor(exp.Returning) is not returning:
            return None
        if not self.postgres:
            if self.near(col, list(col.parts)) is not None:
                return None
        elif self._near_by_folding(col, name):
            return None
        if any(_named_by(item) == name for item in [self.target, *self.source]):
            return None
        return name

    def _near_by_folding(self, col: exp.Column, name: str) -> bool:
        """Whether a query round ``col`` shows it a relation that goes by ``name`` as PostgreSQL
        folds names (:func:`_named_by`), the nearest. Refused by name (V006) where one nearer, or
        any where none does, goes by it in another letter case: an engine that compares names
        without letter case reads ``col`` as that relation's (name_binding's ``_read_apart``)."""
        alike = False
        for shown in self._around(col):
            if any(_named_by(item) == name for item in shown):
                if alike:
                    break
                return True
            alike = alike or any(folded(item.alias_or_name) == name for item in shown)
        if not alike:
            return False
        raise PermissionError(
            f"[V006] {col.sql('postgres')!r} is read as another relation by an engine that "
            "compares names without letter case: give the two relations names that differ by "
            "more than that"
        )

    def target_registers(self, name: str) -> bool:
        """Whether the target registers a column by ``name``, served or not, in any letter case."""
        return any(
            folded(name) in _forms_of(self.gov_ctx, self.tid, c)
            for c, _ in self.gov_ctx.all_columns.get(self.tid, [])
        )

    def reads_nothing(self, node: exp.Expr, parts: list[exp.Expr]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
        """Whether the name ``parts`` is no column: a function's, named in its schema (on
        PostgreSQL ``x.f(...)`` is always one; DuckDB may read it as ``f(x, ...)``), or a
        parameter of a lambda it stands in, by itself: ``x.c`` is a relation's column before it
        is a field of the parameter."""
        called = len(parts) > 1 and not isinstance(parts[1], (exp.Identifier, exp.Star))
        if called and (self.postgres or folded(parts[0].name) == "pg_catalog"):
            return True
        said = folded(parts[0].name)
        within = node.find_ancestor(exp.Lambda) if len(parts) == 1 else None
        while within is not None and not self.postgres:
            call = within.parent
            if (
                isinstance(call, exp.Anonymous)
                and call.name.lower() in _LIST_LAMBDAS
                and call.expressions[0] is not within
                and any(folded(p.name) == said for p in within.expressions)
            ):
                return True
            within = within.find_ancestor(exp.Lambda)
        return False

    def require(self, relation: exp.Expr | None, parts: list[exp.Expr]) -> None:  # pyright: ignore[reportPrivateImportUsage]
        """Refuse (V003) the qualified name ``parts`` unless ``relation``, which its qualifier
        names, has the column. One nothing says the columns of is read on PostgreSQL alone, where
        its name can only be the relation's."""
        if relation is not None:
            at = 1 if folded(parts[0].name) == folded(relation.alias_or_name) else 2
            given = self.gives(relation, parts[at], any_case=True) if at < len(parts) else False
            if given or (given is None and self.postgres and self._registered(relation) is None):
                return
        self.refuse(parts)

    def refuse(self, parts: list[exp.Expr]) -> NoReturn:  # pyright: ignore[reportPrivateImportUsage]
        said = ".".join(p.name for p in parts)
        raise PermissionError(
            f"[V003] nothing says {said!r} is a column this statement may read: qualify a column "
            "by its relation's name, name a query's output with AS, and call a function as "
            "f(column)"
        )

    def qualify(self, col: exp.Column, relation: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]
        """Write the unqualified ``col`` as the column of ``relation`` it is, in place: bare, an
        engine might read it as one of the target's that no model knows."""
        alias = relation.args.get("alias")
        name = alias.this if isinstance(alias, exp.TableAlias) else relation.this
        if not isinstance(name, exp.Identifier) or self.near(col, [name]) is not None:
            self.refuse([col.this])
        col.set("table", name.copy())


def _relation_reads(item: exp.Expr, parts: list[exp.Expr]) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether a reference of ``parts``, its column last, is qualified by the FROM item ``item``:
    by its name, or, unaliased, by its schema and name; in any letter case, as DuckDB reads it."""
    name = folded(item.alias_or_name)
    said = [folded(p.name) for p in parts[:2]]
    if said[0] == name:
        return True
    return isinstance(item, exp.Table) and not item.alias and said == [folded(item.db), name]


def _names_an_output_alone(col: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``col`` is by itself a key of its SELECT's ORDER BY and names one of its outputs,
    which every engine reads first; inside a key's expression it is an input column."""
    key = col.parent
    select = col.find_ancestor(exp.Select)
    if (
        not isinstance(key, exp.Ordered)
        or select is None
        or key.parent is not select.args.get("order")
    ):
        return False
    return isinstance(col, exp.Column) and any(
        isinstance(e, exp.Alias)
        and folded_identifier(e.args["alias"]) == folded_identifier(col.this)
        for e in select.expressions
    )


def _conditions_of_whens(merge: exp.Merge) -> None:
    """Write the WHERE of a WHEN's UPDATE or INSERT (Oracle's form, which no engine here takes) as
    the condition of that WHEN, in place: the same rows are written. Refused (V006) where a later
    WHEN of its kind follows, which a row failing a WHEN's condition would go on to and one
    failing the WHERE would not."""
    whens = merge.args.get("whens")
    clauses = whens.expressions if whens is not None else []
    for at, when in enumerate(clauses):
        then = when.args["then"]
        where = then.args.get("where") if isinstance(then, (exp.Update, exp.Insert)) else None
        if where is None:
            continue
        kind = (bool(when.args.get("matched")), bool(when.args.get("source")))
        if any(
            (bool(w.args.get("matched")), bool(w.args.get("source"))) == kind
            for w in clauses[at + 1 :]
        ):
            raise PermissionError(
                "[V006] a MERGE's UPDATE or INSERT may not hold a WHERE where another WHEN of its "
                "kind follows: state the condition as WHEN ... AND <condition>"
            )
        then.set("where", None)
        stated = when.args.get("condition")
        when.set("condition", where.this if stated is None else exp.and_(stated, where.this))


def _govern_merge_when(reads: _WriteReads, when: exp.When) -> None:
    """A WHEN writes the columns its UPDATE assigns and its INSERT lists; every other column in
    it is read, whatever expression it stands in: the source's, or one of the target's the role is
    served as it is. An unqualified name is written with the relation it is found in. Where no row
    of the target matched, the target is in no scope of it."""
    then = when.args["then"]
    parts = [when.args.get("condition")]
    if isinstance(then, exp.Update):
        parts += [_value_set(e) for e in then.expressions]
    elif isinstance(then, exp.Insert):
        parts.append(then.args.get("expression"))
    by_source = bool(when.args.get("source"))
    source_only = not when.args.get("matched") and not by_source
    for part in parts:
        if part is None:
            continue
        if not source_only:
            _refuse_unnamed_reads(reads.write, part)
        for node, named in list(_names_read(part)):
            if isinstance(node, exp.Column) and reads.names_target(node):
                if source_only:
                    raise PermissionError(
                        f"[V003] a MERGE's WHEN NOT MATCHED may read its source and constants, not "
                        f"the target's {node.name!r}"
                    )
                _served_as_it_is(reads, node)
            elif source_only or reads.reads_nothing(node, named):
                continue
            elif len(named) > 1:
                near = reads.near(node, named)
                read = near or next((i for i in reads.source if _relation_reads(i, named)), None)
                reads.require(read, named)
            else:
                _govern_bare(reads, node, by_source)
    if isinstance(then, exp.Update):
        # SQLGlot writes the left side of every ``=`` of an UPDATE as a column it assigns, without
        # its relation's name; one inside a value is read, and in parentheses keeps it.
        for value in [e.expression for e in then.expressions if isinstance(e, exp.EQ)]:
            for compared in list(value.find_all(exp.EQ)):
                if isinstance(compared.this, exp.Column):
                    compared.set("this", exp.paren(compared.this, copy=False))


def _served_as_it_is(reads: _WriteReads, col: exp.Column) -> None:
    """Refuse ``col``, a reference to the MERGE's target, unless the role reads it as it is."""
    physical = _target_column(reads.target, col, reads.tid, reads.gov_ctx)
    if (reads.tid, physical) in reads.gov_ctx.masking_rules:
        raise PermissionError(
            f"[V003] a MERGE's WHEN may not read the target's masked column {col.name!r}"
        )


def _govern_bare(reads: _WriteReads, node: exp.Expr, by_source: bool) -> None:  # pyright: ignore[reportPrivateImportUsage]
    """Judge an unqualified name of a WHEN: a column of a query round it, else the one of the
    MERGE's source or target known to have it, whose name it is then given."""
    name = node.this if isinstance(node, exp.Column) else node
    near = reads.near_gives(node, name)
    if near or _names_an_output_alone(node):
        return
    if near is None or not isinstance(node, exp.Column) or not isinstance(name, exp.Identifier):
        reads.refuse([name])
    has = [False if by_source else reads.gives(item, name) for item in reads.source]
    if reads.target_registers(name.name):
        if any(h is not False for h in has):
            reads.refuse([name])
        _name_as_registered(reads, node, bool(reads.write.meta.get(STORED_NAMES)))
        reads.qualify(node, reads.target)
        _served_as_it_is(reads, node)
    elif has.count(True) == 1:
        reads.qualify(node, reads.source[has.index(True)])
    else:
        reads.refuse([name])


def _govern_returned_names(reads: _WriteReads, returning: exp.Returning) -> None:
    """Name each column a write's RETURNING reads as the target registers it, by the one name
    :func:`_govern_returning` reads the target under, and refuse any other name (V003): the rows
    a write returns are the target's as it is stored, every column of it. A MERGE's may read its
    source's on PostgreSQL; DuckDB reads the target alone there."""
    alias = reads.target.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else reads.target.this
    source = reads.source if reads.postgres else []
    _refuse_unnamed_reads(reads.write, returning)
    for node, parts in list(_names_read(returning)):
        col = node if isinstance(node, exp.Column) else None
        if col is not None and isinstance(col.this, exp.Star) and col.parent is returning:
            continue  # its served columns (_govern_returning)
        if reads.reads_nothing(node, parts):
            continue
        row = reads.row_of(col) if col is not None else None
        if col is not None and row is not None:
            # The target's row before the write or after it: its column, read by that name, as
            # PostgreSQL folds it, which _govern_returning governs it by.
            col.set("table", exp.to_identifier(row))
            if _REGISTERED not in col.meta:
                _name_as_registered(reads, col, bool(reads.write.meta.get(STORED_NAMES)))
            _target_column(reads.target, col, reads.tid, reads.gov_ctx)
            continue
        targets = col is not None and (not col.table or reads.names_target(col))
        if col is not None and targets and col.name in SERVED_WITH_EVERY_TABLE:
            continue
        if col is not None and targets and (col.table or reads.target_registers(col.name)):
            if _REGISTERED not in col.meta:
                # Left as written until its relation was known (_name_target_columns).
                _name_as_registered(reads, col, bool(reads.write.meta.get(STORED_NAMES)))
            _target_column(reads.target, col, reads.tid, reads.gov_ctx)
            if col.table:
                col.set("table", said.copy())
                col.set("db", None)
                col.set("catalog", None)
        elif len(parts) > 1:
            reads.require(next((i for i in source if _relation_reads(i, parts)), None), parts)
        else:
            has = [reads.gives(item, parts[0]) for item in source] if col is not None else []
            if col is None or has.count(True) != 1:
                raise PermissionError(
                    f"[V003] Column {parts[0].name!r} is not visible to this role"
                )
            reads.qualify(col, source[has.index(True)])


def _judge_returned_reads(reads: _WriteReads, returning: exp.Returning) -> None:
    """Judge a RETURNING read over the rows written as the role reads them
    (:func:`_read_returned`), which leave out a faked column: refuse (V006) one that reads a
    faked column of them, by name, by a star or by the whole row; and, outside a query, an
    unqualified name the target registers no column by (V003). Any other reads those rows, which
    hold no column the role is not served."""
    gov_ctx, tid = reads.gov_ctx, reads.tid
    faked = [
        c
        for c, _ in gov_ctx.all_columns.get(tid, [])
        if _served(gov_ctx, tid, c)
        and (tid, c) in gov_ctx.masking_rules
        and _is_fake(gov_ctx.masking_rules[(tid, c)][0])
    ]
    rows = {folded(_alias_for(reads.target)), folded(reads.target.name)}
    names = {form: c for c in faked for form in _forms_of(gov_ctx, tid, c)}
    if faked:
        _refuse_unnamed_reads(reads.write, returning)
        names |= dict.fromkeys(rows, faked[0])
        for star in returning.find_all(exp.Star):
            if not isinstance(star.parent, exp.Column) and star.find_ancestor(exp.Query) is None:
                _refuse_faked(tid, faked[0], gov_ctx)
    for node, parts in _names_read(returning):
        if reads.reads_nothing(node, parts):
            continue
        if isinstance(node, exp.Column) and reads.row_of(node) is not None:
            continue  # the target's row before the write or after it (_read_returned)
        said = [folded(p.name) for p in parts]
        ours = said[0] in rows and len(parts) > 1
        if reads.near(node, parts) if ours else reads.near_gives(node, _name_of(node)):
            continue
        if ours and isinstance(parts[1], exp.Star):
            if faked:
                _refuse_faked(tid, faked[0], gov_ctx)
            continue
        read = said[1] if ours else said[0]
        if read in names:
            _refuse_faked(tid, names[read], gov_ctx)
        if len(parts) == 1 and node.find_ancestor(exp.Query) is reads.outer:
            known = read in rows or read in SERVED_WITH_EVERY_TABLE
            if not known and not reads.target_registers(read):
                raise PermissionError(f"[V003] Column {read!r} is not visible to this role")


def _is_star(expr: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    return isinstance(expr, exp.Star) or (
        isinstance(expr, exp.Column) and isinstance(expr.this, exp.Star)
    )


def _columns_starred(reads: _WriteReads, item: exp.Expr) -> list[str]:  # pyright: ignore[reportPrivateImportUsage]
    """The names of the columns ``*`` gives of ``item``, a relation the write reads beside its
    target; refused (V006) where nothing says them."""
    from provisa.compiler.relation_columns import columns_given

    given = columns_given(item, reads.model)
    tid = reads._registered(item)
    served = [
        c
        for c, _ in reads.gov_ctx.all_columns.get(tid or 0, [])
        if _served(reads.gov_ctx, tid or 0, c)
    ]
    names: list[str] = []
    for i, said in enumerate(given.named):
        if tid is not None and said and served[i] in said:
            names.append(_exposed_name(tid, served[i], reads.gov_ctx))
        elif len(said) == 1:
            names.append(next(iter(said)))
    if not given.whole or len(names) != len(given.named) or not names:
        raise PermissionError(
            f"[V006] nothing says what columns RETURNING * gives of {item.alias_or_name!r}: name "
            "each column to return"
        )
    return names


def _returned_beside(reads: _WriteReads, returning: exp.Returning) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
    """What the RETURNING of an UPDATE ... FROM or DELETE ... USING reads of the relations it
    reads beside its target, each written in its place, in the list, as the output of the key CTE
    that holds it (:func:`_keyed_write`), where it is read as any SELECT's column is. ``*`` is the
    target's columns, then theirs, as PostgreSQL returns them."""
    brought: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    alias = _alias_for(reads.target)

    def bring(col: exp.Column) -> exp.Column:
        if col not in brought:
            brought.append(col.copy())
        held = exp.column(f"r{brought.index(col)}", table=_KEYS, quoted=True)
        held.meta[_GOVERNED] = True
        return held

    def starred(item: exp.Expr) -> list[exp.Expr]:  # pyright: ignore[reportPrivateImportUsage]
        said = exp.to_identifier(item.alias_or_name, quoted=True)
        return [
            exp.alias_(bring(exp.column(c, table=said.copy(), quoted=True)), c, quoted=True)
            for c in _columns_starred(reads, item)
        ]

    listed: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for expr in returning.expressions:
        if isinstance(expr, exp.Star):
            merged = any(
                j.args.get("using") or j.args.get("method")
                for item in reads.source
                if (j := item.find_ancestor(exp.Join, type(reads.write))) is not None
                and isinstance(j, exp.Join)
            )
            if merged or any(expr.args.values()):
                raise PermissionError(
                    "[V006] RETURNING * of a write that joins its relations by column names, or "
                    "that leaves columns out, is not answered: name each column to return"
                )
            listed.append(exp.Column(this=exp.Star(), table=exp.to_identifier(alias, quoted=True)))
            for item in reads.source:
                listed += starred(item)
            continue
        item = None
        row = isinstance(expr, exp.Column) and reads.row_of(expr) is not None
        if _is_star(expr) and not reads.names_target(expr) and not row:
            item = next((i for i in reads.source if _relation_reads(i, list(expr.parts))), None)
        listed += [expr] if item is None else starred(item)
    returning.set("expressions", listed)

    for node, parts in list(_names_read(returning)):
        if not isinstance(node, exp.Column) or reads.reads_nothing(node, parts):
            continue
        if node.table:
            if reads.near(node, parts) is not None or reads.names_target(node):
                continue
            if reads.row_of(node) is not None:
                continue  # the target's row before the write or after it (_read_returned)
            item = next((i for i in reads.source if _relation_reads(i, parts)), None)
            if item is None:
                continue
            at = 1 if folded(parts[0].name) == folded(item.alias_or_name) else 2
            named = at == len(parts) - 1 and isinstance(node.this, exp.Identifier)
            if not named or reads.gives(item, node.this) is False:
                reads.refuse(parts)
        else:
            if reads.near_gives(node, node.this) is not False:
                continue
            if reads.target_registers(node.name):
                continue  # the row written has it
            has = [reads.gives(i, node.this) for i in reads.source]
            if has.count(True) != 1 or None in has:
                continue  # refused with every name the rows written do not have
            reads.qualify(node, reads.source[has.index(True)])
        held = bring(node)
        in_list = isinstance(node.parent, exp.Returning)
        node.replace(
            exp.alias_(held, folded_identifier(node.this), quoted=True) if in_list else held
        )
    if brought:
        _refuse_whole_rows_beside(reads, returning)
    return brought


def _refuse_whole_rows_beside(reads: _WriteReads, returning: exp.Returning) -> None:
    """Refuse (V006) the target's whole row in a RETURNING that reads another relation, or old or
    new, too: the rows written carry their key, or those rows, there (:func:`_read_returned`)."""
    rows = {folded(_alias_for(reads.target)), folded(reads.target.name)}
    for node, parts in _names_read(returning):
        starred = _is_star(node) and node.parent is not returning
        whole = len(parts) == 1 and not reads.target_registers(parts[0].name)
        if folded(parts[0].name) in rows and (starred or whole):
            raise PermissionError(
                f"[V006] RETURNING may not read the whole row {parts[0].name!r} beside another "
                "relation's columns, or old or new: name each column to return"
            )


def _name_of(node: exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    return node.this if isinstance(node, exp.Column) else node


def _govern_merge(reads: _WriteReads) -> None:
    """A MERGE's source is a read, governed as any is; its ON may read the target's served
    columns, masked; its WHEN conditions and values, those the role is served as they are."""
    write = reads.write
    if write.args.get("using_cond"):
        raise PermissionError("[V006] a MERGE's join is stated in ON, not as USING (columns)")
    on = write.args.get("on")
    if on is not None:
        if on.find(exp.Query) is not None:
            raise PermissionError("[V006] a MERGE's ON may not read a subquery")
        _refuse_unnamed_reads(write, on)
        for node, parts in list(_names_read(on)):
            if isinstance(node, exp.Column) and not node.table:
                if not any(reads.gives(i, node.this) for i in (reads.target, *reads.source)):
                    reads.refuse(parts)
                raise PermissionError(f"[V006] qualify {node.name!r} in the MERGE's ON")
            if isinstance(node, exp.Column) and reads.names_target(node):
                _read_masked(reads, node)
            elif not reads.reads_nothing(node, parts):
                reads.require(
                    next((i for i in reads.source if _relation_reads(i, parts)), None), parts
                )
    whens = write.args.get("whens")
    for when in whens.expressions if whens is not None else []:
        _govern_merge_when(reads, when)


def _govern_write(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    write: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    session_vars: dict[str, str] | None,
    params: list | None,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039, REQ-2074, REQ-2188
    """Admit ``write`` (the statement's one write, at the root or as ``WITH w AS (<write>
    RETURNING ...)``) and govern what it reads (REQ-039): the target stays the base table, since
    a derived table cannot be written, with the grant's rows and the role's U or D rule in its
    WHERE (admission); what the role wrote is read over the governed relation; its RETURNING is
    read over the served, masked columns of the rows it wrote. Returns the statement."""
    from provisa.compiler.write_admission import _target, admit_write

    _name_target(write, gov_ctx)
    if not isinstance(write, exp.TruncateTable):
        named, _listed = _target(write)  # pyright: ignore[reportArgumentType]
        named_id = _table_id_for_node(named, gov_ctx)
        if named_id is not None:  # None: refused by admission
            _name_target_columns(_WriteReads(write, named, named_id, gov_ctx))
    # The CTEs of the statement the write reads where it stands in one of them.
    ahead = ctes_read(write, tree.args["with_"]) if write is not tree else None
    role_where = write.args.get("where") if isinstance(write, (exp.Update, exp.Delete)) else None
    if role_where is not None:
        write.set("where", None)
    admitted = admit_write(write, gov_ctx, session_vars, params)  # pyright: ignore[reportArgumentType]
    kept = admitted.copy()
    if role_where is not None:
        terms = [role_where.this.copy()]
        if kept.args.get("where") is not None:
            terms.append(kept.args["where"].this)
        kept.set("where", exp.Where(this=exp.and_(*terms)))
    named_id = _table_id_for_node(_target(kept)[0], gov_ctx)  # pyright: ignore[reportArgumentType]
    assert named_id is not None  # admitted
    _as_exposed(kept, named_id, gov_ctx)  # it is read again as a statement is
    lead_with(kept, ahead)
    gov_ctx.admitted_write = kept
    if admitted is not write:
        if write is tree:
            tree = admitted
        else:
            write.replace(admitted)
        write = admitted
    target, _listed = _target(write)  # pyright: ignore[reportArgumentType]
    tid = _table_id_for_node(target, gov_ctx)
    assert tid is not None  # admitted
    returning = write.args.get("returning")
    reads = returning is not None and returning.find(exp.Query) is not None
    written = _WriteReads(write, target, tid, gov_ctx)
    rows = _returned_rows(written, returning) if returning is not None else []
    brought: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    if isinstance(write, exp.Update):
        # REQ-039: a column the role is not served cannot be set.
        for assignment in write.expressions:
            if isinstance(assignment, exp.EQ) and isinstance(assignment.this, exp.Column):
                _refuse_hidden(assignment.this, tid, gov_ctx)
    if isinstance(write, (exp.Update, exp.Delete)):
        granted = write.args.get("where")
        if _plain_write(write, role_where):
            _govern_plain_write(written, role_where)
            where = role_where
        else:
            if returning is not None and written.source:
                brought = _returned_beside(written, returning)
            where = _keyed_write(write, role_where, target, tid, gov_ctx, brought)
            reads = returning is not None
        terms = [w.this for w in (where, granted) if w is not None]
        write.set("where", exp.Where(this=exp.and_(*terms)) if terms else None)
    elif isinstance(write, exp.Insert):
        _govern_conflict(written)
    elif isinstance(write, exp.Merge):
        _govern_merge(written)
    if returning is None:
        return tree
    if reads:
        if rows:
            # The rows written carry old and new under governance's names there.
            _refuse_whole_rows_beside(written, returning)
        _judge_returned_reads(written, returning)
        return _read_returned(tree, write, target, tid, gov_ctx, beside=bool(brought), rows=rows)
    _govern_returned_names(written, returning)
    _govern_returning(write, gov_ctx, frozenset(row for _, row in rows))
    return tree


def _govern_returning(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    rows: AbstractSet[str] = frozenset(),
) -> None:
    """The rows a write returns (``RETURNING``) are read like a SELECT's: a star is the role's
    served columns, masked; a named column the role is not served is refused (V003), and one it
    reads as a fake (V006), by name or star, as only the serving engine computes it; a served
    column is masked, and any other expression computes over the masked values. Without this a
    write handed back what the role may not read -- ``DELETE ... RETURNING *`` every column.
    ``rows``: ``old`` and ``new`` where they read the target's row before the write and after it
    (:func:`_returned_rows`), each governed as the target is; a star of one is its columns."""
    from provisa.compiler.write_admission import _target  # noqa: PLC0415

    returning = tree.args.get("returning")
    if returning is None:
        return
    table, _listed = _target(tree)  # pyright: ignore[reportArgumentType]  # an admitted write
    tid = _table_id_for_node(table, gov_ctx)
    if tid is None:
        return  # an unregistered target is refused by the write's admission
    alias_to_tid = {**dict.fromkeys(rows, tid), _alias_for(table): tid, table.name: tid}
    governed: list[exp.Expr] = []  # pyright: ignore[reportPrivateImportUsage]
    for expr in returning.expressions:
        if isinstance(expr, exp.Star) or (
            isinstance(expr, exp.Column) and isinstance(expr.this, exp.Star)
        ):
            for column, _dtype in gov_ctx.all_columns.get(tid, []):
                if _served(gov_ctx, tid, column):
                    _refuse_faked(tid, column, gov_ctx)
            said = expr.args.get("table") if isinstance(expr, exp.Column) else None
            row = folded_identifier(said) if isinstance(said, exp.Identifier) else ""
            governed.extend(_expand_star({row if row in rows else _alias_for(table): tid}, gov_ctx))
            continue
        col = expr.this if isinstance(expr, exp.Alias) else expr
        for ref in list(expr.find_all(exp.Column)) if not isinstance(expr, exp.Column) else [expr]:
            if not _is_column_visible(ref, alias_to_tid, gov_ctx):
                raise PermissionError(f"[V003] Column {ref.name!r} is not visible to this role")
        if isinstance(col, exp.Column):
            masked = _maybe_mask_column(col, alias_to_tid, gov_ctx)
            if masked is col:
                governed.append(expr)
            else:
                name = expr.args["alias"].copy() if isinstance(expr, exp.Alias) else col.this.copy()
                governed.append(exp.Alias(this=masked, alias=name))
            continue
        for ref in list(expr.find_all(exp.Column)):
            masked = _maybe_mask_column(ref, alias_to_tid, gov_ctx)
            if masked is not ref:
                ref.replace(masked)
        governed.append(expr)
    returning.set("expressions", governed)


def govern_fragment(tree: exp.Expr, gov_ctx: GovernanceContext) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``tree`` — a read that becomes part of a larger statement (a view's body) — with the
    role's row filters, masks and column visibility applied. No row cap and no sampling: those
    bound the statement the fragment is put into.

    The fragment is returned without governance's marks, as its text would read: what is put
    into it (a view's body, in place of the view's table) is the administrator's, and the
    statement it becomes part of is governed again, every table of that body under the reader's
    rules. Left marked, everything inside the view's governed relation -- the body put in
    included -- would read as governance's own and be passed over, its tables read with no
    row rule. Its identifiers alone are marked as governance's (:data:`OWN_IDENTIFIER`): the
    statement is validated with them in it, and what is put into it keeps none."""
    governed = _govern_selects(tree, gov_ctx)
    for node in governed.walk():
        node.meta.pop(_GOVERNED, None)
        node.meta.pop(_RELATION, None)
        node.meta.pop(_BOUND, None)
        if isinstance(node, exp.Identifier):
            node.meta[OWN_IDENTIFIER] = True
    return governed


def apply_governance(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    session_vars: dict[str, str] | None = None,
    params: list | None = None,
) -> str:  # REQ-002, REQ-038, REQ-263, REQ-264, REQ-266, REQ-267
    """Apply governance (RLS, masking, visibility, LIMIT) to the statement ``tree`` — and, to a
    data write, its admission (compiler/write_admission.py: the write right and the role's write
    grant for the operation -- its columns, presets, rows and check, REQ-2074).

    ``session_vars`` are the request's session variables and ``params`` its bound values; a
    write's row-filter check reads both. A read's are resolved by the pipeline after this stage.

    Returns the governed SQL string: the statement governed as a tree and written once
    (:func:`governed_tree`).
    """
    from provisa.observability.stage_trace import trace_stage

    governed = governed_tree(tree, gov_ctx, session_vars, params).sql(dialect="postgres")
    trace_stage("govern.out", governed)
    return governed


def governed_tree(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    session_vars: dict[str, str] | None = None,
    params: list | None = None,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039, REQ-913
    """:func:`apply_governance` of the statement ``tree`` -- one whose views may be expanded in
    it, marked (REQ-039; ``view_read.semantic_trees``) -- as a tree: the governed statement the
    pipeline carries on. ``tree`` is governed in place, its ``govern.in`` traced by its caller as
    :func:`govern`'s callers trace theirs."""
    from provisa.compiler.view_expand import marks_withheld

    with marks_withheld():  # REQ-039: an error governing a marked statement names no mark
        return govern(tree, gov_ctx, session_vars, params)


def govern(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    session_vars: dict[str, str] | None = None,
    params: list | None = None,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-039, REQ-913
    """:func:`apply_governance` on a statement already a tree: the governed statement, as a tree.
    ``tree`` is governed in place; the statement returned may be a new root (a ceiling put round
    a LIMIT it cannot lower)."""
    from provisa.compiler.name_binding import bind_written_columns
    from provisa.compiler.relation_columns import model_columns
    from provisa.compiler.sql_rewrite import GOVERNED_STATEMENT
    from provisa.compiler.write_admission import the_write
    from provisa.core.session_terms import expand_list_settings

    flatten_leftmost_join_groups(tree)
    hidden = parenthesised_join_tables(tree, gov_ctx)
    if hidden:
        raise PermissionError(f"[V006] {parenthesised_join_message(hidden[0])}")
    # REQ-039: a statement holds at most one write, at its root or as WITH w AS (<write>
    # RETURNING ...) SELECT ... FROM w; it is a write wherever it stands.
    write = the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types parse_one as Expr
    writes = write is not None
    gov_ctx.admitted_write = None
    if write is not None:
        if isinstance(write, exp.Merge):
            _conditions_of_whens(write)
        bind_fields(tree, gov_ctx)
        bind_written_columns(tree, model_columns(gov_ctx))
        tree = _govern_write(tree, write, gov_ctx, session_vars, params)

    tree = _govern_selects(tree, gov_ctx, answers=not writes)
    # REQ-2188: a variable of several values reads as a list in an IN; the rest are resolved by the
    # pipeline after this stage.
    expand_list_settings(tree, session_vars or {})

    # Apply LIMIT ceiling (REQ-005): most restrictive of the role-level ceiling and
    # any per-table ceiling on a table referenced by the query.
    # A ceiling bounds the rows a READ returns; a write returns none, and what it may write
    # is its admission's to decide.
    bound = None if writes else _effective_ceiling(tree, gov_ctx)
    gov_ctx.row_limit = None
    gov_ctx.list_limit = None
    if bound is not None:
        from provisa.compiler.list_cap import cap_lists

        def columns_of(table: exp.Expr) -> list[str] | None:  # pyright: ignore[reportPrivateImportUsage]
            relation = _relation(table)
            if relation is not None:
                # REQ-039: a governed relation's columns are the ones it serves.
                return [
                    out for out, physical in relation.columns if physical not in relation.hidden
                ]
            if not isinstance(table, exp.Table):
                return None
            tid = _table_id_for_node(table, gov_ctx)
            if tid is None or tid not in gov_ctx.all_columns:
                return None
            return [name for name, _type in gov_ctx.all_columns[tid]]

        # REQ-005 (amended 2026-10-24): and each list the read nests, at the same ceiling.
        if cap_lists(tree, bound.limit, columns_of):
            gov_ctx.list_limit = bound

    if bound is not None:
        from provisa.compiler.row_limit import binds_tree

        if binds_tree(tree, bound.limit):
            gov_ctx.row_limit = bound
        tree = _limit_ceiling(tree, bound.limit)
    elif gov_ctx.sample_size is not None and not writes:
        tree = _limit_ceiling(tree, gov_ctx.sample_size)
    if not writes:
        # Last, once every pass that reads a relation's columns has: a read's governed relations
        # serve only the outputs it reads, so an engine, and a live source asked through it,
        # reads no other column (a path column it does not read is not extracted at all).
        keep_each_read(
            tree,
            [
                (s, r.alias, r.physical)
                for s in tree.find_all(exp.Subquery)
                if (r := _relation(s)) is not None
            ],
        )
    # REQ-039: what its lowering checks it by (sql_rewrite.refuse_ungoverned_reads).
    tree.meta[GOVERNED_STATEMENT] = True
    return tree


def _effective_ceiling(tree, gov_ctx: GovernanceContext):  # REQ-005, REQ-263, REQ-1949
    """The smallest applicable row ceiling and whose it is -- the role's, or a table's the
    statement reads (compiler/row_limit.RowLimit); None when none applies. The role's wins a tie."""
    from provisa.compiler.row_limit import ROLE, TABLE, RowLimit

    candidates: list[RowLimit] = []
    if gov_ctx.limit_ceiling is not None:
        candidates.append(RowLimit(gov_ctx.limit_ceiling, ROLE))
    if gov_ctx.table_ceilings:
        for tbl_node in tree.find_all(exp.Table):
            tid = _table_id_for_node(tbl_node, gov_ctx)
            if tid is not None and tid in gov_ctx.table_ceilings:
                candidates.append(RowLimit(gov_ctx.table_ceilings[tid], TABLE))
    return min(candidates, key=lambda c: c.limit) if candidates else None


def apply_row_cap(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    cap: int | None,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-005, REQ-913
    """Inject or cap a query's LIMIT to ``cap`` (no-op when ``cap`` is None), in place; the
    statement returned is a new root where a subquery is put round it (:func:`_limit_ceiling`)."""
    return tree if cap is None else _limit_ceiling(tree, cap)


def _limit_ceiling(tree: exp.Expr, ceiling: int) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """Bound a query's row count by ``ceiling`` (AST — inspect the LIMIT node, never regex the
    text), in place; the statement returned is a new root where a subquery is put round it.

    A literal LIMIT above the ceiling is lowered; a missing LIMIT is added. A non-literal LIMIT
    (parameter or expression, whose value is unknown at govern time) is wrapped in a subquery with a
    constant outer LIMIT, so the ceiling still bounds the result — min(inner, ceiling) — and stays
    valid on engines that reject expressions in LIMIT.
    """
    node = tree if isinstance(tree, (exp.Select, exp.Union)) else tree.find(exp.Select)
    if node is None:
        raise ValueError("_limit_ceiling: query has no SELECT/UNION to bound")

    limit = node.args.get("limit")
    if limit is None:
        node.limit(ceiling, copy=False)
        return tree
    val = limit.expression
    if isinstance(val, exp.Literal) and not val.is_string:
        if int(val.name) > ceiling:
            node.limit(ceiling, copy=False)
        return tree  # within the ceiling — left as it is

    sub = exp.Subquery(this=tree, alias=exp.TableAlias(this=exp.to_identifier("_govern_capped")))
    return exp.select("*").from_(sub).limit(ceiling)


def extract_sources(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    ctx: CompilationContext,
) -> set[str]:
    """The source_ids the governed statement ``tree`` reads (for routing); read, never changed.

    Each registered table the statement reads counts, a row rule's included: a rule may read a
    table the role is not served, kept in another source, and the statement then federates
    (REQ-1366) -- routed to the served tables' source alone, its catalogs would be dropped and
    the rule would read whatever that source holds at the same ``schema.table``.
    """
    held = table_sources(ctx)
    return {held[tid] for tid in read_table_ids(tree, gov_ctx)}


def table_sources(ctx: CompilationContext) -> dict[int, str]:  # REQ-1366
    """The source of each registered table by id: a table of the role's surface as its
    ``TableMeta`` places it, every other registered table as ``ctx.registry`` does."""
    held = {table.table_id: table.source_id for table in ctx.registry}
    held.update((meta.table_id, meta.source_id) for meta in ctx.tables.values())
    return held


def read_table_ids(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
) -> list[int]:
    """The registered tables the governed statement ``tree`` reads, by id, rule tables included."""
    ids: list[int] = []
    for tbl in physical_tables(tree):
        tid = _table_id_for_node(tbl, gov_ctx)
        if tid is not None and tid not in ids:
            ids.append(tid)
    return ids


def reduce_sources_for_routing(  # REQ-863, REQ-913
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    gov_ctx: GovernanceContext,
    ctx: CompilationContext,
    inlined_table_ids: set[int],
) -> set[str]:
    """Routing source set AFTER the post-governance optimization stage (REQ-863).

    The optimization stage may REMOVE sources — hot/API tables inlined as VALUES CTEs, or
    union-pruned. Routing (decide_route) MUST consume this reduced set, not the pre-optimization
    governed source set, so a query whose second source is fully inlined collapses to a single
    live source and routes DIRECT instead of federated.

    A source is dropped only when every one of its tables referenced by the query was inlined or
    pruned; a source with any remaining live table stays. ``inlined_table_ids`` are the registered
    tables inlined, by id: two tables of the query may have one name, and the query carries a table
    under its semantic name where the optimizer has its physical one. ``tree`` is the governed
    statement, read, never changed.
    """
    held = table_sources(ctx)
    return {held[tid] for tid in read_table_ids(tree, gov_ctx) if tid not in inlined_table_ids}
