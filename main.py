"""Punto de entrada: `uvicorn main:app`."""
import logging

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app import config
from app.db import engine, session_scope
from app.routers import auth, cards, decks, imports, inventory, locations, pages, scans

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mtg")

app = FastAPI(title="MTG Collection Suite", version="2.0")
app.mount("/static", StaticFiles(directory="static"), name="static")
for r in (auth, locations, inventory, cards, imports, decks, scans, pages):
    app.include_router(r.router)


def run_migrations() -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config("alembic.ini"), "head")


def update_prices() -> None:
    from app.services.catalog import refresh_prices

    with session_scope() as db:
        n = refresh_prices(db)
    log.info("Precios actualizados: %s cartas", n)


scheduler = BackgroundScheduler(timezone="UTC")


@app.on_event("startup")
def startup() -> None:
    if config.RUN_MIGRATIONS:
        run_migrations()
    scheduler.add_job(update_prices, "cron", hour=config.PRICE_UPDATE_HOUR, minute=0, id="prices",
                      replace_existing=True)
    scheduler.start()


@app.on_event("shutdown")
def shutdown() -> None:
    scheduler.shutdown(wait=False)


@app.get("/health", include_in_schema=False)
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}
