"""API para el escáner del móvil: envía lotes de cartas escaneadas.

Cada carta lleva un `client_event_id` único generado en el móvil. Si el lote se reenvía
(por ejemplo, tras perder la conexión), las cartas ya guardadas no se duplican."""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import User
from ..security import RateLimiter, get_current_user
from ..services import catalog, recognize
from ..services import inventory as inv

router = APIRouter(prefix="/api/v1/scans", tags=["scans"])
_recognize_limiter = RateLimiter(limit=60, window=60)
MAX_IMAGE = 6 * 1024 * 1024


class ScanItem(BaseModel):
    client_event_id: str = Field(..., min_length=8, max_length=64)
    card_id: Optional[str] = None
    set_code: Optional[str] = None
    collector_number: Optional[str] = None
    location_id: int
    quantity: int = 1
    finish: str = "nonfoil"
    condition: str = "near_mint"
    language: str = "en"


class ScanBatch(BaseModel):
    items: list[ScanItem] = Field(..., max_length=500)


@router.post("")
def submit(batch: ScanBatch, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    results = []
    for it in batch.items:
        if inv.already_recorded(db, user.id, it.client_event_id):
            results.append({"client_event_id": it.client_event_id, "status": "duplicate"})
            continue
        try:
            inv.get_location(db, user.id, it.location_id)
            card = None
            if it.card_id:
                card = catalog.get_or_fetch(db, it.card_id)
            elif it.set_code and it.collector_number:
                card = catalog.lookup_set_number(db, it.set_code, it.collector_number)
            if card is None:
                results.append({"client_event_id": it.client_event_id, "status": "not_found"})
                continue
            inv.add(db, user.id, card.id, it.location_id, it.quantity, finish=it.finish,
                    condition=inv.normalize_condition(it.condition), language=it.language[:5],
                    source="mobile", client_event_id=it.client_event_id)
            db.commit()
            results.append({"client_event_id": it.client_event_id, "status": "ok", "card_id": card.id,
                            "name": card.name})
        except HTTPException as exc:
            db.rollback()
            results.append({"client_event_id": it.client_event_id, "status": "error", "detail": exc.detail})
    return {"results": results}


@router.post("/recognize")
async def recognize_card(image: UploadFile = File(...), lang: Optional[str] = Form(None),
                         db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Recibe la foto de una carta (recortada a la carta) y devuelve la carta reconocida.
    No guarda nada: el móvil confirma y luego envía la carta a POST /api/v1/scans."""
    _recognize_limiter.check(f"user:{user.id}")
    data = await image.read(MAX_IMAGE + 1)
    if len(data) > MAX_IMAGE:
        raise HTTPException(status_code=413, detail="La imagen es demasiado grande (máximo 6 MB).")
    try:
        result = await run_in_threadpool(recognize.recognize, db, data, lang)
    except Exception as exc:  # imagen no válida
        raise HTTPException(status_code=400, detail=f"No se pudo leer la imagen: {exc}")
    from .inventory import card_out
    return {"card": card_out(result.card) if result.card else None, "method": result.method,
            "exact_print": result.exact_print, "raw": {"info": result.raw_info, "title": result.raw_title}}
