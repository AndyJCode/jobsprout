"""
Ollama client — calls local models running on localhost:11434.

Uses Ollama's native /api/chat endpoint for full control over model options,
including disabling Qwen3's "thinking" mode when we just need direct output.
"""

from __future__ import annotations

import re

import httpx
import structlog

from agents.router.model_registry import ModelConfig

log = structlog.get_logger()

OLLAMA_BASE_URL = "http://localhost:11434"

# Cap the requested context window. The registry declares 32k, but actually
# requesting 32k balloons the KV cache so the model footprint (~20 GB for a 14B)
# overflows a 16 GB GPU into shared memory → ~1 tok/s. Our prompts top out around
# 5k tokens, so 8192 leaves headroom AND keeps everything on-GPU = full speed.
GPU_SAFE_NUM_CTX = 8192


def _strip_think_tags(text: str) -> str:
    """Remove <think>...</think> blocks that Qwen3 sometimes includes in output."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


async def call_ollama(
    model_config: ModelConfig,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 2000,
    temperature: float = 0.7,
    think: bool = False,
) -> str:
    """
    Send a chat completion request to Ollama's native API.

    Args:
        model_config: The ModelConfig from the registry (contains model name, etc.)
        system_prompt: System-level instructions for the model.
        user_prompt: The actual task/question.
        max_tokens: Maximum response length.
        temperature: Creativity dial (0.0 = deterministic, 1.0 = creative).
        think: If False, disables Qwen3's internal reasoning mode for faster,
               more predictable output. Set True for complex tasks where
               step-by-step reasoning improves quality.

    Returns:
        The model's text response (thinking tags stripped).

    Raises:
        httpx.HTTPStatusError: If Ollama returns a non-200 response.
        httpx.ConnectError: If Ollama isn't running.
    """
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    payload = {
        "model": model_config.model,
        "messages": messages,
        "stream": False,
        # Ollama's native top-level `think` flag. When False, Qwen3 emits
        # NO <think> block, so the whole token budget goes to the answer.
        # Without this, qwen3 silently spends most of num_predict on
        # internal reasoning we strip anyway — truncating real output.
        # Models without a thinking mode (qwen2.5-coder) ignore this.
        "think": think,
        "options": {
            "num_predict": max_tokens,
            "temperature": temperature,
            # Keep the model + KV cache inside 16 GB VRAM (see GPU_SAFE_NUM_CTX).
            "num_ctx": GPU_SAFE_NUM_CTX,
        },
    }

    # _strip_think_tags still runs as a belt-and-braces guard in case a
    # model emits <think> despite think=False.

    log.info(
        "ollama_request",
        model=model_config.model,
        prompt_len=len(user_prompt),
        max_tokens=max_tokens,
        think=think,
    )

    # 1200s ceiling (was 600s): a swap + large prompt on a 24B model
    # (e.g. mistral-small) can exceed 600s for a full cover letter on
    # this GPU. This is only a MAX — fast models still return fast; it
    # just stops a slow local model being killed mid-generation.
    async with httpx.AsyncClient(
        base_url=OLLAMA_BASE_URL, timeout=1200.0
    ) as client:
        response = await client.post("/api/chat", json=payload)
        response.raise_for_status()

    data = response.json()
    raw_content = data["message"]["content"]

    # Strip any residual thinking tags in case the model ignores /no_think.
    content = _strip_think_tags(raw_content)

    log.info(
        "ollama_response",
        model=model_config.model,
        response_len=len(content),
    )

    return content


async def check_ollama_health() -> bool:
    """Quick check that Ollama is running and responsive."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{OLLAMA_BASE_URL}/api/tags")
            return resp.status_code == 200
    except (httpx.ConnectError, httpx.TimeoutException):
        return False
