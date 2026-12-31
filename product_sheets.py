"""Ficha técnica en imagen de un producto o combo: TEO contesta corto y el sistema manda la ficha justo después.

El contenido sale de los textos aprobados (product_details/fichas_aprobadas.json), la ficha .txt y la lista de precios, así que
la imagen siempre lleva los datos vigentes. `pick` decide qué fichas acompañan a una respuesta; no usa red ni modelo.
"""
import io
import re

from PIL import Image, ImageDraw

import compliance
from calendar_image import (
    COLOR_ACCENT,
    COLOR_BG,
    COLOR_HAIRLINE,
    COLOR_HEADER_BG,
    COLOR_HEADER_TEXT,
    COLOR_TEXT,
    _font,
    _wrap,
)
from pricing import quote_public_price
from product_details import APPROVED, PRODUCT_DETAIL_FILES, PRODUCT_RECOMMENDED, PRODUCT_SUMMARY, find_product_detail
from product_images import _normalize, find_product_image
from product_intent import asks_about, product_asked
from shipping import COMBO_CODES, COMBO_NAMES, COMBO_PRODUCTS, combo_code

WIDTH, MARGIN = 1080, 56
INNER = WIDTH - 2 * MARGIN
GEL = ("Energy Gel", "Magic Gel")
MAX_SHEETS = 2


# --- Qué fichas acompañan a la respuesta --------------------------------------
_PRODUCTS = sorted(PRODUCT_DETAIL_FILES, key=len, reverse=True)
_RECOMMENDS = re.compile(r"\b(se recomienda para|te (recomiendo|sugiero))\b")
PROMISED = re.compile(r"\bficha tecnica\b")          # TEO la anunció en su respuesta: tiene que llegar
RESEND = re.compile(r"\b(ficha|imagen|foto|otra vez|de nuevo|reenvia\w*)\b")


def _named(text: str) -> list:
    """Combos y productos nombrados en un texto, en orden: [("combo", clave) | ("producto", nombre)]."""
    plain = f" {_normalize(text or '')} "
    found = []
    for code, name in COMBO_NAMES.items():
        at = re.search(rf"\b{re.escape(_normalize(name))}\b", plain)
        if at and (re.search(rf"\bcombo {re.escape(_normalize(name))}\b", plain) or name == "Biological Code"):
            found.append((at.start(), ("combo", COMBO_CODES[code][0])))
    for name in _PRODUCTS:          # del más largo al más corto: "Sheyck Clorofila Max" no cuenta como "Sheyck Clorofila"
        key = _normalize(name)
        at = re.search(rf"\b{re.escape(key)}\b", plain)
        if at:
            found.append((at.start(), ("producto", name)))
            plain = re.sub(rf"\b{re.escape(key)}\b", lambda m: "_" * len(m.group(0)), plain)
    return [item for _, item in sorted(found)]


def identify(text: str):
    """("combo", clave) o ("producto", nombre) de lo que pidió una función, o None."""
    key = compliance.resolve_combo(text or "")
    if key:
        return ("combo", COMBO_CODES[combo_code(key)][0])
    match = find_product_detail(text)
    return ("producto", match[0]) if match else None


def promised(reply: str) -> bool:
    return bool(PROMISED.search(_normalize(reply or "")))


def pick(user_text: str, reply: str, consulted=()) -> list:
    """Fichas que se mandan después de `reply`: lo que la persona preguntó y lo que TEO le recomendó."""
    # Con una enfermedad fuerte o una urgencia no va ficha: la atiende Belén o el 911.
    if not reply or compliance.has_bank_data(reply) or compliance.serious_illness(user_text) or compliance.urgent_note(user_text):
        return []
    named = _named(reply)
    chosen = []
    product = product_asked(user_text)
    if product:
        chosen.append(("producto", product))
    elif asks_about(user_text) and compliance.resolve_combo(user_text or ""):
        chosen.append(identify(user_text))
    asked = list(chosen)
    recommends = bool(_RECOMMENDS.search(_normalize(reply)) or promised(reply))
    chosen += [item for item in named if item in consulted or recommends]
    combos = [key for kind, key in chosen if kind == "combo"]
    inside = {_normalize(p) for key in combos for p in COMBO_PRODUCTS[key]}
    # La ficha del combo ya trae sus productos.
    chosen = [i for i in chosen if i in asked or i[0] == "combo" or not any(_normalize(i[1]) in p for p in inside)]
    return list(dict.fromkeys(chosen))[:MAX_SHEETS]


