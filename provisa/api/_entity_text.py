# Copyright (c) 2026 Kenneth Stott
# Canary: 0c0a8b9e-0d7e-4f0f-9b8a-5b7f1c2c6e31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282: entities found in text, in the runtime.

* :func:`scan_cycle` -- one cycle of the rotating scanner on the bound org environment: the
  pattern list rebuilt, then the tagged text columns worked through at the org's budget.
* :func:`scan_now` -- the items of one table (or one column) scanned at once, outside the budget.
* :func:`status` -- the scanner's one status line.
* :func:`register_scan_job` -- the cycle on the views' scheduler, as the entity refresh is.

Texts are read on the serving engine as the system; mentions are written to the source domain's
link table in the entities store (``_entity_tables.entity_store``); found values and edges to the
model store. The statistical model runs on the Provisa server; a paired remote worker is the
other placement of the same :class:`~provisa.entities.text.matcher.Detector`, and is not built.
"""

# Requirements: REQ-2282

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from provisa.api._entity_tables import held
from provisa.api.engine_error_names import client_value
from provisa.entities.text.matcher import Detected, Mention, TextScanUnavailable
from provisa.entities.text.mentions import TextRow
from provisa.entities.text.ner import REMOTE, Proposal, TextScanSettings
from provisa.entities.text.scanner import TextBook, content_key
from provisa.entities.text.scope import SECTION_CONTENT_KEY, SECTION_ID, ScanTarget

if TYPE_CHECKING:
    from provisa.core.database import Connection
    from provisa.entities.text.patterns import PatternList

_BOOKS: dict[tuple[str, str], TextBook] = {}
#: One scan of an org environment at a time in this process: the scheduler's cycle and a
#: steward's scan on demand run on different event loops, so the lock is a thread lock
#: (``_entity_tables.held``).
_LOCKS: dict[tuple[str, str], threading.Lock] = {}


def _bound() -> tuple[str, str]:
    from provisa.core.request_context import active_env, require_current_org

    return require_current_org(), active_env()


def text_book() -> TextBook:
    """The bound org environment's scan record."""
    return _BOOKS.setdefault(_bound(), TextBook())


def _state() -> Any:
    from provisa.api.app import state

    assert state.model_db is not None, "an org's text scan reads its model"
    return state


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# -- what a cycle reads ---------------------------------------------------------------------------


async def load_settings(conn: "Connection") -> TextScanSettings:
    """The org's ``text_scan`` setting, checked against its entities."""
    from sqlalchemy import select

    from provisa.core.schema_org import org_settings
    from provisa.entities import store
    from provisa.entities.text import type_entities
    from provisa.entities.text.ner import SETTINGS_KEY, parse_settings

    row = (
        await conn.execute_core(
            select(org_settings.c.value).where(org_settings.c.key == SETTINGS_KEY)
        )
    ).fetchone()
    names = [e["name"] for e in await store.list_entities(conn)]
    settings = parse_settings(None if row is None else row.value, names)
    against = {name for s in settings.types.values() for name in s.resolve_against}
    listed = [await store.entity_for_build(conn, name) for name in sorted(against)]
    return replace(
        settings,
        open=frozenset(e.name for e in listed if not e.mints_from_canonical),
        own=await type_entities.in_service(conn),
    )


async def _hub_rows(
    state: Any, name: str
) -> tuple[tuple[tuple[str, str, str], ...], tuple[tuple[str, str], ...]]:
    """An entity's in-service hub rows (hub key, normalized name, display name) and every name
    they hold (hub key, normalized name: each name observation of its values table)."""
    from provisa.api._entity_tables import entity_store
    from provisa.entities.served import hub_table, values_table
    from provisa.entities.sql_tree import (
        and_all,
        boolean,
        c,
        eq,
        is_not_null,
        lit,
        select,
        table_as,
    )

    writer = entity_store(state, f"text patterns of {name}")
    hub = hub_table(name)
    if not await writer.exists(hub):
        return (), ()
    # A hub row's normalized name and display name (REQ-2281, amended 2026-12-01); a row with no
    # name grounding linked to it has none and is no pattern.
    hub_node = writer.node(hub)
    rows = await writer.read(
        select(
            [c("hub_key"), c("norm_name"), c("display_name")],
            hub_node.copy(),
            where=and_all([eq(c("retired"), boolean(False)), eq(c("excluded"), boolean(False))]),
        )
    )
    listed = tuple((str(k), str(c), str(d)) for k, c, d in rows if c is not None)
    # REQ-2282 (amended 2026-12-01): every name a hub row holds is a pattern, not only its
    # norm_name and display_name. The values table holds them normalized by the name rules; the
    # build writes it in the same step as the hub (build.Resolution: _hub, then _values).
    values = values_table(name)
    names = await writer.read(
        select(
            [c("v.hub_key"), c("v.value")],
            table_as(writer.node(values), "v"),
            joins=[(table_as(hub_node, "h"), eq(c("h.hub_key"), c("v.hub_key")))],
            where=and_all(
                [
                    eq(c("v.role"), lit("name")),
                    is_not_null(c("v.value")),
                    eq(c("h.retired"), boolean(False)),
                    eq(c("h.excluded"), boolean(False)),
                ]
            ),
            # REQ-2281 (amended 2026-12-14): a name is held once per column it was read from.
            distinct=True,
        )
    )
    return listed, tuple((str(k), str(v)) for k, v in names)


