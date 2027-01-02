# Copyright (c) 2026 Kenneth Stott
# Canary: f3a1b2c4-d5e6-7890-abcd-ef1234567890
# (run scripts/canary_stamp.py on this file after creating it)

"""SQL validator: enforce GraphQL-equivalent access rules on raw SQL.

Rules:
  V001 – FROM-clause table's domain must be in role's domain_access (or domain_access empty).
  V002 – Every JOIN ON condition must match an approved relationship (source_col = target_col).
          Exception: JOINs to 'meta' or 'ops' domain tables are implicitly authorized (traversal only).
  V003 – Referenced columns must be visible to this role.
  V004 – (retired) Cyclic join graphs were pruned; no check runs for it.
  V005 – Masked columns must not appear in WHERE or HAVING clauses (prevents plaintext inference).
  V006 – Every relation must be a registered table (or a CTE, or a pure row generator), for every
          role including domain_access ["*"]: a table function or unregistered name reaches the
          engine's internals or its host filesystem, not governed data. Nor does a statement the
          role wrote name a registered table's row type (row_types). Nor does a statement, or a
          view it reads, hold a column form only DuckDB has (column_forms).
  V007 – No call of a function that reads or acts on its server outside the governed tables, or
          of one of the product's own (transpiler.server_functions), or of ``fail`` with more
          than one argument, which names the error it raises.
  V008 – No name of Provisa's own (``_provisa_...``) for a table, a column, a CTE or an output.
  V009 – No call, in a statement as its caller wrote it, of a function that is none of
          PostgreSQL's, the engine's or Provisa's, nor a query command the role may use
          (called_functions, judged before the statement is prepared).

Security model / layer responsibilities:
  Layer 0 – Introspection filtering (schema_gen): the GraphQL schema, SQL catalog, and
            column list exposed to a role contain only tables in its domain_access and
            columns passing visible_to. Inaccessible objects are invisible at discovery
            time — they cannot be queried, autocompleted, or inferred to exist.
  Layer 1 – Public access: all identities see data in domains with no access restriction.
  Layer 2 – Domain access (V001): gates which tables a role may query.
  Layer 3 – Row-level security (RLS): injected WHERE predicates (stage2) restrict which
            rows are visible within an allowed domain, regardless of SQL structure.
  Layer 4 – Column visibility (V003) and masking: restricts which columns are visible and
            replaces sensitive values with masked output in query results.
  Layer 5 – Predicate guard (V005): blocks masked columns from WHERE/HAVING to prevent
            plaintext inference against masked output.

  V002 is governance policy, not a hard security boundary. It marks approved traversal
  paths between tables a role already has access to. A role cannot use an unapproved join
  to reach data outside its Layer 2 domain grant or past Layers 3–5 content controls — so
  circumventing V002 does not expose data the role couldn't obtain through two separate
  queries. V002 exists to enforce allowed roads and provide an audit surface for
  deliberate circumvention, not to be the last line of defence.
"""

# Requirements: REQ-001, REQ-002, REQ-038, REQ-039, REQ-040, REQ-041, REQ-263, REQ-264, REQ-265, REQ-266

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from provisa.compiler.sql_where import SERVED_WITH_EVERY_TABLE
from provisa.compiler import temp_tables
from provisa.compiler.column_forms import column_forms
from provisa.compiler.cte_utils import cte_in_scope, folded, names_a_cte_in_scope, shown_to
from provisa.transpiler import dialects, sqlglot_ext
from provisa.transpiler.node_names import pg_call_name
from provisa.compiler.governed_relation import reserved_names_written
from provisa.compiler.params import IMPLIED_VALUE
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from provisa.compiler.name_binding import (
    ItemsShown,
    NameNotBound,
    bind_written_columns,
    items_around_each,
)
from provisa.compiler.relation_columns import (
    RECORD_FUNCTION_COLUMNS,
    columns_given,
    model_columns,
)
from provisa.compiler.row_types import row_types_named
from provisa.compiler.sql_rewrite import context_derived
from provisa.compiler.sql_selection import MOST_TAKEN, MOST_WAYS, recursing_walk
from provisa.compiler.sql_types import key_list
from provisa.compiler.walk_checks import is_withheld
from provisa.core.domain_policy import reserved_name_message
from provisa.core.source_type_descriptor import types_with
from provisa.compiler.stage2 import (
    GovernanceContext,
    approved_join_key,
    key_name,
    misread_keys,
    bind_fields,
    in_a_condition,
    flatten_leftmost_join_groups,
    parenthesised_join_message,
    parenthesised_join_tables,
    names_read,
    read_name,
)
from provisa.security.rights import (
    TRAVERSABLE_DOMAINS,
    listed_only_message,
    missing_capability_message,
    reaches_domain,
    unserved_join_message,
)
from provisa.transpiler.server_functions import postgres_functions, refused_in_a_governed_statement
from provisa.transpiler.xml_syntax import MAPPINGS

if TYPE_CHECKING:
    from provisa.compiler.join_guard import CompositeKeys, RelationshipKey, Unrelated


# The functions sqlglot's PostgreSQL reader takes for unnest under other names: it reads
# ``explode(a)`` and ``pg_catalog.explode(a)`` as it reads ``pg_catalog.unnest(a)``, an Explode.
# PostgreSQL has no such functions, so a user's schema may.
_EXPLODE_NAMES = frozenset({"EXPLODE", "EXPLODE_OUTER", "POSEXPLODE", "POSEXPLODE_OUTER"})
# Likewise ``split_by_string(s, d)`` as ``string_to_array(s, d)``, a StringToArray (REQ-2204).
_STRING_TO_ARRAY_NAMES = frozenset({"SPLIT_BY_STRING"})


class PostgresAsWritten(dialects.Postgres):
    """PostgreSQL as the validator reads it (REQ-039, REQ-266): a function is read by the name it
    is written with -- ``explode`` is an unknown function, never PostgreSQL's unnest."""

    Parser = sqlglot_ext.PostgresAsWrittenParser


sqlglot_ext.PostgresAsWrittenParser.FUNCTIONS = {
    name: build
    for name, build in Postgres.Parser.FUNCTIONS.items()
    if name not in _EXPLODE_NAMES | _STRING_TO_ARRAY_NAMES
}


#: The dialect a statement is parsed in for validation (:func:`validate_sql`).
READ = PostgresAsWritten


def as_postgres(tree: Any) -> Any:  # REQ-913
    """``tree``, read in :data:`READ`, as PostgreSQL's own reader reads the statement, in place:
    each call :class:`PostgresAsWritten` reads by its written name built as PostgreSQL builds it
    (``explode`` as its unnest, ``split_by_string`` as string_to_array). The client's statement is
    parsed once, as written, and both readings are of that one parse. The statement returned is
    ``tree``, or the call built where the statement is one."""
    renamed = _EXPLODE_NAMES | _STRING_TO_ARRAY_NAMES
    functions = {name: Postgres.Parser.FUNCTIONS[name] for name in renamed}
    return _calls_built(tree, functions, Postgres)


def calls_as_read(tree: Any) -> Any:  # REQ-913
    """``tree`` with each call it holds as an :class:`exp.Anonymous` built as :data:`READ`'s
    parser builds that call, in place: a built tree (the Cypher translator's) may name a call
    SQLGlot types -- ``transform``, ``json_extract_scalar``, ``trunc`` -- by its name alone, which
    writes the same text but which a parse of that text reads as the typed node (a Transform), the
    node each engine renders by its own name. The statement returned is ``tree``, or the call built
    where the statement is one."""
    return _calls_built(tree, {**READ.Parser.FUNCTIONS, **_PARSED_CALLS}, READ)


def lambdas_as_read(tree: exp.Expr) -> None:  # REQ-913
    """Each lambda's reads of its own variables in ``tree`` held as a parse holds them, in place:
    a built lambda (the Cypher translator's ``x -> x."a"``) may read a member of its variable as a
    column of a relation named ``x``, which writes the same text but which a parse of that text
    reads as a Dot over the variable (sqlglot's parser, _replace_lambda), so no scope check takes
    the variable for a relation. An inner lambda is read before the lambda holding it, as the
    parser reads it."""
    parser = READ.Parser()
    for node in reversed(list(tree.find_all(exp.Lambda, bfs=False))):
        node.set("this", parser._replace_lambda(node.this, node.expressions))


def _keyword_alias(ident: exp.Identifier) -> bool:  # REQ-913
    """Whether ``ident`` is a result column's name (``expr AS name``) that :data:`READ`'s parser
    reads as quoted: a keyword it takes only after AS (``AS on``, ``AS from``), which PostgreSQL
    writes bare and every other engine must quote."""
    parent = ident.parent
    if not isinstance(parent, exp.Alias) or ident.arg_key != "alias":
        return False
    keyword = Postgres.Tokenizer.KEYWORDS.get(ident.name.upper())
    return keyword is not None and keyword not in READ.Parser.ALIAS_TOKENS


def names_as_read(tree: exp.Expr) -> None:  # REQ-913
    """Each name in ``tree`` held as a parse of its PostgreSQL text holds it, in place. Its text
    decides what a builder cannot know: an identifier is quoted where PostgreSQL's writer quotes
    it (a reserved word, ``AS "on"``) and not quoted elsewhere (False, never unset), and an
    unqualified call of no typed node (an Anonymous) is named as that writer names it (upper
    case). Every engine then writes the built tree as it writes the parse: ``[on]`` on SQL
    Server, the call's name as the parse spells it on BigQuery."""
    generator = Postgres().generator()
    for ident in tree.find_all(exp.Identifier):
        written_quoted = generator.identifier_sql(ident).startswith(Postgres.IDENTIFIER_START)
        ident.set("quoted", written_quoted or _keyword_alias(ident))
    for call in tree.find_all(exp.Anonymous):
        parent = call.parent
        qualified = isinstance(parent, exp.Dot) and call is parent.expression
        if isinstance(call.this, str) and not qualified:
            call.set("this", generator.normalize_func(call.this))


def built_as_read(tree: Any) -> Any:  # REQ-913
    """A built tree (a surface's own, never parsed from text) held as a parse of its text holds
    it, in place: its relation aliases (:func:`relation_aliases_as_read`), its calls
    (:func:`calls_as_read`), its lambdas (:func:`lambdas_as_read`) and its names
    (:func:`names_as_read`). Every check of a built tree -- the entry's access check
    (:func:`validate_sql`) and the pipeline's governance -- reads it through this one reading.
    The statement returned is ``tree``, or the call built where the statement is one."""
    relation_aliases_as_read(tree)
    tree = calls_as_read(tree)
    lambdas_as_read(tree)
    names_as_read(tree)
    return tree


def _json_object_as_read(args: list[exp.Expr]) -> exp.Expr:  # REQ-913
    """A built ``JSON_OBJECT(k1, v1, k2, v2, ...)`` as :data:`READ`'s parser reads its text
    (pg_syntax._pg_json_object): of an array (``'{...}'``, ``ARRAY[...]``, or a cast to an array
    type such as ``CAST(NULL AS TEXT[])``) PostgreSQL's plain call; any other SQL's object of
    key/value pairs, a JSONObject. Its pairs are refused as the parse refuses them: a key with no
    value."""
    first: exp.Expr | None = args[0] if args else None
    while isinstance(first, exp.Binary):  # the call's first token, as of_array reads it
        first = first.this
    if (
        isinstance(first, exp.Array)
        or (isinstance(first, exp.Literal) and first.is_string and first.this.startswith("{"))
        or (isinstance(first, exp.Cast) and first.to.is_type(exp.DataType.Type.ARRAY))
    ):
        return exp.Anonymous(this="json_object", expressions=args)
    if len(args) % 2:
        raise ValueError(f"JSON_OBJECT: the key {args[-1].sql()} has no value")
    pairs = [
        exp.JSONKeyValue(this=key, expression=value)
        for key, value in zip(args[::2], args[1::2], strict=True)
    ]
    return exp.JSONObject(expressions=pairs, return_type=False, encoding=False)


# The calls READ reads with a function parser of its own (FUNCTION_PARSERS), which a built tree
# names as an Anonymous: each built as that parser builds the call's text (calls_as_read).
_PARSED_CALLS: Mapping[str, Any] = {"JSON_OBJECT": _json_object_as_read}


