# Copyright (c) 2026 Kenneth Stott
# Canary: 6f0f3c1e-5b2d-4c8e-9a47-2d1e8b7c4a90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: each domain's library documents and sections, as tables that domain owns.

The library's system tables are ``meta.library_documents`` and ``meta.library_sections`` (a
section is a document's passages under one heading, or on one page when it has none, as a
citation names one). Each data domain a kept document relates to -- a domain its document domains
name, every data domain for a whole-org (``*``) document -- has a documents table and a sections
table of its own: materialized views of the derived source registered in that domain, defined
over the system tables and filled by Provisa's materialized view machinery. A reader reads them as
ordinary tables of the domain: only the domain's rights, masks and row rules apply, and nothing is
carried from the system tables (``mv.view_read``: an owned view is read from its stored table
alone, its definition judged for no reader).

* :func:`sync` -- the registrations: a documents and a sections table for each domain a kept
  document relates to, the sections table's body tagged ``natural_language``; True when it added
  one (a schema build then serves the change). A domain
  whose last document leaves keeps its tables, empty, with its stewards' grant, masks and row
  rules.
* :func:`first_builds` -- the one full build of a table, run once, when it is first created: each
  build's after-answer pass builds every owned table not built yet, from every document of its
  domain. Nothing rebuilds a built table whole: its build has no refresh cadence
  (:data:`REFRESH_SIGNAL`).
* :func:`refresh_document` -- the one refresh entry point, keyed by document id: in each domain
  of the union of the document's domains before and after a change, that document's rows are
  deleted, and in each domain it relates to after the change they are written again from the
  system tables. No other document's rows are touched. A domain that gains its first document
  has no tables yet: its registration follows the schema build :func:`sync` asks for, and its
  first build (which holds every document of the domain) that build's pass.
"""

# Requirements: REQ-2282

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlglot import exp

from provisa.compiler.naming import library_table_alias
from provisa.compiler.sql_literals import literal_expr
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.view_builds import view_build_id

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.mv.models import MVDefinition

log = logging.getLogger(__name__)

#: A whole-org document's domain (``library.check_domains``).
WHOLE_ORG = "*"
#: The schema a view of the derived source is registered under (``config_loader``).
VIEW_SCHEMA = "views"
#: The kinds of table each related domain owns; its model name is ``naming.library_table_alias``.
DOCUMENTS = "library_documents"
SECTIONS = "library_sections"
#: A kept document is in its domains' tables; a proposed one waits for a steward.
_KEPT = "kept"
#: An owned view is never rebuilt on a cadence: its one full build is its first, when its table
#: is created (:func:`first_builds`), and after that every change to a document refreshes that
#: document's rows alone (:func:`refresh_document`). Its build is registered under the data-less
#: trigger signal (``core.change_signal.TRIGGER_SIGNALS``), which the event loop gives no poll job.
REFRESH_SIGNAL = "signal"

#: Each table's columns, with their registered types, in the order a row is written.
DOCUMENT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("id", "integer"),
    ("title", "varchar"),
    ("source", "varchar"),
    ("source_kind", "varchar"),
    ("added_by", "varchar"),
    ("added_at", "timestamp"),
    ("refreshed_at", "timestamp"),
)
SECTION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("id", "varchar"),
    ("document_id", "integer"),
    ("ordinal", "integer"),
    ("heading", "varchar"),
    ("page", "integer"),
    ("body", "varchar"),
    # Work on a section's text (its embedding, its entity scan) is keyed by this and done once
    # per content, however many domains hold a copy.
    ("content_sha256", "varchar"),
    # REQ-2389: the headings over the section, outermost first, its own last; the section above it
    # and the ones before and after it in its document, each by its id.
    ("heading_path", "varchar"),
    ("parent_id", "varchar"),
    ("previous_id", "varchar"),
    ("next_id", "varchar"),
)
#: A sections table's prose column, and the system tag the system puts on it there: each domain's
#: sections are scanned for entities by the same rule as any prose column (REQ-2282, amended
#: 2026-12-01).
SECTION_BODY = "body"
SECTION_BODY_TAG = "natural_language"
_DESCRIPTIONS = {
    DOCUMENTS: "The reference library's kept documents related to this domain",
    SECTIONS: "The sections of the reference library's documents related to this domain: each "
    "document's text under one heading, or on one page when it has none",
}


def _slug(domain_id: str) -> str:
    """``domain_id`` as part of a table name: its letters, digits and underscores, with a digest
    of the whole id, so two domains never share a table."""
    plain = re.sub(
        r"[^a-z0-9_]", "_", domain_id.lower()
    )  # naming-ok: stored name; the alias is the client name
    return f"{plain}_{hashlib.sha256(domain_id.encode()).hexdigest()[:8]}"


def table_name(kind: str, domain_id: str) -> str:
    """The stored name of domain ``domain_id``'s ``kind`` table (:data:`DOCUMENTS` or
    :data:`SECTIONS`): unique in the environment, as a view's build is named for it."""
    return f"{kind}__{_slug(domain_id)}"  # naming-ok: stored name; the alias is the client name


