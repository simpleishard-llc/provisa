# Copyright (c) 2026 Kenneth Stott
# Canary: 7f502e60-a813-4b2d-aa7a-837e0cf9ae5d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a statement a role wrote may call (REQ-870, REQ-1156, REQ-1928).

A call is sent on to the source or the engine that runs the statement, as its login, which runs
any function of that name it holds. So every name a statement calls is one of: a function
PostgreSQL ships, one the engine ships, one Provisa defines, or a query command the role may use.
Any other is refused by name (V009): a function of a source that no steward registered is on offer
and not callable (REQ-870), and one registered as a command the role is not assigned reads the
same. A command that changes data is called on its own, never inside a statement (REQ-1928).

The statement is judged as its caller wrote it, before any step puts the model's own SQL in it (a
SQL expression's template, a metric, a view's body, a row rule, a mask): a function named there is
the model's. A call read in FROM is a relation, which V006 judges; here it is judged only against
the commands and the functions below.

A function the engine ships that reads a file, an address, another server or the engine's own
settings and host, or waits or acts on it, is refused by name wherever it stands (V007,
``server_functions.ENGINES_OWN``, REQ-001)."""

# Requirements: REQ-001, REQ-870, REQ-1156, REQ-1928

from __future__ import annotations

import functools
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import NamedTuple

import sqlglot.expressions as exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.postgres import Postgres

from provisa.compiler import shipped_functions as shipped
from provisa.compiler.cte_utils import names_a_cte_in_scope
from provisa.compiler.operation_function import has_table_form
from provisa.compiler.sql_validator import (
    ValidationViolation,
    not_governed,
    not_served,
    postgres_functions,
)
from provisa.compiler.value_fields import Model, fields_not_had
from provisa.core.command_bindings import binding_name
from provisa.security.mutation_authz import MutationKind, classify_kind
from provisa.transpiler.engine_functions import _NAMED  # pyright: ignore[reportPrivateUsage]
from provisa.transpiler.pg_forms_enum import NOT_SUPPORTED
from provisa.transpiler.pg_forms_system import SERVER_STATE
from provisa.transpiler.pg_syntax import OVERLAPS
from provisa.transpiler.server_functions import (
    ACTS_WHERE_SENT,
    ACTS_WHERE_THE_TABLE_IS,
    ENGINES_OWN,
    READS_THE_SERVER,
    RUNS_SQL_AS_TEXT,
    TELLS_THE_LOGIN,
    WRITTEN_BEFORE_GOVERNANCE,
    refused_in_a_governed_statement,
    tells_a_session_setting,
)
from provisa.transpiler.xml_syntax import MAPPINGS

#: What PostgreSQL's grammar reads as a call and pg_proc does not list.
_GRAMMAR = frozenset(
    """
    all any array cast coalesce collation cube current_catalog current_date current_role
    current_schema current_time current_timestamp current_user exists extract greatest grouping
    json json_array json_arrayagg json_exists json_object json_objectagg json_query json_scalar
    json_serialize json_table json_value least localtime localtimestamp merge_action normalize
    nullif overlay position rollup row session_user some substring system_user treat trim user
    xmlconcat xmlelement xmlexists xmlforest xmlparse xmlpi xmlroot xmlserialize xmltable
    """.split()
)
#: What Provisa defines: a similarity search (REQ-423), an embedding, a metric's value (REQ-1318),
#: what a Cypher read is lowered to, which every engine has a form of (engine_functions), what the
#: product writes into a statement ahead of its governance, the functions of the subtypes it
#: declares (REQ-2171), a column form another rule refuses by its own words (column_forms), and the
#: name the reader gives every call of PostgreSQL's overlaps, which is never sent on as itself.
_PROVISAS = (
    frozenset({"cosine_similarity", "embed", "metric", "columns", OVERLAPS})
    | _NAMED
    | WRITTEN_BEFORE_GOVERNANCE
    | shipped.GEOMETRY
)
#: The schemas PostgreSQL's own functions are called by.
_OWN_SCHEMAS = frozenset({"pg_catalog", "information_schema"})
#: The schema DuckDB holds its functions in, ``main.lower(x)``.
_DUCKDBS_SCHEMA = "main"
#: The nodes sqlglot's PostgreSQL writer has a form of that calls a function PostgreSQL does not
#: ship, and the name it calls: judged by it, as a node with no form is by its own.
_SENT_AS: dict[type[exp.Expr], str] = {
    exp.AIForecast: "forecast",
    exp.ArrayAny: "filter",
    exp.ArrayFilter: "filter",
    exp.ArrayInsert: "array_insert",
    exp.ArraySort: "array_sort",
    exp.Columns: "columns",
    exp.DynamicIdentifier: "identifier",
    exp.FeaturesAtTime: "features_at_time",
    exp.GapFill: "gap_fill",
    exp.GenerateBool: "generate_bool",
    exp.GenerateDouble: "generate_double",
    exp.GenerateEmbedding: "generate_embedding",
    exp.GenerateInt: "generate_int",
    exp.GenerateTable: "generate_table",
    exp.GenerateText: "generate_text",
    exp.Hex: "hex",
    exp.Levenshtein: "levenshtein",
    exp.LowerHex: "hex",
    exp.MLForecast: "forecast",
    exp.MapFromEntries: "map_from_entries",
    exp.OpenJSON: "openjson",
    exp.ParseDatetime: "parse_datetime",
    exp.Predict: "predict",
    exp.Struct: "struct",
    exp.UnixSeconds: "timestampdiff",
    exp.VarMap: "map",
    exp.VectorSearch: "vector_search",
    exp.WeightString: "weight_string",
}
#: PostgreSQL's own operators, by name: one of any other name, or of another schema, calls a
#: function of its source.
_OPERATORS = frozenset(
    """
    !! !~ !~* !~~ !~~* # ## #- #> #>> % & && &< &<| &> * *< *<= *<> *= *> *>= + - -> ->> -|- / <
    <-> << <<= <<| <= <> != <@ <^ = > >= >> >>= >^ ? ?# ?& ?- ?-| ?| ?|| @ @-@ @> @? @@ @@@ ^ ^@ |
    |&> |/ |>> || ||/ ~ ~* ~<=~ ~<~ ~= ~>=~ ~>~ ~~ ~~*
    """.split()
)
#: PostgreSQL's function of a setting, judged by the setting it names.
_SETTING = "current_setting"
#: What PostgreSQL ships that acts on the server a statement is sent to, which the validator refuses
#: where the statement names a table (``refused_in_a_governed_statement``) and the engine would run
#: where it names none: all it has no answer of its own for.
_NO_TABLE_ANSWERS = READS_THE_SERVER - RUNS_SQL_AS_TEXT - SERVER_STATE - NOT_SUPPORTED - MAPPINGS
#: What a catalog statement holds Provisa's own answer in place of (catalog_route), so its call
#: reaches no server.
_CATALOG_ANSWERS = frozenset({_SETTING, "pg_current_xact_id", "txid_current"}) | TELLS_THE_LOGIN
#: The engines ``{}`` is written for as a value.
_WRITES_EMPTY_STRUCTS = frozenset({"clickhouse", "duckdb"})
#: The words of PostgreSQL's grammar for the login, which sqlglot reads as nodes of their own.
_LOGIN_NODES: dict[type[exp.Expr], str] = {
    exp.CurrentUser: "current_user",
    exp.SessionUser: "session_user",
}
#: The implementation kinds a source holds as a function of its own, which an expression calls.
_IN_ITS_SOURCE = "source_procedure"


def name_means(name: str, written_as: str, quoted: bool) -> bool:
    """Whether ``written_as`` names ``name`` as PostgreSQL compares names: exactly where it is
    written in quotes, in any case where it is not."""
    return written_as == name if quoted else written_as.lower() == name.lower()


class Written(NamedTuple):
    """A function's name as a statement writes it."""

    name: str
    quoted: bool
    schema: exp.Expr | None = None

    def means(self, name: str) -> bool:
        """Whether it names ``name`` (:func:`name_means`)."""
        return name_means(name, self.name, self.quoted)


