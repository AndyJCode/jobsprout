"""
Anthropic client — calls Claude Sonnet 4 and Opus 4.7 via the Anthropic SDK.

Currently DORMANT: no ANTHROPIC_API_KEY is set, so the router never reaches
this code. It's here so that adding the key later is a one-line .env change.
"""

from __future__ import annotations

import os

import structlog

from agents.router.model_registry import ModelConfig

log = structlog.get_logger()


async def call_anthropic(
    model_config: ModelConfig,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 2000,
) -> str:
    """
    Send a message to Claude via the Anthropic SDK.

    Only called when:
    1. ANTHROPIC_API_KEY is set in the environment
    2. Monthly budget has not been exceeded
    3. The router decided this task warrants cloud

    Returns:
        The model's text response.

    Raises:
        anthropic.APIError on any Anthropic-side failure.
        ImportError if the anthropic package isn't installed.
    """
    # Import here so the app doesn't crash if anthropic isn't installed
    # and we're running in local-only mode.
    import anthropic

    api_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("call_anthropic called but ANTHROPIC_API_KEY is not set")

    client = anthropic.AsyncAnthropic(api_key=api_key)

    log.info(
        "anthropic_request",
        model=model_config.model,
        prompt_len=len(user_prompt),
        max_tokens=max_tokens,
    )

    message = await client.messages.create(
        model=model_config.model,
        max_tokens=max_tokens,
        system=system_prompt,
        messages=[{"role": "user", "content": user_prompt}],
    )

    content = message.content[0].text

    log.info(
        "anthropic_response",
        model=model_config.model,
        response_len=len(content),
        input_tokens=message.usage.input_tokens,
        output_tokens=message.usage.output_tokens,
    )

    return content
