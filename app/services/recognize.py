"""Reconocimiento de cartas a partir de una foto (OCR con Tesseract en el servidor).

Estrategia:
1. Leer la línea de coleccionista (abajo a la izquierda): número y código de edición, p. ej. "0267 U" / "MH2 • EN".
   Con edición + número se obtiene la impresión exacta.
2. Si no se puede, leer el nombre (franja superior) y buscarlo de forma aproximada en Scryfall.
   En ese caso la edición es dudosa y la web/app ofrece elegirla.

La foto debe venir recortada a la carta (proporción 63x88), que es lo que hace el escáner con su marco guía.
"""
import io
import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from PIL import Image, ImageFilter, ImageOps
from sqlalchemy.orm import Session

from .. import scryfall
from ..models import Card
from . import catalog

log = logging.getLogger(__name__)

try:
    import pytesseract
except ImportError:  # pragma: no cover
    pytesseract = None

CARD_RATIO = 63 / 88
# Regiones relativas (x0, y0, x1, y1)
TITLE_BOX = (0.04, 0.035, 0.80, 0.105)
INFO_BOX = (0.03, 0.885, 0.55, 0.975)

_NUMBER = re.compile(r"(?<![A-Z0-9])(\d{1,4})[A-Z★]?(?:\s*/\s*\d{1,4})?(?![A-Z0-9])")
_SET = re.compile(r"(?<![A-Z0-9])([A-Z][A-Z0-9]{2,4}|\d[A-Z][A-Z0-9]{1,3})(?![A-Z0-9])")
_LANGS = {"EN", "ES", "DE", "FR", "IT", "PT", "JA", "JP", "KO", "RU", "ZHS", "ZHT", "CS", "CT", "PH"}
_RARITY = {"C", "U", "R", "M", "L", "S", "T", "P"}
_NOT_SETS = _LANGS | {"TM", "WOTC", "ILLUS", "ILL", "LLC", "THE", "AND", "INC"}


@dataclass
class Recognition:
    card: Optional[Card] = None
    method: str = "none"  # set_number | name | none
    exact_print: bool = False
    raw_info: str = ""
    raw_title: str = ""
    candidates: list = field(default_factory=list)


def _crop(img: Image.Image, box) -> Image.Image:
    w, h = img.size
    return img.crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h)))


def _prepare(region: Image.Image, invert: bool) -> Image.Image:
    g = ImageOps.grayscale(region)
    scale = max(1, int(round(900 / max(1, g.width))))
    if scale > 1:
        g = g.resize((g.width * scale, g.height * scale), Image.LANCZOS)
    g = ImageOps.autocontrast(g, cutoff=2)
    if invert:
        g = ImageOps.invert(g)
    g = g.filter(ImageFilter.SHARPEN)
    return g


def _ocr(img: Image.Image, config: str) -> str:
    if pytesseract is None:
        return ""
    try:
        return pytesseract.image_to_string(img, lang="eng", config=config, timeout=8)
    except Exception as exc:  # Tesseract no instalado o timeout
        log.warning("OCR falló: %s", exc)
        return ""


def normalize_card_image(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    if w > h:  # foto en horizontal: girar
        img = img.rotate(90, expand=True)
        w, h = img.size
    # Recortar al centro con la proporción de una carta
    if w / h > CARD_RATIO:
        new_w = int(h * CARD_RATIO)
        img = img.crop(((w - new_w) // 2, 0, (w - new_w) // 2 + new_w, h))
    else:
        new_h = int(w / CARD_RATIO)
        img = img.crop((0, (h - new_h) // 2, w, (h - new_h) // 2 + new_h))
    if img.width > 1000:
        img = img.resize((1000, int(1000 / CARD_RATIO)), Image.LANCZOS)
    return img


def parse_info_line(text: str) -> list[tuple[str, str]]:
    """Devuelve pares (edición, número) candidatos, del más probable al menos."""
    up = text.upper().replace("•", " ").replace("·", " ").replace("|", " ")
    up = re.sub(r"[^A-Z0-9/★ \n]", " ", up)
    numbers = [m.group(1) for m in _NUMBER.finditer(up)]
    # El código de edición va justo antes del idioma ("MH2 • EN"); si se ve el idioma, mirar solo ahí.
    set_source = up
    for line in up.splitlines():
        tokens = line.split()
        idx = next((i for i, t in enumerate(tokens) if t in _LANGS), None)
        if idx:
            set_source = " ".join(tokens[:idx])
            break
    sets = [s for s in _SET.findall(set_source) if s not in _NOT_SETS and not s.isdigit()]
    # Correcciones típicas del OCR en códigos de edición (O↔0, I↔1)
    variants = []
    for s in sets:
        variants.append(s)
        fixed = s[0] + s[1:].replace("O", "0") if len(s) > 1 else s
        if fixed != s:
            variants.append(fixed)
    pairs, seen = [], set()
    for s in variants:
        for n in numbers:
            key = (s.lower(), n.lstrip("0") or "0")
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    return pairs[:8]


def clean_title(text: str) -> str:
    line = next((l.strip() for l in text.splitlines() if len(l.strip()) >= 3), "")
    line = re.sub(r"[^A-Za-zÀ-ÿ0-9',\-\s/]", "", line)
    return re.sub(r"\s{2,}", " ", line).strip()


def recognize(db: Session, data: bytes, lang_hint: Optional[str] = None) -> Recognition:
    img = normalize_card_image(data)
    result = Recognition()

    info_region = _crop(img, INFO_BOX)
    texts = []
    for invert in (True, False):  # el texto de la línea de coleccionista suele ser blanco sobre negro
        texts.append(_ocr(_prepare(info_region, invert), "--psm 6"))
    result.raw_info = " | ".join(t.strip() for t in texts if t.strip())

    pairs = []
    for t in texts:
        for p in parse_info_line(t):
            if p not in pairs:
                pairs.append(p)
    for set_code, number in pairs[:6]:
        card = catalog.lookup_set_number(db, set_code, number, lang_hint if lang_hint not in (None, "en") else None)
        if card is not None:
            result.card, result.method, result.exact_print = card, "set_number", True
            return result

    title_region = _crop(img, TITLE_BOX)
    for invert in (False, True):
        title = clean_title(_ocr(_prepare(title_region, invert), "--psm 7"))
        result.raw_title = result.raw_title or title
        if len(title) < 3:
            continue
        try:
            data_card = scryfall.card_named(title, fuzzy=True)
        except scryfall.ScryfallError:
            data_card = None
        if data_card:
            catalog.upsert_cards(db, [data_card])
            db.commit()
            result.card = db.get(Card, data_card["id"])
            result.method = "name"
            return result
    return result
