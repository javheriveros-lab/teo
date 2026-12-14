"""Flujo completo de cotización y compra: cotización → Logística aprueba → el cliente elige envío → manda
comprobante → Control autoriza (y la nota de voz de pedido aprobado sale después del texto).

También los casos límite: un "confirmado" mientras el pedido sigue en cotización, el precio ajustado por Logística
en un envío foráneo y el monto que ve Control. BD temporal, HTTP falso, sin red.
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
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
import voice_notes  # noqa: E402

CLIENTE = "5215594445555"
ARMANDO = main.LOGISTICS_PHONE_NUMBER
CONTROL = sorted(main.CONTROL_PHONE_NUMBERS)[0] if main.CONTROL_PHONE_NUMBERS else None
NOON_WEDNESDAY = datetime(2026, 12, 9, 12, 0, tzinfo=team_hours.TIMEZONE)
OPTIONS = [{"nombre": "Metro", "precio": 80, "eta": "mañana"},
           {"nombre": "FedEx Express", "precio": 250, "eta": "2 días"},
           {"nombre": "Estafeta Terrestre", "precio": 180, "eta": "4 días"}]


class FakeResponse:
    def __init__(self, body=None):
        self.status_code, self._body = 200, body or {"messages": [{"id": "wamid.T"}]}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeHttp:
    def __init__(self):
        self.sent = []  # (tipo, destino, payload)

    async def post(self, url, headers=None, json=None, data=None, files=None):
        if url.endswith("/media"):
            self.sent.append(("upload", None, None))
            return FakeResponse({"id": "MEDIA1"})
        self.sent.append((json.get("type"), json.get("to"), json))
        return FakeResponse()

    def to(self, phone):
        return [(kind, payload) for kind, to, payload in self.sent if to and to[-10:] == phone[-10:]]

    def texts_to(self, phone):
        return [p["text"]["body"] for kind, p in self.to(phone) if kind == "text"]


def run(coro):
    return asyncio.run(coro)


class QuotePurchaseFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        self._clock = team_hours._cfg["clock"]
        team_hours.configure(clock=lambda: NOON_WEDNESDAY)
        with storage._connection() as conn:
            conn.execute("DELETE FROM orders WHERE substr(phone, -10) = ?", (CLIENTE[-10:],))
            conn.execute("DELETE FROM voice_note_log")
            conn.execute("DELETE FROM held_messages")
        for phone in (CLIENTE, ARMANDO, *main.CONTROL_PHONE_NUMBERS):
            storage.touch_inbound(phone)  # todos dentro de la ventana de 24 h
        storage.upsert_customer(CLIENTE, name="Marta")
        self.http = FakeHttp()
        self._patches = [
            mock.patch.object(team_hours, "is_business_hours", return_value=True),
            mock.patch.object(team_hours, "turn_if_unavailable", return_value=None),
            mock.patch.object(main, "_download_whatsapp_media", mock.AsyncMock(return_value=b"img")),
            mock.patch.object(main.vision, "analyze_payment_proof", mock.AsyncMock(return_value="Monto: $1,330")),
            mock.patch.dict(voice_notes._cfg, {"is_staff_role": lambda phone: False}),
        ]
        for p in self._patches:
            p.start()
        voice_notes.validate()

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        team_hours.configure(clock=self._clock)

    # --- pasos del flujo ---------------------------------------------------------------------------------------

    def quote(self, options=OPTIONS, foreign=False):
        order_id = storage.create_quote(CLIENTE, product="Combo Detox", amount_expected="$1,250")
        storage.set_quote_calculation(order_id, 1.0, 900.0 if foreign else 8.0, json.dumps(options))
        if foreign:
            with storage._connection() as conn:
                conn.execute("UPDATE orders SET dest_state = 'Jalisco', is_foreign = 1 WHERE id = ?", (order_id,))
        run(main._send_quote_to_logistics(self.http, CLIENTE, order_id))
        return order_id

    def approve(self, **kw):
        return run(main._approve_quote(self.http, telefono_cliente=CLIENTE, aprobado=True, approved_by=ARMANDO, **kw))

    def choose(self, opcion):
        return run(main._choose_shipping(CLIENTE, opcion=opcion, http_client=self.http))

    def proof(self):
        order = storage.get_active_order(CLIENTE)
        run(main._handle_payment_proof(self.http, CLIENTE, {"id": "PROOF1", "mime_type": "image/jpeg"}, order))

    def authorize(self, aprobado=True, **kw):
        return run(main._authorize_order(self.http, telefono_cliente=CLIENTE, aprobado=aprobado,
                                         aprobado_por=CONTROL, **kw))

    # --- casos ---------------------------------------------------------------------------------------------------

    def test_de_punta_a_punta(self):
        order_id = self.quote()
        self.assertEqual(storage.get_order(order_id)["status"], "cotizacion_pendiente_aprobacion")
        self.assertIn("aprobada", self.approve())
        self.assertEqual(storage.get_order(order_id)["status"], "cotizado")
        self.assertIn("Metro: $80", self.http.texts_to(CLIENTE)[-1])

        reply = self.choose("Metro")
        self.assertIn("$1,330", reply)  # total que se le dice al cliente: 1,250 + 80
        self.assertEqual(storage.get_order(order_id)["status"], "pendiente_pago")

        self.proof()
        self.assertEqual(storage.get_order(order_id)["status"], "en_revision")
        if CONTROL:
            summary = next(t for t in self.http.texts_to(CONTROL) if "Nuevo pago reportado" in t)
            self.assertIn("Monto esperado: $1,330 (productos $1,250 + envío $80)", summary)
            self.assertNotIn(CLIENTE, summary)  # Control ve nombre y #pedido, no el teléfono

        result = self.authorize()
        self.assertIn("autorizado", result)
        self.assertEqual(storage.get_order(order_id)["status"], "autorizado")
        kinds = [k for k, _ in self.http.to(CLIENTE)]
        texts = self.http.texts_to(CLIENTE)
        self.assertTrue(any("ya confirmó tu pago" in t for t in texts))
        self.assertIn("Plan de Suplementación", texts[-1])  # calibración del plan desbloqueado
        self.assertEqual(kinds[-1], "audio")  # la nota de voz sale después de todos los textos
        self.assertEqual(kinds.count("audio"), 1)

    def test_confirmado_en_plena_cotizacion_no_autoriza_nada(self):
        order_id = self.quote()
        for aprobado in (True, False):
            result = self.authorize(aprobado=aprobado)
            self.assertIn("no autoricé ni rechacé nada", result)
        self.assertEqual(storage.get_order(order_id)["status"], "cotizacion_pendiente_aprobacion")
        self.approve()
        self.assertIn("no autoricé", self.authorize())
        self.assertEqual(storage.get_order(order_id)["status"], "cotizado")

    def test_segunda_confirmacion_de_compra_fuera_de_horario_no_salta_el_envio(self):
        order_id = storage.create_quote(CLIENTE, product="Combo Detox", amount_expected="$1,250")
        storage.mark_order_prepaid(order_id, "$1,250")
        self.assertIn("Pago de productos", self.authorize())
        self.assertEqual(storage.get_order(order_id)["status"], "cotizando")
        self.assertIn("no autoricé", self.authorize())  # "confirmado" repetido: sigue faltando el envío
        self.assertEqual(storage.get_order(order_id)["status"], "cotizando")

    def test_rechazo_de_pago_avisa_al_cliente(self):
        self.quote()
        self.approve()
        self.choose("Metro")
        self.proof()
        self.assertIn("rechazado", self.authorize(aprobado=False, motivo_rechazo="no llegó"))
        self.assertIn("tuvimos un problema para confirmarlo", self.http.texts_to(CLIENTE)[-1])
        self.assertNotIn("audio", [k for k, _ in self.http.to(CLIENTE)])

    def test_foraneo_con_precio_ajustado_lleva_su_paqueteria(self):
        order_id = self.quote(foreign=True)
        self.approve(precio_final=320, paqueteria="FedEx")
        offered = self.http.texts_to(CLIENTE)[-1]
        self.assertIn("FedEx (cotización ajustada): $320 (2 días)", offered)
        self.assertIn("$1,570", self.choose("fedex"))  # el cliente puede decir solo la paquetería
        order = storage.get_order(order_id)
        self.assertEqual(order["status"], "pendiente_pago")
        self.assertEqual(order["shipping_carrier"], "FedEx")  # el desglose ya no queda vacío
        self.assertEqual(order["order_total"], 1570)

    def test_foraneo_con_precio_ajustado_sin_paqueteria_pregunta_antes_de_aprobar(self):
        order_id = self.quote(foreign=True)
        result = self.approve(precio_final=320)
        self.assertIn("¿el precio final de $320 es por FedEx o por Estafeta?", result)
        self.assertEqual(storage.get_order(order_id)["status"], "cotizacion_pendiente_aprobacion")
        self.assertFalse(any("cotización ajustada" in t for t in self.http.texts_to(CLIENTE)))

    def test_foraneo_con_una_sola_paqueteria_la_toma_sola(self):
        order_id = self.quote(options=[{"nombre": "Estafeta Terrestre", "precio": 180, "eta": "4 días"}],
                              foreign=True)
        self.approve(precio_final=200)
        self.assertIn("Estafeta (cotización ajustada): $200 (4 días)", self.http.texts_to(CLIENTE)[-1])
        self.choose("Estafeta (cotización ajustada)")
        self.assertEqual(storage.get_order(order_id)["shipping_carrier"], "Estafeta")

    def test_foraneo_solo_ofrece_fedex_y_estafeta(self):
        self.quote(foreign=True)
        self.approve()
        offered = self.http.texts_to(CLIENTE)[-1]
        self.assertNotIn("Metro", offered)
        self.assertIn("FedEx Express", offered)
        self.assertIn("Estafeta Terrestre", offered)

    def test_monto_de_control_con_descuento_resuelto_despues_de_elegir_envio(self):
        order_id = self.quote()
        self.approve()
        self.choose("Metro")
        with storage._connection() as conn:  # descuento aprobado después: producto con 30 % menos
            conn.execute("UPDATE orders SET amount_expected = '$875', amount_public = '$1,250' WHERE id = ?",
                         (order_id,))
        self.assertEqual(main._control_amount(storage.get_order(order_id)),
                         "$955 (productos $875 + envío $80)")

    def validate_discount(self):
        return run(main._validate_distributor_discount(
            self.http, telefono_cliente=CLIENTE, id_activo=True, alcance="general", porcentaje=30,
            validated_by=main.SALES_PHONE_NUMBER))

    def test_precio_de_distribuidor_dentro_de_ventana_sale_con_total(self):
        order_id = self.quote()
        self.approve()
        storage.request_distributor_discount(order_id, "ID-PRUEBA")
        self.choose("Metro")
        result = self.validate_discount()
        self.assertIn("Ya le mandé su precio al cliente", result)
        text = self.http.texts_to(CLIENTE)[-1]
        self.assertIn("Total a pagar", text)
        self.assertEqual(main._control_amount(storage.get_order(order_id)).split(" ")[0],
                         text.split("Total a pagar: ")[1].split("*")[0])  # Control ve el mismo total

    def test_precio_de_distribuidor_fuera_de_ventana_se_guarda(self):
        order_id = self.quote()
        self.approve()
        storage.request_distributor_discount(order_id, "ID-PRUEBA")
        self.choose("Metro")
        with storage._connection() as conn:
            conn.execute("UPDATE inbound_activity SET last_at = datetime('now', '-30 hours') "
                         "WHERE phone_last10 = ?", (CLIENTE[-10:],))
        before = len(self.http.to(CLIENTE))
        result = self.validate_discount()
        self.assertEqual(self.http.to(CLIENTE)[before:], [])  # nada de texto libre fuera de la ventana (131047)
        self.assertIn("quedó guardado", result)
        self.assertNotIn("Ya le mandé", result)
        self.assertEqual(len(main.client_window.pending(CLIENTE)), 1)

    def test_rechazo_de_cotizacion_con_productos_pagados_no_cierra_el_pedido(self):
        order_id = storage.create_quote(CLIENTE, product="Combo Detox", amount_expected="$1,250")
        storage.mark_order_prepaid(order_id, "$1,250")
        self.authorize()  # Control confirma el pago de productos: vuelve a 'cotizando'
        storage.set_quote_calculation(order_id, 1.0, 8.0, json.dumps(OPTIONS))
        run(main._send_quote_to_logistics(self.http, CLIENTE, order_id))
        result = run(main._approve_quote(self.http, telefono_cliente=CLIENTE, aprobado=False,
                                         motivo_rechazo="falta peso", approved_by=ARMANDO))
        self.assertIn("sigue pendiente", result)
        self.assertNotIn("falta peso", self.http.texts_to(CLIENTE)[-1])  # el motivo interno no va al cliente
        self.assertEqual(storage.get_order(order_id)["status"], "cotizacion_pendiente_aprobacion")
        self.assertIn("ajustando tu cotización", self.http.texts_to(CLIENTE)[-1])
        self.approve(precio_final=150)  # Logística cumple lo prometido con el precio ajustado
        self.assertIn("Cotización ajustada: $150", self.http.texts_to(CLIENTE)[-1])
        self.assertIn("SOLO el envío: $150", self.choose("Cotización ajustada"))

    def test_rechazo_de_cotizacion_sin_pago_queda_por_ajustar(self):
        order_id = self.quote()
        result = run(main._approve_quote(self.http, telefono_cliente=CLIENTE, aprobado=False,
                                         motivo_rechazo="revisar zona", approved_by=ARMANDO))
        self.assertIn("sigue pendiente", result)
        self.assertEqual(storage.get_order(order_id)["status"], "cotizacion_pendiente_aprobacion")
        self.assertIn("ajustando tu cotización", self.http.texts_to(CLIENTE)[-1])
        self.approve(precio_final=95)  # Armando cumple lo prometido
        self.assertIn("Cotización ajustada: $95", self.http.texts_to(CLIENTE)[-1])
        self.assertIn("$1,345", self.choose("Cotización ajustada"))
        self.assertEqual(storage.get_order(order_id)["status"], "pendiente_pago")

    def test_cotizacion_por_ajustar_que_nadie_retoma_vence_como_siempre(self):
        order_id = self.quote()
        run(main._approve_quote(self.http, telefono_cliente=CLIENTE, aprobado=False, approved_by=ARMANDO))
        with storage._connection() as conn:
            conn.execute("UPDATE orders SET updated_at = datetime('now', '-999 hours') WHERE id = ?", (order_id,))
        run(main._expire_stale_quotes(None, CLIENTE))
        self.assertEqual(storage.get_order(order_id)["status"], "rechazado")

    def test_herramienta_de_armando_acepta_paqueteria(self):
        props = main.APPROVE_QUOTE_TOOL["function"]["parameters"]["properties"]
        self.assertEqual(props["paqueteria"]["enum"], ["FedEx", "Estafeta"])


if __name__ == "__main__":
    unittest.main()
