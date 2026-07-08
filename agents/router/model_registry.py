"""
Model Registry — single source of truth for all model assignments.

Every agent that needs an LLM calls:
    config = registry.get("writer")
    model_name = config.model        # e.g. "qwen3:14b"
    runtime = config.runtime          # "ollama" or "anthropic"

NEVER hardcode model names in agent code. This module reads from
data/models.yaml so Andy can swap models by editing one YAML file.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


# Where the YAML registry lives, relative to the project root.
_REGISTRY_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "models.yaml"


@dataclass(frozen=True)
class ModelConfig:
    """Everything an agent needs to know about its assigned model."""

    model: str                    # e.g. "qwen3:14b", "claude-sonnet-4"
    runtime: str                  # "ollama" or "anthropic"
    context_window: int = 32768
    prompt_format: str = "qwen"
    output_validator: str = "default"
    quantization: str | None = None
    vram_required_gb: float | None = None
    embedding_dim: int | None = None
    notes: str = ""


@dataclass(frozen=True)
class PromptFormat:
    """How to structure prompts for a given model family."""

    system_template: str = ""
    user_template: str = ""
    assistant_template: str = ""
    completion_starter: str = ""
    stop_tokens: list[str] = field(default_factory=list)
    use_chat_messages: bool = False
    use_anthropic_messages: bool = False


class ModelRegistry:
    """
    Loads data/models.yaml and provides lookup by role name.

    Usage:
        from agents.router.model_registry import registry
        config = registry.get("writer")
    """

    def __init__(self, yaml_path: Path = _REGISTRY_PATH):
        self._path = yaml_path
        self._raw: dict = {}
        self._production: dict[str, ModelConfig] = {}
        self._cloud: dict[str, ModelConfig] = {}
        self._prompt_formats: dict[str, PromptFormat] = {}
        self._load()

    def _load(self) -> None:
        """Parse the YAML file and build typed config objects."""
        with open(self._path, encoding="utf-8") as f:
            self._raw = yaml.safe_load(f)

        # Parse production models (local).
        for role, block in self._raw.get("production", {}).items():
            self._production[role] = self._parse_model_config(block)

        # Parse cloud models.
        for role, block in self._raw.get("cloud", {}).items():
            self._cloud[role] = self._parse_model_config(block)

        # Parse prompt formats.
        for name, block in self._raw.get("prompt_formats", {}).items():
            self._prompt_formats[name] = PromptFormat(
                system_template=block.get("system_template", ""),
                user_template=block.get("user_template", ""),
                assistant_template=block.get("assistant_template", ""),
                completion_starter=block.get("completion_starter", ""),
                stop_tokens=block.get("stop_tokens", []),
                use_chat_messages=block.get("use_chat_messages", False),
                use_anthropic_messages=block.get("use_anthropic_messages", False),
            )

    def _parse_model_config(self, block: dict) -> ModelConfig:
        return ModelConfig(
            model=block["model"],
            runtime=block["runtime"],
            context_window=block.get("context_window", 32768),
            prompt_format=block.get("prompt_format", "qwen"),
            output_validator=block.get("output_validator", "default"),
            quantization=block.get("quantization"),
            vram_required_gb=block.get("vram_required_gb"),
            embedding_dim=block.get("embedding_dim"),
            notes=block.get("notes", ""),
        )

    def get(self, role: str) -> ModelConfig:
        """
        Look up the production model for a given role.
        Raises KeyError if the role doesn't exist in the registry.
        """
        if role in self._production:
            return self._production[role]
        raise KeyError(
            f"Role '{role}' not found in model registry. "
            f"Available roles: {list(self._production.keys())}"
        )

    def get_cloud(self, role: str) -> ModelConfig:
        """Look up a cloud model by role. Used by the router for Premium/Sonnet."""
        if role in self._cloud:
            return self._cloud[role]
        raise KeyError(
            f"Cloud role '{role}' not found. "
            f"Available cloud roles: {list(self._cloud.keys())}"
        )

    def get_prompt_format(self, format_name: str) -> PromptFormat:
        """Get the prompt format template for a model family."""
        if format_name in self._prompt_formats:
            return self._prompt_formats[format_name]
        raise KeyError(
            f"Prompt format '{format_name}' not found. "
            f"Available formats: {list(self._prompt_formats.keys())}"
        )

    def cloud_enabled(self) -> bool:
        """True only if ANTHROPIC_API_KEY is set and non-empty."""
        key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        return len(key) > 0

    def list_roles(self) -> list[str]:
        """All available production role names."""
        return list(self._production.keys())

    def reload(self) -> None:
        """Re-read the YAML file. Useful after a model swap."""
        self._production.clear()
        self._cloud.clear()
        self._prompt_formats.clear()
        self._load()


# Module-level singleton — import this everywhere.
registry = ModelRegistry()
