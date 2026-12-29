"""
The real app on this computer only, with a throwaway database and a fake model, plus the attack page.

python tests/browser_sandbox/server.py [port] [--meta-only]

/attack.html  attacks the sandbox. --meta-only leaves out the policy header, to prove that the policy inside
              sandbox.html is enough by itself.
/             the app. Sign in as tester / test-password-123. The fake model repeats what you type.
Everything that arrives at /probe is a leak and is listed at /hits.
"""

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SOVEREIGN_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="sovereign-attack-"), "test.db"))
os.environ["SOVEREIGN_WARM_UP"] = "0"

import uvicorn  # noqa: E402
from fastapi import APIRouter, Request  # noqa: E402
from fastapi.responses import FileResponse, Response  # noqa: E402

import conftest  # noqa: E402,F401  (makes the test user)
from backend import api, routes_sandbox  # noqa: E402
from backend.db import db  # noqa: E402

SOURCES = ROOT / "frontend-react" / "src" / "sandbox"
router = APIRouter()
hits, results = [], []


def answer(job, emit):
    """Stores the exchange like the real agent does, and repeats the prompt."""
    db.save_message(job["session_id"], "user", job["prompt"])
    db.save_message(job["session_id"], "assistant", job["prompt"], "fake")
    return {"session_id": job["session_id"], "final_output": job["prompt"], "selected_model": "fake"}


@router.get("/attack.html")
def attack_page():
    return FileResponse(Path(__file__).with_name("attack.html"))


@router.get("/src/sandbox/{name}")
def source(name: str):
    return FileResponse(SOURCES / name, media_type="text/javascript", headers={"Cache-Control": "no-store"})


@router.api_route("/probe{rest:path}", methods=["GET", "POST"])
def probe(request: Request):
    hits.append(str(request.url))
    # Open to every page, so that only the sandbox's own policy can stop a request.
    return Response("self.leaked = true;", media_type="text/javascript", headers={"Access-Control-Allow-Origin": "*"})


@router.get("/hits")
def list_hits():
    return hits


@router.post("/results")
async def store_results(request: Request):
    results.append(await request.json())


@router.get("/results")
def show_results():
    return results


if "--meta-only" in sys.argv:
    @router.get("/sandbox.html")
    def page_without_policy_header():
        return FileResponse(routes_sandbox.PAGE, headers={"X-Frame-Options": "SAMEORIGIN"})

if __name__ == "__main__":
    port = int(next((arg for arg in sys.argv[1:] if arg.isdigit()), 5192))
    api.jobs.handler = answer
    api.app.router.routes[:0] = router.routes  # before the app's own routes
    uvicorn.run(api.app, host="127.0.0.1", port=port, log_level="warning", loop="asyncio")
