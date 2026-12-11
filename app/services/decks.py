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
    r"(?:\s+\(([A-Za-z0-9]{2,6})\)(?:\s+([A-Za-z0-9\-★]+))?)?"  # (EDICIÓN) y número opcionales
    r"(?:\s+\*([A-Z])\*)?\s*$"                   # marca de foil *F* / etched *E*
)
_HEADERS = {
    "commander": "commander", "comandante": "commander",
    "sideboard": "side", "banquillo": "side", "maybeboard": "side",
    "deck": "main", "mainboard": "main", "main": "main", "mazo": "main", "companion": "side",
}


def parse_lines(text: str) -> list[dict]:
    """Cada línea tal cual (sin juntar), con edición, número y acabado si vienen."""
    board = "main"
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            # En Manabox el comandante va solo arriba y una línea en blanco lo separa del resto.
            if board == "commander":
                board = "main"
            continue
        # Manabox exporta las secciones como "// COMMANDER", "// SIDEBOARD"...
        header = line.lstrip("/#").rstrip(":").strip().lower()
        if header in _HEADERS and (line.startswith(("//", "#")) or not _LINE.match(line)):
            board = _HEADERS[header]
            continue
        if line.startswith(("//", "#")):
            continue
        m = _LINE.match(line)
        if not m:
            continue
        mark = m.group(5)
        out.append({"card_name": m.group(2).strip(), "quantity": int(m.group(1)),
                    "board": "side" if line.upper().startswith("SB:") else board,
                    "set_code": m.group(3).lower() if m.group(3) else None,
                    "number": m.group(4),
                    "finish": {"F": "foil", "E": "etched"}.get(mark, "nonfoil")})
    return out


def parse_decklist(text: str) -> list[dict]:
    """Admite formatos de Manabox/Arena/Moxfield/MTGO: '1 Sol Ring', '1x Sol Ring (C21) 263 *F*', secciones."""
    merged: dict[tuple[str, str], dict] = {}
    for line in parse_lines(text):
        key = (line["card_name"].lower(), line["board"])
        if key in merged:
            merged[key]["quantity"] += line["quantity"]
        else:
            merged[key] = {"card_name": line["card_name"], "quantity": line["quantity"],
                           "board": line["board"], "set_code": line["set_code"]}
    return list(merged.values())


def add_to_collection(db: Session, user_id: int, text: str, location_id: int) -> dict:
    """Mete en la colección, en la ubicación del mazo, las cartas de la decklist con su edición,
    número y foil exactos. Si la ubicación ya tiene copias de una carta, solo añade las que falten
    (subir dos veces la misma lista no duplica nada)."""
    lines = parse_lines(text)
    if not lines:
        return {"added": 0, "not_found": []}

    # 1) Impresión exacta por edición + número: catálogo local y, si falta, Scryfall en lotes de 75.
    def by_print():
        pairs = {(l["set_code"], l["number"]) for l in lines if l["set_code"] and l["number"]}
        if not pairs:
            return {}
        rows = db.scalars(select(Card).where(Card.set_code.in_({p[0] for p in pairs}),
                                             Card.collector_number.in_({p[1] for p in pairs}))).all()
        return {(c.set_code, c.collector_number): c for c in rows if (c.set_code, c.collector_number) in pairs}

    printed = by_print()
    wanted = list({(l["set_code"], l["number"]) for l in lines
                   if l["set_code"] and l["number"] and (l["set_code"], l["number"]) not in printed})
    if wanted:
        try:
            catalog.upsert_cards(db, scryfall.collection([{"set": s, "collector_number": n} for s, n in wanted]))
            db.flush()
            printed = by_print()
        except scryfall.ScryfallError:
            pass

    # 2) Lo que no tenga edición/número válido: por nombre (catálogo local o Scryfall).
    by_name: dict[str, Card] = {}
    names = sorted({l["card_name"] for l in lines if (l["set_code"], l["number"]) not in printed})
    if names:
        def local():
            keys = sorted({k for n in names for k in _name_keys(n)})
            front = func.lower(func.split_part(Card.name, " // ", 1))
            found = {}
            for c in db.scalars(select(Card).where(or_(func.lower(Card.name).in_(keys), front.in_(keys)))
                                .order_by(Card.complete.desc())):
                for k in _name_keys(c.name):
                    found.setdefault(k, c)
            return found
        by_name = local()
        missing = [n for n in names if n.lower() not in by_name]
        if missing:
            try:
                catalog.upsert_cards(db, scryfall.collection([{"name": n.split(" // ")[0]} for n in missing]))
                db.flush()
                by_name = local()
            except scryfall.ScryfallError:
                pass

    # 3) Sumar a la ubicación lo que falte de cada impresión.
    wanted_qty: dict[tuple[str, str], int] = defaultdict(int)
    not_found = []
    for l in lines:
        card = printed.get((l["set_code"], l["number"])) or by_name.get(l["card_name"].lower())
        if card is None:
            not_found.append(l["card_name"])
            continue
        wanted_qty[(card.id, l["finish"])] += l["quantity"]
    present: dict[tuple[str, str], int] = defaultdict(int)
    for item in db.scalars(select(InventoryItem).where(InventoryItem.user_id == user_id,
                                                       InventoryItem.location_id == location_id)):
        present[(item.card_id, item.finish)] += item.quantity
    added = 0
    for (card_id, finish), qty in wanted_qty.items():
        extra = qty - present.get((card_id, finish), 0)
        if extra > 0:
            inv.add(db, user_id, card_id, location_id, extra, finish=finish, source="decklist")
            added += extra
    return {"added": added, "not_found": sorted(set(not_found))}


def _name_keys(name: str) -> set[str]:
    n = name.strip().lower()
    keys = {n}
    if " // " in n:
        keys.add(n.split(" // ")[0])
    return keys


def commander_covers(db: Session, decks: list[Decklist]) -> dict[int, dict]:
    """Portada de cada mazo: imagen y colores de su comandante (o de la primera carta si no tiene)."""
    lead = {}
    for d in decks:
        cmd = [c for c in d.cards if c.board == "commander"] or list(d.cards[:1])
        if cmd:
            lead[d.id] = cmd
    keys = sorted({k for cs in lead.values() for c in cs for k in _name_keys(c.card_name)})
    if not keys:
        return {}
    front = func.lower(func.split_part(Card.name, " // ", 1))
    found: dict[str, Card] = {}
    for c in db.scalars(select(Card).where(or_(func.lower(Card.name).in_(keys), front.in_(keys)))):
        for k in _name_keys(c.name):
            best = found.get(k)
            if best is None or (best.image_normal is None and c.image_normal):
                found[k] = c
    out = {}
    for deck_id, cmds in lead.items():
        cards = [found.get(c.card_name.strip().lower()) for c in cmds]
        cards = [c for c in cards if c is not None]
        colors = sorted({x for c in cards for x in (c.color_identity or [])}, key="WUBRG".find)
        out[deck_id] = {"commander": " / ".join(c.card_name for c in cmds),
                        "image": next((c.image_normal for c in cards if c.image_normal), None),
                        "colors": colors}
    return out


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
