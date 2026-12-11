"""Ventana de 24 h de WhatsApp para avisos al equipo interno (incidente 131047 a Armando, 2026-12-11).

Reproduce: al arrancar, el loop de cotizaciones cerró una cotización vencida y avisó a Armando con texto libre
aunque él no había escrito en >24 h → Meta respondió 131047. Ahora el aviso se retiene, se manda UNA plantilla
teo_turnos_pendientes (es_MX) y lo retenido se entrega cuando responde.
BD temporal, reloj fijo y cliente HTTP falso: sin red. Correr: python -m unittest discover -s tests -v
"""
import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402
import storage  # noqa: E402
import team_hours  # noqa: E402
import delivery_learning  # noqa: E402

ARMANDO = main.LOGISTICS_PHONE_NUMBER
CLIENTE = "5215599990000"
NOON_WEDNESDAY = datetime(2026, 12, 9, 12, 0, tzinfo=team_hours.TIMEZONE)  # en horario laboral


class FakeResponse:
    status_code = 200
    text = "{}"

    def json(self):
        return {"messages": [{"id": "wamid.TEST"}]}


class FakeHttp:
    def __init__(self):
        self.sent = []

    async def post(self, url, *args, **kwargs):
        self.sent.append(kwargs.get("json"))
        return FakeResponse()


def run(coro):
    return asyncio.run(coro)


def set_last_inbound(phone, hours_ago):
    storage.touch_inbound(phone)
    with storage._connection() as conn:
        conn.execute("UPDATE inbound_activity SET last_at = datetime('now', ?) WHERE phone_last10 = ?",
                     (f"-{hours_ago} hours", phone[-10:]))


class StaffWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        self._clock = team_hours._cfg["clock"]
        team_hours.configure(clock=lambda: NOON_WEDNESDAY)
        team_hours._last_ping.clear()
        with storage._connection() as conn:
            conn.execute("DELETE FROM held_messages")
            conn.execute("DELETE FROM inbound_activity")
        self.http = FakeHttp()

    def tearDown(self):
        team_hours.configure(clock=self._clock)

    def kinds(self):
        return [(p["type"], (p.get("template") or {}).get("name")) for p in self.http.sent]

    # (a) dentro de la ventana: el aviso normal sale tal cual
    def test_dentro_de_ventana_sale_texto(self):
        set_last_inbound(ARMANDO, 2)
        self.assertFalse(team_hours.should_hold(ARMANDO, kind="text"))
        run(main.send_whatsapp_message(self.http, ARMANDO, "Cotización #1 cerrada"))
        self.assertEqual(self.kinds(), [("text", None)])

    # (b) fuera de la ventana: no sale texto libre; se retiene
    def test_fuera_de_ventana_no_sale_texto(self):
        set_last_inbound(ARMANDO, 30)
        self.assertTrue(team_hours.should_hold(ARMANDO, kind="text"))
        run(main.send_whatsapp_message(self.http, ARMANDO, "Cotización #1 cerrada"))
        self.assertEqual(self.http.sent, [])
        self.assertEqual(len(storage.list_held_messages(ARMANDO)), 1)

    def test_nunca_escribio_cuenta_como_fuera_de_ventana(self):
        self.assertTrue(team_hours.should_hold(ARMANDO, kind="text"))

    def test_plantillas_no_se_retienen_por_ventana(self):
        set_last_inbound(ARMANDO, 30)
        self.assertFalse(team_hours.should_hold(ARMANDO, kind="template"))

    def test_clientes_no_cambian(self):
        self.assertFalse(team_hours.should_hold(CLIENTE, kind="text"))

    def test_respuesta_directa_al_staff_no_se_retiene(self):
        self.assertFalse(team_hours.should_hold(ARMANDO, reply_to=ARMANDO, kind="text"))

    def test_incidente_cotizacion_vencida_a_armando(self):
        """Mismo camino que en producción: notify_team → send_whatsapp_message → retenido → plantilla es_MX."""
        set_last_inbound(ARMANDO, 30)
        run(delivery_learning.notify_team(self.http, 990001, "cotizacion_cerrada", "vencida",
                                          "Cotización #990001 cerrada: vencida"))
        self.assertEqual(self.http.sent, [])                       # ningún texto libre → sin 131047

        run(team_hours.tick(self.http))                            # loop de horario (cada 60 s)
        self.assertEqual(self.kinds(), [("template", "teo_turnos_pendientes")])
        self.assertEqual(self.http.sent[0]["template"]["language"], {"code": "es_MX"})

        # Otro aviso al rato: no se manda otra plantilla (máximo 1 cada PING_GAP_HOURS), sin bucles
        run(main.send_whatsapp_message(self.http, ARMANDO, "Recordatorio 1/3 de la cotización #990002"))
        run(team_hours.tick(self.http))
        run(team_hours.tick(self.http))
        self.assertEqual(len(self.http.sent), 1)

        # Armando responde: recibe todo lo retenido como texto (ya está en ventana)
        storage.touch_inbound(ARMANDO)
        run(team_hours.on_staff_inbound(self.http, ARMANDO))
        texts = [p["text"]["body"] for p in self.http.sent if p["type"] == "text"]
        self.assertTrue(any("#990001" in t for t in texts))
        self.assertTrue(any("#990002" in t for t in texts))
        self.assertEqual(storage.list_held_messages(ARMANDO), [])

    def test_plantilla_se_repite_pasado_el_intervalo(self):
        set_last_inbound(ARMANDO, 30)
        run(main.send_whatsapp_message(self.http, ARMANDO, "aviso 1"))
        run(team_hours.tick(self.http))
        later = NOON_WEDNESDAY + timedelta(hours=team_hours.PING_GAP_HOURS, minutes=1)
        team_hours.configure(clock=lambda: later)
        run(main.send_whatsapp_message(self.http, ARMANDO, "aviso 2"))
        run(team_hours.tick(self.http))
        self.assertEqual(self.kinds(), [("template", "teo_turnos_pendientes")] * 2)

    def test_respondio_fuera_de_horario_se_entrega_al_abrir(self):
        set_last_inbound(ARMANDO, 30)
        run(main.send_whatsapp_message(self.http, ARMANDO, "aviso pendiente #7"))
        run(team_hours.tick(self.http))                            # plantilla → esperando_respuesta
        storage.touch_inbound(ARMANDO)                             # respondió (p. ej. de noche)
        run(team_hours.tick(self.http))                            # en horario y en ventana → entrega
        texts = [p["text"]["body"] for p in self.http.sent if p["type"] == "text"]
        self.assertTrue(any("#7" in t for t in texts))


if __name__ == "__main__":
    unittest.main()
