# Copyright (c) 2026 Kenneth Stott
# Canary: 91c7b204-58ea-4d3f-a6c1-7be0f2d9a834
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The audit write the ONE query pipeline performs.

REQ-074/REQ-1386: every governed statement appends a ``query_audit_log`` row, and the ops reports
(`usage_ranking`, `deprecated_usage`, `pii_access`, `join_hotspots`, `policy_denials`,
`surface_mix`, `query_health`) read nothing else. Because the pipeline is the only code that may
execute governed SQL, the row is written there — once — and every surface inherits it rather than
each transport re-implementing an audit call it can silently omit.

The moments recorded:

    start      at Guaranteed, before the statement runs (REQ-2410, provisa/audit/start.py)
    denial     governance refused the statement (403), written before the PermissionError leaves
               the planner — this is what ``policy_denials`` reports on. A write is refused at more
               stages than a read is; each is wrapped in :func:`write_refusals_recorded`
    completion  the statement reached a terminal, with the real status and wall-clock duration

The row lands in the ORG's tenant database (``query_audit_log`` lives in ``org_<id>``, created by
:func:`provisa.audit.query_log.init_audit_schema`) and the query text is encrypted (REQ-689).
"""

# Requirements: REQ-074, REQ-689, REQ-1386

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field, replace
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from provisa.audit.context import (
    AuditIdentity,
    current_answer,
    current_audit_identity,
    refusal_recorded_above,
)
from provisa.audit.level import query_log_on
from provisa.audit.start import open_start
from provisa.core.read_refusal import ReadRefused

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.audit.start import Start
    from provisa.compiler.stage2 import GovernanceContext
    from provisa.security.redaction import StatementLanguage
    from provisa.usage.delivery import Answer

log = logging.getLogger(__name__)

# The setting that turns the query audit log off (REQ-596, amended 2026-12-11).
QUERY_LOG_SETTING = "audit.query_log"


class AuditLogOff(ReadRefused):
    """A read of an ops report built on the query audit log while that log is off: it has no data,
    and an empty answer would read as real (REQ-596 / REQ-1386, amended 2026-12-11)."""

    code = "query.audit_log_off"

    def __init__(self, report: str) -> None:
        super().__init__(
            f"no data: audit log is off. The report {report} reads the query audit log, which "
            f"the setting {QUERY_LOG_SETTING} has turned off"
        )
        self.params = {"report": report, "setting": QUERY_LOG_SETTING}


def unlogged_reports() -> tuple[str, ...]:
    """The ops reports that read the query audit log for statements it records only while it is
    on. ``policy_denials`` reads only denials, which are logged whatever the setting, so its data
    is whole and it is answered. Read from the reports' SQL on the first call, which is the
    worker's warm-up's (REQ-2403), and held from then on."""
    from provisa.api.region_ops_views import ops_tables_reading

    return tuple(t for t in ops_tables_reading("query_audit_log") if t != "policy_denials")


def refuse_unlogged_reports(
    table_ids: "Iterable[int]", gov_ctx: "GovernanceContext", *, query_log: bool | None = None
) -> None:
    """Raise :class:`AuditLogOff` for a statement reading ``table_ids`` when it reads an ops report
    over the query audit log and that log is off. The setting is read only for a statement that
    reads such a report (``query_log``, when the caller has read it already)."""
    from provisa.compiler.naming import semantic_relation_names

    ids = set(table_ids)
    if not ids:
        return
    for report in unlogged_reports():
        if gov_ctx.table_map.get(semantic_relation_names("ops", report)[0]) in ids:
            if query_log is None:
                query_log = query_log_on()
            if not query_log:
                raise AuditLogOff(report)
            return


@dataclass
class PendingAudit:
    """A statement in flight — everything the row needs except its outcome."""

    user_id: str
    surface: str
    role_id: str
    query_text: str
    # The registered tables the statement touches — or a function that resolves them, called on
    # the audit writer's thread when resolving costs a parse the request thread should not pay.
    table_ids: "list[int] | Callable[[], tuple[int, ...]]"
    started: float
    # Provenance (provisa/audit/provenance.py), taken where the statement was governed: the model
    # stamp in force, and what was enforced — or a resolver the writer thread calls.
    model_stamp: int | None
    enforced: "dict[str, Any] | Callable[[], dict[str, Any]]"
    # The language ``query_text`` is written in: only SQL's literals are read when it is redacted.
    language: StatementLanguage = field(kw_only=True)
    # REQ-203: the statement was approved by a remembered answer of the approval service (its
    # plan's ``approval_remembered``; a GraphQL request's fields, noted on its RequestAudit).
    approval_remembered: bool = False
    # REQ-2410: what the record is of (``AuditRecord.kind``).
    kind: str = "query"
    # REQ-2410: at Guaranteed, the statement's start, committed before it runs
    # (``start.open_start``). None: it was opened at Best effort, or never runs.
    start: "Start | None" = field(default=None, repr=False)
    # REQ-1174: what the statement is answered with, where the record is opened.
    answer: "Answer | None" = field(default_factory=current_answer, repr=False, compare=False)


def _audited_text(
    identity: AuditIdentity, query_text: str, language: StatementLanguage
) -> tuple[str, StatementLanguage]:
    """The text a statement's row keeps, and its language: the SQL the client sent, where the
    surface bound one (``AuditIdentity.statement``), else ``query_text``."""
    if identity.statement is not None:
        return identity.statement, "sql"
    return query_text, language


def resolve_table_ids(tree: "exp.Expr", gov_ctx: "GovernanceContext") -> list[int]:
    """The registered_tables ids this statement reads, in first-reference order.

    ``Expr``, not ``Expression``: the tree handed here is whatever ``sqlglot.parse_one`` returned
    for the statement the pipeline is auditing — including the ``Block`` a multi-statement string
    parses into — and the walk below needs nothing but ``find_all``, which the base declares.

    ``gov_ctx.table_map`` is the same name→id resolution governance and the domain-access check
    use, keyed by both the semantic ``domain.table`` form and the bare name, so a reference that
    governance could resolve resolves here too. A reference it cannot resolve is not a registered
    table (a CTE alias, an engine-internal relation) and contributes no usage row.
    """
    import sqlglot.expressions as exp_mod

    from provisa.compiler.naming import table_id_of

    ids: list[int] = []
    for tbl in tree.find_all(exp_mod.Table):
        table_id = table_id_of(tbl, gov_ctx.table_map)
        if table_id is not None and table_id not in ids:
            ids.append(table_id)
    return ids


def begin_audit(
    query_text: str,
    role_id: str,
    tree: "exp.Expr",
    gov_ctx: "GovernanceContext",
    model_stamp: int | None,
    *,
    kept: dict[str, Any] | None = None,
) -> PendingAudit | None:
    """Open an audit record for a statement, or None when nothing user-initiated is running.

    An unbound identity means no acting principal — startup seeding, schema rebuild, a
    materialization refresh. Those are not user queries and are deliberately not audited; see
    :mod:`provisa.audit.context`.

    ``kept``: the memo of a kept governed plan whose statement ``tree`` and ``gov_ctx`` are
    (``pgwire.governed_plan``). The tables the statement reads and what was enforced on it are
    functions of those two alone, so they are derived once and kept there for every call the plan
    answers (REQ-1877); the record is handed its own list of the ids.
    """
    identity = current_audit_identity()
    if identity is None:
        # REQ-596: no row is ever appended without an acting principal; a report over the log
        # still says it has no data while the log is off. The setting is read first here, so a
        # statement with the log on pays no walk of its tree for it.
        if not query_log_on():
            refuse_unlogged_reports(resolve_table_ids(tree, gov_ctx), gov_ctx, query_log=False)
        return None
    table_ids, enforced = _audited_reads(tree, gov_ctx, kept)
    # REQ-596 / REQ-1386: every governed statement passes here, on every surface and on a kept or
    # cached plan, before it is answered: a report over the log, while the log is off, is refused.
    refuse_unlogged_reports(table_ids, gov_ctx)
    # The pipeline governs SQL alone (REQ-913): ``query_text`` is the statement it governed.
    text, language = _audited_text(identity, query_text, "sql")
    return open_start(
        PendingAudit(
            user_id=identity.user_id,
            surface=identity.surface,
            role_id=role_id,
            query_text=text,
            language=language,
            table_ids=list(table_ids),
            started=time.monotonic(),
            model_stamp=model_stamp,
            enforced=enforced,
        )
    )


def _audited_reads(
    tree: "exp.Expr", gov_ctx: "GovernanceContext", kept: dict[str, Any] | None
) -> tuple[list[int], dict[str, Any]]:
    """The tables ``tree`` reads and the summary of what ``gov_ctx`` enforced on it, from
    ``kept`` when it holds them (see :func:`begin_audit`)."""
    held = kept.get("audited_reads") if kept is not None else None
    if held is None:
        from provisa.audit.provenance import enforced_summary

        table_ids = resolve_table_ids(tree, gov_ctx)
        held = (table_ids, enforced_summary(gov_ctx, table_ids, tree))
        if kept is not None:
            kept["audited_reads"] = held
    return held


async def write_audit(
    pending: PendingAudit | None,
    status_code: int,
    state: Any = None,
    *,
    route: str | None = None,
    row_count: int | None = None,
    route_reason: str | None = None,
    sources: "Iterable[str]" = (),
    data_age: dict[str, Any] | None = None,
    answered_in: str | None = None,
    time_travel: str | None = None,
) -> None:
    """Record ``pending``'s row with its outcome. A None record is a statement with no acting
    principal (see :func:`begin_audit`) and writes nothing.

    Awaitable for its callers' sake; it does not wait on the database — see :func:`enqueue_audit`."""
    enqueue_audit(
        pending,
        status_code,
        state,
        route=route,
        row_count=row_count,
        route_reason=route_reason,
        sources=sources,
        data_age=data_age,
        answered_in=answered_in,
        time_travel=time_travel,
    )


