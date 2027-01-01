# Copyright (c) 2026 Kenneth Stott
# Canary: 3e0b7c52-9d41-4f86-b2a7-6c15f8d0e934
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""docs/cypher-over-flight.md, run as written against the default demo it says it reads.

Each code block is taken from the page and run as it stands, but for the two addresses the page
gives, which become the instance's own ports. What the page says of an answer (the notebook's
table, the Arrow types, a node's JSON, the row limit's warning) is held to what the server sent."""

# Requirements: REQ-145, REQ-1204, REQ-1949, REQ-2071

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.flight as flight
import pyarrow.parquet as pq
import pytest

from tests.smoke import test_main_is_startable as smoke
from tests.smoke.test_main_is_startable import Instance

# isolated: the instance is the smoke check's, which writes the demo's files and owns its ports.
pytestmark = [pytest.mark.integration, pytest.mark.isolated]

_PAGE = (Path(__file__).resolve().parents[2] / "docs" / "cypher-over-flight.md").read_text(
    encoding="utf-8"
)


@pytest.fixture(scope="module")
def instance() -> Iterator[Instance]:
    yield from smoke.instance.__wrapped__()


def _section(title: str) -> str:
    """The text under the heading ``title``, up to the next heading."""
    return re.split(r"\n##+ ", _PAGE.split(f"# {title}\n", 1)[1], maxsplit=1)[0]


def _block(section: str, language: str) -> str:
    (block,) = re.findall(rf"```{language}\n(.*?)```", _section(section), re.DOTALL)
    return block


def _run(inst: Instance, section: str, names: dict[str, Any]) -> dict[str, Any]:
    """The one Python block of ``section``, run in ``names`` as the reader runs it."""
    code = (
        _block(section, "python")
        .replace('"http://localhost:8001", ', f'"{inst.url}", flight_port={inst.flight}, ')
        .replace("grpc://localhost:8815", f"grpc://127.0.0.1:{inst.flight}")
    )
    exec(compile(code, f"docs/cypher-over-flight.md: {section}", "exec"), names)  # noqa: S102  # the page's own code
    return names


_RAW = "A raw Flight ticket"
_BATCHES = "Read it batch by batch"
_ARROW = "What each value looks like in Arrow"


def _read(inst: Instance, query: str, role: str = "org_admin", **ticket: Any) -> pa.Table:
    client = flight.connect(f"grpc://127.0.0.1:{inst.flight}")
    asked = flight.Ticket(json.dumps({"query": query, "role": role, **ticket}).encode())
    return client.do_get(asked).read_all()


def test_the_notebook_cell_answers_the_table_the_page_shows(instance, monkeypatch):
    import pandas as pd
    from IPython.core.interactiveshell import InteractiveShell

    from provisa_client import reader

    monkeypatch.setattr(reader, "_session", None)
    monkeypatch.setenv("PROVISA_URL", instance.url)
    monkeypatch.setenv("PROVISA_FLIGHT_PORT", str(instance.flight))
    section = "In a notebook: `%%cypher`"
    shell = InteractiveShell()
    (load,) = [ln for ln in _block(section, "python").splitlines() if ln.startswith("%load_ext")]
    assert shell.run_cell(load).success
    ran = shell.run_cell(_block(section, "text"))
    assert ran.success, ran.error_in_exec
    pets = shell.user_ns["pets"]
    assert isinstance(pets, pd.DataFrame)
    pd.testing.assert_frame_equal(ran.result, pets)
    shown = [f"| {r['name']} | {r['price']} |" for r in pets.to_dict("records")]
    assert "\n".join(["| name | price |", "| --- | --- |", *shown]) in _section(section)
    assert len(shown) == 3


def test_the_python_client_answers_a_table_and_a_data_frame(instance):
    ran = _run(instance, "From Python: `flight()` and `flight_df()`", {})
    assert ran["table"].schema == pa.schema([("name", pa.string()), ("price", pa.float64())])
    assert ran["table"].num_rows == 7
    assert list(ran["df"].columns) == ["name", "price"]
    assert ran["df"].to_dict("list") == ran["table"].to_pydict()
    cheap = _run(instance, "Query parameters", ran)["cheap"]
    assert sorted(cheap.to_pydict()["name"]) == ["Cat 1", "Cat 2", "Rabbit 1"]
    assert ran["cheap_df"].to_dict("list") == cheap.to_pydict()


def test_a_raw_ticket_is_read_whole_and_written_batch_by_batch(
    instance, monkeypatch, tmp_path, capsys
):
    monkeypatch.chdir(tmp_path)
    ran = _run(instance, _RAW, {})
    assert sorted(ran["table"].to_pydict()["name"]) == ["Cat 1", "Cat 2", "Rabbit 1"]
    _run(instance, _BATCHES, ran)
    assert [p.name for p in tmp_path.iterdir()] == ["pets.parquet"]
    assert pq.read_table("pets.parquet").sort_by("name") == ran["table"].sort_by("name")
    assert capsys.readouterr().out == ""


def test_a_batch_holds_at_most_the_rows_the_page_says(instance):
    client = flight.connect(f"grpc://127.0.0.1:{instance.flight}")
    query = "MATCH (p:PetStore:Pets) UNWIND range(1, 5000) AS i RETURN p.name AS name, i"
    ticket = flight.Ticket(json.dumps({"query": query, "role": "org_admin"}).encode())
    sizes = [chunk.data.num_rows for chunk in client.do_get(ticket)]
    assert sum(sizes) == 35_000
    assert max(sizes) <= 8192
    assert "at most 8,192 rows" in _section(_BATCHES)


def test_a_role_without_full_results_is_told_its_answer_was_cut(
    instance, monkeypatch, tmp_path, capsys
):
    monkeypatch.chdir(tmp_path)
    ran = _run(instance, _RAW, {})
    query = "MATCH (p:PetStore:Pets) UNWIND range(1, 5000) AS i RETURN p.name AS name, i"
    ran["ticket"] = flight.Ticket(json.dumps({"query": query, "role": "pet_analyst"}).encode())
    _run(instance, _BATCHES, ran)
    (said,) = json.loads(capsys.readouterr().out)["provisa_warnings"]
    assert said["code"] == "statement.rows_cut"
    assert said["params"]["limit"] == pq.read_table("pets.parquet").num_rows == 100
    limits = _section("Get every row")
    assert re.findall(r"`(statement\.\w+)`", limits) == [said["code"]]
    assert "at most 100 rows" in limits


def test_every_value_has_the_arrow_type_the_page_gives_it(instance):
    table = _read(
        instance,
        "MATCH path = (i:Inquiries)-[r:HAS_PETS]->(p:Pets) RETURN p.id AS int, p.price AS float, "
        "true AS bool, p.name AS string, date('2026-01-02') AS date, p AS node, r AS rel, "
        "path, labels(p) AS list, {name: p.name} AS map LIMIT 1",
    )
    types = {f.name: str(f.type) for f in table.schema}
    texts = ("string", "date", "node", "rel", "path", "list", "map")
    assert types == {"int": "int64", "float": "double", "bool": "bool"} | dict.fromkeys(
        texts, "string"
    )
    row = table.to_pylist()[0]
    assert row["date"] == "2026-01-02"
    assert json.loads(row["list"]) == ["PetStore:Pets"]
    assert json.loads(row["map"]) == {"name": row["string"]}
    rel = json.loads(row["rel"])
    assert {"identity", "start", "end", "type", "properties", "startNode", "endNode"} <= set(rel)
    assert rel["endNode"] == json.loads(row["node"])
    assert set(json.loads(row["path"])) == {"nodes", "edges"}
    collected = _read(
        instance,
        "MATCH (i:Inquiries)-[:HAS_PETS]->(p:Pets) WHERE p.id = 1 "
        "RETURN collect(i.id) AS ids, collect(p) AS nodes",
    )
    assert collected.schema == pa.schema([("ids", pa.string()), ("nodes", pa.string())])
    got = {name: json.loads(text) for name, text in collected.to_pylist()[0].items()}
    assert sorted(got["ids"]) == [1, 2, 3, 4, 5]
    assert got["nodes"][0] == json.loads(row["node"])


def test_every_kind_of_value_is_returned_beside_a_collect(instance):
    """The kinds of the page's table in one RETURN with an aggregate, which groups by them."""
    table = _read(
        instance,
        "MATCH path = (i:Inquiries)-[r:HAS_PETS]->(p:Pets) RETURN p.id AS int, p.price AS float, "
        "true AS bool, p.name AS string, date('2026-01-02') AS date, p AS node, r AS rel, "
        "path, collect(i.id) AS list, {name: p.name} AS map",
    )
    rows = table.to_pylist()
    assert rows
    for row in rows:
        node, rel, path = (json.loads(row[k]) for k in ("node", "rel", "path"))
        assert rel["endNode"] == node
        inquiry = rel["startNode"]["properties"]["id"]
        assert [n["properties"]["id"] for n in path["nodes"]] == [inquiry, row["int"]]
        # A relationship is one inquiry's: each group holds that one.
        assert json.loads(row["list"]) == [inquiry]
        assert json.loads(row["map"]) == {"name": row["string"]}
        assert (row["bool"], row["date"]) == (True, "2026-01-02")