async def _identifiers(state: Any, name: str) -> tuple[tuple[str, str, str], ...]:
    """REQ-2282: the identifiers entity ``name``'s in-service hub rows hold: hub key, kind, value."""
    from provisa.api._entity_tables import entity_store
    from provisa.entities.served import hub_table, values_table
    from provisa.entities.sql_tree import (
        and_all,
        boolean,
        c,
        eq,
        is_not_null,
        lit,
        select,
        table_as,
    )

    writer = entity_store(state, f"text identifiers of {name}")
    hub = hub_table(name)
    if not await writer.exists(hub):
        return ()
    rows = await writer.read(
        select(
            [c("v.hub_key"), c("v.key_space"), c("v.value")],
            table_as(writer.node(values_table(name)), "v"),
            joins=[(table_as(writer.node(hub), "h"), eq(c("h.hub_key"), c("v.hub_key")))],
            where=and_all(
                [
                    eq(c("v.role"), lit("identifier")),
                    is_not_null(c("v.value")),
                    eq(c("h.retired"), boolean(False)),
                    eq(c("h.excluded"), boolean(False)),
                ]
            ),
            distinct=True,
        )
    )
    return tuple((str(key), str(kind), str(value)) for key, kind, value in rows)


async def _guessed(state: Any, conn: "Connection", name: str) -> frozenset[str]:
    """REQ-2282 (amended 2026-12-27, SCANNING): the normalized names entity ``name`` holds only
    because a scan added them: no steward decided one, and no source but the text holds it."""
    from provisa.api._entity_tables import entity_store
    from provisa.entities import store
    from provisa.entities.build import FOUND_SOURCE
    from provisa.entities.served import values_table
    from provisa.entities.sql_tree import and_all, c, eq, is_not_null, lit, neq, select
    from provisa.entities.text.found import guessed_names

    by_scan, by_steward = await guessed_names(conn, name)
    if not by_scan:
        return frozenset()
    rules = (await store.entity_for_build(conn, name)).name_rules

    async def folded(names: list[str]) -> set[str]:
        read = [await store.normalize_value(conn, rules, n) for n in names]
        return {n for n in read if n is not None}

    guesses = await folded(by_scan) - await folded(by_steward)
    writer = entity_store(state, f"sources of the names of {name}")
    values = values_table(name)
    if guesses and await writer.exists(values):
        rows = await writer.read(
            select(
                [c("value")],
                writer.node(values),
                where=and_all(
                    [
                        eq(c("role"), lit("name")),
                        is_not_null(c("value")),
                        neq(c("source_ref"), lit(FOUND_SOURCE)),
                    ]
                ),
                distinct=True,
            )
        )
        guesses -= {str(r[0]) for r in rows}
    return frozenset(guesses)


