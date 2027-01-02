# Copyright (c) 2026 Kenneth Stott
# Canary: 5f0c3a94-7be1-4d62-a8d7-19c4e62fb035
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Keeps a Bolt read for the compiled adapter (REQ-2404; docs/arch/bolt-adapter-design.md).

A RUN is first answered by the Python pipeline and, when nothing but its plan decides the next one
like it, kept (:meth:`Ran.keep`): the next is answered from the kept read, its rows written by Rust
as they are pulled. What a kept Cypher read is, and which are never kept, is as over HTTP
(``provisa.api.http_cypher``); what is Bolt's own is here.

WHAT A SESSION MAY READ. A session is answered from the reads of its role only once Python has
resolved the database it names, for this sign-in (:func:`grant`). The session lets what was resolved go when
the model or its caller's access changes, and Python resolves it again.

WHAT EACH RUN GIVES. A parameter is bound to each RUN's value when every place its translation binds
it in is an operand; any other stays in the read's key, and so does a value written in the text.

THE ROW LIMIT. The kept statement asks for one row more than the limit that bounds it: that it came
says the answer was cut (REQ-1949), and it is given to nobody.

WHILE ITS CLIENT TAKES THE ROWS. An answer whose first rows are not all of it keeps its connection
until its client has pulled them, so only a large one does, and at most half of its pool's
connections are kept so (:attr:`Facts.half_read`). Any other is read whole before its client is told
that it began, and held as an answer of Python's is."""

# Requirements: REQ-2404, REQ-2194, REQ-1949, REQ-2176, REQ-394

from __future__ import annotations

import dataclasses
import logging
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa._encoders import http_graphql as compiled
from provisa.api import http_graphql, kept_reads
from provisa.bolt.messages import notification
from provisa.bolt.packstream import pack
from provisa.compiler.row_limit import cut_warning
from provisa.core import model_epochs
from provisa.core.catalog_types import is_json_type
from provisa.core.ir_types import is_ir_type
from provisa.core.native_types import parse_native_type

if TYPE_CHECKING:
    import threading

    from provisa.api.rest.cypher_plan import CypherTranslation
    from provisa.audit.writer import AuditRecord
    from provisa.bolt.answer import Read
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.compiler.row_limit import RowLimit
    from provisa.core.statement_warnings import ServerWarning

log = logging.getLogger(__name__)

#: The row limit up to which an answer is read whole (:attr:`Facts.small`).
_WHOLE_ROWS = 1024

#: What an answer says of its row limit (compiler/row_limit.py), known once it was read to its end.
CUT_CODES = frozenset({"statement.rows_cut", "statement.rows_cut_unchecked"})


@dataclass(frozen=True)
class Caller:
    """Whose RUN it is, as Python resolved it."""

    org_id: str
    role_id: str
    #: Whom its audit records name.
    user_id: str
    #: Whose graph session it runs in (REQ-2176).
    graph_user: str
    #: The database the RUN, or else its BEGIN, names.
    database: str | None
    #: Whether that database shows the domains of the operation too.
    ops: bool
    #: Whether it signed in.
    secured: bool


@dataclass(frozen=True)
class Facts:
    """What the session says of each answer of a kept read."""

    fields: list[str]
    row_limit: RowLimit | None
    route: str
    engine: str
    sources: list[str] | None
    source_id: str | None
    #: The answers that keep a connection of its pool (``PostgreSQLDriver.half_read``).
    half_read: threading.BoundedSemaphore

    @property
    def small(self) -> bool:
        """Whether an answer is read whole, whoever else holds a connection."""
        return self.row_limit is not None and self.row_limit.limit <= _WHOLE_ROWS

    def annotations(self, org_id: str | None, rows: int | None) -> dict[str, Any]:
        """The facts of a RUN answered from the read on its span (``otel_compat.annotate_request``),
        as ``request_facts.observe_plan`` gives those of a plan."""
        return {
            "provisa__route": self.route,
            "provisa__engine": self.engine,
            "provisa__statements": 1,
            "provisa__sources": self.sources,
            "db__source_id": self.source_id,
            "provisa__status": 200,
            "org_id": org_id,
            "db__row_count": rows,
        }

    def words(self) -> tuple[bytes, bytes | None, bool]:
        """What a session says of each answer where its socket is lent (``bolt_keep``)."""
        cut = None
        if self.row_limit is not None:
            warned = cut_warning(self.row_limit)
            cut = pack([notification(warned.code, warned.message)])
        return pack(self.fields), cut, self.small


