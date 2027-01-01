# Copyright (c) 2026 Kenneth Stott
# Canary: 4126a819-5d6f-4047-9f02-4db2ae2f8a89
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The first SPARQL parses of a process may run at once (REQ-2135, REQ-2136).

pyparsing finishes a grammar as it first parses with it: it merges the rules, and learns by trying
how many arguments each action takes, in a count its threads share. Two first queries at once left
a rule asking for one argument too few, and every query after them was refused with "missing 1
required positional argument: 'tokenList'" until the server restarted. Each case is a process of
its own, since only a first parse shows it."""

import subprocess
import sys

import pytest

_AT_ONCE = """
import sys, threading
import provisa.sparql_query.compiler
from rdflib.plugins.sparql.parser import parseQuery, parseUpdate

PREFIX = "PREFIX a: <http://x/a/> "
QUERY = PREFIX + (
    "SELECT ?s ?c WHERE { ?s a a:v . OPTIONAL { ?s a:c ?c } "
    "OPTIONAL { ?p a:t ?s . ?p a a:p . FILTER(?p != 'x' && ?c IN (1, 2)) } } LIMIT 250"
)
PARSES = {"query": lambda: parseQuery(QUERY),
          "update": lambda: parseUpdate(PREFIX + "INSERT DATA { a:a a:k a:b, [ a:c (1 2) ] }")}
parse = PARSES[sys.argv[1]]
sys.setswitchinterval(1e-6)
together = threading.Barrier(8)
refused = []

def first():
    together.wait()
    try:
        parse()
    except Exception as e:
        refused.append(str(e))

threads = [threading.Thread(target=first) for _ in range(8)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
assert refused == [], refused
parse()
"""


@pytest.mark.parametrize("kind", ["query", "update"])
def test_first_parses_at_once_all_read(kind):
    ran = subprocess.run(
        [sys.executable, "-c", _AT_ONCE, kind], capture_output=True, text=True, timeout=120
    )
    assert ran.returncode == 0, ran.stderr