def written(call: exp.Expr) -> Written:
    """The name of the call ``call``, an ``exp.Anonymous``, and the schema it is qualified by."""
    parent = call.parent
    schema = None
    if isinstance(parent, exp.Table) and parent.this is call:
        schema = parent.args.get("db")
    elif isinstance(parent, exp.Dot) and parent.expression is call:
        schema = parent.this.expression if isinstance(parent.this, exp.Dot) else parent.this
        if not isinstance(schema, exp.Identifier):
            schema = None  # (value).f(), DuckDB's f(value)
    elif isinstance(parent, (exp.Filter, exp.WithinGroup)) and parent.this is call:
        # sqlglot reads a qualified call with FILTER or WITHIN GROUP as a column of its schema.
        held = parent.parent
        while isinstance(held, exp.Filter):
            held = held.parent
        if isinstance(held, exp.Column) and held.args.get("table"):
            schema = held.args["table"]
    named = call.this
    return Written(call.name, isinstance(named, exp.Identifier) and bool(named.quoted), schema)


def _same_name(node: exp.Expr, name: str) -> bool:
    quoted = isinstance(node, exp.Identifier) and bool(node.quoted)
    return Written(node.name, quoted).means(name)


@functools.lru_cache(maxsize=32)
def _engine_ships(dialect: str) -> frozenset[str]:
    """The names, in lower case, of the functions the engine of ``dialect`` ships beside
    PostgreSQL's. An engine with no list of its own here is read by the names sqlglot's reader of
    its dialect holds for it."""
    if dialect == "postgres":
        return frozenset()
    if dialect == "duckdb":
        return shipped.DUCKDB | shipped.DUCKDB_BOUND
    if dialect == "clickhouse":
        return shipped.CLICKHOUSE | shipped.CLICKHOUSE_AGGREGATES
    if dialect in ("trino", "athena", "presto"):
        return shipped.TRINO
    return frozenset(n.lower() for n in Dialect.get_or_raise(dialect).parser_class.FUNCTIONS)


