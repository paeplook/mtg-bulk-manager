"""Importar y exportar CSV (formato de Manabox)."""
import csv
import io
from typing import Optional

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Card, InventoryItem, Location
from . import catalog
from . import inventory as inv

# Columnas que exporta Manabox: Name, Set code, Set name, Collector number, Foil, Rarity, Quantity,
# ManaBox ID, Scryfall ID, Purchase price, Misprint, Altered, Condition, Language, Purchase price currency
_ALIASES = {
    "name": ["name", "card name"],
    "set_code": ["set code", "set_code", "set", "edition"],
    "set_name": ["set name", "set_name"],
    "number": ["collector number", "collector_number", "card number", "number"],
    "foil": ["foil", "finish", "printing"],
    "rarity": ["rarity"],
    "quantity": ["quantity", "qty", "count"],
    "scryfall_id": ["scryfall id", "scryfall_id"],
    "purchase_price": ["purchase price", "purchase_price", "price"],
    "condition": ["condition"],
    "language": ["language", "lang"],
    "currency": ["purchase price currency", "currency"],
    "proxy": ["proxy", "is proxy"],
}


def _columns(df: pd.DataFrame) -> dict[str, Optional[str]]:
    lower = {c.strip().lower(): c for c in df.columns}
    return {key: next((lower[a] for a in names if a in lower), None) for key, names in _ALIASES.items()}


def _val(row, col) -> str:
    if col is None:
        return ""
    v = row[col]
    if pd.isna(v):
        return ""
    return str(v).strip()


_LANGS = {"english": "en", "spanish": "es", "german": "de", "french": "fr", "italian": "it",
          "portuguese": "pt", "japanese": "ja", "korean": "ko", "russian": "ru",
          "chinese simplified": "zhs", "chinese traditional": "zht"}


def import_csv(db: Session, user_id: int, content: bytes, location: Location) -> dict:
    df = pd.read_csv(io.BytesIO(content), dtype=str)
    cols = _columns(df)
    if cols["name"] is None and cols["scryfall_id"] is None:
        raise ValueError("El CSV no tiene columnas 'Name' ni 'Scryfall ID'.")

    rows = []
    for _, row in df.iterrows():
        rows.append({k: _val(row, c) for k, c in cols.items()})

    # 1) Las cartas nuevas entran con los datos del CSV; Scryfall las completa en segundo plano
    #    (imagen, tipo, colores, precio) para que la importación sea rápida y no dependa de la red.
    ids = list(dict.fromkeys(r["scryfall_id"] for r in rows if r["scryfall_id"]))
    known = set()
    for chunk in range(0, len(ids), 1000):
        known |= set(db.scalars(select(Card.id).where(Card.id.in_(ids[chunk:chunk + 1000]))))
    incomplete = set()
    for r in rows:
        cid = r["scryfall_id"]
        if cid and cid not in known:
            catalog.ensure_placeholder(db, cid, r["name"], r["set_code"], r["set_name"],
                                       r["number"], r["rarity"].lower() or None)
            known.add(cid)
            incomplete.add(cid)
    db.flush()

    # 2) Filas sin Scryfall ID: buscar por edición + número.
    added = cards = 0
    skipped: list[str] = []
    for r in rows:
        card_id = r["scryfall_id"]
        if not card_id:
            card = None
            if r["set_code"] and r["number"]:
                card = catalog.lookup_set_number(db, r["set_code"], r["number"])
            if card is None:
                skipped.append(r["name"] or "?")
                continue
            card_id = card.id
        try:
            qty = int(float(r["quantity"] or 1))
        except ValueError:
            qty = 1
        if qty <= 0:
            continue
        try:
            price = float(r["purchase_price"]) if r["purchase_price"] else None
        except ValueError:
            price = None
        lang = r["language"].lower() or "en"
        lang = _LANGS.get(lang, lang)[:5]
        inv.add(db, user_id, card_id, location.id, qty, finish=inv.normalize_finish(r["foil"]),
                condition=inv.normalize_condition(r["condition"]), language=lang,
                purchase_price=price, purchase_currency=(r["currency"] or None) and r["currency"][:3].upper(),
                proxy=r["proxy"].strip().lower() in ("true", "1", "yes", "si", "sí", "proxy"),
                source="import")
        added += qty
        cards += 1
    db.commit()
    return {"rows": cards, "copies": added, "skipped": skipped, "pending_catalog": len(incomplete)}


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
