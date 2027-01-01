# Copyright (c) 2026 Kenneth Stott
# Canary: 8b2c4e61-3f7a-4d95-b0e8-71c6a9d4f205
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 GOVERNANCE: a domain's link table is governed by the inputs it draws on.

A reader sees a domain's links only by reading that domain's link table, and the masks, row rules
and column visibility of an input column apply to the links drawn from it. At schema build each
role's rules on the link table are derived from its inputs (the grounded columns of the domain):

* an input column (a grounded column) the role is not served removes the links with that
  ``source_ref``;
* a row rule on an input table admits a link of that ``source_ref`` only when its ``raw_value``
  is the column's value on a row the rule admits (a semi-join on the input);
* a mask on an input column masks ``raw_value`` and ``norm_value`` on the links with that
  ``source_ref`` (a ``by_source`` mask: one CASE branch per masked input);
* an input that is a view is read through the tables behind it: a row rule on one of them, or
  one of their columns the role is not served (by its grant or its domain's reach), withholds its
  links, and a mask on one masks them whole, as which of their columns a link's value came from is
  not known here. A view whose tables cannot be told, or that calls a command, withholds its
  links.

The derived rules replace any resolved for the link table itself: a domain rule names the
domain's tables' columns, which a link table does not carry. Every front door reads the link
table through the same governance, so the rules hold on each.

REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): a hub's and a values table's rows are
held to their sources the same way, more strictly: a row whose source column (``display_source``,
``source_ref``) the role does not read whole -- not served, its domain not reached, a row rule or a
mask on its table or column, or on a table behind a view -- is withheld, and so is a row of a
source no one can tell (:class:`HeldInput`, :func:`with_held_rules`). A row naming no source of its
own (a hub row with no name, a broader row) is shown only to a role reading at least one of the
entity's sources whole. Every role gets the rule, one reading every source whole too.

REQ-2281 (amended 2026-12-23, WHAT A READER WHO MAY NOT READ A SOURCE SEES OF A RECORD): a hub row
is not withheld. A role that does not read every source whole is served each of them, the name
fields of one whose name came from a source it does not read as NULL (:func:`with_held_masks`), so
joins and counts reach it. A stored view that folds hub or values rows together, or gives them to a
command, answers a role reading every source whole and is refused to any other
(:func:`read_whole_by`, ``mv.transform_view_rules.reader_rows``).

ONE DECISION. Whether a reader may see an entity value, name or found name is decided by
:func:`shown` alone, from the columns the value came from: every one of them read whole, and none
known is not shown. Where a value came from is told by :func:`entity_value_sources` for the rows
of hubs and values tables, and by ``api._entity_admission`` for what is kept beside them. Whether a
column is read whole is told by the role's grants, rules and masks at the schema build
(:class:`_BuildReader`) and by its governance at a read (:func:`reads_whole`).

The approval hook is asked for the tables an entity table's values came from, as for a view's
(:func:`tables_copied`, REQ-203), and so is a person shown what Provisa keeps of them in a table it
serves to nobody (``api._entity_admission``).
"""

# Requirements: REQ-203, REQ-2281

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from itertools import combinations
from typing import TYPE_CHECKING, Any

from sqlglot import exp

from provisa.compiler.computed_expand import expanded, inputs, projected
from provisa.compiler.rls import all_of, any_of
from provisa.entities.served import EDGES, HUB, LINKS, PAIRS, VALUES, pair_alias, served_ids
from provisa.security.inheritance import grant_parts
from provisa.security.masking import FULL_MASK_TEXT, MaskingRule, MaskType

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext

#: The link table's columns the derived rules read.
_SOURCE = "source_ref"
_RAW = "raw_value"
_NORM = "norm_value"

#: The tables behind an input that is a view (:func:`views_behind`): none for a table that is no
#: view, None for a view whose tables cannot be told.
Behind = frozenset[int] | None


@dataclass(frozen=True)
class LinkInput:
    """A grounded column a domain's link table draws on."""

    link_table_id: int
    table_id: int
    domain_id: str
    table_name: str
    column_name: str
    behind: Behind = frozenset()
    #: REQ-2378: a computed column's expression over its table's stored columns: its links are
    #: governed as the columns it reads are. None for a stored column.
    formula: exp.Expr | None = None

    @property
    def source_ref(self) -> str:
        """The link's ``source_ref`` for a value drawn from this column (``build`` writes it)."""
        return f"{self.table_name}.{self.column_name}"

    @property
    def columns(self) -> tuple[str, ...]:
        """The input columns its rows are drawn from."""
        return (self.column_name,) if self.formula is None else tuple(inputs(self.formula))

    @property
    def masked_by(self) -> frozenset[str]:
        """The columns a mask on which masks the input: those its rows are drawn from, and a
        computed column itself, which a rule may mask (REQ-2278)."""
        return frozenset({self.column_name, *self.columns})

    #: The link table's column that carries the input's value, masked as the input is.
    read_column = _RAW
    #: The columns a mask on the input masks: its value, and that value normalized.
    masked_columns = (_RAW, _NORM)

    def row_expr(self) -> exp.Expr:
        """The input row's value a link's :attr:`read_column` holds, as its table names it."""
        from provisa.compiler.naming import apply_sql_name

        def named(column: str) -> exp.Expr:
            return exp.column(apply_sql_name(column), quoted=True)

        if self.formula is None:
            return named(self.column_name)
        value = projected(self.formula, named)
        assert value is not None  # every column has a name
        return value

    def masked_read(self, rule: MaskingRule) -> MaskingRule:
        """How the input column's mask ``rule`` reads in its links. A computed column's value joins
        what it reads, so a mask on any of them hides it whole (REQ-2378)."""
        if self.formula is not None:
            return _FAKED_IN_LINKS
        return _FAKED_IN_LINKS if rule.mask_type == MaskType.fake else rule


