"""Operaciones de inventario. Toda alta, baja o movimiento pasa por aquí y queda en el historial."""
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import FINISHES, InventoryEvent, InventoryItem, Location


def normalize_finish(value: Optional[str]) -> str:
    v = (value or "").strip().lower()
    if v in ("foil", "true", "yes", "1"):
        return "foil"
    if v == "etched":
        return "etched"
    return "nonfoil"


def normalize_condition(value: Optional[str]) -> str:
    v = (value or "").strip().lower().replace(" ", "_").replace("-", "_")
    aliases = {"nm": "near_mint", "m": "mint", "ex": "excellent", "gd": "good", "lp": "light_played",
               "pl": "played", "po": "poor", "light_play": "light_played", "": "near_mint"}
    return aliases.get(v, v)


def get_location(db: Session, user_id: int, location_id: int) -> Location:
    loc = db.get(Location, location_id)
    if loc is None or loc.user_id != user_id:
        raise HTTPException(status_code=404, detail="Ubicación no encontrada.")
    return loc


def _slot(db: Session, user_id: int, card_id: str, finish: str, condition: str, language: str,
          location_id: int, proxy: bool = False) -> Optional[InventoryItem]:
    return db.scalar(
        select(InventoryItem)
        .where(
            InventoryItem.user_id == user_id,
            InventoryItem.card_id == card_id,
            InventoryItem.finish == finish,
            InventoryItem.condition == condition,
            InventoryItem.language == language,
            InventoryItem.proxy.is_(bool(proxy)),
            InventoryItem.location_id == location_id,
        )
        .with_for_update()
    )


def add(db: Session, user_id: int, card_id: str, location_id: int, quantity: int, *, finish="nonfoil",
        condition="near_mint", language="en", purchase_price=None, purchase_currency=None, proxy=False,
        source="web", client_event_id: Optional[str] = None, record=True) -> InventoryItem:
    if quantity <= 0:
        raise HTTPException(status_code=400, detail="La cantidad debe ser mayor que 0.")
    if finish not in FINISHES:
        raise HTTPException(status_code=400, detail="Acabado no válido.")
    item = _slot(db, user_id, card_id, finish, condition, language, location_id, proxy)
    if item is None:
        item = InventoryItem(user_id=user_id, card_id=card_id, location_id=location_id, finish=finish,
                             condition=condition, language=language, quantity=quantity, proxy=bool(proxy),
                             purchase_price=purchase_price, purchase_currency=purchase_currency)
        db.add(item)
    else:
        item.quantity += quantity
        if purchase_price is not None and item.purchase_price is None:
            item.purchase_price = purchase_price
            item.purchase_currency = purchase_currency
    if record:
        db.add(InventoryEvent(user_id=user_id, card_id=card_id, finish=finish, condition=condition,
                              language=language, to_location_id=location_id, quantity=quantity, action="add",
                              source=source, client_event_id=client_event_id))
    db.flush()
    return item


def remove(db: Session, user_id: int, item: InventoryItem, quantity: int, source="web") -> None:
    if quantity <= 0 or quantity > item.quantity:
        raise HTTPException(status_code=400, detail="Cantidad no válida.")
    db.add(InventoryEvent(user_id=user_id, card_id=item.card_id, finish=item.finish, condition=item.condition,
                          language=item.language, from_location_id=item.location_id, quantity=quantity,
                          action="remove", source=source))
    if quantity == item.quantity:
        db.delete(item)
    else:
        item.quantity -= quantity
    db.flush()


def move(db: Session, user_id: int, item: InventoryItem, quantity: int, to_location_id: int, source="web") -> None:
    if quantity <= 0 or quantity > item.quantity:
        raise HTTPException(status_code=400, detail="Cantidad no válida.")
    if to_location_id == item.location_id:
        return
    get_location(db, user_id, to_location_id)
    card_id, finish, condition, language = item.card_id, item.finish, item.condition, item.language
    price, currency, from_id, proxy = item.purchase_price, item.purchase_currency, item.location_id, item.proxy
    if quantity == item.quantity:
        db.delete(item)
    else:
        item.quantity -= quantity
    db.flush()
    add(db, user_id, card_id, to_location_id, quantity, finish=finish, condition=condition, language=language,
        purchase_price=price, purchase_currency=currency, proxy=proxy, record=False)
    db.add(InventoryEvent(user_id=user_id, card_id=card_id, finish=finish, condition=condition, language=language,
                          from_location_id=from_id, to_location_id=to_location_id, quantity=quantity,
                          action="move", source=source))
    db.flush()


def get_item(db: Session, user_id: int, item_id: int) -> InventoryItem:
    item = db.get(InventoryItem, item_id)
    if item is None or item.user_id != user_id:
        raise HTTPException(status_code=404, detail="Carta no encontrada en tu inventario.")
    return item


def already_recorded(db: Session, user_id: int, client_event_id: str) -> bool:
    return db.scalar(
        select(InventoryEvent.id).where(InventoryEvent.user_id == user_id,
                                        InventoryEvent.client_event_id == client_event_id)
    ) is not None


def safe_commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Conflicto al guardar, vuelve a intentarlo.") from exc
