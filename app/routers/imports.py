import json
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from .. import jobs
from ..db import get_db
from ..models import User
from ..security import get_current_user
from ..services import universal
from ..services import inventory as inv

router = APIRouter(prefix="/api/v1/import", tags=["import"])

MAX_BYTES = 10 * 1024 * 1024


@router.post("/csv")
def import_csv(file: UploadFile = File(...), location_id: int = Form(...),
                db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Importa un CSV exportado de Manabox (u otro con columnas parecidas) en una ubicación.
    Si la carta ya está en esa ubicación, suma la cantidad en lugar de duplicarla."""
    location = inv.get_location(db, user.id, location_id)
    content = file.file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="El archivo es demasiado grande (máximo 10 MB).")
    try:
        result = universal.run(db, user.id, content, location, file.filename or "")
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    if result.get("pending_catalog"):
        jobs.complete_catalog_soon()
    return result


def _read(file: UploadFile) -> bytes:
    content = file.file.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="El archivo es demasiado grande (máximo 10 MB).")
    if not content.strip():
        raise HTTPException(status_code=400, detail="El archivo está vacío.")
    return content


def _mapping(raw: Optional[str]) -> Optional[dict]:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Mapeo de columnas no válido.")
    return data if isinstance(data, dict) else None


@router.post("/preview")
def preview(file: UploadFile = File(...), mapping: Optional[str] = Form(None),
            db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Detecta el formato (CSV de cualquier app, decklist en texto o .dek de MTGO) y enseña
    cómo se ha entendido, con las primeras filas ya buscadas en el catálogo. No importa nada."""
    content = _read(file)
    try:
        return universal.preview(db, content, file.filename or "", _mapping(mapping))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/run")
def run(file: UploadFile = File(...), location_id: int = Form(...), mapping: Optional[str] = Form(None),
        use_folders: bool = Form(False), include_side: bool = Form(True),
        db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Importa con el mapeo confirmado en la vista previa. Las cantidades se suman a lo que ya haya."""
    location = inv.get_location(db, user.id, location_id)
    content = _read(file)
    try:
        result = universal.run(db, user.id, content, location, file.filename or "", _mapping(mapping),
                               use_folders=use_folders, include_side=include_side)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    if result.get("pending_catalog"):
        jobs.complete_catalog_soon()
    return result
