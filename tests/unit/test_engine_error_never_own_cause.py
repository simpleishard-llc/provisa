# Copyright (c) 2026 Kenneth Stott
# Canary: c98a5482-911e-45d4-998d-e3b00faa1ca2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""An error a helper converts is raised from the original only when the helper made a new one: an
error the helper hands back unchanged is re-raised as it is, never as its own ``__cause__``. A
self-cause is a cycle that every walk of the cause chain (provisa.core.pg_error.postgres_error)
follows forever."""

from __future__ import annotations

from types import SimpleNamespace

import adbc_driver_manager
import pyarrow as pa
import pytest

import provisa.codesource.builtin as builtin
import provisa.executor.trino_flight as trf
from provisa.codesource.bundle import BundleRefused
from provisa.core import org_files
from provisa.executor.drivers import duckdb_arrow


class _Cursor:
    """An ADBC cursor whose statement fails with ``failure``."""

    def __init__(self, failure: BaseException) -> None:
        self.failure = failure
        self.closed = False

    def adbc_cancel(self) -> None:
        pass

    def execute(self, _sql: str) -> None:
        raise self.failure

    def close(self) -> None:
        self.closed = True


class _Reader:
    """A record batch reader whose next batch fails with ``failure``."""

    def __init__(self, failure: BaseException) -> None:
        self.failure = failure

    def read_next_batch(self) -> pa.RecordBatch:
        raise self.failure

    def __iter__(self):
        return self

    def __next__(self) -> pa.RecordBatch:
        raise self.failure


def _unreachable() -> adbc_driver_manager.Error:
    return adbc_driver_manager.OperationalError(
        "Failed to connect", status_code=adbc_driver_manager.AdbcStatusCode.IO
    )


def _infinity() -> pa.ArrowInvalid:
    return pa.ArrowInvalid("Value cannot be cast to timestamp: infinity")


@pytest.fixture
def failing_cursor(monkeypatch):
    def _install(failure: BaseException) -> _Cursor:
        cursor = _Cursor(failure)
        monkeypatch.setattr(trf, "_open_cursor", lambda _conn, _context, _sql: cursor)
        return cursor

    return _install


class TestTrinoFlight:
    def test_an_arrow_error_in_a_later_batch_is_raised_as_it_is(self):
        failure = _infinity()
        with pytest.raises(pa.ArrowInvalid) as raised:
            next(trf._batches(_Reader(failure)))
        assert raised.value is failure
        assert raised.value.__cause__ is not raised.value

    def test_an_adbc_error_in_a_later_batch_is_converted_from_it(self):
        failure = _unreachable()
        with pytest.raises(trf.EngineUnreachable) as raised:
            next(trf._batches(_Reader(failure)))
        assert raised.value.__cause__ is failure

    def test_a_statement_failing_with_no_engine_error_is_raised_as_it_is(self, failing_cursor):
        failure = _infinity()
        cursor = failing_cursor(failure)
        with pytest.raises(pa.ArrowInvalid) as raised:
            trf._fetch_table(None, "SELECT 1", None)
        assert raised.value is failure
        assert raised.value.__cause__ is not raised.value
        assert cursor.closed

    def test_a_statement_failing_with_an_adbc_error_is_converted_from_it(self, failing_cursor):
        failure = _unreachable()
        failing_cursor(failure)
        with pytest.raises(trf.EngineUnreachable) as raised:
            trf._fetch_table(None, "SELECT 1", None)
        assert raised.value.__cause__ is failure

    def test_a_stream_failing_with_no_engine_error_is_raised_as_it_is(self, failing_cursor):
        failure = _infinity()
        cursor = failing_cursor(failure)
        with pytest.raises(pa.ArrowInvalid) as raised:
            trf._open_reader(None, "SELECT 1", None)
        assert raised.value is failure
        assert raised.value.__cause__ is not raised.value
        assert cursor.closed

    def test_a_stream_failing_with_an_adbc_error_is_converted_from_it(self, failing_cursor):
        failure = _unreachable()
        failing_cursor(failure)
        with pytest.raises(trf.EngineUnreachable) as raised:
            trf._open_reader(None, "SELECT 1", None)
        assert raised.value.__cause__ is failure


class TestDuckDBArrow:
    def test_an_error_duckdb_has_no_exception_for_is_raised_as_it_is(self):
        failure = OSError("the reader went away")
        with pytest.raises(OSError) as raised:
            next(duckdb_arrow.answered_batches(_Reader(failure)))
        assert raised.value is failure
        assert raised.value.__cause__ is not raised.value

    def test_an_error_duckdb_names_is_converted_from_it(self):
        import duckdb

        failure = OSError("Conversion Error: Could not convert string 'x' to INT32")
        with pytest.raises(duckdb.ConversionException) as raised:
            next(duckdb_arrow.answered_batches(_Reader(failure)))
        assert raised.value.__cause__ is failure


class TestBuiltinCodeWrite:
    @pytest.fixture
    def writing(self, tmp_path, monkeypatch):
        monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
        org_files.folder("acme").mkdir(parents=True)

        def _install(failure: Exception) -> None:
            def _declared_secrets(_source_id, _auth):
                raise failure

            module = SimpleNamespace(declared_secrets=_declared_secrets)
            monkeypatch.setattr(builtin, "module_of", lambda _type: module)

        return _install

    async def _write(self) -> None:
        ctx = SimpleNamespace(org_id="acme")
        await builtin.write(  # type: ignore[arg-type]
            "pets-src", "openapi", {}, "spec.json", ctx, None, base_url=None
        )

    async def test_a_refusal_by_name_is_raised_as_it_is(self, writing):
        failure = BundleRefused(
            "credential_not_reference", "a literal credential", source="pets-src"
        )
        writing(failure)
        with pytest.raises(BundleRefused) as raised:
            await self._write()
        assert raised.value is failure
        assert raised.value.__cause__ is not raised.value

    async def test_any_other_failure_is_refused_by_name_from_it(self, writing):
        failure = OSError("disk full")
        writing(failure)
        with pytest.raises(BundleRefused) as raised:
            await self._write()
        assert raised.value.code == "codesource.builtin_unwritable"
        assert raised.value.__cause__ is failure
