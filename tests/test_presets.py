"""Which models are offered on which computer. The hardware is faked: nothing depends on this machine."""

import pytest

from backend import benchmark, hardware, model_config
from backend.model_config import CANDIDATES, DEFAULT_LICENCES, TIERS

GB = 1024**3
DISK = 500 * GB


def computer(vram=None, ram=16, disk=DISK):
    return hardware.Hardware(
        gpu_vendor="nvidia" if vram else None, vram_total_bytes=int(vram * GB) if vram else None,
        ram_total_bytes=int(ram * GB) if ram else None, disk_free_bytes=disk)


def choose(machine, measured=None, installed=frozenset()):
    return model_config.presets(model_config.model_options(machine, set(installed), measured or {}))


def result(speed, placement="gpu", accuracy=0.9):
    return {"generation_tokens_per_s": {"median": speed}, "first_token_s": {"median": 0.5},
            "placement": placement, "tool_accuracy": accuracy}


@pytest.mark.parametrize("machine, fast, balanced, smartest", [
    (computer(6), "qwen3:1.7b", "qwen3.5:4b", "qwen3.5:4b"),
    (computer(7.996), "qwen3:1.7b", "qwen3:8b", "qwen3:8b"),  # what an "8 GB" laptop card reports
    (computer(24, ram=64), "qwen3:1.7b", "qwen3.6:35b", "qwen3.6:35b"),
    (computer(None, ram=16), "qwen3:1.7b", "qwen3.5:4b", "qwen3:8b"),
    (computer(None, ram=8), "qwen3:1.7b", "qwen3:1.7b", "qwen3:1.7b"),
])
def test_presets_fit_the_computer(machine, fast, balanced, smartest):
    chosen = choose(machine)
    assert [chosen[name].model for name in model_config.PRESETS] == [fast, balanced, smartest]
    assert all(preset.fits and preset.why and not preset.needs_measuring for preset in chosen.values())


def test_low_ram_still_gets_a_model_and_the_truth():
    for machine in (computer(None, ram=4), computer(None, ram=None), computer(8, disk=GB)):
        chosen = choose(machine)
        assert {preset.model for preset in chosen.values()} == {"qwen3:1.7b"}
        assert not any(preset.fits for preset in chosen.values())
        assert "Nothing fits well" in chosen["fast"].why


def test_a_mixture_of_experts_in_ram_is_only_a_proposal():
    smartest = choose(computer(8, ram=32))["smartest"]
    assert smartest.model == "qwen3.6:35b" and smartest.needs_measuring and smartest.until_measured == "qwen3:8b"
    assert "Needs measuring" in smartest.why
    assert not choose(computer(8, ram=16))["smartest"].needs_measuring  # not enough RAM
    # Measured here, it is a normal choice; measured as too slow, it is none at all.
    good = choose(computer(8, ram=32), {"qwen3.6:35b": result(12, "split")})["smartest"]
    assert good.model == "qwen3.6:35b" and not good.needs_measuring
    slow = choose(computer(8, ram=32), {"qwen3.6:35b": result(2, "split")})["smartest"]
    assert slow.model == "qwen3:8b" and not slow.needs_measuring


def test_measurements_overrule_size():
    machine = computer(8)
    assert choose(machine, {"qwen3:8b": result(6)})["balanced"].model == "qwen3.5:4b"  # too slow
    assert choose(machine, {"qwen3:8b": result(6)})["smartest"].model == "qwen3:8b"  # still fine for this one
    assert choose(machine, {"qwen3:8b": result(50, accuracy=0.2)})["smartest"].model == "qwen3.5:4b"
    both = {"qwen3:1.7b": result(90, accuracy=0.3), "qwen3.5:4b": result(70), "qwen3:8b": result(45)}
    assert choose(machine, both)["fast"].model == "qwen3.5:4b"  # the quickest that can use tools
    # One speed has nothing to be compared with.
    assert choose(machine, {"qwen3:8b": result(45)})["fast"].model == "qwen3:1.7b"


