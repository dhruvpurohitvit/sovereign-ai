"""Downloads from an imitated Hugging Face, and the check of a pulled Ollama model. Nothing leaves this computer."""

import hashlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from huggingface_hub import HfApi

from backend import hf_hub, model_config, setup_models

COMMIT = "c" * 40
CONTENT = b"model weights " * 200_000
REPO, FILE = "someone/tiny-GGUF", "sub/tiny.gguf"


class FakeHub:
    def __init__(self):
        self.lfs = {"sha256": hashlib.sha256(CONTENT).hexdigest(), "size": len(CONTENT), "pointerSize": 134}
        self.content = CONTENT
        self.send = len(CONTENT)  # stop after this many bytes
        self.go_on = threading.Event()  # half a file is sent, then the server waits for this
        self.go_on.set()
        self.requests = []
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                hub.requests.append((self.path, self.headers.get("Authorization")))
                if self.path.startswith("/api/models/"):
                    file = {"rfilename": FILE, "size": len(CONTENT), "blobId": "d" * 40}
                    if hub.lfs:
                        file["lfs"] = hub.lfs
                    data = json.dumps({"_id": "1", "id": REPO, "modelId": REPO, "sha": COMMIT, "private": False,
                                       "tags": [], "downloads": 0, "likes": 0, "siblings": [file]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(hub.content)))
                self.end_headers()
                half = len(hub.content) // 2
                try:
                    self.wfile.write(hub.content[:min(half, hub.send)])
                    self.wfile.flush()
                    hub.go_on.wait(10)
                    self.wfile.write(hub.content[half:hub.send])
                except ConnectionError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()


@pytest.fixture
def hub(monkeypatch, tmp_path):
    fake = FakeHub()
    monkeypatch.setattr(hf_hub, "MODELS_DIR", str(tmp_path))
    fake.folder = tmp_path
    fake.manager = hf_hub.HFHubManager(HfApi(endpoint=fake.url))
    yield fake
    fake.go_on.set()
    fake.server.shutdown()
    fake.server.server_close()


def finish(hub, download_id):
    deadline = time.monotonic() + 20
    while (state := hub.manager.get_download_status(download_id))["status"] == "downloading":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    while any(name.endswith(".part") for name in os.listdir(hub.folder)):  # removed right after the status
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return state


def test_a_verified_file_gets_its_name(hub):
    download_id = hub.manager.start_download(REPO, FILE, token="hf_test")
    assert "/" not in download_id
    state = finish(hub, download_id)
    assert state["status"] == "completed" and state["progress"] == 100 and state["commit"] == COMMIT
    assert (hub.folder / "tiny.gguf").read_bytes() == CONTENT
    # A fixed commit, never a branch that may have moved since the checksum was read.
    assert hub.requests[-1] == (f"/{REPO}/resolve/{COMMIT}/{FILE}", "Bearer hf_test")
    assert [f["filename"] for f in hub.manager.list_local_downloaded_files()] == ["tiny.gguf"]


def test_a_wrong_checksum_deletes_the_download_and_nothing_else(hub):
    (hub.folder / "tiny.gguf").write_bytes(b"an older, good file")
    hub.content = CONTENT[:-1] + b"X"
    state = finish(hub, hub.manager.start_download(REPO, FILE))
    assert state["status"] == "error" and "checksum" in state["error"]
    assert (hub.folder / "tiny.gguf").read_bytes() == b"an older, good file"
    assert os.listdir(hub.folder) == ["tiny.gguf"]


@pytest.mark.parametrize("lfs", [None, {"sha256": "", "size": 1, "pointerSize": 1}])
def test_without_a_published_checksum_nothing_is_downloaded(hub, lfs):
    hub.lfs = lfs
    state = finish(hub, hub.manager.start_download(REPO, FILE))
    assert state["status"] == "error" and "no checksum" in state["error"]
    assert not os.listdir(hub.folder) and len(hub.requests) == 1


def test_a_file_the_repository_does_not_list_is_refused(hub):
    state = finish(hub, hub.manager.start_download(REPO, "../../evil.gguf"))
    assert state["status"] == "error" and not os.listdir(hub.folder)


def test_an_interrupted_download_leaves_nothing(hub):
    hub.send = len(CONTENT) * 3 // 4
    state = finish(hub, hub.manager.start_download(REPO, FILE))
    assert state["status"] == "error" and not os.listdir(hub.folder)