def enqueue_audit(
    pending: PendingAudit | None,
    status_code: int,
    state: Any = None,
    *,
    route: str | None = None,
    row_count: int | None = None,
    route_reason: str | None = None,
    sources: "Iterable[str]" = (),
    data_age: dict[str, Any] | None = None,
    answered_in: str | None = None,
    time_travel: str | None = None,
) -> None:
    """Hand ``pending``'s finished row to the audit writer (:mod:`provisa.audit.writer`) and
    return: the INSERT, and the active-hour meter that rides the same seam (REQ-1454), happen on
    the writer's thread."""
    record = build_audit_record(
        pending,
        status_code,
        state,
        route=route,
        row_count=row_count,
        route_reason=route_reason,
        sources=sources,
        data_age=data_age,
        answered_in=answered_in,
        time_travel=time_travel,
    )
    if record is not None:
        from provisa.audit.writer import audit_writer

        audit_writer().enqueue(record)


def complete_audit_record(record: Any, started: float, status_code: int, row_count: int) -> None:
    """Enqueue a record built ahead of its statement's outcome (a streamed result's, built when
    the stream was opened) now that the drain has ended: its status, the rows delivered, and a
    duration and time that cover the delivery. Any thread may call this — everything the record
    needed from the request's context was resolved when it was built."""
    from datetime import datetime, timezone

    from provisa._encoders.audit import Event  # pyright: ignore[reportMissingModuleSource]
    from provisa.audit.writer import audit_writer

    duration_ms, ended = int((time.monotonic() - started) * 1000), datetime.now(timezone.utc)
    if status_code == 403:  # noqa: PLR2004 - HTTP Forbidden
        # REQ-2410: handed over whole, for a full queue holds a denial's caller and drops the rest.
        audit_writer().enqueue(
            replace(
                record,
                status_code=status_code,
                duration_ms=duration_ms,
                logged_at=ended,
                row_count=row_count,
            )
        )
        return
    audit_writer().enqueue(
        record,
        Event(
            user_id=record.user_id,
            status_code=status_code,
            duration_ms=duration_ms,
            logged_at=ended,
            trace_id=record.trace_id,
            row_count=row_count,
        ),
    )


