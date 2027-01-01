# Copyright (c) 2026 Kenneth Stott
# Canary: a1b2c3d4-e5f6-7890-bcde-f01234567890
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Multi-vendor LLM abstraction layer using aisuite."""

from __future__ import annotations

import concurrent.futures
import contextvars
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional, TypeVar
from urllib.parse import urlsplit

from provisa.llm.anthropic_thinking import thinking_off
from provisa.llm.limits import Limits, limits_for

# Requirements: REQ-355, REQ-356, REQ-358

log = logging.getLogger(__name__)

# Default config when operation key is absent from yaml
_DEFAULTS: dict[str, dict] = {
    "table_description": {"vendor": "anthropic", "model": "claude-haiku-4-5-20251001"},
    "column_description": {"vendor": "anthropic", "model": "claude-haiku-4-5-20251001"},
    "relationship_inference": {"vendor": "anthropic", "model": "claude-haiku-4-5-20251001"},
    "sql_generation": {"vendor": "anthropic", "model": "claude-opus-4-6"},
    "table_selection": {"vendor": "anthropic", "model": "claude-haiku-4-5-20251001"},
}


#: How long one model call may take, in seconds. A vendor's own client gives up after anything from
#: 30 seconds to half an hour, depending on the vendor, or never; this holds for all of them. A
#: streamed request is given the time its answer may take (:meth:`ProvisaLLMClient.call_timeout_s`).
CALL_TIMEOUT_S = 300.0

#: The Anthropic SDK's own measure of a request's time (anthropic._base_client,
#: ``_calculate_nonstreaming_timeout``): an answer of 128,000 tokens is expected to take an hour,
#: and a request expected to take over ten minutes is refused unless it is streamed.
_ANTHROPIC_SECONDS_PER_TOKEN = 3600 / 128_000
_ANTHROPIC_WHOLE_REQUEST_S = 600.0

#: What a vendor's ``finish_reason`` says of an answer that stopped at ``max_tokens``.
_CUT_OFF_REASONS = frozenset({"length", "max_tokens"})
#: The host of an OpenAI-wire endpoint that takes OpenRouter's ``reasoning`` request object.
_OPENROUTER_HOST = "openrouter.ai"
#: OpenAI's own host: a custom endpoint there is OpenAI (:meth:`ProvisaLLMClient._is_openai`).
_OPENAI_HOST = "api.openai.com"
#: The roles that write a query from a natural-language question (REQ-355, REQ-356): each call
#: asks its model with reasoning off (:meth:`ProvisaLLMClient._reasoning_off`). A sandbox's roles
#: run the tier's model (REQ-2006, default anthropic/claude-haiku-5.5 on OpenRouter), which reasons
#: by default and spent the whole output budget before any text on every NL surface (cloud
#: 2026-11-30). Their answer is a table list or one query, read off the schema in the prompt.
#: The catalog roles table_description, column_description and glossary_definition answer a
#: sentence or two in a 128- or 256-token budget, which the same model's reasoning spends first.
#: relationship_inference (REQ-413) answers a call's table pairs in the output limit its plan
#: sizes at provisa.discovery.windows.TOKENS_PER_PAIR tokens of answer per pair; the same model's
#: reasoning spent 1,800-2,600 of a 4,096-token budget first and cut the answer off mid-list.
_REASONING_OFF_OPERATIONS = frozenset(
    {
        "table_selection",
        "sql_generation",
        "table_description",
        "column_description",
        "glossary_definition",
        "relationship_inference",
    }
)

#: OpenAI's models that reason by default and call function tools in Chat Completions only with
#: reasoning off. Source: OpenAI's model pages (developers.openai.com/api/docs/models/<id>) and its
#: Responses migration guide ("Starting with GPT-5.4, Chat Completions does not support tool
#: calling with reasoning_effort values other than none"), read 2026-12-24. Not here: the gpt-5.4
#: family, whose default is already none, and GPT-6 Astra and GPT-6.1 on, which call tools only
#: through the Responses API and answer a Chat Completions call with their own refusal.
_OPENAI_TOOLS_NEED_REASONING_OFF = frozenset(
    {"gpt-5.5", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-6-sol", "gpt-6-luna"}
)
#: A dated snapshot of an OpenAI model id: gpt-5.5-2026-04-23.
_OPENAI_SNAPSHOT = re.compile(r"-\d{4}-\d{2}-\d{2}$")

_T = TypeVar("_T")


def openai_tool_reasoning(model: str) -> dict[str, str]:
    """The reasoning setting a call with function tools to OpenAI's own ``model`` must carry:
    ``reasoning_effort: none`` for a model that refuses tools without it, else nothing (models
    before them refuse the setting or the value)."""
    if _OPENAI_SNAPSHOT.sub("", model) in _OPENAI_TOOLS_NEED_REASONING_OFF:
        return {"reasoning_effort": "none"}
    return {}


@dataclass(frozen=True)
class Completion:
    """A completion with what produced it: the vendor and model that answered (the fallback's,
    when the primary failed) and the usage the vendor reported (aisuite's CompletionUsage, OpenAI
    shaped; None when the vendor reported none). A caller held to a role's LLM budget (REQ-1174)
    counts the usage against that model. ``cut_off`` says the answer stopped at its output limit,
    so its text is the start of an answer (:func:`_stopped_at_limit`)."""

    text: str
    vendor: str
    model: str
    usage: Any
    cut_off: bool


class LLMEmptyResponseError(RuntimeError):
    """The provider answered 200 but the message carried no text content. ``answer`` is that
    answer, with no text: its usage was spent, and ``cut_off`` says the output limit is why."""

    def __init__(self, message: str, answer: Completion) -> None:
        super().__init__(message)
        self.answer = answer


class LLMTimeoutError(TimeoutError):
    """The vendor gave no answer within the call's bound, ``seconds``
    (:meth:`ProvisaLLMClient.call_timeout_s`); the message names the model."""

    def __init__(self, message: str, seconds: float) -> None:
        super().__init__(message)
        self.seconds = seconds


def failure(exc: BaseException) -> dict[str, Any]:
    """A failed model call as the product says it: a catalogued ``code`` with its ``params`` (the
    UI's ``serverErrors`` catalog words it in the reader's language) and the English ``message``.
    The vendor's own reason is carried as a param, never as the message."""
    if isinstance(exc, LLMTimeoutError):
        seconds = round(exc.seconds)
        return {
            "code": "llm.no_answer_in_time",
            "params": {"seconds": seconds},
            "message": f"The model gave no answer within {seconds} seconds.",
        }
    if isinstance(exc, LLMEmptyResponseError):
        return {"code": "llm.empty_answer", "params": {}, "message": "The model returned no text."}
    from provisa.core.org_secrets import AiKeyRequired

    if isinstance(exc, AiKeyRequired):
        return {"code": exc.code, "params": exc.params, "message": str(exc)}
    reason = str(exc) or type(exc).__name__
    return {
        "code": "llm.request_failed",
        "params": {"reason": reason},
        "message": f"The request to the model failed: {reason}",
    }


