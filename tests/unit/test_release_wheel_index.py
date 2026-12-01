# Copyright (c) 2026 Kenneth Stott
# Canary: 81122060-21e1-4414-9667-4eb15c4cc66d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The provisa server's PEP 503 index over GitHub release assets (scripts/release_wheel_index.py)."""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "release_wheel_index.py"
_spec = importlib.util.spec_from_file_location("release_wheel_index", _SCRIPT)
assert _spec and _spec.loader
index = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(index)

_DL = "https://github.com/simpleishard-llc/provisa/releases/download"


def _asset(tag: str, name: str, sha: str | None = "ab" * 32) -> dict:
    return {
        "name": name,
        "browser_download_url": f"{_DL}/{tag}/{name}",
        "digest": None if sha is None else f"sha256:{sha}",
    }


def _release(
    tag: str,
    names: list[str],
    *,
    draft: bool = False,
    published_at: str = "2026-11-20T00:00:00Z",
    sha: str = "ab" * 32,
) -> dict:
    return {
        "tag_name": tag,
        "draft": draft,
        "published_at": None if draft else published_at,
        "assets": [_asset(tag, n, sha) for n in names],
    }


_W509 = "provisa-0.1.0a509-cp312-cp312-manylinux_2_28_x86_64.whl"
_W510 = "provisa-0.1.0a510-cp312-cp312-macosx_11_0_arm64.whl"
_CLIENT = "provisa_client-0.1.0a510-py3-none-any.whl"
_NOTEBOOK = "provisa_notebook-0.1.0a510-py3-none-any.whl"
_SDK = "provisa_sdk-0.1.0a510-py3-none-any.whl"
_PYSPARK = "provisa_pyspark-0.1.0a510-py3-none-any.whl"
_PG_EXT = "provisa_pg_ext-0.2.0-py3-none-any.whl"
_DUCKDB_EXT = "provisa_duckdb_ext-0.2.2-py3-none-manylinux_2_28_x86_64.whl"


@pytest.mark.parametrize(
    ("name", "normalized"),
    [
        ("provisa", "provisa"),
        ("Provisa", "provisa"),
        ("provisa_client", "provisa-client"),
        ("Provisa.Notebook", "provisa-notebook"),
        ("provisa__-.client", "provisa-client"),
    ],
)
def test_names_are_pep503_normalized(name, normalized):
    assert index.normalize(name) == normalized


def test_only_the_projects_wheels_of_published_releases_are_listed(tmp_path):
    releases = [
        _release("v0.1.0-alpha.511", ["provisa-0.1.0a511-cp312-cp312-win_amd64.whl"], draft=True),
        _release(
            "v0.1.0-alpha.510",
            [
                _W510,
                "provisa_client-0.1.0a510-py3-none-any.whl",
                "provisa_notebook-0.1.0a510-py3-none-any.whl",
                "provisa-0.1.0a510.tar.gz",
                "Provisa-0.1.0-alpha.510.dmg",
            ],
        ),
        _release("v0.1.0-alpha.509", [_W509, "Provisa-0.1.0a509-1-cp312-cp312-win_amd64.whl"]),
    ]
    listed = index.write_index(releases, tmp_path, projects=("provisa",))
    assert listed == sorted([_W509, _W510, "Provisa-0.1.0a509-1-cp312-cp312-win_amd64.whl"])
    page = (tmp_path / "simple" / "provisa" / "index.html").read_text()
    hrefs = re.findall(r'href="([^"]+)"', page)
    assert all(h.startswith(f"{_DL}/v0.1.0-alpha.5") for h in hrefs)
    assert not [h for h in hrefs if "alpha.511" in h or "client" in h or "notebook" in h]
    root = (tmp_path / "simple" / "index.html").read_text()
    assert re.findall(r'href="([^"]+)"', root) == ["provisa/"]


def test_the_client_notebook_sdk_and_pyspark_wheels_are_indexed_beside_the_server(tmp_path):
    names = [_W510, _CLIENT, _NOTEBOOK, _SDK, _PYSPARK]
    listed = index.write_index(
        [_release("v0.1.0-alpha.510", [*names, _PG_EXT, _DUCKDB_EXT])], tmp_path
    )
    assert sorted(listed) == sorted([*names, _PG_EXT, _DUCKDB_EXT])
    root = (tmp_path / "simple" / "index.html").read_text()
    assert re.findall(r'href="([^"]+)"', root) == [
        "provisa/",
        "provisa-client/",
        "provisa-notebook/",
        "provisa-duckdb-ext/",
        "provisa-pg-ext/",
        "provisa-sdk/",
        "provisa-pyspark/",
    ]
    for project, name in (
        ("provisa-client", _CLIENT),
        ("provisa-notebook", _NOTEBOOK),
        ("provisa-sdk", _SDK),
        ("provisa-pyspark", _PYSPARK),
    ):
        page = (tmp_path / "simple" / project / "index.html").read_text()
        assert name in page


def test_the_extension_wheels_are_indexed_beside_the_server(tmp_path):
    names = [_W510, _PG_EXT, _DUCKDB_EXT]
    listed = index.write_index(
        [_release("v0.1.0-alpha.510", names)],
        tmp_path,
        projects=("provisa", "provisa-pg-ext", "provisa-duckdb-ext"),
    )
    assert sorted(listed) == sorted(names)
    for project, name in (("provisa-pg-ext", _PG_EXT), ("provisa-duckdb-ext", _DUCKDB_EXT)):
        assert name in (tmp_path / "simple" / project / "index.html").read_text()


