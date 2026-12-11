from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db
from ..models import Decklist, DecklistCard, Location, User
from ..security import get_current_user
from ..services import decks as deck_svc
from ..services import inventory as inv

router = APIRouter(prefix="/api/v1/decks", tags=["decks"])


class DeckIn(BaseModel):
    name: str
    decklist: str = ""
    location_id: Optional[int] = None  # ubicación física del mazo (si ya existe)
    create_location: bool = True  # crear la ubicación del mazo dentro de 'Mazos' si no se indica
    add_to_collection: bool = False  # meter en la colección (en la ubicación del mazo) las cartas de la lista


class DeckPatch(BaseModel):
    name: Optional[str] = None
    decklist: Optional[str] = None
    location_id: Optional[int] = None


class PullIn(BaseModel):
    source_location_ids: Optional[list[int]] = None
    allow_other_decks: bool = False


def _get(db: Session, user_id: int, deck_id: int) -> Decklist:
    deck = db.get(Decklist, deck_id)
    if deck is None or deck.user_id != user_id:
        raise HTTPException(status_code=404, detail="Mazo no encontrado.")
    return deck


def _set_cards(deck: Decklist, text: str) -> None:
    deck.cards.clear()
    for c in deck_svc.parse_decklist(text):
        deck.cards.append(DecklistCard(**c))


def _deck_out(deck: Decklist) -> dict:
    return {"id": deck.id, "name": deck.name, "location_id": deck.location_id,
            "cards": sum(c.quantity for c in deck.cards),
            "decklist": "\n".join(
                f"{c.quantity} {c.card_name}" + (f" ({c.set_code.upper()})" if c.set_code else "")
                for c in deck.cards)}


@router.get("")
def list_decks(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    decks = db.scalars(select(Decklist).where(Decklist.user_id == user.id).order_by(Decklist.name)).all()
    covers = deck_svc.commander_covers(db, decks)
    out = []
    for d in decks:
        item = _deck_out(d)
        item.pop("decklist")
        item.update(covers.get(d.id, {"commander": None, "image": None, "colors": []}))
        out.append(item)
    return out


@router.post("")
def create_deck(data: DeckIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    name = data.name.strip()[:100]
    if not name:
        raise HTTPException(status_code=400, detail="Pon un nombre al mazo.")
    location_id = data.location_id
    if location_id:
        inv.get_location(db, user.id, location_id)
    elif data.create_location:
        parent = db.scalar(select(Location).where(Location.user_id == user.id, Location.name == "Mazos",
                                                  Location.parent_id.is_(None)))
        existing = db.scalar(select(Location).where(Location.user_id == user.id, Location.name == name,
                                                    Location.parent_id == (parent.id if parent else None)))
        loc = existing or Location(user_id=user.id, name=name, kind="deck", parent_id=parent.id if parent else None)
        if existing is None:
            db.add(loc)
            db.flush()
        location_id = loc.id
    # Subir otra vez un mazo con el mismo nombre actualiza su lista en vez de duplicarlo.
    deck = db.scalar(select(Decklist).where(Decklist.user_id == user.id, Decklist.name == name))
    if deck is None:
        deck = Decklist(user_id=user.id, name=name, location_id=location_id)
        db.add(deck)
    elif location_id:
        deck.location_id = location_id
    location_id = deck.location_id
    _set_cards(deck, data.decklist)
    db.flush()
    out = _deck_out(deck)
    if data.add_to_collection:
        if not location_id:
            raise HTTPException(status_code=400, detail="Para añadir las cartas a la colección el mazo necesita ubicación.")
        out["collection"] = deck_svc.add_to_collection(db, user.id, data.decklist, location_id)
    db.commit()
    return out


@router.get("/{deck_id}")
def get_deck(deck_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _deck_out(_get(db, user.id, deck_id))


@router.patch("/{deck_id}")
def update_deck(deck_id: int, data: DeckPatch, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    deck = _get(db, user.id, deck_id)
    if data.name:
        deck.name = data.name.strip()[:100]
    if data.decklist is not None:
        _set_cards(deck, data.decklist)
    if data.location_id is not None:
        if data.location_id == 0:
            deck.location_id = None
        else:
            inv.get_location(db, user.id, data.location_id)
            deck.location_id = data.location_id
    db.commit()
    return _deck_out(deck)


@router.delete("/{deck_id}")
def delete_deck(deck_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Borra la lista. Las cartas físicas y la ubicación del mazo no se tocan."""
    db.delete(_get(db, user.id, deck_id))
    db.commit()
    return {"ok": True}


@router.get("/{deck_id}/check")
def check_deck(deck_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return deck_svc.check(db, user.id, _get(db, user.id, deck_id))


@router.post("/{deck_id}/pull")
def pull(deck_id: int, data: PullIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    deck = _get(db, user.id, deck_id)
    if data.source_location_ids:
        for lid in data.source_location_ids:
            inv.get_location(db, user.id, lid)
    try:
        result = deck_svc.pull_into_deck(db, user.id, deck, data.source_location_ids, data.allow_other_decks)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    inv.safe_commit(db)
    return result
