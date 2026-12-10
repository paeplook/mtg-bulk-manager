from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import config
from ..models import User
from ..security import get_optional_user

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory="templates")


@router.get("/", response_class=HTMLResponse)
def home(request: Request, user: Optional[User] = Depends(get_optional_user)):
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse("app.html", {"request": request, "user": user})


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, user: Optional[User] = Depends(get_optional_user)):
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse("auth.html", {"request": request, "mode": "login",
                                                    "allow_registration": config.ALLOW_REGISTRATION})


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request, user: Optional[User] = Depends(get_optional_user)):
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse("auth.html", {"request": request, "mode": "register",
                                                    "allow_registration": config.ALLOW_REGISTRATION})


@router.get("/scan", response_class=HTMLResponse)
def scan_page(request: Request, user: Optional[User] = Depends(get_optional_user)):
    if user is None:
        return RedirectResponse("/login?next=/scan", status_code=303)
    return templates.TemplateResponse("scan.html", {"request": request, "user": user})


@router.get("/sw.js")
def service_worker():
    # Servido desde la raíz para que el service worker controle toda la web.
    return FileResponse("static/sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@router.get("/manifest.webmanifest")
def manifest():
    return FileResponse("static/manifest.webmanifest", media_type="application/manifest+json")
