# Copyright (c) 2026 Kenneth Stott
# Canary: 7e17458e-1ae0-48ba-a601-9f8811bd013e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Keeps a ``POST /data/sql`` read for the compiled HTTP adapter (REQ-2404;
docs/arch/compiled-operations.md, sections 7 and 8): the adapter's second front.

As a GraphQL read is (``provisa.api.http_graphql``), a statement is first answered by the Python
pipeline, observed (:func:`observe`), and kept once it has answered (:meth:`ObservedSql.keep`) when
nothing but its plan decides the next one. What is SQL's own is here: which of the statement's
values each request gives, and the document around its rows (``api/data/endpoint_dev.py``).

WHAT EACH REQUEST GIVES. A ``$N`` compared by itself with a registered column of a known type
(``statement_shape.operands``) is bound to each request's value; any other stays in the read's key,
as a LIMIT does. A session variable the statement reads (REQ-1682) stands in the governed statement
as a literal of the caller's own value, marked as one (``_pipeline.SESSION_VALUE``): each is taken
out here and bound to the value of whoever sends the request. A literal that cannot be shown to be
nothing but that value makes the read Python's, so no caller is ever answered by another's.

A read the response cache answered is kept as that answer, encoded: every value given is in the
cache's key, and so in the kept read's. One whose statement reads a session variable the caller
decides stays Python's: its answer is that caller's."""

# Requirements: REQ-2404, REQ-264, REQ-1682, REQ-1224, REQ-1937

from __future__ import annotations

import dataclasses
import json
import logging
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa._encoders import bind, http_graphql
from provisa.api import kept_reads
from provisa.api.http_graphql import (
    LENGTH,
    SQL_ANSWER_HEADERS,
    Begun,
    begun,
    held_at,
    hit_headers,
    refuse_from_now,
    serving_for,
)

if TYPE_CHECKING:
    from starlette.requests import Request


log = logging.getLogger(__name__)

_PATH = "/data/sql"
_COMPARES = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)


@dataclass
class ObservedSql(Begun):
    """A SQL request the Python pipeline answers, and what it was answered by."""

    #: Each statement's plan and result, as they ran.
    ran: list[tuple[Any, Any]] = field(default_factory=list)

    def answered(self, plan: Any, result: Any) -> None:
        self.ran.append((plan, result))

    def hit_keeper(self, org: http_graphql.Org) -> Callable[..., bool]:
        return org.keep_encoded

    async def keep(
        self,
        raw_request: Request,
        state: Any,
        role_id: str,
        sql: str,
        params: list[Any] | None,
        response: Any,
        written: Written | str | None,
    ) -> None:
        """Keep the read just answered with ``response``, when another request of it is decided
        the same way. ``written``: how its rows were written, or, of an answer of the response
        cache, the field its encoded form is kept as; None for an answer with neither."""
        from provisa.api.errors import SourceBeingRebuilt

        try:
            await self._keep(raw_request, state, role_id, sql, params, response, written)
        except (
            kept_reads.Pythons,
            SourceBeingRebuilt,
        ) as why:  # REQ-1914: its source has moved since
            log.debug("a SQL read is not kept: %s", why)

    async def _keep(
        self,
        raw_request: Request,
        state: Any,
        role_id: str,
        sql: str,
        params: list[Any] | None,
        response: Any,
        written: Written | str | None,
    ) -> None:
        from provisa.compiler.directives import (
            QueryDirectives,
            extract_directives_from_sql_comments,
        )
        from provisa.core.request_context import require_current_org
        from provisa.core.statement_warnings import raised
        from provisa.mv.load_window import has_windowed_views

        serving = serving_for(self)
        if len(self.ran) != 1 or written is None:
            raise kept_reads.Pythons("it was not answered with the rows of one statement")
        plan, result = self.ran[0]
        self.hit = result.cache_entry
        if response.status_code != 200 or not kept_reads.only_old_copies(raised()):
            raise kept_reads.Pythons("it was refused, or answered with a warning")
        said = extract_directives_from_sql_comments(sql)
        if self.hit is not None:
            if raised():
                raise kept_reads.Pythons("the response cache's answer says something of itself")
            # What asked for the answer the cache has given.
            said = dataclasses.replace(said, cache_opt_in=False, cache_ttl=None)
        if said != QueryDirectives():
            raise kept_reads.Pythons("it says how it is to be answered")
        kept_reads.check_deployment(state)
        org_id = require_current_org()
        role = state.roles[role_id]
        kept_reads.check_org(state, org_id, role, role_id)
        if has_windowed_views(state):
            raise kept_reads.Pythons("a view is read only within its window")  # REQ-2066
        if self.hit is None:
            _check_plan(plan, result, state)
        else:
            _check_hit(plan)
        if len(self.records) != 1:
            raise kept_reads.Pythons(f"{len(self.records)} audit records for one statement")
        length = str(len(response.body)).encode()
        given = [(k.lower(), v) for k, v in response.raw_headers]
        if self.hit is None:
            headers = [(k, length if v == LENGTH else v) for k, v in SQL_ANSWER_HEADERS]
        else:
            # How old the answer is, it said as it was found.
            headers = hit_headers(dict(given).get(b"x-provisa-cache-age", b""), length)
        if given != headers:
            raise kept_reads.Pythons(f"its answer's headers are {response.raw_headers}")
        principal = role_id if self.secured else None
        if serving.settled(org_id, self.asked, principal):
            return
        trace = kept_reads.template(org_id, [plan], cached=self.hit is not None, transport="sql")
        if isinstance(written, str):
            self.give(
                serving,
                raw_request,
                state,
                org_id,
                principal,
                (*held_at(serving, state, self.hit), written),
                limit_s=_role_limit_s(role),
                record=self.records[0],
                trace=trace,
            )
            return
        with refuse_from_now(serving, self, org_id, principal):
            names, statement, slots, constants = self._bound(
                plan, state, role, role_id, sql, params
            )
            read = _field(plan, result, state, statement, slots, written, self.records[0])
            self.give(
                serving,
                raw_request,
                state,
                org_id,
                principal,
                (names, [read]),
                limit_s=_role_limit_s(role),
                record=None,  # the statement's is the request's
                statement=(written.columns_text(), constants),
                source_id=plan.source_id,
                pool=plan.handles(state).get(plan.source_id).pool_name,
                valid_until=None,
                trace=trace,
            )

    def _bound(
        self,
        plan: Any,
        state: Any,
        role: dict[str, Any],
        role_id: str,
        sql: str,
        params: list[Any] | None,
    ) -> tuple[list[str], Any, list[tuple[Any, ...]], list[tuple[str, str]]]:
        """The names of the request's values a kept read binds, the statement with a parameter for
        each value of it, what each is bound to, and the role's own session values."""
        values = list(plan.exec_params or [])
        given = params or []
        if len(values) < len(given) or not all(map(_same, values, given)):
            raise kept_reads.Pythons("the pipeline changed the values the request gave")
        names = _operands(state, role_id, sql, given)
        slots: list[tuple[Any, ...]] = [
            ("variable", f"${at}", [], names[at]) if at in names else ("constant", value)
            for at, value in enumerate(values, 1)
        ]
        statement, read = _session_values(plan, len(values))
        constants = _constants(role, read, secured=self.secured)
        slots += [("session", name) for name, _value in read]
        return [f"${at}" for at in names], statement, slots, constants


