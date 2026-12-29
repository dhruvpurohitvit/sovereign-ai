"""
Speech to text on this computer, switched on by the owner on the Set-up page. Windows and the Personal profile only.

The page records a sentence and sends it here. whisper.cpp turns it into text in a process without any network
(isolation.py). The sound goes through a pipe and is never written to the disk, and the log holds that something was
said, not what. The text then takes the same way as a typed message: what may be done is decided there, and a risky
action still needs a click. Nothing can be allowed by voice.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import sys
import threading
import urllib.request
import wave
import zipfile
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from backend import audit, desktop, desktop_agent, egress, isolation, policy
from backend.contracts import ChildSpec, Feature, IsolationError
from backend.logger import get_logger
from backend.routes_store import needs
from backend.store import DEFAULT_DB_PATH, PROJECT_ROOT
from backend.websearch.settings import profile

log = get_logger("speech")
router = APIRouter(prefix="/voice")

WINDOWS = sys.platform == "win32"
FOLDER = Path(PROJECT_ROOT) / "models" / "speech" / "bin"
PROGRAM, MODEL = "whisper-cli.exe", "ggml-small.en-q5_1.bin"
# Both MIT. The address, the size and the SHA-256 of what is downloaded.
PROGRAM_ZIP = ("https://github.com/ggml-org/whisper.cpp/releases/download/v1.9.2/whisper-bin-x64.zip", 20_000_000,
               "49dcc16de826f20bd53d44f947a1ae49dfa81f86cad67a64d80820cb192d674a")
MODEL_FILE = ("https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/" + MODEL,
              250_000_000, "bfdff4894dcb76bbf647d56263ea2a96645423f1669176f4844a1bf8e478ad30")
MEGABYTES = 198
RATE, MAX_SECONDS, RUN_SECONDS = 16000, 60, 60
MAX_BYTES = RATE * 2 * MAX_SECONDS + 1000

_state = {"working": False, "problem": ""}
_state_lock = threading.Lock()
_one_at_a_time = threading.Lock()


class SpeechError(ValueError):
    """Shown to the user."""


# ---------------------------------------------------------------- set-up

def ready() -> bool:
    return (FOLDER / PROGRAM).is_file() and (FOLDER / MODEL).is_file()


def refusal() -> str:
    """Why there is no voice here, or ""."""
    if not WINDOWS:
        return "Voice works on Windows only."
    decision = policy.feature_allowed(profile(), Feature.VOICE)
    return "" if decision.allowed else decision.reason


def is_on() -> bool:
    from backend.sharing import Sharing

    return not refusal() and bool(Sharing(DEFAULT_DB_PATH).settings()["voice"])


def state() -> dict:
    """For the Set-up page."""
    return {"on": is_on(), "ready": ready(), "refusal": refusal(), "megabytes": MEGABYTES,
            "downloading": _state["working"], "problem": _state["problem"]}


def download(*, actor: str) -> None:
    """Fetch the program and the model in the background, after the owner's click."""
    with _state_lock:
        if _state["working"]:
            return
        audit.record("speech.download", actor=actor, outcome="allowed", target=f"{PROGRAM}, {MODEL}")
        _state.update(working=True, problem="")
    threading.Thread(target=_download, name="speech-download", daemon=True).start()


def _download() -> None:
    problem = "The download failed. Switch voice on again to retry."
    try:
        FOLDER.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(_fetch(*PROGRAM_ZIP))) as archive:
            for name in archive.namelist():
                file = name.rsplit("/", 1)[-1]
                if file in (PROGRAM, "whisper.dll") or re.fullmatch(r"ggml[\w-]*\.dll", file):
                    (FOLDER / file).write_bytes(archive.read(name))
        part = FOLDER / f"{MODEL}.part"
        part.write_bytes(_fetch(*MODEL_FILE))
        os.replace(part, FOLDER / MODEL)
        problem = ""
    except SpeechError as error:
        problem = str(error)
    except (OSError, zipfile.BadZipFile) as error:
        log.error(f"The speech files could not be downloaded: {error}")
    finally:
        with _state_lock:
            _state.update(working=False, problem=problem)