def _combined(name: str) -> bool:
    """Whether ``name`` is a ClickHouse aggregate with combinators after it (``sumIf``)."""
    if name in shipped.CLICKHOUSE_AGGREGATES:
        return True
    return any(
        name.endswith(end) and _combined(name[: -len(end)])
        for end in shipped.CLICKHOUSE_COMBINATORS
        if len(name) > len(end)
    )


def _served_everywhere(name: str) -> bool:
    return name in postgres_functions() or name in _GRAMMAR or name in _PROVISAS


def is_shipped(name: str, dialect: str) -> bool:
    """Whether the function ``name``, in lower case, is one PostgreSQL or the engine of ``dialect``
    ships, or one Provisa defines."""
    return (
        _served_everywhere(name)
        or name in _engine_ships(dialect)
        or (dialect == "clickhouse" and _combined(name))
        or (dialect == "duckdb" and name in _OPERATORS)  # "~~"(a, b)
    )


@functools.cache
def _read_functions() -> frozenset[type[exp.Expr]]:
    return frozenset(exp.ALL_FUNCTIONS)


def _typed_names(call: exp.Expr) -> tuple[str, ...]:
    """The names, in lower case, of a function sqlglot reads as a node of its own and writes in
    PostgreSQL by name, as it writes one it does not know; () for one it has another form of."""
    kind = type(call)
    if kind not in _read_functions():
        return ()  # Provisa's own reading of PostgreSQL's syntax
    generator = Postgres.Generator
    own = tuple(n.lower() for n in kind.sql_names())  # type: ignore[attr-defined]
    if kind in _SENT_AS:
        return tuple(dict.fromkeys((*own, _SENT_AS[kind])))
    if kind in generator.TRANSFORMS or hasattr(generator, f"{kind.key}_sql"):
        return ()
    return own


def names_written_by(call: exp.Expr) -> list[Written]:
    """Each name ``call`` calls a function by, as it is written to PostgreSQL."""
    if isinstance(call, exp.Anonymous):
        return [written(call)]
    return [Written(name, False) for name in _typed_names(call)]


