"""Configuración del canal, privacidad en logs y herramienta de operación (tools/teo_whatsapp.py).

Sin red y sin la base real (DB_DIR temporal). Correr: python -m unittest discover -s tests -v
"""
import asyncio
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import channel_config as cc  # noqa: E402
import teo_whatsapp as tw  # noqa: E402

GOOD_ENV = {
    "OPENROUTER_API_KEY": "sk-or-xxxxxxxxxxxxxxxx", "WHATSAPP_TOKEN": "EAAGxxxxxxxxxxxxxxxxxxxx",
    "PHONE_NUMBER_ID": "123456789012345", "WEBHOOK_VERIFY_TOKEN": "verifica-123",
    "WHATSAPP_APP_SECRET": "abcdef0123456789", "WHATSAPP_BUSINESS_ACCOUNT_ID": "987654321",
    "GEMINI_API_KEY": "g", "DB_DIR": "/data", "META_GRAPH_API_VERSION": "v21.0",
    **{n: "5215512345678" for n in cc.STAFF_PHONES}, "MAX_MENSAJES_ORIENTACION": "6",
}


def errors(env):
    return {name for lvl, name, _ in cc.check_env(env) if lvl == "error"}


class CheckEnvTests(unittest.TestCase):
    def test_config_completa_sin_errores_ni_avisos(self):
        report = cc.check_env(GOOD_ENV)
        self.assertEqual([r for r in report if r[0] != "ok"], [])
        self.assertIn("LISTO", cc.summary_line(report))
        self.assertIn("firma de Meta activa", cc.summary_line(report))

    def test_faltan_requeridas(self):
        self.assertEqual(errors({}), {n for n, _ in cc.REQUIRED})

    def test_recomendadas_son_aviso_no_error(self):
        env = {k: v for k, v in GOOD_ENV.items() if k != "WHATSAPP_APP_SECRET"}
        self.assertEqual(errors(env), set())
        self.assertIn("INACTIVA", cc.summary_line(cc.check_env(env)))

    def test_formatos_invalidos(self):
        env = dict(GOOD_ENV, WHATSAPP_TOKEN="Bearer EAAGxxxx", PHONE_NUMBER_ID="+52 55 1234 5678",
                   META_GRAPH_API_VERSION="21", BELEN_PHONE="5512", MAX_MENSAJES_ORIENTACION="seis",
                   TEO_TEST_NUMBERS="5215512345678,123")
        self.assertEqual(errors(env), {"WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "META_GRAPH_API_VERSION",
                                       "BELEN_PHONE", "MAX_MENSAJES_ORIENTACION", "TEO_TEST_NUMBERS"})

    def test_numericas_vacias_o_decimales(self):
        self.assertEqual(errors(dict(GOOD_ENV, QUOTE_MAX_REMINDERS="")), {"QUOTE_MAX_REMINDERS"})
        self.assertEqual(errors(dict(GOOD_ENV, QUOTE_STALE_HOURS="1.5")), set())       # main.py usa float()
        self.assertEqual(errors(dict(GOOD_ENV, QUOTE_MAX_REMINDERS="1.5")), {"QUOTE_MAX_REMINDERS"})

    def test_reporte_nunca_incluye_secretos(self):
        text = json.dumps(cc.check_env(dict(GOOD_ENV, WHATSAPP_TOKEN="Bearer SECRETO123456")))
        for secret in ("SECRETO123456", "abcdef0123456789", "sk-or-xxxxxxxxxxxxxxxx", "verifica-123"):
            self.assertNotIn(secret, text)

    def test_mask_secret(self):
        self.assertEqual(cc.mask_secret("abcdefghijkl"), "••••ijkl (12 car.)")
        self.assertEqual(cc.mask_secret(""), "(vacía)")


class PrivacyTests(unittest.TestCase):
    def test_enmascara_telefonos_y_respeta_ids(self):
        text = "orden 152 de 5215512345678 y 5512349999; media 1234567890123456; wamid.HBgM5215512345678"
        out = cc.mask_phones_in_text(text)
        self.assertNotIn("5215512345678 ", out)
        self.assertIn("…5678", out)
        self.assertIn("…9999", out)
        self.assertIn("orden 152", out)
        self.assertIn("1234567890123456", out)       # IDs de medios de Meta no cambian
        self.assertIn("wamid.HBgM5215512345678", out)  # ids de mensaje tampoco

    def test_filtro_de_logging(self):
        record = logging.LogRecord("teo", logging.INFO, __file__, 1, "Mensaje recibido de %s: %s",
                                   ("5215512345678", "hola"), None)
        self.assertTrue(cc.PhoneMaskFilter().filter(record))
        self.assertEqual(record.getMessage(), "Mensaje recibido de …5678: hola")

    def test_filtro_se_puede_desactivar(self):
        self.assertFalse(cc.install_phone_masking({"LOG_MASK_PHONES": "false"}))

    def test_resumen_de_estados_sin_telefonos(self):
        summary, errs = cc.summarize_statuses([
            {"status": "delivered", "recipient_id": "5215512345678"},
            {"status": "failed", "recipient_id": "5215512345678",
             "errors": [{"code": 131047, "title": "Re-engagement message"}]},
        ])
        self.assertEqual(summary, "delivered:1 failed:1")
        self.assertEqual(errs, ["131047 Re-engagement message (a …5678) → fuera de la ventana de 24 h: requiere plantilla"])

    def test_fallo_indica_el_mensaje_que_lo_causo(self):
        cc.remember_outbound("wamid.Q1", {"type": "text", "to": "5215512345678",
                                          "text": {"body": "Cotización #1 cerrada para 5215511112222"}})
        _, errs = cc.summarize_statuses([{"id": "wamid.Q1", "status": "failed", "recipient_id": "5215512345678",
                                          "errors": [{"code": 131047, "title": "Re-engagement message"}]}])
        self.assertIn('mensaje: texto "Cotización #1 cerrada para …2222"', errs[0])
        self.assertNotIn("5215511112222", errs[0])


