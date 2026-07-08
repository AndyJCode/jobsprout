# The router's public API — other agents import from here.
from agents.router.router import ask_ai
from agents.router.model_registry import registry

__all__ = ["ask_ai", "registry"]