def adapter() -> compiled.Adapter | None:
    """The adapter, while it answers reads."""
    serving = http_graphql.serving_now()
    return None if serving is None else serving.adapter


@dataclass
class Ran:
    """A RUN the Python pipeline answers. ``message``: it as it was packed, when the adapter may be
    given its next like (:func:`observe`)."""

    message: bytes | None = None
    #: The numbers it is decided under (``http_graphql.under_now``), before anything was.
    under: tuple[int, int, int] = (0, 0, 0)
    #: When it began (``time.monotonic``), before anything was decided.
    began: float = field(default_factory=time.monotonic)
    #: The audit records written while it ran, but for the one its result owes.
    records: list[AuditRecord] = field(default_factory=list)
    #: The plan whose rows its client pulls (``_Plan.rows_pulled``).
    plan: Any = None
    read: Read | None = None

    def pulls(self, plan: Any) -> None:
        """Its client pulls the rows of ``plan``: the session records how many (REQ-074)."""
        plan.rows_pulled = True
        self.plan = plan

    async def keep(
        self,
        state: Any,
        caller: Caller,
        cypher: str,
        parameters: dict[str, Any],
        columns: list[str],
        grants: compiled.BoltGrants,
    ) -> None:
        """Keep the read just answered with ``columns``, when another RUN of it is decided the same
        way, and grant the session (``grants``) the reads kept for its role. In the RUN's own
        context: its org, its principal's values and its graph session are bound."""
        from provisa.api.errors import SourceBeingRebuilt
        from provisa.auth import sign_in_turned_on
        from provisa.auth.access_watch import Unconfirmed

        if self.message is None:
            return
        try:
            if not caller.secured:
                # REQ-120: what is kept with no sign-in lasts while this worker knows it is still
                # off (http_graphql._hold_unsecured), which nobody else may ask while only open
                # sessions read.
                sign_in_turned_on.confirm_off(state)
            await self._keep(state, caller, cypher, parameters, columns, grants)
        except (
            kept_reads.Pythons,
            SourceBeingRebuilt,  # REQ-1914: its source has moved since
            Unconfirmed,
        ) as why:
            log.debug("a Bolt read is not kept: %s", why)

    async def _keep(
        self,
        state: Any,
        caller: Caller,
        cypher: str,
        parameters: dict[str, Any],
        columns: list[str],
        grants: compiled.BoltGrants,
    ) -> None:
        from provisa.compiler.directives import (
            QueryDirectives,
            extract_directives_from_cypher_comments,
        )
        from provisa.core.request_context import current_session_vars
        from provisa.core.statement_warnings import raised
        from provisa.mv.load_window import has_windowed_views

        assert self.message is not None  # keep()
        serving = http_graphql.serving_now()
        if serving is None:
            raise kept_reads.Pythons("the application is stopping")
        kept_reads.check_deployment(state)
        role = state.roles[caller.role_id]
        kept_reads.check_org(state, caller.org_id, role, caller.role_id, began=self.began)
        if self.under[0] != model_epochs.current():
            raise kept_reads.Pythons("a change overtook it")
        org = serving.org(caller.org_id)
        grants.grant(
            caller.database,
            org,
            role=caller.role_id,
            user_id=caller.user_id,
            graph_user=caller.graph_user,
            session=current_session_vars.get(),
            ops=caller.ops,
        )
        if self.read is None:
            raise kept_reads.Pythons("it was not answered with the rows of one read's cursor")
        if self.records:
            raise kept_reads.Pythons("it has more audit records than its statement's")
        if extract_directives_from_cypher_comments(cypher) != QueryDirectives():
            raise kept_reads.Pythons("it says how it is to be answered")
        if not kept_reads.only_old_copies(_but_cut(raised())):
            raise kept_reads.Pythons("it was answered with a warning")
        if has_windowed_views(state):
            raise kept_reads.Pythons("a view is read only within its window")  # REQ-2066
        asked = ("bolt", caller.org_id, caller.role_id, self.message, (str(caller.ops),))
        if compiled.bolt_holds(org, self.message, caller.ops, caller.role_id) or serving.is_refused(
            asked
        ):
            return
        try:
            kept = await _kept(self.read, state, caller, parameters, columns, self.message)
            if not serving.keep_run(
                self.under, org, self.message, ops=caller.ops, role=caller.role_id, **kept
            ):
                raise kept_reads.Pythons("a value of it is one only Python writes")
        except kept_reads.Pythons:
            serving.refuse_asked(self.under, asked)
            raise