def _calls_built(tree: Any, functions: Mapping[str, Any], dialect: type[Postgres]) -> Any:
    """``tree`` with each Anonymous call ``functions`` names (by its upper-cased name) built by
    that builder, as sqlglot's parser builds a call it reads, in place. An inner call is built
    before the call holding it, so the outer one takes the inner one's built node."""
    for node in reversed(list(tree.find_all(exp.Anonymous, bfs=False))):
        if isinstance(node.parent, exp.Dot) and node.arg_key == "expression":
            # A qualified call (pg_catalog.to_hex(x)) is read as the call of that name: the
            # parser builds only a bare one, so pg_catalog.to_hex never becomes HEX.
            continue
        build = functions.get(node.name.upper())
        if build is None:
            continue
        args = list(node.expressions)
        # As sqlglot's parser calls a builder: one that takes the dialect is called with it.
        try:
            built = build(args)
        except TypeError:
            built = build(args, dialect=dialect())
        if node is tree:
            return built
        node.replace(built)
    return tree


@dataclass
class ValidationViolation:
    code: str
    message: str
    #: V002: the two registered tables the statement combines outside a relationship.
    tables: tuple[int, int] | None = None


class GovernanceRefused(PermissionError):
    """A statement governance refuses, with the violations it is refused for: a PermissionError
    as before, whose violations a caller may read -- the NL retry gives the registered path between
    the tables a V002 names back to the model (REQ-603)."""

    def __init__(self, violations: list[ValidationViolation]) -> None:
        from provisa.compiler.view_expand import without_marks  # noqa: PLC0415

        # REQ-039: a violation of a marked statement may name a view body's marked alias; the
        # mark never leaves the server.
        violations = [replace(v, message=without_marks(v.message)) for v in violations]
        super().__init__("; ".join(f"[{v.code}] {v.message}" for v in violations))
        self.violations = violations
        # REQ-2222: answered by the app's PermissionError handler under this stable code.
        self.code = "data.governance_refused"
        self.params: dict[str, object] = {
            "violations": [{"code": v.code, "message": v.message} for v in violations]
        }


def validate_sql(  # REQ-001, REQ-002, REQ-038, REQ-266, REQ-913
    sql: exp.Expr,
    ctx: CompilationContext,
    gov_ctx: GovernanceContext,
    role: dict,
    raw_tables: list[dict],
    *,
    bypass_relationship_guard: bool = False,
    bypass_uncovered_relationships: bool = False,
    table_functions: frozenset[str] = frozenset(),
    view_commands: Mapping[str, dict] | None = None,
) -> list[ValidationViolation]:
    """Validate SQL against role-scoped GraphQL-equivalent access rules.

    ``sql``: the statement's tree (REQ-913: text only at the client boundary, read once where
    it is received) -- a parse of the client's text or a surface's built tree, held as a parse
    holds it (:func:`built_as_read`) -- judged on a copy and left as it was.

    ``view_commands``: the registered code commands, by the lower-cased name a statement calls
    them by, that a view's definition may call (:func:`view_command`).

    REQ-039: the statement is judged twice, as written and with its identifiers folded as
    PostgreSQL folds them (unquoted in lower case, quoted exactly), and refused for what either
    reading refuses. The folded reading is what the engine executes; the written one is what stage
    2 matches its rules against, name for name. A spelling only one of them resolves -- ``C.ssn``
    over ``FROM bank.customer c`` -- is refused, so no column reaches the engine past either.
    Where folding changes no identifier of the statement (:func:`_folding_changes`) the two
    readings are one tree, judged once (REQ-2403)."""
    from provisa.compiler.view_expand import marks_withheld  # noqa: PLC0415

    with marks_withheld():  # REQ-039: an error judging a marked statement names no mark
        return _validate_sql(
            sql,
            ctx,
            gov_ctx,
            role,
            raw_tables,
            bypass_relationship_guard=bypass_relationship_guard,
            bypass_uncovered_relationships=bypass_uncovered_relationships,
            table_functions=table_functions,
            view_commands=view_commands,
        )


def _validate_sql(
    sql: exp.Expr,
    ctx: CompilationContext,
    gov_ctx: GovernanceContext,
    role: dict,
    raw_tables: list[dict],
    *,
    bypass_relationship_guard: bool,
    bypass_uncovered_relationships: bool,
    table_functions: frozenset[str],
    view_commands: Mapping[str, dict] | None,
) -> list[ValidationViolation]:
    # REQ-913: the tree, read as a parse of its text reads it; the copy is judged.
    written = built_as_read(sql.copy())
    # REQ-039: named before a step below reads the columns such a form stands for.
    refused_forms = column_forms(written)
    if refused_forms:
        return [ValidationViolation("V006", message) for message in refused_forms]
    flatten_leftmost_join_groups(written)  # as stage 2 does: a leftmost group is the flat join
    bind_fields(written, gov_ctx, structured=True)  # as stage 2 does: a field reads its column
    # As stage 2 does, next: each column is judged at the table its schema names (REQ-2204).
    try:
        bind_written_columns(written, model_columns(gov_ctx))
    except NameNotBound as refused:
        return [ValidationViolation("V006", str(refused).removeprefix("[V006] "))]
    _qualified_calls_as_calls(written)
    _view_command_columns(written, view_commands or {})
    readings = [written]
    if _folding_changes(written):
        readings.append(normalize_identifiers(written.copy(), dialect="postgres"))

    seen: set[tuple[str, str, tuple[int, int] | None]] = set()
    violations: list[ValidationViolation] = reserved_name_violations(written)
    for tree in readings:
        for v in _violations(
            tree,
            ctx,
            gov_ctx,
            role,
            raw_tables,
            bypass_relationship_guard=bypass_relationship_guard,
            bypass_uncovered_relationships=bypass_uncovered_relationships,
            table_functions=table_functions,
            view_commands=view_commands or {},
        ):
            key = (v.code, v.message, v.tables)
            if key not in seen:
                seen.add(key)
                violations.append(v)
    return violations


def reserved_name_violations(tree: exp.Expr) -> list[ValidationViolation]:  # REQ-266
    """V008 for each name the statement writes that begins with Provisa's own prefix, wherever it
    stands -- a relation, its alias or its column list, a column, a CTE, an output. Governance and
    the stages after it write such names into the statement and find their own relations by them;
    a role's in their place would be taken for governance's. A view's own rules are in the
    statement already, under names governance marked as its own; the view's SQL is judged."""
    return [
        ValidationViolation("V008", reserved_name_message("SQL", name))
        for name in reserved_names_written(tree)
    ]


_POSTGRES = Postgres()


def _folding_changes(tree: exp.Expr) -> bool:  # REQ-039, REQ-2403
    """Whether PostgreSQL's folding changes any identifier of ``tree``: the dialect's own rule,
    the one ``normalize_identifiers`` applies, asked of each identifier's name."""
    return any(
        _POSTGRES.normalize_identifier(exp.Identifier(this=i.this, quoted=i.quoted)).this != i.this
        for i in tree.find_all(exp.Identifier)
    )


# The FROM items a parse gives a TableAlias, never a bare identifier.
_ALIASED_RELATIONS = (exp.Table, exp.Subquery, exp.Unnest, exp.Lateral, exp.Values, exp.CTE)


def relation_aliases_as_read(tree: exp.Expr) -> None:  # REQ-913
    """Each relation's alias in ``tree`` held as a parse holds it: a built tree may carry it as a
    bare identifier (SQLGlot's ``alias_`` on a table, as the Cypher translator builds its FROM
    items), which writes the same text but which a parse of that text reads as a TableAlias, the
    node the scope checks name a relation by.

    A scalar subquery a select list names is no relation: SQLGlot's ``alias_`` (``.as_``) holds
    its name on the subquery itself, where a parse of ``(SELECT ...) AS x`` holds an Alias over the
    subquery, the node every stage reads a result column's name from (name_as_postgres renamed
    the built one ``?column?``)."""
    # Innermost first: an outer projection is rebuilt over its inner ones already read.
    for node in reversed(list(tree.find_all(exp.Subquery, bfs=False))):
        alias = node.args.get("alias")
        if (
            alias is None
            or node.arg_key != "expressions"
            or not isinstance(node.parent, exp.Select)
        ):
            continue
        name = alias.this if isinstance(alias, exp.TableAlias) else alias
        node.set("alias", None)
        node.replace(exp.Alias(this=node.copy(), alias=name))
    for node in tree.find_all(*_ALIASED_RELATIONS):
        alias = node.args.get("alias")
        if isinstance(alias, exp.Identifier):
            node.set("alias", exp.TableAlias(this=alias))


def _qualified_calls_as_calls(tree: exp.Expr) -> None:  # REQ-039, REQ-2167
    """Read a schema-qualified call sqlglot takes for a column as the call it is, in place.

    sqlglot parses ``pg_catalog."cume_dist"(x) WITHIN GROUP (ORDER BY y)`` -- and a qualified
    call with FILTER -- as a column whose name is the call and whose relation is the schema,
    where ``pg_catalog."lower"(x)`` is a Dot of the schema and the call. As a column it is
    refused, its schema naming no relation in scope, and the columns inside it are never
    judged. It becomes the Dot every other qualified call is: a function call, whose arguments,
    ORDER BY and FILTER are judged as the expressions they are. The call is recognized by its
    node -- a WithinGroup, or a Filter over a function or a WithinGroup -- and any other shape
    stays a column, judged as one (REQ-039)."""
    for col in list(tree.find_all(exp.Column)):
        call = col.this
        if isinstance(call, exp.Filter):
            call = call.this
        if not isinstance(call, (exp.WithinGroup, exp.Func)):
            continue
        qualifiers = [col.args[k] for k in ("catalog", "db", "table") if col.args.get(k)]
        col.replace(exp.Dot.build([*qualifiers, col.this]))


# The model as the rules look it up (REQ-2403). Each index reads every table or relationship of the
# role's context, so it is kept on that context (sql_rewrite.context_derived), never built for a
# statement. A model change replaces the context, and its indexes with it: a rule is judged against
# the current model. An index holds the maps it was read from, so a map put in their place is never
# taken for them, and every statement of the role shares it, so it is read-only.


@dataclass(frozen=True)
class TableIndexes:
    """A role's tables, by id and by the field name a statement may name one by."""

    tables: Mapping[str, TableMeta]
    by_id: Mapping[int, TableMeta]
    id_by_field: Mapping[str, int]


def _table_indexes(ctx: CompilationContext) -> TableIndexes:
    return TableIndexes(
        ctx.tables,
        MappingProxyType({meta.table_id: meta for meta in ctx.tables.values()}),
        MappingProxyType({name: meta.table_id for name, meta in ctx.tables.items()}),
    )


def table_indexes(ctx: CompilationContext) -> TableIndexes:
    """:class:`TableIndexes` of ``ctx``, kept for every statement of it."""
    return context_derived(ctx, "table_indexes", _table_indexes)


@dataclass(frozen=True)
class RegisteredJoins:  # REQ-603, REQ-1586
    """The joins registered relationships approve, as the join guard compares a statement's."""

    keys: frozenset[RelationshipKey]  #: :func:`relationship_keys`
    pairs: frozenset[tuple[int, int, str, str]]  #: :func:`column_pairs` of ``keys``
    related: frozenset[tuple[int, int]]  #: the tables a pair of ``pairs`` is between
    composite: CompositeKeys
    computed: frozenset[tuple[int, int, str, str]]  #: :func:`computed_joins`, its first
    constants: frozenset[tuple[int, int, str, str]]  #: :func:`computed_joins`, its second
    #: The context's maps the joins were read from; none for joins of no context.
    read_from: tuple[Any, ...] = ()

    @classmethod
    def of(
        cls,
        keys: Collection[RelationshipKey],
        computed: Collection[tuple[int, int, str, str]] = (),
        constants: Collection[tuple[int, int, str, str]] = (),
        read_from: tuple[Any, ...] = (),
    ) -> RegisteredJoins:
        from provisa.compiler.join_guard import composite_keys

        pairs = frozenset(column_pairs(keys))
        return cls(
            keys=frozenset(keys),
            pairs=pairs,
            related=frozenset((a, b) for a, b, _, _ in pairs),
            composite=composite_keys(keys),
            computed=frozenset(computed),
            constants=frozenset(constants),
            read_from=read_from,
        )


