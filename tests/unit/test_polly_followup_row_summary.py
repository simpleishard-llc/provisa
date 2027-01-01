# Copyright (c) 2026 Kenneth Stott
# Canary: 7d3e1b52-9a64-4c8f-b2e0-51f6c8a9d374
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2434: the end of a row answer's call tells the browser how many rows it gave and whether
rows were left out, so Polly's panel can offer Apply to all the data for a partial result. Every
other call's end is unchanged. On every vendor path."""

# Requirements: REQ-2434

from provisa.api.mcp import tools as mcp_tools
from tests.unit.test_mcp_chat import (  # noqa: F401  (autouse fixture: the readiness check needs a key)
    _a_configured_vendor_key,
)
from tests.unit.test_polly_lookups_together import ask, tools  # noqa: F401  (fixtures)


def _ends(events):
    return {e["id"]: e for e in events if e["type"] == "tool_result"}


async def test_a_partial_result_s_end_says_so(ask, tools):  # noqa: F811
    def _work(name, args):
        if name == "run_sql":
            return mcp_tools.capped_rows(list(range(250)), 100, columns=["n"])
        return args["schema"]

    tools(_work)
    turn, _told = ask(("run_sql", {"sql": "SELECT n FROM t"}), ("list_tables", {"schema": "a"}))
    ends = _ends([e async for e in turn])
    assert ends["t0"] == {
        "type": "tool_result",
        "id": "t0",
        "name": "run_sql",
        "is_error": False,
        "row_count": 100,
        "total_rows": 250,
        "truncated": True,
        "sampled": False,
    }
    # A call that answers no rows ends as it always has.
    assert ends["t1"] == {
        "type": "tool_result",
        "id": "t1",
        "name": "list_tables",
        "is_error": False,
    }


async def test_a_whole_result_s_end_says_nothing_was_left_out(ask, tools):  # noqa: F811
    tools(lambda _name, _args: mcp_tools.capped_rows(list(range(3)), 100, columns=["n"]))
    turn, _told = ask(("run_sql", {"sql": "SELECT n FROM t"}))
    (end,) = _ends([e async for e in turn]).values()
    assert (end["row_count"], end["total_rows"], end["truncated"]) == (3, 3, False)
    assert end["sampled"] is False


async def test_a_filled_limit_is_a_sample(ask, tools):  # noqa: F811
    """The requirement's 100 sampled rows: the statement's own LIMIT 100 gave 100 rows, all of
    them in the chat, so nothing was left out of the answer and yet it is a sample."""
    tools(lambda _name, _args: mcp_tools.capped_rows(list(range(100)), 100, columns=["n"]))
    turn, _told = ask(("run_sql", {"sql": "SELECT n FROM t ORDER BY n LIMIT 100"}))
    (end,) = _ends([e async for e in turn]).values()
    assert (end["truncated"], end["sampled"]) == (False, True)


async def test_a_limit_not_filled_is_no_sample(ask, tools):  # noqa: F811
    tools(lambda _name, _args: mcp_tools.capped_rows(list(range(40)), 100, columns=["n"]))
    turn, _told = ask(("run_sql", {"sql": "SELECT n FROM t LIMIT 100"}))
    (end,) = _ends([e async for e in turn]).values()
    assert end["sampled"] is False


async def test_tablesample_is_a_sample(ask, tools):  # noqa: F811
    tools(lambda _name, _args: mcp_tools.capped_rows(list(range(12)), 100, columns=["n"]))
    turn, _told = ask(("run_sql", {"sql": "SELECT n FROM t TABLESAMPLE SYSTEM (10)"}))
    (end,) = _ends([e async for e in turn]).values()
    assert end["sampled"] is True


async def test_a_statement_that_does_not_parse_is_not_known_to_be_a_sample(ask, tools):  # noqa: F811
    tools(lambda _name, _args: mcp_tools.capped_rows(list(range(5)), 100, columns=["n"]))
    turn, _told = ask(("run_sql", {"sql": "SELECT n FROM t WHERE (("}))
    (end,) = _ends([e async for e in turn]).values()
    assert end["sampled"] is None


async def test_a_command_s_rows_are_no_sample(ask, tools):  # noqa: F811
    tools(lambda _name, _args: mcp_tools.capped_rows(list(range(5)), 100))
    turn, _told = ask(("call_command", {"name": "gds.pageRank.stream", "arguments": {}}))
    (end,) = _ends([e async for e in turn]).values()
    assert (end["row_count"], end["sampled"]) == (5, False)


async def test_a_failed_row_call_s_end_carries_no_counts(ask, tools):  # noqa: F811
    def _fail(_name, _args):
        raise ValueError("no such table t")

    tools(_fail)
    turn, _told = ask(("run_sql", {"sql": "SELECT n FROM t"}))
    (end,) = _ends([e async for e in turn]).values()
    assert end == {"type": "tool_result", "id": "t0", "name": "run_sql", "is_error": True}
