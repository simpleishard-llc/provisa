# Copyright (c) 2026 Kenneth Stott
# Canary: 0fd72f36-a1ed-4c7d-aa97-34c9a54a66e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Embedding providers (REQ-420).

Pluggable backends that turn text into vectors for a registered VectorModel:
  - openai      — any OpenAI-compatible /embeddings endpoint (OpenAI, vLLM, TEI, …)
  - ollama      — a local/remote Ollama server (/api/embed)
  - huggingface — a local sentence-transformers model (no network)
"""

from __future__ import annotations

import asyncio
import threading

from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from provisa.core.http_failure import retry_after_seconds
from provisa.security import sandbox_egress  # REQ-2006
from provisa.vector.registry import VectorModel

if TYPE_CHECKING:
    import httpx

# Requirements: REQ-420, REQ-431, REQ-1827, REQ-2282


#: Where each network provider is reached when a model names no ``base_url``.
_OPENAI = "https://api.openai.com/v1"
_OLLAMA = "http://localhost:11434"


class EmbeddingError(RuntimeError):
    """An embedding request failed or returned an unexpected shape."""


class EmbeddingRefused(EmbeddingError):
    """The service refused the texts of a request (HTTP 400, 413 or 422), saying why: one is
    longer than the model reads, or they are more than it takes at once."""


class EmbeddingBusy(EmbeddingError):  # REQ-2282
    """The service asked for a slower rate (HTTP 429 or 503 with a Retry-After): the same texts
    may be sent again after ``retry_after`` seconds."""

    def __init__(self, status: int, retry_after: int) -> None:
        self.retry_after = retry_after
        super().__init__(
            f"the embedding service answered HTTP {status}; it may be asked again in "
            f"{retry_after} seconds"
        )


#: The characters of a refusal's own text that are kept.
_REASON_CHARS = 300


def _accepted(resp: httpx.Response) -> Any:
    """The JSON of an answer that succeeded; a refusal and a request to slow down by their own
    errors, any other failure as httpx raises it."""
    if resp.status_code in (429, 503):
        seconds = retry_after_seconds(resp)
        if seconds is not None:
            raise EmbeddingBusy(resp.status_code, seconds)
    if resp.status_code in (400, 413, 422):
        raise EmbeddingRefused(f"HTTP {resp.status_code}: {resp.text[:_REASON_CHARS]}")
    resp.raise_for_status()
    return resp.json()


@dataclass(frozen=True)
class BatchLimits:  # REQ-2282
    """The most texts one request may hold, and the most tokens of all of them (None: the
    service names no such limit)."""

    texts: int
    tokens: int | None


def token_bound(text: str) -> int:
    """At least as many tokens as ``text``, prose, has, whatever the model's tokenizer: a token
    is about four bytes of UTF-8 in English and three in Chinese or Japanese; two are counted."""
    return len(text.encode()) // 2 + 1


def batches(texts: Sequence[str], limits: BatchLimits) -> Iterator[list[str]]:  # REQ-2282
    """``texts`` in order, in lists of no more than ``limits``; a text past the token limit by
    itself is a list of its own, for the service to accept or refuse."""
    batch: list[str] = []
    tokens = 0
    for text in texts:
        size = token_bound(text)
        if batch and (
            len(batch) == limits.texts
            or (limits.tokens is not None and tokens + size > limits.tokens)
        ):
            yield batch
            batch, tokens = [], 0
        batch.append(text)
        tokens += size
    if batch:
        yield batch


def batch_limits(model: VectorModel) -> BatchLimits:  # REQ-2282
    """What one request to ``model``'s service may hold: the limits the model's registration
    states, else the provider's own."""
    own = provider_class(model.provider).service_limits
    return BatchLimits(
        texts=own.texts if model.batch_texts is None else model.batch_texts,
        tokens=own.tokens if model.batch_tokens is None else model.batch_tokens,
    )


