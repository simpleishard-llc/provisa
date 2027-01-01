# Copyright (c) 2026 Kenneth Stott
# Canary: 9a1d6e30-5b47-4c82-8f19-3e7c0b5d2a64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The languages a code source can be written in (REQ-1984, REQ-1993, REQ-2200): one table the
shared layer asks, so nothing in it names a language, and Node and Python behave as they did."""

# Requirements: REQ-1984, REQ-1993, REQ-2200, REQ-2225
from __future__ import annotations

import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.codesource.languages import CODE_SOURCE_TYPES, LANGUAGES
from provisa.codesource.source import config_of
from provisa.core.models import SourceType
from provisa.federation.connector_contract import contract_for
from provisa.transpiler.router import CODE_SOURCES

pytestmark = pytest.mark.unit


def _code(kind: str) -> dict:
    return {"kind": kind, "package": "example.com/rows", "version": "v1.0.0"}


def test_every_code_source_type_is_a_language_of_the_table_and_a_source_type():
    # REQ-2272: spark is a database source (its own driver), no code language.
    assert set(LANGUAGES) == {"node", "python", "go", "rust"}
    # REQ-2192 (amended 2026-11-29): odata, served only by its built-in code (Python's); so is
    # powerbi (REQ-2495).
    assert CODE_SOURCE_TYPES == set(LANGUAGES) | {"odata", "powerbi"} == CODE_SOURCES
    for source_type in CODE_SOURCE_TYPES:
        assert SourceType(source_type).value == source_type
        assert contract_for(source_type) is not None


@pytest.mark.parametrize(
    ("source_type", "kind", "runtime"),
    [
        ("node", "npm", "bun"),
        ("python", "pypi", "python"),
        ("go", "gomod", "go"),
        ("rust", "cargo", "rust"),  # REQ-2227
    ],
)
def test_a_source_names_its_languages_package_kind_and_runtime(source_type, kind, runtime):
    config = config_of(source_type, {"runtime": runtime, "code": _code(kind)})
    assert (config.language, config.runtime, config.code["kind"]) == (source_type, runtime, kind)
    package = LANGUAGES[source_type].package_code("example.com/rows", "v1.0.0")
    assert (
        type(package).__name__
        == {"npm": "NpmCode", "pypi": "PypiCode", "gomod": "GoModuleCode", "cargo": "CrateCode"}[
            kind
        ]
    )


def test_a_language_with_one_runtime_runs_on_it_and_node_names_its_own():
    assert config_of("go", {"code": _code("gomod")}).runtime == "go"
    assert config_of("rust", {"code": _code("cargo")}).runtime == "rust"
    assert config_of("python", {"code": _code("pypi")}).runtime == "python"
    with pytest.raises(BundleRefused, match="a node source runs on node, bun, deno, not ''"):
        config_of("node", {"code": _code("npm")})


def test_another_languages_package_or_runtime_is_refused_by_name():
    with pytest.raises(BundleRefused, match="a go source's code is gomod, git, upload, directory"):
        config_of("go", {"code": _code("npm")})
    with pytest.raises(BundleRefused, match="a go source runs on go, not 'node'"):
        config_of("go", {"runtime": "node", "code": _code("gomod")})
    with pytest.raises(BundleRefused, match="'zig' is not a code source type"):
        config_of("zig", {"code": _code("gomod")})
    with pytest.raises(BundleRefused, match="'spark' is not a code source type"):  # REQ-2272
        config_of("spark", {"code": _code("pypi")})
    with pytest.raises(BundleRefused, match="the source's code needs version"):
        config_of("go", {"code": {"kind": "gomod", "package": "example.com/rows"}})


def test_spark_is_a_direct_driver_source_landed_from_its_own_pool():
    """REQ-2272: a Spark source is reached by its own driver, never as code: no code loader is
    registered for it, and a replica of its table is landed from its pool (the floored direct
    loader), as any direct-driver source's is."""
    from types import SimpleNamespace

    from provisa.core.source_type_descriptor import types_with
    from provisa.events.app_wiring import build_adapter_loaders
    from provisa.executor.drivers.registry import has_driver
    from provisa.federation.engine import build_duckdb_engine

    assert has_driver("spark")
    assert "spark" not in types_with("adapter_fetch")
    engine_ns = SimpleNamespace(engine=build_duckdb_engine())
    state = SimpleNamespace(federation_engine=engine_ns, source_types={"spark_jobs": "spark"})
    loaders = build_adapter_loaders(state, engine_ns)
    assert loaders["spark"].__qualname__.startswith("make_floored_direct_loader")
