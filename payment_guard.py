"""Pagos duplicados: detecta comprobantes repetidos o reutilizados y avisa a Araceli para corroborar.

Casos (siempre los decide un humano; TEO nunca da por bueno ni autoriza un pago):
- Mismo comprobante reutilizado en OTRO pedido (misma imagen o misma referencia bancaria): el pedido nuevo se
  marca `duplicate_of`, Control lo ve con advertencia y Araceli recibe una alerta.
- Otra foto de pago cuando el pedido YA tiene un comprobante en revisión: no se manda otra vez a Control; al
  cliente se le dice que no hace falta pagar de nuevo y Araceli recibe una alerta por si hubo un segundo pago.
- Reenvío del mismo comprobante (misma imagen): solo se le confirma al cliente que ya quedó registrado.
- Foto de pago poco después de que su pedido ya fue autorizado: se le confirma al cliente y se alerta a Araceli.

Las alertas tienen antirrepetición (ALERT_GAP_MINUTES por pedido y motivo). Los logs no llevan teléfonos,
nombres, montos ni referencias: solo el número de pedido y el motivo.
"""
from __future__ import annotations

import hashlib
import logging
import re

import storage

logger = logging.getLogger("teo.pagos_duplicados")

ALERT_GAP_MINUTES = 30
RECENT_AUTHORIZED_HOURS = 24
_NOT_READABLE = {"", "NOLEGIBLE", "NA", "NINGUNO", "NINGUNA"}

_cfg = {
    "send_text": None,    # async (http, to, text)              aviso al equipo (respeta horario/Modo Comida)
    "send_image": None,   # async (http, to, media_id, caption)
    "araceli": None,      # teléfono de Araceli (Control)
    "label": None,        # (order) -> str   nombre + #pedido, sin teléfono
    "amount": None,       # (order) -> str   monto esperado como lo ve Control
}

REASONS = {
    "reutilizado": "el comprobante coincide con el de OTRO pedido",
    "segundo_comprobante": "mandó otro comprobante cuando su pedido ya tenía uno en revisión",
    "pago_tras_autorizado": "mandó otro comprobante después de que su pedido ya fue autorizado",
}


def configure(**kwargs) -> None:
    unknown = set(kwargs) - set(_cfg)
    if unknown:
        raise ValueError(f"Opciones desconocidas: {unknown}")
    _cfg.update(kwargs)


def fingerprint(image_bytes: bytes) -> str | None:
    return hashlib.sha256(image_bytes).hexdigest() if image_bytes else None


def extract_reference(vision_summary: str | None) -> str | None:
    """Referencia/folio que leyó la visión ("Referencia/folio: 1234 5678"), normalizada; None si no es útil."""
    match = re.search(r"referencia[^:\n]*:\s*(.+)", vision_summary or "", re.IGNORECASE)
    if not match:
        return None
    ref = re.sub(r"[^0-9A-Z]", "", match.group(1).upper())
    return ref if len(ref) >= 6 and ref not in _NOT_READABLE else None


def looks_like_payment(vision_summary: str | None) -> bool:
    """La visión leyó monto o referencia (no es, por ejemplo, la foto de un frasco)."""
    text = vision_summary or ""
    for field in ("monto", "referencia"):
        m = re.search(rf"{field}[^:\n]*:\s*(.+)", text, re.IGNORECASE)
        if m and "no legible" not in m.group(1).lower() and re.search(r"\d", m.group(1)):
            return True
    return False


def alert_text(order: dict, reason: str, other: dict | None = None) -> str:
    label = _cfg["label"](order) if _cfg["label"] else f"pedido #{order['id']}"
    lines = [
        "⚠️ *Posible pago duplicado* — corrobóralo en la cuenta bancaria antes de confirmar nada.",
        f"Pedido: #{order['id']} ({label})",
        f"Estado del pedido: {order.get('status')}",
        f"Monto esperado: {_cfg['amount'](order) if _cfg['amount'] else order.get('amount_expected') or 'no especificado'}",
        f"Motivo: {REASONS.get(reason, reason)}",
    ]
    if other:
        lines.append(f"Coincide con: pedido #{other['id']} (estado: {other.get('status')})")
    if order.get("proof_reference"):
        lines.append(f"Referencia leída: …{order['proof_reference'][-4:]}")
    lines.append("TEO no autorizó nada. Si hay un cobro doble, resuélvelo con el cliente solo por este mismo canal "
                 "oficial; TEO nunca te pedirá autorizar pagos ni compartir claves por otro chat.")
    return "\n".join(lines)


async def alert_araceli(http, order: dict, reason: str, other: dict | None = None, media_id: str | None = None) -> bool:
    """Alerta a Araceli una sola vez por pedido y motivo cada ALERT_GAP_MINUTES. Devuelve True si se mandó."""
    if not _cfg["araceli"] or not _cfg["send_text"]:
        logger.warning("Pago duplicado en pedido %s (%s) sin destinatario configurado.", order.get("id"), reason)
        return False
    if not storage.payment_alert_once(f"{order['id']}:{reason}", ALERT_GAP_MINUTES):
        logger.info("Pago duplicado en pedido %s (%s): alerta ya enviada hace poco, se omite.", order["id"], reason)
        return False
    await _cfg["send_text"](http, _cfg["araceli"], alert_text(order, reason, other))
    if media_id and _cfg["send_image"]:
        await _cfg["send_image"](http, _cfg["araceli"], media_id, f"Comprobante nuevo del pedido #{order['id']}")
    logger.info("Alerta de pago duplicado enviada a Control (pedido %s, %s).", order["id"], reason)
    return True
