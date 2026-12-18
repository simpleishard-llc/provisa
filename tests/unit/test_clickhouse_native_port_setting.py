# Copyright (c) 2026 Kenneth Stott
# Canary: 542f042b-8b38-489f-870a-8fbf72b571e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Issue #432, REQ-1870: a ClickHouse source's optional ``native_port`` setting
(``federation_hints.native_port``). The Source model checks it wherever a source is built: a
configuration's load and the settings API's save (createSource / updateSource build a Source)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from provisa.core.models import Source, SourceType


def _ch(**hints) -> Source:
    return Source(id="ch", type=SourceType.clickhouse, host="clickhouse", federation_hints=hints)


def test_a_clickhouse_source_may_declare_its_native_port():
    assert _ch(native_port="9000").federation_hints["native_port"] == "9000"


def test_a_clickhouse_source_needs_no_native_port():
    assert "native_port" not in _ch().federation_hints


def test_a_native_port_held_as_a_reference_is_checked_where_it_is_resolved():
    assert _ch(native_port="${env:CH_NATIVE_PORT:-9000}").federation_hints["native_port"]


@pytest.mark.parametrize("value", ["", "abc", "9000.5", "0", "-1", "65536"])
def test_a_native_port_that_is_no_tcp_port_is_refused(value):
    with pytest.raises(ValidationError, match="native_port"):
        _ch(native_port=value)


def test_a_native_port_on_a_source_other_than_clickhouse_is_refused():
    with pytest.raises(ValidationError, match="native_port"):
        Source(
            id="pg",
            type=SourceType.postgresql,
            host="pg",
            federation_hints={"native_port": "9000"},
        )
