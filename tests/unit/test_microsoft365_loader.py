# Copyright (c) 2026 Kenneth Stott
# Canary: 8aa538cd-a543-4c93-ba6d-498a1bf96118
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The Microsoft 365 source as the product reads it: the six canonical mail tables, offered
under one schema, fetched whole through Graph off the event loop and handed to the replica
write face with exactly the canonical columns; messages kept without a body are the build's
note. Graph is the stand-in of ``test_microsoft365_mail``."""

# Requirements: REQ-1923

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from provisa.core import canonical_mail as cm
from provisa.core.ir_arrow import arrow_schema
from provisa.core.models import SourceType
from provisa.microsoft365 import SOURCE_TYPE, loader
from tests.unit.test_microsoft365_mail import ACCOUNT, ROOT, FakeGraph, _html, _message

SOURCE = SimpleNamespace(id="m365", type=SOURCE_TYPE, mapping={})


def _table(name: str) -> SimpleNamespace:
    return SimpleNamespace(table_name=name)


@pytest.fixture
def fetch(monkeypatch):
    """The loader over a stand-in Graph: ``fetch.graph.table`` is what the mailbox holds."""
    fake = FakeGraph({})
    monkeypatch.setattr(loader, "http_send", lambda _client: fake.send)
    tokens: list[str] = []

    async def connect(source):
        assert source is SOURCE

        def token() -> str:
            tokens.append("asked")
            return "access-token"

        return loader.Reading((ACCOUNT,), token)

    made = loader.make_microsoft365_loader(connect)
    made.graph = fake
    made.tokens = tokens
    return made


def test_the_source_type_is_one_the_product_knows():
    assert SourceType(SOURCE_TYPE) is SourceType.microsoft_365
    from provisa.core.source_type_descriptor import types_with

    # read by its loader and landed: no engine reaches it
    assert SOURCE_TYPE in types_with("adapter_fetch")
    assert SOURCE_TYPE in types_with("materialize_only")


def test_it_offers_the_six_canonical_mail_tables_as_google_workspace_does():
    from provisa.google_workspace import loader as google

    assert loader.TABLES == google.TABLES
    assert loader.SCHEMA == google.SCHEMA
    assert set(loader.TABLES) <= set(cm.TABLES)


def test_a_table_it_does_not_offer_is_refused_by_name(fetch):
    with pytest.raises(loader.UnknownMailTable, match="'contacts'.*messages, message_recipients"):
        asyncio.run(fetch(SOURCE, _table("contacts")))
    assert fetch.tokens == []  # refused before the source is signed in


def test_a_table_is_fetched_whole(fetch):
    fetch.graph.table.update(
        {f"{ROOT}/messages": [[_message(1), _message(2)], [_message(3)]], **_html(1, 2, 3)}
    )
    rows = asyncio.run(fetch(SOURCE, _table("messages")))
    assert [r["id"] for r in rows] == ["m1", "m2", "m3"]
    assert list(rows[0]) == [name for name, _ in cm.ir_columns("messages")]
    assert fetch.tokens  # each call to Graph asked for the token


@pytest.mark.parametrize("table", loader.MAIL_TABLES)
def test_the_replica_is_given_exactly_the_canonical_columns(fetch, table):
    fetch.graph.table.update(
        {
            f"{ROOT}/messages": [[_message(1, hasAttachments=True)]],
            **_html(1),
            f"{ROOT}/mailFolders": [[{"id": "f-inbox", "displayName": "Inbox"}]],
            f"{ROOT}/messages/m1/attachments": [
                [{"@odata.type": "#microsoft.graph.fileAttachment", "id": "a1"}]
            ],
        }
    )
    columns = cm.ir_columns(table)
    source = fetch.replica_source(SOURCE, _table(table), columns)

    async def read():
        return [batch async for batch in source.batches(1000)]

    batches = asyncio.run(read())
    assert batches and all(batch.schema == arrow_schema(columns) for batch in batches)
    assert sum(batch.num_rows for batch in batches) >= 1
    assert source.notes() == []  # every message was read whole


def test_messages_kept_without_a_body_are_the_builds_note(fetch):
    fetch.graph.table.update({f"{ROOT}/messages": [[_message(1), _message(2)]], **_html(1)})
    columns = cm.ir_columns("messages")
    source = fetch.replica_source(SOURCE, _table("messages"), columns)
    assert source.notes() == []  # nothing read yet

    async def read():
        return sum([batch.num_rows async for batch in source.batches(1000)])

    assert asyncio.run(read()) == 2  # the row is kept
    (note,) = source.notes()
    assert note.code == "replication.unreadable_messages"
    assert note.params == {"count": 1, "ids": ["m2"], "more": 0}
    assert asyncio.run(read()) == 2  # a build begun again counts again, not twice
    assert source.notes()[0].params["count"] == 1


def test_a_refusal_by_graph_fails_the_read_and_is_not_a_shorter_table(fetch):
    from provisa.microsoft365.graph import Answer, GraphRefused

    fetch.graph.table.update({f"{ROOT}/messages": [[_message(1)]], **_html(1)})
    fetch.graph.queued = [
        Answer(403, {}, {"error": {"code": "ErrorAccessDenied", "message": "Access is denied."}})
    ]
    with pytest.raises(GraphRefused, match="ErrorAccessDenied"):
        asyncio.run(fetch(SOURCE, _table("messages")))


# ----------------------------------------------------------------------- one read, a group


def test_the_tables_that_come_from_messages_are_one_group_and_folders_is_alone(fetch):
    from provisa.microsoft365 import mail

    assert fetch.replica_group(SOURCE, _table("messages")) == mail.MESSAGE_TABLES
    assert fetch.replica_group(SOURCE, _table("threads")) == mail.MESSAGE_TABLES
    assert fetch.replica_group(SOURCE, _table("folders")) is None
    assert set(mail.MESSAGE_TABLES) | {"folders"} == set(loader.MAIL_TABLES)


def test_a_group_read_gives_each_table_its_canonical_batches_from_one_listing(fetch):
    from provisa.microsoft365 import mail

    fetch.graph.table.update(
        {
            f"{ROOT}/messages": [[_message(1, hasAttachments=True), _message(2)]],
            **_html(1),
            f"{ROOT}/messages/m1/attachments": [
                [{"@odata.type": "#microsoft.graph.fileAttachment", "id": "a1"}]
            ],
        }
    )
    tables = mail.MESSAGE_TABLES
    columns = {table: cm.ir_columns(table) for table in tables}
    source = fetch.replica_group_source(SOURCE, tables, columns)

    async def read():
        return [(table, batch) async for table, batch in source.batches(1000)]

    batches = asyncio.run(read())
    assert {table for table, _ in batches} == set(tables)
    for table, batch in batches:
        assert batch.schema == arrow_schema(columns[table]), table
    # One reading of the mailbox for all five tables: each folder's round is made once, and
    # nothing lists the mailbox's messages besides.
    rounds = [c[1] for c in fetch.graph.calls if c[1].split("?")[0].endswith("/messages/delta")]
    assert rounds and len(rounds) == len(set(rounds))
    assert not [c for c in fetch.graph.calls if c[1].split("?")[0].endswith("/messages")]
    (note,) = source.notes()
    assert note.params == {"count": 1, "ids": ["m2"], "more": 0}  # m2 has no HTML body
    asyncio.run(read())
    assert source.notes()[0].params["count"] == 1  # a read begun again counts again, not twice


# --- where a read reached is kept when its build completed, and only then ---


def _keeping(monkeypatch, table: dict):
    """A group source over a stand-in Graph whose reading keeps what it is given."""
    from provisa.microsoft365 import mail

    fake = FakeGraph(table)
    monkeypatch.setattr(loader, "http_send", lambda _client: fake.send)
    kept: list[dict] = []

    async def keep(rows):
        kept.append(rows)

    async def connect(source):
        return loader.Reading((ACCOUNT,), lambda: "access-token", keep=keep)

    made = loader.make_microsoft365_loader(connect)
    tables = mail.MESSAGE_TABLES
    source = made.replica_group_source(SOURCE, tables, {t: cm.ir_columns(t) for t in tables})
    return source, kept, fake


def test_a_completed_build_keeps_each_folders_link_and_the_mailboxs(monkeypatch):
    source, kept, _ = _keeping(
        monkeypatch, {f"{ROOT}/messages": [[_message(1), _message(2)]], **_html(1, 2)}
    )

    async def build():
        async for _table, _batch in source.batches(1000):
            pass
        assert kept == []  # the read has ended, the build is not yet recorded: nothing kept
        await source.committed()

    asyncio.run(build())
    (rows,) = kept
    # Kept under the address as the tables' account column has it (lowercased).
    links = {key: link for key, link in rows.items() if key[2] == "delta"}
    assert {account for account, _scope, _kind in links} == {ACCOUNT.lower()}
    assert {scope for _a, scope, _k in links} == {"f-inbox", ""}
    assert all("$deltatoken=" in link for link in links.values())
    # Beside them, the date the mailbox was read with (this source states none).
    assert {k: v for k, v in rows.items() if k[2] != "delta"} == {
        (ACCOUNT.lower(), loader.SINCE, "probe"): loader.ANY_AGE
    }


def test_a_read_that_did_not_end_keeps_nothing(monkeypatch):
    source, kept, fake = _keeping(monkeypatch, {f"{ROOT}/messages": [[_message(1)]], **_html(1)})

    async def build():
        async for _table, _batch in source.batches(1000):
            break  # the build stopped before the mailbox was read to its end
        await source.committed()

    asyncio.run(build())
    assert kept == []


def test_the_runner_tells_a_source_only_of_a_build_it_recorded_as_completed():
    """``committed`` rides on the outcome; a job attaches its source's."""
    from provisa.federation.data_replicator import BuildOutcome

    told: list[str] = []

    async def committed() -> None:
        told.append("kept")

    done = BuildOutcome(rows_copied=1, method="stream", committed=committed)
    assert done == BuildOutcome(rows_copied=1, method="stream")  # not part of what a build is
    assert BuildOutcome(rows_copied=1, method="stream").committed is None
    asyncio.run(done.committed())
    assert told == ["kept"]