@dataclass(frozen=True)
class Written:
    """How an answer's rows were written: each column's name, its type, and whether its values are
    written as integers."""

    names: list[str]
    types: list[str] | None
    integers: list[bool]
    #: Whether a column is an array of decimals, whose elements Python alone writes (REQ-2171).
    decimal_arrays: bool

    def columns_text(self) -> bytes:
        """What of the document follows the rows."""
        from provisa.api.json_response import dumps

        return b',"columns":' + dumps(self.names) + b',"column_types":' + dumps(self.types)


async def observe(raw_request: Request) -> ObservedSql | None:
    """The current SQL request, when the adapter may be given its next like
    (``http_graphql.begun``)."""
    return await begun(raw_request, _PATH, ObservedSql)


def _check_plan(plan: Any, result: Any, state: Any) -> None:
    """Whether the request was one read on a PostgreSQL source's own connection, whose rows the
    encoder reads from libpq."""
    from provisa.pgwire.served_plan import NOT_KEPT
    from provisa.transpiler.router import Route

    kept_reads.check_answer(plan, cached=False, probed=True)
    _check_shared(plan)
    if plan.route != Route.DIRECT or plan.source_id == "provisa-admin":
        raise kept_reads.Pythons(f"its route is {plan.route}, its source {plan.source_id}")
    # What a front checks of itself or the adapter judges on each request; pgwire's kept plans,
    # which nothing judges, hold none of them.
    judged = {"auto_deliver", "engine_landing", "replicas_read"}
    for name in NOT_KEPT:
        if name not in judged and getattr(plan, name):
            raise kept_reads.Pythons(f"its plan has {name}")
    if plan.audit_again is None or plan.list_limit is not None:
        raise kept_reads.Pythons("a list of its rows may be cut")
    if kept_reads.run_by_python(plan.handles(state).get(plan.source_id)):
        raise kept_reads.Pythons("its source's Python driver runs its statement")
    kept_reads.check_route(plan, result.libpq_columns, state)


def _check_shared(plan: Any) -> None:
    """Whether the plan is one the role's callers share: a statement that names a registered
    command holds the rows it gave its caller (REQ-1159, REQ-1679)."""
    if not plan.shared:
        raise kept_reads.Pythons("its answer is its caller's own: it runs a registered command")