# --- Contenido -----------------------------------------------------------------
def title(item) -> str:
    return compliance.client_name(item[1]) if item[0] == "combo" else item[1]


def _field(name: str, label: str) -> str:
    m = re.search(rf"(?m)^{label}: (.*)$", find_product_detail(name)[1])
    return re.sub(r" \((etiqueta|envase)\)", "", m[1]) if m else ""


def _price(name: str) -> str:
    return f"${quote_public_price(name)[0]:,} MXN"


def _combo_items(key: str) -> list:
    return compliance._combo_names(key)


def _combo_warnings(key: str) -> str:
    """Advertencias propias de cada producto y, al final, las que comparten todos."""
    names = [name for name, _ in _combo_items(key)]
    split = {n: re.split(r"(?<=\.)\s+", _field(n, "Advertencias")) for n in names}
    shared = [s for s in split[names[0]] if all(s in split[n] for n in names)]
    own = [f"{n}: {' '.join(s for s in split[n] if s not in shared)}" for n in names if any(s not in shared for s in split[n])]
    return " ".join(own + shared)


def as_text(item) -> str:
    """La misma ficha en texto, por si la imagen no se puede enviar."""
    kind, key = item
    if kind == "combo":
        body = "\n".join(f"- {label}: {PRODUCT_SUMMARY[name]}. {_field(name, 'Modo de uso declarado')}"
                         for name, label in _combo_items(key))
        warnings = _combo_warnings(key)
    else:
        body = "\n".join(f"- {a}: {b}." for a, b in APPROVED[key]["ingredientes"])
        body += f"\n{'Cómo se usa' if key in GEL else 'Cómo se toma'}: {_field(key, 'Modo de uso declarado')}"
        warnings = _field(key, "Advertencias")
    goal = compliance.combo_recommended(key) if kind == "combo" else f"{key} se recomienda para {PRODUCT_RECOMMENDED[key]}."
    return f"*Ficha técnica · {title(item)}*\n{goal}\n{body}\nPrecio público: {_price(key)}\nAdvertencias: {warnings}\n\n{compliance.LEGEND}"


