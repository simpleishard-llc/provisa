# Copyright (c) 2026 Kenneth Stott
# Canary: 9237cf64-9423-434f-9cdf-2b5081b13ab5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Materializing a view is a right of its own, ``materialize_view`` (REQ-2516).

A plain view follows its sources' rules as they change; a materialized one has only its own
(REQ-1922), so whoever makes one releases data from its sources' rules. The right is asked when a
view is created materialized, when an existing view is made materialized and when a materialized
view's query changes (:func:`asked`), in the view's own domain and in the domain of every table it
reads, through the views among them that are judged by their sources (:func:`domains_behind`).

Every way in asks here: ``registerTable`` and ``updateTable``, which the forms, the MCP tools, the
built-in commands and the entity and fact forms save through; a configuration imported
(:func:`config_refusal`); a load into an environment, which a merge, a pull and a deploy are
(:func:`views_loaded`); a metric whose change rewrites a materialized view
(:func:`refuse_rewrites`). A save that lacks the right becomes a request (REQ-434) of the type
:data:`REQUEST_TYPE`, which a holder of the right in those domains decides (:func:`decision_refusal`).
Configuration read at start-up is the operator's own and asks nothing.
"""

# Requirements: REQ-2516, REQ-434, REQ-1531, REQ-1922, REQ-1944

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Iterable, Iterator, Mapping, NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.compiler.cte_utils import names_a_cte_in_scope

if TYPE_CHECKING:
    from collections.abc import Collection

    from provisa.api.admin.env_rights import EnvRights
    from provisa.core.database import Connection

RIGHT = "materialize_view"

#: Where a table is registered: its source, schema and name.
_Address = tuple[str, str, str]

#: The rights one of which a caller holds to save a view at all: its author's, and those with which
#: one is requested (REQ-1327, REQ-434). Which of them it holds decides what the save becomes.
MAY_ASK_FOR_A_VIEW = ("create_view", "query_development", "table_registration")
#: Those and the right a code resolver's form asks, which makes a view too.
MAY_OPEN_A_VIEW_FORM = (*MAY_ASK_FOR_A_VIEW, "create_relationship")
#: The rights one of which refreshing a materialized view asks (:func:`refresh_refusal`).
MAY_REFRESH = ("table_registration", "create_view")

#: The request a save lacking the right becomes.
REQUEST_TYPE = "materialized_view"

#: What a request asks for: the view created materialized, made materialized, or its query changed.
CREATE, MATERIALIZE, QUERY = "create", "materialize", "query"

#: What a request keeps beside the save as it was sent. ``_asked``: which of the three it is.
#: ``_domains``: where the right was asked, when the request was raised. ``_unauthored``: its
#: author may not author the view either, so approving views is asked of its decider too.
#: ``_dropped`` and ``_governs``: what the save was judged to mean (:func:`resolved_change`).
#: ``_golden_record``: the entity whose records the view adopts (REQ-2281). ``_form``: the form
#: that makes the view with other objects, and what it was given (:data:`FACT`, :data:`RESOLVER`).
ASKED, DOMAINS, UNAUTHORED = "_asked", "_domains", "_unauthored"
DROPPED, GOVERNS, GOLDEN = "_dropped", "_governs", "_golden_record"
FORM = "_form"
NOTES = (ASKED, DOMAINS, UNAUTHORED, DROPPED, GOVERNS, GOLDEN, FORM)

#: The forms whose save makes a materialized view and what goes with it: a fact's links and
#: metrics (REQ-1164), a code resolver's relationships (REQ-2249). An approval saves the whole.
FACT, RESOLVER = "fact", "code_resolver"

#: What a save answers when it became a request: nothing of it is stored.
REQUEST_QUEUED = "schema.creation_request_queued"

#: What an unreadable definition reads: any domain, so only a right reaching every one covers it.
_ANY = "*"

#: A command given one table, as the product's reader of table arguments takes one (REQ-2226).
_GIVEN_A_TABLE = {"arguments": [{"arg_kind": "table_ref"}]}


def _materializes(view: Any, materialize: Any) -> bool:
    """Whether what is registered with the definition ``view`` is a materialized view: the one test
    of a save (:func:`is_materialized`) and of what is stored (:func:`asked`)."""
    return bool(view and materialize)


def asked(stored: "Mapping[str, Any] | None", view_sql: str | None, materialize: Any) -> str | None:
    """What a save of a view, stored as ``stored`` (None: a new one), needs the right for, or None
    when it needs it for nothing: a plain view, or a materialized one whose query is unchanged."""
    if view_sql is None or not _materializes(view_sql, materialize):
        return None
    if stored is None:
        return CREATE
    if not _materializes(stored["view_sql"], stored["materialize"]):
        return MATERIALIZE
    return None if _same_query(stored["view_sql"], view_sql) else QUERY


async def as_landed(
    conn: "Connection", stored: "Mapping[str, Any] | None"
) -> "Mapping[str, Any] | None":
    """The ``stored`` table with ``materialize`` as :func:`_landed` says, for :func:`asked`: a save
    of a view applying a column transform is taken as materialized, and so is what it changes."""
    if stored is None or not stored["view_sql"]:
        return stored
    landed = _landed(stored["view_sql"], stored["materialize"], await _column_transforms(conn))
    return {**stored, "materialize": landed}


def form(kind: str, input_: Any, **more: Any) -> dict:
    """The note naming the form a view is saved through."""
    from provisa.api.admin.schema_common import request_payload

    return {FORM: {"kind": kind, "input": request_payload(input_), **more}}


def _same_query(before: str, after: str) -> bool:
    return before.strip().rstrip(";").rstrip() == after.strip().rstrip(";").rstrip()


def _written(table: exp.Table) -> str:
    """The name ``table`` is read by, its parts as written."""
    return ".".join(p for p in (table.catalog, table.db, table.name) if p)


def _function(call: exp.Func) -> str:
    """The name ``call`` calls its function by; one the parser knows has its text elsewhere."""
    return call.name if isinstance(call, exp.Anonymous) else call.sql_name().lower()


def _calls(tree: exp.Expr) -> "Iterator[tuple[str, exp.Func]]":
    """Each call of a function a definition reads as it reads a table, by its name as written: one
    in a FROM, one after LATERAL, and one named under a domain wherever it stands."""
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Func):
            yield (
                ".".join(p for p in (table.catalog, table.db, _function(table.this)) if p),
                table.this,
            )
    for lateral in tree.find_all(exp.Lateral):
        if isinstance(lateral.this, exp.Func):
            yield _function(lateral.this), lateral.this
    for dot in tree.find_all(exp.Dot):
        if isinstance(dot.expression, exp.Func):
            under = [part.name for part in dot.this.find_all(exp.Identifier, bfs=False)]
            yield ".".join((*under, _function(dot.expression))), dot.expression


def _tables_given(call: exp.Func) -> set[str]:
    """The tables ``call`` is given, each named in a string argument (REQ-1986), as the product
    reads a command's table argument (``sql_validator.command_table_arguments``)."""
    from provisa.compiler.sql_validator import command_table_arguments

    given: set[str] = set()
    for value in call.expressions:
        if not (isinstance(value, exp.Literal) and value.is_string):
            continue
        one = exp.Table(this=exp.Anonymous(this=_function(call), expressions=[value.copy()]))
        try:
            named = command_table_arguments(one, _GIVEN_A_TABLE)
        except SqlglotError:
            # By design (REQ-2516): any function's text is read here, a separator or a date among
            # them. One the product's reader cannot read as a table's name names no table.
            continue
        given |= {_written(table) for table in named if table.name}
    return given


