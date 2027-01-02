# Copyright (c) 2026 Kenneth Stott
# Canary: 8d4b2c71-6a09-4f53-9e12-3c7a0d6f8b45
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""pgwire SELECT-of-a-registered-function binding to the shared executor (REQ-872).

Detects a bare ``SELECT * FROM fn(args)`` / ``SELECT fn(args)`` whose ``fn`` is a
registered tracked function, coerces its literal arguments, and adapts the executor's
row dicts back to a pgwire QueryResult. Invocation routes through the one shared
``invoke_command`` executor and its command admission.
"""

from __future__ import annotations

from provisa.executor.result import QueryResult
from provisa.pgwire.client_statement import ClientStatement


def _literal_value(node):
    """Coerce a sqlglot argument node to a Python value (string/number/bool/null). A quoted
    literal is PostgreSQL's type unknown, read by the command as its parameter's declared type
    (action_exec, argument_literals)."""
    import sqlglot.expressions as exp

    from provisa.api.data.argument_literals import UnknownLiteral
    from provisa.executor.command_localize import written_number

    if isinstance(node, exp.Literal):
        if node.is_string:
            return UnknownLiteral(node.this)
        return written_number(node)
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and node.this.is_number:
        return -written_number(node.this)
    if isinstance(node, exp.Boolean):
        return bool(node.this)
    if isinstance(node, exp.Null):
        return None
    return node.sql()  # fall back to the rendered SQL for anything exotic


def detect_sql_function_call(
    statement: ClientStatement, state, role_id: str, params: list | None = None
) -> tuple[str, list] | None:
    """(registered function name, positional arg values) of a STANDALONE function-call SELECT
    (:func:`standalone_call`), each ``$N`` argument the value of ``params`` bound to it; None for
    any other statement."""
    call = standalone_call(statement, state, role_id)
    if call is None:
        return None
    name, arguments = call
    return name, [_argument(a, params) for a in arguments]


def standalone_call(statement: ClientStatement, state, role_id: str) -> tuple[str, list] | None:
    """(registered function name, argument nodes as written) for a STANDALONE function-call SELECT,
    read on ``statement``'s tree, read where it arrived (REQ-913): never parsed here. No argument
    is read as a value, so a statement described before its parameters are bound (REQ-589) is
    recognized as the call it is.

    Handles only the direct forms where the command IS the whole query: ``SELECT fn(args)`` (scalar)
    and ``SELECT * FROM fn(args)`` (sole source, no joins). Returns None for a normal query, for SQL
    naming no registered function, OR for a COMPOSED statement (the command joined/sub-queried with
    other relations, or several commands) — composition is handled by inline localization in the
    shared _govern_and_route pipeline (REQ-1159), so this hook must NOT fire and mis-run one command
    as the whole result.
    """
    from provisa.api.data.action_exec import usable_commands

    # Webhooks are governed commands too (REQ-872) and route through the same shared executor, so a
    # webhook call is a standalone-function-call SELECT exactly like a function call. Only the
    # commands this role may call are recognized: one it may not reads as an unregistered name.
    callables = usable_commands(state, role_id)
    # A statement that names no registered command cannot be a call of one: the match below is on
    # the function name as written, and that name is in the text. Asked on every execution, so
    # the common statement — an ordinary read — is answered without a parse.
    # REQ-913: walk-test, decides only whether the statement's tree is read
    text = statement.text.lower()
    if not any(name.lower() in text for name in callables):
        return None
    import sqlglot.expressions as exp
    from sqlglot.errors import SqlglotError

    tree = statement.tree()
    if tree is None:
        return None  # a text PostgreSQL's grammar does not hold calls no command
    try:
        # REQ-1008 (amended 2026-12-02): a change is called CALL provisa.<name>(...) in SQL as in
        # Cypher. sqlglot keeps a CALL's call as the client wrote it, unread: it is read here,
        # and answered as the scalar form SELECT provisa.<name>(...).
        if isinstance(tree, exp.Command) and tree.name.upper() == "CALL":
            from sqlglot.dialects.dialect import Dialect

            from provisa.pgcatalog_core.pg_text import pg_tokens

            postgres = Dialect.get_or_raise("postgres")
            written = tree.expression.name
            called = postgres.parser().parse(pg_tokens(written), written)
            if len(called) != 1 or called[0] is None:
                return None
            tree = exp.select(called[0])
    except (SqlglotError, RecursionError):
        return None
    from provisa.executor.command_localize import called_name

    # REQ-1008: a system command is called qualified, provisa.<name>.
    cmd_nodes = [n for n in tree.find_all(exp.Anonymous) if called_name(n, callables) is not None]
    if len(cmd_nodes) != 1:
        return None  # zero commands, or several composed → not the standalone path
    if list(tree.find_all(exp.Join)):
        return None  # joined with another relation → composed → localization owns it
    for tbl in tree.find_all(exp.Table):
        inner = tbl.this
        if not (isinstance(inner, exp.Anonymous) and called_name(inner, callables) is not None):
            return None  # a non-command table source is present → composed
    # REQ-2226: a WHERE clause or a non-* projection means the caller is composing the result
    # inline — that is localization's path (REQ-1159), not the standalone executor path.
    if tree.args.get("where") is not None:
        return None
    exprs = tree.expressions
    # Accept the table-valued form (SELECT * FROM fn(args)) OR the scalar form (SELECT fn(args)).
    # The scalar form has the command call as the single expression (no FROM clause, no tables).
    node = cmd_nodes[0]
    scalar = exprs[0] if len(exprs) == 1 else None
    if isinstance(scalar, exp.Dot):
        scalar = scalar.expression  # written qualified: provisa.<name>(...)
    scalar_call = scalar is node
    if not (len(exprs) == 1 and isinstance(exprs[0], exp.Star)) and not scalar_call:
        return None
    if not scalar_call and not _is_what_it_reads(node, tree):
        return None  # part of a value the statement makes: a VALUES row, an expression
    # REQ-2168: written as its SQL command binding; answered as the command it names.
    called = called_name(node, callables)
    assert called is not None  # selected above
    if not scalar_call and _shaped_by_its_statement(tree, node, called, callables[called], state):
        return None
    return callables[called]["name"], list(node.expressions)


def _is_what_it_reads(node, tree) -> bool:
    """Whether the call ``node`` is all that the ``SELECT *`` ``tree`` reads: a relation in FROM, or
    the one item of the SELECT read there, in parentheses or not."""
    import sqlglot.expressions as exp

    held = node
    while held is not tree:
        parent = held.parent
        if isinstance(parent, exp.Select):
            if held.arg_key == "expressions" and len(parent.expressions) != 1:
                return False
        elif isinstance(parent, exp.Dot):
            if held.arg_key != "expression":
                return False
        elif not isinstance(parent, (exp.Alias, exp.Table, exp.From, exp.Subquery)):
            return False
        held = parent
    return True


def _shaped_by_its_statement(tree, node, called: str, command: dict, state) -> bool:
    """Whether the statement orders, cuts or groups the rows of ``node``, ``called``, of ``command``
    that localization composes (REQ-1159): its path, where the statement is answered as written
    and the role's row cap bounds its answer (REQ-005). A client's own LIMIT round the whole call
    (the SQL Explorer's sample) does not; nor is a call localization does not compose -- a
    webhook's, or a source write's (REQ-1924) -- shaped by its statement here: it is answered as
    the call's own rows, as before."""
    import sqlglot.expressions as exp

    from provisa.executor.source_operation import writes_called_in

    if command["name"] in (getattr(state, "tracked_webhooks", None) or {}):
        return False
    if writes_called_in(tree, {called: command}):
        return False
    held = node.find_ancestor(exp.Select)
    shaped = ("order", "offset", "distinct", "group", "having")
    for select in tree.find_all(exp.Select):
        kinds = (*shaped, "limit") if select is held else shaped
        if any(select.args.get(k) for k in kinds):
            return True
    return False


def _argument(node, params: list | None):
    """A call's argument as a value: a ``$N`` parameter is the value bound to it, read as its
    literal would be (REQ-913: bound on the tree, never substituted into the text)."""
    from provisa.executor.command_localize import bound_argument

    return _literal_value(bound_argument(node, params))


def typed_arguments(name: str, values: list, state, role_id: str) -> dict:
    """A SQL call's argument ``values`` as the executor takes them: the command admitted, their
    count checked against its signature and each read as its declared type, then passed on by
    position (a0, a1 …), the form the executor reads a SQL call's arguments in
    (function_dispatch), each argument left out taking its default there (REQ-2168)."""
    from provisa.api.data.action_exec import bind_command_args

    bound = list(bind_command_args(name, values, state, role_id).values())
    return {f"a{i}": bound[i] for i in range(len(values))}


def rows_to_query_result(
    rows: list[dict], served: list[tuple[str, str]] | None = None
) -> QueryResult:
    """Adapt the executor's row dicts to a pgwire QueryResult (column-ordered tuples).

    ``served``: the name and declared type of each column the command's contract serves the caller
    (REQ-1159), None for a command that declares none; kept on the result as its ``contract``. An
    answer of no rows still has its columns: they are the contract's, there being no row to read
    them from."""
    if not rows:
        columns = served or []
        return QueryResult(
            rows=[],
            column_names=[name for name, _ in columns],
            column_types=[declared for _, declared in columns] or None,
            contract=served,
        )
    cols = list(rows[0].keys())
    return QueryResult(
        rows=[tuple(r.get(c) for c in cols) for r in rows], column_names=cols, contract=served
    )


def _served_columns(command: dict, excluded: list[str]) -> list[tuple[str, str]]:
    """The columns a call of ``command``, which declares a contract, answers its caller, as
    governance serves them (action_governance.govern_action_rows): the contract's, less the
    ``excluded`` ones, each under the name consumers query it by."""
    from provisa.api.data.action_governance import contract_columns
    from provisa.core.models import queried_name

    declared = contract_columns(command)
    assert declared is not None  # governance applied it
    return [(queried_name(c), c["type"]) for c in declared if c["name"] not in excluded]


async def maybe_invoke_registered_function(
    statement: ClientStatement, role_id: str, state, params: list | None = None
):
    """If ``statement`` is a registered-function-call SELECT, run it via the shared executor; and a
    CREATE or DROP PROPERTY GRAPH, which changes the model and is sent nowhere (REQ-2515).

    Returns a QueryResult, or None to signal the caller should fall through to normal
    governance/routing. The command admission is the executor's (REQ-869).
    """
    from provisa.api import property_graphs

    graph = property_graphs.statement_of(statement)
    if graph is not None:
        return await property_graphs.run(graph, statement.text, role_id, state)
    hit = detect_sql_function_call(statement, state, role_id, params)
    if hit is None:
        return None
    from provisa.api.data.action_exec import invoke_command

    name, values = hit
    args = typed_arguments(name, values, state, role_id)
    rows, enforcement = await invoke_command(name, args, state, role_id)
    if enforcement is None:
        return rows_to_query_result(rows)  # no column contract: the rows are all there is to read
    command = state.tracked_functions.get(name) or state.tracked_webhooks[name]
    return rows_to_query_result(rows, _served_columns(command, enforcement.columns_excluded))
