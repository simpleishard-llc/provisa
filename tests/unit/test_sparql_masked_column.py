# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0b7c1d-93f4-4a28-b6d2-0c81f7a4e935
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A masked column over SPARQL is its mask, as over every other surface (REQ-740, REQ-2135).

A triple pattern holds only of a value, so the translator adds a not-null condition the asker did
not write. It is no filter on the hidden value: governance reads the mask in it, so it keeps the
rows whose mask is a value and says nothing of which hidden values are null. A condition the asker
does write on a masked column is refused (V005, REQ-531). Judged and governed as the trees
/data/sparql hands the pipeline, and run on DuckDB."""

# Requirements: REQ-531, REQ-740, REQ-2135

from __future__ import annotations

import pytest

from provisa.cypher.parser import parse_cypher
from provisa.compiler.directives import NO_CACHE_HINT
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.params import entry_statement
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.gql.assembler import assemble_rows, take_cut
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.translator import cypher_to_sql
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.vocabulary import column_iri
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.sql_text import apply_governance, lower_to_catalog_physical
from tests.unit.test_cache_before_route import pipe  # noqa: F401
from tests.unit.test_req_913_compiled_repeat_no_copy import planning  # noqa: F401
from tests.unit.test_req_913_one_parse import CUSTOMERS
from tests.unit.test_sparql_open_pattern_rights import BASE, SECRET, Model, public_url  # noqa: F401

STARS = MaskingRule(mask_type=MaskType.constant, value="***")
NOTHING = MaskingRule(mask_type=MaskType.constant, value=None)
FIRST_LETTER = MaskingRule(mask_type=MaskType.regex, pattern="^(.).*$", replace="$1***")

NAME = f"<{column_iri(BASE, 'shop', 'customers', 'name')}>"
TIER = f"<{column_iri(BASE, 'shop', 'customers', 'tier')}>"


class Masked(Model):
    """The shop model with customers.name under ``rule``; one of its two customers has no name."""

    def __init__(self, rule: MaskingRule, tier: ColumnMetadata | None = None) -> None:
        super().__init__(set(), keyed=True, tier=tier)
        self.gov.masking_rules = {(1, "name"): (rule, "varchar")}
        self.con.execute("INSERT INTO pg.public.customers VALUES (7002, NULL, 'silver')")

    def tree(self, ast):
        sql, _, graph_vars = cypher_to_sql(ast, self.graph, {})
        return make_semantic_sql(
            apply_graph_rewrites(sql, graph_vars, self.graph), self.ctx
        ), graph_vars

    def sparql(self, query: str):
        ast = compile_sparql(query, self.vocab, self.graph).ast
        assert ast is not None
        return self.tree(ast)

    def codes(self, query: str) -> set[str]:
        return {v.code for v in self.violations(self.sparql(query)[0])}

    def values(self, query: str) -> list[dict]:
        """Each solution, its literals by variable."""
        tree, graph_vars = self.sparql(query)
        assert [v.message for v in self.violations(tree)] == []
        lowered = lower_to_catalog_physical(apply_governance(tree.copy(), self.gov), self.ctx)
        cur = self.con.execute(transpile_to_duckdb(lowered, generated=False))
        names = [d[0] for d in cur.description]
        rows = [dict(zip(names, r)) for r in cur.fetchall()]
        solutions = [
            # A column the ORDER BY alone reads is a plain value, no term of the answer.
            {k: v["literal"] for k, v in row.items() if isinstance(v, dict) and "literal" in v}
            for row in assemble_rows(take_cut(rows, []), graph_vars)
        ]
        return sorted(solutions, key=str)


def test_a_selected_masked_column_is_its_mask():
    rows = Masked(STARS).values(f"SELECT ?n ?t WHERE {{ ?c {NAME} ?n ; {TIER} ?t }}")
    # The customer with no name too: its mask is a value, and leaving it out would tell.
    assert rows == [{"n": "***", "t": "gold"}, {"n": "***", "t": "silver"}]


def test_the_implied_condition_reads_the_mask():
    """A mask that is null is no value to any reader: no triple, whatever it hides."""
    assert Masked(NOTHING).values(f"SELECT ?n WHERE {{ ?c {NAME} ?n }}") == []
    (row,) = Masked(FIRST_LETTER).values(f"SELECT ?n WHERE {{ ?c {NAME} ?n }}")
    assert row == {"n": "S***"}


@pytest.mark.parametrize(
    "query",
    [
        "SELECT ?t ?n WHERE {{ ?c {TIER} ?t OPTIONAL {{ ?c {NAME} ?n }} }}",
        "SELECT (COUNT(?n) AS ?c) WHERE {{ ?x {NAME} ?n }}",
        "SELECT ?n WHERE {{ ?c {NAME} ?n }} ORDER BY ?n",
        "CONSTRUCT {{ ?c {NAME} ?n . ?c {TIER} ?t }} WHERE {{ ?c {NAME} ?n ; {TIER} ?t }} "
        "ORDER BY ?n ?t LIMIT 1",
        "SELECT ?n WHERE {{ ?c {NAME} ?n ; {TIER} ?t FILTER(?t = 'gold') }}",
        "SELECT ?n WHERE {{ ?c {NAME} ?n }} ORDER BY DESC(BOUND(?n)) ASC(?n)",
        "SELECT ?s ?p ?o WHERE {{ ?s ?p ?o }}",
        "SELECT ?s ?p ?o WHERE {{ ?s ?p ?o }} ORDER BY ?o",
        "SELECT ?t ?p ?o WHERE {{ ?c {TIER} ?t OPTIONAL {{ ?c ?p ?o }} }}",
    ],
    ids=[
        "optional",
        "count",
        "order",
        "construct-order",
        "filter-on-another",
        "order-as-exported",
        "open",
        "open-order",
        "open-optional",
    ],
)
def test_a_pattern_over_a_masked_column_is_answered(query):
    rows = Masked(STARS).values(query.format(NAME=NAME, TIER=TIER))
    assert rows
    assert SECRET not in str(rows)


@pytest.mark.parametrize(
    "condition",
    [
        "FILTER(?n = 'Ann')",
        "FILTER(bound(?n))",
        "FILTER(CONTAINS(?n, 'Secret'))",
        f"FILTER EXISTS {{ ?c {NAME} ?other }}",
        f"FILTER NOT EXISTS {{ ?c {NAME} ?other }}",
        f"MINUS {{ ?c {NAME} ?other }}",
    ],
)
def test_a_condition_the_asker_writes_is_refused(condition):
    query = f"SELECT ?n WHERE {{ ?c {NAME} ?n ; {TIER} ?t {condition} }}"
    assert Masked(STARS).codes(query) == {"V005"}


def test_a_constant_object_is_a_condition_the_asker_writes():
    assert Masked(STARS).codes(f"SELECT ?t WHERE {{ ?c {NAME} 'Ann' ; {TIER} ?t }}") == {"V005"}


def test_the_same_condition_in_cypher_is_refused():
    model = Masked(STARS)
    query = "MATCH (c:Customers) WHERE c.name IS NOT NULL RETURN c.name AS n"
    tree, _ = model.tree(parse_cypher(query, model.graph))
    assert {v.code for v in model.violations(tree)} == {"V005"}


async def test_a_plan_kept_for_an_implied_condition_answers_no_written_one(planning):  # noqa: F811
    """The two statements have one text: the plan governed for the one a pattern implied is not
    given to a surface whose asker wrote the condition."""
    import sqlglot
    import sqlglot.expressions as exp

    from provisa.compiler.params import IMPLIED_VALUE

    planning.masking_rules = {(CUSTOMERS, "analyst"): {"email": (STARS, "varchar")}}
    text = 'SELECT c.email FROM "sales"."customers" AS c WHERE NOT c.email IS NULL'

    async def run(implied: bool) -> str:
        tree = sqlglot.parse_one(text, read="postgres")
        if implied:
            condition = tree.find(exp.Is)
            assert condition is not None
            condition.meta[IMPLIED_VALUE] = True
        plan = await _pipeline._govern_and_route_compiled(
            entry_statement(tree, []),
            "analyst",
            state=planning,
            cache_hint=NO_CACHE_HINT,
            sdl_joins=False,
        )
        return plan.sql

    for _ in range(2):
        assert "***" in await run(implied=True)
        with pytest.raises(GovernanceRefused, match="V005"):
            await run(implied=False)