def _fetch(url: str, limit: int, sha256: str) -> bytes:
    with egress.allowed(f"Speech files (host): {url.rsplit('/', 1)[-1]}"):
        with urllib.request.urlopen(url, timeout=30) as answer:
            found = answer.read(limit + 1)
    if hashlib.sha256(found).hexdigest() != sha256:
        raise SpeechError("The downloaded file is not the expected one, so it was thrown away.")
    return found


# ---------------------------------------------------------------- one sentence

def _checked(sound: bytes) -> bytes:
    """The same sound under a header of our own, so that the program never reads a stranger's."""
    try:
        with wave.open(io.BytesIO(sound)) as given:
            if (given.getnchannels(), given.getsampwidth(), given.getframerate()) != (1, 2, RATE):
                raise SpeechError("The recording must be 16 kHz, mono, 16 bit.")
            samples = given.readframes(RATE * MAX_SECONDS)
    except (wave.Error, EOFError, OSError):
        raise SpeechError("This is not a recording.") from None
    made = io.BytesIO()
    with wave.open(made, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(samples)
    return made.getvalue()


def transcribe(sound: bytes, names: tuple[str, ...] = ()) -> str:
    """The words, or "" when nothing was said. `names` helps with words such as "Spotify"."""
    sound = _checked(sound)
    hint = ("--prompt", f"{', '.join(names)}.") if names else ()
    threads = str(max(2, min(8, (os.cpu_count() or 4) // 2)))
    spec = ChildSpec(name="speech", program=str(FOLDER / PROGRAM), readable=(str(FOLDER),), args=(
        # With "-" as its output too, the program would print nothing. Without -otxt it writes no file.
        "-m", str(FOLDER / MODEL), "-f", "-", "-of", "unused", "-nt", "-np", "-t", threads, *hint))
    with _one_at_a_time:
        child = isolation.start(spec)
        try:
            words, _ = child.communicate(sound, timeout=RUN_SECONDS)
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            raise SpeechError("Understanding this took too long. Try a shorter sentence.") from None
    if child.returncode:
        raise SpeechError("The speech program stopped with an error.")
    # It writes noises as [BLANK_AUDIO] or (music).
    said = re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*", " ", words.decode("utf-8", "replace"))
    said = " ".join(said.split())
    return said if re.search(r"\w", said) else ""


def agent_for(said: str, user: str) -> str:
    """ "Desktop" when an app is named that the owner has allowed, and app control is on. Otherwise the normal chat."""
    if not desktop.is_on(user):
        return ""
    return "Desktop" if desktop_agent.named_apps(said, [app.name for app in desktop.allowed()]) else ""


@router.get("")
def read_voice(_user: str = needs("voice.use")):
    return {"on": is_on() and ready()}


@router.post("/text")
async def voice_to_text(request: Request, user: str = needs("voice.use")):
    from starlette.concurrency import run_in_threadpool

    if not (is_on() and ready()):
        raise HTTPException(status_code=409, detail="Voice is off. The owner can switch it on on the Set-up page.")
    sound = bytearray()
    async for piece in request.stream():
        sound += piece
        if len(sound) > MAX_BYTES:
            raise HTTPException(status_code=413, detail="At most one minute at a time.")

    def understand() -> dict:
        names = tuple(app.name for app in desktop.allowed()) if desktop.is_on(user) else ()
        said = transcribe(bytes(sound), names)
        return {"text": said, "agent": agent_for(said, user) if said else ""}

    try:
        return await run_in_threadpool(understand)
    except SpeechError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    except IsolationError as error:
        raise HTTPException(status_code=503, detail=f"The speech program was not started: {error}") from None
