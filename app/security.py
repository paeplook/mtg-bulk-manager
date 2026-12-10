"""Contraseñas, sesiones y dependencias de autenticación.

- Web: cookie `mtg_session` (HttpOnly, SameSite=Lax) con un token aleatorio.
- Dispositivos (app móvil): cabecera `Authorization: Bearer <token>`.
En la base de datos solo se guarda el SHA-256 del token, nunca el token.
"""
import hashlib
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config
from .db import get_db
from .models import AuthSession, User

COOKIE_NAME = "mtg_session"
_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User, kind: str = "web", name: Optional[str] = None) -> str:
    token = secrets.token_urlsafe(32)
    expires = None
    if kind == "web":
        expires = datetime.now(timezone.utc) + timedelta(days=config.SESSION_DAYS)
    db.add(AuthSession(user_id=user.id, token_hash=_hash_token(token), kind=kind, name=name, expires_at=expires))
    db.commit()
    return token


def delete_session(db: Session, token: str) -> None:
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == _hash_token(token)))
    if row:
        db.delete(row)
        db.commit()


def _token_from_request(request: Request) -> tuple[Optional[str], bool]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip(), True
    return request.cookies.get(COOKIE_NAME), False


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> Optional[User]:
    token, _ = _token_from_request(request)
    if not token:
        return None
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == _hash_token(token)))
    if row is None:
        return None
    now = datetime.now(timezone.utc)
    if row.expires_at and row.expires_at < now:
        db.delete(row)
        db.commit()
        return None
    if (now - row.last_used_at).total_seconds() > 300:
        row.last_used_at = now
        db.commit()
    return row.user


def get_current_user(request: Request, user: Optional[User] = Depends(get_optional_user)) -> User:
    if user is None:
        raise HTTPException(status_code=401, detail="Inicia sesión para continuar.")
    # Protección CSRF: las peticiones que modifican datos con cookie deben venir de nuestra propia web
    # (que envía esta cabecera). Las de la app móvil usan Bearer y no la necesitan.
    _, bearer = _token_from_request(request)
    if request.method not in ("GET", "HEAD", "OPTIONS") and not bearer:
        if request.headers.get("x-requested-with") != "mtg-web":
            raise HTTPException(status_code=403, detail="Petición no permitida.")
    return user


class RateLimiter:
    """Límite simple en memoria: `limit` intentos por `window` segundos y clave."""

    def __init__(self, limit: int, window: int):
        self.limit = limit
        self.window = window
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                raise HTTPException(status_code=429, detail="Demasiados intentos. Espera unos minutos.")
            hits.append(now)


login_limiter = RateLimiter(limit=10, window=300)
register_limiter = RateLimiter(limit=5, window=3600)


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
