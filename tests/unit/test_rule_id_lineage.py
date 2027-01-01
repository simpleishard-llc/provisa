# Copyright (c) 2026 Kenneth Stott
# Canary: e1c78944-edf6-4f40-a5e3-2b7ce350037a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1893, REQ-2401: what a row rule, and the view it is on, does with the ids of an ontology table
read at an instant, by the shape of the view and the rule: answered where every instant's numbers
read the same, refused where they need not. The shapes are read from the tree alone; the rows they
answer are ``test_rule_ids_of_one_instant.py``'s."""

# Requirements: REQ-1893, REQ-2401

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.governed_relation import mark_read_now, reads_now
from provisa.compiler.rls import answering_names
from provisa.mv.time_travel import _refuse_ids_across_instants

pytestmark = pytest.mark.unit

_COLUMNS = {
    "_terms": answering_names(["id", "name", "status", "term_domains"], {}),
    "_term_refs": answering_names(["id", "term_id", "column_name", "term_domains"], {}),
    "book": answering_names(["id", "name", "region"], {}),
}


def _judge(body: str, rule: str) -> None:
    """The rule ``rule`` on the view ``body``, read as ``s``, every ontology table it reads at an
    instant."""
    tree = sqlglot.parse_one(f"SELECT s.id FROM ({body}) AS s WHERE {rule}", read="postgres")
    mark_read_now(tree.args["where"].this)
    restated = {
        id(table): {"domain_id": "ontology", "table_name": table.name}
        for table in tree.find_all(exp.Table)
        if table.name in ("_terms", "_term_refs") and not reads_now(table)
    }
    _refuse_ids_across_instants(tree, restated, lambda table: _COLUMNS.get(table.name.lower()))