def anthropic_requires_stream(model: str, max_tokens: int) -> bool:
    """Whether the Anthropic SDK sends a request for ``max_tokens`` only as a stream: one it
    expects to take over ten minutes (above 21,333 tokens), or one above the model's own unstreamed
    limit. Sent whole, the SDK refuses it before anything is sent."""
    from anthropic._constants import MODEL_NONSTREAMING_TOKENS

    if max_tokens * _ANTHROPIC_SECONDS_PER_TOKEN > _ANTHROPIC_WHOLE_REQUEST_S:
        return True
    whole_limit = MODEL_NONSTREAMING_TOKENS.get(model)
    return whole_limit is not None and max_tokens > whole_limit


def _stopped_at_limit(finish_reason: Any, usage: Any, max_tokens: int) -> bool:
    """Whether an answer stopped at ``max_tokens``. aisuite's converted vendors (groq, mistral, xai
    and the like) lose ``finish_reason``, and keep the usage that shows it. aisuite's google,
    cohere and ollama providers report neither, so a cut-off there is not seen."""
    if finish_reason in _CUT_OFF_REASONS:
        return True
    used = getattr(usage, "completion_tokens", None)
    return isinstance(used, int) and used >= max_tokens


class ProvisaLLMClient:  # REQ-355, REQ-356, REQ-358
    """Vendor-agnostic LLM client backed by aisuite.

    Reads vendor/model from config `ai_models.<operation>` section.
    Supports a fallback vendor/model tried on primary failure.
    """

    def __init__(
        self,
        operation: str = "column_description",
        *,
        config: dict | None = None,
        api_keys: dict[str, str] | None = None,
    ) -> None:
        from provisa.api.admin._config_io import read_config

        # REQ-1349: `config` is an already-resolved config — the deployment file with the acting
        # org's overrides layered on (provisa.core.org_settings.resolve_org_config). It is passed
        # by request paths that have an org bound; paths with no org (startup, discovery jobs)
        # construct with none and get the deployment config, which is the base in both cases.
        cfg = read_config() if config is None else config
        if config is None:
            # REQ-2006: a sandbox-tier org's roles use the tier's AI models (the resolved config a
            # request path passes carries them already, provisa.core.org_settings).
            from provisa.core.org_settings import merge_org_overrides
            from provisa.core.request_context import current_org
            from provisa.core.sandbox_ai import defaults_for

            cfg = merge_org_overrides(cfg, defaults_for(current_org.get()))

        # REQ-1395, REQ-1398: the org's own per-vendor API keys (provisa.core.org_secrets), keyed
        # by vendor name, as the caller read them for the acting org; a path with no org bound
        # passes none. The key a call is made with is org_secrets.provider_key's answer.
        self._api_keys: dict[str, str] = api_keys or {}
        # REQ-1580: why an endpoint's key held in the organization's vault could not be read
        # (_read_vault_keys), raised by that vendor's call so its fallback is still tried.
        self._vault_failures: dict[str, BaseException] = {}
        # REQ-464: kept to answer the model's limits (provisa.llm.limits), the org's overrides
        # being in this same resolved config.
        self._config = cfg
        self._asks_reasoning_off = operation in _REASONING_OFF_OPERATIONS
        # REQ-1790: custom endpoints (id -> {style, base_url, api_key_env}), keyed by the `id` a
        # role assignment names as its "vendor". A role that names one of these is dispatched to
        # aisuite's openai/anthropic provider (per `style`) with `base_url` overridden, rather
        # than to a vendor aisuite knows by that name.
        self._endpoints = {
            ep["id"]: ep for ep in (cfg.get("ai_endpoints", []) or []) if ep.get("enabled", True)
        }
        ai_models = cfg.get("ai_models", {})
        op_cfg = ai_models.get(operation, {})

        # Support both legacy string format ("claude-haiku-4-5-20251001") and
        # new dict format ({"vendor": "anthropic", "model": "..."})
        if isinstance(op_cfg, str):
            self._vendor = "anthropic"
            self._model = op_cfg
            self._fallback_vendor: Optional[str] = None
            self._fallback_model: Optional[str] = None
        elif isinstance(op_cfg, dict):
            defaults = _DEFAULTS.get(
                operation, {"vendor": "anthropic", "model": "claude-haiku-4-5-20251001"}
            )
            self._vendor = op_cfg.get("vendor") or defaults["vendor"]
            self._model = op_cfg.get("model") or defaults["model"]
            fallback = op_cfg.get("fallback")
            if isinstance(fallback, dict):
                self._fallback_vendor = fallback.get("vendor")
                self._fallback_model = fallback.get("model")
            else:
                self._fallback_vendor = None
                self._fallback_model = None
        else:
            defaults = _DEFAULTS.get(
                operation, {"vendor": "anthropic", "model": "claude-haiku-4-5-20251001"}
            )
            self._vendor = defaults["vendor"]
            self._model = defaults["model"]
            self._fallback_vendor = None
            self._fallback_model = None

    def _make_aisuite_model_id(self, vendor: str, model: str) -> str:
        return f"{vendor}:{model}"

    def _build_messages(self, prompt: str, system: str) -> list[dict]:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return messages

    @property
    def vendor(self) -> str:
        return self._vendor

    @property
    def model(self) -> str:
        return self._model

    def limits(self) -> Limits:
        """The primary model's input and output limits in tokens, and their source (REQ-464)."""
        return limits_for(self._vendor, self._model, self._config)

    def key_problem(self) -> str | None:
        """Why the model cannot be called, as far as that shows with no call made: neither its
        vendor nor its fallback's has the key it needs. None when one has, or needs none."""
        primary = self._vendor_key_problem(self._vendor)
        if primary is None or not self._fallback_vendor:
            return primary
        return None if self._vendor_key_problem(self._fallback_vendor) is None else primary

    def _vendor_key_problem(self, vendor: str) -> str | None:
        from provisa.core.org_secrets import (
            AiKeyRequired,
            endpoint_key_in_vault,
            endpoint_key_now,
            provider_key,
        )

        endpoint = self._endpoints.get(vendor)
        try:
            if endpoint is None:
                provider_key(self._api_keys, vendor)
            else:
                # A key in the organization's vault is read when the call is made (complete).
                endpoint_key_now(
                    self._api_keys, endpoint, resolve=not endpoint_key_in_vault(endpoint)
                )
        except AiKeyRequired:
            return f"{vendor} has no API key"
        return None

    def _wire(self, vendor: str) -> str:
        """The wire ``vendor`` is spoken to on: an endpoint's ``style``, else the vendor itself."""
        endpoint = self._endpoints.get(vendor)
        return endpoint["style"] if endpoint is not None else vendor

    def _is_openai(self, vendor: str) -> bool:
        """Whether ``vendor`` is OpenAI's own API: the vendor itself, or a custom endpoint on
        OpenAI's wire whose host is OpenAI's."""
        endpoint = self._endpoints.get(vendor)
        if endpoint is None:
            return vendor == "openai"
        return (
            endpoint["style"] == "openai"
            and urlsplit(str(endpoint["base_url"])).hostname == _OPENAI_HOST
        )

    def streams(self, vendor: str, model: str, max_tokens: int) -> bool:
        """Whether a request to ``vendor``'s model for ``max_tokens`` is streamed and collected:
        on Anthropic's wire, when its SDK requires it (:func:`anthropic_requires_stream`). The
        OpenAI SDK, and aisuite's other providers, have no such rule and are sent whole."""
        return self._wire(vendor) == "anthropic" and anthropic_requires_stream(model, max_tokens)

    def call_timeout_s(self, vendor: str, model: str, max_tokens: int) -> float:
        """How long one call to ``vendor``'s model may take: :data:`CALL_TIMEOUT_S`, and for a
        streamed request the time the vendor's SDK expects an answer of ``max_tokens`` to take
        (an hour for 128,000 tokens)."""
        if self.streams(vendor, model, max_tokens):
            return max(CALL_TIMEOUT_S, max_tokens * _ANTHROPIC_SECONDS_PER_TOKEN)
        return CALL_TIMEOUT_S

    def _complete_sync(
        self, vendor: str, model: str, prompt: str, system: str, max_tokens: int
    ) -> str:
        return self._respond(
            vendor, model, prompt, system, max_tokens, self._asks_reasoning_off
        ).text

    def _reasoning_off(self, vendor: str, model: str) -> dict[str, Any]:
        """The request arguments that turn ``vendor``'s model's reasoning off, on its wire:
        OpenRouter's ``reasoning`` object with ``enabled: false`` (sent as the OpenAI client's
        ``extra_body``), or on Anthropic's wire (natively or through an Anthropic-style endpoint)
        the off form ``model`` takes (:func:`provisa.llm.anthropic_thinking.thinking_off`). Any
        other wire gets no setting (``{}``)."""
        endpoint = self._endpoints.get(vendor)
        wire = self._wire(vendor)
        if wire == "anthropic":
            return thinking_off(model)
        if wire == "openai" and endpoint is not None:
            if _OPENROUTER_HOST in str(endpoint.get("base_url") or ""):
                return {"extra_body": {"reasoning": {"enabled": False}}}
        # Maintainer decision, 2026-11-04: "leave other vendors on their default." Only wires with
        # a documented switch get one; the rest (openai direct, groq, ollama, lmstudio, other
        # openai-compatible gateways) send no reasoning setting and keep the vendor's default.
        # This is the documented design, not a fallback.
        return {}

    def _output_limit(self, vendor: str, max_tokens: int) -> dict[str, int]:
        """The output limit under the name ``vendor`` takes it by. OpenAI's own API takes
        ``max_completion_tokens`` for every model: it deprecates ``max_tokens``, which its
        reasoning models refuse with a 400. Every other wire takes ``max_tokens``, a custom
        endpoint speaking OpenAI's at another host (OpenRouter, vLLM, LiteLLM) among them. So does
        Azure: its v1 API serves models that take only one name or the other (reasoning models
        refuse ``max_tokens``, gpt-4 turbo ``max_completion_tokens``) under deployment names the
        customer chose, so neither the address nor the name says which to send."""
        if self._is_openai(vendor):
            return {"max_completion_tokens": max_tokens}
        return {"max_tokens": max_tokens}

    def _json_answer(self, vendor: str, schema: dict[str, Any], name: str) -> dict[str, Any]:
        """The request arguments that hold ``vendor``'s answer to one JSON value following
        ``schema`` (an object schema, every property required and no other allowed), on its wire:
        Anthropic's structured output (``output_config.format`` of type ``json_schema``, natively
        or through an Anthropic-style endpoint), or the OpenAI ``response_format`` of type
        ``json_schema``, strict, for OpenAI itself and OpenRouter. Any other wire gets no setting
        (``{}``) and is asked in the prompt alone."""
        endpoint = self._endpoints.get(vendor)
        wire = self._wire(vendor)
        if wire == "anthropic":
            return {"output_config": {"format": {"type": "json_schema", "schema": schema}}}
        if self._is_openai(vendor) or (
            wire == "openai"
            and endpoint is not None
            and _OPENROUTER_HOST in str(endpoint.get("base_url") or "")
        ):
            return {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": name, "schema": schema, "strict": True},
                }
            }
        # As with reasoning (_reasoning_off): only wires with a documented, known-supported way to
        # ask get one. Other OpenAI-compatible gateways (ollama, lmstudio, groq and the like)
        # differ in which response_format they take, so they keep their default.
        return {}

    def _respond(
        self,
        vendor: str,
        model: str,
        prompt: str,
        system: str,
        max_tokens: int,
        reasoning_off: bool = False,
        json_schema: dict[str, Any] | None = None,
        json_name: str = "answer",
    ) -> Completion:
        import aisuite as ai

        asked = self._reasoning_off(vendor, model) if reasoning_off else {}
        if json_schema is not None:
            json_answer = self._json_answer(vendor, json_schema, json_name)
            # Both may set Anthropic's output_config (effort, format): its keys are merged.
            output_config = {
                **asked.get("output_config", {}),
                **json_answer.get("output_config", {}),
            }
            asked |= json_answer
            if output_config:
                asked["output_config"] = output_config

        from provisa.core.org_secrets import (
            endpoint_address,
            endpoint_key_now,
            endpoint_provider_key,
            provider_key,
            sdk_config,
        )

        endpoint = self._endpoints.get(vendor)
        provider_cfg: dict[str, Any]
        if endpoint is not None:
            # REQ-1790: dispatch to the wire protocol named by `style`, pointed at this
            # endpoint's base_url instead of the vendor's own. Its key is the resolver's
            # (provisa.core.org_secrets.endpoint_key_now): the one the organization's keys carry
            # for it (a sandbox's tier endpoint's, REQ-2006), else what its api_key_env names,
            # refused when unset and, on a server of many organizations, when that is the
            # server's environment (REQ-1395).
            unresolved = self._vault_failures.get(vendor)
            if unresolved is not None:
                raise unresolved
            provider_vendor = endpoint["style"]
            provider_cfg = {"base_url": endpoint_address(endpoint)}
            key = endpoint_provider_key(endpoint_key_now(self._api_keys, endpoint))
            if key:
                provider_cfg["api_key"] = key
        else:
            # REQ-1395: the org's stored key, or on an install of one organization the
            # deployment's; refused before anything is sent when there is none.
            key = provider_key(self._api_keys, vendor)
            provider_vendor = vendor
            provider_cfg = {"api_key": key} if key else {}
        model_id = self._make_aisuite_model_id(provider_vendor, model)
        messages = self._build_messages(prompt, system)
        if self.streams(vendor, model, max_tokens):
            response = self._streamed(provider_cfg, model, messages, max_tokens, asked)
        else:
            client = ai.Client({provider_vendor: sdk_config(provider_vendor, provider_cfg)})
            response = client.chat.completions.create(
                model=model_id,
                messages=messages,
                **self._output_limit(vendor, max_tokens),
                **asked,
            )
        choice = response.choices[0]
        content = choice.message.content
        finish_reason = getattr(choice, "finish_reason", None)
        usage = getattr(response, "usage", None)
        cut_off = _stopped_at_limit(finish_reason, usage, max_tokens)
        if content is None:
            raise LLMEmptyResponseError(
                f"{model_id} returned no message content "
                f"(finish_reason={finish_reason!r}, "
                f"max_tokens={max_tokens}); a reasoning model can spend the whole token budget "
                "before emitting text",
                Completion("", vendor, model, usage, cut_off),
            )
        return Completion(content.strip(), vendor, model, usage, cut_off)

    def _streamed(
        self,
        provider_cfg: dict[str, Any],
        model: str,
        messages: list[dict],
        max_tokens: int,
        asked: dict[str, Any],
    ) -> Any:
        """The answer to a request the Anthropic SDK sends only as a stream, as aisuite answers
        one sent whole. aisuite's Anthropic provider cannot stream (it reads a stream as a whole
        message), so its own SDK client streams the request the SDK's documented way for a long
        request (``messages.stream(...)`` then ``get_final_message()``), and its own converter
        turns the collected message into the same response: text, finish reason and usage."""
        from aisuite.provider import ProviderFactory

        from provisa.core.org_secrets import sdk_config

        provider = ProviderFactory.create_provider(
            "anthropic", sdk_config("anthropic", provider_cfg)
        )
        system, converted = provider.converter.convert_request(messages)
        with provider.client.messages.stream(
            model=model, system=system, messages=converted, max_tokens=max_tokens, **asked
        ) as stream:
            message = stream.get_final_message()
        return provider.converter.convert_response(message)

    def _bounded(
        self, call: Callable[[str, str], _T], vendor: str, model: str, timeout_s: float
    ) -> _T:
        """``call(vendor, model)``, given up after ``timeout_s``. On a thread of its own,
        the one way to hold a blocking call in a vendor's client whatever that client does: a
        stalled call's thread ends when its client gives up, and nothing waits for it."""
        answered: concurrent.futures.Future[_T] = concurrent.futures.Future()
        context = contextvars.copy_context()

        def run() -> None:
            try:
                answered.set_result(context.run(call, vendor, model))
            except BaseException as exc:  # handed to the caller, who re-raises it
                answered.set_exception(exc)

        threading.Thread(target=run, name=f"llm-call:{vendor}", daemon=True).start()
        finished, _ = concurrent.futures.wait([answered], timeout=timeout_s)
        if not finished:
            raise LLMTimeoutError(
                f"{vendor}:{model} gave no answer within {timeout_s:g} seconds", timeout_s
            )
        return answered.result()

    def _with_fallback(self, call: Callable[[str, str], _T], max_tokens: int) -> _T:
        """``call(vendor, model)`` on the primary vendor/model, and on its failure on the
        fallback when one is configured. Each is held to its bound for an answer of
        ``max_tokens`` (:meth:`call_timeout_s`)."""
        try:
            return self._bounded(
                call,
                self._vendor,
                self._model,
                self.call_timeout_s(self._vendor, self._model, max_tokens),
            )
        except Exception as primary_exc:
            log.warning(
                "LLM primary vendor=%s model=%s failed: %s",
                self._vendor,
                self._model,
                primary_exc,
            )
            if self._fallback_vendor and self._fallback_model:
                try:
                    return self._bounded(
                        call,
                        self._fallback_vendor,
                        self._fallback_model,
                        self.call_timeout_s(
                            self._fallback_vendor, self._fallback_model, max_tokens
                        ),
                    )
                except Exception as fallback_exc:
                    log.warning(
                        "LLM fallback vendor=%s model=%s failed: %s",
                        self._fallback_vendor,
                        self._fallback_model,
                        fallback_exc,
                    )
                    raise fallback_exc
            raise primary_exc

    def complete_sync(
        self, prompt: str, system: str = "You are a helpful assistant.", max_tokens: int = 1024
    ) -> str:
        """Complete a prompt synchronously.

        Tries primary vendor/model first; on failure tries fallback if configured.
        Returns plain text response.
        """
        return self._with_fallback(
            lambda vendor, model: self._complete_sync(vendor, model, prompt, system, max_tokens),
            max_tokens,
        )

    def complete_sync_detailed(
        self, prompt: str, system: str = "You are a helpful assistant.", max_tokens: int = 1024
    ) -> Completion:
        """:meth:`complete_sync` with the vendor, model, usage and ``cut_off`` of the answer
        (:class:`Completion`): a caller that reads a structured answer learns whether it stopped
        at ``max_tokens``."""
        return self._with_fallback(
            lambda vendor, model: self._respond(
                vendor, model, prompt, system, max_tokens, self._asks_reasoning_off
            ),
            max_tokens,
        )

    async def _read_vault_keys(self) -> None:
        """The key of each endpoint this client calls that is held in the organization's vault
        (``${secret:...}``), read here, where the vault can be bound; the call runs on a thread
        of its own, where it cannot (provisa.core.org_secrets.endpoint_key)."""
        from provisa.core.org_secrets import endpoint_key, endpoint_key_in_vault

        called = [self._vendor, *([self._fallback_vendor] if self._fallback_vendor else [])]
        for vendor in called:
            endpoint = self._endpoints.get(vendor)
            if (
                endpoint is None
                or self._api_keys.get(vendor)
                or not endpoint_key_in_vault(endpoint)
            ):
                continue
            try:
                key = await endpoint_key(self._api_keys, endpoint)
            except Exception as exc:  # raised by this vendor's call (_respond)
                self._vault_failures[vendor] = exc
                continue
            if key:
                self._api_keys = {**self._api_keys, vendor: key}

    async def complete_detailed(
        self,
        prompt: str,
        system: str = "You are a helpful assistant.",
        max_tokens: int = 1024,
        *,
        reasoning_off: bool = False,
        json_schema: dict[str, Any] | None = None,
        json_name: str = "answer",
    ) -> Completion:
        """:meth:`complete` with the vendor, model and usage of the answer (:class:`Completion`).
        ``reasoning_off`` asks each model called, the fallback's too, with its reasoning turned off
        (:meth:`_reasoning_off`), as every call of a role in :data:`_REASONING_OFF_OPERATIONS`
        is; a wire with no documented switch is sent none and keeps its default.
        ``json_schema`` (named ``json_name``) asks each model called for one JSON value following
        it (:meth:`_json_answer`), on the wires that can be held to one."""
        import asyncio

        await self._read_vault_keys()
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            lambda: self._with_fallback(
                lambda vendor, model: self._respond(
                    vendor,
                    model,
                    prompt,
                    system,
                    max_tokens,
                    reasoning_off or self._asks_reasoning_off,
                    json_schema,
                    json_name,
                ),
                max_tokens,
            ),
        )

    async def complete(
        self,
        prompt: str,
        system: str = "You are a helpful assistant.",
        max_tokens: int = 1024,
    ) -> str:
        """Complete a prompt asynchronously.

        Tries primary vendor/model first; on failure tries fallback if configured.
        Returns plain text response.
        """
        import asyncio

        await self._read_vault_keys()
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None,
            lambda: self.complete_sync(prompt, system, max_tokens),
        )
