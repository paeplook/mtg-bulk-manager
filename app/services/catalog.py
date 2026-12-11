"""Catálogo local de cartas (tabla `cards`) alimentado desde Scryfall."""
import logging
import threading
from collections import OrderedDict
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .. import scryfall
from ..models import Card, PriceHistory

log = logging.getLogger(__name__)


def _price(value) -> Optional[float]:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _back_image(data: dict, size: str) -> Optional[str]:
    """Imagen de la cara de atrás, solo en cartas de dos caras de verdad (cada cara con su imagen)."""
    faces = data.get("card_faces") or []
    if data.get("image_uris") or len(faces) < 2:
        return None
    return (faces[1].get("image_uris") or {}).get(size)


def card_values(data: dict) -> dict:
    """Convierte un objeto carta de Scryfall en columnas de `cards`."""
    faces = data.get("card_faces") or []
    images = data.get("image_uris") or (faces[0].get("image_uris") if faces and faces[0].get("image_uris") else {}) or {}
    colors = data.get("colors")
    if colors is None and faces:
        colors = sorted({c for f in faces for c in (f.get("colors") or [])})
    mana_cost = data.get("mana_cost")
    if mana_cost is None and faces:
        mana_cost = " // ".join(f.get("mana_cost", "") for f in faces)
    type_line = data.get("type_line") or (" // ".join(f.get("type_line", "") for f in faces) if faces else None)
    prices = data.get("prices") or {}
    return {
        "id": data["id"],
        "oracle_id": data.get("oracle_id") or (faces[0].get("oracle_id") if faces else None),
        "name": data.get("name", "?"),
        "printed_name": data.get("printed_name"),
        "lang": data.get("lang"),
        "set_code": data.get("set", ""),
        "set_name": data.get("set_name"),
        "collector_number": data.get("collector_number", ""),
        "rarity": data.get("rarity"),
        "colors": colors or [],
        "color_identity": data.get("color_identity") or [],
        "type_line": type_line,
        "mana_cost": mana_cost,
        "cmc": data.get("cmc"),
        "image_small": images.get("small"),
        "image_normal": images.get("normal"),
        "image_back": _back_image(data, "normal"),
        "legalities": data.get("legalities") or None,
        "price_eur": _price(prices.get("eur")),
        "price_eur_foil": _price(prices.get("eur_foil")),
        "price_usd": _price(prices.get("usd")),
        "prices_updated_at": datetime.now(timezone.utc),
        "complete": True,
        "updated_at": datetime.now(timezone.utc),
    }


def upsert_cards(db: Session, cards: list[dict]) -> None:
    """Inserta o actualiza cartas de Scryfall y guarda el precio del día."""
    if not cards:
        return
    rows = [card_values(c) for c in cards if c.get("id")]
    for chunk in scryfall.chunked(rows, 500):
        stmt = insert(Card).values(chunk)
        update_cols = {c: stmt.excluded[c] for c in chunk[0] if c != "id"}
        db.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=update_cols))
        today = date.today()
        hist = [
            {"card_id": r["id"], "day": today, "eur": r["price_eur"], "eur_foil": r["price_eur_foil"], "usd": r["price_usd"]}
            for r in chunk
        ]
        hstmt = insert(PriceHistory).values(hist)
        db.execute(
            hstmt.on_conflict_do_update(
                index_elements=["card_id", "day"],
                set_={"eur": hstmt.excluded.eur, "eur_foil": hstmt.excluded.eur_foil, "usd": hstmt.excluded.usd},
            )
        )


def ensure_placeholder(db: Session, card_id: str, name: str, set_code: str, set_name: str,
                       number: str, rarity: Optional[str]) -> None:
    """Crea una carta mínima (datos del CSV) si Scryfall no está disponible; se completa más tarde."""
    stmt = insert(Card).values(
        id=card_id, name=name or "?", set_code=(set_code or "").lower(), set_name=set_name,
        collector_number=number or "", rarity=rarity, complete=False,
    )
    db.execute(stmt.on_conflict_do_nothing(index_elements=["id"]))


def _fetch_into_catalog(db: Session, ids: list[str]) -> set[str]:
    """Pide a Scryfall las cartas en lotes de 75. Un lote que falla no tumba los demás.
    Devuelve los ids que siguen sin datos."""
    missing = set(ids)
    for chunk in scryfall.chunked(ids, 75):
        try:
            found = scryfall.collection([{"id": i} for i in chunk])
        except scryfall.ScryfallError as exc:
            log.warning("Scryfall falló en un lote de %s cartas: %s", len(chunk), exc)
            continue
        upsert_cards(db, found)
        db.commit()
        missing -= {c["id"] for c in found}
    return missing


