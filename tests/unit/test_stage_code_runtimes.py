# Copyright (c) 2026 Kenneth Stott
# Canary: 109e8ee6-d6f8-4cdd-b3cf-ef1dab24725b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""The app image stages the runtimes a Python or Node code source's host runs with (REQ-2006).

The demo templates are prepared by the app image under the build runner's uid, which cannot write
the image's root-owned runtime-deps cache: worldcup's Python source failed with PermissionError on
<cache>/code resolving pyarrow. Staged at build time, a resolution under any uid finds each one in
place and writes nothing. No network: the archives are built here and the fetcher is a stand-in."""

# Requirements: REQ-2006
from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import zipfile
from pathlib import Path

import pytest

from provisa.runtime_deps import code_runtimes, stage_code_runtimes
from provisa.runtime_deps.code_runtimes import LINUX_X64, Asset, CodeRuntimeResolver, RuntimePin

REPO = Path(__file__).resolve().parents[2]


def _zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def _fake_pins(monkeypatch) -> dict[str, bytes]:
    archives = {}
    for name in stage_code_runtimes.IMAGE_RUNTIMES:
        data = _zip({f"{name}/entry": name.encode()})
        pin = RuntimePin(
            name,
            "9.9.9",
            "https://example.test/{version}/{filename}",
            {LINUX_X64: Asset(f"{name}.zip", hashlib.sha256(data).hexdigest(), f"{name}/entry")},
        )
        monkeypatch.setitem(code_runtimes.RUNTIMES, name, pin)
        archives[f"https://example.test/9.9.9/{name}.zip"] = data
    return archives


def _typescript(cache_root: Path) -> Path:
    compiler = cache_root / "code" / "typescript" / "lib" / "typescript.js"
    compiler.parent.mkdir(parents=True)
    compiler.write_text("")
    return compiler


def test_the_image_runtimes_are_the_python_and_node_hosts():
    assert stage_code_runtimes.IMAGE_RUNTIMES == ("pyarrow", "node", "apache-arrow")
    for name in stage_code_runtimes.IMAGE_RUNTIMES:
        assert name in code_runtimes.RUNTIMES


def test_staged_runtimes_resolve_under_a_uid_that_cannot_write_the_cache(monkeypatch, tmp_path):
    archives = _fake_pins(monkeypatch)
    fetched: list[str] = []

    def fetch(url: str) -> bytes:
        fetched.append(url)
        return archives[url]

    staged = stage_code_runtimes.stage(
        tmp_path,
        resolver=CodeRuntimeResolver(cache_root=tmp_path, fetcher=fetch, host=LINUX_X64),
        typescript=_typescript,
    )
    assert [p.name for p in staged] == ["entry", "entry", "entry", "typescript.js"]
    assert sorted(fetched) == sorted(archives)

    # The preparing tier's view: the cache is not writable, and nothing is fetched again.
    code = tmp_path / "code"
    for path in (code, *code.iterdir()):
        path.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:

        def refuse(url: str) -> bytes:
            raise AssertionError(f"fetched {url} after staging")

        reader = CodeRuntimeResolver(cache_root=tmp_path, fetcher=refuse, host=LINUX_X64)
        for name in stage_code_runtimes.IMAGE_RUNTIMES:
            assert reader.resolve(name) == code / name / "9.9.9" / name / "entry"
    finally:
        for path in (code, *code.iterdir()):
            path.chmod(stat.S_IRWXU)


def test_unstaged_resolution_under_a_read_only_cache_is_the_failure_this_prevents(
    monkeypatch, tmp_path
):
    archives = _fake_pins(monkeypatch)
    tmp_path.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        if os.access(tmp_path, os.W_OK):
            pytest.fail("the test runs as a uid that writes a read-only directory (root)")
        reader = CodeRuntimeResolver(
            cache_root=tmp_path, fetcher=lambda url: archives[url], host=LINUX_X64
        )
        with pytest.raises(PermissionError):
            reader.resolve("pyarrow")
    finally:
        tmp_path.chmod(stat.S_IRWXU)


def test_the_app_image_stages_them_after_its_assets():
    text = (REPO / "Dockerfile").read_text()
    assets = text.index("python -m provisa.runtime_deps.stage_assets")
    runtimes = re.search(r"^RUN python -m provisa\.runtime_deps\.stage_code_runtimes$", text, re.M)
    assert runtimes is not None
    assert runtimes.start() > assets
    # Into the cache the image runs with.
    assert text.index("ENV PROVISA_RUNTIME_DEPS_CACHE=/opt/provisa/runtime-deps") < runtimes.start()
