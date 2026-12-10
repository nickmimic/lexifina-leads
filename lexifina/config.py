"""Configuration: paths, secrets, settings. No third-party deps."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"


def _load_dotenv(path: Path) -> None:
    """Minimal .env reader: KEY=VALUE, # comments, optional quotes. Never overwrites real env."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


_load_dotenv(ROOT / ".env")


def load_settings() -> dict[str, Any]:
    return json.loads((CONFIG_DIR / "settings.json").read_text(encoding="utf-8"))


def load_prices() -> dict[str, Any]:
    return json.loads((CONFIG_DIR / "prices.json").read_text(encoding="utf-8"))


def llm_settings(provider: str | None = None) -> dict[str, Any]:
    """Resolved LLM config: the chosen preset, overridable by top-level keys and env.

    Switch vendors with LEXIFINA_LLM=anthropic|deepseek (or edit config/settings.json).
    """
    s = load_settings()["llm"]
    name = provider or os.environ.get("LEXIFINA_LLM") or s.get("provider", "anthropic")
    presets = s.get("presets", {})
    base = dict(presets.get(name, {}))
    if not base:
        base = {k: v for k, v in s.items() if k not in ("presets",)}
        base.setdefault("provider", name)
    # top-level keys win over the preset (so a single field can be overridden)
    for k in ("tier1_max_tokens", "tier2_max_tokens", "max_window_chars",
              "max_opinion_chars", "use_batch_for_tier2"):
        if k in s:
            base[k] = s[k]
    for env, key in (("LEXIFINA_LLM_BASE_URL", "base_url"), ("LEXIFINA_LLM_TIER1", "tier1_model"),
                     ("LEXIFINA_LLM_TIER2", "tier2_model")):
        if os.environ.get(env):
            base[key] = os.environ[env]
    base.setdefault("provider", name)
    return base


def db_path() -> Path:
    p = Path(os.environ.get("LEXIFINA_DB", DATA_DIR / "leads.sqlite"))
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def cache_dir() -> Path:
    p = DATA_DIR / "cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


DATASET_DIR = DATA_DIR / "dataset"


def anthropic_key() -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY") or None


def courtlistener_token() -> str | None:
    return os.environ.get("COURTLISTENER_TOKEN") or None


def dataset_commit() -> str:
    return os.environ.get("LEXIFINA_DATASET_COMMIT") or load_settings()["dataset"]["commit"]
