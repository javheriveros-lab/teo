"""Notas de voz pregrabadas (voice_notes): mapa de ocasiones, archivos OGG/Opus, ventana de 24 h, antirrepetición,
tope por turno, caché del media_id, respaldo sin excepciones y logs sin datos personales.

BD temporal y cliente HTTP falso: no hay red ni Meta.
"""
import asyncio
import hashlib
import importlib.util
import json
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

import main  # noqa: E402
import storage  # noqa: E402
import voice_notes  # noqa: E402
import enrollment_flow  # noqa: E402
from voice_notes import Ocasion  # noqa: E402

CLIENTE = "5215593334444"
NOMBRE = "Marta Pruebas"


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeHttp:
    """Registra cada POST en orden. Las fallas se configuran por tipo: 'upload' o 'audio'."""

    def __init__(self, fail_upload=0, fail_audio=0):
        self.calls, self.fail_upload, self.fail_audio, self._n = [], fail_upload, fail_audio, 0

    async def post(self, url, headers=None, json=None, data=None, files=None):
        if url.endswith("/media"):
            self.calls.append(("upload", files["file"][0], files["file"][2]))
            if self.fail_upload:
                self.fail_upload -= 1
                return FakeResponse(500, {"error": {"code": 1}})
            self._n += 1
            return FakeResponse(200, {"id": f"MEDIA{self._n}"})
        kind = (json or {}).get("type")
        self.calls.append((kind, json))
        if kind == "audio" and self.fail_audio:
            self.fail_audio -= 1
            return FakeResponse(400, {"error": {"code": 131053}})
        return FakeResponse(200, {"messages": [{"id": "wamid.T"}]})

    def kinds(self):
        return [c[0] for c in self.calls]


def run(coro):
    return asyncio.run(coro)


def _set_inbound_hours_ago(phone, hours):
    with storage._connection() as conn:
        conn.execute("INSERT INTO inbound_activity (phone_last10, last_at) VALUES (?, datetime('now', ?)) "
                     "ON CONFLICT(phone_last10) DO UPDATE SET last_at = excluded.last_at",
                     (storage._digits10(phone), f"-{hours} hours"))


class Base(unittest.TestCase):
    def setUp(self):
        storage.init_db()
        with storage._connection() as conn:
            conn.execute("DELETE FROM voice_media")
            conn.execute("DELETE FROM voice_note_log")
        self.assertEqual(voice_notes.validate(), [])
        storage.touch_inbound(CLIENTE)  # ventana abierta por defecto
        self._env = mock.patch.dict(os.environ, {"VOICE_NOTES_ENABLED": "true", "VOICE_REPEAT_HOURS": "24",
                                                 "VOICE_MAX_PER_TURN": "1", "VOICE_MEDIA_TTL_DAYS": "25"})
        self._env.start()
        self._staff = mock.patch.dict(voice_notes._cfg, {"is_staff_role": lambda phone: False})
        self._staff.start()

    def tearDown(self):
        self._staff.stop()
        self._env.stop()
        voice_notes.validate()


