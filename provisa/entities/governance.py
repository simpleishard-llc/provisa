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
* a mask on an input column masks ``raw_value`` on the links with that ``source_ref``
  (a ``by_source`` mask: one CASE branch per masked input).

The derived rules replace any resolved for the link table itself: a domain rule names the
domain's tables' columns, which a link table does not carry. Every front door reads the link
table through the same governance, so the rules hold on each.
"""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from provisa.compiler.rls import all_of, any_of
from provisa.entities.served import link_table_id
from provisa.security.masking import FULL_MASK_TEXT, MaskingRule, MaskType

#: The link table's columns the derived rules read.
_SOURCE = "source_ref"
_RAW = "raw_value"


@dataclass(frozen=True)
class LinkInput:
    """A grounded column a domain's link table draws on."""

    link_table_id: int
    table_id: int
    domain_id: str
    table_name: str
    column_name: str

    @property
    def source_ref(self) -> str:
        """The link's ``source_ref`` for a value drawn from this column (``build`` writes it)."""
        return f"{self.table_name}.{self.column_name}"

    @property
    def columns(self) -> tuple[str, ...]:
        """The input columns its rows are drawn from."""
        return (self.column_name,)

    #: The link table's column that carries the input's value, masked as the input is.
    read_column = _RAW
    #: The columns a mask on the input masks.
    masked_columns = (_RAW,)

    def row_expr(self) -> exp.Expr:
        """The input row's value a link's :attr:`read_column` holds, as its table names it."""
        from provisa.compiler.naming import apply_sql_name

        return exp.column(apply_sql_name(self.column_name), quoted=True)

    def masked_read(self, rule: MaskingRule) -> MaskingRule:
        """How the input column's mask ``rule`` reads in its links."""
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


def edge_inputs(declarations: Iterable[dict], served_domains: Iterable[str]) -> list[EdgeInput]:
    """The inputs of each served edge table: every stating relationship and document text
    (``mention_edges.stating`` rows) of a domain in ``served_domains``, once each."""
    from provisa.entities.served import edge_table_id

    domains = set(served_domains)
    out: dict[EdgeInput, None] = {}
    for d in declarations:
        if d["domain_id"] not in domains:
            continue
        columns = (d["source_column"],)
        if d["kind_column"] is not None:
            columns = (*columns, d["kind_column"])
        read = EdgeInput(
            edge_table_id(d["domain_id"]),
            d["table_id"],
            d["domain_id"],
            d["table_name"],
            f"{d['table_name']}#{d['id']}",
            columns,
        )
        out[read] = None  # a text mentioning several entities is one input
    return list(out)


def link_inputs(declared: Iterable[dict], served_domains: Iterable[str]) -> list[LinkInput]:
    """The inputs of each served link table: every ``declared`` grounding
    (``groundings.entity_sources`` rows) of a domain in ``served_domains``, once."""
    domains = set(served_domains)
    seen: dict[tuple[int, str], LinkInput] = {}
    for c in declared:
        if c["domain_id"] not in domains:
            continue
        seen.setdefault(
            (c["table_id"], c["column_name"]),
            LinkInput(
                link_table_id(c["domain_id"]),
                c["table_id"],
                c["domain_id"],
                c["table_name"],
                c["column_name"],
            ),
        )
    return list(seen.values())


def _served(tables: Mapping[int, dict], inp: Any, role_id: str) -> bool:
    table = tables.get(inp.table_id)
    if table is None:
        return False  # not served by this build: its links are no role's
    from provisa.security.rights import column_served

    # The link table's own domain is reached where the link table is served; here the input's
    # columns are judged by their grants alone, by the one column rule (REQ-2152).
    visible = {
        c["column_name"]
        for c in table.get("columns") or []
        if column_served({"id": role_id}, table["domain_id"], c, reaches=True)
    }
    return set(inp.columns) <= visible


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


def _role_rule(
    inputs: list[Any], tables: Mapping[int, dict], rules: Mapping[Any, exp.Expr], role: str
) -> exp.Expr | None:
    terms: list[exp.Expr | None] = []
    for inp in inputs:
        if not _served(tables, inp, role):
            terms.append(_not_from(inp))
            continue
        rule = rules.get((role, inp.table_id))
        if rule is not None:
            terms.append(any_of([_not_from(inp), _semi_join(inp, rule)]))
    return all_of(terms)


def with_link_rules(
    resolved: list[dict], tables: Iterable[dict], inputs: Iterable[Any], role_ids: list[str]
) -> list[dict]:
    """``resolved`` (``row_filters.resolve_rules_by_right``'s rows) with each link table's rules
    derived from its ``inputs`` for every role of ``role_ids``, in place of any resolved for it.
    ``tables`` are the build's tables, their column grants folded."""
    by_link: dict[int, list[Any]] = {}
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
        for role in role_ids:
            rule = _role_rule(link_inputs_, served, reads, role)
            if rule is None:
                continue
            out.append(
                {
                    "id": None,
                    "role_id": role,
                    "table_id": link_id,
                    "domain_id": None,
                    "action_name": None,
                    "tag_id": None,
                    "filter_expr": rule,
                    "right": "R",
                }
            )
    return out


#: A faked input column's values in its links: complete, as no reader reads its real value.
_FAKED_IN_LINKS = MaskingRule(mask_type=MaskType.constant, value=FULL_MASK_TEXT)


def with_link_masks(rules: dict, inputs: Iterable[Any]) -> dict:
    """``rules`` (``state.masking_rules``: {(table id, reader): {column: (rule, data type)}}) with
    each reader's mask of the columns holding the input's value (``raw_value`` of a link table,
    ``source_row`` and ``spelling`` of an edge table) on every table one of its masked inputs feeds."""
    by_column: dict[tuple[int, str], list[Any]] = {}
    for inp in inputs:
        for column in inp.columns:
            by_column.setdefault((inp.table_id, column), []).append(inp)
    branches: dict[tuple[int, str, str], dict[str, MaskingRule]] = {}
    for (table_id, reader), columns in rules.items():
        for column, (rule, _dtype) in columns.items():
            for inp in by_column.get((table_id, column), ()):
                for read in inp.masked_columns:
                    cases = branches.setdefault((inp.link_table_id, reader, read), {})
                    cases.setdefault(inp.source_ref, inp.masked_read(rule))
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