def _references(tree: exp.Expr) -> tuple[set[str], set[str], set[str]]:
    """The tables a definition reads and the functions it calls, each as it is written, and the
    metrics it computes."""
    from provisa.compiler.metric_expand import METRICS_SCHEMA

    tables: set[str] = set()
    called: set[str] = set()
    metrics: set[str] = set()
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Func) or names_a_cte_in_scope(table) or not table.name:
            continue
        if table.db == METRICS_SCHEMA:
            metrics.add(table.name)
        else:
            tables.add(_written(table))
    for name, call in _calls(tree):
        if name.split(".")[-2:-1] == [METRICS_SCHEMA]:
            metrics.add(_function(call))
        else:
            called.add(name)
        tables |= _tables_given(call)
    for call in tree.find_all(exp.Anonymous):
        if call.name.lower() == "metric":
            metrics |= {a.this for a in call.expressions if isinstance(a, exp.Literal)}
    return tables, called, metrics


class _Model:
    """The registered tables by every name a definition may call them, and the metrics."""

    def __init__(
        self,
        rows: "Iterable[Mapping[str, Any]]",
        metrics: "Mapping[str, Any]",
        classes: Any,
        domains: Iterable[str],
        severed: "Collection[_Address]",
    ) -> None:
        from provisa.compiler.naming import apply_sql_name, domain_to_sql_name
        from provisa.compiler.table_spellings import row_spellings

        self.rows = {r["id"]: r for r in rows}
        self.metrics = metrics
        self.classes = classes
        self._severed = severed
        self._domains = {domain_to_sql_name(d).lower(): d for d in domains}
        self._named: dict[str, set[int]] = {}
        self._of_domain: dict[str, set[int]] = {}
        for row in self.rows.values():
            domain = domain_to_sql_name(row["domain_id"])
            spelled = row_spellings(dict(row), None)
            if row["alias"]:
                spelled.append((domain, apply_sql_name(row["alias"])))
            for parts in spelled:
                name = ".".join(parts).lower()
                self._named.setdefault(name, set()).add(row["id"])
                if len(parts) == 2 and parts[0] == domain:
                    self._of_domain.setdefault(name, set()).add(row["id"])

    def tables_of(self, name: str) -> set[int]:
        """Every table ``name`` may mean, its qualifiers dropped from the left until one is known
        (an engine catalog's own prefix is not the model's). A domain's name for a table comes
        before a schema's (REQ-1366)."""
        parts = name.lower().split(".")
        while parts:
            key = ".".join(parts)
            if key in self.classes:  # REQ-2163: a Class reads every table bound to it
                return self.classes[key] & set(self.rows)
            if found := self._of_domain.get(key) or self._named.get(key):
                return found
            parts = parts[1:]
        return set()

    def _named_domain(self, name: str) -> set[str]:
        """The domain a name of no registered table is qualified by: an entity's hub and a command
        are read under their domain's name and are not tables of the model. A name with no domain
        is one the save itself refuses."""
        parts = name.lower().split(".")
        domain = self._domains.get(parts[-2]) if len(parts) > 1 else None
        return set() if domain is None else {domain}

    def read_through(self, row: "Mapping[str, Any]") -> str | None:
        """The definition whose tables judge what is read of ``row``: a view's, plain or
        materialized. None for a table, and for a view severed from its sources' rules
        (:func:`_severed`), which stands for itself: its data is its own already."""
        return None if _address(row) in self._severed else row["view_sql"]

    def domains_behind(self, view_sql: str) -> set[str]:
        """The domains of the tables ``view_sql`` reads: those it names, and those the views among
        them that are judged by their sources read (:meth:`read_through`)."""
        out: set[str] = set()
        seen: set[int] = set()
        texts = [view_sql]
        while texts:
            try:
                # REQ-913: admin-rule -- a view's definition as its author wrote it.
                tree = sqlglot.parse_one(texts.pop(), read="postgres")
                tables, called, metrics = _references(tree)
                for metric in metrics:
                    tables |= self._metric_tables(metric)
            except (SqlglotError, ValueError):
                return {_ANY}  # what it reads is unknown
            read: set[int] = set()
            for name in tables | called:
                found = self.tables_of(name)
                read |= found
                if name in called or not found:
                    out |= self._named_domain(name)
            for table_id in read - seen:
                seen.add(table_id)
                row = self.rows[table_id]
                out.add(row["domain_id"])
                if behind := self.read_through(row):
                    texts.append(behind)
        return out

    def _metric_tables(self, name: str) -> set[str]:
        from provisa.compiler.metric_expand import metric_read_tables

        metric = self.metrics.get(name)
        if metric is None:
            raise ValueError(f"no metric {name!r}")
        return set(metric_read_tables(name, metric.expression, metric.from_fact, self.metrics))