class MapaYArchivos(Base):
    def test_las_7_ocasiones_tienen_audio_y_coinciden_con_el_manifiesto(self):
        self.assertEqual(set(voice_notes.AUDIOS), set(Ocasion))
        self.assertEqual(len(voice_notes.AUDIOS), 7)
        manifest = json.loads(voice_notes.MANIFEST.read_text(encoding="utf-8"))
        for ocasion, mp3 in voice_notes.AUDIOS.items():
            entry = manifest[mp3]
            self.assertEqual(entry["ogg"], entry["sha256"][:16] + ".ogg", ocasion)
            self.assertTrue((voice_notes.OUT_DIR / entry["ogg"]).is_file(), ocasion)
            src = ROOT / "Teo Audios" / mp3
            if src.exists():  # el MP3 fuente no cambió desde la conversión
                self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), entry["sha256"], mp3)

    def test_los_ogg_son_opus_mono_y_caben_como_nota_de_voz(self):
        for ocasion, path in voice_notes._files.items():
            head = path.read_bytes()[:200]
            self.assertTrue(head.startswith(b"OggS"), ocasion)
            i = head.find(b"OpusHead")
            self.assertGreaterEqual(i, 0, ocasion)
            self.assertEqual(head[i + 9], 1, f"{ocasion}: debe ser mono")
            self.assertLessEqual(path.stat().st_size, voice_notes.MAX_VOICE_BYTES)

    def test_validacion_omite_ocasion_sin_archivo(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = json.loads(voice_notes.MANIFEST.read_text(encoding="utf-8"))
            Path(tmp, "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            for entry in manifest.values():  # copia todos menos la bienvenida
                if entry["ogg"] != manifest["Teo Bienvenida.mp3"]["ogg"]:
                    Path(tmp, entry["ogg"]).write_bytes((voice_notes.OUT_DIR / entry["ogg"]).read_bytes())
            problems = voice_notes.validate(Path(tmp, "manifest.json"), Path(tmp))
        self.assertEqual(len(problems), 1)
        self.assertIn("BIENVENIDA", problems[0])
        http = FakeHttp()
        with self.assertLogs("teo.notas_voz", level="INFO") as logs:
            result = run(voice_notes.request(http, CLIENTE, Ocasion.BIENVENIDA))
        self.assertEqual(result, "fallback")
        self.assertEqual(http.calls, [])
        self.assertIn("BIENVENIDA: fallback", "\n".join(logs.output))


class ConversionConCache(unittest.TestCase):
    def _load(self):
        spec = importlib.util.spec_from_file_location("convert_voice_notes", ROOT / "tools" / "convert_voice_notes.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_no_reconvierte_si_el_mp3_no_cambio_y_si_cuando_cambia(self):
        conv = self._load()
        with tempfile.TemporaryDirectory() as tmp:
            src_dir, out_dir = Path(tmp, "src"), Path(tmp, "out")
            src_dir.mkdir(), out_dir.mkdir()
            mp3 = src_dir / "Teo Prueba.mp3"
            mp3.write_bytes(b"audio-1")
            converted = []

            def fake_convert(src, dst):
                converted.append(src.name)
                dst.write_bytes(b"OggS-fake")

            with mock.patch.multiple(conv, SOURCE_DIR=src_dir, OUT_DIR=out_dir, convert=fake_convert), \
                    mock.patch.object(conv.shutil, "which", return_value=None), \
                    mock.patch("builtins.print"):
                first, _ = conv.build_manifest(check_only=False)
                conv.build_manifest(check_only=False)
                self.assertEqual(len(converted), 1)  # mismo hash: no se vuelve a convertir
                mp3.write_bytes(b"audio-2")
                _, problems = conv.build_manifest(check_only=True)
                self.assertEqual(len(problems), 1)  # --check detecta el cambio
                second, _ = conv.build_manifest(check_only=False)
            self.assertEqual(len(converted), 2)
            self.assertNotEqual(first["Teo Prueba.mp3"]["ogg"], second["Teo Prueba.mp3"]["ogg"])


class ReglasDeEnvio(Base):
    def test_envia_con_voice_true_y_reutiliza_el_media_id(self):
        http = FakeHttp()
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO)), "enviado")
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.OFERTA_INSCRIPCION)), "enviado")
        uploads = [c for c in http.calls if c[0] == "upload"]
        audios = [c[1] for c in http.calls if c[0] == "audio"]
        self.assertEqual(len(uploads), 2)  # un archivo distinto por ocasión
        self.assertEqual(uploads[0][2], "audio/ogg")
        self.assertEqual(audios[0]["audio"], {"id": "MEDIA1", "voice": True})
        with storage._connection() as conn:
            conn.execute("DELETE FROM voice_note_log")
        run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO))
        self.assertEqual(len([c for c in http.calls if c[0] == "upload"]), 2)  # usó la caché
        self.assertEqual([c[1] for c in http.calls if c[0] == "audio"][-1]["audio"]["id"], "MEDIA1")

    def test_media_id_vencido_se_vuelve_a_subir(self):
        http = FakeHttp()
        run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO))
        with storage._connection() as conn:
            conn.execute("UPDATE voice_media SET uploaded_at = datetime('now', '-26 days')")
            conn.execute("DELETE FROM voice_note_log")
        run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO))
        self.assertEqual(http.kinds(), ["upload", "audio", "upload", "audio"])

    def test_media_id_rechazado_se_resube_una_sola_vez(self):
        http = FakeHttp()
        run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO))
        with storage._connection() as conn:
            conn.execute("DELETE FROM voice_note_log")
        http.fail_audio = 1  # Meta rechaza el id guardado
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO)), "enviado")
        self.assertEqual(http.kinds(), ["upload", "audio", "audio", "upload", "audio"])

    def test_fuera_de_ventana_no_sale_nada(self):
        _set_inbound_hours_ago(CLIENTE, 30)
        http = FakeHttp()
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO)),
                         "omitido:fuera_de_ventana")
        self.assertEqual(http.calls, [])

    def test_equipo_en_su_rol_no_recibe_audios(self):
        http = FakeHttp()
        with mock.patch.dict(voice_notes._cfg, {"is_staff_role": lambda phone: True}):
            self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.BIENVENIDA)), "omitido:equipo")
        self.assertEqual(http.calls, [])

    def test_desactivadas_por_variable(self):
        http = FakeHttp()
        with mock.patch.dict(os.environ, {"VOICE_NOTES_ENABLED": "false"}):
            self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.BIENVENIDA)), "omitido:desactivadas")
        self.assertEqual(http.calls, [])

    def test_antirrepeticion_y_solo_una_vez(self):
        http = FakeHttp()
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO)), "enviado")
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO)), "omitido:repetida")
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.BIENVENIDA)), "enviado")
        with storage._connection() as conn:  # pasaron 2 días
            conn.execute("UPDATE voice_note_log SET sent_at = datetime('now', '-48 hours')")
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO)), "enviado")
        self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.BIENVENIDA)), "omitido:ya_enviada")

    def test_una_por_turno_y_despues_del_texto(self):
        http = FakeHttp()

        async def turno():
            token = voice_notes.start_turn()
            try:
                first = await voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO)
                second = await voice_notes.request(http, CLIENTE, Ocasion.OFERTA_INSCRIPCION)
                await http.post(main.WHATSAPP_API_URL, json={"type": "text", "text": {"body": "hola"}})
                await voice_notes.flush(http)
                return first, second
            finally:
                voice_notes.end_turn(token)

        self.assertEqual(run(turno()), ("en_cola", "omitido:tope_por_turno"))
        self.assertEqual(http.kinds(), ["text", "upload", "audio"])

    def test_fallas_de_subida_o_envio_no_lanzan_y_registran_fallback(self):
        for http in (FakeHttp(fail_upload=5), FakeHttp(fail_audio=5)):
            with storage._connection() as conn:
                conn.execute("DELETE FROM voice_media")
            with self.assertLogs("teo.notas_voz", level="INFO") as logs:
                self.assertEqual(run(voice_notes.request(http, CLIENTE, Ocasion.EXPLICACION_NEGOCIO)), "fallback")
            self.assertIn("EXPLICACION_NEGOCIO: fallback", "\n".join(logs.output))
            self.assertNotIn("text", http.kinds())  # sin texto extra de respaldo
        with storage._connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM voice_note_log").fetchone()[0], 0)

    def test_logs_sin_telefono_nombre_ni_contenido(self):
        http = FakeHttp()
        with self.assertLogs("teo", level="DEBUG") as logs:
            run(voice_notes.request(http, CLIENTE, Ocasion.BIENVENIDA))
            run(voice_notes.request(http, CLIENTE, Ocasion.BIENVENIDA))
            _set_inbound_hours_ago(CLIENTE, 30)
            run(voice_notes.request(http, CLIENTE, Ocasion.PEDIDO_APROBADO))
        joined = "\n".join(logs.output)
        self.assertNotIn(CLIENTE[-10:], joined)
        self.assertNotIn(CLIENTE[-4:], joined)
        self.assertNotIn(NOMBRE, joined)
        self.assertIn(f"id={voice_notes.masked_id(CLIENTE)}", joined)
        for result in ("enviado", "omitido:ya_enviada", "omitido:fuera_de_ventana"):
            self.assertIn(result, joined)
        with storage._connection() as conn:  # la BD tampoco guarda el teléfono
            rows = [tuple(r) for r in conn.execute("SELECT * FROM voice_note_log").fetchall()]
        self.assertFalse(any(CLIENTE[-10:] in str(r) for r in rows))


