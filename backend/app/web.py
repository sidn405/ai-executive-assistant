"""Serves the built frontend from the API's own origin, so cookies stay first-party."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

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


def serve_frontend(app: FastAPI, directory: Path) -> None:
    """Call last: the final route answers every path nothing else has claimed."""
    # Listed once at startup, so a request can never name a file outside the directory.
    files = {path.name: path for path in directory.iterdir() if path.is_file()}
    index = files["index.html"]
    app.mount("/assets", HashedAssets(directory=directory / "assets"))

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def page(path: str) -> FileResponse:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404)
        return FileResponse(files.get(path, index), headers=PAGE_HEADERS)
