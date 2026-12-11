from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from .. import jobs
from ..db import get_db
from ..models import User
from ..security import get_current_user
from ..services import importer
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
        result = importer.import_csv(db, user.id, content, location)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    if result.get("pending_catalog"):
        jobs.complete_catalog_soon()
    return result
