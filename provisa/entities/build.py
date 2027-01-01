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
its table's key, declared or inferred (amended 2026-12-02, REQ-2141): inside a build ``row_key`` is
the row's locator, the entity, the table and the row's key values hashed
(:func:`provisa.entities.sql_tree.row_key_expr`), so two rows holding the same values are still two
rows, and a foreign key holding a row's key locates that row; a link served has the row's random
key in its place (KEYS, below). A table with no key is unresolvable and never reaches a build (``groundings.unresolvable_tables``).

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
locators is no hub row: a locator only joins rows, whose names or identifiers give the hub row. A
hub row's identity is its component's least name or identifier node, and its key is the one held
against that identity (KEYS, below), so it is the same on every refresh, every engine and in every
region while that value stands. A closed entity's hub rows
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

MERGE GUARDS (REQ-2375). Exact merges chain (A with B and B with C joins A with C), so once the
rows have resolved, a hub row that gathers more than the entity's hub size limit of rows, or values
of one identifier kind that no one row of their domain holds together, is held (stage tables
``hld`` and ``gat``): none of its rows merges, each being a hub row of its own, unresolved. Of a
closed or keyed entity, a canonical row alone in the held hub row keeps its hub row, and the rows
linked to it are listed as unmatched. The veto above parts two rows that share no value of a kind;
this holds what it lets through, rows each sharing a value with the next. Each held hub row is
listed in the held table of each domain holding a row of it, under the key it has when released,
which Context Health reads. A steward's release (``released``, a hub key) lets it merge, at every
refresh; a hub row kept apart is held as one no steward has decided is.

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

SUGGESTED IDENTITY (REQ-2281 amended 2026-12-01). An identity relationship no steward has confirmed
merges nothing. Each end's values are observed with the role ``suggested_locator`` in the
relationship's own space, kept apart from every node (stage table ``sug``), and once the rows have
resolved, a row at one end is a scored candidate of the hub row of the row at the other holding its
value, unless a rung resolved it. The score is the suggestion's confidence times the agreement of
the two rows' names (the best Levenshtein similarity between them); where either row has no name
there is none to agree, and the confidence alone is the score.

LINKS. Each source domain's link table holds each observation that resolved a row (its identifier,
name and key groundings; amended 2026-12-07, an attribute observation is never a link: it feeds
survivorship and the values table), with its hub key, a score and how it matched: ``exact`` (score 1: an identifier, a row locator shared with another
row, or a row alone in its hub row), ``name`` (reached through an equal normalized name, scored by
the best name weight it shares), ``candidate`` (a name too common to merge, a scored candidate of
another hub row holding it, or a row a suggested identity relationship joins to one of it), ``fuzzy`` (a scored candidate of another hub row by Levenshtein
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
domain's column alias table. The name an alias stands for only matches the row (amended 2026-12-14,
WHO SEES AN ENTITY'S VALUES): the row's link, and its hub row's name, keep the row's own value, and
the values table holds the other name under both columns it takes to know it (:func:`matched_ref`).
A steward's alias overrides a column alias of the same alias, and a
negative alias is never observed. The text scanner's vocabulary reads the column alias tables
(:func:`vocabulary_aliases`).

KEYED (REQ-2281 amended 2026-12-03, amendment cddda6318b). A keyed entity's authoritative key is
observed with the role ``key`` in its table's space, the node ``a|<table>|<key>``, which sorts
before every other node. Its table is the entity's one canonical source, so only its rows mint hub
rows, as a closed entity's canonical rows do, and each of them is pinned to its key from the first
pass, so two authoritative rows never share a hub row, whatever names or identifiers they share:
one hub row per authoritative row, whose identity is its key's node, with no matching step.
Every other row links to the authoritative row it shares a node with (an identity relationship's
row locator, or a name or identifier), or is listed as unmatched. No other source observes the key
role, so a key is compared with no other source's value.

KEYS (REQ-2394). A hub key and a link's row key are random v4 UUIDs, each held against what it is
the key of, derived from no value. Inside a build a hub row goes by its identity (:func:`identity_expr`: a digest
of the entity and the component's least node) and a source row by its locator
(``sql_tree.row_key_expr``); both stay in tables no reader is served.

* Both are minted by the org's model store (:mod:`provisa.entities.hub_keys`), so every region's
  build, a store built again from nothing and the text scanner give one hub row one key, and a
  linked row one. The store keeps the entity's (:data:`HUB_KEYS`, :data:`ROW_KEYS`).
* A row key is asked for once a row holds a value that may link it, and written in place of its
  locator as the links are put in place (:meth:`Resolution.placed`).
* NO IDENTITY IN A STATEMENT. What is asked is numbered in a stage table (:meth:`Resolution.asked`),
  read as rows, and the answer written back by its number (:meth:`Resolution.given`), so no
  statement, trace or error of an engine holds an identity or a locator.
* NONE IS LOST. An identity or a locator with no key once they are given fails the build
  (:meth:`Resolution.keyless`), before a row a reader is served is written.
* WHEN LABELS MOVE. A key belongs to its identity, never to the rows. Two hub rows that become one
  keep the key of the least node, and the other is retired; of the parts of a hub row that splits,
  the one holding its least node keeps its key, and each other part has its own identity's; a hub
  row whose least node changes has the new identity's key, and its old row is retired. A retired
  key is given to no other identity: only the same identity, returning, has it again.
* A source row that is gone keeps its row key, in the org's store and in the region's: one that
  returns has it again, whichever regions refreshed in between.

HUB AND VALUES. One hub table per entity, one row per resolved instance, refreshed in place: a key
present is kept or added (first seen when added, last seen now), a key absent is retired and never
deleted. Its display name is the name from the highest-ranked canonical source linked to it, else
the one the entity's survivorship rule picks, and the hub row shows which (``display_reason``).
Each entity's values table holds, per hub row, its normalized names, one identifier per kind
(``reference`` where it is the top canonical source's), each attribute's survivor by its own rule
after the canonical sources, and the broader entities' hub rows a narrower entity's rows resolve
to. A row locator is never one of them, nor written to a link table.
"""

# Requirements: REQ-2281, REQ-2372, REQ-2373, REQ-2374, REQ-2375

from __future__ import annotations

import functools
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from typing import ParamSpec, TypeVar

from sqlglot import exp

from provisa.compiler.naming import entity_stage_name
from provisa.entities.crosswalk import (
    DISAGREE,
    REFUSED_ROLE,
    Crosswalk,
    ResolvedCrosswalk,
    crosswalk_observations,
    refusal_key,
    refused_observations,
)
from provisa.entities.blocking import effective_keys
from provisa.entities.model import (
    KEY_ROLE,
    LISTED_ROLE,
    LOCATOR_ROLE,
    SOURCE_ROLE,
    SUGGESTED_ROLE,
    Entity,
    EntityRefused,
)
from provisa.entities.normalize import effective_rules, normalize_expr
from provisa.entities.sql_tree import (
    add_column,
    aliased,
    and_all,
    asc,
    boolean,
    c,
    case,
    cast,
    col,
    col_of,
    concat,
    count,
    create_as,
    create_table,
    delete,
    derived,
    desc,
    div,
    drop,
    eq,
    exists,
    func,
    gt,
    gte,
    in_list,
    in_query,
    in_values,
    insert,
    is_not_null,
    is_null,
    join,
    like,
    lit,
    lt,
    lte,
    names,
    neq,
    not_,
    null_of,
    num,
    or_all,
    over,
    paren,
    quoted_col,
    query,
    row_key_expr,
    row_number,
    select,
    string_agg,
    table_as,
    union,
    union_all,
    update,
    matched_name,
    value_expr,
)
from provisa.federation.placed_rows import PlacedRows, rows_replaced_by
from provisa.entities.weights import (
    m_expr,
    pair_score_expr,
    score_expr,
    similarity_expr,
    weight_expr,
)


@dataclass(frozen=True)
class Lookup:
    """REQ-2281 (amended 2026-12-03, LOOKUP IS A KIND): the table an attribute is looked up in: the
    lookup relationship, the table's registered name and the node the serving engine reads it by,
    its key column (what the referencing column holds) and the column that is the attribute."""

    relationship: str
    table_name: str
    table_ref: exp.Table
    key_column: str
    column_name: str


@dataclass(frozen=True)
class Grounding:
    """A grounding of an entity's term (or of a term that is a kind of it) with its confirmed
    role: its domain, its registered table name (what links record), the table node the serving
    engine reads the table by (``EngineRuntime.read_table``, REQ-913), its column, its role, its key space (an identifier's kind, an
    attribute's name; None for a name), the formatting rules the column adds, the column that
    dates its table's rows when the table declares one (its watermark column, REQ-260), an
    attribute's own survivorship rule, its table's key columns (what locates its rows, REQ-2281
    amended 2026-12-02) and its table's row locators: the columns through which an identity
    relationship joins its rows to another source table's, each with its space
    (``groundings.row_locators``), and those one only suggested does, each with the relationship
    and its confidence (``groundings.suggested_locators``)."""

    domain_id: str
    table_name: str
    table_ref: exp.Table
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
    suggested: tuple[tuple[str, str, float], ...] = ()
    #: An attribute read through this table's lookup of another: ``column_name`` is then the
    #: referencing column.
    lookup: Lookup | None = None
    #: REQ-2378: a computed column's expression over its table's stored columns, which the source
    #: holds no column of; None for a stored column.
    formula: exp.Expr | None = None
    #: The alias SQL serves the table by, where it has one: what a golden record's sources call it
    #: (a view is registered under a stored name no reader knows).
    table_alias: str | None = None

    @property
    def served_name(self) -> str:
        """The name SQL serves its table by, a key within its domain."""
        return self.table_alias or self.table_name

    @property
    def source_ref(self) -> str:
        if self.lookup is not None:
            return f"{self.lookup.table_name}.{self.lookup.column_name}"
        return f"{self.table_name}.{self.column_name}"


@dataclass(frozen=True)
class AliasList:
    """REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): an alias list of an
    entity: two columns of one table, a canonical column and an alias column, each row saying its
    alias is another name for its canonical value, and (AN ALIAS LIST MAY CARRY A SCORE) a numeric
    score column of the same table with a cutoff. Its rows give aliases only. Each column's
    formatting rules are added to the entity's name rules."""

    domain_id: str
    table_name: str
    table_ref: exp.Table
    canonical_column: str
    alias_column: str
    score_column: str | None = None
    cutoff: float | None = None
    canonical_rules: tuple[str, ...] = ()
    alias_rules: tuple[str, ...] = ()

    @property
    def source_ref(self) -> str:
        return f"{self.table_name}.{self.alias_column}"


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
    """Where the hub, the values table, the observation, link, veto, weights, blocks, held and alias
    tables and the stage tables live: as the table nodes the statements name them by (REQ-913)."""

    obs_ref: Callable[[str], exp.Table]
    veto_ref: Callable[[str], exp.Table]
    aliases_ref: Callable[[str], exp.Table]
    hub_table: Callable[[str], exp.Table]
    link_table: Callable[[str], exp.Table]
    stage_table: Callable[[str], exp.Table]
    values_table: Callable[[str], exp.Table]
    weights_table: Callable[[str], exp.Table]
    blocks_table: Callable[[str], exp.Table]
    held_table: Callable[[str], exp.Table]
    hub_keys_table: Callable[[str], exp.Table]
    row_keys_table: Callable[[str], exp.Table]


@dataclass(frozen=True)
class KeyKind:
    """REQ-2394: one kind of random key: ``name`` as the org's model store knows it
    (``hub_keys.HUB``, ``hub_keys.ROW``) and the two columns of its table in an entity's store:
    what a key is the key of, and the key."""

    name: str
    columns: tuple[tuple[str, str], tuple[str, str]]

    @property
    def of(self) -> str:
        return self.columns[0][0]

    @property
    def key(self) -> str:
        return self.columns[1][0]


#: REQ-2394: an entity's hub keys as its store holds them: each identity (:func:`identity_expr`)
#: and its key. Never served.
HUB_KEY_COLUMNS = (("identity", "TEXT"), ("hub_key", "TEXT"))
#: REQ-2394: an entity's row keys: each linked source row's locator (``sql_tree.row_key_expr``)
#: and its key. Never served.
ROW_KEY_COLUMNS = (("locator", "TEXT"), ("row_key", "TEXT"))
HUB_KEYS = KeyKind("hub", HUB_KEY_COLUMNS)
ROW_KEYS = KeyKind("row", ROW_KEY_COLUMNS)
#: The keys given to what a build asked for (:meth:`Resolution.asked`), by its number.
GIVEN_COLUMNS = (("place", "BIGINT"), ("given", "TEXT"))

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
    # REQ-2281 (amended 2026-12-08): an alias list row's canonical name, normalized, and its
    # score (1 with no score column); a suggested identity relationship's value has that
    # relationship's confidence as its score. NULL on every other row.
    ("canonical", "TEXT"),
    ("score", "DOUBLE PRECISION"),
    # The name SQL serves the row's table by: what a golden record's sources call it. Tables of one
    # registered name in one domain are told apart by it. NULL on a row of no source table (an
    # alias list's, a crosswalk's, a name found in text).
    ("served_name", "TEXT"),
)
#: REQ-2281 (amended 2026-12-08): the columns an observation table gained after it was first built,
#: each added where a standing table lacks it (V1: no migrations; an idempotent ADD COLUMN IF NOT
#: EXISTS, as :data:`LINK_ADDED_COLUMNS`).
OBS_ADDED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("canonical", "TEXT"),
    ("score", "DOUBLE PRECISION"),
    ("served_name", "TEXT"),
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
    # broader (a broader entity's hub row, key_space its name), or source (a table with a row
    # matched to the hub row, the value its name).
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

#: REQ-2281 (amended 2026-12-02): the observation role of a row locator (:data:`LOCATOR_ROLE`).
LOCATOR = LOCATOR_ROLE

#: REQ-2374: a block of an entity's rows past its block size limit, never compared: its key as
#: declared, its value, how many rows it holds and the limit it passed.
BLOCK_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("block_key", "TEXT"),
    ("block_value", "TEXT"),
    ("size", "BIGINT"),
    ("size_limit", "BIGINT"),
)

#: REQ-2375: a hub row held for a steward, in each domain holding a row of it: the key it has when
#: released, how many rows of every domain it gathers, the entity's limit, and the least name the
#: domain's rows of it hold (NULL where none does). One row per domain with no ``key_space``, then
#: one per identifier value it gathers from the domain where those are why it is held.
HELD_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entity", "TEXT"),
    ("hub_key", "TEXT"),
    ("size", "BIGINT"),
    ("size_limit", "BIGINT"),
    ("name", "TEXT"),
    ("key_space", "TEXT"),
    ("source_table", "TEXT"),
    ("source_column", "TEXT"),
    ("raw_value", "TEXT"),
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


def _rung_name(rung: exp.Expr) -> exp.Expr:
    """The ``rung`` (:data:`RUNGS`) of the rung number ``rung``."""
    return case([(num(n), lit(name)) for n, name in sorted(RUNGS.items())], this=rung)


#: REQ-2281 (amended 2026-12-04): the prefix of a hub row's label once a rung resolved it. It sorts
#: after an authoritative key's or a vetoed row's pin ("0") and before every unresolved row's label
#: ("1"), so a later rung only adds unresolved rows to a resolved hub row, never the reverse, and an
#: unresolved row reaching two resolved hub rows on one rung joins the one with the least label.
LADDER_PIN = "0~"
#: The columns of a resolution's recorded rungs (``rr``): a row, its rung and its key space.
_RUNG_COLUMNS: tuple[tuple[str, str], ...] = (
    ("row_key", "TEXT"),
    ("rung", "TEXT"),
    ("key_space", "TEXT"),
)

#: The columns of a resolution's stage table of new links (``placed``): a link table's, and the
#: domain whose link table each row is for.
_PLACED_COLUMNS: tuple[tuple[str, str], ...] = (*LINK_COLUMNS, ("domain_id", "TEXT"))

#: The most label-propagation rounds a resolution runs: a component whose labels still move after
#: this many is refused by the entity's name, never left half-resolved.
MAX_ROUNDS = 200


def create_links(table: exp.Table) -> exp.Create:
    """Link table ``table`` created where it does not stand. A refresh replaces an entity's rows
    of it in one step (:meth:`Resolution.placed`), which a store may lay it out for."""
    return rows_replaced_by(create_table(table.copy(), LINK_COLUMNS), "entity")


def link_table_statements(table: exp.Table) -> list[exp.Expr]:
    """Link table ``table`` created where it does not stand, and given every column it gained
    since (:data:`LINK_ADDED_COLUMNS`) where it does."""
    return [
        create_links(table),
        *(add_column(table.copy(), n, k) for n, k in LINK_ADDED_COLUMNS),
    ]


def _transpile(sql: str | exp.Expr, dialect: str) -> str:
    if dialect == "postgres":
        return sql if isinstance(sql, str) else sql.sql(dialect="postgres")
    from provisa.transpiler.transpile import transpile, transpile_to_trino

    # Provisa's transpiler, not sqlglot's: PostgreSQL's regexp_replace flag is no other engine's.
    # Trino's entry also writes a replacement's group reference as Trino does ($1, REQ-2374's
    # phonetic key).
    if dialect == "trino":
        return transpile_to_trino(sql, generated=False)
    return transpile(sql, dialect, generated=False)


def node_expr(role: str, key_space: str | None, value: exp.Expr) -> exp.Expr:
    """The node a value of ``role`` in ``key_space`` is: ``a|<table>|<v>`` (an authoritative key,
    REQ-2281 amended 2026-12-03), ``i|<kind>|<v>``, ``n||<v>`` or ``r|<space>|<v>`` (a row
    locator). Authoritative keys sort before identifiers, identifiers before names and names
    before row locators, so a component's least node is its authoritative key, else a name or
    identifier whenever it has one."""
    prefix = {KEY_ROLE: "a", "identifier": "i", "name": "n", LOCATOR: "r"}[role]
    return concat([lit(f"{prefix}|{key_space or ''}|"), value])


def _not_null(value: exp.Expr) -> exp.Is:
    return exp.Is(this=value, expression=exp.Null(), negate=True)


def _from_r() -> exp.Table:
    """The CTE ``r`` a table's observations read its rows from."""
    return exp.Table(this=exp.to_identifier("r"))


def _negative(entity: Entity, grounding: Grounding, raw: exp.Expr) -> exp.Expr | None:
    """The predicate dropping a name, identifier or column alias a negative alias names (as a name
    folds it); None where none is dropped."""
    if not entity.negative_aliases or grounding.role not in ("name", "identifier", "alias"):
        return None
    rules = effective_rules(entity.name_rules, grounding.column_rules)
    held = exp.Or(
        this=exp.Is(this=normalize_expr(raw.copy(), rules), expression=exp.Null()),
        expression=exp.Not(
            this=in_list(normalize_expr(raw.copy(), rules), entity.negative_aliases)
        ),
    )
    return exp.Paren(this=held)


def _carried(*names: str) -> list[exp.Expr]:
    return [col(n) for n in ("row_key", "seen_at", *names)]


def _alias_pieces(grounding: Grounding) -> exp.Select:
    """REQ-2281 (amended 2026-12-03): the rows of ``r`` as one row per alias ``grounding``'s
    column holds (``row_key``, ``seen_at``, ``raw_value``): an array's elements, the text split on
    the separator with each piece trimmed and empty pieces dropped, or the text itself."""
    column = grounding.column_name
    if grounding.array:
        pieces = select(
            [*_carried(), aliased(func("unnest", quoted_col(column)), "piece")],
            _from_r(),
            where=_not_null(quoted_col(column)),
        )
        return select(
            [*_carried(), aliased(cast(col("piece"), "TEXT"), "raw_value")], derived(pieces, "p")
        )
    if grounding.separator is not None:
        split = func("string_to_array", cast(quoted_col(column), "TEXT"), lit(grounding.separator))
        pieces = select(
            [*_carried(), aliased(func("unnest", split), "piece")],
            _from_r(),
            where=_not_null(quoted_col(column)),
        )
        trimmed = select(
            [*_carried(), aliased(exp.Trim(this=col("piece")), "raw_value")], derived(pieces, "p")
        )
        return select(
            _carried("raw_value"),
            derived(trimmed, "t"),
            where=exp.NEQ(this=col("raw_value"), expression=lit("")),
        )
    return select([*_carried(), aliased(cast(quoted_col(column), "TEXT"), "raw_value")], _from_r())


def _looked_up(column: str, lookup: Lookup) -> exp.Select:
    """The rows of ``r`` with the value each one's ``column`` looks up (``row_key``, ``seen_at``,
    ``raw_value``); a row looking up nothing gives none."""
    return select(
        [
            *(col(n, "r") for n in ("row_key", "seen_at")),
            aliased(cast(col(lookup.column_name, "l", quoted=True), "TEXT"), "raw_value"),
        ],
        _from_r(),
        joins=[
            (
                table_as(lookup.table_ref, "l"),
                eq(
                    cast(col(lookup.key_column, "l", quoted=True), "TEXT"),
                    cast(col(column, "r", quoted=True), "TEXT"),
                ),
            )
        ],
    )


def _text_alone(raw: exp.Expr) -> exp.Expr:
    """A value compared as its text alone: NULL where empty."""
    return func("nullif", raw, lit(""))


def _observed_norm(entity: Entity, grounding: Grounding) -> exp.Expr:
    """One grounding's ``raw_value`` normalized: an alias by the entity's name rules (REQ-2281
    amended 2026-12-03), an attribute as its text alone, else its role's rules."""
    raw = col("raw_value")
    if grounding.role == "alias":
        return normalize_expr(raw, effective_rules(entity.name_rules, grounding.column_rules))
    if grounding.role in ("attribute", KEY_ROLE):
        # An authoritative key is its text alone (REQ-2281 amended 2026-12-03).
        return _text_alone(raw)
    return value_expr(entity, grounding.role, grounding.key_space, grounding.column_rules, raw)


def _table_observations(entity: Entity, groundings: list[Grounding]) -> exp.Select:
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
            *(c for c, _, _ in first.suggested),
        }
    )
    dated = (
        null_of("TIMESTAMP")
        if first.dating_column is None
        else cast(func("max", quoted_col(first.dating_column)), "TIMESTAMP")
    )
    # REQ-2378: a computed column is read by its expression, under its name, as a stored one is.
    formulas = {g.column_name: g.formula for g in groundings if g.formula is not None}

    def value(column: str) -> exp.Expr:
        formula = formulas.get(column)
        return quoted_col(column) if formula is None else formula.copy()

    rows = select(
        [
            *(
                exp.alias_(value(c), c, quoted=True) if c in formulas else quoted_col(c)
                for c in columns
            ),
            aliased(dated, "seen_at"),
            aliased(row_key_expr(entity.name, first.table_name, first.key_columns), "row_key"),
        ],
        first.table_ref.copy(),
    )
    rows.set("group", exp.Group(expressions=[value(c) for c in columns]))

    def observed(
        column: str,
        role: str,
        key_space: str | None,
        norm: exp.Expr,
        extra: exp.Expr | None,
        score: float | None = None,
        lookup: Lookup | None = None,
    ) -> exp.Select:
        if role == "alias":
            pieces = _alias_pieces(by_column[column])
        elif lookup is not None:
            pieces = _looked_up(column, lookup)
        else:
            pieces = select(
                [*_carried(), aliased(cast(quoted_col(column), "TEXT"), "raw_value")], _from_r()
            )
        normalized = select(
            [*_carried("raw_value"), aliased(norm, "norm_value")], derived(pieces, "r0")
        )
        kept: exp.Expr = _not_null(col("norm_value"))
        if extra is not None:
            kept = exp.And(this=kept, expression=extra)
        return select(
            [
                aliased(lit(entity.name), "entity"),
                col("row_key"),
                aliased(
                    lit(
                        f"{first.table_name}.{column}"
                        if lookup is None
                        else f"{lookup.table_name}.{lookup.column_name}"
                    ),
                    "source_ref",
                ),
                aliased(lit(first.table_name), "source_table"),
                aliased(lit(column), "source_column"),
                aliased(lit(role), "role"),
                aliased(null_of("TEXT") if key_space is None else lit(key_space), "key_space"),
                *(col(c) for c in ("raw_value", "norm_value", "seen_at")),
                aliased(null_of("TEXT"), "canonical"),
                aliased(
                    null_of("DOUBLE PRECISION")
                    if score is None
                    else cast(num(score), "DOUBLE PRECISION"),
                    "score",
                ),
                aliased(lit(first.served_name), "served_name"),
            ],
            derived(normalized, "r1"),
            where=kept,
        )

    # An alias column's grounding, by column: a column may also be an attribute of the entity
    # (REQ-2281 amended 2026-12-07, ATTRIBUTES FROM THE TERM), observed once per role.
    by_column = {g.column_name: g for g in groundings if g.role == "alias"}
    parts = [
        observed(
            g.column_name,
            g.role,
            # An authoritative key's space is its table: no other source's key is in it.
            first.table_name if g.role == KEY_ROLE else g.key_space,
            _observed_norm(entity, g),
            _negative(entity, g, col("raw_value")),
            lookup=g.lookup,
        )
        for g in sorted(
            groundings,
            key=lambda g: (g.column_name, g.role, "" if g.lookup is None else g.source_ref),
        )
        # A locator source's column is observed as its locator, below.
        if g.role != LOCATOR
    ]
    # A row locator's value is compared as its text alone: equal values in one space are one row.
    parts.extend(
        observed(column, LOCATOR, space, _text_alone(col("raw_value")), None)
        for column, space in first.locators
    )
    # So is a suggested identity relationship's, in that relationship's own space, scored by its
    # confidence.
    parts.extend(
        observed(column, SUGGESTED_ROLE, rel, _text_alone(col("raw_value")), None, confidence)
        for column, rel, confidence in first.suggested
    )
    observations = union_all(parts)
    observations.set(
        "with_",
        exp.With(
            expressions=[exp.CTE(this=rows, alias=exp.TableAlias(this=exp.to_identifier("r")))]
        ),
    )
    return select([exp.Star()], derived(observations, "t"))