async def load_patterns(state: Any, conn: "Connection") -> "PatternList":
    """This cycle's pattern list: every entity's hub values and aliases, every term's name and
    synonyms, every registered table's and column's name and alias. The name of a term created for
    a type of name found in text is an ordinary word, so neither it nor its entity's own tables are
    searched for (REQ-2282, amended 2026-12-27, SCANNING); the names it holds are."""
    from sqlalchemy import or_, select

    from provisa.core.schema_org import (
        glossary_term_edges,
        glossary_terms,
        registered_tables,
        table_columns,
    )
    from provisa.api._entity_tables import entity_store
    from provisa.entities import hub_keys, store
    from provisa.entities.build import vocabulary_aliases
    from provisa.entities.groundings import entity_sources
    from provisa.entities.runner import read_column_aliases
    from provisa.entities.served import hub_table, values_table
    from provisa.entities.text import patterns as pl

    fed: dict[str, set[str]] = {}
    for s in await entity_sources(conn):
        fed.setdefault(s["entity"], set()).add(s["domain_id"])
    entities = []
    created: dict[int, str] = {}
    for e in await store.list_entities(conn):
        if e["text_term"]:
            created[e["term_id"]] = e["name"]
        built = await store.entity_for_build(conn, e["name"])
        rows, names = await _hub_rows(state, e["name"])
        # REQ-2281 (amended 2026-12-03): column aliases join the vocabulary as steward aliases do.
        column = await read_column_aliases(
            entity_store(state, f"column aliases of {e['name']}"),
            e["name"],
            sorted(fed.get(e["name"], set())),
        )
        aliases = vocabulary_aliases(built, column)
        entities.append(
            pl.EntityValues(
                name=e["name"],
                rows=rows,
                names=names,
                aliases=aliases,
                negative_aliases=built.negative_aliases,
                unheld=await hub_keys.of_names(
                    conn, e["name"], pl.unheld_names(rows, names, aliases)
                ),
                guessed=await _guessed(state, conn, e["name"]),
                identifiers=await _identifiers(state, e["name"]),
            )
        )
    names = {
        r.id: r.name
        for r in (
            await conn.execute_core(
                select(glossary_terms.c.id, glossary_terms.c.name).where(
                    glossary_terms.c.retired.is_(False)
                )
            )
        ).fetchall()
        if r.id not in created
    }
    synonyms: dict[int, set[str]] = {i: set() for i in names}
    for r in (
        await conn.execute_core(
            select(glossary_term_edges.c.from_term_id, glossary_term_edges.c.to_term_id).where(
                or_(glossary_term_edges.c.rel_type == "SYNONYM_OF")
            )
        )
    ).fetchall():
        if r.from_term_id in names and r.to_term_id in names:
            synonyms[r.from_term_id].add(names[r.to_term_id])
            synonyms[r.to_term_id].add(names[r.from_term_id])
    terms = [pl.GlossaryTerm(i, n, tuple(sorted(synonyms[i]))) for i, n in sorted(names.items())]
    columns: dict[int, list[tuple[str, str | None]]] = {}
    for r in (
        await conn.execute_core(
            select(
                table_columns.c.table_id, table_columns.c.column_name, table_columns.c.alias
            ).order_by(table_columns.c.table_id, table_columns.c.column_name)
        )
    ).fetchall():
        columns.setdefault(r.table_id, []).append((r.column_name, r.alias))
    own = {t.table_name for n in created.values() for t in (hub_table(n), values_table(n))}
    tables = [
        pl.SchemaTable(r.id, r.table_name, r.alias, tuple(columns.get(r.id, [])))
        for r in (
            await conn.execute_core(
                select(
                    registered_tables.c.id,
                    registered_tables.c.table_name,
                    registered_tables.c.alias,
                ).order_by(registered_tables.c.id)
            )
        ).fetchall()
        if r.table_name not in own
    ]
    return pl.build(entities, terms, tables)


class RemoteDetector:
    """The paired remote worker's placement of the statistical model. Not built: a scan placed
    there is refused by name."""

    def __init__(self) -> None:
        raise TextScanUnavailable(
            "The text scan's remote worker placement is not built: place the scan on the Provisa "
            "server (text_scan.placement: server)"
        )

    @property
    def fingerprint(self) -> str:  # pragma: no cover - never constructed
        raise NotImplementedError

    def detect(self, text: str) -> list[Detected]:  # pragma: no cover - never constructed
        raise NotImplementedError


def detector_for(settings: TextScanSettings) -> Any:
    """The statistical model where the org places it; None when no type is used."""
    if not settings.used(None):
        return None
    if settings.placement == REMOTE:
        return RemoteDetector()
    from provisa.entities.text.matcher import SpacyDetector
    from provisa.entities.text.stage_model import MODEL_NAME

    return SpacyDetector(MODEL_NAME)


# -- where a cycle reads and writes ---------------------------------------------------------------