def names_called(tree: exp.Expr) -> frozenset[str]:
    """The names, in lower case, of the functions ``tree`` calls by name."""
    names: set[str] = set()
    for call in tree.find_all(exp.Func):
        names.update(
            (call.name.lower(),) if isinstance(call, exp.Anonymous) else _typed_names(call)
        )
    return frozenset(names)


@dataclass(frozen=True)
class Commands:
    """The registered commands a statement's calls are judged against. ``every``: all of them;
    ``usable``: those the role may use, an agent not offered to the person asking left out.
    ``transforms``: the names, in lower case, of the column transforms, which the pipeline applies
    where the role may use them and refuses elsewhere (REQ-2131). ``is_column``: whether a name,
    in lower case, is a registered column's."""

    every: tuple[dict, ...]
    usable: tuple[dict, ...]
    transforms: frozenset[str] = frozenset()
    is_column: Callable[[str], bool] = lambda name: False

    def named(self, call: Written) -> list[dict]:
        """The commands ``call`` names: by SQL binding, or by the function its source holds. One
        written in PostgreSQL's own schema is PostgreSQL's."""
        if call.schema is not None and call.schema.name.lower() in _OWN_SCHEMAS:
            return []
        return [c for c in self.every if _names_command(call, c)]


def _names_command(call: Written, command: Mapping) -> bool:
    bound = binding_name(dict(command), "sql")
    if bound is not None:
        if call.schema is not None and Written(
            f"{call.schema.name}.{call.name}", call.quoted
        ).means(bound):
            return True
        if call.means(bound):
            return True
    return _in_its_source(command) and call.means(command["function_name"])


def _in_its_source(command: Mapping) -> bool:
    return command.get("impl_kind", _IN_ITS_SOURCE) == _IN_ITS_SOURCE and bool(
        command.get("function_name")
    )


def _writes(command: Mapping) -> bool:
    return classify_kind(command.get("kind")) is MutationKind.WRITE


def read_as_relation(call: exp.Expr) -> bool:
    """Whether ``call`` stands where the statement reads a relation, V006's to judge."""
    held = call.parent
    while isinstance(held, exp.Dot):
        held = held.parent
    return isinstance(held, (exp.Table, exp.Lateral))


def _on_its_own(call: exp.Expr) -> bool:
    """Whether the rows of ``call``, read in FROM, are all the statement reads: the command is
    then called once, and its rows are only ordered, cut or filtered."""
    item = call.parent
    if not isinstance(item, exp.Table):
        return False
    root = item.root()
    if [t for t in root.find_all(exp.Table)] != [item]:
        return False
    node: exp.Expr = item
    while isinstance(node.parent, exp.From) and isinstance(node.parent.parent, exp.Select):
        select = node.parent.parent
        if select.args.get("joins") or select.args.get("laterals"):
            return False
        if select is root:
            return True
        if not isinstance(select.parent, exp.Subquery):
            return False
        node = select.parent
    return False


def _unknown(name: str, relation: str = "") -> ValidationViolation:
    """The refusal of a function not known: one no steward registered and a command the role may
    not use read the same, so neither is told to exist. ``relation``: the one whose column the
    statement may have meant (``q.name``)."""
    if relation:
        return ValidationViolation(
            "V009",
            f"Column {relation}.{name} is not served: {relation!r} has no column {name!r}, and "
            "no function of that name is one this role may use",
        )
    return ValidationViolation(
        "V009",
        f"Function {name!r} is not served: it is no function of PostgreSQL or of the engine, and "
        "no command this role may use",
    )


def unknown_type(name: str) -> ValidationViolation:
    """The refusal of a cast to a type only a database defines, which may run its function."""
    return ValidationViolation(
        "V009",
        f"Type {name!r} is not served: it is no type of PostgreSQL or of the engine, and no enum "
        "of the source the statement reads",
    )


