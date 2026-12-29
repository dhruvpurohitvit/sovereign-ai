"""
Installs Sovereign from an offline bundle, without any network. Run it inside the bundle, with the same Python
version the bundle was made with:

    python -I install.py [folder]        the default folder is Sovereign in your home folder

Every file is compared with manifest.json first. When one was changed, added or is missing, nothing from the bundle
runs and nothing is installed. Whoever can change the bundle can change this file and the manifest too: compare the
SHA-256 of the zip file with the one that was shown when it was made, before you unpack it.

Only the standard library is used. scripts/make_offline_bundle.py copies this file into the bundle as install.py.
"""

import sys

# Without -I, Python would look for the modules below in the bundle first: a planted json.py would run before the check.
if __name__ == "__main__" and not sys.flags.isolated:
    sys.exit("Start it like this:  python -I install.py")

import hashlib
import json
import os
import platform
import shutil
import subprocess
import venv
from pathlib import Path

MANIFEST = "manifest.json"
LOCK = "requirements.lock"


class BundleError(Exception):
    pass


def this_platform() -> dict:
    return {"system": platform.system(), "machine": platform.machine().lower(),
            "python": "%d.%d" % sys.version_info[:2]}


def sha256(file: Path) -> str:
    digest = hashlib.sha256()
    with open(file, "rb") as stream:
        while block := stream.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def files_in(folder: Path) -> set[str]:
    """Every file as a/b/c. A link is refused: it could lead out of the folder."""
    found = set()
    for parent, folders, files in os.walk(folder):
        for name in folders + files:
            path = Path(parent, name)
            if path.is_symlink():
                raise BundleError(f"{path} is a link")
            if name in files:
                found.add(path.relative_to(folder).as_posix())
    return found


def _stays_inside(name: str) -> bool:
    """Also refuses what only Windows reads differently: backslashes, C:, and dots or spaces at the end."""
    return not set(name) & set("\\:") and all(part and part == part.rstrip(". ") for part in name.split("/"))


def verify(bundle: Path) -> dict:
    """The manifest, when the bundle is exactly what it says and fits this computer. Reads, and runs nothing."""
    try:
        manifest = json.loads((bundle / MANIFEST).read_text(encoding="utf-8"))
        wanted, files = manifest["platform"], manifest["files"]
        names = set(files)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise BundleError(f"{MANIFEST} is missing or damaged") from error
    for name in sorted(names):
        if not _stays_inside(name):
            raise BundleError(f"the manifest names a path outside the bundle: {name!r}")
    if wanted != this_platform():
        raise BundleError(f"this bundle is for {wanted}, and this is {this_platform()}")
    present = files_in(bundle) - {MANIFEST}
    if present != names:
        raise BundleError(f"missing files: {sorted(names - present)[:5]}, files that do not belong here: "
                          f"{sorted(present - names)[:5]}")
    for name in sorted(names):
        if sha256(bundle / name) != files[name]:
            raise BundleError(f"{name} was changed")
    return manifest


def pip_install(python: str, wheels: Path, *options: str) -> None:
    """pip without an index, a cache or the user's own settings, and only from ready-made packages."""
    subprocess.run([python, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "install", "--quiet",
                    "--no-index", "--no-cache-dir", "--only-binary", ":all:", "--find-links", str(wheels), *options],
                   check=True)


def install(bundle: Path, target: Path) -> Path:
    """Returns the Python of the new installation. An existing one is updated; chats and files stay."""
    verify(bundle)
    if target.is_relative_to(bundle):
        raise BundleError("choose a folder outside the bundle")
    if (target / ".sovereign" / "sovereign.pid").exists():
        raise BundleError(f"Sovereign is running in {target}. Stop it first: python sovereign.py stop")
    shutil.copytree(bundle / "app", target, dirs_exist_ok=True)
    print("Creating the Python environment")
    venv.create(target / ".venv", with_pip=True)
    python = target / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    print("Installing the packages")
    pip_install(str(python), bundle / "wheels", "--require-hashes", "-r", str(bundle / LOCK))
    # What sovereign.py writes after installing the packages, so that it does not try again online.
    state = target / ".sovereign"
    state.mkdir(exist_ok=True)
    wanted = hashlib.sha256(b"requirements.txt" + (target / "requirements.txt").read_bytes()).hexdigest()
    (state / "requirements.sha256").write_text(wanted)
    return python


def main() -> None:
    bundle = Path(__file__).resolve().parent
    target = Path(sys.argv[1] if len(sys.argv) > 1 else Path.home() / "Sovereign").resolve()
    print("Checking every file of the bundle")
    try:
        python = install(bundle, target)
    except BundleError as error:
        sys.exit(f"Not installed: {error}")
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"The bundle is in order, but installing it failed: {error}")
    print(f'\nInstalled in {target}. INSTALL.txt says how to add Ollama and the AI models. Then start it:\n'
          f'  "{python}" "{target / "sovereign.py"}" --skip-models --no-internet')


if __name__ == "__main__":
    main()
