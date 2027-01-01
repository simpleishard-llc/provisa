# Copyright (c) 2026 Kenneth Stott
# Canary: a08b83c4-1ecf-47a5-9782-20c1e1f34088
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2475: the default demo's party is one person known to several systems in different roles.
Its configuration loaded into a model store and its entities built on DuckDB from its own SQLite
files and its GraphQL server's employees, as test_table_relationships_are_entity_edges builds
them."""

# Requirements: REQ-2475, REQ-2281

from __future__ import annotations

from demo.graphql_server import server as shelter
from provisa.entities.served import link_table
from tests.unit.test_table_relationships_are_entity_edges import built, demo  # noqa: F401 - fixtures

_USERS, _STAFF, _VETS = "users", "employees", "vets"


def _links(built) -> str:  # noqa: F811
    """Every domain's links of a party, each with the record's name and its row's table."""
    each = []
    for domain in ("pet-store", "shelter"):
        view = link_table(domain)
        stored = built.store.table(view.schema_name, view.table_name).sql("duckdb")
        each.append(f"SELECT * FROM {stored}")
    return (
        "(SELECT l.*, h.display_name AS shown, l.source_table AS held, l.match AS how "
        f"FROM ({' UNION ALL '.join(each)}) l JOIN {built.hubs['party']} h USING (hub_key) WHERE l.entity = 'party')"
    )


def _rows(built, name: str) -> dict[str, set[str]]:  # noqa: F811
    """The tables holding a row of the one record shown as ``name``, each with its rungs."""
    [(records,)] = built.con.execute(
        f"SELECT count(*) FROM {built.hubs['party']} WHERE display_name = ? AND NOT retired", [name]
    ).fetchall()
    assert records == 1, name
    out: dict[str, set[str]] = {}
    for table, rung in built.con.execute(
        f"SELECT held, rung FROM {_links(built)} WHERE shown = ? AND how <> 'fuzzy'",
        [name],
    ).fetchall():
        out.setdefault(table, set()).add(rung)
    return out


async def test_a_person_of_two_or_three_roles_is_one_record_matched_by_email(built):  # noqa: F811
    by_email = {"identifier"}
    assert _rows(built, "Casey Okonkwo") == {_USERS: by_email, _STAFF: by_email}
    # The vet list writes a title the customer list does not: no equal name joins the two.
    assert _rows(built, "Amara Osei") == {_USERS: by_email, _VETS: by_email}
    assert _rows(built, "Paulo Reyes") == {_USERS: by_email, _STAFF: by_email, _VETS: by_email}


async def test_most_people_hold_one_role(built):  # noqa: F811
    held = built.con.execute(
        f"SELECT shown, count(DISTINCT held) FROM {_links(built)} "
        "WHERE how <> 'fuzzy' GROUP BY hub_key, shown"
    ).fetchall()
    assert {n: c for n, c in held if c > 1} == {
        "Casey Okonkwo": 2,
        "Amara Osei": 2,
        "Paulo Reyes": 3,
    }
    assert len(held) == 25


async def test_bob_and_robert_martinez_are_the_one_pair_suggested_and_not_merged(built):  # noqa: F811
    assert _rows(built, "Bob Martinez").keys() == {_USERS}
    assert _rows(built, "Robert Martinez").keys() == {_STAFF}
    suggested = built.con.execute(
        f"SELECT DISTINCT raw_value, shown FROM {_links(built)} WHERE how = 'fuzzy'"
    ).fetchall()
    assert {frozenset(pair) for pair in suggested} == {
        frozenset({"Bob Martinez", "Robert Martinez"})
    }


async def test_no_ssn_reaches_the_view_or_a_record_of_a_party(built, demo):  # noqa: F811
    from provisa.core.schema_org import glossary_terms
    from provisa.entities.groundings import entity_attributes, entity_sources
    from sqlalchemy import select

    async with demo.acquire() as conn:
        [term] = (
            await conn.execute_core(
                select(glossary_terms.c.id).where(glossary_terms.c.name == "party")
            )
        ).fetchall()
        read = {(a["table_name"], a["column_name"]) for a in await entity_attributes(conn, term.id)}
        # The directory is a view of the roster, so it is no source beside it (REQ-2475).
        assert {s["table_name"] for s in await entity_sources(conn, "party")} == {
            _USERS,
            _STAFF,
            _VETS,
        }
    # The roster is the employee's own table, and its SSN is no source of a party.
    assert {c for t, c in read if t == _STAFF} == {
        "contact",
        "department",
        "first_name",
        "hire_date",
        "last_name",
    }
    assert not {t for t, _ in read} & {"employee", "employee_directory"}, read
    names = [
        f'"{s}"."{t}"'
        for s, t in built.con.execute(
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE NOT (table_schema = 'src' AND table_name = 'employees')"
        ).fetchall()
    ]
    assert 'src"."employee_directory' in " ".join(names)
    ssns = [e["ssn"] for e in shelter._EMPLOYEES]
    for name in names:
        held = str(built.con.execute(f"SELECT * FROM {name}").fetchall())
        assert not [n for n in ssns if n in held], name


# -- the questions the demo answers ----------------------------------------------------------------


async def test_the_demos_three_questions(built):  # noqa: F811
    from tests.unit.test_table_relationships_are_entity_edges import _named

    def holds(table: str) -> set[str]:
        return {
            n
            for (n,) in built.con.execute(
                f"SELECT DISTINCT shown FROM {_links(built)} "
                f"WHERE held = '{table}' AND how <> 'fuzzy'"
            ).fetchall()
        }

    asked = {
        n
        for (n,) in built.con.execute(
            "SELECT DISTINCT u.name FROM src.inquiries i JOIN src.users u ON u.id = i.user_id "
            "WHERE i.inquiry_type = 'adoption'"
        ).fetchall()
    }
    assert holds(_STAFF) & asked == {"Casey Okonkwo"}  # staff who asked about adopting
    assert holds(_VETS) & holds(_STAFF) == {"Paulo Reyes"}  # vets who are our own employees
    adopted = set(_named(built, "ADOPTED", "party", "pet"))
    treated = {(vet, pet) for pet, vet in _named(built, "TREATED_BY", "pet", "party")}
    assert adopted & treated == {("Paulo Reyes", "Cat 2")}  # vets who treated a pet they adopted
