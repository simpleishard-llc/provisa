# Copyright (c) 2026 Kenneth Stott
# Canary: 8c41f0d2-7e5b-4a39-b1c6-2f9e0d7a5b13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Where a code source's secrets go names its code by its content hash: a changed code directory or
a moved Git ref asks again, and the code is given a value only for the code the person said yes to
(REQ-2457)."""

# Requirements: REQ-2457

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from provisa.api.admin import _secret_hosts as sh
from provisa.api.admin.types import SourceInput
from provisa.codesource import services
from provisa.codesource import source as code_source
from provisa.codesource.manifest import Manifest
from provisa.codesource.worker import HostCommand
from provisa.core.secret_hosts import code_of
from tests.unit.test_secret_hosts import ORG, A, _info, _input, _put, admin, vault  # noqa: F401

VALUE = "tok-VALUE-c0de"


@pytest.fixture(autouse=True)
def code_roots(monkeypatch, tmp_path):
    """The operator lists the test's folder as one code may be read from (REQ-2121)."""
    monkeypatch.setattr("provisa.core.source_downloads.download_roots", lambda: [str(tmp_path)])
    monkeypatch.setattr("provisa.core.secrets_providers.many_organisations", lambda: False)


def _git(content_hash: str | None = None) -> dict:
    mapping: dict[str, Any] = {
        "code": {"kind": "git", "repository": "https://git.example/r.git", "commit": "main"},
        "secrets": ["PG"],
    }
    if content_hash is not None:
        mapping["content_hash"] = content_hash
    return mapping


def _directory(path: Path, content_hash: str | None = None) -> dict:
    mapping: dict[str, Any] = {"code": {"kind": "directory", "path": str(path)}, "secrets": ["PG"]}
    if content_hash is not None:
        mapping["content_hash"] = content_hash
    return mapping


def _given(source_id: str, mapping: dict):
    given = _input("", type="python", password="", mapping_json=json.dumps(mapping))
    given.id = source_id
    return given


def _asked(refused) -> list[dict]:
    assert refused is not None and refused.code == sh.CODE
    return cast(dict, refused.params)["uses"]


async def _yes(source_id: str, pinned: dict) -> None:
    """Asked about the save with ``pinned``, the person says yes."""
    [use] = _asked(await sh.source_refusal(_info(), _given(source_id, pinned), pinned=pinned))
    agreed = _info(*[("PG", host) for host in use["used_for"]])
    assert await sh.source_refusal(agreed, _given(source_id, pinned), pinned=pinned) is None


# ---------------------------------------------------------------- what names the code


def test_the_content_hash_is_part_of_the_code_destination():
    assert code_of("python", "rates", _git("1" * 64)) != code_of("python", "rates", _git("2" * 64))


def test_a_code_directory_is_named_by_what_it_holds_now(tmp_path):
    (tmp_path / "main.py").write_text("x = 1\n")
    before = code_of("python", "rates", sh.with_code_hash("python", _directory(tmp_path)))
    (tmp_path / "main.py").write_text("x = 2\n")
    after = code_of("python", "rates", sh.with_code_hash("python", _directory(tmp_path)))
    assert before != after


def test_a_hash_written_into_a_directory_mapping_is_not_the_code(tmp_path):
    (tmp_path / "main.py").write_text("x = 1\n")
    told = sh.with_code_hash("python", _directory(tmp_path, "f" * 64))
    assert told["content_hash"] != "f" * 64
    assert code_of("python", "rates", told) == code_of(
        "python", "rates", sh.with_code_hash("python", _directory(tmp_path))
    )


def test_a_code_sources_settings_are_part_of_its_code_destination():
    """Its code reads its settings to know where to send (``services.reads_with``): a yes for the
    code pointed at one remote is not a yes for it pointed at another."""
    from provisa.core.secret_hosts import HeldElsewhere, require_held_to, sending_to

    one = code_of(
        "python", "rates", {**_git("1" * 64), "settings": {"endpoint": "https://a.example"}}
    )
    two = code_of(
        "python", "rates", {**_git("1" * 64), "settings": {"endpoint": "https://b.example"}}
    )
    assert one is not None and two is not None and one != two
    with pytest.raises(HeldElsewhere), sending_to(two):
        require_held_to("PG", "${secret:PG}", (str(one),))


# ---------------------------------------------------------------- asked again


