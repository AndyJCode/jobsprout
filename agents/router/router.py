"""
Hybrid Router — picks the right model for each task.

The routing logic, simplified:
  1. User clicked Premium ⭐ AND cloud is available? → Opus 4.7
  2. Task prefers cloud AND cloud is available AND under budget? → Sonnet 4
  3. Otherwise → Local model from the registry

Every agent calls ask_ai(). No agent ever picks its own model.
"""

from __future__ import annotations

import structlog

from agents.router.anthropic_client import call_anthropic
from agents.router.budget import budget_ok
from agents.router.model_registry import registry
from agents.router.ollama_client import call_ollama
from agents.router.task_types import CLOUD_PREFERRED_TASKS, TaskType

log = structlog.get_logger()


async def ask_ai(
    task_type: TaskType,
    user_prompt: str,
    system_prompt: str = "",
    premium: bool = False,
    max_tokens: int = 2000,
    temperature: float = 0.7,
) -> str:
    """
    The one function every agent uses to talk to an LLM.

    Args:
        task_type: What kind of work this is (determines default tier).
        user_prompt: The actual task/question for the model.
        system_prompt: System-level instructions (voice rules, constraints, etc.).
        premium: True only when the user explicitly clicked Premium ⭐.
        max_tokens: Maximum response length.
        temperature: Creativity dial.

    Returns:
        The model's text response.

    Routing logic:
        - Premium + cloud available → Opus 4.7
        - Cloud-preferred task + cloud available + under budget → Sonnet 4
        - Everything else → Local (from registry, currently qwen3:14b)
        - On any cloud failure → automatic fallback to local
    """

    # --- Path 1: Premium override → Opus 4.7 ---
    if premium and registry.cloud_enabled() and budget_ok():
        try:
            cloud_config = registry.get_cloud("ultra_premium_writer")
            log.info("router_decision", path="premium_opus", model=cloud_config.model)
            result = await call_anthropic(
                cloud_config, system_prompt, user_prompt, max_tokens
            )
            # Budget tracking would go here once cloud is active.
            return result
        except Exception as e:
            log.warning("premium_failed_fallback_local", error=str(e))
            # Fall through to local.

    # --- Path 2: Cloud-preferred task → Sonnet 4 ---
    if (
        task_type in CLOUD_PREFERRED_TASKS
        and registry.cloud_enabled()
        and budget_ok()
    ):
        try:
            cloud_config = registry.get_cloud("premium_writer")
            log.info("router_decision", path="cloud_sonnet", model=cloud_config.model)
            result = await call_anthropic(
                cloud_config, system_prompt, user_prompt, max_tokens
            )
            return result
        except Exception as e:
            log.warning("cloud_failed_fallback_local", task=task_type, error=str(e))
            # Fall through to local.

    # --- Path 3: Local model (always available) ---
    # Pick the right local model based on task type.
    role = _task_to_role(task_type)
    local_config = registry.get(role)
    log.info("router_decision", path="local", model=local_config.model, role=role)

    return await call_ollama(
        local_config, system_prompt, user_prompt, max_tokens, temperature
    )


def _task_to_role(task_type: TaskType) -> str:
    """Map a task type to the registry role that handles it."""
    mapping = {
        TaskType.COVER_LETTER_DRAFT: "writer",
        TaskType.COVER_LETTER_POLISH: "writer",
        TaskType.RESUME_BULLET_REWRITE: "writer",
        TaskType.LINKEDIN_NOTE: "writer",
        TaskType.APPLICATION_ANSWER: "writer",
        TaskType.JD_PARSING: "extractor",
        TaskType.MATCH_SCORING: "matcher",
        TaskType.JD_SUMMARIZATION: "matcher",
        TaskType.GITHUB_EXTRACTION: "extractor",
    }
    return mapping.get(task_type, "writer")
