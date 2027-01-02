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
docs/arch/compiled-operations.md, sections 7 and 8): the adapter's second front. What it shares
with Cypher's, whose request is one statement too, is :class:`ObservedStatement`.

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

import asyncio
import dataclasses
import json
import logging
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

import sqlglot.expressions as exp

from provisa._encoders import bind, http_graphql
from provisa.api import kept_reads
from provisa.api.http_graphql import (
    LENGTH,
    Begun,
    answer_headers,
    begun,
    engine_statement_field,
    held_at,
    hit_headers,
    refuse_from_now,
    serving_for,
)

if TYPE_CHECKING:
    from starlette.requests import Request

    from provisa.compiler.directives import QueryDirectives


log = logging.getLogger(__name__)

_PATH = "/data/sql"
#: What of the document stands before its rows.
_OPENS = b'{"data":{"sql":'
#: What stands before each part of an answer the response cache keeps, and after the last.
_AROUND = [_OPENS, b'},"columns":', b',"column_types":', b"}"]
_COMPARES = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)


@dataclass
class ObservedStatement(Begun):
    """A request of one statement the Python pipeline answers, and what it was answered by: SQL's
    and Cypher's (``provisa.api.http_cypher``)."""

    #: The transport the request's metrics name; its time limit is ``<transport>_http``'s.
    transport: ClassVar[str]

    #: Whether a read an engine runs is kept too, as GraphQL's is (REQ-2404).
    engines: ClassVar[bool] = False

    #: Each statement's plan and result, as they ran.
    ran: list[tuple[Any, Any]] = field(default_factory=list)
    #: The media type of its answer, as its Content-Type names it.
    media: bytes = b"application/json"

    def answered(self, plan: Any, result: Any) -> None:
        self.ran.append((plan, result))

    def counted_as(self, plan: Any) -> str:
        """The transport the metrics of a request of the read name (``request_facts``)."""
        return self.transport

    def timed_as(self) -> str:
        """The transport whose time limit is the request's."""
        return f"{self.transport}_http"

    def hit_keeper(self, org: http_graphql.Org) -> Callable[..., bool]:
        return org.keep_encoded

    async def keep_answered(
        self,
        raw_request: Request,
        state: Any,
        role_id: str,
        said: QueryDirectives,
        response: Any,
        *,
        encoded_as: tuple[str, list[bytes]] | None,
        read: Callable[[dict[str, Any]], Awaitable[Read]],
        **more: Any,
    ) -> None:
        """Keep the read just answered with ``response``, when another request of it is decided
        the same way; ``Pythons`` when it is not. ``said``: what its text says of how it is
        answered. ``encoded_as``: of an answer of the response cache, the field its encoded form is
        kept as and what of the document stands around its parts; ``read``: any other's, as the
        adapter runs it, for its role."""
        from provisa.compiler.directives import QueryDirectives
        from provisa.core.request_context import require_current_org
        from provisa.core.statement_warnings import raised
        from provisa.mv.load_window import has_windowed_views
        from provisa.pgwire.served_plan import tables_read
        from provisa.transpiler.router import Route

        serving = serving_for(self)
        plan, result = self.ran[0]
        self.hit = result.cache_entry
        if response.status_code != 200 or not kept_reads.only_old_copies(raised()):
            raise kept_reads.Pythons("it was refused, or answered with a warning")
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
        kept_reads.check_org(state, org_id, role, role_id, began=self.began)
        if has_windowed_views(state):
            raise kept_reads.Pythons("a view is read only within its window")  # REQ-2066
        if self.hit is None:
            _check_plan(plan, result, state, engines=self.engines)
        else:
            _check_hit(plan)
        if len(self.records) != 1:
            raise kept_reads.Pythons(f"{len(self.records)} audit records for one statement")
        length = str(len(response.body)).encode()
        given = [(k.lower(), v) for k, v in response.raw_headers]
        if self.hit is None:
            headers = [(k, length if v == LENGTH else v) for k, v in answer_headers(self.media)]
        else:
            # How old the answer is, it said as it was found.
            age = dict(given).get(b"x-provisa-cache-age", b"")
            headers = hit_headers(age, length, self.media)
        if given != headers:
            raise kept_reads.Pythons(f"its answer's headers are {response.raw_headers}")
        principal = role_id if self.secured else None
        if serving.settled(org_id, self.asked, principal):
            return
        cached = self.hit is not None
        more["trace"] = kept_reads.template(
            org_id, [plan], cached=cached, transport=self.counted_as(plan)
        )
        more["limit_s"] = _role_limit_s(role, self.timed_as())
        # REQ-2404: a change of the rows held hot of one of them for every read ends it.
        more["tables"] = tables_read(plan)
        if cached:
            assert encoded_as is not None  # each front encodes the answer a hit gave
            name, around = encoded_as
            self.give(
                serving,
                raw_request,
                state,
                org_id,
                principal,
                (*held_at(serving, state, self.hit), name),
                record=self.records[0],
                around=around,
                **more,
            )
            return
        with refuse_from_now(serving, self, org_id, principal):
            kept = await read(role)
            if plan.route == Route.ENGINE:
                # REQ-2404: read by the engine's own driver, or on a connection its read pool lends.
                engine = state.federation_engine
                line = engine.kept_line()
                source_id, lends = "", engine.lent_pool() if line is None else line
            else:
                source_id = plan.source_id
                lends = plan.handles(state).get(source_id)
            self.give(
                serving,
                raw_request,
                state,
                org_id,
                principal,
                (kept.bound, [kept.field]),
                record=None,  # the statement's is the request's
                statement=(kept.tail, kept.constants, kept.says_warnings, kept.close),
                source_id=source_id,
                pool=lends.pool_name,
                valid_until=None,
                **more,
            )

    def slots(
        self,
        plan: Any,
        role: dict[str, Any],
        given: list[Any],
        names: Mapping[int, tuple[str, str]],
        lowered: Any = None,
    ) -> tuple[Any, list[tuple[Any, ...]], list[tuple[str, str]]]:
        """The statement with a parameter for each value of it, what each is bound to, and the
        role's own session values. ``given``: the values the request gives it, in the order it
        binds them; ``names``: of each it binds anew, by its number, the variable and its type;
        ``lowered``: the statement as an engine runs it, where that is not the source's own."""
        return statement_slots(plan, role, given, names, secured=self.secured, lowered=lowered)


