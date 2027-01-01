# Copyright (c) 2026 Kenneth Stott
# Canary: 5e1c7a34-92bd-4f06-8a7b-c3d9e0f41b62
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Whether a statement Polly wrote changes anything: the one rule her chat's tools ask (REQ-2114).

In the chat a change runs only once the person confirms it, so a statement that makes one is
refused before it runs, by name, with where the change is put to them instead. It is told from
the parsed statement and the kind of each command it calls (:func:`command_tools.is_change`), read
as the surface that runs it reads it, never from words in the text:

- SQL reads when every statement of the text is a query holding no write (a WITH's included), no
  SELECT INTO and no call, in any position, of a command that is a change. A temporary table of the
  text's own is written freely: it belongs to that one request and ends with it.
- Cypher reads when it holds no write clause and calls no such command, alone or composed.
- GraphQL reads when it holds no mutation field but a command that is no change.
- SPARQL reads when it is no update.

A command that reads may be handed a statement as an argument (``provisa.describe``'s ``sql``, a
relation given as a query, a graph projection's queries): that statement is held to the same rule,
as deep as it goes, with the values it will be run with: a projection's queries are given the
parameters of that projection's own configuration, never the statement's that calls it. One whose
value is not known here is refused (:class:`NotJudged`). A text its language does not hold is not
judged here: what runs it refuses it, with the reason. As a command's argument it is refused, since
the command writes it into a statement of its own.

What a SQL statement calls is told by the one rule of what a statement may call
(``compiler.called_functions``): a command by every name that runs it, its function's in its
source included. In SQL handed to a command, a function that rule does not know is refused too.

The rule is the chat's. Every other MCP client's call runs as before. An export of a Cypher
query's answer (REQ-713) asks a stricter one (:func:`refuse_no_query_commands`): it runs no command
but a query, not even one that acts on the caller's own graph session alone.
"""

# Requirements: REQ-713, REQ-2114

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType
from typing import Any

from graphql import Undefined

from provisa.api.mcp import command_tools


class ChangeNotRun(ValueError):
    """A statement that changes something, sent through a tool that runs it at once."""


class NotJudged(ChangeNotRun):
    """A statement handed to a command, of which it cannot be told whether it changes anything."""


class _Unreadable(Exception):
    """A text its language does not hold."""


#: The value of an argument that is not known before the statement runs. It is graphql-core's own
#: value of a variable that is given none, which a document's arguments hold as it reads them.
_UNKNOWN = Undefined

#: How deep the queries of projections may be, one within another. A parameter hands a query on
#: without writing it again, so a query can hold itself.
_PROJECTED_DEPTH = 32
#: How many of them are judged for one statement in all: where each query projects the next one
#: twice, a short statement holds millions.
_PROJECTED_IN_ALL = 200


@dataclasses.dataclass
class _Rule:
    """What one statement is held to, those it hands to commands included."""

    #: Which commands it may not call.
    refused: Callable[[dict], bool]
    #: The queries of projections judged so far, and how many the one being judged is within.
    projected: int = 0
    depth: int = 0

    def enter_projection(self, command: dict) -> None:
        self.projected += 1
        self.depth += 1
        if self.depth > _PROJECTED_DEPTH:
            raise NotJudged(
                f"{command['name']} projects queries more than {_PROJECTED_DEPTH} deep, one within "
                "another"
            )
        if self.projected > _PROJECTED_IN_ALL:
            raise NotJudged(
                f"The statement projects more than {_PROJECTED_IN_ALL} queries in all, those its "
                "projections' own queries project included"
            )


_ON_PAGE = {
    "sql": "navigate to /sql with it as state.sql and no autoRun",
    "graphql": "navigate to /query with it as state.query and no autoRun",
    "cypher": 'navigate to /graph with it as state.query and state.hold="write"',
    "sparql": 'navigate to /sparql with it as state.query and state.hold="write"',
}


def refuse_change(state: Any, role: str, language: str, text: str) -> None:
    """Raise :class:`ChangeNotRun` when ``text``, a statement of ``language`` (sql, cypher, graphql
    or sparql) run as ``role``, changes anything."""
    try:
        _JUDGES[language](state, role, text, _Rule(command_tools.is_change))
    except _Unreadable:
        return  # by design: what runs it refuses it, saying why its language does not hold it


def refuse_no_query_commands(
    state: Any, role: str, query: str, params: Mapping[str, Any]
) -> None:  # REQ-713
    """Raise :class:`ChangeNotRun` when the Cypher ``query``, run as ``role`` with ``params``, calls
    a command that is no query, at any depth: composed, in a subquery, or in a statement it hands
    to a command that is one."""
    try:
        _judge_cypher(state, role, query, _Rule(command_tools.is_no_query), params=params)
    except _Unreadable:
        return  # by design: what runs it reads it with the same parser, and refuses it


def refuse_changing_arguments(
    state: Any, role: str, command: dict, arguments: Mapping[str, Any]
) -> None:
    """Raise :class:`ChangeNotRun` when a statement ``command`` is handed in ``arguments`` (by name)
    is not one query that reads."""
    _judge_arguments(state, role, command, arguments, _Rule(command_tools.is_change))


def _judge_arguments(
    state: Any, role: str, command: dict, arguments: Mapping[str, Any], rule: _Rule
) -> None:
    if command["name"] == "provisa.query_metric" and arguments.get("filters") is not None:
        _refuse_changing_filter(state, role, arguments, rule)
    for name, value in arguments.items():
        language = _statement_language(command, name, value)
        if language is None:
            continue
        if value is _UNKNOWN:
            raise _not_known(command, name)
        given = {}
        if language == "cypher":
            given = {"params": _projection_parameters(command, arguments)}
            rule.enter_projection(command)
        try:
            _JUDGES[language](state, role, str(value), rule, whole=True, **given)
        except _Unreadable as why:
            raise NotJudged(
                f"{command['name']} takes one {language} query that reads as {name}, and this is "
                f"not one: {why}"
            ) from None
        if language == "cypher":
            rule.depth -= 1


def _not_known(command: dict, name: str) -> NotJudged:
    return NotJudged(
        f"The value of the argument {name} of {command['name']} is not known before the statement "
        "runs, so it cannot be told what it would run: write the value in the call, or give the "
        "parameter it names"
    )


def _projection_parameters(command: dict, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """The parameters the queries of a projection are run with, which its configuration gives them
    (graph_analytics/projection.project_cypher)."""
    configuration = arguments.get("configuration")
    if configuration is None:
        return {}
    parameters = configuration.get("parameters") if isinstance(configuration, dict) else _UNKNOWN
    if parameters is None:
        return {}
    if not isinstance(parameters, dict):
        raise NotJudged(
            f"{command['name']} takes a map as its configuration, and in it a map as parameters, "
            "each written in the call or given as a parameter"
        )
    return parameters


def _refuse_changing_filter(
    state: Any, role: str, arguments: Mapping[str, Any], rule: _Rule
) -> None:
    """``provisa.query_metric``'s ``filters`` is a condition the command writes into a statement of
    its own, so the statement judged is the one it writes."""
    from sqlglot.errors import SqlglotError

    from provisa.api.metric_commands import dimension_names
    from provisa.compiler.metric_expand import metric_semantic_statement

    for name in ("metric", "dimensions", "filters"):
        if arguments.get(name) is _UNKNOWN:
            raise _not_known({"name": "provisa.query_metric"}, name)
    try:
        written = metric_semantic_statement(
            str(arguments["metric"]),
            dimension_names(str(arguments.get("dimensions") or "")),
            str(arguments["filters"]),
        )
        # A called command keeps its own name, which the generator would write in capitals.
        text = written.sql(dialect="postgres", normalize_functions=False)
        _judge_sql(state, role, text, rule, whole=True)
    except (SqlglotError, _Unreadable) as why:
        raise NotJudged(
            f"provisa.query_metric takes one SQL condition as filters, and this is not one: {why}"
        ) from None


def _refuse_write(what: str, language: str) -> None:
    raise ChangeNotRun(
        f"{what} changes data, so the chat does not run it. Put it to the user unrun: "
        f"{_ON_PAGE[language]}; it runs when they press Run"
    )


def _refuse_command(state: Any, role: str, command: dict, language: str, rule: _Rule) -> None:
    """Refuse a call of ``command`` when ``rule`` does, naming how it is put to the person."""
    if not rule.refused(command):
        return
    offered = command_tools.name_offered(state, role, command)
    how = (
        f"Call it with call_command as {offered}, which shows it to the user to confirm"
        if offered is not None
        else f"It is not offered to you as a command, so put it to the user unrun: {_ON_PAGE[language]}"
    )
    raise ChangeNotRun(
        f"The command {command['name']} changes data, so the chat does not run it in a "
        f"statement. {how}"
    )


#: The arguments the commands Provisa ships take a statement in, and its language.
_STATEMENT_ARGUMENTS = {"sql": "sql", "nodeQuery": "cypher", "relationshipQuery": "cypher"}


def _statement_language(command: dict, name: str, value: Any) -> str | None:
    """The language of the statement ``command`` runs from its argument ``name``, or None when the
    argument is no statement."""
    from provisa.core.builtin_commands import is_system
    from provisa.executor.function_dispatch import (
        _relation_form,  # pyright: ignore[reportPrivateUsage]
    )

    if is_system(command):
        return _STATEMENT_ARGUMENTS.get(name)
    declared = next((a for a in command.get("arguments") or [] if a["name"] == name), None)
    if declared is None or declared.get("arg_kind") != "result_set":
        return None
    # A value that is not known may be a query.
    return "sql" if value is _UNKNOWN or _relation_form(value) == "query" else None


def _by_position(command: dict, values: list[Any]) -> dict[str, Any]:
    """A call's ``values`` by the names of the arguments they are for. More than it declares are
    refused by the call itself."""
    return dict(zip([a["name"] for a in command.get("arguments") or []], values, strict=False))


def _judge_command(
    state: Any,
    role: str,
    command: dict,
    arguments: Mapping[str, Any],
    language: str,
    rule: _Rule,
) -> None:
    _refuse_command(state, role, command, language, rule)
    _judge_arguments(state, role, command, arguments, rule)


# --- SQL ---------------------------------------------------------------------------------------


def _judge_sql(state: Any, role: str, text: str, rule: _Rule, *, whole: bool = False) -> None:
    """``whole``: the text is one query, a command's argument."""
    from sqlglot.errors import SqlglotError

    from provisa.compiler.sql_rewrite import split_sql_statements
    from provisa.pgwire.client_statement import ClientStatement

    try:
        statements = split_sql_statements(text)
    except SqlglotError as exc:
        raise _Unreadable(str(exc)) from None
    # The text's own temporary tables, as the statements so far leave them; an argument has none.
    own: set[str] | None = None if whole else set()
    unread: _Unreadable | None = None
    for written in statements:
        statement = ClientStatement(written)
        tree = statement.tree()
        if tree is None:
            # The statements after it are judged too: which of them would run is not known here.
            unread = _Unreadable(str(statement.error()))
            continue
        _judge_sql_statement(state, role, statement, tree, own, rule)
        if whole:
            _refuse_functions_not_known(state, role, statement)
    if unread is not None:
        raise unread
    if whole and len(statements) != 1:
        raise _Unreadable(f"it holds {len(statements)} statements")


def _refuse_functions_not_known(state: Any, role: str, statement: Any) -> None:
    """Refuse ``statement``, handed to a command, where it calls a function its role may not."""
    from provisa.compiler.called_functions import refused_calls
    from provisa.pgwire.call_rights import commands_judged

    refused = refused_calls(
        statement.as_written(statement.text),
        # DuckDB reads column.upper() as a call: whether a name is a column is told where it runs.
        dataclasses.replace(commands_judged(state, role), is_column=lambda name: True),
        lambda: state.federation_engine.dialect,
        # What reads the server is refused where the statement runs, which knows if it is one of
        # the catalog.
        of_the_catalog=True,
    )
    if refused:
        raise NotJudged("; ".join(r.message for r in refused))


def _commands_called(commands: Any, call: Any) -> list[dict]:
    """The commands of its role the call ``call`` names."""
    from provisa.compiler.called_functions import written

    name = written(call)
    # A call on its own is answered as the command of its bare name whatever schema it is written
    # in, PostgreSQL's own too (command_localize.called_name).
    named = commands.named(name) or commands.named(name._replace(schema=None))
    return [c for c in named if any(c is u for u in commands.usable)]


def _judge_sql_statement(
    state: Any, role: str, statement: Any, tree: Any, own: set[str] | None, rule: _Rule
) -> None:
    import sqlglot.expressions as exp

    from provisa.compiler.write_admission import WRITES
    from provisa.pgwire.call_rights import commands_judged
    from provisa.pgwire.function_call import standalone_call

    commands = commands_judged(state, role)
    if isinstance(tree, exp.Command) and tree.name.upper() == "CALL":
        call = standalone_call(statement, state, role)
        if call is None:
            raise ChangeNotRun(
                f"{statement.text} calls no command the user's role is served; read list_commands"
            )
        name, values = call
        command = next(c for c in commands.usable if c["name"] == name)
        given = _by_position(command, [_sql_value(v) for v in values])
        _judge_command(state, role, command, given, "sql", rule)
        return
    temporary = own is not None and _writes_own_temporary(tree, own)
    for node in tree.walk():
        if isinstance(node, WRITES) and not (temporary and node is tree):
            _refuse_write(_verb(node), "sql")
        if isinstance(node, exp.Into):
            _refuse_write("SELECT INTO", "sql")
        if isinstance(node, exp.Anonymous):
            values = [_sql_value(v) for v in node.expressions]
            for command in _commands_called(commands, node):
                _judge_command(state, role, command, _by_position(command, values), "sql", rule)
    if temporary or isinstance(tree, (exp.Query, exp.Values)):
        return
    raise ChangeNotRun(
        f"{_verb(tree)} is no query, and the chat runs only queries. A change to the model is put "
        "to the user with admin_mutation or call_command; any other statement, unrun: "
        f"{_ON_PAGE['sql']}"
    )


def _verb(tree: Any) -> str:
    """What a statement does, as its writer names it: ``DELETE``, ``CREATE VIEW``, ``VACUUM``."""
    import sqlglot.expressions as exp

    from provisa.compiler.definitions import definition_kind

    if isinstance(tree, exp.TruncateTable):
        return "TRUNCATE"
    if isinstance(tree, exp.Command):
        return definition_kind(tree) or tree.name.upper()
    return definition_kind(tree) or tree.key.upper()


def _sql_value(node: Any) -> str:
    """A call's argument as the command is handed it: a string's text, any other as written."""
    import sqlglot.expressions as exp

    if isinstance(node, exp.Literal) and node.is_string:
        return node.name
    return node.sql()


def _writes_own_temporary(tree: Any, own: set[str]) -> bool:
    """Whether ``tree`` creates, writes or drops a temporary table of the text's own, as the
    pipeline tells it (``temp_tables.action_of``); ``own`` is left as the statement leaves it."""
    import sqlglot.expressions as exp

    if tree.args.get("with_") is not None:
        return False  # led by WITH, it is no statement on a temporary table there
    if isinstance(tree, exp.Create):
        properties = tree.args.get("properties")
        if str(tree.args.get("kind", "")).upper() != "TABLE" or not (
            properties is not None
            and any(isinstance(p, exp.TemporaryProperty) for p in properties.expressions)
        ):
            return False
        own.add(_target_name(tree) or "")
        return True
    dropped = isinstance(tree, exp.Drop) and str(tree.args.get("kind", "")).upper() == "TABLE"
    if not dropped and not isinstance(tree, (exp.Insert, exp.Update, exp.Delete)):
        return False
    name = _target_name(tree)
    if name is None or name not in own:
        return False
    if dropped:
        own.discard(name)
    return True


def _target_name(tree: Any) -> str | None:
    """The unqualified table a statement is on; None when it names it with a schema, or drops several."""
    import sqlglot.expressions as exp

    if isinstance(tree, exp.Drop):
        dropped = list(tree.find_all(exp.Table))
        target = dropped[0] if len(dropped) == 1 else None
    else:
        target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
    if not isinstance(target, exp.Table) or target.db or target.catalog:
        return None
    return target.name


# --- Cypher ------------------------------------------------------------------------------------


def _judge_cypher(
    state: Any,
    role: str,
    text: str,
    rule: _Rule,
    *,
    whole: bool = False,
    params: Mapping[str, Any] = MappingProxyType({}),
) -> None:
    """``params``: the values ``text`` is run with, where its caller has them."""
    from provisa.cypher.command_call import parse_command_call
    from provisa.cypher.parser import CypherParseError, parse_cypher_statement
    from provisa.gql.ir import ProcedureCall
    from provisa.gql.translator_types import CypherTranslateError

    # A call that cannot be read as one is refused as itself (CommandCallRefused, a ValueError).
    alone = parse_command_call(text, dict(params))
    if alone is not None:
        _judge_cypher_call(state, role, alone.name, alone.values, rule)
        return
    try:
        ast = parse_cypher_statement(text)
    except (CypherParseError, CypherTranslateError) as exc:
        raise _Unreadable(str(exc)) from None
    for part in _nodes(ast):
        if isinstance(part, ProcedureCall):
            values = [_cypher_value(a, params) for a in part.args]
            _judge_cypher_call(state, role, part.name, values, rule)
    writes = [w for part in _nodes(ast) if hasattr(part, "writes") for w in part.writes]
    if writes:
        _refuse_write(type(writes[0]).__name__.removesuffix("Clause").upper(), "cypher")


def _cypher_value(argument: Any, params: Mapping[str, Any]) -> Any:
    """A composed call's argument as the command is handed it (gql/translator._call_value): a
    value, a parameter's, or a list or map of them. Any other, a node the statement matched or an
    expression, is not known here."""
    from provisa.gql.expr_ast import ListLiteral, Literal, MapLiteral, Parameter

    if isinstance(argument, Literal):
        return argument.value
    if isinstance(argument, Parameter):
        return params.get(argument.name, _UNKNOWN)
    if isinstance(argument, ListLiteral):
        return [_cypher_value(item, params) for item in argument.items]
    if isinstance(argument, MapLiteral):
        return {key: _cypher_value(held, params) for key, held in argument.entries}
    return _UNKNOWN


def _judge_cypher_call(
    state: Any, role: str, name: str, values: list[Any] | dict[str, Any], rule: _Rule
) -> None:
    """``values``: by position, or the parameters a call without parentheses takes each of its
    arguments from, by name (REQ-2001)."""
    from provisa.api.data.action_exec import usable_commands

    command = usable_commands(state, role, language="cypher").get(name)
    if command is None:
        return  # any other name is answered, or refused, where it runs
    if isinstance(values, dict):
        given = {
            a["name"]: values.get(a["name"], _UNKNOWN)
            for a in command["arguments"]
            if a["name"] in values or "default" not in a
        }
    else:
        given = _by_position(command, values)
    _judge_command(state, role, command, given, "cypher", rule)


def _nodes(value: Any) -> Iterator[Any]:
    """Every node of a parsed Cypher statement, its subqueries' and its UNION's included."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        yield value
        for field in dataclasses.fields(value):
            yield from _nodes(getattr(value, field.name))
    elif isinstance(value, dict):
        for held in value.values():
            yield from _nodes(held)
    elif isinstance(value, (list, tuple)):
        for held in value:
            yield from _nodes(held)


# --- GraphQL -----------------------------------------------------------------------------------


def _judge_graphql(state: Any, role: str, text: str, rule: _Rule, *, whole: bool = False) -> None:
    """The document's fields are read off the role's schema, whose command fields say which command
    each is (compiler/actions_schema.py)."""
    from graphql import (
        FieldNode,
        FragmentDefinitionNode,
        GraphQLError,
        OperationDefinitionNode,
        OperationType,
        parse,
        value_from_ast_untyped,
    )

    try:
        document = parse(text)
    except GraphQLError as exc:
        raise _Unreadable(exc.message) from None
    fragments = {
        d.name.value: d for d in document.definitions if isinstance(d, FragmentDefinitionNode)
    }
    for operation in document.definitions:
        if not isinstance(operation, OperationDefinitionNode):
            continue
        given = {
            v.variable.name.value: value_from_ast_untyped(v.default_value)
            for v in operation.variable_definitions
            if v.default_value is not None
        }
        mutation = operation.operation == OperationType.MUTATION
        commands = _command_fields(state, role, "Mutation" if mutation else "Query")
        for field in _root_fields(operation, fragments, set()):
            assert isinstance(field, FieldNode)
            command = commands.get(field.name.value)
            if command is not None:
                arguments = {
                    a.name.value: value_from_ast_untyped(a.value, given) for a in field.arguments
                }
                _judge_command(state, role, command, arguments, "graphql", rule)
            elif mutation:
                _refuse_write(f"The mutation {field.name.value}", "graphql")


def _command_fields(state: Any, role: str, root: str) -> dict[str, dict]:
    """The commands ``role``'s GraphQL schema offers on ``root``, by field name."""
    from provisa.api.command_fields import command_fields

    from provisa.api.person_schema import served_schema

    schema = state.schemas.get(role)
    if schema is None:
        return {}
    served = served_schema(state, role, schema)  # REQ-2478: as the person is served it
    return {f.field_name: f.definition for f in command_fields(served) if f.root == root}


def _root_fields(selecting: Any, fragments: dict[str, Any], read: set[str]) -> Iterator[Any]:
    """The root fields an operation selects, those of the fragments it spreads included. ``read``
    holds the names of the operation's fragments already read: each is read once."""
    from graphql import FieldNode, FragmentSpreadNode

    for selection in selecting.selection_set.selections:
        if isinstance(selection, FieldNode):
            yield selection
        elif isinstance(selection, FragmentSpreadNode):
            name = selection.name.value
            if name in fragments and name not in read:
                read.add(name)
                yield from _root_fields(fragments[name], fragments, read)
        else:
            yield from _root_fields(selection, fragments, read)


# --- SPARQL ------------------------------------------------------------------------------------


def _judge_sparql(state: Any, role: str, text: str, rule: _Rule, *, whole: bool = False) -> None:
    """A SERVICE clause calls only a command that reads (api/data/sparql_commands.py), so an update
    is the one change SPARQL makes."""
    import provisa.sparql_query.compiler  # noqa: F401  # makes rdflib's grammar safe to share
    from rdflib.plugins.sparql.parser import parseUpdate

    try:
        operations = parseUpdate(text).request
    except Exception as exc:  # allow-ble: rdflib raises pyparsing's and its own errors alike
        raise _Unreadable(str(exc)) from None  # a query, or no SPARQL at all
    for operation in operations:
        _refuse_write(f"The SPARQL update {operation.name}", "sparql")


_JUDGES = {
    "sql": _judge_sql,
    "cypher": _judge_cypher,
    "graphql": _judge_graphql,
    "sparql": _judge_sparql,
}
