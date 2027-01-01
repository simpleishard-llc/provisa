# Copyright (c) 2026 Kenneth Stott
# Canary: 1f221623-9486-4ef2-93e6-16c9c9d57ff1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-858 (amended 2026-11-06): a registered command answers for a table's freshness.

The command is called for real over the real state store; only what it answers is stood in for
(``action_exec.invoke_command``, the one governed path, whose callers' arguments are checked)."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from provisa.audit.context import audit_identity_scope, current_audit_identity
from provisa.core import connection_loop, freshness_contract
from provisa.core.freshness_contract import FreshnessContract
from provisa.core.models import Function, FunctionArgument, ProvisaConfig, Webhook
from provisa.core.read_refusal import FreshnessUnknown
from provisa.core.request_context import (
    require_current_org,
    reset_current_org,
    set_current_org,
)
from provisa.core.schema_org import node_freshness_state
from provisa.events import probes, queue
from provisa.events.handlers import make_source_build
from provisa.events.nodes import source_node
from provisa.events.processor import SourceTableProcessor
from provisa.federation import freshness_command, replica_state
from provisa.federation.replica_state import RetryPolicy
from provisa.freshness import Command, Freshness, Transitive, evaluate, gate_source, source_subject

pytestmark = pytest.mark.unit

NAME = "orders_version"
KEY = ("sales", "public", "orders")
NODE = source_node(*KEY)
CONTRACT = {"min_interval": 60.0, "time_limit": 5.0, "role": "freshness_reader"}


# -- the strategy ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seen", "state"),
    [
        (dict(token="v1", baseline="v1"), Freshness.FRESH),
        (dict(token="v2", baseline="v1"), Freshness.STALE),
        (dict(token="v1", baseline=None), Freshness.STALE),
        (dict(error="it failed", baseline="v1"), Freshness.UNKNOWN),
        (dict(baseline="v1"), Freshness.UNKNOWN),
        (dict(token="v1", baseline="v1", ok=False), Freshness.FAILED),
    ],
)
def test_a_command_compares_its_token_and_is_unknown_without_one(seen, state):
    assert evaluate(source_subject(100.0, **seen), Command(), 1000.0).state is state


def test_within_its_ttl_the_command_is_not_consulted_and_past_it_unknown_stays_unknown():
    subject = source_subject(100.0, baseline="v1", error="it failed")
    assert evaluate(subject, Command(60.0), 130.0).is_fresh
    past = evaluate(subject, Command(60.0), 1000.0)
    assert past.state is Freshness.UNKNOWN and past.reason == "it failed"


def test_an_unknown_upstream_makes_what_is_derived_from_it_unknown_not_stale():
    upstream = source_subject(100.0, error="it failed")
    derived = source_subject(100.0, token="v1", baseline="v1", upstream=(upstream,))
    verdict = evaluate(derived, Transitive(Command()), 1000.0)
    assert verdict.state is Freshness.UNKNOWN and verdict.reason == "upstream unknown: it failed"


@pytest.mark.parametrize(("signal", "ttl"), [("probe", None), ("ttl_probe", 60)])
def test_a_gated_table_that_names_a_command_is_judged_by_it(signal, ttl):
    source = SimpleNamespace(id="sales", change_signal=signal, cache_ttl=ttl, freshness_gate=True)
    table = SimpleNamespace(
        table_name="orders",
        change_signal=None,
        cache_ttl=None,
        freshness_gate=None,
        probe_type="command",
    )
    verdict = gate_source(source, source_subject(100.0, error="late"), 1000.0, table)
    assert verdict.state is Freshness.UNKNOWN


# -- the contract ------------------------------------------------------------------------------


def _function(**kw) -> Function:
    base = dict(
        name=NAME,
        source_id="sales",
        schema_name="public",
        function_name=NAME,
        returns="",
        arguments=[FunctionArgument(name="subject", type="text")],
        kind="query",
        freshness_contract=CONTRACT,
    )
    return Function(**{**base, **kw})