@dataclass(frozen=True)
class EdgeInput:
    """REQ-2281 (amended 2026-11-30): a declaration a domain's edge table draws on. Its edges are
    governed as its table is: a role not served one of its columns reads none of them, a row rule
    on its table is a semi-join on the source row, and a mask on one of its columns masks the
    source row whole."""

    link_table_id: int
    table_id: int
    domain_id: str
    table_name: str
    source_ref: str
    columns: tuple[str, ...]
    behind: Behind = frozenset()

    @property
    def masked_by(self) -> frozenset[str]:
        return frozenset(self.columns)

    #: The edge table's column that carries the source row.
    read_column = "source_row"
    #: The columns a mask on the input masks: the source row, and the words of it a mention's
    #: spelling repeats (REQ-2281 rule 13; NULL on every other edge).
    masked_columns = ("source_row", "spelling")

    def row_expr(self) -> exp.Expr:
        from provisa.compiler.naming import apply_sql_name
        from provisa.entities.graph import row_expr

        return row_expr(self.columns, apply_sql_name)

    def masked_read(self, rule: MaskingRule) -> MaskingRule:
        del rule  # the source row joins several columns: any mask on one hides it whole
        return _FAKED_IN_LINKS


def edge_inputs(
    declarations: Iterable[dict], edge_ids: Mapping[str, int], behind: Mapping[int, Behind]
) -> list[EdgeInput]:
    """The inputs of each served edge table: every stating relationship and document text
    (``mention_edges.stating`` rows) of a domain whose edge view ``edge_ids`` names (its
    registered id, by domain), once each. ``behind``: the tables behind each view
    (:func:`views_behind`)."""
    out: dict[EdgeInput, None] = {}
    for d in declarations:
        if d["domain_id"] not in edge_ids:
            continue
        read = EdgeInput(
            edge_ids[d["domain_id"]],
            d["table_id"],
            d["domain_id"],
            d["table_name"],
            f"{d['table_name']}#{d['id']}",
            tuple(d["stated_columns"]),
            behind.get(d["table_id"], frozenset()),  # a table that is no view has none
        )
        out[read] = None  # a text mentioning several entities is one input
    return list(out)


def link_inputs(
    declared: Iterable[dict], link_ids: Mapping[str, int], behind: Mapping[int, Behind]
) -> list[LinkInput]:
    """The inputs of each served link table: every ``declared`` grounding
    (``groundings.entity_sources`` rows) of a domain whose link view ``link_ids`` names (its
    registered id, by domain), once, and each column a suggested identity relationship of its
    table joins by (``suggested``), whose scored candidates are links drawn from that column.
    ``behind``: the tables behind each view (:func:`views_behind`)."""
    declared = list(declared)
    # REQ-2378: by column, so a computed one is read by its expression whichever names it first.
    formulas = {
        (c["table_id"], c["column_name"]): c["formula"]
        for c in declared
        if c["formula"] is not None
    }
    seen: dict[tuple[int, str], LinkInput] = {}
    for c in declared:
        if c["domain_id"] not in link_ids:
            continue
        for column in (c["column_name"], *(s[0] for s in c["suggested"])):
            seen.setdefault(
                (c["table_id"], column),
                LinkInput(
                    link_ids[c["domain_id"]],
                    c["table_id"],
                    c["domain_id"],
                    c["table_name"],
                    column,
                    behind.get(c["table_id"], frozenset()),  # a table that is no view has none
                    formulas.get((c["table_id"], column)),  # a stored column has none
                ),
            )
    return list(seen.values())


def views_behind(tables: Iterable[dict], catalogs: Mapping[str, str]) -> dict[int, Behind]:
    """The registered tables behind each view among the build's ``tables`` (a row with
    ``view_sql``), at any depth: every registered table each of its references may name, by any
    spelling a statement may use (``catalogs``: each source's engine catalog,
    ``state.source_catalogs``). A reference several tables answer to is read as each of them, as
    the one a reader's statement resolves it to is among them. None for a view one of whose
    references names no registered table, or that calls a command (the tables a call is given are
    told by the commands, which this build has not loaded yet), which cannot be judged."""
    from provisa.mv.view_inputs import row_spellings, table_refs

    rows = {int(t["id"]): t for t in tables}
    named: dict[str, set[int]] = {}
    for table_id, row in rows.items():
        # A view's own source (``__derived__``) has no engine catalog, as in the model index
        # (``mv.view_inputs.ModelIndex``).
        for parts in row_spellings(row, catalogs.get(row["source_id"])):
            named.setdefault(".".join(p.lower() for p in parts), set()).add(table_id)

    def read(view_id: int, seen: frozenset[int]) -> Behind:
        sql = rows[view_id]["view_sql"]
        if _makes_a_call(sql):
            return None
        found: set[int] = set()
        for parts in table_refs(sql):
            ids = named.get(".".join(p.lower() for p in parts))
            if not ids:
                return None
            found |= ids
            for table_id in ids:
                if rows[table_id].get("view_sql") and table_id not in seen:
                    nested = read(table_id, seen | {table_id})
                    if nested is None:
                        return None
                    found |= nested
        return frozenset(found)

    return {
        table_id: read(table_id, frozenset({table_id}))
        for table_id, row in rows.items()
        if row.get("view_sql")
    }