def observe(message: bytes) -> Ran:
    """The RUN ``message``, which Python is to answer: called before anything is decided for it."""
    from provisa.audit.writer import request_records

    if http_graphql.serving_now() is None:
        request_records.set(None)
        return Ran()
    ran = Ran(message, http_graphql.under_now())
    request_records.set(ran.records)
    return ran


def _but_cut(warnings: Collection[ServerWarning]) -> list[ServerWarning]:
    """``warnings`` but what the answer said of its row limit, which the adapter says of each."""
    return [w for w in warnings if w.code not in CUT_CODES]


async def _kept(
    read: Read,
    state: Any,
    caller: Caller,
    parameters: dict[str, Any],
    columns: list[str],
    message: bytes,
) -> dict[str, Any]:
    """The read as the adapter runs it (``http_graphql.bolt_keep``)."""
    from provisa.api import graph_session_cache
    from provisa.api.http_cypher import numbers_of, operands_of
    from provisa.api.http_sql import statement_slots, template_of
    from provisa.audit.writer import audit_writer
    from provisa.bolt import answer
    from provisa.pgwire._pipeline import recorded_as_cut
    from provisa.pgwire.served_plan import tables_read
    from provisa.transpiler.router import Route
    from provisa.transpiler.transpile import Lowered

    plan, rows, translation = read.plan, read.rows, read.translation
    _check_plan(plan, rows, translation, state)
    owed = plan.audit_pulled
    if owed is None:
        raise kept_reads.Pythons("no record of it was held back")
    given = translation.bind(parameters)
    bindable = frozenset(compiled.bolt_bindable(message) or ())
    names = operands_of(state, caller.role_id, translation, given, parameters, bound_as)
    names = {at: (name, kind) for at, (name, kind) in names.items() if name in bindable}
    statement, slots, constants = statement_slots(
        plan,
        state.roles[caller.role_id],
        given,
        names,
        secured=caller.secured,
        # REQ-2404: an engine's as its read pool runs it (PgFederationRuntime.lent_read).
        lowered=Lowered(plan.physical_tree, state.federation_engine.dialect)
        if plan.route == Route.ENGINE
        else None,
    )
    limit = None
    if plan.row_limit is not None:
        statement = one_row_more(statement, plan.row_limit.limit)
        limit = (plan.row_limit.limit, kept_reads.owed(recorded_as_cut(plan, state)))
    oids = [oid for oid, _kind in rows.libpq_columns]
    holds = await answer.columns_of(plan, translation, rows, oids, decimals=True)
    if holds is None:
        raise kept_reads.Pythons("one of its columns is one only Python writes")
    if _may_hold_a_document(plan, translation, holds, oids, state):
        raise kept_reads.Pythons("its JSON may hold a document, whose form its value decides")
    if plan.route == Route.ENGINE:
        source_id, driver = "", state.federation_engine.lent_pool()
    else:
        source_id, driver = plan.source_id, plan.handles(state).get(plan.source_id)
    record = owed.whole
    facts = Facts(
        fields=columns,
        row_limit=plan.row_limit,
        route=plan.route.name.lower(),
        engine=plan.dialect,
        sources=sorted(plan.sources) if plan.sources else None,
        source_id=plan.source_id,
        half_read=driver.half_read,
    )
    return {
        "bound": sorted({name for name, _kind in names.values()}),
        "template": template_of(statement, slots),
        "run": kept_reads.rows_run_of(plan, state),
        "columns": holds,
        "read": rows.libpq_columns,
        "offsets": read.offsets,
        "numbers": numbers_of(state),
        "facts": facts,
        "words": facts.words(),
        "limit": limit,
        "constants": constants,
        "replicas": kept_reads.judged_replicas(plan),
        "record": kept_reads.owed(record),
        "queue": audit_writer().queue_of(record.record_db),
        "session": (graph_session_cache.of(state.tenant_db).empty, state.tenant_db.search_path),
        "tables": tables_read(plan),
        "source_id": source_id,
        "pool": driver.pool_name,
        # A role whose own time limit is the tighter is answered by the buffered terminal, and is
        # not kept (answer._reads_batches): the request's own deadline bounds every one that is.
        "role_limit_ms": None,
    }


#: PostgreSQL's types json and jsonb, by oid.
_JSON_OIDS = frozenset({114, 3802})


