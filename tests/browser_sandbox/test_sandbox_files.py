"""The parts of the browser sandbox that can be checked without a browser. attack.html checks the rest."""
import base64
import hashlib
import re
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[2] / "frontend-react"
PAGE = (FRONTEND / "public" / "sandbox.html").read_text(encoding="utf-8")  # newlines become \n, as in a browser


def sri(data: bytes) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(data).digest()).decode()


def test_pyodide_files_match_the_manifest():
    manifest = (FRONTEND / "src" / "sandbox" / "manifest.js").read_text(encoding="utf-8")
    listed = dict(re.findall(r'"([\w.]+)": "(sha256-[^"]+)"', manifest))
    listed |= dict(re.findall(r'file: "([^"]+)",\s+integrity: "(sha256-[^"]+)"', manifest))
    assert len(listed) == 10
    folder = FRONTEND / "public" / "pyodide"
    assert listed == {f.name: sri(f.read_bytes()) for f in folder.iterdir() if f.name not in ("README.md", ".gitattributes")}


def test_policy_allows_only_this_script_and_no_connection():
    script = re.search(r"<script>(.*?)</script>", PAGE, re.S)[1]
    policy = re.search(r'Content-Security-Policy" content="([^"]*)"', PAGE)[1]
    assert dict(part.strip().split(" ", 1) for part in policy.split(";")) == {
        "default-src": "'none'",
        "script-src": f"'{sri(script.encode())}' 'wasm-unsafe-eval' blob:",
        "worker-src": "blob:",
        "base-uri": "'none'",
        "form-action": "'none'",
    }
    assert PAGE.index("Content-Security-Policy") < PAGE.index("<script>")


def test_frame_never_gets_the_apps_origin():
    app = (FRONTEND / "src" / "sandbox" / "index.js").read_text(encoding="utf-8")
    assert re.findall(r'setAttribute\("sandbox", "([^"]*)"\)', app) == ["allow-scripts"]