def _makes_a_call(sql: str) -> bool:
    """Whether the view body ``sql`` reads a relation a function call returns (``FROM fn(...)``):
    a registered command reads the tables it is given (REQ-2249), which its arguments name."""
    from provisa.compiler.view_expand import parsed_view

    return any(not isinstance(t.this, exp.Identifier) for t in parsed_view(sql).find_all(exp.Table))


def shown(
    columns: Collection[tuple[int, str]], whole: Callable[[int, Collection[str]], bool]
) -> bool:
    """REQ-2281 (amended 2026-12-14, WHO SEES AN ENTITY'S VALUES): whether a reader may see a value
    that came from ``columns`` (table id, column): it reads every one of them ``whole`` (a table's
    id and the columns of it). A value no column is known for is shown to nobody."""
    by_table: dict[int, set[str]] = {}
    for table_id, column in columns:
        by_table.setdefault(table_id, set()).add(column)
    return bool(by_table) and all(whole(t, named) for t, named in by_table.items())


def value_inputs(
    entities: Iterable[dict],
    declared: Iterable[dict],
    ids: Mapping[tuple[str, str], int],
) -> dict[int, frozenset[int]]:  # REQ-203
    """The registered tables each entity table's values come from, by its id, beyond those its
    derived rules are read from (:func:`link_inputs`, :func:`edge_inputs`): a hub's and its values
    table's, which are every table feeding the entity (its sources, the tables its attributes are
    looked up in, its alias lists and the texts recorded as its found names' source); and a link
    table's, which are the tables whose aliases its entities' names are matched as. ``entities`` are
    the ``store.list_entities`` rows, ``declared`` the ``groundings.entity_sources`` rows; ``ids``
    the registered entity views' ids (``served.served_ids``): a view not registered has none."""

    def registered(*keys: tuple[str, str]) -> list[int]:
        return [ids[k] for k in keys if k in ids]

    by_entity: dict[str, list[dict]] = {}
    for c in declared:
        by_entity.setdefault(c["entity"], []).append(c)
    out: dict[int, set[int]] = {}
    for e in entities:
        sources = by_entity.get(e["name"], [])
        aliases = {int(a["table_id"]) for a in e["alias_lists"]}
        feeding = {c["table_id"] for c in sources} | aliases
        feeding |= {c["lookup"]["table_id"] for c in sources if c["lookup"] is not None}
        # REQ-2281 (amended 2026-12-14): and every table its builds read values from, a retired
        # hub row's after its table stops feeding it.
        feeding |= {int(r["table_id"]) for r in e["value_sources"] if r["table_id"] is not None}
        for table_id in registered((HUB, e["name"]), (VALUES, e["name"])):
            out.setdefault(table_id, set()).update(feeding)
        aliases |= {c["table_id"] for c in sources if c["role"] == "alias"}
        for table_id in registered(*{(LINKS, c["domain_id"]) for c in sources}):
            out.setdefault(table_id, set()).update(aliases)
    return {table_id: frozenset(tables) for table_id, tables in out.items()}


def entity_value_sources(
    entity: Mapping[str, Any],
    declared: Iterable[dict],
    tables: Mapping[int, dict],
) -> dict[str, frozenset[tuple[int, str]]]:
    """REQ-2281 (amended 2026-12-14): the columns each ``source_ref`` a row of ``entity``'s hub or
    values table may name was read from, as (table id, column): its groundings (an attribute read
    through a lookup, the lookup's column and the column referencing it; and that column alone,
    under a reference of its own, ``build.referring_ref``, for its table's source row), its alias
    lists (the alias column and its canonical column), a name one of its name columns matched through an alias
    of another (``build.matched_ref``: the name column, and the alias's columns) or of a steward (every
    column of the entity, as ``KeptReads.aliases``), and every column its builds recorded
    (``value_sources``), current or since ungrounded. A reference names no domain, so two tables of
    one name are each a column it may be; one that also names a value of a source not known (a
    record with no table) has no column, as which of its rows that is can not be told. Its names found
    in text are read from every text recorded as their source (``value_sources``), as which one is
    not told. ``entity`` is a ``store.list_entities`` row, ``declared`` the
    ``groundings.entity_sources`` rows, ``tables`` the build's tables by id."""
    from provisa.entities.build import STEWARDS_ALIAS, matched_ref, referring_ref

    out: dict[str, set[tuple[int, str]]] = {}

    def add(ref: str, *columns: tuple[int, str]) -> None:
        out.setdefault(ref, set()).update(columns)

    mine = [c for c in declared if c["entity"] == entity["name"]]
    named = [c for c in mine if c["role"] == "name"]
    #: The columns a name matched through each alias column is told by.
    aliases: dict[str, set[tuple[int, str]]] = {}
    for c in mine:
        if c["role"] == "alias":
            # The alias, and the names of the rows holding it, one of which it stands for.
            of_table = [n for n in named if n["table_id"] == c["table_id"]]
            aliases.setdefault(f"{c['table_name']}.{c['column_name']}", set()).update(
                (n["table_id"], n["column_name"]) for n in (c, *of_table)
            )
        lookup, own = c["lookup"], f"{c['table_name']}.{c['column_name']}"
        if lookup is None:
            add(own, (c["table_id"], c["column_name"]))
        else:
            add(referring_ref(own), (c["table_id"], c["column_name"]))
            add(
                f"{lookup['table_name']}.{lookup['column_name']}",
                (lookup["table_id"], lookup["column_name"]),
                (c["table_id"], c["column_name"]),
            )
    for a in entity["alias_lists"]:
        table = tables.get(int(a["table_id"]))
        if table is not None:  # a list whose table is out of service names no column here
            ref = f"{table['table_name']}.{a['alias_column']}"
            pair = {(table["id"], a["alias_column"]), (table["id"], a["canonical_column"])}
            add(ref, *pair)
            aliases.setdefault(ref, set()).update(pair)
    recorded = entity["value_sources"]

    for n in named:
        own = f"{n['table_name']}.{n['column_name']}"
        for ref, columns in aliases.items():
            add(matched_ref(own, ref), (n["table_id"], n["column_name"]), *columns)
    unknown: set[str] = set()
    for r in recorded:
        if r["table_id"] is None:  # a source its rows name that no column is known for
            unknown.add(r["ref"])
        else:
            add(r["ref"], (int(r["table_id"]), r["column_name"]))
    # A steward writes an alias from a value of any of them, with no record of which.
    every = set().union(*out.values())
    for n in named:
        by_steward = matched_ref(f"{n['table_name']}.{n['column_name']}", STEWARDS_ALIAS)
        add(by_steward, *every)
        if unknown:
            unknown.add(by_steward)
    return {
        ref: frozenset() if ref in unknown else frozenset(out.get(ref, ()))
        for ref in out.keys() | unknown
    }


