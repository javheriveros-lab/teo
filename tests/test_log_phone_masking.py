"""Teléfonos enmascarados en origen (sin depender de PhoneMaskFilter), respaldo si client_ref.scrub falla
y campana_ref fuera de los logs de access_control.

assertLogs pone su propio handler sin PhoneMaskFilter, y además se fuerza LOG_MASK_PHONES=false: lo que se
captura es lo que se vería con el filtro apagado. BD temporal, HTTP falso (sin red ni tokens).
"""
import ast
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

import main  # noqa: E402
import access_control  # noqa: E402
import belen_relay  # noqa: E402
import delivery_learning  # noqa: E402
import enrollment_flow  # noqa: E402
import network_commissions  # noqa: E402
import scheduler  # noqa: E402
import storage  # noqa: E402
import team_hours  # noqa: E402

CLIENTE = "5215591234567"
DIEZ = CLIENTE[-10:]


class NetFail:
    async def post(self, *a, **k):
        raise httpx.ConnectError("sin red")


def setUpModule():
    storage.init_db()


def run(coro):
    return asyncio.run(coro)


class ScrubFallbackTests(unittest.TestCase):
    def setUp(self):
        self.staff = next(iter(main.STAFF_PHONE_NUMBERS))

    def test_for_recipient_usa_respaldo_si_scrub_falla(self):
        texto = "Cliente +52 1 55 9123 4567 y 55-9123-4567 pidió cotización (orden 12)"
        with mock.patch.object(main.client_ref, "scrub", side_effect=RuntimeError("boom")), \
                mock.patch.object(main.storage, "is_distributor_mode", return_value=False), \
                self.assertLogs("teo", level="WARNING") as logs:
            out = main._for_recipient(self.staff, texto)
        self.assertNotIn("9123 4567", out)
        self.assertNotIn("9123-4567", out)
        self.assertNotIn(DIEZ, out.replace(" ", "").replace("-", ""))
        self.assertIn("…4567", out)
        self.assertIn("orden 12", out)
        joined = "\n".join(logs.output)
        self.assertIn("scrub falló, se usó respaldo", joined)
        self.assertNotIn("Cliente", joined)

    def test_scrub_payload_usa_respaldo_si_scrub_falla(self):
        payload = {"messaging_product": "whatsapp", "to": self.staff, "type": "interactive",
                   "interactive": {"type": "button", "body": {"text": f"Pago de {CLIENTE}: ¿se acepta?"}}}
        with mock.patch.object(main.client_ref, "scrub", side_effect=RuntimeError("boom")), \
                mock.patch.object(main.storage, "is_distributor_mode", return_value=False), \
                self.assertLogs("teo", level="WARNING") as logs:
            out = main._scrub_payload(payload)
        body = out["interactive"]["body"]["text"]
        self.assertNotIn(DIEZ, body)
        self.assertIn("…4567", body)
        self.assertEqual(out["to"], self.staff)  # el destino del envío no se toca
        self.assertIn(CLIENTE, payload["interactive"]["body"]["text"])  # el original no se muta
        self.assertNotIn("Pago de", "\n".join(logs.output))

    def test_respaldo_no_toca_numeros_cortos(self):
        self.assertEqual(main._mask_phones_fallback("orden 1234, $1,500"), "orden 1234, $1,500")