def test_a_read_only_command_of_one_text_argument_keeps_the_contract():
    assert _function().freshness_contract == FreshnessContract(**CONTRACT)
    hook = Webhook(
        name=NAME,
        url="https://api.example.com/version",
        kind="query",
        arguments=[FunctionArgument(name="subject", type="String")],
        freshness_contract=CONTRACT,
    )
    assert hook.freshness_contract is not None


@pytest.mark.parametrize(
    ("broken", "why"),
    [
        (dict(kind="mutation"), "not read-only"),
        (dict(arguments=[]), "exactly one text argument"),
        (dict(arguments=[FunctionArgument(name="n", type="integer")]), "exactly one text"),
        (
            dict(
                arguments=[
                    FunctionArgument(name="a", type="text"),
                    FunctionArgument(name="b", type="text"),
                ]
            ),
            "exactly one text argument",
        ),
        (dict(impl_kind="http", binding={"url": "https://x.example.com"}), "takes a relation"),
        (dict(output_columns=[]), "returns nothing"),
    ],
)
def test_a_command_that_cannot_keep_the_contract_is_refused_by_name(broken, why):
    with pytest.raises(ValueError, match=why):
        _function(**broken)


@pytest.mark.parametrize(
    "broken", [dict(min_interval=0), dict(time_limit=0), dict(role=""), dict(retries=3)]
)
def test_a_contract_states_an_interval_a_limit_and_a_role_and_nothing_else(broken):
    with pytest.raises(ValueError):
        FreshnessContract(**{**CONTRACT, **broken})


def _refusal(**kw) -> str | None:
    base = dict(
        named="table 'orders'",
        probe_type="command",
        freshness_command=NAME,
        is_view=False,
        change_signal="probe",
        commands={NAME: {"freshness_contract": CONTRACT}, "plain": {"freshness_contract": None}},
    )
    return freshness_contract.refusal(**{**base, **kw})


def test_a_table_names_a_command_that_declares_the_contract():
    assert _refusal() is None
    assert _refusal(probe_type=None, freshness_command=None) is None


@pytest.mark.parametrize(
    ("broken", "why"),
    [
        (dict(freshness_command="plain"), "does not declare the freshness contract"),
        (dict(freshness_command="gone"), "is not registered"),
        (dict(freshness_command=None), "names no freshness_command"),
        (dict(probe_type="count"), "must be 'command'"),
        (dict(is_view=True), "is a view"),
        (dict(change_signal="ttl"), "asks no command"),
        (dict(change_signal="kafka"), "asks no command"),
    ],
)
def test_a_table_no_command_can_answer_for_is_refused_saying_why(broken, why):
    refused = _refusal(**broken)
    assert refused is not None and why in refused


def _config(**kw) -> ProvisaConfig:
    table = dict(
        source_id="sales",
        domain_id="d",
        schema="public",
        table="orders",
        columns=[],
        change_signal="probe",
        probe_type="command",
        freshness_command=NAME,
    )
    return ProvisaConfig(
        sources=[
            dict(
                id="sales",
                type="postgresql",
                host="h",
                port=5432,
                database="d",
                username="u",
                password="p",
            )
        ],
        domains=[dict(id="d", description="")],
        tables=[{**table, **kw.pop("table", {})}],
        roles=[
            dict(
                id="freshness_reader",
                description="Asks commands for versions",
                capabilities=[],
                domain_access=["*"],
            )
        ],
        functions=[kw.pop("function", _function())],
    )


def test_a_configuration_is_refused_at_load_for_a_command_that_cannot_answer():
    from provisa.core.config_loader import _validate_freshness_commands

    _validate_freshness_commands(_config())
    with pytest.raises(ValueError, match="does not declare"):
        _validate_freshness_commands(_config(function=_function(freshness_contract=None)))
    with pytest.raises(ValueError, match="unknown role"):
        _validate_freshness_commands(
            _config(function=_function(freshness_contract={**CONTRACT, "role": "nobody"}))
        )


# -- the probe type ----------------------------------------------------------------------------


def _resolved(source_type: str, signal: str = "probe") -> str:
    return probes.resolve_probe_type(
        "command", source_type=source_type, change_signal=signal, has_watermark=False
    )