def _of_command(
    call: exp.Expr,
    name: Written,
    named: list[dict],
    commands: Commands,
    of_the_catalog: bool = False,
) -> ValidationViolation | None:
    """The refusal of ``call``, which names the commands ``named``; None where the role may make
    it. ``of_the_catalog``: a statement of the system catalog, which no source runs."""
    relation = read_as_relation(call)
    usable = [c for c in named if any(c is u for u in commands.usable)]
    if not usable:
        # V006 refuses it in FROM, as it refuses a name never registered.
        return None if relation else _unknown(name.name)
    writes = next((c for c in named if _writes(c)), None)
    if writes is not None and not (relation and _on_its_own(call)):
        if writes not in usable:
            return _unknown(name.name)
        return ValidationViolation(
            "V009",
            f"command {name.name!r} writes to its source and is called on its own: it cannot be "
            "composed in a query, a view or a materialized view",
        )
    if relation or any(_answered_later(c) for c in usable):
        return None
    if not of_the_catalog and any(called_in_its_source(name, c) for c in usable):
        return None
    return ValidationViolation(
        "V009",
        f"command {name.name!r} is not called in an expression: read it in FROM "
        f"(SELECT * FROM {name.name}(...))",
    )


def _answered_later(command: Mapping) -> bool:
    """Whether a later step answers a call of ``command`` in an expression, in its own words: a SQL
    expression is put in its place, a table's read is told the table to read, and an agent is
    refused once for each row (command_localize)."""
    kind = command.get("impl_kind")
    return kind in ("sql_expression", "agent") or has_table_form(dict(command))


def called_in_its_source(call: Written, command: Mapping) -> bool:
    """Whether ``call``, sent on as it is written, is the function ``command`` registers."""
    if not _in_its_source(command) or not call.means(command["function_name"]):
        return False
    if not call.quoted and command["function_name"] != command["function_name"].lower():
        return False  # unquoted, its source folds it to another name
    return call.schema is None or _same_name(call.schema, command["schema_name"])


def refused_calls(
    tree: exp.Expr,
    commands: Commands,
    dialect: Callable[[], str],
    casts: Collection[exp.Expr] = (),
    *,
    of_the_catalog: bool = False,
    names_written: Collection[str] = (),
) -> list[ValidationViolation]:
    """V009 for each function the statement ``tree`` calls that its role may not. ``tree`` is the
    statement as its caller wrote it, read as written (``sql_validator.READ``) and never changed;
    ``dialect`` gives the engine's, asked for a name PostgreSQL does not ship. ``casts``: the
    calls that are casts to a registered table's row type, V006's to refuse. ``of_the_catalog``: a
    statement of the system catalog, which Provisa answers with its own form of what PostgreSQL
    ships and never sends on as written. ``names_written``: the functions a step of Provisa's wrote
    calls of into the statement and its caller called none of (``ClientStatement.names_written``),
    so that every call of one here is Provisa's."""
    cast = {id(c.expression if isinstance(c, exp.Dot) else c) for c in casts}
    refused: dict[str, ValidationViolation] = {}
    for call in tree.find_all(exp.Func):
        if id(call) in cast:
            continue
        if isinstance(call, exp.Anonymous):
            found = _refused_call(
                call, written(call), commands, dialect, of_the_catalog, names_written
            )
        else:
            found = _refused_typed(call, commands, dialect, of_the_catalog, names_written)
        if found is not None:
            refused.setdefault(found.message, found)
    return [*refused.values(), *refused_operators(tree)]


def _of_the_model(call: exp.Anonymous, name: Written) -> bool:
    """Whether ``call`` stands as a relation of a schema no function of a server is in
    (``fin.payments(as_recorded => ...)``): a table's name is judged by V006, whatever it is."""
    return (
        name.schema is not None
        and name.schema.name.lower() not in {*_OWN_SCHEMAS, _DUCKDBS_SCHEMA}
        and read_as_relation(call)
    )


