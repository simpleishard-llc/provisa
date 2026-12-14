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
from collections.abc import Callable, Mapping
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
#: but its built-in code, so its tables are code tables wherever a code table is asked about.
CODE_SOURCE_TYPES: frozenset[str] = frozenset(LANGUAGES) | {"odata"}

#: REQ-2267 (amended 2026-11-24): the code kind of a built-in code source, whose code is
#: Provisa's own, written by its save into a server-owned directory (provisa/codesource/builtin.py).
BUILTIN_KIND = "builtin"

#: REQ-2267: the source types saved as built-in code sources, each its module: its ``ENTRY``,
#: ``write_code`` and ``declared_secrets``. Their code runs as Python code does.
BUILTIN_TYPES: dict[str, str] = {
    "openapi": "provisa.openapi.code_source",
    "graphql_remote": "provisa.graphql_remote.discovered",
    # REQ-2192 (amended 2026-11-29): the generic OData source.
    "odata": "provisa.odata_source.code_source",
}

#: REQ-2267 part 3 (maintainer 2026-12-02): every code source type the federation engines attach
#: live through a CodeHost connector (provisa/federation/codehost_connectors.py) -- each language,
#: and every built-in (OpenAPI, remote GraphQL, OData). A built-in source is always in dev mode,
#: so it is attached through its pgwire sidecar; its tables land by the same rules as any code
#: table's (codesource.attach.answered_live).
ATTACHED_CODE_TYPES: frozenset[str] = CODE_SOURCE_TYPES | frozenset(BUILTIN_TYPES)


def language_of(source_type: str) -> CodeLanguage | None:
    return LANGUAGES.get(source_type)


def only_pinned(source_type: str, was: Mapping[str, Any], now: Mapping[str, Any]) -> bool:
    """Whether two mappings of a source name the same code and settings, one with the code's
    content hash recorded and the other without (REQ-2098, REQ-1914). A configuration declares no
    hash, and the code it declared is pinned once its model is built, so recording one says nothing
    new of what a read reaches: a language's reference is an exact one (a package's version, a
    commit, an upload's hash, the text entered). A built-in's code names none, and is not asked
    about here."""
    recorded = "content_hash"
    if source_type not in LANGUAGES or (recorded in was) == (recorded in now):
        return False
    return {k: v for k, v in was.items() if k != recorded} == {
        k: v for k, v in now.items() if k != recorded
    }
