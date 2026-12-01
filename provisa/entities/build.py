# Copyright (c) 2026 Kenneth Stott
# Canary: 827a7715-9493-4bd1-91f4-0fef42874b7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS: the statements that build and refresh an entity's hub and its source
domains' link tables on the serving engine.

One plan, written once in PostgreSQL form and transpiled to the serving engine's dialect, so the
hub and links are the same on every engine. Each statement is an ordinary CREATE, DELETE, INSERT
or UPDATE the materialized-view store already runs.

LINKS. Each source domain has one link table, holding the links of every entity its columns feed:
one row per distinct raw value of a tagged column, with the hub key it resolves to and a score
(an exact match of normalized values scores 1). A domain's rows for an entity are rebuilt whole
from its sources when a change signal says they changed (``domains``); its rows for other
entities are left alone. A value an active exclusion names, a value a negative alias names, and
every value of an excluded hub entity is never written, so no refresh recreates them.

HUB. One table per entity, one row per resolved instance. The key is the entity's name and the
normalized value hashed (md5): nothing the engine mints, so it is the same on every refresh and
every engine. The hub is refreshed in place from the link tables: a key present is kept or added
(first seen when added, last seen now), a key absent is retired and never deleted, and a whole
excluded hub entity keeps its row, marked. Survivorship picks the display value among the raw
values of a key: a record of the entity (a table whose tagged column is unique, detected from the
data) first, else the most complete; or the most complete first.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from provisa.entities.model import Entity
from provisa.entities.normalize import effective_rules, normalize_sql


@dataclass(frozen=True)
class SourceColumn:
    """A column tagged ``entity:<name>``: its domain, its registered table name (what links
    record), the SQL reference that reads the table on the serving engine, its column, the
    formatting rules it adds, and the column that dates its table's rows when the table declares
    one (its watermark column, REQ-260): what most-recent survivorship ranks by."""

    domain_id: str
    table_name: str
    table_ref: str
    column_name: str
    column_rules: tuple[str, ...] = ()
    dating_column: str | None = None


@dataclass(frozen=True)
class Exclusion:
    """An active exclusion: of one link (all four fields set) or of a whole hub entity."""

    hub_key: str
    domain_id: str | None = None
    table_name: str | None = None
    column_name: str | None = None
    raw_value: str | None = None

    @property
    def whole_entity(self) -> bool:
        return self.domain_id is None


@dataclass(frozen=True)
class BuildTargets:
    """Where the hub, the link tables and the hub's staging table live, as SQL references."""

    hub_ref: Callable[[str], str]
    link_ref: Callable[[str], str]
    stage_ref: Callable[[str], str]


LINK_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("hub_key", "TEXT"),
    # The junction discriminator a generated relationship reads: "<table>.<column>".
    ("source_ref", "TEXT"),
    ("source_table", "TEXT"),
    ("source_column", "TEXT"),
    ("raw_value", "TEXT"),
    ("norm_value", "TEXT"),
    ("score", "DOUBLE PRECISION"),
    ("preferred", "BOOLEAN"),
    # When the value's rows were dated last, where its table dates its rows; else NULL.
    ("seen_at", "TIMESTAMP"),
)
HUB_COLUMNS: tuple[tuple[str, str], ...] = (
    ("hub_key", "TEXT"),
    ("canonical_value", "TEXT"),
    ("display_value", "TEXT"),
    ("first_seen", "TIMESTAMP"),
    ("last_seen", "TIMESTAMP"),
    ("retired", "BOOLEAN"),
    ("excluded", "BOOLEAN"),
)


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _in_list(values: Iterable[str]) -> str:
    return ", ".join(_lit(v) for v in sorted(values))


def _key(entity_name: str, value_sql: str) -> str:
    return f"md5({_lit(entity_name + '|')} || {value_sql})"


def hub_key_sql(entity_name: str, value_sql: str, *, dialect: str = "postgres") -> str:
    """The hub key of normalized value ``value_sql`` of entity ``entity_name``."""
    return _transpile(_key(entity_name, value_sql), dialect)


def _alias_case(entity: Entity, n: str) -> str:
    if not entity.aliases:
        return n
    whens = " ".join(
        f"WHEN {_lit(alias)} THEN {_lit(canonical)}"
        for alias, canonical in sorted(entity.aliases.items())
    )
    return f"CASE {n} {whens} ELSE {n} END"


