"""Privacidad en logs: ni el texto del cliente o del equipo, ni la respuesta de TEO, ni el teléfono completo.

BD temporal, HTTP falso y modelo simulado (sin red ni tokens).
"""
import asyncio
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402
import storage  # noqa: E402

ALMA = main.CEO_PHONE_NUMBER
CLIENTE = "5215597775555"
SECRETO_EQUIPO = "la clienta Rosa toma metformina y es alérgica a la penicilina"
SECRETO_CLIENTE = "tengo diabetes y tomo insulina, mi INE es ABCD123456"
RESPUESTA = "Gracias por contarme lo de tu insulina, Rosa."


class FakeResponse:
    status_code, text = 200, "{}"

    def json(self):
        return {"messages": [{"id": "wamid.T"}]}


class FakeHttp:
    def __init__(self):
        self.sent = []

    async def post(self, url, headers=None, json=None, data=None, files=None):
        self.sent.append(json)
        return FakeResponse()


def text_reply(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))])


def event(phone, text):
    return {"entry": [{"changes": [{"value": {"messages": [
        {"from": phone, "id": f"wamid.{uuid.uuid4().hex}", "type": "text", "text": {"body": text}}]}}]}]}


class LogsSinContenido(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        self.http = FakeHttp()

    def assert_clean(self, logs, occasion, phone, *secrets):
        """Ningún log trae el texto; la línea de la ocasión trae el número enmascarado, nunca completo."""
        joined = "\n".join(logs.output)
        for secret in secrets:
            for fragment in (secret, secret[:25]):
                self.assertNotIn(fragment, joined)
        lines = [line for line in logs.output if occasion in line]
        self.assertTrue(lines, occasion)
        for line in lines:
            self.assertNotIn(phone[-10:], line)
            self.assertIn("…" + phone[-4:], line)

    def test_mensaje_del_equipo_no_imprime_su_texto(self):
        storage.touch_inbound(ALMA)
        storage.mark_staff_functions_explained(ALMA)
        model = mock.AsyncMock(return_value=text_reply("Anotado."))
        with mock.patch.object(main, "_create_chat_completion", model), \
                self.assertLogs("teo", level="INFO") as logs:
            asyncio.run(main._process_webhook_event(event(ALMA, SECRETO_EQUIPO), self.http))
        self.assert_clean(logs, "Mensaje del equipo recibido", ALMA, SECRETO_EQUIPO)

    def test_mensaje_del_cliente_y_respuesta_no_se_imprimen(self):
        model = mock.AsyncMock(return_value=text_reply(RESPUESTA))
        with mock.patch.object(main, "_create_chat_completion", model), \
                mock.patch.object(main, "_passes_access_filter", mock.AsyncMock(return_value=True)), \
                self.assertLogs("teo", level="INFO") as logs:
            asyncio.run(main._process_webhook_event(event(CLIENTE, SECRETO_CLIENTE), self.http))
        self.assert_clean(logs, "Mensaje recibido de", CLIENTE, SECRETO_CLIENTE, RESPUESTA)
        self.assert_clean(logs, "Respuesta generada por TEO", CLIENTE, SECRETO_CLIENTE, RESPUESTA)

    def test_avance_de_curso_no_imprime_el_resumen(self):
        storage.upsert_customer(CLIENTE, share_status="day1")
        with self.assertLogs("teo", level="INFO") as logs:
            result = asyncio.run(main._advance_share_course(CLIENTE, resumen_avance=SECRETO_CLIENTE))
        self.assertTrue(result.startswith("OK"))
        self.assert_clean(logs, "Avance de curso reportado", CLIENTE, SECRETO_CLIENTE)

class ErrorEnSegundoPlano(unittest.TestCase):
    def test_error_del_evento_se_registra_y_no_escapa_a_uvicorn(self):
        boom = mock.AsyncMock(side_effect=RuntimeError("fallo simulado"))
        with mock.patch.object(main, "_process_webhook_event", boom), \
                mock.patch.object(main.voice_notes, "flush", mock.AsyncMock()) as flush, \
                self.assertLogs("teo", level="ERROR") as logs:
            asyncio.run(main.process_webhook_event(event(CLIENTE, "hola"), FakeHttp()))  # no debe lanzar
        boom.assert_awaited_once()
        flush.assert_not_awaited()  # sin texto del turno no salen notas de voz
        self.assertIn("Error inesperado procesando un evento del webhook", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
