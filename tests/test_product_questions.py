"""Preguntas de producto ("¿para qué sirve Control One?"): TEO contesta directo, sin interrogatorio clínico.

BD temporal, HTTP falso y modelo simulado (sin red ni tokens).
"""
import asyncio
import json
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
import product_intent  # noqa: E402
import storage  # noqa: E402

ALMA = main.CEO_PHONE_NUMBER
CLIENTE = "5215597774444"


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

    def texts_to(self, phone):
        return [p["text"]["body"] for p in self.sent
                if p and p.get("type") == "text" and p["to"][-10:] == phone[-10:]]


def text_reply(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))])


def tool_reply(name, args):
    call = SimpleNamespace(id="call_1", function=SimpleNamespace(name=name, arguments=json.dumps(args)))
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[call]))])


def run(coro):
    return asyncio.run(coro)


EXPLICACION = ("Control One es un suplemento alimenticio con fibra, vitamina C y cromo: se toman 2 cápsulas al día antes "
               "del desayuno con un vaso de agua.")


class DetectorDeConsulta(unittest.TestCase):
    def test_variaciones_de_control_one(self):
        for text in ("¿Para qué sirve Control One?", "para que sirve el control one", "¿Cómo sirve Control One?",
                     "Cómo funciona Control One", "¿Qué es el Control One?", "CONTROL ONE para que sirve",
                     "explícame Control One", "¿qué beneficios tiene control one?", "¿Cómo se toma Control One?"):
            self.assertEqual(product_intent.product_asked(text), "Control One", text)

    def test_otros_productos_del_catalogo(self):
        self.assertEqual(product_intent.product_asked("¿para qué sirve el Bisxantone?"), "Bisxantone")
        self.assertEqual(product_intent.product_asked("como funciona control fast"), "Control Fast")

    def test_no_es_consulta_de_producto(self):
        for text in ("hola", "quiero comprar Control One", "Control One", "¿para qué sirve el ejercicio?",
                     "me duele la panza"):
            self.assertIsNone(product_intent.product_asked(text), text)
            self.assertEqual(product_intent.note(text), "")

    def test_nota_responde_primero_sin_interrogatorio(self):
        note = product_intent.note("¿Para qué sirve Control One?")
        self.assertIn("Responde PRIMERO y directo", note)
        self.assertIn("NO es recomendarlo", note)
        self.assertIn("No pidas síntomas", note)
        self.assertIn('obtener_detalle_producto` con "Control One"', note)
        self.assertIn("por sus ingredientes y su sinergia, no por beneficios", note)
        self.assertIn("Cardo mariano: aporta silimarina", note)
        self.assertIn("En la rutina: Cápsulas de plantas con fibra, antes del desayuno.", note)
        for texto in (note, main.SYSTEM_PROMPT, main.compliance.combo_note("combo vitafruta")):
            self.assertIn(main.compliance.ANSWER_FORMAT, texto)
        self.assertNotIn("sinergias ni efectos", main.SYSTEM_PROMPT)

    def test_la_ficha_de_un_combo_se_explica_por_sus_ingredientes(self):
        for nombre in ("Combo Biological Code", "combo detox"):
            ficha = asyncio.run(main._get_product_detail(nombre))
            self.assertIn("ficha de Combo Biological Code", ficha)
            self.assertIn("Sinergia: Fiber Tabs pone fibra", ficha)
            self.assertIn("$1,720 MXN", ficha)

    def test_si_trae_una_condicion_se_permite_preguntar_despues(self):
        note = product_intent.note("¿Para qué sirve Control One? tengo gastritis")
        self.assertIn("DESPUÉS de explicar", note)
        self.assertNotIn("No pidas síntomas", note)


class ReglasDelPrompt(unittest.TestCase):
    def test_regla_2_exceptua_explicar_un_producto(self):
        self.assertIn("explicar qué es, para qué sirve o cómo funciona un producto NO es recomendarlo",
                      main.SYSTEM_PROMPT)

    def test_regla_1_ya_no_manda_al_cierre_consultivo(self):
        self.assertNotIn("respóndele (ver REGLA 3)", main.SYSTEM_PROMPT)

    def test_prompt_de_alma_distingue_producto_de_caso_clinico(self):
        self.assertIn("PREGUNTAS DE PRODUCTO", main.STAFF_ALMA_PROMPT)
        self.assertIn("Eso NO es un caso clínico", main.STAFF_ALMA_PROMPT)