def _registered_joins(ctx: CompilationContext) -> RegisteredJoins:
    computed, constants = computed_joins(ctx)
    return RegisteredJoins.of(
        relationship_keys(ctx), computed, constants, read_from=(ctx.tables, ctx.joins)
    )


def registered_joins(ctx: CompilationContext) -> RegisteredJoins:
    """:class:`RegisteredJoins` of ``ctx``, kept for every statement of it."""
    return context_derived(ctx, "registered_joins", _registered_joins)


class _PrimaryKeys:
    """:func:`registered_primary_keys` of the registered tables last asked after. The list is
    published whole and replaced, never changed in place (``AppState.tables``)."""

    def __init__(self) -> None:
        self._held: tuple[list[dict], Mapping[int, frozenset[str]]] | None = None

    def of(self, raw_tables: list[dict]) -> Mapping[int, frozenset[str]]:
        held = self._held
        if held is None or held[0] is not raw_tables:
            held = (raw_tables, MappingProxyType(registered_primary_keys(raw_tables)))
            self._held = held
        return held[1]


def kept_primary_keys(
    ctx: CompilationContext, raw_tables: list[dict]
) -> Mapping[int, frozenset[str]]:
    """:func:`registered_primary_keys` of ``raw_tables``, kept for every statement of ``ctx``
    judged against that list."""
    return context_derived(ctx, "primary_keys", lambda _ctx: _PrimaryKeys()).of(raw_tables)


def _violations(
    tree: exp.Expr,
    ctx: CompilationContext,
    gov_ctx: GovernanceContext,
    role: dict,
    raw_tables: list[dict],
    *,
    bypass_relationship_guard: bool,
    bypass_uncovered_relationships: bool,
    table_functions: frozenset[str],
    view_commands: Mapping[str, dict],
) -> list[ValidationViolation]:
    """Every rule's violations in one reading of the statement (:func:`validate_sql`)."""
    violations: list[ValidationViolation] = []
    violations += _check_registered_relations(tree, gov_ctx, ctx, table_functions, view_commands)
    violations += _check_unreadable_shapes(tree, gov_ctx)
    violations += _check_row_types(tree, gov_ctx, ctx)

    tables = table_indexes(ctx)
    domain_access: list[str] = role["domain_access"]

    violations += _check_domain_access(tree, gov_ctx, tables.by_id, domain_access)
    # REQ-2249, REQ-2226: a code command a view's definition calls reads its table arguments; they
    # are the view's inputs, each judged as the read the call makes of it -- the statement the
    # call's code is given (:func:`table_read`), run as the reader -- so a reader the call's read
    # would be refused is refused the view in the same words. Judged by its columns too: a table
    # the reader reaches no domain of is in no compiled context of its, so no domain rule can
    # see it, and only its columns' grants refuse it, as they refuse a direct read.
    for read in view_command_reads(tree, view_commands):
        violations += _violations(
            read,
            ctx,
            gov_ctx,
            role,
            raw_tables,
            bypass_relationship_guard=bypass_relationship_guard,
            bypass_uncovered_relationships=bypass_uncovered_relationships,
            table_functions=frozenset(),
            view_commands={},
        )
    if not bypass_relationship_guard:
        # REQ-603: however the statement relates its tables -- a join of any spelling, a CTE, a
        # derived table, a subquery -- every pairing of their columns is a registered
        # relationship.
        violations += tables_outside_relationships(
            tree,
            gov_ctx,
            registered_joins(ctx),
            tables.by_id,
            bypass_uncovered=bypass_uncovered_relationships,
            primary_keys=kept_primary_keys(ctx, raw_tables),
            ctx=ctx,
        )
    # A table named by its field name (the domain-prefixed ``sa__orders``) is admitted by
    # _check_registered_relations through ctx.tables; its columns are judged by the same rule.
    violations += _check_column_visibility(tree, gov_ctx, tables.id_by_field)
    violations += _check_masked_in_predicate(tree, gov_ctx)
    violations += _check_masked_in_xmltable(tree, gov_ctx)
    violations += _check_xml_mappings(tree)
    violations += _check_server_functions(tree)

    return violations


# --------------------------------------------------------------------------- #
# V006 – Registered relations only                                             #
# --------------------------------------------------------------------------- #

# Table functions that only generate rows from their arguments — no engine state, no file or
# network read. XMLTABLE reads the document it is passed, and a document cannot reach outside
# itself (provisa.federation.duckdb_pg_xml); what it is passed is the statement's own, governed as
# the statement is (_check_masked_in_xmltable).
_ROW_GENERATORS = (exp.GenerateSeries, exp.ExplodingGenerateSeries, exp.XMLTable)
#: The functions :data:`READ` reads as a typed node only when written by their PostgreSQL name, by
#: that name. A subclass (``Posexplode``) is another function, so a node is matched by exact type.
_TYPED_TABLE_FUNCTIONS: dict[type[exp.Expr], str] = {
    exp.Explode: "unnest",
    exp.StringToArray: "string_to_array",  # REQ-2204: Grafana reads the search path with it
}


def client_table_function(tbl: exp.Table, table_functions: Collection[str]) -> bool:
    """Whether FROM item ``tbl`` reads one of ``table_functions``: PostgreSQL's own, unqualified
    or in pg_catalog, never a function of that name in another schema or catalog (a user's
    ``evil.unnest``). A schema-qualified ``pg_catalog.unnest(...)`` is read by sqlglot as an
    Explode, not by its name: it is PostgreSQL's unnest all the same (REQ-2204). Only that Explode
    -- in :data:`READ`, ``explode`` and its kin are read by their own names, so an Explode was
    written ``unnest``; a subclass (``Posexplode``) is another function."""
    if not _postgres_own(tbl):
        return False
    return _client_call(tbl.this, table_functions)


def _postgres_own(tbl: exp.Table) -> bool:
    """Whether the function FROM item ``tbl`` calls is written unqualified or in pg_catalog."""
    return not tbl.catalog and tbl.db in ("", "pg_catalog")


def _client_call(target: exp.Expr, table_functions: Collection[str]) -> bool:
    """Whether the call ``target`` is, by its name, one of ``table_functions``. PostgreSQL's own
    is matched as PostgreSQL reads the name: quoted, exactly, so ``"JSONB_EACH"`` is another
    function."""
    if isinstance(target, exp.Anonymous):
        name = target.name.lower()
        quoted = isinstance(target.this, exp.Identifier) and target.this.quoted
        if quoted and target.name != name and name in postgres_functions():
            return False
        return name in table_functions
    written = _TYPED_TABLE_FUNCTIONS.get(type(target))
    return written is not None and written in table_functions


#: PostgreSQL's functions that give the rows of the JSON they are passed, and read nothing else.
#: Its ``json_populate_record`` and kin are not among them: their row type names a table.
_JSON_ROWS = frozenset(
    f"{kind}_{gives}"
    for kind in ("json", "jsonb")
    for gives in (
        "array_elements",
        "array_elements_text",
        "each",
        "each_text",
        "object_keys",
        "to_record",
        "to_recordset",
    )
) | {"jsonb_path_query", "jsonb_path_query_tz"}


def _lateral_violation(  # REQ-001, REQ-266
    lateral: exp.Lateral, table_functions: Collection[str]
) -> ValidationViolation | None:
    """V006 for what ``lateral`` reads -- LATERAL, APPLY, LATERAL VIEW -- unless it is a subquery
    or VALUES, whose own relations are judged where they stand, or a call, unqualified or in
    pg_catalog, that FROM admits: a row generator, unnest, a client table function, or a function
    of the JSON it is passed (:data:`_JSON_ROWS`).

    A registered command is not admitted here: its call is run, and its table arguments judged,
    only where it stands as a table (``command_localize``, :func:`view_command_reads`). So a name
    of ``table_functions`` is admitted only where it is PostgreSQL's own."""
    target = lateral.this
    if isinstance(target, (exp.Subquery, exp.Values)):
        return None
    *qualifiers, call = target.flatten() if isinstance(target, exp.Dot) else [target]
    # A qualifier is a name: ``f(x).y`` reads a member of what a call gives.
    schema = [q.name if isinstance(q, exp.Identifier) else None for q in qualifiers]
    if schema in ([], ["pg_catalog"]) and (
        isinstance(call, (*_ROW_GENERATORS, exp.Unnest))
        or _client_call(call, _JSON_ROWS | {"unnest"})
        or (
            isinstance(call, exp.Func)
            and _client_call(call, table_functions)
            and pg_call_name(call) in postgres_functions()
        )
    ):
        return None
    return not_governed(call)


def not_governed(call: exp.Expr) -> ValidationViolation:
    fn = pg_call_name(call).upper() if isinstance(call, exp.Func) else "?"
    return ValidationViolation("V006", f"Table function {fn!r} is not a governed relation")


def _unknown_relations(tree: exp.Expr) -> list[ValidationViolation]:  # REQ-001, REQ-266
    """V006 for each item standing where a statement reads a relation -- FROM, a join, USING, a
    parenthesised item -- that is of no kind the relation checks judge (:data:`_RELATIONS`, or a
    query in parentheses), or that a write names as its target and is no table. Refused by
    default: a kind not listed is never passed."""
    items: list[exp.Expr] = []
    unknown: list[exp.Expr] = []
    for node in tree.find_all(exp.Insert, exp.Update, exp.Delete, exp.Merge):
        if isinstance(node.parent, exp.When):
            continue  # a MERGE's action, on the MERGE's own target
        target = node.this.this if isinstance(node.this, exp.Schema) else node.this
        if not isinstance(target, exp.Table):
            unknown.append(target)
    for node in tree.find_all(exp.From, exp.Join, exp.Merge, exp.Delete, exp.Subquery):
        if isinstance(node, (exp.Merge, exp.Delete)):
            using = node.args.get("using") or []
            items += using if isinstance(using, list) else [using]
        elif not (isinstance(node, exp.Subquery) and isinstance(node.this, exp.Query)):
            items.append(node.this)
    unknown += [item for item in items if not isinstance(item, _RELATIONS)]
    return [
        ValidationViolation("V006", f"{type(item).__name__.upper()} is not a governed relation")
        for item in unknown
    ]


def view_command(tbl: exp.Table, view_commands: Mapping[str, dict]) -> dict | None:
    """REQ-2249: the registered code command FROM item ``tbl`` calls inside a view's definition,
    or None.

    A view whose definition calls a code command is landed and read only from its stored table
    (``mv.view_read``): the command runs when the view is built, never when it is read. So where
    the V-rules judge that definition for a reader -- marked where it is expanded
    (``view_expand.VIEW_MARK``, which no statement a role writes can name) -- the call is a
    governed relation, and its table arguments are the view's inputs
    (:func:`view_command_inputs`). Anywhere else, a call is admitted only as a command the reader
    may call (``table_functions``)."""
    target = tbl.this
    if tbl.catalog or tbl.db or not isinstance(target, exp.Anonymous):
        return None
    command = view_commands.get(target.name.lower())
    if command is None:
        return None
    return command if _in_view_body(tbl) else None


def _in_view_body(node: exp.Expr) -> bool:
    """Whether ``node`` is inside an administrator's view body, marked where it was expanded
    (``view_expand.VIEW_MARK``), which no statement a role writes can name."""
    from provisa.compiler.view_expand import marked_view  # noqa: PLC0415

    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Subquery) and marked_view(parent.alias) is not None:
            return True
        parent = parent.parent
    return False