def test_a_cancelled_download_leaves_nothing(hub):
    hub.go_on.clear()
    download_id = hub.manager.start_download(REPO, FILE)
    deadline = time.monotonic() + 10
    while not hub.manager.get_download_status(download_id)["downloaded_bytes"]:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert not (hub.folder / "tiny.gguf").exists()  # unverified bytes never carry the real name
    assert hub.manager.list_local_downloaded_files() == []
    assert hub.manager.start_download(REPO, FILE) == download_id  # not started twice
    assert hub.manager.cancel_download(download_id) is True
    hub.go_on.set()
    assert finish(hub, download_id)["status"] == "cancelled"
    assert not os.listdir(hub.folder)
    assert hub.manager.cancel_download(download_id) is False
    assert finish(hub, hub.manager.start_download(REPO, FILE))["status"] == "completed"  # and it can be tried again


def test_parts_of_a_killed_download_are_removed_later(hub):
    old, recent, foreign = (hub.folder / name for name in (f".{'1' * 32}.part", f".{'2' * 32}.part", "notes.part"))
    for path in (old, recent, foreign):
        path.write_bytes(b"x")
        os.utime(path, (1, 1))
    os.utime(recent)
    hub.manager._remove_abandoned()
    assert not old.exists() and recent.exists() and foreign.exists()


def test_a_file_is_checked_again_before_it_is_loaded(hub):
    finish(hub, hub.manager.start_download(REPO, FILE))
    hub.manager.check_before_loading("tiny.gguf")
    (hub.folder / "tiny.gguf").write_bytes(b"swapped")
    with pytest.raises(ValueError, match="changed"):
        hub.manager.check_before_loading("tiny.gguf")
    (hub.folder / "unknown.gguf").write_bytes(b"x")
    with pytest.raises(ValueError, match="never checked"):
        hub.manager.check_before_loading("unknown.gguf")


# --------------------------------------------------------- models pulled by Ollama

def pulled(folder, manifest_path, contents=(b"config", b"weights", b"template")):
    digests = []
    (folder / "blobs").mkdir(parents=True, exist_ok=True)
    for content in contents:
        name = hashlib.sha256(content).hexdigest()
        (folder / "blobs" / f"sha256-{name}").write_bytes(content)
        digests.append({"digest": f"sha256:{name}"})
    path = folder / manifest_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"config": digests[0], "layers": digests[1:]}), encoding="utf-8")
    return [digest["digest"] for digest in digests]


@pytest.mark.parametrize("tag, path", [
    ("qwen3:8b", "manifests/registry.ollama.ai/library/qwen3/8b"),
    ("qwen3", "manifests/registry.ollama.ai/library/qwen3/latest"),
    ("qwen3:8b", "manifests-v2/ollama.com/library/qwen3/8b"),
    ("someone/model:q4", "manifests/registry.ollama.ai/someone/model/q4"),
    ("hf.co/Qwen/Qwen3-8B-GGUF:Q4_K_M", "manifests/hf.co/Qwen/Qwen3-8B-GGUF/Q4_K_M"),
])
def test_a_pulled_model_is_checked_against_its_digests(tmp_path, tag, path):
    digests = pulled(tmp_path, path)
    assert setup_models.damaged_files(tag, tmp_path) == []
    (tmp_path / "blobs" / digests[1].replace(":", "-")).write_bytes(b"changed")
    (tmp_path / "blobs" / digests[2].replace(":", "-")).unlink()
    assert setup_models.damaged_files(tag, tmp_path) == digests[1:]


def test_an_unusual_name_or_list_is_an_error_not_a_pass(tmp_path):
    for tag in ("../../x", "a/b/c/d:1", "", "..:8b"):
        with pytest.raises(ValueError):
            setup_models.damaged_files(tag, tmp_path)
    with pytest.raises(FileNotFoundError):
        setup_models.damaged_files("absent:1b", tmp_path)
    pulled(tmp_path, "manifests/registry.ollama.ai/library/odd/latest")
    (tmp_path / "manifests/registry.ollama.ai/library/odd/latest").write_text('{"layers": []}', encoding="utf-8")
    with pytest.raises(ValueError):
        setup_models.damaged_files("odd", tmp_path)


