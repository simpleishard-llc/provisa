# Copyright (c) 2026 Kenneth Stott
# Canary: 47c1ae90-5e2b-4d83-9f16-b08d3a7e52c4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 rule 12: the review of alias suggestions.

SUGGESTIONS. A suggestion is a name, the entity whose alias it may be and the canonical names it
may stand for, best first. It is computed when read and applied by nobody but a steward:

* ``fuzzy`` -- a source row's name the build scored against another hub row's (``match`` fuzzy), or
  a closed entity's unmatched name near its best candidate's (REQ-2281 MATCHING, REQ-2372);
* ``mention`` -- a name text scanning found and approved, of a text type that resolves against the
  entity (REQ-2282), near a hub row's name;
* ``column`` -- an alias the entity's alias columns map to two names, which resolves to neither
  (rule 6).

A name that is already an alias of the entity, or a negative alias, is never suggested, and no
alias is offered as the canonical name of another. A keyed entity takes no suggestion (amended
2026-12-03).

SCORE. The hybrid score of the retired unification review: the geometric mean of the signals a
name and a canonical name have, so a strong no from any one pulls it down. The signals: ``match``,
the build's own pair score (the similarity band against how common the name is); ``similarity``,
the two names' Levenshtein similarity; ``confidence``, the text model's; ``agreement``, the share
of the alias columns' statements of the alias that give this canonical name.