def _view_command_columns(tree: exp.Expr, view_commands: Mapping[str, dict]) -> None:
    """REQ-2249: in place, a star read from a call :func:`view_command` admits as the columns the
    command declares it returns, qualified by the call's alias. A call's rows have no columns any
    rule can trace through a star, so a join on the view's columns would be taken for one relating
    nothing (V002); its declared columns are what its rows carry, and what the view is built
    with."""
    for tbl in list(tree.find_all(exp.Table)):
        command = view_command(tbl, view_commands)
        select = tbl.parent.parent if isinstance(tbl.parent, exp.From) else None
        if command is None or not isinstance(select, exp.Select) or select.args.get("joins"):
            continue
        alias = tbl.alias or None
        # REQ-1159: each column under the name consumers query it by.
        from provisa.core.models import queried_name

        names = [queried_name(c) for c in command.get("output_columns") or []]
        expressions: list[exp.Expr] = []
        for item in select.expressions:
            star = isinstance(item, exp.Star) or (
                isinstance(item, exp.Column)
                and isinstance(item.this, exp.Star)
                and item.table in ("", alias)
            )
            if star:
                expressions += [exp.column(name, table=alias, quoted=True) for name in names]
            else:
                expressions.append(item)
        select.set("expressions", expressions)


#: The argument kinds that name a table a call reads (models.FunctionArgument.arg_kind).
_TABLE_ARGUMENTS = frozenset({"table_ref", "result_set"})


def view_command_inputs(tree: exp.Expr, view_commands: Mapping[str, dict]) -> list[exp.Table]:
    """The tables each call :func:`view_command` admits in ``tree`` reads: its table arguments
    (REQ-2226), as relations, in first-reference order. An argument that is no table name is a
    relation nothing governs, said as one (V006 names it)."""
    read: list[exp.Table] = []
    for tbl in tree.find_all(exp.Table):
        command = view_command(tbl, view_commands)
        if command is None:
            continue
        for named in command_table_arguments(tbl, command):
            if named.sql() not in {t.sql() for t in read}:
                read.append(named)
    return read


def command_table_arguments(tbl: exp.Table, command: dict) -> list[exp.Table]:
    """The tables the call ``tbl`` of ``command`` is given as its table arguments (REQ-2226), as
    relations, in argument order."""
    return [named for named, _ in _command_table_reads(tbl, command)]


def _command_table_reads(tbl: exp.Table, command: dict) -> list[tuple[exp.Table, list[str]]]:
    """Each table argument of the call ``tbl`` of ``command``, as a relation, with the columns
    the command declares it reads of it (none: every column the role sees), in argument order."""
    values = list(tbl.this.expressions)
    reads: list[tuple[exp.Table, list[str]]] = []
    for i, argument in enumerate(command.get("arguments") or []):
        if argument.get("arg_kind") not in _TABLE_ARGUMENTS or i >= len(values):
            continue
        value = values[i]
        named = (
            exp.to_table(value.this, dialect="postgres")
            if isinstance(value, exp.Literal) and value.is_string
            else exp.table_(value.sql(dialect="postgres"))
        )
        reads.append((named, [c["name"] for c in argument.get("columns") or []]))
    return reads


def table_read(table: exp.Table, columns: list[str]) -> exp.Select:
    """The statement a code call's table argument is read with (REQ-2226): its declared
    ``columns``, or every column the role sees. Each column is qualified by its table, so a
    refusal of one names the table it was read from -- to the call's code, and to a reader of a
    view over the call, who never named the column (:func:`view_command_reads`)."""
    projection = (
        [exp.column(c, table=table.name, quoted=True) for c in columns] if columns else [exp.Star()]
    )
    return exp.select(*projection).from_(table.copy())


def view_command_reads(tree: exp.Expr, view_commands: Mapping[str, dict]) -> list[exp.Select]:
    """The reads each call :func:`view_command` admits in ``tree`` makes of its table arguments
    (:func:`table_read`), in first-reference order, each once."""
    reads: dict[str, exp.Select] = {}
    for tbl in tree.find_all(exp.Table):
        command = view_command(tbl, view_commands)
        if command is None:
            continue
        for named, columns in _command_table_reads(tbl, command):
            read = table_read(named, columns)
            reads.setdefault(read.sql(dialect="postgres"), read)
    return list(reads.values())


def _check_registered_relations(  # REQ-001, REQ-266
    tree: exp.Expr,
    gov_ctx: GovernanceContext,
    ctx: CompilationContext,
    table_functions: frozenset[str] = frozenset(),
    view_commands: Mapping[str, dict] | None = None,
) -> list[ValidationViolation]:
    """Every relation the statement reads is a registered table, a CTE, or a row generator,
    wherever it stands: what follows LATERAL is judged as what stands without it
    (:func:`_lateral_violation`), and an item of any other kind is refused
    (:func:`_unknown_relations`).

    Checked for EVERY role: ``domain_access: ["*"]`` widens which DOMAINS a role reads, never
    what counts as governed data. Anything else is engine internals or the engine host —
    ``duckdb_secrets()`` prints http-secret headers (a ClickHouse X-ClickHouse-Key) in clear text,
    ``duckdb_databases()`` attached DSNs, ``read_csv('/etc/passwd')`` and a quoted
    ``"/path/x.csv"`` (DuckDB's replacement scan) read host files."""
    violations = _unknown_relations(tree)
    for lateral in tree.find_all(exp.Lateral):
        refused = _lateral_violation(lateral, table_functions)
        if refused is not None:
            violations.append(refused)
    for tbl in tree.find_all(exp.Table):
        target = tbl.this
        if isinstance(target, _ROW_GENERATORS) and _postgres_own(tbl):
            continue
        if client_table_function(tbl, table_functions):
            continue  # REQ-2190: a statement of the catalog, on the role that runs client SQL
        if view_commands and view_command(tbl, view_commands) is not None:
            continue  # REQ-2249: its table arguments are judged as the view's inputs
        if not isinstance(target, exp.Identifier):
            violations.append(not_governed(target))
            continue
        if names_a_cte_in_scope(tbl):
            continue  # a CTE, the statement's own or an embedded statement's (EXISTS, COLLECT)
        if not tbl.db and tbl.name in temp_tables.names():
            continue  # REQ-615: the session's own temporary table, no model object
        said = f"{tbl.db}.{tbl.name}" if tbl.db else tbl.name
        listed = ctx.listed_only.get(said)
        if listed is not None:
            # REQ-1132: list is metadata only, and said so.
            violations.append(
                ValidationViolation("V001", listed_only_message(ctx.role_id or "", listed))
            )
            continue
        # A registered table is named by its semantic/physical name (table_map) or, unqualified, by
        # its field name — the domain-prefixed ``sa__orders`` form a domain_prefix schema exposes.
        field_named = not tbl.db and tbl.name in ctx.tables
        if _resolve_table_id(tbl, gov_ctx) is None and not field_named:
            ref = f"{tbl.db}.{tbl.name}" if tbl.db else tbl.name
            system_domain = ctx.missing_capability.get(ref)
            if system_domain is not None:
                # REQ-1132: in no schema of this role for want of a capability, and said so.
                violations.append(
                    ValidationViolation(
                        "V001", missing_capability_message(ctx.role_id or "", system_domain)
                    )
                )
                continue
            violations.append(
                ValidationViolation("V006", f"Relation {ref!r} is not a registered table")
            )
    return violations


def _check_row_types(  # REQ-039
    tree: exp.Expr, gov_ctx: GovernanceContext, ctx: CompilationContext
) -> list[ValidationViolation]:
    """V006 for each registered table's row type a role's own statement names
    (:func:`~provisa.compiler.row_types.row_types_named`). A statement a surface built casts to
    its columns' own types, and a view's body is its administrator's: neither is the role's. The
    refusal does not say what the type is of: the table may be one the role is not to know of."""
    if not gov_ctx.role_wrote:
        return []
    return [
        ValidationViolation("V006", f"Type {node.sql(dialect='postgres')} is not served")
        for node in row_types_named(tree, ctx)
        if not _in_view_body(node)
    ]


def _check_unreadable_shapes(  # REQ-039
    tree: exp.Expr, gov_ctx: GovernanceContext
) -> list[ValidationViolation]:
    """V006 for a shape that hides a registered relation from governance, refused until every
    reference to one is governed by construction (RV597b):

    - a parenthesised FROM item that is no query -- ``(bank.customer CROSS JOIN v)``, or
      ``(bank.customer) x`` -- holding a registered relation: neither the column checks nor stage
      2 see the relation inside it, so its hidden columns, masks and row rules go unapplied;
    - a data write placed anywhere but where REQ-039 admits one -- the statement's root, or
      ``WITH w AS (<write> RETURNING ...) SELECT ... FROM w`` -- or a second write
      (:func:`~provisa.compiler.write_admission.the_write`);
    - a CTE named as a registered relation the statement reads: the column checks take the
      relation for the CTE."""
    from provisa.compiler.write_admission import WriteNotAdmitted, the_write

    violations = [
        ValidationViolation("V006", parenthesised_join_message(tbl))
        for tbl in parenthesised_join_tables(tree, gov_ctx)
    ]
    try:
        the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types parse_one as Expr
    except WriteNotAdmitted as refused:
        violations.append(ValidationViolation("V006", str(refused).removeprefix("[V006] ")))
    read = {
        tbl.name
        for tbl in tree.find_all(exp.Table)
        if tbl.db and _resolve_table_id(tbl, gov_ctx) is not None
    }
    for cte in tree.find_all(exp.CTE):
        if cte.alias in read:
            violations.append(
                ValidationViolation(
                    "V006",
                    f"CTE {cte.alias!r} is named as a registered relation the statement reads: "
                    "give it another name",
                )
            )
    return violations


# --------------------------------------------------------------------------- #
# V001 – Domain access                                                         #
# --------------------------------------------------------------------------- #


def _from_tables(select: exp.Select) -> list[exp.Table]:
    """Return tables directly in FROM (not in JOINs, not in subqueries, not CTE aliases)."""
    from_clause = select.args.get("from_") or select.args.get("from")
    if not from_clause:
        return []
    results = []
    for tbl in from_clause.find_all(exp.Table):
        if not _inside_subquery(tbl, select) and not names_a_cte_in_scope(tbl):
            results.append(tbl)
    return results


def _tables_outside_subqueries(clause: exp.Expr) -> list[exp.Table]:
    """The tables of a FROM item or join that no subquery in it holds. The walk stops at each
    subquery: descending into it read the whole statement below the clause, once per call -- a
    Cypher MATCH (n) is a derived table holding one arm per label (REQ-349)."""
    return [
        node
        for node in clause.walk(prune=lambda n: isinstance(n, exp.Subquery))
        if isinstance(node, exp.Table)
    ]


def _inside_subquery(node: exp.Expr, stop: exp.Expr) -> bool:
    cur = node.parent
    while cur is not None and cur is not stop:
        if isinstance(cur, exp.Subquery):
            return True
        cur = cur.parent
    return False


def _resolve_table_id(tbl: exp.Table, gov_ctx: GovernanceContext) -> int | None:
    from provisa.compiler.naming import table_id_of

    return table_id_of(tbl, gov_ctx.table_map)


def _check_domain_access(  # REQ-039, REQ-263
    tree: exp.Expr,
    gov_ctx: GovernanceContext,
    table_id_to_meta: Mapping[int, TableMeta],
    domain_access: list[str],
) -> list[ValidationViolation]:
    # A role reaches the domains it lists; "*" is every data domain, a system domain is reached by
    # its capability; an EMPTY list is none, so every table with a domain is a V001 for it
    # (rights.reaches_domain decides, single-domain mode included).
    violations = []
    for select in tree.find_all(exp.Select):
        for tbl in _from_tables(select):
            tid = _resolve_table_id(tbl, gov_ctx)
            if tid is None:
                continue
            meta = table_id_to_meta.get(tid)
            if meta is None:
                continue
            # REQ-1959: a table outside the role's domains that publishes a column to it is one
            # the role is served; reading it directly is not a domain violation. Which of its
            # columns the role may read is the column check's (V003).
            if tid in gov_ctx.public_tables:
                continue
            if meta.domain_id and not reaches_domain(domain_access, meta.domain_id):
                ref = f"{tbl.db}.{tbl.name}" if tbl.db else tbl.name
                violations.append(
                    ValidationViolation(
                        "V001",
                        f"Table {ref!r} belongs to domain {meta.domain_id!r} which is not in role's domain_access",
                    )
                )
    return violations