def test_every_candidate_is_explained_and_only_a_measurement_has_a_number():
    options = model_config.model_options(computer(8), {"qwen3:8b"}, {"qwen3:8b": result(41.5)})
    assert [option.tag for option in options] == [candidate.tag for candidate in CANDIDATES]
    for option in options:
        assert option.why and option.download_bytes > 0 and option.licence
        assert option.licence_source.startswith("https://") and option.licence_checked
        if option.tag == "qwen3:8b":
            assert (option.tokens_per_second, option.installed) == (41.5, True)
        else:
            assert option.tokens_per_second is option.first_token_s is option.tool_accuracy is None


def test_a_model_already_downloaded_needs_no_disk_space():
    options = model_config.model_options(computer(8, disk=GB), {"qwen3:8b"}, {})
    fits = {option.tag: option.fits for option in options}
    assert fits["qwen3:8b"] and not fits["qwen3.5:4b"]


def test_every_default_model_has_a_checked_open_licence():
    known = {candidate.tag: candidate for candidate in CANDIDATES}
    assert all(candidate.licence in DEFAULT_LICENCES for candidate in CANDIDATES)
    assert [c.download_bytes for c in CANDIDATES] == sorted(c.download_bytes for c in CANDIDATES)
    for tier in TIERS:
        for tags in tier.models.values():
            assert set(tags) <= set(known), f"{tier.name} uses a model whose licence was not checked"
    assert "qwen2.5vl:3b" not in known  # research only, by its publisher's terms


def test_the_preset_setting(monkeypatch):
    for name in ("SOVEREIGN_MODEL_GENERAL", "SOVEREIGN_MODEL_CODER", "SOVEREIGN_MODEL_VISION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(model_config, "_active", model_config.TIERS_BY_NAME["medium"])
    monkeypatch.setattr(model_config, "_active_preset", None)
    monkeypatch.setattr(hardware, "detect", lambda: computer(8, ram=32))
    monkeypatch.setattr(model_config, "installed_models", lambda: set())
    monkeypatch.setattr(benchmark, "current", lambda *_: {})

    monkeypatch.setenv("SOVEREIGN_PRESET", "Fast")
    assert model_config.candidates_for("general") == ("qwen3:1.7b", "qwen3:8b")
    assert model_config.model_for("coder", installed={"qwen3:8b"}) == "qwen3:8b"  # not downloaded yet
    assert model_config.candidates_for("vision")[:2] == ("qwen3-vl:8b", "qwen2.5vl:7b")
    monkeypatch.setenv("SOVEREIGN_PRESET", "smartest")
    assert model_config.candidates_for("general") == ("qwen3:8b",)  # the proposal is not used before it was measured
    monkeypatch.setenv("SOVEREIGN_MODEL_GENERAL", "mine:1b")
    assert model_config.candidates_for("general") == ("mine:1b",)
    monkeypatch.setenv("SOVEREIGN_PRESET", "huge")
    with pytest.raises(ValueError, match="SOVEREIGN_PRESET"):
        model_config.candidates_for("coder")


def test_a_card_too_small_for_any_model_leaves_the_work_to_the_processor():
    for vram in (2, 3):
        chosen = choose(computer(vram, ram=32))
        assert chosen["fast"].model == "qwen3:1.7b" and all(preset.fits for preset in chosen.values())
        assert "qwen3.6:35b" not in {preset.model for preset in chosen.values()}


def test_an_unmeasured_model_in_ram_is_never_the_only_offer():
    tight = {"qwen3:1.7b": result(3, accuracy=0.1)}  # the only one that fits the card cannot use tools
    for preset in choose(computer(4, ram=32), tight).values():
        assert preset.model != "qwen3.6:35b" or preset.needs_measuring


def test_an_automatic_tier_uses_a_smaller_model_that_is_here(monkeypatch):
    for name in ("SOVEREIGN_TIER", "SOVEREIGN_PRESET", *(f"SOVEREIGN_MODEL_{role.upper()}" for role in model_config.ROLES)):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(model_config, "_active", model_config.TIERS_BY_NAME["large"])
    assert model_config.model_for("general", installed={"qwen3:8b"}) == "qwen3:8b"
    assert model_config.model_for("general", installed={"qwen3:8b", "qwen3:14b"}) == "qwen3:14b"
    assert model_config.model_for("general", installed=set()) == "qwen3:14b"
    monkeypatch.setenv("SOVEREIGN_TIER", "large")  # the operator's own choice stays
    assert model_config.candidates_for("general") == ("qwen3:14b",)