def _with_acting_roles(pending: PendingAudit) -> Any:
    """``pending``'s enforced summary, naming every role a meta-role acted as (REQ-1620): the record
    shows exactly which rights the statement was made with. They are read off the role's own id:
    the model may hold the meta-role no longer, and its denial is what is being recorded."""
    from provisa.security.meta_role import is_meta_role_id, members_of

    if not is_meta_role_id(pending.role_id):
        return pending.enforced
    members = list(members_of(pending.role_id))
    enforced = pending.enforced
    if callable(enforced):
        resolve = enforced
        return lambda: {**resolve(), "acting_roles": members}
    return {**enforced, "acting_roles": members}


def _with_facts(
    enforced: "dict[str, Any] | Callable[[], dict[str, Any]]", remembered: bool
) -> "dict[str, Any] | Callable[[], dict[str, Any]]":
    """``enforced``, saying the approval was a remembered one when it was (REQ-203), and where the
    rows were sent on to when they were read for an export (``AuditIdentity.exported_to``)."""
    facts: dict[str, Any] = {"approval": "remembered"} if remembered else {}
    identity = current_audit_identity()
    if identity is not None and identity.exported_to is not None:
        facts["exported_to"] = identity.exported_to
    if not facts:
        return enforced
    if callable(enforced):
        resolve = enforced
        return lambda: {**resolve(), **facts}
    return {**enforced, **facts}


