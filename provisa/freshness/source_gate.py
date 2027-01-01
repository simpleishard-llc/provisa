# Copyright (c) 2026 Kenneth Stott
# Canary: da6a7012-4864-4866-89c3-cb788818658a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Source-level freshness gate (REQ-860).

Freshness gating, which existed only on MV (REQ-859), applies to a Source too: when a
Source declares ``freshness_gate=True``, a query reading a table from that source is gated
by a freshness decision before execution. This module builds the Source's freshness
:class:`Strategy` from its ``change_signal`` + ``cache_ttl`` (the same predicate machinery MV
uses, REQ-856/858) and exposes a pure ``gate_source`` decision. Triggering the refresh/produce
path on a stale/failed verdict is the caller's responsibility (REQ-856) — see
``provisa/federation/plan.py`` where the gate feeds the residency prep phase.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from provisa.freshness.adapters import StateSubject
from provisa.freshness.decision import Decision
from provisa.freshness.predicate import Command, Probe, Strategy, Ttl, TtlThenProbe, evaluate

if TYPE_CHECKING:
    from provisa.core.models import Source, Table
    from provisa.freshness.subject import FreshnessSubject


def reads_gated(source: Source, table: Table) -> bool:
    """Whether reads of ``table`` wait on its freshness (REQ-860): the guarantee is on, the table's
    own value else its source's, and its change signal, resolved the same way, has a freshness
    predicate a read can ask. The signals fed by a change (native, debezium, kafka, signal) have
    none: their change path keeps the copy, and the guarantee has no effect."""
    from provisa.core.change_signal import POLL_SIGNALS  # noqa: PLC0415
    from provisa.core.replicate import resolved_freshness_gate  # noqa: PLC0415

    signal = table.change_signal if table.change_signal is not None else source.change_signal
    return signal in POLL_SIGNALS and resolved_freshness_gate(source, table)


def source_strategy(source: Source, table: Table | None = None) -> Strategy:
    """Map a Source's ``change_signal`` + ``cache_ttl`` to a freshness :class:`Strategy` (REQ-860),
    each as ``table`` overrides it.

    Mirrors how MV maps ``freshness_mode`` + ``refresh_interval``:

    - ``ttl``       → :class:`Ttl` (requires ``cache_ttl``)
    - ``probe``     → :class:`Probe`
    - ``ttl_probe`` → :class:`TtlThenProbe` (requires ``cache_ttl``)

    A table whose probe_type is ``command`` is judged by :class:`Command` under either probing
    signal (REQ-858).

    Gating requires a strategy the predicate can build (the model's ``freshness_gate`` comment):
    a TTL-based signal with no ``cache_ttl`` is unconfigured and raises — never a silent default.
    Push change_signals (native/debezium/kafka) carry no read-time freshness predicate and raise.
    """
    signal, ttl, named = source.change_signal, source.cache_ttl, f"source {source.id!r}"
    if table is not None:
        named = f"table {table.table_name!r} ({named})"
        signal = table.change_signal if table.change_signal is not None else signal
        ttl = table.cache_ttl if table.cache_ttl is not None else ttl
    try:
        return _strategy(signal, ttl, command=table is not None and table.probe_type == "command")
    except ValueError as e:
        raise ValueError(f"{named}: {e}") from e


def _strategy(signal: str, ttl: int | None, *, command: bool) -> Strategy:
    if signal == "probe":
        return Command() if command else Probe()
    if signal not in ("ttl", "ttl_probe"):
        raise ValueError(
            f"change_signal={signal!r} has no read-time freshness predicate "
            "(freshness_gate supports ttl | probe | ttl_probe)"
        )
    if ttl is None:
        raise ValueError(f"freshness_gate with change_signal={signal!r} requires cache_ttl")
    if signal == "ttl":
        return Ttl(float(ttl))
    return Command(float(ttl)) if command else TtlThenProbe(float(ttl))


def source_subject(
    refreshed_at: float | None,
    *,
    ok: bool = True,
    token: str | None = None,
    baseline: str | None = None,
    upstream: tuple = (),
    error: str | None = None,
) -> StateSubject:
    """A Source's observed residency state as a :class:`FreshnessSubject` (REQ-857/859).

    Thin wrapper over :class:`StateSubject`: the Source model holds no runtime residency state
    (that lives in the materialization store), so the caller supplies the observed values —
    ``refreshed_at`` (unix ts, None = never landed), ``ok`` (last land outcome), and the PROBE
    ``token``/``baseline`` when the source produces a change token, or the ``error`` of the
    freshness command that gave none (REQ-858).
    """
    return StateSubject(
        refreshed_at=refreshed_at,
        ok=ok,
        token=token,
        baseline=baseline,
        upstream_subjects=upstream,
        error=error,
    )


def gate_source(
    source: Source, subject: FreshnessSubject, now: float, table: Table | None = None
) -> Decision:
    """Evaluate the read gate of a freshness-gated Source (REQ-860), or of ``table`` where given,
    by its own settings where it has them. Pure — no side effects.

    Fails loud if called on one that has not opted into gating: the caller must not gate it.
    """
    gated = source.freshness_gate if table is None else reads_gated(source, table)
    if not gated:
        named = f"source {source.id!r}" if table is None else f"table {table.table_name!r}"
        raise ValueError(f"{named}: gate_source called but freshness_gate is False")
    return evaluate(subject, source_strategy(source, table), now)