# --------------------------------------------------------------------------- #
# V002 – Join relationship validation                                          #
# --------------------------------------------------------------------------- #


def _extract_eq_pairs(on_expr: exp.Expr) -> list[tuple[str, str, str, str]]:
    """Extract (left_table, left_col, right_table, right_col) from EQ conditions in ON clause."""
    pairs = []
    for eq in on_expr.find_all(exp.EQ):
        left = eq.left
        right = eq.right
        if isinstance(left, exp.Column) and isinstance(right, exp.Column):
            pairs.append(
                (
                    left.table or "",
                    left.name,
                    right.table or "",
                    right.name,
                )
            )
    return pairs


def _alias_map(
    select: exp.Select,
    gov_ctx: GovernanceContext,
    reader: exp.Expr | None = None,
) -> dict[str, int]:
    """Map table alias (or name) → table_id for all physical tables in this SELECT; for
    ``reader``, a name or a star standing in it, for those it may read (``cte_utils.shown_to``)."""
    result: dict[str, int] = {}
    from_clause = select.args.get("from_") or select.args.get("from")
    all_tables: list[exp.Table] = []
    if from_clause:
        all_tables += _tables_outside_subqueries(from_clause)
    for join in select.args.get("joins") or []:
        all_tables += _tables_outside_subqueries(join)
    for tbl in all_tables:
        if reader is not None and not shown_to(tbl, reader):
            continue
        tid = _resolve_table_id(tbl, gov_ctx)
        if tid is not None:
            alias = tbl.alias or tbl.name
            result[alias] = tid
    return result


def relationship_keys(
    ctx: CompilationContext,
) -> set[tuple[int, int, tuple[str, ...], tuple[str, ...]]]:
    """The keys the registered relationships join on: (table, table, columns, columns), each in
    both directions, the two lists paired positionally; a junction-backed relationship as its two
    legs and its end-to-end pair (REQ-1586). A key of more than one column is joined on all of
    it (join_guard). Keys of unequal length are a malformed declaration and are refused."""
    type_to_meta = {meta.type_name: meta for meta in ctx.tables.values()}
    keys: set[tuple[int, int, tuple[str, ...], tuple[str, ...]]] = set()

    def add(a: int, b: int, a_cols: tuple[str, ...], b_cols: tuple[str, ...]) -> None:
        if len(a_cols) != len(b_cols):
            raise ValueError(
                f"relationship key {a_cols} of table {a} does not pair with {b_cols} of table {b}"
            )
        keys.add((a, b, a_cols, b_cols))
        keys.add((b, a, b_cols, a_cols))

    for (type_name, _), jm in ctx.joins.items():
        src = type_to_meta.get(type_name)
        if not src:
            continue
        if (
            jm.source_constant is not None
            or jm.source_expr is not None
            or jm.target_expr is not None
            or jm.source_json_key is not None
        ):
            # Registered with a computed edge: its own condition is what is approved
            # (computed_joins), not an equality of the two columns it is computed from.
            continue
        source_key, target_key = key_list(jm.source_column), key_list(jm.target_column)
        add(src.table_id, jm.target.table_id, source_key, target_key)
        via = jm.via
        if via is not None:
            via_id = via.table.table_id
            add(src.table_id, via_id, source_key, tuple(via.source_columns))
            add(via_id, jm.target.table_id, tuple(via.target_columns), target_key)
    return keys


def approved_joins(ctx: CompilationContext) -> set[tuple[int, int, str, str]]:
    """The joins the registered relationships approve: (table, table, column, column), each in
    both directions, a junction-backed relationship as its two hops (REQ-1586); a composite key
    as each of its column pairs, in order (:func:`relationship_keys`)."""
    return column_pairs(relationship_keys(ctx))


def column_pairs(
    keys: Collection[tuple[int, int, tuple[str, ...], tuple[str, ...]]],
) -> set[tuple[int, int, str, str]]:
    """Each column pair of ``keys`` (:func:`relationship_keys`)."""
    return {
        (a, b, a_col, b_col)
        for a, b, a_cols, b_cols in keys
        for a_col, b_col in zip(a_cols, b_cols, strict=True)
    }


def canvas_joins(ctx: CompilationContext) -> list[tuple[int, str, int, str]]:
    """The joins a join canvas draws (the SQL page's): :func:`approved_joins`, each pair of
    columns once as (table, column, table, column) with the lower (table, column) first, less a
    column equal to itself -- a junction relationship's own end-to-end pair, which joins nothing;
    its two foreign-key joins are its lines."""
    out: set[tuple[int, str, int, str]] = set()
    for a_table, b_table, a_col, b_col in approved_joins(ctx):
        if (a_table, a_col) == (b_table, b_col):
            continue
        out.add(min((a_table, a_col, b_table, b_col), (b_table, b_col, a_table, a_col)))
    return sorted(out)


def constant_side(constant: int | str) -> str:
    """A registered relationship's constant source side (``JoinMeta.source_constant``) as a
    statement's literal is compared with it."""
    literal = (
        exp.Literal.string(constant) if isinstance(constant, str) else exp.Literal.number(constant)
    )
    return literal.sql(dialect="postgres")


def computed_joins(
    ctx: CompilationContext,
) -> tuple[set[tuple[int, int, str, str]], set[tuple[int, int, str, str]]]:
    """The registered relationships whose edge is computed, as the guard compares a statement's
    condition with them (REQ-603): those with an expression or a JSON key on a side, as (table,
    table, side's form, side's form) in both directions; and those whose source side is a
    constant, as (source table, target table, the constant, the target side's form). A plain
    column side is written in the same form, so a condition is compared whole."""
    from provisa.compiler.join_guard import registered_form
    from provisa.compiler.sql_types import hole_column, json_key_side

    type_to_meta = {meta.type_name: meta for meta in ctx.tables.values()}
    computed: set[tuple[int, int, str, str]] = set()
    constants: set[tuple[int, int, str, str]] = set()
    for (type_name, _), jm in ctx.joins.items():
        src = type_to_meta.get(type_name)
        if not src:
            continue
        target_side = registered_form(
            jm.target_expr if jm.target_expr is not None else hole_column(jm.target_column)
        )
        if jm.source_constant is not None:
            constants.add(
                (src.table_id, jm.target.table_id, constant_side(jm.source_constant), target_side)
            )
            continue
        if jm.source_expr is not None:
            source_side = registered_form(jm.source_expr)
        elif jm.source_json_key is not None:
            source_side = registered_form(json_key_side(jm.source_column, jm.source_json_key))
        elif jm.target_expr is not None:
            source_side = registered_form(hole_column(jm.source_column))
        else:
            continue  # a plain column pair: approved_joins
        computed.add((src.table_id, jm.target.table_id, source_side, target_side))
        computed.add((jm.target.table_id, src.table_id, target_side, source_side))
    return computed, constants


@dataclass(frozen=True)
class UnservedJoins:
    """The joins the registered relationships make to the tables the role is served no column of
    (``CompilationContext.unserved_ends``), as :func:`relationship_keys` and
    :func:`computed_joins` hold the served ones, and those tables by id as a refusal names them."""

    role_id: str
    tables: Mapping[int, str]
    keys: frozenset[tuple[int, int, tuple[str, ...], tuple[str, ...]]]
    computed: frozenset[tuple[int, int, str, str]]


def unserved_joins(ctx: CompilationContext) -> UnservedJoins:  # REQ-443, REQ-444
    """The joins along a registered relationship refused for its far end alone. A relationship
    through a junction (REQ-1586) joins the far table to the junction, where the role is served
    that; the junction's other join is between two tables that are served or is not the role's to
    know of."""
    from provisa.compiler.join_guard import registered_form
    from provisa.compiler.sql_types import hole_column, json_key_side

    served = table_indexes(ctx).by_id
    tables: dict[int, str] = {}
    keys: set[tuple[int, int, tuple[str, ...], tuple[str, ...]]] = set()
    computed: set[tuple[int, int, str, str]] = set()
    for end in ctx.unserved_ends:
        rel, far_id = end.relationship, end.table["id"]
        tables[far_id] = f"{end.table['domain_id']}.{end.table['table_name']}"
        source_id, target_id = rel["source_table_id"], rel["target_table_id"]
        source_key, target_key = key_list(rel["source_column"]), key_list(rel["target_column"])
        via_id = rel.get("via_table_id")
        if rel.get("source_json_key"):
            source = registered_form(json_key_side(rel["source_column"], rel["source_json_key"]))
            target = registered_form(hole_column(rel["target_column"]))
            computed.add((source_id, target_id, source, target))
            computed.add((target_id, source_id, target, source))
        elif not via_id:
            keys.add((source_id, target_id, source_key, target_key))
            keys.add((target_id, source_id, target_key, source_key))
        elif via_id in served:
            at_source = far_id == source_id
            far_key = source_key if at_source else target_key
            via_key = key_list(rel["via_source_column" if at_source else "via_target_column"])
            keys.add((via_id, far_id, via_key, far_key))
            keys.add((far_id, via_id, far_key, via_key))
    return UnservedJoins(ctx.role_id or "", tables, frozenset(keys), frozenset(computed))


def registered_primary_keys(raw_tables: list[dict]) -> dict[int, frozenset[str]]:
    """Each registered table's whole primary key, as registered -- not as a role sees it: a key
    the role sees part of is still the whole key (REQ-603). A table with none has no entry."""
    keys: dict[int, frozenset[str]] = {}
    for table in raw_tables:
        key = frozenset(c["column_name"] for c in table["columns"] if c.get("is_primary_key"))
        if key:
            keys[table["id"]] = key
    return keys


def _far_end(pair: Unrelated, unserved: UnservedJoins) -> str | None:
    """The table of ``pair`` the role is served no column of, as a refusal names it, if one is."""
    return unserved.tables.get(pair.left_table) or unserved.tables.get(pair.right_table)


