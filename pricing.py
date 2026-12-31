"""Precio público calculado en código (no por el modelo) para cotizaciones y descuentos.

Los precios son los de la lista PRECIOS PÚBLICO del SYSTEM_PROMPT (main.py), en la presentación
estándar; la composición de combos se reutiliza de shipping.COMBO_PRODUCTS. Si cambia la lista
de precios o el catálogo, hay que actualizar ambos lados.
"""
from product_images import _normalize
from shipping import (
    COMBO_NAMES,
    COMBO_PRODUCTS,
    combo_code,
    product_label,
    resolve_combo,
)

PUBLIC_PRICES = {
    "breathe strong": 235,
    "bisxantone": 545,                 # presentación estándar 1/2 litro
    "bisxantone pet": 1082,
    "bisxantone cristal": 1231,
    "sheyck clorofila": 391,
    "sheyck clorofila max": 500,
    "cardio slim": 560,
    "dulce vida": 322,
    "je suis la vie": 1364,
    "hecen mangosteen": 1327,
    "mangosteen": 1327,
    "renover shot": 364,
    "muestra de bisxantone": 77,       # muestras de 60 ml
    "muestra de sheyck clorofila": 51,
    "muestra de cardio slim": 70,
    "muestra de mangosteen": 110,
    "biotic": 885,
    "colon light": 523,
    "colon ligth": 523,                # así viene escrito en la lista oficial
    "control one": 618,
    "energy max": 555,
    "control fast": 429,
    "fiber tabs": 523,
    "memory kids": 551,
    "omega plus": 571,
    "sweet free": 523,
    "star bone": 718,
    "fiber balance": 569,
    "power milk": 382,
    "power shake": 438,
    "rica leche": 227,
    "star coffe": 420,
    "star coffee": 420,
    "super leche": 736,                # Super Leche Sin Lactosa
    "super leche sin lactosa": 736,
    "shape maker": 713,                # Shape Maker Café
    "shape maker cafe": 713,
    "energy gel": 291,
    "magic gel": 313,
    "redu gel": 289,
}
# Combos con precio público propio en vez de la suma de sus productos (clave interna de shipping.COMBO_PRODUCTS).
COMBO_PRICES = {"combo detox": 1720}  # Biological Code; por separado, sus productos suman $2,519
_PRICES = {_normalize(k): v for k, v in PUBLIC_PRICES.items()}


# Productos que ya no vienen en la Lista de Precios Público 2026: sin precio (TEO ofrece confirmarlo con un asesor),
# para que "Bisxantone Coffee Latte" no se cotice como Bisxantone normal.
NOT_IN_PRICE_LIST = ("coffee latte", "redu line")


def _lookup(table: dict, name: str):
    """Valor de un producto suelto: coincidencia exacta o la clave más larga contenida."""
    norm = _normalize(name)
    if any(_normalize(excluded) in norm for excluded in NOT_IN_PRICE_LIST):
        return None
    if norm in table:
        return table[norm]
    matches = [key for key in table if key and key in norm]
    return table[max(matches, key=len)] if matches else None


def _single_price(name: str):
    return _lookup(_PRICES, name)


def quote_public_price(product_or_combo: str):
    """(total, [(producto, precio)]) del precio público, o None si algún componente no tiene
    precio en la Lista de Precios Público 2026 o el nombre no se reconoce."""
    norm = _normalize(product_or_combo or "")
    if not norm:
        return None
    combo = resolve_combo(product_or_combo)
    if combo in COMBO_PRICES:
        return COMBO_PRICES[combo], [(f"Combo {COMBO_NAMES[combo_code(combo)]}, precio especial", COMBO_PRICES[combo])]
    if combo:
        breakdown = [(product_label(p), _single_price(p)) for p in COMBO_PRODUCTS[combo]]
        if any(price is None for _, price in breakdown):
            return None
        return sum(price for _, price in breakdown), breakdown
    price = _single_price(norm)
    return (price, [(product_or_combo.strip(), price)]) if price is not None else None


# --- Membresía de socio (inscripción) ---------------------------------------
ENROLLMENT_FEE = 1720              # MXN, cuota única de inscripción
ENROLLMENT_GIFT = "Combo Biological Code"    # regalo de bienvenida incluido en la cuota
MEMBER_DISCOUNT_PCT = 30           # descuento de por vida, con el alcance de DISCOUNT_SCOPE
DISCOUNT_EXCEPTION = "excepto combos con precio especial"  # los de COMBO_PRICES
DISCOUNT_SCOPE = f"en todo el catálogo I'AM, {DISCOUNT_EXCEPTION}"


def enrollment_offer() -> dict:
    """Cifras de la membresía para cualquier texto que las mencione (nunca escritas a mano)."""
    gift = quote_public_price(ENROLLMENT_GIFT)
    return {
        "fee": ENROLLMENT_FEE,
        "gift": ENROLLMENT_GIFT,
        "gift_value": gift[0] if gift else None,
        "discount_pct": MEMBER_DISCOUNT_PCT,
    }