@dataclass(frozen=True)
class HeldInput:
    """REQ-2281 (amended 2026-12-14): a hub or values table, the column naming each of its rows'
    source, the rows that name no source of their own (a values table's broader entities' hub rows,
    a hub row with no name: shown to a role reading at least one of the entity's sources whole),
    the columns each source may be (:func:`entity_value_sources`), and those of them that are a
    lookup's referencing column (``build.referring_ref``), none of which is a source read for those
    rows."""

    table_id: int
    source_column: str
    held: str
    sources: tuple[tuple[str, frozenset[tuple[int, str]]], ...]
    behind: tuple[tuple[int, Behind], ...] = ()
    referring: frozenset[str] = frozenset()

    def keeps(self) -> exp.Expr:
        """The rows that name no source of their own."""
        return exp.condition(self.held)

    @property
    def names(self) -> tuple[str, ...]:
        """The columns a row of a source the role does not read is served without
        (:data:`NAME_FIELDS`, a hub's); none of a values table, whose row is its value: it is
        withheld."""
        return NAME_FIELDS if self.source_column == NAMED_BY else ()


#: REQ-2281 (amended 2026-12-23): a hub row's name fields, and the one naming their source. A hub
#: row whose name came from a source the reader does not read is served without them.
NAMED_BY = "display_source"
NAME_FIELDS = ("display_name", NAMED_BY, "display_reason", "norm_name")


def held_inputs(
    entities: Iterable[dict],
    declared: Iterable[dict],
    ids: Mapping[tuple[str, str], int],
    tables: Iterable[dict],
    behind: Mapping[int, Behind],
) -> list[HeldInput]:
    """Each registered hub and values table of ``entities`` with the columns its rows' sources may
    be. ``ids``: the registered entity views' ids (``served.served_ids``); ``behind``: the tables
    behind each view (:func:`views_behind`)."""
    from provisa.entities.build import is_referring

    by_id = {int(t["id"]): t for t in tables}
    listed = list(declared)
    out: list[HeldInput] = []
    for e in entities:
        sources = entity_value_sources(e, listed, by_id)
        under = tuple(
            sorted(
                {
                    (table_id, behind[table_id])
                    for columns in sources.values()
                    for table_id, _ in columns
                    if table_id in behind
                },
                key=lambda b: b[0],
            )
        )
        ordered = tuple(sorted(sources.items()))
        referring = frozenset(ref for ref in sources if is_referring(ref))
        for kind, source_column, held in (
            (HUB, NAMED_BY, "display_source IS NULL"),
            (VALUES, "source_ref", "role = 'broader'"),
        ):
            table_id = ids.get((kind, e["name"]))
            if table_id is not None:
                out.append(HeldInput(table_id, source_column, held, ordered, under, referring))
    return out


@dataclass(frozen=True)
class _BuildReader:
    """A role as the schema build knows it, before its governance is made."""

    role: dict
    tables: Mapping[int, dict]
    rules: Mapping[Any, Any]
    masks: Mapping[Any, Any]
    behind: Mapping[int, Behind]

    def whole(self, table_id: int, named: Collection[str]) -> bool:
        """Whether the role reads the columns ``named`` of table ``table_id`` whole: the table
        served in a domain it reaches, each column served and unmasked, no row rule on the table,
        and of a view, nothing of any table behind it narrowed (``_served_whole``)."""
        from provisa.security.rights import column_served, reaches_domain

        role, role_id = self.role, self.role["id"]
        table = self.tables.get(table_id)
        if table is None or (role_id, table_id) in self.rules:
            return False
        domain = table["domain_id"]
        reaches = not domain or reaches_domain(role["domain_access"], domain)
        held = {c["column_name"]: c for c in table.get("columns") or []}
        masked = self.masks.get((table_id, role_id), {})
        apart = set(named) - held.keys()  # REQ-2378: read, and not stored: computed
        if not _computed_shown(apart, table, role_id):
            return False
        computed = (
            expanded(table["table_name"], table["computed_columns"], list(held)) if apart else []
        )
        if any(column in masked for column in named):
            return False
        for column in _stored(named, computed):
            if column not in held or column in masked:
                return False
            if not column_served(role, domain, held[column], reaches=reaches):
                return False
        under = self.behind.get(table_id, frozenset())  # a table that is no view has none
        if under is None or any(
            (role_id, t) in self.rules or self.masks.get((t, role_id)) for t in under
        ):
            return False
        return _served_whole(self.tables, under, role)


