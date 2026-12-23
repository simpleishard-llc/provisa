# Copyright (c) 2026 Kenneth Stott
# Canary: 8d2f4b61-0e7a-4c93-b5a8-6f1c3e9d2a07
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An open that stalls names where (REQ-2006): each stage of opening a demo sandbox is logged as it
starts and timed as it ends, and a wait on a materialize store's lock names the store. A worldcup
open on cloud-dev ran past ten minutes with no line at all to say where."""

# Requirements: REQ-2006

from __future__ import annotations

import ast
import fcntl
import logging
import threading
import time
from pathlib import Path

import pytest

from provisa.api import app, demo_sandbox
from provisa.federation import materialize_broker
from provisa.security.redaction import redact


@pytest.mark.asyncio
async def test_a_stage_is_named_as_it_starts_and_timed_as_it_ends(caplog):
    with caplog.at_level(logging.WARNING, logger=demo_sandbox.__name__):
        async with demo_sandbox._stage("sbx1", "worldcup", "its runtime"):
            assert caplog.messages == ["demo sandbox sbx1 of worldcup: its runtime ..."]
    assert caplog.messages[-1].startswith("demo sandbox sbx1 of worldcup: its runtime took ")


@pytest.mark.asyncio
async def test_a_stage_that_fails_is_still_timed(caplog):
    with caplog.at_level(logging.WARNING, logger=demo_sandbox.__name__):
        with pytest.raises(RuntimeError):
            async with demo_sandbox._stage("sbx1", "worldcup", "the template's store"):
                raise RuntimeError("copy failed")
    assert caplog.messages[-1].startswith(
        "demo sandbox sbx1 of worldcup: the template's store took"
    )


def test_an_uncontended_store_lock_says_nothing(tmp_path, caplog):
    path = tmp_path / "materialize.duckdb.lock"
    with (
        open(path, "a+") as mine,
        caplog.at_level(logging.WARNING, logger=materialize_broker.__name__),
    ):
        materialize_broker._lock_exclusive(mine.fileno(), str(path))
    assert caplog.messages == []


def test_a_held_store_lock_names_the_store_while_it_waits(tmp_path, caplog):
    path = tmp_path / "materialize.duckdb.lock"
    holder = open(path, "a+")
    fcntl.flock(holder.fileno(), fcntl.LOCK_EX)

    def release() -> None:
        time.sleep(0.3)
        fcntl.flock(holder.fileno(), fcntl.LOCK_UN)

    threading.Thread(target=release).start()
    try:
        with (
            open(path, "a+") as mine,
            caplog.at_level(logging.WARNING, logger=materialize_broker.__name__),
        ):
            materialize_broker._lock_exclusive(mine.fileno(), str(path))
    finally:
        holder.close()
    assert caplog.messages[0] == f"waiting on the materialize store lock {path}"
    assert caplog.messages[1].startswith(f"materialize store lock {path}: waited ")


def _spelled(node: ast.expr) -> str:
    """A stage's or a step's name as the log writes it: a constant, a module constant, or an
    f-string whose placeholders stand for an environment's name."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return getattr(demo_sandbox, node.id)
    assert isinstance(node, ast.JoinedStr), ast.dump(node)
    return "".join(part.value if isinstance(part, ast.Constant) else "prod" for part in node.values)


def _timed_names() -> list[str]:
    """Every stage an open names (demo_sandbox._stage) and every step a runtime build names
    (step_clock.step), read from their source."""
    names = []
    for module in (demo_sandbox, app):
        for node in ast.walk(ast.parse(Path(module.__file__).read_text())):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and func.id == "_stage" and len(node.args) == 3:
                names.append(_spelled(node.args[2]))
            elif (
                isinstance(func, ast.Attribute)
                and func.attr == "step"
                and isinstance(func.value, ast.Name)
                and func.value.id == "step_clock"
            ):
                names.append(_spelled(node.args[0]).split(": ", 1)[-1])
    return names


def test_every_stage_of_an_open_reads_whole_in_the_redacted_log():
    """Each stage's seconds, and the open's one line, read whole once the log is redacted: a name
    that writes a credential word (``secrets``) made the redactor read the line as naming a
    credential field and hide every number and quoted span in it (REQ-2087), and the open's line
    lost its seconds and its ``its runtime`` stage."""
    names = _timed_names()
    assert "its runtime" in names and len(names) > 20, names
    for name in names:
        said = f"demo sandbox sbx1 of alpha: {name} took 1.5s"
        assert redact(said) == said, said
    times = demo_sandbox.OpenTimes()
    times.stages = [(name, 1.5) for name in names]
    times.spent[demo_sandbox._FINISH] = demo_sandbox._seconds(
        [("the refreshes that built its views' history", 0.1), ("its runtime", 2.5)]
    )
    times.stages.append((demo_sandbox._FINISH, 3.0))
    line = f"demo sandbox sbx1 of alpha opened in {times.line()}"
    assert redact(line) == line, redact(line)
