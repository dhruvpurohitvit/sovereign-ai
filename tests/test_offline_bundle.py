"""The offline bundle, with small stand-in packages: how it is made, what the installer refuses, and a real install."""

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
import make_offline_bundle as maker  # noqa: E402
import offline_install as installer  # noqa: E402
import sovereign  # noqa: E402

BundleError = installer.BundleError


def wheel(folder, name, needs=""):
    info = f"{name}-1.0.dist-info"
    with zipfile.ZipFile(folder / f"{name}-1.0-py3-none-any.whl", "w") as file:
        file.writestr(f"{name}/__init__.py", f"NAME = {name!r}\n")
        file.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n"
                      + (f"Requires-Dist: {needs}\n" if needs else ""))
        file.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nGenerator: test\n"
                      "Root-Is-Purelib: true\nTag: py3-none-any\n")
        file.writestr(f"{info}/RECORD", "".join(
            f"{path},,\n" for path in (f"{name}/__init__.py", f"{info}/METADATA", f"{info}/WHEEL", f"{info}/RECORD")))


def git(folder, *arguments):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", *arguments], check=True, capture_output=True)


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    """A tiny project with the same layout, its web app, its search model, and the wheels it needs."""
    root = tmp_path_factory.mktemp("project")
    web, model = root / "frontend-react", root / "models" / "all-MiniLM-L6-v2"
    for folder in (web / "src", web / "dist", model, root / "storage", root / "wheels"):
        folder.mkdir(parents=True)
    (root / "sovereign.py").write_text("print('started')\n")
    (root / "requirements.txt").write_text("alpha_pkg\n")
    (root / ".gitignore").write_text("/models/\nstorage/\nwheels/\ndist/\n")
    (web / "src" / "App.jsx").write_text("app")
    (web / "dist" / "index.html").write_text("<html>")
    (model / "modules.json").write_text("[]")
    (root / "storage" / "chats.db").write_text("private")
    wheel(root / "wheels", "alpha_pkg", needs="beta")
    wheel(root / "wheels", "beta")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "first")
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {"ROOT": root, "WEB": web, "EMBEDDING_DIR": model}.items():
            patch.setattr(sovereign, name, value)
        (web / "dist" / ".build-stamp").write_text(sovereign.web_sources_hash())
        yield root


@pytest.fixture(scope="module")
def made(project, tmp_path_factory):
    out = tmp_path_factory.mktemp("out") / "bundle"
    return out, maker.build(out, project / "wheels")


@pytest.fixture
def bundle(made, tmp_path):
    return Path(shutil.copytree(made[0], tmp_path / "bundle"))


def change_manifest(bundle, change):
    file = bundle / installer.MANIFEST
    manifest = json.loads(file.read_text())
    change(manifest)
    file.write_text(json.dumps(manifest))


# ------------------------------------------------------------------ making it

def test_what_is_in_the_bundle(made):
    out, archive = made
    manifest = installer.verify(out)
    assert {"install.py", "INSTALL.txt", "requirements.lock", "wheels/beta-1.0-py3-none-any.whl", "app/sovereign.py",
            "app/frontend-react/dist/index.html", "app/models/all-MiniLM-L6-v2/modules.json"} <= set(manifest["files"])
    assert not [name for name in manifest["files"] if "storage" in name or ".git/" in name]
    first, second = (out / "requirements.lock").read_text().splitlines()
    digest = installer.sha256(out / "wheels" / "alpha_pkg-1.0-py3-none-any.whl")
    assert first == f"alpha-pkg==1.0 --hash=sha256:{digest}"
    assert second.startswith("beta==1.0 ")
    with zipfile.ZipFile(archive) as file:
        assert {f"bundle/{name}" for name in (*manifest["files"], "manifest.json")} <= set(file.namelist())


@pytest.mark.parametrize("path, text, message", [
    ("sovereign.py", "changed", "not committed"),
    ("frontend-react/dist/.build-stamp", "old", "web app"),
    ("models/all-MiniLM-L6-v2/modules.json", None, "search model"),
    ("wheels/beta-1.0.tar.gz", "source", "not a wheel"),
    ("wheels/beta-2.0-py3-none-any.whl", "x", "two versions"),
])
def test_what_cannot_become_a_bundle(project, tmp_path, path, text, message):
    file = project / path
    before = file.read_bytes() if file.exists() else None
    try:
        file.unlink() if text is None else file.write_text(text)
        with pytest.raises(BundleError, match=message):
            maker.build(tmp_path / "bundle", project / "wheels")
    finally:
        file.unlink(missing_ok=True) if before is None else file.write_bytes(before)
    assert not (tmp_path / "bundle").exists()


def test_a_missing_package_is_noticed_here_and_not_offline(project, tmp_path):
    wheel(tmp_path, "alpha_pkg", needs="beta")
    with pytest.raises(subprocess.CalledProcessError):
        maker.build(tmp_path / "bundle", tmp_path)


