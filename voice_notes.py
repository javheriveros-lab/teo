"""Notas de voz pregrabadas de TEO (audios de Jahvé) para ocasiones fijas.

Cada ocasión apunta a UN mp3 de `Teo Audios/`; `tools/convert_voice_notes.py` lo convierte a OGG/Opus mono
(`voice_notes/<hash>.ogg`) y deja el mapa en `voice_notes/manifest.json`. Aquí solo se lee ese mapa.

Reglas (todas antes de tocar la red):
- Solo clientes (el equipo en su rol no recibe audios) y solo dentro de la ventana de 24 h (nunca 131047).
- Antirrepetición: la misma ocasión no se repite en VOICE_REPEAT_HOURS; BIENVENIDA y NUEVO_DISTRIBUIDOR, nunca.
- Máximo VOICE_MAX_PER_TURN audios por destinatario en cada evento del webhook.
- Durante un evento el audio se encola y sale DESPUÉS del texto del turno (`flush`).
- Si el archivo falta, la subida falla o Meta lo rechaza: se registra `fallback` y se sigue sin texto extra.
- Logs: solo ocasión, resultado y un id = sha256(últimos 10 dígitos)[:8]. Nada de teléfonos ni contenidos.
"""
from __future__ import annotations

import contextvars
import enum
import hashlib
import json
import logging
import os
import unicodedata
from pathlib import Path

import storage

logger = logging.getLogger("teo.notas_voz")

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "voice_notes"
MANIFEST = OUT_DIR / "manifest.json"
MAX_VOICE_BYTES = 512 * 1024  # Meta solo muestra el botón de nota de voz hasta 512 KB


class Ocasion(str, enum.Enum):
    BIENVENIDA = "BIENVENIDA"
    PEDIDO_APROBADO = "PEDIDO_APROBADO"
    NUEVO_DISTRIBUIDOR = "NUEVO_DISTRIBUIDOR"
    REACTIVACION_DISTRIBUIDOR = "REACTIVACION_DISTRIBUIDOR"
    SEGUIMIENTO_CLIENTE_INACTIVO = "SEGUIMIENTO_CLIENTE_INACTIVO"
    EXPLICACION_NEGOCIO = "EXPLICACION_NEGOCIO"
    OFERTA_INSCRIPCION = "OFERTA_INSCRIPCION"


# Mapa central: ocasión -> nombre EXACTO del mp3 en "Teo Audios/" (el único lugar donde se cambia un audio).
AUDIOS = {
    Ocasion.BIENVENIDA: "Teo Bienvenida.mp3",
    Ocasion.PEDIDO_APROBADO: "Teo pedido aprovado.mp3",
    Ocasion.NUEVO_DISTRIBUIDOR: "Teo Nuevo distrivuidor .mp3",
    Ocasion.REACTIVACION_DISTRIBUIDOR: "Teo reactivación .mp3",  # mapeada, sin disparador por ahora
    Ocasion.SEGUIMIENTO_CLIENTE_INACTIVO: "Teo recordatorio para cliente que ya no contestó.mp3",
    Ocasion.EXPLICACION_NEGOCIO: "TEO Explicación del negocio .mp3",
    Ocasion.OFERTA_INSCRIPCION: "Teo Suscripción .mp3",  # membresía / inscripción de socio
}
ONCE_EVER = {Ocasion.BIENVENIDA, Ocasion.NUEVO_DISTRIBUIDOR}
# Las únicas que TEO puede pedir con la herramienta `enviar_nota_de_voz` (nombre visible -> ocasión).
TOOL_OCASIONES = {"EXPLICACION_NEGOCIO": Ocasion.EXPLICACION_NEGOCIO, "SUSCRIPCION": Ocasion.OFERTA_INSCRIPCION}

_cfg = {
    "upload": None,         # async (http, path: Path) -> media_id | None
    "send_audio": None,     # async (http, to, media_id) -> bool   (payload audio con voice=true)
    "is_staff_role": None,  # (phone) -> bool  equipo interno en su rol (no recibe audios)
    "in_window": None,      # (phone) -> bool  ventana de 24 h abierta
}
_files: dict = {}  # Ocasion -> Path del .ogg validado
_queue: contextvars.ContextVar = contextvars.ContextVar("voice_queue", default=None)


def configure(**kwargs) -> None:
    unknown = set(kwargs) - set(_cfg)
    if unknown:
        raise ValueError(f"Opciones desconocidas: {unknown}")
    _cfg.update(kwargs)


def enabled() -> bool:
    return (os.environ.get("VOICE_NOTES_ENABLED") or "true").strip().lower() not in ("0", "false", "no", "off")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def repeat_hours() -> float:
    return _env_float("VOICE_REPEAT_HOURS", 24)


def max_per_turn() -> int:
    return int(_env_float("VOICE_MAX_PER_TURN", 1))


def media_ttl_days() -> float:
    return _env_float("VOICE_MEDIA_TTL_DAYS", 25)


def masked_id(phone) -> str:
    last10 = "".join(c for c in str(phone or "") if c.isdigit())[-10:]
    return hashlib.sha256(last10.encode()).hexdigest()[:8]


def _phone_key(phone) -> str:
    """Llave guardada en la BD: hash de los últimos 10 dígitos (nunca el teléfono)."""
    last10 = "".join(c for c in str(phone or "") if c.isdigit())[-10:]
    return hashlib.sha256(last10.encode()).hexdigest()[:16]


def _log(ocasion, result: str, phone) -> None:
    logger.info("Nota de voz %s: %s (id=%s)", getattr(ocasion, "value", ocasion), result, masked_id(phone))


def validate(manifest_path: Path = None, out_dir: Path = None) -> list[str]:
    """Revisa el mapa al arrancar. Devuelve problemas (vacía = todo bien); la ocasión con problema se omite."""
    manifest_path, out_dir = manifest_path or MANIFEST, out_dir or OUT_DIR
    _files.clear()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        problems = [f"No pude leer {manifest_path.name}; notas de voz desactivadas."]
        logger.warning(problems[0])
        return problems
    manifest = {unicodedata.normalize("NFC", k): v for k, v in manifest.items()}
    problems = []
    for ocasion, mp3 in AUDIOS.items():
        entry = manifest.get(unicodedata.normalize("NFC", mp3))
        path = out_dir / entry["ogg"] if entry and entry.get("ogg") else None
        if not path or not path.is_file():
            problems.append(f"{ocasion.value}: falta el audio convertido de '{mp3}'.")
        elif path.stat().st_size > MAX_VOICE_BYTES:
            problems.append(f"{ocasion.value}: el audio pesa más de 512 KB (no se vería como nota de voz).")
        else:
            _files[ocasion] = path
    for p in problems:
        logger.warning("Notas de voz: %s", p)
    logger.info("Notas de voz listas: %d de %d ocasiones.", len(_files), len(AUDIOS))
    return problems


def _skip_reason(phone: str, ocasion: Ocasion, queued: list) -> str | None:
    if not enabled():
        return "desactivadas"
    if ocasion not in _files:
        return None  # se registra como fallback (falta archivo), no como omitido
    if _cfg["is_staff_role"] and _cfg["is_staff_role"](phone):
        return "equipo"
    if not (_cfg["in_window"] and _cfg["in_window"](phone)):
        return "fuera_de_ventana"
    mine = [o for p, o in queued if p == phone]
    if len(mine) >= max_per_turn():
        return "tope_por_turno"
    if ocasion in mine:
        return "repetida"
    key = _phone_key(phone)
    if ocasion in ONCE_EVER and storage.voice_note_sent_ever(key, ocasion.value):
        return "ya_enviada"
    if storage.voice_note_sent_within(key, ocasion.value, repeat_hours()):
        return "repetida"
    return None


async def request(http, phone: str, ocasion: Ocasion) -> str:
    """Pide una nota de voz. Devuelve 'en_cola' | 'enviado' | 'fallback' | 'omitido:<motivo>'. Nunca lanza."""
    try:
        queue = _queue.get()
        reason = _skip_reason(phone, ocasion, queue or [])
        if reason:
            _log(ocasion, f"omitido:{reason}", phone)
            return f"omitido:{reason}"
        if ocasion not in _files:
            _log(ocasion, "fallback", phone)
            return "fallback"
        if queue is not None:  # dentro de un evento: sale después del texto del turno
            queue.append((phone, ocasion))
            return "en_cola"
        return await _deliver(http, phone, ocasion)
    except Exception:
        logger.exception("Nota de voz %s: error inesperado (id=%s).", getattr(ocasion, "value", ocasion),
                         masked_id(phone))
        return "fallback"


def start_turn():
    """Abre la cola del evento del webhook; devuelve el token para `end_turn`."""
    return _queue.set([])


def end_turn(token) -> None:
    _queue.reset(token)


async def flush(http) -> None:
    """Envía lo encolado en este evento (después del texto del turno) y vacía la cola."""
    queue = _queue.get()
    if not queue:
        return
    pending, queue[:] = list(queue), []
    for phone, ocasion in pending:
        try:
            await _deliver(http, phone, ocasion)
        except Exception:
            logger.exception("Nota de voz %s: error inesperado (id=%s).", ocasion.value, masked_id(phone))


async def _media_id(http, ocasion: Ocasion, force: bool = False) -> tuple[str | None, bool]:
    """(media_id, venía_de_caché). Reutiliza el id de Meta hasta VOICE_MEDIA_TTL_DAYS; si no, vuelve a subir."""
    path = _files[ocasion]
    if not force:
        cached = storage.get_voice_media(path.name, media_ttl_days())
        if cached:
            return cached, True
    media_id = await _cfg["upload"](http, path) if _cfg["upload"] else None
    if media_id:
        storage.save_voice_media(path.name, media_id)
    return media_id, False


async def _deliver(http, phone: str, ocasion: Ocasion) -> str:
    if not _cfg["in_window"] or not _cfg["in_window"](phone):  # la ventana pudo cerrarse mientras tanto
        _log(ocasion, "omitido:fuera_de_ventana", phone)
        return "omitido:fuera_de_ventana"
    media_id, cached = await _media_id(http, ocasion)
    ok = bool(media_id) and await _cfg["send_audio"](http, phone, media_id)
    if not ok and cached:  # id vencido o rechazado: una sola resubida
        media_id, _ = await _media_id(http, ocasion, force=True)
        ok = bool(media_id) and await _cfg["send_audio"](http, phone, media_id)
    if not ok:
        _log(ocasion, "fallback", phone)
        return "fallback"
    storage.log_voice_note(_phone_key(phone), ocasion.value)
    _log(ocasion, "enviado", phone)
    return "enviado"
