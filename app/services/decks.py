"""Listas de mazo: leer una decklist en texto y compararla con la colección."""
import re
from collections import defaultdict
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import scryfall
from ..models import Card, Decklist, InventoryItem, Location
from . import catalog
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


# Orden de las secciones en la vista del mazo. Una tierra artefacto cuenta como tierra.
CATEGORIES = ["Commander", "Creature", "Planeswalker", "Battle", "Instant", "Sorcery", "Artifact",
              "Enchantment", "Land", "Other", "Sideboard"]


def category(board: str, type_line: Optional[str]) -> str:
    if board == "commander":
        return "Commander"
    if board == "side":
        return "Sideboard"
    front = (type_line or "").split(" // ")[0]
    if "Land" in front:
        return "Land"
    for cat in CATEGORIES[1:8]:
        if cat in front:
            return cat
    return "Other"


def _resolve_cards(db: Session, deck: Decklist, owned: dict[str, list]) -> dict[int, Card]:
    """Une cada línea del mazo con una carta del catálogo (para imagen, tipo y precio).
    Orden: una copia tuya, el catálogo local y, si no está, Scryfall por nombre."""
    def pick(cards: list[Card], set_code: Optional[str]) -> Optional[Card]:
        cards = [c for c in cards if c is not None]
        if set_code:
            same = [c for c in cards if c.set_code == set_code]
            cards = same or cards
        cards.sort(key=lambda c: (not c.complete, c.image_normal is None))
        return cards[0] if cards else None

    resolved: dict[int, Card] = {}
    pending = []
    for e in deck.cards:
        card = pick([c for _, c, _ in owned.get(e.card_name.strip().lower(), [])], e.set_code)
        if card is not None and card.complete:
            resolved[e.id] = card
        else:
            pending.append(e)
    if not pending:
        return resolved

    def local(entries):
        keys = sorted({k for e in entries for k in _name_keys(e.card_name)})
        front = func.lower(func.split_part(Card.name, " // ", 1))
        found: dict[str, list[Card]] = defaultdict(list)
        for c in db.scalars(select(Card).where(or_(func.lower(Card.name).in_(keys), front.in_(keys)))):
            for k in _name_keys(c.name):
                found[k].append(c)
        return found

    found = local(pending)
    fetch = []
    for e in pending:
        card = pick(found.get(e.card_name.strip().lower(), []), e.set_code)
        if card is not None and card.complete:
            resolved[e.id] = card
        else:
            fetch.append(e)
    if fetch:
        ids = [{"name": e.card_name.split(" // ")[0], **({"set": e.set_code} if e.set_code else {})} for e in fetch]
        try:
            data = scryfall.collection(ids)
            missing = [e for e in fetch if not any(
                e.card_name.strip().lower() in _name_keys(d.get("name", "")) for d in data)]
            if missing:  # quizá la edición no coincide: probar solo con el nombre
                data += scryfall.collection([{"name": e.card_name.split(" // ")[0]} for e in missing])
            catalog.upsert_cards(db, data)
            db.commit()
            found = local(fetch)
        except scryfall.ScryfallError:
            pass
        for e in fetch:
            card = pick(found.get(e.card_name.strip().lower(), []), e.set_code) or \
                pick([c for _, c, _ in owned.get(e.card_name.strip().lower(), [])], e.set_code)
            if card is not None:
                resolved[e.id] = card
    return resolved


def check(db: Session, user_id: int, deck: Decklist) -> dict:
    """Para cada carta de la lista: cuántas hay en el mazo, cuántas libres y dónde, cuántas en otros mazos."""
    rows = _copies_by_name(db, user_id, [c.card_name for c in deck.cards])
    by_name: dict[str, list] = defaultdict(list)
    for item, card, loc in rows:
        for key in _name_keys(card.name):
            by_name[key].append((item, card, loc))

    cards = _resolve_cards(db, deck, by_name)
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
        card = cards.get(entry.id)
        result.append({"card_name": entry.card_name, "board": entry.board, "needed": entry.quantity,
                       "in_deck": in_deck, "free": free, "in_other_decks": in_other_decks,
                       "missing": missing,
                       "card_id": card.id if card else None,
                       "image": card.image_small if card else None,
                       "image_normal": card.image_normal if card else None,
                       "type_line": card.type_line if card else None,
                       "mana_cost": card.mana_cost if card else None,
                       "cmc": float(card.cmc) if card and card.cmc is not None else None,
                       "price_eur": float(card.price_eur) if card and card.price_eur is not None else None,
                       "category": category(entry.board, card.type_line if card else None),
                       "places": sorted(places, key=lambda p: ("here", "free", "other_deck").index(p["status"]))})
    return {"deck_id": deck.id, "name": deck.name, "location_id": deck.location_id, "cards": result,
            "missing_total": missing_total, "categories": CATEGORIES,
            "total_cards": sum(c["needed"] for c in result),
            "value_eur": round(sum((c["price_eur"] or 0) * c["needed"] for c in result), 2)}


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
