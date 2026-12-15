"""
Owner sign-in for the dashboard: one account (ID + password), nothing else.

- The account lives in AUTH_DIR/owner.json, outside the repository (default %LOCALAPPDATA%\\SiteBlitzLeadGen): the ID,
  an argon2id hash of the password and the secret that signs session cookies. The password itself is never stored;
  `python -m backend.app.auth_cli init` writes the generated first password to AUTH_DIR/FIRST-PASSWORD.txt once.
- A session is an HMAC-SHA256-signed, HttpOnly, SameSite=Lax cookie that expires after AUTH_SESSION_DAYS. It carries a
  fingerprint of the password hash, so setting a new password signs every browser out.
- Wrong guesses are rate-limited per client address and in total (LoginLimiter).
- AuthMiddleware puts every /api/ route plus /docs, /redoc and /openapi.json behind a session. /health and the login
  route stay open; so do the built frontend files, which hold code but no data.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

COOKIE_NAME = "sb_session"
OWNER_FILE = "owner.json"
FIRST_PASSWORD_FILE = "FIRST-PASSWORD.txt"
LOGIN_PATH = "/api/v1/auth/login"
LOGOUT_PATH = "/api/v1/auth/logout"
# Routes that answer without a session. /health is the uptime check; login has to be reachable to sign in; logout
# only clears the browser's own cookie.
PUBLIC_PATHS = frozenset({"/health", LOGIN_PATH, LOGOUT_PATH})
DOCS_PATHS = frozenset({"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"})

# Wrong-guess limits: 5 per client address and 20 in total within 15 minutes. The total cap matters because the
# dashboard has one account, so guesses spread over many addresses still target the same password.
FAIL_WINDOW_SECONDS = 15 * 60
MAX_FAILS_PER_CLIENT = 5
MAX_FAILS_TOTAL = 20

# No 0/o or 1/l/i: the first password is typed by hand on a phone.
_PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # gitleaks:allow
_hasher = PasswordHasher()  # argon2id, library defaults (64 MiB, 3 passes, 4 lanes)


def default_auth_dir() -> Path:
    """%LOCALAPPDATA%\\SiteBlitzLeadGen on Windows, ~/.local/share/SiteBlitzLeadGen elsewhere."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "SiteBlitzLeadGen"


def ensure_dir(path: Path) -> None:
    """Create `path` so that every program sees it, not only this Python.

    Python from the Microsoft Store (this PC's .venv) runs as a packaged app: a folder it creates under AppData is
    redirected into its private package cache (AppData/Local/Packages/PythonSoftwareFoundation.../LocalCache), where
    Explorer and other programs do not find it. A folder made by a child cmd.exe is real, and files written into an
    existing real folder stay there (checked 2026-12-04).
    """
    path = Path(path)
    if path.is_dir():
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mkdir", str(path)], capture_output=True, check=False)
    path.mkdir(parents=True, exist_ok=True)


def generate_password(groups: int = 4, size: int = 5) -> str:
    """Random password like 'k3m9x-p2q8r-7tvzc-hw4na' (20 symbols from 31, about 99 bits)."""
    return "-".join("".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(size)) for _ in range(groups))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass(frozen=True)
class Owner:
    username: str
    password_hash: str
    session_secret: bytes

    @property
    def password_version(self) -> str:
        # Changes whenever the password changes, which invalidates every session signed for the old one.
        return hashlib.sha256(self.password_hash.encode("utf-8")).hexdigest()[:16]


