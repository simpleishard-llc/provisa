# Copyright (c) 2026 Kenneth Stott
# Canary: 0b600828-c1b6-467a-ad7f-0440ed1d38ea
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A statement's text never writes the metadata of the tree it is read into.

A node's metadata (``Expression.meta``) holds what Provisa's own stages say of it. sqlglot also
reads it out of comments: a comment holding its metadata keyword writes the keys it names on the
node the comment lands on. Every comment sqlglot puts on a node, in any dialect, from any parser,
builder or generator, goes through the one method that does so
(``sqlglot.expressions.core.Expression.add_comments``), which looks the keyword up in its module
at each call. :func:`install` puts there a keyword no text can hold: random, of this process, and
written nowhere. The comments themselves stay on the tree as they were written.

It is done where sqlglot is loaded rather than where a statement is parsed, so no parse is outside
it: the ``sqlglot.parse_one`` calls, the parser and dialect classes, the builders that read a
string (``exp.condition``, ``Select.where``) and the comments moved between nodes after the parse.
Importing :mod:`provisa` installs it, so every Provisa process has it before its first parse. The
package root is also imported in a Python that holds no sqlglot (REQ-1494), and by commands that
parse nothing: sqlglot is not imported here, its module is changed when something else loads it."""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Sequence
from importlib.machinery import ModuleSpec
from types import ModuleType

#: The sqlglot module that puts a comment on a node.
_COMMENTS_MODULE = "sqlglot.expressions.core"
#: The name of its metadata keyword in it.
_KEYWORD = "SQLGLOT_META"


def _seal(core: ModuleType) -> None:
    """Put this process's keyword in ``core`` in place of sqlglot's, and check that a comment
    written with sqlglot's writes nothing: a sqlglot that reads it another way fails to load."""
    written = getattr(core, _KEYWORD)
    setattr(core, _KEYWORD, os.urandom(32).hex())
    node = core.Expression()
    comment = f" {written} provisa_probe=1 "
    node.add_comments([comment])
    if node.meta or node.comments != [comment]:
        raise RuntimeError(
            f"{_COMMENTS_MODULE} writes a node's metadata from a comment's text: "
            "provisa.core.statement_text no longer fits this sqlglot"
        )


class _SealOnLoad:
    """The ``sys.meta_path`` entry that seals sqlglot's comments module as it is loaded. It finds
    nothing itself: the module is the one the other finders name."""

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        if fullname != _COMMENTS_MODULE:
            return None
        for finder in sys.meta_path:
            if finder is self:
                continue
            spec = finder.find_spec(fullname, path, target)
            if spec is not None:
                _sealing(spec)
                return spec
        return None


def _sealing(spec: ModuleSpec) -> None:
    """Have ``spec``'s loader seal the module once it has run it."""
    loader = spec.loader
    if loader is None:
        raise ImportError(f"{_COMMENTS_MODULE} has no loader", name=_COMMENTS_MODULE)
    run = loader.exec_module

    def exec_module(module: ModuleType) -> None:
        run(module)
        if module.__name__ == _COMMENTS_MODULE:  # a loader may serve other modules too
            _seal(module)

    setattr(loader, "exec_module", exec_module)


def install() -> None:
    """Seal sqlglot's comments module: now when it is loaded, otherwise as it loads. Idempotent."""
    if any(isinstance(finder, _SealOnLoad) for finder in sys.meta_path):
        return
    sys.meta_path.insert(0, _SealOnLoad())
    if _COMMENTS_MODULE in sys.modules:
        # import_module, not the entry itself: it waits for another thread still loading it.
        _seal(importlib.import_module(_COMMENTS_MODULE))