def tables_outside_relationships(  # REQ-603
    tree: exp.Expr,
    gov_ctx: GovernanceContext,
    joins: RegisteredJoins,
    table_id_to_meta: Mapping[int, TableMeta],
    *,
    bypass_uncovered: bool = False,
    primary_keys: Mapping[int, frozenset[str]] | None = None,
    ctx: CompilationContext | None = None,
) -> list[ValidationViolation]:
    """V002 for each pair of registered tables ``tree`` combines outside the registered
    relationships, however the statement is written (provisa.compiler.join_guard). A pair
    related along one of ``ctx``'s relationships to an unserved table (``unserved_ends``) is
    refused for that table, of which the role is served no column, and not as unregistered
    (REQ-443)."""
    from provisa.compiler.join_guard import (
        NEVER_TRUE,
        NOT_EQUALITY,
        PARTIAL_KEY,
        UNREGISTERED,
        unrelated_tables,
    )

    def exempt(table_id: int) -> bool:
        # the system domains are implicitly traversable — no registered relationship required
        meta = table_id_to_meta.get(table_id)
        return meta is not None and meta.domain_id in TRAVERSABLE_DOMAINS

    # The types whose remote schema owns its relationship model (REQ-2251).
    remote_schemas = types_with("owns_relationships")

    def same_remote_source(a: int, b: int) -> bool:
        # Remote schemas own their relationship model: two tables of one remote source with no
        # relationship registered between them here (see _check_join_relationships).
        if not bypass_uncovered or (a, b) in joins.related:
            return False
        left, right = table_id_to_meta.get(a), table_id_to_meta.get(b)
        return (
            left is not None
            and right is not None
            and left.source_type in remote_schemas
            and right.source_type in remote_schemas
            and left.source_id == right.source_id
        )

    def name(table_id: int) -> str:
        meta = table_id_to_meta.get(table_id)
        return meta.table_name if meta is not None else str(table_id)

    def outside(along: RegisteredJoins) -> list[Unrelated]:
        return unrelated_tables(
            tree,
            resolve_table_id=lambda tbl: _resolve_table_id(tbl, gov_ctx),
            columns_of=lambda table_id: names_read(gov_ctx, table_id),
            stored_name=lambda table_id, name: key_name(gov_ctx, table_id, name),
            registered=along.pairs,
            exempt_table=exempt,
            same_remote_source=same_remote_source,
            computed=along.computed,
            constants=along.constants,
            primary_keys=primary_keys,
            composite=along.composite,
        )

    violations = []
    pairs = outside(joins)
    unserved = unserved_joins(ctx) if pairs and ctx is not None else None
    # What stays outside the relationships were the far ends served; the rest is refused for one.
    unregistered = pairs
    if unserved is not None and unserved.tables:
        unregistered = outside(
            RegisteredJoins.of(
                joins.keys | unserved.keys, joins.computed | unserved.computed, joins.constants
            )
        )
    for pair in pairs:
        far = None if unserved is None or pair in unregistered else _far_end(pair, unserved)
        if unserved is not None and far is not None:
            said = unserved_join_message(unserved.role_id, far)
            violations.append(
                ValidationViolation("V002", said, tables=(pair.left_table, pair.right_table))
            )
            continue
        left, right = name(pair.left_table), name(pair.right_table)
        if pair.reason == UNREGISTERED and pair.written is not None:
            # A side read through a derived table or a CTE: the condition as the statement writes
            # it, and what that side reads -- the base columns alone name neither side as written.
            reads = [
                f"{said_as} reads {table}.{column}"
                for said_as, table, column in (
                    (pair.left_written, left, pair.left_column),
                    (pair.right_written, right, pair.right_column),
                )
                if said_as is not None
            ]
            said = (
                f"Invalid JOIN: {pair.written} ({'; '.join(reads)}) — no approved relationship "
                f"exists between {left}.{pair.left_column} and {right}.{pair.right_column}"
            )
        elif pair.reason == UNREGISTERED:
            said = (
                f"Invalid JOIN: {left}.{pair.left_column} = {right}.{pair.right_column} — no "
                f"approved relationship exists between these tables on these columns"
            )
        elif pair.reason == PARTIAL_KEY:
            said = (
                f"Invalid JOIN: {left}.{pair.left_column} = {right}.{pair.right_column} is part "
                f"of a composite relationship key -- {left} and {right} are joined on every "
                f"column of it"
            )
        elif pair.reason == NEVER_TRUE:
            said = (
                f"Invalid JOIN: no approved relationship of the type named connects {left} and "
                f"{right}"
            )
        elif pair.reason == NOT_EQUALITY:
            said = (
                f"Invalid JOIN: {left} and {right} are matched by something other than an "
                f"equality of their columns — tables are related only along an approved "
                f"relationship, on its columns"
            )
        else:
            said = (
                f"Invalid JOIN: {left} and {right} are combined with no condition relating them "
                f"— cross joins are not permitted"
            )
        violations.append(
            ValidationViolation("V002", said, tables=(pair.left_table, pair.right_table))
        )
    if violations and recursing_walk(tree):
        # What refuses it is that it recursed, which its author wrote nothing of: said first.
        said = (
            f"A path of a variable number of relationships over nodes of several types is checked "
            f"relationship by relationship, from a start whose table has a registered primary key, "
            f"where they lead on from one another in at most {MOST_WAYS} ways, over at most "
            f"{MOST_TAKEN} relationships counted at each hop. This one takes more, starts at a "
            f"table with no primary key and may take a path the model's own routes do not give, or "
            f"has no greatest number in a statement that orders its rows. Give it a greatest number "
            f"of hops, fewer hops, fewer relationships, or the types it may take, or register the "
            f"start's primary key"
        )
        violations.insert(0, ValidationViolation("V002", said, tables=violations[0].tables))
    return violations


# --------------------------------------------------------------------------- #
# V003 – Column visibility                                                     #
# --------------------------------------------------------------------------- #


def _check_column_visibility(  # REQ-039, REQ-040, REQ-263, REQ-265
    tree: exp.Expr,
    gov_ctx: GovernanceContext,
    field_named: Mapping[str, int] | None = None,
) -> list[ValidationViolation]:
    """V003 for every column of ``tree`` the role is not served, in every clause of every SELECT
    (REQ-039, amended 2026-11-04): each column is judged in its own SELECT scope, where it
    resolves, and a nested SELECT's columns in the nested SELECT's scope."""
    violations = []
    around = items_around_each(tree)
    for select in tree.find_all(exp.Select):
        am = _alias_map(select, gov_ctx)
        for expr in select.expressions:
            if not _is_star(expr):
                continue
            if isinstance(expr, exp.Column) and _names_no_relation(expr, around):
                violations.append(_no_relation_violation(expr))
                continue
            if isinstance(expr, exp.Column) and _stars_in_other_letters(expr, around, gov_ctx):
                violations.append(_no_relation_violation(expr))
                continue
            # A star's columns are the ones the role is served (stage2._expand_star); it is
            # refused only when that is none of them.
            star = _star_violation(expr, _alias_map(select, gov_ctx, expr), gov_ctx)
            if star is not None:
                violations.append(star)
        outputs = _output_names(select)
        in_view = _in_view_body(select)
        for col in _scope_columns(select):
            tbl_ref = col.table
            col_name = col.name
            if _names_no_relation(col, around):
                if _reads_a_returned_row(col):
                    continue  # the target's row, governed as the target (stage2._returned_rows)
                violations.append(_no_relation_violation(col))
                continue
            if col_name in SERVED_WITH_EVERY_TABLE:
                # A virtual column (a table's _domain_/_name_, registered_tables'
                # table_query_name) is served with the table to every role that reads it,
                # as GraphQL serves it; the lowering answers it (sql_rewrite).
                continue
            if approved_join_key(col, gov_ctx):
                # A registered relationship's join key in a nested SELECT's condition (a
                # relationship field): read by the engine to join, never returned (REQ-603).
                continue
            if not tbl_ref:
                if _unqualified_refused(col, select, outputs, gov_ctx, around, in_view):
                    violations.append(
                        ValidationViolation(
                            "V003",
                            f"Column {col_name!r} is not visible to this role",
                        )
                    )
                continue
            named = _qualified_relation(col, gov_ctx, field_named or {}, around)
            if named is None:
                violations.append(
                    ValidationViolation(
                        "V003",
                        f"Column {tbl_ref}.{col_name}: {tbl_ref!r} names no governed "
                        "relation, so the column is not read",
                    )
                )
                continue
            # Refuse when no governance data (key absent = fail closed) OR when the role's
            # visible set exists and excludes this column (REQ-2226, REQ-039). A derived
            # relation's own SELECT is checked where it is (_DERIVED).
            refused = isinstance(named, int) and (
                named not in gov_ctx.visible_columns
                or (
                    (vis := gov_ctx.visible_columns[named]) is not None
                    and read_name(gov_ctx, named, col_name) not in vis
                )
            )
            if refused or (in_view and _may_read_hidden(col, around, gov_ctx, field_named or {})):
                violations.append(
                    ValidationViolation(
                        "V003",
                        f"Column {tbl_ref}.{col_name} is not visible to this role",
                    )
                )
        violations += _hidden_join_keys(select, am, gov_ctx)
    # REQ-394: a graph node's hidden key, read of a derived relation that carries none.
    violations += [
        ValidationViolation("V003", f"Column {c.table}.{c.name} is not visible to this role")
        for c in tree.find_all(exp.Column)
        if is_withheld(c)
    ]
    violations += [ValidationViolation("V003", said) for said in misread_keys(tree, gov_ctx)]
    return violations


def _scope_columns(select: exp.Select) -> list[exp.Column]:  # REQ-039
    """The columns ``select`` itself names, in every clause -- the select list, FROM-item
    function arguments, JOIN ON, WHERE, GROUP BY, HAVING, WINDOW, ORDER BY, DISTINCT ON,
    aggregate FILTER and ORDER BY -- and not those of a SELECT nested in it, which is their own
    scope. A star standing as a select-list item is judged apart (:func:`_star_violation`); a
    whole-row ``t.*`` inside an expression (``to_jsonb(c.*)``) is judged here, as a column. In an
    administrator's view body only the select list is judged: its other clauses are the
    administrator's (REQ-039, amended 2026-11-04) -- but for its FROM items, whose values the
    select list reads (:func:`_in_from_item`, REQ-039 amended 2026-12-26). Those of a query in a
    condition of the body (``stage2.in_a_condition``) give the select list none."""
    list_items = {id(e) for e in select.expressions}
    in_view = _in_view_body(select)
    return [
        col
        for col in _own_scope_nodes(select)
        if isinstance(col, exp.Column)
        and not (isinstance(col.this, exp.Star) and id(col) in list_items)
        and (
            not in_view
            or _in_select_list(col, select)
            or (_in_from_item(col, select) and not in_a_condition(col))
        )
    ]


#: Where in a FROM item an expression chooses which rows are read, its value read by no column.
_ROW_CHOOSERS = frozenset({"on", "using", "match_condition", "sample"})


def _in_from_item(col: exp.Column, select: exp.Select) -> bool:
    """Whether ``col`` stands in one of ``select``'s FROM items, not in what chooses its rows (a
    join's condition, a sample): a table function's argument, an UNNEST, a VALUES row, a LATERAL
    item, a PIVOT or an UNPIVOT. Each turns what it reads into the columns the select list reads;
    a PIVOT's FOR column chooses which column a value lands in, so a value told apart by it says
    it, and a table function's row count says what its arguments are (REQ-039, amended
    2026-12-26)."""
    node: exp.Expr = col
    while node.parent is not None and node.parent is not select:
        if node.arg_key in _ROW_CHOOSERS:
            return False
        node = node.parent
    return node.parent is select and node.arg_key in ("from_", "joins", "laterals")


def _in_select_list(node: exp.Expr, select: exp.Select) -> bool:
    """Whether ``node`` stands inside one of ``select``'s select-list items."""
    while node.parent is not None and node.parent is not select:
        node = node.parent
    return node.parent is select and node.arg_key == "expressions"


def _output_names(select: exp.Select) -> set[str]:
    """The output column names ``select`` gives by a real alias or as a bare column."""
    return {e.alias for e in select.expressions if isinstance(e, exp.Alias)} | {
        e.name
        for e in select.expressions
        if isinstance(e, exp.Column) and not isinstance(e.this, exp.Star)
    }


def _sort_or_group_key(col: exp.Column, select: exp.Select) -> str | None:
    """``"order"`` or ``"group"`` when ``col`` is itself a key of ``select``'s ORDER BY or
    GROUP BY (not a name inside a key's expression), else None."""
    order = select.args.get("order")
    if order is not None and any(o.this is col for o in order.expressions):
        return "order"
    group = select.args.get("group")
    if group is not None and any(g is col for g in group.expressions):
        return "group"
    return None


def _unqualified_refused(  # REQ-039
    col: exp.Column,
    select: exp.Select,
    outputs: set[str],
    gov_ctx: GovernanceContext,
    around: Around,
    in_view: bool,
) -> bool:
    """Whether the unqualified column ``col`` of ``select`` is refused, resolved as PostgreSQL
    resolves it. A bare ORDER BY key names an output first; any other name an input column first
    (a bare GROUP BY key falls back to an output). An input name is judged at the registered
    relations in scope that have it; failing those it is passed to the engine when a source no
    registry governs is known to provide it (a table function's alias or column, a derived
    table's column, VALUES' column1..N); failing that it is looked up in each enclosing SELECT
    (an outer reference). In a FROM item, only the items before it are in scope. A name nothing
    resolves is refused when a governed relation is in scope
    (:func:`_unqualified_column_refused`). ``in_view``: see :func:`_may_read_hidden`."""
    name = col.name
    key = _sort_or_group_key(col, select)
    if key == "order" and name in outputs:
        return False
    in_scope: dict[str, int] = {}
    for depth, items in enumerate(_items_around(col, around)):
        if items.write:
            break
        held = _held_by_registered(name, _registered(items.seen, gov_ctx), gov_ctx)
        if held:
            return True
        if held is False or name in _provided_names(items.seen):
            return in_view and _may_read_hidden(col, around, gov_ctx, {})
        if not depth and key == "group" and name in outputs:
            return False
        given = [item for item in items.held if shown_to(item, col)]
        in_scope.update(
            (f"{depth}.{alias}", tid) for alias, tid in _registered(given, gov_ctx).items()
        )
    # Nothing resolves the name: refused when a governed relation is in this or an enclosing
    # scope, as a physical column the model does not serve is never passed through.
    return _unqualified_column_refused(name, in_scope, gov_ctx)


