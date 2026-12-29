"""
Runs attack.html in a Chrome without a window, against the real app. Only when SOVEREIGN_ATTACKS names `browser`,
because it takes about two minutes. Needs Chrome and `npm run build` in frontend-react.
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import psutil
import pytest

from conftest import missing_tool

HERE = Path(__file__).resolve().parent
FRONTEND = HERE.parents[1] / "frontend-react"


def find_chrome():
    installed = [Path(os.environ[name], "Google/Chrome/Application/chrome.exe")
                 for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if name in os.environ]
    return next((str(path) for path in installed if path.is_file()), None) \
        or shutil.which("google-chrome") or shutil.which("chromium")


@contextmanager
def running(command, log, **options):
    with open(log, "wb") as output:
        process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, **options)
    try:
        yield process
    finally:
        try:
            family = [psutil.Process(process.pid), *psutil.Process(process.pid).children(recursive=True)]
        except psutil.NoSuchProcess:
            family = []
        for member in family:  # only our own process and what it started
            try:
                member.kill()
            except psutil.NoSuchProcess:
                pass
        process.wait(timeout=30)


def get(url):
    with urllib.request.urlopen(url, timeout=5) as response:
        return json.load(response)


def wait_for(url, processes, seconds):
    """The first answer that is not empty."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        for process, log in processes:
            assert process.poll() is None, log.read_text(errors="replace")[-2000:]
        try:
            if answer := get(url):
                return answer
        except OSError:
            pass
        time.sleep(0.5)
    pytest.fail(f"No answer from {url} in {seconds} s. " + " ".join(log.read_text(errors="replace")[-1000:]
                                                                   for _, log in processes))


@pytest.mark.parametrize("query, least, options", [
    ("half=0", 20, []),
    ("half=1", 20, []),
    ("only=fetch", 4, ["--meta-only"]),  # the policy inside the page must be enough without the server's header
], ids=["first-half", "second-half", "without-policy-header"])
def test_attack_page(query, least, options, tmp_path):
    if "browser" not in os.environ.get("SOVEREIGN_ATTACKS", ""):
        pytest.skip("takes two minutes; set SOVEREIGN_ATTACKS=browser to run it")
    chrome = find_chrome()
    if not chrome:
        missing_tool("browser", "Chrome is not installed")
    built = FRONTEND / "dist" / "sandbox.html"
    if not built.is_file() or built.read_text("utf-8") != (FRONTEND / "public" / "sandbox.html").read_text("utf-8"):
        missing_tool("browser", "the web app is not built: npm ci && npm run build in frontend-react")

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    address, server_log, chrome_log = f"http://127.0.0.1:{port}", tmp_path / "server.log", tmp_path / "chrome.log"
    server_command = [sys.executable, str(HERE / "server.py"), str(port), *options]
    chrome_command = [
        chrome, "--headless=new", "--disable-gpu", "--no-first-run", "--disable-background-networking",
        f"--user-data-dir={tmp_path / 'profile'}", f"{address}/attack.html?{query}"]
    environment = {**os.environ, "SOVEREIGN_DB_PATH": str(tmp_path / "test.db")}
    with running(server_command, server_log, env=environment) as server:
        wait_for(f"{address}/api/health", [(server, server_log)], 60)
        with running(chrome_command, chrome_log) as browser:
            (results,) = wait_for(f"{address}/results", [(server, server_log), (browser, chrome_log)], 400)
    assert [result for result in results if not result["pass"]] == []
    assert len(results) >= least