async def _model(
    conn: "Connection", *, naming_classes: bool, config: Any = None
) -> _Model:  # ``config``: applied over the store, a configuration's own tables stand for theirs
    from provisa.api.admin._metric_views import stored_metrics
    from provisa.core.repositories import domain as domain_repo
    from provisa.core.repositories import table as table_repo
    from provisa.entities.model import ENTITIES_DOMAIN_ID
    from provisa.mv.source_rules import judged_by_their_own

    rows = await table_repo.list_all(conn)
    held = await judged_by_their_own(conn)
    own = {_address(r): r for r in rows if r["id"] in held}
    classes: dict[str, set[int]] = {}
    if naming_classes:
        from provisa.api._ontology_classes import read_class_tables
        from provisa.compiler.ontology_classes import class_view_key

        read, _refused = await read_class_tables(conn, rows)
        classes = {
            class_view_key(c).lower(): {b["table_id"] for b in c["class_bindings"]} for c in read
        }
    metrics = await stored_metrics(conn)
    if config is not None:
        declared = {_address(t): t for t in config.tables}
        own = {a: r for a, r in own.items() if a not in declared or _stands(r, declared[a])}
        rows = [r for r in rows if _address(r) not in declared]
        rows += [_declared_row(-n, t) for n, t in enumerate(config.tables, start=1)]
        metrics |= {metric.name: metric for metric in config.metrics}
    domains = {d["id"] for d in await domain_repo.list_all(conn)} | {r["domain_id"] for r in rows}
    return _Model(rows, metrics, classes, domains | {ENTITIES_DOMAIN_ID}, _severed(rows, own))


