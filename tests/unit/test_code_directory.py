# Copyright (c) 2026 Kenneth Stott
# Canary: 524360a8-7494-416f-ab03-898646d9e7c0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A code source read from a directory on the server (REQ-2121): only under the operator's
allowed directories and, for a held organization, inside its own folder (REQ-1997); copied without what the
developer's tools make; read as it is now, so an edit is read by the next query; never pinned."""

# Requirements: REQ-2121

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.codesource import install
from provisa.codesource import source as code_source
from provisa.codesource.bundle import BundleRefused
from provisa.codesource.manifest import Manifest
from provisa.python import prepare as python_prepare

pytestmark = pytest.mark.unit


@pytest.fixture
def roots(monkeypatch, tmp_path):
    allowed = tmp_path / "allowed"
    (allowed / "rates").mkdir(parents=True)
    (allowed / "rates" / "rates.py").write_text("def rate(): return 1\n")
    monkeypatch.setattr("provisa.core.source_downloads.download_roots", lambda: [str(allowed)])
    monkeypatch.setattr("provisa.core.secrets_providers.many_organisations", lambda: False)
    return allowed


def _mapping(path) -> dict:
    return {"runtime": "python", "code": {"kind": "directory", "path": str(path)}}


def test_a_directory_under_the_allowed_ones_is_its_code_and_is_never_pinned(roots):
    config = code_source.config_of("python", {**_mapping(roots / "rates"), "content_hash": "h"})
    assert config.code == {"kind": "directory", "path": str((roots / "rates").resolve())}
    assert config.content_hash is None


@pytest.mark.parametrize(
    "where, code",
    [
        ("outside", "codesource.directory_outside_roots"),
        ("relative", "codesource.directory_relative"),
        ("missing", "codesource.directory_missing"),
    ],
)
def test_a_directory_it_may_not_read_is_refused_by_name(roots, tmp_path, where, code):
    path = {
        "outside": tmp_path,
        "relative": "rates",
        "missing": roots / "gone",
    }[where]
    with pytest.raises(BundleRefused) as refused:
        code_source.config_of("python", _mapping(path))
    assert refused.value.code == code


def test_a_held_org_on_a_server_of_many_runs_no_code_from_its_own_disk(roots, monkeypatch):
    """REQ-1997: an org that is not the deployment's own on a server of many is held: a code
    directory outside its folder is refused whatever the operator's directories allow."""
    from provisa.core.request_context import reset_current_org, set_current_org
    from provisa.security import sandbox_egress

    monkeypatch.setattr("provisa.core.secrets_providers.many_organisations", lambda: True)
    monkeypatch.setattr(sandbox_egress, "_deployment_org", lambda: "default")
    token = set_current_org("acme")
    try:
        with pytest.raises(BundleRefused) as refused:
            code_source.config_of("python", _mapping(roots / "rates"))
    finally:
        reset_current_org(token)
    assert refused.value.code == "codesource.directory_refused"


def test_its_copy_leaves_out_what_the_developers_tools_make(roots, tmp_path):
    folder = roots / "rates"
    for made in ("node_modules", ".venv", "__pycache__", ".git"):
        (folder / made).mkdir()
        (folder / made / "x").write_text("x")
    (folder / "pkg" / "__pycache__").mkdir(parents=True)
    (folder / "pkg" / "__pycache__" / "y.pyc").write_text("y")
    copied = install.fetch_directory(install.DirectoryCode(str(folder)), tmp_path / "copy")
    assert sorted(p.relative_to(copied).as_posix() for p in copied.rglob("*")) == [
        "pkg",
        "rates.py",
    ]


@pytest.mark.parametrize("target", ["absolute", "relative", "directory", "chained"])
def test_a_link_that_resolves_outside_the_code_is_refused_by_name(roots, tmp_path, target):
    """A link's text says nothing of what it reaches: a hash of the text would keep its identity
    while what a build follows it to changes."""
    from provisa.codesource.bundle import content_hash

    folder = roots / "rates"
    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n")
    if target == "absolute":
        (folder / "impl.py").symlink_to(outside)
    elif target == "relative":
        (folder / "impl.py").symlink_to("../../outside.py")
    elif target == "directory":
        (folder / "lib").symlink_to(tmp_path, target_is_directory=True)
    else:
        (folder / "inner.py").symlink_to(outside)
        (folder / "impl.py").symlink_to("inner.py")
    with pytest.raises(BundleRefused) as refused:
        content_hash(folder, install.DIRECTORY_SKIPPED)
    assert refused.value.code == "codesource.link_escapes"
    copied = install.fetch_directory(install.DirectoryCode(str(folder)), tmp_path / "copy")
    with pytest.raises(BundleRefused):
        content_hash(copied, install.DIRECTORY_SKIPPED)


def test_a_link_inside_the_code_is_hashed_as_it_was(roots):
    from provisa.codesource.bundle import content_hash

    folder = roots / "rates"
    (folder / "alias.py").symlink_to("rates.py")
    before = content_hash(folder, install.DIRECTORY_SKIPPED)
    (folder / "alias.py").unlink()
    assert content_hash(folder, install.DIRECTORY_SKIPPED) != before


async def test_an_edit_in_the_directory_is_read_by_the_next_query(roots, monkeypatch):
    built: list[str] = []

    def _build(source_id, config, code, lock, ctx):
        from provisa.codesource.bundle import content_hash

        found = content_hash(roots / "rates", install.DIRECTORY_SKIPPED)
        built.append(found)
        # A host given no services grant: it declares no secrets (code_source.granted).
        return SimpleNamespace(
            content_hash=found,
            manifest=Manifest(exports=(), types={}),
            command=SimpleNamespace(services=None),
        )

    monkeypatch.setattr(python_prepare, "prepare", _build)
    monkeypatch.setattr(code_source, "_prepared", {})
    ctx = SimpleNamespace(
        org_id="acme", admin_db=None, model_db=None, bundles=roots.parent / "bundles"
    )
    mapping = _mapping(roots / "rates")
    first = await code_source.prepare("rates", "python", mapping, ctx)
    again = await code_source.prepare("rates", "python", mapping, ctx)
    assert again is first and len(built) == 1  # unchanged: prepared once
    (roots / "rates" / "rates.py").write_text("def rate(): return 2\n")
    edited = await code_source.prepare("rates", "python", mapping, ctx)
    assert edited is not first and len(built) == 2


async def test_saving_a_directory_source_pins_no_hash(roots, monkeypatch):
    from provisa.api.admin import _code_source_registration as registration

    async def _prepare(*_args):
        return SimpleNamespace(content_hash="h-now")

    async def _context(_state):
        return None

    monkeypatch.setattr(code_source, "prepare", _prepare)
    monkeypatch.setattr(code_source, "context_for", _context)
    mapping = _mapping(roots / "rates")
    assert await registration.record_code("rates", "python", mapping, base_url=None) is None
    assert "content_hash" not in mapping
    assert registration.unpinned({"rates": {"type": "python", "mapping": mapping}}) == []
