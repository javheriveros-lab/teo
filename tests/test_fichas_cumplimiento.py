"""Fichas para clientes (docs/fichas_tecnicas_*.md): lenguaje sin promesas de salud y datos iguales a los del código.

Sin red, modelo ni BD. Si cambia un precio o la composición de un combo, estas pruebas avisan que hay que actualizar
las fichas. No sustituye la revisión de un responsable sanitario.
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import compliance
from pricing import PUBLIC_PRICES, quote_public_price
from product_details import (
    INGREDIENTS_EXPLAINED,
    PRODUCT_DETAIL_FILES,
    PRODUCT_ROUTINE,
    find_product_detail,
    routine,
)
from product_images import _normalize
from shipping import COMBO_CODES, COMBO_PRODUCTS

PRODUCTOS = (ROOT / "docs" / "fichas_tecnicas_productos.md").read_text(encoding="utf-8")
COMBOS = (ROOT / "docs" / "fichas_tecnicas_combos.md").read_text(encoding="utf-8")

# Verbos absolutos o médicos, enfermedades y promesas. Se buscan sin acentos y en minúsculas.
PROHIBIDO = re.compile(
    r"\b(cur(a|an|ar|ativ\w*|acion)|previen\w*|preven\w*|elimin\w*|diagnos\w*|trata(n|r|mientos?)?|garanti\w*|"
    r"sana(n|r|cion)?|alivi\w*|combat\w*|regener\w*|desintoxic\w*|detoxific\w*|desinflam\w*|"
    r"antiinflamatori\w*|terapeutic\w*|clinic\w*|cientific\w*|milagro\w*|adelgaz\w*|quema\w*|rejuvenec\w*|"
    r"cancer\w{0,3}(?<!cancerina)|diabet\w*|hipertension|colesterol|trigliceridos|anemia|asma|migrana|colitis|gastritis|cistitis|"
    r"hemorroides|varices|varicosa|ulcera\w*|artritis|osteoporosis|fibrosis|diverticul\w*|alergias|obesidad|sobrepeso|"
    r"alzheimer|parkinson|prostat\w*|depresion|ansiedad|insomnio|telomer\w*|cofepris|paciente|100\s*%)\b")

# Ficha -> combos del catálogo con esa composición (los nombres internos no se muestran al cliente).
FICHAS_DE_COMBOS = COMBO_CODES


# Dos claves de PUBLIC_PRICES para el mismo producto.
ALIAS = {"super leche sin lactosa": "super leche", "shape maker cafe": "shape maker"}


def fichas(texto: str) -> dict:
    partes = re.split(r"^## ", texto, flags=re.MULTILINE)[1:]
    return {p.split("\n", 1)[0].strip(): p for p in partes if "**Precio público" in p}


def productos_de(ficha: str) -> list:
    filas = [f for f in ficha.splitlines() if f.startswith("| ")][1:]
    return [_normalize(f.split("|")[1]) for f in filas]


def pesos(n) -> str:
    return f"${n:,.0f} MXN"


def clave_precio(nombre: str) -> str:
    """Nombre de la ficha -> clave más larga de PUBLIC_PRICES que contiene."""
    norm = _normalize(nombre)
    clave = max((k for k in PUBLIC_PRICES if _normalize(k) in norm), key=len)
    return ALIAS.get(clave, clave)


class Lenguaje(unittest.TestCase):
    def test_sin_terminos_de_riesgo(self):
        for nombre, texto in (("productos", PRODUCTOS), ("combos", COMBOS)):
            for n, linea in enumerate(texto.splitlines(), 1):
                hallado = PROHIBIDO.search(_normalize(linea))
                self.assertIsNone(hallado, f"{nombre}:{n}: {hallado and hallado.group(0)!r} en {linea[:120]}")

    def test_el_filtro_detecta_frases_de_riesgo(self):
        for frase in ("Cura la gripe", "previene infecciones", "elimina toxinas", "tratamiento natural",
                      "resultados garantizados", "apoyo contra el cáncer", "ideal para diabéticos", "Combo Úlcera Varicosa"):
            self.assertIsNotNone(PROHIBIDO.search(_normalize(frase)), frase)
        self.assertIsNone(PROHIBIDO.search(_normalize("cancerina (planta)")))

    def test_cada_ficha_lleva_leyenda_y_advertencias(self):
        for titulo, ficha in {**fichas(PRODUCTOS), **fichas(COMBOS)}.items():
            with self.subTest(titulo):
                self.assertRegex(ficha, r"(?i)no (es un|son) medicamentos?")
                for dato in ("**Advertencias:**", "menores de edad", "embarazo", "lactancia", "condición médica",
                             "profesional de la salud", "alergia"):
                    self.assertIn(dato, ficha)

    def test_energy_gel_nunca_se_sugiere_tomado(self):
        self.assertIn("no se ingiere en ningún caso", fichas(PRODUCTOS)["Energy Gel"])
        for titulo, ficha in fichas(COMBOS).items():
            if "Energy Gel" in titulo:
                self.assertIn("Energy Gel es de uso externo: no se ingiere", ficha)


class DatosDelCatalogo(unittest.TestCase):
    def test_todos_los_productos_y_sus_precios(self):
        todas = fichas(PRODUCTOS)
        nombres = {_normalize(t) for t in todas}
        for producto in PRODUCT_DETAIL_FILES:
            self.assertTrue(any(_normalize(producto) in n for n in nombres), producto)
        for titulo, ficha in todas.items():
            self.assertIn(f"**Precio público:** {pesos(PUBLIC_PRICES[clave_precio(titulo)])}", ficha)

    def test_todos_los_combos_con_su_composicion_y_precio(self):
        por_clave = {t.split(" · ")[0]: f for t, f in fichas(COMBOS).items()}
        self.assertEqual(set(por_clave), set(FICHAS_DE_COMBOS))
        self.assertEqual(sorted(c for cs in FICHAS_DE_COMBOS.values() for c in cs), sorted(COMBO_PRODUCTS))
        for clave, combos in FICHAS_DE_COMBOS.items():
            ficha = por_clave[clave]
            for combo in combos:
                with self.subTest(f"{clave} {combo}"):
                    self.assertEqual(sorted(clave_precio(p) for p in productos_de(ficha)),
                                     sorted(clave_precio(p) for p in COMBO_PRODUCTS[combo]))
                    total, _ = quote_public_price(combo)
                    self.assertIn(f"**Precio público del combo:** {pesos(total)}", ficha)


class IngredientesYSinergia(unittest.TestCase):
    """Cada ficha explica el producto por sus ingredientes y cómo se complementan, no por beneficios."""

    def test_productos(self):
        self.assertEqual(set(INGREDIENTS_EXPLAINED), set(PRODUCT_DETAIL_FILES))
        self.assertEqual(set(PRODUCT_ROUTINE), set(PRODUCT_DETAIL_FILES))
        for producto, (aporta, sinergia) in INGREDIENTS_EXPLAINED.items():
            with self.subTest(producto):
                self.assertEqual(compliance.violations(f"{producto}: {aporta} {sinergia}"), [])
                ficha = find_product_detail(producto)[1]
                self.assertEqual(compliance.violations(f"{producto}: {routine(producto)}"), [])
                self.assertIn(f"En tu rutina: {routine(producto)}\n", ficha)
                self.assertIn(f"- **En tu rutina:** {routine(producto)}\n", PRODUCTOS)
                self.assertIn(f"Qué aporta cada ingrediente: {aporta}\nSinergia de ingredientes: {sinergia}\n", ficha)
                self.assertIn(f"- **Qué aporta cada ingrediente:** {aporta}\n- **Sinergia de ingredientes:** {sinergia}\n", PRODUCTOS)

    def test_combos(self):
        por_clave = {t.split(" · ")[0]: f for t, f in fichas(COMBOS).items()}
        for clave, (combo, *_) in COMBO_CODES.items():
            with self.subTest(clave):
                sinergia = compliance.combo_synergy(combo)
                self.assertEqual(compliance.violations(f"{compliance.client_name(combo)}: {compliance.combo_explained(combo)}"), [])
                self.assertIn(f"**Qué aporta cada producto:** {compliance.combo_ingredients(combo)}\n", por_clave[clave])
                self.assertIn(f"**Sinergia de ingredientes:** {sinergia}\n", por_clave[clave])
                self.assertIn(f"**Momentos del día:** {compliance.combo_routine(combo)}\n", por_clave[clave])
                for producto in COMBO_PRODUCTS[combo]:      # ningún producto queda sin explicar
                    self.assertIn(compliance.product_label(producto), sinergia)
                self.assertIn(sinergia, compliance.combo_note(compliance.client_name(combo)))


if __name__ == "__main__":
    unittest.main()
