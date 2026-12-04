"""Serve the same-origin browser console and its local assets."""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter(include_in_schema=False)
ASSETS = Path(__file__).parent


@router.get("/")
def dashboard() -> FileResponse:
    return FileResponse(
        ASSETS / "index.html",
        media_type="text/html",
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            ),
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/assets/dashboard.css")
def stylesheet() -> FileResponse:
    return FileResponse(
        ASSETS / "dashboard.css",
        media_type="text/css",
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/assets/dashboard.js")
def script() -> FileResponse:
    return FileResponse(
        ASSETS / "dashboard.js",
        media_type="text/javascript",
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )
