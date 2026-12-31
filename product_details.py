"""Fichas por producto (qué es, ingredientes declarados, modo de uso y advertencias) —
separadas del SYSTEM_PROMPT a propósito, para no inflar el costo por token de cada mensaje.
TEO las consulta bajo demanda cada vez que el cliente pregunta por un producto."""

import json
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
    "Bisxantone": "xantonas, catequinas, proantocianidinas, licopeno y betacaroteno, con vitamina C y fibra prebiótica",
    "Je Suis La Vie": "astrágalo con xantonas, catequinas, proantocianidinas y carotenoides",
    "Hecen Mangosteen": "xantonas de Garcinia mangostana con vitaminas C y E, zinc y selenio",
    "Sheyck Clorofila": "clorofila y alga chlorella, con menta y yerbabuena",
    "Sheyck Clorofila Max": "clorofila y alga chlorella en su versión Max",
    "Cardio Slim": "hierba del sapo (Eryngium heterophyllum), extracto de jamaica y cancerina",
    "Breathe Strong": "miel de abeja con compuestos fenólicos, péptidos, enzimas y ácidos orgánicos",
    "Renover Shot": "coenzima Q10, magnesio, vitamina C y goji",
    "Dulce Vida": "sucralosa con vitamina C",
    "Biotic": "siete cepas probióticas con raíz de achicoria",
    "Colon Light": "hoja sen, cola de caballo, cocolmeca, orégano y picolinato de cromo",
    "Control One": "silimarina, catequinas, alcachofa, vinagre de manzana, fibra, vitamina C y cromo",
    "Control Fast": "tlanchalagua, cocolmeca y cola de caballo, con goji y Garcinia mangostana",
    "Energy Max": "guaraná, ginseng, damiana y vitaminas B1, B2, B6 y B12",
    "Fiber Tabs": "fibra de nopal, salvado de trigo y cáscara de soya, con hoja sen",
    "Memory Kids": "complejo B, hierro, zinc, magnesio y yodo, con vitaminas A, C y D",
    "Omega Plus": "ácidos grasos omega 3, 6 y 9, con EPA y Salvia hispanica",
    "Sweet Free": "wereke, cáscara sagrada y polinicotinato de cromo",
    "Star Bone": "glucosamina, condroitina, MSM y calcio de coral",
    "Fiber Balance": "psyllium, goma guar, cebada y trigo, con Lactobacillus acidophilus",
    "Power Milk": "suero de leche, caseína, soya y colágeno hidrolizado, con L-carnitina",
    "Power Shake": "suero de leche, aislado de soya y colágeno hidrolizado, con 12 vitaminas",
    "Rica Leche": "aislado de soya con calcio, zinc, vitaminas A y D y Lactobacillus acidophilus",
    "Super Leche": "fibra de maíz, soya y avena con calcio, magnesio, hierro, zinc y 12 vitaminas",
    "Star Coffe": "café con Ganoderma lucidum, L-carnitina, biotina y fosfato de potasio",
    "Shape Maker": "café descafeinado con Garcinia cambogia, té verde, L-carnitina y coenzima Q10",
    "Energy Gel": "árnica, alcanfor, glicerina y vitamina E en gel de uso externo para masaje",
    "Magic Gel": "malva, algas marinas, kelp, glicerina y vitamina E en gel cosmético de uso externo",
}

# Textos aprobados por la marca (2026-12-31): {producto: {intro, ingredientes: [[nombre, qué aporta]], sinergia}}. Los nutrientes
# van por su nombre, sin sustituirlos por palabras comunes. De aquí salen la ficha en imagen y la explicación por ingredientes;
# las fichas de product_details/ y docs/ repiten estos textos (lo vigila tests/test_fichas_cumplimiento.py).
APPROVED = json.loads((DETAILS_DIR / "fichas_aprobadas.json").read_text(encoding="utf-8"))
INGREDIENTS_EXPLAINED = {
    name: (" ".join(f"{ing}: {text}." for ing, text in sheet["ingredientes"]), sheet["sinergia"])
    for name, sheet in APPROVED.items()
}


