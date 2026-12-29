"""Voice: what is sent in, who may use it, and that words alone never allow anything. The real program runs where it is installed."""

import hashlib
import io
import subprocess
import sys
import types
import wave
import zipfile

import pytest
from fastapi.testclient import TestClient

from backend import api, audit, auth, desktop, isolation, speech
from backend.contracts import IsolationError
from backend.db import db
from conftest import TEST_PASSWORD, TEST_USER


def wav(seconds=0.5, rate=speech.RATE, channels=1):
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(channels)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(b"\0\0" * int(rate * seconds) * channels)
    return out.getvalue()


@pytest.fixture
def installed(monkeypatch, tmp_path):
    for name in (speech.PROGRAM, speech.MODEL):
        (tmp_path / name).write_bytes(b"x")
    monkeypatch.setattr(speech, "FOLDER", tmp_path)
    monkeypatch.setattr(speech, "_state", {"working": False, "problem": ""})
    monkeypatch.setattr(speech.sys, "platform", "win32")
    monkeypatch.setenv("SOVEREIGN_PROFILE", "personal")
    api.sharing.update_settings(voice=True)
    yield tmp_path
    api.sharing.update_settings(voice=False)


@pytest.fixture
def says(monkeypatch):
    """A stand-in for the speech program."""
    child = types.SimpleNamespace(words=b"\r\n Hello there.", returncode=0, specs=[], sounds=[], kill=lambda: None)

    def communicate(sound=None, timeout=None):
        child.sounds.append(sound)
        return child.words, None

    child.communicate = communicate
    monkeypatch.setattr(isolation, "start", lambda spec, **_: child.specs.append(spec) or child)
    return child


@pytest.fixture
def client():
    with TestClient(api.app) as test_client:
        test_client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        yield test_client


def test_a_sentence_becomes_text_and_the_log_does_not_hold_it(client, installed, says):
    answer = client.post("/voice/text", content=wav())
    assert answer.json() == {"text": "Hello there.", "agent": ""}
    assert says.specs[0].writable == ()  # it can keep nothing
    assert not any("Hello there" in str(entry) for entry in audit.entries())


@pytest.mark.parametrize("words", [b"", b" [BLANK_AUDIO]", b"(soft music) *cough*", b" ... "])
def test_noise_is_not_a_message(client, installed, says, words):
    says.words = words
    assert client.post("/voice/text", content=wav()).json() == {"text": "", "agent": ""}


@pytest.mark.parametrize("sound, code", [
    (b"", 422), (b"no sound", 422), (wav(rate=8000), 422), (wav(channels=2), 422), (wav(seconds=61), 413)])
def test_only_a_short_recording_reaches_the_program(client, installed, says, sound, code):
    assert client.post("/voice/text", content=sound).status_code == code
    assert says.specs == []


def test_it_is_off_until_the_owner_switches_it_on(client, installed, says):
    api.sharing.update_settings(voice=False)
    assert client.get("/voice").json() == {"on": False}
    assert client.post("/voice/text", content=wav()).status_code == 409 and says.specs == []


def test_the_confidential_profile_has_no_voice(client, installed, says, monkeypatch):
    monkeypatch.delenv("SOVEREIGN_PROFILE")
    assert client.get("/voice").json() == {"on": False}
    assert client.post("/voice/text", content=wav()).status_code == 409 and says.specs == []
    assert client.post("/admin/setup/voice", json={"on": True}).status_code == 422


def test_a_guest_has_no_voice(client, installed, says):
    db.ensure_user("voice_guest", "g", "", auth.hash_password(TEST_PASSWORD))
    api.sharing.set_role("voice_guest", "guest")
    client.post("/auth/login", json={"username": "voice_guest", "password": TEST_PASSWORD})
    assert client.post("/voice/text", content=wav()).status_code in (403, 404) and says.specs == []