def _stands(stored: "Mapping[str, Any]", declared: Any) -> bool:
    """Whether a configuration declaring the materialized view ``stored`` leaves it one of the same
    query, which keeps its rules."""
    kept = bool(declared.view_sql and declared.materialize)
    return kept and _same_query(stored["view_sql"], declared.view_sql)


def _severed(rows: "Iterable[Mapping[str, Any]]", own: "Iterable[_Address]") -> "set[_Address]":
    """The views among ``rows`` that are severed from their sources' rules, by where each is
    registered: the one place that says so. They are the materialized views judged by their own
    rules alone (``own``, REQ-1922: ``source_rules.judged_by_their_own``) and a domain's library
    tables (REQ-2282), to whose rows no rule of what they are built from is carried. Every other
    view is judged by its sources: a plain one, a materialized one made before a view had rules of
    its own or applying a transform, and an entity's stored ones, whose rules are their inputs'
    (``entities.governance``). So what it reads is asked for through it."""
    from provisa.reference_library.domain_tables import owned_kind

    return {*own, *(_address(row) for row in rows if owned_kind(dict(row)) is not None)}


def _address(table: Any) -> "_Address":
    """Where a table is registered: a stored row, or one a configuration declares."""
    if isinstance(table, Mapping):
        return table["source_id"], table["schema_name"], table["table_name"]
    return table.source_id, table.schema_name, table.table_name


def _declared_row(table_id: int, table: Any) -> dict[str, Any]:
    named = ("source_id", "schema_name", "table_name", "domain_id", "alias", "view_sql")
    return {
        "id": table_id,
        "materialize": table.materialize,
        **{field: getattr(table, field) for field in named},
    }


async def domains_behind(conn: "Connection", view_sql: str) -> set[str]:
    """The domain of every table a view of ``view_sql`` reads, and of those the views beneath it
    that are judged by their sources read (:meth:`_Model.read_through`); ``*`` for a definition
    that cannot be read, which only a right reaching every domain covers."""
    from provisa.security.rights import ONTOLOGY_DOMAIN_ID

    model = await _model(conn, naming_classes=ONTOLOGY_DOMAIN_ID in view_sql.lower())
    return model.domains_behind(view_sql)


async def becomes_request(
    conn: "Connection",
    identity: Any,
    state: Any,
    *,
    domain_id: str,
    view_sql: str | None,
    view_metrics: Any,
    reads: Iterable[str],
    table_id: int | None,
) -> bool:
    """Whether ``identity``'s save of a materialized view would wait as a request, for a form to say
    before it is made. The view is given as the form holds it: its SQL, its metrics, or the tables
    a form that writes the SQL itself will read (``reads``). ``table_id``: the view being changed."""
    from types import SimpleNamespace

    from provisa.api.admin.capabilities import right_domain_refusal
    from provisa.core.repositories import table as table_repo

    if table_id is None and right_domain_refusal(identity, state, "create_view", ()) is not None:
        return True  # a new view waits for its author's right as well (REQ-1327)
    if holds(identity, state, {_ANY}):
        return False  # held in every domain, whatever it reads
    given = SimpleNamespace(domain_id=domain_id, view_sql=view_sql, view_metrics=view_metrics)
    stored = None if table_id is None else await table_repo.get(conn, table_id)
    stored = await as_landed(conn, stored)
    where = {domain_id} | (set() if stored is None else {stored["domain_id"]})
    if view_sql or view_metrics is not None:
        sql = await _definition(conn, given)
        if sql is not None and asked(stored, sql, True) is None:
            return False
        where |= {_ANY} if sql is None else await domains_behind(conn, sql)
    names = list(reads)
    if names:
        model = await _model(conn, naming_classes=False)
        for row in (model.rows[t] for name in names for t in model.tables_of(name)):
            where.add(row["domain_id"])
            if behind := model.read_through(row):
                where |= model.domains_behind(behind)
    return not holds(identity, state, where)


