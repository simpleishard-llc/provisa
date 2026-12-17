# Copyright (c) 2026 Kenneth Stott
# Canary: bc7cde6b-462a-4029-817c-3e670a350daf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A ClickHouse source's optional native port (REQ-1870, amended 2026-12-15, issue #432).

A ClickHouse source's ``port`` is its HTTP port. ``federation_hints.native_port`` declares the
native (binary protocol) port beside it; when declared, the PostgreSQL engine attaches
pg_clickhouse with its binary driver there, which keeps its connections, instead of the http
driver, which opens one per remote statement. Kept in core, importing nothing, so the Source model
refuses a bad value when saved, from a configuration or the settings API alike.
"""

from __future__ import annotations

from collections.abc import Mapping

NATIVE_PORT = "native_port"


def _port(value: str) -> int | None:
    """``value`` as a TCP port, or None when it is not one."""
    if not value.isdigit():
        return None
    port = int(value)
    return port if 0 < port < 65536 else None


def native_port_refusal(source_id: str, source_type: str, hints: Mapping[str, str]) -> str | None:
    """Why a source's ``native_port`` is refused, or None when it is fine or not declared. A
    value held as a reference (``${env:...}``, ``${secret:...}``) is checked where it is
    resolved, at use."""
    if NATIVE_PORT not in hints:
        return None
    if source_type != "clickhouse":
        return (
            f"source {source_id!r}: native_port is a ClickHouse setting; a {source_type} source "
            "has none"
        )
    value = str(hints[NATIVE_PORT])
    if "${" in value or _port(value) is not None:
        return None
    return (
        f"source {source_id!r}: native_port must be a TCP port from 1 to 65535 (ClickHouse's "
        f"native protocol port, 9000 or 9440 with TLS by default), got {value!r}"
    )


def native_port(hints: Mapping[str, str]) -> int | None:
    """The declared native port of a ClickHouse source whose references are resolved, or None
    when it declares none."""
    if NATIVE_PORT not in hints:
        return None
    value = str(hints[NATIVE_PORT])
    port = _port(value)
    if port is None:
        raise ValueError(
            f"native_port must be a TCP port from 1 to 65535, got {value!r} once resolved"
        )
    return port
