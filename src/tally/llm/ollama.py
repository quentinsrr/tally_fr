"""Local models served by Ollama, through its native API (/api/chat, /api/embed, /api/tags).

The native API is used rather than Ollama's OpenAI-compatible endpoint because only the native one accepts
`options.num_ctx`. Without it Ollama runs the model with a small default context and *silently drops the start of a
prompt* that does not fit (here: the system prompt with the schema and the rules), which looks like a model that
ignores its instructions. So the context size is always sent, and a prompt that would not fit is refused up front.

Nothing leaves the machine (`is_local` is True), so the cloud budget wrapper (throttle, call cap, ledger) is skipped.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

import httpx

from tally.llm.base import Completion, LLMError, LLMUnavailableError, Message
from tally.llm.gpu_queue import gpu_queue

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
CHARS_PER_TOKEN = 3.0
"""Conservative estimate (SQL, identifiers and French text tokenize densely) for the context check before sending."""
_THINK = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


def estimate_tokens(messages: Sequence[Message]) -> int:
    """Estimate the token count of messages (about 3 characters per token, plus a little per message).

    Args:
        messages: The chat messages.

    Returns:
        The estimate.
    """
    return int(sum(len(m["content"]) for m in messages) / CHARS_PER_TOKEN) + 8 * len(messages)


def _base(url: str) -> str:
    """Accept both http://host:11434 and the OpenAI-style http://host:11434/v1."""
    return url.rstrip("/").removesuffix("/v1")


def _same_model(wanted: str, installed: str) -> bool:
    return wanted == installed or (":" not in wanted and installed == f"{wanted}:latest")


def installed_models(base_url: str, *, timeout: float = 5.0, transport: httpx.BaseTransport | None = None) -> list[str]:
    """Return the models installed in Ollama.

    Args:
        base_url: Ollama's address.
        timeout: Seconds to wait.
        transport: HTTP transport (tests).

    Returns:
        Model names (``name:tag``).

    Raises:
        LLMUnavailableError: Ollama is not reachable.
    """
    url = _base(base_url) + "/api/tags"
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            response = client.get(url)
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise LLMUnavailableError(f"Ollama is not reachable at {url} ({exc}); is `ollama serve` running?") from exc
    return [str(m.get("name") or m.get("model")) for m in response.json().get("models") or []]


def loaded_models(base_url: str, *, timeout: float = 3.0) -> list[dict[str, Any]]:
    """Models loaded right now, with the share held in graphics memory (Ollama's `ollama ps`)."""
    with httpx.Client(timeout=timeout) as client:
        response = client.get(_base(base_url) + "/api/ps")
        response.raise_for_status()
    loaded = []
    for m in response.json().get("models") or []:
        size, vram = int(m.get("size") or 0), int(m.get("size_vram") or 0)
        loaded.append({"name": str(m.get("name") or m.get("model")), "size": size,
                       "gpu_percent": round(100 * vram / size) if size else 0,
                       "context": int(m.get("context_length") or 0)})  # fmt: skip
    return loaded


