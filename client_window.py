"""Ventana de 24 h de WhatsApp para avisos a CLIENTES (evita el error 131047).

Meta solo permite texto libre/imagen a un cliente durante 24 h desde su último mensaje. Los avisos que el equipo
dispara más tarde (remisión, cotización/opciones de envío, pago autorizado/rechazado, desbloqueo del plan) pasan
por `deliver`:

- Ventana abierta  → se envía igual que siempre.
- Ventana cerrada  → el aviso se guarda (held_messages, estado 'cliente_en_espera') y, si CLIENT_UPDATE_TEMPLATE
  está definida, se manda la plantilla UTILITY `teo_actualizacion_pedido` (es_MX) como máximo una vez cada
  PING_GAP_HOURS por cliente. Si no está definida o Meta la rechaza, solo se guarda y se registra en logs.
- Cuando el cliente escribe → `deliver_pending` le entrega lo guardado, en orden, antes de que TEO responda.

No cambia textos ni reglas de negocio; el equipo interno (en su rol) sigue por su propio camino (team_hours).
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta

import storage
from channel_config import mask_phone

logger = logging.getLogger("teo.ventana_cliente")

WINDOW_HOURS = 23.5
PING_GAP_HOURS = 12
STATUS = "cliente_en_espera"
# Plantilla UTILITY es_MX: "Hola {{1}}, hay una actualización de tu {{2}} con folio {{3}} en I'AM. Responde a este
# mensaje para recibir el detalle por aquí."  Pie "TEO · I'AM", botón de respuesta rápida "Ver actualización".
# {{1}} nombre de pila (o "cliente"), {{2}} tipo (pedido / cotización de envío / remisión), {{3}} folio (#152).
TEMPLATE_ACTUALIZACION = "teo_actualizacion_pedido"

_cfg = {
    "send_text": None,      # async (http, to, text) -> bool        envío directo (sin retención)
    "send_image": None,     # async (http, to, media_id, caption) -> bool
    "send_template": None,  # async (http, to, name, params) -> bool
    "legacy_send": None,    # async (http, to, kind, payload) -> None  camino de siempre (equipo en su rol)
    "is_staff_role": None,  # (phone) -> bool                       equipo interno que NO está en "mi plan"
    "remember": None,       # (phone, text) -> None                 historial de la conversación
    "first_name": None,     # (phone) -> str | None
    "clock": None,          # () -> datetime (pruebas)
}
_after_handlers: dict = {}  # nombre -> callable(http, phone, info) ejecutado al entregar de verdad
_last_ping: dict = {}       # últimos 10 dígitos -> datetime de la última plantilla


def configure(**kwargs) -> None:
    unknown = set(kwargs) - set(_cfg)
    if unknown:
        raise ValueError(f"Opciones desconocidas: {unknown}")
    _cfg.update(kwargs)


def on_delivered(name: str, handler) -> None:
    """Registra qué hacer cuando un aviso guardado por fin le llega al cliente (p. ej. marcar la remisión)."""
    _after_handlers[name] = handler


def _now() -> datetime:
    return _cfg["clock"]() if _cfg["clock"] else datetime.now()


def _last10(phone) -> str:
    return "".join(c for c in str(phone or "") if c.isdigit())[-10:]


def template_name() -> str | None:
    """Plantilla activa. Vacía por defecto: se activa en Railway cuando Meta la apruebe."""
    return (os.environ.get("CLIENT_UPDATE_TEMPLATE") or "").strip() or None


def in_window(phone: str) -> bool:
    hours = storage.hours_since_inbound(phone)
    return hours is not None and hours <= WINDOW_HOURS


async def _send_now(http, phone: str, kind: str, payload: dict) -> bool:
    if kind == "text":
        return bool(await _cfg["send_text"](http, phone, payload["text"]))
    if kind == "image":
        return bool(await _cfg["send_image"](http, phone, payload["media_id"], payload.get("caption")))
    raise ValueError(f"Tipo de aviso a cliente no soportado: {kind}")


async def deliver(http, phone: str, kind: str, payload: dict, *, tipo: str, folio: str,
                  remember: bool = True, after: dict | None = None) -> str:
    """Envía o guarda un aviso al cliente. Devuelve 'enviado' | 'en_espera' | 'error'.

    kind: 'text' ({'text'}) o 'image' ({'media_id', 'caption'}). tipo/folio alimentan la plantilla.
    after: {'handler': nombre, ...datos} → se ejecuta solo si el aviso quedó guardado y se entrega después.
    """
    if _cfg["is_staff_role"] and _cfg["is_staff_role"](phone):
        await _cfg["legacy_send"](http, phone, kind, payload)
        return "enviado"
    if in_window(phone):
        ok = await _send_now(http, phone, kind, payload)
        if ok:  # entrega inmediata: el flujo que llamó sigue con su lógica de siempre; `after` es solo para diferidas
            await _finish(http, phone, kind, payload, remember, None)
        return "enviado" if ok else "error"

    data = dict(payload, _meta={"tipo": tipo, "folio": folio, "remember": remember, "after": after})
    storage.hold_message(phone, kind, json.dumps(data, ensure_ascii=False), _now().strftime("%Y-%m-%d %H:%M:%S"),
                         status=STATUS)
    logger.info("Aviso al cliente %s (%s %s) guardado: no ha escrito en 24 h; se le entrega cuando responda.",
                mask_phone(phone), tipo, folio)
    await _ping(http, phone, tipo, folio)
    return "en_espera"


async def _ping(http, phone: str, tipo: str, folio: str) -> bool:
    name = template_name()
    if not name:
        logger.warning("Sin CLIENT_UPDATE_TEMPLATE: el cliente %s no recibe aviso de su %s %s hasta que escriba.",
                       mask_phone(phone), tipo, folio)
        return False
    last = _last_ping.get(_last10(phone))
    if last is not None and _now() - last < timedelta(hours=PING_GAP_HOURS):
        return False
    first = (_cfg["first_name"](phone) if _cfg["first_name"] else None) or "cliente"
    ok = await _cfg["send_template"](http, phone, name, [first, tipo, folio])
    if ok:
        _last_ping[_last10(phone)] = _now()
        logger.info("Plantilla %s enviada a %s (%s %s).", name, mask_phone(phone), tipo, folio)
    else:
        logger.warning("Meta no aceptó la plantilla %s para %s (¿aún no aprobada en es_MX?). El aviso queda guardado.",
                       name, mask_phone(phone))
    return ok


async def _finish(http, phone: str, kind: str, payload: dict, remember: bool, after: dict | None) -> None:
    if remember and kind == "text" and _cfg["remember"]:
        _cfg["remember"](phone, payload["text"])
    if after:
        handler = _after_handlers.get(after.get("handler"))
        if handler:
            try:
                await handler(http, phone, after)
            except Exception:
                logger.exception("Falló el paso posterior a la entrega (%s) para %s.", after.get("handler"), mask_phone(phone))


def pending(phone: str) -> list:
    return storage.list_held_messages(phone, statuses=(STATUS,))


async def deliver_pending(http, phone: str) -> int:
    """El cliente escribió (ventana abierta): entrega lo guardado en orden. Se detiene si un envío falla."""
    delivered = 0
    for row in pending(phone):
        data = json.loads(row["payload"])
        meta = data.pop("_meta", {}) or {}
        try:
            ok = await _send_now(http, phone, row["kind"], data)
        except Exception:
            logger.exception("No se pudo entregar el aviso guardado %s a %s.", row["id"], mask_phone(phone))
            ok = False
        if not ok:
            break
        storage.set_held_status([row["id"]], "entregado", _now().strftime("%Y-%m-%d %H:%M:%S"))
        await _finish(http, phone, row["kind"], data, meta.get("remember", True), meta.get("after"))
        delivered += 1
    if delivered:
        logger.info("Entregados %s aviso(s) guardados al cliente %s.", delivered, mask_phone(phone))
    return delivered


def staff_note(status: str) -> str:
    """Texto para el equipo cuando el aviso no salió en ese momento (sin teléfonos)."""
    if status != "en_espera":
        return ""
    extra = " Le mandé el aviso para que responda." if template_name() else ""
    return f" ⏳ El cliente no ha escrito en 24 h: el mensaje quedó guardado y le llega en cuanto responda.{extra}"