def test_an_existing_folder_is_left_alone(made, project):
    with pytest.raises(BundleError, match="exists"):
        maker.build(made[0], project / "wheels")


# ---------------------------------------------------------------- checking it

def test_a_changed_file(bundle):
    (bundle / "app" / "sovereign.py").write_text("print('changed')\n")
    with pytest.raises(BundleError, match="app/sovereign.py was changed"):
        installer.verify(bundle)


def test_an_extra_file(bundle):
    (bundle / "wheels" / "extra.whl").write_text("x")
    with pytest.raises(BundleError, match="do not belong here: .*extra.whl"):
        installer.verify(bundle)


def test_a_missing_file(bundle):
    (bundle / "requirements.lock").unlink()
    with pytest.raises(BundleError, match="missing files: .*requirements.lock"):
        installer.verify(bundle)


@pytest.mark.parametrize("name", ["../outside.txt", "app/../../outside.txt", "/etc/passwd", "C:/outside.txt",
                                  "app\\..\\..\\outside.txt", "app/x:stream", "app//x", "app/.. /x", "", "."])
def test_a_path_outside_the_bundle(bundle, name):
    (bundle.parent / "outside.txt").write_text("x")
    digest = installer.sha256(bundle.parent / "outside.txt")
    change_manifest(bundle, lambda manifest: manifest["files"].update({name: digest}))
    with pytest.raises(BundleError, match="outside the bundle"):
        installer.verify(bundle)


@pytest.mark.parametrize("key, value", [("system", "Plan9"), ("machine", "vax"), ("python", "2.7")])
def test_the_wrong_platform(bundle, key, value):
    change_manifest(bundle, lambda manifest: manifest["platform"].update({key: value}))
    with pytest.raises(BundleError, match="this bundle is for"):
        installer.verify(bundle)


@pytest.mark.parametrize("text", [None, "", "[]", "{}", '{"platform": {}, "files": 3}'])
def test_no_usable_manifest(bundle, text):
    file = bundle / installer.MANIFEST
    file.unlink() if text is None else file.write_text(text)
    with pytest.raises(BundleError, match="missing or damaged"):
        installer.verify(bundle)


def test_a_link(bundle, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    try:
        os.symlink(tmp_path / "elsewhere", bundle / "app" / "link", target_is_directory=True)
    except OSError:
        pytest.skip("this Windows account may not make links")
    with pytest.raises(BundleError, match="is a link"):
        installer.verify(bundle)


# -------------------------------------------------------------- installing it

def run(bundle, target, *flags):
    return subprocess.run([sys.executable, *flags, str(bundle / "install.py"), str(target)], cwd=bundle,
                          capture_output=True, text=True, timeout=90)


def test_nothing_runs_and_nothing_is_written_when_a_file_was_added(bundle, tmp_path):
    """The added file is a module that install.py itself needs: Python must not pick it up from the bundle."""
    (bundle / "json.py").write_text(f"open({str(tmp_path / 'ran')!r}, 'w')\n")
    for flags, message in (((), "python -I install.py"), (("-I",), "do not belong here: ['json.py']")):
        done = run(bundle, tmp_path / "target", *flags)
        assert done.returncode == 1 and message in done.stderr
        assert not (tmp_path / "ran").exists() and not (tmp_path / "target").exists()


def test_a_running_sovereign_and_a_folder_in_the_bundle_are_refused(bundle, tmp_path):
    with pytest.raises(BundleError, match="outside the bundle"):
        installer.install(bundle, bundle / "here")
    (tmp_path / "target" / ".sovereign").mkdir(parents=True)
    (tmp_path / "target" / ".sovereign" / "sovereign.pid").write_text("1")
    with pytest.raises(BundleError, match="Stop it first"):
        installer.install(bundle, tmp_path / "target")


def test_a_real_install(bundle, tmp_path, monkeypatch):
    target = tmp_path / "my target"
    (target / "storage").mkdir(parents=True)
    (target / "storage" / "chats.db").write_text("mine")
    done = run(bundle, target, "-I")
    assert done.returncode == 0, done.stderr + done.stdout
    python = target / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    said = subprocess.run([str(python), "-c", "import alpha_pkg, beta; print(alpha_pkg.NAME, beta.NAME)"],
                          capture_output=True, text=True, timeout=30).stdout
    assert said.split() == ["alpha_pkg", "beta"]
    assert (target / "storage" / "chats.db").read_text() == "mine"

    # The launcher finds everything in place, so it asks neither pip nor npm for anything.
    monkeypatch.setattr(sovereign, "ROOT", target)
    monkeypatch.setattr(sovereign, "WEB", target / "frontend-react")
    marker = (target / ".sovereign" / "requirements.sha256").read_text()
    assert marker == sovereign.files_hash(target / "requirements.txt")
    assert (target / "frontend-react" / "dist" / ".build-stamp").read_text() == sovereign.web_sources_hash()