_ANSWERED = [
    ("SELECT t.id,t.name FROM _terms AS t", "s.name='a'"),
    ("SELECT * FROM _terms AS t", "s.name='a'"),
    ("SELECT * FROM _terms AS t, book AS b", "s.region='r'"),
    ("SELECT t.name FROM _terms AS t ORDER BY t.name LIMIT 1", "s.name='a'"),
    ("SELECT t.name, COUNT(*) AS n FROM _terms AS t GROUP BY t.name, t.id", "s.n=1"),
    (
        "SELECT t.id,t.name FROM _terms AS t UNION SELECT r.term_id,r.column_name FROM _term_refs AS r",
        "s.id IS NOT NULL",
    ),
    (
        "SELECT t.name FROM _terms AS t WHERE EXISTS (SELECT r.term_id FROM _term_refs AS r WHERE r.term_id = t.id)",
        "s.name='a'",
    ),
    ("SELECT t.name, t.id FROM _terms AS t", "s.name IN (SELECT name FROM book WHERE id=5)"),
    ("SELECT name FROM _terms WHERE id IN (SELECT term_id FROM _term_refs)", "s.name='a'"),
    (
        "SELECT name FROM _terms AS t LEFT JOIN _term_refs AS r ON (r.term_id) = ((t.id)) WHERE r.id IS NULL",
        "s.name='a'",
    ),
    (
        "SELECT t.id,t.name FROM _terms AS t",
        "s.name IN (SELECT u.x FROM UNNEST(ARRAY['a']) AS u(x))",
    ),
    ("SELECT t.name, t.id AS k, COUNT(*) AS n FROM _terms AS t GROUP BY 1, 2", "s.name='a'"),
    (
        "SELECT t.name FROM _terms AS t WHERE EXISTS (SELECT * FROM _term_refs AS r WHERE r.term_id=t.id)",
        "s.name='a'",
    ),
    (
        "SELECT t.name, (SELECT COUNT(*) FROM _term_refs AS r WHERE r.term_id=t.id) AS n FROM _terms AS t",
        "s.name='a'",
    ),
    ("SELECT t.name FROM _terms AS t ORDER BY ALL", "s.name='a'"),
    ("SELECT t.name, MAX(t.id) AS k FROM _terms AS t GROUP BY ROLLUP (1)", "s.name='a'"),
    ("SELECT t.name, t.id AS k FROM _terms AS t GROUP BY GROUPING SETS ((1, 2))", "s.name='a'"),
    (
        "SELECT t.name, t.id FROM _terms AS t",
        "s.name IN (SELECT b.name FROM book AS b WHERE COLUMNS('^id$')=2)",
    ),
    (
        "SELECT d.name FROM (SELECT t.name FROM _terms AS t) AS d WHERE COLUMNS('^name$')='a'",
        "s.name='a'",
    ),
    (
        "SELECT t.name, t.id FROM _terms AS t WHERE t.name IN (SELECT b.name FROM book AS b WHERE COLUMNS('^id$')=2)",
        "s.name='a'",
    ),
    (
        "SELECT d.name, d.name_1 FROM (SELECT t.name, b.name FROM _terms AS t, book AS b) AS d",
        "s.name_1='a'",
    ),
    ("SELECT t.name AS id, t.status AS id_1 FROM _terms AS t", "s.id_1='a'"),
    (
        "SELECT x.name FROM _terms AS t, LATERAL (SELECT b.name FROM book AS b WHERE b.id=2) AS x",
        "s.name='a'",
    ),
    (
        "WITH RECURSIVE c AS (SELECT t.name, 0 AS n FROM _terms AS t UNION ALL SELECT c.name, c.n+1 FROM c WHERE c.n<5) SELECT c.name FROM c WHERE c.n=1",
        "s.name='a'",
    ),
    (
        "SELECT t.name, t.id AS k FROM _terms AS t, UNNEST(ARRAY[1]) AS u(x) WHERE t.name='a'",
        "s.name='a'",
    ),
    (
        "SELECT d.name FROM (SELECT t.name AS b FROM _terms AS t) AS q, book AS d WHERE EXISTS (SELECT 1 FROM (SELECT t.name AS b FROM _terms AS t) AS x WHERE d.id=2)",
        "s.name='a'",
    ),
    # The nearest relation's own column is read before an output of its name.
    (
        "SELECT p.name FROM _terms AS p WHERE EXISTS (SELECT r.term_id AS column_name FROM _term_refs AS r WHERE r.term_id=p.id AND column_name='a')",
        "s.name='a'",
    ),
    (
        "SELECT p.name FROM _terms AS p WHERE EXISTS (SELECT r.column_name AS status FROM _term_refs AS r WHERE r.term_id=p.id AND status='a')",
        "s.name='a'",
    ),
    ("SELECT alias.name, alias.id AS k FROM _terms AS alias WHERE alias.name='a'", "s.name='a'"),
    (
        "WITH c AS (SELECT t.id AS k FROM _terms AS t) SELECT d.k FROM (WITH c AS (SELECT b.name AS k FROM book AS b) SELECT c.k FROM c) AS d",
        "s.k='a'",
    ),
    (
        'WITH "C" AS (SELECT t.id AS k FROM _terms AS t) SELECT d.k FROM (WITH c AS (SELECT b.name AS k FROM book AS b) SELECT c.k FROM c) AS d',
        "s.k='a'",
    ),
    ("SELECT MAX(t.id), t.name FROM _terms AS t GROUP BY t.name", "s.name='a'"),
    (
        "SELECT g.name FROM ((SELECT b.name FROM book AS b) AS g CROSS JOIN _terms AS t)",
        "s.name='a'",
    ),
]