# --- Imagen ----------------------------------------------------------------------
class _Sheet:
    """Lienzo que crece hacia abajo; al final se recorta a lo usado."""

    def __init__(self, name: str):
        self.img = Image.new("RGB", (WIDTH, 6000), COLOR_BG)
        self.draw = ImageDraw.Draw(self.img)
        size = 68
        while self.draw.textlength(name, font=_font(size, True)) > INNER:
            size -= 4
        self.draw.rectangle((0, 0, WIDTH, 190), fill=COLOR_HEADER_BG)
        self.draw.text((MARGIN, 36), "FICHA TÉCNICA  ·  I'AM", font=_font(27, True), fill=COLOR_ACCENT)
        self.draw.text((MARGIN, 82), name, font=_font(size, True), fill=COLOR_HEADER_TEXT)
        self.y = 226

    def text(self, text, size=31, bold=False, color=COLOR_TEXT, x=MARGIN, width=None, gap=10):
        font = _font(size, bold)
        for line in _wrap(self.draw, text, font, width or WIDTH - MARGIN - x):
            self.draw.text((x, self.y), line, font=font, fill=color)
            self.y += round(size * 1.32)
        self.y += gap

    def label(self, text, x=MARGIN):
        self.draw.text((x, self.y), text.upper(), font=_font(24, True), fill=COLOR_ACCENT)
        self.y += 40

    def rule(self):
        self.y += 8
        self.draw.line((MARGIN, self.y, WIDTH - MARGIN, self.y), fill=COLOR_HAIRLINE, width=2)
        self.y += 24

    def lead(self, head, tail, x=MARGIN, size=31, gap=10):
        """Nombre en negritas seguido de su texto, en el mismo párrafo."""
        cx, line_h = x, round(size * 1.32)
        for word, bold in [(w, True) for w in f"{head}:".split()] + [(w, False) for w in tail.split()]:
            font = _font(size, bold)
            w = self.draw.textlength(word, font=font)
            if cx > x and cx + w > WIDTH - MARGIN:
                cx, self.y = x, self.y + line_h
            self.draw.text((cx, self.y), word, font=font, fill=COLOR_TEXT)
            cx += w + self.draw.textlength(" ", font=font)
        self.y += line_h + gap

    def photo(self, name, x, y, box):
        match = find_product_image(name)
        if match and match[1].exists():
            with Image.open(match[1]) as src:
                pic = src.convert("RGB")
            back = pic.getpixel((2, 2))
            pic.thumbnail(box)
            tile = Image.new("RGB", box, back)
            tile.paste(pic, ((box[0] - pic.width) // 2, (box[1] - pic.height) // 2))
            self.img.paste(tile, (x, y))

    def closing(self, price, warnings):
        self.rule()
        self.label("Precio público")
        self.text(price, 42, True)
        self.label("Advertencias")
        self.text(warnings, 24, color=COLOR_TEXT)
        self.text(compliance.LEGEND, 24, True, gap=0)
        self.y += 36
        out = io.BytesIO()
        self.img.crop((0, 0, WIDTH, self.y)).save(out, "JPEG", quality=88)
        return out.getvalue()


def _render_product(name: str) -> bytes:
    data, sheet = APPROVED[name], _Sheet(name)
    top, box = sheet.y, (350, 420)
    sheet.photo(name, MARGIN, top, box)
    x = MARGIN + box[0] + 36
    sheet.label("Se recomienda para", x)
    sheet.text(PRODUCT_RECOMMENDED[name][0].upper() + PRODUCT_RECOMMENDED[name][1:] + ".", 32, True, x=x, gap=18)
    sheet.text(data["intro"], 28, x=x)
    sheet.y = max(sheet.y, top + box[1]) + 16
    sheet.rule()
    sheet.label("Nutrientes e ingredientes")
    for ingredient, text in data["ingredientes"]:
        sheet.lead(ingredient, f"{text}.")
    sheet.rule()
    sheet.label("Sinergia de ingredientes")
    sheet.text(data["sinergia"])
    sheet.rule()
    sheet.label("Cómo se usa" if name in GEL else "Cómo se toma")
    sheet.text(_field(name, "Modo de uso declarado"))
    sheet.label("Presentación")
    sheet.text(_field(name, "Presentación"))
    return sheet.closing(_price(name), _field(name, "Advertencias"))


def _render_combo(key: str) -> bytes:
    sheet = _Sheet(compliance.client_name(key))
    habit = compliance.combo_recommended(key).removeprefix("Se recomienda para ")
    sheet.label("Se recomienda para")
    sheet.text(habit[0].upper() + habit[1:], 34, True, gap=16)
    sheet.rule()
    sheet.label("Qué contiene")
    for name, label in _combo_items(key):
        top = sheet.y
        sheet.photo(name, MARGIN, top, (170, 204))
        x = MARGIN + 170 + 28
        sheet.text(label, 34, True, x=x, gap=4)
        summary = PRODUCT_SUMMARY[name]
        sheet.text(summary[0].upper() + summary[1:] + ".", 29, x=x, gap=6)
        sheet.lead("Uso externo" if name in GEL else "Cómo se toma", _field(name, "Modo de uso declarado"), x, 26)
        sheet.y = max(sheet.y, top + 204) + 20
    sheet.rule()
    sheet.label("Sinergia de ingredientes")
    sheet.text(compliance.combo_synergy(key))
    return sheet.closing(_price(key), _combo_warnings(key))


def render(item) -> bytes:
    """JPEG de la ficha."""
    return (_render_combo if item[0] == "combo" else _render_product)(item[1])
