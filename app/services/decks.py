"""Listas de mazo: leer una decklist en texto y compararla con la colección."""
import re
from collections import defaultdict
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import Card, Decklist, InventoryItem, Location
from . import inventory as inv

_LINE = re.compile(
    r"^(?:SB:\s*)?(\d+)\s*x?\s+(.+?)"          # cantidad y nombre
    r"(?:\s+\(([A-Za-z0-9]{2,6})\)(?:\s+[A-Za-z0-9\-★]+)?)?"  # (EDICIÓN) y número opcionales
    r"(?:\s+\*[A-Z]\*)?\s*$"                     # marca de foil *F* / *E*
)
_HEADERS = {
    "commander": "commander", "comandante": "commander",
    "sideboard": "side", "banquillo": "side", "maybeboard": "side",
    "deck": "main", "mainboard": "main", "main": "main", "mazo": "main", "companion": "side",
}


def parse_decklist(text: str) -> list[dict]:
    """Admite formatos de Arena/Moxfield/MTGO: '1 Sol Ring', '1x Sol Ring (C21) 263', cabeceras de sección."""
    board = "main"
    merged: dict[tuple[str, str], dict] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            # En Manabox el comandante va solo arriba y una línea en blanco lo separa del resto.
            if board == "commander":
                board = "main"
            continue
        # Manabox exporta las secciones como "// COMMANDER", "// SIDEBOARD"...
        header = line.lstrip("/#").rstrip(":").strip().lower()
        if line.startswith(("//", "#")) and header not in _HEADERS:
            continue
        if header in _HEADERS:
            board = _HEADERS[header]
            continue
        line_board = "side" if raw.strip().upper().startswith("SB:") else board
        m = _LINE.match(line)
        if not m:
            continue
        qty, name, set_code = int(m.group(1)), m.group(2).strip(), m.group(3)
        key = (name.lower(), line_board)
        if key in merged:
            merged[key]["quantity"] += qty
        else:
            merged[key] = {"card_name": name, "quantity": qty, "board": line_board,
                           "set_code": set_code.lower() if set_code else None}
    return list(merged.values())


def _name_keys(name: str) -> set[str]:
    n = name.strip().lower()
    keys = {n}
    if " // " in n:
        keys.add(n.split(" // ")[0])
    return keys


def _copies_by_name(db: Session, user_id: int, names: list[str]):
    lowered = sorted({k for n in names for k in _name_keys(n)})
    if not lowered:
        return []
    front = func.lower(func.split_part(Card.name, " // ", 1))
    return db.execute(
        select(InventoryItem, Card, Location)
        .join(Card, Card.id == InventoryItem.card_id)
        .join(Location, Location.id == InventoryItem.location_id)
        .where(InventoryItem.user_id == user_id, or_(func.lower(Card.name).in_(lowered), front.in_(lowered)))
    ).all()


def check(db: Session, user_id: int, deck: Decklist) -> dict:
    """Para cada carta de la lista: cuántas hay en el mazo, cuántas libres y dónde, cuántas en otros mazos."""
    rows = _copies_by_name(db, user_id, [c.card_name for c in deck.cards])
    by_name: dict[str, list] = defaultdict(list)
    for item, card, loc in rows:
        for key in _name_keys(card.name):
            by_name[key].append((item, card, loc))

    result, missing_total = [], 0
    for entry in deck.cards:
        copies = by_name.get(entry.card_name.strip().lower(), [])
        seen, places = set(), []
        in_deck = free = in_other_decks = 0
        for item, card, loc in copies:
            if item.id in seen:
                continue
            seen.add(item.id)
            if deck.location_id and loc.id == deck.location_id:
                in_deck += item.quantity
                status = "here"
            elif loc.kind == "deck":
                in_other_decks += item.quantity
                status = "other_deck"
            else:
                free += item.quantity
                status = "free"
            places.append({"location_id": loc.id, "location": loc.name, "kind": loc.kind, "status": status,
                           "quantity": item.quantity, "finish": item.finish, "set_code": card.set_code,
                           "card_id": card.id, "item_id": item.id})
        missing = max(0, entry.quantity - in_deck - free)
        missing_total += missing
        image = next((c.image_small for _, c, _ in copies if c.image_small), None)
        result.append({"card_name": entry.card_name, "board": entry.board, "needed": entry.quantity,
                       "in_deck": in_deck, "free": free, "in_other_decks": in_other_decks,
                       "missing": missing, "image": image,
                       "places": sorted(places, key=lambda p: ("here", "free", "other_deck").index(p["status"]))})
    return {"deck_id": deck.id, "name": deck.name, "location_id": deck.location_id, "cards": result,
            "missing_total": missing_total}


_KIND_ORDER = {"bulk": 0, "box": 1, "other": 2, "binder": 3, "deck": 9}


def pull_into_deck(db: Session, user_id: int, deck: Decklist, source_location_ids: Optional[list[int]] = None,
                   allow_other_decks: bool = False) -> dict:
    """Mueve a la ubicación del mazo las copias que faltan, cogiéndolas de las ubicaciones libres (o de las indicadas)."""
    if not deck.location_id:
        raise ValueError("El mazo no tiene ubicación física asignada.")
    rows = _copies_by_name(db, user_id, [c.card_name for c in deck.cards])
    by_name: dict[str, list] = defaultdict(list)
    for item, card, loc in rows:
        for key in _name_keys(card.name):
            by_name[key].append((item, loc))

    moved, still_missing = [], []
    for entry in deck.cards:
        copies = by_name.get(entry.card_name.strip().lower(), [])
        unique = {item.id: (item, loc) for item, loc in copies}.values()
        have = sum(i.quantity for i, l in unique if l.id == deck.location_id)
        need = entry.quantity - have
        if need <= 0:
            continue
        candidates = [(i, l) for i, l in unique if l.id != deck.location_id]
        if source_location_ids:
            candidates = [(i, l) for i, l in candidates if l.id in source_location_ids]
        elif not allow_other_decks:
            candidates = [(i, l) for i, l in candidates if l.kind != "deck"]
        candidates.sort(key=lambda x: (_KIND_ORDER.get(x[1].kind, 5), x[0].finish != "nonfoil"))
        for item, loc in candidates:
            if need <= 0:
                break
            take = min(need, item.quantity)
            inv.move(db, user_id, item, take, deck.location_id)
            moved.append({"card_name": entry.card_name, "quantity": take, "from": loc.name})
            need -= take
        if need > 0:
            still_missing.append({"card_name": entry.card_name, "quantity": need})
    return {"moved": moved, "missing": still_missing}
