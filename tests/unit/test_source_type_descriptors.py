# Copyright (c) 2026 Kenneth Stott
# Canary: 0b29488e-2708-4011-8e65-8b6bfcea3e55
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2251: each source type has one descriptor, declared by its own package, and core code asks
the descriptor and never names a type.

The two checks the requirement states: every source type has a descriptor
(:class:`TestEveryTypeHasADescriptor`), and the compiler, the transpiler and the query pipeline
contain no comparison against a source type's name (:class:`TestCoreNamesNoType`). Each set the
descriptors replace is held to the value it had (:class:`TestGeneratedSetsEqualTheHandKept`), and
the per-statement read is the types' hook (:class:`TestReadOncePerStatementHook`).
"""

from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from provisa.api.admin import source_types as st
from provisa.api_source.models import ApiSourceType
from provisa.codesource.languages import CODE_SOURCE_TYPES
from provisa.core import source_type_descriptor as std
from provisa.core.models import SourceType

_REPO = Path(__file__).resolve().parents[2]
_PROVISA = _REPO / "provisa"
_TYPE_NAMES = frozenset(m.value for m in SourceType) | frozenset(m.value for m in ApiSourceType)


class TestEveryTypeHasADescriptor:
    """Check one: every source type has a descriptor, and every descriptor is a source type."""

    def test_every_source_type_has_a_descriptor(self):
        assert _TYPE_NAMES - set(std.descriptors()) == set()

    def test_every_descriptor_is_a_source_type(self):
        assert set(std.descriptors()) - _TYPE_NAMES == set()

    def test_a_type_with_no_descriptor_is_refused_by_name(self):
        with pytest.raises(KeyError, match="'no_such_type' has no descriptor"):
            std.descriptor("no_such_type")

    def test_a_type_declared_twice_is_refused(self, monkeypatch):
        one = ModuleType("one")
        one.DESCRIPTORS = (std.SourceDescriptor("twice", None),)
        two = ModuleType("two")
        two.DESCRIPTORS = (std.SourceDescriptor("twice", None),)
        modules = {"pkg_a.source_descriptor": one, "pkg_b.source_descriptor": two}
        monkeypatch.setattr(std, "_declaring_modules", lambda: sorted(modules))
        monkeypatch.setattr(std.importlib, "import_module", modules.__getitem__)
        std.descriptors.cache_clear()
        try:
            with pytest.raises(ValueError, match="'twice' is declared twice"):
                std.descriptors()
        finally:
            std.descriptors.cache_clear()

    def test_an_unknown_fact_is_refused(self):
        with pytest.raises(ValueError, match="'no_such_fact' is not a boolean fact"):
            std.types_with("no_such_fact")


def _declared_by() -> dict[str, str]:
    import importlib

    out: dict[str, str] = {}
    for module_name in std._declaring_modules():
        for d in importlib.import_module(module_name).DESCRIPTORS:
            out[d.name] = module_name
    return out


class TestDeclaredByItsOwnPackage:
    def test_a_type_with_a_package_of_its_own_is_declared_there(self):
        declared = _declared_by()
        own = {
            name: package
            for name in _TYPE_NAMES
            for package in (name, f"{name}_source")
            if (_PROVISA / package / "__init__.py").is_file()
        }
        assert own, "some source type has a package of its own"
        for name, package in own.items():
            assert declared[name] == f"provisa.{package}.source_descriptor", name

    def test_the_code_types_are_declared_by_their_language_packages(self):
        declared = _declared_by()
        assert declared["go"] == "provisa.golang.source_descriptor"
        assert declared["rust"] == "provisa.rustlang.source_descriptor"

    def test_no_declaration_lives_in_core(self):
        assert not any(m.startswith("provisa.core.") for m in std._declaring_modules())


class TestTracesLandsDark:
    """REQ-2494: the traces type is a SourceType with its descriptor, but no entry offers it until
    its collector config, compaction and form are delivered (traces-ui-form)."""

    def test_traces_is_a_source_type_with_a_descriptor(self):
        assert "traces" in SourceType.__members__
        assert std.descriptor("traces").live_only

    def test_no_picker_entry_offers_traces(self):
        assert "traces" not in {d.backend_type for d in st.source_types()}
        assert "traces" not in {d.name for d in st.source_types()}

    def test_the_generated_picker_file_holds_no_traces_entry(self):
        import json

        generated = json.loads(
            (_REPO / "provisa-ui/src/generated/sourceTypes.json").read_text(encoding="utf-8")
        )
        assert '"traces"' not in json.dumps(generated)

    def test_traces_is_the_one_unreleased_type(self):
        assert st.UNRELEASED_TYPES == {"traces"}


class TestGeneratedSetsEqualTheHandKept:
    """Each set a descriptor fact generates equals the hand-kept set it stands for."""

    def test_dialects(self):
        # The former SOURCE_TO_DIALECT; tests/unit/test_source_descriptor_facts.py holds its value.
        from tests.unit.test_source_descriptor_facts import VALUED_FACTS

        declared = {n: d.dialect for n, d in std.descriptors().items() if d.dialect is not None}
        assert declared == VALUED_FACTS["dialect"] == dict(std.dialects())

    def test_lakes_are_the_data_lake_family(self):
        assert std.types_with("lake") == st.DATA_LAKE

    def test_lake_only_is_a_lake_with_no_dialect(self):
        lake_only = {n for n in std.types_with("lake") if std.descriptor(n).dialect is None}
        assert lake_only == {"iceberg", "delta_lake", "hive_s3"}

    def test_time_travel(self):
        assert std.types_with("time_travel") == {"iceberg", "delta_lake"}

    def test_live_only(self):
        # REQ-2494: a traces source's spans are pushed by its collector, never replicated.
        assert std.types_with("live_only") == {"qdrant", "traces"}

    def test_wrapper_stubs(self):
        assert st.WRAPPER_STUBS == {
            "airtable",
            "auth0",
            "aws_cognito",
            "dynamodb",
            "firebase",
            "logflare",
            "s3_vectors",
            "calcom",
            "calendly",
            "clerk",
            "cloudflare_d1",
            "gravatar",
            "hubspot",
            "infura",
            "notion",
            "orb",
            "paddle",
            "slack",
        }

    def test_api_backed_types(self):
        # The ApiSourceType kinds and the remote GraphQL and gRPC types (compiler.complexity).
        from provisa.compiler.complexity import api_source_types

        assert api_source_types() == {m.value for m in ApiSourceType} | {
            "graphql_remote",
            "grpc_remote",
        }

    def test_rate_budgeted(self):
        assert std.types_with("rate_budgeted") == {"openapi", "graphql_remote", "grpc_remote"}

    def test_remote_schemas_own_their_relationships(self):
        assert std.types_with("owns_relationships") == {"graphql_remote", "grpc_remote"}

    def test_change_feeds(self):
        assert std.types_with("change_feed") == {"postgresql", "mongodb", "kafka"}

    def test_routed_through_the_api_caller(self):
        from provisa.transpiler.router import API_SOURCES

        expected = {"openapi", "graphql_api", "grpc_api", "grpc_remote", "graphql_remote", "sparql"}
        assert API_SOURCES == expected

    def test_routed_through_the_engine(self):
        from provisa.transpiler.router import VIRTUAL_SOURCES

        # REQ-1660 (amended 2026-12-23): a SQLite file is read directly where it answers alike.
        assert VIRTUAL_SOURCES == {
            "mongodb",
            "cosmosdb",
            "jdbc",
            "cassandra",
            "redis",
            "neo4j",
            "delta_lake",
            "iceberg",
            "hive",
            "hive_s3",
            "google_sheets",
            "prometheus",
            "kafka",
            "traces",
        } | set(CODE_SOURCE_TYPES)

    def test_scanned_in_place(self):
        assert std.types_with("scanned_in_place") == {
            "delta_lake",
            "iceberg",
            "hive",
            "google_sheets",
        }

    def test_no_fault_tolerant_retry(self):
        assert std.types_with("no_fault_tolerant_retry") == {"kafka"}

    def test_the_rest(self):
        assert std.types_with("forwards_nested_selection") == {"graphql_remote"}
        assert std.types_with("columns_from_registration") == {"graphql_remote", "kafka"}
        assert std.types_with("document_paths_on_engine") == {"mongodb"}
        assert std.types_with("distinct_on") == {"postgresql"}


class TestReadOncePerStatementHook:
    def test_the_types_with_the_hook(self):
        hooked = {n for n, d in std.descriptors().items() if d.read_once_per_statement}
        assert hooked == {"jdbc", "mongodb", "qdrant", "elasticsearch", "cosmosdb"} | set(
            CODE_SOURCE_TYPES
        )

    @pytest.mark.parametrize("source_type", ["mongodb", "qdrant", "elasticsearch", "cosmosdb"])
    def test_a_table_with_a_query_template_is_read_once(self, source_type):
        from provisa.api.data.materialization import is_native_read

        table = {"source_id": "s", "query_template": "q", "columns": []}
        assert is_native_read(table, {"s": source_type}, SimpleNamespace())
        assert not is_native_read({**table, "query_template": None}, {"s": source_type}, None)

    def test_a_type_with_no_hook_is_never_read_once(self):
        from provisa.api.data.materialization import is_native_read

        table = {"source_id": "s", "query_template": "q", "columns": []}
        assert not is_native_read(table, {"s": "postgresql"}, SimpleNamespace())

    @pytest.mark.parametrize("engine", ["postgres", "db2", "mssql", "opengauss", "sqlalchemy"])
    def test_a_view_is_never_read_once(self, engine):
        """A view's source is ``__derived__``, which startup_seed types by the engine's name (no
        source type): the walk over every registered table (native_backend._walk_registry) asked
        a descriptor of that name and every statement on those engines failed."""
        from provisa.api.data.materialization import is_native_read
        from provisa.core.models import DERIVED_SOURCE_ID

        view = {"source_id": DERIVED_SOURCE_ID, "view_sql": "SELECT 1", "columns": []}
        assert not is_native_read(view, {DERIVED_SOURCE_ID: engine}, SimpleNamespace())

    def test_a_table_of_a_source_with_no_type_is_refused(self):
        from provisa.api.data.materialization import is_native_read

        with pytest.raises(KeyError):
            is_native_read({"source_id": "s"}, {}, SimpleNamespace())


# --- Check two: no comparison against a source type's name in core code -----------------------

#: What core code may never compare against a type's name: the compiler, the transpiler and the
#: query pipeline.
_CORE = (_PROVISA / "compiler", _PROVISA / "transpiler", _PROVISA / "pgwire" / "_pipeline.py")

#: An operand that holds a source type: a ``source_type``, a source's ``type``, a ``SourceType``.
_HOLDS_A_TYPE = re.compile(r"source_type|src_type|stype|\btype\b|SourceType|\btypes\b")


def _names_in(node: ast.AST, bound: dict[str, frozenset[str]]) -> frozenset[str]:
    """The string constants ``node`` is, or holds, or names through a module-level binding."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return frozenset({node.value})
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return frozenset(
            e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)
        )
    if isinstance(node, ast.Call) and node.args and not node.keywords:
        return _names_in(node.args[0], bound)
    if isinstance(node, ast.Name):
        return bound.get(node.id, frozenset())
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "SourceType"
    ):
        return frozenset({node.attr})
    return frozenset()


