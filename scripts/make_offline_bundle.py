"""
Makes a folder and a zip file from which Sovereign can be installed on a computer without a network.

It fits only the kind of computer and the Python version it is made with (Windows or Linux, for example Python 3.12).
Run it on such a computer that has a network, from the project folder:

    python sovereign.py setup                                  builds the web app and gets the document search model
    .venv/Scripts/python -m pip wheel -r requirements.txt -w ../wheels           (Linux: .venv/bin/python)
    .venv/Scripts/python scripts/make_offline_bundle.py --wheels ../wheels ../sovereign-offline

Only the first two commands use the network; this script does not. "pip wheel" downloads every Python package, and
builds the few that exist only as source code. That is the 1-3 GB which the normal setup downloads, mostly PyTorch.

Not in the bundle: Python itself, Ollama and the AI models. INSTALL.txt in the bundle says how to bring them along.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sovereign  # noqa: E402  the launcher: standard library only
from offline_install import (  # noqa: E402
    LOCK, MANIFEST, BundleError, files_in, pip_install, sha256, this_platform, verify)

INSTALL = """Sovereign AI without a network
==============================

This bundle is for {system} ({machine}) with Python {python}.

1. Before unpacking the zip file, compare its SHA-256 with the one that was shown when it was made:
     Windows   certutil -hashfile sovereign-offline.zip SHA256
     Linux     sha256sum sovereign-offline.zip
2. Python {python} must be installed. Bring its installer from python.org, or the packages of your Linux.
3. In this folder, run:
     python -I install.py
   It checks every file first, and installs nothing when one was changed, added or is missing.
4. Ollama and the AI models are not in here. On a computer with a network:
     - get the Ollama installer from https://ollama.com/download
     - run "ollama pull" for the models you want, for example those that Sovereign recommends
     - copy the folder "models" from .ollama in your home folder (or from where OLLAMA_MODELS points)
   On this computer, install Ollama and put that folder in the same place.
5. Start Sovereign with the command that install.py shows. On Windows it asks once for an administrator's approval,
   for the firewall rules that keep Ollama offline.
"""


def _git(*arguments: str) -> str:
    return subprocess.run(["git", "-C", str(sovereign.ROOT), *arguments], capture_output=True, check=True,
                          encoding="utf-8").stdout


def app_files() -> list[str]:
    """What git knows, and so never accounts, chats, logs or tokens."""
    if _git("status", "--porcelain", "--untracked-files=no"):
        raise BundleError("there are changes that are not committed")
    return [name for name in _git("ls-files", "-z").split("\0") if name]


def lock_lines(wheels: Path) -> list[str]:
    """One exact version and hash for each package."""
    lines = {}
    for file in sorted(wheels.iterdir()):
        parts = file.name.removesuffix(".whl").split("-")
        if file.suffix != ".whl" or len(parts) not in (5, 6):
            raise BundleError(f"{file.name} is not a wheel. Fill the folder with pip wheel")
        name = re.sub(r"[-_.]+", "-", parts[0]).lower()
        if name in lines:
            raise BundleError(f"there are two versions of {name}")
        lines[name] = f"{name}=={parts[1]} --hash=sha256:{sha256(file)}"
    return list(lines.values())


def build(out: Path, wheels: Path) -> Path:
    """Returns the zip file. Everything that can be wrong is checked before the first file is written."""
    root, dist, model = sovereign.ROOT, sovereign.WEB / "dist", sovereign.EMBEDDING_DIR
    if out.exists() or out.with_name(out.name + ".zip").exists():
        raise BundleError(f"{out} or its zip file exists already")
    files, lock = app_files(), lock_lines(wheels)
    stamp = dist / ".build-stamp"
    if not stamp.is_file() or stamp.read_text() != sovereign.web_sources_hash():
        raise BundleError("the web app is not built from this version. Run: python sovereign.py setup")
    if not (model / "modules.json").is_file():
        raise BundleError("the document search model is missing. Run: python sovereign.py setup")
    # A trial run: better to miss a package here than on a computer without a network.
    pip_install(sys.executable, wheels, "--dry-run", "--ignore-installed", "-r", str(root / "requirements.txt"))

    for name in files:
        copy = out / "app" / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, copy)
    for folder in (dist, model):
        shutil.copytree(folder, out / "app" / folder.relative_to(root), dirs_exist_ok=True)
    shutil.copytree(wheels, out / "wheels")
    shutil.copy2(Path(__file__).with_name("offline_install.py"), out / "install.py")
    (out / "INSTALL.txt").write_text(INSTALL.format(**this_platform()), encoding="utf-8")
    (out / LOCK).write_text("\n".join(lock) + "\n", encoding="utf-8")
    # The same command as in install.py, for wheels that need something the requirements do not.
    pip_install(sys.executable, out / "wheels", "--dry-run", "--ignore-installed", "--require-hashes",
                "-r", str(out / LOCK))

    manifest = {"commit": _git("rev-parse", "HEAD").strip(), "platform": this_platform(),
                "files": {name: sha256(out / name) for name in sorted(files_in(out))}}
    (out / MANIFEST).write_text(json.dumps(manifest, indent=1), encoding="utf-8")  # last: half a bundle has none
    verify(out)
    return Path(shutil.make_archive(str(out), "zip", out.parent, out.name))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--wheels", type=Path, required=True, help="the folder that pip wheel filled")
    parser.add_argument("out", type=Path, help="the new folder; the zip file goes beside it")
    options = parser.parse_args()
    try:
        file = build(options.out.resolve(), options.wheels.resolve())
    except BundleError as error:
        sys.exit(f"No bundle was made: {error}")
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"No bundle was made, the reason may be shown above: {error}")
    print(f"{file}\nSHA-256: {sha256(file)}\n"
          "Write this number down and take it along another way than the file itself.")


if __name__ == "__main__":
    main()