DECISIONS. Accepting writes a steward's alias, which joins the text scanner's vocabulary as every
steward alias does; declining writes a negative alias (:mod:`provisa.entities.store`).
"""

# Requirements: REQ-2281, REQ-2282

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from sqlglot import exp

from provisa.entities.blocking import effective_keys
from provisa.entities.model import Entity
from provisa.entities.normalize import normalize_expr
from provisa.entities.sql_tree import (
    aliased,
    and_all,
    boolean,
    c,
    cast,
    derived,
    desc,
    eq,
    in_values,
    is_not_null,
    lit,
    select,
    table_as,
    union,
    union_all,
)
from provisa.entities.weights import NEAR_BANDS, similarity

if TYPE_CHECKING:
    from provisa.entities.runner import EntityStore
    from provisa.entities.served import ServedTable

FUZZY, MENTION, COLUMN = "fuzzy", "mention", "column"
#: How many of an entity's scored rows one read of the review takes from a domain, best first.
READ_LIMIT = 500
#: How many found names one statement compares with a hub.
_NAMES_PER_READ = 200
#: REQ-2372: how similar two names are to be near: where the lowest near band starts.
NEAR = min(low for _band, low, _share in NEAR_BANDS if low > 0)


@dataclass(frozen=True)
class Evidence:
    """One thing suggesting that ``alias`` stands for ``canonical``: the name as written and as
    the entity's rules normalize it, the canonical name as shown and normalized, the signals it
    scores, and where it was seen (a domain's column; none for a name found in text)."""

    kind: str
    alias: str
    alias_norm: str
    canonical: str
    canonical_norm: str
    signals: tuple[tuple[str, float], ...]
    domain_id: str | None = None
    table_name: str | None = None
    column_name: str | None = None
    #: A steward's alias alone gives its canonical name (``runner.read_column_aliases``).
    stewards: bool = False


@dataclass
class _Option:
    canonical: str
    signals: dict[str, float] = field(default_factory=dict)


def hybrid_score(signals: Iterable[float]) -> float:
    """The geometric mean of ``signals`` (at least one): a strong no from any one pulls the score
    down."""
    listed = list(signals)
    return round(math.prod(listed) ** (1 / len(listed)), 4)


def suggestions(entity: Entity, evidence: Iterable[Evidence]) -> list[dict]:
    """The suggestions ``evidence`` makes for ``entity``, best first: one per name, with each
    canonical name it may stand for and its score. A signal two pieces of evidence give is the
    higher of the two."""
    by_alias: dict[str, dict] = {}
    for e in evidence:
        if (
            e.alias_norm == e.canonical_norm
            or e.alias_norm in entity.aliases
            or e.alias_norm in entity.negative_aliases
            or e.canonical_norm in entity.aliases
        ):
            continue
        held = by_alias.setdefault(
            e.alias_norm, {"alias": e.alias, "options": {}, "seen": dict[tuple, None]()}
        )
        option = held["options"].setdefault(e.canonical_norm, _Option(e.canonical))
        for name, value in e.signals:
            option.signals[name] = max(value, option.signals.get(name, value))
        held["seen"][(e.kind, e.domain_id, e.table_name, e.column_name)] = None
    out = []
    for held in by_alias.values():
        options = sorted(
            (
                {
                    "canonical": o.canonical,
                    "score": hybrid_score(o.signals.values()),
                    "signals": o.signals,
                }
                for o in held["options"].values()
            ),
            key=lambda o: (-o["score"], o["canonical"]),
        )
        out.append(
            {
                "entity": entity.name,
                "alias": held["alias"],
                "score": options[0]["score"],
                "options": options,
                "seen": [
                    {"kind": k, "domain_id": d, "table_name": t, "column_name": col}
                    for k, d, t, col in held["seen"]
                ],
            }
        )
    return sorted(out, key=lambda s: (-s["score"], s["alias"]))


def conflicting(rows: Iterable[Mapping]) -> list[Evidence]:
    """The evidence of an entity's column aliases that map to two names (``column_aliases``
    rows). Every one is listed, whatever it scores: it resolves to neither until a steward's
    alias decides it."""
    return agreed(
        [
            Evidence(
                COLUMN,
                r["raw_value"],
                r["alias"],
                r["canonical"],
                r["canonical"],
                (),
                r["domain_id"],
                r["table_name"],
                r["column_name"],
                r["stewards"],
            )
            for r in rows
            if r["conflict"]
        ]
    )


def agreed(evidence: Iterable[Evidence]) -> list[Evidence]:
    """``evidence`` with each conflicting column alias's ``agreement``: the share of the column
    aliases among ``evidence`` stating its alias that give its canonical name."""
    listed = list(evidence)
    stated: dict[str, int] = {}
    given: dict[tuple[str, str], int] = {}
    for e in listed:
        if e.kind == COLUMN:
            stated[e.alias_norm] = stated.get(e.alias_norm, 0) + 1
            pair = (e.alias_norm, e.canonical_norm)
            given[pair] = given.get(pair, 0) + 1
    return [
        replace(
            e,
            signals=(
                ("agreement", given[(e.alias_norm, e.canonical_norm)] / stated[e.alias_norm]),
            ),
        )
        if e.kind == COLUMN
        else e
        for e in listed
    ]


async def scored_links(
    store: EntityStore, entity: Entity, domains: Iterable[str]
) -> list[Evidence]:
    """The evidence of the build's scored candidates in the link tables of ``domains``: every
    fuzzy candidate (similar enough by the entity's own threshold), and an unmatched name whose
    best candidate is near it (``weights.NEAR_BANDS``)."""
    from provisa.entities.served import hub_table, link_table

    hub = hub_table(entity.name)
    if not await store.exists(hub):
        return []
    out: list[Evidence] = []
    for domain_id in domains:
        links = link_table(domain_id)
        if not await store.exists(links):
            continue
        read = select(
            [
                c("l.match"),
                c("l.source_table"),
                c("l.source_column"),
                c("l.raw_value"),
                c("l.norm_value"),
                c("h.display_name"),
                c("h.norm_name"),
                c("l.score"),
            ],
            table_as(store.node(links), "l"),
            joins=[(_in_service(store, hub), eq(c("h.hub_key"), c("l.hub_key")))],
            where=and_all(
                [
                    eq(c("l.entity"), lit(entity.name)),
                    eq(c("l.role"), lit("name")),
                    in_values(c("l.match"), [lit("fuzzy"), lit("unmatched")]),
                ]
            ),
            distinct=True,
        )
        best = read.order_by(desc(c("l.score")), copy=False).limit(READ_LIMIT, copy=False)
        for match, table, column, raw, norm, display, canonical, score in await store.read(best):
            if match == "unmatched" and similarity(str(norm), str(canonical)) < NEAR:
                continue
            out.append(
                Evidence(
                    FUZZY,
                    str(raw),
                    str(norm),
                    str(display),
                    str(canonical),
                    (("match", float(score)),),
                    domain_id,
                    str(table),
                    str(column),
                )
            )
    return out


def _in_service(store: EntityStore, hub: ServedTable) -> exp.Subquery:
    """The hub rows in service that have a name."""
    return derived(
        select(
            [c("hub_key"), c("display_name"), c("norm_name")],
            store.node(hub),
            where=and_all(
                [
                    eq(c("retired"), boolean(False)),
                    eq(c("excluded"), boolean(False)),
                    is_not_null(c("norm_name")),
                ]
            ),
        ),
        "h",
    )


async def near_mentions(
    store: EntityStore, entity: Entity, found: Iterable[Mapping]
) -> list[Evidence]:
    """The evidence of the approved names text scanning found for a type resolving against
    ``entity`` (``found``: ``text.found.found_values`` rows): each with the hub rows' names near
    it. One given to ``entity`` is a row of its own there and is compared with the others. A name is
    compared with the hub rows sharing a block with it (REQ-2374), never with every
    one."""
    from provisa.entities.served import hub_table

    found = list(found)
    names = [(str(f["display_value"]), float(f["confidence"])) for f in found]
    given = {
        str(f["display_value"])
        for f in found
        if any(t["entity"] == entity.name and "canonical" not in t for t in f["resolved_to"])
    }
    hub = hub_table(entity.name)
    if not names or not await store.exists(hub):
        return []
    confidence = dict(sorted(names, key=lambda n: n[1]))  # a name of two types: the surer
    out: list[Evidence] = []
    listed = sorted(confidence)
    for i in range(0, len(listed), _NAMES_PER_READ):
        batch = listed[i : i + _NAMES_PER_READ]
        written = union_all([exp.select(aliased(lit(n), "surface")) for n in batch])
        folded = select(
            [
                c("surface"),
                aliased(normalize_expr(cast(c("surface"), "TEXT"), entity.name_rules), "norm"),
            ],
            derived(written, "w"),
        )
        pairs = union(
            [
                select(
                    [c("n.surface"), c("n.norm"), c("h.display_name"), c("h.norm_name")],
                    derived(folded.copy(), "n"),
                    joins=[
                        (
                            _in_service(store, hub),
                            eq(key.expr(c("h.norm_name")), key.expr(c("n.norm"))),
                        )
                    ],
                )
                for key in effective_keys(entity.blocking_keys, {"name"})
                if key.role == "name"
            ]
        )
        read = await store.read(pairs)
        # A name that is a hub row's own already matches it, so it stands for no other one.
        held = {
            surface
            for surface, norm, _display, canonical in read
            if norm == canonical and surface not in given
        }
        for surface, norm, display, canonical in read:
            near = similarity(str(norm), str(canonical))
            if surface in held or norm == canonical or near < NEAR:
                continue
            out.append(
                Evidence(
                    MENTION,
                    str(surface),
                    str(norm),
                    str(display),
                    str(canonical),
                    (("similarity", near), ("confidence", confidence[str(surface)])),
                )
            )
    return out
