"""The one-command launcher and the endpoints its tray icon and the Android app use."""

import sys
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import api

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import sovereign  # noqa: E402


def test_tray_control_needs_the_secret_token(monkeypatch):
    monkeypatch.setattr(api, "CONTROL_TOKEN", "s3cret-token")
    with TestClient(api.app) as client:
        assert client.get("/local/status").status_code == 404
        assert client.get("/local/status", headers={"X-Sovereign-Control": "wrong"}).status_code == 404
        ok = client.get("/local/status", headers={"X-Sovereign-Control": "s3cret-token"})
        assert ok.status_code == 200 and "waiting" in ok.json()
        paused = client.post("/local/sharing", json={"paused": True}, headers={"X-Sovereign-Control": "s3cret-token"})
        assert paused.json()["sharing_paused"] is True
        client.post("/local/sharing", json={"paused": False}, headers={"X-Sovereign-Control": "s3cret-token"})


def test_tray_control_is_off_without_a_token(monkeypatch):
    monkeypatch.setattr(api, "CONTROL_TOKEN", "")
    with TestClient(api.app) as client:
        assert client.get("/local/status", headers={"X-Sovereign-Control": ""}).status_code == 404


def test_android_app_download(monkeypatch, tmp_path):
    apk = tmp_path / "Sovereign-AI.apk"
    with TestClient(api.app) as client:
        monkeypatch.setattr(api, "ANDROID_APK", apk)
        assert client.get("/app/info").json() == {"android_app": False}
        assert client.get("/app/android").status_code == 404
        apk.write_bytes(b"PK fake apk")
        assert client.get("/app/info").json() == {"android_app": True}
        response = client.get("/app/android")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/vnd.android.package-archive"


def test_web_build_stamp_changes_with_the_source(tmp_path, monkeypatch):
    web = tmp_path / "frontend-react"
    (web / "src").mkdir(parents=True)
    (web / "src" / "App.jsx").write_text("one")
    monkeypatch.setattr(sovereign, "ROOT", tmp_path)
    monkeypatch.setattr(sovereign, "WEB", web)
    first = sovereign.web_sources_hash()
    assert first == sovereign.web_sources_hash()
    (web / "src" / "App.jsx").write_text("two")
    assert sovereign.web_sources_hash() != first


def test_autostart_on_and_off(tmp_path, monkeypatch):
    target = tmp_path / "autostart" / "entry"
    monkeypatch.setattr(sovereign, "_autostart_file", lambda: target)
    sovereign.set_autostart(True)
    assert sovereign.autostart_enabled() and "sovereign.py" in target.read_text() and " run" in target.read_text()
    sovereign.set_autostart(False)
    assert not sovereign.autostart_enabled()


def test_port_in_use_detection():
    import socket

    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        busy = server.getsockname()[1]
        assert sovereign.port_in_use(busy)
    assert not sovereign.port_in_use(busy)


def test_install_folder_check_is_quiet_outside_windows(monkeypatch):
    monkeypatch.setattr(sovereign, "IS_WIN", False)
    sovereign.check_install_folder()  # must not prompt or exit


def test_model_setup_falls_back_when_the_newest_model_is_missing(monkeypatch):
    from backend import model_config

    monkeypatch.setattr(model_config, "_active", model_config.TIERS_BY_NAME["medium"])
    for role in model_config.ROLES:
        monkeypatch.delenv(f"SOVEREIGN_MODEL_{role.upper()}", raising=False)
    monkeypatch.setattr(sovereign, "installed_models", lambda: set())
    pulled = []

    def fake_run(cmd, **kwargs):
        pulled.append(cmd[-1])
        return 1 if cmd[-1] == "qwen3-vl:8b" else 0  # an older Ollama without the new vision model

    monkeypatch.setattr(sovereign, "run", fake_run)
    monkeypatch.setattr(sovereign.ollama_guard, "ACTIVE", False)
    monkeypatch.setattr("backend.setup_models.verify", lambda tag: True)  # never this computer's real models
    sovereign.ensure_models("ollama", skip=False, config={})
    # Chat and code share one model (downloaded once); vision falls back.
    assert pulled == ["qwen3:8b", "qwen3-vl:8b", "qwen2.5vl:7b"]