class SourceMaskingTests(unittest.TestCase):
    """Con LOG_MASK_PHONES=false, un log representativo de cada módulo no lleva el número completo."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"LOG_MASK_PHONES": "false"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def assertMasked(self, logs):
        joined = "\n".join(logs.output)
        self.assertTrue(joined)
        self.assertNotIn(DIEZ, joined)
        self.assertIn("4567", joined)

    def test_main(self):
        with self.assertLogs("teo", level="INFO") as logs:
            run(main._raw_send_template(NetFail(), CLIENTE, "plantilla_x", []))
        self.assertMasked(logs)

    def test_enrollment_flow(self):
        with self.assertLogs("teo.altas", level="INFO") as logs:
            run(enrollment_flow._post(NetFail(), {"to": CLIENTE}))
        self.assertMasked(logs)

    def test_scheduler(self):
        with self.assertLogs("teo.scheduler", level="INFO") as logs:
            run(scheduler._send(NetFail(), "https://x", "t", {}, CLIENTE, "tip"))
        self.assertMasked(logs)

    def test_team_hours(self):
        with mock.patch.object(team_hours.storage, "start_break"), self.assertLogs("teo.horario", level="INFO") as logs:
            team_hours.start_lunch(CLIENTE)
        self.assertMasked(logs)

    def test_access_control(self):
        with mock.patch.object(access_control, "_is_distributor", return_value=False), \
                self.assertLogs("teo", level="INFO") as logs:
            access_control.refresh(CLIENTE, "", referral={"headline": "Anuncio secreto de prueba " * 3})
        self.assertMasked(logs)

    def test_belen_relay(self):
        with mock.patch.object(belen_relay.storage, "mark_remission_sent"), \
                mock.patch.object(belen_relay.storage, "get_remission", return_value={}), \
                mock.patch.dict(belen_relay._cfg, {"log_image": lambda *a: None}), \
                self.assertLogs("teo.belen", level="INFO") as logs:
            run(belen_relay.on_remission_delivered(None, CLIENTE, {"remission_id": 7}))
        self.assertMasked(logs)

    def test_delivery_learning(self):
        with mock.patch.object(delivery_learning, "_recipients", (CLIENTE,)), \
                mock.patch.object(delivery_learning.storage, "claim_staff_notice", return_value=False), \
                self.assertLogs("teo.envios", level="INFO") as logs:
            run(delivery_learning.notify_team(None, 1, "aviso", "k", "texto"))
        self.assertMasked(logs)

    def test_network_commissions(self):
        async def send_template(*a):
            return True

        with mock.patch.object(network_commissions, "_in_window", return_value=False), \
                mock.patch.object(network_commissions.storage, "queue_delivery"), \
                mock.patch.dict(network_commissions._cfg, {"send_template": send_template}), \
                self.assertLogs("teo.comisiones", level="INFO") as logs:
            run(network_commissions._deliver_or_queue(None, CLIENTE, "reporte", 1, None, "plantilla", []))
        self.assertMasked(logs)

    def test_ningun_log_pasa_un_telefono_sin_enmascarar(self):
        """Guardia estática: en los módulos con logs de teléfono, ningún argumento de log es un teléfono crudo."""
        phone_like = ("phone", "sender_phone", "matched_phone", "client_phone", "staff_phone", "reviewer_phone",
                      "to", "aprobado_por", "updated_by", "created_by")
        offenders = []
        for name in ("main", "access_control", "belen_relay", "conversation_review", "delivery_learning",
                     "enrollment_flow", "network_commissions", "scheduler", "team_hours", "client_window"):
            src = (ROOT / f"{name}.py").read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(src)):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "logger"):
                    for arg in node.args[1:]:
                        raw = arg
                        if isinstance(raw, ast.BoolOp):
                            raw = raw.values[0]
                        if isinstance(raw, ast.Subscript) and isinstance(raw.slice, ast.Constant):
                            raw_name = str(raw.slice.value)
                        elif isinstance(raw, ast.Call) and isinstance(raw.func, ast.Attribute) and raw.func.attr == "get" \
                                and raw.args and isinstance(raw.args[0], ast.Constant):
                            raw_name = str(raw.args[0].value)
                        elif isinstance(raw, ast.Name):
                            raw_name = raw.id
                        else:
                            continue
                        if raw_name in phone_like:
                            offenders.append(f"{name}.py:{arg.lineno}")
        self.assertEqual(offenders, [])


class CampanaRefLogTests(unittest.TestCase):
    def test_refresh_no_registra_el_contenido_de_campana_ref(self):
        secreto = "Promo secreta: bajé 8 kilos con la dieta X"
        phone = "5215590001111"
        with mock.patch.object(access_control, "_is_distributor", return_value=False), \
                self.assertLogs("teo", level="INFO") as logs:
            access_control.refresh(phone, "", referral={"headline": secreto})
        joined = "\n".join(logs.output)
        self.assertNotIn("Promo secreta", joined)
        self.assertIn(f"campana_ref({len(secreto)} car.)", joined)
        self.assertIn("origen", joined)
        self.assertNotIn("campana'", joined)  # no se imprime el diccionario con valores
        self.assertEqual(storage.get_access_state(phone)["campana_ref"], secreto)  # el dato guardado no cambia

    def test_describe_updates_solo_claves(self):
        out = access_control._describe_updates({"estatus_compra": "pagado", "plan_desbloqueado": True})
        self.assertEqual(out, "estatus_compra, plan_desbloqueado")
        self.assertNotIn("pagado,", out)


if __name__ == "__main__":
    unittest.main()