def _computed_shown(named: Collection[str], table: dict, role_id: str) -> bool:  # REQ-2278
    """Whether no computed column of ``table`` among ``named`` (columns read that the table does
    not store) is hidden from the role by a rule."""
    from provisa.security.column_rules import computed_served

    return not named or all(
        computed_served(c, role_id) for c in table["computed_columns"] if c["name"] in named
    )


def _stored(
    named: Collection[str], computed: Iterable[tuple[str, exp.Expr]]
) -> set[str]:  # REQ-2378
    """The stored columns ``named`` hold the values of: each itself, or what a computed one (of
    ``computed``, each with its expression over the stored columns) reads."""
    reads = {name: inputs(expression) for name, expression in computed}
    return {stored for column in named for stored in reads.get(column, [column])}


def _read_rules(resolved: list[dict]) -> dict[tuple[str, int], Any]:
    """Each read rule of ``resolved`` by (role id, table id)."""
    return {
        (r["role_id"], r["table_id"]): r["filter_expr"]
        for r in resolved
        if r.get("right", "R") == "R" and r.get("table_id") is not None
    }


def _whole_refs(
    inp: HeldInput,
    role: dict,
    served: Mapping[int, dict],
    reads: Mapping[Any, Any],
    masks: Mapping[Any, Any],
) -> list[str]:
    """The sources of ``inp``'s rows whose values ``role`` may see (:func:`shown`)."""
    reader = _BuildReader(role, served, reads, masks, dict(inp.behind))
    return [ref for ref, columns in inp.sources if shown(columns, reader.whole)]


def held_whole(
    resolved: list[dict],
    tables: Iterable[dict],
    inputs: Iterable[HeldInput],
    roles: list[dict],
    masks: Mapping[Any, Any],
) -> frozenset[tuple[str, int]]:
    """REQ-2281 (amended 2026-12-14): (role id, table id) of each hub and values table of
    ``inputs`` whose rule :func:`with_held_rules` gives a role of ``roles`` withholds only a row of
    a source no build had recorded at this schema build: the role reads every source whole and no
    rule was resolved for the table before (``resolved``, as :func:`with_held_rules` is given it).
    What a read of the table's values judges it by in place of its row rule (:func:`reads_whole`)."""
    served = {t["id"]: t for t in tables}
    reads = _read_rules(resolved)
    return frozenset(
        (role["id"], inp.table_id)
        for inp in inputs
        for role in roles
        if inp.sources
        and (role["id"], inp.table_id) not in reads
        and len(_whole_refs(inp, role, served, reads, masks)) == len(inp.sources)
    )


def with_held_rules(
    resolved: list[dict],
    tables: Iterable[dict],
    inputs: Iterable[HeldInput],
    roles: list[dict],
    masks: Mapping[Any, Any],
) -> list[dict]:
    """``resolved`` with each values table of ``inputs`` showing, for each role of
    ``roles``, only its rows of a source the role reads whole (:func:`shown`) -- never one
    of a source that cannot be told, nor one naming none (a NULL ``source_ref``) -- and, where it
    reads at least one source whole (a lookup's referencing column is not one), the rows naming no
    source of their own (``keeps``), beside
    any rule already resolved for it. Every role gets the rule, one reading every known source
    whole too: a row may name a source recorded after this schema build (its next build reads it),
    which no role reads whole until then. A hub is given it for a role reading every known source
    whole alone; any other is served each of its rows, without the name fields of one whose name
    it may not read (:func:`with_held_masks`). ``masks``: ``state.masking_rules``, link masks
    included."""
    served = {t["id"]: t for t in tables}
    reads = _read_rules(resolved)
    out = list(resolved)
    for inp in inputs:
        for role in roles:
            whole = _whole_refs(inp, role, served, reads, masks)
            if inp.names and not _every_source(inp, whole):
                continue
            # The rows of a source the role reads whole, and those naming no source of their own
            # where it reads one: a row of a source no one can tell is never among them.
            admitted = exp.In(
                this=exp.column(inp.source_column),
                expressions=[exp.Literal.string(ref) for ref in whole],
            )
            if not whole:
                rule = exp.false()
            elif inp.referring.issuperset(whole):
                rule = admitted
            else:
                rule = any_of([inp.keeps(), admitted])
            key = (role["id"], inp.table_id)
            if key in reads:
                index = next(
                    i
                    for i, r in enumerate(out)
                    if r.get("right", "R") == "R"
                    and r.get("table_id") == inp.table_id
                    and r["role_id"] == role["id"]
                )
                from provisa.compiler.rls import as_rule

                out[index] = {**out[index], "filter_expr": all_of([as_rule(reads[key]), rule])}
                continue
            out.append(
                {
                    "id": None,
                    "role_id": role["id"],
                    "table_id": inp.table_id,
                    "domain_id": None,
                    "action_name": None,
                    "tag_id": None,
                    "filter_expr": rule,
                    "right": "R",
                }
            )
    return out


def _every_source(inp: HeldInput, whole: Collection[str]) -> bool:
    return bool(inp.sources) and len(whole) == len(inp.sources)


def with_held_masks(
    resolved: list[dict],
    tables: Iterable[dict],
    inputs: Iterable[HeldInput],
    roles: list[dict],
    masks: dict,
) -> dict:
    """REQ-2281 (amended 2026-12-23): ``masks`` (``state.masking_rules``) with, for each role of
    ``roles`` that does not read every source of a hub of ``inputs`` whole, the name fields of each
    row whose name came from another read as NULL. ``resolved`` and ``masks`` as
    :func:`with_held_rules` is given them. A mask the role already reads one of them through still
    applies to the names it is shown, and a fake is read in place of the name, as everywhere."""
    served = {t["id"]: t for t in tables}
    reads = _read_rules(resolved)
    out = dict(masks)
    for inp in inputs:
        for role in roles if inp.names else ():
            whole = _whole_refs(inp, role, served, reads, masks)
            if _every_source(inp, whole):
                continue
            key = (inp.table_id, role["id"])
            own = masks.get(key, {})
            held = {
                column: _names_from(whole, own.get(column))
                for column in inp.names
                if column not in own or own[column][0].mask_type != MaskType.fake
            }
            out[key] = {**own, **held}
    return out


