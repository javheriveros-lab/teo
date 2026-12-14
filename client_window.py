"""Ventana de 24 h de WhatsApp para avisos a CLIENTES (evita el error 131047).

Meta solo permite texto libre/imagen a un cliente durante 24 h desde su último mensaje. Los avisos que el equipo
dispara más tarde (remisión, cotización/opciones de envío, pago autorizado/rechazado, desbloqueo del plan) pasan
por `deliver`:

- Ventana abierta  → se envía igual que siempre.
- Ventana cerrada  → el aviso se guarda (held_messages, estado 'cliente_en_espera') y, si CLIENT_UPDATE_TEMPLATE
  está definida, se manda la plantilla UTILITY de aviso (es_MX) como máximo una vez cada PING_GAP_HOURS por
  cliente. Si no está definida o Meta la rechaza, solo se guarda y se registra en logs.
  · `teo_aviso_pedido` (vigente): {{1}} nombre, {{2}} folio, {{3}} estado del flujo (ESTADOS).
  · `teo_actualizacion_pedido` (puente anterior): {{1}} nombre, {{2}} tipo, {{3}} folio.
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
# Plantilla UTILITY es_MX vigente: "Hola {{1}}, sobre tu pedido {{2}}: {{3}}. Responde a este mensaje para recibir
# el detalle por aquí."  {{1}} nombre de pila (o "cliente"), {{2}} folio (#152), {{3}} estado del flujo (ESTADOS).
TEMPLATE_AVISO = "teo_aviso_pedido"
# Puente anterior (Meta la reclasificó como Marketing): "Hola {{1}}, hay una actualización de tu {{2}} con folio {{3}}
# en I'AM. ..."  {{1}} nombre, {{2}} tipo, {{3}} folio.
TEMPLATE_ACTUALIZACION = "teo_actualizacion_pedido"

# {{3}} de teo_aviso_pedido: frases FIJAS por flujo. Nunca montos, datos de salud ni teléfonos (el detalle real se
# entrega cuando el cliente responde y se abre la ventana de 24 h). Sin saltos de línea (regla de Meta).
ESTADOS = {
    "remision": "tu remisión de compra ya está lista",
    "cotizacion": "ya tenemos la cotización de tu envío",
    "comprobante": "ya revisamos tu comprobante de pago",
    "inscripcion": "tu inscripción quedó registrada",
    "especialista": "ya tienes la respuesta de nuestro especialista",
    "puntos": "ya tenemos la respuesta a tu consulta de puntos",
    "comisiones": "ya tenemos la respuesta a tu consulta de comisiones",
}
ESTADO_GENERICO = "hay una actualización para ti"
# tipo que ya mandan los flujos -> clave de ESTADOS (así no se toca la lógica de cada flujo).
_ESTADO_POR_TIPO = {
    "remisión": "remision",
    "cotización de envío": "cotizacion",
    "pedido": "comprobante",          # pago confirmado/rechazado, pedido autorizado, plan desbloqueado
    "inscripción": "inscripcion",
    "caso": "especialista",           # respuesta de Alma a un caso clínico
    "consulta de puntos": "puntos",
    "consulta de comisiones": "comisiones",
}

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


def estado_for(tipo: str, estado: str | None = None) -> str:
    """Texto de {{3}}: clave explícita de ESTADOS o, si no, el que corresponde al tipo del flujo."""
    key = estado or _ESTADO_POR_TIPO.get((tipo or "").strip().lower())
    return ESTADOS.get(key, ESTADO_GENERICO)


def _folio_label(folio: str) -> str:
    """{{2}} debe leerse "sobre tu pedido #152"; si no hay folio real (p. ej. "de tu compra") se dice "en curso"."""
    folio = (folio or "").strip()
    return folio if folio[:1] in ("#", "R") and any(c.isdigit() for c in folio) else "en curso"


def template_params(name: str, first: str, tipo: str, folio: str, estado: str | None = None) -> list:
    if name == TEMPLATE_ACTUALIZACION:          # puente anterior: {{2}} tipo, {{3}} folio
        return [first, tipo, folio]
    return [first, _folio_label(folio), estado_for(tipo, estado)]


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
                  remember: bool = True, after: dict | None = None, estado: str | None = None) -> str:
    """Envía o guarda un aviso al cliente. Devuelve 'enviado' | 'en_espera' | 'error'.

    kind: 'text' ({'text'}) o 'image' ({'media_id', 'caption'}). tipo/folio/estado alimentan la plantilla;
    estado es una clave de ESTADOS (si falta, se deduce del tipo).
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
    await _ping(http, phone, tipo, folio, estado)
    return "en_espera"


async def _ping(http, phone: str, tipo: str, folio: str, estado: str | None = None) -> bool:
    name = template_name()
    if not name:
        logger.warning("Sin CLIENT_UPDATE_TEMPLATE: el cliente %s no recibe aviso de su %s %s hasta que escriba.",
                       mask_phone(phone), tipo, folio)
        return False
    last = _last_ping.get(_last10(phone))
    if last is not None and _now() - last < timedelta(hours=PING_GAP_HOURS):
        return False
    first = (_cfg["first_name"](phone) if _cfg["first_name"] else None) or "cliente"
    ok = await _cfg["send_template"](http, phone, name, template_params(name, first, tipo, folio, estado))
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