def test_saying_no_to_the_models_is_remembered(monkeypatch):
    from backend import model_config

    monkeypatch.setattr(model_config, "_active", model_config.TIERS_BY_NAME["medium"])
    monkeypatch.setattr(sovereign, "installed_models", lambda: set())
    asked, pulled, config = [], [], {}
    monkeypatch.setattr(sovereign, "ask_yes", lambda question, default: asked.append(question) or False)
    monkeypatch.setattr(sovereign, "run", lambda cmd, **kwargs: pulled.append(cmd) or 0)

    sovereign.ensure_models("ollama", skip=False, config=config)
    sovereign.ensure_models("ollama", skip=False, config=config)  # a later start does not ask again
    assert (len(asked), pulled, config) == (1, [], {"download_models": False})

    sovereign.ensure_models("ollama", skip=False, config=config, ask=True)  # "setup" asks again
    assert len(asked) == 2


def test_onedrive_folders_are_detected(monkeypatch):
    monkeypatch.setenv("OneDrive", r"C:\Users\Asus\OneDrive")
    assert sovereign.in_cloud_sync_folder(Path(r"C:\Users\Asus\OneDrive\Desktop\rec\sovereign-ai"))
    assert sovereign.in_cloud_sync_folder(Path(r"C:\Users\Asus\OneDrive - VIT\sovereign-ai"))
    assert not sovereign.in_cloud_sync_folder(Path(r"C:\Sovereign"))


def test_ollama_runs_with_speed_settings_on_this_computer_only(monkeypatch):
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.delenv("OLLAMA_KV_CACHE_TYPE", raising=False)
    env = sovereign.ollama_env()
    assert env["OLLAMA_HOST"] == sovereign.ollama_guard.ADDRESS
    assert env["OLLAMA_HOST"].startswith("127.0.0.1:")
    assert env["OLLAMA_FLASH_ATTENTION"] == "1" and env["OLLAMA_KV_CACHE_TYPE"] == "q8_0"
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", "f16")
    assert sovereign.ollama_env()["OLLAMA_KV_CACHE_TYPE"] == "f16"  # the user's own choice wins


def test_a_smaller_installed_model_is_used_and_nothing_is_downloaded(monkeypatch, capsys):
    from backend import model_config

    monkeypatch.delenv("SOVEREIGN_TIER", raising=False)
    monkeypatch.setattr(model_config, "_active", model_config.TIERS_BY_NAME["large"])
    monkeypatch.setattr(sovereign, "installed_models", lambda: {"qwen3:8b", "qwen3-vl:8b"})
    monkeypatch.setattr(sovereign, "pull_model", lambda *_: pytest.fail("downloaded without asking"))
    sovereign.ensure_models("ollama", skip=False, config={"download_models": True})
    assert "qwen3:14b is recommended" in capsys.readouterr().out


def test_an_older_yes_does_not_cover_other_models(monkeypatch):
    from backend import model_config

    monkeypatch.setattr(model_config, "_active", model_config.TIERS_BY_NAME["medium"])
    monkeypatch.setattr(sovereign, "installed_models", lambda: set())
    monkeypatch.setattr(sovereign, "ask_yes", lambda *_: False)
    monkeypatch.setattr(sovereign, "pull_model", lambda *_: pytest.fail("downloaded without asking"))
    sovereign.ensure_models("ollama", skip=False, config={"download_models": True, "agreed": ["qwen3:4b"]})


def test_an_unverified_model_is_neither_used_nor_followed_by_other_downloads(monkeypatch):
    from backend import model_config

    monkeypatch.setattr(model_config, "_active", model_config.TIERS_BY_NAME["medium"])
    model_config.set_verified("qwen3:8b", False)
    monkeypatch.setattr(sovereign, "installed_models", lambda: {"qwen3:8b", "qwen3-vl:8b"})
    pulled = []
    monkeypatch.setattr(sovereign, "pull_model", lambda _, tag: pulled.append(tag) or sovereign.UNVERIFIED)
    with pytest.raises(SystemExit):
        sovereign.ensure_models("ollama", skip=False, config={})
    assert pulled == ["qwen3:8b"]


def test_docker_images_come_by_digest_and_only_when_docker_runs(monkeypatch):
    pulled, said, state = [], [], {"code": 1}
    monkeypatch.setattr(sovereign.shutil, "which", lambda name: None)
    monkeypatch.setattr(sovereign, "quiet", lambda *_, **__: types.SimpleNamespace(returncode=state["code"]))
    monkeypatch.setattr(sovereign, "run", lambda command: pulled.append(command) or 0)
    monkeypatch.setattr(sovereign, "interactive", lambda: False)
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(sovereign, "say", said.append)
    for missing in ("not installed", "not running"):
        with pytest.raises(SystemExit):
            sovereign.get_docker_images([])
        assert missing in said[-1] and pulled == []
        monkeypatch.setattr(sovereign.shutil, "which", lambda name: "docker")
    state["code"] = 0
    sovereign.get_docker_images([])
    assert pulled and all(command[:2] == ["docker", "pull"] and "@sha256:" in command[2] for command in pulled)