#: The pyproject extra each local provider's library ships in, and the module the extra installs.
#: Every native installer carries the vector extra (the default config's embedding model needs it);
#: an install without it refuses such a model at startup (:func:`require_provider_libraries`).
PROVIDER_LIBRARIES: dict[str, tuple[str, str]] = {
    "huggingface": ("vector", "sentence_transformers"),
}


class EmbeddingLibraryMissing(EmbeddingError):
    """A configured embedding model's provider library is not installed: refused by name when the
    configuration is loaded, never left to fail at its first embedding in a background task."""

    code = "ai_models.embedding_library_missing"

    def __init__(self, model_id: str, provider: str, extra: str, module: str) -> None:
        self.model_id = model_id
        self.provider = provider
        self.extra = extra
        self.module = module
        super().__init__(
            f"The embedding model {model_id} uses the {provider} provider, which needs the "
            f"{extra} extra (module {module} is not installed): pip install 'provisa[{extra}]'."
        )

    @property
    def params(self) -> dict[str, str]:
        """What the catalogued message of :attr:`code` is filled with."""
        return {
            "model": self.model_id,
            "provider": self.provider,
            "extra": self.extra,
            "module": self.module,
        }


def require_provider_libraries(models: Any) -> None:
    """Refuse the first of ``models`` (each with ``id`` and ``provider``) whose provider's library
    is not installed (:data:`PROVIDER_LIBRARIES`), naming the model and the extra. The module is
    found, not imported: importing sentence-transformers loads torch."""
    import importlib.util

    for model in models:
        if model.provider not in PROVIDER_LIBRARIES:
            continue
        extra, module = PROVIDER_LIBRARIES[model.provider]
        if importlib.util.find_spec(module) is None:
            raise EmbeddingLibraryMissing(model.id, model.provider, extra, module)


class EmbeddingProvider(ABC):  # REQ-420
    """Turn texts into embedding vectors for a model."""

    #: What one request to the provider's service may hold, where the model states no limit.
    service_limits: BatchLimits

    @abstractmethod
    async def request(
        self, texts: list[str], model: VectorModel
    ) -> tuple[list[list[float]], int | None]:
        """One request: the vectors of ``texts``, no more than the service accepts at once, and
        the input tokens the provider reports for them (None where it reports none)."""

    async def embed(self, texts: list[str], model: VectorModel) -> list[list[float]]:
        """The vectors of ``texts``, any number of them (:meth:`embed_with_usage`)."""
        return (await self.embed_with_usage(texts, model))[0]

    async def embed_with_usage(
        self, texts: list[str], model: VectorModel
    ) -> tuple[list[list[float]], int | None]:  # REQ-2105, REQ-2282
        """The vectors of ``texts``, in order, and the input tokens the provider reports for
        them: None where it reports none (a local model). They are sent in requests no larger
        than the service accepts, ``model.concurrent_requests`` of them at a time."""
        slots = asyncio.Semaphore(model.concurrent_requests)

        async def one(batch: list[str]) -> tuple[list[list[float]], int | None]:
            async with slots:
                return await self.request(batch, model)

        running = [asyncio.create_task(one(b)) for b in batches(texts, batch_limits(model))]
        try:
            answers = await asyncio.gather(*running)
        finally:
            for task in running:  # one failed: the rest are not sent
                task.cancel()
        reported = [tokens for _, tokens in answers if tokens is not None]
        return [v for vectors, _ in answers for v in vectors], sum(reported) if reported else None

    async def reported_version(self, model: VectorModel) -> str | None:  # REQ-2002
        """The version the provider reports for ``model``, or None where it reports none (a
        model name such as OpenAI's carries no version)."""
        del model
        return None


async def model_version(model: VectorModel, provider: EmbeddingProvider) -> str | None:  # REQ-2002
    """The version recorded for a use of ``model``: the one its provider reports, else the one
    the operator states in the registry, else none (neither knows one)."""
    reported = await provider.reported_version(model)
    return reported if reported is not None else model.version