def _col(alias: str, name: str) -> exp.Column:
    return exp.column(name, table=alias)


def _in_domain(alias: str, domain_id: str) -> exp.Paren:
    """Whether the document ``alias`` relates to ``domain_id``: its domains name it, or the
    whole org. A tree (REQ-913): each domain a literal node."""

    def names(domain: str) -> exp.GT:
        found = exp.StrPosition(
            this=_col(alias, "read_document_domains"), substr=exp.Literal.string(f"|{domain}|")
        )
        return exp.GT(this=found, expression=exp.Literal.number(0))

    return exp.Paren(this=exp.Or(this=names(domain_id), expression=names(WHOLE_ORG)))


def _meta(name: str, alias: str) -> exp.Table:
    """The system table ``meta.<name>`` under ``alias``."""
    return exp.Table(
        this=exp.to_identifier(name),
        db=exp.to_identifier("meta"),
        alias=exp.TableAlias(this=exp.to_identifier(alias)),
    )


def view_tree(kind: str, domain_id: str) -> exp.Select:
    """The definition of domain ``domain_id``'s ``kind`` table, over the system tables, as a tree
    (REQ-913)."""
    kept = exp.EQ(this=_col("d", "status"), expression=exp.Literal.string(_KEPT))
    where = exp.Where(this=exp.And(this=kept, expression=_in_domain("d", domain_id)))
    if kind == DOCUMENTS:
        return exp.Select(
            expressions=[_col("d", c) for c, _ in DOCUMENT_COLUMNS],
            from_=exp.From(this=_meta("library_documents", "d")),
            where=where,
        )
    if kind == SECTIONS:
        joined = exp.Join(
            this=_meta("library_documents", "d"),
            on=exp.EQ(this=_col("d", "id"), expression=_col("s", "document_id")),
        )
        return exp.Select(
            expressions=[_col("s", c) for c, _ in SECTION_COLUMNS],
            from_=exp.From(this=_meta("library_sections", "s")),
            joins=[joined],
            where=where,
        )
    raise ValueError(f"no library table {kind!r}")


def view_sql(kind: str, domain_id: str) -> str:
    """The definition of domain ``domain_id``'s ``kind`` table as its registration holds it: the
    tree (:func:`view_tree`) rendered once in PostgreSQL, the model's dialect."""
    return view_tree(kind, domain_id).sql(dialect="postgres")


def owned_kind(row: dict) -> str | None:
    """The kind of library table ``row`` (a registered table) is, when it is one a domain owns:
    of the derived source, in its domain, under its name, with its definition. None for every
    other table, a person's view of the same name among them."""
    if row.get("source_id") != DERIVED_SOURCE_ID or row.get("schema_name") != VIEW_SCHEMA:
        return None
    domain_id: str = row["domain_id"]  # registered_tables.domain_id is NOT NULL
    held = (row.get("view_sql") or "").rstrip().rstrip(";")
    for kind in (DOCUMENTS, SECTIONS):
        if row.get("table_name") == table_name(kind, domain_id) and held == view_sql(
            kind, domain_id
        ):
            return kind
    return None


def reached(domains: Iterable[str], data_domains: Collection[str]) -> set[str]:
    """The data domains a document of ``domains`` relates to: those it names, or every one for a
    whole-org document."""
    named = set(domains)
    if WHOLE_ORG in named:
        return set(data_domains)
    return named & set(data_domains)