def _reads_the_server(
    call: exp.Expr, name: str, dialect: Callable[[], str], of_the_catalog: bool
) -> bool:
    """Whether ``call`` of the function ``name``, in lower case, reads or acts on the server the
    statement is sent to: PostgreSQL's own by its list, any other by its engine's. A catalog
    statement that names no table goes to no source; one that names a table may, and holds
    Provisa's own answer for :data:`_CATALOG_ANSWERS` alone."""
    if not _served_everywhere(name):
        return name in ENGINES_OWN.get(dialect(), frozenset())
    if of_the_catalog and (name in _CATALOG_ANSWERS or not _names_a_table(call)):
        return False
    if name in TELLS_THE_LOGIN and dialect() == "clickhouse":
        return True
    if not of_the_catalog and name in _NO_TABLE_ANSWERS and not _names_a_table(call):
        return True
    if name == _SETTING:
        return not tells_a_session_setting(_literal(call.expressions))
    return name in ACTS_WHERE_SENT or (name in ACTS_WHERE_THE_TABLE_IS and _names_a_table(call))


def server_calls(
    tree: exp.Expr,
    commands: Commands,
    dialects: Collection[str],
    *,
    of_the_catalog: bool = False,
) -> list[ValidationViolation]:
    """V007 for each call in ``tree`` -- SQL the model holds (a view's body, a row rule, a mask), or
    a governed statement with it in place -- of a function that reads or acts on its server
    (:func:`_reads_the_server`), judged as each of ``dialects`` reads it: the engine's, and those
    of the sources it reads. Any other function is its author's to call."""
    refused: dict[str, ValidationViolation] = {}
    for call in tree.find_all(exp.Func):
        login = _LOGIN_NODES.get(type(call))
        names = [Written(login, False)] if login else names_written_by(call)
        for name in names:
            low = name.name.lower()
            if commands.named(name) or (
                isinstance(call, exp.Anonymous) and _of_the_model(call, name)
            ):
                continue
            if any(_reads_the_server(call, low, lambda d=d: d, of_the_catalog) for d in dialects):
                refused.setdefault(low, not_served(low, "server"))
    return [*refused.values()]


def may_read_a_server(tree: exp.Expr) -> bool:
    """Whether ``tree`` calls what some engine here refuses (:func:`server_calls`)."""
    return bool(server_calls(tree, commands_of((), ()), (*ENGINES_OWN, "postgres")))


def _names_a_table(call: exp.Expr) -> bool:
    """Whether the statement ``call`` stands in reads a table, and so may run where that is."""
    return any(
        isinstance(table.this, exp.Identifier) and not names_a_cte_in_scope(table)
        for table in call.root().find_all(exp.Table)
    )


def _literal(arguments: list[exp.Expr]) -> str | None:
    """The text the first of ``arguments`` is written as; None for one that is no literal."""
    first = arguments[0] if arguments else None
    while isinstance(first, (exp.Cast, exp.Paren)):
        first = first.this
    return first.name if isinstance(first, exp.Literal) and first.is_string else None


def refused_operators(tree: exp.Expr) -> list[ValidationViolation]:
    """V009 for each operator the statement ``tree`` writes as ``OPERATOR(schema.name)`` that is
    not PostgreSQL's: it calls a function of its source, which it does not name."""
    refused = []
    for node in tree.find_all(exp.Operator):
        written_as = str(node.args["operator"])
        schema, _, name = written_as.rpartition(".")
        if schema.strip().strip('"').lower() in ("", "pg_catalog") and name.strip() in _OPERATORS:
            continue
        refused.append(
            ValidationViolation(
                "V009",
                f"Operator {written_as!r} is not served: it is no operator of PostgreSQL",
            )
        )
    return refused


def refused_fields(tree: exp.Expr, model: Callable[[], Model]) -> list[ValidationViolation]:
    """V009 for each ``(value).name`` in the statement ``tree`` that names no field of its value,
    and each ``q.name`` no column of ``q``: PostgreSQL reads it as the call ``name(value)``. ``model`` gives what the model says of the
    tables it reads."""
    return [
        _unknown(name, relation) for relation, name in dict.fromkeys(fields_not_had(tree, model))
    ]


def refused_names(tree: exp.Expr) -> list[ValidationViolation]:
    """V009 for each function a graph statement names in a namespace of no language's own, read
    from the tree its translator built: the translator hands on such a name whole
    (``a.b(...)``), and a surface that has no command of it to put there leaves it so. A name the
    translator writes itself, and any in a command's own SQL, is never one word with a dot."""
    names = dict.fromkeys(c.name for c in tree.find_all(exp.Anonymous) if "." in c.name)
    return [_unknown(name) for name in names]


