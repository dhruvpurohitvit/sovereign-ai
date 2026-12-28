"""The Model hub's routes: what fits, checksums before loading, and a damaged pull."""
import subprocess

import pytest
from fastapi.testclient import TestClient

import sovereign
from backend import api, model_config, setup_models
from backend.hf_hub import hf_manager
from conftest import TEST_PASSWORD, TEST_USER


@pytest.fixture
def client():
    with TestClient(api.app) as test_client:
        login = test_client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        assert login.status_code == 200
        yield test_client


def test_presets_name_a_model_and_never_an_unmeasured_speed(client, monkeypatch):
    monkeypatch.setattr(model_config, "installed_models", lambda *args: set())
    monkeypatch.setattr("backend.benchmark.current", lambda *args: {})
    answer = client.get("/models/presets").json()
    tags = {model["tag"] for model in answer["models"]}
    assert set(answer["presets"]) == set(model_config.PRESETS)
    assert all(preset["model"] in tags for preset in answer["presets"].values())
    assert all(model["tokens_per_second"] is None for model in answer["models"])


def test_model_routes_need_a_sign_in():
    with TestClient(api.app) as anonymous:
        assert anonymous.get("/models/presets").status_code == 401
        assert anonymous.post("/models/download/cancel/x").status_code == 401


def test_a_file_without_a_checked_checksum_is_not_loaded(client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, "PROJECT_ROOT", str(tmp_path))
    folder = tmp_path / "models" / "downloads"
    folder.mkdir(parents=True)
    (folder / "own.gguf").write_bytes(b"x")
    monkeypatch.setattr(api.egress, "run", lambda *args, **kwargs: pytest.fail("Ollama was asked to load it"))
    response = client.post("/models/load", data={"filename": "own.gguf"})
    assert response.status_code == 409
    assert "checksum" in response.json()["detail"]


def test_a_damaged_pull_is_an_error(client, monkeypatch):
    pulled = subprocess.CompletedProcess([], 0, "ok", "")
    monkeypatch.setattr(api.ollama_guard, "pull", lambda *args, **kwargs: pulled)
    monkeypatch.setattr(setup_models, "check_pull", lambda tag: (False, f"{tag} is damaged"))
    response = client.post("/models/pull", data={"model_name": "qwen3:1.7b"})
    assert response.status_code == 502
    assert "damaged" in response.json()["detail"]


def test_cancelling_an_unknown_download(client):
    assert client.post("/models/download/cancel/none").json() == {"cancelled": False}


@pytest.mark.parametrize("code, sound, expected", [(0, True, 0), (0, False, sovereign.UNVERIFIED), (3, True, 3)])
@pytest.mark.parametrize("private", [True, False])
def test_the_launcher_checks_what_it_pulled(monkeypatch, private, code, sound, expected):
    monkeypatch.setattr(sovereign.ollama_guard, "ACTIVE", private)
    monkeypatch.setattr(sovereign.ollama_guard, "pull", lambda *args, **kwargs: subprocess.CompletedProcess([], code))
    monkeypatch.setattr(sovereign, "run", lambda *args, **kwargs: code)
    monkeypatch.setattr(setup_models, "verify", lambda tag: sound)
    assert sovereign.pull_model("ollama", "m") == expected


def test_the_hugging_face_token_travels_in_a_header_only(client, monkeypatch):
    seen = []
    monkeypatch.setattr(hf_manager, "search_models", lambda q, token=None: seen.append(token) or [])
    monkeypatch.setattr(hf_manager, "get_model_files", lambda repo, token=None: seen.append(token) or [])
    client.get("/models/search?q=x&hf_token=in-the-address", headers={"X-HF-Token": " secret "})
    client.get("/models/files?repo_id=a/b&hf_token=in-the-address")
    assert seen == ["secret", None]


def test_other_kinds_of_files_are_refused(client):
    response = client.post("/models/download", data={"repo_id": "a/b", "filename": ".checksums.json"})
    assert response.status_code == 400
