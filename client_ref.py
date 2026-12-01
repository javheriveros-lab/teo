"""Referencias de cliente para TODO el equipo interno: nombre y número de pedido, NUNCA teléfonos ni números
de ejemplo tipo "55…" que confunden.

* `label(order)`      -> "Marta López · pedido #12" (o "Cliente sin nombre registrado · pedido #12").
* `resolve(ref)`      -> teléfono interno a partir de lo que Armando escriba: "#12", "pedido 12", el nombre del
                         cliente o, si él mismo lo teclea, un teléfono. El mapeo pedido -> teléfono vive solo aquí,
                         del lado del sistema; Armando nunca lo ve.
* `scrub(text)`       -> red de seguridad: cualquier teléfono de un contacto conocido (con 52, 521, +, espacios o
                         guiones) se reemplaza por su nombre y pedido. Se aplica a TODO lo que se le manda al equipo.
"""
import re
import unicodedata

import storage

NO_NAME = "Cliente sin nombre registrado"
OPEN_STATUSES = ("cotizando", "cotizacion_pendiente_aprobacion", "cotizado", "pendiente_pago", "en_revision")
_PHONE_LIKE = re.compile(r"(?<![\d.])\+?\d[\d \-]{8,17}\d(?![\d.])")
_ORDER_REF = re.compile(r"(?:#|pedido\s*#?|orden\s*#?)\s*(\d{1,7})\b", re.I)


def _last10(phone) -> str:
    return re.sub(r"\D", "", str(phone or ""))[-10:]


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return re.sub(r"\s+", " ", "".join(ch for ch in text if not unicodedata.combining(ch))).strip()


def name_of(phone):
    """Nombre registrado del cliente (ficha o alta en curso); None si aún no se conoce."""
    if not phone:
        return None
    customer = storage.get_customer(phone) or storage.get_customer_by_last10(phone) or {}
    if (customer.get("name") or "").strip():
        return customer["name"].strip()
    enrollment = storage.get_open_enrollment_for_prospect(phone)
    if enrollment and (enrollment.get("full_name") or "").strip():
        return enrollment["full_name"].strip()
    return None


def label(order_or_phone) -> str:
    """Etiqueta para Armando: nombre (o respaldo sin teléfono) + número de pedido para responder."""
    if isinstance(order_or_phone, dict):
        order = order_or_phone
        phone = order.get("phone")
    else:
        phone = order_or_phone
        order = storage.get_latest_order_for_phone(phone) if phone else None
    name = name_of(phone) or NO_NAME
    return f"{name} · pedido #{order['id']}" if order and order.get("id") else name


def resolve(ref):
    """(teléfono, None) si la referencia identifica a un cliente; (None, mensaje para Armando) si no."""
    text = str(ref or "").strip()
    if not text:
        return None, "Dime el número de pedido o el nombre del cliente. EJEMPLO: \"#12\" o \"Marta López\"."
    match = _ORDER_REF.search(text) or (re.fullmatch(r"\d{1,7}", text) and re.match(r"(\d+)", text))
    if match:
        order = storage.get_order(int(match.group(1)))
        if order:
            return order["phone"], None
        return None, f"No encontré el pedido #{match.group(1)}."
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 10:
        return digits, None
    wanted = _norm(re.sub(r"[·,].*$", "", text))
    if not wanted:
        return None, "Dime el número de pedido o el nombre del cliente. EJEMPLO: \"#12\" o \"Marta López\"."
    candidates = {}
    for order in storage.list_open_orders(OPEN_STATUSES):
        name = _norm(name_of(order["phone"]) or "")
        if name and (name == wanted or wanted in name or name in wanted):
            candidates.setdefault(_last10(order["phone"]), order)
    if len(candidates) == 1:
        return next(iter(candidates.values()))["phone"], None
    if candidates:
        return None, ("Hay varios clientes con ese nombre: " + "; ".join(label(o) for o in candidates.values())
                      + ". Dime el número de pedido.")
    # Sin pedido abierto: contactos con ficha (clientes, distribuidores) o aspirantes con alta en curso
    people = {}
    for row in storage.list_named_contacts():          # se compara sin acentos (la BD guarda "López")
        if row.get("phone") and _norm(row.get("name") or "") and wanted in _norm(row["name"]):
            people.setdefault(_last10(row["phone"]), row)
    if len(people) == 1:
        return next(iter(people.values()))["phone"], None
    if people:
        return None, ("Hay varios contactos con ese nombre: " + "; ".join(label(p["phone"]) for p in people.values())
                      + ". Dime el apellido o el número de pedido.")
    return None, f"No encontré a '{text}'. Dime su nombre completo o el número de pedido. EJEMPLO: \"#12\"."


def scrub(text: str) -> str:
    """Quita del texto cualquier teléfono de un contacto conocido y pone su nombre en su lugar."""
    if not text:
        return text

    def _replace(match):
        digits = re.sub(r"\D", "", match.group(0))
        if not 10 <= len(digits) <= 13 or not storage.is_known_contact(digits[-10:]):
            return match.group(0)
        return label(digits)

    return _PHONE_LIKE.sub(_replace, text)