def _refused_call(
    call: exp.Anonymous,
    name: Written,
    commands: Commands,
    dialect: Callable[[], str],
    of_the_catalog: bool,
    names_written: Collection[str],
) -> ValidationViolation | None:
    named = commands.named(name)
    if named:
        return _of_command(call, name, named, commands, of_the_catalog)
    low = name.name.lower()
    if low in commands.transforms and name.schema is None and not name.quoted:
        return None
    if not _of_the_model(call, name) and _reads_the_server(call, low, dialect, of_the_catalog):
        return not_served(low, "server")
    if read_as_relation(call):
        # V006 compares a command's name in any case: one quoted as another name is no command.
        close = commands.named(Written(name.name, False, name.schema))
        return not_governed(call) if close else None
    if low == "columns":
        return None  # a form of the select list, refused as one (V006), whatever it is written of
    if low in MAPPINGS or refused_in_a_governed_statement(low, True) is not None:
        return None  # refused, or served, by its own rule (V006, V007)
    if name.quoted and name.name != low:
        return _unknown(name.name)  # PostgreSQL's and the engine's are named in lower case
    if (
        name.schema is not None
        and name.schema.name.lower() not in _OWN_SCHEMAS
        and not (dialect() == "duckdb" and name.schema.name.lower() == _DUCKDBS_SCHEMA)
        # DuckDB reads column.upper() as upper(column); whether it is served is V003's to judge.
        and not (dialect() == "duckdb" and commands.is_column(name.schema.name.lower()))
    ):
        return _unknown(f"{name.schema.name}.{name.name}")
    if low in names_written or _served_everywhere(low) or is_shipped(low, dialect()):
        return None
    return _unknown(name.name)


def _refused_typed(
    call: exp.Expr,
    commands: Commands,
    dialect: Callable[[], str],
    of_the_catalog: bool,
    names_written: Collection[str],
) -> ValidationViolation | None:
    """As :func:`_refused_call`, for a function sqlglot reads as a node of its own."""
    login = _LOGIN_NODES.get(type(call))
    if login is not None and _reads_the_server(call, login, dialect, of_the_catalog):
        return not_served(login, "server")
    names = _typed_names(call)
    if not names or read_as_relation(call) or _is_struct_literal(call, dialect):
        return None
    if any(n in postgres_functions() or n in _GRAMMAR for n in names):
        return None
    for name in names:
        as_written = Written(name, False)
        named = commands.named(as_written)
        if named:
            return _of_command(call, as_written, named, commands, of_the_catalog)
    if any(n in names_written or _served_everywhere(n) or is_shipped(n, dialect()) for n in names):
        return None
    return _unknown(names[0])


def _is_struct_literal(call: exp.Expr, dialect: Callable[[], str]) -> bool:
    """Whether ``call`` is a struct written as a value (``{'a': 1}``, ``MAP {'a': 1}``), which
    sqlglot reads as the node of the call ``struct(...)``. One with its fields named is written on
    as no call, however it was written: PostgreSQL's grammar takes no ``struct(1 AS a)``. ``{}``
    would be written as ``struct()``, so it is a value only where the engine answers it, in a
    statement that names no table."""
    if not isinstance(call, exp.Struct):
        return False
    if call.expressions:
        return all(isinstance(field, exp.PropertyEQ) for field in call.expressions)
    return dialect() in _WRITES_EMPTY_STRUCTS and not _names_a_table(call)


def commands_of(
    every: Iterable[dict],
    usable: Iterable[dict],
    transforms: Iterable[str] = (),
    is_column: Callable[[str], bool] = lambda name: False,
) -> Commands:
    """:class:`Commands`, each command once: a registry holds one under several names."""
    return Commands(
        _once(every), _once(usable), frozenset(n.lower() for n in transforms), is_column
    )


def _once(commands: Iterable[dict]) -> tuple[dict, ...]:
    return tuple({id(c): c for c in commands}.values())