def _names_from(refs: Iterable[str], own: tuple[MaskingRule, str] | None) -> tuple:
    """(rule, data type) of a hub's name field read where its row's name came from ``refs`` alone,
    through the reader's ``own`` mask of it, if any."""
    rule = MaskingRule(
        mask_type=MaskType.by_source,
        source_column=NAMED_BY,
        only_from=tuple(sorted(refs)),
        within=None if own is None else own[0],
    )
    return rule, "varchar" if own is None else own[1]


def carrying_held_masks(rules: dict, model: Mapping[Any, Any]) -> dict:
    """``rules``, masks loaded again for a copy of ``model``'s roles and tables, with the hub names
    ``model``'s masks withhold withheld as they are there; a faked one reads its fake."""
    out = dict(rules)
    for key, columns in model.items():
        held = {
            c: entry
            for c, entry in columns.items()
            if entry[0].only_from is not None
            and (c not in rules.get(key, {}) or rules[key][c][0].mask_type != MaskType.fake)
        }
        if held:
            out[key] = {**out.get(key, {}), **held}
    return out


#: The rank of a hub name read by its source in a meta-role's column (``compiler.rls.MemberReads``):
#: after every entry of a mask list, before a column not served.
_HELD_RANK = 1 << 20


def member_names(
    table_id: int,
    members: list[str],
    flags: list[Any],
    treatments: dict[str, list[tuple[int, Any, str]]],
    masks: Mapping[Any, Any],
    held: Collection[tuple[str, int]],
    inputs: Iterable[HeldInput],
) -> dict[str, list[tuple[int, Any, str]]]:
    """REQ-2281 (amended 2026-12-23), REQ-1620: how the ``members`` of a meta-role read the name
    fields of hub ``table_id``, given their ``treatments`` of its columns otherwise and each one's
    row ``flags``. A name is shown where a member that admits its row may read its source: the
    members admitting every row -- one given no rule of its own, and one reading every source whole
    (``held``, :func:`held_whole`), whose rule is the sources' -- read the names of every source
    any of them reads; a member with a row rule of its own reads those of its own sources, on the
    rows it admits. ``masks``: ``state.masking_rules``."""
    from provisa.compiler.rls import HIDDEN, PLAIN, every_row

    [inp] = [i for i in inputs if i.table_id == table_id]
    out = dict(treatments)
    for column in inp.names:
        if column not in treatments:
            continue
        given = list(treatments[column])
        named: dict[int, tuple[MaskingRule, str]] = {}
        for i, member in enumerate(members):
            entry = masks.get((table_id, member), {}).get(column)
            if entry is not None and entry[0].only_from is not None and given[i][0] != HIDDEN:
                named[i] = entry
        if not named:
            continue
        # What the members admitting every row read together, with no mask of their own on it.
        together = {i for i, (r, _) in named.items() if r.within is None and every_row(flags[i])}
        read = {ref for i in together for ref in named[i][0].only_from or ()}
        if together:
            for i, member in enumerate(members):
                if (member, table_id) in held and given[i][0] == PLAIN:
                    together.add(i)
                    read |= {ref for ref, _ in inp.sources}
        ordered: list[tuple[int, MaskingRule]] = []  # by order, least restrictive first
        for i, (rule, _) in named.items():
            if i in together:
                continue
            if rule.within is None:  # on the rows it admits, its names and those read together
                rule = _names_from({*(rule.only_from or ()), *read}, None)[0]
                ordered.append((0, rule))
            else:
                ordered.append((2, rule))
            named[i] = (rule, named[i][1])
        if together:
            ordered.append((1, _names_from(read, None)[0]))
        ordered.sort(key=lambda o: (o[0], -len(o[1].only_from or ()), repr(o[1])))
        ranks = [rule for _, rule in ordered]
        for i in together | set(named):
            rule = _names_from(read, None)[0] if i in together else named[i][0]
            given[i] = (_HELD_RANK + ranks.index(rule), rule, given[i][2])
        out[column] = given
    return out


def held_names(gov: "GovernanceContext", table_id: int) -> bool:
    """Whether the role is served rows of hub ``table_id`` without their name fields."""
    if any(
        table == table_id and rule.only_from is not None
        for (table, _), (rule, _) in gov.masking_rules.items()
    ):
        return True
    reads = gov.member_reads.get(table_id)
    return reads is not None and any(
        rule is not None and rule.only_from is not None
        for column in reads.columns
        if reads.resolved(column) is None
        for _, rule, _ in reads.columns[column]
    )


def read_whole_by(state: Any, role_id: str) -> frozenset[int]:
    """REQ-2281 (amended 2026-12-23): the hubs and values tables ``role_id`` reads every source of
    whole (:func:`held_whole`), itself or as a member of a meta-role: a member admits each of its
    rows of a known source (REQ-1620). What a stored view folds of one is answered whole."""
    from provisa.security.meta_role import acting_roles

    acting = acting_roles(state, role_id)
    return frozenset(table_id for role, table_id in state.entity_held_whole if role in acting)


