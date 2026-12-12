# Copyright (c) 2026 Kenneth Stott
# Canary: 4218b208-b079-4058-a775-51a89a148ba3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1915: each build of a replica in BigQuery fills a build table of its own name, and drops the
build tables a dead build of the same replica left.

The service here answers as BigQuery did in warehouse run 48960940263: its Storage Write API says
"not found" for a table created under a name that was dropped, and does not stop saying it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot
import sqlglot.expressions as exp
from google.api_core.exceptions import NotFound
from google.cloud.bigquery_storage_v1.exceptions import StreamClosedError

from provisa.federation import replica_target_warehouse as rtw
from provisa.federation.replica_address import replica_schema
from provisa.federation.replica_target_warehouse import BigQueryStoreTarget

DATASET = replica_schema("o1")
TABLE = "src__public__orders"


class _BigQuery:
    """One dataset: the tables standing in it, and the names the write API knew and lost."""

    def __init__(self) -> None:
        self.tables: set[str] = set()
        self.dropped: set[str] = set()
        self.opened: list[str] = []
        self._credentials = object()

    # -- the query and catalog API

    def create_dataset(self, dataset, exists_ok):
        assert exists_ok and dataset.dataset_id == DATASET

    def list_tables(self, dataset):
        assert dataset == f"p.{DATASET}"
        return [SimpleNamespace(table_id=name) for name in sorted(self.tables)]

    def query(self, sql):
        statement = sqlglot.parse_one(sql, dialect="bigquery")
        if isinstance(statement, exp.Create):
            self.tables.add(statement.find(exp.Table).name)
        elif isinstance(statement, exp.Drop):
            name = statement.find(exp.Table).name
            if name in self.tables:
                self.tables.remove(name)
                self.dropped.add(name)
        else:
            assert isinstance(statement, exp.Merge)
            assert {t.name for t in statement.find_all(exp.Table)} <= self.tables
        return SimpleNamespace(result=lambda: None)

    # -- the Storage Write API

    def write_client(self, credentials):
        assert credentials is self._credentials
        return SimpleNamespace(
            table_path=lambda project, dataset, table: f"{project}/{dataset}/{table}",
            create_write_stream=self._open,
            finalize_write_stream=lambda name: None,
            batch_commit_write_streams=lambda request: SimpleNamespace(stream_errors=[]),
            transport=SimpleNamespace(close=lambda: None),
        )

    def _open(self, *, parent, write_stream):
        name = parent.rsplit("/", 1)[1]
        if name not in self.tables or name in self.dropped:
            raise NotFound("Requested entity was not found.")
        self.opened.append(name)
        return SimpleNamespace(name=f"{parent}/streams/s")


class _Stream:
    """The client's append stream: it connects at its first send, and closing one that is not
    connected is an error."""

    def __init__(self, client, template) -> None:
        self.is_active = False

    def send(self, request):
        self.is_active = True
        return SimpleNamespace(result=lambda: None)

    def close(self) -> None:
        if not self.is_active:
            raise StreamClosedError("Cannot close again when the connection is already closed.")
        self.is_active = False


@pytest.fixture
def service(monkeypatch):
    from google.cloud import bigquery_storage_v1
    from google.cloud.bigquery_storage_v1 import writer

    found = _BigQuery()
    monkeypatch.setattr(bigquery_storage_v1, "BigQueryWriteClient", found.write_client)
    monkeypatch.setattr(writer, "AppendRowsStream", _Stream)
    monkeypatch.setattr(rtw, "_STREAM_OPEN_SECONDS", 0.0)  # this service never changes its answer
    return found


def _target(service: _BigQuery, table: str = TABLE) -> BigQueryStoreTarget:
    return BigQueryStoreTarget(
        service,
        project="p",
        dataset=DATASET,
        table=table,
        columns=[("id", "integer"), ("ratio", "numeric(20,5)")],
        pk_columns=["id"],
    )


@pytest.mark.asyncio
async def test_a_rebuild_never_creates_a_name_the_write_api_has_seen_dropped(service):
    for _ in range(3):
        target = _target(service)
        await target.begin()
        await target.write(None, [{"id": 1, "ratio": "0.12345"}])
        await target.swap()
        assert service.tables == {TABLE}  # its build table went with the swap
    assert len(set(service.opened)) == 3


@pytest.mark.asyncio
async def test_a_source_with_no_rows_builds_an_empty_replica(service):
    target = _target(service)
    await target.begin()
    await target.swap()
    assert service.tables == {TABLE}


@pytest.mark.asyncio
async def test_a_build_drops_what_a_dead_build_of_its_replica_left_and_no_other_table(service):
    dead, other = _target(service), _target(service, "src__public__orders_2")
    await dead.begin()  # and never ends
    await other.begin()  # another replica's build, running
    service.tables.add(TABLE)

    target = _target(service)
    await target.begin()
    assert service.tables == {TABLE, target._build, other._build}
    await target.abort()
    assert service.tables == {TABLE, other._build}


@pytest.mark.asyncio
async def test_a_dropped_replica_takes_the_build_tables_left_beside_it(service):
    dead, other = _target(service), _target(service, "src__public__orders_2")
    await dead.begin()
    await other.begin()
    service.tables.add(TABLE)

    await _target(service).drop()
    assert service.tables == {other._build}
