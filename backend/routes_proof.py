"""The owner's Privacy Proof page. Below /admin, which the server opens to the owner only; the role is asked as well."""

import threading
from datetime import datetime

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

from backend import proof
from backend.contracts import AuditUnavailable
from backend.routes_store import needs

router = APIRouter(prefix="/admin/proof")
_testing = threading.Lock()


def _answer(action, *arguments):
    try:
        return action(*arguments)
    except AuditUnavailable as error:
        raise HTTPException(status_code=503, detail="The audit log cannot be used, so there is no proof") from error


@router.get("")
def show(_user: str = needs("host.read")):
    return _answer(proof.overview)


@router.post("/self-test")
def run_self_test(user: str = needs("tools.manage")):
    if not _testing.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="The self-test is already running")
    try:
        return {"results": _answer(proof.self_test, user)}
    finally:
        _testing.release()


@router.get("/report")
def download_report(_user: str = needs("host.read")):
    name = f"sovereign-privacy-report-{datetime.now():%Y%m%d-%H%M%S}.html"
    return HTMLResponse(_answer(proof.report), headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})