def _check_hit(plan: Any) -> None:
    """Whether the response cache's answer is every caller's of the role."""
    from provisa.transpiler.router import Route

    kept_reads.check_answer(plan, cached=True, hit_planned=True)
    _check_shared(plan)
    if plan.route != Route.CACHE:
        raise kept_reads.Pythons(f"its answer was the cache's, its route {plan.route}")
    if own := plan.session_read - _decided_by_role():
        raise kept_reads.Pythons(f"its answer is its caller's own: it reads {sorted(own)}")


def _same(value: object, given: object) -> bool:
    return type(value) is type(given) and value == given


def _role_limit_s(role: dict[str, Any]) -> float | None:
    """The role's own time limit where it is tighter than the transport's (REQ-1174)."""
    from provisa.compiler.limits import role_max_query_time_ms
    from provisa.core.limits import request_timeout_for

    own = role_max_query_time_ms(role)
    if own is None or own / 1000.0 >= request_timeout_for("sql_http"):
        return None
    return own / 1000.0


# -- the values each request gives ----------------------------------------------------------------


def _operands(state: Any, role_id: str, sql: str, given: list[Any]) -> dict[int, str]:
    """The number of each placeholder whose value decides nothing, with the type the binder holds
    it as (``statement_shape.operands``)."""
    from provisa.pgwire import statement_shape
    from provisa.pgwire.client_statement import ClientStatement
    from provisa.pgwire.governed_plan import ModelView

    if not given:
        return {}
    tree = ClientStatement(sql).required()
    registered = statement_shape.Registered.of(ModelView(state, role_id, sql))
    bound = {}
    for at, operand in statement_shape.operands(tree, registered).items():
        value = given[at - 1]
        if not http_graphql.bindable(json.dumps(value)):
            continue
        if isinstance(value, str) and operand.kind in ("text", "date", "timestamp"):
            bound[at] = "String"
        elif type(value) is int and operand.kind in ("integer", "decimal", "double"):
            bound[at] = "Int"
    return bound


def _decided_by_role() -> frozenset[str]:
    """The session variables whose values the org, the role and the node decide, and the caller
    does not (``request_context.session_vars_for``): a literal of one is every caller's."""
    from provisa.core import process_region
    from provisa.core.regions import DEFAULT_REGION
    from provisa.core.request_context import ACTING_ROLES_VAR, ORG_VAR, REGION_VAR

    decided = {ACTING_ROLES_VAR, ORG_VAR, "role"}
    if process_region.region() != DEFAULT_REGION:
        decided.add(REGION_VAR)
    return frozenset(decided)


def _session_values(plan: Any, before: int) -> tuple[Any, list[tuple[str, str | None]]]:
    """``plan``'s statement with parameters, numbered after its ``before`` values, in the places of
    the literals of the caller's session, and for each the variable it is of and the value it was.

    One parameter stands in every place that reads the same variable the same way
    (:func:`_place`): PostgreSQL groups by an expression, and orders a DISTINCT, only where the
    select list holds the same one.

    ``Pythons`` unless every place such a value reached is known: each stands compared with a
    column, there are as many as the governed statement holds, and no other text of the statement
    is one of them unmarked."""
    from provisa.core.request_context import OWNED_PRODUCTS_VAR

    read = plan.session_read - _decided_by_role()
    if not read:
        return plan.direct, []
    if OWNED_PRODUCTS_VAR in read:
        raise kept_reads.Pythons("it reads a list of the caller's own")
    tree = plan.direct.tree.copy()
    marked = _marked(tree, read)
    governed = _marked(plan.governed_tree, read)
    if Counter(n for n, _ in marked) != Counter(n for n, _ in governed) or {
        name for name, _ in marked
    } != set(read):
        raise kept_reads.Pythons("where it reads the session's values is not known")
    held = {node.name for _, node in marked if isinstance(node, exp.Literal)}
    if _unmarked(tree, held) != _unmarked(plan.governed_tree, held):
        raise kept_reads.Pythons("a session's value may stand in it unnamed")
    for name, node in marked:
        if not _compared(node):
            raise kept_reads.Pythons(f"it reads {name} otherwise than to compare a column with it")
    # Each place as it is said before any is replaced: a comparison may hold two of them.
    places = [(name, _place(node), node) for name, node in marked]
    numbers: dict[tuple[str, tuple[exp.Expr, int | None]], int] = {}
    values: list[tuple[str, str | None]] = []
    for name, place, node in places:
        at = numbers.get((name, place))
        if at is None:
            at = numbers[name, place] = before + len(numbers) + 1
            values.append((name, node.name if isinstance(node, exp.Literal) else None))
        node.replace(exp.Parameter(this=exp.Literal.number(at)))
    return dataclasses.replace(plan.direct, tree=tree), values