def test_a_command_answers_for_any_polled_source_whatever_that_source_can_be_asked():
    assert _resolved("postgresql") == _resolved("csv") == _resolved("google_workspace") == "command"
    assert probes.probe_shape("command") == "replace"
    assert probes.can_probe("command")
    for refused in (("ingest", "probe"), ("postgresql", "ttl")):
        with pytest.raises(ValueError):
            _resolved(*refused)


async def test_the_command_is_asked_before_a_tables_files_are():
    async def answer():
        return "v1"

    probe = probes.build_probe(
        "command", source_path="/data", file_glob="*.csv", loader_probe=answer
    )
    assert await probe() == "v1"


# -- asking it ---------------------------------------------------------------------------------


class _Command:
    """The command as it is called: what it answers now, and each call it was given."""

    def __init__(self) -> None:
        self.answers: object = [{"version": "v1"}]
        self.takes = 0.0
        self.calls: list[dict] = []

    async def invoke(self, name, args, state, role_id, *, capped=True):
        identity = current_audit_identity()
        self.calls.append(
            dict(name=name, args=args, role=role_id, user=identity and identity.user_id)
        )
        await asyncio.sleep(self.takes)
        if isinstance(self.answers, Exception):
            raise self.answers
        return self.answers, None


@pytest.fixture
def command(monkeypatch):
    stand_in = _Command()
    monkeypatch.setattr("provisa.api.data.action_exec.invoke_command", stand_in.invoke)
    return stand_in


@pytest.fixture
def plane(control_plane):
    token = set_current_org("default")
    yield control_plane
    reset_current_org(token)


class _Server:
    """A server's state: what it holds of an org is read with that org bound (api.org_runtime)."""

    tracked_webhooks: dict = {}

    def __init__(self, tenant_db, functions):
        self.tenant_db = tenant_db
        self.functions = functions

    @property
    def tracked_functions(self) -> dict:
        require_current_org()
        return self.functions


def _server(plane, **contract):
    """A server of the org: its own handle on the one control plane."""
    declared = {
        "arguments": [{"name": "subject", "type": "text"}],
        "freshness_contract": {**CONTRACT, **contract},
    }
    return _Server(plane.org(), {NAME: declared})


SOURCE = SimpleNamespace(id=KEY[0])
TABLE = SimpleNamespace(
    schema_name=KEY[1], table_name=KEY[2], probe_type="command", freshness_command=NAME
)


async def _ask(server) -> str:
    return (await freshness_command.ask(server, SOURCE, TABLE)).token


async def _row(server):
    async with server.tenant_db.acquire() as conn:
        return (
            await conn.execute_core(
                select(node_freshness_state).where(node_freshness_state.c.node == NODE)
            )
        ).fetchone()


async def _let_the_interval_pass(server) -> None:
    from datetime import timedelta

    async with server.tenant_db.acquire() as conn:
        await conn.execute_core(
            update(node_freshness_state).values(
                command_asked_at=node_freshness_state.c.command_asked_at - timedelta(seconds=61)
            )
        )


async def test_it_is_given_the_table_and_run_as_its_contracts_role_not_its_readers(plane, command):
    with audit_identity_scope("alice", "http"):
        token = await _ask(_server(plane))
    assert token == f"{NAME}:v1"
    assert command.calls == [
        dict(
            name=NAME,
            args={"subject": "sales.public.orders"},
            role="freshness_reader",
            user=f"freshness:{NODE}",
        )
    ]


async def test_one_server_of_several_asks_and_the_others_take_its_answer(plane, command):
    command.takes = 0.3
    servers = [_server(plane) for _ in range(3)]
    answers = await asyncio.gather(*(_ask(s) for s in servers for _ in range(3)))
    assert set(answers) == {f"{NAME}:v1"} and len(command.calls) == 1


async def test_it_is_called_no_more_often_than_its_minimum_interval(plane, command):
    server = _server(plane)
    first = await freshness_command.ask(server, SOURCE, TABLE)
    command.answers = [{"version": "v2"}]
    again = await freshness_command.ask(server, SOURCE, TABLE)
    assert again == first and len(command.calls) == 1
    await _let_the_interval_pass(server)
    assert await _ask(server) == f"{NAME}:v2" and len(command.calls) == 2


