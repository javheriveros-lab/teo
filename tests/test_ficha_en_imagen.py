"""TEO contesta corto y después el sistema manda la ficha técnica en imagen."""
import asyncio
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402

import compliance  # noqa: E402
import main  # noqa: E402
import product_sheets  # noqa: E402
from product_details import PRODUCT_DETAIL_FILES  # noqa: E402
from shipping import COMBO_PRODUCTS  # noqa: E402

TEL = "5215500000001"
TODAS = [("producto", n) for n in PRODUCT_DETAIL_FILES] + [("combo", k) for k in COMBO_PRODUCTS]
CORTA = "Se recomienda para quienes quieren formar una rutina de noche tranquila: el Combo Gojimenta. Enseguida te llega su ficha técnica."


class QueFicha(unittest.TestCase):
    def test_producto_preguntado(self):
        self.assertEqual(product_sheets.pick("¿para qué sirve Power Shake?", "Claro, te cuento."), [("producto", "Power Shake")])

    def test_combo_recomendado_no_repite_sus_productos(self):
        items = product_sheets.pick("no puedo dormir", CORTA)
        self.assertEqual([product_sheets.title(i) for i in items], ["Combo Gojimenta"])

    def test_platica_normal_y_datos_bancarios_no_llevan_ficha(self):
        self.assertEqual(product_sheets.pick("hola, ¿cómo estás?", "¡Hola! ¿Cómo te llamas?"), [])
        with patch.object(compliance, "has_bank_data", return_value=True):
            self.assertEqual(product_sheets.pick("no puedo dormir", CORTA), [])

    def test_enfermedad_fuerte_no_lleva_ficha(self):
        self.assertEqual(product_sheets.pick("tengo cáncer, ¿para qué sirve Bisxantone?", CORTA), [])

    def test_todas_se_dibujan_y_cumplen(self):
        for item in TODAS:
            with self.subTest(item):
                text = product_sheets.as_text(item)
                self.assertEqual(compliance.violations(text), [])
                self.assertIn("se recomienda para", text.lower())
                self.assertLess(len(text), 4096)
                data = product_sheets.render(item)
                self.assertLess(len(data), 5_000_000)
                self.assertEqual(Image.open(io.BytesIO(data)).format, "JPEG")


class Envio(unittest.TestCase):
    def setUp(self):
        main._SHEETS_SENT.clear()
        main._CONSULTED_SHEETS.clear()
        self.orden = []

    def enviar(self, user, reply, ok=True):
        async def imagen(*a):
            self.orden.append(("imagen", a[-1]))
            return ok

        async def texto(_c, _to, body):
            self.orden.append(("texto", body))
        with patch.object(main, "_upload_and_send_image", imagen), patch.object(main, "send_whatsapp_message", texto), \
                patch.object(product_sheets, "render", return_value=b"x"):
            asyncio.run(main._send_product_sheets(None, TEL, user, reply))

    def test_no_se_repite_salvo_que_la_pida_o_la_anuncie(self):
        sin_aviso = "El Combo Gojimenta se recomienda para quienes quieren una rutina de noche tranquila."
        self.enviar("no puedo dormir", sin_aviso)
        self.enviar("ok, ¿y luego?", sin_aviso)
        self.assertEqual(self.orden, [("imagen", "Ficha técnica · Combo Gojimenta")])
        self.enviar("mándame otra vez la ficha", sin_aviso)
        self.enviar("ok", CORTA)
        self.assertEqual(len(self.orden), 3)

    def test_si_la_imagen_falla_va_en_texto(self):
        self.enviar("no puedo dormir", CORTA, ok=False)
        self.assertEqual([k for k, _ in self.orden], ["imagen", "texto"])
        self.assertIn("Ficha técnica · Combo Gojimenta", self.orden[1][1])

    def test_primero_la_respuesta_y_luego_la_ficha(self):
        async def imagen(*a):
            self.orden.append("imagen")
            return True

        async def texto(_c, _to, body):
            self.orden.append(body)
        message = {"from": TEL, "id": "wamid.ficha", "type": "text", "text": {"body": "no puedo dormir"}}
        with patch.object(main, "_upload_and_send_image", imagen), patch.object(main, "send_whatsapp_message", texto), \
                patch.object(main, "get_ai_response", AsyncMock(return_value=CORTA)), \
                patch.object(main, "_passes_access_filter", AsyncMock(return_value=True)), \
                patch.object(main, "_ensure_identity_notice", AsyncMock()), \
                patch.object(main.voice_notes, "request", AsyncMock()), \
                patch.object(product_sheets, "render", return_value=b"x"):
            asyncio.run(main.process_webhook_event(
                {"entry": [{"changes": [{"value": {"messages": [message]}}]}]}, None))
        self.assertEqual(self.orden[-2:], [CORTA, "imagen"])


if __name__ == "__main__":
    unittest.main()
