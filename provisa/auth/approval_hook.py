# Copyright (c) 2026 Kenneth Stott
# Canary: 79e8861e-37fd-4012-b630-a8ae2f7098e1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ABAC approval hook — external policy evaluation before query execution."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import httpx

# Requirements: REQ-203, REQ-204, REQ-246, REQ-247


class FallbackPolicy(str, Enum):  # REQ-556
    ALLOW = "allow"
    DENY = "deny"


class HookType(str, Enum):  # REQ-246
    WEBHOOK = "webhook"
    GRPC = "grpc"
    UNIX_SOCKET = "unix_socket"


@dataclass
class ApprovalRequest:  # REQ-555
    """Payload sent to the approval hook (REQ-203)."""

    user: str
    roles: list[str]
    tables: list[str]
    columns: list[str]
    operation: str
    session_vars: dict[str, str] = field(default_factory=dict)
    # REQ-1924: a command call's name and the arguments it is called with; empty for a query.
    command: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ApprovalResponse:  # REQ-555
    """Result from the approval hook (REQ-203).

    ``additional_filter`` is an optional SQL condition held on every covered table of the request
    (``compiler.approval_filter``).

    Only True approves. An answer that says neither true nor false, or whose filter is no text, is
    a denial that says so, whichever hook gave it: read as truth, ``"false"`` would approve.
    """

    approved: bool
    reason: str = ""
    additional_filter: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.approved, bool):
            self.approved, self.reason = False, "its answer is neither true nor false"
        elif self.approved and self.additional_filter is not None:
            if not isinstance(self.additional_filter, str) or not self.additional_filter.strip():
                self.approved, self.reason = False, "its filter is not one condition"


def _answered(response: httpx.Response) -> ApprovalResponse:
    """What an HTTP hook answered. A body that is no JSON object approves nothing: it is an answer,
    so the fallback, which is for a hook that gives none, does not stand in for it."""
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        return ApprovalResponse(approved=False, reason="its answer is not a JSON object")
    return ApprovalResponse(
        approved=answer.get("approved"),  # pyright: ignore[reportArgumentType]  # judged there
        reason=str(answer.get("reason", "")),
        additional_filter=answer.get("additional_filter"),
    )


@dataclass
class ApprovalHookConfig:  # REQ-247
    """Configuration for the approval hook."""

    type: HookType = HookType.WEBHOOK
    url: str = ""
    socket_path: str = ""
    timeout_ms: int = 500
    fallback: FallbackPolicy = FallbackPolicy.DENY
    scope: str = ""
    circuit_breaker_threshold: int = 5
    circuit_breaker_cooldown_s: float = 30.0


class CircuitBreaker:  # REQ-556
    """Track consecutive failures; open after threshold, half-open after cooldown.

    Half-open, one call is let through as a trial: it closes the breaker, or opens it for another
    cooldown. A hook is asked from many threads at once (REQ-1882)."""

    def __init__(self, threshold: int = 5, cooldown_s: float = 30.0) -> None:
        self._threshold = threshold
        self._cooldown_s = cooldown_s
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    def admits(self) -> bool:
        """Whether a call may be made now. The trial of a half-open breaker is taken by asking:
        every other call finds it open until the trial ends, or another cooldown passes."""
        with self._lock:
            if self.is_open:
                return False
            if self.is_half_open:
                self._opened_at = time.monotonic()
            return True

    @property
    def is_open(self) -> bool:
        if self._consecutive_failures < self._threshold:
            return False
        if self._opened_at is None:
            return True
        elapsed = time.monotonic() - self._opened_at
        if elapsed >= self._cooldown_s:
            return False  # half-open: allow one attempt
        return True

    @property
    def is_half_open(self) -> bool:
        if self._consecutive_failures < self._threshold:
            return False
        if self._opened_at is None:
            return False
        return (time.monotonic() - self._opened_at) >= self._cooldown_s

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._threshold:
                self._opened_at = time.monotonic()


