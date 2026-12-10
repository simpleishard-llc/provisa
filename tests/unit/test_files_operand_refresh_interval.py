# Copyright (c) 2026 Kenneth Stott
# Canary: 0e5e6393-42bf-433e-a71e-f970afb1f19e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The files connector's Calcite operand carries mapping.refresh_interval as refreshInterval
only when a source sets it (REQ-1788)."""

# Requirements: REQ-1788

from __future__ import annotations

from types import SimpleNamespace

from provisa.federation.pgwire_replica import _files_operand


def _source(mapping: dict, path: str):
    return SimpleNamespace(id="f1", mapping=mapping, path=path)


def test_refresh_interval_passes_through_as_the_refreshinterval_operand(tmp_path):
    operand = _files_operand(_source({"refresh_interval": "5 minutes"}, str(tmp_path)))
    assert operand["refreshInterval"] == "5 minutes"


def test_refresh_interval_is_absent_from_the_operand_unless_the_mapping_sets_it(tmp_path):
    operand = _files_operand(_source({}, str(tmp_path)))
    assert "refreshInterval" not in operand
    # The two keys that do carry defaults still do.
    assert operand["executionEngine"] == "DUCKDB"
    assert operand["recursive"] is True


def test_an_empty_refresh_interval_is_not_passed(tmp_path):
    operand = _files_operand(_source({"refresh_interval": ""}, str(tmp_path)))
    assert "refreshInterval" not in operand