_REFUSED = [
    ("SELECT * FROM _terms AS t", "s.id=2"),
    ("SELECT * FROM _terms AS t, book AS b", "s.region='r' AND s.id=1"),
    ("SELECT * FROM _terms AS t NATURAL JOIN book AS b", "s.region='r'"),
    ("SELECT t.name FROM _terms AS t(id2,name) WHERE t.id2=2", "s.name='a'"),
    ("SELECT t.id AS name, t.name AS k FROM _terms AS t ORDER BY name LIMIT 1", "s.k='a'"),
    ("SELECT LOWER(t.name) AS k, t.id+1 AS name FROM _terms AS t ORDER BY name LIMIT 1", "s.k='a'"),
    ("SELECT t.name, t.id FROM _terms AS t ORDER BY ALL LIMIT 1", "s.name='a'"),
    (
        "SELECT DISTINCT ON (t.name) t.name, t.status FROM _terms AS t ORDER BY t.name, t.id",
        "s.name='a'",
    ),
    ("SELECT t.name FROM _terms AS t QUALIFY ROW_NUMBER() OVER (ORDER BY t.id)=1", "s.name='a'"),
    (
        "SELECT t.name, ROW_NUMBER() OVER w AS n FROM _terms AS t WINDOW w AS (ORDER BY t.id)",
        "s.n=1",
    ),
    ("SELECT t.name, COUNT(*) AS n FROM _terms AS t GROUP BY t.name, t.id % 2", "s.n=1"),
    ("SELECT t.name FROM _terms AS t WHERE t::text LIKE '(2%'", "s.name='a'"),
    ("SELECT t.name, row_to_json(t) AS j FROM _terms AS t", "s.j IS NOT NULL"),
    ("SELECT t.name FROM _terms AS t WHERE (t).id = 2", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t WHERE (t.id,t.name)=(2,'a')", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t WHERE t.id = ANY(SELECT b.id FROM book AS b)", "s.name='a'"),
    ("SELECT b.name FROM book AS b WHERE b.id IN (SELECT t.id FROM _terms AS t)", "s.name='a'"),
    (
        "SELECT b.name FROM book AS b WHERE id = (SELECT id FROM _terms WHERE name='a')",
        "s.name='a'",
    ),
    ("SELECT t.id FROM _terms AS t UNION ALL SELECT b.id FROM book AS b", "s.id IS NOT NULL"),
    ("SELECT t.id,t.name FROM _terms AS t EXCEPT SELECT b.id,b.name FROM book AS b", "s.name='a'"),
    (
        "SELECT t.id,t.name FROM _terms AS t EXCEPT SELECT r.id,r.column_name FROM _term_refs AS r",
        "s.name='a'",
    ),
    ("SELECT t.* FROM _terms AS t UNION SELECT * FROM book AS b", "s.name='a'"),
    (
        "WITH RECURSIVE c AS (SELECT t.id,t.name FROM _terms AS t UNION ALL SELECT c.id,c.name FROM c) SELECT c.name FROM c WHERE c.id=2",
        "s.name='a'",
    ),
    (
        "WITH c AS (SELECT t.id,t.name FROM _terms AS t) SELECT c.name FROM c JOIN book AS b ON b.id=c.id",
        "s.name='a'",
    ),
    ("SELECT t.name FROM (_terms AS t JOIN book AS b ON true) WHERE b.id=t.id", "s.name='a'"),
    ("SELECT g.name FROM (_terms AS t JOIN book AS b ON true) AS g WHERE g.id=2", "s.name='a'"),
    ("SELECT name FROM _terms WHERE id IN (SELECT id FROM _term_refs)", "s.name='a'"),
    ("SELECT name FROM _terms WHERE id IN (SELECT id FROM book)", "s.name='a'"),
    (
        "SELECT t.name, x.v FROM _terms AS t, LATERAL (SELECT b.region AS v FROM book AS b WHERE b.id=t.id) AS x",
        "s.v='r'",
    ),
    ("SELECT MAX(t.name) FILTER (WHERE t.id=2) AS name FROM _terms AS t", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t WHERE COALESCE(t.id,0) IN (t.id, 3)", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t LIMIT (SELECT MIN(t.id) FROM _terms AS t)", "s.name='a'"),
    ("SELECT FIRST_VALUE(t.name) OVER (ORDER BY t.id) AS n FROM _terms AS t", "s.n='a'"),
    ("SELECT (SELECT MAX(t.id)) FROM _terms AS t", "s.max=2"),
    ("SELECT t.id FROM _terms AS t", "EXISTS (SELECT 1 FROM (VALUES (s.id)) AS v(x) WHERE v.x=2)"),
    (
        "SELECT t.id FROM _terms AS t",
        "EXISTS (SELECT 1 FROM book AS b JOIN (SELECT s.id AS id) AS d USING (id))",
    ),
    ("SELECT t.id FROM _terms AS t", "s::text = '(2)'"),
    ("SELECT t.id FROM _terms AS t", "EXISTS (SELECT s.* INTERSECT SELECT b.id FROM book AS b)"),
    (
        "SELECT t.name, t.id AS k FROM _terms AS t PIVOT (COUNT(status) FOR id IN (1,2))",
        "s.name='a'",
    ),
    (
        "SELECT b.name FROM book AS b WHERE b.id IN (SELECT * FROM (SELECT t.id FROM _terms AS t) AS d)",
        "s.name='a'",
    ),
    (
        "WITH c AS (SELECT MAX(t.id) AS k FROM _terms AS t) SELECT b.name, (SELECT * FROM c) AS k FROM book AS b",
        "s.k=2",
    ),
    (
        "SELECT b.name, (SELECT d.* FROM (SELECT MAX(t.id) FROM _terms AS t) AS d) + 1 AS k FROM book AS b",
        "s.k=2",
    ),
    ("SELECT t.name, generate_series(2, t.id) AS k FROM _terms AS t", "s.name='a'"),
    ("SELECT t.name, unnest(ARRAY[t.id]) AS k FROM _terms AS t", "s.name='a'"),
    ("SELECT t.name, some_rows(t.id) AS k FROM _terms AS t", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t WHERE EXISTS (SELECT generate_series(2, t.id))", "s.name='a'"),
    ("SELECT MIN(t.name) AS name, t.id / 3 AS k FROM _terms AS t GROUP BY 2", "s.name='a'"),
    ("SELECT MIN(t.name) AS name, t.id / 3 AS k FROM _terms AS t GROUP BY k", "s.name='a'"),
    ("SELECT MIN(t.name) AS name, t.id / 3 AS k FROM _terms AS t GROUP BY ALL", "s.name='a'"),
    # A repeated name, numbered by the engine.
    (
        "SELECT d.id_1 AS k FROM (SELECT * FROM _terms AS t JOIN _term_refs AS r ON r.term_id=t.id) AS d",
        "s.k=2",
    ),
    (
        "SELECT d.name FROM (SELECT * FROM _terms AS t JOIN _term_refs AS r ON r.term_id=t.id) AS d WHERE d.id_1=2",
        "s.name='a'",
    ),
    (
        "SELECT d.name FROM (SELECT * FROM _terms AS t JOIN _term_refs AS r ON r.term_id=t.id) AS d WHERE id_1=2",
        "s.name='a'",
    ),
    (
        "SELECT d.name FROM (SELECT t.name, t.id, r.id FROM _terms AS t, _term_refs AS r) AS d WHERE id_1=2",
        "s.name='a'",
    ),
    ("SELECT t.name AS k, t.name AS id, t.id AS id, 'x' AS id_1 FROM _terms AS t", "s.id_1=2"),
    ("SELECT *, 'x' AS id_1 FROM _terms AS t JOIN _term_refs AS r ON r.term_id=t.id", "s.id_1=2"),
    ("SELECT t.name AS k, 1 AS id, 2 AS id, t.id AS id_1 FROM _terms AS t", "s.id_1_1=2"),
    # A name no output says it has, or an expression some engine would name.
    ("SELECT t.name, t.id FROM _terms AS t", "s.other=2"),
    ("SELECT t.name FROM _terms AS t WHERE other=2", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t WHERE t.other=2", "s.name='a'"),
    ("SELECT 'name', t.id AS name FROM _terms AS t", "s.name=2"),
    ("SELECT t.name::text, t.id AS name FROM _terms AS t", "s.name=2"),
    ("SELECT 'name', t.id AS name, b.* FROM _terms AS t, book AS b", "s.name=2"),
    ('SELECT t.name AS "ID", t.id AS id FROM _terms AS t', "s.id=2"),
    # The fields of a value, and a column replaced.
    ("SELECT w.*, d.name FROM (SELECT t AS w, t.name FROM _terms AS t) AS d", "s.id=2"),
    ("SELECT w.*, 'x' AS id FROM (SELECT t AS w FROM _terms AS t) AS d", "s.id=2"),
    ("SELECT b.* REPLACE (t.id AS region) FROM book AS b, _terms AS t", "s.region='2'"),
    ("SELECT * REPLACE (t.id AS region) FROM book AS b, _terms AS t", "s.region='2'"),
    (
        "SELECT d.name FROM (SELECT t AS b, t.name FROM _terms AS t) AS d WHERE d.b.id=2",
        "s.name='a'",
    ),
    (
        "SELECT b.name, (SELECT d.name FROM (SELECT t AS b, t.name FROM _terms AS t) AS d WHERE b.id=2) AS n FROM book AS b",
        "s.n='a'",
    ),
    (
        "SELECT d.name FROM (SELECT t AS b, t.name FROM _terms AS t) AS d WHERE EXISTS (SELECT 1 FROM book AS b WHERE d.b.id=2)",
        "s.name='a'",
    ),
    (
        "SELECT b.name FROM book AS b WHERE EXISTS (SELECT 1 FROM (SELECT t AS b FROM _terms AS t) AS d WHERE b.id=2)",
        "s.name='a'",
    ),
    (
        "SELECT x.id FROM book AS b, LATERAL (SELECT b.* FROM (SELECT t AS b FROM _terms AS t) AS d) AS x",
        "s.id=2",
    ),
    (
        "SELECT x.id_1 FROM book AS b, LATERAL (SELECT b.*, 3 AS id, 'x' AS id_1 FROM (SELECT t AS b FROM _terms AS t) AS d) AS x",
        "s.id_1=2",
    ),
    (
        "SELECT x.id FROM (SELECT d.b.* FROM (SELECT t AS b FROM _terms AS t) AS d, book AS b) AS x",
        "s.id=2",
    ),
    (
        "SELECT x.id FROM (SELECT (d.b).* FROM (SELECT t AS b FROM _terms AS t) AS d, book AS b) AS x",
        "s.id=2",
    ),
    (
        "SELECT d.name FROM (SELECT STRUCT_PACK(s := t) AS w, t.name FROM _terms AS t) AS d, book AS s WHERE w.s.id=2",
        "s.name='a'",
    ),
    # A relation an engine finds by its name in another letter case.
    ('SELECT (SELECT "T".name FROM _terms AS "T" WHERE t.id=2) AS n FROM book AS t', "s.n='a'"),
    (
        'SELECT (SELECT MAX(x.name) FROM (SELECT t.* FROM _terms AS "T") AS x WHERE x.id=2) AS n FROM book AS t',
        "s.n='a'",
    ),
    (
        'WITH "C" AS (SELECT t.id, t.name FROM _terms AS t) SELECT c.name FROM c WHERE c.id=2',
        "s.name='a'",
    ),
    # A recursive CTE gives the next turn its columns in any order.
    (
        "WITH RECURSIVE c AS (SELECT t.id AS a, 0 AS b, t.name FROM _terms AS t UNION ALL SELECT c.b, c.a, c.name FROM c) SELECT c.name, c.b FROM c",
        "s.b=2",
    ),
    (
        "WITH RECURSIVE c AS (SELECT t.id AS a, 0 AS b, t.name FROM _terms AS t UNION ALL SELECT c.b, c.a, c.name FROM c) SELECT c.name FROM c WHERE b=2",
        "s.name='a'",
    ),
    (
        "WITH RECURSIVE c(name, b, a) AS (SELECT t.name, 0, t.id FROM _terms AS t UNION ALL SELECT * FROM (SELECT c.name, c.a, c.b FROM c) AS d) SELECT c.name FROM c WHERE c.b=2",
        "s.name='a'",
    ),
    # An output read before a column of its name.
    (
        "SELECT t.name, MAX(t.id) AS status FROM _terms AS t GROUP BY t.name HAVING status=2",
        "s.name='a'",
    ),
    (
        "SELECT t.name, MAX(t.id) AS status FROM _terms AS t GROUP BY t.name HAVING (status + 1)=3",
        "s.name='a'",
    ),
    # Columns named by a pattern.
    ("SELECT t.name FROM _terms AS t WHERE COLUMNS('^id$')=2", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t WHERE COLUMNS(* EXCLUDE (name, status))=2", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t WHERE COLUMNS(t.*)=2", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t WHERE COALESCE(*COLUMNS('^id$'))=2", "s.name='a'"),
    ("SELECT t.name, COLUMNS('^id$') AS k FROM _terms AS t", "s.k=2"),
    ("SELECT t.name, COLUMNS('^id$') AS k FROM _terms AS t", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t ORDER BY COLUMNS('^id$') DESC LIMIT 1", "s.name='a'"),
    ("SELECT t.name FROM _terms AS t GROUP BY t.name, COLUMNS('^id$')", "s.name='a'"),
    ("SELECT * LIKE 'i%' FROM _terms AS t", "s.id=2"),
    ("SELECT t.name FROM _terms AS t WHERE struct_pack(*)::text LIKE '%2%'", "s.name='a'"),
    ("SELECT t.name, t.id FROM _terms AS t", "COLUMNS('^id$')=2"),
    ("SELECT t.name, t.id FROM _terms AS t", "s.name='a' OR COALESCE(COLUMNS('^id$'), 0)=2"),
    # A position in a grouping set.
    (
        "SELECT MIN(t.name) AS name, t.id % 2 AS k FROM _terms AS t GROUP BY GROUPING SETS ((2))",
        "s.name='a'",
    ),
    (
        "SELECT MIN(t.name) AS name, t.id % 2 AS k FROM _terms AS t GROUP BY ROLLUP (2)",
        "s.name='a'",
    ),
    (
        "SELECT MIN(t.name) AS name, t.id % 2 AS k FROM _terms AS t GROUP BY CUBE ((2), 1)",
        "s.name='a'",
    ),
    (
        "SELECT MIN(t.name) AS name, t.id % 2 AS k, t.status FROM _terms AS t GROUP BY GROUPING SETS ((3, 2))",
        "s.name='a'",
    ),
    (
        "SELECT unnest(s), MIN(t.name) AS name, t.id % 2 AS k FROM (SELECT STRUCT_PACK(a := 1, b := 2) AS s) AS q, _terms AS t GROUP BY s, 4",
        "s.name='a'",
    ),
    # An output, or a whole row, of a nearer query than the one whose relation gives the name.
    (
        "SELECT p.name FROM _terms AS p WHERE EXISTS (SELECT CAST(r.term_id AS VARCHAR) AS status FROM _term_refs AS r WHERE r.term_id=p.id AND status='2')",
        "s.name='a'",
    ),
    (
        "SELECT p.name FROM _terms AS p WHERE EXISTS (SELECT CAST(r.term_id AS VARCHAR) AS status FROM _term_refs AS r WHERE r.term_id=p.id AND EXISTS (SELECT 1 FROM (SELECT 1 AS z) AS q WHERE status='2'))",
        "s.name='a'",
    ),
    (
        "SELECT b.name FROM book AS b WHERE EXISTS (SELECT 1 FROM _term_refs AS region WHERE region::text LIKE '%2%')",
        "s.name='a'",
    ),
    (
        "SELECT b.name FROM book AS b WHERE EXISTS (SELECT 1 FROM _term_refs AS \"REGION\" WHERE region::text LIKE '%2%')",
        "s.name='a'",
    ),
    # An output by the name an engine gives a query's outputs.
    (
        "SELECT t.name, CAST(t.id AS VARCHAR) AS k FROM _terms AS t, (SELECT 1 AS z) AS alias WHERE alias.k='2'",
        "s.name='a'",
    ),
    (
        "SELECT b.name FROM book AS b, (SELECT 1 AS k) AS alias WHERE EXISTS (SELECT t.id AS k FROM _terms AS t WHERE alias.k=2)",
        "s.name='a'",
    ),
    (
        "SELECT t.name, t.id AS k FROM _terms AS t WHERE EXISTS (SELECT 1 FROM (SELECT 1 AS z) AS alias WHERE ALIAS.k=2)",
        "s.name='a'",
    ),
    (
        "SELECT MIN(alias.name) AS name, MAX(t.id) AS k FROM _terms AS t, (SELECT 1 AS k, 'a' AS name) AS alias HAVING alias.k=2",
        "s.name='a'",
    ),
    # A relation of the name further out, where the nearest does not have the column.
    (
        "SELECT t.name FROM _terms AS t WHERE EXISTS (SELECT 1 FROM (SELECT 1 AS z) AS t WHERE t.id=2)",
        "s.name='a'",
    ),
    (
        "SELECT t.name FROM _terms AS t WHERE EXISTS (SELECT 1 FROM (SELECT 1+1) AS t WHERE t.id=2)",
        "s.name='a'",
    ),
    # A join group under a name of its own.
    (
        "SELECT g.k FROM ((SELECT 1 AS z) AS x CROSS JOIN (SELECT t.id AS k, t.name FROM _terms AS t) AS y) AS g",
        "s.k=2",
    ),
    (
        "SELECT g.name FROM ((SELECT 1 AS z) AS x CROSS JOIN (SELECT t.id AS k, t.name FROM _terms AS t) AS y) AS g WHERE k=2",
        "s.name='a'",
    ),
    (
        "SELECT g.id_1 AS k FROM ((SELECT 1 AS id) AS x CROSS JOIN (SELECT t.id, 'x' AS id_1 FROM _terms AS t) AS y) AS g",
        "s.k=2",
    ),
    (
        "SELECT q.* FROM (SELECT g.* FROM ((SELECT 1 AS z) AS x CROSS JOIN (SELECT t.id AS k FROM _terms AS t) AS y) AS g) AS q",
        "s.k=2",
    ),
    # A nearer CTE of the name in another letter case.
    (
        'WITH c AS (SELECT 1 AS k) SELECT d.k FROM (WITH "C" AS (SELECT t.id AS k FROM _terms AS t) SELECT c.k FROM c) AS d',
        "s.k=2",
    ),
    (
        'WITH c AS (SELECT 1 AS z) SELECT b.name FROM book AS b, (SELECT 1 AS k) AS o WHERE EXISTS (WITH "C" AS (SELECT t.id AS k FROM _terms AS t) SELECT 1 FROM (SELECT * FROM c) AS q WHERE k=2)',
        "s.name='a'",
    ),
    (
        "SELECT t.id, t.name FROM _terms AS t",
        'EXISTS (WITH c AS (SELECT 1 AS k) SELECT 1 FROM (WITH "C" AS (SELECT s.id AS k) SELECT c.k FROM c) AS q WHERE q.k=2)',
    ),
    # An output an engine names by its text.
    ("SELECT (q.w).id, t.id AS id FROM _terms AS t, (SELECT b AS w FROM book AS b) AS q", "s.id=2"),
    (
        "SELECT (q.w).id, t.id AS id, b.region FROM _terms AS t, (SELECT b AS w FROM book AS b) AS q, book AS b",
        "s.id=2",
    ),
    ("SELECT MAX(t.id), 'x' AS \"max(t.id)\" FROM _terms AS t", 's."max(t.id)"=2'),
    (
        "SELECT MAX(t.id), 'x' AS \"max(t.id)\", b.* FROM _terms AS t, book AS b",
        's."max(t.id)"=2',
    ),
]


@pytest.mark.parametrize(("body", "rule"), _ANSWERED)
def test_ids_every_instant_reads_alike_are_answered(body, rule):
    _judge(body, rule)


@pytest.mark.parametrize(("body", "rule"), _REFUSED)
def test_ids_an_instant_may_read_otherwise_are_refused(body, rule):
    with pytest.raises(ValueError, match="as_of is not read here"):
        _judge(body, rule)
