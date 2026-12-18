# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 7c4e2a91-3b5d-4f60-8e17-a92d0c6b5e34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 12 probes (REQ-039, REQ-041, REQ-263, REQ-1366)."""

# Requirements: REQ-039, REQ-041, REQ-263, REQ-1366

from __future__ import annotations

from typing import Any

import duckdb
import pytest

from provisa.compiler.rls import RuleNameUnanswered
from provisa.compiler.rls_validate import validate_rls_predicate
from provisa.compiler.sql_gen import TableMeta
from provisa.hasura_v2.mapper import convert_metadata
from provisa.hasura_v2.parser import parse_metadata_document
from provisa.import_shared.warnings import WarningCollector
from tests.unit import test_governed_relation_source_name as source
from tests.unit.rule_naming_fixture import PLAIN_NAMING

#: Physical names of (customers, orders) in a Hasura export.
_NAMES = {
    "keywords": ("user", "order"),
    "mixed case": ("Customers", "Orders"),
}


def _hasura(customers: str, orders: str) -> dict:
    tables = [
        {
            "table": {"schema": "s", "name": customers},
            "select_permissions": [
                {"role": "buyer", "permission": {"columns": ["id", "email"], "filter": {}}}
            ],
        },
        {
            "table": {"schema": "s", "name": orders},
            "object_relationships": [
                {"name": "buyer", "using": {"manual_configuration": {
                    "remote_table": {"schema": "s", "name": customers},
                    "column_mapping": {"customer_id": "id"}}}}
            ],
            "select_permissions": [
                {"role": "buyer", "permission": {"columns": ["id", "customer_id"],
                 "filter": {"buyer": {"email": {"_eq": "b@x"}}}}}
            ],
        },
    ]  # fmt: skip
    src = {
        "name": "default",
        "kind": "postgres",
        "configuration": {"connection_info": {"database_url": "postgresql://u:p@h:5432/d"}},
        "tables": tables,
    }
    return {"version": 3, "sources": [src]}


_COLUMNS = {
    "customers": [("id", "integer"), ("email", "varchar")],
    "orders": [("id", "integer"), ("customer_id", "integer")],
}


def _rule(customers: str, orders: str) -> str:
    collector = WarningCollector()
    config = convert_metadata(
        parse_metadata_document(_hasura(customers, orders), collector),
        collector,
        domain_map={"s": "s"},
    )
    rules = [r.filter for r in config.rls_rules]
    assert len(rules) == 1, (rules, collector)
    return rules[0]


def _served_named(customers: str, orders: str):
    served = source._served

    def renamed(rule: str | None, mask: Any) -> Any:
        state = served(rule, mask)
        ctx = state.contexts["analyst"]
        physical = {"orders": orders, "customers": customers}
        for name, meta in list(ctx.tables.items()):
            ctx.tables[name] = TableMeta(**{**meta.__dict__, "table_name": physical[name]})
        for row in state.tables:
            row["table_name"] = physical[row["table_name"]]
        return state

    return renamed


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(_NAMES))
async def test_an_imported_relationship_rule_on_tables_hasura_names_so_keeps_hasuras_rows(
    monkeypatch, kind
):
    customers, orders = _NAMES[kind]
    rule = _rule(customers, orders)
    monkeypatch.setattr(source, "_REGISTERED", {"orders": _COLUMNS["orders"], **_COLUMNS})
    monkeypatch.setattr(source, "_served", _served_named(customers, orders))
    tables = source._served(None, None).tables
    assert validate_rls_predicate(rule, tables[:1], tables, naming=PLAIN_NAMING) is None, rule
    physical = await source._physical(
        monkeypatch, "SELECT x.id FROM s.orders x ORDER BY x.id", rule
    )
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA s")
        con.execute(f'CREATE TABLE s."{customers}"(id INT, email VARCHAR)')
        con.execute(f'CREATE TABLE s."{orders}"(id INT, customer_id INT)')
        con.execute(f"INSERT INTO s.\"{customers}\" VALUES (1, 'a@x'), (2, 'b@x')")
        con.execute(f'INSERT INTO s."{orders}" VALUES (10, 1), (20, 2)')
        written = source._written(physical, "duckdb")
        rows = con.execute(written).fetchall()
    assert [r[0] for r in rows] == [20], (rule, written)


# -- a refusal's advice, written in, gives a rule that is admitted (REQ-266, REQ-263) ------------

from tests.sql_text import apply_governance  # noqa: E402
from tests.unit.test_rule_names_review_11 import _orders_gov  # noqa: E402

#: A rule reading ``cells`` under an alias PostgreSQL does not fold -- one in capitals and one that
#: is a keyword, each quoted as SQL requires -- with its column misspelt, qualified and bare; and
#: the misspelt reference, which the refusal's advice replaces.
_QUOTED_ALIAS = {
    "capitals, qualified": ('"C"', '"C".FARE'),
    "capitals, bare": ('"C"', "FARE"),
    "keyword, qualified": ('"order"', '"order".FARE'),
    "keyword, bare": ('"order"', "FARE"),
}
_ROUTES = ["SELECT id FROM public.orders", "DELETE FROM public.orders AS o WHERE o.id > 0"]


def _advised(message: str) -> str:
    """What the refusal says to write: the text after ``Write it as`` / ``Write``."""
    import re

    found = re.search(r"Write (?:it as )?(\S+)", message)
    assert found is not None, message
    return found.group(1)


@pytest.mark.parametrize("case", list(_QUOTED_ALIAS))
@pytest.mark.parametrize("sql", _ROUTES, ids=["read", "write"])
def test_the_advice_of_a_refusal_under_a_quoted_alias_is_a_name_the_rule_can_write(sql, case):
    """A refusal says what to write (REQ-266). Under an alias that must stay quoted (``"C"``,
    ``"order"``), the advice names the relation as the engine reads it: written in place of the
    misspelt column, the rule is admitted. ``C."fare"`` names ``c``, which no relation is, and
    ``order."fare"`` does not parse."""
    alias, misspelt = _QUOTED_ALIAS[case]
    rule = (
        f"EXISTS (SELECT 1 FROM public.cells AS {alias} WHERE {misspelt} = 10 "
        f'AND {alias}.id = orders."custId")'
    )
    with pytest.raises(RuleNameUnanswered) as refused:
        apply_governance(sql, _orders_gov(rule), session_vars={})
    fixed = rule.replace(f"{misspelt} = 10", f"{_advised(str(refused.value))} = 10")
    apply_governance(sql, _orders_gov(fixed), session_vars={})