class OpenAICompatibleProvider(EmbeddingProvider):  # REQ-420
    """Any OpenAI-compatible POST {base_url}/embeddings endpoint."""

    #: OpenAI's own: 2,048 inputs and 300,000 tokens a request.
    service_limits = BatchLimits(texts=2048, tokens=300_000)

    async def request(
        self, texts: list[str], model: VectorModel
    ) -> tuple[list[list[float]], int | None]:  # REQ-2105
        import httpx

        from provisa.core.org_secrets import vector_model_address, vector_model_key

        base = (await vector_model_address(model, _OPENAI, local_server=False)).rstrip("/")
        headers = {}
        key = await vector_model_key(model)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        async with httpx.AsyncClient(
            # Thirty seconds, and a tenth of one for each text: a full request takes longer.
            timeout=30 + len(texts) / 10,
            event_hooks=sandbox_egress.http_event_hooks(),
        ) as client:  # REQ-2006
            data = _accepted(
                await client.post(
                    f"{base}/embeddings", headers=headers, json={"model": model.id, "input": texts}
                )
            )
        try:
            vectors = [item["embedding"] for item in data["data"]]
        except (KeyError, TypeError) as exc:
            raise EmbeddingError(f"Unexpected embeddings response: {exc}") from exc
        usage = data.get("usage") or {}
        return vectors, usage.get("prompt_tokens")


async def _ollama_address(model: VectorModel) -> str:
    from provisa.core.org_secrets import vector_model_address

    return (await vector_model_address(model, _OLLAMA, local_server=True)).rstrip("/")


class OllamaProvider(EmbeddingProvider):  # REQ-420
    """Ollama embeddings — POST {base_url}/api/embed, its batch endpoint."""

    #: Ollama names no limit; a request this long is answered in minutes on a CPU.
    service_limits = BatchLimits(texts=64, tokens=None)

    async def request(
        self, texts: list[str], model: VectorModel
    ) -> tuple[list[list[float]], int | None]:  # REQ-2282
        import httpx

        base = await _ollama_address(model)
        async with httpx.AsyncClient(
            # A minute, and five seconds for each text: a server with no GPU takes that long.
            timeout=60 + 5 * len(texts),
            event_hooks=sandbox_egress.http_event_hooks(),
        ) as client:  # REQ-2006
            data = _accepted(
                await client.post(f"{base}/api/embed", json={"model": model.id, "input": texts})
            )
        vectors = data.get("embeddings")
        if not isinstance(vectors, list):
            raise EmbeddingError("Ollama response missing 'embeddings'")
        return vectors, data.get("prompt_eval_count")

    async def reported_version(self, model: VectorModel) -> str | None:  # REQ-2002
        """The model's digest, as the server's model list gives it."""
        import httpx

        base = await _ollama_address(model)
        async with httpx.AsyncClient(
            timeout=30, event_hooks=sandbox_egress.http_event_hooks()
        ) as client:  # REQ-2006
            resp = await client.get(f"{base}/api/tags")
            resp.raise_for_status()
            listed = resp.json().get("models")
        if not isinstance(listed, list):
            raise EmbeddingError("Ollama model list missing 'models'")
        names = {model.id, f"{model.id}:latest"}
        for entry in listed:
            if entry.get("name") in names or entry.get("model") in names:
                return entry.get("digest")
        raise EmbeddingError(f"Ollama does not list model {model.id!r}")


#: A hub snapshot's files for frameworks other than torch, which a local model never loads.
_OTHER_FRAMEWORKS = [
    "onnx/*",
    "openvino/*",
    "*.onnx",
    "*.h5",
    "*.msgpack",
    "*.ot",
    "coreml/*",
    "*.mlpackage/*",
]


