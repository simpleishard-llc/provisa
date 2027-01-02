# Copyright (c) 2026 Kenneth Stott
# Canary: 7fbea0c5-9d86-4980-80cf-03e803bfbf10
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: a GRAPH_TABLE is read into a node and written back as the standard spells it; a part of
the standard that is not served is refused where it is read, by its name."""

# Requirements: REQ-2515

from __future__ import annotations

import pytest

import provisa.transpiler.semantic_dialect  # noqa: F401 - teaches the parser the statement
from provisa.compiler.definitions import NotAvailableHere, refuse_definition, refuse_definition_text
from provisa.pgwire.client_statement import ClientStatement
from provisa.transpiler.graph_table import GraphTableRefused
from provisa.transpiler.sqlglot_nodes import GraphTable
from tests.sql_text import statement_tree

_SERVED = {
    "a node and an edge": (
        "g MATCH (a IS t)-[e IS r]->(b IS u) COLUMNS (a.x, b.y AS z)",
        "g MATCH (a IS t)-[e IS r]->(b IS u) COLUMNS (a.x, b.y AS z)",
    ),
    "each direction, short and long": (
        "g MATCH (a)->(b)<-(c)-(d)<-[e]->(f)-[h]-(i)<-[j]-(k) COLUMNS (a.x)",
        "g MATCH (a)-[]->(b)<-[]-(c)-[]-(d)-[e]-(f)-[h]-(i)<-[j]-(k) COLUMNS (a.x)",
    ),
    "conditions inside and after": (
        "g MATCH (a WHERE a.x > 1)-[e IS r WHERE e.q = 2]->(b) WHERE a.x < b.x OR b.x IS NULL "
        "COLUMNS (a.x + b.x AS s)",
        "g MATCH (a WHERE a.x > 1)-[e IS r WHERE e.q = 2]->(b) WHERE a.x < b.x OR b.x IS NULL "
        "COLUMNS (a.x + b.x AS s)",
    ),
    "an alternation, a domain's table and a quoted name": (
        'g MATCH (a IS t|d.u|"V w") COLUMNS (a.x)',
        'g MATCH (a IS t|d.u|"V w") COLUMNS (a.x)',
    ),
    "several patterns": (
        "g MATCH (a)-[e]->(b), (b)-[f]->(c) COLUMNS (a.x)",
        "g MATCH (a)-[e]->(b), (b)-[f]->(c) COLUMNS (a.x)",
    ),
    "a colon for IS": (
        "g MATCH (a:t)-[:r]->(b) COLUMNS (a.x)",
        "g MATCH (a IS t)-[IS r]->(b) COLUMNS (a.x)",
    ),
    "label expressions": (
        "g MATCH (a IS !t)-[IS r&!(s|u)]->(b IS %) COLUMNS (a.x)",
        "g MATCH (a IS !t)-[IS r&!(s|u)]->(b IS %) COLUMNS (a.x)",
    ),
}


@pytest.mark.parametrize("form", _SERVED)
def test_it_is_written_back_as_the_standard_spells_it(form):
    said, standard = _SERVED[form]
    tree = statement_tree(f"SELECT * FROM GRAPH_TABLE ({said}) AS q")
    assert len(list(tree.find_all(GraphTable))) == 1
    written = tree.sql(dialect="postgres")
    assert " ".join(written.replace("( ", "(").split()) == (
        f"SELECT * FROM GRAPH_TABLE({standard}) AS q"
    )
    assert statement_tree(written) == tree


_NOT_SERVED = {
    "a quantified edge": ("(a)-[e]->{1,3}(b)", "quantifier"),
    "a starred edge": ("(a)-[e]->*(b)", "quantifier"),
    "a plus": ("(a)-[e]->+(b)", "quantifier"),
    "ANY SHORTEST": ("ANY SHORTEST (a)-[e]->(b)", "ANY SHORTEST"),
    "ALL SHORTEST": ("ALL SHORTEST (a)-[e]->(b)", "ALL SHORTEST"),
    "a path variable": ("p = (a)-[e]->(b)", "path variable"),
    "TRAIL": ("TRAIL (a)-[e]->(b)", "TRAIL"),
    "DIFFERENT EDGES": ("DIFFERENT EDGES (a)-[e]->(b)", "DIFFERENT EDGES"),
    "a parenthesised path": ("((a)-[e]->(b))", "parenthes"),
}


@pytest.mark.parametrize("form", _NOT_SERVED)
def test_a_part_that_is_not_served_is_refused_by_its_name(form):
    pattern, named = _NOT_SERVED[form]
    with pytest.raises(GraphTableRefused) as refused:
        statement_tree(f"SELECT * FROM GRAPH_TABLE (g MATCH {pattern} COLUMNS (a.x)) AS q")
    assert str(refused.value).startswith("GRAPH_TABLE: ")
    assert named in str(refused.value)


def test_each_step_that_reads_the_clients_statement_is_given_the_refusal():
    """pgwire's steps share one read of a statement: the first to ask does not use the refusal up."""
    statement = ClientStatement(
        "SELECT * FROM GRAPH_TABLE (g MATCH (a)-[]->{1,3}(b) COLUMNS (a.x))"
    )
    for step in (statement.tree, statement.error, statement.required):
        with pytest.raises(GraphTableRefused, match="quantifier"):
            step()


@pytest.mark.parametrize(
    ("verb", "what"),
    [("CREATE", "VERTEX TABLES (sales.customers)"), ("DROP", ""), ("ALTER", "ADD VERTEX TABLES")],
)
def test_a_property_graph_within_another_statement_is_refused_by_its_name(verb, what):
    """A graph is made and dropped by a statement of its own (test_declared_graph_authoring);
    wherever else its text is met -- an EXPLAIN, a batch's step, another language's surface -- it is
    a definition, refused as any."""
    said = f"{verb} PROPERTY GRAPH shop {what}"
    with pytest.raises(NotAvailableHere, match=f"^{verb} PROPERTY GRAPH "):
        refuse_definition(statement_tree(said))
    with pytest.raises(NotAvailableHere, match=f"^{verb} PROPERTY GRAPH "):
        refuse_definition_text(said)
