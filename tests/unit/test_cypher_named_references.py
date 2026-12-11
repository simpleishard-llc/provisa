# Copyright (c) 2026 Kenneth Stott
# Canary: 9f453c4a-619d-4a89-beb0-0525a2514da4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher read the product generates names every reference (REQ-2376, amended 2026-12-03,
GENERATED QUERIES HAVE NO WILDCARDS): the validator Polly's Graph checks and the natural-language
surface's generation loop refuse a wildcard with."""

# Requirements: REQ-2376

import pytest

from provisa.cypher.named_references import cypher_wildcards, wildcard_problem
from provisa.cypher.parser import parse_cypher
from provisa.nl.loop import make_cypher_compiler


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n:Shop:Orders) RETURN n LIMIT 25",
        "MATCH (o:Shop:Orders)-[r:PLACED_BY]->(c:Shop:Customers) RETURN o, r, c",
        # A node written again by a variable a labelled node binds is that node.
        "MATCH (o:Shop:Orders)-[:PLACED_BY]->(c:Shop:Customers) "
        "MATCH (o)-[:ON_ORDER]->(i:Shop:Items) RETURN o, c, i",
        "MATCH p = (a:Person)-[:KNOWS*1..3]-(b:Person) RETURN p",
        "MATCH p = allShortestPaths((a:Person)-[:KNOWS|WORKS_AT*..4]-(b:Company)) RETURN p",
        "MATCH (n:Company) RETURN n LIMIT 25 UNION ALL MATCH (n:Person) RETURN n LIMIT 25",
    ],
)
def test_a_read_naming_every_reference_has_no_wildcard(query):
    assert cypher_wildcards(parse_cypher(query)) == []


@pytest.mark.parametrize(
    ("query", "said"),
    [
        ("MATCH (n) RETURN n LIMIT 25", "the node (n) names no label"),
        ("MATCH p=()-->() RETURN p LIMIT 25", "the relationship [] names no type"),
        ("MATCH (o:Shop:Orders)-[r]->(c:Shop:Customers) RETURN r", "[r] names no type"),
        ("MATCH (o:Shop:Orders)-[:PLACED_BY]->(c) RETURN o, c", "the node (c) names no label"),
        ("MATCH (a:Person)-[:KNOWS*]-(b:Person) RETURN b", "has no upper bound"),
        ("MATCH (a:Person)-[*1..3]-(b:Person) RETURN b", "names no type"),
        (
            "MATCH (n:Company) RETURN n UNION ALL MATCH (m) RETURN m AS n",
            "the node (m) names no label",
        ),
    ],
)
def test_each_wildcard_is_said_with_how_to_name_it(query, said):
    problem = wildcard_problem(parse_cypher(query))
    # The rule is stated in words; a requirement id stays out of the message
    # (test_no_requirement_ids_in_messages.py).
    assert problem is not None and said in problem
    assert problem.startswith(
        "a generated query names every label and relationship type it reaches, so it answers "
        "the same under any domain filter: "
    )
    assert "REQ-" not in problem


def test_the_nl_generation_loop_refuses_a_wildcard_for_the_model_to_correct():
    compile_ = make_cypher_compiler()
    refused = compile_("MATCH (n) RETURN n")
    assert not refused.valid and refused.error is not None and "names no label" in refused.error
    assert compile_("MATCH (n:Person) RETURN n").valid


def test_a_translated_cypher_form_with_a_wildcard_is_refused_by_name():
    """The NL surface's strict chain offers the SQL's Cypher form only when it names every
    reference: a join no relationship type resolves is written -[]-, a wildcard."""
    from provisa.cypher.named_references import named_or_refused

    named = "MATCH (p:Playgroups)<-[:PLAYGROUP_MEMBERS]-(t:Pets) RETURN p.name, t.breed"
    assert named_or_refused(named) == (named, None)
    query, problem = named_or_refused(
        "MATCH (p:Playgroups)-[]-(e:Enclosures) RETURN p.name, e.name"
    )
    assert query is None and problem is not None and "names no type" in problem