def tables_copied(table_ids: Collection[int], state: Any) -> set[int]:  # REQ-203
    """The registered tables the values of the entity tables among ``table_ids`` came from: what a
    policy that covers a table covers through its entities' hub, values, link and edge tables."""
    read = set(table_ids)
    copied = {i.table_id for i in state.entity_link_inputs if i.link_table_id in read}
    for table_id in read & state.entity_value_inputs.keys():
        copied |= state.entity_value_inputs[table_id]
    return copied


def names_shown(
    state: Any,
    role_id: str,
    gov: "GovernanceContext | None",
    table_id: int,
    columns: Collection[str],
) -> bool:
    """REQ-2281 (amended 2026-12-14): whether ``role_id`` may see every name a hub or values table
    ``table_id`` holds in ``columns``, whichever row each is of: a keyword search's correction, an
    alias suggestion. Its rule on the table withholds no row of a known source
    (:func:`held_whole`), and it reads the columns as they are. A meta-role reads each row as the
    members that admit it (REQ-1620), so each of them reads every source whole."""
    from provisa.security.meta_role import acting_roles

    if gov is None:
        return False
    if any((r, table_id) not in state.entity_held_whole for r in acting_roles(state, role_id)):
        return False
    return shown(
        [(table_id, c) for c in columns], lambda t, named: reads_whole(t, named, gov, held=True)
    )


def reads_whole(
    table_id: int, columns: Collection[str], gov: "GovernanceContext", *, held: bool = False
) -> bool:
    """Whether the role reads every value ``columns`` of ``table_id`` hold, each as it is: the
    table is served to it, none of its rows is withheld, and each column is served and unmasked.
    ``held``: the table's row rule is the one a hub or values table is given a role reading every
    source of its rows whole (:func:`held_whole`), which withholds no row of a known source."""
    if table_id not in gov.all_columns or (table_id in gov.rls_rules and not held):
        return False
    if any(
        (table_id, column) in gov.computed_withheld or (table_id, column) in gov.masking_rules
        for column in columns
    ):
        return False
    columns = _stored(columns, gov.computed_columns.get(table_id, []))
    if any((table_id, column) in gov.masking_rules for column in columns):
        return False
    # REQ-1620: a column a meta-role's members read differently is masked row by row.
    reads = gov.member_reads.get(table_id)
    if reads is not None and any(
        column in reads.columns and reads.resolved(column) is None for column in columns
    ):
        return False
    visible = gov.visible_columns.get(table_id, frozenset())
    return visible is None or set(columns) <= visible


def _served(tables: Mapping[int, dict], inp: Any, role: dict) -> bool:
    table = tables.get(inp.table_id)
    if table is None:
        return False  # not served by this build: its links are no role's
    from provisa.security.rights import column_served

    # The link table's own domain is reached where the link table is served; here the input's
    # columns are judged by their grants alone, by the one column rule (REQ-2152).
    visible = {
        c["column_name"]
        for c in table.get("columns") or []
        if column_served(role, table["domain_id"], c, reaches=True)
    }
    stored = {c["column_name"] for c in table["columns"]}
    return set(inp.columns) <= visible and _computed_shown(
        inp.masked_by - stored, table, role["id"]
    )


def _served_whole(tables: Mapping[int, dict], table_ids: Iterable[int], role: dict) -> bool:
    """Whether ``role`` is served every column of each of ``table_ids``, the tables behind a view
    input: which of their columns a view's value came from is not known here, so one the role is
    not served, by its grant or its domain's reach, narrows every value of the view, as
    ``mv.view_read.narrowed`` judges a view's inputs. A table this build does not serve is no
    role's."""
    from provisa.security.rights import column_served, reaches_domain

    for table_id in table_ids:
        table = tables.get(table_id)
        if table is None:
            return False
        domain = table["domain_id"]
        # A table registered with no domain is gated by none, as SQL governance reads it (stage2).
        reaches = not domain or reaches_domain(role["domain_access"], domain)
        # A parameter column is an argument, not data (REQ-1614): it publishes nothing.
        data = [c for c in table["columns"] if not c.get("native_filter_type")]
        if not all(column_served(role, domain, c, reaches=reaches) for c in data):
            return False
    return True


def _not_from(inp: Any) -> exp.Expr:
    return exp.NEQ(this=exp.column(_SOURCE), expression=exp.Literal.string(inp.source_ref))


