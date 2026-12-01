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
role's rules on the link table are derived from its inputs (the tagged columns of the domain):

* an input column the role is not served removes the links with that ``source_ref``;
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
    """A tagged column a domain's link table draws on."""

    link_table_id: int
    table_id: int
    domain_id: str
    table_name: str
    column_name: str

    @property
    def source_ref(self) -> str:
        """The link's ``source_ref`` for a value drawn from this column (``build`` writes it)."""
        return f"{self.table_name}.{self.column_name}"


def link_inputs(declared: Iterable[dict], served_domains: Iterable[str]) -> list[LinkInput]:
    """The inputs of each served link table: every ``declared`` column (``store.declared_columns``
    rows) of a domain in ``served_domains``, once."""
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


def _served(tables: Mapping[int, dict], inp: LinkInput, role_id: str) -> bool:
    table = tables.get(inp.table_id)
    if table is None:
        return False  # not served by this build: its links are no role's
    return any(
        c["column_name"] == inp.column_name and role_id in (c.get("visible_to") or ())
        for c in table.get("columns") or []
    )


def _not_from(inp: LinkInput) -> exp.Expr:
    return exp.NEQ(this=exp.column(_SOURCE), expression=exp.Literal.string(inp.source_ref))


def _semi_join(inp: LinkInput, rule: exp.Expr) -> exp.Expr:
    """``raw_value`` is the input column's value on a row ``rule`` admits. Governance puts no
    relation of its own round a table inside a rule (stage2), so the rule is applied here."""
    from provisa.compiler.naming import apply_sql_name, domain_to_sql_name

    rows = (
        exp.select(exp.column(apply_sql_name(inp.column_name), quoted=True))
        .from_(
            exp.table_(
                apply_sql_name(inp.table_name), db=domain_to_sql_name(inp.domain_id), quoted=True
            )
        )
        .where(rule.copy())
    )
    return exp.In(this=exp.column(_RAW), query=exp.Subquery(this=rows))


def _role_rule(
    inputs: list[LinkInput], tables: Mapping[int, dict], rules: Mapping[Any, exp.Expr], role: str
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
    resolved: list[dict], tables: Iterable[dict], inputs: Iterable[LinkInput], role_ids: list[str]
) -> list[dict]:
    """``resolved`` (``row_filters.resolve_rules_by_right``'s rows) with each link table's rules
    derived from its ``inputs`` for every role of ``role_ids``, in place of any resolved for it.
    ``tables`` are the build's tables, their column grants folded."""
    by_link: dict[int, list[LinkInput]] = {}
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


def with_link_masks(rules: dict, inputs: Iterable[LinkInput]) -> dict:
    """``rules`` (``state.masking_rules``: {(table id, reader): {column: (rule, data type)}}) with
    each reader's ``raw_value`` mask on every link table one of its masked inputs feeds."""
    by_column: dict[tuple[int, str], list[LinkInput]] = {}
    for inp in inputs:
        by_column.setdefault((inp.table_id, inp.column_name), []).append(inp)
    branches: dict[tuple[int, str], list[tuple[str, MaskingRule]]] = {}
    for (table_id, reader), columns in rules.items():
        for column, (rule, _dtype) in columns.items():
            for inp in by_column.get((table_id, column), ()):
                read = _FAKED_IN_LINKS if rule.mask_type == MaskType.fake else rule
                branches.setdefault((inp.link_table_id, reader), []).append((inp.source_ref, read))
    out = dict(rules)
    for key, cases in branches.items():
        masked = MaskingRule(
            mask_type=MaskType.by_source,
            source_column=_SOURCE,
            by_source=tuple(sorted(cases, key=lambda c: c[0])),
        )
        out[key] = {**out.get(key, {}), _RAW: (masked, "varchar")}
    return out
