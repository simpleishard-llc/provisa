# Copyright (c) 2026 Kenneth Stott
# Canary: 901a0ccc-5eb4-4716-9cd7-8cea83fb217e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1161 (amended 2026-12-20, A BAD QUERY SHOWS NO LINEAGE): the query the Lineage page opens
with, and every query a demo or tour puts in Statement Lineage, traces in that demo.

Each query runs through Statement Lineage over its demo's own model, read from the demo's config
as the load reads it (its views as tables): the page's opening query and the product tour's
lineage step over the default demo (config/provisa-install.yaml, what ``--demo`` starts), and
each named demo tour's ``lineage:`` step over that demo's config. A refused query fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from provisa.api.admin.lineage_router import _relation_of, _view_relation, statement_graph
from provisa.core.config_loader import read_config_spliced, views_as_tables
from provisa.lineage.native import sql_column_name

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "provisa-ui" / "src"
DEFAULT_DEMO = ROOT / "config" / "provisa-install.yaml"
LINEAGE_PAGE = UI / "pages" / "LineagePage.tsx"
TOUR_STEPS = UI / "tour" / "tourSteps.ts"

_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'')


def _ts_const(path: Path, name: str) -> str:
    """The string constant ``name`` of a TypeScript module: string literals joined by ``+``, or
    another module's constant it imports by name."""
    text = path.read_text()
    found = re.search(rf"^(?:export )?const {name} =\s*(.*?);$", text, re.M | re.S)
    assert found, f"{path.name} declares no const {name}"
    init = found.group(1).strip()
    if re.fullmatch(r"[A-Za-z_]\w*", init):
        imported = re.search(rf'import \{{[^}}]*\b{init}\b[^}}]*\}} from "([^"]+)"', text)
        assert imported, f"{path.name}: {init} is neither declared nor imported"
        return _ts_const((path.parent / imported.group(1)).with_suffix(".ts"), init)
    parts = _STRING.findall(init)
    assert parts, f"{path.name}: {name} is not a string"
    return "".join((double or single).encode().decode("unicode_escape") for double, single in parts)


def _tour_queries() -> list[tuple[str, Path, str]]:
    """(label, config, sql) for each named demo tour step that puts a query in Statement Lineage."""
    import yaml

    out: list[tuple[str, Path, str]] = []
    for tour in sorted((ROOT / "demo" / "named").glob("*/tour.yaml")):
        steps = (yaml.safe_load(tour.read_text()) or {}).get("steps") or []
        for step in steps:
            if "lineage" in step:
                label = f"{tour.parent.name}:{step['key']}"
                out.append((label, tour.parent / "config.yaml", step["lineage"]))
    return out


QUERIES: list[tuple[str, Path, str]] = [
    ("lineage-page-opening", DEFAULT_DEMO, _ts_const(LINEAGE_PAGE, "DEFAULT_SQL")),
    ("product-tour:lineageDemo", DEFAULT_DEMO, _ts_const(TOUR_STEPS, "LINEAGE_DEMO_SQL")),
    *_tour_queries(),
]


def _model(config: Path) -> dict:
    """What Statement Lineage reads of a demo's model: its commands, views, relations and their
    declared columns."""
    raw = views_as_tables(read_config_spliced(config))
    tables = raw.get("tables") or []
    columns = {
        _relation_of(t["domain_id"], t["table"]): [
            sql_column_name({"column_name": c["name"], "alias": c.get("alias")})
            for c in t.get("columns") or []
        ]
        for t in tables
    }
    views = [
        (_view_relation({"domain_id": t["domain_id"], "table_name": t["table"]}), t["view_sql"])
        for t in tables
        if t.get("view_sql")
    ]
    return {
        "commands": {f["name"]: f for f in raw.get("functions") or []},
        "views": views,
        "relations": sorted(columns),
        "columns": columns,
    }


def test_every_named_demo_lineage_step_is_collected() -> None:
    # The tours that put a query in Statement Lineage today; a new one is collected by the glob.
    labels = {label.split(":")[0] for label, _config, _sql in _tour_queries()}
    assert {"audit", "customer360", "datavault", "reproduce"} <= labels


@pytest.mark.parametrize(("label", "config", "sql"), QUERIES, ids=[q[0] for q in QUERIES])
def test_the_query_traces_in_its_demo(label: str, config: Path, sql: str) -> None:
    model = _model(config)
    graph = statement_graph(
        sql,
        model["commands"],
        views=model["views"],
        relations=model["relations"],
        columns=model["columns"],
    )
    assert graph.outputs, label
    assert graph.edges, label
