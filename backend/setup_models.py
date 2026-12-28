"""Pull the models this computer needs, and check them:  python -m backend.setup_models"""

from __future__ import annotations

import json
import re
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

from backend import hardware, model_config, ollama_guard


def _manifest(tag: str, folder: Path) -> dict:
    """Ollama's list of the files a model is made of. Raises OSError when it cannot be found."""
    owner, _, last = tag.rpartition("/")
    name, _, version = last.partition(":")
    parts = [*owner.split("/"), name] if owner else [name]
    if len(parts) == 1:
        parts = ["library", *parts]
    if len(parts) == 2:
        parts = ["registry.ollama.ai", *parts]
    parts.append(version or "latest")
    if len(parts) != 4 or not all(re.fullmatch(r"[\w][\w.:-]*", part) for part in parts):
        raise ValueError(f"{tag!r} is not a model name")
    # Newer versions of Ollama keep the list in manifests-v2, under their new address.
    newer = ["ollama.com" if parts[0] == "registry.ollama.ai" else parts[0], *parts[1:]]
    for path in (folder.joinpath("manifests-v2", *newer), folder.joinpath("manifests", *parts)):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
    raise FileNotFoundError(f"Ollama's file list for {tag} was not found in {folder}")


def damaged_files(tag: str, folder: Path | None = None) -> list[str]:
    """
    The digests of a model's files that are missing or whose content differs. Empty: the model is intact.
    Reads every byte, so call it once after a pull. Raises OSError or ValueError when it cannot check.
    """
    folder = folder or hardware.models_dir()
    manifest = _manifest(tag, folder)
    try:
        digests = [part["digest"] for part in [manifest["config"], *manifest["layers"]]]
    except (KeyError, TypeError) as error:
        raise ValueError(f"Ollama's file list for {tag} has an unknown format") from error
    damaged = []
    for digest in dict.fromkeys(digests):
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise ValueError(f"Ollama's file list for {tag} names an unknown kind of checksum")
        try:
            if hardware.file_sha256(folder / "blobs" / digest.replace(":", "-")) != digest.removeprefix("sha256:"):
                damaged.append(digest)
        except FileNotFoundError:
            damaged.append(digest)
    return damaged


def _remove(tag: str) -> bool:
    """Delete a damaged model through Ollama. True only when Ollama no longer lists it."""
    request = urllib.request.Request(f"{model_config.OLLAMA_URL}/api/delete", method="DELETE",
                                     data=json.dumps({"model": tag}).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(request, timeout=30).close()
    except urllib.error.HTTPError:
        pass  # 404 when it is already gone; the list below decides
    except OSError:
        return False
    try:
        with urllib.request.urlopen(f"{model_config.OLLAMA_URL}/api/tags", timeout=5) as response:
            left = {model["name"] for model in json.load(response)["models"]}
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return (tag if ":" in tag else f"{tag}:latest") not in left


def check_pull(tag: str) -> tuple[bool, str]:
    """(may be used, what was found) for a model that was just pulled. A damaged one is removed."""
    if not ollama_guard.is_this_computer(model_config.OLLAMA_URL):
        return True, f"{tag} is on another computer, so its files were not checked."
    try:
        damaged = damaged_files(tag)
    except (OSError, ValueError) as error:
        model_config.set_verified(tag, False)
        advice = (" If Ollama was installed just now, sign out and in once, so that you may read its folder."
                  if isinstance(error, PermissionError) else "")
        return False, f"The files of {tag} could not be checked, so it is not used: {error}.{advice}"
    model_config.set_verified(tag, not damaged)
    if not damaged:
        return True, f"{tag}: every file matches its checksum."
    end = ("It was removed; download it again." if _remove(tag) else
           f"It could not be removed and will not be used. Remove it with `ollama rm {tag}`.")
    return False, f"{tag} is damaged: {len(damaged)} file(s) do not match their checksum. {end}"


def verify(tag: str) -> bool:
    good, found = check_pull(tag)
    print(f"  {'' if good else '! '}{found}")
    return good


def main() -> int:
    info = model_config.summary()
    print(f"GPU tier: {info['tier']} ({info['tier_note']})")
    ollama = shutil.which("ollama")
    if not ollama:
        print("Ollama is not installed. Get it from https://ollama.com and run this again.")
        return 1
    for model in dict.fromkeys(info["models"].values()):  # chat and code usually share one
        roles = " + ".join(role for role, tag in info["models"].items() if tag == model)
        print(f"\n[{roles}] ollama pull {model}")
        if ollama_guard.pull(ollama, model, timeout=6 * 3600).returncode != 0:
            print(f"Failed to pull {model}")
            return 1
        if not verify(model):
            return 1
    print("\nAll models ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
