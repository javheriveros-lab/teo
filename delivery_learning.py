"""Envíos con Armando (Logística): avisos de cotización y de método elegido, y aprendizaje
progresivo de precios regulares de envío y hábitos de entrega de cada cliente/distribuidor.

- Avisos al equipo: los avisos le llegan a Armando (solo a él), sin duplicados (tabla
  `staff_notices`, una vez por pedido + tipo + clave + destinatario).
- Precios regulares: cada envío elegido (o registrado a mano por Armando) queda en
  `shipping_price_history` con el método, la zona y la distancia. Se usa SOLO como referencia histórica
  orientativa para el equipo; nunca sustituye la cotización ni su aprobación.
- Hábitos: `delivery_habits` cuenta cuántas veces cada contacto usa cada método (paquetería a domicilio,
  Metro, Uber, recoger en CEDIS) y su detalle (estación, punto, horario). TEO lo usa para ofrecer primero
  lo que el cliente suele elegir, sin forzarlo.

No cambia el orden del flujo de compra: los avisos y el aprendizaje ocurren en los mismos puntos donde ya
se recibía la ubicación y se elegía el envío.
"""
import json
import logging
import re
import unicodedata

import foreign_shipping
import client_ref
import storage

logger = logging.getLogger("teo.envios")

METHOD_LABELS = {
    "domicilio": "Paquetería a domicilio",
    "metro": "Punto de encuentro en Metro",
    "uber": "Uber / mensajería por app",
    "recoger_cedis": "Recoger en centro de distribución (CEDIS)",
    "otro": "Otro",
}
_METHOD_WORDS = (
    ("metro", ("metro", "estacion")),
    ("uber", ("uber", "didi", "rappi", "mensajer", "moto", "cabify", "indriver")),
    ("recoger_cedis", ("cedis", "recoger", "recojo", "recogerlo", "paso por", "pasar por", "chimalhuac",
                       "centro de distribucion", "sucursal", "oficina", "en persona")),
    ("domicilio", ("estafeta", "fedex", "dhl", "paquet", "domicilio", "terrestre", "express", "a mi casa",
                   "cotizacion ajustada", "envio normal")),
)

_send = None          # async (http, to, text)
_send_client = None   # async (http, phone, text) — envía al cliente y lo deja en su historial
_recipients = ()      # (teléfono de Armando)
_names = {}


def configure(send, send_client, recipients, names: dict = None) -> None:
    global _send, _send_client, _recipients, _names
    _send, _send_client = send, send_client
    _recipients = tuple(dict.fromkeys(r for r in recipients if r))
    _names = dict(names or {})


def recipients() -> tuple:
    return _recipients


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def classify_method(text: str) -> str:
    norm = _norm(text)
    for method, words in _METHOD_WORDS:
        if any(w in norm for w in words):
            return method
    return "otro"


def method_label(method: str) -> str:
    return METHOD_LABELS.get(method, method or "Otro")


def zone_of(lat, lng):
    if lat is None or lng is None:
        return None
    return f"{float(lat):.2f},{float(lng):.2f}"      # celda de ~1 km


def _money(value) -> str:
    return f"${value:,.0f}"


