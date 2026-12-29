"""The page that Python runs in when the user clicks "Run in the browser". Python itself never runs here."""

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

PAGE = Path(__file__).resolve().parent.parent / "frontend-react" / "dist" / "sandbox.html"

router = APIRouter()


@router.get("/sandbox.html", include_in_schema=False)
def sandbox_page():
    """The only page that may be framed, and only by this app. Its own policy forbids every connection."""
    if not PAGE.is_file():
        raise HTTPException(status_code=404, detail="The web app is not built")
    policy = PAGE.read_text(encoding="utf-8").split('http-equiv="Content-Security-Policy" content="', 1)[1].split('"', 1)[0]
    return FileResponse(PAGE, headers={
        "Content-Security-Policy": f"{policy}; frame-ancestors 'self'; sandbox allow-scripts",
        "X-Frame-Options": "SAMEORIGIN",
        "Cache-Control": "no-cache",  # the page and the hash in its policy must belong together
    })