def _link_exclusion(source: SourceColumn, exclusions: list[Exclusion]) -> str:
    """The rows of ``source`` the exclusions withhold, as a predicate, or '' for none."""
    parts: list[str] = []
    whole = [e.hub_key for e in exclusions if e.whole_entity]
    if whole:
        parts.append(f"hub_key IN ({_in_list(whole)})")
    for e in exclusions:
        if e.whole_entity or (e.domain_id, e.table_name, e.column_name) != (
            source.domain_id,
            source.table_name,
            source.column_name,
        ):
            continue
        assert e.raw_value is not None
        parts.append(f"(raw_value = {_lit(e.raw_value)} AND hub_key = {_lit(e.hub_key)})")
    return " OR ".join(parts)


def _distinct_values(source: SourceColumn) -> str:
    """Each distinct value of ``source``'s column as text, with when its rows were dated last."""
    column = _ident(source.column_name)
    raw = f"CAST({column} AS TEXT)"
    if source.dating_column is None:
        return (
            f"SELECT DISTINCT {raw} AS raw, CAST(NULL AS TIMESTAMP) AS seen_at "
            f"FROM {source.table_ref}"
        )
    return (
        f"SELECT {raw} AS raw, CAST(MAX({_ident(source.dating_column)}) AS TIMESTAMP) AS seen_at "
        f"FROM {source.table_ref} GROUP BY {raw}"
    )


def _source_links(entity: Entity, source: SourceColumn, exclusions: list[Exclusion]) -> str:
    column = _ident(source.column_name)
    rules = effective_rules(entity.rules, source.column_rules)
    negatives = (
        f" AND n NOT IN ({_in_list(entity.negative_aliases)})" if entity.negative_aliases else ""
    )
    link = (
        f"SELECT {_lit(entity.name)} AS entity, {_key(entity.name, 'k')} AS hub_key, "
        f"{_lit(source.table_name + '.' + source.column_name)} AS source_ref, "
        f"{_lit(source.table_name)} AS source_table, {_lit(source.column_name)} AS source_column, "
        "raw AS raw_value, k AS norm_value, CAST(1.0 AS DOUBLE PRECISION) AS score, "
        "u.preferred AS preferred, seen_at "
        f"FROM (SELECT raw, seen_at, {_alias_case(entity, 'n')} AS k "
        f"FROM (SELECT raw, seen_at, {normalize_sql('raw', rules)} AS n "
        f"FROM ({_distinct_values(source)}) d0) d1 "
        f"WHERE n IS NOT NULL{negatives}) v "
        f"CROSS JOIN (SELECT COUNT(DISTINCT {column}) = COUNT({column}) AS preferred "
        f"FROM {source.table_ref}) u"
    )
    withheld = _link_exclusion(source, exclusions)
    if not withheld:
        return link
    return f"SELECT * FROM ({link}) l WHERE NOT ({withheld})"


def _create(ref: str, columns: tuple[tuple[str, str], ...]) -> str:
    cols = ", ".join(f"{name} {kind}" for name, kind in columns)
    return f"CREATE TABLE IF NOT EXISTS {ref} ({cols})"


def link_select(
    entity: Entity, sources: list[SourceColumn], exclusions: list[Exclusion], domain_id: str
) -> str | None:
    """The SELECT computing domain ``domain_id``'s links of ``entity`` from its sources, in the
    link table's columns; None when the domain has no source of the entity. It reads the sources
    only, so the serving engine runs it wherever the link table is written."""
    mine = [s for s in sources if s.domain_id == domain_id]
    if not mine:
        return None
    cols = ", ".join(name for name, _ in LINK_COLUMNS)
    union = " UNION ALL ".join(_source_links(entity, s, exclusions) for s in mine)
    return f"SELECT {cols} FROM ({union}) x"


def link_store_statements(entity: Entity, ref: str, fresh: str | None) -> list[str]:
    """Replace ``entity``'s rows of link table ``ref`` with the rows ``fresh`` selects (None: none,
    as when the domain's last tag of the entity is taken off). Its rows of other entities stay."""
    out = [
        _create(ref, LINK_COLUMNS),
        f"DELETE FROM {ref} WHERE entity = {_lit(entity.name)}",
    ]
    if fresh is not None:
        cols = ", ".join(name for name, _ in LINK_COLUMNS)
        out.append(f"INSERT INTO {ref} ({cols}) SELECT {cols} FROM ({fresh}) f")
    return out