def _parse_price(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    digits = re.sub(r"[^\d.]", "", str(value))
    try:
        return float(digits) if digits else None
    except ValueError:
        return None


def _staff_name(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    for number, name in _names.items():
        if re.sub(r"\D", "", number)[-10:] == digits[-10:]:
            return name
    return phone or "equipo"


# ---------------------------------------------------------------------------
# Avisos al equipo (Armando)
# ---------------------------------------------------------------------------

async def notify_team(http_client, order_id: int, kind: str, key: str, text: str, exclude: str = None) -> int:
    """Manda `text` al equipo de envíos (Armando) una sola vez por (pedido, tipo, clave). Devuelve cuántos avisos salieron."""
    sent = 0
    for phone in _recipients:
        if exclude and re.sub(r"\D", "", exclude)[-10:] == re.sub(r"\D", "", phone)[-10:]:
            continue
        if not storage.claim_staff_notice(order_id, kind, key, phone):
            logger.info("Aviso %s/%s del pedido %s a %s ya enviado; no se repite.", kind, key, order_id, phone)
            continue
        await _send(http_client, phone, text)
        sent += 1
    return sent


def location_key(order: dict) -> str:
    lat, lng = order.get("dest_lat"), order.get("dest_lng")
    return f"{lat:.5f},{lng:.5f}" if lat is not None and lng is not None else "sin_ubicacion"


def customer_label(order: dict) -> str:
    customer = storage.get_customer(order["phone"]) or {}
    profile = storage.get_verified_profile(order["phone"]) or {}
    name = customer.get("name") or profile.get("name") or "sin nombre"
    eid = customer.get("empresario_id") or profile.get("empresario_id")
    return client_ref.label({**order, "phone": order["phone"]}) + (f" · ID {eid}" if eid else "")


def location_text(order: dict) -> str:
    parts = []
    address = foreign_shipping.address_from_order(order)
    if address:
        parts.append(foreign_shipping.address_text(address))
    if order.get("dest_location_name"):
        parts.append(order["dest_location_name"])
    if order.get("dest_lat") is not None and order.get("dest_lng") is not None:
        parts.append(f"https://www.google.com/maps?q={order['dest_lat']},{order['dest_lng']}")
    if order.get("delivery_notes"):
        parts.append(f"Referencia: {order['delivery_notes']}")
    return "\n".join(parts) or "sin ubicación registrada"


async def on_method_chosen(http_client, order: dict, chosen: dict) -> str:
    """El cliente eligió su envío: guarda el método, aprende precio y hábito, y avisa a Armando."""
    method = classify_method(chosen.get("nombre"))
    new_for_order = order.get("delivery_method") != method      # repetir la misma elección no suma uso
    storage.set_delivery_method(order["id"], method)
    price = _parse_price(chosen.get("precio"))
    customer = storage.get_customer(order["phone"]) or {}
    carrier = foreign_shipping.carrier_of(chosen.get("nombre"))
    if price is not None:
        storage.record_shipping_price(
            method=method, price=price, source="elegido", order_id=order["id"], phone=order["phone"],
            empresario_id=customer.get("empresario_id"), option_name=chosen.get("nombre"),
            zone=zone_of(order.get("dest_lat"), order.get("dest_lng")) or foreign_shipping.zone_label(order) or None,
            distance_km=order.get("distance_km"), weight_kg=order.get("total_weight_kg"), carrier=carrier,
            state=order.get("dest_state"), postal_code=order.get("dest_cp"),
        )
    storage.record_delivery_habit(order["phone"], method, detail=chosen.get("nombre"), confirmed=True,
                                  count_use=new_for_order)
    paid = "✅ productos YA pagados (falta solo el envío)" if order.get("products_paid_at") else \
        "pendiente de pago (productos + envío)"
    text = (
        f"🚚 Método de envío elegido por el cliente\n"
        f"Cliente: {customer_label(order)}\n"
        f"Producto: {order.get('product') or 'no especificado'}\n"
        f"👉 Eligió: *{chosen.get('nombre')}* — {method_label(method)}\n"
        f"Costo de envío: {_money(price) if price is not None else chosen.get('precio')} · Entrega estimada: "
        f"{chosen.get('eta') or 'por confirmar'}\n"
        f"Estado del pago: {paid}\n"
        + (f"Total: productos ${order['products_subtotal']:,.0f} + envío ${order['shipping_amount']:,.0f} = "
           f"*${order['order_total']:,.0f}*\n" if order.get("order_total") is not None
           and order.get("products_subtotal") is not None and not order.get("products_paid_at") else "")
        + (f"🌎 *ENVÍO FORÁNEO directo al cliente final* (no pasa por el distribuidor) por {carrier or 'paquetería'}\n"
           if foreign_shipping.is_foreign(order) else "")
        + f"Ubicación:\n{location_text(order)}"
    )
    await notify_team(http_client, order["id"], "metodo_envio", f"{method}:{chosen.get('nombre')}", text)
    logger.info("Método de envío %s (%s) del pedido %s avisado al equipo.", method, chosen.get("nombre"), order["id"])
    return method


def _find_option(order: dict, name: str):
    options = json.loads(order.get("shipping_options_json") or "[]")
    return next((o for o in options if _norm(o["nombre"]).strip() == _norm(name).strip()), None) if name else None


def option_total_text(order: dict, option: dict) -> str:
    """'→ total $X' con producto + envío; vacío si los productos ya se pagaron o el descuento sigue en validación."""
    if order.get("products_paid_at") or order.get("discount_status") == "pendiente":
        return ""
    product, ship = _parse_price(order.get("amount_expected")), _parse_price(option.get("precio"))
    return f" → total {_money(product + ship)}" if product is not None and ship is not None else ""


async def on_unlisted_method(http_client, order: dict, requested: str, fallback: dict = None) -> str:
    """El cliente pide un método que no está entre las opciones cotizadas (p. ej. Uber o recoger en CEDIS)."""
    method = classify_method(requested)
    storage.record_delivery_habit(order["phone"], method, detail=requested, count_use=False)
    fallback_line = (
        f"Si no se puede o sale muy caro, el cliente acepta su respaldo: *{fallback['nombre']}* "
        f"({_money(_parse_price(fallback['precio']))}).\n" if fallback else "")
    text = (
        f"🚚 El cliente pide un método de envío que NO está en sus opciones cotizadas\n"
        f"Cliente: {customer_label(order)}\n"
        f"Producto: {order.get('product') or 'no especificado'}\n"
        f"👉 Pidió: *{requested}* — {method_label(method)}\n"
        f"Ubicación:\n{location_text(order)}\n\n"
        f"{price_reference_line(order, method) or 'Sin historial de precios para este método todavía.'}\n\n"
        f"{fallback_line}"
        f"Si se puede, respóndeme: \"opción #{order['id']}, {method_label(method)}, $<precio>, <tiempo de entrega>\" "
        f"y se la ofrezco al cliente. Si no se puede: \"no se puede #{order['id']}\""
        + (" y le cobro con su respaldo." if fallback else " y le pido que elija una opción cotizada.")
    )
    await notify_team(http_client, order["id"], "metodo_no_listado", f"{method}:{_norm(requested)}", text)
    return method


async def offer_option(http_client, telefono_cliente: str = None, nombre: str = None, precio: float = None,
                       eta: str = None, offered_by: str = None, **_ignored) -> str:
    """Armando agrega una opción de envío (Uber, CEDIS, etc.) a un pedido ya cotizado."""
    digits = re.sub(r"\D", "", telefono_cliente or "")
    if not digits or not nombre or precio is None:
        return "Necesito el cliente (nombre o número de pedido), el nombre de la opción y su precio."
    order = None
    for candidate in (digits, f"521{digits[-10:]}", f"52{digits[-10:]}", digits[-10:]):
        order = storage.get_active_order(candidate)
        if order:
            break
    if not order or order.get("status") not in ("cotizado", "pendiente_pago"):
        return "No encontré un pedido con envío cotizado para ese cliente."
    price = _parse_price(precio)
    if price is None or price < 0 or price > 5000:
        return "El precio de envío no parece válido (0 a $5,000)."
    if foreign_shipping.is_foreign(order) and foreign_shipping.carrier_of(nombre) not in foreign_shipping.ALLOWED_CARRIERS:
        return ("Ese pedido es FORÁNEO: solo se envía por FedEx o Estafeta directo al cliente. Dame la opción con una "
                "de esas paqueterías. EJEMPLO: \"opción #12, FedEx Express, $320, 1-2 días\".")
    options = json.loads(order.get("shipping_options_json") or "[]")
    options = [o for o in options if _norm(o["nombre"]) != _norm(nombre)]
    options.append({"nombre": nombre, "precio": round(price), "eta": eta or "por confirmar"})
    storage.set_shipping_options(order["id"], json.dumps(options, ensure_ascii=False))
    method = classify_method(nombre)
    storage.record_shipping_price(
        method=method, price=price, source="ofrecido", order_id=order["id"], phone=order["phone"],
        option_name=nombre, zone=zone_of(order.get("dest_lat"), order.get("dest_lng")),
        distance_km=order.get("distance_km"), recorded_by=offered_by, notes="opción ofrecida al cliente",
        carrier=foreign_shipping.carrier_of(nombre), state=order.get("dest_state"), postal_code=order.get("dest_cp"),
    )
    offered = {"nombre": nombre, "precio": round(price), "eta": eta or "por confirmar"}
    order = storage.get_order(order["id"])
    lines = [f"• {nombre}: {_money(price)} ({eta or 'tiempo por confirmar'}){option_total_text(order, offered)}"]
    fallback = _find_option(order, order.get("shipping_fallback"))
    if fallback and _norm(fallback["nombre"]) != _norm(nombre):
        lines.append(f"• Tu opción de respaldo, {fallback['nombre']}: {_money(_parse_price(fallback['precio']))} "
                     f"({fallback.get('eta') or 'por confirmar'}){option_total_text(order, fallback)}")
    storage.set_shipping_request(order["id"], None, order.get("shipping_fallback"))
    await _send_client(http_client, order["phone"],
                       "¡Listo! El equipo confirmó la opción que pediste 🙌\n" + "\n".join(lines)
                       + ("\n\n¿Con cuál te quedas?" if len(lines) > 1 else "\n\n¿Te quedas con esta opción?"))
    if offered_by:
        await notify_team(http_client, order["id"], "opcion_ofrecida", _norm(nombre),
                          f"ℹ️ {_staff_name(offered_by)} ofreció a {client_ref.label(order)} la opción "
                          f"{nombre} ({_money(price)}).", exclude=offered_by)
    return f"Opción '{nombre}' ({_money(price)}) agregada y enviada a {client_ref.label(order)}."


# ---------------------------------------------------------------------------
# Precios regulares de envío
# ---------------------------------------------------------------------------

def price_reference_line(order: dict, method: str = None) -> str:
    """Referencia histórica orientativa para el equipo (vacía si no hay historial)."""
    lines = []
    own = storage.shipping_price_stats(phone=order["phone"], method=method)
    if own:
        lines.append(f"este cliente: {own['n']} envío(s), promedio {_money(own['avg'])} "
                     f"(rango {_money(own['min'])}–{_money(own['max'])})")
    if order.get("dest_state"):
        same_state = storage.shipping_price_stats(method=method, state=order["dest_state"])
        if same_state and (not own or same_state["n"] > own["n"]):
            per_carrier = [f"{c} {_money(st['avg'])}" for c in foreign_shipping.ALLOWED_CARRIERS
                           if (st := storage.shipping_price_stats(state=order["dest_state"], carrier=c))]
            lines.append(f"mismo estado ({order['dest_state']}): {same_state['n']} envío(s), promedio "
                         f"{_money(same_state['avg'])} (rango {_money(same_state['min'])}–{_money(same_state['max'])})"
                         + (f" · por paquetería: {', '.join(per_carrier)}" if per_carrier else ""))
    if order.get("distance_km") is not None and not order.get("dest_state"):
        near = storage.shipping_price_stats(method=method, distance_km=order["distance_km"])
        if near and (not own or near["n"] > own["n"]):
            lines.append(f"zona similar (±5 km): {near['n']} envío(s), promedio {_money(near['avg'])} "
                         f"(rango {_money(near['min'])}–{_money(near['max'])})")
    if not lines:
        return ""
    label = f" de {method_label(method)}" if method else ""
    return (f"💲 Referencia histórica{label} (basada en envíos previos; orientativa, no sustituye tu confirmación): "
            + "; ".join(lines))


async def register_price(http_client, metodo: str = None, precio: float = None, telefono_cliente: str = None,
                         zona: str = None, distancia_km: float = None, notas: str = None, recorded_by: str = None,
                         paqueteria: str = None, estado: str = None, codigo_postal: str = None,
                         **_ignored) -> str:
    """Armando registra un precio regular de envío (por cliente/distribuidor, zona o método)."""
    price = _parse_price(precio)
    if not metodo or price is None:
        return "Necesito al menos el método de envío y el precio. EJEMPLO: \"Uber a Pantitlán $120\"."
    if price < 0 or price > 5000:
        return "El precio de envío no parece válido (0 a $5,000)."
    method = metodo if metodo in METHOD_LABELS else classify_method(metodo)
    phone = re.sub(r"\D", "", telefono_cliente or "") or None
    customer = storage.get_customer(phone) if phone else None
    carrier = foreign_shipping.carrier_of(f"{paqueteria or ''} {metodo}")
    storage.record_shipping_price(
        method=method, price=price, source="manual", phone=phone,
        empresario_id=(customer or {}).get("empresario_id"), option_name=paqueteria or metodo, zone=zona,
        distance_km=distancia_km, notes=notas, recorded_by=recorded_by, carrier=carrier, state=estado,
        postal_code=re.sub(r"\D", "", codigo_postal or "") or None,
    )
    if estado:
        stats = storage.shipping_price_stats(state=estado, carrier=carrier)
        return (f"✅ Precio de referencia guardado: {carrier or method_label(method)} a {estado}"
                f"{' CP ' + codigo_postal if codigo_postal else ''} {_money(price)}. Referencia actual: {stats['n']} "
                f"registro(s), promedio {_money(stats['avg'])}.")
    stats = storage.shipping_price_stats(phone=phone, method=method) if phone else \
        storage.shipping_price_stats(method=method, zone=zona) if zona else storage.shipping_price_stats(method=method)
    who = f" para {client_ref.label(phone)}" if phone else (f" en {zona}" if zona else "")
    return (f"✅ Precio de referencia guardado: {method_label(method)}{who} {_money(price)}. "
            f"Referencia actual: {stats['n']} registro(s), promedio {_money(stats['avg'])}.")


async def view_learning(http_client, telefono_cliente: str = None, metodo: str = None, **_ignored) -> str:
    method = (metodo if metodo in METHOD_LABELS else classify_method(metodo)) if metodo else None
    phone = re.sub(r"\D", "", telefono_cliente or "") or None
    rows = storage.list_shipping_prices(phone=phone, method=method, limit=8)
    out = []
    if phone:
        habits = habit_summary(phone)
        out.append(f"🧭 Hábitos de {client_ref.label(phone)}: {habits or 'sin hábitos registrados'}")
    if rows:
        out.append("💲 Últimos precios de envío:")
        out.extend(f"• {method_label(r['method'])} ({r.get('option_name') or '-'}): {_money(r['price'])}"
                   f"{' · ' + str(round(r['distance_km'], 1)) + ' km' if r.get('distance_km') is not None else ''}"
                   f" · {r['source']}" for r in rows)
    else:
        out.append("Aún no hay precios de envío registrados con ese filtro.")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Hábitos y preferencias de entrega
# ---------------------------------------------------------------------------

def habit_summary(phone: str) -> str:
    parts = []
    for h in storage.get_delivery_habits(phone)[:3]:
        extra = ", ".join(x for x in (h.get("detail"), h.get("preferred_time")) if x)
        uses = f"{h['times_used']} vez" if h["times_used"] == 1 else f"{h['times_used']} veces"
        parts.append(f"{method_label(h['method'])} ({uses}{', ' + extra if extra else ''})")
    return "; ".join(parts)


def habit_line(phone: str) -> str:
    summary = habit_summary(phone)
    return f"🧭 Hábitos de entrega del cliente: {summary}" if summary else ""


async def register_preference(phone: str, metodo: str = None, detalle: str = None, horario: str = None,
                              **_ignored) -> str:
    """El cliente expresa cómo prefiere recibir (ej. 'siempre recojo en Metro Pantitlán')."""
    if not metodo:
        return "ERROR: falta el método de entrega preferido."
    method = metodo if metodo in METHOD_LABELS else classify_method(f"{metodo} {detalle or ''}")
    storage.record_delivery_habit(phone, method, detail=detalle, preferred_time=horario, confirmed=True,
                                  count_use=False)
    return (f"OK: preferencia de entrega guardada ({method_label(method)}"
            f"{', ' + detalle if detalle else ''}{', ' + horario if horario else ''}). Úsala para ofrecerle primero "
            f"esa opción cuando toque el envío, sin forzarla. No cambia el orden del pedido.")


def stage_note(phone: str, order: dict = None):
    """Nota para el modelo con los hábitos del cliente, solo cuando está en la etapa de envío."""
    if not order or order.get("status") not in ("cotizando", "cotizacion_pendiente_aprobacion", "cotizado"):
        return None
    waiting = ""
    if order.get("status") == "cotizado" and order.get("shipping_request"):
        waiting = (f"ESPERANDO AL EQUIPO: pidió '{order['shipping_request']}' (no cotizado) y Armando lo está "
                   f"confirmando" + (f"; si no se puede, se le cobra automáticamente con su respaldo "
                                     f"'{order['shipping_fallback']}'" if order.get("shipping_fallback") else "")
                   + ". No inventes precio. Si decide no esperar y elige una opción cotizada, llama `elegir_envio` con "
                   "ella. ")
    summary = habit_summary(phone)
    if not summary:
        return waiting.strip() or None
    return waiting + (f"HÁBITOS DE ENTREGA (aprendidos de pedidos anteriores): {summary}. Cuando hables de su envío, ofrécele "
            f"primero lo que suele elegir y pregúntale si esta vez lo quiere igual; si pide algo distinto, respétalo. "
            f"Si pide un método que no está entre sus opciones cotizadas (p. ej. Uber o recoger en CEDIS), llama a "
            f"`elegir_envio` con lo que pidió: el sistema avisa al equipo para confirmarlo.")
