"""Energy Gel es solo de uso externo: nada de lo que lee o envía TEO puede sugerir tomarlo.

Contiene alcohol, alcanfor y árnica. Sin red ni modelo; BD temporal.
"""
import asyncio
import hashlib
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import main
from product_images import _normalize

FICHA = (ROOT / "product_details" / "energy_gel.txt").read_text(encoding="utf-8")
FUENTES = ("Nuevas fichas de productos.txt", "I’AM protocolos Fichas tecnicas.txt")
# Advertencias válidas: se quitan antes de buscar, para que solo quede texto que sí sugiere tomarlo.
ADVERTENCIAS = re.compile(
    r"no ingerir|nunca se ingiere|no se ingiere|si alguien pregunta si puede tomarlo,? dile con claridad que no|"
    r"si ya lo ingirio,? indicale que contacte")
INGESTA = re.compile(
    r"\b(tom(a|e|ar|arlo|arse|ando)|beb(e|a|er|erlo)|ing(u)?i(e)?r(e|a|ir|io)\w*|ingerir\w*|trag(a|ar|arlo)|"
    r"consum(e|es|a|ir|irlo)|cucharad(a|as|ita|itas)|garganta|gargaras|jarabe|efecto interno|via oral|combustible|"
    r"dulce vida)\b")
# Foto anterior: página del catálogo con el texto "toma una cucharada de energy gel".
FOTO_RETIRADA = "554bbf58b58fd3fde518717f1cb7cf668010571ff45d11029e16b347570e3e59"


def sugiere_ingesta(texto: str):
    hallado = INGESTA.search(ADVERTENCIAS.sub(" ", _normalize(texto)))
    return hallado.group(0) if hallado else None


def menciones(texto: str) -> list:
    """Viñetas o renglones que hablan de Energy Gel."""
    return [b for b in re.split(r"\n(?=- )|\n\n", texto) if "energy gel" in _normalize(b)]


class EnergyGelUsoExterno(unittest.TestCase):
    def test_el_detector_reconoce_los_textos_retirados(self):
        for texto in ("para infección de garganta: 1 cucharada después de desayuno",
                      "Tambien se puede tomar una cucharada", "Aplicar o consumir ENERGY GEL tras el impacto",
                      "ENERGY GEL proporciona el combustible necesario"):
            self.assertIsNotNone(sugiere_ingesta(texto), texto)
        self.assertIsNone(sugiere_ingesta("Aplicar sobre la piel. NUNCA se ingiere, en ningún caso."))

    def test_ningun_prompt_sugiere_tomarlo(self):
        prompts = {n: v for n, v in vars(main).items() if isinstance(v, str) and "energy gel" in _normalize(v)}
        self.assertIn("SYSTEM_PROMPT", prompts)
        for nombre, prompt in prompts.items():
            for bloque in menciones(prompt):
                self.assertIsNone(sugiere_ingesta(bloque), f"{nombre}: {bloque[:200]}")

    def test_el_prompt_lo_declara_de_uso_externo(self):
        dosis = [b for b in menciones(main.SYSTEM_PROMPT) if b.startswith("- Energy Gel: USO EXTERNO ÚNICAMENTE")]
        self.assertEqual(len(dosis), 1)
        self.assertIn("NUNCA se ingiere, en ningún caso", dosis[0])

    def test_la_ficha_no_sugiere_tomarlo(self):
        for n, renglon in enumerate(FICHA.splitlines(), 1):
            self.assertIsNone(sugiere_ingesta(renglon), f"energy_gel.txt:{n}: {renglon[:200]}")
        self.assertIn("USO EXTERNO ÚNICAMENTE. NO INGERIR.", FICHA)

    def test_la_herramienta_entrega_la_advertencia(self):
        self.assertIn("NO INGERIR", asyncio.run(main._get_product_detail("energy gel")))

    def test_los_documentos_fuente_tampoco(self):
        for archivo in FUENTES:
            for renglon in (ROOT / archivo).read_text(encoding="utf-8").splitlines():
                if "energy gel" in _normalize(renglon):
                    self.assertIsNone(sugiere_ingesta(renglon), f"{archivo}: {renglon[:200]}")

    def test_la_foto_con_la_indicacion_no_vuelve(self):
        foto = (ROOT / "product_images" / "energy_gel.jpg").read_bytes()
        self.assertNotEqual(hashlib.sha256(foto).hexdigest(), FOTO_RETIRADA)


if __name__ == "__main__":
    unittest.main()
