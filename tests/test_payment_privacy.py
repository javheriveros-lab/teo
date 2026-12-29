"""Pagos duplicados (alerta a Araceli) y aviso de privacidad antes de pedir INE/selfie.

BD temporal, HTTP falso, sin red ni modelo: la descarga de la imagen y la lectura del comprobante se simulan.
"""
import asyncio
import os
import sys
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402
import storage  # noqa: E402
import team_hours  # noqa: E402
import enrollment_flow  # noqa: E402
import payment_guard  # noqa: E402

CLIENTE, OTRO = "5215597771111", "5215597772222"
PROSPECTO = "5215597773333"
ARACELI = main.ARA_PHONE_NUMBER
NOON_WEDNESDAY = datetime(2026, 12, 9, 12, 0, tzinfo=team_hours.TIMEZONE)
VISION_OK = "Monto: $1,330\nBanco: BBVA\nReferencia/folio: 0098 7766 5544\nFecha: 09/12/2026"
VISION_BOTTLE = "Monto: no legible\nBanco: no legible\nReferencia/folio: no legible\nFecha: no legible"


class FakeResponse:
    def __init__(self):
        self.status_code = 200
        self.text = "{}"

    def json(self):
        return {"messages": [{"id": "wamid.T"}]}


class FakeHttp:
    def __init__(self, fail_templates=False):
        self.sent, self.fail_templates = [], fail_templates

    async def post(self, url, headers=None, json=None, data=None, files=None):
        self.sent.append(json)
        if self.fail_templates and (json or {}).get("type") == "template":
            r = FakeResponse()
            r.status_code = 400
            return r
        return FakeResponse()

    def texts_to(self, phone):
        return [p["text"]["body"] for p in self.sent
                if p and p.get("type") == "text" and p["to"][-10:] == phone[-10:]]

    def images_to(self, phone):
        return [p for p in self.sent if p and p.get("type") == "image" and p["to"][-10:] == phone[-10:]]

    def buttons_to(self, phone):
        return [p["interactive"] for p in self.sent
                if p and p.get("type") == "interactive" and p["to"][-10:] == phone[-10:]]