async def _definition(conn: "Connection", input_: Any) -> str | None:
    """The SQL the view ``input_`` saves: as given, or what its metrics compile to (REQ-1318).
    None for one that does not compile, whose tables are unknown."""
    if input_.view_sql:
        return input_.view_sql
    from provisa.api.admin._metric_views import compile_view_metrics_sql
    from provisa.core.models import ViewMetricsSpec

    spec = input_.view_metrics
    try:
        return await compile_view_metrics_sql(
            conn,
            ViewMetricsSpec(
                metrics=list(spec.metrics),
                dimensions=list(spec.dimensions),
                filters=list(spec.filters),
            ),
        )
    except ValueError:
        return None


def is_view(input_: Any) -> bool:
    import strawberry

    return bool(input_.view_sql) or input_.view_metrics not in (None, strawberry.UNSET)


def is_materialized(input_: Any) -> bool:
    """Whether a registration of ``input_`` makes a materialized view: declared so, or applying a
    column transform, which lands it (REQ-2131)."""
    from provisa.api.admin._table_ops import land_transform_view

    land_transform_view(input_)
    return _materializes(is_view(input_), input_.materialize)


async def domains_asked(conn: "Connection", input_: Any) -> frozenset[str]:
    """Where materializing the view ``input_`` saves asks the right: its own domain, and those of
    the tables it reads."""
    sql = await _definition(conn, input_)
    behind = {_ANY} if sql is None else await domains_behind(conn, sql)
    return frozenset({input_.domain_id} | behind)


def holds(identity: Any, state: Any, domains: Iterable[str]) -> bool:
    from provisa.api.admin.capabilities import right_domain_refusal

    return right_domain_refusal(identity, state, RIGHT, domains) is None


def request_type_of(request_type: str, payload: dict) -> str:
    """The type a request to save ``payload`` is raised as: a materialized view's is decided by
    :data:`RIGHT`, a plain view's by the right to approve views (REQ-1327(5)), whichever of the
    two, or a table's, it was asked for as."""
    if request_type not in ("view", "table", REQUEST_TYPE):
        return request_type
    from provisa.api.admin.schema_common import _rebuild_table_input

    saved = _rebuild_table_input(payload)
    if not is_view(saved):
        if request_type != "table":
            raise ValueError(f"{saved.table_name!r} names no SQL or metrics, so it is no view")
        return request_type
    if payload.get(ASKED) in (MATERIALIZE, QUERY) or is_materialized(saved):
        return REQUEST_TYPE
    return "view"


async def request_domains(conn: "Connection", payload: dict) -> frozenset[str]:
    """Where a request of :data:`REQUEST_TYPE` asks the right, as the model stands now."""
    from provisa.api.admin.schema_common import _rebuild_table_input

    return await domains_asked(conn, _rebuild_table_input(payload))


async def noted(conn: "Connection", payload: dict) -> dict:
    """``payload`` with what a request keeps beside it. One that says nothing of who may author the
    view is taken as one its author may not author."""
    return {
        ASKED: CREATE,
        UNAUTHORED: True,
        **payload,
        DOMAINS: sorted(await request_domains(conn, payload)),
    }


def deciding_roles(holding: Iterable[str], payload: dict, roles: dict[str, dict]) -> list[str]:
    """Of the roles ``holding`` the right, those whose members may decide the request."""
    from provisa.core.env_authority import domains_within

    def decides(role: dict) -> bool:
        reach = domains_within(sorted(role["domain_access"]))
        if payload[UNAUTHORED] and "approve_view" not in role["capabilities"]:
            return False
        return reach is None or set(payload[DOMAINS]) <= set(reach)

    return [r for r in holding if decides(roles[r])]


def is_materialize(row: Mapping[str, Any]) -> bool:
    return row["request_type"] == REQUEST_TYPE


async def decision_refusal(
    conn: "Connection", state: Any, identity: Any, row: Mapping[str, Any]
) -> str | None:
    """Why ``identity`` may not decide a request to materialize a view, or None: it holds the right
    in every domain the request touches and, where its author may not author the view, the right to
    approve views as well."""
    from provisa.api.admin.capabilities import right_domain_refusal

    refusal = right_domain_refusal(
        identity, state, RIGHT, await request_domains(conn, row["payload"])
    )
    if refusal is None and row["payload"].get(UNAUTHORED):
        refusal = right_domain_refusal(identity, state, "approve_view", ())
    return refusal


def may_decide_own(state: Any, identity: Any, row: Mapping[str, Any]) -> bool:
    """Whether a holder of the right may decide a request they made themselves: they could make the
    save now, holding the right to author views too. Asked beside :func:`decision_refusal`."""
    from provisa.api.admin.capabilities import right_domain_refusal

    domain = row["payload"]["domain_id"]
    return right_domain_refusal(identity, state, "create_view", {domain}) is None


