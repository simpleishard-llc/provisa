# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3e9a41-2c6b-4f58-b0e1-94a8c5d2f736
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404 (amended 2026-12-17, POSTGRES_FDW FETCH SIZE): every postgres_fdw foreign server the
PostgreSQL engine makes fetches the rows the operator setting ``engine.pg_fdw_fetch_size`` states a
round trip. A server made before, or with another size, is altered when it is attached; a server of
another wrapper is left alone; a value the setting refuses is refused by name before anything
changes."""

# Requirements: REQ-2404, REQ-1913

from __future__ import annotations

import types
from typing import Any

import pytest

import provisa.api.app  # noqa: F401 - imported before a test narrows process state
from provisa.api.admin import settings_catalog_router as catalog
from provisa.api.errors import ApiError
from provisa.core import deployment_settings, settings_registry
from provisa.core.settings_registry import SettingInvalid
from provisa.federation.file_locks import ReadersWriterGate
from provisa.federation.pg_runtime import PgFederationRuntime
from tests.role_state import RoleState

KEY = "engine.pg_fdw_fetch_size"
ENV = "PROVISA_ENGINE_PG_FDW_FETCH_SIZE"
SERVER = "fdw_src_1"
CREATE = (
    f'CREATE SERVER IF NOT EXISTS "{SERVER}" FOREIGN DATA WRAPPER postgres_fdw '
    "OPTIONS (host 'db.internal', port '5432', dbname 'shop')"
)


@pytest.fixture
def plane(monkeypatch, control_plane):
    """The real declarations on a fresh control plane; no environment or config states the
    fetch size."""
    for s in settings_registry.all_settings():
        if s.env:
            monkeypatch.delenv(s.env, raising=False)
    monkeypatch.delenv(settings_registry.IGNORE_STORED_ENV, raising=False)
    monkeypatch.setattr(settings_registry, "_config", {})
    monkeypatch.setattr(settings_registry, "_frozen", None)
    db = control_plane.platform
    monkeypatch.setattr(deployment_settings, "_held", None)
    monkeypatch.setattr(deployment_settings, "_db", db)
    monkeypatch.setattr("provisa.api.app.state", RoleState(admin_db=db, roles={}), raising=False)
    yield db


class _Cur:
    """A cursor that records each statement and answers the catalog reads the attach makes: the
    server ``SERVER`` is of ``wrapper`` and holds ``options``."""

    connection = types.SimpleNamespace(autocommit=True)

    def __init__(self, wrapper: str = "postgres_fdw", options: tuple[str, ...] = ()) -> None:
        self.log: list[str] = []
        self._wrapper = wrapper
        self._options = list(options) or None

    def execute(self, sql: Any, params: Any = None) -> None:
        self.log.append(sql if isinstance(sql, str) else repr(sql))

    def fetchone(self):
        last = self.log[-1]
        if "pg_foreign_data_wrapper" in last:
            return (self._wrapper, self._options)
        if "srvoptions FROM pg_foreign_server" in last:
            return (["updatable=false"],)
        if "umoptions" in last:
            return (["user=u"],)
        return None  # obj_description: the server is not there yet

    def altered(self) -> list[str]:
        return [s for s in self.log if s.startswith("ALTER SERVER")]


def _runtime(cur: _Cur) -> PgFederationRuntime:
    rt = PgFederationRuntime.__new__(PgFederationRuntime)
    rt._con = types.SimpleNamespace(cursor=lambda: cur)  # type: ignore[assignment]
    rt._servers = {}
    rt._region_imports = {}
    rt._attach_gate = ReadersWriterGate()  # as __init__ sets it
    rt.ensure_materialize_attached = lambda: "engine"  # type: ignore[method-assign]
    return rt


def _source() -> Any:
    return types.SimpleNamespace(
        id="src-1",
        catalog="src_1",
        type="postgresql",
        host="db.internal",
        port=5432,
        database="shop",
        username="reader",
        password="pw",
        federation_hints={},
    )


def _attach(cur: _Cur) -> None:
    _runtime(cur)._ensure_server(cur, {"server": SERVER}, _source(), [CREATE])


def _store(db, value: int) -> None:
    settings_registry.store(db, {KEY: value}, updated_by="t")


def test_the_setting_is_an_engine_setting_with_the_measured_default():
    s = settings_registry.setting(KEY)
    assert (s.card, s.type, s.effect, s.env, s.min) == ("engine", "int", "restart", ENV, 1)
    # measured 2026-12-17 (demo/named/perf/bench/results/engines-2026-12-17.md)
    assert settings_registry.parse_default(s) == 10000


def test_a_new_postgres_fdw_server_carries_the_fetch_size_the_setting_states(plane):
    _store(plane, 5000)
    cur = _Cur(options=("host=db.internal", "port=5432", "dbname=shop"))
    _attach(cur)
    assert cur.altered() == [f"ALTER SERVER \"{SERVER}\" OPTIONS (ADD fetch_size '5000')"]
    assert cur.log.index(CREATE) < cur.log.index(cur.altered()[0])


def test_with_nothing_stated_the_server_carries_the_declared_default(plane):
    cur = _Cur(options=("host=db.internal",))
    _attach(cur)
    default = settings_registry.parse_default(settings_registry.setting(KEY))
    assert cur.altered() == [f"ALTER SERVER \"{SERVER}\" OPTIONS (ADD fetch_size '{default}')"]


def test_an_existing_server_with_another_fetch_size_is_altered(plane):
    _store(plane, 20000)
    cur = _Cur(options=("host=db.internal", "fetch_size=100"))
    _attach(cur)
    assert cur.altered() == [f"ALTER SERVER \"{SERVER}\" OPTIONS (SET fetch_size '20000')"]


def test_a_server_already_at_the_fetch_size_is_not_altered(plane):
    _store(plane, 20000)
    cur = _Cur(options=("host=db.internal", "fetch_size=20000"))
    _attach(cur)
    assert cur.altered() == []


def test_a_server_of_another_wrapper_is_left_alone(plane):
    _store(plane, 20000)
    cur = _Cur(wrapper="file_fdw")
    _attach(cur)
    assert cur.altered() == []


def test_a_region_import_server_carries_the_fetch_size(plane):
    _store(plane, 7000)
    cur = _Cur(options=("updatable=false", "host=h", "port=5432", "dbname=db"))
    _runtime(cur).attach_region_table("eu", "postgresql://u:p@h:5432/db", "public", "orders")
    server = PgFederationRuntime._region_server("eu")
    assert cur.altered() == [f"ALTER SERVER \"{server}\" OPTIONS (ADD fetch_size '7000')"]


async def test_the_settings_api_refuses_a_fetch_size_below_one_naming_it(plane, monkeypatch):
    import provisa.api.admin.capabilities as capmod

    monkeypatch.setattr(
        capmod, "_resolved_capabilities", lambda identity, state: {"platform_settings", "cross_org"}
    )

    async def _json():
        return {"values": {KEY: 0}}

    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=types.SimpleNamespace(user_id="alice", roles=[])),
        json=_json,
    )
    with pytest.raises(ApiError) as err:
        await catalog.put_catalog(request)
    assert (err.value.status_code, err.value.code) == (400, "settings.invalid_value")
    assert err.value.params["field"] == KEY
    assert err.value.params["reason"] == "below_min"
    assert deployment_settings.get(KEY) is None  # nothing stored


@pytest.mark.parametrize(("raw", "reason"), [("0", "below_min"), ("many", "not_a_number")])
def test_a_refused_value_stops_the_attach_by_name_before_any_change(
    plane, monkeypatch, raw, reason
):
    monkeypatch.setenv(ENV, raw)
    cur = _Cur()
    with pytest.raises(SettingInvalid) as err:
        _attach(cur)
    assert (err.value.key, err.value.reason) == (KEY, reason)
    assert cur.log == []  # no lock taken, no server made or altered