class DiscoveryTests(unittest.TestCase):
    def test_plantillas_del_codigo(self):
        names = cc.discover_templates(ROOT)
        for required in ("teo_comisiones_revision", "teo_comisiones_lider", "teo_turnos_pendientes"):
            self.assertIn(required, names)

    def test_numeros_del_equipo_por_defecto(self):
        defaults = cc.staff_default_phones(ROOT)
        self.assertTrue({"ARMANDO_PHONE", "BELEN_PHONE", "ARACELI_PHONE"} <= set(defaults))


class ToolTests(unittest.TestCase):
    def test_send_solo_a_numeros_de_prueba_o_equipo(self):
        env = {"TEO_TEST_NUMBERS": "5215511112222"}
        self.assertTrue(tw.send_allowed("+52 1 55 1111 2222", False, env))
        self.assertFalse(tw.send_allowed("5215599998888", False, env))
        self.assertTrue(tw.send_allowed("5215599998888", True, env))

    def test_payload_de_plantilla_igual_al_de_teo(self):
        p = tw.build_send_payload("+52 55 1111 2222", None, "teo_turnos_pendientes", ["Belén", "3"])
        self.assertEqual(p["to"], "525511112222")
        self.assertEqual(p["template"]["language"], {"code": "es_MX"})
        self.assertEqual([x["text"] for x in p["template"]["components"][0]["parameters"]], ["Belén", "3"])

    def test_simulate_y_verify_rechazan_urls_remotas(self):
        self.assertTrue(tw._check_local("http://127.0.0.1:8000/webhook", False))
        self.assertFalse(tw._check_local("https://teo.up.railway.app/webhook", False))
        self.assertTrue(tw._check_local("https://teo.up.railway.app/webhook", True))


class MainIntegrationTests(unittest.TestCase):
    """El webhook simulado por la herramienta pasa la verificación HMAC real de main.py."""

    @classmethod
    def setUpClass(cls):
        import main
        from fastapi.testclient import TestClient
        cls.main, cls.TestClient = main, TestClient

    def test_webhook_simulado_firmado_es_aceptado(self):
        main, received = self.main, []
        orig = (main.process_webhook_event, main.WHATSAPP_APP_SECRET)

        async def fake(body, http_client):
            received.append(body)

        try:
            main.process_webhook_event, main.WHATSAPP_APP_SECRET = fake, "secreto-sim"
            main.app.state.http_client = object()
            raw = json.dumps(tw.build_inbound_payload("5215500000000", "hola TEO")).encode()
            r = self.TestClient(main.app).post("/webhook", content=raw, headers={
                "Content-Type": "application/json", "X-Hub-Signature-256": tw.sign(raw, "secreto-sim")})
        finally:
            main.process_webhook_event, main.WHATSAPP_APP_SECRET = orig
        self.assertEqual(r.status_code, 200)
        msg = received[0]["entry"][0]["changes"][0]["value"]["messages"][0]
        self.assertEqual((msg["from"], msg["text"]["body"]), ("5215500000000", "hola TEO"))

    def test_aviso_de_estado_no_imprime_telefono_y_reporta_fallo(self):
        main = self.main
        orig = main.enrollment_flow.on_message_status

        async def noop(http_client, status):
            return None

        body = {"entry": [{"changes": [{"value": {"statuses": [
            {"id": "wamid.X", "status": "failed", "recipient_id": "5215512345678",
             "errors": [{"code": 131047, "title": "Re-engagement message"}]}]}}]}]}
        try:
            main.enrollment_flow.on_message_status = noop
            with self.assertLogs("teo", level="INFO") as logs:
                asyncio.run(main._process_webhook_event(body, None))
        finally:
            main.enrollment_flow.on_message_status = orig
        joined = "\n".join(logs.output)
        self.assertNotIn("5215512345678", joined)
        self.assertIn("failed:1", joined)
        self.assertIn("131047", joined)


if __name__ == "__main__":
    unittest.main()