def _table_order(table: exp.Table) -> tuple[str, ...]:
    return tuple(part.name for part in table.parts)


def _list_observations(entity: Entity, listed: AliasList) -> exp.Select:
    """REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): one observation of role
    :data:`LISTED_ROLE` per row of alias list ``listed`` that gives an alias: its alias and its
    canonical value, each normalized by the entity's name rules (and its column's formatting
    rules), and its score. A row gives none when either value normalizes to nothing, when they
    are the same name, when its alias is a negative alias (never observed), or (AN ALIAS LIST MAY
    CARRY A SCORE) when a score column is named and its score is null or below the cutoff; with no
    score column every row counts and scores 1. A list row is no record of its table, so it is
    located by its values, never by the table's key."""
    alias_raw = cast(quoted_col(listed.alias_column), "TEXT")
    canonical_raw = cast(quoted_col(listed.canonical_column), "TEXT")
    score = (
        num(1.0)
        if listed.score_column is None
        else cast(quoted_col(listed.score_column), "DOUBLE PRECISION")
    )
    rows = select(
        [
            aliased(alias_raw, "raw_value"),
            aliased(
                normalize_expr(
                    alias_raw.copy(), effective_rules(entity.name_rules, listed.alias_rules)
                ),
                "norm_value",
            ),
            aliased(
                normalize_expr(
                    canonical_raw.copy(),
                    effective_rules(entity.name_rules, listed.canonical_rules),
                ),
                "canonical",
            ),
            aliased(cast(score, "DOUBLE PRECISION"), "score"),
        ],
        listed.table_ref.copy(),
    )
    kept: list[exp.Expr] = [
        is_not_null(col("norm_value")),
        is_not_null(col("canonical")),
        neq(col("norm_value"), col("canonical")),
    ]
    if entity.negative_aliases:
        kept.append(not_(in_list(col("norm_value"), entity.negative_aliases)))
    if listed.score_column is not None:
        kept.append(is_not_null(col("score")))
        if listed.cutoff is not None:
            kept.append(gte(col("score"), num(listed.cutoff)))
    located = func(
        "md5",
        concat(
            [
                lit(f"{entity.name}|{listed.table_name}|"),
                col("canonical"),
                lit("|"),
                col("norm_value"),
            ]
        ),
    )
    return select(
        [
            aliased(lit(entity.name), "entity"),
            aliased(located, "row_key"),
            aliased(lit(listed.source_ref), "source_ref"),
            aliased(lit(listed.table_name), "source_table"),
            aliased(lit(listed.alias_column), "source_column"),
            aliased(lit(LISTED_ROLE), "role"),
            aliased(null_of("TEXT"), "key_space"),
            col("raw_value"),
            col("norm_value"),
            aliased(null_of("TIMESTAMP"), "seen_at"),
            col("canonical"),
            col("score"),
            aliased(null_of("TEXT"), "served_name"),
        ],
        derived(rows, "l"),
        where=and_all(kept),
    )


def observation_select(
    entity: Entity,
    groundings: list[Grounding],
    domain_id: str,
    alias_lists: Iterable[AliasList] = (),
    crosswalks: Iterable[ResolvedCrosswalk] = (),
) -> exp.Select | None:
    """The SELECT computing domain ``domain_id``'s observations of ``entity`` from its sources
    and (REQ-2281 amended 2026-12-08) its alias lists in the domain; None when the domain holds
    neither. It reads the sources and the lists' tables only. REQ-2281 (amended 2026-12-24,
    ONE CANONICAL MDM TABLE): each MDM crosswalk table's row locators of the domain's tables, and
    the rows of the domain's crosswalk tables that are not applied
    (:mod:`provisa.entities.crosswalk`)."""
    by_table: dict[tuple[str, exp.Table], list[Grounding]] = {}
    for g in groundings:
        if g.domain_id == domain_id:
            by_table.setdefault((g.table_name, g.table_ref), []).append(g)
    lists = sorted(
        (a for a in alias_lists if a.domain_id == domain_id),
        key=lambda a: (a.table_name, a.alias_column, a.canonical_column),
    )
    walks = list(crosswalks)
    crossed: list[exp.Query] = [
        *crosswalk_observations(entity, walks, domain_id),
        *refused_observations(entity, walks, domain_id),
    ]
    for statement in crossed:
        _named(statement)
    if not by_table and not lists and not crossed:
        return None
    ordered = sorted(by_table.items(), key=lambda item: (item[0][0], _table_order(item[0][1])))
    union = union_all(
        [
            *(_table_observations(entity, gs) for _, gs in ordered),
            *(_list_observations(entity, a) for a in lists),
            *crossed,
        ]
    )
    return select(names(OBS_COLUMNS), derived(union, "x"))


def observation_store_statements(
    entity: Entity, table: exp.Table, fresh: exp.Query | None
) -> list[exp.Expr]:
    """Replace ``entity``'s rows of observation table ``table`` with the rows ``fresh`` selects
    (None: none, as when the domain's last grounding of the entity is gone). Its rows of other
    entities stay."""
    out: list[exp.Expr] = [
        create_table(table.copy(), OBS_COLUMNS),
        *(add_column(table.copy(), n, k) for n, k in OBS_ADDED_COLUMNS),
        delete(table.copy(), eq(col("entity"), lit(entity.name))),
    ]
    if fresh is not None:
        rows = select(names(OBS_COLUMNS), derived(fresh, "f"))
        out.append(insert(table.copy(), OBS_COLUMNS, rows))
    return out


def _canon_rank(entity: Entity, column: exp.Expr) -> exp.Expr:
    """A source table's rank among the canonical sources (the best of its grounded columns), or
    NULL for a table no canonical source is in."""
    ranks: dict[str, int] = {}
    for i, ref in enumerate(entity.canonical):
        table = ref.rsplit(".", 1)[0]
        ranks.setdefault(table, i)
    if not ranks:
        return null_of("INTEGER")
    return case([(lit(t), num(i)) for t, i in sorted(ranks.items())], this=column)


def _withheld(exclusions: list[Exclusion]) -> exp.Expr | None:
    """The links the exclusions withhold, as a predicate over a link row, or None for none."""
    parts: list[exp.Expr] = []
    whole = [e.hub_key for e in exclusions if e.whole_entity]
    if whole:
        parts.append(in_list(c("hub_key"), whole))
    for e in exclusions:
        if e.whole_entity:
            continue
        assert e.table_name is not None and e.column_name is not None and e.raw_value is not None
        held = (
            ("domain_id", e.domain_id or ""),
            ("source_table", e.table_name),
            ("source_column", e.column_name),
            ("raw_value", e.raw_value),
            ("hub_key", e.hub_key),
        )
        parts.append(paren(and_all([eq(c(name), lit(value)) for name, value in held])))
    return or_all(parts) if parts else None


def _not_withheld(exclusions: list[Exclusion]) -> list[exp.Expr]:
    """``NOT (withheld)``, where the exclusions withhold any link."""
    withheld = _withheld(exclusions)
    return [] if withheld is None else [not_(paren(withheld))]


def _ranking(rule: str, alias: str = "") -> list[exp.Ordered]:
    """The order a survivorship ``rule`` ranks a hub row's values in, after the canonical sources:
    the most recent first (``most_recent``), then the longest, then the least."""
    raw = c(f"{alias}raw_value")
    longest = [desc(func("length", raw)), asc(raw.copy())]
    if rule == "most_recent":
        return [desc(c(f"{alias}seen_at"), nulls_last=True), *longest]
    return longest


def _canon_first(alias: str = "") -> list[exp.Ordered]:
    """A canonical source's value before any other, by its rank."""
    rank = c(f"{alias}canon_rank")
    return [asc(case([(is_null(rank), num(1))], num(0))), asc(rank.copy())]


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