class EngineTextSource:
    """Texts read on the serving engine as the system; mentions written to the entities store,
    found values and edges to the model store."""

    def __init__(self, state: Any) -> None:
        self._state = state
        self._runtime = state.federation_engine
        #: The entities that gained a name: their hubs are refreshed after the scan.
        self.added: set[str] = set()
        #: Whether an entity gained a text as its names' source, or was made for them, which the
        #: schema's rules do not read yet (REQ-2282, amended 2026-12-27).
        self.gave = False
        #: Whether a term was made or restored for a type's names.
        self.termed = False
        #: The hub key of each name (normalized) each entity given one held as the scan began.
        self._held_names: dict[str, dict[str, str]] = {}
        #: The text columns names were found in, each recorded as their source (REQ-2281).
        self.found_in: set[tuple[int, str]] = set()
        #: Whether an item's mentions were written: the MENTIONS edges follow from them.
        self.wrote = False

    async def read(self, target: ScanTarget) -> list[TextRow]:
        if target.sections:
            return await self._sections(target)
        from provisa.federation.execution_auth import run_as_system
        from provisa.mv.models import TableIdentity

        from sqlglot import exp

        table = await self._runtime.read_table(
            TableIdentity(target.source_id, target.schema_name, target.table_name)
        )
        text = exp.column(target.column_name, quoted=True)
        read = (
            exp.select(text)
            .from_(table)
            .where(exp.Not(this=exp.Is(this=text.copy(), expression=exp.Null())))
        )
        result = await run_as_system(
            self._runtime, self._runtime.engine_physical(read), "entity text scan"
        )
        return [TextRow(str(r[0]), content_key(str(r[0]))) for r in result.rows]

    @staticmethod
    def _sections_read(target: ScanTarget, columns: str) -> str:
        """``SELECT columns`` of a domain's sections table's texts, read where its rows are
        written from: the library's sections of its kept documents related to the domain
        (``domain_tables.view_sql``). The same rows the table holds once refreshed; what a reader
        sees of their mentions is the link table's governance, drawn from the table."""
        from provisa.compiler.sql_literals import sql_literal
        from provisa.reference_library.domain_tables import WHOLE_ORG

        named = sql_literal(f"|{target.domain_id}|", "postgres")
        whole = sql_literal(f"|{WHOLE_ORG}|", "postgres")
        return (
            f"SELECT {columns} "
            "FROM library_sections s JOIN library_documents d ON d.id = s.document_id "
            "WHERE d.status = 'kept' AND s.body IS NOT NULL "
            f"AND (POSITION({named} IN d.read_document_domains) > 0 "
            f"OR POSITION({whole} IN d.read_document_domains) > 0) "
        )

    async def _section_rows(self, target: ScanTarget, tail: str) -> list[TextRow]:
        """The sections with their ids and content fingerprints, ``tail`` ending the statement."""
        columns = f"s.{_quote(SECTION_ID)}, s.body, s.{_quote(SECTION_CONTENT_KEY)}"
        async with self._state.model_db.acquire() as conn:
            rows = await conn.fetch(self._sections_read(target, columns) + tail)
        return [TextRow(str(r[1]), str(r[2]), str(r[0])) for r in rows]

    async def _sections(self, target: ScanTarget) -> list[TextRow]:
        return await self._section_rows(target, "ORDER BY s.id")

    async def section_count(self, target: ScanTarget) -> int:
        """How many sections with a text the domain's sections table has."""
        async with self._state.model_db.acquire() as conn:
            rows = await conn.fetch(
                self._sections_read(target, "COUNT(*)") + "AND LENGTH(s.body) > 0"
            )
        return int(rows[0][0])

    async def section_page(
        self, target: ScanTarget, *, after: str | None, limit: int
    ) -> list[TextRow]:
        """Up to ``limit`` of the sections with a text, in id order, from the one past ``after``."""
        from provisa.compiler.sql_literals import sql_literal

        past = "" if after is None else f"AND s.id > {sql_literal(after, 'postgres')} "
        return await self._section_rows(
            target, f"AND LENGTH(s.body) > 0 {past}ORDER BY s.id LIMIT {int(limit)}"
        )

    async def section_fingerprints(
        self, target: ScanTarget, *, after: str | None, limit: int
    ) -> list[tuple[str, str]]:
        """The ids and content fingerprints of up to ``limit`` of the sections with a text, in id
        order, from the one past ``after``: no text is read."""
        from provisa.compiler.sql_literals import sql_literal

        past = "" if after is None else f"AND s.id > {sql_literal(after, 'postgres')} "
        columns = f"s.{_quote(SECTION_ID)}, s.{_quote(SECTION_CONTENT_KEY)}"
        async with self._state.model_db.acquire() as conn:
            rows = await conn.fetch(
                self._sections_read(target, columns)
                + f"AND LENGTH(s.body) > 0 {past}ORDER BY s.id LIMIT {int(limit)}"
            )
        return [(str(r[0]), str(r[1])) for r in rows]

    async def sections_named(self, target: ScanTarget, ids: list[str]) -> list[TextRow]:
        """Those of the sections ``ids`` that have a text."""
        from provisa.compiler.sql_literals import sql_literal

        named = ", ".join(sql_literal(i, "postgres") for i in ids)
        return await self._section_rows(target, f"AND LENGTH(s.body) > 0 AND s.id IN ({named})")

    async def settle(self, target: ScanTarget, proposals: list[Proposal]) -> list[Mention]:
        from provisa.entities import hub_keys
        from provisa.entities.store import entity_for_build, normalize_value, row_name
        from provisa.core import model_change
        from provisa.entities.text import type_entities
        from provisa.entities.text.builtin import BY_ENTITY
        from provisa.entities.text.found import record_proposals
        from provisa.entities.text.ner import added_mentions, added_names

        if not proposals:
            return []
        # A type's first name makes its term (REQ-2282, amended 2026-12-27): a change of the model.
        async with (
            model_change.scope("names found in text"),
            self._state.model_db.acquire() as conn,
        ):
            normalized: dict[tuple[str, str], str | None] = {}
            for p in proposals:
                # REQ-2282 (amended 2026-12-02): a found name is normalized by its type's
                # standard name rules (builtin.BuiltinType.name_rules).
                rules = BY_ENTITY[p.entity].name_rules
                normalized[(p.entity, p.surface)] = await normalize_value(conn, rules, p.surface)
            # Before any is recorded: a recording that fails partway keeps what it wrote.
            self.found_in.add((target.table_id, target.column_name))
            held = await type_entities.in_service(conn)
            recorded = await record_proposals(conn, proposals, normalized, target)
            self.gave |= recorded.sourced
            self.termed |= held != await type_entities.in_service(conn)
            linking: list[Proposal] = []
            for p in proposals:
                norm = normalized[(p.entity, p.surface)]
                # REQ-2282: a name links as a row of the entity it was given to (amended
                # 2026-12-26), else of the one its type's names are rows of (amended 2026-12-27).
                entity = p.given or recorded.own.get(p.entity)
                if norm is None or entity is None or (p.entity, norm) in recorded.rejected:
                    continue
                linking.append(replace(p, entity=entity))
                norm = await row_name(conn, entity, p.surface)
                built = await entity_for_build(conn, entity)
                # A name that is an alias links as the one it stands for.
                normalized[(entity, p.surface)] = (
                    None if norm is None else built.aliases.get(norm, norm)
                )
                if entity not in self._held_names:
                    rows, names = await _hub_rows(self._state, entity)
                    self._held_names[entity] = {
                        **{name: key for key, name in names},
                        **{name: key for key, name, _display in rows},
                    }
            keys: dict[tuple[str, str], str] = {}
            linked = added_names(linking, normalized)
            for entity in sorted(linked):
                # A name the rules fold onto one the entity holds joins that row, whose key may be
                # of an identifier; any other is a row of its own, keyed by its name.
                known = self._held_names.get(entity, {})
                own = {name for name in linked[entity] if name not in known}
                keyed = {
                    **known,
                    **(await hub_keys.of_names(conn, entity, own) if own else {}),
                }
                keys.update(((entity, name), keyed[name]) for name in linked[entity])
        self.added |= recorded.added
        return added_mentions(linking, normalized, keys)

    async def write(self, target: ScanTarget, found: list[tuple[TextRow, list[Mention]]]) -> None:
        from provisa.api._entity_tables import entity_store
        from provisa.entities import store
        from provisa.entities.served import link_table
        from provisa.entities.text.found import aggregate, store_edges
        from provisa.entities.runner import mentions_table
        from provisa.entities.text.mentions import (
            link_rows,
            mention_rows,
            mention_store_statements,
            store_statements,
            without_excluded,
        )

        rows = link_rows(target, found, now=_now())
        async with self._state.model_db.acquire() as conn:
            excluded = []
            for name in sorted({r[0].split(":", 2)[2] for r in rows if r[0].count(":") >= 2}):
                for e in await store.active_exclusions(conn, name):
                    if e["domain_id"] is not None:
                        excluded.append(
                            (
                                name,
                                e["domain_id"],
                                e["table_name"],
                                e["column_name"],
                                e["raw_value"],
                                e["hub_key"],
                            )
                        )
        rows = without_excluded(rows, target.domain_id, excluded)
        writer = entity_store(self._state, f"text mentions of {target.source_ref}")
        await writer.prepare()
        link = link_table(target.domain_id)
        for statement in store_statements(writer.node(link), target, rows):
            await writer.run(statement)
        mentions = mentions_table(target.domain_id)
        for statement in mention_store_statements(
            writer.table(mentions.schema_name, mentions.table_name),
            target,
            mention_rows(target, found, rows),
        ):
            await writer.run(statement)
        async with self._state.model_db.acquire() as conn:
            await store_edges(conn, target, aggregate(target, found))
        self.wrote = True


