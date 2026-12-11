import re
from collections import OrderedDict
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import and_, case, func, null, or_, select
from sqlalchemy import String, cast
from sqlalchemy.dialects.postgresql import ARRAY, array
from sqlalchemy.orm import Session

from .. import scryfall
from ..db import get_db
from ..models import Card, InventoryItem, Location, User
from ..security import get_current_user
from ..services import catalog, importer
from ..services import inventory as inv

router = APIRouter(prefix="/api/v1", tags=["inventory"])

# Precio de una copia; las proxies no suman valor.
_PRICE = case((InventoryItem.proxy.is_(True), null()),
              (InventoryItem.finish != "nonfoil", func.coalesce(Card.price_eur_foil, Card.price_eur)),
              else_=Card.price_eur)


def _set_icon(code: str) -> Optional[str]:
    """Icono de la edición desde la lista de ediciones de Scryfall en memoria (sin ir a la red)."""
    return (scryfall._sets_cache["data"].get(code or "") or {}).get("icon")


def card_out(card: Card) -> dict:
    return {"id": card.id, "oracle_id": card.oracle_id, "name": card.name, "printed_name": card.printed_name,
            "set_code": card.set_code, "set_name": card.set_name, "set_icon": _set_icon(card.set_code), "collector_number": card.collector_number,
            "rarity": card.rarity, "colors": card.colors or [], "color_identity": card.color_identity or [],
            "type_line": card.type_line, "mana_cost": card.mana_cost, "cmc": card.cmc, "lang": card.lang,
            "image_small": card.image_small, "image_normal": card.image_normal,
            "image_large": card.image_normal.replace("/normal/", "/large/") if card.image_normal else None,
            "image_back_large": card.image_back.replace("/normal/", "/large/") if card.image_back else None,
            "price_eur": float(card.price_eur) if card.price_eur is not None else None,
            "price_eur_foil": float(card.price_eur_foil) if card.price_eur_foil is not None else None}


def item_out(item: InventoryItem, loc: Location) -> dict:
    return {"id": item.id, "quantity": item.quantity, "finish": item.finish, "condition": item.condition,
            "language": item.language, "proxy": bool(item.proxy), "location_id": loc.id, "location": loc.name, "location_kind": loc.kind,
            "purchase_price": float(item.purchase_price) if item.purchase_price is not None else None}


def _descendants(db: Session, user_id: int, location_id: int) -> list[int]:
    locs = db.execute(select(Location.id, Location.parent_id).where(Location.user_id == user_id)).all()
    children: dict[int, list[int]] = {}
    for lid, parent in locs:
        children.setdefault(parent, []).append(lid)
    out, stack = [], [location_id]
    while stack:
        cur = stack.pop()
        out.append(cur)
        stack.extend(children.get(cur, []))
    return out



def _letters(values: list[str]):
    """Array de letras de color con el mismo tipo que la columna (varchar(1)[])."""
    return cast(array(values), ARRAY(String(1)))


@router.get("/set-icons/{code}.svg")
def set_icon(code: str, user: User = Depends(get_current_user)):
    if not re.fullmatch(r"[a-z0-9]{2,8}", code.lower()):
        raise HTTPException(status_code=404, detail="Edición no válida.")
    svg = scryfall.set_icon_svg(code)
    if svg is None:
        raise HTTPException(status_code=404, detail="Sin icono.")
    return Response(content=svg, media_type="image/svg+xml", headers={"Cache-Control": "private, max-age=604800"})


