"""Avisos a CLIENTES fuera de la ventana de 24 h (client_window): remisiones, cotizaciones/envíos y pagos.

Dentro de la ventana todo sale igual que antes; fuera, nunca sale texto/imagen libre (evita 131047): el aviso se
guarda como 'cliente_en_espera', se avisa con teo_actualizacion_pedido (solo si CLIENT_UPDATE_TEMPLATE está
definida) y se entrega cuando el cliente escribe. BD temporal, cliente HTTP falso, sin red.
"""
import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402
import storage  # noqa: E402
import team_hours  # noqa: E402
import client_window  # noqa: E402
import belen_relay  # noqa: E402
import delivery_learning  # noqa: E402
import channel_config  # noqa: E402

CLIENTE = "5215591112222"
BELEN, ARACELI, ARMANDO = main.SALES_PHONE_NUMBER, main.ARA_PHONE_NUMBER, main.LOGISTICS_PHONE_NUMBER
NOON_WEDNESDAY = datetime(2026, 12, 9, 12, 0, tzinfo=team_hours.TIMEZONE)


class FakeResponse:
    def __init__(self, status=200):
        self.status_code = status
        self.text = "{}" if status < 400 else '{"error":{"code":132001}}'

    def json(self):
        return {"messages": [{"id": "wamid.T"}]}


class FakeHttp:
    def __init__(self, reject_templates=False):
        self.sent, self.reject_templates = [], reject_templates

    async def post(self, url, *args, **kwargs):
        payload = kwargs.get("json")
        self.sent.append(payload)
        rejected = self.reject_templates and payload.get("type") == "template"
        return FakeResponse(400 if rejected else 200)

    def to(self, phone):
        return [p for p in self.sent if p["to"][-10:] == phone[-10:]]


def run(coro):
    return asyncio.run(coro)


def set_last_inbound(phone, hours_ago):
    storage.touch_inbound(phone)
    with storage._connection() as conn:
        conn.execute("UPDATE inbound_activity SET last_at = datetime('now', ?) WHERE phone_last10 = ?",
                     (f"-{hours_ago} hours", phone[-10:]))


class ClientWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        self._clock = team_hours._cfg["clock"]
        team_hours.configure(clock=lambda: NOON_WEDNESDAY)
        client_window._last_ping.clear()
        os.environ.pop("CLIENT_UPDATE_TEMPLATE", None)
        with storage._connection() as conn:
            conn.execute("DELETE FROM held_messages")
            conn.execute("DELETE FROM inbound_activity")
        for staff in (BELEN, ARACELI, ARMANDO):          # el equipo está en horario y en ventana
            set_last_inbound(staff, 1)
        self.http = FakeHttp()

    def tearDown(self):
        team_hours.configure(clock=self._clock)
        os.environ.pop("CLIENT_UPDATE_TEMPLATE", None)

    def update(self, text="¡ya tengo cotizado tu envío!", **kw):
        return run(main._update_client(self.http, CLIENTE, text, kw.pop("tipo", "cotización de envío"),
                                       kw.pop("folio", "#152"), **kw))

    # (a) ventana abierta: el aviso normal sale tal cual
    def test_dentro_de_ventana_sale_normal(self):
        set_last_inbound(CLIENTE, 3)
        self.assertEqual(self.update(), "enviado")
        self.assertEqual([p["type"] for p in self.http.to(CLIENTE)], ["text"])
        self.assertEqual(client_window.pending(CLIENTE), [])

    # (b) ventana cerrada: no sale texto libre
    def test_fuera_de_ventana_sin_plantilla_solo_guarda(self):
        set_last_inbound(CLIENTE, 30)
        with self.assertLogs("teo.ventana_cliente", level="WARNING") as logs:
            self.assertEqual(self.update(), "en_espera")
        self.assertEqual(self.http.to(CLIENTE), [])
        self.assertEqual(len(client_window.pending(CLIENTE)), 1)
        self.assertIn("Sin CLIENT_UPDATE_TEMPLATE", "\n".join(logs.output))

    def test_cliente_que_nunca_escribio_cuenta_como_fuera(self):
        self.assertEqual(self.update(), "en_espera")
        self.assertEqual(self.http.to(CLIENTE), [])

    def test_fuera_de_ventana_con_plantilla_es_mx_y_sin_spam(self):
        os.environ["CLIENT_UPDATE_TEMPLATE"] = "teo_actualizacion_pedido"
        storage.upsert_customer(CLIENTE, name="María López")
        set_last_inbound(CLIENTE, 30)
        self.update(folio="#152")
        self.update("segundo aviso", folio="#152")               # mismo día: no se repite la plantilla
        sent = self.http.to(CLIENTE)
        self.assertEqual([p["type"] for p in sent], ["template"])
        tpl = sent[0]["template"]
        self.assertEqual((tpl["name"], tpl["language"]["code"]), ("teo_actualizacion_pedido", "es_MX"))
        params = [p["text"] for p in tpl["components"][0]["parameters"]]
        self.assertEqual(params, ["María", "cotización de envío", "#152"])
        self.assertNotIn(CLIENTE[-10:], " ".join(params))       # sin teléfono en la plantilla
        self.assertEqual(len(client_window.pending(CLIENTE)), 2)

    def test_plantilla_rechazada_por_meta_queda_guardada(self):
        os.environ["CLIENT_UPDATE_TEMPLATE"] = "teo_actualizacion_pedido"
        self.http = FakeHttp(reject_templates=True)
        set_last_inbound(CLIENTE, 30)
        with self.assertLogs("teo.ventana_cliente", level="WARNING") as logs:
            self.assertEqual(self.update(), "en_espera")
        self.assertEqual(len(client_window.pending(CLIENTE)), 1)
        self.assertIn("no aceptó la plantilla", "\n".join(logs.output))

    def test_al_escribir_recibe_lo_guardado_en_orden(self):
        set_last_inbound(CLIENTE, 30)
        self.update("primero", tipo="pedido")
        self.update("segundo", remember=False)
        storage.touch_inbound(CLIENTE)                             # el cliente escribe
        self.assertEqual(run(client_window.deliver_pending(self.http, CLIENTE)), 2)
        self.assertEqual([p["text"]["body"] for p in self.http.to(CLIENTE)], ["primero", "segundo"])
        self.assertEqual(client_window.pending(CLIENTE), [])
        self.assertEqual(run(client_window.deliver_pending(self.http, CLIENTE)), 0)   # no se repite

    def test_guardados_del_cliente_no_los_toca_el_loop_del_equipo(self):
        set_last_inbound(CLIENTE, 30)
        self.update()
        run(team_hours.tick(self.http))
        self.assertEqual(self.http.sent, [])                      # ni teo_turnos_pendientes ni texto

    def test_equipo_en_su_rol_sigue_su_camino(self):
        set_last_inbound(ARMANDO, 30)
        run(client_window.deliver(self.http, ARMANDO, "text", {"text": "x"}, tipo="pedido", folio="#1"))
        self.assertEqual(client_window.pending(ARMANDO), [])
        self.assertEqual(len(storage.list_held_messages(ARMANDO)), 1)  # lo retuvo team_hours, no client_window

    def test_opcion_de_envio_confirmada_respeta_la_ventana(self):
        set_last_inbound(CLIENTE, 30)
        run(delivery_learning._send_client(self.http, CLIENTE, "¡Listo! El equipo confirmó la opción que pediste"))
        self.assertEqual(self.http.to(CLIENTE), [])
        self.assertEqual(len(client_window.pending(CLIENTE)), 1)

    def test_nota_para_el_equipo(self):
        self.assertEqual(client_window.staff_note("enviado"), "")
        self.assertIn("quedó guardado", client_window.staff_note("en_espera"))

    def test_plantilla_declarada_para_la_herramienta(self):
        self.assertIn("teo_actualizacion_pedido", channel_config.discover_templates())