def test_without_a_closed_box_nothing_runs(client, installed, monkeypatch):
    def refused(*_, **__):
        raise IsolationError("the emergency stop is on")

    monkeypatch.setattr(isolation, "start", refused)
    assert client.post("/voice/text", content=wav()).status_code == 503


def test_a_sentence_that_takes_too_long_is_stopped(installed, says):
    killed = []

    def communicate(sound=None, timeout=None):
        if timeout:
            raise subprocess.TimeoutExpired("speech", timeout)
        return b"", None

    says.communicate, says.kill = communicate, lambda: killed.append(True)
    with pytest.raises(speech.SpeechError):
        speech.transcribe(wav())
    assert killed


@pytest.mark.parametrize("on, said, agent", [
    (True, "Search Spotify for Yellow", "Desktop"), (False, "Search Spotify for Yellow", ""),
    (True, "What is a tensor?", ""), (True, "Open Notepad", "")])
def test_only_an_allowed_app_is_controlled(monkeypatch, on, said, agent):
    """An app that is not on the owner's list is never reached by saying its name."""
    monkeypatch.setattr(desktop, "is_on", lambda _: on)
    monkeypatch.setattr(desktop, "allowed", lambda: [types.SimpleNamespace(name="Spotify")])
    assert speech.agent_for(said, TEST_USER) == agent


# ---------------------------------------------------------------- set-up

def test_the_switch_downloads_once_and_only_when_needed(client, installed, monkeypatch):
    asked = []
    monkeypatch.setattr(speech, "download", lambda **who: asked.append(who))
    assert client.post("/admin/setup/voice", json={"on": True}).json()["on"] is True
    assert asked == []
    (installed / speech.MODEL).unlink()
    client.post("/admin/setup/voice", json={"on": True})
    client.post("/admin/setup/voice", json={"on": False})
    assert asked == [{"actor": TEST_USER}]


def _serve(monkeypatch, program: bytes, model: bytes, expected_model: bytes):
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w") as archive:
        for name in ("Release/whisper-cli.exe", "Release/ggml-base.dll", "../../evil.exe", "Release/other.exe"):
            archive.writestr(name, program)
    files = {"zip": made.getvalue(), "bin": model}
    for name, content in (("PROGRAM_ZIP", files["zip"]), ("MODEL_FILE", expected_model)):
        url, limit, _ = getattr(speech, name)
        monkeypatch.setattr(speech, name, (url, limit, hashlib.sha256(content).hexdigest()))
    monkeypatch.setattr(speech.urllib.request, "urlopen", lambda url, timeout: io.BytesIO(files[url[-3:]]))


def test_the_download_takes_only_the_program(installed, monkeypatch):
    for file in installed.iterdir():
        file.unlink()
    _serve(monkeypatch, b"program", b"model", b"model")
    speech._download()
    assert sorted(file.name for file in installed.iterdir()) == ["ggml-base.dll", speech.MODEL, speech.PROGRAM]
    assert speech.ready() and speech.state()["problem"] == ""


def test_a_changed_file_is_thrown_away(installed, monkeypatch):
    for file in installed.iterdir():
        file.unlink()
    _serve(monkeypatch, b"program", b"something else", b"model")
    speech._download()
    assert not speech.ready() and "not the expected one" in speech.state()["problem"]


# ---------------------------------------------------------------- the real program

@pytest.mark.skipif(sys.platform != "win32" or not speech.ready(), reason="The speech program is not installed here")
def test_the_real_program_understands_a_sentence(tmp_path):
    file = tmp_path / "said.wav"
    subprocess.run(["powershell", "-NoProfile", "-Command", f"""Add-Type -AssemblyName System.Speech
        $s = New-Object System.Speech.Synthesis.SpeechSynthesizer
        $f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono')
        $s.SetOutputToWaveFile('{file}', $f); $s.Speak('Search Spotify for Yellow by Coldplay.'); $s.Dispose()"""], check=True)
    said = speech.transcribe(file.read_bytes(), ("Spotify",)).lower()
    assert "spotify" in said and "yellow" in said and "coldplay" in said
