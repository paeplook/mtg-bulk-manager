from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import scryfall
from ..db import get_db
from ..models import Card, User
from ..security import get_current_user
from ..services import catalog
from .inventory import card_out

router = APIRouter(prefix="/api/v1/cards", tags=["cards"])


def _unavailable(exc: Exception):
    raise HTTPException(status_code=503, detail=f"No se pudo consultar Scryfall: {exc}")


@router.get("/autocomplete")
def autocomplete(q: str = Query(..., min_length=2), db: Session = Depends(get_db),
                 user: User = Depends(get_current_user)):
    try:
        return {"names": scryfall.autocomplete(q)}
    except scryfall.ScryfallError:
        names = db.scalars(select(Card.name).where(Card.name.ilike(f"%{q}%")).distinct().limit(20)).all()
        return {"names": names}


@router.get("/prints")
def prints(name: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Todas las ediciones de una carta por su nombre exacto (para elegir cuál tienes)."""
    try:
        data = scryfall.search(f'!"{name}"', unique="prints", order="released")
    except scryfall.ScryfallError as exc:
        local = db.scalars(select(Card).where(func.lower(Card.name) == name.lower())).all()
        if local:
            return {"cards": [card_out(c) for c in local]}
        _unavailable(exc)
    cards = data.get("data", [])
    catalog.upsert_cards(db, cards)
    db.commit()
    ids = [c["id"] for c in cards]
    rows = {c.id: c for c in db.scalars(select(Card).where(Card.id.in_(ids)))}
    return {"cards": [card_out(rows[i]) for i in ids if i in rows]}


@router.get("/lookup")
def lookup(set_code: str, number: str, lang: Optional[str] = None, db: Session = Depends(get_db),
           user: User = Depends(get_current_user)):
    """Busca una impresión exacta por código de edición y número de coleccionista (lo que lee el escáner)."""
    card = catalog.lookup_set_number(db, set_code, number, lang)
    if card is None:
        raise HTTPException(status_code=404, detail="No hay ninguna carta con esa edición y número.")
    return card_out(card)


@router.get("/named")
def named(name: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Búsqueda aproximada por nombre (para cuando el escáner solo lee el nombre)."""
    try:
        data = scryfall.card_named(name, fuzzy=True)
    except scryfall.ScryfallError as exc:
        _unavailable(exc)
    if not data:
        raise HTTPException(status_code=404, detail="No se encontró ninguna carta con ese nombre.")
    catalog.upsert_cards(db, [data])
    db.commit()
    return card_out(db.get(Card, data["id"]))


@router.get("/{card_id}/legalities")
def card_legalities(card_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """En qué formatos es legal la carta. Se guarda con la carta; si aún no la tiene, se pide a Scryfall."""
    card = db.get(Card, card_id)
    if card is None or card.legalities is None:
        try:
            data = scryfall.card_by_id(card_id)
        except scryfall.ScryfallError as exc:
            _unavailable(exc)
        if not data:
            raise HTTPException(status_code=404, detail="Carta no encontrada.")
        catalog.upsert_cards(db, [data])
        db.commit()
        # La sesión no caduca los objetos al hacer commit: devolver lo que llegó de Scryfall,
        # no la copia en memoria de la carta (que seguiría sin legalidades).
        return data.get("legalities") or {}
    return card.legalities or {}


@router.get("/{card_id}/translation")
def card_translation(card_id: str, lang: str = Query("es", pattern="^[a-z]{2,3}$"),
                     db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Nombre, tipo y texto de la carta en otro idioma (por defecto, español)."""
    card = catalog.get_or_fetch(db, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Carta no encontrada.")
    try:
        data = catalog.translation(card, lang)
    except scryfall.ScryfallError as exc:
        _unavailable(exc)
    if data is None:
        raise HTTPException(status_code=404, detail="Esta carta no está impresa en ese idioma.")
    return data


@router.get("/{card_id}")
def get_card(card_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    card = catalog.get_or_fetch(db, card_id)
    if card is None:
        raise HTTPException(status_code=404, detail="Carta no encontrada.")
    return card_out(card)