def matched_ref(own: str, alias: str) -> str:
    """REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): the ``source_ref`` of a name the
    values table holds because a value of ``own`` matched it through an alias of ``alias`` (a column
    alias's or an alias list's alias column): that ``own`` holds the alias and what the alias stands
    for are both told by it, so it is read from both (``governance.entity_value_sources``)."""
    return f"{own}{_MATCHED}{alias}"


#: The alias side of a :func:`matched_ref` whose alias a steward wrote: it may have been written from
#: a value of any column of the entity (``KeptReads.aliases``), so it is read from every one.
STEWARDS_ALIAS = "a steward's alias"

#: What joins the two references of a :func:`matched_ref`.
_MATCHED = " matched by "


def alias_side(source_ref: str) -> str | None:
    """What the alias of a :func:`matched_ref` was of; None for a reference that is not one."""
    return source_ref.partition(_MATCHED)[2] or None


#: What a :func:`referring_ref` says after the column's own reference.
_REFERRING = " as a reference"


def referring_ref(own: str) -> str:
    """REQ-2281 (amended 2026-12-28, THE GOLDEN RECORD NAMES ITS SOURCES): the ``source_ref`` of a
    source row told by ``own``, a column an attribute is only looked up by. It gives no value of
    its own, and a reference names no domain: ``own`` alone may be another table's grounded column."""
    return f"{own}{_REFERRING}"


def is_referring(source_ref: str) -> bool:
    """Whether ``source_ref`` is a :func:`referring_ref`."""
    return source_ref.endswith(_REFERRING)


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


def _rung(node: exp.Expr) -> exp.Expr:
    """The rung of ``node``."""
    return case(
        [
            (like(node.copy(), "r|%"), num(RUNG_LOCATOR)),
            (like(node.copy(), "i|%"), num(RUNG_IDENTIFIER)),
            (like(node.copy(), "a|%"), num(RUNG_KEY)),
        ],
        num(RUNG_NAME),
    )


def _node(alias: str) -> exp.Expr:
    """The node an observation row (``alias``) is, by its role."""

    def spaced(prefix: str) -> exp.Expr:
        return concat([lit(prefix), col("key_space", alias), lit("|"), col("norm_value", alias)])

    return case(
        [
            (lit(KEY_ROLE), spaced("a|")),
            (lit("identifier"), spaced("i|")),
            (lit("name"), concat([lit("n||"), col("norm_value", alias)])),
            (lit(LOCATOR), spaced("r|")),
        ],
        this=col("role", alias),
    )


def identity_expr(entity_name: str, value: exp.Expr) -> exp.Expr:
    """The identity of the hub row of entity ``entity_name`` whose least node is ``value``: what
    its key is held against (REQ-2394). A digest of a value, so it is written to no table a reader
    is served."""
    return func("md5", concat([lit(entity_name + "|"), value]))


def _tail(label: exp.Expr) -> exp.Expr:
    """A label without its first character (the pin marker): ``SUBSTRING(label, 2)``."""
    return func("substring", label, num(2))


def _named_by(value: exp.Expr) -> exp.Expr:
    """``'n||' || value``: the name node of a normalized name."""
    return concat([lit("n||"), value])


def found_observations(entity: Entity, found: Iterable[tuple[str, str]]) -> list[exp.Select]:
    """REQ-2282: each approved value the statistical model found (normalized by the entity's
    rules, and as displayed) as one name observation of its own row, beside the groundings' rows:
    it resolves into the hub row whose name it shares, or is a hub row of its own. An alias is
    matched as the name it stands for, and a negative alias is never observed. It has no source
    domain, so it is written to no domain's link table."""
    out: list[exp.Select] = []
    for norm, display in sorted(found):
        if norm in entity.negative_aliases:
            continue
        # Its row's identity is of the name it is matched as; its value is its own.
        value = entity.aliases.get(norm, norm)
        out.append(
            query(
                [
                    aliased(lit(entity.name), "entity"),
                    aliased(identity_expr(entity.name + "|" + FOUND_SOURCE, lit(value)), "row_key"),
                    aliased(lit(FOUND_SOURCE), "source_ref"),
                    aliased(null_of("TEXT"), "source_table"),
                    aliased(null_of("TEXT"), "source_column"),
                    aliased(lit("name"), "role"),
                    aliased(null_of("TEXT"), "key_space"),
                    aliased(lit(display), "raw_value"),
                    aliased(lit(norm), "norm_value"),
                    aliased(null_of("TIMESTAMP"), "seen_at"),
                    aliased(null_of("TEXT"), "canonical"),
                    aliased(null_of("DOUBLE PRECISION"), "score"),
                    aliased(null_of("TEXT"), "served_name"),
                    aliased(null_of("TEXT"), "domain_id"),
                ]
            )
        )
    return out


def _by(*pairs: tuple[str, str]) -> exp.Expr:
    """``l1 = r1 AND l2 = r2 ...`` of qualified columns."""
    return and_all([eq(c(left), c(right)) for left, right in pairs])


def _is(ref: str, value: str) -> exp.EQ:
    """``ref = 'value'``."""
    return eq(c(ref), lit(value))


def _cs(*refs: str) -> list[exp.Expr]:
    """Columns ``refs``."""
    return [c(r) for r in refs]


def _as(value: exp.Expr, name: str) -> exp.Alias:
    return aliased(value, name)


def _named(statement: exp.Expr) -> exp.Expr:
    """``statement`` with each qualified column it selects named as itself (``r.row_key AS
    row_key``): ClickHouse names such a column ``r.row_key`` where a joined table holds the same
    name, so a later statement reading ``row_key`` from the table or subquery would find none."""
    for selected in statement.find_all(exp.Select):
        selected.set(
            "expressions",
            [
                exp.Alias(this=e, alias=e.this.copy())
                if isinstance(e, exp.Column) and e.table and not isinstance(e.this, exp.Star)
                else e
                for e in selected.expressions
            ],
        )
    return statement


_P = ParamSpec("_P")
_R = TypeVar("_R", bound="list[exp.Expr] | None")


