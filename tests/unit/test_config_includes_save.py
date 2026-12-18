# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8b6d21-9c4e-4a7f-b2d5-8e1a0c7f4b96
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A save on a config with ``includes:`` (REQ-1669, amended 2026-12-17): the including file keeps
``includes:``, holds only the top-level sections whose value differs from what its fragments give,
no fragment is edited, and a changed list section is refused by name."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from provisa.api.admin import _config_io
from provisa.core.config_loader import read_config_with_includes

_FRAGMENT = {
    "sources": [{"id": "pg", "type": "postgresql", "host": "h", "port": 5432}],
    "domains": [{"id": "core"}],
    "tables": [],
    "roles": [{"id": "admin", "capabilities": ["admin"]}],
    "naming": {"domain_prefix": False, "rules": []},
    "federation_engine": "duckdb",
    "auth": {"provider": "simple"},
    "mail": {"provider": "console", "from_address": "a@example.com"},
}


def _write(path: Path, data: dict) -> Path:
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


@pytest.fixture
def wrapper(tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
    """The start-ui-install.sh wrapper: a file holding only ``includes:``."""
    fragment = _write(tmp_path / "provisa-install.yaml", _FRAGMENT)
    root = _write(tmp_path / "provisa-with-sources.yaml", {"includes": [str(fragment)]})
    monkeypatch.setenv("PROVISA_CONFIG", str(root))
    return root, fragment


def _save(change) -> None:
    """A settings save as every router does it: read the config, change it, write it."""
    cfg = _config_io.read_config()
    change(cfg)
    _config_io.write_config(_config_io.config_path(), cfg)


_CHANGES = {
    "mail": ("mail", {"provider": "smtp", "from_address": "b@example.com"}),
    "auth": ("auth", {"provider": "oidc", "issuer": "https://idp.example.com"}),
    "naming": ("naming", {"domain_prefix": True, "rules": []}),
    "federation_engine": ("federation_engine", "trino"),
}


class TestSaveOnAnIncludedConfig:
    @pytest.mark.parametrize("name", sorted(_CHANGES))
    def test_a_save_keeps_includes_and_leaves_the_fragment_unchanged(self, wrapper, name):
        root, fragment = wrapper
        fragment_before = fragment.read_text()
        key, value = _CHANGES[name]

        _save(lambda cfg: cfg.__setitem__(key, value))

        written = yaml.safe_load(root.read_text())
        assert written == {"includes": [str(fragment)], key: value}
        assert fragment.read_text() == fragment_before
        reloaded = read_config_with_includes(root)
        assert reloaded[key] == value
        assert reloaded["sources"] == _FRAGMENT["sources"]

    def test_a_section_set_back_to_the_fragment_value_leaves_the_including_file(self, wrapper):
        root, fragment = wrapper
        _save(lambda cfg: cfg.__setitem__("federation_engine", "trino"))
        _save(lambda cfg: cfg.__setitem__("federation_engine", "duckdb"))

        assert yaml.safe_load(root.read_text()) == {"includes": [str(fragment)]}
        assert read_config_with_includes(root)["federation_engine"] == "duckdb"

    def test_a_section_only_the_including_file_sets_is_written(self, wrapper):
        root, fragment = wrapper
        _save(lambda cfg: cfg.__setitem__("multitenancy", False))

        assert yaml.safe_load(root.read_text()) == {
            "includes": [str(fragment)],
            "multitenancy": False,
        }

    def test_two_saves_keep_both_sections(self, wrapper):
        root, fragment = wrapper
        _save(lambda cfg: cfg.__setitem__("federation_engine", "trino"))
        _save(lambda cfg: cfg.__setitem__("mail", {"provider": "smtp"}))

        assert yaml.safe_load(root.read_text()) == {
            "includes": [str(fragment)],
            "federation_engine": "trino",
            "mail": {"provider": "smtp"},
        }

    def test_a_changed_list_section_is_refused_by_name(self, wrapper):
        root, fragment = wrapper
        root_before = root.read_text()
        fragment_before = fragment.read_text()

        def add_domain(cfg):
            cfg["domains"] = [*cfg["domains"], {"id": "more"}]

        with pytest.raises(ValueError, match="'domains'"):
            _save(add_domain)
        assert root.read_text() == root_before
        assert fragment.read_text() == fragment_before

    def test_a_removed_fragment_section_is_refused_by_name(self, wrapper):
        root, _ = wrapper
        root_before = root.read_text()

        with pytest.raises(ValueError, match="'mail'"):
            _save(lambda cfg: cfg.pop("mail"))
        assert root.read_text() == root_before

    def test_a_config_without_includes_is_written_whole(self, tmp_path: Path, monkeypatch):
        root = _write(tmp_path / "provisa.yaml", _FRAGMENT)
        monkeypatch.setenv("PROVISA_CONFIG", str(root))

        _save(lambda cfg: cfg.__setitem__("federation_engine", "trino"))

        assert yaml.safe_load(root.read_text()) == {**_FRAGMENT, "federation_engine": "trino"}
