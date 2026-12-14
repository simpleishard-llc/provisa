# Copyright (c) 2026 Kenneth Stott
# Canary: 3c9e7a52-0d41-4b8f-9e26-7f1a5c0b8d34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The ABAC approval hook is built once the config is loaded, and again at each rebuild
(REQ-247, REQ-555, REQ-1924, REQ-209; issue #344).

It was built only in ``create_app``, before the lifespan loaded the config, so on a running
server ``auth.approval_hook`` was never read and every ``requires_approval`` command or webhook
was refused ``functions.approval_unavailable``. Each schema build (boot, reload, org build) now
builds it from the loaded config, and records the flags of that build's own rows.
"""

# Requirements: REQ-247, REQ-555, REQ-1924, REQ-209

from __future__ import annotations

import ast
import inspect
from types import SimpleNamespace
from typing import Any

import pytest

from provisa.api import app as app_module
from provisa.api.app import AppState
from provisa.api.app_loaders import _setup_approval_hook, hooked_tables
from provisa.auth.approval_hook import GrpcApprovalHook, WebhookApprovalHook


def _config(hook: dict | None):
    return SimpleNamespace(auth=SimpleNamespace(approval_hook=hook))


_HOOKED = {"7": True}
_SOURCES = {"pg1": {"id": "pg1", "approval_hook": True}, "pg2": {"approval_hook": False}}


@pytest.fixture
def st() -> Any:
    return AppState()


_GRPC = {"type": "grpc", "url": "127.0.0.1:50999"}


def _calls(fn) -> list[str]:
    tree = ast.parse(inspect.getsource(fn).lstrip())
    return [
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]


def _line_of_call(fn, name: str) -> int:
    tree = ast.parse(inspect.getsource(fn).lstrip())
    lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
    ]
    assert len(lines) == 1, f"{fn.__name__} calls {name} {len(lines)} times"
    return lines[0]


def test_app_creation_does_not_build_the_hook_before_the_config_loads() -> None:
    assert "_setup_approval_hook" not in _calls(app_module.create_app)


def test_every_schema_build_builds_the_hook_after_its_contexts() -> None:
    build = app_module._rebuild_schemas_impl
    assert _line_of_call(build, "_setup_approval_hook") > _line_of_call(
        build, "_build_and_register_schemas"
    )


def test_hook_is_built_from_the_loaded_config(st) -> None:
    st.config = _config(_GRPC)
    _setup_approval_hook(st, _HOOKED, _SOURCES)
    assert isinstance(st.approval_hook, GrpcApprovalHook)
    assert st.approval_hook_config.url == "127.0.0.1:50999"
    assert st.source_approval_hooks == {"pg1": True}
    assert st.table_approval_hooks == {"7": True}


def test_a_table_is_flagged_by_its_id_whatever_its_names_are(st) -> None:
    row = {
        "id": 7,
        "domain_id": "sales",
        "table_name": "orders",
        "original_table_name": "ORDERS_V2",
    }
    row |= {"source_id": "pg2", "approval_hook": True, "source_approval_hook": False}
    st.config = _config(_GRPC)
    _setup_approval_hook(st, hooked_tables([row]), _SOURCES)
    assert st.table_approval_hooks == {"7": True}


def test_a_rebuild_with_the_same_hook_keeps_it(st) -> None:
    st.config = _config(_GRPC)
    _setup_approval_hook(st, _HOOKED, _SOURCES)
    first = st.approval_hook
    st.config = _config(dict(_GRPC))
    _setup_approval_hook(st, {}, _SOURCES)
    assert st.approval_hook is first
    assert st.table_approval_hooks == {}


def test_a_rebuild_with_a_changed_hook_replaces_it(st) -> None:
    st.config = _config(_GRPC)
    _setup_approval_hook(st, _HOOKED, _SOURCES)
    st.config = _config({"type": "webhook", "url": "http://policy/approve"})
    _setup_approval_hook(st, _HOOKED, _SOURCES)
    assert isinstance(st.approval_hook, WebhookApprovalHook)
    assert st.approval_hook_config.url == "http://policy/approve"


def test_a_rebuild_without_the_hook_disables_it_and_keeps_the_flags(st) -> None:
    st.config = _config(_GRPC)
    _setup_approval_hook(st, _HOOKED, _SOURCES)
    st.config = _config(None)
    _setup_approval_hook(st, _HOOKED, _SOURCES)
    assert st.approval_hook is None
    assert st.approval_hook_config is None
    # Another org's build may put a hook configured later in force on this model.
    assert st.source_approval_hooks == {"pg1": True}
    assert st.table_approval_hooks == {"7": True}


def test_setup_without_a_loaded_config_is_an_error(st) -> None:
    with pytest.raises(RuntimeError, match="loaded config"):
        _setup_approval_hook(st, _HOOKED, _SOURCES)