def run(coro):
    return asyncio.run(coro)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        self._clock = team_hours._cfg["clock"]
        team_hours.configure(clock=lambda: NOON_WEDNESDAY)
        with storage._connection() as conn:
            for phone in (CLIENTE, OTRO, PROSPECTO):
                conn.execute("DELETE FROM orders WHERE substr(phone, -10) = ?", (phone[-10:],))
                conn.execute("DELETE FROM enrollments WHERE substr(phone, -10) = ?", (phone[-10:],))
                conn.execute("DELETE FROM conversations WHERE substr(phone, -10) = ?", (phone[-10:],))
            conn.execute("DELETE FROM payment_alerts") if conn.execute(
                "SELECT name FROM sqlite_master WHERE name = 'payment_alerts'").fetchone() else None
            conn.execute("DELETE FROM held_messages")
        for phone in (CLIENTE, OTRO, PROSPECTO, ARACELI, *main.CONTROL_PHONE_NUMBERS):
            storage.touch_inbound(phone)
        self.http = FakeHttp()
        self.image = b"comprobante-1"
        self.vision = VISION_OK
        self._patches = [
            mock.patch.object(team_hours, "turn_if_unavailable", return_value=None),
            mock.patch.object(main, "_download_whatsapp_media", mock.AsyncMock(side_effect=lambda *a: self.image)),
            mock.patch.object(main.vision, "analyze_payment_proof",
                              mock.AsyncMock(side_effect=lambda *a: self.vision)),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        team_hours.configure(clock=self._clock)

    def order_waiting_payment(self, phone=CLIENTE):
        order_id = storage.create_quote(phone, product="Combo Detox", amount_expected="$1,250")
        storage.set_shipping_choice(order_id, "Metro", 80, "mañana")
        return storage.get_order(order_id)

    def send_image(self, phone=CLIENTE, media_id="MEDIA-A"):
        body = {"entry": [{"changes": [{"value": {"messages": [
            {"from": phone, "id": f"wamid.{uuid.uuid4().hex}", "type": "image",
             "image": {"id": media_id, "mime_type": "image/jpeg"}}]}}]}]}
        run(main._process_webhook_event(body, self.http))

    def alerts(self):
        return [t for t in self.http.texts_to(ARACELI) if "Posible pago duplicado" in t]

    def control_summaries(self):
        return [t for c in main.CONTROL_PHONE_NUMBERS for t in self.http.texts_to(c) if "Nuevo pago reportado" in t]


class PagosDuplicados(Base):
    def test_comprobante_normal_sin_alerta(self):
        order = self.order_waiting_payment()
        self.send_image()
        updated = storage.get_order(order["id"])
        self.assertEqual(updated["status"], "en_revision")
        self.assertTrue(updated["proof_hash"])
        self.assertEqual(updated["proof_reference"], "009877665544")
        self.assertIsNone(updated["duplicate_of"])
        self.assertEqual(self.alerts(), [])
        self.assertTrue(all("REUTILIZADO" not in t for t in self.control_summaries()))

    def test_mismo_comprobante_en_otro_pedido_alerta_a_araceli(self):
        first = self.order_waiting_payment(OTRO)
        self.send_image(OTRO, "MEDIA-OTRO")
        second = self.order_waiting_payment(CLIENTE)
        self.send_image(CLIENTE, "MEDIA-CLIENTE")  # misma imagen y referencia
        flagged = storage.get_order(second["id"])
        self.assertEqual(flagged["duplicate_of"], first["id"])
        self.assertTrue(any(f"coincide con el del pedido #{first['id']}" in t for t in self.control_summaries()))
        alerts = self.alerts()
        self.assertEqual(len(alerts), 1)
        self.assertIn(f"Pedido: #{second['id']}", alerts[0])
        self.assertIn(f"Coincide con: pedido #{first['id']}", alerts[0])
        self.assertIn("TEO no autorizó nada", alerts[0])
        self.assertNotIn(CLIENTE[-10:], alerts[0])        # sin teléfonos de clientes
        self.assertNotIn("009877665544", alerts[0])       # solo los últimos 4 de la referencia
        self.assertIn("…5544", alerts[0])
        self.assertTrue(any("Ya recibí tu comprobante" in t for t in self.http.texts_to(CLIENTE)))  # sin acusar

    def test_misma_referencia_con_otra_imagen_tambien_cuenta(self):
        first = self.order_waiting_payment(OTRO)
        self.send_image(OTRO, "MEDIA-OTRO")
        self.image = b"captura-editada"  # imagen distinta, misma referencia bancaria
        second = self.order_waiting_payment(CLIENTE)
        self.send_image(CLIENTE, "MEDIA-CLIENTE")
        self.assertEqual(storage.get_order(second["id"])["duplicate_of"], first["id"])

    def test_segunda_foto_en_rafaga_no_va_dos_veces_a_control(self):
        order = self.order_waiting_payment()
        stale = dict(order)  # ambos eventos vieron el pedido en 'pendiente_pago'
        self.assertTrue(storage.claim_order_proof(order["id"], "MEDIA-A"))  # el primero ganó y aún se procesa
        run(main._handle_payment_proof(self.http, CLIENTE, {"id": "MEDIA-B"}, stale))
        self.assertEqual(self.control_summaries(), [])
        self.assertEqual(self.alerts(), [])
        self.assertIn("No hace falta mandarlo de nuevo ni volver a pagar", self.http.texts_to(CLIENTE)[-1])

    def test_reenvio_del_mismo_comprobante_no_alerta(self):
        self.order_waiting_payment()
        self.send_image(media_id="MEDIA-A")
        self.send_image(media_id="MEDIA-A2")  # misma imagen
        self.assertEqual(len(self.control_summaries()), len(main.CONTROL_PHONE_NUMBERS))
        self.assertEqual(self.alerts(), [])
        self.assertIn("Ya tengo tu comprobante", self.http.texts_to(CLIENTE)[-1])

    def test_otro_comprobante_distinto_alerta_una_vez_por_rafaga(self):
        order = self.order_waiting_payment()
        self.send_image(media_id="MEDIA-A")
        self.image = b"segundo-pago"
        self.send_image(media_id="MEDIA-B")
        self.image = b"tercer-intento"
        self.send_image(media_id="MEDIA-C")
        alerts = self.alerts()
        self.assertEqual(len(alerts), 1)  # antirrepetición
        self.assertIn("ya tenía uno en revisión", alerts[0])
        self.assertEqual(len(self.http.images_to(ARACELI)), 1 + 1)  # comprobante original (Control) + el nuevo
        self.assertEqual(storage.get_order(order["id"])["status"], "en_revision")
        self.assertEqual(len(self.control_summaries()), len(main.CONTROL_PHONE_NUMBERS))  # no se reenvió
        self.assertIn("no hace falta volver a pagar", self.http.texts_to(CLIENTE)[-1])

    def test_pedido_autorizado_no_avanza_dos_veces(self):
        order = self.order_waiting_payment()
        self.send_image()
        control = sorted(main.CONTROL_PHONE_NUMBERS)[0]
        ok = run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=True, aprobado_por=control))
        self.assertIn("autorizado", ok)
        again = run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=True, aprobado_por=control))
        self.assertIn("No encontré un pedido en curso", again)
        self.assertEqual(storage.get_order(order["id"])["status"], "autorizado")

        # el cliente reenvía el mismo comprobante: se le confirma, sin alerta
        self.send_image(media_id="MEDIA-A3")
        self.assertIn("ya está confirmado", self.http.texts_to(CLIENTE)[-1])
        self.assertEqual(self.alerts(), [])
        # manda otro pago distinto poco después: alerta a Araceli
        self.image = b"otro-pago"
        self.send_image(media_id="MEDIA-D")
        self.assertIn("ya quedó pagado y confirmado", self.http.texts_to(CLIENTE)[-1])
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn("después de que su pedido ya fue autorizado", self.alerts()[0])

    def test_foto_que_no_es_pago_sigue_como_foto_normal(self):
        order = self.order_waiting_payment()
        self.send_image()
        control = sorted(main.CONTROL_PHONE_NUMBERS)[0]
        run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=True, aprobado_por=control))
        self.image, self.vision = b"foto-del-frasco", VISION_BOTTLE
        with mock.patch.object(main, "_handle_bottle_photo", mock.AsyncMock()) as bottle:
            self.send_image(media_id="MEDIA-FRASCO")
        bottle.assert_awaited_once()
        self.assertEqual(self.alerts(), [])
        self.assertEqual(storage.get_order(order["id"])["status"], "autorizado")

    def test_logs_sin_telefono_ni_referencia_completa(self):
        self.order_waiting_payment(OTRO)
        self.send_image(OTRO, "MEDIA-OTRO")
        self.order_waiting_payment(CLIENTE)
        with self.assertLogs("teo", level="INFO") as logs:
            self.send_image(CLIENTE, "MEDIA-CLIENTE")
        joined = "\n".join(logs.output)
        self.assertIn("Comprobante reutilizado", joined)
        for secret in (CLIENTE[-10:], OTRO[-10:], "009877665544", "MEDIA-CLIENTE"):
            self.assertNotIn(secret, joined)

    def test_comprobante_de_productos_no_sirve_para_pagar_el_envio(self):
        order_id = storage.create_quote(CLIENTE, product="Combo Detox", amount_expected="$1,250")
        storage.mark_order_prepaid(order_id, "$1,250")  # compra fuera de horario: primero productos
        self.send_image(media_id="MEDIA-PRODUCTOS")
        control = sorted(main.CONTROL_PHONE_NUMBERS)[0]
        run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=True, aprobado_por=control))
        storage.set_shipping_choice(order_id, "Metro", 80, "mañana")  # ahora debe pagar el envío
        self.send_image(media_id="MEDIA-ENVIO")  # reutiliza la misma captura
        flagged = storage.get_order(order_id)
        self.assertEqual(flagged["duplicate_of"], order_id)
        self.assertEqual(len(self.alerts()), 1)
        result = run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=True, aprobado_por=control))
        self.assertIn("No lo autoricé", result)  # no basta un "confirmado"
        self.assertEqual(storage.get_order(order_id)["status"], "en_revision")

    def test_duplicado_exige_corroboracion_explicita(self):
        first = self.order_waiting_payment(OTRO)
        self.send_image(OTRO, "MEDIA-OTRO")
        second = self.order_waiting_payment(CLIENTE)
        self.send_image(CLIENTE, "MEDIA-CLIENTE")
        control = sorted(main.CONTROL_PHONE_NUMBERS)[0]
        before = len(self.http.texts_to(CLIENTE))
        blocked = run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=True, aprobado_por=control))
        self.assertIn("No lo autoricé", blocked)
        self.assertNotIn("#", blocked)
        question = self.http.buttons_to(control)[-1]
        self.assertIn(f"pedido {first['id']}", question["body"]["text"])
        self.assertEqual(question["action"]["buttons"][0]["reply"]["id"], f"dup_si:{second['id']}")
        self.assertEqual(storage.get_order(second["id"])["status"], "en_revision")
        self.assertEqual(len(self.http.texts_to(CLIENTE)), before)  # al cliente no le llega nada
        ok = run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=True, aprobado_por=control,
                                       corroborado=True))
        self.assertIn("Autorizado con corroboración", ok)
        self.assertEqual(storage.get_order(second["id"])["status"], "autorizado")

    def test_duplicado_se_puede_rechazar_sin_corroborar(self):
        self.order_waiting_payment(OTRO)
        self.send_image(OTRO, "MEDIA-OTRO")
        second = self.order_waiting_payment(CLIENTE)
        self.send_image(CLIENTE, "MEDIA-CLIENTE")
        control = sorted(main.CONTROL_PHONE_NUMBERS)[0]
        run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=False, motivo_rechazo="ya usado",
                                  aprobado_por=control))
        self.assertEqual(storage.get_order(second["id"])["status"], "rechazado")

    def test_herramienta_de_control_tiene_corroborado(self):
        props = main.AUTHORIZE_ORDER_TOOL["function"]["parameters"]["properties"]
        self.assertEqual(props["corroborado"]["type"], "boolean")
        self.assertNotIn("corroborado", main.AUTHORIZE_ORDER_TOOL["function"]["parameters"]["required"])

    def test_alerta_sin_araceli_configurada_no_truena(self):
        order = self.order_waiting_payment()
        with mock.patch.dict(payment_guard._cfg, {"araceli": None}):
            self.assertFalse(run(payment_guard.alert_araceli(self.http, order, "reutilizado")))

    def test_referencia_ilegible_no_cuenta(self):
        self.assertIsNone(payment_guard.extract_reference(VISION_BOTTLE))
        self.assertIsNone(payment_guard.extract_reference("Referencia/folio: 123"))
        self.assertEqual(payment_guard.extract_reference(VISION_OK), "009877665544")
        self.assertFalse(payment_guard.looks_like_payment(VISION_BOTTLE))
        self.assertTrue(payment_guard.looks_like_payment(VISION_OK))