# -- runs -----------------------------------------------------------------------------------------


async def terms_changed() -> None:
    """After a term was made or restored for a type's names: its embedding and the metadata
    exports follow, as after a curator's own save of one."""
    from provisa.api.admin.reference_library_router import embed_terms
    from provisa.api.metadata_export.publishing import notify_model_changed

    org_id, _env = _bound()
    await embed_terms(org_id)
    await notify_model_changed(org_id, reason="glossary term created")


async def _prepare(state: Any) -> tuple[list[ScanTarget], TextScanSettings, Any]:
    from provisa.api._entity_tables import refresh_entities
    from provisa.api.app import _rebuild_schemas
    from provisa.core import model_change
    from provisa.entities.text import decisions, type_entities
    from provisa.entities.text.analyzer import Analyzer
    from provisa.entities.text.matcher import model_fingerprint
    from provisa.entities.text.scanner import ScanContext
    from provisa.entities.text.scope import load_targets

    async with (
        model_change.scope("names found in text follow their types"),
        state.model_db.acquire() as conn,
    ):
        targets = await load_targets(conn)
        settings = await load_settings(conn)
        if not targets:
            return targets, settings, None
        async with conn.transaction():
            followed = await decisions.follow(conn, settings)
        own = await type_entities.in_service(conn)
    if own != settings.own:
        settings = replace(settings, own=own)
        await terms_changed()
    if followed:
        # The schema first, so a name's new entity is judged by the texts it came from before it
        # holds it (REQ-2281); then the hubs, so this scan matches the names where they now are.
        await _rebuild_schemas()
        await refresh_entities(followed)
    async with state.model_db.acquire() as conn:
        patterns = await load_patterns(state, conn)
    detector = detector_for(settings)
    analyzer = Analyzer(patterns, detector, settings)
    ctx = ScanContext(
        patterns_fp=patterns.fingerprint,
        model_fp=model_fingerprint(detector, settings.fingerprint),
        analyze=analyzer,
    )
    return targets, settings, ctx