def link_statements(
    entity: Entity,
    sources: list[SourceColumn],
    exclusions: list[Exclusion],
    targets: BuildTargets,
    domain_id: str,
) -> list[str]:
    """Rebuild domain ``domain_id``'s links of ``entity`` from its sources (none: its links of the
    entity are removed, as when its last tag is taken off)."""
    return link_store_statements(
        entity,
        targets.link_ref(domain_id),
        link_select(entity, sources, exclusions, domain_id),
    )


def _ranking(entity: Entity) -> str:
    if entity.survivorship == "most_recent":
        return (
            "seen_at DESC NULLS LAST, CASE WHEN preferred THEN 0 ELSE 1 END, "
            "length(raw_value) DESC, raw_value"
        )
    if entity.survivorship == "most_complete":
        return "length(raw_value) DESC, CASE WHEN preferred THEN 0 ELSE 1 END, raw_value"
    return "CASE WHEN preferred THEN 0 ELSE 1 END, length(raw_value) DESC, raw_value"


def hub_statements(
    entity: Entity,
    link_domains: list[str],
    exclusions: list[Exclusion],
    targets: BuildTargets,
    *,
    now: str,
    found: "Iterable[tuple[str, str]]" = (),
) -> list[str]:
    """Refresh ``entity``'s hub in place from the link tables of ``link_domains`` and the
    ``found`` values (REQ-2282: approved values the statistical model found, each normalized and
    as displayed, never a negative alias)."""
    hub = targets.hub_ref(entity.name)
    stage = targets.stage_ref(entity.name)
    ts = f"CAST({_lit(now)} AS TIMESTAMP)"
    out = [_create(hub, HUB_COLUMNS), f"DROP TABLE IF EXISTS {stage}"]
    selects = [
        f"SELECT hub_key, norm_value, raw_value, preferred, seen_at FROM {targets.link_ref(d)} "
        # The exact links alone: a fuzzy candidate never merges into the hub.
        f"WHERE entity = {_lit(entity.name)} AND score = 1"
        for d in sorted(link_domains)
    ]
    selects.extend(
        f"SELECT {_key(entity.name, _lit(norm))} AS hub_key, {_lit(norm)} AS norm_value, "
        f"{_lit(display)} AS raw_value, FALSE AS preferred, CAST(NULL AS TIMESTAMP) AS seen_at"
        for norm, display in sorted(found)
        if norm not in entity.negative_aliases
    )
    if selects:
        links = " UNION ALL ".join(selects)
        current = (
            "SELECT hub_key, canonical_value, display_value FROM ("
            "SELECT hub_key, norm_value AS canonical_value, raw_value AS display_value, "
            f"ROW_NUMBER() OVER (PARTITION BY hub_key ORDER BY {_ranking(entity)}) AS rn "
            f"FROM ({links}) l) r WHERE rn = 1"
        )
    else:
        current = (
            "SELECT CAST(NULL AS TEXT) AS hub_key, CAST(NULL AS TEXT) AS canonical_value, "
            "CAST(NULL AS TEXT) AS display_value WHERE 1 = 0"
        )
    out.append(f"CREATE TABLE {stage} AS {current}")
    out.append(
        f"UPDATE {hub} SET last_seen = {ts}, retired = FALSE, "
        f"canonical_value = (SELECT s.canonical_value FROM {stage} s WHERE s.hub_key = {hub}.hub_key), "
        f"display_value = (SELECT s.display_value FROM {stage} s WHERE s.hub_key = {hub}.hub_key) "
        f"WHERE hub_key IN (SELECT hub_key FROM {stage})"
    )
    out.append(
        f"UPDATE {hub} SET retired = TRUE "
        f"WHERE retired = FALSE AND hub_key NOT IN (SELECT hub_key FROM {stage})"
    )
    cols = ", ".join(name for name, _ in HUB_COLUMNS)
    out.append(
        f"INSERT INTO {hub} ({cols}) SELECT s.hub_key, s.canonical_value, s.display_value, "
        f"{ts}, {ts}, FALSE, FALSE FROM {stage} s "
        f"WHERE NOT EXISTS (SELECT 1 FROM {hub} h WHERE h.hub_key = s.hub_key)"
    )
    whole = [e.hub_key for e in exclusions if e.whole_entity]
    flag = f"hub_key IN ({_in_list(whole)})" if whole else "FALSE"
    out.append(f"UPDATE {hub} SET excluded = {flag}")
    out.append(f"DROP TABLE {stage}")
    return out


