"""API para el escáner del móvil: envía lotes de cartas escaneadas.

Cada carta lleva un `client_event_id` único generado en el móvil. Si el lote se reenvía
(por ejemplo, tras perder la conexión), las cartas ya guardadas no se duplican."""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Card, InventoryEvent, InventoryItem, Location, User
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
            "exact_print": result.exact_print, "owned": owned_summary(db, user.id, result.card),
            "raw": {"info": result.raw_info, "title": result.raw_title}}


def owned_summary(db: Session, user_id: int, card: Optional[Card]) -> list[dict]:
    """Copias que ya tienes de esa carta (cualquier edición), sumadas por ubicación."""
    if card is None:
        return []
    cond = Card.oracle_id == card.oracle_id if card.oracle_id else Card.id == card.id
    rows = db.execute(
        select(Location.id, Location.name, InventoryItem.quantity)
        .join(Card, Card.id == InventoryItem.card_id)
        .join(Location, Location.id == InventoryItem.location_id)
        .where(InventoryItem.user_id == user_id, cond)
    ).all()
    out: dict[int, dict] = {}
    for lid, name, qty in rows:
        out.setdefault(lid, {"location_id": lid, "location": name, "quantity": 0})["quantity"] += qty
    return sorted(out.values(), key=lambda r: -r["quantity"])


@router.get("/owned")
def owned(card_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    card = db.get(Card, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Carta no encontrada.")
    return {"owned": owned_summary(db, user.id, card)}


class UndoIn(BaseModel):
    client_event_id: str = Field(..., min_length=8, max_length=64)


@router.post("/undo")
def undo(data: UndoIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Deshace una carta escaneada que ya se había guardado (quita las copias que añadió)."""
    undo_id = ("u:" + data.client_event_id)[:64]
    if inv.already_recorded(db, user.id, undo_id):
        return {"status": "already_undone"}
    ev = db.scalar(select(InventoryEvent).where(InventoryEvent.user_id == user.id,
                                                InventoryEvent.client_event_id == data.client_event_id,
                                                InventoryEvent.action == "add"))
    if ev is None or ev.to_location_id is None:
        raise HTTPException(status_code=404, detail="Ese escaneo no está guardado.")
    item = db.scalar(select(InventoryItem).where(
        InventoryItem.user_id == user.id, InventoryItem.card_id == ev.card_id, InventoryItem.finish == ev.finish,
        InventoryItem.condition == ev.condition, InventoryItem.language == ev.language,
        InventoryItem.location_id == ev.to_location_id, InventoryItem.proxy.is_(False)).with_for_update())
    if item is None:
        raise HTTPException(status_code=409, detail="Esas copias ya no están en esa ubicación.")
    inv.remove(db, user.id, item, min(ev.quantity, item.quantity), source="mobile")
    # El evento de baja lleva su propio id para que el mismo deshacer no se aplique dos veces.
    last = db.scalar(select(InventoryEvent).where(InventoryEvent.user_id == user.id, InventoryEvent.action == "remove")
                     .order_by(InventoryEvent.id.desc()).limit(1))
    last.client_event_id = undo_id
    inv.safe_commit(db)
    return {"status": "ok"}


@router.get("/destinations")
def destinations(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Dónde se puede añadir lo escaneado: ubicaciones de la colección (con la ilustración de su carta
    más cara) y mazos (con la de su comandante)."""
    from sqlalchemy import func

    from ..models import Decklist
    from ..services import decks as deck_svc
    from .locations import list_locations

    locs = list_locations(db, user.id)
    children: dict[int, list[dict]] = {}
    for l in locs:
        children.setdefault(l["parent_id"] or 0, []).append(l)
    # Carta más cara de cada ubicación, para la imagen de fondo.
    ranked = (select(InventoryItem.location_id, Card.image_normal,
                     func.row_number().over(partition_by=InventoryItem.location_id,
                                            order_by=func.coalesce(Card.price_eur, 0).desc()).label("rn"))
              .join(Card, Card.id == InventoryItem.card_id)
              .where(InventoryItem.user_id == user.id, Card.image_normal.is_not(None)).subquery())
    covers = {lid: img for lid, img in db.execute(select(ranked.c.location_id, ranked.c.image_normal).where(ranked.c.rn == 1))}
    decks = db.scalars(select(Decklist).where(Decklist.user_id == user.id)).all()
    deck_by_loc = {d.location_id: d for d in decks if d.location_id}
    deck_covers = deck_svc.commander_covers(db, decks)

    def is_deck(l: dict) -> bool:
        return l["kind"] == "deck" or l["id"] in deck_by_loc

    collection, deck_out = [], []
    by_id = {l["id"]: l for l in locs}
    for l in locs:
        if is_deck(l):
            d = deck_by_loc.get(l["id"])
            cover = deck_covers.get(d.id, {}) if d else {}
            deck_out.append({"id": l["id"], "name": l["name"], "cards": l["cards"],
                             "commander": cover.get("commander"), "colors": cover.get("colors", []),
                             "image": cover.get("image") or covers.get(l["id"])})
            continue
        kids = children.get(l["id"], [])
        # Una carpeta que solo agrupa mazos ("Mazos") no se ofrece como destino si está vacía.
        if kids and all(is_deck(k) for k in kids) and not l["cards"]:
            continue
        parent = by_id.get(l["parent_id"]) if l["parent_id"] else None
        collection.append({"id": l["id"], "name": l["name"], "kind": l["kind"], "cards": l["cards"],
                           "path": f"{parent['name']} › {l['name']}" if parent else l["name"],
                           "image": covers.get(l["id"])})
    order = {"binder": 0, "bulk": 1, "box": 2, "other": 3}
    collection.sort(key=lambda x: (order.get(x["kind"], 9), x["path"].lower()))
    deck_out.sort(key=lambda x: x["name"].lower())
    return {"collection": collection, "decks": deck_out}
