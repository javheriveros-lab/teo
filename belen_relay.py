"""Belén como enlace: remisiones que TEO reenvía y consultas de puntos de distribuidores.

1. Remisión: Belén le manda a TEO la foto de la remisión (en el pie puede decir de quién es: teléfono, nombre
   o ID de empresario). TEO la reenvía al cliente y a Araceli, la deja en el historial del cliente y le
   confirma a Belén. Si no queda claro de quién es, le pregunta (con los pedidos pagados recientes como
   opciones) y la manda en cuanto Belén responda.
2. Puntos: un distribuidor pregunta "¿cuántos puntos tengo?". TEO NO inventa cifras ni llama al modelo: lo pone en
   espera, le pregunta a Belén y, cuando ella responde, le reenvía su respuesta al distribuidor.
"""
import logging
import re
import unicodedata

import client_ref
import storage

logger = logging.getLogger("teo.belen")

_cfg = {
    "send_text": None,          # async (http, to, text) — mensajes al equipo (respeta horario/Modo Comida)
    "send_text_ok": None,       # async (http, to, text) -> bool — al cliente
    "say_to_client": None,      # async (http, phone, text) — al cliente y a su historial
    "send_image_ok": None,      # async (http, to, media_id, caption) -> bool
    "log_image": None,          # (to, media_id, caption) — deja la imagen en el historial del cliente
    "is_distributor": None,     # (phone) -> bool
    "sales_available": None,    # () -> bool
    "sales_resume_text": None,  # () -> str
    "sales_phone": None,
    "control_phone": None,      # Araceli
}

POINTS_PATTERN = re.compile(
    r"(cuantos|cuantas|cuanto)\s+puntos|mis\s+puntos|puntos\s+(tengo|llevo|acumul)|mi\s+puntaje|"
    r"(saldo|estado)\s+de\s+(mis\s+)?puntos|puntos\s+que\s+(tengo|llevo)")
ANSWER_PREFIX = re.compile(r"^\s*puntos\b\s*(?:de\s+)?(?P<who>[^:\-–]*?)\s*[:\-–]\s*(?P<answer>.+)$", re.S | re.I)


def configure(**kwargs) -> None:
    _cfg.update(kwargs)


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _last10(phone) -> str:
    return re.sub(r"\D", "", phone or "")[-10:]


def _name(phone: str) -> str:
    customer = storage.get_customer(phone) or {}
    profile = storage.get_verified_profile(phone) or {}
    return customer.get("name") or profile.get("name") or "sin nombre"


def _label(phone: str) -> str:
    customer = storage.get_customer(phone) or {}
    profile = storage.get_verified_profile(phone) or {}
    eid = customer.get("empresario_id") or profile.get("empresario_id")
    return client_ref.label(phone) + (f" · ID {eid}" if eid else "")        # nombre y pedido, nunca el teléfono


# ---------------------------------------------------------------------------
# Identificar al cliente que indica Belén
# ---------------------------------------------------------------------------

def resolve_client(text: str, candidates: list = None):
    """Devuelve (teléfono, pedido|None, opciones). Teléfono None si no se pudo decidir."""
    text = (text or "").strip()
    candidates = candidates if candidates is not None else storage.recent_paid_orders()
    if not text:
        return (candidates[0]["phone"], candidates[0], []) if len(candidates) == 1 else (None, None, candidates)
    norm = _norm(text)
    digits = re.findall(r"\d{10,13}", re.sub(r"[\s\-]", "", text))
    if digits:
        phone10 = digits[0][-10:]
        order = next((o for o in candidates if _last10(o["phone"]) == phone10), None)
        if order:
            return order["phone"], order, []
        latest = storage.get_latest_order_for_phone(phone10)
        if latest:
            return latest["phone"], latest, []
        customer = storage.get_customer(digits[0]) or storage.get_customer("521" + phone10) \
            or storage.get_customer("52" + phone10)
        return (customer["phone"], None, []) if customer else (None, None, candidates)
    eid = re.search(r"\b(iam[\s\-#]*\d{2,})\b", norm)
    if eid:
        customer = storage.find_customer_by_empresario_id(eid.group(1))
        if customer:
            order = next((o for o in candidates if _last10(o["phone"]) == _last10(customer["phone"])), None)
            return customer["phone"], order, []
    pick = re.fullmatch(r"\s*(?:opcion\s*)?(\d)\s*", norm)
    if pick and candidates and 1 <= int(pick.group(1)) <= len(candidates):
        order = candidates[int(pick.group(1)) - 1]
        return order["phone"], order, []
    words = [w for w in re.findall(r"[a-zñ]{3,}", norm)
             if w not in ("remision", "remisiones", "del", "para", "cliente", "pedido", "foto", "esta", "este", "aqui",
                          "puntos", "tiene", "tengo", "lleva", "envia", "manda", "mandale", "enviale", "por", "favor")]
    if words:
        by_name = [o for o in candidates if any(w in _norm(_name(o["phone"])) for w in words)]
        if len(by_name) == 1:
            return by_name[0]["phone"], by_name[0], []
        if not by_name:
            people = []
            for w in words:
                people.extend(storage.find_customers_by_name(w))
            unique = {_last10(p["phone"]): p for p in people}
            if len(unique) == 1:
                person = next(iter(unique.values()))
                return person["phone"], storage.get_latest_order_for_phone(person["phone"]), []
            if unique:
                return None, None, [{"phone": p["phone"], "product": None} for p in unique.values()]
        else:
            return None, None, by_name
    return None, None, candidates