class Disparadores(Base):
    def test_herramienta_solo_acepta_negocio_y_suscripcion(self):
        http = FakeHttp()
        self.assertIn("ERROR", run(main._request_voice_note(http, CLIENTE, ocasion="BIENVENIDA")))
        self.assertIn("ERROR", run(main._request_voice_note(http, CLIENTE)))
        self.assertTrue(run(main._request_voice_note(http, CLIENTE, ocasion="SUSCRIPCION")).startswith("OK"))
        self.assertIn("No se mandó", run(main._request_voice_note(http, CLIENTE, ocasion="SUSCRIPCION")))
        tool = main.VOICE_NOTE_TOOL["function"]
        self.assertEqual(tool["parameters"]["properties"]["ocasion"]["enum"], ["EXPLICACION_NEGOCIO", "SUSCRIPCION"])
        self.assertIn(main.VOICE_NOTE_TOOL, main.ALL_TOOLS)

    def test_respuesta_a_seguimiento_de_cliente_inactivo(self):
        phone = "5215596667777"
        _set_inbound_hours_ago(phone, 72)
        self.assertFalse(storage.is_followup_reply(phone))  # sin seguimiento enviado
        storage.log_followup(phone, "habito", 1)
        self.assertTrue(storage.is_followup_reply(phone))
        storage.touch_inbound(phone)
        self.assertFalse(storage.is_followup_reply(phone))  # ya estaba activo
        self.assertFalse(storage.is_followup_reply("5215598889999"))  # nunca escribió

    def test_nuevo_distribuidor_solo_cuando_paga_el_propio_aspirante(self):
        calls = []

        async def voice(http, phone):
            calls.append(phone)

        async def say(http, to, text):
            return None

        async def ping(http, enrollment):
            return None

        async def deliver(http, phone, text, tipo, folio):
            return "enviado"

        for origin, expected in (("directo", [CLIENTE]), ("patrocinador", [])):
            calls.clear()
            enrollment = {"id": 1, "origin": origin, "full_name": "Ana Prueba", "phone": "5215590001111",
                          "address": "x"}
            with mock.patch.dict(enrollment_flow._cfg, {"voice": voice, "deliver": deliver}), \
                    mock.patch.object(enrollment_flow, "_say", say), \
                    mock.patch.object(enrollment_flow, "send_ping", ping), \
                    mock.patch.object(enrollment_flow.storage, "get_enrollment_by_order", return_value=enrollment), \
                    mock.patch.object(enrollment_flow.storage, "get_enrollment", return_value=enrollment), \
                    mock.patch.object(enrollment_flow.storage, "set_enrollment_stage"):
                run(enrollment_flow.on_payment_approved(None, {"id": 9, "phone": CLIENTE}, "control"))
            self.assertEqual(calls, expected, origin)

    def test_webhook_bienvenida_sale_despues_de_la_respuesta(self):
        phone = "5215592223333"
        http = FakeHttp()
        body = {"entry": [{"changes": [{"value": {"messages": [
            {"from": phone, "id": "wamid.voz-bienvenida", "type": "text", "text": {"body": "hola"}}]}}]}]}

        async def inbound(http_client, sender):
            storage.touch_inbound(sender)

        async def allow(*args, **kwargs):
            return True

        async def no_points(*args, **kwargs):
            return False

        async def reply(http_client, sender, text):
            storage.log_message(sender, "user", text)
            return "¡Hola! Soy TEO."

        with mock.patch.object(main.network_commissions, "on_inbound", inbound), \
                mock.patch.object(main, "_passes_access_filter", allow), \
                mock.patch.object(main.belen_relay, "maybe_points_request", no_points), \
                mock.patch.object(main, "get_ai_response", reply):
            run(main.process_webhook_event(body, http))
            self.assertEqual(http.kinds()[-3:], ["text", "upload", "audio"])
            body["entry"][0]["changes"][0]["value"]["messages"][0]["id"] = "wamid.voz-bienvenida-2"
            n = len(http.calls)
            run(main.process_webhook_event(body, http))  # ya tiene historial: no hay otra bienvenida
            self.assertNotIn("audio", http.kinds()[n:])


if __name__ == "__main__":
    unittest.main()
