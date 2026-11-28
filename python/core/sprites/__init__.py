"""
Sprite / image generation manager (Python-owned).

This package owns all Grok Imagine (or mock) generation, description-hashed
permanent caching, chroma-key processing, and binary serving for the thin client.

The thin Godot client must never contain generation or cache logic.
"""

from .sprite_manager import SpriteManager, get_sprite_manager

__all__ = ["SpriteManager", "get_sprite_manager"]
