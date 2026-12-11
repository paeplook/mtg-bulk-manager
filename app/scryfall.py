"""Cliente de la API de Scryfall respetando sus normas.

https://scryfall.com/docs/api/rate-limits
- Cabeceras User-Agent y Accept obligatorias.
- 10 peticiones/s en general; 2 peticiones/s en /cards/search, /cards/named,
  /cards/random y /cards/collection.
- No ignorar los 429: si llega uno, se espera 30 s.
"""
import logging
import threading
import time
from typing import Iterable, Optional
from urllib.parse import quote

import requests

from . import config

log = logging.getLogger(__name__)

BASE = "https://api.scryfall.com"
HEADERS = {"User-Agent": "MTGCollectionSuite/2.0", "Accept": "application/json"}
SLOW_PREFIXES = ("/cards/search", "/cards/named", "/cards/random", "/cards/collection", "/cards/autocomplete")


class ScryfallError(Exception):
    pass


class _Client:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self._lock = threading.Lock()
        self._next_fast = 0.0
        self._next_slow = 0.0
        self._blocked_until = 0.0

    def _wait(self, path: str) -> None:
        slow = path.startswith(SLOW_PREFIXES)
        with self._lock:
            now = time.monotonic()
            start = max(now, self._blocked_until, self._next_slow if slow else self._next_fast)
            if slow:
                self._next_slow = start + 0.5
            self._next_fast = max(self._next_fast, start) + 0.1
        delay = start - time.monotonic()
        if delay > 0:
            time.sleep(delay)

    def request(self, method: str, path: str, **kwargs) -> Optional[dict]:
        if not config.SCRYFALL_ENABLED:
            raise ScryfallError("Scryfall desactivado")
        self._wait(path)
        try:
            res = self.session.request(method, BASE + path, timeout=20, **kwargs)
        except requests.RequestException as exc:
            raise ScryfallError(str(exc)) from exc
        if res.status_code == 429:
            with self._lock:
                self._blocked_until = time.monotonic() + 30
            raise ScryfallError("Scryfall pide esperar (429)")
        if res.status_code == 404:
            return None
        if res.status_code >= 400:
            raise ScryfallError(f"Scryfall respondió {res.status_code}")
        return res.json()


client = _Client()


def card_by_id(card_id: str) -> Optional[dict]:
    return client.request("GET", f"/cards/{quote(card_id)}")


def card_by_set_number(set_code: str, number: str, lang: Optional[str] = None) -> Optional[dict]:
    path = f"/cards/{quote(set_code.lower())}/{quote(number)}"
    if lang and lang != "en":
        path += f"/{quote(lang)}"
    return client.request("GET", path)


def card_named(name: str, fuzzy: bool = True, set_code: Optional[str] = None) -> Optional[dict]:
    params = {"fuzzy" if fuzzy else "exact": name}
    if set_code:
        params["set"] = set_code
    return client.request("GET", "/cards/named", params=params)


def search(query: str, unique: str = "cards", order: str = "name", page: int = 1) -> dict:
    data = client.request("GET", "/cards/search", params={"q": query, "unique": unique, "order": order, "page": page})
    return data or {"data": [], "has_more": False}


def autocomplete(query: str) -> list[str]:
    data = client.request("GET", "/cards/autocomplete", params={"q": query})
    return (data or {}).get("data", [])


def collection(identifiers: list[dict]) -> list[dict]:
    """Hasta 75 identificadores por petición."""
    out: list[dict] = []
    for i in range(0, len(identifiers), 75):
        chunk = identifiers[i : i + 75]
        data = client.request("POST", "/cards/collection", json={"identifiers": chunk})
        out.extend((data or {}).get("data", []))
    return out


_sets_cache: dict = {"at": 0.0, "data": {}}


def sets() -> dict[str, dict]:
    """Todas las ediciones de Scryfall (nombre, icono, número de cartas), guardadas un día en memoria."""
    if _sets_cache["data"] and time.monotonic() - _sets_cache["at"] < 86400:
        return _sets_cache["data"]
    data = client.request("GET", "/sets") or {}
    out = {s["code"]: {"name": s.get("name"), "icon": s.get("icon_svg_uri"), "released": s.get("released_at"),
                       "card_count": s.get("printed_size") or s.get("card_count"), "type": s.get("set_type")}
           for s in data.get("data", [])}
    if out:
        _sets_cache.update(at=time.monotonic(), data=out)
    return out or _sets_cache["data"]


_icon_cache: dict[str, Optional[bytes]] = {}


def set_icon_svg(code: str) -> Optional[bytes]:
    """SVG del símbolo de una edición, guardado en memoria. Se sirve desde nuestra web para poder
    colorearlo con CSS (máscara) según la rareza sin depender de cabeceras CORS de otro dominio."""
    code = code.lower()
    if code in _icon_cache:
        return _icon_cache[code]
    url = (_sets_cache["data"].get(code) or {}).get("icon") or f"https://svgs.scryfall.io/sets/{quote(code)}.svg"
    if not url.startswith("https://svgs.scryfall.io/"):
        return None
    try:
        res = client.session.get(url, timeout=10, headers={"Accept": "image/svg+xml"})
        svg = res.content if res.status_code == 200 and b"<svg" in res.content[:500] else None
    except requests.RequestException:
        return None  # sin guardar: se reintenta en la próxima petición
    if len(_icon_cache) < 3000:
        _icon_cache[code] = svg
    return svg


def chunked(items: Iterable, size: int):
    batch = []
    for item in items:
        batch.append(item)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch
