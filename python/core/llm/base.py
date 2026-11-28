"""
Base LLM client interface.
"""

from abc import ABC, abstractmethod
from typing import Optional


class BaseLLMClient(ABC):
    """Abstract base class for LLM clients."""

    @abstractmethod
    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        """
        Send a prompt and return the raw text response.
        Should raise on errors.
        """
        pass

    @abstractmethod
    async def close(self):
        """Cleanup resources (e.g. close HTTP client)."""
        pass