class RemissionWindowTests(ClientWindowTests.__bases__[0]):
    setUpClass = ClientWindowTests.setUpClass
    setUp = ClientWindowTests.setUp
    tearDown = ClientWindowTests.tearDown

    def remission(self):
        rid = storage.create_remission("media-123", "remisión", BELEN)
        return rid, storage.get_remission(rid)

    def test_remision_fuera_de_ventana(self):
        set_last_inbound(CLIENTE, 30)
        rid, _ = self.remission()
        self.assertEqual(run(belen_relay._deliver_remission(self.http, rid, CLIENTE, {"id": 152, "product": "Biotic"})),
                         "en_espera")
        self.assertEqual(self.http.to(CLIENTE), [])                              # el cliente no recibe imagen libre
        copy = [p for p in self.http.to(ARACELI) if p["type"] == "image"]
        self.assertEqual(len(copy), 1)                                           # Araceli la recibe YA
        self.assertIn("aún no la recibe", copy[0]["image"]["caption"])
        self.assertTrue(any("⏳" in p["text"]["body"] for p in self.http.to(BELEN) if p["type"] == "text"))
        self.assertEqual(storage.get_remission(rid)["status"], "en_espera_cliente")  # NO entregada

        storage.touch_inbound(CLIENTE)                                           # el cliente escribe
        run(client_window.deliver_pending(self.http, CLIENTE))
        img = [p for p in self.http.to(CLIENTE) if p["type"] == "image"]
        self.assertEqual(img[0]["image"]["id"], "media-123")
        self.assertEqual(storage.get_remission(rid)["status"], "enviada")
        self.assertTrue(any("ya le llegó" in p["text"]["body"] for p in self.http.to(BELEN) if p["type"] == "text"))
        self.assertEqual(len([p for p in self.http.to(ARACELI) if p["type"] == "image"]), 1)  # sin copia doble

    def test_remision_dentro_de_ventana_igual_que_antes(self):
        set_last_inbound(CLIENTE, 2)
        rid, _ = self.remission()
        self.assertEqual(run(belen_relay._deliver_remission(self.http, rid, CLIENTE, {"id": 152})), "ok")
        self.assertEqual([p["type"] for p in self.http.to(CLIENTE)], ["image"])
        copy = [p for p in self.http.to(ARACELI) if p["type"] == "image"]
        self.assertNotIn("aún no la recibe", copy[0]["image"]["caption"])
        self.assertEqual(storage.get_remission(rid)["status"], "enviada")