def member_price(public_amount: float, discount_pct: float = None) -> float:
    """Precio con el descuento de la ficha verificada (por defecto el estándar de socio)."""
    pct = MEMBER_DISCOUNT_PCT if discount_pct is None else discount_pct
    return round(public_amount * (1 - pct / 100), 2)


# --- Lista de Precios Empresario 2026 ---------------------------------------
# (precio 45%, puntos 45%, precio 30%, puntos 30%) por producto, tal cual la lista oficial. Manda sobre el cálculo
# público × (1 − %): en varias muestras de 60 ml la lista no coincide con el porcentaje exacto.
DISTRIBUTOR_PRICES = {
    "breathe strong": (129, 121, 164, 154),
    "bisxantone": (300, 282, 382, 322),            # 1/2 litro
    "bisxantone pet": (595, 557, 757, 709),
    "bisxantone cristal": (677, 632, 862, 804),
    "sheyck clorofila": (215, 202, 274, 257),
    "sheyck clorofila max": (275, 258, 350, 329),
    "cardio slim": (308, 288, 392, 368),
    "dulce vida": (177, 165, 225, 210),
    "je suis la vie": (750, 700, 955, 889),
    "hecen mangosteen": (730, 681, 929, 866),
    "mangosteen": (730, 681, 929, 866),
    "renover shot": (200, 187, 255, 239),
    "muestra de bisxantone": (42, 6, 59, 9),
    "muestra de sheyck clorofila": (28, 6, 39, 9),
    "muestra de cardio slim": (38, 6, 53, 9),
    "muestra de mangosteen": (60, 11, 84, 15),
    "biotic": (487, 84, 620, 106),
    "colon light": (288, 278, 366, 353),
    "colon ligth": (288, 278, 366, 353),
    "control one": (340, 114, 432, 144),
    "energy max": (305, 290, 388, 369),
    "control fast": (236, 228, 300, 290),
    "fiber tabs": (288, 278, 366, 353),
    "memory kids": (303, 293, 385, 373),
    "omega plus": (314, 97, 399, 123),
    "sweet free": (288, 278, 366, 353),
    "star bone": (395, 143, 502, 181),
    "fiber balance": (313, 100, 398, 126),
    "power milk": (210, 156, 267, 199),
    "power shake": (241, 128, 306, 153),
    "rica leche": (125, 11, 159, 14),
    "star coffe": (231, 202, 294, 256),
    "star coffee": (231, 202, 294, 256),
    "super leche": (405, 115, 515, 144),
    "super leche sin lactosa": (405, 115, 515, 144),
    "shape maker": (392, 379, 498, 483),
    "shape maker cafe": (392, 379, 498, 483),
    "energy gel": (160, 154, 203, 196),
    "magic gel": (172, 166, 218, 211),
    "redu gel": (159, 153, 202, 195),
}
_DISTRIBUTOR = {_normalize(k): v for k, v in DISTRIBUTOR_PRICES.items()}
DISTRIBUTOR_LEVELS = (45, 30)


def quote_distributor_price(product_or_combo: str, pct: float):
    """(total, puntos, [(producto, precio, puntos)]) de la Lista Empresario 2026 para el nivel 45% o 30%,
    o None si el nivel no está en la lista o algún componente no se reconoce."""
    if pct is None or float(pct) not in DISTRIBUTOR_LEVELS:
        return None
    col = 0 if float(pct) == 45 else 2
    norm = _normalize(product_or_combo or "")
    if not norm:
        return None
    combo = resolve_combo(product_or_combo)
    products = COMBO_PRODUCTS[combo] if combo else None
    rows = [(product_label(p), _lookup(_DISTRIBUTOR, p)) for p in products] if products else \
        [(product_or_combo.strip(), _lookup(_DISTRIBUTOR, norm))]
    if any(row is None for _, row in rows):
        return None
    breakdown = [(name, row[col], row[col + 1]) for name, row in rows]
    total = sum(b[1] for b in breakdown)
    # Un combo con precio especial nunca le sale más caro al distribuidor que al público.
    return min(total, COMBO_PRICES.get(combo, total)), sum(b[2] for b in breakdown), breakdown


def discounted_amount(product_or_combo: str, public_amount: float, pct: float) -> float:
    """Precio con descuento: el de la Lista Empresario 2026 si el nivel (45% o 30%) y el producto están en ella;
    si no, público × (1 − %)."""
    listed = quote_distributor_price(product_or_combo, pct) if product_or_combo else None
    if listed:
        return float(listed[0])
    combo = resolve_combo(product_or_combo) if product_or_combo else None
    if combo in COMBO_PRICES:  # otro % : se aplica a la suma de los productos, no sobre el precio especial
        regular = sum(_single_price(p) for p in COMBO_PRODUCTS[combo])
        return min(float(COMBO_PRICES[combo]), round(regular * (1 - pct / 100), 2))
    return round(public_amount * (1 - pct / 100), 2)


def commission_amount(volume: float, commission_pct: float) -> float:
    """Comisión del líder: volumen pagado por su red directa (con descuento, sin envío) × su %."""
    return round(volume * commission_pct / 100, 2)
