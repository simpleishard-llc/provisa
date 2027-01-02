# Copyright (c) 2026 Kenneth Stott
# Canary: 0c7e5b1a-6d42-4f0b-9a83-5e1f2d7c4b96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The docs the package carries leave out the internal pages the public site keeps.

PyPI refused release 525's provisa wheel for its size. The requirements page was 1.8 MB, packed, in
each of ten locales. mkdocs.yml's ``extra.packaged_docs_leave_out`` names the pages the UI's build
(provisa-ui/scripts/build-docs-site.mjs) leaves out; scripts/mkdocs_hooks.py applies it."""

from __future__ import annotations

import importlib.util
import posixpath
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
LOCALES = ("de", "es", "fr", "he", "it", "pt", "ru", "zh", "zh-HK")
_LINK = re.compile(r"""(?:\]\(|(?:href|src)=")([^)"#\s]+)""")

_SPEC = importlib.util.spec_from_file_location("mkdocs_hooks", ROOT / "scripts/mkdocs_hooks.py")
assert _SPEC is not None and _SPEC.loader is not None
hooks = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(hooks)


class _Yaml(yaml.SafeLoader):
    """mkdocs.yml with MkDocs' ``!ENV [NAME, default]`` read as its default."""


_Yaml.add_constructor("!ENV", lambda loader, node: loader.construct_sequence(node)[-1])


def _config(packaged: bool) -> dict:
    config = yaml.load((ROOT / "mkdocs.yml").read_text(), _Yaml)  # noqa: S506 -- a SafeLoader
    config["docs_dir"] = str(DOCS)
    config["exclude_docs"] = None
    assert config["extra"]["packaged_docs"] is False  # a plain `mkdocs build` leaves nothing out
    config["extra"]["packaged_docs"] = packaged
    return config


def _nav_pages(nav: list) -> set[str]:
    pages: set[str] = set()
    for entry in nav:
        for value in entry.values():
            pages |= _nav_pages(value) if isinstance(value, list) else {value}
    return pages


def _left_out() -> list[str]:
    spec = hooks.on_config(_config(True))["exclude_docs"]
    return [
        p.relative_to(DOCS).as_posix()
        for p in DOCS.rglob("*")
        if p.is_file() and spec.match_file(p.relative_to(DOCS).as_posix())
    ]


def test_the_packaged_docs_leave_out_the_internal_pages_and_only_those():
    before, after = _config(False), hooks.on_config(_config(True))
    assert _nav_pages(before["nav"]) - _nav_pages(after["nav"]) == {"arch/requirements.md"}
    assert set(_left_out()) == {
        "arch/requirements.md",
        "arch/fetch-paths.md",
        "arch/fetch-sources.md",
        "arch/governance-by-construction.md",
        "arch/release-plan.json",
        "arch/upstream/duckdb-postgres-concurrent-copy.md",
        "arch/upstream/duckdb-postgres-concurrent-copy.sql.gz",
    }


def test_the_packaged_docs_link_no_requirement_id_to_the_page_they_lack():
    hooks.on_config(_config(False))
    assert hooks._KNOWN
    hooks.on_config(_config(True))
    assert not hooks._KNOWN


def test_the_public_site_keeps_every_page():
    before, after = _config(False), hooks.on_config(_config(False))
    assert after["nav"] == before["nav"]
    assert after["exclude_docs"] is None


def test_only_the_ui_build_asks_for_the_packaged_docs():
    config = (ROOT / "mkdocs.yml").read_text()
    assert "packaged_docs: !ENV [PROVISA_PACKAGED_DOCS, false]" in config
    prebuild = (ROOT / "provisa-ui/scripts/build-docs-site.mjs").read_text()
    assert 'PROVISA_PACKAGED_DOCS: "true"' in prebuild
    assert "PROVISA_PACKAGED_DOCS" not in (ROOT / ".github/workflows/docs.yml").read_text()


def test_no_packaged_page_or_app_source_opens_a_page_left_out():
    left_out = {p.removesuffix(".md") for p in _left_out()}
    opened = []
    pages = [(p, p.relative_to(DOCS).as_posix()) for p in DOCS.rglob("*.md")]
    pages += [(p, "index.md") for p in ROOT.glob("README*.md")]
    # Pages no site publishes, and the ones left out themselves, open nothing for a reader.
    unpublished = (ROOT / "mkdocs.yml").read_text().split("exclude_docs: |\n", 1)[1]
    for path, rel in pages:
        if rel.removesuffix(".md") in left_out or f"  {rel}\n" in unpublished:
            continue
        for target in _LINK.findall(path.read_text(encoding="utf-8")):
            target = target.removeprefix("docs/") if path.name.startswith("README") else target
            page = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
            first, _, rest = page.partition("/")
            page = (rest if first in LOCALES else page).removesuffix(".md")
            if page in left_out:
                opened.append(f"{path.relative_to(ROOT)} -> {target}")
    addresses = [
        re.compile(rf"(?:/docs-site/|page=|docs(?:=|:\s*)[\"']|/docs/){re.escape(p)}/")
        for p in left_out
    ]
    for top, kinds in (("provisa-ui/src", ("*.ts", "*.tsx")), ("provisa", ("*.py", "*.yaml"))):
        for path in (p for kind in kinds for p in (ROOT / top).rglob(kind)):
            text = path.read_text(encoding="utf-8")
            opened += [
                f"{path.relative_to(ROOT)}: {a.pattern}" for a in addresses if a.search(text)
            ]
    assert opened == []