def _place(node: exp.Expr) -> tuple[exp.Expr, int | None]:
    """What gives a session's value its type where ``node`` stands: the cast right around it, else
    the comparison it is part of, whose column's type PostgreSQL takes for it, in the SELECT that
    says which column that is. A parameter has one type in a whole statement, so only places that
    are equal in this share one."""
    above = node.parent
    while isinstance(above, exp.Paren):
        above = above.parent
    if isinstance(above, exp.Cast):
        return above.copy(), None
    assert above is not None  # _compared(): a comparison encloses it
    return above.copy(), id(above.find_ancestor(exp.Select))


def _marked(tree: exp.Expr, names: Collection[str]) -> list[tuple[str, exp.Expr]]:
    from provisa.pgwire._pipeline import SESSION_VALUE

    return [
        (name, node)
        for node in tree.find_all(exp.Literal, exp.Null)
        if (name := node.meta_get(SESSION_VALUE)) in names
    ]


def _unmarked(tree: exp.Expr, texts: Collection[str]) -> Counter[str]:
    """How often each of ``texts`` stands in ``tree`` as a string that is not marked as a
    session's value."""
    from provisa.pgwire._pipeline import SESSION_VALUE

    return Counter(
        node.name
        for node in tree.find_all(exp.Literal)
        if node.is_string and node.name in texts and node.meta_get(SESSION_VALUE) is None
    )


def _compared(node: exp.Expr) -> bool:
    """Whether ``node``, a cast of it or not, is compared with a column or a cast of one."""
    while isinstance(node.parent, exp.Cast | exp.Paren) and node.arg_key == "this":
        node = node.parent
    above = node.parent
    if isinstance(above, _COMPARES):
        other = above.expression if node.arg_key == "this" else above.this
    elif isinstance(above, exp.In) and node.arg_key == "expressions":
        other = above.this
    else:
        return False
    while isinstance(other, exp.Cast | exp.Paren):
        other = other.this
    return isinstance(other, exp.Column)


def _constants(
    role: Mapping[str, Any], read: list[tuple[str, str | None]], *, secured: bool
) -> list[tuple[str, str]]:
    """The role's own value of each variable in ``read``, for a caller whose session holds none.

    ``Pythons`` unless the adapter finds this caller's value of each as Python did: in its
    principal's session, else among these (``request_context.session_vars_for``)."""
    from provisa.core.request_context import current_session_vars

    session = current_session_vars.get()
    own = {str(name): str(value) for name, value in (role.get("session_vars") or {}).items()}
    constants = {}
    for name, value in read:
        if name in session and not secured:
            raise kept_reads.Pythons(f"the request itself says {name}")
        if "${" in own.get(name, ""):
            # REQ-2086: a reference, resolved at each use.
            raise kept_reads.Pythons(f"the role's {name} is resolved on every request")
        if session.get(name, own.get(name)) != value:
            raise kept_reads.Pythons(f"its {name} was not the caller's own")
        if name in own:
            constants[name] = own[name]
    return list(constants.items())


# -- the statement, kept --------------------------------------------------------------------------


def _field(
    plan: Any,
    result: Any,
    state: Any,
    statement: Any,
    slots: list[tuple[Any, ...]],
    written: Written,
    record: Any,
) -> http_graphql.Field:
    """The statement as the adapter runs it, and its rows as it writes them."""
    from provisa.core.settings_catalog_responses import exact_decimals

    names = written.names
    if not names or len(set(names)) != len(names):
        raise kept_reads.Pythons("two of its columns have one name")
    if written.decimal_arrays:
        raise kept_reads.Pythons("one of its columns is an array of decimals")
    try:
        template = bind.Template(statement.numbered(len(slots)).compiled, slots)
    except TypeError as why:
        # REQ-2404 (docs/arch/compiled-operations.md, "Rules"): a value of a type the binder does
        # not hold is Python's to bind.
        raise kept_reads.Pythons(f"the binder holds no such value: {why}") from why
    # The rows at which Python looks for another one: past the row limit (REQ-1949), or past the
    # threshold over which the result is delivered elsewhere (REQ-1224).
    cuts = [] if plan.row_limit is None else [plan.row_limit.limit]
    if plan.auto_deliver is not None:
        cuts.append(plan.auto_deliver.config.threshold + 1)
    return http_graphql.Field.of_statement(
        b'"sql":',
        template,
        plan.handles(state).get(plan.source_id).lender,
        list(zip(names, written.integers, strict=True)),
        result.libpq_columns,
        exact=exact_decimals(),  # REQ-2171
        cut_at=min(cuts, default=None),
        replicas=kept_reads.judged_replicas(plan),
        record=kept_reads.owed(record),
    )