class HuggingFaceLocalProvider(EmbeddingProvider):  # REQ-420
    """Local sentence-transformers model — no network. A model is loaded once per process, and it
    is used by one request at a time: each request runs on its own thread, and two encoding at
    once on Apple's GPU (MPS, where sentence-transformers runs on a Mac) abort the process
    (``failed assertion _status < MTLCommandBufferStatusCommitted``)."""

    #: A request holds the model (``_in_use``): no longer than this many texts take, so a
    #: question asked while a column is embedded waits for one batch of it.
    service_limits = BatchLimits(texts=256, tokens=None)

    _cache: dict = {}
    _snapshots: dict[str, str] = {}  # model id -> the hub snapshot directory it was loaded from
    _in_use = threading.Lock()

    def _loaded(self, model: VectorModel):
        """``model``, loaded once for this process -- fetched into the hub cache first when this
        host has never had it. Called with ``_in_use`` held."""
        try:
            from huggingface_hub import snapshot_download  # pyright: ignore[reportMissingImports]
            from sentence_transformers import SentenceTransformer  # pyright: ignore[reportMissingImports]
        except ImportError as exc:
            raise EmbeddingError(
                "huggingface provider requires sentence-transformers: pip install provisa[vector]"
            ) from exc
        st = self._cache.get(model.id)
        if st is None:
            from provisa.core.org_secrets import hub_endpoint, hub_token

            # The snapshot is fetched here, from the hub address the operator setting names
            # (hub_endpoint), and the model loaded from it: sentence-transformers takes no address
            # and would fetch from the one huggingface_hub read from HF_ENDPOINT at import. The
            # other frameworks' weights (ONNX, OpenVINO, TensorFlow, Flax, Rust, Core ML) are not
            # fetched: sentence-transformers on torch loads none of them.
            path = snapshot_download(  # nosec B615 -- the hub's current snapshot, as a first use takes
                model.id,
                endpoint=hub_endpoint(),
                token=hub_token(),
                ignore_patterns=_OTHER_FRAMEWORKS,
            )
            st = SentenceTransformer(path, token=hub_token())
            self._snapshots[model.id] = path
            self._cache[model.id] = st
        return st

    def load(self, model: Any) -> None:
        """Load ``model`` (anything with the model's ``id``) for this process now, so that no
        request waits for it: importing sentence-transformers and loading a model took a hosted
        sandbox tier's first search past its 60s request timeout."""
        with self._in_use:
            self._loaded(model)

    def _encode(self, texts: list[str], model: VectorModel) -> list[list[float]]:
        with self._in_use:
            return [list(map(float, v)) for v in self._loaded(model).encode(texts)]

    async def request(
        self, texts: list[str], model: VectorModel
    ) -> tuple[list[list[float]], int | None]:
        # On a thread of its own: encoding a column's batches would hold the event loop.
        return await asyncio.to_thread(self._encode, texts, model), None

    async def reported_version(self, model: VectorModel) -> str | None:  # REQ-2002
        """The commit of the snapshot the model is loaded from: the hub cache names each snapshot
        by it. The model is loaded first, so a host that has never had it fetches it, as its
        first use would -- the version is asked before any text is embedded."""
        from pathlib import Path

        with self._in_use:
            self._loaded(model)
            return Path(self._snapshots[model.id]).name


_PROVIDERS: dict[str, type[EmbeddingProvider]] = {
    "openai": OpenAICompatibleProvider,
    "ollama": OllamaProvider,
    "huggingface": HuggingFaceLocalProvider,
}


def provider_class(provider: str) -> type[EmbeddingProvider]:
    """The embedding provider of the given name."""
    cls = _PROVIDERS.get(provider)
    if cls is None:
        raise EmbeddingError(
            f"Unknown embedding provider {provider!r}; known: {sorted(_PROVIDERS)}"
        )
    return cls


def get_provider(provider: str) -> EmbeddingProvider:  # REQ-420
    """Return an embedding provider instance for the given name."""
    return provider_class(provider)()