@pytest.mark.parametrize(
    ("answers", "why"),
    [
        (RuntimeError("the warehouse is down"), "failed: the warehouse is down"),
        ([], "0 row"),
        ([{"version": "v1"}, {"version": "v2"}], "2 row"),
        ([{"version": "v1", "at": "now"}], "2 column"),
        ([{"version": None}], "no version token"),
        ([{"version": ""}], "no version token"),
        ([{"version": {"v": 1}}], "no version token"),
    ],
)
async def test_a_failure_or_an_answer_outside_the_contract_is_unknown_with_its_error(
    plane, command, answers, why
):
    server = _server(plane)
    command.answers = answers
    with pytest.raises(FreshnessUnknown, match=why) as refused:
        await _ask(server)
    assert refused.value.params["table"] == "sales.public.orders"
    shown = await freshness_command.last_error(server, KEY, NAME)
    assert shown is not None and why in shown
    # Everyone who asks within the interval is told the same, and the command is left alone.
    with pytest.raises(FreshnessUnknown, match=why):
        await _ask(_server(plane))
    assert len(command.calls) == 1
    # Its next answer clears the error.
    await _let_the_interval_pass(server)
    command.answers = [{"version": "v1"}]
    await _ask(server)
    assert await freshness_command.last_error(server, KEY, NAME) is None


async def test_an_answer_past_the_time_limit_is_unknown_to_whoever_waited(plane, command):
    command.takes = 30
    servers = [_server(plane, time_limit=0.3) for _ in range(2)]
    ended = await asyncio.gather(*(_ask(s) for s in servers), return_exceptions=True)
    assert all(isinstance(e, FreshnessUnknown) for e in ended)
    assert all("did not answer within 0.3s" in str(e) for e in ended)
    assert len(command.calls) == 1


def _read_on_a_thread_of_its_own(server, ended) -> threading.Thread:
    """A reader as a request is: its own thread and event loop, gone once ``ended`` says so."""

    async def _read() -> None:
        reading = asyncio.create_task(_ask(server))
        await asyncio.to_thread(ended.wait)
        reading.cancel()

    def _main() -> None:
        token = set_current_org("default")
        try:
            asyncio.run(_read())
        finally:
            reset_current_org(token)

    thread = threading.Thread(target=_main)
    thread.start()
    return thread


async def _until(held) -> None:
    async with asyncio.timeout(10):
        while not await held():
            await asyncio.sleep(0.02)


async def test_a_reader_that_leaves_ends_its_own_wait_and_not_the_call(plane, command):
    command.takes = 0.5
    server, left = _server(plane), threading.Event()
    reader = _read_on_a_thread_of_its_own(server, left)

    async def called():
        return bool(command.calls)

    await _until(called)
    waiting = asyncio.create_task(_ask(_server(plane)))
    left.set()
    await asyncio.to_thread(reader.join)  # its thread and its loop are gone; the call is not
    assert (await _row(server)).command_answered_at is None
    assert await waiting == f"{NAME}:v1"
    row = await _row(server)
    assert (row.command_token, row.command_error) == ("v1", None)
    assert len(command.calls) == 1


async def test_a_readers_own_time_limit_ends_its_wait_and_the_call_is_recorded(plane, command):
    command.takes = 0.5
    server = _server(plane)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.2):
            await _ask(server)

    async def recorded():
        return (await _row(server)).command_answered_at is not None

    await _until(recorded)
    assert (await _row(server)).command_token == "v1"
    assert await _ask(server) == f"{NAME}:v1" and len(command.calls) == 1


async def test_a_call_its_server_stops_is_recorded_as_ended(plane, command):
    command.takes = 30
    server = _server(plane)
    reading = asyncio.create_task(_ask(server))

    async def called():
        return bool(command.calls)

    await _until(called)
    await asyncio.to_thread(connection_loop.shutdown_background)
    with pytest.raises(FreshnessUnknown, match="stopped"):
        await reading
    row = await _row(server)
    assert row.command_answered_at is not None and "stopped" in row.command_error