def _may_hold_a_document(
    plan: Any,
    translation: CypherTranslation,
    holds: list[tuple[str, str]],
    oids: list[int],
    state: Any,
) -> bool:
    """Whether an answer's JSON may hold what a user stored as JSON, or a map saying of itself that
    it is virtual. Python takes such a map for a node, a relationship or a path by what is in it:
    its form is known only as its row is read, when the rows before it may have been given."""
    from provisa.bolt import answer
    from provisa.pgwire.served_plan import tables_read

    if not any(
        answer.is_json(kind) or oid in _JSON_OIDS
        for (_, kind), oid in zip(holds, oids, strict=True)
    ):
        return False
    if "virtual" in translation.text:
        return True
    types = state.schema_build_cache["column_types"]
    return any(
        table not in types or any(_is_document(column) for column in types[table])
        for table in tables_read(plan)
    )


def _is_document(column: ColumnMetadata) -> bool:
    """Whether a value of ``column`` in JSON may be or hold a map. An array of plain values is
    registered as JSON and holds none: its source's own type says what it is of."""
    held = parse_native_type(column.native_type or column.data_type)
    if held.kind != "array":
        return is_json_type(column.data_type)
    while held.kind == "array" and held.element is not None:
        held = held.element
    # One the vocabulary does not name may be a composite, whose fields hold anything.
    return held.nested or is_json_type(held.spelling) or not is_ir_type(held.spelling)


def _check_plan(plan: Any, rows: Any, translation: CypherTranslation, state: Any) -> None:
    """Whether the read is one statement on PostgreSQL, a source's or the engine's, whose rows the
    encoder reads from libpq, and its role's."""
    from provisa.api.http_sql import check_kept_plan
    from provisa.gql import virtual
    from provisa.gql.translator_types import CUT_COLUMN
    from provisa.transpiler.router import Route

    if plan.limit_outcome == "unchecked":
        raise kept_reads.Pythons("whether its row limit cut it could not be found")
    # An answer the row limit cut is kept: the adapter finds and says so of each (one_row_more).
    # An engine that lends a connection takes no session properties (native_backend.execute_sync):
    # those of a recursive statement say nothing of its read.
    read = dataclasses.replace(
        plan,
        limit_outcome=None,
        warnings=_but_cut(plan.warnings),
        session_hints=None if plan.route == Route.ENGINE else plan.session_hints,
    )
    if plan.route not in (Route.DIRECT, Route.ENGINE) or plan.source_id == "provisa-admin":
        raise kept_reads.Pythons(f"its route is {plan.route}, its source {plan.source_id}")
    check_kept_plan(read, rows.libpq_columns, state)
    if rows.libpq_columns is None:
        raise kept_reads.Pythons("the encoder does not read one of its columns from libpq")
    if plan.list_limit is not None or any(n.lower() == CUT_COLUMN for n in rows.column_names):
        raise kept_reads.Pythons("a list of its rows may be cut")
    if virtual.MARK in translation.text:
        raise kept_reads.Pythons("it makes a virtual node or relationship")  # REQ-2168


def one_row_more(statement: Any, limit: int) -> Any:
    """``statement`` (a ``Lowered``), bounded at ``limit`` rows, asking for one more. ``Pythons``
    when its outermost LIMIT is not that bound (``row_limit.next_row_tree``): nothing is known of
    the rows after it."""
    tree = statement.tree.copy()
    own = tree.args.get("limit") if isinstance(tree, (exp.Select, exp.SetOperation)) else None
    value = own.expression if own is not None else None
    if not (isinstance(value, exp.Literal) and not value.is_string and int(value.name) == limit):
        raise kept_reads.Pythons(f"its outermost LIMIT is not its row limit of {limit}")
    tree.set("limit", exp.Limit(expression=exp.Literal.number(limit + 1)))
    return dataclasses.replace(statement, tree=tree)


def bound_as(operands: Mapping[int, Any], given: list[Any]) -> dict[int, str]:
    """Of the numbered values of ``operands`` (``statement_shape.operands``), each a kept read may
    bind, with the type the binder holds it as; ``given``: the RUN's own."""
    bound = {}
    for at, operand in operands.items():
        value = given[at - 1]
        if type(value) is str and operand.kind in ("text", "date", "timestamp"):
            bound[at] = "String"
        elif type(value) is int and operand.kind in ("integer", "decimal", "double"):
            bound[at] = "Int"
        elif type(value) is float and operand.kind == "double":
            bound[at] = "Float"
    return bound
