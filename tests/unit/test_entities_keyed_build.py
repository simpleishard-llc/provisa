# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1e8a47-93d2-4b6f-a0e7-2f84d6b19c35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, AN ENTITY MAY BE KEYED BY ITS AUTHORITATIVE SOURCE): a keyed
entity's build, run on DuckDB as every build plan is. An inquiry has no name: its authoritative
source's key is its identity, one hub row per authoritative row with no matching step, even where
two inquiries share every other value. Another source's row joins a hub row only through an
identity relationship to the authoritative table or a name equal to an authoritative row's; an
integer key is never compared across sources."""

# Requirements: REQ-2281

from __future__ import annotations

import duckdb
import pytest
from sqlglot import exp

from provisa.entities.build import Grounding
from provisa.entities.model import KEY_ROLE, SOURCE_ROLE, Entity
from tests.helpers import hub_key_of
from tests.unit.test_entities_build import _links, _refresh


def _g(domain, table, column, role, key_space=None, **kw) -> Grounding:
    return Grounding(
        domain_id=domain,
        table_name=table,
        table_ref=exp.table_(table, quoted=True),
        column_name=column,
        role=role,
        key_space=key_space,
        **kw,
    )


INQUIRY = Entity("inquiry", kind="keyed", canonical=("inquiries.id",))

KEY = _g("store", "inquiries", "id", KEY_ROLE, key_columns=("id",))
SUBJECT = _g("store", "inquiries", "subject", "name", key_columns=("id",))


@pytest.fixture
def con():
    c = duckdb.connect()
    c.execute("CREATE TABLE inquiries (id INTEGER, subject VARCHAR)")
    c.execute("INSERT INTO inquiries VALUES (1, 'price'), (2, 'price'), (3, NULL)")
    yield c
    c.close()


def _key(con, value: str) -> str:
    del con
    return hub_key_of("inquiry", f"a|inquiries|{value}")


def _hub(con) -> list[tuple]:
    return con.execute(
        'SELECT hub_key, display_reason, retired FROM "hub_inquiry" ORDER BY hub_key'
    ).fetchall()


def test_each_authoritative_row_is_one_hub_row_keyed_by_its_key(con):
    _refresh(con, [KEY], entity=INQUIRY)
    keys = sorted(_key(con, v) for v in ("1", "2", "3"))
    # No name grounding: each hub row has no display name, and says so.
    assert _hub(con) == [(k, "no_name", False) for k in keys]
    assert _links(con, "store", entity="inquiry") == [
        ("inquiries", "id", v, _key(con, v), 1.0, "exact") for v in ("1", "2", "3")
    ]


def test_two_authoritative_rows_sharing_a_name_are_never_matched(con):
    _refresh(con, [KEY, SUBJECT], entity=INQUIRY)
    # Inquiries 1 and 2 share the subject "price", yet each is its own hub row.
    assert [h[0] for h in _hub(con)] == sorted(_key(con, v) for v in ("1", "2", "3"))
    links = _links(con, "store", entity="inquiry")
    # Each "price" is linked to its own row's hub row, exactly.
    subjects = sorted(
        (hub, score, match) for _, column, _, hub, score, match in links if column == "subject"
    )
    assert subjects == sorted([(_key(con, "1"), 1.0, "exact"), (_key(con, "2"), 1.0, "exact")])


def test_the_key_is_the_hub_rows_reference_value(con):
    _refresh(con, [KEY], entity=INQUIRY)
    values = con.execute(
        'SELECT hub_key, role, key_space, value, reference, reason FROM "values_inquiry" '
        "ORDER BY value, hub_key"
    ).fetchall()
    keys = [_key(con, v) for v in ("1", "2", "3")]
    assert values == [
        *((k, KEY_ROLE, "inquiries", v, True, "authoritative") for k, v in zip(keys, "123")),
        # The table each hub row's records came from (amended 2026-12-28).
        *((k, SOURCE_ROLE, None, "inquiries", False, None) for k in sorted(keys)),
    ]


def test_the_keys_stay_stable_and_a_deleted_row_retires_its_hub_row(con):
    _refresh(con, [KEY], entity=INQUIRY, at="2026-12-01 10:00:00")
    con.execute("DELETE FROM inquiries WHERE id = 3")
    con.execute("INSERT INTO inquiries VALUES (4, NULL)")
    _refresh(con, [KEY], entity=INQUIRY, at="2026-12-02 10:00:00")
    hub = {k: retired for k, _, retired in _hub(con)}
    assert hub == {
        _key(con, "1"): False,
        _key(con, "2"): False,
        _key(con, "3"): True,
        _key(con, "4"): False,
    }


def test_another_source_joins_through_an_identity_relationship(con):
    con.execute("CREATE TABLE replies (reply_id INTEGER, inquiry_id INTEGER, body VARCHAR)")
    con.execute("INSERT INTO replies VALUES (100, 2, 'yes'), (101, 9, 'no')")
    space = "inquiries.id"
    key = _g("store", "inquiries", "id", KEY_ROLE, key_columns=("id",), locators=(("id", space),))
    reply = _g(
        "support",
        "replies",
        "body",
        "attribute",
        "body",
        survivorship="most_complete",
        key_columns=("reply_id",),
        locators=(("inquiry_id", space),),
    )
    _refresh(con, [key, reply], entity=INQUIRY)
    # The reply's body is an attribute of inquiry 2's hub row; an attribute is never a link
    # (REQ-2281 amended 2026-12-07).
    attributes = con.execute(
        "SELECT hub_key, key_space, value FROM \"values_inquiry\" WHERE role = 'attribute'"
    ).fetchall()
    assert attributes == [(_key(con, "2"), "body", "yes")]
    assert _links(con, "support", entity="inquiry") == []
    # Reply 101 reaches no inquiry: it mints no hub row.
    assert len(_hub(con)) == 3


def test_an_equal_integer_key_of_another_source_is_never_compared(con):
    con.execute("CREATE TABLE orders (id INTEGER, label VARCHAR)")
    con.execute("INSERT INTO orders VALUES (1, 'kibble')")
    label = _g("sales", "orders", "label", "name", key_columns=("id",))
    _refresh(con, [KEY, SUBJECT, label], entity=INQUIRY)
    # Order 1 holds the key 1 as inquiry 1 does, yet it is not inquiry 1: it shares no node with
    # an authoritative row, so it is listed as unmatched.
    assert _links(con, "sales", entity="inquiry") == [
        ("orders", "label", "kibble", None, None, "unmatched"),
    ]


def test_another_source_joins_by_a_name_equal_to_an_authoritative_rows(con):
    con.execute("CREATE TABLE tickets (tid INTEGER, topic VARCHAR)")
    con.execute("INSERT INTO tickets VALUES (7, 'PRICE')")
    con.execute("UPDATE inquiries SET subject = 'availability' WHERE id = 2")
    topic = _g("support", "tickets", "topic", "name", key_columns=("tid",))
    _refresh(con, [KEY, SUBJECT, topic], entity=INQUIRY)
    [(table, column, raw, hub, score, match)] = _links(con, "support", entity="inquiry")
    assert (table, column, raw, hub, match) == ("tickets", "topic", "PRICE", _key(con, "1"), "name")
    assert 0 < score < 1


def test_rung_4_authoritative_rows_are_never_fuzzy_candidates_and_link_by_the_earliest_rung(con):
    # REQ-2281 (amended 2026-12-04): each authoritative row is resolved by its key (rung 4), so no
    # later rung sees it: two similar subjects are never fuzzy candidates of each other. A ticket
    # joined to inquiry 2 by an identity relationship (rung 1) links there, though its topic
    # equals inquiry 1's subject (rung 5).
    con.execute("UPDATE inquiries SET subject = 'price quote' WHERE id = 1")
    con.execute("UPDATE inquiries SET subject = 'price quotes' WHERE id = 2")
    con.execute("CREATE TABLE tickets (tid INTEGER, inquiry_id INTEGER, topic VARCHAR)")
    con.execute("INSERT INTO tickets VALUES (7, 2, 'PRICE QUOTE')")
    space = "inquiries.id"
    key = _g("store", "inquiries", "id", KEY_ROLE, key_columns=("id",), locators=(("id", space),))
    subject = _g("store", "inquiries", "subject", "name", key_columns=("id",))
    topic = _g(
        "support",
        "tickets",
        "topic",
        "name",
        key_columns=("tid",),
        locators=(("inquiry_id", space),),
    )
    entity = Entity("inquiry", kind="keyed", canonical=("inquiries.id",), fuzzy_threshold=0.8)
    _refresh(con, [key, subject, topic], entity=entity)
    assert [r for r in _links(con, "store", entity="inquiry") if r[5] == "fuzzy"] == []
    assert [r[3:] for r in _links(con, "support", entity="inquiry")] == [
        (_key(con, "2"), 1.0, "exact")
    ]


def test_an_authoritative_row_records_the_key_rung_naming_its_table(con):
    # REQ-2281 (amended 2026-12-04): an authoritative record is resolved by its key alone, even
    # where another authoritative row shares its name.
    _refresh(con, [KEY, SUBJECT], entity=INQUIRY)
    rungs = con.execute(
        "SELECT DISTINCT rung, rung_key_space FROM \"links_store\" WHERE entity = 'inquiry'"
    ).fetchall()
    assert rungs == [("key", "inquiries")]