def statement_slots(
    plan: Any,
    role: dict[str, Any],
    given: list[Any],
    names: Mapping[int, tuple[str, str]],
    *,
    secured: bool,
    lowered: Any = None,
) -> tuple[Any, list[tuple[Any, ...]], list[tuple[str, str]]]:
    """:meth:`ObservedStatement.slots`, for a caller that signed in or not (``secured``)."""
    values = list(plan.exec_params or [])
    if len(values) < len(given) or not all(map(_same, values, given)):
        raise kept_reads.Pythons("the pipeline changed the values the request gave")
    slots: list[tuple[Any, ...]] = [
        ("variable", names[at][0], [], names[at][1]) if at in names else ("constant", value)
        for at, value in enumerate(values, 1)
    ]
    statement, read = _session_values(
        plan, plan.direct if lowered is None else lowered, len(values)
    )
    constants = _constants(role, read, secured=secured)
    slots += [("session", name) for name, _value in read]
    return statement, slots, constants


@dataclass(frozen=True)
class Read:
    """A read as the adapter runs it: the variables it binds, its statement and the encoder of its
    rows, and what of its document follows them."""

    bound: list[str]
    field: http_graphql.Field
    tail: bytes
    #: The role's own value of each session variable it reads.
    constants: list[tuple[str, str]]
    says_warnings: bool
    #: The document's end: its last brace, or nothing where the field's encoder writes it all.
    close: bytes = b"}"