# -- the registrations --------------------------------------------------------------------------


async def _data_domains(conn: "Connection") -> set[str]:
    from provisa.core.schema_org import domains
    from provisa.security.rights import SYSTEM_DOMAINS

    rows = (await conn.execute_core(select(domains.c.id).where(domains.c.retired.is_(False)))).all()
    return {r.id for r in rows} - set(SYSTEM_DOMAINS)


async def _kept_document_domains(conn: "Connection") -> list[set[str]]:
    """Each kept document's domains."""
    from provisa.core.schema_org import reference_document_domains as dd
    from provisa.core.schema_org import reference_documents as docs

    rows = (
        await conn.execute_core(
            select(dd.c.document_id, dd.c.domain_id)
            .join(docs, docs.c.id == dd.c.document_id)
            .where(docs.c.status == _KEPT)
        )
    ).all()
    by_document: dict[int, set[str]] = {}
    for r in rows:
        by_document.setdefault(r.document_id, set()).add(r.domain_id)
    return list(by_document.values())


async def domains_needing_tables(conn: "Connection") -> set[str]:
    """Every data domain a kept document relates to."""
    data = await _data_domains(conn)
    out: set[str] = set()
    for named in await _kept_document_domains(conn):
        out |= reached(named, data)
    return out


async def registered(conn: "Connection") -> dict[tuple[str, str], int]:
    """The owned library tables registered now: (kind, domain) to table id."""
    from provisa.core.schema_org import registered_tables as rt

    rows = (
        await conn.execute_core(
            select(
                rt.c.id,
                rt.c.source_id,
                rt.c.schema_name,
                rt.c.table_name,
                rt.c.domain_id,
                rt.c.view_sql,
            ).where(rt.c.source_id == DERIVED_SOURCE_ID, rt.c.schema_name == VIEW_SCHEMA)
        )
    ).all()
    out: dict[tuple[str, str], int] = {}
    for r in rows:
        kind = owned_kind(dict(r._mapping))
        if kind is not None:
            out[(kind, r.domain_id)] = r.id
    return out


def _table(kind: str, domain_id: str) -> Any:
    """The registration of domain ``domain_id``'s ``kind`` table. Its columns are granted to the
    org's default read roles, as any registration's are (REQ-2365); a steward changes the grant,
    masks and row rules as on any table of the domain."""
    from provisa.core.models import Column, Table
    from provisa.security.default_grant import default_read_roles

    columns = DOCUMENT_COLUMNS if kind == DOCUMENTS else SECTION_COLUMNS
    return Table(
        source_id=DERIVED_SOURCE_ID,
        domain_id=domain_id,
        schema_name=VIEW_SCHEMA,
        table_name=table_name(kind, domain_id),
        alias=library_table_alias(kind, domain_id),
        description=_DESCRIPTIONS[kind],
        columns=[
            Column(
                name=name,
                data_type=data_type,
                visible_to=default_read_roles(),
                is_primary_key=name == "id",
            )
            for name, data_type in columns
        ],
        view_sql=view_sql(kind, domain_id),
        materialize=True,
    )


async def sync(conn: "Connection") -> bool:
    """Register a documents and a sections table for each domain a kept document relates to. A
    table already registered is left as it is, and stays registered when the domain's last
    document leaves it: emptied, it keeps the grant, masks and row rules its stewards gave it.
    Each is recorded as generated, by its kind (REQ-1443, amended 2026-12-23), one registered
    before the record was kept included. One whose definition is not the one generated now, as a
    configuration file or another environment's model may bring, is given it (:func:`regenerate`).
    True when a registration, a record or a definition was written."""
    from provisa.core.repositories import table as table_repo

    wanted = await domains_needing_tables(conn)
    changed = bool(await regenerate(conn))
    held = await registered(conn)
    recorded = await _recorded_generated(conn, held.values())
    for (kind, _), table_id in sorted(held.items()):
        if table_id not in recorded:
            await table_repo.record_generated_kind(conn, table_id, kind)
            changed = True
    for domain_id in sorted(wanted):
        for kind in (DOCUMENTS, SECTIONS):
            if (kind, domain_id) not in held:
                table_id = await table_repo.upsert(conn, _table(kind, domain_id))
                if table_id is None:
                    raise RuntimeError(f"domain {domain_id}'s {kind} table was not registered")
                await table_repo.record_generated_kind(conn, table_id, kind)
                if kind == SECTIONS:
                    await _tag_body(conn, table_id)
                changed = True
    return changed