class AlmaPreguntaPorControlOne(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        storage.touch_inbound(ALMA)
        storage.mark_staff_functions_explained(ALMA)
        self.http = FakeHttp()

    def send(self, text):
        body = {"entry": [{"changes": [{"value": {"messages": [
            {"from": ALMA, "id": f"wamid.{uuid.uuid4().hex}", "type": "text", "text": {"body": text}}]}}]}]}
        run(main._process_webhook_event(body, self.http))

    def test_responde_con_la_ficha_y_no_abre_caso_clinico(self):
        model = mock.AsyncMock(side_effect=[tool_reply("obtener_detalle_producto", {"producto": "Control One"}),
                                            text_reply(EXPLICACION)])
        with mock.patch.object(main, "_create_chat_completion", model), \
                mock.patch.object(main, "_respond_clinical_case", mock.AsyncMock()) as clinical:
            self.send("¿Para qué sirve Control One?")
        clinical.assert_not_awaited()
        self.assertEqual(self.http.texts_to(ALMA)[-1], EXPLICACION)

        first = model.await_args_list[0].kwargs
        self.assertIn("obtener_detalle_producto", [t["function"]["name"] for t in first["tools"]])
        self.assertTrue(any("CONSULTA DE PRODUCTO (Control One)" in m["content"]
                            for m in first["messages"] if m["role"] == "system"))
        followup = model.await_args_list[1].kwargs["messages"]
        tool_msg = next(m for m in followup if m["role"] == "tool")
        self.assertIn("ficha técnica completa de Control One", tool_msg["content"])  # usa la ficha real
        self.assertNotIn("tools", model.await_args_list[1].kwargs)

    def test_caso_clinico_sigue_funcionando(self):
        model = mock.AsyncMock(return_value=tool_reply(
            "responder_caso_clinico", {"telefono_cliente": "Marta López", "respuesta_tecnica": "Que tome agua."}))
        clinical = mock.AsyncMock(return_value="Listo, se lo transmití.")
        with mock.patch.object(main, "_create_chat_completion", model), \
                mock.patch.object(main, "_resolve_staff_refs", return_value=None), \
                mock.patch.object(main, "_respond_clinical_case", clinical):
            self.send("Para Marta López: que tome agua.")
        clinical.assert_awaited_once()
        self.assertEqual(model.await_count, 1)                 # sin segunda redacción: se transmite tal cual
        self.assertEqual(self.http.texts_to(ALMA)[-1], "Listo, se lo transmití.")
        self.assertFalse(any("CONSULTA DE PRODUCTO" in m["content"]
                             for m in model.await_args.kwargs["messages"] if m["role"] == "system"))


class ClientePreguntaPorProducto(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        main._CONVERSATIONS.pop(CLIENTE, None) if hasattr(main, "_CONVERSATIONS") else None
        self.http = FakeHttp()

    def ask(self, text):
        model = mock.AsyncMock(return_value=text_reply(EXPLICACION))
        with mock.patch.object(main, "_create_chat_completion", model):
            reply = run(main.get_ai_response(self.http, CLIENTE, text))
        return reply, model.await_args.kwargs["messages"]

    def test_consulta_de_producto_agrega_la_nota(self):
        reply, messages = self.ask("¿Cómo funciona Control One?")
        self.assertTrue(reply.startswith(EXPLICACION))
        self.assertIn("no son medicamentos", reply)      # leyenda la primera vez que se habla de un producto
        notes = [m["content"] for m in messages if m["role"] == "system"]
        self.assertTrue(any("CONSULTA DE PRODUCTO (Control One)" in n for n in notes))

    def test_mensaje_normal_sin_nota(self):
        _, messages = self.ask("hola, buenas tardes")
        self.assertFalse(any("CONSULTA DE PRODUCTO" in m["content"] for m in messages if m["role"] == "system"))


if __name__ == "__main__":
    unittest.main()