class SecondBatchTests(ClientWindowTests.__bases__[0]):
    """Inscripción confirmada, respuesta de Alma a un caso clínico y respuesta de Belén a puntos/comisiones."""
    setUpClass = ClientWindowTests.setUpClass
    setUp = ClientWindowTests.setUp
    tearDown = ClientWindowTests.tearDown

    def texts_to_client(self):
        return [p["text"]["body"] for p in self.http.to(CLIENTE) if p["type"] == "text"]

    def templates_to_client(self):
        return [[x["text"] for x in p["template"]["components"][0]["parameters"]]
                for p in self.http.to(CLIENTE) if p["type"] == "template"]

    def reply(self):
        storage.touch_inbound(CLIENTE)
        return run(client_window.deliver_pending(self.http, CLIENTE))

    # --- Inscripción confirmada ---
    def enrollment(self):
        eid = storage.create_enrollment(CLIENTE, full_name="Laura Pérez")
        storage.mark_enrollment_sent(eid)
        return eid

    def test_inscripcion_ventana_abierta(self):
        set_last_inbound(CLIENTE, 1)
        self.enrollment()
        result = run(main._confirm_enrollment(self.http, CLIENTE, "48 horas"))
        self.assertIn("Ya le avisé", result)
        self.assertTrue(any("inscripción como socio" in t for t in self.texts_to_client()))

    def test_inscripcion_ventana_cerrada_y_entrega(self):
        os.environ["CLIENT_UPDATE_TEMPLATE"] = "teo_actualizacion_pedido"
        set_last_inbound(CLIENTE, 30)
        eid = self.enrollment()
        result = run(main._confirm_enrollment(self.http, CLIENTE, "48 horas"))
        self.assertIn("quedó guardado", result)
        self.assertEqual(self.texts_to_client(), [])
        self.assertEqual(self.templates_to_client()[0][1:], ["inscripción", f"#{eid}"])
        self.assertEqual(self.reply(), 1)
        self.assertTrue(any("48 horas" in t for t in self.texts_to_client()))

    # --- Respuesta de Alma a un caso clínico ---
    def clinical(self):
        self._fmt = main._format_alma_response_for_customer

        async def fmt(phone, respuesta):                     # sin llamar a OpenRouter
            return f"Alma revisó tu caso: {respuesta}"
        main._format_alma_response_for_customer = fmt
        self.addCleanup(setattr, main, "_format_alma_response_for_customer", self._fmt)
        return storage.create_clinical_escalation(CLIENTE, "dolor de rodilla", "¿puede tomar X?")

    def test_caso_clinico_ventana_abierta(self):
        set_last_inbound(CLIENTE, 1)
        self.clinical()
        result = run(main._respond_clinical_case(self.http, CLIENTE, "tomar con alimentos"))
        self.assertIn("ya fue transmitida", result)
        self.assertEqual(self.texts_to_client(), ["Alma revisó tu caso: tomar con alimentos"])

    def test_caso_clinico_ventana_cerrada_sin_salud_en_plantilla(self):
        os.environ["CLIENT_UPDATE_TEMPLATE"] = "teo_actualizacion_pedido"
        set_last_inbound(CLIENTE, 30)
        case_id = self.clinical()
        result = run(main._respond_clinical_case(self.http, CLIENTE, "tomar con alimentos"))
        self.assertIn("guardé tu respuesta", result)
        self.assertEqual(self.texts_to_client(), [])
        params = self.templates_to_client()[0]
        self.assertEqual(params[1:], ["caso", f"#{case_id}"])
        self.assertNotIn("alimentos", " ".join(params))       # contenido de salud nunca en la plantilla
        self.assertEqual(self.reply(), 1)
        self.assertEqual(self.texts_to_client(), ["Alma revisó tu caso: tomar con alimentos"])

    def test_caso_clinico_sin_plantilla_log_limpio(self):
        set_last_inbound(CLIENTE, 30)
        self.clinical()
        with self.assertLogs("teo.ventana_cliente", level="WARNING") as logs:
            run(main._respond_clinical_case(self.http, CLIENTE, "tomar con alimentos"))
        self.assertEqual(self.http.to(CLIENTE), [])
        joined = "\n".join(logs.output)
        self.assertIn("caso #", joined)
        self.assertNotIn(CLIENTE, joined)                     # filtro de privacidad: sin teléfono completo

    # --- Respuesta de Belén a puntos / comisiones ---
    def conversation_rows(self, text):
        with storage._connection() as conn:
            return conn.execute("SELECT COUNT(*) FROM conversations WHERE content = ?", (text,)).fetchone()[0]

    def test_puntos_ventana_abierta(self):
        set_last_inbound(CLIENTE, 1)
        rid = storage.create_points_request(CLIENTE, "¿cuántos puntos tengo?", "puntos")
        result = run(belen_relay.answer_points(self.http, f"#{rid}", "1,250 puntos", BELEN))
        self.assertIn("✅", result)
        self.assertTrue(any("1,250 puntos" in t for t in self.texts_to_client()))
        self.assertEqual(storage.list_waiting_points_requests("puntos"), [])

    def test_comisiones_ventana_cerrada_y_entrega(self):
        os.environ["CLIENT_UPDATE_TEMPLATE"] = "teo_actualizacion_pedido"
        set_last_inbound(CLIENTE, 30)
        rid = storage.create_points_request(CLIENTE, "¿cuánto llevo de comisiones?", "comisiones")
        result = run(belen_relay.answer_commissions(self.http, f"#{rid}", "$3,400 este corte", BELEN))
        self.assertIn("⏳", result)
        self.assertEqual(self.texts_to_client(), [])
        self.assertEqual(self.templates_to_client()[0][1:], ["consulta de comisiones", f"#{rid}"])
        self.assertNotIn("3,400", " ".join(self.templates_to_client()[0]))   # el monto nunca en la plantilla
        self.assertEqual(storage.list_waiting_points_requests("comisiones"), [])  # Belén ya no la ve pendiente
        self.assertEqual(self.reply(), 1)
        delivered = [t for t in self.texts_to_client() if "$3,400" in t]
        self.assertEqual(len(delivered), 1)
        self.assertEqual(self.conversation_rows(delivered[0]), 1)              # queda en su historial


if __name__ == "__main__":
    unittest.main()