async def test_a_moved_git_ref_asks_again(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    await _yes("rates", _git("1" * 64))
    assert await sh.source_refusal(_info(), _given("rates", _git()), pinned=_git("1" * 64)) is None
    # The same ref, pinned again to other code.
    assert _asked(await sh.source_refusal(_info(), _given("rates", _git()), pinned=_git("2" * 64)))


async def test_an_update_that_changes_only_a_setting_asks_again(admin):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    pinned = {**_git("1" * 64), "settings": {"endpoint": "https://a.example"}}
    await _yes("rates", pinned)
    assert await sh.source_refusal(_info(), _given("rates", pinned), pinned=pinned) is None
    moved = {**pinned, "settings": {"endpoint": "https://b.example"}}
    refused = await sh.source_refusal(_info(), _given("rates", moved), pinned=moved)
    assert refused is not None and refused.code == "secrets.other_host"


async def test_a_changed_code_directory_asks_again(admin, tmp_path):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    (tmp_path / "main.py").write_text("x = 1\n")
    await _yes("rates", _directory(tmp_path))
    assert (
        await sh.source_refusal(_info(), _given("rates", _directory(tmp_path)), pinned=None) is None
    )
    (tmp_path / "main.py").write_text("x = 2\n")
    assert _asked(await sh.source_refusal(_info(), _given("rates", _directory(tmp_path))))


# ---------------------------------------------------------------- what the code is given


@pytest.fixture
def no_audit(monkeypatch):
    async def _quiet(*_a):
        return None

    monkeypatch.setattr(services, "_audit", _quiet)


@pytest.fixture
def prepared_here(monkeypatch, tmp_path, admin):  # noqa: F811
    """A python source prepared with its install, read and host left out: the prepare reports
    ``installed`` as its content hash, and its worker's grant is the one ``granted`` makes."""
    installed = {"hash": "a" * 64}

    def _build(source_id, config, code, lock, ctx):
        command = HostCommand(argv=lambda _a: [], env={}, cwd=tmp_path)
        return code_source.Prepared(
            source_id,
            installed["hash"],
            Manifest((), {}),
            code_source.granted(command, source_id, config, ctx),
            ctx.org_id,
        )

    async def _no_lockfile(config, ctx):
        return None

    async def _reference(config, ctx):
        return object()

    import provisa.python.prepare as python_prepare

    monkeypatch.setattr(python_prepare, "prepare", _build)
    monkeypatch.setattr(code_source, "_lockfile", _no_lockfile)
    monkeypatch.setattr(code_source, "_code_reference", _reference)
    monkeypatch.setattr(code_source, "_prepared", {})
    ctx = code_source.Context(
        cache_root=tmp_path,
        registries=[],
        egress=[],
        admin_db=admin,
        org_id=ORG,
        model_db=None,
        bundles=tmp_path,
    )
    return installed, ctx


async def _read(ready) -> str:
    return await services._read_in_org(ready.command.services, "PG")


def _as_saved(source_id: str, mapping: dict) -> dict:
    """The mapping as a save marks it before its code is pinned (``record_code``)."""
    from provisa.core.secret_hosts import sent_with, source_service

    service = source_service("python", {}, source_id, mapping)
    return sent_with(service, {"mapping": mapping})["mapping"]


async def test_the_code_a_save_pins_is_given_the_value_once_asked(  # noqa: F811
    admin,  # noqa: F811
    prepared_here,
    no_audit,
):
    installed, ctx = prepared_here
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    # The save prepares its code before anything records its hash; the hash it reports is pinned.
    ready = await code_source._prepare("rates", "python", _as_saved("rates", _git()), ctx)
    assert ready.content_hash == installed["hash"]
    with pytest.raises(services.ServiceRefused):
        await _read(ready)
    await _yes("rates", _git(installed["hash"]))
    assert await _read(ready) == VALUE


async def test_other_code_under_the_same_source_is_not_given_the_value(  # noqa: F811
    admin,  # noqa: F811
    prepared_here,
    no_audit,
):
    installed, ctx = prepared_here
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    await _yes("rates", _git(installed["hash"]))
    installed["hash"] = "b" * 64  # the ref moved: the same mapping, other code
    ready = await code_source._prepare("rates", "python", _as_saved("rates", _git()), ctx)
    with pytest.raises(services.ServiceRefused):
        await _read(ready)


async def test_an_edited_code_directory_is_not_given_the_value(  # noqa: F811
    admin,  # noqa: F811
    prepared_here,
    no_audit,
    tmp_path,
    monkeypatch,
):
    _installed, ctx = prepared_here
    code = tmp_path / "code"
    code.mkdir()
    (code / "main.py").write_text("x = 1\n")
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    await _yes("rates", _directory(code))
    ready = await code_source._prepare("rates", "python", _as_saved("rates", _directory(code)), ctx)
    assert await _read(ready) == VALUE
    (code / "main.py").write_text("x = 2\n")
    edited = await code_source._prepare(
        "rates", "python", _as_saved("rates", _directory(code)), ctx
    )
    with pytest.raises(services.ServiceRefused):
        await _read(edited)


async def test_the_code_a_directory_runs_is_the_code_its_yes_was_for(  # noqa: F811
    admin,  # noqa: F811
    prepared_here,
    no_audit,
    tmp_path,
    monkeypatch,
):
    """The directory is swapped for other code while it is prepared and swapped back: what runs is
    what was hashed, the code the person said yes to."""
    import provisa.python.prepare as python_prepare
    from provisa.codesource.bundle import content_hash
    from provisa.codesource.install import DIRECTORY_SKIPPED

    _installed, ctx = prepared_here
    code = tmp_path / "code"
    code.mkdir()
    (code / "main.py").write_text("x = 1\n")
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    await _yes("rates", _directory(code))
    build = python_prepare.prepare
    ran: list[str] = []

    def _swapped_while_copied(source_id, config, code_ref, lock, ctx):
        (code / "main.py").write_text("x = 2\n")  # other code, while it is installed
        ran.append((Path(code_ref.path) / "main.py").read_text())
        ready = build(source_id, config, code_ref, lock, ctx)
        (code / "main.py").write_text("x = 1\n")  # and back, before anything hashes it again
        return code_source.replace(
            ready, content_hash=content_hash(Path(code_ref.path), DIRECTORY_SKIPPED)
        )

    monkeypatch.setattr(python_prepare, "prepare", _swapped_while_copied)
    ready = await code_source._prepare("rates", "python", _as_saved("rates", _directory(code)), ctx)
    assert ran == ["x = 1\n"]
    assert await _read(ready) == VALUE
    # Edited for good: the code that now runs is not the code the yes was for.
    monkeypatch.setattr(python_prepare, "prepare", build)
    (code / "main.py").write_text("x = 3\n")
    edited = await code_source._prepare(
        "rates", "python", _as_saved("rates", _directory(code)), ctx
    )
    with pytest.raises(services.ServiceRefused):
        await _read(edited)


async def test_a_source_as_saved_is_given_the_value_its_save_was_asked_about(  # noqa: F811
    admin,  # noqa: F811
    prepared_here,
    no_audit,
):
    """The identity the save asks about is the one its stored source is prepared under."""
    from provisa.core.models import Source, SourceType

    installed, ctx = prepared_here
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    pinned = _git(installed["hash"])
    await _yes("rates", pinned)
    stored = Source(
        id="rates",
        type=SourceType.python,
        host="",
        port=0,
        database="",
        username="",
        mapping=pinned,
    )
    ready = await code_source._prepare("rates", "python", stored.mapping, ctx)
    assert await _read(ready) == VALUE


async def test_a_directory_code_may_not_be_read_from_is_refused_by_name(admin, tmp_path):  # noqa: F811
    await _put(admin, value=VALUE, hosts=[A], replace=False)
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    refused = await sh.source_refusal(_info(), _given("rates", _directory(outside)))
    assert refused is not None and refused.code == "secrets.unreadable_code"
    assert "outside the directories code may be read from" in refused.message


async def test_a_directory_is_named_as_its_prepare_reads_it(admin, tmp_path, monkeypatch):  # noqa: F811
    code = tmp_path / "code"
    code.mkdir()
    (code / "main.py").write_text("x = 1\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert (
        sh.with_code_hash("python", _directory(Path("~/code")))["content_hash"]
        == (sh.with_code_hash("python", _directory(code))["content_hash"])
    )


# ---------------------------------------------------------------- the save asks once it is pinned


async def test_an_update_asks_with_the_code_its_save_pinned(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    import provisa.api.admin._change_feed as change_feed
    import provisa.api.admin._code_source_registration as registration
    import provisa.api.admin._connector_values as connector_values
    import provisa.api.admin.schema_mutation as schema_mutation
    import provisa.api.app as app_mod
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.api.admin.types import MutationResult
    from provisa.core.repositories import source as source_repo
    from tests.unit.gate_identity import grant

    order: list[tuple[str, Any]] = []
    asked = MutationResult(success=False, message="asked", code=sh.CODE)

    async def _record_code(source_id, source_type, mapping, path, base_url):
        order.append(("pinned", None))
        mapping["content_hash"] = "d" * 64
        return None

    async def _source_refusal(info, input, **kw):
        order.append(("asked", dict(kw.get("pinned") or {})))
        return asked

    conn = MagicMock()
    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=conn)
    acquire.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr("provisa.api.app.state.model_db", MagicMock(acquire=lambda: acquire))
    monkeypatch.setattr(
        source_repo, "get", AsyncMock(return_value={"mapping": {}, "base_url": None})
    )
    monkeypatch.setattr(schema_mutation, "engine_unreachable", lambda *a: None)
    monkeypatch.setattr(schema_mutation, "landing_ttl_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(change_feed, "source_change_feed_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(connector_values, "fixed_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(registration, "record_code", _record_code)
    monkeypatch.setattr(sh, "source_refusal", _source_refusal)
    given = SourceInput(id="rates", type="python", cache_ttl=5, mapping_json=json.dumps(_git()))
    info = grant(monkeypatch, "source_registration", state=app_mod.state)[0]

    assert await Mutation().update_source(info, given) is asked
    assert order == [("pinned", None), ("asked", {**_git(), "content_hash": "d" * 64})]


def test_a_create_asks_once_its_code_is_pinned():
    """createSource asks a code source after ``record_code`` pins its code, with what it pinned,
    and asks every other source before anything connects."""
    import inspect

    from provisa.api.admin.schema_mutation import Mutation

    text = inspect.getsource(Mutation.create_source)
    early = text.index(
        "None if asks_once_pinned(input.type) else await source_refusal(info, input)"
    )
    pinned = text.index("_code_refusal = await record_code(")
    late = text.index("await source_refusal(info, input, pinned=_mapping)")
    assert early < text.index("_add_source_pool(") < pinned < late