def written_again(kind: str, name: str, domain_id: str) -> bool:
    """Whether :func:`regenerate` writes the definition of table ``name`` of ``domain_id``, recorded
    as of ``kind``. A table is named for its domain: one of another name is a definition for
    another domain."""
    return kind in (DOCUMENTS, SECTIONS) and name == table_name(kind, domain_id)


async def regenerate(conn: "Connection") -> list[str]:
    """REQ-2281 (amended 2026-12-29, A GENERATED VIEW'S SQL IS NOT EDITED): write the definition of
    each table recorded as the library's again where it differs, and nothing else of it: its
    grants, masks and row rules are its stewards', and a removed one stays removed. A person's view
    carries no such record. Returns the names of those written."""
    from provisa.core.repositories import table as table_repo
    from provisa.core.repositories.glossary import table_label
    from provisa.core.schema_org import registered_tables as rt

    rows = (
        await conn.execute_core(
            select(
                rt.c.id,
                rt.c.domain_id,
                rt.c.table_name,
                rt.c.alias,
                rt.c.view_sql,
                rt.c.generated_kind,
            )
            .where(rt.c.generated_kind.in_((DOCUMENTS, SECTIONS)))
            .order_by(rt.c.id)
        )
    ).all()
    written: list[str] = []
    for row in rows:
        if not written_again(row.generated_kind, row.table_name, row.domain_id):
            continue
        sql = view_sql(row.generated_kind, row.domain_id)
        if row.view_sql != sql:
            await table_repo.update_values(conn, row.id, {"view_sql": sql})
            written.append(table_label(row.domain_id, row.table_name, row.alias))
    return written


async def _recorded_generated(conn: "Connection", table_ids: Collection[int]) -> set[int]:
    """Those of ``table_ids`` recorded as generated (``registered_tables.generated_kind``)."""
    from provisa.core.schema_org import registered_tables as rt

    rows = (
        await conn.execute_core(
            select(rt.c.id).where(rt.c.id.in_(sorted(table_ids)), rt.c.generated_kind.is_not(None))
        )
    ).all()
    return {r.id for r in rows}


async def _tag_body(conn: "Connection", table_id: int) -> None:
    """Put :data:`SECTION_BODY_TAG` on a new sections table's body column (REQ-2282, amended
    2026-12-01: applied by the system). A steward may remove it as any tag."""
    from provisa.core.models import TagAssignment
    from provisa.core.repositories import tag as tag_repo

    await tag_repo.assign(
        conn,
        TagAssignment(
            tag_id=SECTION_BODY_TAG,
            object_type="column",
            table_id=table_id,
            column_name=SECTION_BODY,
        ),
    )


# -- the refresh of one document -----------------------------------------------------------------


@dataclass(frozen=True)
class DocumentRows:
    """What one document's rows in a domain's tables are, read from the system tables."""

    document: tuple[Any, ...] | None  # None: not kept, or removed
    sections: tuple[tuple[Any, ...], ...]


@dataclass(frozen=True)
class Step:
    """One domain's part of a document's refresh: its rows deleted, and written again when the
    document relates to the domain after the change."""

    domain_id: str
    write: bool


def plan(
    before: Iterable[str], after: Iterable[str], kept: bool, data_domains: Collection[str]
) -> list[Step]:
    """The steps of a document's refresh: each data domain of the union of its domains
    ``before`` and ``after`` the change, written again where it relates to it after (a kept
    document only)."""
    now = reached(after, data_domains) if kept else set()
    touched = reached([*before, *after], data_domains)
    return [Step(d, d in now) for d in sorted(touched)]