def build_audit_record(
    pending: PendingAudit | None,
    status_code: int,
    state: Any = None,
    *,
    route: str | None = None,
    row_count: int | None = None,
    route_reason: str | None = None,
    sources: "Iterable[str]" = (),
    data_age: dict[str, Any] | None = None,
    answered_in: str | None = None,
    time_travel: str | None = None,
) -> Any:
    """``pending``'s audit record, or None when there is no acting principal. Everything that
    depends on the request's context — the org, its tenant database, its encryption key, the UDF
    correlation id — is resolved HERE, on the request thread.

    The meter rides the record, after the ``pending is None`` guard, so it inherits the audit's
    definition of a user query exactly: no surface can execute governed SQL and bill nothing.

    REQ-2410: None too for a statement refused because its start could not be saved: it did not
    run, and its start, if the store holds one, has the refusal already (``start.Start.give_up``);
    a denial is recorded whatever became of its start. A statement that says it was served
    with its start never committed ran past every terminal's :func:`commit_start`; that is a defect
    of the terminal, and its answer is withheld."""
    if pending is None:
        return None
    if pending.start is not None and pending.start.id is None:
        if pending.start.refused and status_code != 403:  # noqa: PLR2004 - HTTP Forbidden
            return None
        if status_code == 200:  # noqa: PLR2004 - HTTP OK
            raise RuntimeError(
                "a statement was run without its start in the audit log, which Guaranteed "
                "requires: its terminal does not commit it (audit.start.commit_start)"
            )
    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]

    from datetime import datetime, timezone

    from provisa.audit.writer import AuditRecord
    from provisa.auth.role_grants import used_roles_of
    from provisa.core import commerce, process_region
    from provisa.core.environments import PROD
    from provisa.core.request_context import active_env, current_env, require_current_org
    from provisa.encryption.runtime import encryption_service
    from provisa.federation.replica_hot import count_scope
    from provisa.otel_compat import current_udf_correlation_id

    record_db = state.record_db
    if record_db is None:
        raise RuntimeError(
            "audit write has no record database — query_audit_log lives in the org's record "
            "in this region and the org runtime must be bound before a governed statement runs"
        )
    # The tenant IS the org (REQ-594): the bound `current_org` — the same resolution
    # AppState._active_runtime uses to pick the tenant_db this row is about to land in, so the recorded tenant always names the schema holding the row. The
    # meta-RLS ContextVar that used to be read here is set by nothing in production, so every
    # audit row carried a NULL tenant and every ops report showed a NULL tenant column.
    org_id = require_current_org()
    query_log = query_log_on()
    # REQ-2077 (amended 2026-12-21): with the query audit log off, a grant's use is recorded only
    # when a role sets inactivity_days, the one reader of those marks; otherwise the record marks
    # nothing and, with nothing else owed, is never queued (REQ-2403).
    marks_use = state.model_db is not None and (query_log or state.inactivity_rule)
    return AuditRecord(
        record_db=record_db,
        tenant_id=org_id,
        user_id=pending.user_id,
        role_id=pending.role_id,
        query_text=pending.query_text,
        language=pending.language,
        table_ids=(pending.table_ids if callable(pending.table_ids) else tuple(pending.table_ids)),
        source=pending.surface,
        status_code=status_code,
        duration_ms=int((time.monotonic() - pending.started) * 1000),
        logged_at=datetime.now(timezone.utc),
        # REQ-886: a row written under a UDF's minted session joins back to its trace.
        trace_id=current_udf_correlation_id(),
        encryption=encryption_service(),
        # The control plane holds the environment's stage and position, which the row records.
        # REQ-1454: the org's clock hour is marked active there for this statement. No control
        # plane (single-tenant / desktop) = no org registry, no subscription, nothing to meter;
        # no commercial plugin = metering is not configured (commerce.meter_op does nothing), so
        # the record owes no meter (REQ-2403: a feature not configured adds no per-request work).
        meter_pool=state.admin_db,
        metered=commerce.enabled(),
        meter_org=org_id,
        model_env=active_env(),
        # REQ-826: the statement's tables count toward Hot replication in this org environment.
        hot_counts=state.hot_counts,
        hot_scope=count_scope(org_id, current_env.get() or PROD),
        route=route,
        row_count=row_count,
        model_stamp=pending.model_stamp,
        enforced=_with_facts(_with_acting_roles(pending), pending.approval_remembered),
        route_reason=route_reason,
        sources=tuple(sources),
        data_age=data_age,
        # REQ-1922: the region whose data answered — this node's, unless the statement read only
        # what another region keeps, in place there (``answered_in``, from its residency).
        region=answered_in if answered_in is not None else process_region.region(),
        # REQ-1163: the time travel the statement read with (AsOf.key), None when it read now.
        time_travel=time_travel,
        # The model's tables as this statement ran under them: the names its row records.
        tables=state.tables,
        # REQ-2077: the role grants a served statement depended on are marked used.
        usage_db=state.model_db if marks_use else None,
        used_roles=used_roles_of(pending.role_id, pending.table_ids, state) if marks_use else None,
        # REQ-596: off, the record appends no row unless it is a denial (AuditRecord.appends_row).
        query_log=query_log,
        kind=pending.kind,
        start_id=None if pending.start is None else pending.start.id,
        answer=pending.answer,
    )