class AvisoPedidoTests(ClientWindowTests.__bases__[0]):
    """Plantilla vigente teo_aviso_pedido: {{1}} nombre, {{2}} folio, {{3}} estado del flujo. {{3}} es siempre una
    frase fija (client_window.ESTADOS): nunca montos, datos de salud ni teléfonos."""
    setUpClass = ClientWindowTests.setUpClass
    tearDown = ClientWindowTests.tearDown
    texts_to_client = SecondBatchTests.texts_to_client
    reply = SecondBatchTests.reply
    enrollment = SecondBatchTests.enrollment
    clinical = SecondBatchTests.clinical

    def setUp(self):
        ClientWindowTests.setUp(self)
        os.environ["CLIENT_UPDATE_TEMPLATE"] = "teo_aviso_pedido"
        set_last_inbound(CLIENTE, 30)                        # ventana cerrada: todo pasa por la plantilla

    def template(self):
        tpls = [p for p in self.http.to(CLIENTE) if p["type"] == "template"]
        self.assertEqual(len(tpls), 1)
        tpl = tpls[0]["template"]
        self.assertEqual((tpl["name"], tpl["language"]["code"]), ("teo_aviso_pedido", "es_MX"))
        params = [x["text"] for x in tpl["components"][0]["parameters"]]
        self.assertEqual(len(params), 3)
        self.assertNotIn(CLIENTE[-10:], " ".join(params))   # sin teléfono
        return params

    def test_remision_lista(self):
        rid = storage.create_remission("media-123", "remisión", BELEN)
        run(belen_relay._deliver_remission(self.http, rid, CLIENTE, {"id": 152, "product": "Biotic"}))
        self.assertEqual(self.template()[1:], ["#152", client_window.ESTADOS["remision"]])

    def test_cotizacion_de_envio_sin_montos(self):
        storage.upsert_customer(CLIENTE, name="María López")
        run(main._update_client(self.http, CLIENTE, "Opciones:\n- Estafeta: $189 (2 días)", "cotización de envío",
                                "#152"))
        params = self.template()
        self.assertEqual(params, ["María", "#152", "ya tenemos la cotización de tu envío"])
        self.assertNotIn("$", " ".join(params))

    def test_revision_de_comprobante(self):
        run(main._update_client(self.http, CLIENTE, "Revisamos tu comprobante y tuvimos un problema...", "pedido",
                                "#152"))
        self.assertEqual(self.template()[1:], ["#152", "ya revisamos tu comprobante de pago"])

    def test_inscripcion_registrada(self):
        eid = self.enrollment()
        run(main._confirm_enrollment(self.http, CLIENTE, "48 horas"))
        params = self.template()
        self.assertEqual(params[1:], [f"#{eid}", "tu inscripción quedó registrada"])
        self.assertNotIn("48", " ".join(params))

    def test_respuesta_de_especialista_sin_salud(self):
        case_id = self.clinical()
        run(main._respond_clinical_case(self.http, CLIENTE, "tomar con alimentos"))
        params = self.template()
        self.assertEqual(params[1:], [f"#{case_id}", "ya tienes la respuesta de nuestro especialista"])
        joined = " ".join(params).lower()
        for health in ("alimentos", "rodilla", "dolor"):
            self.assertNotIn(health, joined)
        self.assertEqual(self.reply(), 1)                     # el detalle llega al responder
        self.assertEqual(self.texts_to_client(), ["Alma revisó tu caso: tomar con alimentos"])

    def test_consulta_de_puntos_sin_cifras(self):
        rid = storage.create_points_request(CLIENTE, "¿cuántos puntos tengo?", "puntos")
        run(belen_relay.answer_points(self.http, f"#{rid}", "1,250 puntos", BELEN))
        params = self.template()
        self.assertEqual(params[1:], [f"#{rid}", "ya tenemos la respuesta a tu consulta de puntos"])
        self.assertNotIn("1,250", " ".join(params))

    def test_consulta_de_comisiones_sin_monto(self):
        rid = storage.create_points_request(CLIENTE, "¿cuánto llevo de comisiones?", "comisiones")
        run(belen_relay.answer_commissions(self.http, f"#{rid}", "$3,400 este corte", BELEN))
        params = self.template()
        self.assertEqual(params[2], "ya tenemos la respuesta a tu consulta de comisiones")
        self.assertNotIn("3,400", " ".join(params))

    def test_sin_folio_real_dice_en_curso(self):
        run(main._update_client(self.http, CLIENTE, "x", "pedido", "de tu compra"))
        self.assertEqual(self.template()[1], "en curso")

    def test_estado_explicito_y_tipo_desconocido(self):
        self.assertEqual(client_window.estado_for("pedido", "remision"), client_window.ESTADOS["remision"])
        self.assertEqual(client_window.estado_for("algo nuevo"), client_window.ESTADO_GENERICO)

    def test_estados_seguros_para_meta(self):
        for text in list(client_window.ESTADOS.values()) + [client_window.ESTADO_GENERICO]:
            self.assertFalse(any(c.isdigit() for c in text), text)      # sin montos ni teléfonos
            self.assertNotIn("$", text)
            self.assertNotIn("\n", text)
            self.assertNotIn("\t", text)

    def test_puente_anterior_conserva_su_formato(self):
        self.assertEqual(client_window.template_params("teo_actualizacion_pedido", "Ana", "pedido", "#1"),
                         ["Ana", "pedido", "#1"])

    def test_plantilla_declarada_para_la_herramienta(self):
        self.assertIn("teo_aviso_pedido", channel_config.discover_templates())
