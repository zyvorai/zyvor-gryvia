# Copyright 2026 Zyvor AI Labs · https://zyvor.dev
# SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

"""Serve the built dashboard (web-ui/dist) from the gateway itself, so no separate web server is needed.

The files live in GRYVIA_STATIC_DIR (default /app/static, filled by docker/Dockerfile.api-gateway). Unknown paths get
index.html so client-side routes work, except under /api/, /ws/ and the gateway's own endpoints, which keep their JSON
404. Nothing here needs authentication: it is the public shell, and every data call it makes is authenticated by the
API routes. Without the directory (the API-only image, the tests) nothing is mounted.
"""
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse

# Same policy the dashboard shipped with behind nginx.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'")
HEADERS = {
    "X-Frame-Options": "SAMEORIGIN",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer-when-downgrade",
    "Content-Security-Policy": CSP,
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}
API_PREFIXES = ("api/", "ws/")
API_EXACT = {"api", "ws", "health", "metrics", "docs", "redoc", "openapi.json"}
STATIC_EXT = {".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".woff", ".woff2", ".ttf", ".eot"}


def mount_spa(app: FastAPI, directory: str | None = None) -> bool:
    """Register the catch-all route last. Returns whether a dashboard was found."""
    root = Path(directory or os.environ.get("GRYVIA_STATIC_DIR", "/app/static")).resolve()
    index = root / "index.html"
    if not index.is_file():
        return False

    # The gateway's own "/" (a JSON status that /health duplicates) would shadow the dashboard's front page.
    app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != "/"]

    @app.get("/{path:path}", include_in_schema=False)
    @app.head("/{path:path}", include_in_schema=False)
    async def dashboard(path: str):
        if path in API_EXACT or path.startswith(API_PREFIXES):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        target = (root / path).resolve()
        if path and target.is_file() and root in target.parents:
            headers = dict(HEADERS)
            if target.suffix.lower() in STATIC_EXT:
                headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return FileResponse(target, headers=headers)
        return FileResponse(index, headers={**HEADERS, "Cache-Control": "no-cache"})

    return True