async def write_denial(
    query_text: str,
    role_id: str,
    tree: "exp.Expr | None",
    gov_ctx: "GovernanceContext | None",
    state: Any = None,
    *,
    named: Sequence[int] = (),
    # The pipeline's statements are SQL (REQ-913); a surface that refuses a statement of its own
    # language before translating it (Cypher's hops) names that language.
    language: StatementLanguage = "sql",
    approval_remembered: bool = False,
) -> None:
    """Record a governance refusal (403) — what ``policy_denials`` reports on.

    The tree/context are absent when the statement was refused before governance could resolve
    anything (an unknown role); the row then carries no table ids, which is the truth about a
    statement that never resolved a table. ``named``: the tables a statement refused before it
    had a tree names (a Cypher hop to a table the role is served no column of).
    """
    from provisa.pgwire.statement_shape import proving

    identity = current_audit_identity()
    if identity is None:
        return
    if proving():
        # REQ-1877: the statement refused is a shape's proof, which no caller sent; the caller's own
        # is governed next, and its refusal is the one recorded.
        return
    table_ids = list(named)
    if tree is not None and gov_ctx is not None:
        table_ids = resolve_table_ids(tree, gov_ctx)
    if refusal_recorded_above(table_ids):
        # One refusal is one row: the statement this is a step of, or the request it is part of
        # (``/data/graphql``), records it on its own row as a 403.
        return
    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]
    text, language = _audited_text(identity, query_text, language)
    await write_audit(
        PendingAudit(
            user_id=identity.user_id,
            surface=identity.surface,
            role_id=role_id,
            query_text=text,
            language=language,
            table_ids=table_ids,
            started=time.monotonic(),
            model_stamp=state.model_stamp,
            # A refused statement had nothing enforced on its rows: it was given none.
            enforced={},
            # REQ-203: refused by a remembered answer of the approval service.
            approval_remembered=approval_remembered,
            kind="denial",
        ),
        403,
        state,
    )


@contextmanager
def write_refusals_recorded(
    query_text: str,
    role_id: str,
    tree: "exp.Expr",
    gov_ctx: "GovernanceContext | None",
    state: Any,
) -> Iterator[None]:
    """Record the refusal of the write ``tree`` that leaves the block, as a refused read's is
    (:func:`write_denial`). Every refusal of what a role may write is a ``PermissionError``; a
    write its table's source cannot take is none, whatever the role holds, and is not recorded as
    one. A read is not recorded here: its refusals are recorded where they are found, except the
    one a write shares a stage with, a table outside the selected domains (REQ-2253).

    Not put round a stage that records its own refusals (the approval hook's, the validator's):
    one refusal is one row."""
    from provisa.compiler.write_admission import is_write
    from provisa.pgwire.statement_shape import now
    from provisa.security.selected_domains import OutsideSelectedDomains

    try:
        yield
    except PermissionError as refused:
        if isinstance(refused, OutsideSelectedDomains) or is_write(tree):  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
            # The record is handed to the audit writer: nothing in it waits, on a loop or off one.
            now(write_denial(query_text, role_id, tree, gov_ctx, state))
        raise


def failed_status(exc: BaseException) -> int:
    """The status a statement that ended with ``exc`` while it ran is recorded with: a ceiling of
    its tier is the tier's refusal (402, REQ-1044), a ``PermissionError`` a refusal (403,
    REQ-1386), and anything else the server's failure (500)."""
    if getattr(exc, "status_code", None) == 402:  # noqa: PLR2004 - HTTP Payment Required
        return 402
    if isinstance(exc, PermissionError):
        return 403
    return 500


def outcome_recorded_above(pending: PendingAudit, status_code: int) -> bool:
    """Whether a statement's refusal (403) is recorded by the record above it, not on its own row
    (:func:`provisa.audit.context.refusal_recorded_above`). A statement whose start is in the log
    (REQ-2410) writes its outcome whatever is above it."""
    if status_code != 403 or pending.start is not None:  # noqa: PLR2004 - HTTP Forbidden
        return False
    tables = () if callable(pending.table_ids) else pending.table_ids
    return refusal_recorded_above(tables)