def statements(
    target: exp.Table, kind: str, document_id: int, rows: DocumentRows
) -> list[exp.Expr]:
    """The statements refreshing document ``document_id``'s rows in the stored table ``target``
    of a ``kind`` table: its rows deleted, then written. Built as trees (REQ-913): each value a
    literal node, so the store lowers them with no text read."""
    key = "id" if kind == DOCUMENTS else "document_id"
    out: list[exp.Expr] = [
        exp.Delete(this=target.copy()).where(
            exp.EQ(this=exp.column(key), expression=exp.Literal.number(int(document_id)))
        )
    ]
    if kind == DOCUMENTS:
        columns, written = DOCUMENT_COLUMNS, [rows.document] if rows.document is not None else []
    else:
        columns, written = SECTION_COLUMNS, list(rows.sections) if rows.document is not None else []
    if written:
        into = exp.Schema(
            this=target.copy(), expressions=[exp.to_identifier(c) for c, _ in columns]
        )
        values = exp.Values(
            expressions=[exp.Tuple(expressions=[literal_expr(v) for v in row]) for row in written]
        )
        out.append(exp.Insert(this=into, expression=values))
    return out


async def _document_domains(conn: "Connection", document_id: int) -> set[str]:
    from provisa.core.schema_org import reference_document_domains as dd

    rows = (
        await conn.execute_core(select(dd.c.domain_id).where(dd.c.document_id == document_id))
    ).all()
    return {r.domain_id for r in rows}


async def document_domains(conn: "Connection", document_id: int) -> set[str]:
    """Document ``document_id``'s domains now: what a caller holds as its domains before a
    change, for :func:`refresh_document`."""
    return await _document_domains(conn, document_id)


def _rows_trees(document_id: int) -> tuple[exp.Select, exp.Select]:
    """The reads of document ``document_id``'s row and its sections from the system tables' views
    in the control plane, as trees (REQ-913)."""
    key = exp.Literal.number(int(document_id))
    document = exp.Select(
        expressions=[exp.column(c) for c, _ in DOCUMENT_COLUMNS] + [exp.column("status")],
        from_=exp.From(this=exp.table_("library_documents")),
        where=exp.Where(this=exp.EQ(this=exp.column("id"), expression=key)),
    )
    sections = exp.Select(
        expressions=[exp.column(c) for c, _ in SECTION_COLUMNS],
        from_=exp.From(this=exp.table_("library_sections")),
        where=exp.Where(this=exp.EQ(this=exp.column("document_id"), expression=key.copy())),
        order=exp.Order(expressions=[exp.Ordered(this=exp.column("ordinal"))]),
    )
    return document, sections


async def _rows(conn: "Connection", document_id: int) -> DocumentRows:
    """The document's rows, as the system tables hold them (the views its tables' definitions
    read): none when it is not kept or is gone."""
    from provisa.reference_library.store import control_plane_statement

    document, sections_read = _rows_trees(document_id)
    found = (await conn.execute_core(control_plane_statement(document))).first()
    if found is None or found.status != _KEPT:
        return DocumentRows(None, ())
    sections = (await conn.execute_core(control_plane_statement(sections_read))).all()
    return DocumentRows(tuple(found)[: len(DOCUMENT_COLUMNS)], tuple(tuple(s) for s in sections))


class OwnedStore:
    """The stored tables of the owned views, written as the system: through the store broker for
    an embedded DuckDB-file store (REQ-1901), else as the engine's SQL."""

    def __init__(self, engine: Any, purpose: str) -> None:
        from provisa.mv.refresh import _mv_store_broker

        self._engine = engine
        self._broker = _mv_store_broker(engine)
        self._purpose = purpose

    async def built(self, mv: "MVDefinition") -> bool:
        """Whether ``mv``'s stored table is there with the columns its rows are written in. One
        its definition has outgrown is not: its first build makes it again."""
        from provisa.mv.refresh import _target_columns

        # Its build is named for its table (:func:`table_name`).
        sections = (mv.view_table or "").startswith(f"{SECTIONS}__")
        columns = SECTION_COLUMNS if sections else DOCUMENT_COLUMNS
        held = await _target_columns(self._engine, mv, self._purpose)
        # A store that folds names to upper case lists them so.
        return held is not None and {c for c, _ in columns} <= {h.lower() for h in held}

    async def run(self, statement: exp.Expr) -> None:
        """``statement``, a PostgreSQL-dialect tree (:func:`statements`), lowered and run with no
        text read (REQ-913)."""
        if self._broker is not None:
            import asyncio

            from provisa.transpiler.transpile import transpile

            duck = transpile(statement, "duckdb", generated=False)
            await asyncio.to_thread(self._broker.execute, duck)
            return
        from provisa.federation.execution_auth import run_as_system

        await run_as_system(self._engine, self._engine.engine_physical(statement), self._purpose)


