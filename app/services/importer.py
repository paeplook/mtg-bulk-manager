"""Exportar la colección a CSV (columnas de Manabox). La importación está en universal.py."""
import csv
import io
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Card, InventoryItem, Location

EXPORT_HEADER = ["Name", "Set code", "Set name", "Collector number", "Foil", "Rarity", "Quantity",
                 "Scryfall ID", "Purchase price", "Condition", "Language", "Purchase price currency", "Location", "Proxy"]


def export_csv(db: Session, user_id: int, location_id: Optional[int] = None) -> str:
    q = (select(InventoryItem, Card, Location)
         .join(Card, Card.id == InventoryItem.card_id)
         .join(Location, Location.id == InventoryItem.location_id)
         .where(InventoryItem.user_id == user_id)
         .order_by(Location.name, Card.name))
    if location_id:
        q = q.where(InventoryItem.location_id == location_id)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(EXPORT_HEADER)
    for item, card, loc in db.execute(q):
        w.writerow([card.name, card.set_code.upper(), card.set_name or "", card.collector_number,
                    "normal" if item.finish == "nonfoil" else item.finish, card.rarity or "", item.quantity,
                    card.id, item.purchase_price if item.purchase_price is not None else "", item.condition,
                    item.language, item.purchase_currency or "", loc.name, "true" if item.proxy else "false"])
    return out.getvalue()