def _options_text(options: list) -> str:
    return "\n".join(f"{i}. {_label(o['phone'])}" + (f" – {o['product']}" if o.get("product") else "")
                     for i, o in enumerate(options[:8], 1))


# ---------------------------------------------------------------------------
# 1. Remisión
# ---------------------------------------------------------------------------

async def on_belen_image(http_client, belen_phone: str, image: dict) -> None:
    media_id, caption = image.get("id"), (image.get("caption") or "").strip()
    if not media_id:
        return
    remission_id = storage.create_remission(media_id, caption, belen_phone)
    phone, order, options = resolve_client(caption)
    if phone:
        await _deliver_remission(http_client, remission_id, phone, order)
        return
    question = "📄 Recibí la remisión. ¿De qué cliente es? Respóndeme con el número de la lista, su teléfono, nombre o ID."
    if options:
        question += "\n\n" + _options_text(options)
    else:
        question += "\n\n(No encontré pedidos pagados recientes.)"
    await _cfg["send_text"](http_client, belen_phone, question)


async def _deliver_remission(http_client, remission_id: int, phone: str, order: dict = None) -> str:
    remission = storage.get_remission(remission_id)
    product = (order or {}).get("product")
    client_caption = "📄 Tu remisión de compra I'AM" + (f" — {product}" if product else "") + ". ¡Gracias por tu compra! 🙌"
    delivered = await _cfg["send_image_ok"](http_client, phone, remission["media_id"], client_caption)
    belen = remission["sent_by"]
    if not delivered:
        storage.mark_remission_failed(remission_id, phone)
        await _cfg["send_text"](http_client, belen,
                                f"⚠️ No pude enviarle la remisión a {_label(phone)}: WhatsApp no la aceptó (si no ha "
                                f"escrito en las últimas 24 h no se le puede mandar). Araceli no la recibió todavía; "
                                f"mándamela de nuevo cuando el cliente escriba.")
        return "error"
    _cfg["log_image"](phone, remission["media_id"], client_caption)
    control_caption = (f"📄 Remisión enviada por Belén — Cliente: {_label(phone)}"
                       + (f" · Producto: {product}" if product else "") + (f" · Pedido #{order['id']}" if order else ""))
    await _cfg["send_image_ok"](http_client, _cfg["control_phone"], remission["media_id"], control_caption)
    storage.mark_remission_sent(remission_id, phone, (order or {}).get("id"))
    logger.info("Remisión %s enviada a %s y a Control.", remission_id, phone)
    await _cfg["send_text"](http_client, belen, f"✅ Remisión enviada a {_label(phone)} y a Araceli.")
    return "ok"


# ---------------------------------------------------------------------------
# 2. Puntos de distribuidores
# ---------------------------------------------------------------------------

def is_points_question(text: str) -> bool:
    return bool(POINTS_PATTERN.search(_norm(text)))