class OwnerStore:
    """Reads and writes AUTH_DIR/owner.json. Re-reads it when the file changes, so a password set from the command
    line takes effect without restarting the server."""

    def __init__(self, directory: Path | str):
        self.directory = Path(directory)
        self.path = self.directory / OWNER_FILE
        self._cache: Optional[tuple[float, Owner]] = None
        self._lock = threading.Lock()

    def load(self) -> Optional[Owner]:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            return None
        with self._lock:
            if self._cache and self._cache[0] == mtime:
                return self._cache[1]
            data = json.loads(self.path.read_text(encoding="utf-8"))
            owner = Owner(
                username=str(data["username"]),
                password_hash=str(data["password_hash"]),
                session_secret=_unb64(str(data["session_secret"])),
            )
            self._cache = (mtime, owner)
            return owner

    def save(self, username: str, password: str) -> Owner:
        """Store a new ID + password. A new session secret is made too, so every existing session ends."""
        username = username.strip()
        if not username:
            raise ValueError("The ID must not be empty")
        if len(password) < 12:
            raise ValueError("The password must be at least 12 characters")
        owner = Owner(username=username, password_hash=hash_password(password), session_secret=secrets.token_bytes(32))
        ensure_dir(self.directory)
        payload = {
            "username": owner.username,
            "password_hash": owner.password_hash,
            "session_secret": _b64(owner.session_secret),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        # Write then rename, so a reader never sees half a file.
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        with self._lock:
            self._cache = None
        return owner


def check_credentials(owner: Owner, username: str, password: str) -> bool:
    """True when both the ID (case-insensitive) and the password match. The password hash is checked even for a
    wrong ID, so the answer takes the same time either way."""
    try:
        password_ok = _hasher.verify(owner.password_hash, password)
    except (VerificationError, InvalidHashError):
        password_ok = False
    username_ok = hmac.compare_digest(username.strip().lower().encode("utf-8"), owner.username.lower().encode("utf-8"))
    return password_ok and username_ok


def make_session_token(owner: Owner, max_age_seconds: int, now: Optional[float] = None) -> str:
    issued = int(now if now is not None else time.time())
    body = _b64(json.dumps(
        {"u": owner.username, "pv": owner.password_version, "exp": issued + max_age_seconds},
        separators=(",", ":"),
    ).encode("utf-8"))
    signature = _b64(hmac.new(owner.session_secret, body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{signature}"


def read_session_token(owner: Owner, token: str, now: Optional[float] = None) -> Optional[str]:
    """The signed-in ID, or None for a missing, forged, expired or outdated token."""
    try:
        body, signature = token.split(".", 1)
        expected = _b64(hmac.new(owner.session_secret, body.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(signature.encode("ascii"), expected.encode("ascii")):
            return None
        data = json.loads(_unb64(body))
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return None
    if data.get("pv") != owner.password_version or data.get("u") != owner.username:
        return None
    if int(data.get("exp", 0)) <= int(now if now is not None else time.time()):
        return None
    return owner.username


class LoginLimiter:
    """Counts sign-in attempts that have not succeeded, per client address and in total, over a sliding window.

    An attempt is counted BEFORE its password is checked and taken back only when it succeeds. Counting after the
    check would let a burst of parallel requests all pass the limit while their (slow, argon2) checks run."""

    def __init__(self, window: int = FAIL_WINDOW_SECONDS, per_client: int = MAX_FAILS_PER_CLIENT,
                 total: int = MAX_FAILS_TOTAL):
        self.window, self.per_client, self.total = window, per_client, total
        self._by_client: dict[str, deque[float]] = {}
        self._all: deque[float] = deque()
        self._lock = threading.Lock()

    def _prune(self, now: float) -> None:
        cutoff = now - self.window
        while self._all and self._all[0] <= cutoff:
            self._all.popleft()
        for key in list(self._by_client):
            times = self._by_client[key]
            while times and times[0] <= cutoff:
                times.popleft()
            if not times:
                del self._by_client[key]

    def begin(self, client: str, now: float) -> int:
        """0 and the attempt is counted, or the seconds to wait before another attempt is accepted."""
        with self._lock:
            self._prune(now)
            mine = self._by_client.get(client, deque())
            waits = []
            if len(mine) >= self.per_client:
                waits.append(mine[0] + self.window - now)
            if len(self._all) >= self.total:
                waits.append(self._all[0] + self.window - now)
            if waits:
                return max(1, int(max(waits)) + 1)
            self._by_client.setdefault(client, deque()).append(now)
            self._all.append(now)
            return 0

    def succeeded(self, client: str, started: float) -> None:
        """A correct password: forget this client's failures and take back the attempt counted by begin()."""
        with self._lock:
            self._by_client.pop(client, None)
            try:
                self._all.remove(started)
            except ValueError:
                pass


class AuthState:
    """What the middleware and the auth routes share; stored on app.state.auth."""

    def __init__(self, directory: Path | str, session_days: int = 30, cookie_secure: bool = False,
                 limiter: Optional[LoginLimiter] = None):
        self.store = OwnerStore(directory)
        self.session_seconds = session_days * 86400
        self.cookie_secure = cookie_secure
        self.limiter = limiter or LoginLimiter()

    def user_from_cookie_header(self, cookie_header: str) -> Optional[str]:
        owner = self.store.load()
        if owner is None or not cookie_header:
            return None
        try:
            jar = SimpleCookie()
            jar.load(cookie_header)
        except CookieError:
            return None
        morsel = jar.get(COOKIE_NAME)
        return read_session_token(owner, morsel.value) if morsel else None


def needs_session(path: str) -> bool:
    if path in PUBLIC_PATHS:
        return False
    return path == "/api" or path.startswith("/api/") or path in DOCS_PATHS


class AuthMiddleware:
    """Plain ASGI middleware (no response buffering, so streamed exports keep streaming)."""

    def __init__(self, app, auth: AuthState):
        self.app = app
        self.auth = auth

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or not needs_session(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        cookie_header = ""
        for name, value in scope.get("headers") or []:
            if name == b"cookie":
                cookie_header = value.decode("latin-1")
                break
        user = self.auth.user_from_cookie_header(cookie_header)
        if user:
            scope.setdefault("state", {})["auth_user"] = user
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        response = JSONResponse({"detail": "Sign in required"}, status_code=401, headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)


# ---------------------------------------------------------------------------------------------------------------
# Routes: POST /api/v1/auth/login, POST /api/v1/auth/logout, GET /api/v1/auth/me
# ---------------------------------------------------------------------------------------------------------------

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=200)


def _auth(request: Request) -> Optional[AuthState]:
    return getattr(request.app.state, "auth", None)


@router.post("/login")
async def login(body: LoginRequest, request: Request, response: Response):
    auth = _auth(request)
    if auth is None:
        return {"username": None, "auth_required": False}
    owner = auth.store.load()
    if owner is None:
        raise HTTPException(status_code=503, detail="No owner account yet. Run: python -m backend.app.auth_cli init")
    client = request.client.host if request.client else "unknown"
    started = time.monotonic()
    wait = auth.limiter.begin(client, started)
    if wait:
        minutes = max(1, round(wait / 60))
        raise HTTPException(
            status_code=429,
            detail=f"Too many wrong attempts. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
            headers={"Retry-After": str(wait)},
        )
    # argon2 takes ~0.1 s of CPU on purpose: off the event loop.
    if not await run_in_threadpool(check_credentials, owner, body.username, body.password):
        raise HTTPException(status_code=401, detail="Wrong ID or password")
    auth.limiter.succeeded(client, started)
    response.set_cookie(
        COOKIE_NAME,
        make_session_token(owner, auth.session_seconds),
        max_age=auth.session_seconds,
        httponly=True,
        samesite="lax",
        secure=auth.cookie_secure,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"username": owner.username, "auth_required": True}


@router.post("/logout")
async def logout(request: Request, response: Response):
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax", secure=getattr(_auth(request), "cookie_secure", False))
    return {"signed_out": True}


@router.get("/me")
async def me(request: Request):
    """200 with the signed-in ID (the middleware already answered 401 without a session)."""
    auth = _auth(request)
    if auth is None:
        return {"username": None, "auth_required": False}
    return {"username": request.scope.get("state", {}).get("auth_user"), "auth_required": True}
