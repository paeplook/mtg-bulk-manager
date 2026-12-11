from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import case, func, null, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import LOCATION_KINDS, Card, Decklist, InventoryItem, Location, User
from ..security import get_current_user
from ..services import inventory as inv

router = APIRouter(prefix="/api/v1/locations", tags=["locations"])


class LocationIn(BaseModel):
    name: str
    kind: str = "box"
    parent_id: Optional[int] = None


class LocationPatch(BaseModel):
    name: Optional[str] = None
    kind: Optional[str] = None
    parent_id: Optional[int] = None


def list_locations(db: Session, user_id: int) -> list[dict]:
    price = case((InventoryItem.proxy.is_(True), null()),
                 (InventoryItem.finish != "nonfoil", func.coalesce(Card.price_eur_foil, Card.price_eur)),
                 else_=Card.price_eur)
    stats = {
        row[0]: (row[1], row[2])
        for row in db.execute(
            select(InventoryItem.location_id, func.sum(InventoryItem.quantity),
                   func.sum(InventoryItem.quantity * func.coalesce(price, 0)))
            .join(Card, Card.id == InventoryItem.card_id)
            .where(InventoryItem.user_id == user_id)
            .group_by(InventoryItem.location_id)
        )
    }
    locs = db.scalars(select(Location).where(Location.user_id == user_id).order_by(Location.name)).all()
    out = []
    for loc in locs:
        qty, value = stats.get(loc.id, (0, 0))
        out.append({"id": loc.id, "name": loc.name, "kind": loc.kind, "parent_id": loc.parent_id,
                    "cards": int(qty or 0), "value_eur": round(float(value or 0), 2)})
    return out


@router.get("")
def get_all(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return list_locations(db, user.id)


def _check(data_kind: Optional[str]):
    if data_kind is not None and data_kind not in LOCATION_KINDS:
        raise HTTPException(status_code=400, detail="Tipo de ubicación no válido.")


@router.post("")
def create(data: LocationIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _check(data.kind)
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Pon un nombre.")
    if data.parent_id:
        inv.get_location(db, user.id, data.parent_id)
    loc = Location(user_id=user.id, name=name[:100], kind=data.kind, parent_id=data.parent_id)
    db.add(loc)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Ya tienes una ubicación con ese nombre ahí.")
    return {"id": loc.id, "name": loc.name, "kind": loc.kind, "parent_id": loc.parent_id}


@router.patch("/{location_id}")
def update(location_id: int, data: LocationPatch, db: Session = Depends(get_db),
           user: User = Depends(get_current_user)):
    loc = inv.get_location(db, user.id, location_id)
    _check(data.kind)
    if data.name is not None:
        loc.name = data.name.strip()[:100] or loc.name
    if data.kind is not None:
        loc.kind = data.kind
    if data.parent_id is not None:
        if data.parent_id == 0:
            loc.parent_id = None
        else:
            parent = inv.get_location(db, user.id, data.parent_id)
            p = parent
            while p is not None:  # evitar ciclos
                if p.id == loc.id:
                    raise HTTPException(status_code=400, detail="No puedes meter una ubicación dentro de sí misma.")
                p = db.get(Location, p.parent_id) if p.parent_id else None
            loc.parent_id = parent.id
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Ya tienes una ubicación con ese nombre ahí.")
    return {"ok": True}


@router.get("/{location_id}/return-plan")
def return_plan(location_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Resumen de a dónde volverían las cartas de una ubicación (p. ej. un mazo) si se deshace."""
    loc = inv.get_location(db, user.id, location_id)
    names = dict(db.execute(select(Location.id, Location.name).where(Location.user_id == user.id)).all())
    back: dict[int, int] = {}
    unknown = 0
    for _item, origin, qty in inv.return_plan(db, user.id, loc.id):
        if origin is None:
            unknown += qty
        else:
            back[origin] = back.get(origin, 0) + qty
    decks = db.scalar(select(func.count()).select_from(Decklist).where(Decklist.location_id == loc.id)) or 0
    return {"back": [{"location_id": k, "location": names.get(k, "?"), "quantity": v}
                     for k, v in sorted(back.items(), key=lambda kv: -kv[1])],
            "unknown": unknown, "decklists": decks}


@router.delete("/{location_id}")
def delete(location_id: int, move_to: Optional[int] = None, return_origin: bool = False,
           delete_decklist: bool = False, db: Session = Depends(get_db),
           user: User = Depends(get_current_user)):
    """Borra una ubicación. Si tiene cartas hay que indicar a dónde moverlas (move_to).
    Con return_origin, cada carta vuelve a la ubicación de la que vino; move_to solo recoge las de origen desconocido."""
    loc = inv.get_location(db, user.id, location_id)
    children = db.scalar(select(func.count()).select_from(Location).where(Location.parent_id == loc.id))
    if children:
        raise HTTPException(status_code=400, detail="Primero mueve o borra las ubicaciones que hay dentro.")
    if move_to:
        if move_to == loc.id:
            raise HTTPException(status_code=400, detail="Elige otra ubicación.")
        inv.get_location(db, user.id, move_to)
    if return_origin:
        plan = inv.return_plan(db, user.id, loc.id)
        if any(origin is None for _, origin, _ in plan) and not move_to:
            raise HTTPException(status_code=400, detail="Hay cartas sin origen conocido: elige a dónde moverlas.")
        for item, origin, qty in plan:
            inv.move(db, user.id, item, qty, origin or move_to)
    else:
        items = db.scalars(select(InventoryItem).where(InventoryItem.location_id == loc.id)).all()
        if items and not move_to:
            raise HTTPException(status_code=400, detail="La ubicación tiene cartas: elige a dónde moverlas.")
        for item in items:
            inv.move(db, user.id, item, item.quantity, move_to)
    if delete_decklist:
        for deck in db.scalars(select(Decklist).where(Decklist.user_id == user.id, Decklist.location_id == loc.id)):
            db.delete(deck)
    db.delete(loc)
    inv.safe_commit(db)
    return {"ok": True}