def type_name_comparisons(source: str) -> list[tuple[int, str]]:
    """Each place ``source`` compares a source type against a type's name, or names a
    ``SourceType`` member: (line, the name)."""
    tree = ast.parse(source)
    bound: dict[str, frozenset[str]] = {}
    for stmt in tree.body:
        target = (
            stmt.targets[0]
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
            else stmt.target
            if isinstance(stmt, ast.AnnAssign)
            else None
        )
        if isinstance(target, ast.Name) and stmt.value is not None:
            bound[target.id] = _names_in(stmt.value, {}) & _TYPE_NAMES
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "SourceType"
        ):
            found.append((node.lineno, node.attr))
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        for i, operand in enumerate(operands):
            names = _names_in(operand, bound) & _TYPE_NAMES
            if not names:
                continue
            others = operands[:i] + operands[i + 1 :]
            if any(_HOLDS_A_TYPE.search(ast.unparse(o)) for o in others):
                found.extend((node.lineno, n) for n in sorted(names))
    return found


def _core_files() -> list[Path]:
    return sorted(p for root in _CORE for p in ([root] if root.is_file() else root.rglob("*.py")))


class TestCoreNamesNoType:
    """Check two: the compiler, the transpiler and the query pipeline compare against no source
    type's name."""

    def test_core_compares_against_no_type_name(self):
        found = {
            str(p.relative_to(_REPO)): hits
            for p in _core_files()
            if (hits := type_name_comparisons(p.read_text(encoding="utf-8")))
        }
        assert found == {}

    def test_the_core_files_are_found(self):
        files = {p.relative_to(_REPO).as_posix() for p in _core_files()}
        assert "provisa/compiler/sql_gen.py" in files
        assert "provisa/transpiler/transpile.py" in files
        assert "provisa/pgwire/_pipeline.py" in files

    @pytest.mark.parametrize(
        "code",
        [
            'if table.source_type == "graphql_remote": pass',
            'if src.type.value != "clickhouse": pass',
            'if _src_type in ("graphql_remote", "kafka"): pass',
            'x = sources[i].get("type") == "mongodb"',
            "if s.type == SourceType.mongodb: pass",
            'KINDS = frozenset({"openapi", "grpc_remote"})\nif meta.source_type in KINDS: pass',
        ],
    )
    def test_a_comparison_against_a_type_name_is_found(self, code):
        assert type_name_comparisons(textwrap.dedent(code))

    @pytest.mark.parametrize(
        "code",
        [
            'if dialect == "duckdb": pass',
            'if state.federation_engine.dialect == "clickhouse": pass',
            'if edge.name.value == "node": pass',
            'if language == "sparql": pass',
            'if table.source_type in types_with("change_feed"): pass',
        ],
    )
    def test_a_dialect_or_a_field_name_is_not_a_type_comparison(self, code):
        assert type_name_comparisons(textwrap.dedent(code)) == []
