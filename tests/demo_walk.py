# Copyright (c) 2027 Kenneth Stott
# Canary: 0dcdb626-3bcb-4faf-b287-f406651b085f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The default demo's graph, from its own rows, walked with no part of Provisa: what a walk of the
demo is to answer (REQ-348, REQ-751).

Its rows are the two SQLite files demo/files/create_demo_files.py writes, and the lists the GraphQL
server holds. Its relationships are those config/provisa-install.yaml declares, each once though
many are declared from both ends, and those its two entities generate (REQ-2281): a record of each,
the golden record beside it, the edges between two records that a junction's rows state, and the
customer, vet and employee of one person, who share an email."""

# Requirements: REQ-348, REQ-751, REQ-2281, REQ-2475

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

from demo.graphql_server import server as shelter

_REPO = Path(__file__).resolve().parents[1]
_CONFIG = _REPO / "config" / "provisa-install.yaml"
_FILES = _REPO / "demo" / "files"

#: A node: its label, and its key.
Node = tuple[str, Any]
#: A relationship: what it is and the row that states it, then its two nodes.
Edge = tuple[tuple, Node, Node]


def label(table: str) -> str:
    """The label of ``table``."""
    return "".join(word.capitalize() for word in table.split("_"))


def demo_rows() -> dict[str, list[dict]]:
    """Each table's rows, by its name."""
    held: dict[str, list[dict]] = {}
    for name in ("inquiries.sqlite", "pet_store.sqlite"):
        con = sqlite3.connect(f"file:{_FILES / name}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        for (table,) in con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall():
            held[table] = [dict(row) for row in con.execute(f'SELECT * FROM "{table}"')]
        con.close()
    held["animal_breeds"] = shelter._BREEDS
    held["assignments"] = shelter._ASSIGNMENTS
    held["employees"] = shelter._EMPLOYEES
    # The two views the demo's model declares that its relationships join.
    held["dim_pet"] = held["pets"]
    asked = Counter(row["pet_id"] for row in held["inquiries"])
    held["fact_pet_inquiries"] = [{"pet_id": p, "id": n} for p, n in asked.items()]
    return held


#: Each table's key, where it is not ``id``.
_KEYS = {"animal_breeds": "name", "fact_pet_inquiries": "pet_id"}


def _node(table: str, row: dict) -> Node:
    return label(table), row[_KEYS.get(table, "id")]


def _declared(rows: dict[str, list[dict]]) -> list[Edge]:
    """The edges of the relationships the configuration declares. One that touches a table read by
    arguments (the pet store API's) is no part of a walk: it holds no rows to walk."""
    edges: dict[tuple, Edge] = {}
    for rel in yaml.safe_load(_CONFIG.read_text())["relationships"]:
        ends = [(rel[f"{e}_table_id"], rel[f"{e}_column"]) for e in ("source", "target")]
        if not all(table in rows for table, _ in ends):
            continue
        (source, source_column), (target, target_column) = ends
        via = rel.get("via_table")
        kind = (via, rel.get("via_type_value")) if via else tuple(sorted(ends))
        if via:
            pairs = [
                (a, b, link["id"])
                for link in rows[via]
                if rel.get("via_type_value") in (None, link.get(rel.get("via_type_column")))
                for a in rows[source]
                if a[source_column] == link[rel["via_source_column"]]
                for b in rows[target]
                if b[target_column] == link[rel["via_target_column"]]
            ]
        else:
            pairs = [
                (a, b, None)
                for a in rows[source]
                for b in rows[target]
                if a[source_column] == b[target_column]
            ]
        for a, b, link in pairs:
            near, far = _node(source, a), _node(target, b)
            # Declared from both ends, a relationship is one edge.
            name = (kind, link, frozenset((near, far)))
            edges.setdefault(name, (name, near, far))
    return list(edges.values())


def people(rows: dict[str, list[dict]]) -> dict[Node, tuple[str, str]]:
    """Each customer, vet and employee: the email that says who they are, and the name they have."""
    found = {
        _node(t, row): (row["email"], row["name"]) for t in ("users", "vets") for row in rows[t]
    }
    for row in rows["employees"]:
        name = f"{row['first_name']} {row['last_name']}"
        found[_node("employees", row)] = (row["contact"]["email"], name)
    return found


def _alike(a: str, b: str) -> float:
    """The share of the longer of two names that is the same, by their Levenshtein distance."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return 1 - row[-1] / max(len(a), len(b))


def suggested(known: dict[Node, tuple[str, str]]) -> dict[Node, str]:
    """Each vet or employee whose email is nobody else's and whose name is near another person's
    (the demo's ``fuzzy_threshold`` and ``blocking_keys``: 0.7, within a last name): that person. It
    is a candidate of that person's record beside its own, and merged with none (REQ-2475). A
    customer's row has none: the store knows its customers by email, and a candidate is a name's."""
    near: dict[Node, str] = {}
    held = Counter(email for email, _ in known.values())
    for node, (email, name) in known.items():
        if node[0] == label("users") or held[email] > 1:
            continue
        for other, named in known.values():
            a, b = name.lower(), named.lower()
            if other != email and a.split()[-1] == b.split()[-1] and _alike(a, b) >= 0.7:
                near[node] = other
    return near


def _of_entities(rows: dict[str, list[dict]]) -> list[Edge]:
    """The edges the two entities generate. A person is the rows that hold one email; a pet is one
    row."""
    known = people(rows)
    email_of = {node: email for node, (email, _) in known.items()}
    candidates = suggested(known)
    found: list[Edge] = []
    for entity, records in (
        ("party", email_of),
        ("pet", {_node("pets", row): row["id"] for row in rows["pets"]}),
    ):
        # Both entities' records are labels of the domain of entities: Party and Pet.
        for record in set(records.values()):
            golden = (label(f"{entity}_golden"), record)
            found.append(((entity, "golden", record), (label(entity), record), golden))
        for node, record in records.items():
            for of in {record, candidates.get(node, record)}:
                for kind in (entity, f"{entity}_golden"):
                    found.append(((kind, node, of), node, (label(kind), of)))
    # A customer or a vet, and an employee, who are one person.
    for near, email in email_of.items():
        for far, other in email_of.items():
            if email == other and near[0] != "Employees" and far[0] == "Employees":
                found.append((("party", "pair", near, far), near, far))

    def person(table: str, key: int) -> Node:
        return "Party", email_of[label(table), key]

    found += [
        ((t, "stated", r["id"]), person("users", r["user_id"]), ("Pet", r["pet_id"]))
        for t in ("inquiries", "adoptions")
        for r in rows[t]
    ]
    found += [
        (("pet_visits", "stated", v["id"]), ("Pet", v["pet_id"]), person("vets", v["vet_id"]))
        for v in rows["pet_visits"]
    ]
    found += [
        (
            ("pet_companions", "stated", c["id"]),
            ("Pet", c["pet_id"]),
            ("Pet", c["companion_pet_id"]),
        )
        for c in rows["pet_companions"]
    ]
    return found


def paths(start: str, end: str, most: int) -> list[list[Node]]:
    """The nodes of each path of one to ``most`` relationships, taken either way and none twice,
    from a node labelled ``start`` to one labelled ``end``."""
    rows = demo_rows()
    edges = [*_declared(rows), *_of_entities(rows)]
    assert len({name for name, _, _ in edges}) == len(edges)
    beside: dict[Node, list[tuple[int, Node]]] = defaultdict(list)
    for i, (_, near, far) in enumerate(edges):
        beside[near].append((i, far))
        if near != far:
            beside[far].append((i, near))
    found: list[list[Node]] = []

    def go(nodes: list[Node], taken: frozenset[int]) -> None:
        if taken and nodes[-1][0] == end:
            found.append(nodes)
        if len(taken) < most:
            for i, node in beside[nodes[-1]]:
                if i not in taken:
                    go([*nodes, node], taken | {i})

    for node in [n for n in beside if n[0] == start]:
        go([node], frozenset())
    return found


def nodes_by_label(walked: list[list[Node]]) -> Counter[str]:
    """How many nodes of each label ``walked`` passes through."""
    return Counter(name for name, _ in {node for path in walked for node in path})


#: The paths of one to five relationships between an inquiry and an employee, and the nodes on them.
INQUIRY_TO_EMPLOYEE_PATHS = 1676
INQUIRY_TO_EMPLOYEE_NODES = {
    "Inquiries": 30,
    "Users": 13,
    "Pets": 7,
    "AnimalBreeds": 6,
    "Assignments": 14,
    "Employees": 12,
    "Vets": 2,
    "Playgroups": 1,
    "Party": 8,
    "PartyGolden": 3,
    "Pet": 7,
    "PetGolden": 3,
}
