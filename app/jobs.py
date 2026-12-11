"""Tareas en segundo plano: completar el catálogo con Scryfall y actualizar precios."""
import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from . import config
from .db import session_scope

log = logging.getLogger("mtg.jobs")
scheduler = BackgroundScheduler(timezone="UTC")


def complete_catalog() -> None:
    from .services.catalog import complete_pending

    try:
        with session_scope() as db:
            done, pending = complete_pending(db)
    except Exception:
        log.exception("Error completando el catálogo con Scryfall")
        return
    if done or pending > 0:
        log.info("Catálogo: %s cartas completadas con Scryfall, %s pendientes", done, pending)


def update_prices() -> None:
    from .services.catalog import refresh_prices

    with session_scope() as db:
        n = refresh_prices(db)
    log.info("Precios actualizados: %s cartas", n)


def complete_catalog_soon(seconds: int = 1) -> None:
    """Lanza ya una pasada de completado (p. ej. justo después de importar un CSV)."""
    if scheduler.running:
        scheduler.add_job(complete_catalog, "date",
                          run_date=datetime.now(timezone.utc) + timedelta(seconds=seconds),
                          id="complete_now", replace_existing=True)


def start() -> None:
    scheduler.add_job(update_prices, "cron", hour=config.PRICE_UPDATE_HOUR, minute=0, id="prices",
                      replace_existing=True)
    scheduler.add_job(complete_catalog, "interval", minutes=30, id="complete", replace_existing=True,
                      next_run_time=datetime.now(timezone.utc) + timedelta(seconds=20))
    scheduler.start()


def stop() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)