async def maybe_points_request(http_client, phone: str, text: str) -> bool:
    """Si un distribuidor pregunta por sus puntos, lo pone en espera y le pregunta a Belén (sin el modelo).
    Devuelve True si el mensaje quedó atendido."""
    if not is_points_question(text) or not _cfg["is_distributor"](phone):
        return False
    storage.log_message(phone, "user", text)
    first = _name(phone).split(" ")[0]
    first = "" if first == "sin" else f", {first}"
    waiting = storage.get_waiting_points_request(phone)
    if waiting:
        await _cfg["say_to_client"](http_client, phone,
                                    f"Sigo esperando tu puntaje con Belén{first} 🙌 En cuanto me lo pase te lo envío por aquí.")
        return True
    request_id = storage.create_points_request(phone, text)
    when = "" if _cfg["sales_available"]() else f" (Belén retoma {_cfg['sales_resume_text']()})"
    await _cfg["say_to_client"](http_client, phone,
                                f"¡Claro{first}! 🙌 Estoy consultando tus puntos con Belén{when} y en cuanto me los pase "
                                f"te los envío por aquí.")
    pending = storage.list_waiting_points_requests()
    who = _name(phone) if _name(phone) and _name(phone) != "sin nombre" else f"#{request_id}"
    shortcut = ("Respóndeme con sus puntos o tu mensaje. EJEMPLO: \"puntos: 1,250\"" if len(pending) == 1
                else f"Hay varias consultas: respóndeme con su nombre. EJEMPLO: \"puntos de {who}: 1,250\"")
    await _cfg["send_text"](http_client, _cfg["sales_phone"],
                            f"🔢 Consulta de puntos #{request_id}\nDistribuidor: {_label(phone)}\n"
                            f"Preguntó: «{text.strip()}»\n\n{shortcut} y se lo reenvío tal cual.")
    logger.info("Consulta de puntos %s de %s enviada a Belén.", request_id, phone)
    return True


async def answer_points(http_client, telefono: str = None, respuesta: str = None, answered_by: str = None,
                        **_ignored) -> str:
    """Belén responde una consulta de puntos: se reenvía al distribuidor y se cierra la espera."""
    answer = (respuesta or "").strip()
    if not answer:
        return "Dime qué le respondo (sus puntos o tu mensaje)."
    pending = storage.list_waiting_points_requests()
    if not pending:
        return "No hay consultas de puntos pendientes."
    request = None
    if telefono:
        digits = _last10(telefono)
        if len(digits) == 10:
            request = next((r for r in pending if _last10(r["phone"]) == digits), None)
        else:
            matches = [r for r in pending if _norm(telefono).strip() in _norm(_name(r["phone"]))]
            request = matches[0] if len(matches) == 1 else None
    elif len(pending) == 1:
        request = pending[0]
    if not request:
        return ("¿De quién es? Hay varias consultas pendientes:\n"
                + "\n".join(f"• {_label(r['phone'])}: «{r['question']}»" for r in pending)
                + "\nRespóndeme: \"puntos <teléfono>: <respuesta>\".")
    text = f"📊 Belén me confirmó tus puntos:\n\n{answer}"
    if not await _cfg["send_text_ok"](http_client, request["phone"], text):
        return (f"⚠️ No pude enviarle la respuesta a {_label(request['phone'])} (WhatsApp no la aceptó; si no ha escrito "
                f"en 24 h no se le puede mandar texto). La consulta sigue pendiente.")
    storage.log_message(request["phone"], "assistant", text)
    storage.answer_points_request(request["id"], answer, answered_by)
    return f"✅ Le envié su respuesta de puntos a {_label(request['phone'])}."


async def on_belen_text(http_client, belen_phone: str, text: str) -> bool:
    """Respuestas de Belén que TEO resuelve sin el modelo: cliente de una remisión pendiente o puntos.
    Devuelve True si el mensaje quedó atendido."""
    pending = storage.list_waiting_points_requests()
    match = ANSWER_PREFIX.match(text or "")
    if pending and match:
        result = await answer_points(http_client, match.group("who").strip() or None, match.group("answer"), belen_phone)
        await _cfg["send_text"](http_client, belen_phone, result)
        return True
    if len(pending) == 1 and re.search(r"\d", text or "") and "punto" in _norm(text):
        result = await answer_points(http_client, None, text, belen_phone)
        await _cfg["send_text"](http_client, belen_phone, result)
        return True
    remission = storage.get_pending_remission()
    looks_like_answer = len((text or "").strip()) <= 60 or re.search(r"\d|iam", _norm(text))
    if remission and looks_like_answer:
        phone, order, _options = resolve_client(text)
        if phone:
            await _deliver_remission(http_client, remission["id"], phone, order)
            return True
    return False