class ApprovalHook(ABC):  # REQ-203
    """Abstract base for approval hook implementations."""

    @abstractmethod
    async def evaluate(self, request: ApprovalRequest) -> ApprovalResponse: ...


class WebhookApprovalHook(ApprovalHook):  # REQ-246
    """HTTP POST approval hook via httpx."""

    def __init__(self, config: ApprovalHookConfig) -> None:
        self._url = config.url
        self._timeout = config.timeout_ms / 1000.0
        self._fallback = config.fallback
        self._breaker = CircuitBreaker(
            config.circuit_breaker_threshold, config.circuit_breaker_cooldown_s
        )

    async def evaluate(self, request: ApprovalRequest) -> ApprovalResponse:
        if not self._breaker.admits():
            return self._fallback_response("circuit breaker open")

        payload = _request_to_dict(request)
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.post(self._url, json=payload, timeout=self._timeout)
                resp.raise_for_status()
        except Exception:
            self._breaker.record_failure()
            return self._fallback_response("webhook call failed")
        self._breaker.record_success()
        return _answered(resp)

    def _fallback_response(self, reason: str) -> ApprovalResponse:
        if self._fallback == FallbackPolicy.ALLOW:
            return ApprovalResponse(approved=True, reason=f"fallback allow: {reason}")
        return ApprovalResponse(approved=False, reason=f"fallback deny: {reason}")


class GrpcApprovalHook(ApprovalHook):  # REQ-246, REQ-555
    """gRPC approval hook with one persistent channel per instance (REQ-555).

    The channel is grpc's synchronous one, which any thread may call. Each request runs on its own
    thread's event loop (REQ-1882, provisa.core.connection_loop), and a grpc.aio channel answers
    only on the loop that made it: the first request's loop held it, and a call from any other
    request's loop failed and was refused by the fallback (run 45940557737, call 3 of 5)."""

    def __init__(self, config: ApprovalHookConfig) -> None:
        self._url = config.url
        self._timeout = config.timeout_ms / 1000.0
        self._fallback = config.fallback
        self._channel: Any = None
        self._stub: Any = None
        self._channel_lock = threading.Lock()
        self._breaker = CircuitBreaker(
            config.circuit_breaker_threshold, config.circuit_breaker_cooldown_s
        )

    def _ensure_channel(self) -> None:
        with self._channel_lock:
            if self._channel is not None:
                return
            try:
                import grpc  # type: ignore[import-untyped]
                from provisa.auth import approval_pb2_grpc

                self._channel = grpc.insecure_channel(self._url)
                self._stub = approval_pb2_grpc.ApprovalServiceStub(self._channel)
            except ImportError:
                raise RuntimeError("grpcio required for gRPC approval hook")

    async def evaluate(self, request: ApprovalRequest) -> ApprovalResponse:
        if not self._breaker.admits():
            return self._fallback_response("circuit breaker open")

        try:
            self._ensure_channel()
            from provisa.auth import approval_pb2

            proto_req = approval_pb2.ApprovalRequest(  # type: ignore[attr-defined]
                user=request.user,
                roles=list(request.roles),
                tables=list(request.tables),
                columns=list(request.columns),
                operation=request.operation,
                session_vars=dict(request.session_vars),
                command=request.command,
                arguments_json=json.dumps(request.arguments, default=str),
            )
            # Off the event loop: on a connection loop it runs inline, on its request's thread.
            proto_resp = await asyncio.to_thread(
                self._stub.Evaluate, proto_req, timeout=self._timeout
            )
        except Exception:
            self._breaker.record_failure()
            return self._fallback_response("grpc call failed")
        self._breaker.record_success()
        return ApprovalResponse(
            approved=proto_resp.approved,
            reason=proto_resp.reason,
            # proto3 has no unset string: an empty one is no filter.
            additional_filter=proto_resp.additional_filter or None,
        )

    def _fallback_response(self, reason: str) -> ApprovalResponse:
        if self._fallback == FallbackPolicy.ALLOW:
            return ApprovalResponse(approved=True, reason=f"fallback allow: {reason}")
        return ApprovalResponse(approved=False, reason=f"fallback deny: {reason}")


