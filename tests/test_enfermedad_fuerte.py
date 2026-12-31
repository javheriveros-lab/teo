"""Enfermedad fuerte: Belén se ofrece desde el primer mensaje y solo recibe los datos con un sí claro."""
import asyncio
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

import compliance
import main
import serious_care as care
import storage

storage.init_db()
_serie = iter(range(100, 999))


class Flujo(unittest.TestCase):
    def setUp(self):
        self.tel = f"5215577000{next(_serie)}"
        self.avisos, self.dichos, self.llega = [], [], True

    def di(self, text):
        async def avisar(_h, _to, body):
            self.avisos.append(body)
            return self.llega

        async def decir(_h, _to, body):
            self.dichos.append(body)
        n = len(self.dichos)
        with patch.dict(care._cfg, notify=avisar), patch.object(main, "send_whatsapp_message", decir):
            done = asyncio.run(care.handle(None, self.tel, text))
        self.assertEqual(done, len(self.dichos) > n)
        return self.dichos[-1] if done else None

    def test_se_ofrece_avisar_desde_el_primer_mensaje(self):
        self.assertEqual(self.di("Tengo cáncer, ¿para qué sirve Bisxantone?"), care.first_message())
        self.assertIn("¿Quieres que le avise a Belén para que ella te escriba?", self.dichos[0])
        self.assertEqual(self.avisos, [])

    def test_con_un_si_belen_recibe_los_datos(self):
        storage.upsert_customer(self.tel, name="Ana Prueba")
        self.di("Tengo cáncer, ¿para qué sirve Bisxantone?")
        self.assertEqual(self.di("Sí, por favor"), care.accepted_message())
        for part in ("Ana Prueba", self.tel, "cáncer", "Bisxantone"):
            self.assertIn(part, self.avisos[0])
        self.di("sí")
        self.assertEqual(len(self.avisos), 1)

    def test_sin_permiso_claro_no_se_avisa(self):
        for text in ("sí tengo médico", "no", "no le avises", "no quiero que me escriba", "gracias por escucharme", "si tomo medicamento"):
            with self.subTest(text):
                self.setUp()
                self.di("tengo lupus")
                self.di(text)
                self.di("sí")                       # ya no responde a la pregunta
                self.assertEqual(self.avisos, [])

    def test_lo_puede_pedir_despues(self):
        self.di("mi mamá está en diálisis")
        self.assertEqual(self.dichos[0], care.first_message(other=True))
        self.assertEqual(self.di("no gracias"), care.declined_message())
        self.assertEqual(self.di("mejor sí avísale a Belén"), care.accepted_message())
        self.assertIn("un familiar o conocido", self.avisos[0])

    def test_si_pregunta_por_un_producto_se_ofrece_belen_otra_vez(self):
        self.di("tengo cáncer")
        self.di("no")
        self.assertEqual(self.di("¿para qué sirve Power Shake?"), care.product_message())
        self.assertEqual(self.di("sí"), care.accepted_message())
        self.assertEqual(self.di("¿para qué sirve Omega Plus?"), care.product_message(notified=True))

    def test_si_el_aviso_falla_no_se_promete(self):
        self.llega = False
        self.di("tengo cáncer")
        self.assertEqual(self.di("sí"), care.failed_message())
        self.assertEqual(storage.get_serious_case(self.tel)["status"], care.OPEN)

    def test_urgencias_signos_y_lo_demas_no_entran(self):
        for text in ("creo que me está dando un infarto", "tengo cáncer y no puedo respirar", "quiero quitarme la vida"):
            self.assertIsNone(self.di(text))
            self.assertIn("911", compliance.urgent_note(text))
        for text in ("no tengo cáncer, solo cansancio", "tengo diabetes", "¿qué lleva la cancerina?", "mi signo es cáncer", "hola", "sí"):
            self.assertIsNone(self.di(text), text)
        self.assertFalse(care.has_case(self.tel))

    def test_textos_cumplen(self):
        for text in (care.first_message(), care.first_message(True), care.accepted_message(), care.declined_message(),
                     care.failed_message(), care.product_message(), care.product_message(True)):
            self.assertEqual(compliance.violations(text), [])
            self.assertEqual(compliance.for_client(text), text)
            for word in ("doctora", "protocolo", "no sé"):
                self.assertNotIn(word, text)

    def test_no_salen_fichas_ni_recomendaciones(self):
        self.di("tengo cáncer")
        self.di("no")
        with patch.object(main, "_upload_and_send_image", AsyncMock()) as img:
            asyncio.run(main._send_product_sheets(None, self.tel, "mándame la ficha de Power Shake", "Te mando su ficha técnica de Power Shake."))
        img.assert_not_called()
        self.assertIn("ERROR", asyncio.run(main._present_recommendation(None, self.tel, productos=["Power Shake"])))

    def test_solo_este_aviso_a_belen_lleva_el_telefono(self):
        storage.upsert_customer(self.tel, name="Ana Prueba")
        storage.log_message(self.tel, "user", "hola")

        def sale(to, body):
            return main._scrub_payload({"to": to, "type": "text", "text": {"body": body}})["text"]["body"]
        case = {"illness": "cáncer", "about_other": 0, "product": None}
        aviso = care.notice(self.tel, case)
        self.assertIn(self.tel, sale(main.SALES_PHONE_NUMBER, aviso))
        self.assertNotIn(self.tel, sale(main.CEDIS_PHONE_NUMBER, aviso))
        self.assertNotIn(self.tel, sale(main.SALES_PHONE_NUMBER, f"Cliente {self.tel}"))


if __name__ == "__main__":
    unittest.main()
