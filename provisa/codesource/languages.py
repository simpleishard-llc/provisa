# Copyright (c) 2026 Kenneth Stott
# Canary: 7d4e0a92-3b61-4f85-9c27-e5a8b1f60d34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The languages a code source can be written in (REQ-1984, REQ-1993, REQ-2200, REQ-2227).

Nothing in the shared layer names a language (docs/arch/code-sources.md, section 1): a language
is a :class:`CodeLanguage`, its source type, the runtimes a source of it may name, the package
kind its packages come from, whether a source names an entry into its code, and how a source of
it is prepared -- its install, its reader and its host -- which is the language's own module.
Everything that asks whether a source type is code asks :data:`CODE_SOURCE_TYPES`.

This module imports nothing of any language's, so any layer may ask it.
"""

# Requirements: REQ-1984, REQ-1993, REQ-2200, REQ-2227, REQ-2225, REQ-1914
from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CodeLanguage:
    #: The source type a source of this language is registered as.
    source_type: str
    #: The runtimes a source may name; with only one, a source that names none runs on it.
    runtimes: tuple[str, ...]
    #: The kind of package reference its code may be (npm, pypi, gomod, cargo), beside the Git,
    #: upload, directory and entered references every language shares.
    package_kind: str
    #: Whether a source names where its code is entered (Python's module, Go's package), when the
    #: code has more than one.
    named_entry: bool
    #: The language's module of how a source of it is prepared (provisa/codesource/source.py):
    #: its ``prepare(source_id, config, code, lockfile, ctx)``, its ``package_code(package,
    #: version)``, the reference of one of its packages, and its ``entered_files(source,
    #: dependencies)``, the bundle code entered in the source form is laid out as.
    module: str
    #: The language's module of what it puts in a source's remote host image (REQ-2098,
    #: provisa/codesource/image_build.py): its ``fetch``, ``LOCKFILES`` and ``layers``.
    image: str

    def prepare(self) -> Callable[..., Any]:
        return importlib.import_module(self.module).prepare

    def package_code(self, package: str, version: str) -> Any:  # the language's package reference
        return importlib.import_module(self.module).package_code(package, version)

    def entered_files(self, source: str, dependencies: list[str]) -> dict[str, str]:
        """REQ-1993 (amended 2026-11-25): code entered in the source form, and its dependency
        list, laid out as the files of a bundle of this language (path: text)."""
        return importlib.import_module(self.module).entered_files(source, dependencies)


LANGUAGES: dict[str, CodeLanguage] = {
    language.source_type: language
    for language in (
        # REQ-1984: JavaScript (TypeScript declarations), on Node, Bun or Deno.
        CodeLanguage(
            "node",
            ("node", "bun", "deno"),
            "npm",
            False,
            "provisa.node.prepare",
            "provisa.node.image",
        ),
        # REQ-1993: Python, on the pinned CPython.
        CodeLanguage(
            "python", ("python",), "pypi", True, "provisa.python.prepare", "provisa.python.image"
        ),
        # REQ-2200: Go, compiled by the pinned toolchain into one static host per code hash.
        CodeLanguage(
            "go", ("go",), "gomod", True, "provisa.golang.prepare", "provisa.golang.image"
        ),
        # REQ-2227: Rust, compiled by the pinned toolchain into one static host per code hash.
        CodeLanguage(
            "rust", ("rust",), "cargo", True, "provisa.rustlang.prepare", "provisa.rustlang.image"
        ),
    )
}

#: Every code source type. REQ-2192 (amended 2026-11-29): an OData source has no serving path
#: but its built-in code, so its tables are code tables wherever a code table is asked about; so
#: has a Power BI source (REQ-2495).
CODE_SOURCE_TYPES: frozenset[str] = frozenset(LANGUAGES) | {"odata", "powerbi"}

#: REQ-2267 (amended 2026-11-24): the code kind of a built-in code source, whose code is
#: Provisa's own, written by its save into a server-owned directory (provisa/codesource/builtin.py).
BUILTIN_KIND = "builtin"

#: What a source's ``mapping`` records of its pinned code.
CONTENT_HASH = "content_hash"
#: What the ``mapping`` of a built-in source records of the code Provisa wrote for it.
#: REQ-2489: ``served_tables``, the tables a Redis source's code serves as its schema build
#: registered them (provisa.redis.code_source.SERVED_TABLES), recorded by that build, not a person.
BUILTIN_RECORDED = ("code", "secrets", CONTENT_HASH, "served_tables")
#: REQ-2489: the built-in types whose code is written again as tables are registered on them (a
#: Redis source's key prefixes), where they are reached unchanged: such a write of their record
#: alone is no change of the source (core.object_version).
TABLES_RECORDED_TYPES = ("redis",)

#: REQ-2267: the source types saved as built-in code sources, each its module: its ``ENTRY``,
#: ``write_code`` and ``declared_secrets``. Their code runs as Python code does.
BUILTIN_TYPES: dict[str, str] = {
    "openapi": "provisa.openapi.code_source",
    "graphql_remote": "provisa.graphql_remote.discovered",
    # REQ-2192 (amended 2026-11-29): the generic OData source.
    "odata": "provisa.odata_source.code_source",
    # REQ-2495: the Power BI source.
    "powerbi": "provisa.powerbi.code_source",
    # REQ-2486: a remote Trino or Presto coordinator, read live through Provisa's Rust worker.
    "trino": "provisa.trino_source.code_source",
    # REQ-2491: a remote gRPC service, read live through Provisa's Rust worker.
    "grpc_remote": "provisa.grpc_remote.code_source",
    # REQ-2489: a Redis server, read live through Provisa's Rust worker on an engine with no
    # native Redis connector of its own (attach.reads_natively).
    "redis": "provisa.redis.code_source",
    # REQ-2491: a Prometheus server, read live through Provisa's Rust worker where the engine has
    # no Prometheus connector of its own (REQ-2486 amendment 2026-12-26).
    "prometheus": "provisa.prometheus.code_source",
    # REQ-2491: an Apache Pinot cluster, read live through Provisa's Rust worker where the engine
    # has no Pinot connector of its own (REQ-2486, amended 2026-12-26).
    "pinot": "provisa.pinot.code_source",
    # REQ-2491: Azure Cosmos DB for NoSQL, read live through Provisa's Rust worker; its code is
    # written from the source's registered tables where an engine attaches it (codesource.attach),
    # never at its save.
    "cosmosdb": "provisa.cosmosdb.code_source",
    # REQ-2487: an Elasticsearch cluster, read live through Provisa's Rust worker where the engine
    # has no native in-place connector for it (Trino's is its own, REQ-2486 amendment).
    "elasticsearch": "provisa.elasticsearch.code_source",
    # REQ-2491: an Apache Druid broker, read live through Provisa's Rust worker where the engine
    # has no Druid connector of its own (REQ-2486, amended 2026-12-26).
    "druid": "provisa.druid.code_source",
    # REQ-2491: a Qdrant source's collection tables, read live through Provisa's Rust worker; its
    # code is written from the source's registered tables where an engine attaches it
    # (codesource.attach), never at its save.
    "qdrant": "provisa.qdrant.code_source",
    # REQ-2491: a Neo4j graph, read live through Provisa's Rust worker by a source that asks; its
    # code is written from the source's registered tables likewise.
    "neo4j": "provisa.neo4j.code_source",
    # REQ-2491: a SPARQL endpoint, likewise.
    "sparql": "provisa.sparql.code_source",
}

#: REQ-2491 (4): the built-in types whose tables are each defined by a query of their own, which a
#: live read runs again on every read: a source of one is served by its code only when it asks to
#: be read in place (``federation_hints.reach: scan``); one that does not is a refreshed copy, read
#: as before, and has no code.
LIVE_BY_CHOICE_TYPES: frozenset[str] = frozenset({"neo4j", "sparql"})


def served_by_code(source_type: str, federation_hints: dict | None) -> bool:
    """REQ-2491 (4): whether a source of ``source_type`` with ``federation_hints`` (None: a row
    that holds none) is served by its code, as every code source type is, but a
    :data:`LIVE_BY_CHOICE_TYPES` one only when it asks to be read in place."""
    if source_type not in LIVE_BY_CHOICE_TYPES:
        return True
    if federation_hints is None:
        return False  # it asks for nothing: a refreshed copy
    return federation_hints.get("reach") == "scan"


#: REQ-2267 part 3 (maintainer 2026-12-02): every code source type the federation engines attach
#: live through a CodeHost connector (provisa/federation/codehost_connectors.py) -- each language,
#: and every built-in (OpenAPI, remote GraphQL, OData). A built-in source is always in dev mode,
#: so it is attached through its pgwire sidecar; its tables land by the same rules as any code
#: table's (codesource.attach.answered_live).
ATTACHED_CODE_TYPES: frozenset[str] = CODE_SOURCE_TYPES | frozenset(BUILTIN_TYPES)


def language_of(source_type: str) -> CodeLanguage | None:
    return LANGUAGES.get(source_type)
