# Copyright (c) 2026 Kenneth Stott
# Canary: 827a7715-9493-4bd1-91f4-0fef42874b7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 HUB AND LINKS: the statements that build and refresh an entity's hub, its values and
its source domains' link tables, written once in PostgreSQL form and transpiled to the serving
engine's dialect, so they are the same on every engine.

SOURCES (amended 2026-12-01). An entity's sources are the groundings of its term and of every term
that is a kind of it, each with a role (:mod:`provisa.entities.model`). A source row is located by
its table's key, declared or inferred (amended 2026-12-02, REQ-2141): ``row_key`` is the entity,
the table and the row's key values hashed (:func:`row_key_sql`), so two rows holding the same
values are still two rows, and a foreign key holding a row's key locates that row. A table with no
key is unresolvable and never reaches a build (``groundings.unresolvable_tables``).

OBSERVATIONS. Each source domain keeps the observations of every entity its tables feed: one row
per grounded value of each source row, with its role, key space and normalized value. A domain's
observations of an entity are rebuilt from its sources when a change signal says they changed;
they read the sources only, so the serving engine runs them wherever the store is. REQ-2282: each
approved value the statistical model found in scanned text is one more name observation, of no
domain (:func:`found_observations`).

RESOLUTION. Every other statement reads and writes the store alone. A source row's name and
identifier values are nodes: a normalized name, an identifier in its kind. So is each value of a
column through which an identity relationship joins its rows to another source table's, in the
space the relationships give it (a row locator, ``groundings.row_locators``; amended 2026-12-02:
rows joined by an identity relationship are one entity and merge, no other kind ever joins two,
and there is no surrogate role). Resolution is a ladder (amended 2026-12-04): row locators
(identity relationships and crosswalks), then identifiers, then names and aliases, each rung found by
label propagation (:class:`Resolution`) over its own nodes: each row takes the least label it
reaches until no label moves. Two rows sharing a rung's node are one hub row; a row a rung resolves
keeps its hub row on every later rung, which may add rows to it but never merge it with another, and
only a row no rung resolves is ever a probabilistic candidate. A component reached only through row
locators is no hub row: a locator only joins rows, whose names or identifiers give the hub row. A hub key is the
entity and the component's least name or identifier node hashed, nothing the engine mints, so it
is the same on every refresh and every engine while that value stands. A closed entity's hub rows
are the components of its canonical sources' rows alone; every other row links to the hub row it
shares a node with, by the earliest rung, or is listed as unmatched with its best candidate and
score.

IDENTIFIER VETO (REQ-2373). An identifier is stable only within the domain that holds it: two rows
of one domain that hold values of one identifier kind and share none of them conflict, and never
resolve to one hub row, whatever else they share. Resolution runs in two passes. The first finds
the components as above; every pair of rows of one component and one domain holding one identifier
kind is scored, and a conflicting pair's score is forced to 0 by a CASE. Each row of a vetoed pair
is then pinned to its own values of the kinds it conflicts in, and the second pass propagates with
pinned rows never taking a label: a row without a conflict takes the least label it reaches, a pin
before any node, so it joins a pinned row's hub row by its own score and is never vetoed itself.
Two pinned rows share a label only when they hold the same values of those kinds, which two
conflicting rows never do. Rows of different domains are never vetoed. A closed entity's other rows
never link to a canonical hub row holding a row they conflict with, and a fuzzy candidate is never
proposed between conflicting rows. Each vetoed pair, with both rows and both identifiers, is
written to its domain's veto table, read by Context Health.

NAME WEIGHTS (REQ-2372). A name agreement is weighted by how common the name is, as probabilistic
record linkage weights it (:mod:`provisa.entities.weights`): u is the name's frequency among the
entity's name rows, m is estimated from the rows sharing an identifier value, and a pair scores
``m / (m + u)``. A name more frequent than the entity's name frequency threshold is a node of its
own row alone, so it merges nothing, and each row holding it is a scored candidate of every other
hub row holding it. Each domain's weights table holds the weights of its names.