class UnixSocketApprovalHook(ApprovalHook):  # REQ-246
    """HTTP POST over Unix domain socket (for OPA / same-machine sidecars)."""

    def __init__(self, config: ApprovalHookConfig) -> None:
        self._socket_path = config.socket_path
        self._url = config.url or "http://localhost/evaluate"
        self._timeout = config.timeout_ms / 1000.0
        self._fallback = config.fallback
        self._breaker = CircuitBreaker(
            config.circuit_breaker_threshold, config.circuit_breaker_cooldown_s
        )

    async def evaluate(self, request: ApprovalRequest) -> ApprovalResponse:
        if not self._breaker.admits():
            return self._fallback_response("circuit breaker open")

        payload = _request_to_dict(request)
        try:
            transport = httpx.AsyncHTTPTransport(uds=self._socket_path)
            async with httpx.AsyncClient(transport=transport) as client:
                resp = await client.post(self._url, json=payload, timeout=self._timeout)
                resp.raise_for_status()
        except Exception:
            self._breaker.record_failure()
            return self._fallback_response("unix socket call failed")
        self._breaker.record_success()
        return _answered(resp)

    def _fallback_response(self, reason: str) -> ApprovalResponse:
        if self._fallback == FallbackPolicy.ALLOW:
            return ApprovalResponse(approved=True, reason=f"fallback allow: {reason}")
        return ApprovalResponse(approved=False, reason=f"fallback deny: {reason}")


def create_hook(config: ApprovalHookConfig) -> ApprovalHook:  # REQ-246
    """Factory: create the appropriate hook from config."""
    if config.type == HookType.WEBHOOK:
        return WebhookApprovalHook(config)
    if config.type == HookType.GRPC:
        return GrpcApprovalHook(config)
    if config.type == HookType.UNIX_SOCKET:
        return UnixSocketApprovalHook(config)
    raise ValueError(f"Unknown hook type: {config.type}")


def load_approval_hook_config(block: dict | None) -> ApprovalHookConfig | None:  # REQ-247
    """Build an ApprovalHookConfig from the `auth.approval_hook` YAML block (REQ-247).

    Returns None when no block is configured (hook disabled).
    """
    if not block:
        return None
    return ApprovalHookConfig(
        type=HookType(block.get("type", "webhook")),
        url=block.get("url", ""),
        socket_path=block.get("socket_path", ""),
        timeout_ms=int(block.get("timeout_ms", 500)),
        fallback=FallbackPolicy(block.get("fallback", "deny")),
        scope=block.get("scope", ""),
        circuit_breaker_threshold=int(block.get("circuit_breaker_threshold", 5)),
        circuit_breaker_cooldown_s=float(block.get("circuit_breaker_cooldown_s", 30.0)),
    )


def should_check(  # REQ-204
    table_ids: list[str],
    source_ids: list[str],
    config: ApprovalHookConfig,
    *,
    table_hooks: dict[str, bool] | None = None,
    source_hooks: dict[str, bool] | None = None,
) -> bool:
    """Determine whether approval hook should fire for this query.

    Args:
        table_ids: tables referenced in the query.
        source_ids: sources for those tables.
        config: global approval hook config.
        table_hooks: per-table approval_hook flag (table_id -> bool).
        source_hooks: per-source approval_hook flag (source_id -> bool).
    """
    if config.scope == "all":
        return True

    table_hooks = table_hooks or {}
    source_hooks = source_hooks or {}

    for tid in table_ids:
        if table_hooks.get(tid):
            return True

    for sid in source_ids:
        if source_hooks.get(sid):
            return True

    return False


def _request_to_dict(request: ApprovalRequest) -> dict:
    return {
        "user": request.user,
        "roles": request.roles,
        "tables": request.tables,
        "columns": request.columns,
        "operation": request.operation,
        "session_vars": request.session_vars,
        "command": request.command,
        "arguments": request.arguments,
    }