@dataclass
class ObservedSql(ObservedStatement):
    """A SQL request the Python pipeline answers, and what it was answered by."""

    transport: ClassVar[str] = "sql"
    engines: ClassVar[bool] = True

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
        from provisa.compiler.directives import extract_directives_from_sql_comments
        from provisa.transpiler.router import Route

        async def read(role: dict[str, Any]) -> Read:
            assert isinstance(written, Written)  # any but a hit's
            plan, result = self.ran[0]
            if plan.audit_again is None:
                raise kept_reads.Pythons("its plan answers no other request")
            if plan.list_limit is not None:
                raise kept_reads.Pythons("a list of its rows may be cut")
            given = params or []
            operands = _operands(state, role_id, sql, given)
            names = {at: (f"${at}", kind) for at, kind in operands.items()}
            if plan.route == Route.ENGINE:
                ran = _on_engine(plan, state)
                statement, slots, constants = self.slots(plan, role, given, names, ran)
                kept = await _engine_field(
                    plan, ran, state, statement, slots, written, self.records[0]
                )
            else:
                statement, slots, constants = self.slots(plan, role, given, names)
                columns = result.libpq_columns
                kept = _field(plan, columns, state, statement, slots, written, self.records[0])
            return Read(
                [name for name, _kind in names.values()],
                kept,
                written.columns_text(),
                constants,
                says_warnings=True,
            )

        try:
            if len(self.ran) != 1 or written is None:
                raise kept_reads.Pythons("it was not answered with the rows of one statement")
            await self.keep_answered(
                raw_request,
                state,
                role_id,
                extract_directives_from_sql_comments(sql),
                response,
                encoded_as=(written, _AROUND) if isinstance(written, str) else None,
                read=read,
            )
        except (
            kept_reads.Pythons,
            SourceBeingRebuilt,
        ) as why:  # REQ-1914: its source has moved since
            log.debug("a SQL read is not kept: %s", why)


@dataclass(frozen=True)
class Written:
    """How an answer's rows were written: each column's name, its type, whether its values are
    written as integers, and whether as the JSON their text holds."""

    names: list[str]
    types: list[str] | None
    integers: list[bool]
    jsons: list[bool]  # REQ-1965
    #: Whether a column is an array of decimals, whose elements Python alone writes (REQ-2171).
    decimal_arrays: bool

    def columns_text(self) -> bytes:
        """What of the document follows the rows."""
        from provisa.api.json_response import dumps

        return b'},"columns":' + dumps(self.names) + b',"column_types":' + dumps(self.types)


async def observe(raw_request: Request) -> ObservedSql | None:
    """The current SQL request, when the adapter may be given its next like
    (``http_graphql.begun``)."""
    return await begun(raw_request, _PATH, ObservedSql)


def _check_plan(plan: Any, result: Any, state: Any, *, engines: bool = False) -> None:
    """Whether the request was one read on a PostgreSQL source's own connection, whose rows the
    encoder reads from libpq, or, with ``engines``, one the engine ran."""
    from provisa.pgwire.served_plan import tables_read
    from provisa.transpiler.router import Route

    _check_shared(plan)  # first: a caller's own answer is refused as that, whatever ran it
    on_engine = engines and plan.route == Route.ENGINE
    if (
        (plan.route != Route.DIRECT and not on_engine)
        or plan.source_id == "provisa-admin"
        or "provisa-admin" in (plan.sources or ())
    ):
        raise kept_reads.Pythons(f"its route is {plan.route}, its source {plan.source_id}")
    hot = state.hot_manager if on_engine else None
    if hot is not None and hot.held_or_loading(tables_read(plan)):
        # REQ-236: SQL the engine runs is answered from the rows held hot of a small table. The
        # read that has them loaded is not given them, and kept it never would be.
        raise kept_reads.Pythons("a table it reads is held in memory for the engine's reads")
    if not on_engine and kept_reads.run_by_python(plan.handles(state).get(plan.source_id)):
        raise kept_reads.Pythons("its source's Python driver runs its statement")
    # A buffered read of the PostgreSQL engine says nothing of libpq: _engine_field asks.
    engine = state.federation_engine if on_engine else None
    asks = engine is not None and engine.keeps_reads and engine.kept_line() is None
    check_kept_plan(plan, result.libpq_columns, state, asks=asks)


def check_kept_plan(plan: Any, libpq_columns: Any, state: Any, *, asks: bool = False) -> None:
    """Whether nothing but ``plan`` answers its statement, and any caller of its role: Bolt's kept
    reads too, whose plan may be an engine's. ``asks``: as :func:`kept_reads.check_route` has it."""
    from provisa.pgwire.served_plan import NOT_KEPT

    kept_reads.check_answer(plan, cached=False, probed=True, sessions=True)
    _check_shared(plan)
    # What a front checks of itself or the adapter judges on each request; pgwire's kept plans,
    # which nothing judges, hold none of them.
    judged = {"auto_deliver", "engine_landing", "replicas_read", "reads_session"}
    for name in NOT_KEPT:
        if name not in judged and getattr(plan, name):
            raise kept_reads.Pythons(f"its plan has {name}")
    kept_reads.check_route(plan, libpq_columns, state, asks=asks)