BLOCKING (REQ-2374). Fuzzy matching compares rows only within blocks
(:mod:`provisa.entities.blocking`). Each row's blocks are its values under the entity's blocking
keys (its declared ones, else its roles' defaults), and its candidate hub rows are found by an
equi-join on them: the hub rows holding a row in one of its blocks. A pair sharing no block is
never compared. A block holding more rows than the entity's block size limit is never compared
whole: it is written, with its key, value and size, to each domain's blocks table that holds a row
of it, which Context Health reads. Exact matches (identifiers, equal names) need no blocking.

LINKS. Each source domain's link table holds every observation of a resolved row, with its hub key,
a score and how it matched: ``exact`` (score 1: an identifier, a row locator shared with another
row, or a row alone in its hub row), ``name`` (reached through an equal normalized name, scored by
the best name weight it shares), ``candidate`` (a name too common to merge, a scored candidate of
another hub row holding it), ``fuzzy`` (a scored candidate of another hub row by Levenshtein
similarity band) or ``unmatched``; a candidate never merges. A link an active exclusion names, and
every link of an excluded hub row, is never written, so no refresh recreates them. Beside its
score each link records the rung that resolved its row (amended 2026-12-04, THE RUNG IS RECORDED):
``locator`` (an identity relationship or a crosswalk, with its space), ``identifier`` (with its
kind), ``key`` (an authoritative key, with its table) or ``name``, recorded by the stage that first
resolved the row in the final pass; ``probabilistic`` for a scored candidate; ``unresolved`` for a
row no rung resolved (alone in its hub row, or unmatched with no candidate). So an exact identifier
match is told from an exact name match.

COLUMN ALIASES (amended 2026-12-03). A column grounded as an alias holds aliases of the name in
the same row: one per value of a text column, one per element of an array column, or the text split
on the grounding's separator, each piece trimmed and empty pieces dropped (``string_to_array``, whose
form on each engine is the polyfill grid's). Each is normalized by the name rules and observed with
the role ``alias``, never a node. Before the rows resolve, every alias is mapped to the names of the
rows holding it: an alias mapped to one name is matched as that name, as a steward's alias is, and
one mapped to two different names resolves to neither and is listed, with each name, in its
domain's column alias table. A steward's alias overrides a column alias of the same alias, and a
negative alias is never observed. The text scanner's vocabulary reads the column alias tables
(:func:`vocabulary_aliases`).

KEYED (REQ-2281 amended 2026-12-03, amendment cddda6318b). A keyed entity's authoritative key is
observed with the role ``key`` in its table's space, the node ``a|<table>|<key>``, which sorts
before every other node. Its table is the entity's one canonical source, so only its rows mint hub
rows, as a closed entity's canonical rows do, and each of them is pinned to its key from the first
pass, so two authoritative rows never share a hub row, whatever names or identifiers they share:
one hub row per authoritative row, keyed by the entity and its key hashed, with no matching step.
Every other row links to the authoritative row it shares a node with (an identity relationship's
row locator, or a name or identifier), or is listed as unmatched. No other source observes the key
role, so a key is compared with no other source's value.

HUB AND VALUES. One hub table per entity, one row per resolved instance, refreshed in place: a key
present is kept or added (first seen when added, last seen now), a key absent is retired and never
deleted. Its display name is the name from the highest-ranked canonical source linked to it, else
the one the entity's survivorship rule picks, and the hub row shows which (``display_reason``).
Each entity's values table holds, per hub row, its normalized names, one identifier per kind
(``reference`` where it is the top canonical source's), each attribute's survivor by its own rule
after the canonical sources, and the broader entities' hub rows a narrower entity's rows resolve
to. A row locator is never one of them, nor written to a link table.
"""

# Requirements: REQ-2281, REQ-2372, REQ-2373, REQ-2374

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from provisa.compiler.naming import entity_stage_name
from provisa.entities.blocking import effective_keys
from provisa.entities.model import KEY_ROLE, Entity, EntityRefused
from provisa.entities.normalize import effective_rules, normalize_sql
from provisa.entities.weights import m_sql, pair_score_sql, score_sql, similarity_sql, weight_sql


@dataclass(frozen=True)
class Grounding:
    """A grounding of an entity's term (or of a term that is a kind of it) with its confirmed
    role: its domain, its registered table name (what links record), the SQL reference that reads
    the table on the serving engine, its column, its role, its key space (an identifier's kind, an
    attribute's name; None for a name), the formatting rules the column adds, the column that
    dates its table's rows when the table declares one (its watermark column, REQ-260), an
    attribute's own survivorship rule, its table's key columns (what locates its rows, REQ-2281
    amended 2026-12-02) and its table's row locators: the columns through which an identity
    relationship joins its rows to another source table's, each with its space
    (``groundings.row_locators``)."""

    domain_id: str
    table_name: str
    table_ref: str
    column_name: str
    role: str
    key_space: str | None = None
    column_rules: tuple[str, ...] = ()
    dating_column: str | None = None
    survivorship: str | None = None
    #: REQ-2281 (amended 2026-12-03): an alias column's separator, the literal its text is split
    #: on; None: one alias per value (or per element of an array column).
    separator: str | None = None
    #: Whether the column holds arrays of text: an alias column read as a list.
    array: bool = False
    key_columns: tuple[str, ...] = ()
    locators: tuple[tuple[str, str], ...] = ()

    @property
    def source_ref(self) -> str:
        return f"{self.table_name}.{self.column_name}"


@dataclass(frozen=True)
class Exclusion:
    """An active exclusion: of one link (all four fields set) or of a whole hub row."""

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
    """Where the hub, the values table, the observation and link tables and the stage tables live,
    as SQL references."""

    hub_ref: Callable[[str], str]
    link_ref: Callable[[str], str]
    stage_ref: Callable[[str], str]
    obs_ref: Callable[[str], str]
    values_ref: Callable[[str], str]
    veto_ref: Callable[[str], str]
    weights_ref: Callable[[str], str]
    blocks_ref: Callable[[str], str]
    aliases_ref: Callable[[str], str]


OBS_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("row_key", "TEXT"),
    ("source_ref", "TEXT"),
    ("source_table", "TEXT"),
    ("source_column", "TEXT"),
    ("role", "TEXT"),
    ("key_space", "TEXT"),
    ("raw_value", "TEXT"),
    ("norm_value", "TEXT"),
    # When the row was dated last, where its table dates its rows; else NULL.
    ("seen_at", "TIMESTAMP"),
)
LINK_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("hub_key", "TEXT"),
    # The junction discriminator a generated relationship reads: "<table>.<column>".
    ("source_ref", "TEXT"),
    ("source_table", "TEXT"),
    ("source_column", "TEXT"),
    ("raw_value", "TEXT"),
    ("norm_value", "TEXT"),
    ("role", "TEXT"),
    ("key_space", "TEXT"),
    ("row_key", "TEXT"),
    ("score", "DOUBLE PRECISION"),
    ("match", "TEXT"),
    # REQ-2281 (amended 2026-12-04, THE RUNG IS RECORDED): the rung that resolved the row
    # (:data:`RUNGS`), and the key space it resolved in: an identifier's kind, a row locator's
    # space or an authoritative key's table; NULL for a name, probabilistic or unresolved rung.
    ("rung", "TEXT"),
    ("rung_key_space", "TEXT"),
    ("seen_at", "TIMESTAMP"),
)
#: REQ-2281 (amended 2026-12-04): the columns a link table gained after it was first built, each
#: added where a standing table lacks it (V1: no migrations; an idempotent ADD COLUMN IF NOT EXISTS).
LINK_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (("rung", "TEXT"), ("rung_key_space", "TEXT"))
HUB_COLUMNS: tuple[tuple[str, str], ...] = (
    ("hub_key", "TEXT"),
    ("display_name", "TEXT"),
    # The "<table>.<column>" the display name was taken from, and why: "canonical", or
    # "survivorship:<rule>" where no canonical source links to the hub row, or "no_name".
    ("display_source", "TEXT"),
    ("display_reason", "TEXT"),
    ("norm_name", "TEXT"),
    ("first_seen", "TIMESTAMP"),
    ("last_seen", "TIMESTAMP"),
    ("retired", "BOOLEAN"),
    ("excluded", "BOOLEAN"),
)
VALUE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("hub_key", "TEXT"),
    # name, identifier, attribute, key (a keyed entity's authoritative key, key_space its table),
    # or broader (a broader entity's hub row, key_space its name).
    ("role", "TEXT"),
    ("key_space", "TEXT"),
    ("value", "TEXT"),
    ("source_ref", "TEXT"),
    ("reference", "BOOLEAN"),
    ("reason", "TEXT"),
)
#: REQ-2373: a vetoed pair of rows of one domain, one row per pair of conflicting identifier values
#: of a kind: each row's hub key, table, identifier column and value, its name, and its row key.
#: ``joined_by`` is the node the first pass's hub row would have been keyed by.
VETO_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("key_space", "TEXT"),
    ("joined_by", "TEXT"),
    ("score", "DOUBLE PRECISION"),
    *(
        (f"{side}_{col}", "TEXT")
        for side in ("a", "b")
        for col in ("hub_key", "source_table", "source_column", "raw_value", "name", "row_key")
    ),
)

#: REQ-2372: each normalized name a domain's rows of an entity hold, with its weight as the last
#: refresh computed it (:class:`provisa.entities.weights.NameWeight`).
WEIGHT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("norm_value", "TEXT"),
    ("rows_n", "BIGINT"),
    ("total", "BIGINT"),
    ("frequency", "DOUBLE PRECISION"),
    ("m", "DOUBLE PRECISION"),
    ("m_pairs", "BIGINT"),
    ("weight", "DOUBLE PRECISION"),
    ("score", "DOUBLE PRECISION"),
    ("merges", "BOOLEAN"),
)

#: REQ-2281 (amended 2026-12-02): the observation role of a row locator -- a value of a column
#: through which an identity relationship joins its rows to another source's. No grounding role:
#: it joins rows and is never an entity value, a link or a hub row's value.
LOCATOR = "locator"

#: REQ-2374: a block of an entity's rows past its block size limit, never compared: its key as
#: declared, its value, how many rows it holds and the limit it passed.
BLOCK_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("block_key", "TEXT"),
    ("block_value", "TEXT"),
    ("size", "BIGINT"),
    ("size_limit", "BIGINT"),
)

#: REQ-2281 (amended 2026-12-03): an alias a domain's alias column holds, with the name of a row
#: holding it (``canonical``), the column and one spelling of it; ``conflict``: the column data maps
#: the alias to two different names, so it resolves to neither.
ALIAS_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("alias", "TEXT"),
    ("canonical", "TEXT"),
    ("source_ref", "TEXT"),
    ("source_table", "TEXT"),
    ("source_column", "TEXT"),
    ("raw_value", "TEXT"),
    ("conflict", "BOOLEAN"),
)

#: REQ-2281 (amended 2026-12-04, DETERMINISTIC METHODS FIRST, FUZZY LAST): the rung of each kind of
#: node, by its prefix. Rungs 1 and 2 (identity relationships and crosswalks) are both row locators:
#: a crosswalk is an identity relationship (``RelationKind.identity``) whose table also holds
#: another key space's values, which its row then carries to the later rungs. Rung 4 (an
#: authoritative key) is each authoritative row's own, so it pins those rows before the first rung
#: and is compared with nothing. Rung 6, probabilistic matching, is not a node.
RUNG_LOCATOR, RUNG_IDENTIFIER, RUNG_KEY, RUNG_NAME = 1, 3, 4, 5
#: The rungs resolution climbs in order, each its own propagation (:class:`Resolution`).
LADDER: tuple[int, ...] = (RUNG_LOCATOR, RUNG_IDENTIFIER, RUNG_NAME)
#: REQ-2281 (amended 2026-12-04, THE RUNG IS RECORDED): a link's ``rung``, by the rung number.
RUNGS: dict[int, str] = {
    RUNG_LOCATOR: "locator",
    RUNG_IDENTIFIER: "identifier",
    RUNG_KEY: "key",
    RUNG_NAME: "name",
}
#: A link's ``rung`` when a scored candidate put it there (rung 6: a fuzzy candidate, a name too
#: common to merge, an unmatched row's best candidate), never a merge.
RUNG_PROBABILISTIC = "probabilistic"
#: A link's ``rung`` when no rung resolved its row: a row alone in its hub row, or a closed
#: entity's unmatched row with no candidate ("A record alone in its group is unresolved").
RUNG_UNRESOLVED = "unresolved"


def _rung_name(rung: str) -> str:
    """The ``rung`` (:data:`RUNGS`) of the rung number ``rung`` (SQL)."""
    whens = " ".join(f"WHEN {n} THEN {_lit(name)}" for n, name in sorted(RUNGS.items()))
    return f"CASE {rung} {whens} END"


def _rung_case(node: str) -> str:
    """The rung of ``node`` (SQL)."""
    return (
        f"CASE WHEN {node} LIKE 'r|%' THEN {RUNG_LOCATOR} WHEN {node} LIKE 'i|%' "
        f"THEN {RUNG_IDENTIFIER} WHEN {node} LIKE 'a|%' THEN {RUNG_KEY} ELSE {RUNG_NAME} END"
    )


#: REQ-2281 (amended 2026-12-04): the prefix of a hub row's label once a rung resolved it. It sorts
#: after an authoritative key's or a vetoed row's pin ("0") and before every unresolved row's label
#: ("1"), so a later rung only adds unresolved rows to a resolved hub row, never the reverse, and an
#: unresolved row reaching two resolved hub rows on one rung joins the one with the least label.
LADDER_PIN = "0~"

#: The most label-propagation rounds a resolution runs: a component whose labels still move after
#: this many is refused by the entity's name, never left half-resolved.
MAX_ROUNDS = 200


def _lit(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _in_list(values: Iterable[str]) -> str:
    return ", ".join(_lit(v) for v in sorted(values))


def _key(entity_name: str, value_sql: str) -> str:
    return f"md5({_lit(entity_name + '|')} || {value_sql})"


def _create(ref: str, columns: tuple[tuple[str, str], ...]) -> str:
    cols = ", ".join(f"{name} {kind}" for name, kind in columns)
    return f"CREATE TABLE IF NOT EXISTS {ref} ({cols})"


def link_table_statements(ref: str) -> list[str]:
    """Link table ``ref`` created where it does not stand, and given every column it gained since
    (:data:`LINK_ADDED_COLUMNS`) where it does."""
    return [
        _create(ref, LINK_COLUMNS),
        *(f"ALTER TABLE {ref} ADD COLUMN IF NOT EXISTS {n} {k}" for n, k in LINK_ADDED_COLUMNS),
    ]


def _cols(columns: tuple[tuple[str, str], ...], prefix: str = "") -> str:
    return ", ".join(f"{prefix}{name}" for name, _ in columns)


def _transpile(sql: str, dialect: str) -> str:
    if dialect == "postgres":
        return sql
    from provisa.transpiler.transpile import transpile, transpile_to_trino

    # Provisa's transpiler, not sqlglot's: PostgreSQL's regexp_replace flag is no other engine's.
    # Trino's entry also writes a replacement's group reference as Trino does ($1, REQ-2374's
    # phonetic key).
    if dialect == "trino":
        return transpile_to_trino(sql, generated=False)
    return transpile(sql, dialect, generated=False)


def node_sql(role: str, key_space: str | None, value_sql: str) -> str:
    """The node a value of ``role`` in ``key_space`` is, as SQL: ``a|<table>|<v>`` (an
    authoritative key, REQ-2281 amended 2026-12-03), ``i|<kind>|<v>``, ``n||<v>`` or
    ``r|<space>|<v>`` (a row locator). Authoritative keys sort before identifiers, identifiers
    before names and names before row locators, so a component's least node is its authoritative
    key, else a name or identifier whenever it has one."""
    prefix = {KEY_ROLE: "a", "identifier": "i", "name": "n", LOCATOR: "r"}[role]
    space = key_space or ""
    return f"{_lit(prefix + '|' + space + '|')} || {value_sql}"


def _node_case(alias: str = "") -> str:
    return (
        f"CASE {alias}role WHEN '{KEY_ROLE}' THEN 'a|' || {alias}key_space || '|' || "
        f"{alias}norm_value WHEN 'identifier' THEN 'i|' || {alias}key_space || '|' || "
        f"{alias}norm_value WHEN 'name' THEN 'n||' || {alias}norm_value "
        f"WHEN '{LOCATOR}' THEN 'r|' || {alias}key_space || '|' || {alias}norm_value END"
    )


def hub_key_sql(entity_name: str, node: str, *, dialect: str = "postgres") -> str:
    """The hub key of the hub row whose least node is ``node`` (SQL), of entity ``entity_name``."""
    return _transpile(_key(entity_name, node), dialect)


def row_key_sql(entity_name: str, table_name: str, columns: Iterable[str], name_of=_ident) -> str:
    """The key of a source row of ``table_name``: the entity, the table and the row's key
    ``columns`` (its table's key, each as ``name_of`` names it) as text, hashed. A grounded edge
    source reads its rows by the same key, and a foreign key holding a row's single-column key
    locates that row by it (:mod:`provisa.entities.graph`)."""
    parts = " || '␟' || ".join(
        f"COALESCE(CAST({name_of(c)} AS TEXT), '')" for c in sorted(set(columns))
    )
    return f"md5({_lit(f'{entity_name}|{table_name}|')} || {parts})"


def value_sql(entity: Entity, grounding: Grounding, raw: str) -> str:
    """``raw``'s normalized value as ``grounding``'s role compares it: an alias of a name is
    matched as the name it stands for."""
    rules = effective_rules(
        entity.rules_for(grounding.role, grounding.key_space), grounding.column_rules
    )
    n = normalize_sql(raw, rules)
    if grounding.role != "name" or not entity.aliases:
        return n
    whens = " ".join(
        f"WHEN {_lit(alias)} THEN {_lit(canonical)}"
        for alias, canonical in sorted(entity.aliases.items())
    )
    return f"CASE {n} {whens} ELSE {n} END"


def _negative(entity: Entity, grounding: Grounding, raw: str) -> str:
    """The predicate dropping a name, identifier or column alias a negative alias names (as a name
    folds it)."""
    if not entity.negative_aliases or grounding.role not in ("name", "identifier", "alias"):
        return ""
    folded = normalize_sql(raw, effective_rules(entity.name_rules, grounding.column_rules))
    return f" AND ({folded} IS NULL OR {folded} NOT IN ({_in_list(entity.negative_aliases)}))"


def _alias_pieces(grounding: Grounding) -> str:
    """REQ-2281 (amended 2026-12-03): the rows of ``r`` as one row per alias ``grounding``'s
    column holds (``row_key``, ``seen_at``, ``raw_value``): an array's elements, the text split on
    the separator with each piece trimmed and empty pieces dropped, or the text itself."""
    column = _ident(grounding.column_name)
    if grounding.array:
        return (
            "SELECT row_key, seen_at, CAST(piece AS TEXT) AS raw_value FROM (SELECT row_key, "
            f"seen_at, unnest({column}) AS piece FROM r WHERE {column} IS NOT NULL) p"
        )
    if grounding.separator is not None:
        split = f"string_to_array(CAST({column} AS TEXT), {_lit(grounding.separator)})"
        return (
            "SELECT row_key, seen_at, raw_value FROM (SELECT row_key, seen_at, TRIM(piece) AS "
            f"raw_value FROM (SELECT row_key, seen_at, unnest({split}) AS piece FROM r "
            f"WHERE {column} IS NOT NULL) p) t WHERE raw_value <> ''"
        )
    return f"SELECT row_key, seen_at, CAST({column} AS TEXT) AS raw_value FROM r"


def _observed_norm(entity: Entity, grounding: Grounding) -> str:
    """The SQL normalizing one grounding's ``raw_value``: an alias by the entity's name rules
    (REQ-2281 amended 2026-12-03), an attribute as its text alone, else its role's rules."""
    if grounding.role == "alias":
        return normalize_sql(
            "raw_value", effective_rules(entity.name_rules, grounding.column_rules)
        )
    if grounding.role in ("attribute", KEY_ROLE):
        # An authoritative key is its text alone (REQ-2281 amended 2026-12-03).
        return "NULLIF(raw_value, '')"
    return value_sql(entity, grounding, "raw_value")


def _table_observations(entity: Entity, groundings: list[Grounding]) -> str:
    """Every observation of one table's grounded columns, and of its row locators, in the
    observation table's columns. Its rows are located by its key (REQ-2281 amended 2026-12-02);
    a table with no key is refused by name, never keyed by its values. An alias column observes
    one row per alias it holds (amended 2026-12-03)."""
    first = groundings[0]
    if not first.key_columns:
        raise EntityRefused(
            f"Table {first.table_name!r} has no key, declared or inferred, so the rows of entity "
            f"{entity.name!r} it holds cannot be located",
            "entity.table_without_key",
            entity=entity.name,
            table=first.table_name,
        )
    columns = sorted(
        {
            *first.key_columns,
            *(g.column_name for g in groundings),
            *(c for c, _ in first.locators),
        }
    )
    listed = ", ".join(_ident(c) for c in columns)
    dated = (
        "CAST(NULL AS TIMESTAMP)"
        if first.dating_column is None
        else f"CAST(MAX({_ident(first.dating_column)}) AS TIMESTAMP)"
    )
    rows = (
        f"SELECT {listed}, {dated} AS seen_at, "
        f"{row_key_sql(entity.name, first.table_name, first.key_columns)} AS row_key "
        f"FROM {first.table_ref} GROUP BY {listed}"
    )

    def observed(column: str, role: str, key_space: str | None, norm: str, extra: str) -> str:
        pieces = (
            _alias_pieces(by_column[column])
            if role == "alias"
            else f"SELECT row_key, seen_at, CAST({_ident(column)} AS TEXT) AS raw_value FROM r"
        )
        return (
            f"SELECT {_lit(entity.name)} AS entity, row_key, "
            f"{_lit(f'{first.table_name}.{column}')} AS source_ref, "
            f"{_lit(first.table_name)} AS source_table, {_lit(column)} AS source_column, "
            f"{_lit(role)} AS role, "
            f"{'CAST(NULL AS TEXT)' if key_space is None else _lit(key_space)} AS key_space, "
            f"raw_value, norm_value, seen_at FROM (SELECT row_key, seen_at, raw_value, "
            f"{norm} AS norm_value FROM ({pieces}) r0) r1 WHERE norm_value IS NOT NULL{extra}"
        )

    by_column = {g.column_name: g for g in groundings}
    parts = [
        observed(
            g.column_name,
            g.role,
            # An authoritative key's space is its table: no other source's key is in it.
            first.table_name if g.role == KEY_ROLE else g.key_space,
            _observed_norm(entity, g),
            _negative(entity, g, "raw_value"),
        )
        for g in sorted(groundings, key=lambda g: g.column_name)
    ]
    # A row locator's value is compared as its text alone: equal values in one space are one row.
    parts.extend(
        observed(column, LOCATOR, space, "NULLIF(raw_value, '')", "")
        for column, space in first.locators
    )
    return f"SELECT * FROM (WITH r AS ({rows}) {' UNION ALL '.join(parts)}) t"


def observation_select(entity: Entity, groundings: list[Grounding], domain_id: str) -> str | None:
    """The SELECT computing domain ``domain_id``'s observations of ``entity`` from its sources;
    None when the domain grounds none. It reads the sources only."""
    by_table: dict[tuple[str, str], list[Grounding]] = {}
    for g in groundings:
        if g.domain_id == domain_id:
            by_table.setdefault((g.table_name, g.table_ref), []).append(g)
    if not by_table:
        return None
    union = " UNION ALL ".join(
        _table_observations(entity, gs) for _, gs in sorted(by_table.items())
    )
    return f"SELECT {_cols(OBS_COLUMNS)} FROM ({union}) x"


def observation_store_statements(entity: Entity, ref: str, fresh: str | None) -> list[str]:
    """Replace ``entity``'s rows of observation table ``ref`` with the rows ``fresh`` selects
    (None: none, as when the domain's last grounding of the entity is gone). Its rows of other
    entities stay."""
    out = [_create(ref, OBS_COLUMNS), f"DELETE FROM {ref} WHERE entity = {_lit(entity.name)}"]
    if fresh is not None:
        out.append(
            f"INSERT INTO {ref} ({_cols(OBS_COLUMNS)}) SELECT {_cols(OBS_COLUMNS)} FROM ({fresh}) f"
        )
    return out


def _canon_rank(entity: Entity, column: str) -> str:
    """A source table's rank among the canonical sources (the best of its grounded columns), or
    NULL for a table no canonical source is in."""
    ranks: dict[str, int] = {}
    for i, ref in enumerate(entity.canonical):
        table = ref.rsplit(".", 1)[0]
        ranks.setdefault(table, i)
    if not ranks:
        return "CAST(NULL AS INTEGER)"
    whens = " ".join(f"WHEN {_lit(t)} THEN {i}" for t, i in sorted(ranks.items()))
    return f"CASE {column} {whens} END"


def _withheld(exclusions: list[Exclusion], alias: str = "") -> str:
    """The links the exclusions withhold, as a predicate over a link row, or '' for none."""
    parts: list[str] = []
    whole = [e.hub_key for e in exclusions if e.whole_entity]
    if whole:
        parts.append(f"{alias}hub_key IN ({_in_list(whole)})")
    for e in exclusions:
        if e.whole_entity:
            continue
        assert e.table_name is not None and e.column_name is not None and e.raw_value is not None
        parts.append(
            f"({alias}domain_id = {_lit(e.domain_id or '')} AND {alias}source_table = "
            f"{_lit(e.table_name)} AND {alias}source_column = {_lit(e.column_name)} AND "
            f"{alias}raw_value = {_lit(e.raw_value)} AND {alias}hub_key = {_lit(e.hub_key)})"
        )
    return " OR ".join(parts)


def _ranking(rule: str) -> str:
    if rule == "most_recent":
        return "seen_at DESC NULLS LAST, length(raw_value) DESC, raw_value"
    return "length(raw_value) DESC, raw_value"


def attribute_rules(groundings: Iterable[Grounding], entity_name: str) -> dict[str, str]:
    """Each attribute's own survivorship rule, by attribute name. Two groundings of one attribute
    stating different rules are refused by name."""
    out: dict[str, str] = {}
    for g in groundings:
        if g.role != "attribute":
            continue
        assert g.key_space is not None and g.survivorship is not None
        held = out.setdefault(g.key_space, g.survivorship)
        if held != g.survivorship:
            raise EntityRefused(
                f"Attribute {g.key_space!r} of entity {entity_name!r} is chosen by {held!r} and "
                f"by {g.survivorship!r}",
                "entity.attribute_rule_conflict",
                entity=entity_name,
                attribute=g.key_space,
            )
    return out


#: REQ-2282: the ``source_ref`` of a found value's observation: the statistical model found it in
#: scanned text, so no source table or column holds it.
FOUND_SOURCE = "text:found"


def vocabulary_aliases(entity: Entity, column: Iterable[dict]) -> dict[str, str]:
    """REQ-2281 (amended 2026-12-03): the aliases the text scanner's vocabulary holds for
    ``entity`` (REQ-2282): its column aliases (``column``: the rows of its domains' column alias
    tables) that map to one name, then its steward's aliases over them. A negative alias is never
    one (the build observes none)."""
    out = {
        r["alias"]: r["canonical"]
        for r in column
        if not r["conflict"] and r["alias"] not in entity.negative_aliases
    }
    out.update(entity.aliases)
    return out


def found_observations(entity: Entity, found: Iterable[tuple[str, str]]) -> list[str]:
    """REQ-2282: each approved value the statistical model found (normalized by the entity's
    rules, and as displayed) as one name observation of its own row, beside the groundings' rows:
    it resolves into the hub row whose name it shares, or is a hub row of its own. An alias is
    matched as the name it stands for, and a negative alias is never observed. It has no source
    domain, so it is written to no domain's link table."""
    out: list[str] = []
    for norm, display in sorted(found):
        if norm in entity.negative_aliases:
            continue
        value = _lit(entity.aliases.get(norm, norm))
        out.append(
            f"SELECT {_lit(entity.name)} AS entity, "
            f"{_key(entity.name + '|' + FOUND_SOURCE, value)} AS row_key, "
            f"{_lit(FOUND_SOURCE)} AS source_ref, CAST(NULL AS TEXT) AS source_table, "
            "CAST(NULL AS TEXT) AS source_column, 'name' AS role, CAST(NULL AS TEXT) AS key_space, "
            f"{_lit(display)} AS raw_value, {value} AS norm_value, "
            "CAST(NULL AS TIMESTAMP) AS seen_at, CAST(NULL AS TEXT) AS domain_id"
        )
    return out


class Resolution:
    """The store statements resolving ``entity``'s observations in the observation tables of
    ``domains`` into hub rows, run as :meth:`setup`, then :meth:`step` and :meth:`advance` while
    :meth:`changed_sql` counts a moved label, then :meth:`next_stage` and the rounds again until it
    returns None, then :meth:`finish`.

    LADDER (REQ-2281 amended 2026-12-04). Each pass climbs the rungs of :data:`LADDER` in order,
    one stage each. A stage propagates labels over that rung's nodes alone; a row already resolved
    (``pin``) keeps its label, so a row the rung reaches it through joins its hub row, and two
    resolved hub rows never merge on a later rung's evidence. When the labels settle, every row
    sharing its label with another row is resolved by the rung and pinned: no later rung offers it
    elsewhere. A row no rung resolves is a hub row alone and the only kind of row probabilistic
    matching (fuzzy candidates, names too common to merge) ever proposes."""

    def __init__(
        self,
        entity: Entity,
        groundings: list[Grounding],
        exclusions: list[Exclusion],
        targets: BuildTargets,
        domains: Iterable[str],
        *,
        now: str,
        found: Iterable[tuple[str, str]] = (),
    ) -> None:
        self.entity = entity
        self.groundings = groundings
        self.exclusions = exclusions
        self.targets = targets
        self.domains = sorted(set(domains))
        self.now = now
        self.found = sorted(set(found))
        self._attributes = attribute_rules(groundings, entity.name)
        # REQ-2373: the first pass finds the components, the second resolves them with the
        # vetoed rows pinned (:meth:`next_stage`). Each pass climbs the ladder, one stage a rung.
        self._pass = 1
        self._stage = 0

    def _st(self, part: str) -> str:
        return self.targets.stage_ref(entity_stage_name(self.entity.name, part))

    def stages(self) -> list[str]:
        return [
            self._st(p)
            for p in (
                "raw",
                "als",
                "obs",
                "ids",
                "freq",
                "mm",
                "nw",
                "rn",
                "pin",
                "rr",
                "rk",
                "lab",
                "lab2",
                "nl",
                "pair",
                "row",
                "link",
                "hub",
                "blk",
                "cand",
            )
        ]

    def setup(self) -> list[str]:
        name = _lit(self.entity.name)
        self._pass = 1
        self._stage = 0
        out = [f"DROP TABLE IF EXISTS {ref}" for ref in self.stages()]
        selects = [
            f"SELECT {_cols(OBS_COLUMNS)}, {_lit(d)} AS domain_id "
            f"FROM {self.targets.obs_ref(d)} WHERE entity = {name}"
            for d in self.domains
        ]
        selects.extend(found_observations(self.entity, self.found))
        if selects:
            obs = " UNION ALL ".join(selects)
        else:
            obs = (
                "SELECT "
                + ", ".join(f"CAST(NULL AS {kind}) AS {col}" for col, kind in OBS_COLUMNS)
                + ", CAST(NULL AS TEXT) AS domain_id WHERE 1 = 0"
            )
        out.append(
            f"CREATE TABLE {self._st('raw')} AS SELECT o.*, "
            f"{_canon_rank(self.entity, 'o.source_table')} AS canon_rank FROM ({obs}) o"
        )
        out.extend(self._column_aliases())
        # REQ-2373: each row's identifier values, by domain and kind: what a veto compares.
        out.append(
            f"CREATE TABLE {self._st('ids')} AS SELECT DISTINCT row_key, domain_id, key_space, "
            f"norm_value FROM {self._st('obs')} WHERE role = 'identifier' "
            "AND domain_id IS NOT NULL"
        )
        out.extend(self._name_weights())
        minting = " AND o.canon_rank IS NOT NULL" if self.entity.mints_from_canonical else ""
        # REQ-2372: a name too common to merge is a node of its own row alone.
        node = (
            "CASE WHEN o.role = 'name' AND NOT w.merges THEN 'n|' || o.row_key || '|' || "
            f"o.norm_value ELSE {_node_case('o.')} END"
        )
        # Each node's key space (a name's is NULL): what a row's recorded rung names.
        space = "CASE WHEN o.role = 'name' THEN CAST(NULL AS TEXT) ELSE o.key_space END"
        out.append(
            f"CREATE TABLE {self._st('rn')} AS SELECT row_key, node, key_space, "
            f"{_rung_case('node')} AS rung "
            f"FROM (SELECT DISTINCT o.row_key, {node} AS node, {space} AS key_space "
            f"FROM {self._st('obs')} o LEFT JOIN {self._st('nw')} w ON o.role = 'name' "
            f"AND w.norm_value = o.norm_value WHERE o.role <> 'attribute'{minting}) n"
        )
        out.append(f"CREATE TABLE {self._st('pin')} AS {self._key_pins()}")
        out.extend(self._start_rungs())
        out.extend(self._start_rung())
        return out

    def _start_rungs(self) -> list[str]:
        """REQ-2281 (amended 2026-12-04, THE RUNG IS RECORDED): the rows' recorded rungs (``rr``:
        row, rung, key space) at a pass's start: each authoritative row, resolved by its key alone
        (rung 4, its table the key space); every other row is recorded by the stage that first
        resolves it (:meth:`_record_rungs`)."""
        rr, rn = self._st("rr"), self._st("rn")
        return [
            f"DROP TABLE IF EXISTS {rr}",
            f"CREATE TABLE {rr} AS SELECT row_key, CAST({_lit(RUNGS[RUNG_KEY])} AS TEXT) AS rung, "
            f"MIN(key_space) AS key_space FROM {rn} WHERE node LIKE 'a|%' GROUP BY row_key",
        ]

    def _record_rungs(self) -> list[str]:
        """After a stage's labels settle, before its rows are pinned: each row the stage resolves
        and no earlier stage did, recorded with the stage's rung and the least key space of a node
        it shares with another row of its label (a name's is NULL)."""
        rr, rk, lab = self._st("rr"), self._st("rk"), self._st("lab")
        rung = _lit(RUNGS[LADDER[self._stage]])
        return [
            f"INSERT INTO {rr} (row_key, rung, key_space) SELECT l.row_key, {rung}, "
            f"MIN(r.key_space) FROM {lab} l JOIN {rk} r ON r.row_key = l.row_key "
            f"JOIN {rk} r2 ON r2.node = r.node AND r2.row_key <> r.row_key "
            f"JOIN {lab} l2 ON l2.row_key = r2.row_key AND l2.label = l.label "
            f"WHERE NOT EXISTS (SELECT 1 FROM {rr} x WHERE x.row_key = l.row_key) "
            "GROUP BY l.row_key"
        ]

    def _start_rung(self) -> list[str]:
        """The current stage's nodes (``rk``: the rows' nodes of its rung) and starting labels. A
        label is "1" and a node, "0" and a pinned row's values (an authoritative key or a vetoed
        row's identifiers), or ``LADDER_PIN`` and the label a rung resolved its hub row under: a
        pin sorts before every node, so a row a later rung reaches a resolved hub row through joins
        it, and a resolved row keeps its label. A hub key hashes the final label without that
        first character (:meth:`_final_labels`)."""
        rn, rk, lab, pin = self._st("rn"), self._st("rk"), self._st("lab"), self._st("pin")
        return [
            f"DROP TABLE IF EXISTS {rk}",
            f"CREATE TABLE {rk} AS SELECT row_key, node, key_space FROM {rn} "
            f"WHERE rung = {LADDER[self._stage]}",
            f"DROP TABLE IF EXISTS {lab}",
            f"CREATE TABLE {lab} AS SELECT r.row_key, COALESCE(p.label, '1' || MIN(r.node)) "
            f"AS label FROM {rk} r LEFT JOIN {pin} p ON p.row_key = r.row_key "
            "GROUP BY r.row_key, p.label",
        ]

    def _settle(self) -> list[str]:
        """After a stage's labels settle: every row sharing its label with another row is resolved
        by the rung (with another unresolved row, or into a resolved row's hub row) and pinned to
        that label, so no later rung offers it to another hub row."""
        lab, lab2, pin = self._st("lab"), self._st("lab2"), self._st("pin")
        return [
            *self._record_rungs(),
            f"DROP TABLE IF EXISTS {lab2}",
            f"CREATE TABLE {lab2} AS SELECT row_key, label FROM {pin} UNION ALL "
            f"SELECT l.row_key, CASE WHEN l.label LIKE '1%' THEN {_lit(LADDER_PIN)} || "
            f"SUBSTRING(l.label, 2) ELSE l.label END AS label FROM {lab} l "
            f"WHERE NOT EXISTS (SELECT 1 FROM {pin} p "
            f"WHERE p.row_key = l.row_key) AND l.label IN (SELECT label FROM {lab} "
            "GROUP BY label HAVING COUNT(*) > 1)",
            f"DROP TABLE {pin}",
            f"CREATE TABLE {pin} AS SELECT row_key, label FROM {lab2}",
            f"DROP TABLE {lab2}",
        ]

    def _final_labels(self) -> list[str]:
        """After a pass climbs every rung: each row's label (``lab``). A pinned row keeps its pin;
        a hub row the ladder resolved is labelled by its rows' least node, as a component was
        (so its key is the same on every refresh while that value stands), with the label it was
        resolved under appended where another such hub row has the same least node (two hub rows
        resolved apart sharing a later rung's value never share a key); a row no rung resolved is
        labelled by its own least node, which no other row holds."""
        rn, lab, pin = self._st("rn"), self._st("lab"), self._st("pin")
        groups = (
            f"SELECT p.label AS grp, MIN(r.node) AS least FROM {pin} p "
            f"JOIN {rn} r ON r.row_key = p.row_key GROUP BY p.label"
        )
        named = (
            f"SELECT grp, CASE WHEN grp NOT LIKE {_lit(LADDER_PIN + '%')} THEN grp "
            f"WHEN COUNT(CASE WHEN grp LIKE {_lit(LADDER_PIN + '%')} "
            "THEN 1 END) OVER (PARTITION BY least) > 1 THEN '1' || least || '␟' || "
            f"SUBSTRING(grp, {len(LADDER_PIN) + 1}) ELSE '1' || least END AS label "
            f"FROM ({groups}) g"
        )
        return [
            f"DROP TABLE IF EXISTS {lab}",
            f"CREATE TABLE {lab} AS SELECT r.row_key, COALESCE(MIN(g.label), '1' || MIN(r.node)) "
            f"AS label FROM {rn} r LEFT JOIN {pin} p ON p.row_key = r.row_key "
            f"LEFT JOIN ({named}) g ON g.grp = p.label GROUP BY r.row_key",
        ]

    def _key_pins(self) -> str:
        """The rows pinned from the first pass: none for a resolved entity; for a keyed one
        (REQ-2281 amended 2026-12-03) each authoritative row, pinned to its key, so no two of them
        ever share a hub row whatever else they share -- one entity record per authoritative row,
        with no matching step. Every other row takes the label of the authoritative row it
        reaches."""
        if not self.entity.keyed:
            return "SELECT CAST(NULL AS TEXT) AS row_key, CAST(NULL AS TEXT) AS label WHERE 1 = 0"
        return (
            f"SELECT row_key, '0' || MIN(node) AS label FROM {self._st('rn')} "
            "WHERE node LIKE 'a|%' GROUP BY row_key"
        )

    def _column_aliases(self) -> list[str]:
        """REQ-2281 (amended 2026-12-03): each column alias mapped to the names of the rows holding
        it (``als``: the alias, its least name and how many names it maps to), then the
        observations every later statement reads (``obs``): the column aliases' rows dropped, and
        a name that is an alias mapped to one name matched as that name. An alias mapped to two
        different names resolves to neither. A steward's alias overrides a column alias of the
        same alias: its names are folded already (:func:`value_sql`)."""
        raw, als, obs = self._st("raw"), self._st("als"), self._st("obs")
        steward = (
            f" AND a.norm_value NOT IN ({_in_list(self.entity.aliases)})"
            if self.entity.aliases
            else ""
        )
        cols = ", ".join(
            "CASE WHEN r.role = 'name' AND m.canonicals = 1 THEN m.canonical "
            "ELSE r.norm_value END AS norm_value"
            if name == "norm_value"
            else f"r.{name}"
            for name, _ in OBS_COLUMNS
        )
        return [
            f"CREATE TABLE {als} AS SELECT a.norm_value AS alias, MIN(n.norm_value) AS canonical, "
            f"COUNT(DISTINCT n.norm_value) AS canonicals FROM {raw} a JOIN {raw} n "
            "ON n.row_key = a.row_key AND n.role = 'name' "
            f"WHERE a.role = 'alias' AND n.norm_value <> a.norm_value{steward} "
            "GROUP BY a.norm_value",
            f"CREATE TABLE {obs} AS SELECT {cols}, r.domain_id, r.canon_rank FROM {raw} r "
            f"LEFT JOIN {als} m ON m.alias = r.norm_value WHERE r.role <> 'alias'",
        ]

    def _name_weights(self) -> list[str]:
        """REQ-2372: each normalized name's frequency among the entity's name rows, the entity's
        m estimated from its confirmed pairs (rows sharing an identifier value) whose names
        agree, and each name's exact band weight, score and whether it merges."""
        obs, ids = self._st("obs"), self._st("ids")
        freq, mm, nw = self._st("freq"), self._st("mm"), self._st("nw")
        named = f"SELECT DISTINCT row_key, norm_value FROM {obs} WHERE role = 'name'"
        pairs = (
            f"SELECT DISTINCT x.row_key AS a, y.row_key AS b FROM {ids} x JOIN {ids} y "
            "ON y.key_space = x.key_space AND y.norm_value = x.norm_value AND x.row_key < y.row_key"
        )
        agreeing = (
            "SELECT p.a, p.b, MAX(CASE WHEN nb.row_key IS NULL THEN 0 ELSE 1 END) AS agree "
            f"FROM ({pairs}) p JOIN (SELECT DISTINCT row_key FROM {obs} WHERE role = 'name') hb "
            f"ON hb.row_key = p.b JOIN ({named}) na ON na.row_key = p.a "
            f"LEFT JOIN ({named}) nb ON nb.row_key = p.b AND nb.norm_value = na.norm_value "
            "GROUP BY p.a, p.b"
        )
        threshold = self.entity.name_frequency_threshold
        merges = "TRUE" if threshold is None else f"frequency <= {float(threshold)!r}"
        frequencies = (
            "SELECT f.norm_value, f.n AS rows_n, t.total, "
            "CAST(f.n AS DOUBLE PRECISION) / t.total AS frequency, mm.m, mm.pairs AS m_pairs "
            f"FROM {freq} f CROSS JOIN (SELECT COUNT(DISTINCT row_key) AS total FROM {obs} "
            f"WHERE role = 'name') t CROSS JOIN {mm} mm"
        )
        return [
            f"CREATE TABLE {freq} AS SELECT norm_value, COUNT(DISTINCT row_key) AS n FROM {obs} "
            "WHERE role = 'name' GROUP BY norm_value",
            f"CREATE TABLE {mm} AS SELECT pairs, {m_sql('agree', 'pairs')} AS m FROM ("
            f"SELECT COUNT(*) AS pairs, COALESCE(SUM(agree), 0) AS agree FROM ({agreeing}) a) c",
            f"CREATE TABLE {nw} AS SELECT norm_value, rows_n, total, frequency, m, m_pairs, "
            f"{weight_sql('m', 'frequency')} AS weight, {score_sql('m', 'frequency')} AS score, "
            f"{merges} AS merges FROM ({frequencies}) x",
        ]

    def step(self) -> list[str]:
        rn, lab, lab2, nl = self._st("rk"), self._st("lab"), self._st("lab2"), self._st("nl")
        pin = self._st("pin")
        return [
            f"DROP TABLE IF EXISTS {nl}",
            f"CREATE TABLE {nl} AS SELECT rn.node, MIN(l.label) AS label FROM {rn} rn "
            f"JOIN {lab} l ON l.row_key = rn.row_key GROUP BY rn.node",
            f"DROP TABLE IF EXISTS {lab2}",
            # A pinned row keeps its pin; every other row takes the least label it reaches.
            f"CREATE TABLE {lab2} AS SELECT rn.row_key, COALESCE(MIN(p.label), MIN(nl.label)) "
            f"AS label FROM {rn} rn JOIN {nl} nl ON nl.node = rn.node "
            f"LEFT JOIN {pin} p ON p.row_key = rn.row_key GROUP BY rn.row_key",
        ]

    def changed_sql(self) -> str:
        return (
            f"SELECT COUNT(*) FROM {self._st('lab2')} n JOIN {self._st('lab')} o "
            "ON o.row_key = n.row_key WHERE n.label <> o.label"
        )

    def advance(self) -> list[str]:
        lab, lab2 = self._st("lab"), self._st("lab2")
        return [
            f"DROP TABLE {lab}",
            f"CREATE TABLE {lab} AS SELECT row_key, label FROM {lab2}",
            f"DROP TABLE {lab2}",
        ]

    def next_stage(self) -> list[str] | None:
        """After a stage's labels settle, the statements starting the next: the rows the rung
        resolved pinned, then the next rung's stage. After the first pass's last rung, REQ-2373:
        the final labels, then every pair of rows of one hub row and one domain that hold one
        identifier kind scored (a conflicting pair's score forced to 0), each row of a vetoed pair
        pinned, and the second pass started from its first rung. None after the second pass's
        last rung (:meth:`finish` settles it)."""
        if self._pass == 2 and self._stage == len(LADDER) - 1:
            return None
        out = self._settle()
        if self._stage < len(LADDER) - 1:
            self._stage += 1
            return out + self._start_rung()
        out += self._final_labels()
        self._pass, self._stage = 2, 0
        ids, lab = self._st("ids"), self._st("lab")
        pair, pin = self._st("pair"), self._st("pin")
        kinds = f"SELECT DISTINCT row_key, domain_id, key_space FROM {ids}"
        shared = (
            f"EXISTS (SELECT 1 FROM {ids} x JOIN {ids} y ON y.key_space = x.key_space "
            "AND y.norm_value = x.norm_value WHERE x.row_key = a.row_key "
            "AND y.row_key = b.row_key AND x.key_space = a.key_space)"
        )
        conflicting = (
            f"SELECT DISTINCT a.row_key, a.key_space FROM {pair} p JOIN ({kinds}) a "
            "ON a.row_key IN (p.a_key, p.b_key) AND a.key_space = p.key_space WHERE p.score = 0"
        )
        signature = (
            f"SELECT c.row_key, '0' || STRING_AGG('i|' || i.key_space || '|' || i.norm_value, "
            "'␟' ORDER BY i.key_space, i.norm_value) AS label "
            f"FROM ({conflicting}) c JOIN {ids} i ON i.row_key = c.row_key "
            "AND i.key_space = c.key_space GROUP BY c.row_key"
        )
        # A keyed entity's authoritative rows are each pinned to their key already, and only they
        # mint hub rows, so a veto pins nothing more.
        pins = self._key_pins() if self.entity.keyed else signature
        return [
            *out,
            f"CREATE TABLE {pair} AS SELECT a.row_key AS a_key, b.row_key AS b_key, a.key_space, "
            "SUBSTRING(la.label, 2) AS joined_by, "
            f"CAST(CASE WHEN {shared} THEN 1.0 ELSE 0.0 END AS DOUBLE PRECISION) AS score "
            f"FROM ({kinds}) a JOIN ({kinds}) b ON b.domain_id = a.domain_id "
            "AND b.key_space = a.key_space AND a.row_key < b.row_key "
            f"JOIN {lab} la ON la.row_key = a.row_key "
            f"JOIN {lab} lb ON lb.row_key = b.row_key AND lb.label = la.label",
            f"DROP TABLE {pin}",
            f"CREATE TABLE {pin} AS {pins}",
            *self._start_rungs(),
            *self._start_rung(),
        ]

    def not_converged(self) -> EntityRefused:
        return EntityRefused(
            f"Entity {self.entity.name!r} did not resolve within {MAX_ROUNDS} rounds",
            "entity.resolution_not_converged",
            entity=self.entity.name,
        )

    # -- after the labels settle -----------------------------------------------------------------

    def _conflicts(self, a: str, b: str) -> str:
        """REQ-2373: whether rows ``a`` and ``b`` (SQL row keys) conflict: of one domain, holding
        values of one identifier kind and sharing none of them."""
        ids = self._st("ids")
        return (
            f"EXISTS (SELECT 1 FROM {ids} x JOIN {ids} y ON y.domain_id = x.domain_id "
            f"AND y.key_space = x.key_space WHERE x.row_key = {a} AND y.row_key = {b} "
            f"AND NOT EXISTS (SELECT 1 FROM {ids} x2 JOIN {ids} y2 ON y2.key_space = x2.key_space "
            f"AND y2.norm_value = x2.norm_value WHERE x2.row_key = {a} AND y2.row_key = {b} "
            "AND x2.key_space = x.key_space))"
        )

    def _rows(self) -> str:
        """Each resolved row's hub key, score and match."""
        e = self.entity
        rn, lab = self._st("rn"), self._st("lab")
        nw = self._st("nw")
        # REQ-2372: a row reached through a name scores the best name it shares.
        strength = (
            f"SELECT rn.row_key, MAX(CASE WHEN rn.node LIKE 'i|%' OR rn.node LIKE 'a|%' THEN 1 "
            f"WHEN rn.node LIKE 'r|%' AND c.n > 1 THEN 1 ELSE 0 END) AS strong, "
            "MAX(CASE WHEN rn.node LIKE 'n||%' AND c.n > 1 THEN w.score END) AS name_score, "
            "MAX(CASE WHEN rn.node LIKE 'a|%' THEN 1 ELSE 0 END) AS authoritative "
            f"FROM {rn} rn JOIN (SELECT node, COUNT(*) AS n FROM {rn} GROUP BY node) c "
            f"ON c.node = rn.node LEFT JOIN {nw} w ON rn.node = 'n||' || w.norm_value "
            "GROUP BY rn.row_key"
        )
        sizes = f"SELECT label, COUNT(*) AS size FROM {lab} GROUP BY label"
        score = "CASE WHEN s.strong = 1 OR z.size = 1 THEN 1.0 ELSE s.name_score END"
        match = "CASE WHEN s.strong = 1 OR z.size = 1 THEN 'exact' ELSE 'name' END"
        # REQ-2281 (amended 2026-12-04): a row a rung resolved shares its hub row with another row
        # (an authoritative row is resolved by its key alone); a row alone is unresolved.
        resolved = "CASE WHEN z.size > 1 OR s.authoritative = 1 THEN TRUE ELSE FALSE END"
        # REQ-2281 (amended 2026-12-04, THE RUNG IS RECORDED): a resolved row's rung is the one its
        # stage recorded (``rr``); a row no rung resolved is unresolved. A resolved row with no
        # recorded rung keeps a NULL rung, never a default: the build's tests refuse one.
        rung = (
            f"CASE WHEN rr.rung IS NOT NULL THEN rr.rung WHEN NOT ({resolved}) "
            f"THEN {_lit(RUNG_UNRESOLVED)} END"
        )
        minted = (
            f"SELECT l.row_key, {_key(e.name, 'SUBSTRING(l.label, 2)')} AS hub_key, "
            f"CAST({score} AS DOUBLE PRECISION) AS score, {match} AS match, {resolved} AS resolved, "
            f"{rung} AS rung, rr.key_space AS rung_key_space "
            f"FROM {lab} l JOIN ({strength}) s ON s.row_key = l.row_key "
            f"JOIN ({sizes}) z ON z.label = l.label "
            f"LEFT JOIN {self._st('rr')} rr ON rr.row_key = l.row_key "
            "WHERE l.label NOT LIKE '1r|%'"
        )
        if not e.mints_from_canonical:
            return minted
        # A closed entity's other rows link to the canonical hub row they share a node with, by
        # the earliest rung that reaches one (REQ-2281 amended 2026-12-04), never to one holding a
        # row they conflict with (REQ-2373).
        obs = self._st("obs")
        nl = f"SELECT rn.node, l.label FROM {rn} rn JOIN {lab} l ON l.row_key = rn.row_key"
        candidates = (
            f"SELECT DISTINCT o.row_key, nl.label, CASE WHEN nl.node LIKE 'n|%' THEN 0 ELSE 1 END "
            f"AS strong, {_rung_case('nl.node')} AS rung, w.score AS name_score, "
            "CASE WHEN o.role = 'name' THEN CAST(NULL AS TEXT) ELSE o.key_space END "
            f"AS rung_key_space FROM {obs} o JOIN ({nl}) nl "
            f"ON nl.node = {_node_case('o.')} LEFT JOIN {nw} w ON nl.node = 'n||' || w.norm_value "
            f"WHERE o.role <> 'attribute' AND o.canon_rank IS NULL "
            "AND nl.label NOT LIKE '1r|%'"
        )
        allowed = (
            f"SELECT c.* FROM ({candidates}) c WHERE NOT EXISTS (SELECT 1 FROM {lab} m "
            f"WHERE m.label = c.label AND {self._conflicts('c.row_key', 'm.row_key')})"
        )
        linked = (
            f"SELECT row_key, {_key(e.name, 'SUBSTRING(label, 2)')} AS hub_key, "
            "CAST(CASE WHEN strong = 1 THEN 1.0 ELSE name_score END AS DOUBLE PRECISION) "
            "AS score, CASE WHEN strong = 1 THEN 'exact' ELSE 'name' END AS match, "
            f"TRUE AS resolved, {_rung_name('rung')} AS rung, rung_key_space "
            "FROM (SELECT row_key, label, strong, name_score, rung, rung_key_space, ROW_NUMBER() "
            f"OVER (PARTITION BY row_key ORDER BY rung, name_score DESC, label, rung_key_space) "
            "AS rn "
            f"FROM ({allowed}) c) b "
            "WHERE rn = 1"
        )
        return f"{minted} UNION ALL {linked}"

    def finish(self) -> list[str]:
        """Every statement after the labels settle: links, hub, values, the vetoed pairs, the
        name weights, the candidates of names too common to merge, then (for a closed entity) the
        unmatched rows and (with a threshold) the fuzzy candidates."""
        e = self.entity
        obs, row, link = self._st("obs"), self._st("row"), self._st("link")
        # The second pass's last rung settles here (:meth:`next_stage`).
        out = [*self._settle(), *self._final_labels(), f"CREATE TABLE {row} AS {self._rows()}"]
        linked = (
            f"SELECT o.entity, r.hub_key, o.source_ref, o.source_table, o.source_column, "
            "o.raw_value, o.norm_value, o.role, o.key_space, o.row_key, r.score, r.match, "
            "r.rung, r.rung_key_space, "
            f"o.seen_at, o.domain_id, o.canon_rank, r.resolved FROM {obs} o JOIN {row} r "
            f"ON r.row_key = o.row_key WHERE o.role <> {_lit(LOCATOR)}"
        )
        withheld = _withheld(self.exclusions)
        if withheld:
            linked = f"SELECT * FROM ({linked}) k WHERE NOT ({withheld})"
        out.append(f"CREATE TABLE {link} AS {linked}")
        for d in self.domains:
            ref = self.targets.link_ref(d)
            out.extend(link_table_statements(ref))
            out.append(f"DELETE FROM {ref} WHERE entity = {_lit(e.name)}")
            out.append(
                f"INSERT INTO {ref} ({_cols(LINK_COLUMNS)}) SELECT {_cols(LINK_COLUMNS)} "
                f"FROM {link} WHERE domain_id = {_lit(d)}"
            )
        out.extend(self._hub())
        out.extend(self._values())
        out.extend(self._vetoes())
        out.extend(self._weights())
        out.extend(self._common())
        out.extend(self._blocking())
        out.extend(self._alias_listing())
        if e.mints_from_canonical:
            out.extend(self._unmatched())
        if e.fuzzy_threshold is not None:
            out.extend(self._fuzzy())
        out.extend(f"DROP TABLE IF EXISTS {ref}" for ref in self.stages())
        return out

    def _vetoed_pairs(self) -> str:
        """REQ-2373: every vetoed pair (row keys, kind, the node it would have joined by, score
        0): the first pass's, and for a closed entity each other row's conflict with a row of the
        canonical hub row it shares a node with."""
        pairs = f"SELECT a_key, b_key, key_space, joined_by, score FROM {self._st('pair')} "
        pairs += "WHERE score = 0"
        if not self.entity.mints_from_canonical:
            return pairs
        obs, rn, lab, ids = self._st("obs"), self._st("rn"), self._st("lab"), self._st("ids")
        shared = (
            f"SELECT DISTINCT o.row_key AS a_key, m.row_key AS b_key, SUBSTRING(l.label, 2) "
            f"AS joined_by FROM {obs} o JOIN {rn} r ON r.node = {_node_case('o.')} "
            f"JOIN {lab} l ON l.row_key = r.row_key JOIN {lab} m ON m.label = l.label "
            "WHERE o.role <> 'attribute' AND o.canon_rank IS NULL"
        )
        kinds = (
            f"SELECT DISTINCT s.a_key, s.b_key, x.key_space, s.joined_by FROM ({shared}) s "
            f"JOIN {ids} x ON x.row_key = s.a_key JOIN {ids} y ON y.row_key = s.b_key "
            "AND y.domain_id = x.domain_id AND y.key_space = x.key_space"
        )
        disjoint = (
            f"SELECT a_key, b_key, key_space, joined_by, CAST(0.0 AS DOUBLE PRECISION) AS score "
            f"FROM ({kinds}) k WHERE NOT EXISTS (SELECT 1 FROM {ids} x JOIN {ids} y "
            "ON y.key_space = x.key_space AND y.norm_value = x.norm_value "
            "WHERE x.row_key = k.a_key AND y.row_key = k.b_key AND x.key_space = k.key_space)"
        )
        return f"{pairs} UNION ALL {disjoint}"

    def _vetoes(self) -> list[str]:
        """REQ-2373: each domain's vetoed pairs of ``entity``, with both rows' hub keys, tables,
        identifier columns and values, names and row keys, replacing the entity's last ones."""
        e = self.entity
        obs, row = self._st("obs"), self._st("row")
        name = (
            "SELECT row_key, raw_value AS name FROM (SELECT row_key, raw_value, ROW_NUMBER() "
            f"OVER (PARTITION BY row_key ORDER BY raw_value) AS rn FROM {obs} "
            "WHERE role = 'name') n WHERE rn = 1"
        )
        pairs = self._vetoed_pairs()
        both = (
            f"SELECT a_key, b_key, key_space, joined_by, score FROM ({pairs}) p UNION ALL "
            f"SELECT b_key, a_key, key_space, joined_by, score FROM ({pairs}) q"
        )
        sides = []
        for side, key in (("a", "v.a_key"), ("b", "v.b_key")):
            sides.append(
                f"LEFT JOIN {row} {side}r ON {side}r.row_key = {key} "
                f"JOIN {obs} {side}o ON {side}o.row_key = {key} AND {side}o.role = 'identifier' "
                f"AND {side}o.key_space = v.key_space "
                f"LEFT JOIN ({name}) {side}n ON {side}n.row_key = {key}"
            )
        listed = (
            f"SELECT DISTINCT {_lit(e.name)} AS entity, v.key_space, v.joined_by, v.score, "
            + ", ".join(
                f"{s}r.hub_key AS {s}_hub_key, {s}o.source_table AS {s}_source_table, "
                f"{s}o.source_column AS {s}_source_column, {s}o.raw_value AS {s}_raw_value, "
                f"{s}n.name AS {s}_name, {s}o.row_key AS {s}_row_key"
                for s in ("a", "b")
            )
            + f", ao.domain_id FROM ({both}) v "
            + " ".join(sides)
            # Each pair of values once, the lesser first.
            + " WHERE ao.norm_value < bo.norm_value"
        )
        out: list[str] = []
        for d in self.domains:
            ref = self.targets.veto_ref(d)
            out.append(_create(ref, VETO_COLUMNS))
            out.append(f"DELETE FROM {ref} WHERE entity = {_lit(e.name)}")
            out.append(
                f"INSERT INTO {ref} ({_cols(VETO_COLUMNS)}) SELECT {_cols(VETO_COLUMNS)} "
                f"FROM ({listed}) x WHERE domain_id = {_lit(d)}"
            )
        return out

    def _alias_listing(self) -> list[str]:
        """REQ-2281 (amended 2026-12-03): each domain's column aliases of ``entity`` -- each alias
        with every name a row holding it has, its column and a spelling of it, and whether it
        maps to two different names (listed for a steward, resolving to neither) -- replacing the
        entity's last ones: what Context Health and the text scanner's vocabulary read."""
        e = self.entity
        raw, als = self._st("raw"), self._st("als")
        listed = (
            f"SELECT a.entity, a.norm_value AS alias, n.norm_value AS canonical, a.source_ref, "
            "a.source_table, a.source_column, MIN(a.raw_value) AS raw_value, "
            f"m.canonicals > 1 AS conflict, a.domain_id FROM {raw} a JOIN {raw} n "
            "ON n.row_key = a.row_key AND n.role = 'name' "
            f"JOIN {als} m ON m.alias = a.norm_value AND n.norm_value <> a.norm_value "
            "WHERE a.role = 'alias' GROUP BY a.entity, a.norm_value, n.norm_value, a.source_ref, "
            "a.source_table, a.source_column, m.canonicals, a.domain_id"
        )
        out: list[str] = []
        for d in self.domains:
            ref = self.targets.aliases_ref(d)
            out.append(_create(ref, ALIAS_COLUMNS))
            out.append(f"DELETE FROM {ref} WHERE entity = {_lit(e.name)}")
            out.append(
                f"INSERT INTO {ref} ({_cols(ALIAS_COLUMNS)}) SELECT {_cols(ALIAS_COLUMNS)} "
                f"FROM ({listed}) x WHERE domain_id = {_lit(d)}"
            )
        return out

    def _hub(self) -> list[str]:
        e = self.entity
        hub, stage, link = self.targets.hub_ref(e.name), self._st("hub"), self._st("link")
        ts = f"CAST({_lit(self.now)} AS TIMESTAMP)"
        # REQ-2281 (amended 2026-12-01): "a hub row's display name is the value from the
        # highest-ranked canonical source linked to it ... where no canonical source links to a
        # hub row, its display name comes from the entity's survivorship rule, and the hub row
        # shows that reason". A hub row no name grounding links to has none, and says so.
        named = (
            "SELECT hub_key, raw_value AS display_name, source_ref AS display_source, "
            "norm_value AS norm_name, CASE WHEN canon_rank IS NOT NULL THEN 'canonical' "
            f"ELSE {_lit('survivorship:' + e.survivorship)} END AS display_reason, "
            "ROW_NUMBER() OVER (PARTITION BY hub_key ORDER BY "
            "CASE WHEN canon_rank IS NULL THEN 1 ELSE 0 END, canon_rank, "
            f"{_ranking(e.survivorship)}) AS rn FROM {link} WHERE role = 'name'"
        )
        current = (
            f"SELECT k.hub_key, n.display_name, n.display_source, "
            "COALESCE(n.display_reason, 'no_name') AS display_reason, n.norm_name "
            f"FROM (SELECT DISTINCT hub_key FROM {link}) k "
            f"LEFT JOIN ({named}) n ON n.hub_key = k.hub_key AND n.rn = 1"
        )
        out = [_create(hub, HUB_COLUMNS), f"CREATE TABLE {stage} AS {current}"]
        sets = ", ".join(
            f"{c} = (SELECT s.{c} FROM {stage} s WHERE s.hub_key = {hub}.hub_key)"
            for c in ("display_name", "display_source", "display_reason", "norm_name")
        )
        out.append(
            f"UPDATE {hub} SET last_seen = {ts}, retired = FALSE, {sets} "
            f"WHERE hub_key IN (SELECT hub_key FROM {stage})"
        )
        out.append(
            f"UPDATE {hub} SET retired = TRUE "
            f"WHERE retired = FALSE AND hub_key NOT IN (SELECT hub_key FROM {stage})"
        )
        out.append(
            f"INSERT INTO {hub} ({_cols(HUB_COLUMNS)}) SELECT s.hub_key, s.display_name, "
            f"s.display_source, s.display_reason, s.norm_name, {ts}, {ts}, FALSE, FALSE "
            f"FROM {stage} s WHERE NOT EXISTS (SELECT 1 FROM {hub} h WHERE h.hub_key = s.hub_key)"
        )
        whole = [x.hub_key for x in self.exclusions if x.whole_entity]
        flag = f"hub_key IN ({_in_list(whole)})" if whole else "FALSE"
        out.append(f"UPDATE {hub} SET excluded = {flag}")
        return out

    def _values(self) -> list[str]:
        e = self.entity
        ref, link = self.targets.values_ref(e.name), self._st("link")
        top = f"SELECT hub_key, MIN(canon_rank) AS top FROM {link} GROUP BY hub_key"
        identifiers = (
            "SELECT hub_key, 'identifier' AS role, key_space, norm_value AS value, source_ref, "
            "reference, reason FROM (SELECT l.hub_key, l.key_space, l.norm_value, l.source_ref, "
            "COALESCE(l.canon_rank = t.top, FALSE) AS reference, "
            "CASE WHEN l.canon_rank IS NOT NULL THEN 'canonical' ELSE 'linked' END AS reason, "
            "ROW_NUMBER() OVER (PARTITION BY l.hub_key, l.key_space ORDER BY "
            "CASE WHEN l.canon_rank IS NULL THEN 1 ELSE 0 END, l.canon_rank, l.norm_value) AS rn "
            f"FROM {link} l JOIN ({top}) t ON t.hub_key = l.hub_key "
            "WHERE l.role = 'identifier') i WHERE rn = 1"
        )
        names = (
            "SELECT DISTINCT hub_key, 'name' AS role, CAST(NULL AS TEXT) AS key_space, "
            "norm_value AS value, CAST(NULL AS TEXT) AS source_ref, FALSE AS reference, "
            f"CAST(NULL AS TEXT) AS reason FROM {link} WHERE role = 'name'"
        )
        parts = [identifiers, names]
        if e.keyed:
            # REQ-2281 (amended 2026-12-03): a keyed hub row's authoritative key, its identity.
            parts.append(
                f"SELECT DISTINCT hub_key, {_lit(KEY_ROLE)} AS role, key_space, norm_value AS "
                "value, source_ref, TRUE AS reference, 'authoritative' AS reason "
                f"FROM {link} WHERE role = {_lit(KEY_ROLE)}"
            )
        for attribute, rule in sorted(self._attributes.items()):
            parts.append(
                "SELECT hub_key, 'attribute' AS role, key_space, raw_value AS value, source_ref, "
                "FALSE AS reference, reason FROM (SELECT hub_key, key_space, raw_value, "
                "source_ref, CASE WHEN canon_rank IS NOT NULL THEN 'canonical' "
                f"ELSE {_lit('survivorship:' + rule)} END AS reason, ROW_NUMBER() OVER "
                "(PARTITION BY hub_key ORDER BY CASE WHEN canon_rank IS NULL THEN 1 ELSE 0 END, "
                f"canon_rank, {_ranking(rule)}) AS rn FROM {link} WHERE role = 'attribute' "
                f"AND key_space = {_lit(attribute)}) a WHERE rn = 1"
            )
        return [
            _create(ref, VALUE_COLUMNS),
            f"DELETE FROM {ref} WHERE role <> 'broader'",
            f"INSERT INTO {ref} ({_cols(VALUE_COLUMNS)}) SELECT {_cols(VALUE_COLUMNS)} FROM ("
            + " UNION ALL ".join(parts)
            + ") v",
        ]

    def _weights(self) -> list[str]:
        """REQ-2372: each domain's names of ``entity`` with their weights, replacing the
        entity's last ones: what a pair's explanation reads."""
        e = self.entity
        obs, nw = self._st("obs"), self._st("nw")
        cols = _cols(WEIGHT_COLUMNS[1:], "w.")
        out: list[str] = []
        for d in self.domains:
            ref = self.targets.weights_ref(d)
            out.append(_create(ref, WEIGHT_COLUMNS))
            out.append(f"DELETE FROM {ref} WHERE entity = {_lit(e.name)}")
            out.append(
                f"INSERT INTO {ref} ({_cols(WEIGHT_COLUMNS)}) SELECT {_lit(e.name)}, {cols} "
                f"FROM {nw} w WHERE EXISTS (SELECT 1 FROM {obs} o WHERE o.role = 'name' "
                f"AND o.norm_value = w.norm_value AND o.domain_id = {_lit(d)})"
            )
        return out

    def _common(self) -> list[str]:
        """REQ-2372: each name too common to merge (its frequency above the entity's
        threshold), linked as a scored candidate (``candidate``) to every other hub row holding a
        row of the same name, scored by its exact band. A candidate never merges; an excluded
        link is never written as one, nor one between rows that conflict (REQ-2373), nor one of a
        row a deterministic rung resolved (REQ-2281 amended 2026-12-04)."""
        link, nw = self._st("link"), self._st("nw")
        scored = (
            "SELECT l.entity, o.hub_key, l.source_ref, l.source_table, l.source_column, "
            "l.raw_value, l.norm_value, l.role, l.key_space, l.row_key, "
            "CAST(w.score AS DOUBLE PRECISION) AS score, 'candidate' AS match, "
            f"{_lit(RUNG_PROBABILISTIC)} AS rung, CAST(NULL AS TEXT) AS rung_key_space, l.seen_at, "
            f"l.domain_id FROM {link} l JOIN {nw} w ON w.norm_value = l.norm_value "
            f"AND NOT w.merges JOIN (SELECT DISTINCT hub_key, norm_value FROM {link} "
            "WHERE role = 'name') o ON o.norm_value = l.norm_value AND o.hub_key <> l.hub_key "
            "WHERE l.role = 'name' AND NOT l.resolved"
        )
        where = (
            f"NOT EXISTS (SELECT 1 FROM {link} m WHERE m.hub_key = c.hub_key "
            f"AND {self._conflicts('c.row_key', 'm.row_key')})"
        )
        withheld = _withheld(self.exclusions)
        if withheld:
            where += f" AND NOT ({withheld})"
        out: list[str] = []
        for d in self.domains:
            ref = self.targets.link_ref(d)
            out.append(
                f"INSERT INTO {ref} ({_cols(LINK_COLUMNS)}) SELECT DISTINCT {_cols(LINK_COLUMNS)} "
                f"FROM ({scored}) c WHERE {where} AND domain_id = {_lit(d)}"
            )
        return out

    def _blocking(self) -> list[str]:
        """REQ-2374: each row's blocks (``blk``: row, domain, key, value), the candidate hub rows
        of each row (``cand``: the hub rows holding a row of a block of its, by an equi-join on
        the block, within blocks no larger than the entity's limit), and each domain's blocks past
        the limit, replacing the entity's last ones. Only fuzzy matching and a closed entity's
        unmatched rows read the candidates, so an entity with neither only clears its blocks."""
        e = self.entity
        obs, blk, cand, link = self._st("obs"), self._st("blk"), self._st("cand"), self._st("link")
        limit = int(e.block_size_limit)
        roles = {g.role for g in self.groundings} | ({"name"} if self.found else set())
        keys = effective_keys(e.blocking_keys, roles)
        selects = [
            f"SELECT row_key, domain_id, {_lit(k.spec)} AS block_key, {k.sql('norm_value')} "
            f"AS block_value FROM {obs} WHERE role = {_lit(k.role)}"
            + ("" if k.kind is None else f" AND key_space = {_lit(k.kind)}")
            for k in keys
        ]
        if not selects:
            selects = [
                "SELECT CAST(NULL AS TEXT) AS row_key, CAST(NULL AS TEXT) AS domain_id, "
                "CAST(NULL AS TEXT) AS block_key, CAST(NULL AS TEXT) AS block_value WHERE 1 = 0"
            ]
        within = (
            f"SELECT block_key, block_value FROM {blk} GROUP BY block_key, block_value "
            f"HAVING COUNT(*) <= {limit}"
        )
        over = (
            f"SELECT block_key, block_value, COUNT(*) AS size FROM {blk} "
            f"GROUP BY block_key, block_value HAVING COUNT(*) > {limit}"
        )
        compared = e.fuzzy_threshold is not None or e.mints_from_canonical
        out: list[str] = []
        for d in self.domains:
            ref = self.targets.blocks_ref(d)
            out.append(_create(ref, BLOCK_COLUMNS))
            out.append(f"DELETE FROM {ref} WHERE entity = {_lit(e.name)}")
        if not compared:
            return out
        out += [
            f"CREATE TABLE {blk} AS SELECT DISTINCT row_key, domain_id, block_key, block_value "
            f"FROM ({' UNION ALL '.join(selects)}) b "
            "WHERE block_value IS NOT NULL AND block_value <> ''",
            f"CREATE TABLE {cand} AS SELECT DISTINCT a.row_key, l.hub_key FROM {blk} a "
            f"JOIN ({within}) k ON k.block_key = a.block_key AND k.block_value = a.block_value "
            f"JOIN {blk} b ON b.block_key = a.block_key AND b.block_value = a.block_value "
            f"JOIN (SELECT DISTINCT row_key, hub_key FROM {link}) l ON l.row_key = b.row_key",
        ]
        for d in self.domains:
            out.append(
                f"INSERT INTO {self.targets.blocks_ref(d)} ({_cols(BLOCK_COLUMNS)}) SELECT {_lit(e.name)}, s.block_key, "
                f"s.block_value, s.size, {limit} FROM ({over}) s WHERE EXISTS (SELECT 1 FROM {blk} "
                "x WHERE x.block_key = s.block_key AND x.block_value = s.block_value "
                f"AND x.domain_id = {_lit(d)})"
            )
        return out

    def _unmatched(self) -> list[str]:
        """REQ-2281 (amended 2026-12-01): a closed entity's rows that link to no canonical hub
        row, each listed with its best candidate (by name similarity) among the hub rows sharing
        a block with it (REQ-2374) and that score."""
        e = self.entity
        obs, row = self._st("obs"), self._st("row")
        hub = self.targets.hub_ref(e.name)
        rows = (
            f"SELECT o.* FROM {obs} o WHERE o.role NOT IN ('attribute', {_lit(LOCATOR)}) "
            f"AND NOT EXISTS (SELECT 1 FROM {row} r WHERE r.row_key = o.row_key)"
        )
        sim = similarity_sql("u.norm_value", "h.norm_name")
        # REQ-2372: scored by the band the two names agree in, against the candidate's name.
        best = (
            "SELECT row_key, hub_key, score FROM (SELECT u.row_key, h.hub_key, "
            f"{pair_score_sql(sim, 'w')} AS score, ROW_NUMBER() OVER "
            f"(PARTITION BY u.row_key ORDER BY {sim} DESC, h.hub_key) AS rn "
            f"FROM ({rows}) u JOIN {self._st('cand')} p ON p.row_key = u.row_key "
            f"JOIN (SELECT hub_key, norm_name FROM {hub} WHERE retired = FALSE "
            "AND excluded = FALSE AND norm_name IS NOT NULL) h ON h.hub_key = p.hub_key "
            f"JOIN {self._st('nw')} w ON w.norm_value = h.norm_name "
            "WHERE u.role = 'name') c WHERE rn = 1"
        )
        listed = (
            "SELECT u.entity, b.hub_key, u.source_ref, u.source_table, u.source_column, "
            "u.raw_value, u.norm_value, u.role, u.key_space, u.row_key, "
            "CAST(b.score AS DOUBLE PRECISION) AS score, 'unmatched' AS match, "
            f"CASE WHEN b.hub_key IS NULL THEN {_lit(RUNG_UNRESOLVED)} "
            f"ELSE {_lit(RUNG_PROBABILISTIC)} END AS rung, CAST(NULL AS TEXT) AS rung_key_space, "
            f"u.seen_at, u.domain_id FROM ({rows}) u LEFT JOIN ({best}) b ON b.row_key = u.row_key"
        )
        out: list[str] = []
        for d in self.domains:
            ref = self.targets.link_ref(d)
            out.append(
                f"INSERT INTO {ref} ({_cols(LINK_COLUMNS)}) SELECT {_cols(LINK_COLUMNS)} "
                f"FROM ({listed}) x WHERE domain_id = {_lit(d)}"
            )
        return out

    def _fuzzy(self) -> list[str]:
        """REQ-2281 MATCHING: each name linked to a hub row, also linked as a scored candidate to
        every other in-service hub row sharing a block with its row (REQ-2374) whose name is
        similar enough (``fuzzy_threshold``), scored
        by the Levenshtein similarity band the two names agree in against the frequency of the
        candidate's name (REQ-2372). A candidate never merges; an excluded link is never written
        as one, nor one between rows that conflict (REQ-2373). Only a row no deterministic rung
        resolved is ever a candidate (REQ-2281 amended 2026-12-04)."""
        e = self.entity
        assert e.fuzzy_threshold is not None
        link, hub = self._st("link"), self.targets.hub_ref(e.name)
        sim = similarity_sql("l.norm_value", "h.norm_name")
        scored = (
            "SELECT l.entity, h.hub_key, l.source_ref, l.source_table, l.source_column, "
            "l.raw_value, l.norm_value, l.role, l.key_space, l.row_key, "
            f"CAST({pair_score_sql(sim, 'w')} AS DOUBLE PRECISION) AS score, 'fuzzy' AS match, "
            f"{_lit(RUNG_PROBABILISTIC)} AS rung, CAST(NULL AS TEXT) AS rung_key_space, "
            f"l.seen_at, l.domain_id, {sim} AS sim FROM {link} l "
            f"JOIN {self._st('cand')} p ON p.row_key = l.row_key "
            f"JOIN (SELECT hub_key, norm_name FROM {hub} WHERE retired = FALSE "
            "AND excluded = FALSE AND norm_name IS NOT NULL) h ON h.hub_key = p.hub_key "
            "AND h.hub_key <> l.hub_key "
            f"JOIN {self._st('nw')} w ON w.norm_value = h.norm_name WHERE l.role = 'name' "
            "AND NOT l.resolved"
        )
        where = (
            f"sim >= {float(e.fuzzy_threshold)!r} AND sim < 1 AND NOT EXISTS (SELECT 1 FROM {link} "
            f"m WHERE m.hub_key = c.hub_key AND {self._conflicts('c.row_key', 'm.row_key')})"
        )
        withheld = _withheld(self.exclusions)
        if withheld:
            where += f" AND NOT ({withheld})"
        out: list[str] = []
        for d in self.domains:
            ref = self.targets.link_ref(d)
            out.append(
                f"INSERT INTO {ref} ({_cols(LINK_COLUMNS)}) SELECT DISTINCT {_cols(LINK_COLUMNS)} "
                f"FROM ({scored}) c WHERE {where} AND domain_id = {_lit(d)}"
            )
        return out


def broader_statements(
    narrower: Entity,
    broader: Entity,
    narrower_domains: Iterable[str],
    broader_domains: Iterable[str],
    targets: BuildTargets,
) -> list[str]:
    """REQ-2281 (amended 2026-12-01): "a narrower term may be an entity of its own, and its hub
    rows map to the hub rows of the broader entity they resolve to". Each of ``narrower``'s hub
    rows, in its values table, names the ``broader`` hub rows its linked values resolve to there."""
    ref = targets.values_ref(narrower.name)
    out = [
        _create(ref, VALUE_COLUMNS),
        f"DELETE FROM {ref} WHERE role = 'broader' AND key_space = {_lit(broader.name)}",
    ]
    mine = [
        f"SELECT hub_key, source_ref, raw_value FROM {targets.link_ref(d)} "
        f"WHERE entity = {_lit(narrower.name)} AND match IN ('exact', 'name')"
        for d in sorted(set(narrower_domains))
    ]
    theirs = [
        f"SELECT hub_key, source_ref, raw_value FROM {targets.link_ref(d)} "
        f"WHERE entity = {_lit(broader.name)} AND match IN ('exact', 'name')"
        for d in sorted(set(broader_domains))
    ]
    if not mine or not theirs:
        return out
    out.append(
        f"INSERT INTO {ref} ({_cols(VALUE_COLUMNS)}) SELECT DISTINCT n.hub_key, 'broader', "
        f"{_lit(broader.name)}, b.hub_key, CAST(NULL AS TEXT), FALSE, CAST(NULL AS TEXT) "
        f"FROM ({' UNION ALL '.join(mine)}) n JOIN ({' UNION ALL '.join(theirs)}) b "
        "ON b.source_ref = n.source_ref AND b.raw_value = n.raw_value"
    )
    return out


def transpiled(statements: Iterable[str], dialect: str) -> list[str]:
    return [_transpile(sql, dialect) for sql in statements]
