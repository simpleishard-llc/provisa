# Copyright (c) 2026 Kenneth Stott
# Canary: d1b4c351-19b4-4c2a-ac56-062170ea7a1d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""rdflib's SPARQL grammar parses outside pyparsing's packrat cache (REQ-2135, REQ-2136).

The cache is one per process: the Cypher expression grammar sizes it at 16 384 entries
(provisa.cypher.expr_parser). Through it, rdflib parsed the 41-51 KB SPARQL a term's graph opens
as in 21-28 s on a CI runner (run 52165587512), about six times its uncached time, while holding
the cache's process-wide lock: half of a 60 s request timeout before the query ran."""

import pyparsing as pp
from rdflib.plugins.sparql.parser import parseQuery, parseUpdate

import provisa.cypher.expr_parser  # noqa: F401  # the process-wide 16 384-entry cache
import provisa.sparql_query.compiler  # noqa: F401  # the SPARQL grammar, as the server loads it

# A parse_all parse wraps its grammar in a new And(grammar, StringEnd()) on each call: that
# wrapper, its Empty and its StringEnd are looked up in the cache, nothing of the grammar is.
_WRAPPER_LOOKUPS = 3

_QUERY = """
PREFIX rel: <https://e2e.provisa.example/vocab/rel/>
PREFIX meta: <https://e2e.provisa.example/vocab/meta/>
PREFIX t: <https://e2e.provisa.example/vocab/meta/registered_tables#>
SELECT DISTINCT ?a ?g WHERE {
  { ?a (rel:KIND_OF|^rel:KIND_OF|rel:PART_OF|^rel:PART_OF)? ?b .
    OPTIONAL { ?g a meta:registered_tables . ?a rel:GROUNDS ?g . ?g t:domainId ?d .
               FILTER(((!(?d IN ("meta", "ops")) && ?d IN ("pet-store")) && ?d != "x")) } }
  UNION
  { ?a !(rel:KIND_OF|^rel:PART_OF) ?b . BIND(rel:GROUNDS AS ?g) }
} ORDER BY ?a LIMIT 10
"""

_UPDATE = """
PREFIX rel: <https://e2e.provisa.example/vocab/rel/>
INSERT DATA { rel:a rel:KIND_OF rel:b }
"""


def _lookups(parse, text: str) -> int:
    """The packrat cache's lookups, hits and misses, while ``parse`` reads ``text``."""
    pp.ParserElement.packrat_cache_stats[:] = [0, 0]
    parse(text)
    return sum(pp.ParserElement.packrat_cache_stats)


def test_the_cache_is_on_in_the_process():
    assert pp.ParserElement._packratEnabled


def test_a_query_is_parsed_outside_the_cache():
    assert _lookups(parseQuery, _QUERY) == _WRAPPER_LOOKUPS


def test_an_update_is_parsed_outside_the_cache():
    assert _lookups(parseUpdate, _UPDATE) == _WRAPPER_LOOKUPS


def test_the_parse_reads_the_same_tree():
    # A negated set's inverse member keeps its IRI (compiler._keep_negated_inverse_iris).
    assert "InversePath" in str(parseQuery(_QUERY))
