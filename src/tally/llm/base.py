"""Chat-model interface shared by the OpenRouter, Qwen Cloud, OpenAI, Ollama and fake providers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, TypedDict


class Message(TypedDict):
    """A chat message."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class Completion:
    """A model's reply, with the model that actually answered and the token counts."""

    text: str
    model: str
    """The model that actually answered (OpenRouter may route to a fallback)."""
    input_tokens: int = 0
    output_tokens: int = 0
    cached: bool = False
    extra: dict[str, object] = field(default_factory=dict)


class LLMError(RuntimeError):
    """The model request failed and should not be retried."""


class RetryableLLMError(LLMError):
    """Rate limit, overload, timeout or an empty answer: worth retrying with backoff."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LLMUnavailableError(LLMError):
    """The model server cannot be reached."""


class PolicyViolationError(LLMError):
    """A guard refused the request, e.g. a non-free OpenRouter model while the free-only guard is on."""


class BudgetExceededError(LLMError):
    """The hard budget of real calls is spent."""


class ChatModel(Protocol):
    """A chat model: local, cloud or the offline demo model."""

    @property
    def label(self) -> str:
        """Provider and model, e.g. "openrouter/nvidia/nemotron-3-super-120b-a12b:free"."""
        ...

    @property
    def is_local(self) -> bool:
        """True when no request leaves the process (the fake model)."""
        ...

    def complete(self, messages: Sequence[Message], *, max_tokens: int, temperature: float = 0.0) -> Completion:
        """Ask the model.

        Args:
            messages: The chat messages.
            max_tokens: Reply length limit.
            temperature: Sampling temperature.

        Returns:
            The reply.

        Raises:
            LLMError: The call failed.
        """