def test_every_link_carries_its_assets_sha256_fragment(tmp_path):
    sha = "0123456789abcdef" * 4
    release = _release("v0.1.0-alpha.510", [_W510], sha=sha)
    index.write_index([release], tmp_path, projects=("provisa",))
    page = (tmp_path / "simple" / "provisa" / "index.html").read_text()
    assert f'<a href="{_DL}/v0.1.0-alpha.510/{_W510}#sha256={sha}">{_W510}</a>' in page


def test_a_wheel_without_a_sha256_digest_is_refused(tmp_path):
    release = _release("v0.1.0-alpha.510", [_W510])
    release["assets"][0]["digest"] = None
    with pytest.raises(ValueError, match="no sha256 digest"):
        index.write_index([release], tmp_path)


def test_no_wheel_at_all_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no published release"):
        index.write_index([_release("v1", [_W510], draft=True)], tmp_path)


def test_a_release_missing_an_expected_project_is_refused_by_name(tmp_path):
    """REQ-2270: the index runs after a release that must carry provisa-pyspark is published,
    so a listing without its wheel is refused by name, never written without the project."""
    names = [_W510, _CLIENT, _NOTEBOOK, _PG_EXT, _DUCKDB_EXT, _SDK]
    with pytest.raises(ValueError, match="no published release carries a provisa-pyspark wheel"):
        index.write_index([_release("v0.1.0-alpha.510", names)], tmp_path)


_DUCKDB_ARM = "provisa_duckdb_ext-0.2.2-py3-none-macosx_11_0_arm64.whl"


def test_the_same_wheel_with_the_same_bytes_on_two_releases_is_one_entry_at_the_newest(tmp_path):
    """An unchanged extension version is attached to each release under one name: listed once,
    linked at the newest release's asset, whatever order the listing gives the releases."""
    releases = [
        _release("v0.1.0-alpha.511", [_DUCKDB_ARM], published_at="2026-11-23T07:22:04Z"),
        _release("v0.1.0-alpha.513", [_DUCKDB_ARM], published_at="2026-11-28T01:12:08Z"),
        _release("v0.1.0-alpha.512", [_DUCKDB_ARM], published_at="2026-11-25T12:26:42Z"),
    ]
    listed = index.write_index(releases, tmp_path, projects=("provisa-duckdb-ext",))
    assert listed == [_DUCKDB_ARM]
    page = (tmp_path / "simple" / "provisa-duckdb-ext" / "index.html").read_text()
    assert re.findall(r'href="([^"]+)"', page) == [
        f"{_DL}/v0.1.0-alpha.513/{_DUCKDB_ARM}#sha256={'ab' * 32}"
    ]
    root = (tmp_path / "simple" / "index.html").read_text()
    assert re.findall(r'href="([^"]+)"', root) == ["provisa-duckdb-ext/"]


def test_the_same_wheel_with_different_bytes_is_listed_at_the_newest_and_hides_the_older(
    tmp_path, capsys
):
    """Extension builds are not reproducible: each release's copy of one wheel name has its own
    bytes. The name is listed once at the newest release's asset, and each older copy it hides is
    printed with its release and sha256."""
    releases = [
        _release(
            "v0.1.0-alpha.511", [_DUCKDB_ARM], published_at="2026-11-23T07:22:04Z", sha="ef" * 32
        ),
        _release(
            "v0.1.0-alpha.513", [_DUCKDB_ARM], published_at="2026-11-28T01:12:08Z", sha="cd" * 32
        ),
        _release("v0.1.0-alpha.512", [_DUCKDB_ARM], published_at="2026-11-25T12:26:42Z"),
    ]
    listed = index.write_index(releases, tmp_path, projects=("provisa-duckdb-ext",))
    assert listed == [_DUCKDB_ARM]
    page = (tmp_path / "simple" / "provisa-duckdb-ext" / "index.html").read_text()
    assert re.findall(r'href="([^"]+)"', page) == [
        f"{_DL}/v0.1.0-alpha.513/{_DUCKDB_ARM}#sha256={'cd' * 32}"
    ]
    out = capsys.readouterr().out.splitlines()
    assert out == [
        f"hidden: {_DUCKDB_ARM} on v0.1.0-alpha.512 sha256={'ab' * 32} (listed at a newer release)",
        f"hidden: {_DUCKDB_ARM} on v0.1.0-alpha.511 sha256={'ef' * 32} (listed at a newer release)",
    ]


def test_main_reads_the_slurped_paginated_listing(tmp_path, capsys):
    pages = [
        [
            _release(
                "v0.1.0-alpha.510",
                [_W510, _CLIENT, _NOTEBOOK, _PG_EXT, _DUCKDB_EXT, _SDK, _PYSPARK],
            )
        ],
        [_release("v0.1.0-alpha.509", [_W509], published_at="2026-11-15T05:24:24Z")],
    ]
    listing = tmp_path / "releases.json"
    listing.write_text(json.dumps(pages))
    assert index.main([str(listing), str(tmp_path / "site")]) == 0
    assert "8 wheel(s) indexed" in capsys.readouterr().out
    assert (tmp_path / "site" / "simple" / "provisa" / "index.html").is_file()