def ensure_cards(db: Session, card_ids: list[str]) -> set[str]:
    """Se asegura de que las cartas existen en el catálogo. Devuelve las que siguen sin datos completos."""
    ids = list(dict.fromkeys(i for i in card_ids if i))
    if not ids:
        return set()
    known = set(db.scalars(select(Card.id).where(Card.id.in_(ids), Card.complete.is_(True))))
    missing = [i for i in ids if i not in known]
    return _fetch_into_catalog(db, missing) if missing else set()


_complete_lock = threading.Lock()


def complete_pending(db: Session) -> tuple[int, int]:
    """Completa con Scryfall las cartas que solo tienen los datos del CSV (imagen, tipo, colores, precio).
    Devuelve (completadas, pendientes)."""
    if not _complete_lock.acquire(blocking=False):
        return 0, -1  # ya hay otra pasada en marcha
    try:
        ids = list(db.scalars(select(Card.id).where(Card.complete.is_(False))))
        if not ids:
            return 0, 0
        missing = _fetch_into_catalog(db, ids)
        return len(ids) - len(missing), len(missing)
    finally:
        _complete_lock.release()


def get_or_fetch(db: Session, card_id: str) -> Optional[Card]:
    card = db.get(Card, card_id)
    if card is not None and card.complete:
        return card
    try:
        data = scryfall.card_by_id(card_id)
    except scryfall.ScryfallError:
        return card
    if data:
        upsert_cards(db, [data])
        db.commit()
        return db.get(Card, card_id)
    return card


def lookup_set_number(db: Session, set_code: str, number: str, lang: Optional[str] = None) -> Optional[Card]:
    set_code = set_code.lower().strip()
    number = number.strip().lstrip("0") or "0"
    q = select(Card).where(Card.set_code == set_code, Card.collector_number.in_([number, number.zfill(3)]))
    if lang:
        q = q.where(Card.lang == lang)
    card = db.scalars(q).first()
    if card is not None:
        return card
    try:
        data = scryfall.card_by_set_number(set_code, number, lang)
    except scryfall.ScryfallError:
        return None
    if data:
        upsert_cards(db, [data])
        db.commit()
        return db.get(Card, data["id"])
    return None


_translations: "OrderedDict[tuple[str, str], Optional[dict]]" = OrderedDict()
_TRANSLATIONS_MAX = 5000


def _translation_from(data: dict) -> dict:
    faces = data.get("card_faces") or []
    def pick(key):
        if data.get(key):
            return data[key]
        vals = [f.get(key) or "" for f in faces]
        return " // ".join(v for v in vals if v) if key != "printed_text" else "\n\n".join(v for v in vals if v)
    images = data.get("image_uris") or (faces[0].get("image_uris") if faces and faces[0].get("image_uris") else {}) or {}
    return {
        "lang": data.get("lang"),
        "name": pick("printed_name") or data.get("name"),
        "type_line": pick("printed_type_line") or data.get("type_line"),
        "text": pick("printed_text") or None,
        "image_normal": images.get("normal"),
        "image_large": images.get("large"),
        "image_back_large": _back_image(data, "large"),
        "set_code": data.get("set"),
        "set_name": data.get("set_name"),
        "collector_number": data.get("collector_number"),
    }


def translation(card: Card, lang: str = "es") -> Optional[dict]:
    """Texto impreso de la carta en otro idioma (nombre, tipo, texto e imagen), si Scryfall lo tiene.
    Primero la misma edición; si no se imprimió en ese idioma, la impresión más reciente que sí."""
    key = (card.oracle_id or card.id, lang)
    if key in _translations:
        _translations.move_to_end(key)
        return _translations[key]
    data = None
    if card.set_code and card.collector_number:
        data = scryfall.card_by_set_number(card.set_code, card.collector_number, lang)
        if data and data.get("lang") != lang:
            data = None
    if data is None and card.oracle_id:
        res = scryfall.search(f"oracleid:{card.oracle_id} lang:{lang}", unique="prints", order="released")
        found = [c for c in res.get("data", []) if c.get("lang") == lang]
        data = found[0] if found else None
    result = _translation_from(data) if data else None
    _translations[key] = result
    if len(_translations) > _TRANSLATIONS_MAX:
        _translations.popitem(last=False)
    return result


def refresh_prices(db: Session) -> int:
    """Actualiza los precios de todas las cartas que alguien tiene en su inventario."""
    from ..models import InventoryItem

    ids = list(db.scalars(select(InventoryItem.card_id).distinct()))
    updated = 0
    for chunk in scryfall.chunked(ids, 75):
        try:
            found = scryfall.collection([{"id": i} for i in chunk])
        except scryfall.ScryfallError as exc:
            log.warning("Actualización de precios interrumpida: %s", exc)
            break
        upsert_cards(db, found)
        db.commit()
        updated += len(found)
    return updated