def _candidate_exclusion(exclusions: list[Exclusion], domain_id: str) -> str:
    """The candidates of domain ``domain_id`` the exclusions withhold, as a predicate, or ''."""
    parts: list[str] = []
    whole = [e.hub_key for e in exclusions if e.whole_entity]
    if whole:
        parts.append(f"hub_key IN ({_in_list(whole)})")
    for e in exclusions:
        if e.whole_entity or e.domain_id != domain_id:
            continue
        assert e.table_name is not None and e.column_name is not None and e.raw_value is not None
        parts.append(
            f"(source_table = {_lit(e.table_name)} AND source_column = {_lit(e.column_name)} "
            f"AND raw_value = {_lit(e.raw_value)} AND hub_key = {_lit(e.hub_key)})"
        )
    return " OR ".join(parts)


def candidate_statements(
    entity: Entity, exclusions: list[Exclusion], targets: BuildTargets, domain_id: str
) -> list[str]:
    """REQ-2281 MATCHING: rewrite domain ``domain_id``'s fuzzy candidates of ``entity``: each of
    its exactly linked values, linked also to every other in-service hub entity whose canonical
    value is similar enough (``entity.fuzzy_threshold``), scored by that similarity (one less the
    edit distance over the longer length), below 1. A candidate never merges: the hub is built from
    the exact links alone, and whoever queries chooses the score that counts as a match. An
    excluded link is never written as a candidate either. Run after the hub is refreshed."""
    ref = targets.link_ref(domain_id)
    name = _lit(entity.name)
    out = [f"DELETE FROM {ref} WHERE entity = {name} AND score < 1"]
    if entity.fuzzy_threshold is None:
        return out
    hub = targets.hub_ref(entity.name)
    similarity = (
        "1.0 - CAST(levenshtein(l.norm_value, h.canonical_value) AS DOUBLE PRECISION) "
        "/ GREATEST(length(l.norm_value), length(h.canonical_value))"
    )
    scored = (
        "SELECT l.entity, h.hub_key, l.source_ref, l.source_table, l.source_column, l.raw_value, "
        f"l.norm_value, {similarity} AS score, l.preferred, l.seen_at "
        f"FROM (SELECT * FROM {ref} WHERE entity = {name} AND score = 1) l "
        f"JOIN (SELECT hub_key, canonical_value FROM {hub} "
        "WHERE retired = FALSE AND excluded = FALSE) h ON h.hub_key <> l.hub_key"
    )
    where = f"score >= {float(entity.fuzzy_threshold)!r} AND score < 1"
    withheld = _candidate_exclusion(exclusions, domain_id)
    if withheld:
        where += f" AND NOT ({withheld})"
    cols = ", ".join(n for n, _ in LINK_COLUMNS)
    out.append(f"INSERT INTO {ref} ({cols}) SELECT {cols} FROM ({scored}) c WHERE {where}")
    return out


def _transpile(sql: str, dialect: str) -> str:
    if dialect == "postgres":
        return sql
    from provisa.transpiler.transpile import transpile

    # Provisa's transpiler, not sqlglot's: PostgreSQL's regexp_replace flag is no other engine's.
    return transpile(sql, dialect, generated=False)


def refresh_statements(
    entity: Entity,
    sources: list[SourceColumn],
    exclusions: list[Exclusion],
    targets: BuildTargets,
    *,
    now: str,
    domains: "set[str] | None" = None,
    link_domains: "set[str] | None" = None,
    dialect: str = "postgres",
) -> list[str]:
    """Every statement of one refresh of ``entity``, in ``dialect``: the links of ``domains``
    (None: every domain with a source) rebuilt, then the hub refreshed from the links of
    ``link_domains`` (None: every domain with a source, and every domain rebuilt)."""
    feeding = {s.domain_id for s in sources}
    rebuilt = feeding if domains is None else set(domains)
    read = (feeding | rebuilt) if link_domains is None else set(link_domains)
    plan: list[str] = []
    for domain_id in sorted(rebuilt):
        plan.extend(link_statements(entity, sources, exclusions, targets, domain_id))
    plan.extend(hub_statements(entity, sorted(read), exclusions, targets, now=now))
    return [_transpile(sql, dialect) for sql in plan]
