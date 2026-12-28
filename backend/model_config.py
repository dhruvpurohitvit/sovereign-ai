"""
Which local model handles which job.

One place decides the models, instead of names scattered across the agent,
router and UI. Models are picked by *role* (general chat, code, vision) and by
the GPU's memory *tier*, so the same install works on a 6 GB laptop GPU and a
24 GB workstation. Every choice can be overridden with an environment variable.

    SOVEREIGN_TIER=max                  force a tier instead of auto-detecting
    SOVEREIGN_PRESET=balanced           fast, balanced or smartest: chat and code share the preset's model
    SOVEREIGN_MODEL_GENERAL=qwen3:14b   override one role

The most specific setting wins: a role, then the preset, then the tier.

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
from pathlib import Path

from backend import hardware, ollama_guard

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
            "vision": ("qwen3-vl:4b", "qwen3-vl:2b"),
        },
        note="Under 8 GB VRAM, or CPU only",
    ),
)

# ---------------------------------------------------------------- model facts

DEFAULT_LICENCES = ("Apache-2.0", "MIT")


@dataclass(frozen=True)
class Candidate:
    """
    `licence` is what the original publisher's model card said on `checked`, not the text Ollama ships:
    Ollama adds an Apache licence to qwen2.5vl:3b, which its publisher released for research only.
    `download_bytes` is the sum of the layers in Ollama's registry manifest, read on the same day.
    """

    tag: str
    download_bytes: int
    licence: str
    source: str
    checked: str
    brain: bool = False  # may be the one model that chat, code and agents share
    mixture_of_experts: bool = False  # usable with its expert layers in system RAM
    needs_ollama: str = ""  # the oldest version that the model's own files ask for


def _qwen(tag: str, download_bytes: int, card: str, **details) -> Candidate:
    return Candidate(tag, download_bytes, "Apache-2.0", f"https://huggingface.co/Qwen/{card}", "2026-12-29", **details)


# Smallest first. The presets take size as the stand-in for ability until a benchmark says otherwise.
CANDIDATES: tuple[Candidate, ...] = (
    _qwen("qwen3:1.7b", 1_359_292_957, "Qwen3-1.7B", brain=True),
    _qwen("qwen3-vl:2b", 1_889_519_136, "Qwen3-VL-2B-Instruct"),
    # Since 2507 qwen3:4b and qwen3:30b are the "Thinking" models, which is why the presets do not use them.
    _qwen("qwen3:4b", 2_497_293_444, "Qwen3-4B-Thinking-2507"),
    _qwen("qwen3.5:4b", 3_324_173_757, "Qwen3.5-4B", brain=True, needs_ollama="0.30.0"),
    _qwen("qwen3-vl:4b", 3_336_618_981, "Qwen3-VL-4B-Instruct"),
    _qwen("qwen3:8b", 5_225_387_677, "Qwen3-8B", brain=True),
    _qwen("qwen2.5vl:7b", 5_969_245_289, "Qwen2.5-VL-7B-Instruct"),
    _qwen("qwen3-vl:8b", 6_190_971_493, "Qwen3-VL-8B-Instruct"),
    _qwen("qwen3:14b", 9_276_198_077, "Qwen3-14B", brain=True),
    _qwen("qwen3:30b", 18_556_698_820, "Qwen3-30B-A3B-Thinking-2507", mixture_of_experts=True),
    _qwen("qwen3.6:35b", 22_621_314_161, "Qwen3.6-35B-A3B", brain=True, mixture_of_experts=True, needs_ollama="0.30.0"),
)

TIERS_BY_NAME = {tier.name: tier for tier in TIERS}


def detect_vram_gb() -> float | None:
    """Own memory of the largest GPU in GiB, or None without one (or with only an integrated GPU)."""
    total = hardware.detect().vram_total_bytes
    return total / 1024**3 if total else None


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


# Models whose files were damaged or could not be checked after the pull. Kept on disk, so that a restart remembers.
UNVERIFIED = Path(__file__).resolve().parent.parent / ".sovereign" / "unverified_models.json"


def unverified_models() -> set[str]:
    try:
        return set(json.loads(UNVERIFIED.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def set_verified(tag: str, verified: bool) -> None:
    before = unverified_models()
    after = before - {_full_tag(tag)} if verified else before | {_full_tag(tag)}
    if after != before:
        UNVERIFIED.parent.mkdir(parents=True, exist_ok=True)
        new = UNVERIFIED.with_suffix(".new")
        new.write_text(json.dumps(sorted(after)), encoding="utf-8")
        os.replace(new, UNVERIFIED)


def installed_models(max_age: float = 30) -> set[str]:
    """Tags Ollama has on disk and that may be used (cached briefly; empty when Ollama is not reachable)."""
    global _installed_cache
    stamp, names = _installed_cache
    if time.monotonic() - stamp < max_age:
        return names - unverified_models()
    try:
        with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=2) as response:
            names = {_full_tag(m["name"]) for m in json.load(response).get("models", [])}
    except Exception:
        names = set()
    _installed_cache = (time.monotonic(), names)
    return names - unverified_models()


def candidates_for(role: str) -> tuple[str, ...]:
    if role not in ROLES:
        raise ValueError(f"Unknown model role {role!r}; expected one of {ROLES}")
    override = os.getenv(f"SOVEREIGN_MODEL_{role.upper()}")
    if override:
        return (override,)
    options = active_tier().models[role]
    if role != "vision" and os.getenv("SOVEREIGN_PRESET", "").strip():
        chosen = active_preset_model()
        return (chosen, *(tag for tag in options if tag != chosen))
    if os.getenv("SOVEREIGN_TIER", "").strip().lower() in ("", "auto"):
        # The tier was only a guess from the card. A smaller model that is already here is used before a download.
        smaller = TIERS[TIERS.index(active_tier()) + 1:]
        options = tuple(dict.fromkeys([*options, *(tag for tier in smaller for tag in tier.models[role])]))
    return options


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


# --------------------------------------------------------------------- presets

PRESETS = ("fast", "balanced", "smartest")

# Rules of thumb for "does it fit", in bytes on top of the download. They decide, but are never shown as measured.
_CONTEXT = 2_000_000_000  # an 8K context and the runtime's own buffers
_SCREEN = 500_000_000  # what Windows and a browser keep on the graphics card
_SYSTEM = 3_500_000_000  # the operating system and Sovereign, when the model has to live in RAM
_SYSTEM_WITH_EXPERTS = 8_000_000_000  # the same, with room to keep working beside a 30B model

# Without a graphics card speed falls with size, so the presets stop at these downloads.
_CPU_LIMITS = {"balanced": 4_000_000_000, "smartest": 6_000_000_000}

# With a measurement from this computer: slower than this (tokens per second), or worse at tools, is not offered.
# 15 is about twice as fast as people read. At 5 the text still keeps up with a careful reader.
# Below 0.6 a model fails more than two of five tool tasks, and an agent chains several of them.
_SLOWEST = {"balanced": 15.0, "smartest": 5.0}
_LOWEST_TOOL_ACCURACY = 0.6


@dataclass(frozen=True)
class Option:
    """One model on this computer. The speed is None unless it was measured here."""

    tag: str
    fits: bool
    why: str
    placement: str  # "gpu" | "ram" | "gpu+ram" | "none"
    download_bytes: int
    licence: str
    licence_source: str
    licence_checked: str
    installed: bool
    tokens_per_second: float | None = None  # None: not measured yet
    first_token_s: float | None = None
    tool_accuracy: float | None = None
    needs_ollama: str = ""


@dataclass(frozen=True)
class Preset:
    name: str
    model: str
    fits: bool  # False only when nothing fits and this is merely the smallest model
    why: str
    needs_measuring: bool = False
    until_measured: str = ""  # the model that is used while `needs_measuring` is true


def _gb(size: int) -> str:
    return f"{size / 1e9:.1f} GB"


def _fit(candidate: Candidate, computer: hardware.Hardware, installed: bool) -> tuple[bool, str, str]:
    size, ram = candidate.download_bytes, computer.ram_total_bytes
    vram = computer.vram_total_bytes
    free = computer.disk_free_bytes
    if not installed and free is not None and size > free:
        return False, "none", f"The download is {_gb(size)}, but only {_gb(free)} is free on the disk"
    # A card that cannot hold even the smallest model is no help, so the processor does the work.
    if vram and vram >= CANDIDATES[0].download_bytes + _CONTEXT + _SCREEN:
        need = size + _CONTEXT + _SCREEN
        if need <= vram:
            return True, "gpu", f"Needs about {_gb(need)} of the graphics card's {_gb(vram)}"
        need_ram = size + _SYSTEM_WITH_EXPERTS
        if candidate.mixture_of_experts and ram and need_ram <= ram:
            return True, "gpu+ram", (f"Too big for the graphics card alone; its expert layers would use system RAM "
                                     f"(about {_gb(need_ram)} of {_gb(ram)} in all)")
        return False, "none", f"Needs about {_gb(need)}, the graphics card has {_gb(vram)}"
    if ram is None:
        return False, "none", "The size of this computer's memory could not be read"
    need = size + _CONTEXT + _SYSTEM
    if need > ram:
        return False, "none", f"Needs about {_gb(need)} of RAM, this computer has {_gb(ram)}"
    return True, "ram", f"Runs on the processor, in about {_gb(need)} of the {_gb(ram)} RAM"


def model_options(
    computer: hardware.Hardware | None = None, installed: set[str] | None = None, measured: dict | None = None,
) -> list[Option]:
    """Every candidate on this computer. `measured` is {tag: result} as backend.benchmark.current() returns it."""
    computer = computer or hardware.detect()
    installed = installed_models() if installed is None else installed
    if measured is None:
        from backend import benchmark  # it imports this module

        measured = benchmark.current(computer)
    options = []
    for candidate in CANDIDATES:
        have = _full_tag(candidate.tag) in installed
        fits, placement, why = _fit(candidate, computer, have)
        result = measured.get(candidate.tag)
        if result:  # it ran here, and that beats the rule of thumb
            fits = True
            placement = {"gpu": "gpu", "cpu": "ram", "split": "gpu+ram"}[result["placement"]]
            why = {"gpu": "Ran completely on the graphics card here", "ram": "Ran on the processor here",
                   "gpu+ram": "Ran here partly on the graphics card and partly on the processor"}[placement]
        options.append(Option(
            tag=candidate.tag, fits=fits, why=why, placement=placement, download_bytes=candidate.download_bytes,
            licence=candidate.licence, licence_source=candidate.source, licence_checked=candidate.checked,
            installed=have, needs_ollama=candidate.needs_ollama,
            tokens_per_second=result["generation_tokens_per_s"]["median"] if result else None,
            first_token_s=result["first_token_s"]["median"] if result else None,
            tool_accuracy=result["tool_accuracy"] if result else None,
        ))
    return options


def presets(options: list[Option] | None = None) -> dict[str, Preset]:
    options = model_options() if options is None else options
    brains = {candidate.tag for candidate in CANDIDATES if candidate.brain}
    brain_options = [option for option in options if option.tag in brains]  # still smallest first
    usable = [o for o in brain_options if o.fits
              and (o.tool_accuracy is None or o.tool_accuracy >= _LOWEST_TOOL_ACCURACY)]
    # A mixture of experts that spills into RAM is only a proposal until it was measured here.
    proven = [o for o in usable if o.placement != "gpu+ram" or o.tokens_per_second is not None]
    if not proven:
        smallest = next((o for o in brain_options if o.fits and o.placement != "gpu+ram"), brain_options[0])
        why = smallest.why if smallest.fits else f"Nothing fits well; this is the smallest model. {smallest.why}"
        return {name: Preset(name, smallest.tag, smallest.fits, why) for name in PRESETS}

    def largest(name: str) -> Option:
        def good(option: Option) -> bool:
            if option.tokens_per_second is not None:
                return option.tokens_per_second >= _SLOWEST[name]
            return option.placement != "ram" or option.download_bytes <= _CPU_LIMITS[name]

        return next((o for o in reversed(proven) if good(o)), proven[0])

    timed = [o for o in proven if o.tokens_per_second is not None]
    # Speeds are compared only with each other: a missing one says nothing about the model.
    fast = max(timed, key=lambda o: o.tokens_per_second) if len(timed) > 1 else proven[0]
    result = {"fast": Preset("fast", fast.tag, True, fast.why)}
    for name in ("balanced", "smartest"):
        option = largest(name)
        result[name] = Preset(name, option.tag, True, option.why)
    proposal = next((o for o in reversed(usable) if o not in proven), None)
    if proposal:
        result["smartest"] = Preset("smartest", proposal.tag, True, f"Needs measuring. {proposal.why}",
                                    needs_measuring=True, until_measured=result["smartest"].model)
    return result


_active_preset: tuple[str, str] | None = None


def active_preset_model() -> str:
    """The model behind SOVEREIGN_PRESET. Chosen once per start, so that a new measurement never swaps it mid-chat."""
    global _active_preset
    name = os.getenv("SOVEREIGN_PRESET", "").strip().lower()
    if name not in PRESETS:
        raise ValueError(f"SOVEREIGN_PRESET must be one of {list(PRESETS)}, got {name!r}")
    if _active_preset is None or _active_preset[0] != name:
        preset = presets()[name]
        _active_preset = (name, preset.until_measured or preset.model)
    return _active_preset[1]


# ------------------------------------------------------------- runtime settings

def parallel_slots() -> int:
    """How many answers Ollama works on at once. The launcher starts it with 1 unless the operator says otherwise."""
    value = os.getenv("OLLAMA_NUM_PARALLEL", "").strip()
    return int(value) if value.isdigit() and int(value) > 0 else 1


def keep_alive() -> str | int:
    """How long Ollama keeps a model in GPU memory after a reply. -1 = while Sovereign runs."""
    value = os.getenv("SOVEREIGN_KEEP_ALIVE", "-1").strip()
    try:
        return int(value)
    except ValueError:
        return value

