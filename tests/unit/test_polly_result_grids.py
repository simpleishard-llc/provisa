# Copyright (c) 2026 Kenneth Stott
# Canary: e0d92d59-e9bd-458f-abd1-24c4d8b176d3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2430: a reader reshapes a result already on screen by asking Polly. She sets the grid's own
controls with navigate's actions (no query runs, the statement is unchanged), names the rows she
acts on first when they are a sample or partial, and writes "all the data" into the statement on
the SQL page for the reader to run, never running it herself. read_screen tells her each grid's
columns, their types, the sample and the sort and grouping in force, never its rows."""

# Requirements: REQ-2430

from __future__ import annotations

import pytest

from provisa.api.mcp import chat, polly_pages
from provisa.api.mcp.polly_pages import EXPLORE
from provisa.api.mcp.prompt_guide import whole

pytestmark = pytest.mark.unit


def _client_tool(name: str) -> dict:
    [tool] = [t for t in chat._CLIENT_TOOLS if t["name"] == name]
    return tool


def test_read_screen_reports_types_sample_sort_and_grouping_never_rows():
    description = _client_tool("read_screen")["description"]
    assert "columns with their types" in description
    assert "sample (the run's sample, {mode, rows}, or null)" in description
    assert "the sort and groupBy in force" in description
    assert "never its rows" in description


def test_navigate_steps_reshape_a_result_on_screen_without_being_asked_to_show():
    actions = _client_tool("navigate")["input_schema"]["properties"]["actions"]["description"]
    assert "or to reshape a result on screen" in actions


def test_she_sets_the_grids_own_controls_and_runs_nothing():
    prompt = chat._SYSTEM
    assert "RESHAPING A RESULT ON SCREEN" in prompt
    section = whole(polly_pages.RESULT_GRIDS)
    for control in (
        "results-filter-<column>",
        "results-sort-<column>",
        "results-group-<column>",
        "page-size-select",
        "clear-filters-btn",
    ):
        assert control in section
    assert "no query runs and the statement stays as it is" in section
    assert "never its rows" in section


def test_she_names_the_sampled_or_loaded_rows_before_acting():
    section = whole(polly_pages.RESULT_GRIDS)
    assert "Before acting, when the grid's sample is set or partial is true" in section
    assert "with show_plan, in the same reply as the actions" in section
    assert "the <rows> sampled rows when sample is set" in section
    assert "never the whole result" in section


def test_all_the_data_is_written_into_the_statement_unrun_for_explore_only():
    guide = chat._guide()
    everything = guide.names
    with_explore = guide.within(everything)
    without_explore = guide.within(everything - {EXPLORE})
    all_data = "put it on the SQL page with navigate (/sql, state.sql, no autoRun)"
    assert all_data in with_explore
    assert "never run it yourself" in with_explore
    assert all_data not in without_explore
    # The grid's own controls are hers on every page that shows a result.
    assert "RESHAPING A RESULT ON SCREEN" in without_explore


def test_a_sampled_reshape_is_the_one_simple_request_that_gets_a_plan():
    from provisa.api.mcp import polly_plan

    assert "except a result reshaped on screen from a sample" in polly_plan.SYSTEM_SECTION