def _all_named(build: Callable[_P, _R]) -> Callable[_P, _R]:
    """``build``'s statements, each :func:`_named`."""

    @functools.wraps(build)
    def named(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        out = build(*args, **kwargs)
        if out is not None:
            for statement in out:
                _named(statement)
        return out

    return named


class Resolution:
    """The store statements resolving ``entity``'s observations in the observation tables of
    ``domains`` into hub rows, run as :meth:`setup`, then :meth:`step` and :meth:`advance` while
    :meth:`changed` counts a moved label, then :meth:`next_stage` and the rounds again until it
    returns None, then :meth:`finish`. Each statement is a SQLGlot tree in PostgreSQL's dialect,
    handed to the engine seam with no text read (REQ-913).

    LADDER (REQ-2281 amended 2026-12-04). Each pass climbs the rungs of :data:`LADDER` in order,
    one stage each. A stage propagates labels over that rung's nodes alone; a row already resolved
    (``pin``) keeps its label, so a row the rung reaches it through joins its hub row, and two
    resolved hub rows never merge on a later rung's evidence. When the labels settle, every row
    sharing its label with another row is resolved by the rung and pinned: no later rung offers it
    elsewhere. A row no rung resolves is a hub row alone and the only kind of row probabilistic
    matching (fuzzy candidates, names too common to merge) ever proposes."""

    #: The stage tables a resolution writes, by part.
    STAGES: tuple[str, ...] = (
        "raw",
        "alp",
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
        "idn",
        "gat",
        "hld",
        "spl",
        "row",
        "link",
        "hub",
        "blk",
        "cand",
        "placed",
        "asked_hub",
        "given_hub",
        "asked_row",
        "given_row",
    )
    #: The stage table of suggested identity values, written only where a grounding has one.
    SUGGESTED_STAGE = "sug"
    #: REQ-2281 (amended 2026-12-24): the stage tables written only where two MDMs are mapped:
    #: each row's master ids, and the rows two MDMs disagree about.
    MDM_STAGES: tuple[str, ...] = ("mdm", "mdx")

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
        crosswalks: Iterable[Crosswalk] = (),
        released: Collection[str] = (),
    ) -> None:
        """``released``: the hub keys of the held hub rows a steward lets merge (REQ-2375)."""
        self.entity = entity
        self.groundings = groundings
        self.exclusions = exclusions
        self.targets = targets
        self.domains = sorted(set(domains))
        self.now = now
        self.found = sorted(set(found))
        self._attributes = attribute_rules(groundings, entity.name)
        self._suggests = any(g.suggested for g in groundings)
        self.crosswalks = list(crosswalks)
        self.released = sorted(set(released))
        # REQ-2373: the first pass finds the components, the second resolves them with the
        # vetoed rows pinned (:meth:`next_stage`). Each pass climbs the ladder, one stage a rung.
        self._pass = 1
        self._stage = 0

    def _t(self, part: str, alias: str | None = None) -> exp.Table:
        """Stage table ``part`` (as ``alias``)."""
        table = self.targets.stage_table(entity_stage_name(self.entity.name, part)).copy()
        return table if alias is None else table_as(table, alias)

    def stages(self) -> list[exp.Table]:
        parts = (*self.STAGES, self.SUGGESTED_STAGE) if self._suggests else self.STAGES
        if len(self.crosswalks) > 1:
            parts = (*parts, *self.MDM_STAGES)
        return [self._t(p) for p in parts]

    def _disagreements(self, obs: exp.Query) -> list[exp.Expr]:
        """REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE): the rows two mapped MDMs
        disagree about (``mdx``: row, key space): both MDMs know two rows, one gives them one
        master id and the other never does. Neither MDM is applied to them, and each MDM's master
        ids of such a row are kept with the refusals of its crosswalk table, for review. An MDM
        that does not know one of the rows says nothing of them, and two that tie the same rows by
        master ids of their own agree."""
        spaces = [w.space for w in self.crosswalks]
        known = query(
            _cs("o.key_space", "o.row_key", "o.norm_value", "o.canonical"),
            derived(obs, "o"),
            where=and_all([_is("o.role", LOCATOR), in_list(c("o.key_space"), spaces)]),
            distinct=True,
        )
        # The master id ties the rows ``a`` and ``b`` in the space of ``a``.
        same = _by(("b.key_space", "a.key_space"), ("b.norm_value", "a.norm_value"))
        tied = query(
            [c("a.key_space"), _as(c("a.row_key"), "x"), _as(c("b.row_key"), "y")],
            self._t("mdm", "a"),
            joins=[join(self._t("mdm", "b"), same)],
            where=neq(c("b.row_key"), c("a.row_key")),
            distinct=True,
        )
        apart = query(
            [
                _as(c("t.x"), "row_key"),
                _as(c("t.key_space"), "tying"),
                _as(c("p.key_space"), "parting"),
            ],
            derived(tied, "t"),
            joins=[
                join(
                    self._t("mdm", "p"),
                    and_all(
                        [eq(c("p.row_key"), c("t.x")), neq(c("p.key_space"), c("t.key_space"))]
                    ),
                ),
                join(
                    self._t("mdm", "q"), _by(("q.row_key", "t.y"), ("q.key_space", "p.key_space"))
                ),
                join(
                    derived(tied.copy(), "s"),
                    _by(("s.key_space", "p.key_space"), ("s.x", "t.x"), ("s.y", "t.y")),
                    side="LEFT",
                ),
            ],
            where=is_null(c("s.x")),
            distinct=True,
        )
        out: list[exp.Expr] = [
            create_as(self._t("mdm"), known),
            create_as(
                self._t("mdx"),
                union(
                    [
                        query([c("d.row_key"), _as(c(f"d.{side}"), "key_space")], derived(q, "d"))
                        for side, q in (("tying", apart), ("parting", apart.copy()))
                    ]
                ),
            ),
        ]
        for w in self.crosswalks:
            table = self.targets.obs_ref(w.domain_id)
            master = w.column("master_id")
            out.append(
                delete(
                    table.copy(),
                    and_all(
                        [
                            _is("entity", self.entity.name),
                            _is("role", REFUSED_ROLE),
                            _is("key_space", DISAGREE),
                            _is("source_table", w.table_name),
                        ]
                    ),
                )
            )
            said: dict[str, exp.Expr] = {
                "entity": lit(self.entity.name),
                "row_key": refusal_key(
                    self.entity, w.table_name, lit(DISAGREE), [c("k.norm_value"), c("k.canonical")]
                ),
                "source_ref": lit(f"{w.table_name}.{master}"),
                "source_table": lit(w.table_name),
                "source_column": lit(master),
                "role": lit(REFUSED_ROLE),
                "key_space": lit(DISAGREE),
                "raw_value": c("k.canonical"),
                # The entity the refused row names (crosswalk.refused_observations).
                "norm_value": lit(self.entity.name),
                "canonical": c("k.norm_value"),
            }
            out.append(
                insert(
                    table.copy(),
                    OBS_COLUMNS,
                    query(
                        [_as(said.get(name, null_of(kind)), name) for name, kind in OBS_COLUMNS],
                        self._t("mdm", "k"),
                        joins=[
                            join(
                                self._t("mdx", "m"),
                                _by(("m.row_key", "k.row_key"), ("m.key_space", "k.key_space")),
                            )
                        ],
                        where=_is("k.key_space", w.space),
                    ),
                )
            )
        return out

    @_all_named
    def setup(self) -> list[exp.Expr]:
        self._pass = 1
        self._stage = 0
        out: list[exp.Expr] = [drop(t) for t in self.stages()]
        # REQ-2281 (amended 2026-12-08): a domain's observation table standing from before alias
        # lists gains their columns; a domain not rebuilt this refresh is read with them.
        out.extend(
            add_column(self.targets.obs_ref(d).copy(), n, k)
            for d in self.domains
            for n, k in OBS_ADDED_COLUMNS
        )
        selects: list[exp.Query] = [
            query(
                [*names(OBS_COLUMNS), _as(lit(d), "domain_id")],
                self.targets.obs_ref(d).copy(),
                where=_is("entity", self.entity.name),
            )
            for d in self.domains
        ]
        selects.extend(found_observations(self.entity, self.found))
        if selects:
            obs: exp.Query = union_all(selects)
        else:
            obs = query(
                [
                    *(_as(null_of(kind), name) for name, kind in OBS_COLUMNS),
                    _as(null_of("TEXT"), "domain_id"),
                ],
                where=eq(num(1), num(0)),
            )
        if self._suggests:
            # REQ-2281 (amended 2026-12-01): a suggested identity relationship's values are never
            # nodes; :meth:`_suggested` reads them once the rows have resolved.
            out.append(
                create_as(
                    self._t(self.SUGGESTED_STAGE),
                    query(
                        [c("o.*")], derived(obs.copy(), "o"), where=_is("o.role", SUGGESTED_ROLE)
                    ),
                )
            )
            obs = query([c("o.*")], derived(obs, "o"), where=neq(c("o.role"), lit(SUGGESTED_ROLE)))
        disagreed: list[exp.Join] = []
        kept = neq(c("o.role"), lit(REFUSED_ROLE))
        if len(self.crosswalks) > 1:
            out.extend(self._disagreements(obs.copy()))
            disagreed.append(
                join(
                    self._t("mdx", "m"),
                    and_all(
                        [
                            _is("o.role", LOCATOR),
                            _by(("m.row_key", "o.row_key"), ("m.key_space", "o.key_space")),
                        ]
                    ),
                    side="LEFT",
                )
            )
            kept = and_all([kept, is_null(c("m.row_key"))])
        # REQ-2281 (amended 2026-12-24): a crosswalk row not applied is no row of the entity;
        # Context Health reads it from the observation table (provisa.entities.crosswalk).
        obs = query([c("o.*")], derived(obs, "o"), joins=disagreed, where=kept)
        rank = _canon_rank(self.entity, c("o.source_table"))
        # A name a steward's alias names is matched as the name it stands for, its own value beside
        # it (``own_norm``).
        matched = (
            case(
                [(_is("o.role", "name"), matched_name(self.entity, c("o.norm_value")))],
                c("o.norm_value"),
            )
            if self.entity.aliases
            else c("o.norm_value")
        )
        out.append(
            create_as(
                self._t("raw"),
                query(
                    [
                        *(
                            _as(matched, "norm_value") if name == "norm_value" else col(name, "o")
                            for name, _ in OBS_COLUMNS
                        ),
                        _as(c("o.norm_value"), "own_norm"),
                        c("o.domain_id"),
                        _as(rank, "canon_rank"),
                    ],
                    derived(obs, "o"),
                ),
            )
        )
        out.extend(self._column_aliases())
        # REQ-2373: each row's identifier values, by domain and kind: what a veto compares.
        out.append(
            create_as(
                self._t("ids"),
                query(
                    _cs("row_key", "domain_id", "key_space", "norm_value"),
                    self._t("obs"),
                    where=and_all([_is("role", "identifier"), is_not_null(c("domain_id"))]),
                    distinct=True,
                ),
            )
        )
        out.extend(self._name_weights())
        minting = [is_not_null(c("o.canon_rank"))] if self.entity.mints_from_canonical else []
        # REQ-2372: a name too common to merge is a node of its own row alone.
        node = case(
            [
                (
                    and_all([_is("o.role", "name"), not_(c("w.merges"))]),
                    concat([lit("n|"), c("o.row_key"), lit("|"), c("o.norm_value")]),
                )
            ],
            _node("o"),
        )
        # Each node's key space (a name's is NULL): what a row's recorded rung names.
        space = case([(_is("o.role", "name"), null_of("TEXT"))], c("o.key_space"))
        nodes = query(
            [c("o.row_key"), _as(node, "node"), _as(space, "key_space")],
            self._t("obs", "o"),
            joins=[
                join(
                    self._t("nw", "w"),
                    and_all([_is("o.role", "name"), eq(c("w.norm_value"), c("o.norm_value"))]),
                    side="LEFT",
                )
            ],
            where=and_all([neq(c("o.role"), lit("attribute")), *minting]),
            distinct=True,
        )
        out.append(
            create_as(
                self._t("rn"),
                query(
                    [c("row_key"), c("node"), c("key_space"), _as(_rung(c("node")), "rung")],
                    derived(nodes, "n"),
                ),
            )
        )
        out.append(create_as(self._t("pin"), self._key_pins()))
        out.extend(self._start_rungs())
        out.extend(self._start_rung())
        return out

    def _start_rungs(self) -> list[exp.Expr]:
        """REQ-2281 (amended 2026-12-04, THE RUNG IS RECORDED): the rows' recorded rungs (``rr``:
        row, rung, key space) at a pass's start: each authoritative row, resolved by its key alone
        (rung 4, its table the key space); every other row is recorded by the stage that first
        resolves it (:meth:`_record_rungs`)."""
        return [
            drop(self._t("rr")),
            create_as(
                self._t("rr"),
                query(
                    [
                        c("row_key"),
                        _as(cast(lit(RUNGS[RUNG_KEY]), "TEXT"), "rung"),
                        _as(func("min", c("key_space")), "key_space"),
                    ],
                    self._t("rn"),
                    where=like(c("node"), "a|%"),
                    group=[c("row_key")],
                ),
            ),
        ]

    def _record_rungs(self) -> list[exp.Expr]:
        """After a stage's labels settle, before its rows are pinned: each row the stage resolves
        and no earlier stage did, recorded with the stage's rung and the least key space of a node
        it shares with another row of its label (a name's is NULL)."""
        recorded = exists(
            query([num(1)], self._t("rr", "x"), where=_by(("x.row_key", "l.row_key")))
        )
        newly = query(
            [
                c("l.row_key"),
                lit(RUNGS[LADDER[self._stage]]),
                func("min", c("r.key_space")),
            ],
            self._t("lab", "l"),
            joins=[
                join(self._t("rk", "r"), _by(("r.row_key", "l.row_key"))),
                join(
                    self._t("rk", "r2"),
                    and_all([eq(c("r2.node"), c("r.node")), neq(c("r2.row_key"), c("r.row_key"))]),
                ),
                join(
                    self._t("lab", "l2"), _by(("l2.row_key", "r2.row_key"), ("l2.label", "l.label"))
                ),
            ],
            where=not_(recorded),
            group=[c("l.row_key")],
        )
        return [insert(self._t("rr"), _RUNG_COLUMNS, newly)]

    def _start_rung(self) -> list[exp.Expr]:
        """The current stage's nodes (``rk``: the rows' nodes of its rung) and starting labels. A
        label is "1" and a node, "0" and a pinned row's values (an authoritative key or a vetoed
        row's identifiers), or ``LADDER_PIN`` and the label a rung resolved its hub row under: a
        pin sorts before every node, so a row a later rung reaches a resolved hub row through joins
        it, and a resolved row keeps its label. An identity is of the final label without that
        first character (:meth:`_final_labels`)."""
        label = func("coalesce", c("p.label"), concat([lit("1"), func("min", c("r.node"))]))
        return [
            drop(self._t("rk")),
            create_as(
                self._t("rk"),
                query(
                    _cs("row_key", "node", "key_space"),
                    self._t("rn"),
                    where=eq(c("rung"), num(LADDER[self._stage])),
                ),
            ),
            drop(self._t("lab")),
            create_as(
                self._t("lab"),
                query(
                    [c("r.row_key"), _as(label, "label")],
                    self._t("rk", "r"),
                    joins=[join(self._t("pin", "p"), _by(("p.row_key", "r.row_key")), side="LEFT")],
                    group=_cs("r.row_key", "p.label"),
                ),
            ),
        ]

    def _settle(self) -> list[exp.Expr]:
        """After a stage's labels settle: every row sharing its label with another row is resolved
        by the rung (with another unresolved row, or into a resolved row's hub row) and pinned to
        that label, so no later rung offers it to another hub row."""
        pinned = exists(query([num(1)], self._t("pin", "p"), where=_by(("p.row_key", "l.row_key"))))
        shared = query([c("label")], self._t("lab"), group=[c("label")], having=gt(count(), num(1)))
        # REQ-2281 (amended 2026-12-04): a hub row a rung resolved is pinned under ``LADDER_PIN``.
        resolved = case(
            [(like(c("l.label"), "1%"), concat([lit(LADDER_PIN), _tail(c("l.label"))]))],
            c("l.label"),
        )
        newly = query(
            [c("l.row_key"), _as(resolved, "label")],
            self._t("lab", "l"),
            where=and_all([not_(pinned), in_query(c("l.label"), shared)]),
        )
        return [
            *self._record_rungs(),
            drop(self._t("lab2")),
            create_as(
                self._t("lab2"),
                union_all([query(_cs("row_key", "label"), self._t("pin")), newly]),
            ),
            drop(self._t("pin"), if_exists=False),
            create_as(self._t("pin"), query(_cs("row_key", "label"), self._t("lab2"))),
            drop(self._t("lab2"), if_exists=False),
        ]

    def _final_labels(self) -> list[exp.Expr]:
        """After a pass climbs every rung: each row's label (``lab``). A pinned row keeps its pin;
        a hub row the ladder resolved is labelled by its rows' least node, as a component was
        (so its key is the same on every refresh while that value stands), with the label it was
        resolved under appended where another such hub row has the same least node (two hub rows
        resolved apart sharing a later rung's value never share a key); a row no rung resolved is
        labelled by its own least node, which no other row holds."""
        groups = query(
            [_as(c("p.label"), "grp"), _as(func("min", c("r.node")), "least")],
            self._t("pin", "p"),
            joins=[join(self._t("rn", "r"), _by(("r.row_key", "p.row_key")))],
            group=[c("p.label")],
        )
        pinned = LADDER_PIN + "%"
        resolved = over(count(case([(like(c("grp"), pinned), num(1))])), [c("least")])
        label = case(
            [
                (like(c("grp"), pinned, negate=True), c("grp")),
                (
                    gt(resolved, num(1)),
                    concat(
                        [
                            lit("1"),
                            c("least"),
                            lit("␟"),
                            func("substring", c("grp"), num(len(LADDER_PIN) + 1)),
                        ]
                    ),
                ),
            ],
            concat([lit("1"), c("least")]),
        )
        named = query([c("grp"), _as(label, "label")], derived(groups, "g"))
        least = func(
            "coalesce", func("min", c("g.label")), concat([lit("1"), func("min", c("r.node"))])
        )
        return [
            drop(self._t("lab")),
            create_as(
                self._t("lab"),
                query(
                    [c("r.row_key"), _as(least, "label")],
                    self._t("rn", "r"),
                    joins=[
                        join(self._t("pin", "p"), _by(("p.row_key", "r.row_key")), side="LEFT"),
                        join(derived(named, "g"), _by(("g.grp", "p.label")), side="LEFT"),
                    ],
                    group=[c("r.row_key")],
                ),
            ),
        ]

    def _key_pins(self) -> exp.Select:
        """The rows pinned from the first pass: none for a resolved entity; for a keyed one
        (REQ-2281 amended 2026-12-03) each authoritative row, pinned to its key, so no two of them
        ever share a hub row whatever else they share -- one entity record per authoritative row,
        with no matching step. Every other row takes the label of the authoritative row it
        reaches."""
        if not self.entity.keyed:
            return query(
                [_as(null_of("TEXT"), "row_key"), _as(null_of("TEXT"), "label")],
                where=eq(num(1), num(0)),
            )
        return query(
            [c("row_key"), _as(concat([lit("0"), func("min", c("node"))]), "label")],
            self._t("rn"),
            where=like(c("node"), "a|%"),
            group=[c("row_key")],
        )

    def _column_aliases(self) -> list[exp.Expr]:
        """REQ-2281 (amended 2026-12-03): each column alias mapped to the names of the rows holding
        it and (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS) each listed alias to its
        canonical name (``alp``: each alias, a name it stands for, the alias column saying so and
        its score; ``als``: the alias, its least name, how many names it maps to and its
        best score -- a column alias scores 1), then the observations every later statement reads
        (``obs``): the column aliases' and the lists' rows dropped, and a name that is an alias
        mapped to one name matched as that name, carrying the alias's score (``score``) into the
        link it makes. The row's own name stays beside it (``own_norm``, amended 2026-12-14): it is
        what is written as the row's value, as the name it matched is another column's. An alias
        mapped to two different names resolves to neither. A steward's
        alias overrides a column or listed alias of the same alias: its names are folded already
        (:func:`provisa.entities.sql_tree.matched_name`). A name it says one of an alias column's
        names stands for is of no column (``alp``'s source is the stewards')."""

        def steward(ref: str) -> list[exp.Expr]:
            return [not_(in_list(c(ref), self.entity.aliases))] if self.entity.aliases else []

        folded_name = and_all([_is("r.role", "name"), eq(c("m.canonicals"), num(1))])
        folded = case([(folded_name, c("m.canonical"))], c("r.norm_value"))
        alias_score = case([(folded_name.copy(), c("m.score"))], null_of("DOUBLE PRECISION"))
        cols: list[exp.Expr] = [
            _as(folded, "norm_value")
            if name == "norm_value"
            else _as(alias_score, "score")
            if name == "score"
            else col(name, "r")
            for name, _ in OBS_COLUMNS
        ]
        source: exp.Expr = (
            case(
                [(neq(c("n.norm_value"), c("n.own_norm")), lit(STEWARDS_ALIAS))],
                c("a.source_ref"),
            )
            if self.entity.aliases
            else c("a.source_ref")
        )
        from_columns = query(
            [
                _as(c("a.norm_value"), "alias"),
                _as(c("n.norm_value"), "canonical"),
                _as(source, "source_ref"),
                _as(cast(num(1.0), "DOUBLE PRECISION"), "score"),
            ],
            self._t("raw", "a"),
            joins=[
                join(
                    self._t("raw", "n"),
                    and_all([eq(c("n.row_key"), c("a.row_key")), _is("n.role", "name")]),
                )
            ],
            where=and_all(
                [
                    _is("a.role", "alias"),
                    neq(c("n.norm_value"), c("a.norm_value")),
                    *steward("a.norm_value"),
                ]
            ),
        )
        from_lists = query(
            [
                _as(c("l.norm_value"), "alias"),
                _as(c("l.canonical"), "canonical"),
                _as(c("l.source_ref"), "source_ref"),
                _as(c("l.score"), "score"),
            ],
            self._t("raw", "l"),
            where=and_all([_is("l.role", LISTED_ROLE), *steward("l.norm_value")]),
        )
        mapped = query(
            [
                c("p.alias"),
                _as(func("min", c("p.canonical")), "canonical"),
                _as(count(c("p.canonical"), distinct=True), "canonicals"),
                _as(func("max", c("p.score")), "score"),
            ],
            self._t("alp", "p"),
            group=[c("p.alias")],
        )
        observed = query(
            [*cols, c("r.own_norm"), c("r.domain_id"), c("r.canon_rank")],
            self._t("raw", "r"),
            joins=[join(self._t("als", "m"), _by(("m.alias", "r.norm_value")), side="LEFT")],
            where=not_(in_values(c("r.role"), [lit("alias"), lit(LISTED_ROLE)])),
        )
        return [
            create_as(self._t("alp"), union_all([from_columns, from_lists])),
            create_as(self._t("als"), mapped),
            create_as(self._t("obs"), observed),
        ]

    def _name_weights(self) -> list[exp.Expr]:
        """REQ-2372: each normalized name's frequency among the entity's name rows, the entity's
        m estimated from its confirmed pairs (rows sharing an identifier value) whose names
        agree, and each name's exact band weight, score and whether it merges."""

        def named() -> exp.Select:
            return query(
                _cs("row_key", "norm_value"),
                self._t("obs"),
                where=_is("role", "name"),
                distinct=True,
            )

        pairs = query(
            [_as(c("x.row_key"), "a"), _as(c("y.row_key"), "b")],
            self._t("ids", "x"),
            joins=[
                join(
                    self._t("ids", "y"),
                    and_all(
                        [
                            eq(c("y.key_space"), c("x.key_space")),
                            eq(c("y.norm_value"), c("x.norm_value")),
                            lt(c("x.row_key"), c("y.row_key")),
                        ]
                    ),
                )
            ],
            distinct=True,
        )
        held = query([c("row_key")], self._t("obs"), where=_is("role", "name"), distinct=True)
        agree = func("max", case([(is_null(c("nb.row_key")), num(0))], num(1)))
        agreeing = query(
            [c("p.a"), c("p.b"), _as(agree, "agree")],
            derived(pairs, "p"),
            joins=[
                join(derived(held, "hb"), _by(("hb.row_key", "p.b"))),
                join(derived(named(), "na"), _by(("na.row_key", "p.a"))),
                join(
                    derived(named(), "nb"),
                    _by(("nb.row_key", "p.b"), ("nb.norm_value", "na.norm_value")),
                    side="LEFT",
                ),
            ],
            group=_cs("p.a", "p.b"),
        )
        threshold = self.entity.name_frequency_threshold
        merges: exp.Expr = (
            boolean(True) if threshold is None else lte(c("frequency"), num(float(threshold)))
        )
        total = query(
            [_as(count(c("row_key"), distinct=True), "total")],
            self._t("obs"),
            where=_is("role", "name"),
        )
        frequencies = query(
            [
                c("f.norm_value"),
                _as(c("f.n"), "rows_n"),
                c("t.total"),
                _as(div(cast(c("f.n"), "DOUBLE PRECISION"), c("t.total")), "frequency"),
                c("mm.m"),
                _as(c("mm.pairs"), "m_pairs"),
            ],
            self._t("freq", "f"),
            joins=[
                join(derived(total, "t"), kind="CROSS"),
                join(self._t("mm", "mm"), kind="CROSS"),
            ],
        )
        counted = query(
            [
                _as(count(), "pairs"),
                _as(func("coalesce", func("sum", c("agree")), num(0)), "agree"),
            ],
            derived(agreeing, "a"),
        )
        m, u = c("m"), c("frequency")
        return [
            create_as(
                self._t("freq"),
                query(
                    [c("norm_value"), _as(count(c("row_key"), distinct=True), "n")],
                    self._t("obs"),
                    where=_is("role", "name"),
                    group=[c("norm_value")],
                ),
            ),
            create_as(
                self._t("mm"),
                query(
                    [c("pairs"), _as(m_expr(c("agree"), c("pairs")), "m")], derived(counted, "c")
                ),
            ),
            create_as(
                self._t("nw"),
                query(
                    [
                        *_cs("norm_value", "rows_n", "total", "frequency", "m", "m_pairs"),
                        _as(weight_expr(m, u), "weight"),
                        _as(score_expr(m, u), "score"),
                        _as(merges, "merges"),
                    ],
                    derived(frequencies, "x"),
                ),
            ),
        ]

    @_all_named
    def step(self) -> list[exp.Expr]:
        nodes = query(
            [c("rn.node"), _as(func("min", c("l.label")), "label")],
            self._t("rk", "rn"),
            joins=[join(self._t("lab", "l"), _by(("l.row_key", "rn.row_key")))],
            group=[c("rn.node")],
        )
        # A pinned row keeps its pin; every other row takes the least label it reaches.
        label = func("coalesce", func("min", c("p.label")), func("min", c("nl.label")))
        labels = query(
            [c("rn.row_key"), _as(label, "label")],
            self._t("rk", "rn"),
            joins=[
                join(self._t("nl", "nl"), _by(("nl.node", "rn.node"))),
                join(self._t("pin", "p"), _by(("p.row_key", "rn.row_key")), side="LEFT"),
            ],
            group=[c("rn.row_key")],
        )
        return [
            drop(self._t("nl")),
            create_as(self._t("nl"), nodes),
            drop(self._t("lab2")),
            create_as(self._t("lab2"), labels),
        ]

    def changed(self) -> exp.Select:
        """How many labels the last :meth:`step` moved."""
        return query(
            [count()],
            self._t("lab2", "n"),
            joins=[join(self._t("lab", "o"), _by(("o.row_key", "n.row_key")))],
            where=neq(c("n.label"), c("o.label")),
        )

    def advance(self) -> list[exp.Expr]:
        return [
            drop(self._t("lab"), if_exists=False),
            create_as(self._t("lab"), query(_cs("row_key", "label"), self._t("lab2"))),
            drop(self._t("lab2"), if_exists=False),
        ]

    @_all_named
    def next_stage(self) -> list[exp.Expr] | None:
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

        def kinds() -> exp.Select:
            return query(_cs("row_key", "domain_id", "key_space"), self._t("ids"), distinct=True)

        shared = exists(
            query(
                [num(1)],
                self._t("ids", "x"),
                joins=[
                    join(
                        self._t("ids", "y"),
                        _by(("y.key_space", "x.key_space"), ("y.norm_value", "x.norm_value")),
                    )
                ],
                where=_by(
                    ("x.row_key", "a.row_key"),
                    ("y.row_key", "b.row_key"),
                    ("x.key_space", "a.key_space"),
                ),
            )
        )
        conflicting = query(
            _cs("a.row_key", "a.key_space"),
            self._t("pair", "p"),
            joins=[
                join(
                    derived(kinds(), "a"),
                    and_all(
                        [
                            in_values(c("a.row_key"), _cs("p.a_key", "p.b_key")),
                            eq(c("a.key_space"), c("p.key_space")),
                        ]
                    ),
                )
            ],
            where=eq(c("p.score"), num(0)),
            distinct=True,
        )
        value = concat([lit("i|"), c("i.key_space"), lit("|"), c("i.norm_value")])
        ordered = [asc(c("i.key_space")), asc(c("i.norm_value"))]
        signature = query(
            [c("c.row_key"), _as(concat([lit("0"), string_agg(value, "␟", ordered)]), "label")],
            derived(conflicting, "c"),
            joins=[
                join(
                    self._t("ids", "i"),
                    _by(("i.row_key", "c.row_key"), ("i.key_space", "c.key_space")),
                )
            ],
            group=[c("c.row_key")],
        )
        # A keyed entity's authoritative rows are each pinned to their key already, and only they
        # mint hub rows, so a veto pins nothing more.
        pins = self._key_pins() if self.entity.keyed else signature
        score = cast(case([(shared, num(1.0))], num(0.0)), "DOUBLE PRECISION")
        scored = query(
            [
                _as(c("a.row_key"), "a_key"),
                _as(c("b.row_key"), "b_key"),
                c("a.key_space"),
                _as(_tail(c("la.label")), "joined_by"),
                _as(score, "score"),
            ],
            derived(kinds(), "a"),
            joins=[
                join(
                    derived(kinds(), "b"),
                    and_all(
                        [
                            eq(c("b.domain_id"), c("a.domain_id")),
                            eq(c("b.key_space"), c("a.key_space")),
                            lt(c("a.row_key"), c("b.row_key")),
                        ]
                    ),
                ),
                join(self._t("lab", "la"), _by(("la.row_key", "a.row_key"))),
                join(
                    self._t("lab", "lb"), _by(("lb.row_key", "b.row_key"), ("lb.label", "la.label"))
                ),
            ],
        )
        return [
            *out,
            create_as(self._t("pair"), scored),
            drop(self._t("pin"), if_exists=False),
            create_as(self._t("pin"), pins),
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

    def _unconflicted(self, listed: exp.Query, table: str, row: str) -> exp.Expr:
        """``NOT EXISTS`` a row of stage table ``table`` with candidate ``c``'s hub row (``row``:
        the column naming it) that conflicts with the candidate's row (REQ-2373): of one domain,
        holding values of one identifier kind and sharing none of them. ``c`` is a row of
        ``listed``. The conflicts are listed from the candidates and matched to ``c`` by equality:
        each subquery names only the query right around it, for ClickHouse plans none that reaches
        past it (NOT_FOUND_COLUMN_IN_BLOCK)."""
        # Each candidate's identifier kinds that a row of its hub row holds too, in its domain.
        both = query(
            [
                *_cs("k.row_key", f"k.{row}"),
                _as(c("m.row_key"), "other_key"),
                c("x.key_space"),
            ],
            derived(query(_cs("row_key", row), derived(listed.copy(), "e"), distinct=True), "k"),
            joins=[
                join(self._t(table, "m"), _by((f"m.{row}", f"k.{row}"))),
                join(self._t("ids", "x"), _by(("x.row_key", "k.row_key"))),
                join(
                    self._t("ids", "y"),
                    _by(
                        ("y.row_key", "m.row_key"),
                        ("y.domain_id", "x.domain_id"),
                        ("y.key_space", "x.key_space"),
                    ),
                ),
            ],
            distinct=True,
        )
        sharing = exists(
            query(
                [num(1)],
                self._t("ids", "x2"),
                joins=[
                    join(
                        self._t("ids", "y2"),
                        _by(("y2.key_space", "x2.key_space"), ("y2.norm_value", "x2.norm_value")),
                    )
                ],
                where=_by(
                    ("x2.row_key", "s.row_key"),
                    ("y2.row_key", "s.other_key"),
                    ("x2.key_space", "s.key_space"),
                ),
            )
        )
        conflicts = query(
            _cs("s.row_key", f"s.{row}"), derived(both, "s"), where=not_(sharing), distinct=True
        )
        return not_(
            exists(
                query(
                    [num(1)],
                    derived(conflicts, "v"),
                    where=_by(("v.row_key", "c.row_key"), (f"v.{row}", f"c.{row}")),
                )
            )
        )

    def _rows(self) -> exp.Query:
        """Each resolved row's hub row (by its identity), score and match."""
        e = self.entity
        shared = gt(c("c.n"), num(1))
        # REQ-2372: a row reached through a name scores the best name it shares.
        strong = case(
            [
                (or_all([like(c("rn.node"), "i|%"), like(c("rn.node"), "a|%")]), num(1)),
                (and_all([like(c("rn.node"), "r|%"), shared.copy()]), num(1)),
            ],
            num(0),
        )
        name_score = case([(and_all([like(c("rn.node"), "n||%"), shared.copy()]), c("w.score"))])
        authoritative = case([(like(c("rn.node"), "a|%"), num(1))], num(0))
        counts = query([c("node"), _as(count(), "n")], self._t("rn"), group=[c("node")])
        strength = query(
            [
                c("rn.row_key"),
                _as(func("max", strong), "strong"),
                _as(func("max", name_score), "name_score"),
                _as(func("max", authoritative), "authoritative"),
            ],
            self._t("rn", "rn"),
            joins=[
                join(derived(counts, "c"), _by(("c.node", "rn.node"))),
                join(
                    self._t("nw", "w"),
                    eq(c("rn.node"), _named_by(c("w.norm_value"))),
                    side="LEFT",
                ),
            ],
            group=[c("rn.row_key")],
        )
        sizes = query([c("label"), _as(count(), "size")], self._t("lab"), group=[c("label")])

        def exact() -> exp.Expr:
            return or_all([eq(c("s.strong"), num(1)), eq(c("z.size"), num(1))])

        score = case([(exact(), num(1.0))], c("s.name_score"))
        match = case([(exact(), lit("exact"))], lit("name"))
        # REQ-2281 (amended 2026-12-04): a row a rung resolved shares its hub row with another row
        # (an authoritative row is resolved by its key alone); a row alone is unresolved.
        resolved = case(
            [(or_all([gt(c("z.size"), num(1)), eq(c("s.authoritative"), num(1))]), boolean(True))],
            boolean(False),
        )
        # REQ-2281 (amended 2026-12-04, THE RUNG IS RECORDED): a resolved row's rung is the one its
        # stage recorded (``rr``); a row no rung resolved is unresolved. A resolved row with no
        # recorded rung keeps a NULL rung, never a default: the build's tests refuse one.
        rung = case(
            [
                (is_not_null(c("rr.rung")), c("rr.rung")),
                (not_(paren(resolved.copy())), lit(RUNG_UNRESOLVED)),
            ]
        )
        minted = query(
            [
                c("l.row_key"),
                _as(identity_expr(e.name, _tail(c("l.label"))), "identity"),
                _as(cast(score, "DOUBLE PRECISION"), "score"),
                _as(match, "match"),
                _as(resolved, "resolved"),
                _as(rung, "rung"),
                _as(c("rr.key_space"), "rung_key_space"),
            ],
            self._t("lab", "l"),
            joins=[
                join(derived(strength, "s"), _by(("s.row_key", "l.row_key"))),
                join(derived(sizes, "z"), _by(("z.label", "l.label"))),
                join(self._t("rr", "rr"), _by(("rr.row_key", "l.row_key")), side="LEFT"),
            ],
            where=like(c("l.label"), "1r|%", negate=True),
        )
        if not e.mints_from_canonical:
            return minted
        # A closed entity's other rows link to the canonical hub row they share a node with, by
        # the earliest rung that reaches one (REQ-2281 amended 2026-12-04), never to one holding a
        # row they conflict with (REQ-2373).
        labelled = query(
            _cs("rn.node", "l.label"),
            self._t("rn", "rn"),
            joins=[join(self._t("lab", "l"), _by(("l.row_key", "rn.row_key")))],
        )
        candidates = query(
            [
                c("o.row_key"),
                c("nl.label"),
                _as(case([(like(c("nl.node"), "n|%"), num(0))], num(1)), "strong"),
                _as(_rung(c("nl.node")), "rung"),
                _as(c("w.score"), "name_score"),
                _as(
                    case([(_is("o.role", "name"), null_of("TEXT"))], c("o.key_space")),
                    "rung_key_space",
                ),
            ],
            self._t("obs", "o"),
            joins=[
                join(derived(labelled, "nl"), eq(c("nl.node"), _node("o"))),
                join(
                    self._t("nw", "w"),
                    eq(c("nl.node"), _named_by(c("w.norm_value"))),
                    side="LEFT",
                ),
            ],
            where=and_all(
                [
                    neq(c("o.role"), lit("attribute")),
                    is_null(c("o.canon_rank")),
                    like(c("nl.label"), "1r|%", negate=True),
                ]
            ),
            distinct=True,
        )
        allowed = query(
            [c("c.*")],
            derived(candidates, "c"),
            where=self._unconflicted(candidates, "lab", "label"),
        )
        ranked = query(
            [
                *_cs("row_key", "label", "strong", "name_score", "rung", "rung_key_space"),
                _as(
                    row_number(
                        [c("row_key")],
                        [
                            asc(c("rung")),
                            desc(c("name_score")),
                            asc(c("label")),
                            asc(c("rung_key_space")),
                        ],
                    ),
                    "rn",
                ),
            ],
            derived(allowed, "c"),
        )
        strong_one = eq(c("strong"), num(1))
        linked = query(
            [
                c("row_key"),
                _as(identity_expr(e.name, _tail(c("label"))), "identity"),
                _as(
                    cast(case([(strong_one, num(1.0))], c("name_score")), "DOUBLE PRECISION"),
                    "score",
                ),
                _as(case([(strong_one.copy(), lit("exact"))], lit("name")), "match"),
                _as(boolean(True), "resolved"),
                _as(_rung_name(c("rung")), "rung"),
                c("rung_key_space"),
            ],
            derived(ranked, "b"),
            where=eq(c("rn"), num(1)),
        )
        return union_all([minted, linked])

    def _into_domains(
        self,
        table: Callable[[str], exp.Table],
        columns: tuple[tuple[str, str], ...],
        listed: exp.Query,
    ) -> list[exp.Expr]:
        """Each domain's rows of ``listed`` written to its ``table``: created where absent and the
        entity's last rows removed first."""
        out: list[exp.Expr] = []
        for d in self.domains:
            out.append(create_table(table(d).copy(), columns))
            out.append(delete(table(d).copy(), _is("entity", self.entity.name)))
            rows = query(names(columns), derived(listed.copy(), "x"), where=_is("domain_id", d))
            out.append(insert(table(d).copy(), columns, rows))
        return out

    def _aside(
        self, listed: exp.Query, *, distinct: bool = False, where: Iterable[exp.Expr] = ()
    ) -> exp.Expr:
        """The links ``listed`` (``c``, which ``where`` filters) added to the stage table of the
        entity's new links (``placed``), which no reader is served."""
        held = list(where)
        rows = query(
            names(_PLACED_COLUMNS),
            derived(listed, "c"),
            where=and_all(held) if held else None,
            distinct=distinct,
        )
        return insert(self._t("placed"), _PLACED_COLUMNS, rows)

    def placed(self) -> list[PlacedRows]:
        """The entity's links in each domain's link table, to be replaced by those written aside
        (:meth:`aside`) in one step: a reader is never served an entity with its links gone, or
        its scored candidates not yet written."""
        return [
            PlacedRows(
                self.targets.link_table(d).copy(),
                LINK_COLUMNS,
                "entity",
                self.entity.name,
                self._keyed_links(d),
            )
            for d in self.domains
        ]

    def _keyed_links(self, domain_id: str) -> exp.Select:
        """The new links of domain ``domain_id``, each with its row's key in place of the locator
        the build knows the row by (REQ-2394)."""
        return query(
            [
                _as(c("k.row_key" if name == "row_key" else f"p.{name}"), name)
                for name, _ in LINK_COLUMNS
            ],
            self._t("placed", "p"),
            joins=[
                join(
                    derived(self._one_key_each(ROW_KEYS), "k"),
                    _by(("k.locator", "p.row_key")),
                    side="LEFT",
                )
            ],
            where=_is("p.domain_id", domain_id),
        )

    def _held(self, kind: KeyKind) -> exp.Table:
        """The store's table of the entity's keys of ``kind``."""
        table = self.targets.hub_keys_table if kind is HUB_KEYS else self.targets.row_keys_table
        return table(self.entity.name).copy()

    def _one_key_each(self, kind: KeyKind) -> exp.Select:
        """One key for each identity or locator the store holds one for, whatever wrote it twice."""
        columns = [c(kind.of), _as(func("min", c(kind.key)), kind.key)]
        return query(columns, self._held(kind), group=[c(kind.of)])

    def _unkeyed(self, kind: KeyKind, *, linked: bool = False) -> exp.Select:
        """What needs a key of ``kind`` the store does not hold (REQ-2394): each resolved row's hub
        row; each source row with a value that may link it, or (``linked``) of the links written
        aside."""
        if kind is HUB_KEYS:
            # REQ-2375: a held hub row's own key, and its rows', each apart from the others.
            identities = [query([c("identity")], self._t(part)) for part in ("idn", "spl")]
            needing, column = derived(union_all(identities), "i"), "i.identity"
        else:
            needing = self._t("placed", "i") if linked else derived(self._linkable(), "i")
            column = "i.row_key"
        keyed = query(
            [num(1)], table_as(self._held(kind), "k"), where=_by((f"k.{kind.of}", column))
        )
        return query([_as(c(column), kind.of)], needing, where=not_(exists(keyed)), distinct=True)

    def _linkable(self) -> exp.Query:
        """The source rows with a value that may link them, known once the observations are staged:
        an attribute's value is never a link (REQ-2281 amended 2026-12-07), and a suggested identity
        relationship's is a candidate one, staged apart (:meth:`_suggested`)."""
        rows: list[exp.Query] = [
            query([c("row_key")], self._t("obs"), where=neq(c("role"), lit("attribute")))
        ]
        if self._suggests:
            rows.append(query([c("row_key")], self._t(self.SUGGESTED_STAGE)))
        return union_all(rows)

    @_all_named
    def asked(self, kind: KeyKind, *, every: bool) -> list[exp.Expr]:
        """What the org is asked the keys of ``kind`` of, each with a number (``place``) and the
        key the store holds for it: what the store holds none for, and with ``every`` all it holds
        too, which may be another org's (a store copied)."""
        wanted: exp.Query = query(
            [c(f"w.{kind.of}"), _as(null_of("TEXT"), "held")], derived(self._unkeyed(kind), "w")
        )
        if every:
            standing = query(
                [c(f"s.{kind.of}"), _as(c(f"s.{kind.key}"), "held")],
                derived(self._one_key_each(kind), "s"),
            )
            wanted = union_all([wanted, standing])
        place = cast(row_number([], [asc(c(f"a.{kind.of}"))]), "BIGINT")
        return [
            create_table(self._held(kind), kind.columns),
            create_as(
                self._t(f"asked_{kind.name}"),
                query([_as(place, "place"), *_cs(f"a.{kind.of}", "a.held")], derived(wanted, "a")),
            ),
            create_table(self._t(f"given_{kind.name}"), GIVEN_COLUMNS),
        ]

    def asking(self, kind: KeyKind) -> exp.Select:
        """The rows of :meth:`asked`: the number, the identity or locator, and the key held."""
        return query(_cs("place", kind.of, "held"), self._t(f"asked_{kind.name}"))

    def given_table(self, kind: KeyKind) -> exp.Table:
        """Where the answers are written, each by its number (:data:`GIVEN_COLUMNS`)."""
        return self._t(f"given_{kind.name}")

    def given(self, kind: KeyKind, *, replaces: bool) -> list[exp.Expr]:
        """The keys given (:meth:`given_table`) added to the store's, each against what it was
        asked for, in place of those the store held for them where one ``replaces`` another."""
        held = self._held(kind)
        answered = join(self._t(f"given_{kind.name}", "g"), _by(("g.place", "a.place")))
        asked = self._t(f"asked_{kind.name}", "a")
        out: list[exp.Expr] = []
        if replaces:
            moved = query([c(f"a.{kind.of}")], asked.copy(), joins=[answered.copy()])
            out.append(delete(held.copy(), in_query(col(kind.of), moved)))
        rows = query(_cs(f"a.{kind.of}", "g.given"), asked, joins=[answered])
        out.append(insert(held, kind.columns, rows))
        return out

    def keyless(self, kind: KeyKind) -> exp.Select:
        """How many rows still need a key of ``kind`` once they are given: any would be left out of
        the hub, or linked under none (REQ-2394). A resolved row is counted by what the hub rows
        were staged from (stage table ``row``)."""
        if kind is ROW_KEYS:
            return query([count()], derived(self._unkeyed(kind, linked=True), "u"))
        staged = query([num(1)], self._t("row", "r"), where=_by(("r.row_key", "i.row_key")))
        return query([count()], derived(self._settled(), "i"), where=not_(exists(staged)))

    def replaced_hub_keys(self) -> exp.Select:
        """The hub keys the store held for identities the org has others for (:meth:`given`)."""
        return query(
            [_as(c("a.held"), "hub_key")],
            self._t(f"asked_{HUB_KEYS.name}", "a"),
            joins=[join(self._t(f"given_{HUB_KEYS.name}", "g"), _by(("g.place", "a.place")))],
            where=is_not_null(c("a.held")),
        )

    def cleared(self) -> list[exp.Expr]:
        """The stage tables dropped, once the links are in place."""
        return [drop(t) for t in self.stages()]

    @_all_named
    def served(self) -> list[exp.Expr]:
        """The statements replacing what a reader is served beside the links: the hub, its values,
        the vetoed pairs, the name weights, the blocks past the limit, the held hub rows and the
        column aliases."""
        return [
            *self._hub(),
            *self._values(),
            *self._vetoes(),
            *self._weights(),
            *self._blocking(),
            *self._held_listing(),
            *self._alias_listing(),
        ]

    @_all_named
    def identified(self) -> list[exp.Expr]:
        """The statements after the last round: the labels settled, and each resolved row with the
        identity of its hub row. Each is given a key (:meth:`asked`) before :meth:`aside`."""
        # The second pass's last rung settles here (:meth:`next_stage`).
        return [
            *self._settle(),
            *self._final_labels(),
            create_as(self._t("idn"), self._rows()),
            *self._guarded(),
        ]

    def _guarded(self) -> list[exp.Expr]:
        """REQ-2375: the hub rows the guards hold, from the resolved rows (``idn``): the identifier
        kinds each gathers values of in one domain that no row of that domain holds together
        (``gat``), every held hub row with its rows counted (``hld``), and the identity each of its
        rows has while it is held (``spl``). A row holding two values of a kind itself says both
        are one thing's: only values rows brought together are gathered. A canonical row alone in
        its hub row keeps it; a row that mints none (a closed entity's other rows) has none."""
        kind = _cs("domain_id", "key_space")
        per_row = query(
            [c("row_key"), *kind, _as(count(), "held")],
            self._t("ids"),
            group=[c("row_key"), *(k.copy() for k in kind)],
        )
        most = query(
            [*_cs("i.identity", "r.domain_id", "r.key_space"), _as(func("max", c("r.held")), "n")],
            self._t("idn", "i"),
            joins=[join(derived(per_row, "r"), _by(("r.row_key", "i.row_key")))],
            group=_cs("i.identity", "r.domain_id", "r.key_space"),
        )
        every = query(
            [
                *_cs("i.identity", "x.domain_id", "x.key_space"),
                _as(count(c("x.norm_value"), distinct=True), "n"),
            ],
            self._t("idn", "i"),
            joins=[join(self._t("ids", "x"), _by(("x.row_key", "i.row_key")))],
            group=_cs("i.identity", "x.domain_id", "x.key_space"),
        )
        gathered = query(
            _cs("e.identity", "e.domain_id", "e.key_space"),
            derived(every, "e"),
            joins=[
                join(
                    derived(most, "m"),
                    _by(
                        ("m.identity", "e.identity"),
                        ("m.domain_id", "e.domain_id"),
                        ("m.key_space", "e.key_space"),
                    ),
                )
            ],
            where=gt(c("e.n"), c("m.n")),
        )
        sizes = query([c("identity"), _as(count(), "size")], self._t("idn"), group=[c("identity")])
        held = query(
            _cs("z.identity", "z.size"),
            derived(sizes, "z"),
            where=or_all(
                [
                    gt(c("z.size"), num(int(self.entity.hub_size_limit))),
                    in_query(c("z.identity"), query([c("identity")], self._t("gat"))),
                ]
            ),
        )
        minted = query(
            [
                *_cs("i.row_key", "i.identity"),
                _as(over(count(), [c("i.identity")]), "minted"),
            ],
            self._t("idn", "i"),
            joins=[
                join(self._t("hld", "h"), _by(("h.identity", "i.identity"))),
                join(
                    self._t("lab", "l"),
                    and_all(
                        [
                            eq(c("l.row_key"), c("i.row_key")),
                            like(c("l.label"), "1r|%", negate=True),
                        ]
                    ),
                ),
            ],
        )
        # A row's own node, as a name too common to merge is (:meth:`setup`): rows of one name
        # stay apart.
        own = func("md5", concat([lit(f"{self.entity.name}|h|"), c("m.row_key")]))
        apart = query(
            [
                c("m.row_key"),
                _as(c("m.identity"), "merged"),
                _as(case([(eq(c("m.minted"), num(1)), c("m.identity"))], own), "identity"),
            ],
            derived(minted, "m"),
        )
        return [
            create_as(self._t("gat"), gathered),
            create_as(self._t("hld"), held),
            create_as(self._t("spl"), apart),
        ]

    def _settled(self) -> exp.Query:
        """REQ-2375: each resolved row (``idn``) as the guards leave it: a row of a held hub row no
        steward released has its own identity and is resolved by no rung, except an authoritative
        row, resolved by its key alone; one that mints no hub row is left out, so it is unmatched.
        Read once the hub keys are given, as a release names a hub row by its key, and one whose
        key is not known is held."""

        def waiting(column: str) -> exp.Expr:
            held = query([c("identity")], self._t("hld"))
            if self.released:
                merging = query(
                    [c("identity")],
                    self._held(HUB_KEYS),
                    where=in_list(c("hub_key"), self.released),
                )
                held.set("where", exp.Where(this=not_(in_query(c("identity"), merging))))
            return in_query(c(column), held)

        columns = ("score", "match", "resolved", "rung", "rung_key_space")
        merged = query(
            _cs("i.row_key", "i.identity", *(f"i.{name}" for name in columns)),
            self._t("idn", "i"),
            where=not_(waiting("i.identity")),
        )
        alone: list[exp.Expr] = (
            _cs(*(f"i.{name}" for name in columns))
            if self.entity.keyed
            else [
                _as(cast(num(1.0), "DOUBLE PRECISION"), "score"),
                _as(lit("exact"), "match"),
                _as(boolean(False), "resolved"),
                _as(lit(RUNG_UNRESOLVED), "rung"),
                _as(null_of("TEXT"), "rung_key_space"),
            ]
        )
        apart = query(
            [*_cs("s.row_key", "s.identity"), *alone],
            self._t("spl", "s"),
            joins=[join(self._t("idn", "i"), _by(("i.row_key", "s.row_key")))],
            where=waiting("s.merged"),
        )
        return union_all([merged, apart])

    def _held_listing(self) -> list[exp.Expr]:
        """REQ-2375: each domain's held hub rows of ``entity``, a steward's decided ones included,
        replacing the entity's last ones (:data:`HELD_COLUMNS`)."""
        name = case([(_is("o.role", "name"), c("o.raw_value"))])
        named = query(
            [
                *_cs("i.identity", "o.domain_id"),
                _as(func("min", name), "name"),
            ],
            self._t("idn", "i"),
            joins=[
                join(self._t("hld", "h"), _by(("h.identity", "i.identity"))),
                join(self._t("obs", "o"), _by(("o.row_key", "i.row_key"))),
            ],
            where=is_not_null(c("o.domain_id")),
            group=_cs("i.identity", "o.domain_id"),
        )
        gathered = query(
            [
                *_cs("i.identity", "o.domain_id", "o.key_space", "o.source_table"),
                c("o.source_column"),
                _as(func("min", c("o.raw_value")), "raw_value"),
            ],
            self._t("idn", "i"),
            joins=[
                join(self._t("obs", "o"), _by(("o.row_key", "i.row_key"))),
                join(
                    self._t("gat", "g"),
                    _by(
                        ("g.identity", "i.identity"),
                        ("g.domain_id", "o.domain_id"),
                        ("g.key_space", "o.key_space"),
                    ),
                ),
            ],
            where=_is("o.role", "identifier"),
            group=_cs(
                "i.identity",
                "o.domain_id",
                "o.key_space",
                "o.source_table",
                "o.source_column",
                "o.norm_value",
            ),
        )
        of_values = ("key_space", "source_table", "source_column", "raw_value")
        listed = [
            query(
                [
                    _as(lit(self.entity.name), "entity"),
                    *_cs("k.hub_key", "h.size"),
                    _as(num(int(self.entity.hub_size_limit)), "size_limit"),
                    c("n.name"),
                    *values,
                    c("n.domain_id"),
                ],
                derived(named.copy(), "n"),
                joins=[
                    join(self._t("hld", "h"), _by(("h.identity", "n.identity"))),
                    join(
                        derived(self._one_key_each(HUB_KEYS), "k"),
                        _by(("k.identity", "n.identity")),
                    ),
                    *more,
                ],
            )
            for values, more in (
                ([_as(null_of("TEXT"), name) for name in of_values], []),
                (
                    _cs(*(f"g.{name}" for name in of_values)),
                    [
                        join(
                            derived(gathered, "g"),
                            _by(("g.identity", "n.identity"), ("g.domain_id", "n.domain_id")),
                        )
                    ],
                ),
            )
        ]
        return self._into_domains(self.targets.held_table, HELD_COLUMNS, union_all(listed))

    @_all_named
    def aside(self) -> list[exp.Expr]:
        """The statements after every hub row has its key (:meth:`identified`) that write no row a
        reader is served: the links, the hub rows and the blocks staged, then the entity's new links written aside -- each
        row's own, the candidates of names too common to merge and of suggested identity
        relationships, then (for a closed entity) the unmatched rows and (with a threshold) the
        fuzzy candidates."""
        e = self.entity
        keyed = query(
            _cs("i.row_key", "k.hub_key", "i.score", "i.match")
            + _cs("i.resolved", "i.rung", "i.rung_key_space"),
            derived(self._settled(), "i"),
            joins=[
                join(derived(self._one_key_each(HUB_KEYS), "k"), _by(("k.identity", "i.identity")))
            ],
        )
        out: list[exp.Expr] = [create_as(self._t("row"), keyed)]
        # REQ-2281 (amended 2026-12-07, ATTRIBUTES FROM THE TERM): a locator source's row is
        # linked by its foreign identifier, the one value it observes (billing's customer_id). It is
        # that table's rows alone: another of its registered name, in its domain or another, may
        # be joined by a column of the same name, which is no source of the entity.
        located = [
            and_all(
                [
                    eq(c("o.domain_id"), lit(g.domain_id)),
                    eq(c("o.served_name"), lit(g.served_name)),
                    eq(c("o.source_column"), lit(g.column_name)),
                ]
            )
            for g in self.groundings
            if g.role == LOCATOR
        ]
        # REQ-2281 (amended 2026-12-08, AN ALIAS LIST MAY CARRY A SCORE): a name matched through a
        # listed alias carries the alias's score, so its link scores the lower of the two.
        capped = case(
            [(lt(c("o.score"), c("r.score")), c("o.score"))],
            c("r.score"),
        )
        linked: exp.Query = query(
            [
                *_cs(
                    "o.entity",
                    "r.hub_key",
                    "o.source_ref",
                    "o.source_table",
                    "o.source_column",
                    "o.raw_value",
                    "o.norm_value",
                    "o.own_norm",
                    "o.role",
                    "o.key_space",
                    "o.row_key",
                ),
                _as(cast(capped, "DOUBLE PRECISION"), "score"),
                *_cs(
                    "r.match",
                    "r.rung",
                    "r.rung_key_space",
                    "o.seen_at",
                    "o.domain_id",
                    "o.canon_rank",
                    "r.resolved",
                    "o.served_name",
                ),
            ],
            self._t("obs", "o"),
            joins=[join(self._t("row", "r"), _by(("r.row_key", "o.row_key")))],
            where=or_all([neq(c("o.role"), lit(LOCATOR)), *located]),
        )
        withheld = _not_withheld(self.exclusions)
        if withheld:
            linked = query([exp.Star()], derived(linked, "k"), where=withheld[0])
        out.append(create_as(self._t("link"), linked))
        for d in self.domains:
            out.extend(link_table_statements(self.targets.link_table(d)))
        out.append(self._staged_hub())
        out.extend(self._staged_blocks())
        out.append(create_table(self._t("placed"), _PLACED_COLUMNS))
        # REQ-2281 (amended 2026-12-07): a link records only what resolved its row. An attribute
        # observation stays in the staged links, which survivorship and the values table read, and
        # is never written to a domain's link table.
        # REQ-2281 (amended 2026-12-14): it records the row's own value, never the name an alias
        # of another column matched it as.
        own = query(
            [
                _as(c("own_norm"), name) if name == "norm_value" else col(name)
                for name, _ in _PLACED_COLUMNS
            ],
            self._t("link"),
            where=neq(c("role"), lit("attribute")),
        )
        out.append(insert(self._t("placed"), _PLACED_COLUMNS, own))
        out.append(self._common())
        if self._suggests:
            out.append(self._suggested())
        if e.mints_from_canonical:
            out.append(self._unmatched())
        if e.fuzzy_threshold is not None:
            out.append(self._fuzzy())
        return out

    def _vetoed_pairs(self) -> exp.Query:
        """REQ-2373: every vetoed pair (row keys, kind, the node it would have joined by, score
        0): the first pass's, and for a closed entity each other row's conflict with a row of the
        canonical hub row it shares a node with."""
        pairs = query(
            _cs("a_key", "b_key", "key_space", "joined_by", "score"),
            self._t("pair"),
            where=eq(c("score"), num(0)),
        )
        if not self.entity.mints_from_canonical:
            return pairs
        shared = query(
            [
                _as(c("o.row_key"), "a_key"),
                _as(c("m.row_key"), "b_key"),
                _as(_tail(c("l.label")), "joined_by"),
            ],
            self._t("obs", "o"),
            joins=[
                join(self._t("rn", "r"), eq(c("r.node"), _node("o"))),
                join(self._t("lab", "l"), _by(("l.row_key", "r.row_key"))),
                join(self._t("lab", "m"), _by(("m.label", "l.label"))),
            ],
            where=and_all([neq(c("o.role"), lit("attribute")), is_null(c("o.canon_rank"))]),
            distinct=True,
        )
        kinds = query(
            _cs("s.a_key", "s.b_key", "x.key_space", "s.joined_by"),
            derived(shared, "s"),
            joins=[
                join(self._t("ids", "x"), _by(("x.row_key", "s.a_key"))),
                join(
                    self._t("ids", "y"),
                    _by(
                        ("y.row_key", "s.b_key"),
                        ("y.domain_id", "x.domain_id"),
                        ("y.key_space", "x.key_space"),
                    ),
                ),
            ],
            distinct=True,
        )
        sharing = exists(
            query(
                [num(1)],
                self._t("ids", "x"),
                joins=[
                    join(
                        self._t("ids", "y"),
                        _by(("y.key_space", "x.key_space"), ("y.norm_value", "x.norm_value")),
                    )
                ],
                where=_by(
                    ("x.row_key", "k.a_key"),
                    ("y.row_key", "k.b_key"),
                    ("x.key_space", "k.key_space"),
                ),
            )
        )
        disjoint = query(
            [
                *_cs("a_key", "b_key", "key_space", "joined_by"),
                _as(cast(num(0.0), "DOUBLE PRECISION"), "score"),
            ],
            derived(kinds, "k"),
            where=not_(sharing),
        )
        return union_all([pairs, disjoint])

    def _vetoes(self) -> list[exp.Expr]:
        """REQ-2373: each domain's vetoed pairs of ``entity``, with both rows' hub keys, tables,
        identifier columns and values, names and row keys, replacing the entity's last ones."""
        e = self.entity
        numbered = query(
            [
                *_cs("row_key", "raw_value"),
                _as(row_number([c("row_key")], [asc(c("raw_value"))]), "rn"),
            ],
            self._t("obs"),
            where=_is("role", "name"),
        )
        name = query(
            [c("row_key"), _as(c("raw_value"), "name")],
            derived(numbered, "n"),
            where=eq(c("rn"), num(1)),
        )
        both = union_all(
            [
                query(
                    _cs("a_key", "b_key", "key_space", "joined_by", "score"),
                    derived(self._vetoed_pairs(), "p"),
                ),
                query(
                    _cs("b_key", "a_key", "key_space", "joined_by", "score"),
                    derived(self._vetoed_pairs(), "q"),
                ),
            ]
        )
        joins: list[exp.Join] = []
        columns: list[exp.Expr] = [
            _as(lit(e.name), "entity"),
            *_cs("v.key_space", "v.joined_by", "v.score"),
        ]
        for s in ("a", "b"):
            key = f"v.{s}_key"
            joins += [
                join(self._t("row", f"{s}r"), _by((f"{s}r.row_key", key)), side="LEFT"),
                join(
                    self._t("obs", f"{s}o"),
                    and_all(
                        [
                            eq(c(f"{s}o.row_key"), c(key)),
                            _is(f"{s}o.role", "identifier"),
                            eq(c(f"{s}o.key_space"), c("v.key_space")),
                        ]
                    ),
                ),
                join(derived(name.copy(), f"{s}n"), _by((f"{s}n.row_key", key)), side="LEFT"),
            ]
            columns += [
                _as(c(f"{s}r.hub_key"), f"{s}_hub_key"),
                _as(c(f"{s}o.source_table"), f"{s}_source_table"),
                _as(c(f"{s}o.source_column"), f"{s}_source_column"),
                _as(c(f"{s}o.raw_value"), f"{s}_raw_value"),
                _as(c(f"{s}n.name"), f"{s}_name"),
                _as(c(f"{s}o.row_key"), f"{s}_row_key"),
            ]
        listed = query(
            [*columns, c("ao.domain_id")],
            derived(both, "v"),
            joins=joins,
            # Each pair of values once, the lesser first.
            where=lt(c("ao.norm_value"), c("bo.norm_value")),
            distinct=True,
        )
        return self._into_domains(self.targets.veto_ref, VETO_COLUMNS, listed)

    def _alias_listing(self) -> list[exp.Expr]:
        """REQ-2281 (amended 2026-12-03): each domain's column aliases of ``entity`` -- each alias
        with every name a row holding it has, its column and a spelling of it, and whether it
        maps to two different names (listed for a steward, resolving to neither) -- replacing the
        entity's last ones: what Context Health and the text scanner's vocabulary read. A name none
        of those rows has as its own is a steward's alias's, and its source says so
        (:func:`matched_ref`)."""
        source: exp.Expr = c("a.source_ref")
        if self.entity.aliases:
            of_a_row = func("max", case([(eq(c("n.norm_value"), c("n.own_norm")), num(1))], num(0)))
            source = case(
                [(eq(of_a_row, num(1)), c("a.source_ref"))],
                concat([c("a.source_ref"), lit(f"{_MATCHED}{STEWARDS_ALIAS}")]),
            )
        listed = query(
            [
                c("a.entity"),
                _as(c("a.norm_value"), "alias"),
                _as(c("n.norm_value"), "canonical"),
                _as(source, "source_ref"),
                *_cs("a.source_table", "a.source_column"),
                _as(func("min", c("a.raw_value")), "raw_value"),
                _as(gt(c("m.canonicals"), num(1)), "conflict"),
                c("a.domain_id"),
            ],
            self._t("raw", "a"),
            joins=[
                join(
                    self._t("raw", "n"),
                    and_all([eq(c("n.row_key"), c("a.row_key")), _is("n.role", "name")]),
                ),
                join(
                    self._t("als", "m"),
                    and_all(
                        [
                            eq(c("m.alias"), c("a.norm_value")),
                            neq(c("n.norm_value"), c("a.norm_value")),
                        ]
                    ),
                ),
            ],
            where=_is("a.role", "alias"),
            group=_cs(
                "a.entity",
                "a.norm_value",
                "n.norm_value",
                "a.source_ref",
                "a.source_table",
                "a.source_column",
                "m.canonicals",
                "a.domain_id",
            ),
        )
        # REQ-2281 (amended 2026-12-08, ALIAS LISTS FROM A PAIR OF COLUMNS): each alias an alias
        # list gives, with its canonical name, listed as a column alias is.
        from_lists = query(
            [
                c("a.entity"),
                _as(c("a.norm_value"), "alias"),
                _as(c("a.canonical"), "canonical"),
                *_cs("a.source_ref", "a.source_table", "a.source_column"),
                _as(func("min", c("a.raw_value")), "raw_value"),
                _as(gt(c("m.canonicals"), num(1)), "conflict"),
                c("a.domain_id"),
            ],
            self._t("raw", "a"),
            joins=[join(self._t("als", "m"), eq(c("m.alias"), c("a.norm_value")))],
            where=_is("a.role", LISTED_ROLE),
            group=_cs(
                "a.entity",
                "a.norm_value",
                "a.canonical",
                "a.source_ref",
                "a.source_table",
                "a.source_column",
                "m.canonicals",
                "a.domain_id",
            ),
        )
        return self._into_domains(
            self.targets.aliases_ref, ALIAS_COLUMNS, union_all([listed, from_lists])
        )

    def _candidate_link(self, hub: str, score: exp.Expr, match: str) -> list[exp.Expr]:
        """A link row's columns from link ``l``, with hub row ``hub``'s key, ``score`` and
        ``match``: a scored candidate, so its rung is probabilistic (REQ-2281 amended
        2026-12-04)."""
        return [
            c("l.entity"),
            c(f"{hub}.hub_key"),
            *_cs(
                "l.source_ref",
                "l.source_table",
                "l.source_column",
                "l.raw_value",
            ),
            # The row's own value (REQ-2281 amended 2026-12-14), as its other links hold it.
            _as(c("l.own_norm"), "norm_value"),
            *_cs(
                "l.role",
                "l.key_space",
                "l.row_key",
            ),
            _as(cast(score, "DOUBLE PRECISION"), "score"),
            _as(lit(match), "match"),
            _as(lit(RUNG_PROBABILISTIC), "rung"),
            _as(null_of("TEXT"), "rung_key_space"),
            *_cs("l.seen_at", "l.domain_id"),
        ]

    def _common(self) -> exp.Expr:
        """REQ-2372: each name too common to merge (its frequency above the entity's
        threshold), linked as a scored candidate (``candidate``) to every other hub row holding a
        row of the same name, scored by its exact band. A candidate never merges; an excluded
        link is never written as one, nor one between rows that conflict (REQ-2373), nor one of a
        row a deterministic rung resolved (REQ-2281 amended 2026-12-04)."""
        holders = query(
            _cs("hub_key", "norm_value"), self._t("link"), where=_is("role", "name"), distinct=True
        )
        scored = query(
            self._candidate_link("o", c("w.score"), "candidate"),
            self._t("link", "l"),
            joins=[
                join(
                    self._t("nw", "w"),
                    and_all([eq(c("w.norm_value"), c("l.norm_value")), not_(c("w.merges"))]),
                ),
                join(
                    derived(holders, "o"),
                    and_all(
                        [
                            eq(c("o.norm_value"), c("l.norm_value")),
                            neq(c("o.hub_key"), c("l.hub_key")),
                        ]
                    ),
                ),
            ],
            where=and_all([_is("l.role", "name"), not_(c("l.resolved"))]),
        )
        where = [self._unconflicted(scored, "link", "hub_key"), *_not_withheld(self.exclusions)]
        return self._aside(scored, distinct=True, where=where)

    def _suggested(self) -> exp.Expr:
        """REQ-2281 (amended 2026-12-01): each row a suggested identity relationship joins to a
        row of another hub row, linked to that hub row as a scored candidate (``candidate``), by
        the relationship's column: scored by the suggestion's confidence times the best
        similarity of the two rows' names, or by the confidence alone where either row has none.
        A candidate never merges; an excluded link is never written as one, nor one between rows
        that conflict (REQ-2373), nor one of a row a deterministic rung resolved (amended
        2026-12-04)."""
        similar = case(
            [
                (
                    and_all([is_not_null(c("sn.norm_value")), is_not_null(c("tn.norm_value"))]),
                    similarity_expr(c("sn.norm_value"), c("tn.norm_value")),
                )
            ]
        )
        score = exp.Mul(
            this=c("s.score"), expression=func("coalesce", func("max", similar), num(1.0))
        )
        carried = _cs(
            "s.entity",
            "r.hub_key",
            "s.source_ref",
            "s.source_table",
            "s.source_column",
            "s.raw_value",
            "s.norm_value",
            "s.key_space",
            "s.row_key",
            "s.seen_at",
            "s.domain_id",
        )

        def named(alias: str, end: str) -> exp.Join:
            return join(
                self._t("obs", alias),
                and_all(
                    [_by((f"{alias}.row_key", f"{end}.row_key")), _is(f"{alias}.role", "name")]
                ),
                side="LEFT",
            )

        scored = query(
            [
                *carried,
                _as(lit(LOCATOR), "role"),
                _as(cast(score, "DOUBLE PRECISION"), "score"),
                _as(lit("candidate"), "match"),
                _as(lit(RUNG_PROBABILISTIC), "rung"),
                _as(null_of("TEXT"), "rung_key_space"),
            ],
            self._t(self.SUGGESTED_STAGE, "s"),
            joins=[
                join(
                    self._t(self.SUGGESTED_STAGE, "t"),
                    and_all(
                        [
                            _by(("t.key_space", "s.key_space"), ("t.norm_value", "s.norm_value")),
                            neq(c("t.source_ref"), c("s.source_ref")),
                            neq(c("t.row_key"), c("s.row_key")),
                        ]
                    ),
                ),
                join(self._t("row", "r"), _by(("r.row_key", "t.row_key"))),
                join(self._t("row", "q"), _by(("q.row_key", "s.row_key")), side="LEFT"),
                named("sn", "s"),
                named("tn", "t"),
            ],
            where=or_all(
                [
                    is_null(c("q.row_key")),
                    and_all([not_(c("q.resolved")), neq(c("q.hub_key"), c("r.hub_key"))]),
                ]
            ),
            group=[*(g.copy() for g in carried), c("s.score")],
        )
        where = [self._unconflicted(scored, "link", "hub_key"), *_not_withheld(self.exclusions)]
        return self._aside(scored, where=where)

    def _in_service(self) -> exp.Select:
        """The entity's hub rows in service that have a name, each by the name it is matched as
        (the staged hub's ``match_name``: its own, or the one an alias of it stands for): every
        staged row but one a steward excluded whole. Read of the stage, since the candidates are
        written aside before the hub is."""
        whole = self._excluded_whole()
        return query(
            [c("hub_key"), _as(c("match_name"), "norm_name")],
            self._t("hub"),
            where=and_all(
                [
                    is_not_null(c("match_name")),
                    *([not_(in_list(c("hub_key"), whole))] if whole else []),
                ]
            ),
        )

    def _excluded_whole(self) -> list[str]:
        """The keys of the hub rows a steward excluded whole."""
        return [x.hub_key for x in self.exclusions if x.whole_entity]

    def _unmatched(self) -> exp.Expr:
        """REQ-2281 (amended 2026-12-01): a closed entity's rows that link to no canonical hub
        row, each listed with its best candidate (by name similarity) among the hub rows sharing
        a block with it (REQ-2374) and that score."""

        def rows() -> exp.Select:
            linked = exists(
                query([num(1)], self._t("row", "r"), where=_by(("r.row_key", "o.row_key")))
            )
            return query(
                [c("o.*")],
                self._t("obs", "o"),
                where=and_all(
                    [
                        not_(in_values(c("o.role"), [lit("attribute"), lit(LOCATOR)])),
                        not_(linked),
                    ]
                ),
            )

        sim = similarity_expr(c("u.norm_value"), c("h.norm_name"))
        # REQ-2372: scored by the band the two names agree in, against the candidate's name.
        scored = query(
            [
                c("u.row_key"),
                c("h.hub_key"),
                _as(pair_score_expr(sim, "w"), "score"),
                _as(row_number([c("u.row_key")], [desc(sim.copy()), asc(c("h.hub_key"))]), "rn"),
            ],
            derived(rows(), "u"),
            joins=[
                join(self._t("cand", "p"), _by(("p.row_key", "u.row_key"))),
                join(derived(self._in_service(), "h"), _by(("h.hub_key", "p.hub_key"))),
                join(self._t("nw", "w"), _by(("w.norm_value", "h.norm_name"))),
            ],
            where=_is("u.role", "name"),
        )
        best = query(
            _cs("row_key", "hub_key", "score"), derived(scored, "c"), where=eq(c("rn"), num(1))
        )
        listed = query(
            [
                c("u.entity"),
                c("b.hub_key"),
                *_cs(
                    "u.source_ref",
                    "u.source_table",
                    "u.source_column",
                    "u.raw_value",
                ),
                _as(c("u.own_norm"), "norm_value"),
                *_cs(
                    "u.role",
                    "u.key_space",
                    "u.row_key",
                ),
                _as(cast(c("b.score"), "DOUBLE PRECISION"), "score"),
                _as(lit("unmatched"), "match"),
                _as(
                    case(
                        [(is_null(c("b.hub_key")), lit(RUNG_UNRESOLVED))],
                        lit(RUNG_PROBABILISTIC),
                    ),
                    "rung",
                ),
                _as(null_of("TEXT"), "rung_key_space"),
                *_cs("u.seen_at", "u.domain_id"),
            ],
            derived(rows(), "u"),
            joins=[join(derived(best, "b"), _by(("b.row_key", "u.row_key")), side="LEFT")],
        )
        return self._aside(listed)

    def _fuzzy(self) -> exp.Expr:
        """REQ-2281 MATCHING: each name linked to a hub row, also linked as a scored candidate to
        every other in-service hub row sharing a block with its row (REQ-2374) whose name is
        similar enough (``fuzzy_threshold``), scored
        by the Levenshtein similarity band the two names agree in against the frequency of the
        candidate's name (REQ-2372). A candidate never merges; an excluded link is never written
        as one, nor one between rows that conflict (REQ-2373). Only a row no deterministic rung
        resolved is ever a candidate (REQ-2281 amended 2026-12-04)."""
        e = self.entity
        assert e.fuzzy_threshold is not None
        sim = similarity_expr(c("l.norm_value"), c("h.norm_name"))
        scored = query(
            [*self._candidate_link("h", pair_score_expr(sim, "w"), "fuzzy"), _as(sim, "sim")],
            self._t("link", "l"),
            joins=[
                join(self._t("cand", "p"), _by(("p.row_key", "l.row_key"))),
                join(
                    derived(self._in_service(), "h"),
                    and_all(
                        [eq(c("h.hub_key"), c("p.hub_key")), neq(c("h.hub_key"), c("l.hub_key"))]
                    ),
                ),
                join(self._t("nw", "w"), _by(("w.norm_value", "h.norm_name"))),
            ],
            where=and_all([_is("l.role", "name"), not_(c("l.resolved"))]),
        )
        where = [
            gte(c("sim"), num(float(e.fuzzy_threshold))),
            lt(c("sim"), num(1)),
            self._unconflicted(scored, "link", "hub_key"),
            *_not_withheld(self.exclusions),
        ]
        return self._aside(scored, distinct=True, where=where)

    def _staged_hub(self) -> exp.Expr:
        """The stage table of the hub rows the staged links resolve to, each with its shown name
        and the name it is matched as."""
        e = self.entity
        # REQ-2281 (amended 2026-12-01): "a hub row's display name is the value from the
        # highest-ranked canonical source linked to it ... where no canonical source links to a
        # hub row, its display name comes from the entity's survivorship rule, and the hub row
        # shows that reason". A hub row no name grounding links to has none, and says so.
        reason = case(
            [(is_not_null(c("canon_rank")), lit("canonical"))],
            lit("survivorship:" + e.survivorship),
        )
        named = query(
            [
                c("hub_key"),
                _as(c("raw_value"), "display_name"),
                _as(c("source_ref"), "display_source"),
                # REQ-2281 (amended 2026-12-14): the shown name normalized, of the column
                # display_source names; what it is matched as is the stage's alone.
                _as(c("own_norm"), "norm_name"),
                _as(c("norm_value"), "match_name"),
                # Cast: a case of literals is never NULL to ClickHouse, whose left join below then
                # reads a hub row of no name as an empty reason.
                _as(cast(reason, "TEXT"), "display_reason"),
                _as(row_number([c("hub_key")], [*_canon_first(), *_ranking(e.survivorship)]), "rn"),
            ],
            self._t("link"),
            where=_is("role", "name"),
        )
        current = query(
            [
                *_cs("k.hub_key", "n.display_name", "n.display_source"),
                _as(func("coalesce", c("n.display_reason"), lit("no_name")), "display_reason"),
                *_cs("n.norm_name", "n.match_name"),
            ],
            derived(query([c("hub_key")], self._t("link"), distinct=True), "k"),
            joins=[
                join(
                    derived(named, "n"),
                    and_all([eq(c("n.hub_key"), c("k.hub_key")), eq(c("n.rn"), num(1))]),
                    side="LEFT",
                )
            ],
        )
        return create_as(self._t("hub"), current)

    def _hub(self) -> list[exp.Expr]:
        """The hub's rows brought to the staged ones: those that stay updated, those gone retired,
        the new ones added."""
        e = self.entity
        hub = self.targets.hub_table(e.name)
        ts = cast(lit(self.now), "TIMESTAMP")

        def unheld_by(table: exp.Table) -> exp.Not:
            """No row of ``table`` has the hub row's key. NOT EXISTS, never NOT IN, which
            PostgreSQL reads once per hub row where the keys outgrow its memory for hashing."""
            same = eq(c("k.hub_key"), col_of(hub, "hub_key"))
            return not_(exists(query([num(1)], table_as(table, "k"), where=same)))

        shown = ("display_name", "display_source", "display_reason", "norm_name")
        sets: list[tuple[str, exp.Expr]] = [
            ("last_seen", ts),
            ("retired", boolean(False)),
            *((name, c(f"s.{name}")) for name in shown),
        ]
        # One joined update: each staged row brought to its hub row by the join, never by a
        # subquery a hub row, which PostgreSQL runs once per hub row over the whole stage.
        restaged = update(hub.copy(), sets, eq(c("s.hub_key"), col_of(hub, "hub_key")))
        restaged.set("from_", exp.From(this=self._t("hub", "s")))
        added = query(
            [
                *_cs(*(f"s.{name}" for name in ("hub_key", *shown))),
                ts.copy(),
                ts.copy(),
                boolean(False),
                boolean(False),
            ],
            self._t("hub", "s"),
            where=not_(
                exists(query([num(1)], table_as(hub, "h"), where=_by(("h.hub_key", "s.hub_key"))))
            ),
        )
        whole = self._excluded_whole()
        flag: exp.Expr = in_list(col("hub_key"), whole) if whole else boolean(False)
        return [
            create_table(hub.copy(), HUB_COLUMNS),
            # REQ-2394: a row under a key no identity holds is of no build that keys hub rows as
            # this one does: a derived row, replaced, never served under that key again.
            delete(hub.copy(), unheld_by(self._held(HUB_KEYS))),
            restaged,
            update(
                hub.copy(),
                [("retired", boolean(True))],
                and_all(
                    [
                        eq(col("retired"), boolean(False)),
                        unheld_by(self._t("hub")),
                    ]
                ),
            ),
            # REQ-2281 (amended 2026-12-14): a retired row's name is its shown name normalized, as
            # every other row's is.
            update(
                hub.copy(),
                [("norm_name", value_expr(e, "name", None, (), col("display_name")))],
                eq(col("retired"), boolean(True)),
            ),
            insert(hub.copy(), HUB_COLUMNS, added),
            update(hub.copy(), [("excluded", flag)]),
        ]

    def _values(self) -> list[exp.Expr]:
        e = self.entity
        values = self.targets.values_table(e.name)
        top = query(
            [c("hub_key"), _as(func("min", c("canon_rank")), "top")],
            self._t("link"),
            group=[c("hub_key")],
        )
        ranked = query(
            [
                *_cs("l.hub_key", "l.key_space", "l.norm_value", "l.source_ref"),
                _as(
                    func("coalesce", eq(c("l.canon_rank"), c("t.top")), boolean(False)),
                    "reference",
                ),
                _as(
                    case([(is_not_null(c("l.canon_rank")), lit("canonical"))], lit("linked")),
                    "reason",
                ),
                _as(
                    row_number(
                        _cs("l.hub_key", "l.key_space"),
                        [*_canon_first("l."), asc(c("l.norm_value"))],
                    ),
                    "rn",
                ),
            ],
            self._t("link", "l"),
            joins=[join(derived(top, "t"), _by(("t.hub_key", "l.hub_key")))],
            where=_is("l.role", "identifier"),
        )
        identifiers = query(
            [
                c("hub_key"),
                _as(lit("identifier"), "role"),
                c("key_space"),
                _as(c("norm_value"), "value"),
                *_cs("source_ref", "reference", "reason"),
            ],
            derived(ranked, "i"),
            where=eq(c("rn"), num(1)),
        )
        # REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): a name is held once per
        # column it was read from, so a reader is shown it only where it reads that column whole.
        named = query(
            [
                c("hub_key"),
                _as(lit("name"), "role"),
                _as(null_of("TEXT"), "key_space"),
                _as(c("own_norm"), "value"),
                c("source_ref"),
                _as(boolean(False), "reference"),
                _as(null_of("TEXT"), "reason"),
            ],
            self._t("link"),
            where=_is("role", "name"),
            distinct=True,
        )
        # The name an alias stands for is the alias's source's, matched by the row's: held once per
        # pair of them, under both (:func:`matched_ref`).
        matched = query(
            [
                c("l.hub_key"),
                _as(lit("name"), "role"),
                _as(null_of("TEXT"), "key_space"),
                _as(c("p.canonical"), "value"),
                _as(concat([c("l.source_ref"), lit(_MATCHED), c("p.source_ref")]), "source_ref"),
                _as(boolean(False), "reference"),
                _as(null_of("TEXT"), "reason"),
            ],
            self._t("link", "l"),
            joins=[
                join(
                    self._t("alp", "p"),
                    _by(("p.alias", "l.own_norm"), ("p.canonical", "l.norm_value")),
                )
            ],
            where=_is("l.role", "name"),
            distinct=True,
        )
        # REQ-2281 (amended 2026-12-28, THE GOLDEN RECORD NAMES ITS SOURCES): each table with a
        # row matched to the hub row, whether or not a value of it is kept: by its row's own name
        # for it, once per column of its own linked, so a reader is told of the table only by a
        # column of it they read whole. A looked-up attribute's link names the lookup's column, so
        # its row's own column, which only refers to it, is told as that (:func:`referring_ref`).
        # A name found in text and a crosswalk's row are of no source.
        own = [c("source_table"), lit("."), c("source_column")]
        sources = query(
            [
                c("hub_key"),
                _as(lit(SOURCE_ROLE), "role"),
                _as(null_of("TEXT"), "key_space"),
                _as(c("served_name"), "value"),
                _as(
                    case(
                        [(eq(c("source_ref"), concat(own)), c("source_ref"))],
                        concat([*(part.copy() for part in own), lit(_REFERRING)]),
                    ),
                    "source_ref",
                ),
                _as(boolean(False), "reference"),
                _as(null_of("TEXT"), "reason"),
            ],
            self._t("link"),
            where=is_not_null(c("served_name")),
            distinct=True,
        )
        parts: list[exp.Query] = [identifiers, named, matched, sources]
        if e.aliases:
            # One a steward's alias had a part in: matched as a name no alias column says it is.
            told = exists(
                query(
                    [num(1)],
                    self._t("alp", "p"),
                    where=_by(("p.alias", "l.own_norm"), ("p.canonical", "l.norm_value")),
                )
            )
            parts.append(
                query(
                    [
                        c("l.hub_key"),
                        _as(lit("name"), "role"),
                        _as(null_of("TEXT"), "key_space"),
                        _as(c("l.norm_value"), "value"),
                        _as(
                            concat([c("l.source_ref"), lit(_MATCHED + STEWARDS_ALIAS)]),
                            "source_ref",
                        ),
                        _as(boolean(False), "reference"),
                        _as(null_of("TEXT"), "reason"),
                    ],
                    self._t("link", "l"),
                    where=and_all(
                        [
                            _is("l.role", "name"),
                            neq(c("l.norm_value"), c("l.own_norm")),
                            not_(told),
                        ]
                    ),
                    distinct=True,
                )
            )
        if e.keyed:
            # REQ-2281 (amended 2026-12-03): a keyed hub row's authoritative key, its identity.
            parts.append(
                query(
                    [
                        c("hub_key"),
                        _as(lit(KEY_ROLE), "role"),
                        c("key_space"),
                        _as(c("norm_value"), "value"),
                        c("source_ref"),
                        _as(boolean(True), "reference"),
                        _as(lit("authoritative"), "reason"),
                    ],
                    self._t("link"),
                    where=_is("role", KEY_ROLE),
                    distinct=True,
                )
            )
        for attribute, rule in sorted(self._attributes.items()):
            reason = case(
                [(is_not_null(c("canon_rank")), lit("canonical"))], lit("survivorship:" + rule)
            )
            survivors = query(
                [
                    *_cs("hub_key", "key_space", "raw_value", "source_ref"),
                    _as(reason, "reason"),
                    _as(row_number([c("hub_key")], [*_canon_first(), *_ranking(rule)]), "rn"),
                ],
                self._t("link"),
                where=and_all([_is("role", "attribute"), _is("key_space", attribute)]),
            )
            parts.append(
                query(
                    [
                        c("hub_key"),
                        _as(lit("attribute"), "role"),
                        c("key_space"),
                        _as(c("raw_value"), "value"),
                        c("source_ref"),
                        _as(boolean(False), "reference"),
                        c("reason"),
                    ],
                    derived(survivors, "a"),
                    where=eq(c("rn"), num(1)),
                )
            )
        rows = query(names(VALUE_COLUMNS), derived(union_all(parts), "v"))
        return [
            create_table(values.copy(), VALUE_COLUMNS),
            delete(values.copy(), neq(col("role"), lit("broader"))),
            insert(values.copy(), VALUE_COLUMNS, rows),
        ]

    def _weights(self) -> list[exp.Expr]:
        """REQ-2372: each domain's names of ``entity`` with their weights, replacing the
        entity's last ones: what a pair's explanation reads."""
        e = self.entity
        out: list[exp.Expr] = []
        for d in self.domains:
            table = self.targets.weights_table(d)
            held = exists(
                query(
                    [num(1)],
                    self._t("obs", "o"),
                    where=and_all(
                        [
                            _is("o.role", "name"),
                            eq(c("o.norm_value"), c("w.norm_value")),
                            _is("o.domain_id", d),
                        ]
                    ),
                )
            )
            rows = query(
                [lit(e.name), *(c(f"w.{name}") for name, _ in WEIGHT_COLUMNS[1:])],
                self._t("nw", "w"),
                where=held,
            )
            out.append(create_table(table.copy(), WEIGHT_COLUMNS))
            out.append(delete(table.copy(), _is("entity", e.name)))
            out.append(insert(table.copy(), WEIGHT_COLUMNS, rows))
        return out

    @property
    def _compared(self) -> bool:
        """Whether the entity compares rows by block: only fuzzy matching and a closed entity's
        unmatched rows read the candidates."""
        return self.entity.fuzzy_threshold is not None or self.entity.mints_from_canonical

    def _staged_blocks(self) -> list[exp.Expr]:
        """REQ-2374: the stage tables of each row's blocks (``blk``: row, domain, key, value) and
        of the candidate hub rows of each row (``cand``: the hub rows holding a row of a block of
        its, by an equi-join on the block, within blocks no larger than the entity's limit); none
        for an entity that compares no rows."""
        if not self._compared:
            return []
        e = self.entity
        limit = int(e.block_size_limit)
        roles = {g.role for g in self.groundings} | ({"name"} if self.found else set())
        keys = effective_keys(e.blocking_keys, roles)
        selects: list[exp.Query] = [
            query(
                [
                    *_cs("row_key", "domain_id"),
                    _as(lit(k.spec), "block_key"),
                    _as(k.expr(c("norm_value")), "block_value"),
                ],
                self._t("obs"),
                where=and_all(
                    [_is("role", k.role), *([] if k.kind is None else [_is("key_space", k.kind)])]
                ),
            )
            for k in keys
        ]
        if not selects:
            selects = [
                query(
                    [
                        _as(null_of("TEXT"), name)
                        for name in ("row_key", "domain_id", "block_key", "block_value")
                    ],
                    where=eq(num(1), num(0)),
                )
            ]
        block = _cs("block_key", "block_value")
        within = query(
            block,
            self._t("blk"),
            group=[b.copy() for b in block],
            having=lte(count(), num(limit)),
        )
        blocks = query(
            _cs("row_key", "domain_id", "block_key", "block_value"),
            derived(union_all(selects), "b"),
            where=and_all([is_not_null(c("block_value")), neq(c("block_value"), lit(""))]),
            distinct=True,
        )
        hubs = query(_cs("row_key", "hub_key"), self._t("link"), distinct=True)
        candidates = query(
            _cs("a.row_key", "l.hub_key"),
            self._t("blk", "a"),
            joins=[
                join(derived(within, "k"), _same_block("k", "a")),
                join(self._t("blk", "b"), _same_block("b", "a")),
                join(derived(hubs, "l"), _by(("l.row_key", "b.row_key"))),
            ],
            distinct=True,
        )
        return [create_as(self._t("blk"), blocks), create_as(self._t("cand"), candidates)]

    def _blocking(self) -> list[exp.Expr]:
        """REQ-2374: each domain's blocks past the entity's limit, replacing the entity's last
        ones; an entity that compares no rows only clears them."""
        e = self.entity
        limit = int(e.block_size_limit)
        out: list[exp.Expr] = []
        for d in self.domains:
            table = self.targets.blocks_table(d)
            out.append(create_table(table.copy(), BLOCK_COLUMNS))
            out.append(delete(table.copy(), _is("entity", e.name)))
        if not self._compared:
            return out
        block = _cs("block_key", "block_value")
        past = query(
            [*(b.copy() for b in block), _as(count(), "size")],
            self._t("blk"),
            group=[b.copy() for b in block],
            having=gt(count(), num(limit)),
        )
        for d in self.domains:
            held = exists(
                query(
                    [num(1)],
                    self._t("blk", "x"),
                    where=and_all([_same_block("x", "s"), _is("x.domain_id", d)]),
                )
            )
            rows = query(
                [lit(e.name), *_cs("s.block_key", "s.block_value", "s.size"), num(limit)],
                derived(past.copy(), "s"),
                where=held,
            )
            out.append(insert(self.targets.blocks_table(d).copy(), BLOCK_COLUMNS, rows))
        return out


def _same_block(alias: str, other: str) -> exp.Expr:
    return _by(
        (f"{alias}.block_key", f"{other}.block_key"),
        (f"{alias}.block_value", f"{other}.block_value"),
    )


@_all_named
def broader_statements(
    narrower: Entity,
    broader: Entity,
    narrower_domains: Iterable[str],
    broader_domains: Iterable[str],
    targets: BuildTargets,
) -> list[exp.Expr]:
    """REQ-2281 (amended 2026-12-01): "a narrower term may be an entity of its own, and its hub
    rows map to the hub rows of the broader entity they resolve to". Each of ``narrower``'s hub
    rows, in its values table, names the ``broader`` hub rows its linked values resolve to there."""
    values = targets.values_table(narrower.name)
    out: list[exp.Expr] = [
        create_table(values.copy(), VALUE_COLUMNS),
        delete(values.copy(), and_all([_is("role", "broader"), _is("key_space", broader.name)])),
    ]

    def linked(entity: Entity, domains: Iterable[str]) -> list[exp.Query]:
        return [
            query(
                _cs("hub_key", "source_ref", "raw_value"),
                targets.link_table(d).copy(),
                where=and_all(
                    [
                        _is("entity", entity.name),
                        in_values(c("match"), [lit("exact"), lit("name")]),
                    ]
                ),
            )
            for d in sorted(set(domains))
        ]

    mine, theirs = linked(narrower, narrower_domains), linked(broader, broader_domains)
    if not mine or not theirs:
        return out
    rows = query(
        [
            c("n.hub_key"),
            lit("broader"),
            lit(broader.name),
            c("b.hub_key"),
            null_of("TEXT"),
            boolean(False),
            null_of("TEXT"),
        ],
        derived(union_all(mine), "n"),
        joins=[
            join(
                derived(union_all(theirs), "b"),
                _by(("b.source_ref", "n.source_ref"), ("b.raw_value", "n.raw_value")),
            )
        ],
        distinct=True,
    )
    out.append(insert(values.copy(), VALUE_COLUMNS, rows))
    return out


def transpiled(statements: Iterable[str | exp.Expr], dialect: str) -> list[str]:
    return [_transpile(sql, dialect) for sql in statements]