async def _after_scan(state: Any, source: "EngineTextSource") -> None:
    """REQ-2282: the hubs of the entities that gained a name are refreshed, so the name is a hub row (and a pattern of the next cycle), and with them
    (REQ-2281 rule 13) the MENTIONS edges where a document's text is scanned; then the schema
    serves any hub, link or edge table that now stands and any pair of entities a mention now
    relates.

    REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): a text untagged while it was
    scanned was recorded as its names' source after the schema was rebuilt without it, so the
    schema is rebuilt first, and the hub and values rules judge those names by it before a hub
    holds them."""
    from provisa.entities.mention_edges import document_texts
    from provisa.entities.text.scope import load_targets

    if source.found_in:
        async with state.model_db.acquire() as conn:
            scanned = {(t.table_id, t.column_name) for t in await load_targets(conn)}
        # A name may be the first its entity holds of this text, or the entity made for it
        # (REQ-2282, amended 2026-12-27), so its hub and values rules are read before it holds it.
        if source.gave or source.found_in - scanned:
            from provisa.api.app import _rebuild_schemas

            await _rebuild_schemas()
    documents: list[dict] = []
    if source.wrote:
        async with state.model_db.acquire() as conn:
            documents = await document_texts(conn)
    if source.added or documents:
        from provisa.api._entity_tables import refresh_entities

        await refresh_entities(set(source.added), edges=bool(documents))
    if source.termed:
        await terms_changed()
    await _serve_new_link_tables(state)


