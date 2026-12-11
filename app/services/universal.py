"""Importador universal: reconoce CSV de otras apps (Manabox, Moxfield, Archidekt, Deckbox,
Dragon Shield, TCGplayer, Delver Lens, MTGGoldfish...) y decklists en texto (Arena, MTGO, Moxfield,
.dek de MTGO). Primero se previsualiza lo detectado; luego se importa con el mapeo confirmado."""
import csv
import unicodedata
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import scryfall
from ..models import Card, Location
from . import catalog
from . import decks as deck_svc
from . import inventory as inv

FIELDS = ["name", "quantity", "set_code", "set_name", "number", "scryfall_id", "foil", "condition",
          "language", "purchase_price", "currency", "proxy", "folder"]
FIELD_LABELS = {
    "name": "Nombre", "quantity": "Cantidad", "set_code": "Código de edición", "set_name": "Nombre de edición",
    "number": "Número", "scryfall_id": "Scryfall ID", "foil": "Foil / acabado", "condition": "Estado",
    "language": "Idioma", "purchase_price": "Precio de compra", "currency": "Moneda", "proxy": "Proxy",
    "folder": "Carpeta",
}

# Cabeceras conocidas (en minúsculas, sin signos). El orden marca la prioridad.
_ALIASES = {
    "name": ["name", "card name", "card", "english name", "product name", "cardname", "simple name", "nombre",
             "carta"],
    "quantity": ["quantity", "count", "qty", "quantityx", "total quantity", "amount", "copies", "have", "cantidad",
                 "copias"],
    "set_code": ["set code", "edition code", "setcode", "set id", "set_code", "expansion code", "codigo edicion",
                 "codigo de edicion"],
    "set_name": ["set name", "edition name", "expansion name", "set_name", "nombre edicion", "nombre de edicion"],
    "number": ["collector number", "card number", "collectors number", "collector s number", "number", "cn",
               "collector_number", "card no", "numero", "numero de coleccion"],
    "scryfall_id": ["scryfall id", "scryfall_id", "scryfallid", "scryfall uuid"],
    "foil": ["foil", "finish", "printing", "foil etched", "is foil", "is_foil", "foil quantity"],
    "condition": ["condition", "cond", "estado"],
    "language": ["language", "lang", "idioma"],
    "purchase_price": ["purchase price", "price bought", "my price", "price paid", "acquired price",
                       "purchase_price", "buy price", "precio compra", "precio de compra"],
    "currency": ["purchase price currency", "currency", "moneda"],
    "proxy": ["proxy", "is proxy"],
    "folder": ["folder name", "binder name", "folder", "binder", "container name", "list name", "location",
               "carpeta", "ubicacion"],
}
# Columnas que pueden ser código o nombre de edición según lo que traigan.
_AMBIGUOUS_SET = ["edition", "set", "expansion", "edicion", "coleccion"]

# Cabeceras que delatan de qué app viene el archivo.
_SIGNATURES = [
    ("Manabox", {"manabox id"}),
    ("Dragon Shield", {"folder name", "printing"}),
    ("TCGplayer", {"simple name"}),
    ("TCGplayer", {"tcgplayer id"}),
    ("Archidekt", {"edition code", "edition name"}),
    ("Delver Lens", {"quantityx"}),
    ("Delver Lens", {"edition code", "collector s number"}),
    ("Moxfield", {"tradelist count", "last modified"}),
    ("Moxfield", {"tradelist count", "alter"}),
    ("Deckbox", {"tradelist count", "my price"}),
    ("Deckbox", {"tradelist count", "card number"}),
    ("MTGGoldfish", {"card", "set id"}),
    ("MTGGoldfish", {"card", "expansion"}),
]

_LANGS = {"english": "en", "spanish": "es", "español": "es", "german": "de", "french": "fr", "italian": "it",
          "portuguese": "pt", "japanese": "ja", "korean": "ko", "russian": "ru", "chinese simplified": "zhs",
          "simplified chinese": "zhs", "chinese traditional": "zht", "traditional chinese": "zht",
          "phyrexian": "ph"}


def _norm(header: str) -> str:
    header = unicodedata.normalize("NFKD", header).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", header.lower().replace("’", "'").replace("'", " ")).strip()


