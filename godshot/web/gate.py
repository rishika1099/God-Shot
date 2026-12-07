"""Shared-password gate for the hosted editor.

Off unless GODSHOT_PASSWORD is set. When on, every route except /login and /health needs a signed cookie,
which /login sets after the right password. The cookie holds an HMAC of the password, so changing the
password signs everyone out.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

COOKIE = "godshot_pass"
OPEN_PATHS = ("/login", "/health")
MAX_AGE_S = 30 * 24 * 3600

_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>God-Shot sign in</title>
<style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#111317;color:#eceef1;
font:16px/1.5 system-ui,sans-serif}}
form{{width:min(340px,90vw);display:grid;gap:12px}}
h1{{margin:0;font-size:24px}}
input,button{{font:inherit;padding:10px 12px;border-radius:6px;border:1px solid #3a3f48;min-height:44px}}
input{{background:#1b1e24;color:inherit}}
button{{background:#eceef1;color:#111317;font-weight:600;cursor:pointer}}
.err{{color:#ff6b7a;margin:0}}
</style></head><body>
<form method="post" action="/login">
<h1>God-Shot</h1>
<label for="pw">Password</label>
<input id="pw" name="password" type="password" autocomplete="current-password" autofocus required>
<input type="hidden" name="next" value="{next}">
{error}
<button type="submit">Open the editor</button>
</form></body></html>"""


def _password() -> str:
    return os.environ.get("GODSHOT_PASSWORD", "").strip()


def _token(password: str) -> str:
    return hmac.new(password.encode(), b"godshot-gate-v1", hashlib.sha256).hexdigest()


def _safe_next(nxt: str) -> str:
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"


def install(app: FastAPI) -> None:
    """Add the gate to the app (no-op when GODSHOT_PASSWORD is unset)."""

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/login")
    def login_page(next: str = "/") -> HTMLResponse:
        return HTMLResponse(_PAGE.format(next=html.escape(_safe_next(next)), error=""))

    @app.post("/login")
    async def login(request: Request) -> Response:
        form = parse_qs((await request.body()).decode("utf-8", "replace"))
        pw = _password()
        given = form.get("password", [""])[0]
        nxt = _safe_next(form.get("next", ["/"])[0])
        if not pw or not secrets.compare_digest(given.encode(), pw.encode()):
            page = _PAGE.format(next=html.escape(nxt), error='<p class="err">Wrong password.</p>')
            return HTMLResponse(page, status_code=401)
        resp = RedirectResponse(nxt, status_code=303)
        resp.set_cookie(COOKIE, _token(pw), max_age=MAX_AGE_S, httponly=True, secure=True, samesite="lax")
        return resp

    @app.middleware("http")
    async def gate(request: Request, call_next):  # type: ignore[no-untyped-def]
        pw = _password()
        path = request.url.path
        if not pw or path in OPEN_PATHS:
            return await call_next(request)
        if secrets.compare_digest(request.cookies.get(COOKIE, "").encode(), _token(pw).encode()):
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "sign in first"}, status_code=401)
        return RedirectResponse(f"/login?next={path}", status_code=303)