async def _serve_new_link_tables(state: Any) -> bool:
    """Rebuild the schema when an entity view the model now declares is not registered as it
    declares it (REQ-2281, amended 2026-12-01: an entity's first name registers its views),
    or a scanned text mentions an entity the build does not relate it to by MENTIONS (REQ-2281
    rule 13)."""
    from provisa.api.app import _rebuild_schemas
    from provisa.entities import served, views
    from provisa.entities.mention_edges import stating_mentions, text_mentions

    async with state.model_db.acquire() as conn:
        async with conn.transaction():
            changed = await views.sync(conn)
        mentions = served.mention_keys(await stating_mentions(conn)) | served.text_mention_keys(
            await text_mentions(conn)
        )
    if not changed and mentions == served.served_mentions(*_bound()):
        return False
    await _rebuild_schemas()
    return True


async def scan_cycle() -> str:
    """One cycle of the rotating scanner on the bound org environment; its status line."""
    from provisa.entities.text.scanner import run_cycle, status_line

    state = _state()
    book = text_book()
    async with held(_LOCKS, _bound()):
        targets, settings, ctx = await _prepare(state)
        if ctx is None:
            book.cursor = 0
            return status_line(book, targets, placement=settings.placement, budget=settings.budget)
        source = EngineTextSource(state)
        try:
            await run_cycle(
                targets,
                source,
                ctx,
                book,
                budget=settings.budget,
                now=_now(),
            )
        finally:
            await _after_scan(state, source)
    return status_line(book, targets, placement=settings.placement, budget=settings.budget)


async def scan_now(table_id: int | None = None, column_name: str | None = None) -> str:
    """Scan the items of table ``table_id`` (only ``column_name`` when given; every item when no
    table is named) at once, outside the budget; the status line after."""
    from provisa.entities.text.scanner import TextScanFailed, scan_item, status_line

    state = _state()
    book = text_book()
    async with held(_LOCKS, _bound()):
        targets, settings, ctx = await _prepare(state)
        if ctx is None:
            return status_line(book, targets, placement=settings.placement, budget=settings.budget)
        chosen = [
            t
            for t in targets
            if (table_id is None or t.table_id == table_id)
            and (column_name is None or t.column_name == column_name)
        ]
        failed: dict[str, str] = {}
        source = EngineTextSource(state)
        try:
            for t in chosen:
                try:
                    await scan_item(t, source, ctx, book, budget=None, now=_now())
                except Exception as exc:  # recorded per item, raised together below
                    book.errors[t.item_id] = str(exc)
                    failed[t.item_id] = str(exc)
        finally:
            await _after_scan(state, source)
        if failed:
            raise TextScanFailed(failed)
    return status_line(book, targets, placement=settings.placement, budget=settings.budget)


async def status() -> dict:
    """The scanner's status line and its items."""
    from provisa.entities.text.scanner import status_line
    from provisa.entities.text.scope import load_targets

    state = _state()
    async with state.model_db.acquire() as conn:
        targets = await load_targets(conn)
        settings = await load_settings(conn)
    book = text_book()
    return {
        "line": status_line(book, targets, placement=settings.placement, budget=settings.budget),
        "items": [
            {
                "table_id": t.table_id,
                "domain_id": t.domain_id,
                "table_name": t.table_name,
                "column_name": t.column_name,
                "names": None if t.names is None else sorted(t.names),
                "current": t.item_id in book.done and t.item_id not in book.pending,
                "scanned_at": book.scanned_at.get(t.item_id),
                "pending": book.pending.get(t.item_id),
                "error": client_value(book.errors.get(t.item_id)),
            }
            for t in targets
        ],
    }


def register_scan_job(scheduler: Any, *, wiring: tuple[str, str], seconds: int) -> None:
    """Register the scanner's cycle of the org environment ``wiring`` on the views' ``scheduler``
    every ``seconds``: one job per org environment, replaced when registered again."""
    from apscheduler.triggers.interval import IntervalTrigger

    from provisa.events.app_wiring import bound_to

    async def _fire() -> None:
        with bound_to(wiring):
            await scan_cycle()

    org_id, env = wiring
    scheduler.add_job(
        _fire,
        trigger=IntervalTrigger(seconds=seconds),
        id=f"entities:text_scan:org_{org_id}:env_{env}",
        replace_existing=True,
    )