# Cómo encaja cada producto en la rutina: (formato, momento). El momento sale del modo de uso declarado en su ficha.
_MEALS, _BREAKFAST = "antes de desayuno, comida y cena", "antes del desayuno"
_FREE = "sin un horario fijo en la etiqueta"
PRODUCT_ROUTINE = {
    "Bisxantone": ("Bebida con polifenoles y carotenoides para diluir", _MEALS),
    "Je Suis La Vie": ("Bebida con polifenoles y carotenoides para diluir", _MEALS),
    "Hecen Mangosteen": ("Bebida de Garcinia mangostana para diluir", _MEALS),
    "Sheyck Clorofila": ("Bebida de clorofila con menta para diluir", _MEALS),
    "Sheyck Clorofila Max": ("Bebida de clorofila con menta para diluir", _FREE),
    "Cardio Slim": ("Bebida de jamaica y plantas para diluir", _MEALS),
    "Breathe Strong": ("Jarabe de miel", "cada 4 horas, separado de los alimentos"),
    "Renover Shot": ("Spray de bolsillo", _MEALS),
    "Dulce Vida": ("Gotas para endulzar bebidas y recetas", "al gusto, en lugar de azúcar"),
    "Biotic": ("Cápsulas de probióticos", _BREAKFAST),
    "Colon Light": ("Capletas de hierbas con cromo", "después de los alimentos"),
    "Control One": ("Cápsulas de plantas con fibra", _BREAKFAST),
    "Control Fast": ("Capletas de extractos botánicos", _MEALS),
    "Energy Max": ("Capletas con vitaminas del complejo B y guaraná", "en ayunas"),
    "Fiber Tabs": ("Capletas de fibra", _MEALS),
    "Memory Kids": ("Tabletas de vitaminas y minerales", "después de la comida principal"),
    "Omega Plus": ("Cápsulas de omega 3, 6 y 9", _BREAKFAST),
    "Sweet Free": ("Capletas de plantas con cromo", _MEALS),
    "Star Bone": ("Cápsulas con calcio", _MEALS),
    "Fiber Balance": ("Polvo de fibra para preparar con agua", _FREE),
    "Power Milk": ("Batido de proteína", _MEALS),
    "Power Shake": ("Batido de proteína con vitaminas", "por la mañana o por la noche"),
    "Rica Leche": ("Bebida de soya en polvo", _FREE),
    "Super Leche": ("Bebida de cereales en polvo", _MEALS),
    "Star Coffe": ("Café sabor capuchino", "antes del desayuno o de la comida"),
    "Shape Maker": ("Café descafeinado con plantas", _BREAKFAST),
    "Energy Gel": ("Gel de uso externo para el masaje", "sobre la piel"),
    "Magic Gel": ("Gel cosmético para la piel", "por la mañana y por la noche"),
}


# Para quién se recomienda, siempre como un hábito que la persona quiere formar; nunca como efecto ("sirve para") ni por una
# enfermedad. Se lee después de "Se recomienda para ".
PRODUCT_RECOMMENDED = {
    "Bisxantone": "quienes quieren comer más variado y sumar antioxidantes y fibra prebiótica a cada comida",
    "Je Suis La Vie": "quienes quieren hacer del autocuidado un hábito diario, junto con una alimentación variada",
    "Hecen Mangosteen": "quienes quieren sumar antioxidantes, zinc y selenio a una alimentación variada",
    "Sheyck Clorofila": "quienes quieren tomar más agua y cambiar las bebidas azucaradas por una sin azúcar",
    "Sheyck Clorofila Max": "quienes quieren tomar más agua y cambiar las bebidas azucaradas por una sin azúcar",
    "Cardio Slim": "quienes quieren cambiar el refresco de la comida por una bebida sin azúcar y caminar más",
    "Breathe Strong": "quienes quieren retomar el hábito de la miel en casa",
    "Renover Shot": "quienes llevan días ocupados y quieren una rutina fácil de cumplir",
    "Dulce Vida": "quienes quieren dejar el azúcar de mesa sin renunciar a lo dulce",
    "Biotic": "quienes quieren sumar probióticos y prebióticos a su desayuno de todos los días",
    "Colon Light": "quienes quieren ordenar sus comidas, tomar más agua y comer más verdura, por un periodo corto",
    "Control One": "quienes quieren empezar el día con un desayuno ordenado y porciones más conscientes",
    "Control Fast": "quienes están formando el hábito de moverse más y comer a sus horas",
    "Energy Max": "quienes quieren una rutina de mañana constante: levantarse a la misma hora, desayunar y moverse",
    "Fiber Tabs": "quienes quieren sumar más fibra y más agua a su día",
    "Memory Kids": "quienes quieren completar una alimentación variada con vitaminas y minerales",
    "Omega Plus": "quienes quieren sumar ácidos grasos omega 3, 6 y 9 a su desayuno",
    "Sweet Free": "quienes quieren bajarle al azúcar y al refresco y comer a sus horas",
    "Star Bone": "quienes quieren moverse todos los días, a su ritmo, y sumar calcio a su alimentación",
    "Fiber Balance": "quienes quieren sumar más fibra y más agua a su día",
    "Power Milk": "quienes entrenan o quieren empezar, y buscan sumar proteína a su día",
    "Power Shake": "quienes quieren sumar proteína y vitaminas a una rutina activa",
    "Rica Leche": "quienes prefieren una bebida vegetal y quieren sumar proteína, calcio y vitamina D",
    "Super Leche": "personas adultas que quieren sumar fibra, vitaminas y minerales a su desayuno",
    "Star Coffe": "quienes disfrutan su café y quieren acompañarlo de una mañana activa",
    "Shape Maker": "quienes prefieren el café sin cafeína y están formando hábitos de alimentación y movimiento",
    "Energy Gel": "quienes quieren darse un momento de masaje y descanso al terminar el día",
    "Magic Gel": "quienes quieren una rutina constante de cuidado de la piel, por la mañana y por la noche",
}


def recommended_for(nombre: str) -> str:
    return f"Se recomienda para {PRODUCT_RECOMMENDED[nombre]}."


def routine(nombre: str) -> str:
    """Enfoque en una línea: qué formato es y en qué momento del día va."""
    return "{}, {}.".format(*PRODUCT_ROUTINE[nombre])


def ingredients_explained(nombre: str) -> str:
    """Explicación de un producto por sus ingredientes y cómo se complementan."""
    what, synergy = INGREDIENTS_EXPLAINED[nombre]
    return f"{recommended_for(nombre)} En la rutina: {routine(nombre)} Ingredientes: {what} Sinergia: {synergy}"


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