#: The FROM items around each column reference of a statement (``name_binding.items_around_each``).
Around = Mapping[int, list[ItemsShown]]


def _items_around(col: exp.Column, around: Around) -> list[ItemsShown]:
    """The FROM items around ``col``, a reference of the statement ``around`` was read of, nearest
    first."""
    return around[id(col)]


def _registered(items: list[exp.Expr], gov_ctx: GovernanceContext) -> dict[str, int]:
    """The registered tables among ``items``, by the name each is read by."""
    return {
        _called(item): tid
        for item in items
        if isinstance(item, exp.Table) and (tid := _resolve_table_id(item, gov_ctx)) is not None
    }


def _called(item: exp.Expr) -> str:
    """The name the FROM item ``item`` is read by, as it is written: its alias, else a table's
    name, else a function's -- as PostgreSQL names an unaliased ``generate_series(1, 3)``."""
    if item.alias:
        return item.alias
    if isinstance(item, exp.Table) and isinstance(item.this, exp.Identifier):
        return item.name
    call = item.this if isinstance(item, (exp.Table, exp.Lateral)) else item
    if isinstance(call, exp.Func):  # Unnest and GenerateSeries are
        return pg_call_name(call)
    return "" if isinstance(call, (exp.Subquery, exp.Values)) else call.name.lower()


def _may_read_hidden(  # REQ-039
    col: exp.Column, around: Around, gov_ctx: GovernanceContext, field_named: Mapping[str, int]
) -> bool:
    """Whether an engine may read ``col``, of an administrator's view body, as a column hidden from
    the reader, past the item its name was found in: no hidden column is missing from what the body
    reads, as one is from what the reader's own SQL does.

    PostgreSQL reads a qualified column of the relation of that name it is shown, and never as a
    field of a column of that name; and an item it does not show ``col`` gives it nothing. DuckDB
    compares names without letter case, and goes past a relation that lacks the column. So the
    search ends only at an item both read ``col`` of."""
    registered = model_columns(gov_ctx)
    for items in _items_around(col, around):
        ends = False
        for item in items.named if col.table else items.seen:
            called = _called(item)
            if col.table and folded(called) != folded(col.table):
                continue
            tid = _resolve_table_id(item, gov_ctx) if isinstance(item, exp.Table) else None
            if tid is None and isinstance(item, exp.Table) and not item.db:
                if not names_a_cte_in_scope(item) and item.name not in temp_tables.names():
                    tid = field_named.get(item.name)
            if tid is not None and _hides(tid, col.name, gov_ctx):
                return True
            if called != col.table and col.table or not any(item is i for i in items.shown):
                continue
            ends = (
                ends
                or columns_given(item, registered).has(col) is True
                or (not col.table and col.name in _provided_names([item]))
            )
        if ends:
            return False
    return False


def _hides(tid: int, name: str, gov_ctx: GovernanceContext) -> bool:
    """Whether ``name``, in any letter case, is a column of table ``tid`` the role is not served.
    One a served column is published under is that column, whatever else is stored under it."""
    hidden, served = _hidden_columns(tid, gov_ctx), served_columns(tid, gov_ctx)
    read = read_name(gov_ctx, tid, name)
    if read in hidden:
        return True
    if read in served or any(folded(name) == folded(c) for c in served):
        return False
    return any(folded(name) == folded(c) for c in hidden)


def _stars_in_other_letters(  # REQ-039
    star: exp.Column, around: Around, gov_ctx: GovernanceContext
) -> bool:
    """Whether ``star`` (``x.*``) names a registered table only in another letter case: DuckDB
    reads every column of its governed relation by it, one kept for a join among them."""
    for items in _items_around(star, around):
        alike = [i for i in items.named if folded(_called(i)) == folded(star.table)]
        if any(_called(i) == star.table for i in alike):
            return False
        if _registered(alike, gov_ctx):
            return True
    return False


def _held_by_registered(name: str, am: dict[str, int], gov_ctx: GovernanceContext) -> bool | None:
    """None when no registered relation of ``am`` has ``name`` (registers it or serves it);
    else whether one of those that have it hides it."""
    held = False
    for tid in am.values():
        reg = read_name(gov_ctx, tid, name)
        vis = gov_ctx.visible_columns.get(tid)
        registered = {c for c, _ in gov_ctx.all_columns.get(tid, [])}
        if reg in registered or (vis is not None and reg in vis):
            if vis is not None and reg not in vis:
                return True
            held = True
    return False if held else None


def _provided_names(items: list[exp.Expr]) -> set[str]:  # REQ-039
    """The column names those of ``items`` that no registry governs are known to provide:
    a CTE's or derived table's columns, VALUES' column1..N, a table function's columns or its
    alias, WITH ORDINALITY's ``ordinality``. A registered or unknown table provides none here."""
    names: set[str] = set()
    for item in items:
        if isinstance(item, exp.Table) and isinstance(item.this, exp.Identifier):
            if names_a_cte_in_scope(item):
                names |= _value_columns(item)
            continue
        names |= _source_columns(item)
        if isinstance(item.this, (exp.Unnest, exp.Values)):  # LATERAL unnest(..), (VALUES ..)
            names |= _source_columns(item.this)
    return names


def _source_columns(item: exp.Expr) -> set[str]:
    """The columns a derived FROM item gives (see :func:`_provided_names`)."""
    alias = item.args.get("alias")
    listed = (
        [c.name for c in (alias.args.get("columns") or [])]
        if isinstance(alias, exp.TableAlias)
        else []
    )
    alias_name = alias.name if isinstance(alias, exp.TableAlias) else ""
    if isinstance(item, exp.Lateral):
        inner = item.this
        if isinstance(inner, exp.Subquery) and isinstance(inner.this, exp.Query):
            return set(listed) or set(inner.this.named_selects)
        return set(listed) | ({alias_name} if alias_name else set())
    if isinstance(item, exp.Subquery):
        if isinstance(item.this, exp.Query):
            return set(listed) or set(item.this.named_selects)
        return set(listed)
    if isinstance(item, exp.Values):
        rows = item.expressions
        width = len(rows[0].expressions) if rows and isinstance(rows[0], exp.Tuple) else 1
        defaults = [f"column{i}" for i in range(1, width + 1)]
        return set(listed) | set(defaults[len(listed) :])
    if isinstance(item, exp.Unnest):
        ordinality = {"ordinality"} if item.args.get("offset") else set()
        own = set(listed) or {alias_name or "unnest"}
        return own | ordinality
    if isinstance(item, exp.Table):
        fn = item.this
        if fn is None:
            return set(listed)
        fn_name = pg_call_name(fn) if isinstance(fn, exp.Func) else fn.name.lower()
        ordinality = {"ordinality"} if item.args.get("ordinality") else set()
        record = RECORD_FUNCTION_COLUMNS.get(fn_name)
        if record is not None:
            return set(listed) | set(record[len(listed) :]) | ordinality
        return (set(listed) or {alias_name or fn_name}) | ordinality
    return set(listed)


#: What :func:`_qualified_relation` answers for a qualifier naming a derived relation: a CTE, a
#: derived table, a row generator or table function, or the session's own temporary table.
_DERIVED = object()


#: The nodes that name a relation of a FROM.
_RELATIONS = (exp.Table, exp.Subquery, exp.Lateral, exp.Unnest, exp.Values)


def _own_scope_nodes(scope: exp.Expr) -> Iterator[exp.Expr]:
    """The nodes whose nearest scope is ``scope`` (and ``scope`` itself, first), with each nested
    scope node but nothing below it. The walk stops at a nested scope rather than reading the
    whole statement under ``scope`` and filtering by each node's nearest scope: a statement's
    outer SELECT over a union of one arm per label (a Cypher MATCH (n), REQ-349) was read whole
    for each column a scope resolves, and a model of some hundred tables spent its request
    timeout here."""
    return scope.walk(prune=lambda n: n is not scope and isinstance(n, _SCOPES))


def _qualified_relation(  # REQ-039, REQ-2226
    col: exp.Column,
    gov_ctx: GovernanceContext,
    field_named: Mapping[str, int],
    around: Around,
) -> int | object | None:
    """The registered table a qualified column ``col`` reads, found by its qualifier in the
    column's own SELECT and then each enclosing one (a correlated reference reads an outer
    table); :data:`_DERIVED` for a qualifier naming a derived relation; None for one naming a
    table no registered table resolves, or no relation at all. None is refused, never read as a
    column there is nothing to check: unresolved, ``o.secret`` was served to a role whose grant
    does not name it (REQ-2226)."""
    for items in _items_around(col, around):
        for item in items.named:
            if _called(item) != col.table:
                continue
            if not isinstance(item, exp.Table) or not isinstance(item.this, exp.Identifier):
                return _DERIVED
            if not item.db and (names_a_cte_in_scope(item) or item.name in temp_tables.names()):
                return _DERIVED
            tid = _resolve_table_id(item, gov_ctx)
            if tid is None and not item.db:
                tid = field_named.get(item.name)
            return tid
        if any(col.table in _value_columns(item) for item in items.named):
            # ``"__b"."n"`` over ``UNNEST($1) AS _uw0(__b)``, ``"m"."k"`` over ``FROM _w0`` whose
            # SELECT gives ``m``: the qualifier is a value column of a derived relation, a field
            # of which the column reads -- checked where that relation's own SELECT is.
            return _DERIVED
    return None


def _value_columns(item: exp.Expr) -> set[str]:  # REQ-039, REQ-2176
    """The value columns FROM item ``item`` gives that a column may be qualified by, reading a
    field of one (a Cypher map, a row a write gave): those its column list binds
    (``UNNEST($1) AS _uw0(__b)`` binds ``__b``), and those a derived relation's SELECT gives --
    a derived table's, or a CTE's it names. A table's own columns are not: a field of one is read
    through the table, whose columns governance judges by name."""
    alias = item.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.args.get("columns"):
        return {column.name for column in alias.args["columns"]}
    if isinstance(item, exp.Subquery) and isinstance(item.this, exp.Query):
        return set(item.this.named_selects)
    if isinstance(item, exp.Table) and isinstance(item.this, exp.Identifier):
        cte = cte_in_scope(item)
        if cte is not None:
            listed = cte.args["alias"].args.get("columns") if cte.args.get("alias") else None
            if listed:
                return {column.name for column in listed}
            if isinstance(cte.this, exp.Query):
                return set(cte.this.named_selects)
    return set()


def _unqualified_column_refused(  # REQ-039, REQ-2190
    col_name: str, am: dict[str, int], gov_ctx: GovernanceContext
) -> bool:
    """Whether an unqualified ``col_name`` read beside the relations of ``am`` is refused (V003).

    It is judged at the relations in scope that have it -- register it, or serve it: refused when
    any of them hides it. A relation without the name has no say: psycopg2's hstore lookup
    (``SELECT t.oid, typarray FROM pg_type t JOIN pg_namespace ns ...``, sent by every SQLAlchemy
    psycopg2 connection) names pg_type's column beside pg_namespace. When no relation in scope
    has the name it is refused if any of them is governed, as before: a physical column the model
    does not serve is never passed through."""
    holders: list[int] = []
    for tid in am.values():
        name = read_name(gov_ctx, tid, col_name)
        vis = gov_ctx.visible_columns.get(tid)
        registered = {c for c, _ in gov_ctx.all_columns.get(tid, [])}
        if name in registered or (vis is not None and name in vis):
            holders.append(tid)
            if vis is not None and name not in vis:
                return True
    if holders:
        return False
    # Refuse when any table in scope is governed (key present in visible_columns) OR has no
    # governance data at all (key absent = fail closed, REQ-039, REQ-2226).  The only safe case
    # is every table explicitly marked "all visible" (key present, value None).
    return any(
        gov_ctx.visible_columns.get(tid) is not None or tid not in gov_ctx.visible_columns
        for tid in am.values()
    )