def test_a_relationship_of_no_type_is_returned_beside_a_count(instance):
    """A hop of no type holds its relationship as one JSON value, grouped by as that."""
    match = "MATCH (i:Inquiries)-[r]->(p:Pets) RETURN"
    rows = _read(instance, f"{match} r, count(*) AS n").to_pylist()
    ends = [(rel["start"], rel["end"]) for rel in (json.loads(row["r"]) for row in rows)]
    assert ends and len(set(ends)) == len(ends)
    (total,) = _read(instance, f"{match} count(*) AS n").to_pylist()
    assert sum(row["n"] for row in rows) == total["n"]


def test_a_node_is_the_json_the_page_shows(instance):
    table = _read(instance, "MATCH (p:PetStore:Pets) WHERE p.id = 1 RETURN p")
    assert json.loads(table["p"][0].as_py()) == json.loads(_block(_ARROW, "json"))


def test_a_path_is_read_with_json_loads(instance):
    ran = _run(
        instance,
        _ARROW,
        {"json": json, "flight": flight, "connection": None}
        | {"connection": flight.connect(f"grpc://127.0.0.1:{instance.flight}")},
    )
    assert ran["labels"] == ["PetStore:Inquiries", "PetStore:Pets"]
    assert len(ran["path"]["edges"]) == 1


