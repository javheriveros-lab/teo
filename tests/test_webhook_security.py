"""Seguridad del webhook de WhatsApp: firma de Meta y handshake de verificación.

Correr con:  python -m unittest discover -s tests -v
No usa red ni la base real: DB_DIR apunta a una carpeta temporal y el procesamiento
del mensaje se reemplaza por un registro en memoria.
"""
import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="teo_test_")
os.environ["DB_DIR"] = _TMP
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

FAKE_APP_SECRET = "app-secret-de-prueba"
BODY = json.dumps({"entry": [{"changes": [{"value": {"messages": [{"from": "5215500000000"}]}}]}]}).encode()


def _sign(raw: bytes, secret: str = FAKE_APP_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


class WebhookSignatureTests(unittest.TestCase):
    def setUp(self):
        self.received = []
        self._orig = (main.process_webhook_event, main.WHATSAPP_APP_SECRET, main.WEBHOOK_VERIFY_TOKEN)

        async def fake_process(body, http_client):
            self.received.append(body)

        main.process_webhook_event = fake_process
        main.app.state.http_client = object()
        self.client = TestClient(main.app)  # sin "with": no arranca loops ni la BD

    def tearDown(self):
        main.process_webhook_event, main.WHATSAPP_APP_SECRET, main.WEBHOOK_VERIFY_TOKEN = self._orig

    def post(self, headers=None, raw=BODY):
        return self.client.post("/webhook", content=raw, headers={"Content-Type": "application/json", **(headers or {})})

    def test_firma_valida_se_procesa(self):
        main.WHATSAPP_APP_SECRET = FAKE_APP_SECRET
        r = self.post({"X-Hub-Signature-256": _sign(BODY)})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.received), 1)

    def test_sin_firma_se_rechaza(self):
        main.WHATSAPP_APP_SECRET = FAKE_APP_SECRET
        r = self.post()
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.received, [])

    def test_firma_de_otro_secreto_se_rechaza(self):
        main.WHATSAPP_APP_SECRET = FAKE_APP_SECRET
        r = self.post({"X-Hub-Signature-256": _sign(BODY, "otro")})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.received, [])

    def test_cuerpo_alterado_se_rechaza(self):
        main.WHATSAPP_APP_SECRET = FAKE_APP_SECRET
        r = self.post({"X-Hub-Signature-256": _sign(BODY)}, raw=BODY.replace(b"5215500000000", b"5215511111111"))
        self.assertEqual(r.status_code, 403)

    def test_sin_secreto_configurado_mantiene_comportamiento_anterior(self):
        main.WHATSAPP_APP_SECRET = None
        r = self.post()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.received), 1)

    def test_json_invalido_se_ignora(self):
        main.WHATSAPP_APP_SECRET = None
        r = self.post(raw=b"no es json")
        self.assertEqual(r.json(), {"status": "ignored"})
        self.assertEqual(self.received, [])


class WebhookHandshakeTests(unittest.TestCase):
    def setUp(self):
        self._orig = main.WEBHOOK_VERIFY_TOKEN
        self.client = TestClient(main.app)

    def tearDown(self):
        main.WEBHOOK_VERIFY_TOKEN = self._orig

    def test_token_correcto_devuelve_challenge(self):
        main.WEBHOOK_VERIFY_TOKEN = "tok"
        r = self.client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "tok", "hub.challenge": "42"})
        self.assertEqual((r.status_code, r.text), (200, "42"))

    def test_token_incorrecto_403(self):
        main.WEBHOOK_VERIFY_TOKEN = "tok"
        r = self.client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "x", "hub.challenge": "42"})
        self.assertEqual(r.status_code, 403)

    def test_sin_token_configurado_no_se_verifica(self):
        main.WEBHOOK_VERIFY_TOKEN = None
        r = self.client.get("/webhook", params={"hub.mode": "subscribe", "hub.challenge": "42"})
        self.assertEqual(r.status_code, 403)


if __name__ == "__main__":
    unittest.main()
