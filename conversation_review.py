"""Revisión de conversaciones por el equipo interno: solo Belén y Jacob pueden ver las conversaciones de los
contactos y corregir mensajes de TEO, con auditoría de cada edición.

Limitación del canal: la API de WhatsApp Cloud (Meta) NO permite que un negocio edite ni borre un mensaje ya
entregado en el chat del cliente. Por eso "editar" un mensaje de TEO significa:
1. Se envía al cliente el texto corregido como mensaje nuevo, marcado como corrección.
2. En la base de datos el mensaje original queda reemplazado por el corregido (se conserva el original en
   `original_content`) y la memoria de TEO también se corrige, para que siga la conversación con lo correcto.
3. Se registra la edición en `message_edits` (quién, texto original, texto final, estado del envío).
Fuera de la ventana de 24 h de Meta no se puede mandar texto libre: la edición se registra como no enviada y
no se modifica el historial.

TEO no tiene una cola de borradores para clientes (sus respuestas salen al momento); lo que se puede corregir
es cualquier mensaje ya enviado por TEO, por defecto el último.
"""
import logging
import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import client_ref
import storage
from channel_config import mask_phone

logger = logging.getLogger("teo.revision")

# Interruptor para el futuro: revisión previa de respuestas antes de enviarlas. DESACTIVADO por defecto; con
# False (o sin la variable) TEO responde al momento como siempre. Activarlo hoy no cambia nada todavía: solo
# deja el punto de enganche (`review_mode_active`) para implementar la cola de borradores si se decide.
MODO_REVISION_ACTIVO = os.environ.get("MODO_REVISION_ACTIVO", "false").strip().lower() in ("1", "true", "si", "sí")
# Las correcciones más largas se mandan en varias partes (WhatsApp corta a 4096; partes cortas se leen mejor).
MAX_CHARS_CORRECCION = int(os.environ.get("MAX_CHARS_CORRECCION", "1450"))

LOCAL_TZ = ZoneInfo("America/Mexico_City")
WINDOW_HOURS = 24
MAX_VIEW_CHARS = 3600
MAX_LINE_CHARS = 350
CORRECTION_PREFIX = "✏️ *Corrección de mi mensaje anterior:*\n\n"
DISPLAY_NAMES = {"Belen": "Belén", "Jacob": "Jacob"}
DENIED_TEXT = "⛔ No tienes permiso para ver conversaciones ni editar mensajes."

_editors = {}          # últimos 10 dígitos -> "Belen" | "Jacob"
_staff_last10 = set()  # conversaciones internas que no se listan ni se editan
_send_ok = None        # async (http, to, text) -> bool
_replace_history = None  # (phone, old_text, new_text) -> None


def _last10(phone) -> str:
    return re.sub(r"\D", "", phone or "")[-10:]


def configure(editors: dict, staff_phones, send_ok, replace_history) -> None:
    global _editors, _staff_last10, _send_ok, _replace_history
    _editors = {_last10(phone): name for phone, name in editors.items() if phone}
    _staff_last10 = {_last10(p) for p in staff_phones if p}
    _send_ok, _replace_history = send_ok, replace_history


def review_mode_active() -> bool:
    return MODO_REVISION_ACTIVO


def split_text(text: str, max_chars: int = None) -> list:
    """Parte un texto en trozos <= max_chars, cortando de preferencia en saltos de línea, luego en fin de
    oración y luego entre palabras; nunca parte una palabra salvo que ella sola exceda el límite."""
    max_chars = max_chars or MAX_CHARS_CORRECCION
    text = (text or "").strip()
    if len(text) <= max_chars:
        return [text] if text else []
    parts, rest = [], text
    while len(rest) > max_chars:
        window = rest[: max_chars + 1]
        cut = window.rfind("\n")
        if cut < max_chars * 0.4:
            ends = [m.end() for m in re.finditer(r"[.!?…](?:\s|$)", window[:max_chars])]
            cut = ends[-1] if ends and ends[-1] >= max_chars * 0.4 else -1
        if cut < max_chars * 0.4:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = max_chars
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        parts.append(rest)
    return [p for p in parts if p]