def requester_barred(state: Any, identity: Any, row: Mapping[str, Any]) -> str | None:
    """The requester whose own approval does not count, as the rules every request shares take it
    (``relationship_approvals``): None for a caller who may decide their own."""
    if is_materialize(row) and may_decide_own(state, identity, row):
        return None
    return row["requested_by"]


def refused(name: str, domains: Iterable[str]) -> Any:
    """A save that cannot become a request, refused naming the right and where it is asked."""
    from provisa.api.admin.types import MutationResult

    where = sorted(domains)
    return MutationResult(
        success=False,
        message=(
            f"Materializing the view {name!r} needs the right 'materialize_view' in every domain "
            f"it is in or reads: {', '.join(where)}"
        ),
        code="schema.materialize_view_required",
        params={"view": name, "domains": where},
    )


async def queue_change(
    info: Any,
    input_: Any,
    sent: dict,
    stored: Mapping[str, Any],
    what: str,
    more: dict | None = None,
) -> Any:
    """The change to the ``stored`` view that ``input_`` saves, raised as a request. ``sent`` is the
    save as its author sent it, which the request keeps: ``input_`` has been given what the author
    is not shown (:func:`resolved_change`)."""
    from provisa.api.admin.capabilities import has_capability
    from provisa.api.admin.schema_common import _queue_creation_request, _rebuild_table_input

    change = {**sent, "materialize": True}
    if not change.get("view_metrics"):  # else its metrics define it, and compile to its SQL
        change["view_sql"] = input_.view_sql
    kept = {c.name for c in input_.columns}
    notes = {
        ASKED: what,
        UNAUTHORED: False,
        DROPPED: sorted({c["column_name"] for c in stored["columns"]} - kept),
        GOVERNS: has_capability(info, "view_governance"),
        **(more or {}),
    }
    return await _queue_creation_request(info, REQUEST_TYPE, _rebuild_table_input(change), notes)


async def resolved_change(conn: "Connection", input_: Any, payload: dict) -> Any:
    """``input_``, a requested change to a stored view, as its author's save meant it. The author is
    not shown every column, nor who reads one or how it is masked (REQ-1958, REQ-2152): a stored
    column the save does not name is kept unless the author was served it and left it out
    (:data:`DROPPED`), and an empty grant list or mask is the stored one unless the author was
    shown them (:data:`GOVERNS`). A form that writes the whole view says neither: it is saved as
    given."""
    from provisa.api.admin._hiding_guard import GOVERNANCE_FIELDS, _left_empty, stored_table
    from provisa.api.mcp.table_edit import read_table, table_input

    stored = await stored_table(conn, input_)
    if stored is None or DROPPED not in payload:
        return input_
    held = {c.name: c for c in table_input(await read_table(stored["id"])).columns}
    given = {c.name: c for c in input_.columns}
    dropped = set(payload[DROPPED])
    input_.columns = [
        *(given.get(name, column) for name, column in held.items() if name not in dropped),
        *(c for c in input_.columns if c.name not in held),
    ]
    if not payload[GOVERNS]:
        for column in input_.columns:
            if column.name in held:
                for field in GOVERNANCE_FIELDS:
                    if _left_empty(getattr(column, field)):
                        setattr(column, field, getattr(held[column.name], field))
    return input_


_NEEDS = (
    "materializing a view, or changing the query of a materialized one, needs the right "
    "'materialize_view' in every domain it is in or reads"
)


class Unheld(NamedTuple):
    """Why what brings views in whole is refused: the ``views`` its caller may not materialize and
    the ``domains`` the right is asked in for them, and the ``message`` naming each view's own."""

    message: str
    views: list[str]
    domains: list[str]


def _short(identity: Any, state: Any, where: Mapping[str, set[str]]) -> dict[str, set[str]]:
    """The views of ``where`` ``identity`` may not materialize, with where the right is asked."""
    return {name: d for name, d in sorted(where.items()) if not holds(identity, state, d)}


