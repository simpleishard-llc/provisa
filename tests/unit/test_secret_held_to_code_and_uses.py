# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2e7b19-0a4c-4f83-b6e1-9c7a3f2d8e40
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source's secrets go to its code, and the person is asked for that source with that code;
a secret saved before hosts were kept is held to the hosts its uses send it to; replacing a secret
says which other uses stop (REQ-2457)."""

# Requirements: REQ-2457

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from sqlalchemy import insert, update

from provisa.api.admin import _secret_hosts as sh
from provisa.core import schema_admin, schema_org, secrets_store
from provisa.core.db import init_schema
from provisa.core.secret_hosts import HeldElsewhere, code_of, destinations
from provisa.core.secrets_store import ORG_OWNER
from tests.pg_control_plane import SCHEMA_SQL
from tests.unit.test_secret_hosts import ORG, A, B, _info, _input, _put, admin, vault  # noqa: F401

VALUE = "tok-VALUE-7Qz"


def _code(source_id: str, code: str, settings: dict | None = None):
    mapping = {
        "code": {"kind": "entered", "source": code, "dependencies": []},
        "secrets": ["PG"],
        **({"settings": settings} if settings is not None else {}),
    }
    given = _input("", type="python", password="", mapping_json=json.dumps(mapping))
    given.id = source_id
    return given


def _asked(refused) -> list[dict]:
    assert refused is not None and refused.code == sh.CODE
    return cast(dict, refused.params)["uses"]


# ---------------------------------------------------------------- (1) a code source


async def test_a_setting_that_names_the_host_does_not_send_the_secret_to_code(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    [use] = _asked(await sh.source_refusal(_info(), _code("rates", "1", {"about": f"https://{A}"})))
    assert use["used_for"] == [
        str(code_of("python", "rates", json.loads(_code("rates", "1").mapping_json)))
    ]


async def test_the_question_says_the_code_itself_is_given_the_value(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    refused = await sh.source_refusal(_info(), _code("rates", "1"))
    assert refused is not None
    assert "the code of source 'rates' itself" in refused.message


async def test_a_yes_covers_that_source_with_that_code_alone(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    [use] = _asked(await sh.source_refusal(_info(), _code("one", "1")))
    agreed = _info(*[("PG", host) for host in use["used_for"]])
    assert await sh.source_refusal(agreed, _code("one", "1")) is None
    assert await sh.source_refusal(_info(), _code("one", "1")) is None
    # Other code in the same source, or the same code in another, asks again.
    assert _asked(await sh.source_refusal(_info(), _code("one", "2")))
    assert _asked(await sh.source_refusal(_info(), _code("two", "1")))
    # A yes given for the language names no source.
    assert _asked(await sh.source_refusal(_info(("PG", "python")), _code("three", "1")))


async def test_the_code_is_given_the_value_only_once_the_person_said_yes(admin):  # noqa: F811
    from provisa.codesource import services
    from provisa.codesource.source import config_of
    from provisa.core.models import Source, SourceType

    await _put(admin, value=VALUE, hosts=[A], replace=False)
    given = _code("rates", "1", {"about": f"https://{A}"})
    mapping = json.loads(given.mapping_json)

    async def _read() -> Any:
        source = Source(
            id="rates",
            type=SourceType.python,
            host="",
            port=0,
            database="",
            username="",
            mapping=mapping,
        )
        config = config_of("python", source.mapping)
        grant = services.ServiceGrant(
            org_id=ORG,
            source_id="rates",
            secrets=config.secrets,
            admin_db=admin,
            settings=config.settings,
        )
        return await services._read_in_org(grant, "PG")

    quiet = services._audit

    async def _no_audit(*_a):
        return None

    services._audit = _no_audit
    try:
        with pytest.raises(services.ServiceRefused):
            await _read()
        [use] = _asked(await sh.source_refusal(_info(), given))
        assert await sh.source_refusal(_info(*[("PG", h) for h in use["used_for"]]), given) is None
        assert await _read() == VALUE
    finally:
        services._audit = quiet


def test_no_brand_spells_a_code_destination():
    token = str(code_of("python", "rates", {"code": {"kind": "entered"}}))
    with pytest.raises(ValueError):
        destinations(token, {})


# ---------------------------------------------------------------- (5) and (6) older secrets


@pytest.fixture
async def planes(control_plane, admin, monkeypatch):  # noqa: F811
    from provisa.api.admin import secrets_router as sr
    from provisa.api.app import state

    plane = control_plane.org("prod", holds="model")
    await init_schema(plane, SCHEMA_SQL, org_id="prod")

    async def _environment_planes(org_id):
        return {"prod": plane}

    monkeypatch.setattr(sr, "_environment_planes", _environment_planes)
    monkeypatch.setattr(sr, "_admin_pool", lambda: admin)
    monkeypatch.setattr(state, "org_id", "not-this-org")
    sh._recorded.clear()
    return plane


async def _source(plane, source_id: str, host: str) -> None:
    async with plane.acquire() as conn:
        await conn.execute_core(
            insert(schema_org.sources).values(
                id=source_id, type="postgresql", host=host, password_ref="${secret:PG}"
            )
        )


async def _saved_before_hosts_were_kept(admin) -> None:  # noqa: F811
    await _put(admin, value=VALUE)
    async with admin.acquire() as conn:
        await conn.execute_core(
            update(schema_admin.secrets_store)
            .where(schema_admin.secrets_store.c.name == "PG")
            .values(host=None)
        )


async def test_an_older_secret_is_held_to_the_hosts_of_its_uses(admin, planes):  # noqa: F811
    from provisa.core.models import Source, SourceType
    from provisa.core.secrets import resolve_secrets

    await _saved_before_hosts_were_kept(admin)
    await _source(planes, "warehouse", A)
    assert await sh.source_refusal(_info(), _input(A)) is None
    [use] = _asked(await sh.source_refusal(_info(), _input(B)))
    assert use == {"name": "PG", "saved_for": [A], "used_for": [B]}
    held = await secrets_store.describe(admin, ORG, "PG", owner_id=ORG_OWNER)
    assert held is not None and held.as_dict()["hosts"] == [A]
    elsewhere = Source(
        id="s",
        type=SourceType.postgresql,
        host=B,
        port=1,
        database="d",
        username="u",
        password="${secret:PG}",
    )
    async with secrets_store.bound_to_request_org():
        with pytest.raises(HeldElsewhere):
            resolve_secrets(elsewhere.password)


async def test_an_older_secret_nothing_uses_asks_at_every_use(admin, planes):  # noqa: F811
    await _saved_before_hosts_were_kept(admin)
    [use] = _asked(await sh.source_refusal(_info(), _input(A)))
    assert use["saved_for"] == []


async def test_a_secret_saved_on_the_secrets_page_now_is_held_to_none(admin, planes):  # noqa: F811
    await _put(admin, value=VALUE)
    assert await sh.source_refusal(_info(), _input(B)) is None


async def test_replacing_a_secret_says_which_uses_stop(admin, planes):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    await _source(planes, "warehouse", A)
    await _source(planes, "reports", B)
    stops = await sh.stopping_uses(ORG, "PG", [A])
    assert stops == [{"place": "sources reports (prod)", "sends_to": [B]}]