def correction_messages(text: str) -> list:
    parts = split_text(text)
    if len(parts) == 1:
        return [CORRECTION_PREFIX + parts[0]]
    return [f"✏️ *Corrección de mi mensaje anterior ({i}/{len(parts)}):*\n\n{part}" for i, part in enumerate(parts, 1)]


def get_staff_member(phone: str):
    """'Belen' o 'Jacob' si el teléfono es de uno de ellos; None para cualquier otro."""
    digits = _last10(phone)
    return _editors.get(digits) if len(digits) == 10 else None


def is_authorized_conversation_editor(phone: str) -> bool:
    return get_staff_member(phone) is not None


def _display(editor_name: str) -> str:
    return DISPLAY_NAMES.get(editor_name, editor_name or "equipo")


# ---------------------------------------------------------------------------
# Formato
# ---------------------------------------------------------------------------

def _parse_ts(value):
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _local(value) -> str:
    ts = _parse_ts(value)
    return ts.astimezone(LOCAL_TZ).strftime("%d/%m %H:%M") if ts else "--"


def _ago(value) -> str:
    ts = _parse_ts(value)
    if not ts:
        return "--"
    minutes = int((datetime.now(timezone.utc) - ts).total_seconds() // 60)
    if minutes < 60:
        return f"hace {max(minutes, 0)} min"
    if minutes < 48 * 60:
        return f"hace {minutes // 60} h"
    return f"hace {minutes // 1440} días"


def _short(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _contact_name(phone: str) -> str:
    customer = storage.get_customer(phone) or {}
    profile = storage.get_verified_profile(phone) or {}
    return customer.get("name") or profile.get("name") or client_ref.name_of(phone) or "Contacto sin nombre registrado"


def _contact_status(phone: str) -> str:
    try:
        state = storage.get_access_state(phone)
    except Exception:
        return ""
    parts = [state.get("origen")]
    if state.get("es_distribuidor_verificado"):
        parts.append("verificado")
    parts.append(state.get("estatus_compra"))
    return "/".join(p for p in parts if p)


_last_list = {}       # editor (últimos 10) -> teléfonos de su última lista de "conversaciones recientes"


def _resolve_phone(telefono: str = None, nombre: str = None, editor_phone: str = None):
    """Devuelve (teléfono guardado, error). Acepta el número de la última lista, "#pedido", nombre o teléfono."""
    for ref in (telefono, nombre):
        ref_text = str(ref or "").strip().lstrip("#") if ref and re.fullmatch(r"\s*\d{1,2}\s*", str(ref)) else None
        listed = _last_list.get(_last10(editor_phone), [])
        if ref_text and 1 <= int(ref_text) <= len(listed):
            return listed[int(ref_text) - 1], None
    ref = telefono if telefono and re.search(r"#|pedido", str(telefono), re.I) else None
    if ref:
        phone, error = client_ref.resolve(ref)
        if error:
            return None, error
        telefono = phone
    if telefono and not re.sub(r"\D", "", str(telefono)):
        telefono, nombre = None, nombre or telefono       # le pasaron un nombre en el campo del teléfono
    digits = _last10(telefono)
    if len(digits) == 10:
        if digits in _staff_last10:
            return None, "Ese número es del equipo interno; aquí solo se revisan conversaciones de contactos."
        rows = storage.get_conversation_rows(digits, 1)
        if not rows:
            return None, "No encontré conversación con ese contacto."
        return rows[0]["phone"], None
    if nombre:
        matches = [m for m in storage.find_conversation_phones_by_name(nombre) if _last10(m["phone"]) not in _staff_last10]
        if not matches:
            return None, f"No encontré conversaciones de alguien llamado '{nombre}'."
        if len(matches) > 1:
            return None, ("Encontré varios contactos, dime cuál (con apellido): "
                          + "; ".join(client_ref.label(m["phone"]) for m in matches))
        rows = storage.get_conversation_rows(matches[0]["phone"], 1)
        return rows[0]["phone"], None
    return None, "Dime el nombre del contacto o su número en la lista de conversaciones recientes."


# ---------------------------------------------------------------------------
# Ver conversaciones
# ---------------------------------------------------------------------------

def list_conversations(editor_phone: str, limite: int = 10, **_ignored) -> str:
    if not is_authorized_conversation_editor(editor_phone):
        return DENIED_TEXT
    limit = max(1, min(int(limite or 10), 20))
    rows = storage.list_recent_conversations(limit, tuple(sorted(_staff_last10)))
    if not rows:
        return "Todavía no hay conversaciones de contactos."
    lines = ["📋 *Conversaciones recientes* (para abrir una: \"ver conversación 2\" o \"ver conversación de Marta\")"]
    _last_list[_last10(editor_phone)] = [row["phone"] for row in rows]
    for i, row in enumerate(rows, 1):
        who = "👤" if row["last_role"] == "user" else "🤖"
        status = _contact_status(row["phone"])
        lines.append(f"{i}. {_contact_name(row['phone'])} — {_ago(row['last_at'])}"
                     f"{' · ' + status if status else ''} · {row['total']} msj\n   {who} {_short(row['last_content'], 90)}")
    return "\n".join(lines)


def view_conversation(editor_phone: str, telefono: str = None, nombre: str = None, limite: int = 15,
                      **_ignored) -> str:
    if not is_authorized_conversation_editor(editor_phone):
        return DENIED_TEXT
    phone, error = _resolve_phone(telefono, nombre, editor_phone)
    if error:
        return error
    limit = max(1, min(int(limite or 15), 40))
    rows = storage.get_conversation_rows(phone, limit)
    status = _contact_status(phone)
    header = (f"💬 *Conversación con {_contact_name(phone)}*{' · ' + status if status else ''}\n"
              f"(👤 contacto · 🤖 TEO · el número # sirve para editar un mensaje de TEO)")
    lines = []
    for row in rows:
        who = "👤" if row["role"] == "user" else "🤖 TEO:"
        edited = f" _(✏️ editado por {_display(row['edited_by'])})_" if row.get("edited_by") else ""
        lines.append(f"#{row['id']} {_local(row['created_at'])} {who} {_short(row['content'], MAX_LINE_CHARS)}{edited}")
    while lines and len(header) + sum(len(x) + 1 for x in lines) > MAX_VIEW_CHARS:
        lines.pop(0)                                   # cabe en un mensaje de WhatsApp: se quitan los más viejos
    return header + "\n\n" + "\n".join(lines)


def view_edits(editor_phone: str, telefono: str = None, **_ignored) -> str:
    if not is_authorized_conversation_editor(editor_phone):
        return DENIED_TEXT
    edits = storage.list_message_edits(telefono, 10)
    if not edits:
        return "No hay ediciones registradas" + (" para ese contacto." if telefono else ".")
    return "🗂️ *Ediciones de mensajes*\n" + "\n".join(
        f"• {_local(e['edited_at'])} {_display(e['editor_name'])} → {_contact_name(e['phone'])} (msj #{e['conversation_id']}, "
        f"{e['delivery_status']}{', ' + str(e['part_count']) + ' partes' if (e.get('part_count') or 1) > 1 else ''})\n   Antes: {_short(e['original_text'], 120)}\n   Ahora: {_short(e['edited_text'], 120)}"
        for e in edits)


# ---------------------------------------------------------------------------
# Editar un mensaje de TEO
# ---------------------------------------------------------------------------

async def edit_message(http_client, editor_phone: str, telefono: str = None, nuevo_texto: str = None,
                       mensaje_id: int = None, **_ignored) -> str:
    editor = get_staff_member(editor_phone)
    if not editor:
        return DENIED_TEXT
    new_text = (nuevo_texto or "").strip()
    if not new_text:
        return "Dime el texto corregido que debe quedar."
    if mensaje_id:
        target = storage.get_conversation_message(int(mensaje_id))
        if not target or target["role"] != "assistant" or not re.fullmatch(r"\d+", target["phone"] or ""):
            return f"El mensaje #{mensaje_id} no es un mensaje de TEO a un contacto."
        if telefono and _last10(telefono) != _last10(target["phone"]):
            return f"El mensaje #{mensaje_id} no pertenece a la conversación de ese contacto."
        if _last10(target["phone"]) in _staff_last10:
            return "Ese mensaje es de una conversación interna del equipo; no se edita desde aquí."
    else:
        phone, error = _resolve_phone(telefono)
        if error:
            return error
        target = storage.last_assistant_message(phone)
        if not target:
            return "Esa conversación no tiene mensajes de TEO para editar."
    phone, original = target["phone"], target["content"]
    if new_text == original:
        return "El texto nuevo es igual al que ya tiene el mensaje; no cambié nada."

    hours = storage.hours_since_inbound(phone)
    if hours is None or hours >= WINDOW_HOURS:
        storage.log_message_edit(conversation_id=target["id"], phone=phone, editor_phone=editor_phone,
                                 editor_name=editor, original_text=original, edited_text=new_text,
                                 delivery_status="no_enviado_fuera_de_ventana")
        return ("⚠️ No pude enviar la corrección: el contacto no ha escrito en las últimas 24 h y WhatsApp no permite "
                "mandarle texto libre. Dejé registrada tu edición, pero el mensaje original sigue igual. En cuanto el "
                "contacto vuelva a escribir, pídemelo de nuevo y se la envío.")

    messages = correction_messages(new_text)
    delivered = 0
    for chunk in messages:
        if not await _send_ok(http_client, phone, chunk):
            break
        delivered += 1
    if delivered < len(messages):
        status = "error_envio" if delivered == 0 else f"envio_parcial_{delivered}_de_{len(messages)}"
        storage.log_message_edit(conversation_id=target["id"], phone=phone, editor_phone=editor_phone,
                                 editor_name=editor, original_text=original, edited_text=new_text,
                                 delivery_status=status, part_count=len(messages))
        if delivered == 0:
            return "❌ WhatsApp rechazó el envío de la corrección; el mensaje original sigue igual. Intenta de nuevo."
        return (f"⚠️ Solo se enviaron {delivered} de {len(messages)} partes de la corrección (WhatsApp rechazó el resto). "
                f"El mensaje original sigue igual en el historial; intenta de nuevo.")

    storage.apply_message_edit(target["id"], new_text, editor)
    try:
        _replace_history(phone, original, new_text)
    except Exception:
        logger.exception("No se pudo corregir la memoria de la conversación de %s.", mask_phone(phone))
    storage.log_message_edit(conversation_id=target["id"], phone=phone, editor_phone=editor_phone,
                             editor_name=editor, original_text=original, edited_text=new_text,
                             delivery_status="enviado", part_count=len(messages))
    logger.info("Mensaje #%s de %s editado por %s (%s parte(s)).", target["id"], mask_phone(phone), editor, len(messages))
    parts_note = f" en {len(messages)} partes" if len(messages) > 1 else ""
    return (f"✅ Listo, {_display(editor)}: corregí el mensaje #{target['id']} para {_contact_name(phone)} "
            f"y ya le envié la versión corregida completa{parts_note} (WhatsApp no deja editar el mensaje original en "
            f"su chat, así que le llegó como corrección).\nAntes: {_short(original, 200)}\nAhora: {_short(new_text, 200)}")
