import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import config
from ..db import get_db
from ..models import AuthSession, User
from ..security import (COOKIE_NAME, client_ip, create_session, delete_session, get_current_user,
                        hash_password, login_limiter, register_limiter, verify_password)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME = re.compile(r"^[A-Za-z0-9_.-]{3,30}$")


class RegisterIn(BaseModel):
    email: str
    username: str
    password: str


class LoginIn(BaseModel):
    login: str  # email o nombre de usuario
    password: str
    device_name: Optional[str] = None  # si se envía, se crea un token de dispositivo (app móvil)


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE_NAME, token, httponly=True, samesite="lax", secure=config.COOKIE_SECURE,
                        max_age=config.SESSION_DAYS * 86400, path="/")


THEMES = ("catalogo", "taller")


class PrefsIn(BaseModel):
    theme: str


def _user_out(user: User) -> dict:
    return {"id": user.id, "email": user.email, "username": user.username, "theme": user.theme}


@router.post("/register")
def register(data: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db)):
    if not config.ALLOW_REGISTRATION:
        raise HTTPException(status_code=403, detail="El registro está cerrado.")
    register_limiter.check(client_ip(request))
    email = data.email.strip().lower()
    username = data.username.strip()
    if not _EMAIL.match(email):
        raise HTTPException(status_code=400, detail="El correo no es válido.")
    if not _USERNAME.match(username):
        raise HTTPException(status_code=400, detail="El usuario debe tener 3-30 letras, números, '.', '_' o '-'.")
    if len(data.password) < 10:
        raise HTTPException(status_code=400, detail="La contraseña debe tener al menos 10 caracteres.")
    exists = db.scalar(select(User.id).where((User.email == email) | (func.lower(User.username) == username.lower())))
    if exists:
        raise HTTPException(status_code=409, detail="Ese correo o usuario ya está registrado.")
    user = User(email=email, username=username, password_hash=hash_password(data.password))
    db.add(user)
    db.commit()
    from ..services.setup import create_default_locations
    create_default_locations(db, user.id)
    _set_cookie(response, create_session(db, user))
    return _user_out(user)


@router.post("/login")
def login(data: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    login_limiter.check(client_ip(request))
    ident = data.login.strip().lower()
    user = db.scalar(select(User).where((User.email == ident) | (func.lower(User.username) == ident)))
    if user is None or not verify_password(user.password_hash, data.password):
        raise HTTPException(status_code=401, detail="Usuario o contraseña incorrectos.")
    if data.device_name:
        token = create_session(db, user, kind="device", name=data.device_name[:100])
        return {"user": _user_out(user), "token": token}
    _set_cookie(response, create_session(db, user))
    return {"user": _user_out(user)}


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db),
           user: User = Depends(get_current_user)):
    token = request.cookies.get(COOKIE_NAME)
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    if token:
        delete_session(db, token)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    return _user_out(user)


@router.patch("/me")
def update_me(data: PrefsIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Preferencias de la cuenta. De momento, el estilo visual."""
    if data.theme not in THEMES:
        raise HTTPException(status_code=422, detail="Estilo no válido.")
    user.theme = data.theme
    db.commit()
    return _user_out(user)


@router.get("/devices")
def devices(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.scalars(select(AuthSession).where(AuthSession.user_id == user.id, AuthSession.kind == "device")
                      .order_by(AuthSession.created_at.desc()))
    return [{"id": r.id, "name": r.name, "created_at": r.created_at, "last_used_at": r.last_used_at} for r in rows]


@router.delete("/devices/{session_id}")
def revoke_device(session_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.get(AuthSession, session_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="No encontrado.")
    db.delete(row)
    db.commit()
    return {"ok": True}