class OllamaModel:
    """A local model through Ollama's native API (``/api/chat``), with the context window sent on every call.

    Args:
        model: Model name (``qwen2.5-coder:14b``).
        base_url: Ollama's address.
        num_ctx: Context window; a prompt that does not fit is refused instead of silently truncated.
        keep_alive: How long Ollama keeps the model loaded.
        timeout_seconds: Per request.
        think: Sent as ``think`` to reasoning models; None sends nothing.
        num_gpu: Layers on the graphics card (-1: Ollama decides, 0: CPU only).
        num_batch: Prompt tokens processed per batch (0: Ollama's default, 512).
        hosts: Ollama instances to spread the calls over, one per graphics card (default: ``base_url``).
        transport: HTTP transport (tests).

    Raises:
        LLMError: No model given.
    """

    def __init__(
        self,
        *,
        model: str,
        base_url: str = DEFAULT_OLLAMA_URL,
        num_ctx: int = 16384,
        keep_alive: str = "30m",
        timeout_seconds: float = 600.0,
        think: bool | None = None,
        num_gpu: int = -1,
        num_batch: int = 0,
        hosts: Sequence[str] = (),
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not model:
            raise LLMError("no model configured for the ollama provider (TALLY_LLM_MODEL)")
        self.model = model
        self.base_url = _base(base_url)
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self.think = think
        self.num_gpu = num_gpu
        self.num_batch = num_batch
        self.hosts = [_base(h) for h in hosts] or [self.base_url]
        """Instances to spread the calls over, one per graphics card (default: ``base_url``)."""
        self._timeout = timeout_seconds
        self._transport = transport

    @property
    def label(self) -> str:
        """Model label for logs and the audit log (``ollama/<model>``)."""
        return f"ollama/{self.model}"

    @property
    def is_local(self) -> bool:
        """Always True: the model runs on this machine."""
        return True

    def check(self) -> None:
        """Raise a clear error when the server is down or the model is not pulled."""
        names = installed_models(self.base_url, transport=self._transport)
        if not any(_same_model(self.model, name) for name in names):
            raise LLMError(
                f"model {self.model!r} is not installed in Ollama (have: {', '.join(sorted(names)) or 'none'}); "
                f"run `ollama pull {self.model}`"
            )

    def body(self, messages: Sequence[Message], *, max_tokens: int, temperature: float) -> dict[str, Any]:
        """Build the request body of ``/api/chat``.

        Args:
            messages: The chat messages.
            max_tokens: Reply length limit (``num_predict``).
            temperature: Sampling temperature.

        Returns:
            The JSON body.
        """
        body: dict[str, Any] = {
            "model": self.model,
            "messages": list(messages),
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": self.num_ctx, "num_predict": max_tokens, "temperature": temperature},
        }
        if self.think is not None:
            body["think"] = self.think
        if self.num_gpu >= 0:
            body["options"]["num_gpu"] = self.num_gpu
        if self.num_batch > 0:
            body["options"]["num_batch"] = self.num_batch
        return body

    def complete(self, messages: Sequence[Message], *, max_tokens: int, temperature: float = 0.0) -> Completion:
        """Ask the model.

        Args:
            messages: The chat messages.
            max_tokens: Reply length limit.
            temperature: Sampling temperature.

        Returns:
            The reply, with token counts.

        Raises:
            LLMError: The prompt does not fit the context window, or Ollama returned an error or nothing.
            LLMUnavailableError: Ollama is not reachable.
            GpuQueueBusyError: Too many questions wait for the graphics card (see :mod:`tally.llm.gpu_queue`).
        """
        needed = estimate_tokens(messages) + max_tokens
        if needed > self.num_ctx:
            raise LLMError(
                f"the prompt (~{needed - max_tokens} tokens) plus max_tokens ({max_tokens}) does not fit "
                f"num_ctx={self.num_ctx}: raise TALLY_OLLAMA_NUM_CTX or lower TALLY_RETRIEVAL_TOP_TABLES"
            )
        body = self.body(messages, max_tokens=max_tokens, temperature=temperature)
        with gpu_queue().slot(self.model, self.hosts) as call:
            url = call.host + "/api/chat"
            try:
                with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                    response = client.post(url, json=body)
            except httpx.ConnectError as exc:
                raise LLMUnavailableError(f"Ollama is not reachable at {url}; is `ollama serve` running?") from exc
            except httpx.TimeoutException as exc:
                raise LLMError(
                    f"Ollama did not answer within {self._timeout:.0f} s (a large model on CPU is slow); "
                    "raise TALLY_OLLAMA_TIMEOUT_SECONDS or use a smaller model"
                ) from exc
            if response.status_code >= 400:
                call.note("error", response.text[:300])
        data: dict[str, Any] = response.json() if response.content else {}
        if response.status_code >= 400:
            message = str(data.get("error") or response.text)[:300]
            if response.status_code == 404 or "not found" in message:
                raise LLMError(f"model {self.model!r} is not installed: run `ollama pull {self.model}` ({message})")
            raise LLMError(f"Ollama {response.status_code}: {message}")
        text = _THINK.sub("", str((data.get("message") or {}).get("content") or "")).strip()
        if data.get("done_reason") == "length":
            raise LLMError(f"the reply was cut off at max_tokens={max_tokens}")
        if not text:
            raise LLMError("empty answer from Ollama")
        return Completion(
            text=text,
            model=f"ollama/{data.get('model') or self.model}",
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
            extra={
                "done_reason": data.get("done_reason"),
                "total_s": round(int(data.get("total_duration") or 0) / 1e9, 2),
                "num_ctx": self.num_ctx,
            },
        )


class OllamaEmbedder:
    """Embeddings for schema retrieval with a local Ollama model (e.g. qwen3-embedding:0.6b)."""

    def __init__(
        self,
        *,
        model: str,
        base_url: str = DEFAULT_OLLAMA_URL,
        timeout_seconds: float = 300.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.model = model
        self._url = _base(base_url) + "/api/embed"
        self._timeout = timeout_seconds
        self._transport = transport

    def __call__(self, texts: list[str]) -> list[list[float]]:
        """Embed texts, 32 at a time.

        Args:
            texts: The texts.

        Returns:
            One vector per text.
        """
        vectors: list[list[float]] = []
        for start in range(0, len(texts), 32):
            batch = texts[start : start + 32]
            try:
                with httpx.Client(timeout=self._timeout, transport=self._transport) as client:
                    response = client.post(self._url, json={"model": self.model, "input": batch})
            except httpx.HTTPError as exc:
                raise LLMUnavailableError(f"Ollama embeddings failed at {self._url}: {exc}") from exc
            data = response.json()
            if response.status_code >= 400:
                raise LLMError(f"Ollama embeddings {response.status_code}: {str(data.get('error'))[:300]}")
            found = data.get("embeddings") or []
            if len(found) != len(batch):
                raise LLMError(f"expected {len(batch)} embeddings, got {len(found)}")
            vectors.extend([list(map(float, v)) for v in found])
        return vectors
