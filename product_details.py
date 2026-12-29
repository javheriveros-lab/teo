"""Fichas por producto (qué es, ingredientes declarados, modo de uso y advertencias) —
separadas del SYSTEM_PROMPT a propósito, para no inflar el costo por token de cada mensaje.
TEO las consulta bajo demanda cada vez que el cliente pregunta por un producto."""

from pathlib import Path

from product_images import _normalize

DETAILS_DIR = Path(__file__).parent / "product_details"

# nombre canónico -> archivo .txt. Contienen solo datos declarados en la etiqueta o el catálogo, sin efectos sobre la
# salud (ver compliance.py). Los textos anteriores siguen en "Nuevas fichas de productos.txt", que TEO no lee.
PRODUCT_DETAIL_FILES = {
    "Bisxantone": "bisxantone.txt",
    "Biotic": "biotic.txt",
    "Breathe Strong": "breathe_strong.txt",
    "Cardio Slim": "cardio_slim.txt",
    "Colon Light": "colon_light.txt",
    "Control Fast": "control_fast.txt",
    "Control One": "control_one.txt",
    "Dulce Vida": "dulce_vida.txt",
    "Energy Gel": "energy_gel.txt",
    "Energy Max": "energy_max.txt",
    "Fiber Balance": "fiber_balance.txt",
    "Fiber Tabs": "fiber_tabs.txt",
    "Hecen Mangosteen": "hecen_mangosteen.txt",
    "Je Suis La Vie": "je_suis_la_vie.txt",
    "Magic Gel": "magic_gel.txt",
    "Memory Kids": "memory_kids.txt",
    "Omega Plus": "omega_plus.txt",
    "Power Milk": "power_milk.txt",
    "Power Shake": "power_shake.txt",
    "Renover Shot": "renover_shot.txt",
    "Rica Leche": "rica_leche.txt",
    "Shape Maker": "shape_maker.txt",
    "Sheyck Clorofila": "sheyck_clorofila.txt",
    "Sheyck Clorofila Max": "sheyck_clorofila_max.txt",
    "Star Bone": "star_bone.txt",
    "Star Coffe": "star_coffe.txt",
    "Super Leche": "super_leche.txt",
    "Sweet Free": "sweet_free.txt",
}

# Qué aporta cada producto, en una línea (para el prompt).
PRODUCT_SUMMARY = {
    "Bisxantone": "extractos de frutas y plantas con vitamina C y fibra",
    "Je Suis La Vie": "extractos de frutas y plantas, entre ellas astrágalo",
    "Hecen Mangosteen": "extractos de mangostán y otras frutas, con vitaminas C y E, zinc y selenio",
    "Sheyck Clorofila": "clorofila y alga chlorella, con menta y yerbabuena",
    "Sheyck Clorofila Max": "clorofila y alga chlorella en su versión Max",
    "Cardio Slim": "extracto de jamaica y hierba del sapo",
    "Breathe Strong": "jarabe con miel de abeja",
    "Renover Shot": "vitamina C, magnesio, coenzima Q10 y goji",
    "Dulce Vida": "endulzante con sucralosa",
    "Biotic": "probióticos con raíz de achicoria",
    "Colon Light": "mezcla herbal con hoja sen y cromo",
    "Control One": "mezcla herbal con fibra, vitamina C y cromo",
    "Control Fast": "mezcla herbal con goji y mangostán",
    "Energy Max": "guaraná, ginseng y vitaminas del complejo B",
    "Fiber Tabs": "fibras de nopal, soya y trigo, con hoja sen",
    "Memory Kids": "vitaminas y minerales, entre ellos hierro, zinc y complejo B",
    "Omega Plus": "ácidos grasos omega 3, 6 y 9",
    "Sweet Free": "mezcla herbal con wereke y cromo",
    "Star Bone": "glucosamina, condroitina, MSM y calcio",
    "Fiber Balance": "fibras de trigo, cebada y psyllium",
    "Power Milk": "proteínas de leche y soya con colágeno",
    "Power Shake": "proteínas de leche y soya con vitaminas",
    "Rica Leche": "proteína de soya con calcio, zinc y vitaminas A y D",
    "Super Leche": "fibra de cereales con vitaminas y minerales",
    "Star Coffe": "café con biotina y L-carnitina",
    "Shape Maker": "café descafeinado con extractos vegetales",
    "Energy Gel": "gel de uso externo para masaje",
    "Magic Gel": "gel cosmético para la piel",
}

_NORMALIZED_DETAIL_INDEX = {_normalize(name): (name, filename) for name, filename in PRODUCT_DETAIL_FILES.items()}


def find_product_detail(nombre: str):
    """Busca la ficha técnica extendida de un producto por nombre/alias parcial. Devuelve
    (nombre_canonico, texto_completo) si existe, o None si no hay ficha detallada para ese
    producto todavía (no todos los productos la tienen)."""
    if not nombre:
        return None
    query = _normalize(nombre)
    if not query:
        return None

    match = None
    if query in _NORMALIZED_DETAIL_INDEX:
        match = _NORMALIZED_DETAIL_INDEX[query]
    else:
        best = None
        for normalized_name, pair in _NORMALIZED_DETAIL_INDEX.items():
            if query in normalized_name or normalized_name in query:
                if best is None or len(normalized_name) < len(best[0]):
                    best = (normalized_name, pair)
        if best:
            match = best[1]

    if not match:
        return None

    name, filename = match
    try:
        text = (DETAILS_DIR / filename).read_text(encoding="utf-8")
    except OSError:
        return None
    return name, text