async def config_refusal(
    conn: "Connection", identity: Any, state: Any, config: Any, declared: Iterable[dict] = ()
) -> Unheld | None:
    """Why ``identity`` may not apply ``config``, or None: a view it creates materialized, makes
    materialized, or gives another query is one they do not hold the right for. An import is applied
    whole or not at all, so it is refused naming the views and never queued. ``declared``: the
    ``materialized_views:`` entries it adds or changes, which are not tables of the model. Raises
    ``ValueError`` for a view whose metrics do not compile, as applying it does."""
    from provisa.codesource.columns import COLUMN_TRANSFORM
    from provisa.core.config_loader import _expand_view_metrics
    from provisa.core.repositories import table as table_repo
    from provisa.security.rights import ONTOLOGY_DOMAIN_ID

    config = config.model_copy(deep=True)
    _expand_view_metrics(config)  # a metric-composed view is judged by the SQL it is stored with
    held = await _column_transforms(conn)
    brought = held | {f.name for f in config.functions if f.impl_kind == COLUMN_TRANSFORM}
    changed: list[tuple[Any, set[str]]] = []
    for table in config.tables:
        table.materialize = _landed(table.view_sql, table.materialize, brought)
        if not (table.view_sql and table.materialize):
            continue
        stored = await table_repo.get_by_name(conn, *_address(table))
        if stored is not None:
            stored["materialize"] = _landed(stored["view_sql"], stored["materialize"], held)
        if asked(stored, table.view_sql, True) is not None:
            changed.append((table, set() if stored is None else {stored["domain_id"]}))
    declared = list(declared)
    if not changed and not declared:
        return None
    naming = any(ONTOLOGY_DOMAIN_ID in t.view_sql.lower() for t, _ in changed)
    model = await _model(conn, naming_classes=naming, config=config)
    where: dict[str, set[str]] = {}
    for t, was in changed:  # two views of one name in two schemas are both asked for
        where.setdefault(t.table_name, set()).update(
            {t.domain_id} | was | model.domains_behind(t.view_sql)
        )
    for view in declared:
        where[view["id"]] = _declared_domains(model, view)
    return _refusal(identity, state, where)


def _refusal(identity: Any, state: Any, where: Mapping[str, set[str]]) -> Unheld | None:
    """Why ``identity`` may not bring in the materialized views of ``where`` whole, naming each it
    may not materialize and where the right is asked; None when it may."""
    short = _short(identity, state, where)
    if not short:
        return None
    named = ", ".join(f"{name} ({', '.join(sorted(d))})" for name, d in short.items())
    return Unheld(f"{_NEEDS}: {named}", list(short), sorted(set().union(*short.values())))


async def _column_transforms(conn: "Connection") -> set[str]:
    """The names of the column transforms the model on ``conn`` holds."""
    from provisa.api.app_rebuild import _landing_names

    transforms, _code_commands = await _landing_names(conn)
    return transforms


def _landed(view_sql: str | None, materialize: bool, transforms: set[str]) -> bool:
    """Whether a table is a materialized view, as a registration takes it (:func:`is_materialized`):
    declared so, or applying one of ``transforms``, which lands it (REQ-2131). A definition that
    names one and cannot be read is taken to apply it."""
    from provisa.mv.view_read import lands_stored_read

    if materialize or not view_sql:
        return materialize
    try:
        return lands_stored_read(view_sql, transforms, ())
    except SqlglotError:
        return True


async def _table_rows(conn: "Connection") -> list[dict[str, Any]]:
    """Every registered table's own row, ``materialize`` as :func:`_landed` says; the retired ones
    too: a view brought in retired is materialized once it is restored."""
    from sqlalchemy import select

    from provisa.core.schema_org import registered_tables

    transforms = await _column_transforms(conn)
    rows = [
        dict(r._mapping) for r in (await conn.execute_core(select(registered_tables))).fetchall()
    ]
    for row in rows:
        row["materialize"] = _landed(row["view_sql"], row["materialize"], transforms)
    return rows


async def views_held(conn: "Connection") -> dict[tuple[str, str, str], dict[str, Any]]:
    """The environment's tables by where each is registered, read before a load writes it, for
    :func:`views_loaded`."""
    return {_address(row): row for row in await _table_rows(conn)}