def _hidden_columns(tid: int, gov_ctx: GovernanceContext) -> set[str]:
    """The registered columns of table ``tid`` the role is not served."""
    vis = gov_ctx.visible_columns.get(tid)
    if vis is None:
        return set()
    return {c for c, _ in gov_ctx.all_columns.get(tid, [])} - vis


def _hidden_join_keys(  # REQ-039
    select: exp.Select, am: dict[str, int], gov_ctx: GovernanceContext
) -> list[ValidationViolation]:
    """V003 for a join of ``select`` that matches rows on a hidden column it never names in a
    select list: ``USING (ssn)``, or a NATURAL join beside a table with a hidden column (it joins
    on every common name, which the other side may give). Either counts rows by the hidden value."""
    violations = []
    for join in select.args.get("joins") or []:
        for key in join.args.get("using") or []:
            if any(
                read_name(gov_ctx, tid, key.name) in _hidden_columns(tid, gov_ctx)
                for tid in am.values()
            ):
                violations.append(
                    ValidationViolation(
                        "V003", f"Column {key.name!r} is not visible to this role (JOIN USING)"
                    )
                )
        if (join.args.get("method") or "").upper() == "NATURAL" and any(
            _hidden_columns(tid, gov_ctx) for tid in am.values()
        ):
            violations.append(
                ValidationViolation(
                    "V003",
                    "A NATURAL JOIN over a table with columns not visible to this role may match "
                    "on them: name the join's columns",
                )
            )
    return violations


def _is_star(expr: exp.Expr) -> bool:
    return isinstance(expr, exp.Star) or (
        isinstance(expr, exp.Column) and isinstance(expr.this, exp.Star)
    )


def _star_violation(
    expr: exp.Expr, am: dict[str, int], gov_ctx: GovernanceContext
) -> ValidationViolation | None:
    """V003 for a star (``*`` or ``t.*``) over governed tables of which the role is served no
    column: it is refused as a named hidden column is, never read as every column. A star the
    role is served some columns of reads those (``stage2._expand_star``)."""
    if isinstance(expr, exp.Star):
        covered = list(am.items())
    elif isinstance(expr, exp.Column) and isinstance(expr.this, exp.Star):
        tid = am.get(expr.table)
        covered = [(expr.table, tid)] if tid is not None else []
    else:
        return None
    if not covered:
        return None  # a star over derived relations only: their own SELECTs are checked
    if any(served_columns(tid, gov_ctx) for _alias, tid in covered):
        return None
    names = ", ".join(sorted(alias for alias, _tid in covered))
    return ValidationViolation("V003", f"No column of {names} is visible to this role")


def served_columns(tid: int, gov_ctx: GovernanceContext) -> list[str]:
    """The registered columns of table ``tid`` the role is served (REQ-040)."""
    vis = gov_ctx.visible_columns.get(tid)
    return [c for c, _ in gov_ctx.all_columns.get(tid, []) if vis is None or c in vis]


# The nodes a FROM item's name is in scope of: a query's own, a DML statement's for its subqueries.
_SCOPES = (exp.Select, exp.Update, exp.Delete, exp.Insert, exp.Merge)


def _names_no_relation(col: exp.Column, around: Around) -> bool:  # REQ-039
    """Whether ``col`` is qualified by a name that matches no relation it may read in its own scope
    or any enclosing one -- compared exactly, in the reading of the statement ``around`` was taken
    from. PostgreSQL refuses it (a missing FROM-clause entry); governance refuses it before that,
    never reading it as a column it need not check. A derived FROM item's value columns
    (:func:`_value_columns`) are names too, each a value whose fields a qualified column reads --
    ``"__b"."n"`` over ``UNNEST($1) AS _uw0(__b)``, as REQ-2176 unwinds the rows a write gave;
    ``"m"."k"`` over a WITH's rows carrying the map ``m``."""
    return bool(col.table) and not any(
        _called(item) == col.table or col.table in _value_columns(item)
        for items in _items_around(col, around)
        for item in items.named
    )


def _reads_a_returned_row(col: exp.Column) -> bool:  # REQ-039
    """Whether ``col``, qualified by a name no relation round it goes by, reads ``old`` or ``new``
    of a write whose RETURNING it stands in: the row before the write or after it (PostgreSQL
    18), which no FROM names."""
    said = col.args.get("table")
    if not isinstance(said, exp.Identifier) or col.args.get("db") is not None:
        return False
    if (said.name if said.quoted else said.name.lower()) not in ("old", "new"):
        return False
    returning = col.find_ancestor(exp.Returning)
    return returning is not None and isinstance(
        returning.parent, (exp.Update, exp.Delete, exp.Insert, exp.Merge)
    )


def _no_relation_violation(col: exp.Column) -> ValidationViolation:
    written = col.sql(dialect="postgres")
    return ValidationViolation(
        "V003",
        f"Column {written}: {col.table!r} names no relation in scope (a column is qualified by "
        f"its relation's name or alias as the FROM clause writes it)",
    )


# --------------------------------------------------------------------------- #
# V005 – Masked columns in predicates                                         #
# --------------------------------------------------------------------------- #


def _filters_plaintext(gov_ctx: GovernanceContext, tid: int, col_name: str) -> bool:
    """Whether a predicate on the column would read the real value under its mask. A faked
    column's predicates read its fake -- the faked projection of its table -- never the real value
    (REQ-1494), so it may be filtered on. So may an entity's name withheld by its source
    (REQ-2281, amended 2026-12-23): the governed relation gives the name or NULL."""
    entry = gov_ctx.masking_rules.get((tid, read_name(gov_ctx, tid, col_name)))
    if entry is None:
        return False
    from provisa.security.masking import bars_conditions

    return bars_conditions(entry[0])


def _check_xml_mappings(tree: exp.Expr) -> list[ValidationViolation]:  # REQ-2167
    """Reject query_to_xml and its kin: what they read is in a string, which this statement's
    governance cannot see, and a PostgreSQL source would run it as Provisa's own connection. A
    surface that serves them answers each first, through governed reads (compiler.xml_mapping)."""
    return [
        ValidationViolation("V006", f"{call.name.lower()} is not a governed relation")
        for call in tree.find_all(exp.Anonymous)
        if call.name.lower() in MAPPINGS
    ]


#: What V007 says of a function, by why it is refused (server_functions).
_NOT_SERVED = {
    "server": "it reads or acts on its server, outside the tables a statement is governed by",
    "own": "it is the product's own",
    "named": "with more than one argument it raises an error under a name the statement chooses",
}


def not_served(name: str, why: str) -> ValidationViolation:
    """V007 of the function ``name``, for the reason ``why`` (:data:`_NOT_SERVED`)."""
    return ValidationViolation("V007", f"Function {name!r} is not served: {_NOT_SERVED[why]}")


#: A function that raises an error of the code its first argument gives (Trino's ``fail(code,
#: message)``): the name of that error is what a source's error is told by, so a statement could
#: choose it by a row's value.
_NAMES_ITS_ERROR = "fail"


def _check_server_functions(tree: exp.Expr) -> list[ValidationViolation]:  # REQ-001
    """V007 for each function the statement calls that reads or acts on its server, or is the
    product's own (transpiler.server_functions): what it does is governed by no table rule, and it
    would run as the login of the source or the engine the statement is routed to. By the name a
    call is written with, in any case, quoted or schema-qualified, wherever the statement calls
    it; a function that runs SQL it is given as text is refused whatever the text. A statement
    naming no table is the engine's, which answers a function of its own state as every Provisa
    server does (server_functions.RUNS_SQL_AS_TEXT says which are refused there too). A call of
    the product's own inside a view's body is governance's (a mask on the view's own table,
    mv.view_read._with_own_rules) or the administrator's, marked where it was expanded
    (``view_expand.VIEW_MARK``), which no statement a role writes can name. The XML mappings are
    refused by their own rule (:func:`_check_xml_mappings`). ``fail`` with more than one argument is
    refused wherever it is called: it raises an error under the name its code gives."""
    names_a_table = any(
        isinstance(tbl.this, exp.Identifier) and not names_a_cte_in_scope(tbl)
        for tbl in tree.find_all(exp.Table)
    )
    refused: dict[str, str] = {}
    for call in tree.find_all(exp.Anonymous):
        name = call.name.lower()
        why = refused_in_a_governed_statement(name, names_a_table)
        if why == "own" and _in_view_body(call):
            continue
        if why is not None and name not in MAPPINGS:
            refused[name] = why
        elif name == _NAMES_ITS_ERROR and len(call.expressions) > 1:
            refused[name] = "named"
    return [not_served(name, why) for name, why in sorted(refused.items())]


def _check_masked_in_xmltable(  # REQ-040, REQ-2167
    tree: exp.Expr,
    gov_ctx: GovernanceContext,
) -> list[ValidationViolation]:
    """Reject a masked or hidden column anywhere in XMLTABLE: its document, a path or a default.
    Masks are written on the statement's projections and visibility checked on its select lists,
    and XMLTABLE is in FROM, so its rows would come from the plaintext."""
    violations = []
    around = items_around_each(tree)
    for select in tree.find_all(exp.Select):
        am = _alias_map(select, gov_ctx)
        for table in select.find_all(exp.XMLTable):
            for col in table.find_all(exp.Column):
                if _names_no_relation(col, around):
                    violations.append(_no_relation_violation(col))
                    continue
                tids = [am[col.table]] if col.table in am else []
                tids = tids if col.table else list(am.values())
                written = col.sql(dialect="postgres")
                if any(_filters_plaintext(gov_ctx, tid, col.name) for tid in tids):
                    violations.append(
                        ValidationViolation(
                            "V005", f"Column {written} is masked and may not be read by XMLTABLE"
                        )
                    )
                for tid in tids:
                    vis = gov_ctx.visible_columns.get(tid)
                    # Refuse when no governance data (key absent = fail closed) OR when the role's
                    # visible set exists and excludes this column (REQ-039).
                    if (tid not in gov_ctx.visible_columns) or (
                        vis is not None and read_name(gov_ctx, tid, col.name) not in vis
                    ):
                        violations.append(
                            ValidationViolation(
                                "V003", f"Column {written} is not visible to this role"
                            )
                        )
    return violations


def _implied_value(col: exp.Column) -> bool:  # REQ-531, REQ-740
    """Whether ``col`` is read by the not-null test a graph pattern implies (a SPARQL triple holds
    only of a value), which the asker did not write. The governed relation gives it the mask, so it
    keeps the rows whose mask is a value and tells nothing of the value the mask hides."""
    test = col.find_ancestor(exp.Is, exp.Select)
    return isinstance(test, exp.Is) and bool(test.meta.get(IMPLIED_VALUE))


def _check_masked_in_predicate(  # REQ-040, REQ-263
    tree: exp.Expr,
    gov_ctx: GovernanceContext,
) -> list[ValidationViolation]:
    """Reject masked columns in WHERE/HAVING — they would filter on plaintext,
    allowing inference of the unmasked value despite output masking."""
    violations = []
    around = items_around_each(tree)
    for select in tree.find_all(exp.Select):
        am = _alias_map(select, gov_ctx)
        for clause in (select.args.get("where"), select.args.get("having")):
            if clause is None:
                continue
            for col in clause.find_all(exp.Column):
                col_name = col.name
                tbl_ref = col.table
                if _names_no_relation(col, around):
                    violations.append(_no_relation_violation(col))
                    continue
                if approved_join_key(col, gov_ctx):
                    # A registered relationship's join condition: it relates the rows on the real
                    # key and filters nothing of the role's own (REQ-603).
                    continue
                if _implied_value(col):
                    continue
                if tbl_ref:
                    tid = am.get(tbl_ref)
                    if tid is None:
                        continue
                    if _filters_plaintext(gov_ctx, tid, col_name):
                        violations.append(
                            ValidationViolation(
                                "V005",
                                f"Column {tbl_ref}.{col_name} is masked and may not appear in a WHERE or HAVING clause",
                            )
                        )
                else:
                    for tid in am.values():
                        if _filters_plaintext(gov_ctx, tid, col_name):
                            violations.append(
                                ValidationViolation(
                                    "V005",
                                    f"Column {col_name!r} is masked and may not appear in a WHERE or HAVING clause",
                                )
                            )
                            break
    return violations
