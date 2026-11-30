# Copyright (c) 2026 Kenneth Stott
# Canary: a3b4c5d6-e7f8-9012-3456-789012a0123b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Source adapter registry — maps source_type string to adapter module (REQ-252).

A type's adapter module is its descriptor's ``adapter`` (REQ-2251); a custom adapter registered at
run time (:func:`register_adapter`, REQ-251) is held beside them.

Each adapter module must expose:
- generate_catalog_properties(config) -> dict[str, str]
- generate_table_definitions(config) -> list[dict]
- discover_schema(...) -> list[dict]  (optional)
"""

# Requirements: REQ-250, REQ-251, REQ-252, REQ-2251

from __future__ import annotations

import importlib
import logging
from collections.abc import Mapping
from types import ModuleType

from provisa.core.source_type_descriptor import declared

log = logging.getLogger(__name__)

#: REQ-251: the adapters registered at run time, by source type.
_REGISTERED: dict[str, str] = {}

_loaded: dict[str, ModuleType] = {}


def adapter_modules() -> Mapping[str, str]:
    """Each source type with an adapter, to its module: the descriptors' and those registered."""
    return {**declared("adapter"), **_REGISTERED}


def get_adapter(source_type: str) -> ModuleType:  # REQ-250, REQ-251, REQ-252
    """Look up and return the adapter module for a source type.

    Raises KeyError if the source type is not registered.
    """
    if source_type in _loaded:
        return _loaded[source_type]

    module_path = adapter_modules().get(source_type)
    if module_path is None:
        raise KeyError(f"Unknown source type: {source_type!r}")

    module = importlib.import_module(module_path)
    _loaded[source_type] = module
    return module


def registered_types() -> list[str]:  # REQ-250, REQ-252
    """Return sorted list of registered source type names."""
    return sorted(adapter_modules())


def register_adapter(source_type: str, module_path: str) -> None:  # REQ-251
    """Register a custom adapter module for a source type."""
    _REGISTERED[source_type] = module_path
    _loaded.pop(source_type, None)