def test_a_cell_and_a_call_save_the_result_to_a_parquet_file(instance, monkeypatch, tmp_path):
    """REQ-2070: the file reads back as the DataFrame, nodes and relationships too."""
    import pandas as pd
    from IPython.core.interactiveshell import InteractiveShell

    import provisa_client
    from provisa_client import reader

    monkeypatch.setattr(reader, "_session", None)
    monkeypatch.setenv("PROVISA_URL", instance.url)
    monkeypatch.setenv("PROVISA_FLIGHT_PORT", str(instance.flight))
    monkeypatch.chdir(tmp_path)
    section = "Save the result to a Parquet file"
    shell = InteractiveShell()
    shell.run_line_magic("load_ext", "provisa_client.magics")
    cell = _block(section, "text")
    ran = shell.run_cell(cell)
    assert ran.success, ran.error_in_exec
    size = (tmp_path / "pets.parquet").stat().st_size
    assert repr(ran.result) == f"pets.parquet: 7 rows, {size:,} bytes"
    order = {"by": "name", "ignore_index": True}
    frame = provisa_client.query(cell.split("\n", 1)[1], role="org_admin").sort_values(**order)
    back = pd.read_parquet("pets.parquet").sort_values(**order)
    pd.testing.assert_frame_equal(back, frame)
    assert json.loads(back["pet"][0])["label"] == "PetStore:Pets"
    assert isinstance(shell.run_cell(cell).error_in_exec, FileExistsError)
    saved = _run(instance, section, {})["saved"]
    assert (saved.path, saved.rows) == ("pets.parquet", 7)

    path = "MATCH path = (i:Inquiries)-[r:HAS_PETS]->(p:Pets) RETURN r, path ORDER BY i.id, p.id"
    provisa_client.query_to_parquet(path, "paths.parquet", role="org_admin")
    pd.testing.assert_frame_equal(
        pd.read_parquet("paths.parquet"), provisa_client.query(path, role="org_admin")
    )
    many = "MATCH (p:PetStore:Pets) UNWIND range(1, 5000) AS i RETURN p.name AS name, i"
    cut = provisa_client.query_to_parquet(many, "cut.parquet", role="pet_analyst")
    assert cut.rows == 100 and len(cut.warnings) == 1