def _semi_join(inp: Any, rule: exp.Expr) -> exp.Expr:
    """The link's read column is the input's value on a row ``rule`` admits. Governance puts no
    relation of its own round a table inside a rule (stage2), so the rule is applied here."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name

    rows = (
        exp.select(inp.row_expr())
        .from_(
            exp.table_(
                apply_sql_name(inp.table_name), db=domain_to_sql_name(inp.domain_id), quoted=True
            )
        )
        .where(rule.copy())
    )
    return exp.In(this=exp.column(inp.read_column), query=exp.Subquery(this=rows))


def _from_an_input(inputs: list[Any]) -> exp.Expr:
    """A row drawn from one of ``inputs``: a row whose source no longer feeds the table (a retired
    entity's, a column no longer grounded) is no input's, and is served to nobody."""
    refs = sorted({inp.source_ref for inp in inputs})
    return exp.In(this=exp.column(_SOURCE), expressions=[exp.Literal.string(r) for r in refs])


def _role_rule(
    inputs: list[Any], tables: Mapping[int, dict], rules: Mapping[Any, exp.Expr], role: dict
) -> exp.Expr:
    role_id = role["id"]
    terms: list[exp.Expr | None] = [_from_an_input(inputs)]
    for inp in inputs:
        # A row rule on a table behind a view input cannot be applied to the view's values, nor
        # can a column of one the role is not served be told from the rest.
        if (
            not _served(tables, inp, role)
            or inp.behind is None
            or any((role_id, table_id) in rules for table_id in inp.behind)
            or not _served_whole(tables, inp.behind, role)
        ):
            terms.append(_not_from(inp))
            continue
        rule = rules.get((role_id, inp.table_id))
        if rule is not None:
            terms.append(any_of([_not_from(inp), _semi_join(inp, rule)]))
    rule = all_of(terms)
    assert rule is not None  # the first term is always there
    return rule


def with_link_rules(
    resolved: list[dict], tables: Iterable[dict], inputs: Iterable[Any], roles: list[dict]
) -> list[dict]:
    """``resolved`` (``row_filters.resolve_rules_by_right``'s rows) with each link and edge
    table's rules derived from its ``inputs`` for every role of ``roles`` (each with its ``id`` and
    flattened ``domain_access``), in place of any resolved for it. ``tables`` are the build's
    tables, their column grants folded. A row is served only as far as the role reads the input
    it was drawn from: a row no input is the source of, and every row of a link or edge table with
    no input left, is served to nobody."""
    tables = list(tables)
    by_link: dict[int, list[Any]] = {
        i: [] for (kind, _), i in served_ids(tables).items() if kind in (LINKS, EDGES)
    }
    for inp in inputs:
        by_link.setdefault(inp.link_table_id, []).append(inp)
    out = [r for r in resolved if r.get("table_id") not in by_link]
    reads = {
        (r["role_id"], r["table_id"]): r["filter_expr"]
        for r in resolved
        if r.get("right", "R") == "R" and r.get("table_id") is not None
    }
    served = {t["id"]: t for t in tables}
    for link_id, link_inputs_ in by_link.items():
        for role in roles:
            rule = _role_rule(link_inputs_, served, reads, role) if link_inputs_ else exp.false()
            out.append(
                {
                    "id": None,
                    "role_id": role["id"],
                    "table_id": link_id,
                    "domain_id": None,
                    "action_name": None,
                    "tag_id": None,
                    "filter_expr": rule,
                    "right": "R",
                }
            )
    return out


def without_masked_pairs(
    tables: Iterable[dict], rules: Mapping[Any, Any], members: Mapping[str, Iterable[str]]
) -> None:
    """Take out of each key map's grants (``served.pair_table``), on ``tables`` in place, every
    reader ``rules`` (``state.masking_rules``) masks the values of either link table for: two
    masked values read alike, so the map would relate records that are not one. The relationships
    through it are then left out for that reader (REQ-2426). ``members``: the roles a meta-role
    acts as; one that is masked masks the rows it alone admits. A composite entry is its roles. A
    key map with a link table out of service (withdrawn: not among ``tables``) has no reader."""
    held = list(tables)
    ids = served_ids(held)
    links = sorted((key, table_id) for (kind, key), table_id in ids.items() if kind == LINKS)
    of_pair = {pair_alias(a, b): {i, j} for (a, i), (b, j) in combinations(links, 2)}
    of_table = {i: of_pair.get(key) for (kind, key), i in ids.items() if kind == PAIRS}
    masked = {key for key, columns in rules.items() if _RAW in columns}
    for table in held:
        if table["id"] not in of_table:
            continue
        read = of_table[table["id"]]
        for column in table["columns"]:
            column["visible_to"] = [
                reader
                for reader in column["visible_to"]
                if read is not None
                and not any(
                    (link, role) in masked
                    for link in read
                    for role in (reader, *members.get(reader, grant_parts(reader)))
                )
            ]


#: A faked input column's values in its links: complete, as no reader reads its real value.
_FAKED_IN_LINKS = MaskingRule(mask_type=MaskType.constant, value=FULL_MASK_TEXT)


def with_link_masks(rules: dict, inputs: Iterable[Any]) -> dict:
    """``rules`` (``state.masking_rules``: {(table id, reader): {column: (rule, data type)}}) with
    each reader's mask of the columns holding the input's value (``raw_value`` and ``norm_value``
    of a link table, ``source_row`` and ``spelling`` of an edge table) on every table one of its
    masked inputs feeds; and, whole, of every input that is a view with a masked table behind it."""
    by_column: dict[tuple[int, str], list[Any]] = {}
    by_behind: dict[int, list[Any]] = {}
    for inp in inputs:
        for column in inp.masked_by:
            by_column.setdefault((inp.table_id, column), []).append(inp)
        for table_id in inp.behind or ():
            by_behind.setdefault(table_id, []).append(inp)
    branches: dict[tuple[int, str, str], dict[str, MaskingRule]] = {}

    for (table_id, reader), columns in rules.items():
        for column, (rule, _dtype) in columns.items():
            for inp in by_column.get((table_id, column), ()):
                for read in inp.masked_columns:
                    cases = branches.setdefault((inp.link_table_id, reader, read), {})
                    cases.setdefault(inp.source_ref, inp.masked_read(rule))
    # A view input's value may be any masked column of a table behind it: it is masked whole,
    # whatever mask of the view's own it also has.
    for (table_id, reader), columns in rules.items():
        for inp in by_behind.get(table_id, ()) if columns else ():
            for read in inp.masked_columns:
                branches.setdefault((inp.link_table_id, reader, read), {})[inp.source_ref] = (
                    _FAKED_IN_LINKS
                )
    out = dict(rules)
    for (table_id, reader, read_column), cases in branches.items():
        masked = MaskingRule(
            mask_type=MaskType.by_source,
            source_column=_SOURCE,
            by_source=tuple(sorted(cases.items(), key=lambda c: c[0])),
        )
        key = (table_id, reader)
        out[key] = {**out.get(key, {}), read_column: (masked, "varchar")}
    return out
