# Copyright (c) 2026 Kenneth Stott
# Canary: 29354a94-1a70-47af-9581-794ce91c13ad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913: a code source's column transforms and resolvers read and build the statement as its
tree. A staged CTE's pushed conditions, its key read and its key restriction, the transforms a
statement calls and the resolver a bridge calls are built and read on nodes: no SQL text is parsed
after the statement enters, and each renders the SQL it rendered when it was built as text."""

# Requirements: REQ-913, REQ-2131, REQ-2249

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.parser

from provisa.codesource.columns_fold import called
from provisa.codesource.columns_stage import stage
from provisa.codesource.resolver import call_sql, call_tree
from provisa.codesource.resolver import called as resolver_called

pytestmark = pytest.mark.unit

TRANSFORMS = {
    "enrich": {
        "name": "enrich",
        "arguments": [{"name": "v", "type": "text"}],
        "output_columns": [{"name": "score", "type": "integer"}],
    }
}


def _admit(command: dict, name: str) -> None:
    return None


@pytest.fixture
def parses(monkeypatch):
    """Each SQLGlot parse counted; once ``parses.ban()`` is called, a parse fails the test."""
    real = sqlglot.parser.Parser.parse

    class Counter:
        count = 0
        banned = False

        def ban(self) -> None:
            self.banned = True

    counter = Counter()

    def counted(self, raw_tokens, sql=None):
        if counter.banned:
            raise AssertionError(f"SQL text was parsed: {sql!r}")
        counter.count += 1
        return real(self, raw_tokens, sql)

    monkeypatch.setattr(sqlglot.parser.Parser, "parse", counted)
    return counter


PUSHED_AND_JOINED = (
    "WITH c AS (SELECT id, region, enrich(note) FROM t WHERE t.tenant = 'a') "
    "SELECT c.id, c.score FROM c JOIN orders AS o ON c.id = o.customer_id "
    "WHERE c.region = 'EU' AND o.total > 100 AND o.tenant = 'a'"
)


def test_a_stage_is_built_on_the_tree_parsing_only_the_statement_where_it_enters(parses):
    """The statement is read once; the condition pushed into the CTE's read and the key read of
    its join are built on nodes (_in_body and stage parse nothing more)."""
    tree = sqlglot.parse_one(PUSHED_AND_JOINED, read="postgres")
    assert parses.count == 1
    parses.ban()
    staged = stage(tree, TRANSFORMS, _admit)
    assert staged is not None
    (step,) = staged.stages
    assert step.body_tree.sql(dialect="postgres") == (
        "SELECT id, region, ENRICH(note) FROM t WHERE t.tenant = 'a' AND region = 'EU'"
    )
    assert step.key_read_tree is not None
    assert step.key_read_tree.sql(dialect="postgres") == (
        "SELECT DISTINCT o.customer_id FROM orders AS o WHERE o.total > 100 AND o.tenant = 'a'"
    )


def test_a_stage_restricted_to_its_keys_is_built_on_the_tree(parses):
    tree = sqlglot.parse_one(PUSHED_AND_JOINED, read="postgres")
    staged = stage(tree, TRANSFORMS, _admit)
    assert staged is not None
    (step,) = staged.stages
    parses.ban()
    assert step.restricted([7, 9]).sql(dialect="postgres") == (
        "SELECT id, region, ENRICH(note) FROM t WHERE (t.tenant = 'a' AND region = 'EU') "
        "AND id IN (7, 9)"
    )
    assert step.restricted(["x'y"]).sql(dialect="postgres").endswith("AND id IN ('x''y')")
    assert step.restricted([]).sql(dialect="postgres").endswith("AND region = 'EU') AND FALSE")


def test_the_transforms_a_statement_calls_are_read_from_its_tree(parses):
    tree = sqlglot.parse_one(
        "SELECT ENRICH(a), x FROM t JOIN (SELECT enrich(b) FROM u) AS s ON TRUE", read="postgres"
    )
    parses.ban()
    assert called(tree, {"enrich": {}, "other": {}}) == ["enrich"]
    assert called(tree, {"other": {}}) == []


def test_the_resolver_a_bridge_calls_is_read_from_its_tree(parses):
    command = {"name": "match_stores", "kind": "query"}
    parses.ban()
    tree = call_tree(command, "retail.stores", "geo.regions")
    assert resolver_called(tree) == "match_stores"
    assert call_sql(command, "retail.stores", "geo.regions") == (
        "SELECT * FROM match_stores('retail.stores', 'geo.regions') AS m"
    )
