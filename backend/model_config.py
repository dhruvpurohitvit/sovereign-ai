"""
Which local model handles which job.

One place decides the models, instead of names scattered across the agent,
router and UI. Models are picked by *role* (general chat, code, vision) and by
the GPU's memory *tier*, so the same install works on a 6 GB laptop GPU and a
24 GB workstation. Every choice can be overridden with an environment variable.

    SOVEREIGN_TIER=max                  force a tier instead of auto-detecting
    SOVEREIGN_MODEL_GENERAL=qwen3:14b   override one role

Speed rules behind the defaults:

- Everything the GPU runs must fit in its memory. A model that spills into
  system RAM runs several times slower, so each tier picks the biggest model
  that still fits with an 8K context.
- Chat and code share one model wherever possible. On an 8 GB card two models
  cannot both stay loaded, and swapping costs seconds on every switch.
- Each role lists a preferred model and fallbacks: if the newest tag is not
  available on this Ollama, setup takes the next one.

Defaults are Ollama tags. Pull them with `python -m backend.setup_models`.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass

from backend import ollama_guard

ROLES = ("general", "coder", "vision")
OLLAMA_URL = (os.getenv("OLLAMA_HOST") or ollama_guard.URL).rstrip("/")
if "://" not in OLLAMA_URL:
    OLLAMA_URL = "http://" + OLLAMA_URL


@dataclass(frozen=True)
class Tier:
    name: str
    min_vram_gb: float
    models: dict[str, tuple[str, ...]]
    note: str
    auto: bool = True


# Ordered from largest to smallest. Sizes are for 4-bit weights.
TIERS: tuple[Tier, ...] = (
    Tier(
        name="max",
        min_vram_gb=24,
        models={
            # Mixture-of-experts: 30B of knowledge, only 3B worked per word, so it
            # stays usable even when part of it lives in system RAM (needs 32 GB RAM).
            "general": ("qwen3:30b",),
            "coder": ("qwen3:30b",),
            "vision": ("qwen3-vl:8b", "qwen2.5vl:7b"),
        },
        note="Best answers. 24 GB VRAM, or 8 GB VRAM + 32 GB RAM if you accept slower replies",
        auto=False,
    ),
    Tier(
        name="large",
        min_vram_gb=16,
        models={
            "general": ("qwen3:14b",),
            "coder": ("qwen3:14b",),
            "vision": ("qwen3-vl:8b", "qwen2.5vl:7b"),
        },
        note="16 GB+ VRAM (RTX 4080/4090, A4000+)",
    ),
    Tier(
        name="medium",
        min_vram_gb=7.5,
        models={
            "general": ("qwen3:8b",),
            "coder": ("qwen3:8b",),
            "vision": ("qwen3-vl:8b", "qwen2.5vl:7b"),
        },
        note="8-12 GB VRAM (most gaming laptops: RTX 4060/4070). Fully on the GPU: fast",
    ),
    Tier(
        name="small",
        min_vram_gb=0,
        models={
            "general": ("qwen3:4b",),
            "coder": ("qwen3:4b",),
            "vision": ("qwen3-vl:4b", "qwen2.5vl:3b"),
        },
        note="Under 8 GB VRAM, or CPU only",
    ),
)

TIERS_BY_NAME = {tier.name: tier for tier in TIERS}


def detect_vram_gb() -> float | None:
    """Total memory of the largest NVIDIA GPU, or None when there is none."""
    try:
        import pynvml

        pynvml.nvmlInit()
        sizes = [
            pynvml.nvmlDeviceGetMemoryInfo(pynvml.nvmlDeviceGetHandleByIndex(i)).total
            for i in range(pynvml.nvmlDeviceGetCount())
        ]
        return max(sizes) / 1024**3 if sizes else None
    except Exception:
        return None


def select_tier(vram_gb: float | None = None, override: str | None = None) -> Tier:
    override = (override if override is not None else os.getenv("SOVEREIGN_TIER", "")).strip().lower()
    if override and override != "auto":
        if override not in TIERS_BY_NAME:
            raise ValueError(f"SOVEREIGN_TIER must be one of {sorted(TIERS_BY_NAME)}, got {override!r}")
        return TIERS_BY_NAME[override]
    if vram_gb is None:
        vram_gb = detect_vram_gb()
    if vram_gb is None:
        return TIERS_BY_NAME["small"]
    return next(tier for tier in TIERS if tier.auto and vram_gb >= tier.min_vram_gb)


_active: Tier | None = None


def active_tier() -> Tier:
    global _active
    if _active is None:
        _active = select_tier()
    return _active


# --------------------------------------------------------------- installed models

_installed_cache: tuple[float, set[str]] = (0.0, set())


def _full_tag(name: str) -> str:
    return name if ":" in name else f"{name}:latest"


def installed_models(max_age: float = 30) -> set[str]:
    """Tags Ollama has on disk (cached briefly; empty when Ollama is not reachable)."""
    global _installed_cache
    stamp, names = _installed_cache
    if time.monotonic() - stamp < max_age:
        return names
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2) as response:
            names = {_full_tag(m["name"]) for m in json.load(response).get("models", [])}
    except Exception:
        names = set()
    _installed_cache = (time.monotonic(), names)
    return names


def candidates_for(role: str) -> tuple[str, ...]:
    if role not in ROLES:
        raise ValueError(f"Unknown model role {role!r}; expected one of {ROLES}")
    override = os.getenv(f"SOVEREIGN_MODEL_{role.upper()}")
    if override:
        return (override,)
    return active_tier().models[role]


def model_for(role: str, installed: set[str] | None = None) -> str:
    """The first of the role's models that is installed, else the preferred one."""
    options = candidates_for(role)
    if len(options) == 1:
        return options[0]
    have = installed_models() if installed is None else installed
    for tag in options:
        if _full_tag(tag) in have:
            return tag
    return options[0]


def role_models() -> dict[str, str]:
    return {role: model_for(role) for role in ROLES}


def summary() -> dict:
    tier = active_tier()
    return {"tier": tier.name, "tier_note": tier.note, "models": role_models()}


# ------------------------------------------------------------- runtime settings

def keep_alive() -> str | int:
    """How long Ollama keeps a model in GPU memory after a reply. -1 = while Sovereign runs."""
    value = os.getenv("SOVEREIGN_KEEP_ALIVE", "-1").strip()
    try:
        return int(value)
    except ValueError:
        return value

