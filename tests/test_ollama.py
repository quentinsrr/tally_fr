"""The local Ollama provider, against a mocked HTTP transport (no server needed)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from tally.config import Settings
from tally.llm.base import LLMError, LLMUnavailableError, Message
from tally.llm.factory import budgeted, build_chat_model
from tally.llm.ollama import OllamaEmbedder, OllamaModel, estimate_tokens

MESSAGES: list[Message] = [{"role": "system", "content": "Write SQL."}, {"role": "user", "content": "How many?"}]


def transport(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def chat_reply(content: str, **extra: Any) -> httpx.Response:
    body = {"model": "qwen2.5-coder:14b", "message": {"role": "assistant", "content": content}, "done": True}
    body.update({"done_reason": "stop", "prompt_eval_count": 120, "eval_count": 9, **extra})
    return httpx.Response(200, json=body)


def model(handler: Callable[[httpx.Request], httpx.Response], **kwargs: Any) -> OllamaModel:
    return OllamaModel(model="qwen2.5-coder:14b", transport=transport(handler), **kwargs)


def test_request_uses_native_api_with_context_size() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return chat_reply("SELECT count(*) FROM orders")

    llm = model(handler, base_url="http://127.0.0.1:11434/v1", num_ctx=8192, keep_alive="5m")
    completion = llm.complete(MESSAGES, max_tokens=256, temperature=0.0)
    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    body = seen["body"]
    assert body["stream"] is False and body["keep_alive"] == "5m" and "think" not in body
    assert body["options"] == {"num_ctx": 8192, "num_predict": 256, "temperature": 0.0}
    assert completion.text == "SELECT count(*) FROM orders"
    assert completion.model == "ollama/qwen2.5-coder:14b"
    assert (completion.input_tokens, completion.output_tokens) == (120, 9)
    assert llm.is_local and llm.label == "ollama/qwen2.5-coder:14b"


def test_think_flag_is_sent_only_when_set() -> None:
    llm = model(lambda r: chat_reply("x"), think=False)
    assert llm.body(MESSAGES, max_tokens=10, temperature=0)["think"] is False


def test_reasoning_block_is_stripped() -> None:
    llm = model(lambda r: chat_reply("<think>\nlet me see\n</think>\nSELECT 1"))
    assert llm.complete(MESSAGES, max_tokens=50).text == "SELECT 1"


def test_prompt_that_does_not_fit_is_refused_before_sending() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not be called")

    big: list[Message] = [{"role": "user", "content": "x" * 30_000}]
    assert estimate_tokens(big) > 9_000
    with pytest.raises(LLMError, match="num_ctx=8192"):
        model(handler, num_ctx=8192).complete(big, max_tokens=500)


def test_cut_off_and_empty_replies_are_errors() -> None:
    with pytest.raises(LLMError, match="cut off"):
        model(lambda r: chat_reply("SELECT", done_reason="length")).complete(MESSAGES, max_tokens=5)
    with pytest.raises(LLMError, match="empty"):
        model(lambda r: chat_reply("  ")).complete(MESSAGES, max_tokens=5)


def test_missing_model_says_how_to_pull_it() -> None:
    reply = httpx.Response(404, json={"error": "model 'qwen2.5-coder:14b' not found"})
    with pytest.raises(LLMError, match=r"ollama pull qwen2\.5-coder:14b"):
        model(lambda r: reply).complete(MESSAGES, max_tokens=5)


def test_server_down_and_timeout() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(LLMUnavailableError, match="ollama serve"):
        model(down).complete(MESSAGES, max_tokens=5)
    with pytest.raises(LLMError, match="TALLY_OLLAMA_TIMEOUT_SECONDS"):
        model(slow, timeout_seconds=1).complete(MESSAGES, max_tokens=5)


def test_check_lists_installed_models() -> None:
    def tags(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [{"name": "qwen2.5-coder:14b"}, {"name": "mistral:latest"}]})

    model(tags).check()
    OllamaModel(model="mistral", transport=transport(tags)).check()  # ":latest" is implied
    with pytest.raises(LLMError, match="ollama pull qwen3:8b"):
        OllamaModel(model="qwen3:8b", transport=transport(tags)).check()


def test_factory_builds_ollama_without_budget_wrapper() -> None:
    settings = Settings(_env_file=None, llm_provider="ollama", ollama_num_ctx=4096, llm_ledger=None)
    llm = build_chat_model(settings)
    assert isinstance(llm, OllamaModel) and llm.model == "qwen2.5-coder:14b" and llm.num_ctx == 4096
    assert budgeted(llm, settings, tag="x") is llm  # no throttle, call cap or ledger for a local model


def test_embedding_model_defaults_follow_the_provider() -> None:
    assert Settings(_env_file=None, embeddings="ollama").resolved_embedding_model == "qwen3-embedding:0.6b"
    assert Settings(_env_file=None, embeddings="openrouter").resolved_embedding_model.endswith(":free")
    assert Settings(_env_file=None, embeddings="ollama", embedding_model="m").resolved_embedding_model == "m"


def test_embedder_batches_requests() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        sizes.append(len(texts))
        return httpx.Response(200, json={"embeddings": [[float(len(t)), 1.0] for t in texts]})

    vectors = OllamaEmbedder(model="qwen3-embedding:0.6b", transport=transport(handler))(["a"] * 40 + ["abc"])
    assert sizes == [32, 9] and len(vectors) == 41 and vectors[-1] == [3.0, 1.0]
