"""Modelo de datos.

- `cards`: catálogo compartido (copia local de los datos de Scryfall). Una fila por impresión.
- `users` / `auth_sessions`: cuentas y sesiones (web y dispositivos).
- `locations`: ubicaciones físicas de cada usuario (álbum, caja, bulk, mazo...), con jerarquía.
- `inventory`: cuántas copias tiene cada usuario de cada impresión, en cada ubicación.
- `inventory_events`: historial de altas, bajas y movimientos (base para deshacer y sincronizar el móvil).
- `decklists` / `decklist_cards`: listas de mazo para comparar con la colección.
- `price_history`: precio diario por carta.
"""
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


FINISHES = ("nonfoil", "foil", "etched")
CONDITIONS = ("mint", "near_mint", "excellent", "good", "light_played", "played", "poor")
LOCATION_KINDS = ("binder", "box", "bulk", "deck", "other")


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    theme: Mapped[str] = mapped_column(String(20), default="catalogo", server_default="catalogo")  # catalogo | taller
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(10), default="web")  # web | device
    name: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship()


class Card(Base):
    __tablename__ = "cards"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)  # Scryfall id
    oracle_id: Mapped[Optional[str]] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(300))
    printed_name: Mapped[Optional[str]] = mapped_column(String(300))
    lang: Mapped[Optional[str]] = mapped_column(String(5))
    set_code: Mapped[str] = mapped_column(String(10))
    set_name: Mapped[Optional[str]] = mapped_column(String(200))
    collector_number: Mapped[str] = mapped_column(String(20))
    rarity: Mapped[Optional[str]] = mapped_column(String(20))
    colors: Mapped[Optional[list[str]]] = mapped_column(ARRAY(String(1)))
    color_identity: Mapped[Optional[list[str]]] = mapped_column(ARRAY(String(1)))
    type_line: Mapped[Optional[str]] = mapped_column(String(300))
    mana_cost: Mapped[Optional[str]] = mapped_column(String(100))
    cmc: Mapped[Optional[float]] = mapped_column(Float)
    image_small: Mapped[Optional[str]] = mapped_column(Text)
    image_normal: Mapped[Optional[str]] = mapped_column(Text)
    image_back: Mapped[Optional[str]] = mapped_column(Text)  # cara de atrás (solo cartas de dos caras)
    legalities: Mapped[Optional[dict]] = mapped_column(JSONB)  # formato -> legal / not_legal / banned / restricted
    price_eur: Mapped[Optional[float]] = mapped_column(Numeric(10, 2))
    price_eur_foil: Mapped[Optional[float]] = mapped_column(Numeric(10, 2))
    price_usd: Mapped[Optional[float]] = mapped_column(Numeric(10, 2))
    prices_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    complete: Mapped[bool] = mapped_column(default=False)  # False = solo datos del CSV, falta Scryfall
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        Index("ix_cards_set_number", "set_code", "collector_number"),
        Index("ix_cards_lower_name", func.lower(name)),
    )


class Location(Base):
    __tablename__ = "locations"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("locations.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    kind: Mapped[str] = mapped_column(String(10), default="box")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "parent_id", "name", name="uq_location_name"),
        # En PostgreSQL los NULL no chocan en un UNIQUE: este índice evita nombres repetidos en la raíz.
        Index("uq_location_root_name", "user_id", "name", unique=True, postgresql_where=text("parent_id IS NULL")),
        CheckConstraint("kind in ('binder','box','bulk','deck','other')", name="ck_location_kind"),
    )


class InventoryItem(Base):
    __tablename__ = "inventory"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    card_id: Mapped[str] = mapped_column(ForeignKey("cards.id"), index=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id", ondelete="CASCADE"), index=True)
    finish: Mapped[str] = mapped_column(String(10), default="nonfoil")
    condition: Mapped[str] = mapped_column(String(20), default="near_mint")
    language: Mapped[str] = mapped_column(String(5), default="en")
    quantity: Mapped[int] = mapped_column(Integer)
    # Proxy: copia que no es original. Cuenta como carta física, pero su precio no suma al valor.
    proxy: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    purchase_price: Mapped[Optional[float]] = mapped_column(Numeric(10, 2))
    purchase_currency: Mapped[Optional[str]] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    card: Mapped[Card] = relationship()
    location: Mapped[Location] = relationship()

    __table_args__ = (
        UniqueConstraint(
            "user_id", "card_id", "finish", "condition", "language", "proxy", "location_id", name="uq_inventory_slot"
        ),
        CheckConstraint("quantity > 0", name="ck_inventory_quantity"),
        CheckConstraint("finish in ('nonfoil','foil','etched')", name="ck_inventory_finish"),
    )


class InventoryEvent(Base):
    __tablename__ = "inventory_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    card_id: Mapped[str] = mapped_column(ForeignKey("cards.id"))
    finish: Mapped[str] = mapped_column(String(10))
    condition: Mapped[str] = mapped_column(String(20))
    language: Mapped[str] = mapped_column(String(5))
    from_location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("locations.id", ondelete="SET NULL"))
    to_location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("locations.id", ondelete="SET NULL"))
    quantity: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(10))  # add | remove | move
    source: Mapped[str] = mapped_column(String(10), default="web")  # web | mobile | import
    client_event_id: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    __table_args__ = (
        UniqueConstraint("user_id", "client_event_id", name="uq_event_client_id"),
    )


class Decklist(Base):
    __tablename__ = "decklists"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("locations.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    cards: Mapped[list["DecklistCard"]] = relationship(
        cascade="all, delete-orphan", order_by="DecklistCard.id"
    )


class DecklistCard(Base):
    __tablename__ = "decklist_cards"

    id: Mapped[int] = mapped_column(primary_key=True)
    decklist_id: Mapped[int] = mapped_column(ForeignKey("decklists.id", ondelete="CASCADE"), index=True)
    card_name: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    board: Mapped[str] = mapped_column(String(10), default="main")  # main | side | commander
    set_code: Mapped[Optional[str]] = mapped_column(String(10))


class PriceHistory(Base):
    __tablename__ = "price_history"

    card_id: Mapped[str] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    eur: Mapped[Optional[float]] = mapped_column(Numeric(10, 2))
    eur_foil: Mapped[Optional[float]] = mapped_column(Numeric(10, 2))
    usd: Mapped[Optional[float]] = mapped_column(Numeric(10, 2))
