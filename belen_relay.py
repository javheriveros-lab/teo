"""Belén como enlace: remisiones que TEO reenvía y consultas de puntos de distribuidores.

1. Remisión: Belén le manda a TEO la foto de la remisión (en el pie puede decir de quién es: teléfono, nombre
   o ID de empresario). TEO la reenvía al cliente y a Araceli, la deja en el historial del cliente y le
   confirma a Belén. Si no queda claro de quién es, le pregunta (con los pedidos pagados recientes como
   opciones) y la manda en cuanto Belén responda.
2. Puntos: un distribuidor pregunta "¿cuántos puntos tengo?". TEO NO inventa cifras ni llama al modelo: lo pone en
   espera, le pregunta a Belén y, cuando ella responde, le reenvía su respuesta al distribuidor.
3. Comisiones: las calcula el EQUIPO INTERNO, nunca TEO. Si un distribuidor pregunta "¿cuántas comisiones tengo?", TEO
   le explica eso, lo deja en espera, le pregunta a Belén y le reenvía el dato exacto que ella dé.
"""
import logging
import re
import unicodedata

import client_ref
import storage
from channel_config import mask_phone

logger = logging.getLogger("teo.belen")

_cfg = {
    "send_text": None,          # async (http, to, text) — mensajes al equipo (respeta horario/Modo Comida)
    "send_text_ok": None,       # async (http, to, text) -> bool — al cliente
    "say_to_client": None,      # async (http, phone, text) — al cliente y a su historial
    "send_image_ok": None,      # async (http, to, media_id, caption) -> bool
    "deliver_client": None,     # client_window.deliver: envía o guarda (sin ventana de 24 h) -> estado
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

_COMM = r"comision(?:es)?"
COMMISSION_PATTERN = re.compile(
    rf"(cuant[oa]s?|que)\s+(de\s+)?{_COMM}\s+(tengo|llevo|me\s+toca|me\s+corresponde|gane|he\s+ganado|voy|junte)|"
    rf"\bmis\s+{_COMM}|\bmi\s+{_COMM}|"
    rf"(cuanto|que)\s+me\s+(toca|corresponde|va\s+a\s+tocar|toco)\s+(de\s+)?{_COMM}|"
    rf"{_COMM}\s+(tengo|llevo|me\s+toca|me\s+corresponde|acumul|gane|he\s+ganado)|"
    rf"(saldo|estado|reporte|monto)\s+de\s+(mis\s+)?{_COMM}|"
    rf"cuanto\s+(gane|llevo|he\s+ganado)\s+(de|en)\s+{_COMM}")
COMMISSION_ANSWER_PREFIX = re.compile(
    r"^\s*comisi[oó]n(?:es)?\b\s*(?:de\s+)?(?P<who>[^:\-–]*?)\s*[:\-–]\s*(?P<answer>.+)$", re.S | re.I)

# Qué cambia entre una consulta de puntos y una de comisiones.
TOPICS = {
    "puntos": {
        "word": "puntos", "icon": "🔢", "title": "Consulta de puntos",
        "example": "1,250", "confirmed": "📊 Belén me confirmó tus puntos:",
        "client_new": "¡Claro{first}! 🙌 Estoy consultando tus puntos con Belén{when} y en cuanto me los pase te los "
                      "envío por aquí.",
        "client_waiting": "Sigo esperando tu puntaje con Belén{first} 🙌 En cuanto me lo pase te lo envío por aquí.",
    },
    "comisiones": {
        "word": "comisiones", "icon": "💸", "title": "Consulta de comisiones",
        "example": "$1,250 del corte del 14", "confirmed": "💸 Belén me confirmó tus comisiones:",
        "client_new": "¡Claro{first}! 🙌 Las comisiones las calcula nuestro equipo interno, así que ya le pregunté a "
                      "Belén{when} para darte el dato correcto. En cuanto me lo pase te lo envío por aquí.",
        "client_waiting": "Sigo esperando el dato de tus comisiones con Belén{first} 🙌 Las calcula el equipo interno "
                          "y en cuanto me lo pase te lo envío por aquí.",
    },
}


def _waiting(topic: str) -> list:
    return storage.list_waiting_points_requests(topic)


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
    belen = remission["sent_by"]
    order_id = (order or {}).get("id")
    if _cfg["deliver_client"]:
        status = await _cfg["deliver_client"](
            http_client, phone, "image", {"media_id": remission["media_id"], "caption": client_caption},
            tipo="remisión", folio=f"#{order_id}" if order_id else f"R{remission_id}",
            after={"handler": "remision", "remission_id": remission_id, "order_id": order_id,
                   "media_id": remission["media_id"], "caption": client_caption})
        delivered = status != "error"
    else:
        status = "enviado"
        delivered = await _cfg["send_image_ok"](http_client, phone, remission["media_id"], client_caption)
    if delivered and status == "en_espera":
        # Sin ventana de 24 h: Araceli recibe su copia YA (con la nota); el cliente la recibe cuando responda y
        # solo entonces la remisión cuenta como entregada (on_remission_delivered).
        storage.mark_remission_waiting(remission_id, phone, order_id)
        control_caption = (f"📄 Remisión enviada por Belén — Cliente: {_label(phone)}"
                           + (f" · Producto: {product}" if product else "") + (f" · Pedido #{order_id}" if order else "")
                           + " · ⏳ El cliente aún no la recibe (no ha escrito en 24 h); se le entrega en cuanto responda.")
        await _cfg["send_image_ok"](http_client, _cfg["control_phone"], remission["media_id"], control_caption)
        logger.info("Remisión %s en espera para %s; copia enviada a Control.", remission_id, mask_phone(phone))
        await _cfg["send_text"](http_client, belen,
                                f"⏳ Remisión de {_label(phone)} guardada: el cliente no ha escrito en las últimas 24 h, "
                                f"así que WhatsApp no deja mandársela ahora. Se la entrego en cuanto responda. "
                                f"Araceli ya tiene su copia con esa nota.")
        return "en_espera"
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
    logger.info("Remisión %s enviada a %s y a Control.", remission_id, mask_phone(phone))
    await _cfg["send_text"](http_client, belen, f"✅ Remisión enviada a {_label(phone)} y a Araceli.")
    return "ok"


async def on_answer_delivered(http_client, phone: str, info: dict) -> None:
    """Una respuesta de puntos/comisiones que estaba en espera ya le llegó: queda en su historial."""
    storage.log_message(phone, "assistant", info["text"])


async def on_remission_delivered(http_client, phone: str, info: dict) -> None:
    """Una remisión que estaba en espera por fin le llegó al cliente (escribió): ahora sí cuenta como entregada."""
    storage.mark_remission_sent(info["remission_id"], phone, info.get("order_id"))
    _cfg["log_image"](phone, info.get("media_id"), info.get("caption"))
    remission = storage.get_remission(info["remission_id"]) or {}
    logger.info("Remisión %s entregada a %s (estaba en espera).", info["remission_id"], mask_phone(phone))
    if remission.get("sent_by"):
        await _cfg["send_text"](http_client, remission["sent_by"],
                                f"✅ La remisión de {_label(phone)} que estaba en espera ya le llegó al cliente.")


# ---------------------------------------------------------------------------
# 2. Puntos de distribuidores
# ---------------------------------------------------------------------------

def is_points_question(text: str) -> bool:
    return bool(POINTS_PATTERN.search(_norm(text)))


def is_commission_question(text: str) -> bool:
    return bool(COMMISSION_PATTERN.search(_norm(text)))


def _first_name(phone: str) -> str:
    first = _name(phone).split(" ")[0]
    return "" if first == "sin" else f", {first}"


async def open_request(http_client, phone: str, text: str, topic: str, notify_client: bool = True):
    """Deja al distribuidor en espera y le pregunta a Belén. Devuelve (id, ya_existía)."""
    cfg = TOPICS[topic]
    first = _first_name(phone)
    waiting = storage.get_waiting_points_request(phone, topic)
    if waiting:
        if notify_client:
            await _cfg["say_to_client"](http_client, phone, cfg["client_waiting"].format(first=first))
        return waiting["id"], True
    request_id = storage.create_points_request(phone, text, topic)
    when = "" if _cfg["sales_available"]() else f" (Belén retoma {_cfg['sales_resume_text']()})"
    if notify_client:
        await _cfg["say_to_client"](http_client, phone, cfg["client_new"].format(first=first, when=when))
    pending = _waiting(topic)
    who = _name(phone) if _name(phone) and _name(phone) != "sin nombre" else f"#{request_id}"
    word, example = cfg["word"], cfg["example"]
    shortcut = (f"Respóndeme con sus {word} o tu mensaje. EJEMPLO: \"{word}: {example}\"" if len(pending) == 1
                else f"Hay varias consultas: respóndeme con su nombre. EJEMPLO: \"{word} de {who}: {example}\"")
    extra = ("\nLas comisiones las calcula el equipo interno: TEO no le dio ninguna cifra, espera tu dato."
             if topic == "comisiones" else "")
    await _cfg["send_text"](http_client, _cfg["sales_phone"],
                            f"{cfg['icon']} {cfg['title']} #{request_id}\nDistribuidor: {_label(phone)}\n"
                            f"Preguntó: «{text.strip()}»{extra}\n\n{shortcut} y se lo reenvío tal cual.")
    logger.info("%s %s de %s enviada a Belén.", cfg["title"], request_id, mask_phone(phone))
    return request_id, False


async def maybe_points_request(http_client, phone: str, text: str) -> bool:
    """Si un distribuidor pregunta por sus puntos o sus comisiones, lo pone en espera y le pregunta a Belén (sin el
    modelo). Devuelve True si el mensaje quedó atendido."""
    if is_commission_question(text):
        topic = "comisiones"
    elif is_points_question(text):
        topic = "puntos"
    else:
        return False
    if not _cfg["is_distributor"](phone):
        return False
    storage.log_message(phone, "user", text)
    await open_request(http_client, phone, text, topic)
    return True


async def request_commissions(http_client, phone: str, consulta: str = None, **_ignored) -> str:
    """Herramienta del modelo (conversación del distribuidor) cuando la pregunta no la atrapó el filtro."""
    if not _cfg["is_distributor"](phone):
        return ("ERROR: este contacto no es distribuidor registrado. Explícale que las comisiones son para "
                "distribuidores con red, que las calcula el equipo interno, y NO des ninguna cifra.")
    _id, existed = await open_request(http_client, phone, consulta or "Consulta de comisiones", "comisiones",
                                      notify_client=False)
    when = "" if _cfg["sales_available"]() else f" (Belén retoma {_cfg['sales_resume_text']()})"
    return (("OK: ya estaba consultado con Belén. " if existed else "OK: ya se le preguntó a Belén. ")
            + f"Dile en una o dos líneas que las comisiones las calcula el equipo interno, que ya consultaste a "
              f"Belén{when} y que en cuanto te pase el dato correcto se lo envías por aquí. NO des ni estimes cifras.")


async def answer_request(http_client, topic: str, telefono: str = None, respuesta: str = None,
                         answered_by: str = None, strict_who: bool = False) -> str:
    """Belén responde una consulta: se reenvía al distribuidor tal cual y se cierra la espera.
    Con `strict_who`, si no se reconoce a quién va dirigida devuelve None (para no robarle mensajes al modelo)."""
    cfg = TOPICS[topic]
    word = cfg["word"]
    answer = (respuesta or "").strip()
    if not answer:
        return f"Dime qué le respondo (sus {word} o tu mensaje)."
    pending = _waiting(topic)
    if not pending:
        return f"No hay consultas de {word} pendientes."
    request = None
    if telefono:
        ref = telefono.strip().lstrip("#")
        digits = _last10(telefono)
        if ref.isdigit() and len(ref) < 7:
            request = next((r for r in pending if str(r["id"]) == ref), None)
        elif len(digits) == 10:
            request = next((r for r in pending if _last10(r["phone"]) == digits), None)
        else:
            matches = [r for r in pending if _norm(telefono).strip() in _norm(_name(r["phone"]))]
            request = matches[0] if len(matches) == 1 else None
    elif len(pending) == 1:
        request = pending[0]
    if not request:
        if strict_who:
            return None
        return ("¿De quién es? Hay varias consultas pendientes:\n"
                + "\n".join(f"• #{r['id']} {_label(r['phone'])}: «{r['question']}»" for r in pending)
                + f"\nRespóndeme con su nombre. EJEMPLO: \"{word} de Marta: {cfg['example']}\".")
    text = f"{cfg['confirmed']}\n\n{answer}"
    if _cfg["deliver_client"]:
        # Sin ventana de 24 h: la respuesta se guarda y le llega cuando escriba; la consulta queda respondida para
        # Belén. El historial se escribe al entregar (on_answer_delivered), igual que hoy al enviar.
        status = await _cfg["deliver_client"](
            http_client, request["phone"], "text", {"text": text}, tipo=f"consulta de {word}",
            folio=f"#{request['id']}", remember=False,
            after={"handler": "consulta_belen", "text": text})
        if status == "en_espera":
            storage.answer_points_request(request["id"], answer, answered_by)
            logger.info("%s %s respondida; guardada para el distribuidor (sin ventana de 24 h).",
                        cfg["title"], request["id"])
            return (f"⏳ Guardé tu respuesta de {word} para {_label(request['phone'])}: no ha escrito en las últimas "
                    f"24 h, así que WhatsApp no deja mandársela ahora. Se la entrego en cuanto responda.")
        delivered = status == "enviado"
    else:
        delivered = await _cfg["send_text_ok"](http_client, request["phone"], text)
    if not delivered:
        return (f"⚠️ No pude enviarle la respuesta a {_label(request['phone'])} (WhatsApp no la aceptó; si no ha escrito "
                f"en 24 h no se le puede mandar texto). La consulta sigue pendiente.")
    storage.log_message(request["phone"], "assistant", text)
    storage.answer_points_request(request["id"], answer, answered_by)
    logger.info("%s %s respondida y reenviada al distribuidor.", cfg["title"], request["id"])
    return f"✅ Le envié su respuesta de {word} a {_label(request['phone'])}."


async def answer_points(http_client, telefono: str = None, respuesta: str = None, answered_by: str = None,
                        **_ignored) -> str:
    return await answer_request(http_client, "puntos", telefono, respuesta, answered_by)


async def answer_commissions(http_client, telefono: str = None, respuesta: str = None, answered_by: str = None,
                             **_ignored) -> str:
    return await answer_request(http_client, "comisiones", telefono, respuesta, answered_by)


async def on_belen_text(http_client, belen_phone: str, text: str) -> bool:
    """Respuestas de Belén que TEO resuelve sin el modelo: cliente de una remisión pendiente, puntos o comisiones.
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
    # Comisiones: "comisiones: $1,250" o "comisión de Marta: $1,250". "comisión de Laura 10%" (sin dos puntos) sigue
    # siendo fijar el % de un líder, y si el nombre no es de una consulta pendiente, lo atiende el modelo.
    commission_pending = _waiting("comisiones")
    match = COMMISSION_ANSWER_PREFIX.match(text or "")
    if commission_pending and match:
        result = await answer_request(http_client, "comisiones", match.group("who").strip() or None,
                                      match.group("answer"), belen_phone, strict_who=True)
        if result is not None:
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
