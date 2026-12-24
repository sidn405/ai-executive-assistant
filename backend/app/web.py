"""Serves the built frontend from the API's own origin, so cookies stay first-party."""

from html import escape
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

TITLE = "<title>Executive Assistant</title>"  # as in frontend/index.html
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "Cache-Control": "no-cache",
}


class HashedAssets(StaticFiles):
    """Vite puts a content hash in these names, so a browser may keep them for good."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def serve_frontend(app: FastAPI, directory: Path, name: str) -> None:
    """Call last: the final route answers every path nothing else has claimed."""
    # Listed once at startup, so a request can never name a file outside the directory.
    files = {path.name: path for path in directory.iterdir() if path.is_file()}
    # The product's name is a setting. The pages read it from the title, as link previews do.
    index = files.pop("index.html").read_text()
    index = index.replace(TITLE, f"<title>{escape(name)}</title>")
    app.mount("/assets", HashedAssets(directory=directory / "assets"))

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def page(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404)
        if path in files:
            return FileResponse(files[path], headers=PAGE_HEADERS)
        return HTMLResponse(index, headers=PAGE_HEADERS)