def decode(content: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            text = content.decode(enc)
            if "\x00" not in text:
                return text
        except UnicodeDecodeError:
            continue
    return content.decode("latin-1")


# ---------------------------------------------------------------- detección

def _looks_like_csv(text: str) -> Optional[str]:
    lines = [l for l in text.splitlines() if l.strip()][:6]
    if lines and lines[0].lower().startswith("sep="):
        return lines[0][4:5] or ","
    if not lines:
        return None
    for delim in (",", ";", "\t", "|"):
        counts = [len(next(csv.reader([l], delimiter=delim))) for l in lines]
        if counts[0] >= 2 and all(c == counts[0] for c in counts[1:]) and counts[0] <= 80:
            header = [_norm(h) for h in next(csv.reader([lines[0]], delimiter=delim))]
            known = {a for names in _ALIASES.values() for a in names} | set(_AMBIGUOUS_SET)
            if any(h in known for h in header):
                return delim
    return None


def detect(content: bytes, filename: str = "") -> dict:
    text = decode(content)
    stripped = text.lstrip()
    if stripped.startswith("<?xml") or stripped.startswith("<Deck"):
        return {"kind": "dek", "text": text}
    delim = _looks_like_csv(text)
    if delim:
        return {"kind": "csv", "text": text, "delimiter": delim}
    return {"kind": "text", "text": text}


def _read_csv(text: str, delim: str) -> tuple[list[str], list[list[str]]]:
    lines = text.splitlines()
    if lines and lines[0].lower().startswith("sep="):
        lines = lines[1:]
    reader = csv.reader(lines, delimiter=delim)
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        return [], []
    return [h.strip() for h in rows[0]], rows[1:]


def _set_maps(db: Session) -> tuple[set[str], dict[str, str]]:
    """Códigos de edición conocidos y nombre de edición (en minúsculas) -> código."""
    codes: set[str] = set()
    names: dict[str, str] = {}
    try:
        for code, s in scryfall.sets().items():
            codes.add(code)
            if s.get("name"):
                names.setdefault(s["name"].lower(), code)
    except scryfall.ScryfallError:
        pass
    for code, name in db.execute(select(Card.set_code, Card.set_name).distinct()):
        if code:
            codes.add(code)
            if name:
                names.setdefault(name.lower(), code)
    return codes, names


def guess_mapping(headers: list[str], rows: list[list[str]], codes: set[str]) -> tuple[dict, str]:
    normed = [_norm(h) for h in headers]
    mapping: dict[str, Optional[int]] = {f: None for f in FIELDS}
    used: set[int] = set()
    for field in FIELDS:
        for alias in _ALIASES[field]:
            if alias in normed and normed.index(alias) not in used:
                mapping[field] = normed.index(alias)
                used.add(mapping[field])
                break
    # "Edition"/"Set"/"Expansion": código si casi todos los valores son códigos conocidos; si no, nombre.
    for alias in _AMBIGUOUS_SET:
        if alias in normed and normed.index(alias) not in used:
            idx = normed.index(alias)
            sample = [r[idx].strip().lower() for r in rows[:200] if idx < len(r) and r[idx].strip()]
            is_code = sample and sum(v in codes or re.fullmatch(r"[a-z0-9]{3,5}", v) is not None
                                     for v in sample) >= 0.8 * len(sample)
            target = "set_code" if is_code else "set_name"
            if mapping[target] is None:
                mapping[target] = idx
                used.add(idx)
    present = set(normed)
    source = next((name for name, sig in _SIGNATURES if sig <= present), "CSV")
    return mapping, source


# ---------------------------------------------------------------- filas normalizadas

def _num(value: str, default: Optional[float] = None) -> Optional[float]:
    v = (value or "").strip().replace("€", "").replace("$", "").replace(" ", "")
    if not v:
        return default
    if "," in v and "." not in v:
        v = v.replace(",", ".")
    try:
        return float(v)
    except ValueError:
        return default


def _finish(value: str) -> str:
    v = (value or "").strip().lower()
    if v in ("", "0", "false", "no", "normal", "nonfoil", "non-foil", "regular"):
        return "nonfoil"
    if "etch" in v:
        return "etched"
    return "foil"


def _lang(value: str) -> str:
    v = (value or "").strip().lower()
    if not v:
        return "en"
    return _LANGS.get(v, v)[:5]


def csv_rows(headers: list[str], rows: list[list[str]], mapping: dict, set_names: dict[str, str]) -> list[dict]:
    def get(r, field):
        idx = mapping.get(field)
        return r[idx].strip() if idx is not None and idx < len(r) else ""

    out = []
    for r in rows:
        name, sid = get(r, "name"), get(r, "scryfall_id")
        if not name and not sid:
            continue
        set_code = get(r, "set_code").lower()
        set_name = get(r, "set_name")
        if not set_code and set_name:
            set_code = set_names.get(set_name.lower(), "")
        qty = int(_num(get(r, "quantity"), 1) or 0)
        if qty <= 0:
            continue
        out.append({
            "name": name, "quantity": qty, "set_code": set_code, "set_name": set_name,
            "number": get(r, "number"), "scryfall_id": sid.lower(),
            "finish": _finish(get(r, "foil")), "condition": inv.normalize_condition(get(r, "condition")),
            "language": _lang(get(r, "language")), "purchase_price": _num(get(r, "purchase_price")) or None,
            "currency": (get(r, "currency")[:3].upper() or None),
            "proxy": get(r, "proxy").lower() in ("true", "1", "yes", "si", "sí", "proxy", "x"),
            "folder": get(r, "folder")[:100], "board": "main",
        })
    return out


def dek_to_text(text: str) -> str:
    """El .dek de MTGO es XML: <Cards Quantity="4" Sideboard="false" Name="Lightning Bolt"/>."""
    root = ET.fromstring(text)
    main, side = [], []
    for c in root.iter("Cards"):
        line = f'{c.get("Quantity", "1")} {c.get("Name", "").strip()}'
        (side if c.get("Sideboard", "false").lower() == "true" else main).append(line)
    return "\n".join(main + (["", "Sideboard"] + side if side else []))


def text_rows(text: str) -> list[dict]:
    out = []
    for l in deck_svc.parse_lines(text):
        out.append({"name": l["card_name"], "quantity": l["quantity"], "set_code": l["set_code"] or "",
                    "set_name": "", "number": l["number"] or "", "scryfall_id": "", "finish": l["finish"],
                    "condition": "near_mint", "language": "en", "purchase_price": None, "currency": None,
                    "proxy": False, "folder": "", "board": l["board"]})
    return out


# ---------------------------------------------------------------- reconocer cartas

def _local_by_print(db: Session, pairs: set[tuple[str, str]]) -> dict:
    if not pairs:
        return {}
    numbers = {n for _, n in pairs} | {n.lstrip("0") or "0" for _, n in pairs}
    found = {}
    for c in db.scalars(select(Card).where(Card.set_code.in_({s for s, _ in pairs}),
                                           Card.collector_number.in_(numbers))):
        found[(c.set_code, c.collector_number)] = c
        found[(c.set_code, c.collector_number.lstrip("0") or "0")] = c
    return found


def _local_by_name(db: Session, names: set[str]) -> dict:
    """nombre en minúsculas -> {código de edición o '' -> carta}. Admite la cara frontal de cartas dobles."""
    keys = {k for n in names for k in deck_svc._name_keys(n)}
    out: dict[str, dict[str, Card]] = defaultdict(dict)
    if not keys:
        return out
    front = func.lower(func.split_part(Card.name, " // ", 1))
    for c in db.scalars(select(Card).where(or_(func.lower(Card.name).in_(keys), front.in_(keys)))
                        .order_by(Card.complete.asc())):
        for k in deck_svc._name_keys(c.name):
            out[k][c.set_code] = c
            out[k][""] = c
    return out


def resolve(db: Session, rows: list[dict], online: bool = True) -> list[Optional[str]]:
    """Id de carta de cada fila (o None). Orden: Scryfall ID, edición + número, nombre + edición, nombre."""
    result: list[Optional[str]] = [None] * len(rows)

    ids = list({r["scryfall_id"] for r in rows if r["scryfall_id"]})
    known = set()
    for i in range(0, len(ids), 1000):
        known |= set(db.scalars(select(Card.id).where(Card.id.in_(ids[i:i + 1000]))))
    for i, r in enumerate(rows):
        if r["scryfall_id"] and r["scryfall_id"] in known:
            result[i] = r["scryfall_id"]

    def lookup():
        pairs = {(r["set_code"], r["number"]) for i, r in enumerate(rows)
                 if result[i] is None and r["set_code"] and r["number"]}
        prints = _local_by_print(db, pairs)
        names = _local_by_name(db, {r["name"] for i, r in enumerate(rows) if result[i] is None and r["name"]})
        for i, r in enumerate(rows):
            if result[i] is not None:
                continue
            card = prints.get((r["set_code"], r["number"])) or prints.get((r["set_code"], r["number"].lstrip("0") or "0"))
            if card is None and r["name"]:
                by_set = names.get(r["name"].lower(), {})
                card = by_set.get(r["set_code"]) if r["set_code"] else by_set.get("")
            if card is not None:
                result[i] = card.id

    lookup()
    if online:
        idents, seen = [], set()
        for i, r in enumerate(rows):
            if result[i] is not None:
                continue
            if r["scryfall_id"]:
                ident = {"id": r["scryfall_id"]}
            elif r["set_code"] and r["number"]:
                ident = {"set": r["set_code"], "collector_number": r["number"].lstrip("0") or "0"}
            elif r["name"] and r["set_code"]:
                ident = {"name": r["name"].split(" // ")[0], "set": r["set_code"]}
            elif r["name"]:
                ident = {"name": r["name"].split(" // ")[0]}
            else:
                continue
            key = tuple(sorted(ident.items()))
            if key not in seen:
                seen.add(key)
                idents.append(ident)
        if idents:
            try:
                catalog.upsert_cards(db, scryfall.collection(idents))
                db.flush()
            except scryfall.ScryfallError:
                pass
            known = set()
            for i in range(0, len(ids), 1000):
                known |= set(db.scalars(select(Card.id).where(Card.id.in_(ids[i:i + 1000]))))
            for i, r in enumerate(rows):
                if result[i] is None and r["scryfall_id"] in known:
                    result[i] = r["scryfall_id"]
            lookup()
            # Último intento: el nombre a secas (edición mal escrita o desconocida).
            names = _local_by_name(db, {r["name"] for i, r in enumerate(rows) if result[i] is None and r["name"]})
            for i, r in enumerate(rows):
                if result[i] is None and r["name"]:
                    card = names.get(r["name"].lower(), {}).get("")
                    if card is not None:
                        result[i] = card.id
    return result


# ---------------------------------------------------------------- API de alto nivel

def parse(db: Session, content: bytes, filename: str = "", mapping: Optional[dict] = None) -> dict:
    """Lee el archivo y devuelve qué es, el mapeo de columnas y las filas normalizadas."""
    d = detect(content, filename)
    if d["kind"] == "csv":
        headers, raw = _read_csv(d["text"], d["delimiter"])
        codes, set_names = _set_maps(db)
        guessed, source = guess_mapping(headers, raw, codes)
        if mapping:
            guessed = {f: (int(mapping[f]) if mapping.get(f) not in (None, "", -1, "-1") else None)
                       if f in mapping else guessed[f] for f in FIELDS}
        if guessed["name"] is None and guessed["scryfall_id"] is None:
            raise ValueError("No encuentro la columna con el nombre de la carta. Elige cuál es en la vista previa.")
        rows = csv_rows(headers, raw, guessed, set_names)
        return {"kind": "csv", "source": source, "headers": headers, "mapping": guessed, "rows": rows,
                "delimiter": d["delimiter"]}
    text = d["text"]
    source = "Decklist de texto"
    if d["kind"] == "dek":
        try:
            text = dek_to_text(text)
        except ET.ParseError:
            raise ValueError("El archivo .dek no se puede leer.")
        source = "MTGO (.dek)"
    rows = text_rows(text)
    if not rows:
        raise ValueError("No he reconocido ninguna carta. Formatos admitidos: CSV o lista con «cantidad nombre» por línea.")
    return {"kind": "text", "source": source, "headers": [], "mapping": {}, "rows": rows, "text": text}


def preview(db: Session, content: bytes, filename: str = "", mapping: Optional[dict] = None, sample: int = 12) -> dict:
    parsed = parse(db, content, filename, mapping)
    rows = parsed["rows"]
    head = rows[:sample]
    ids = resolve(db, head, online=True)
    cards = {c.id: c for c in db.scalars(select(Card).where(Card.id.in_([i for i in ids if i])))}
    db.commit()
    folders: dict[str, int] = defaultdict(int)
    for r in rows:
        if r["folder"]:
            folders[r["folder"]] += r["quantity"]
    return {
        "kind": parsed["kind"], "source": parsed["source"], "headers": parsed["headers"],
        "mapping": parsed["mapping"], "fields": [{"id": f, "label": FIELD_LABELS[f]} for f in FIELDS],
        "total_rows": len(rows), "total_copies": sum(r["quantity"] for r in rows),
        "folders": [{"name": k, "copies": v} for k, v in sorted(folders.items())],
        "boards": sorted({r["board"] for r in rows}), "text": parsed.get("text"),
        "sample": [{**r, "found": bool(ids[i]),
                    "card_name": cards[ids[i]].name if ids[i] in cards else None,
                    "card_set": cards[ids[i]].set_code.upper() if ids[i] in cards else None,
                    "card_number": cards[ids[i]].collector_number if ids[i] in cards else None}
                   for i, r in enumerate(head)],
    }


def _folder_locations(db: Session, user_id: int, folders: set[str]) -> dict[str, int]:
    existing = {l.name.lower(): l.id for l in db.scalars(select(Location).where(Location.user_id == user_id))}
    out = {}
    for name in sorted(folders):
        if name.lower() in existing:
            out[name] = existing[name.lower()]
        else:
            loc = Location(user_id=user_id, name=name, kind="binder")
            db.add(loc)
            db.flush()
            existing[name.lower()] = out[name] = loc.id
    return out


def run(db: Session, user_id: int, content: bytes, location: Location, filename: str = "",
        mapping: Optional[dict] = None, use_folders: bool = False, include_side: bool = True) -> dict:
    parsed = parse(db, content, filename, mapping)
    rows = [r for r in parsed["rows"] if include_side or r["board"] != "side"]

    # Filas con Scryfall ID que aún no están en el catálogo: entran con los datos del archivo y
    # la tarea de fondo las completa (así importar miles de cartas no depende de la red).
    ids = list({r["scryfall_id"] for r in rows if r["scryfall_id"] and r["name"]})
    known = set()
    for i in range(0, len(ids), 1000):
        known |= set(db.scalars(select(Card.id).where(Card.id.in_(ids[i:i + 1000]))))
    pending = 0
    for r in rows:
        sid = r["scryfall_id"]
        if sid and r["name"] and sid not in known and re.fullmatch(r"[0-9a-f\-]{36}", sid):
            catalog.ensure_placeholder(db, sid, r["name"], r["set_code"], r["set_name"], r["number"], None)
            known.add(sid)
            pending += 1
    db.flush()

    card_ids = resolve(db, rows, online=True)
    folder_locs = _folder_locations(db, user_id, {r["folder"] for r in rows if r["folder"]}) if use_folders else {}
    added = lines = 0
    skipped: list[str] = []
    per_location: dict[int, int] = defaultdict(int)
    for r, card_id in zip(rows, card_ids):
        if card_id is None:
            skipped.append(r["name"] or r["scryfall_id"] or "?")
            continue
        loc_id = folder_locs.get(r["folder"], location.id) if use_folders else location.id
        inv.add(db, user_id, card_id, loc_id, r["quantity"], finish=r["finish"], condition=r["condition"],
                language=r["language"], purchase_price=r["purchase_price"],
                purchase_currency=r["currency"] if r["purchase_price"] is not None else None,
                proxy=r["proxy"], source="import")
        added += r["quantity"]
        lines += 1
        per_location[loc_id] += r["quantity"]
    db.commit()
    names = {l.id: l.name for l in db.scalars(select(Location).where(Location.id.in_(list(per_location))))}
    return {"source": parsed["source"], "rows": lines, "copies": added, "skipped": skipped,
            "pending_catalog": pending, "text": parsed.get("text"),
            "locations": [{"location": names.get(k, "?"), "copies": v} for k, v in per_location.items()]}