async def test_a_call_whose_server_died_is_taken_over_once_its_time_and_interval_have_passed(
    plane, command
):
    server = _server(plane, time_limit=0.2)
    await _ask(server)
    async with server.tenant_db.acquire() as conn:
        await conn.execute_core(
            update(node_freshness_state).values(command_answered_at=None, command_token=None)
        )
    with pytest.raises(FreshnessUnknown, match="did not answer"):
        await _ask(server)
    await _let_the_interval_pass(server)
    assert await _ask(server) == f"{NAME}:v1" and len(command.calls) == 2


async def test_a_command_that_no_longer_declares_the_contract_is_not_called(plane, command):
    server = _server(plane)
    server.tracked_functions[NAME]["freshness_contract"] = None
    with pytest.raises(FreshnessUnknown, match="does not declare the freshness contract"):
        await _ask(server)
    server.tracked_functions.clear()
    with pytest.raises(FreshnessUnknown, match="is not registered"):
        await _ask(server)
    assert command.calls == []
    assert await freshness_command.last_error(server, KEY, NAME) is not None
    assert await _ask(_server(plane)) == f"{NAME}:v1"  # called as soon as it can be


async def test_another_commands_answer_is_not_this_ones(plane, command):
    server = _server(plane)
    server.tracked_functions["other"] = server.tracked_functions[NAME]
    await _ask(server)
    other = SimpleNamespace(**{**vars(TABLE), "freshness_command": "other"})
    answer = await freshness_command.ask(server, SOURCE, other)
    assert answer.token == "other:v1" and len(command.calls) == 2


# -- the event loop ----------------------------------------------------------------------------


@pytest.fixture
async def polled(plane, command):
    """The table's node, its copy built and kept with the token the command gives now."""
    server = _server(plane)
    probe = freshness_command.transport(server, SOURCE, TABLE)
    kicks: list[int] = []
    node = SourceTableProcessor(
        NODE,
        db=server.tenant_db,
        change_signal="ttl_probe",
        watermark_column=None,
        dependents_of=lambda _node: [],
        name=f"source:{NODE}",
        land=make_source_build(
            db=server.tenant_db,
            key=KEY,
            store_of=lambda: "store-a",
            kick=lambda: kicks.append(1),
        ),
        probe_type="command",
        probe_factory=lambda: probe,
        probe_decides=True,
    )
    async with server.tenant_db.acquire() as conn:
        await replica_state.request_build(conn, KEY, "model")
        await replica_state.claim(
            conn, KEY, holder="t:1", now=datetime.now(UTC), retry=RetryPolicy(60, 3600)
        )
        await replica_state.record_completed(
            conn,
            KEY,
            rows_copied=1,
            method="stream_batches",
            content_hash=None,
            store="store-a",
            next_refresh_at=None,
            now=datetime.now(UTC),
            source_token=None,
            built_columns=[["id", "integer"]],
            kept_for_good=False,
        )
        await queue.set_probe_baseline(conn, NODE, await node.source_token())
    return SimpleNamespace(server=server, node=node, probe=probe)


async def _verified_at(polled):
    async with polled.server.tenant_db.acquire() as conn:
        record = await replica_state.read(conn, KEY)
    assert record is not None
    return record.verified_at


async def test_an_unchanged_token_verifies_the_copy_as_of_when_the_command_was_asked(polled):
    assert await polled.node.inject(polled.probe) is None
    assert await _verified_at(polled) == (await _row(polled.server)).command_asked_at


async def test_a_changed_token_posts_the_tables_change(polled, command):
    await _let_the_interval_pass(polled.server)
    command.answers = [{"version": "v2"}]
    assert await polled.node.inject(polled.probe) is not None


async def test_an_unknown_answer_neither_posts_a_change_nor_verifies_the_copy(polled, command):
    await _let_the_interval_pass(polled.server)
    command.answers = RuntimeError("down")
    assert await polled.node.inject(polled.probe) is None
    assert await _verified_at(polled) is None
    # A build made meanwhile knows nothing of what it read, so the next answer is a change.
    assert await polled.node.source_token() is None