@router.get("/sets")
def collection_sets(location_id: Optional[int] = None, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    """Tu colección agrupada por edición: cartas distintas, copias, valor y progreso de cada set."""
    conds = [InventoryItem.user_id == user.id]
    if location_id:
        inv.get_location(db, user.id, location_id)
        conds.append(InventoryItem.location_id.in_(_descendants(db, user.id, location_id)))
    rows = db.execute(
        select(Card.set_code, func.max(Card.set_name), func.count(func.distinct(Card.collector_number)),
               func.sum(InventoryItem.quantity), func.sum(InventoryItem.quantity * func.coalesce(_PRICE, 0)))
        .join(Card, Card.id == InventoryItem.card_id)
        .where(and_(*conds))
        .group_by(Card.set_code)
    ).all()
    try:
        meta = scryfall.sets()
    except scryfall.ScryfallError:
        meta = {}
    out = []
    for code, name, unique, qty, value in rows:
        m = meta.get(code, {})
        out.append({"set_code": code, "name": m.get("name") or name or code.upper(), "icon": m.get("icon"),
                    "released": m.get("released"), "set_type": m.get("type"), "card_count": m.get("card_count"),
                    "unique": int(unique or 0), "quantity": int(qty or 0), "value_eur": round(float(value or 0), 2)})
    out.sort(key=lambda s: s["released"] or "", reverse=True)
    return out


@router.get("/inventory")
def search_inventory(
    q: Optional[str] = None,
    location_id: Optional[int] = None,
    colors: Optional[str] = Query(None, description="Letras WUBRG y C para incoloras, separadas por comas"),
    color_mode: str = Query("any", pattern="^(any|identity)$"),
    rarity: Optional[str] = None,
    type: Optional[str] = None,
    set_code: Optional[str] = None,
    finish: Optional[str] = None,
    min_price: Optional[float] = None,
    sort: str = Query("price_desc", pattern="^(name|price_desc|price_asc|qty_desc|recent)$"),
    page: int = Query(1, ge=1),
    per_page: int = Query(60, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    conds = [InventoryItem.user_id == user.id]
    if q:
        term = f"%{q.strip()}%"
        conds.append(or_(Card.name.ilike(term), Card.printed_name.ilike(term)))
    if location_id:
        inv.get_location(db, user.id, location_id)
        conds.append(InventoryItem.location_id.in_(_descendants(db, user.id, location_id)))
    if colors:
        chosen = [c.strip().upper() for c in colors.split(",") if c.strip()]
        letters = [c for c in chosen if c in "WUBRG"]
        if color_mode == "identity":
            conds.append(Card.color_identity.contained_by(_letters(letters or [""])))
        else:
            parts = []
            if letters:
                parts.append(Card.colors.overlap(_letters(letters)))
            if "C" in chosen:
                parts.append(func.coalesce(func.cardinality(Card.colors), 0) == 0)
            if parts:
                conds.append(or_(*parts))
    if rarity:
        conds.append(Card.rarity.in_([r.strip().lower() for r in rarity.split(",")]))
    if type:
        conds.append(Card.type_line.ilike(f"%{type.strip()}%"))
    if set_code:
        conds.append(Card.set_code == set_code.strip().lower())
    if finish:
        conds.append(InventoryItem.finish == finish)
    if min_price is not None:
        conds.append(_PRICE >= min_price)

    grouped = (
        select(Card.id.label("card_id"), Card.name.label("name"),
               func.sum(InventoryItem.quantity).label("qty"),
               func.max(_PRICE).label("price"),
               func.max(InventoryItem.updated_at).label("updated"))
        .join(Card, Card.id == InventoryItem.card_id)
        .where(and_(*conds))
        .group_by(Card.id, Card.name)
    ).subquery()
    order = {
        "name": [grouped.c.name.asc()],
        "price_desc": [grouped.c.price.desc().nulls_last(), grouped.c.name],
        "price_asc": [grouped.c.price.asc().nulls_last(), grouped.c.name],
        "qty_desc": [grouped.c.qty.desc(), grouped.c.name],
        "recent": [grouped.c.updated.desc()],
    }[sort]
    total = db.scalar(select(func.count()).select_from(grouped)) or 0
    ids = [r[0] for r in db.execute(
        select(grouped.c.card_id).order_by(*order).offset((page - 1) * per_page).limit(per_page))]

    try:
        scryfall.sets()  # carga (una vez al día) los iconos de las ediciones
    except scryfall.ScryfallError:
        pass
    results: "OrderedDict[str, dict]" = OrderedDict((i, None) for i in ids)
    if ids:
        rows = db.execute(
            select(InventoryItem, Card, Location)
            .join(Card, Card.id == InventoryItem.card_id)
            .join(Location, Location.id == InventoryItem.location_id)
            .where(and_(*conds), InventoryItem.card_id.in_(ids))
            .order_by(Location.name)
        ).all()
        for item, card, loc in rows:
            entry = results.get(card.id)
            if entry is None:
                entry = results[card.id] = {"card": card_out(card), "quantity": 0, "copies": []}
            entry["quantity"] += item.quantity
            entry["copies"].append(item_out(item, loc))
    return {"total": total, "page": page, "per_page": per_page,
            "results": [v for v in results.values() if v is not None]}


@router.get("/stats")
def stats(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    row = db.execute(
        select(func.count(func.distinct(InventoryItem.card_id)), func.coalesce(func.sum(InventoryItem.quantity), 0),
               func.coalesce(func.sum(InventoryItem.quantity * func.coalesce(_PRICE, 0)), 0))
        .join(Card, Card.id == InventoryItem.card_id)
        .where(InventoryItem.user_id == user.id)
    ).one()
    locations = db.scalar(select(func.count()).select_from(Location).where(Location.user_id == user.id))
    return {"unique_cards": row[0], "total_cards": int(row[1]), "value_eur": round(float(row[2]), 2),
            "locations": locations}


@router.get("/where")
def where_is(card_id: Optional[str] = None, name: Optional[str] = None, db: Session = Depends(get_db),
             user: User = Depends(get_current_user)):
    """Todas las copias de una carta (todas sus ediciones) y en qué ubicación está cada una."""
    if card_id:
        card = db.get(Card, card_id)
        if card is None:
            raise HTTPException(status_code=404, detail="Carta no encontrada.")
        cond = Card.oracle_id == card.oracle_id if card.oracle_id else Card.id == card.id
    elif name:
        # También por la cara frontal: las cartas de dos caras se guardan como "Cara A // Cara B".
        n = name.strip().lower()
        cond = or_(func.lower(Card.name) == n, func.lower(func.split_part(Card.name, " // ", 1)) == n.split(" // ")[0])
    else:
        raise HTTPException(status_code=400, detail="Indica card_id o name.")
    rows = db.execute(
        select(InventoryItem, Card, Location)
        .join(Card, Card.id == InventoryItem.card_id)
        .join(Location, Location.id == InventoryItem.location_id)
        .where(InventoryItem.user_id == user.id, cond)
        .order_by(Location.kind, Location.name)
    ).all()
    return {"total": sum(i.quantity for i, _, _ in rows),
            "copies": [{**item_out(i, l), "card": card_out(c)} for i, c, l in rows]}


class AddIn(BaseModel):
    card_id: str
    location_id: int
    quantity: int = 1
    finish: str = "nonfoil"
    condition: str = "near_mint"
    language: str = "en"
    proxy: bool = False
    purchase_price: Optional[float] = None


@router.post("/inventory")
def add_card(data: AddIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    inv.get_location(db, user.id, data.location_id)
    card = catalog.get_or_fetch(db, data.card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Carta no encontrada en Scryfall.")
    item = inv.add(db, user.id, card.id, data.location_id, data.quantity, finish=data.finish,
                   condition=inv.normalize_condition(data.condition), language=data.language[:5], proxy=data.proxy,
                   purchase_price=data.purchase_price, purchase_currency="EUR" if data.purchase_price else None)
    inv.safe_commit(db)
    return {"id": item.id, "quantity": item.quantity}


class ItemPatch(BaseModel):
    quantity: Optional[int] = None  # nueva cantidad total (0 = quitar)
    move_to: Optional[int] = None
    move_quantity: Optional[int] = None
    condition: Optional[str] = None
    finish: Optional[str] = None
    language: Optional[str] = None
    proxy: Optional[bool] = None


@router.patch("/inventory/{item_id}")
def update_item(item_id: int, data: ItemPatch, db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    item = inv.get_item(db, user.id, item_id)
    if data.move_to:
        inv.move(db, user.id, item, data.move_quantity or item.quantity, data.move_to)
    elif data.quantity is not None:
        if data.quantity < 0:
            raise HTTPException(status_code=400, detail="Cantidad no válida.")
        if data.quantity < item.quantity:
            inv.remove(db, user.id, item, item.quantity - data.quantity)
        elif data.quantity > item.quantity:
            inv.add(db, user.id, item.card_id, item.location_id, data.quantity - item.quantity,
                    finish=item.finish, condition=item.condition, language=item.language, proxy=item.proxy)
    elif data.condition or data.finish or data.language or data.proxy is not None:
        # Cambiar atributos = sacar del hueco actual y meter en el nuevo
        qty, loc = item.quantity, item.location_id
        new = dict(finish=data.finish or item.finish, condition=inv.normalize_condition(data.condition or item.condition),
                   language=(data.language or item.language)[:5],
                   proxy=item.proxy if data.proxy is None else data.proxy)
        card_id, price, cur = item.card_id, item.purchase_price, item.purchase_currency
        inv.remove(db, user.id, item, qty)
        inv.add(db, user.id, card_id, loc, qty, purchase_price=price, purchase_currency=cur, **new)
    inv.safe_commit(db)
    return {"ok": True}


@router.delete("/inventory/{item_id}")
def delete_item(item_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = inv.get_item(db, user.id, item_id)
    inv.remove(db, user.id, item, item.quantity)
    inv.safe_commit(db)
    return {"ok": True}


class BulkMoveIn(BaseModel):
    item_ids: list[int]
    to_location_id: int


@router.post("/inventory/move")
def bulk_move(data: BulkMoveIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    inv.get_location(db, user.id, data.to_location_id)
    moved = 0
    for item_id in data.item_ids:
        item = inv.get_item(db, user.id, item_id)
        moved += item.quantity
        inv.move(db, user.id, item, item.quantity, data.to_location_id)
    inv.safe_commit(db)
    return {"moved": moved}


@router.get("/export.csv")
def export(location_id: Optional[int] = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if location_id:
        inv.get_location(db, user.id, location_id)
    data = importer.export_csv(db, user.id, location_id)
    return Response(content=data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="coleccion.csv"'})


@router.get("/events")
def events(since_id: int = 0, limit: int = Query(50, le=200), db: Session = Depends(get_db),
           user: User = Depends(get_current_user)):
    """Últimos movimientos del inventario. La web lo consulta cada pocos segundos para ver
    al momento lo que se escanea desde el móvil."""
    from ..models import InventoryEvent

    q = (select(InventoryEvent, Card)
         .join(Card, Card.id == InventoryEvent.card_id)
         .where(InventoryEvent.user_id == user.id, InventoryEvent.id > since_id)
         .order_by(InventoryEvent.id.desc()).limit(limit))
    locs = {l.id: l.name for l in db.scalars(select(Location).where(Location.user_id == user.id))}
    return [{"id": e.id, "action": e.action, "source": e.source, "quantity": e.quantity, "card_name": c.name,
             "card_id": c.id, "image": c.image_small, "finish": e.finish,
             "from": locs.get(e.from_location_id), "to": locs.get(e.to_location_id), "at": e.created_at}
            for e, c in db.execute(q)]
