"""
The Model hub: search Hugging Face and download model files.

A file gets its real name only after its SHA-256 matched the one Hugging Face
publishes for it. Both are taken from one fixed commit, because a branch can
change between asking for the checksum and downloading the file.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import re
import threading
import time
import uuid
from urllib.parse import quote

import requests
from huggingface_hub import HfApi, close_session

from backend import egress
from backend.hardware import file_sha256
from backend.logger import get_logger

log = get_logger("hf_hub")

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
MODELS_DIR = os.path.join(PROJECT_ROOT, "models", "downloads")
os.makedirs(MODELS_DIR, exist_ok=True)

MODEL_FILES = (".gguf", ".safetensors")
RECORD = ".checksums.json"  # what was verified, so that a file can be checked again before it is loaded
_CHUNK = 1024 * 1024
_ABANDONED_SECONDS = 24 * 3600
_hashing = threading.Lock()  # one whole file at a time: several would only fight over the disk


class DownloadCancelled(Exception):
    pass


def _owner_internet(method):
    """The Model hub is the one place the server may reach the internet (owner-only routes)."""

    @functools.wraps(method)
    def with_window(*args, **kwargs):
        with egress.allowed(f"Model hub (host): {method.__name__}"):
            try:
                return method(*args, **kwargs)
            finally:
                close_session()  # a connection kept for reuse would outlive the window

    return with_window


def _size(size: int) -> str:
    megabytes = size / 1024**2
    return f"{megabytes:.1f} MB" if megabytes < 1024 else f"{megabytes / 1024:.2f} GB"


class HFHubManager:
    def __init__(self, api: HfApi | None = None):
        self.api = api or HfApi()
        self.downloads: dict[str, dict] = {}
        self._cancel: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- looking

    @_owner_internet
    def search_models(self, query: str, limit: int = 30, token: str | None = None):
        try:
            found = self.api.list_models(search=query, limit=limit, sort="downloads", token=token)
            return [{"id": model.id, "downloads": model.downloads or 0, "likes": model.likes or 0,
                     "tags": model.tags or [], "pipeline_tag": model.pipeline_tag or ""} for model in found]
        except Exception as error:
            log.error(f"Model search failed: {error}")
            return [{"error": str(error)}]

    @_owner_internet
    def get_model_files(self, repo_id: str, token: str | None = None):
        try:
            names = self.api.list_repo_files(repo_id=repo_id, token=token)
            return [name for name in names if name.endswith(MODEL_FILES)]
        except Exception as error:
            log.error(f"Could not list the files of {repo_id}: {error}")
            return []

    # ------------------------------------------------------------ downloading

    def start_download(self, repo_id: str, filename: str, token: str | None = None) -> str:
        if not filename.endswith(MODEL_FILES):  # anything else could replace our own records
            raise ValueError(f"Only {' and '.join(MODEL_FILES)} files can be downloaded")
        # No slash: the id is one part of the address that reports the progress.
        download_id = f"{repo_id}_{filename}".replace("/", "_")
        with self._lock:
            if self.downloads.get(download_id, {}).get("status") == "downloading":
                return download_id
            self._begin(repo_id, filename, download_id)
        threading.Thread(target=self.download_file_background, args=(repo_id, filename, download_id, token),
                         daemon=True).start()
        return download_id

    def cancel_download(self, download_id: str) -> bool:
        """True when a running download was told to stop. Its status becomes "cancelled"."""
        with self._lock:
            if self.downloads.get(download_id, {}).get("status") != "downloading":
                return False
            self._cancel[download_id].set()
            return True

    def get_download_status(self, download_id: str):
        return self.downloads.get(download_id, {"status": "not_found"})

    def _begin(self, repo_id: str, filename: str, download_id: str) -> None:
        self._cancel[download_id] = threading.Event()
        self.downloads[download_id] = {
            "status": "downloading", "progress": 0, "downloaded_bytes": 0, "total_bytes": 0,
            "downloaded_mb": "0.0 MB", "total_mb": "Unknown", "file": filename, "repo": repo_id,
            "path": os.path.join(MODELS_DIR, os.path.basename(filename)),
        }

    @_owner_internet
    def download_file_background(self, repo_id: str, filename: str, download_id: str, token: str | None = None):
        state, cancel = self.downloads[download_id], self._cancel[download_id]
        temporary = os.path.join(MODELS_DIR, f".{uuid.uuid4().hex}.part")
        try:
            self._remove_abandoned()
            commit, expected, size = self._published(repo_id, filename, token)
            state["total_bytes"], state["total_mb"] = size, _size(size)
            actual = self._fetch(repo_id, filename, commit, token, temporary, state, cancel)
            if actual != expected:
                raise ValueError("The downloaded file does not match the checksum Hugging Face publishes for it, "
                                 "so it was deleted. Try again; if it happens twice, do not use this model.")
            with self._lock:
                if cancel.is_set():
                    raise DownloadCancelled
                name = os.path.basename(state["path"])
                before = self._records().get(name)
                self._remember(name, {"sha256": expected, "repo": repo_id, "file": filename, "commit": commit})
                try:
                    os.replace(temporary, state["path"])
                except OSError:  # the older file is still there, for example because it is in use
                    self._remember(name, before)
                    raise
                state.update(progress=100, sha256=expected, commit=commit, status="completed")
            log.info(f"Downloaded and verified {repo_id}/{filename} at {commit}")
        except DownloadCancelled:
            state["status"] = "cancelled"
        except Exception as error:
            log.error(f"Download of {repo_id}/{filename} failed: {error}")
            state.update(error=str(error), status="error")
        finally:
            try:
                os.remove(temporary)
            except FileNotFoundError:
                pass
            except OSError as error:  # a virus scanner holds it; the next download a day later removes it
                log.warning(f"Could not delete {temporary}: {error}")

    def _published(self, repo_id: str, filename: str, token: str | None) -> tuple[str, str, int]:
        """(commit, SHA-256, size) of the file as Hugging Face publishes them now."""
        info = self.api.model_info(repo_id, files_metadata=True, token=token)
        file = next((f for f in info.siblings or [] if f.rfilename == filename), None)
        if file is None:
            raise ValueError(f"{repo_id} has no file named {filename}")
        checksum = (file.lfs.sha256 if file.lfs else "") or ""
        if not re.fullmatch(r"[0-9a-f]{64}", checksum) or not re.fullmatch(r"[0-9a-f]{40}", info.sha or ""):
            raise ValueError(f"Hugging Face publishes no checksum for {filename}, so it cannot be verified")
        return info.sha, checksum, int(file.size or 0)

    def _fetch(self, repo_id, filename, commit, token, temporary, state, cancel) -> str:
        url = f"{self.api.endpoint}/{repo_id}/resolve/{commit}/{quote(filename)}"
        headers = {"Accept-Encoding": "identity"}  # the checksum is for the bytes as stored
        if token:
            headers["Authorization"] = f"Bearer {token}"
        digest, done, total = hashlib.sha256(), 0, state["total_bytes"]
        with requests.get(url, headers=headers, stream=True, timeout=30) as response, open(temporary, "xb") as file:
            response.raise_for_status()
            for chunk in response.iter_content(_CHUNK):
                if cancel.is_set():
                    raise DownloadCancelled
                done += len(chunk)
                if total and done > total:
                    raise ValueError("The server sent more than the published size, so the download was stopped")
                file.write(chunk)
                digest.update(chunk)
                state["downloaded_bytes"], state["downloaded_mb"] = done, _size(done)
                if total:
                    state["progress"] = min(99, done * 100 // total)  # 100 only after the check
        if cancel.is_set():
            raise DownloadCancelled
        return digest.hexdigest()

    @staticmethod
    def _remove_abandoned() -> None:
        """Parts left behind when the program was killed. A younger one may belong to a running download."""
        for entry in os.scandir(MODELS_DIR):
            if re.fullmatch(r"\.[0-9a-f]{32}\.part", entry.name):
                try:
                    if time.time() - entry.stat().st_mtime > _ABANDONED_SECONDS:
                        os.remove(entry.path)
                except OSError:
                    pass

    # ----------------------------------------------------------- on this disk

    @staticmethod
    def _records() -> dict:
        try:
            with open(os.path.join(MODELS_DIR, RECORD), encoding="utf-8") as file:
                records = json.load(file)
            return records if isinstance(records, dict) else {}
        except (OSError, ValueError):
            return {}

    def _remember(self, name: str, record: dict | None) -> None:
        """Save what is known about a file, or forget it with None."""
        path = os.path.join(MODELS_DIR, RECORD)
        records = {**self._records(), name: record}
        if record is None:
            del records[name]
        with open(path + ".new", "w", encoding="utf-8") as file:
            json.dump(records, file, indent=1)
        os.replace(path + ".new", path)

    def check_before_loading(self, name: str) -> None:
        """Raises ValueError unless the file is still the one that was verified after its download."""
        name = os.path.basename(name)
        record = self._records().get(name)
        if not isinstance(record, dict) or not record.get("sha256"):
            raise ValueError(f"{name} was never checked against a published checksum. "
                             "Download it again in the Model hub.")
        with _hashing:
            actual = file_sha256(os.path.join(MODELS_DIR, name))
        if actual != record["sha256"]:
            raise ValueError(f"{name} changed after it was downloaded. Download it again in the Model hub.")

    def list_local_downloaded_files(self):
        if not os.path.isdir(MODELS_DIR):
            return []
        return [{"filename": entry.name, "path": entry.path, "size": _size(entry.stat().st_size),
                 "type": "GGUF" if entry.name.endswith(".gguf") else "Safetensors"}
                for entry in os.scandir(MODELS_DIR) if entry.is_file() and not entry.name.startswith(".")]


hf_manager = HFHubManager()