async def views_loaded(
    conn: "Connection", held: Mapping[tuple[str, str, str], Mapping[str, Any]]
) -> dict[str, set[str]]:
    """The views a load into an environment brought in materialized, made materialized or gave
    another query, each with the domains the right is asked in. Read once the load has written the
    model, so each is judged by the tables, metrics and Classes it will be built over. ``held``:
    :func:`views_held`, before the load. A view that was generated and is so no more is a person's
    own from then on (REQ-2281), so it is asked for as one brought in. A view whose rows the entity build or a domain's library
    stores is no one's to materialize, and is left out; a golden record is a plain view (REQ-2281),
    so one brought in materialized is asked for."""
    from provisa.api.admin._generated_view import generator_of
    from provisa.entities.served import stored_view_of
    from provisa.reference_library.domain_tables import owned_kind
    from provisa.security.rights import ONTOLOGY_DOMAIN_ID

    def _stood(row: dict[str, Any]) -> Mapping[str, Any] | None:
        was = held.get(_address(row))
        taken_over = was is not None and generator_of(was) and not generator_of(row)
        return None if taken_over else was

    changed = [
        row
        for row in await _table_rows(conn)
        if asked(_stood(row), row["view_sql"], row["materialize"]) is not None
        and stored_view_of(row) is None
        and owned_kind(row) is None
    ]
    if not changed:
        return {}
    naming = any(ONTOLOGY_DOMAIN_ID in row["view_sql"].lower() for row in changed)
    model = await _model(conn, naming_classes=naming)
    where: dict[str, set[str]] = {}
    for row in changed:
        was = held.get(_address(row))
        domains = where.setdefault(row["table_name"], set())
        domains |= {row["domain_id"]} | model.domains_behind(row["view_sql"])
        if was is not None:
            domains.add(was["domain_id"])
    return where


def load_right(held: "EnvRights") -> Callable[[Mapping[str, set[str]]], None]:
    """What a load into an environment asks of its caller for the views :func:`views_loaded` names:
    the right in each one's domains. ``held`` is what the caller holds in the environment the load
    changes. A load is applied whole or not at all, so it is refused naming the views and never
    queued, as an import is."""

    def _ask(where: Mapping[str, set[str]]) -> None:
        from provisa.api.errors import ApiError

        refusal = _refusal(held.identity, held, where)
        if refusal is not None:
            raise ApiError(
                403,
                "environments.materialize_view_required",
                refusal.message,
                views=refusal.views,
                domains=refusal.domains,
            )

    return _ask


def _declared_domains(model: _Model, view: dict) -> set[str]:
    """Where a ``materialized_views:`` entry asks the right: the domain it is shown in, and those of
    the tables its SQL, or its join, reads."""
    shown = {view["sdl_config"]["domain_id"]} if view.get("sdl_config") else set()
    if view.get("sql"):
        return shown | model.domains_behind(view["sql"])
    joined = view.get("join_pattern") or {}
    names = {*view.get("source_tables", []), joined.get("left_table"), joined.get("right_table")}
    names |= {joined.get("via_table")}
    return shown | {
        model.rows[t]["domain_id"] for name in names - {None} for t in model.tables_of(name)
    }


class RewriteRefused(ValueError):
    """A metric's change refused: it rewrites materialized views (``views``) its author may not
    materialize."""

    def __init__(self, views: str) -> None:
        super().__init__(f"This would change the query of {views}: {_NEEDS}")
        self.views = views


async def refuse_rewrites(
    conn: "Connection", identity: Any, state: Any, rewritten: Mapping[int, str]
) -> None:
    """Refuse a metric's change (REQ-1318) that gives a materialized view another query, by its
    table id in ``rewritten``, to an author without the right for that view."""
    from provisa.core.repositories import table as table_repo

    where: dict[str, set[str]] = {}
    for table_id, sql in rewritten.items():
        stored = await table_repo.get(conn, table_id)
        assert stored is not None  # its definition was just read
        if asked(stored, sql, stored["materialize"]) is not None:
            where[stored["table_name"]] = {stored["domain_id"]} | await domains_behind(conn, sql)
    short = _short(identity, state, where)
    if short:
        # The domains are not named: a view may read one its metric's author is not shown.
        raise RewriteRefused(", ".join(short))


async def refresh_refusal(identity: Any, state: Any, mv_id: str) -> str | None:
    """Why ``identity`` may not refresh the materialized view ``mv_id``, or None. A refresh changes
    no query, so it asks this right of nobody: it is for a holder of table registration, and for
    whoever authors views in the registered view's own domain."""
    from provisa.api.admin.capabilities import right_domain_refusal
    from provisa.core.repositories import table as table_repo
    from provisa.core.models import DERIVED_SOURCE_ID

    neither = right_domain_refusal(identity, state, MAY_REFRESH, ())
    if neither is not None:
        return neither
    refusal = right_domain_refusal(identity, state, "table_registration", ())
    if refusal is None:
        return None
    mv = state.mv_registry.get(mv_id)
    if mv is None or mv.view_table is None:
        return refusal
    async with state.model_db.acquire() as conn:
        view = await table_repo.get_by_name(conn, DERIVED_SOURCE_ID, mv.view_schema, mv.view_table)
    if view is None:
        return refusal
    return right_domain_refusal(identity, state, "create_view", {view["domain_id"]})