def test_setup_stops_at_a_damaged_model(tmp_path, monkeypatch, capsys):
    digests = pulled(tmp_path, "manifests/registry.ollama.ai/library/qwen3/8b")
    pulls = []
    monkeypatch.setattr(model_config, "summary", lambda: {
        "tier": "t", "tier_note": "n", "models": {"general": "qwen3:8b", "coder": "qwen3:8b"}})
    monkeypatch.setattr(model_config, "OLLAMA_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(setup_models.shutil, "which", lambda name: name)
    monkeypatch.setattr(setup_models.hardware, "models_dir", lambda: tmp_path)
    monkeypatch.setattr(setup_models.ollama_guard, "pull",
                        lambda program, tag, timeout: pulls.append(tag) or type("Done", (), {"returncode": 0}))
    assert setup_models.main() == 0 and pulls == ["qwen3:8b"]  # shared by two roles, pulled and checked once
    assert "every file matches" in capsys.readouterr().out
    (tmp_path / "blobs" / digests[1].replace(":", "-")).write_bytes(b"changed")
    assert setup_models.main() == 1
    assert "damaged" in capsys.readouterr().out


class FakeOllama:
    """Only what removing a model needs."""

    def __init__(self, deletes=True):
        self.models, self.removed = {"qwen3:8b"}, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_DELETE(self):
                tag = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["model"]
                fake.removed.append(tag)
                if deletes:
                    fake.models.discard(tag)
                self.send_response(200 if deletes else 500)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                data = json.dumps({"models": [{"name": name} for name in fake.models]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()


@pytest.mark.parametrize("deletes", [True, False])
def test_a_damaged_model_is_removed_and_never_used(tmp_path, monkeypatch, deletes):
    digests = pulled(tmp_path, "manifests/registry.ollama.ai/library/qwen3/8b")
    ollama = FakeOllama(deletes)
    monkeypatch.setattr(model_config, "OLLAMA_URL", ollama.url)
    monkeypatch.setattr(model_config, "_installed_cache", (float("-inf"), set()))
    monkeypatch.setattr(setup_models.hardware, "models_dir", lambda: tmp_path)
    blob = tmp_path / "blobs" / digests[1].replace(":", "-")
    good = blob.read_bytes()
    blob.write_bytes(b"changed")
    accepted, found = setup_models.check_pull("qwen3:8b")
    assert not accepted and ollama.removed == ["qwen3:8b"]
    assert ("was removed" if deletes else "could not be removed") in found
    assert "qwen3:8b" not in model_config.installed_models()
    blob.write_bytes(good)
    ollama.models.add("qwen3:8b")
    monkeypatch.setattr(model_config, "_installed_cache", (float("-inf"), set()))
    assert setup_models.check_pull("qwen3:8b")[0]  # downloaded again, and sound this time
    assert "qwen3:8b" in model_config.installed_models()
    ollama.server.shutdown()
    ollama.server.server_close()


def test_what_cannot_be_checked_is_not_used_but_also_not_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(model_config, "OLLAMA_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(setup_models, "_remove", lambda tag: pytest.fail("deleted"))

    def refuse(*_):
        raise PermissionError("no")

    monkeypatch.setattr(setup_models, "damaged_files", refuse)
    accepted, found = setup_models.check_pull("qwen3:8b")
    assert not accepted and "could not be checked" in found and "sign out" in found
    assert model_config.unverified_models() == {"qwen3:8b"}
    monkeypatch.setattr(model_config, "OLLAMA_URL", "http://192.168.1.20:11434")
    assert setup_models.check_pull("qwen3:8b")[0]  # another computer's files are its own business


@pytest.mark.parametrize("name", [".checksums.json", "x/.checksums.json", "tiny.gguf.exe"])
def test_only_model_files_can_be_downloaded(hub, name):
    with pytest.raises(ValueError, match="gguf"):
        hub.manager.start_download(REPO, name)
    assert hub.requests == []


def test_more_bytes_than_published_stop_the_download(hub):
    hub.content = CONTENT + b"x" * 3_000_000
    hub.send = len(hub.content)
    state = finish(hub, hub.manager.start_download(REPO, FILE))
    assert state["status"] == "error" and "more than the published size" in state["error"]
    assert os.listdir(hub.folder) == []


def test_a_failed_replace_keeps_the_older_record(hub, monkeypatch):
    finish(hub, hub.manager.start_download(REPO, FILE))
    hub.manager._remember("tiny.gguf", before := {"sha256": "older"})
    real = os.replace

    def busy(source, target):
        if str(target).endswith("tiny.gguf"):
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(hf_hub.os, "replace", busy)
    assert finish(hub, hub.manager.start_download(REPO, FILE))["status"] == "error"
    assert hub.manager._records() == {"tiny.gguf": before}


def test_one_file_is_hashed_at_a_time(hub, monkeypatch):
    finish(hub, hub.manager.start_download(REPO, FILE))
    running, most = [], []

    def slow(path):
        running.append(path)
        most.append(len(running))
        time.sleep(0.05)
        running.pop()
        return hashlib.sha256(CONTENT).hexdigest()

    monkeypatch.setattr(hf_hub, "file_sha256", slow)
    threads = [threading.Thread(target=hub.manager.check_before_loading, args=("tiny.gguf",)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most == [1, 1, 1, 1]