def _check_shared(plan: Any) -> None:
    """Whether the plan is one the role's callers share: a statement that names a registered
    command holds the rows it gave its caller (REQ-1159, REQ-1679)."""
    if not plan.shared:
        raise kept_reads.Pythons("its answer is its caller's own: it runs a registered command")


def _check_hit(plan: Any) -> None:
    """Whether the response cache's answer is every caller's of the role."""
    from provisa.transpiler.router import Route

    kept_reads.check_answer(plan, cached=True, hit_planned=True, sessions=True)
    _check_shared(plan)
    if plan.list_limit is not None:
        raise kept_reads.Pythons("a list of its rows may be cut")
    if plan.route != Route.CACHE:
        raise kept_reads.Pythons(f"its answer was the cache's, its route {plan.route}")
    if own := plan.session_read - _decided_by_role():
        raise kept_reads.Pythons(f"its answer is its caller's own: it reads {sorted(own)}")


def counted_as_asked(plan: Any) -> str:
    """The transport ``request_facts`` counts ``plan``'s statement under: its request's, else the
    surface its audit record names."""
    from provisa.otel_compat import request_transport

    transport = request_transport()
    if transport is not None:
        return transport
    if plan.audit is None:
        raise kept_reads.Pythons("its statement is counted under no transport")
    return plan.audit.surface


def _same(value: object, given: object) -> bool:
    return type(value) is type(given) and value == given


def _role_limit_s(role: dict[str, Any], transport: str) -> float | None:
    """The role's own time limit where it is tighter than the transport's (REQ-1174)."""
    from provisa.compiler.limits import role_max_query_time_ms
    from provisa.core.limits import request_timeout_for

    own = role_max_query_time_ms(role)
    if own is None or own / 1000.0 >= request_timeout_for(transport):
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
    return bound_as(statement_shape.operands(tree, registered), given)


def bound_as(operands: Mapping[int, Any], given: list[Any]) -> dict[int, str]:
    """Of the numbered values of ``operands`` (``statement_shape.operands``), each a kept read
    binds, with the type the binder holds it as; ``given``: the request's own."""
    bound = {}
    for at, operand in operands.items():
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


def _session_values(
    plan: Any, lowered: Any, before: int
) -> tuple[Any, list[tuple[str, str | None]]]:
    """``lowered``, ``plan``'s statement as it is run (``transpile.Lowered``), with parameters,
    numbered after its ``before`` values, in the places of the literals of the caller's session,
    and for each the variable it is of and the value it was.

    One parameter stands in every place that reads the same variable the same way
    (:func:`_place`): PostgreSQL groups by an expression, and orders a DISTINCT, only where the
    select list holds the same one.

    ``Pythons`` unless every place such a value reached is known: each stands compared with a
    column, there are as many as the governed statement holds, and no other text of the statement
    is one of them unmarked."""
    from provisa.core.request_context import OWNED_PRODUCTS_VAR

    read = plan.session_read - _decided_by_role()
    if not read:
        return lowered, []
    if OWNED_PRODUCTS_VAR in read:
        raise kept_reads.Pythons("it reads a list of the caller's own")
    tree = lowered.tree.copy()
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
    return dataclasses.replace(lowered, tree=tree), values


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


def _on_engine(plan: Any, state: Any) -> Any:
    """``plan``'s statement as a kept read has the engine run it (``transpile.Lowered``): where a
    result over the threshold is delivered elsewhere (REQ-1224), it reads one row past it and no
    more, as a read probed on its own source does, and Python answers the request."""
    from provisa.compiler.stage2 import apply_row_cap
    from provisa.transpiler.transpile import Lowered

    tree = plan.physical_tree
    if plan.auto_deliver is not None:
        if not isinstance(tree, exp.Select | exp.Union):
            raise kept_reads.Pythons("the rows it reads cannot be bounded")
        tree = apply_row_cap(tree.copy(), plan.auto_deliver.config.threshold + 1)
    return Lowered(tree, state.federation_engine.dialect)


