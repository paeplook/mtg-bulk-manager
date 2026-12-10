from sqlalchemy.orm import Session

from ..models import Location

DEFAULT_LOCATIONS = [("Bulk", "bulk"), ("Álbum", "binder"), ("Tierras", "box"), ("Mazos", "other")]


def create_default_locations(db: Session, user_id: int) -> None:
    """Ubicaciones iniciales de una cuenta nueva. Los mazos se crean como hijos de 'Mazos'."""
    for name, kind in DEFAULT_LOCATIONS:
        db.add(Location(user_id=user_id, name=name, kind=kind))
    db.commit()
