"""Law-history backend factory. One switch: LEXIFINA_LAW_BACKEND=mcp|local."""
from __future__ import annotations

import os

from .. import config
from .base import LawHistory, LawHistoryError
from .local import LocalLaw
from .mcp_http import McpHttpLaw

__all__ = ["LawHistory", "LawHistoryError", "LocalLaw", "McpHttpLaw", "get_law"]


def get_law(**kwargs) -> LawHistory:
    settings = config.load_settings()
    backend = (os.environ.get("LEXIFINA_LAW_BACKEND")
               or settings["law"].get("backend", "mcp")).lower()
    if backend in ("local", "clone", "stdio"):
        return LocalLaw(settings, **kwargs)
    if backend in ("mcp", "http", "hosted"):
        return McpHttpLaw(settings, **kwargs)
    raise LawHistoryError(f"unknown law history backend {backend!r} (mcp|local)")