async def apply(
    conn: "Connection",
    document_id: int,
    before: Iterable[str],
    *,
    builds: Any,
    store: Any,
) -> list[Step]:
    """Refresh document ``document_id``'s rows in its domains' tables, from its domains
    ``before`` the change and as they are now. ``builds(kind, domain)`` gives the build of a
    domain's table, None while it is not registered; ``store`` writes the stored tables. A
    table not built yet is left to its first build, which reads every document of its domain."""
    after = await _document_domains(conn, document_id)
    rows = await _rows(conn, document_id)
    steps = plan(before, after, rows.document is not None, await _data_domains(conn))
    for step in steps:
        for kind in (DOCUMENTS, SECTIONS):
            mv = builds(kind, step.domain_id)
            if mv is None or not await store.built(mv):
                continue
            written = rows if step.write else DocumentRows(None, ())
            for statement in statements(mv.stored_table(), kind, document_id, written):
                await store.run(statement)
    return steps


def owned_builds(state: Any) -> list["MVDefinition"]:
    """The builds of the owned tables the runtime serves (``state.owned_view_reads``, keyed
    ``<schema>.<table>``), each registered with its view (``app_rebuild``)."""
    out = []
    for key in sorted(state.owned_view_reads):
        schema, table = key.split(".", 1)
        mv = state.mv_registry.get(view_build_id(schema, table))
        assert mv is not None, f"owned table {key} is served with no build registered"
        out.append(mv)
    return out


async def first_builds(state: Any) -> list[str]:
    """REQ-2282: the one full build of each owned table, when it is first created: every owned
    table the runtime serves that is not both stored and recorded as built is built from every
    document of its domain. A built table is left as it is, and its build registered fresh when
    this runtime did not run it (an earlier process did, or it was carried in with its rows): no
    cadence would ever build it again to say so. Returns the ids of the builds run.

    An entity view is an owned read as well (REQ-2281), but not a library table: its first build
    is the entity machinery's, on a background worker (``entities.views.start_first_builds``),
    since this runs in a build's after-answer pass, a boot's included, which /health waits on."""
    from provisa.mv.coordination import fresh_builds
    from provisa.mv.refresh import refresh_mv

    owned = [mv for mv in owned_builds(state) if mv.entity_view is None]
    if not owned:
        return []
    store = OwnedStore(state.federation_engine, "library domain tables first build")
    recorded = await fresh_builds(state.tenant_db, [mv.id for mv in owned])
    ran: list[str] = []
    for mv in owned:
        if mv.id in recorded and await store.built(mv):
            if mv.last_refresh_at is None:
                state.mv_registry.restore(mv.id, recorded[mv.id])
            continue
        # refresh_mv records a failed build on the view itself (its last error), as on the
        # scheduler; the next build's pass tries again, as the table is still not built.
        await refresh_mv(
            state.federation_engine,
            mv,
            state.mv_registry,
            store=state.model_db,
            ledger=state.tenant_db,
        )
        ran.append(mv.id)
    return ran


async def refresh_document(document_id: int, before: Iterable[str]) -> None:
    """REQ-2282: the one refresh of a document's rows in its domains' tables, after an upload,
    a content refresh, an edit or a change of its domains (``before``: its domains before it).
    Registrations follow first (:func:`sync`); when they changed, the schema is built again to
    serve them, and that build's pass gives a new table its first build (:func:`first_builds`)."""
    from provisa.api.app import _rebuild_schemas, state

    assert state.model_db is not None, "the library is the environment's model store"
    async with state.model_db.acquire() as conn:
        async with conn.transaction():
            changed = await sync(conn)
        await apply(
            conn,
            document_id,
            before,
            builds=lambda kind, domain: state.mv_registry.get(
                view_build_id(VIEW_SCHEMA, table_name(kind, domain))
            ),
            store=OwnedStore(state.federation_engine, f"library document {document_id} refresh"),
        )
    if changed:
        await _rebuild_schemas()