class BotonesDeControl(Base):
    """Control acepta o no un pago con botones (sin teclear "confirmado #12")."""

    def setUp(self):
        super().setUp()
        main._LAST_PAY_QUESTION.clear()
        self.control = sorted(main.CONTROL_PHONE_NUMBERS)[0]
        storage.upsert_customer(CLIENTE, name="Marta López")
        storage.upsert_customer(OTRO, name="Ana Pérez")

    def press(self, button_id, phone=None):
        body = {"entry": [{"changes": [{"value": {"messages": [
            {"from": phone or self.control, "id": f"wamid.{uuid.uuid4().hex}", "type": "interactive",
             "interactive": {"type": "button_reply", "button_reply": {"id": button_id, "title": "x"}}}]}}]}]}
        run(main._process_webhook_event(body, self.http))

    def write(self, text, phone=None):
        body = {"entry": [{"changes": [{"value": {"messages": [
            {"from": phone or self.control, "id": f"wamid.{uuid.uuid4().hex}", "type": "text",
             "text": {"body": text}}]}}]}]}
        run(main._process_webhook_event(body, self.http))

    def test_pregunta_especifica_con_botones(self):
        order = self.order_waiting_payment()
        self.send_image()
        for phone in main.CONTROL_PHONE_NUMBERS:
            question = self.http.buttons_to(phone)[-1]
            text = question["body"]["text"]
            self.assertIn(f"¿Aceptas el pago de Marta López (pedido {order['id']})?", text)
            # Pedido guardado con el nombre anterior: el filtro de salida lo manda con el nuevo.
            self.assertIn("Producto: Combo Detox\n", text)
            sent = main._scrub_payload({"to": phone, "type": "interactive", "interactive": question})
            self.assertIn("Producto: Combo Biological Code\n", sent["interactive"]["body"]["text"])
            self.assertIn("revisa en la cuenta bancaria", text)
            self.assertNotIn("#", text)
            self.assertNotIn(CLIENTE[-10:], text)
            ids = [b["reply"]["id"] for b in question["action"]["buttons"]]
            self.assertEqual(ids, [f"pago_si:{order['id']}", f"pago_no:{order['id']}"])
        self.assertTrue(all("confirmado #" not in t for t in self.control_summaries()))

    def test_boton_si_autoriza(self):
        order = self.order_waiting_payment()
        self.send_image()
        self.press(f"pago_si:{order['id']}")
        self.assertEqual(storage.get_order(order["id"])["status"], "autorizado")
        self.assertTrue(any("ya confirmó tu pago" in t for t in self.http.texts_to(CLIENTE)))
        self.assertIn("autorizado", self.http.texts_to(self.control)[-1])

    def test_boton_no_pregunta_motivo_y_rechaza(self):
        order = self.order_waiting_payment()
        self.send_image()
        self.press(f"pago_no:{order['id']}")
        self.assertEqual(storage.get_order(order["id"])["status"], "en_revision")  # aún no se rechaza
        reasons = self.http.buttons_to(self.control)[-1]
        self.assertIn("¿Por qué?", reasons["body"]["text"])
        self.press(f"motivo_nollego:{order['id']}")
        rejected = storage.get_order(order["id"])
        self.assertEqual(rejected["status"], "rechazado")
        self.assertIn("no aparece", rejected["rejection_reason"])

    def test_otro_motivo_pide_escribirlo(self):
        order = self.order_waiting_payment()
        self.send_image()
        self.press(f"motivo_otro:{order['id']}")
        self.assertIn("Escríbeme el motivo", self.http.texts_to(self.control)[-1])
        self.assertEqual(storage.get_order(order["id"])["status"], "en_revision")

    def test_duplicado_pregunta_si_entraron_dos_depositos(self):
        first = self.order_waiting_payment(OTRO)
        self.send_image(OTRO, "MEDIA-OTRO")
        second = self.order_waiting_payment(CLIENTE)
        self.send_image(CLIENTE, "MEDIA-CLIENTE")
        question = self.http.buttons_to(self.control)[-1]
        text = question["body"]["text"]
        self.assertIn(f"Marta López (pedido {second['id']})", text)
        self.assertIn(f"Ana Pérez (pedido {first['id']})", text)
        self.assertIn("DOS depósitos", text)
        self.assertIn("…5544", text)
        self.assertNotIn("009877665544", text)
        self.press(f"dup_no:{second['id']}")
        rejected = storage.get_order(second["id"])
        self.assertEqual(rejected["status"], "rechazado")
        self.assertIn("repetido", rejected["rejection_reason"])

    def test_duplicado_si_entraron_dos_autoriza(self):
        self.order_waiting_payment(OTRO)
        self.send_image(OTRO, "MEDIA-OTRO")
        second = self.order_waiting_payment(CLIENTE)
        self.send_image(CLIENTE, "MEDIA-CLIENTE")
        self.press(f"dup_si:{second['id']}")
        self.assertEqual(storage.get_order(second["id"])["status"], "autorizado")
        self.assertIn("corroboración", self.http.texts_to(self.control)[-1])

    def test_boton_viejo_no_cambia_nada(self):
        order = self.order_waiting_payment()
        self.send_image()
        self.press(f"pago_si:{order['id']}")
        self.press(f"pago_no:{order['id']}")          # otro integrante de Control, tarde
        self.assertEqual(storage.get_order(order["id"])["status"], "autorizado")
        self.assertIn("No cambié nada", self.http.texts_to(self.control)[-1])

    def test_si_escrito_responde_la_ultima_pregunta(self):
        order = self.order_waiting_payment()
        self.send_image()
        self.write("Sí")
        self.assertEqual(storage.get_order(order["id"])["status"], "autorizado")

    def test_si_sin_pregunta_pendiente_va_al_asistente(self):
        with mock.patch.object(main, "_handle_staff_message", mock.AsyncMock()) as staff:
            self.write("sí")
        staff.assert_awaited_once()

    def test_si_meta_rechaza_botones_manda_texto(self):
        order = self.order_waiting_payment()
        with mock.patch.object(main, "_raw_send_buttons", mock.AsyncMock(return_value=False)):
            self.send_image()
        fallback = self.http.texts_to(self.control)[-1]
        self.assertIn(f"pedido {order['id']}", fallback)
        self.assertIn("Responde con una opción: ✅ Sí, lo acepto / ❌ No lo acepto", fallback)

    def test_pregunta_retenida_fuera_de_horario_sale_con_botones(self):
        order = self.order_waiting_payment()
        team_hours.configure(clock=lambda: datetime(2026, 12, 9, 23, 0, tzinfo=team_hours.TIMEZONE))
        self.send_image()
        self.assertEqual(self.http.buttons_to(self.control), [])
        sent = run(main._send_raw(self.http, self.control, "buttons",
                                  {"body": "¿Aceptas?", "buttons": [[f"pago_si:{order['id']}", "Sí"]]}))
        self.assertTrue(sent)
        self.assertEqual(self.http.buttons_to(self.control)[-1]["action"]["buttons"][0]["reply"]["id"],
                         f"pago_si:{order['id']}")


