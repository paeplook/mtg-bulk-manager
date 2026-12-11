"""Punto de entrada: `uvicorn main:app`."""
import logging

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app import config, jobs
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


@app.on_event("startup")
def startup() -> None:
    if config.RUN_MIGRATIONS:
        run_migrations()
    jobs.start()


@app.on_event("shutdown")
def shutdown() -> None:
    jobs.stop()


@app.get("/health", include_in_schema=False)
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}
