# Copyright (c) 2026 Kenneth Stott
# Canary: ca46511a-6f31-4f4d-993b-cdcf859100ef
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 GOVERNANCE: a text link is visible only to a reader of both the text and the link
table, and a document never reveals a table or column name its reader cannot see.

* The text: a mention is a row of its domain's link table drawn from the text column
  (:mod:`.mentions`), and each scanned column is one of that table's inputs, so the rules derived
  from the inputs (``entities.governance``) apply: a reader not served the text column reads none
  of its mentions, a row rule on the text's table admits a mention only where it admits the text,
  and a mask on the text masks it.
* The link table: reading it is reaching its domain, as for any table.
* A schema mention (``text:schema``) is admitted, for each role, only where its key is a table or
  column the role sees (:func:`with_schema_mention_rules`): the list names the visible ones, so a
  target first found after the schema was built is hidden until the build that names it.
"""

# Requirements: REQ-2282

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping

from sqlglot import exp

from provisa.compiler.rls import all_of, any_of
from provisa.entities.text.mentions import SCHEMA_MENTION
from provisa.entities.text.patterns import COLUMN, TABLE


def visible_targets(tables: Iterable[dict], targets: Iterable[str], role_id: str) -> list[str]:
    """The keys of ``targets`` (table ids, ``<table id>.<column>``) ``role_id`` sees among the
    build's ``tables`` (their column grants folded): a column it is served, a table one of whose
    columns it is served."""
    from provisa.security.rights import column_served

    served: dict[int, set[str]] = {}
    for t in tables:
        # By their grants alone, by the one column rule (REQ-2152), as the found-edge judge reads
        # them (entity_text_router._target_judge).
        served[t["id"]] = {
            c["column_name"]
            for c in t.get("columns") or []
            if column_served({"id": role_id}, t["domain_id"], c, reaches=True)
        }
    out: list[str] = []
    for key in targets:
        table, _, column = key.partition(".")
        if not table.lstrip("-").isdigit():
            continue
        seen = served.get(int(table), set())
        if (column and column in seen) or (not column and seen):
            out.append(key)
    return sorted(out)


def _schema_rule(visible: list[str]) -> exp.Expr:
    not_schema = exp.NEQ(this=exp.column("entity"), expression=exp.Literal.string(SCHEMA_MENTION))
    if not visible:
        return not_schema
    admitted = exp.In(
        this=exp.column("hub_key"), expressions=[exp.Literal.string(k) for k in visible]
    )
    rule = any_of([not_schema, admitted])
    assert rule is not None
    return rule


def with_schema_mention_rules(
    resolved: list[dict],
    tables: Iterable[dict],
    link_table_ids: Iterable[int],
    targets: Iterable[str],
    role_ids: list[str],
) -> list[dict]:
    """``resolved`` (the build's read rules, the link tables' derived ones among them) with each
    link table's rule for every role of ``role_ids`` ANDed with the rule that admits only the
    schema mentions whose table or column the role sees."""
    listed_tables = list(tables)
    listed_targets = sorted(set(targets))
    links = set(link_table_ids)
    out = [dict(r) for r in resolved]
    held = {
        (r["role_id"], r["table_id"]): i
        for i, r in enumerate(out)
        if r.get("table_id") in links and r.get("right", "R") == "R"
    }
    for link_id in sorted(links):
        for role in role_ids:
            rule = _schema_rule(visible_targets(listed_tables, listed_targets, role))
            at = held.get((role, link_id))
            if at is not None:
                out[at]["filter_expr"] = all_of([out[at]["filter_expr"], rule])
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


def visible_edge(
    edge: Mapping[str, object],
    *,
    reads_domain: Callable[[str], bool],
    sees_column: Callable[[str, str, str], bool],
    sees_target: Callable[[str], bool],
) -> bool:
    """Whether a reader is shown a found edge: it reads the source's domain and sees its text
    column, and, for a table or column target, sees that table or column."""
    domain = str(edge["source_domain"])
    if not reads_domain(domain):
        return False
    if not sees_column(domain, str(edge["source_table"]), str(edge["source_column"])):
        return False
    if edge["target_kind"] in (TABLE, COLUMN):
        return sees_target(str(edge["target_key"]))
    return True