class AvisoDePrivacidad(Base):
    def identity_enrollment(self, origin="patrocinador", notice=False):
        enrollment_id = storage.create_enrollment_flow(origin, prospect_phone=PROSPECTO, full_name="Ana Prueba López")
        storage.set_enrollment_stage(enrollment_id, "identidad_pendiente")
        if notice:
            storage.mark_privacy_notice(enrollment_id)
        return storage.get_enrollment(enrollment_id)

    def test_texto_del_aviso(self):
        notice = enrollment_flow.PRIVACY_NOTICE
        for piece in ("INE", "selfie", "No haremos mal uso de tu información personal", "WhatsApp oficial de TEO",
                      enrollment_flow.TEO_DISPLAY_NUMBER, "contraseñas", "códigos de verificación", "NIP",
                      "aquí mismo, en este chat"):
            self.assertIn(piece, notice)

    def test_directo_aviso_antes_de_pedir_ine(self):
        enrollment = self.identity_enrollment(origin="directo")
        order_id = storage.create_enrollment_payment_order(PROSPECTO, enrollment["id"], "Inscripción", "$500")
        with mock.patch.dict(enrollment_flow._cfg, {"send_text": lambda http, to, text: main._raw_send_text(http, to, text)}):
            run(enrollment_flow.on_payment_approved(self.http, storage.get_order(order_id), "control"))
        texts = self.http.texts_to(PROSPECTO)
        notice_at = next(i for i, t in enumerate(texts) if t.startswith("🔒"))
        request_at = next(i for i, t in enumerate(texts) if "Foto clara de tu INE" in t)
        self.assertLess(notice_at, request_at)
        self.assertTrue(storage.get_enrollment(enrollment["id"])["privacy_notice_at"])

    def test_enlace_legal_opcional(self):
        with mock.patch.dict(os.environ, {"PRIVACY_NOTICE_URL": ""}):
            self.assertEqual(enrollment_flow.privacy_notice(), enrollment_flow.PRIVACY_NOTICE)
        with mock.patch.dict(os.environ, {"PRIVACY_NOTICE_URL": "https://ejemplo.mx/privacidad"}):
            self.assertTrue(enrollment_flow.privacy_notice().endswith(
                "Aviso de privacidad completo de I'AM: https://ejemplo.mx/privacidad"))

    def test_directo_fuera_de_ventana_guarda_aviso_y_solicitud(self):
        enrollment = self.identity_enrollment(origin="directo")
        order_id = storage.create_enrollment_payment_order(PROSPECTO, enrollment["id"], "Inscripción", "$500")
        with storage._connection() as conn:
            conn.execute("UPDATE inbound_activity SET last_at = datetime('now', '-30 hours') WHERE phone_last10 = ?",
                         (PROSPECTO[-10:],))
        result = run(enrollment_flow.on_payment_approved(self.http, storage.get_order(order_id), "control"))
        self.assertIn("quedaron guardados", result)
        self.assertEqual(self.http.texts_to(PROSPECTO), [])  # nada de texto libre fuera de la ventana (131047)
        pending = main.client_window.pending(PROSPECTO)
        self.assertEqual(len(pending), 2)
        # el aspirante responde: recibe aviso y solicitud EN ORDEN, y el aviso no se repite
        storage.touch_inbound(PROSPECTO)
        run(main.client_window.deliver_pending(self.http, PROSPECTO))
        texts = self.http.texts_to(PROSPECTO)
        self.assertTrue(texts[0].startswith("🔒"))
        self.assertIn("Foto clara de tu INE", texts[1])
        run(main._ensure_identity_notice(self.http, PROSPECTO))
        self.assertEqual(sum(t.startswith("🔒") for t in self.http.texts_to(PROSPECTO)), 1)

    def test_ping_en_texto_lleva_el_aviso_al_inicio(self):
        enrollment = self.identity_enrollment()
        http = FakeHttp(fail_templates=True)
        run(enrollment_flow.send_ping(http, enrollment))
        body = http.texts_to(PROSPECTO)[0]
        self.assertTrue(body.startswith("🔒"))
        self.assertLess(body.index("No haremos mal uso"), body.index("Foto clara de tu INE"))
        self.assertTrue(storage.get_enrollment(enrollment["id"])["privacy_notice_at"])

    def test_foto_antes_del_aviso_no_se_guarda(self):
        enrollment = self.identity_enrollment()  # solo recibió la plantilla de alta
        self.send_image(PROSPECTO, "MEDIA-INE")
        stored = storage.get_enrollment(enrollment["id"])
        self.assertIsNone(stored["ine_media_id"])
        self.assertTrue(stored["privacy_notice_at"])
        texts = self.http.texts_to(PROSPECTO)
        self.assertTrue(texts[0].startswith("🔒"))
        self.assertIn("no guardé la foto", texts[1])
        self.send_image(PROSPECTO, "MEDIA-INE-2")  # ya con aviso: ahora sí se guarda
        self.assertEqual(storage.get_enrollment(enrollment["id"])["ine_media_id"], "MEDIA-INE-2")

    def test_aviso_sale_antes_de_la_respuesta_de_teo(self):
        self.identity_enrollment()
        body = {"entry": [{"changes": [{"value": {"messages": [
            {"from": PROSPECTO, "id": f"wamid.{uuid.uuid4().hex}", "type": "text", "text": {"body": "hola, ¿qué mando?"}}]}}]}]}

        async def allow(*a, **k):
            return True

        async def no_points(*a, **k):
            return False

        async def reply(http_client, sender, text):
            return "Mándame tu INE por el frente, por favor."

        with mock.patch.object(main, "_passes_access_filter", allow), \
                mock.patch.object(main.belen_relay, "maybe_points_request", no_points), \
                mock.patch.object(main, "get_ai_response", reply):
            run(main.process_webhook_event(body, self.http))
            texts = self.http.texts_to(PROSPECTO)
            self.assertTrue(texts[0].startswith("🔒"))
            self.assertIn("Mándame tu INE", texts[1])
            body["entry"][0]["changes"][0]["value"]["messages"][0]["id"] = f"wamid.{uuid.uuid4().hex}"
            run(main.process_webhook_event(body, self.http))  # el aviso no se repite
        self.assertEqual(sum(t.startswith("🔒") for t in self.http.texts_to(PROSPECTO)), 1)

    def test_retencion_minima_de_fotos_de_identidad(self):
        def alta(stage, days_ago, legacy_status=None):
            eid = storage.create_enrollment_flow("directo", prospect_phone=PROSPECTO, full_name="Ana Prueba López")
            storage.set_enrollment_stage(eid, stage, ine_media_id=f"INE-{eid}", face_media_id=f"FACE-{eid}")
            with storage._connection() as conn:
                if legacy_status:
                    conn.execute("UPDATE enrollments SET flow_stage = NULL, status = ? WHERE id = ?",
                                 (legacy_status, eid))
                conn.execute("UPDATE enrollments SET updated_at = datetime('now', ?) WHERE id = ?",
                             (f"-{days_ago} days", eid))
            return eid

        old_active, old_rejected = alta("activo", 40), alta("rechazado", 40)
        abandoned, recent = alta("identidad_pendiente", 40), alta("activo", 5)
        in_review, legacy_sent = alta("revision_identidad", 90), alta("identidad_pendiente", 90, legacy_status="enviado")
        with mock.patch.dict(os.environ, {"INE_RETENTION_DAYS": "30"}), self.assertLogs("teo", level="INFO") as logs:
            self.assertGreaterEqual(enrollment_flow.purge_identity_photos(), 3)
        for eid in (old_active, old_rejected, abandoned):
            row = storage.get_enrollment(eid)
            self.assertIsNone(row["ine_media_id"])
            self.assertIsNone(row["face_media_id"])
            self.assertTrue(row["identity_purged_at"])
        for eid in (recent, in_review, legacy_sent):
            self.assertEqual(storage.get_enrollment(eid)["ine_media_id"], f"INE-{eid}")
        joined = "\n".join(logs.output)
        self.assertNotIn("INE-", joined)
        self.assertNotIn("Ana Prueba", joined)

    def test_flujo_anterior_aviso_y_logs_sin_datos_personales(self):
        with self.assertLogs("teo", level="INFO") as logs:
            result = run(main._start_enrollment(PROSPECTO, http_client=self.http, numero_patrocinador="12345",
                                                nombre_patrocinador="Luis Patrocinador",
                                                nombre_completo="Ana Prueba López", edad="34"))
        self.assertIn("YA le mandé el aviso de privacidad", result)
        self.assertTrue(self.http.texts_to(PROSPECTO)[0].startswith("🔒"))
        joined = "\n".join(logs.output)
        for secret in ("Ana Prueba", "Luis Patrocinador", "12345", " 34"):
            self.assertNotIn(secret, joined)

    def test_flujo_anterior_foto_antes_del_aviso_no_se_guarda(self):
        enrollment_id = storage.create_enrollment(PROSPECTO, full_name="Ana Prueba López")
        self.send_image(PROSPECTO, "MEDIA-INE-VIEJA")
        self.assertIsNone(storage.get_enrollment(enrollment_id)["ine_media_id"])
        self.assertIn("no guardé la foto", self.http.texts_to(PROSPECTO)[-1])
        self.send_image(PROSPECTO, "MEDIA-INE-NUEVA")
        self.assertEqual(storage.get_enrollment(enrollment_id)["ine_media_id"], "MEDIA-INE-NUEVA")


if __name__ == "__main__":
    unittest.main()