async def _engine_field(
    plan: Any,
    ran: Any,
    state: Any,
    statement: Any,
    slots: list[tuple[Any, ...]],
    written: Written,
    record: Any,
) -> http_graphql.Field:
    """The statement as the adapter has the engine run it: on a connection its read pool lends,
    or by its own driver. ``ran``: :func:`_on_engine`'s, before :meth:`ObservedStatement.slots`."""
    if state.federation_engine.kept_line() is None:
        _check_constants(statement.tree, slots)
        columns = await asyncio.to_thread(kept_reads.lent_columns, plan, ran.tree, state)
        return _field(plan, columns, state, statement, slots, written, record)
    if any(slot[0] == "session" for slot in slots):
        # As GraphQL's read of it is: how the engine's driver compares a parameter with a column
        # is not how it compares the literal Python writes.
        raise kept_reads.Pythons("it reads its session's values, and the engine's driver runs it")
    names = _names(written)
    return engine_statement_field(
        plan,
        ran.tree,
        state,
        _OPENS,
        template_of(statement, slots),
        list(zip(names, written.integers, written.jsons, strict=True)),
        cut_at=cut_at(plan),
        record=kept_reads.owed(record),
    )


def _check_constants(tree: exp.Expr, slots: list[tuple[Any, ...]]) -> None:
    """``Pythons`` unless each value the read keeps means in a lent read what it means in Python's.
    Python's buffered read of the PostgreSQL engine writes a value into the statement's text, where
    ``1.5`` is a numeric and ``7`` an integer; a lent one binds it, as a double and a smallint, so
    what is computed of it may be of another type. Text, a null and a boolean are of one type either
    way, and a row count is a bigint wherever it comes from. (A value each request gives is only
    compared with a column: :func:`_operands`.)"""
    counted = {
        node.name
        for node in tree.find_all(exp.Parameter)
        if not isinstance(node.parent, exp.Limit | exp.Offset)
    }
    for at, slot in enumerate(slots, 1):
        if slot[0] != "constant" or slot[1] is None or isinstance(slot[1], str | bool):
            continue
        if type(slot[1]) is not int or str(at) in counted:
            raise kept_reads.Pythons(f"it computes with a value of its own, ${at}")


def _names(written: Written) -> list[str]:
    """The names of its columns, when each is written of its own, by the encoder."""
    names = written.names
    if not names or len(set(names)) != len(names):
        raise kept_reads.Pythons("two of its columns have one name")
    if written.decimal_arrays:
        raise kept_reads.Pythons("one of its columns is an array of decimals")
    return names


def _field(
    plan: Any,
    columns: list[tuple[int, Any]],
    state: Any,
    statement: Any,
    slots: list[tuple[Any, ...]],
    written: Written,
    record: Any,
) -> http_graphql.Field:
    """The statement as the adapter runs it, and its rows as it writes them. ``columns``: how the
    encoder reads them from libpq."""
    from provisa.core.settings_catalog_responses import exact_decimals

    names = _names(written)
    if any(not isinstance(kind, int) for _oid, kind in columns):
        # Written as a compiled read is (transpiler.nested_reads.row_shapes): Python's rows hold
        # its JSON, and the statement's encoder reads columns of a type alone.
        raise kept_reads.Pythons("one of its columns is a nested list's rows")
    return http_graphql.Field.of_statement(
        _OPENS,
        template_of(statement, slots),
        kept_reads.rows_run_of(plan, state),
        list(zip(names, written.integers, written.jsons, strict=True)),
        columns,
        exact=exact_decimals(),  # REQ-2171
        cut_at=cut_at(plan),
        replicas=kept_reads.judged_replicas(plan),
        record=kept_reads.owed(record),
    )


def template_of(statement: Any, slots: list[tuple[Any, ...]]) -> bind.Template:
    """``statement`` as the binder writes it for each request, its values as ``slots`` say."""
    try:
        return bind.Template(statement.numbered(len(slots)).compiled, slots)
    except TypeError as why:
        # REQ-2404 (docs/arch/compiled-operations.md, "Rules"): a value of a type the binder does
        # not hold is Python's to bind.
        raise kept_reads.Pythons(f"the binder holds no such value: {why}") from why


def cut_at(plan: Any) -> int | None:
    """The rows at which Python looks for another one: past the row limit (REQ-1949), or past the
    threshold over which the result is delivered elsewhere (REQ-1224)."""
    cuts = [] if plan.row_limit is None else [plan.row_limit.limit]
    if plan.auto_deliver is not None:
        cuts.append(plan.auto_deliver.config.threshold + 1)
    return min(cuts, default=None)
