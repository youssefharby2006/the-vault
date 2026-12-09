"""Serve the compiled React UI from the same process, and origin, as the API.

On the VM, Tailscale Serve maps one tailnet URL onto 127.0.0.1:8000. Mounting
the built UI here means that one URL answers both: `/` and every client route
return the app shell, `/assets/*` the bundle, and `/api/*` the backend. The
page and the API share an origin, so the browser needs no CORS at all, which is
what lets the API refuse every cross-site write (see webui.request_guard).

The build is optional. A checkout without `frontend/dist` (CI, the container,
a backend-only developer) serves the API exactly as before and says so in the
log and in /api/health.
"""

import base64
import hashlib
import logging
import os
import re
from pathlib import Path, PurePath

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

logger = logging.getLogger("uvicorn.error")

# backend/src/webui/static_site.py -> the repository root, then the Vite output.
DEFAULT_DIST_DIR = Path(__file__).resolve().parents[3] / "frontend" / "dist"

# Vite content-hashes every file under assets/, so a name never changes meaning
# and can be cached for good. Everything else, above all index.html, has to be
# revalidated, or a browser keeps asking for the previous release's bundle.
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"

# A classic inline script: no src attribute. index.html resolves the theme in
# one before first paint, and the policy has to allow exactly that script.
_INLINE_SCRIPT = re.compile(
    r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script>",
    re.DOTALL | re.IGNORECASE,
)


def frontend_dist_dir() -> Path:
    """Where the built UI is read from. FRONTEND_DIST_DIR overrides the default."""
    configured = os.environ.get("FRONTEND_DIST_DIR", "").strip()
    return Path(configured) if configured else DEFAULT_DIST_DIR


def content_security_policy(index_html: str) -> str:
    """The policy for the app shell, derived from the shell it is sent with.

    Scripts are limited to this origin plus the hash of each inline script in
    the page, so an injected script cannot run. `connect-src 'self'` means the
    page can call this API and nothing else. Styles allow inline because Radix
    positions popovers through style attributes.
    """
    # The browser hashes the script as parsed, and HTML parsing turns CRLF and
    # lone CR into LF first. A checkout with CRLF endings (Windows) would
    # otherwise get a hash that blocks the theme script it was made for.
    normalized = index_html.replace("\r\n", "\n").replace("\r", "\n")
    hashes = [
        "'sha256-"
        + base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()
        + "'"
        for body in _INLINE_SCRIPT.findall(normalized)
    ]
    return "; ".join([
        "default-src 'self'",
        "script-src " + " ".join(["'self'", *hashes]),
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])


def _is_client_route(parts: tuple[str, ...]) -> bool:
    """True for a path React Router owns, such as `/ask` or `/documents/42`.

    A last segment with a dot names a file. A missing file must stay a 404: a
    stale page asking for last release's `assets/index-abc.js` and getting the
    HTML shell back fails with a MIME error nobody can diagnose.
    """
    return not parts or "." not in parts[-1]


class SinglePageApp(StaticFiles):
    """StaticFiles plus the app-shell fallback that client-side routing needs."""

    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory)
        # Held in memory and sent as-is, so the bytes the browser receives are
        # exactly the bytes the policy's script hashes were computed from.
        self._shell_bytes = (directory / "index.html").read_bytes()
        self._shell_headers = {
            "Cache-Control": REVALIDATE,
            "Content-Security-Policy": content_security_policy(
                self._shell_bytes.decode("utf-8")
            ),
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
        }

    def shell(self) -> Response:
        return Response(
            self._shell_bytes,
            media_type="text/html",
            headers=self._shell_headers,
        )

    async def get_response(self, path: str, scope: Scope) -> Response:
        # StaticFiles hands over an os.path.normpath'd path, which uses
        # backslashes on Windows. PurePath splits either form.
        parts = PurePath(path).parts
        if parts == (".",):
            parts = ()

        # An /api path that reached this mount matched no API route. Answer
        # as the API does, not with a 200 page of HTML a client cannot parse.
        if parts and parts[0] == "api":
            raise HTTPException(status_code=404)

        if scope["method"] in ("GET", "HEAD") and parts == ("index.html",):
            return self.shell()

        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code == 404 and _is_client_route(parts):
                return self.shell()
            raise

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = (
            IMMUTABLE if parts and parts[0] == "assets" else REVALIDATE
        )
        return response


def mount_frontend(app: FastAPI, dist_dir: Path | None = None) -> bool:
    """Serve the built UI at `/`. Returns whether there was one to serve.

    Call it after every API route is registered: a mount at `/` matches every
    path, so anything added after it would never be reached.
    """
    dist = dist_dir if dist_dir is not None else frontend_dist_dir()
    if not (dist / "index.html").is_file():
        logger.warning(
            "No built frontend at %s, serving the API only. "
            "Run `npm ci && npm run build` in frontend/ to serve the UI.",
            dist,
        )
        return False

    app.mount("/", SinglePageApp(dist), name="frontend")
    logger.info("Serving the built frontend from %s", dist)
    return True
