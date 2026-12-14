"""Envíos foráneos (fuera de CDMX / Estado de México): directos al cliente final y solo por FedEx o Estafeta.

- Foráneo = la dirección está en otro estado (si el cliente dio su estado) o, si solo hay ubicación, está a más de
  `shipping.ZONE_DISTANCE_THRESHOLD_KM` del origen.
- El paquete va DIRECTO a quien recibe (no pasa por el distribuidor), así que se piden los datos completos de
  paquetería: nombre y teléfono de quien recibe, calle y número, colonia, código postal, municipio, estado y
  referencias.
- Solo se ofrecen FedEx y Estafeta (Terrestre/Express). Uber, Metro, recoger en CEDIS u otras paqueterías no aplican.
- Total a pagar = productos (ya con descuento si aplica) + envío; ambos montos quedan registrados en el pedido.
"""
import json
import re
import unicodedata

import shipping

ALLOWED_CARRIERS = ("FedEx", "Estafeta")
LOCAL_STATES = {"cdmx", "ciudad de mexico", "distrito federal", "df", "estado de mexico", "edomex", "edo mex",
                "edo. de mexico", "mexico"}
ADDRESS_FIELDS = (
    ("nombre_recibe", "nombre de quien recibe"),
    ("telefono_recibe", "teléfono de quien recibe"),
    ("calle_numero", "calle y número"),
    ("colonia", "colonia"),
    ("codigo_postal", "código postal"),
    ("municipio", "municipio o alcaldía"),
    ("estado", "estado"),
)
ADDRESS_REQUEST_TEXT = (
    "Como tu envío es *foráneo*, va *directo a quien lo recibe* por paquetería (solo trabajamos con *FedEx* y "
    "*Estafeta*). Para cotizarlo pásame, por favor:\n"
    "1) Nombre de quien recibe\n2) Su teléfono\n3) Calle y número\n4) Colonia\n5) Código postal\n"
    "6) Municipio\n7) Estado\n8) Referencias (entre qué calles, color de la casa…)"
)


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower().strip())
    return re.sub(r"\s+", " ", "".join(ch for ch in text if not unicodedata.combining(ch)))


def is_local_state(estado: str) -> bool:
    return _norm(estado).replace(".", "") in {s.replace(".", "") for s in LOCAL_STATES}


def is_foreign(order: dict) -> bool:
    """Foráneo por estado declarado; si no hay estado, por distancia del origen."""
    if order.get("dest_state"):
        return not is_local_state(order["dest_state"])
    distance = order.get("distance_km")
    return bool(order.get("is_foreign")) or (distance is not None and distance > shipping.ZONE_DISTANCE_THRESHOLD_KM)


def carrier_of(text: str):
    norm = _norm(text)
    if "fedex" in norm or "fed ex" in norm:
        return "FedEx"
    if "estafeta" in norm:
        return "Estafeta"
    return None


def options(weight_kg: float) -> list:
    """Opciones foráneas: solo FedEx y Estafeta, tarifa nacional (sin Metro ni otras)."""
    return [o for o in shipping.calculate_shipping_options(shipping.ZONE_DISTANCE_THRESHOLD_KM + 1, weight_kg)
            if carrier_of(o["nombre"]) in ALLOWED_CARRIERS]


def only_allowed(opts: list) -> list:
    """Solo FedEx/Estafeta; el precio final que fijó Logística al aprobar (`ajustada`) siempre se conserva."""
    return [o for o in opts if o.get("ajustada") or carrier_of(o["nombre"]) in ALLOWED_CARRIERS]


def validate_address(data: dict):
    """Devuelve (dirección limpia, campos faltantes, errores)."""
    clean = {k: str(v).strip() for k, v in (data or {}).items() if v not in (None, "") and str(v).strip()}
    missing = [label for key, label in ADDRESS_FIELDS if not clean.get(key)]
    errors = []
    if clean.get("telefono_recibe"):
        digits = re.sub(r"\D", "", clean["telefono_recibe"])
        if len(digits) < 10:
            errors.append("el teléfono de quien recibe debe tener 10 dígitos")
        clean["telefono_recibe"] = digits[-10:]
    if clean.get("codigo_postal"):
        cp = re.sub(r"\D", "", clean["codigo_postal"])
        if len(cp) != 5:
            errors.append("el código postal debe tener 5 dígitos")
        clean["codigo_postal"] = cp
    return clean, missing, errors


def address_from_order(order: dict) -> dict:
    try:
        return json.loads(order.get("shipping_address_json") or "{}")
    except ValueError:
        return {}


def address_text(address: dict) -> str:
    if not address:
        return "(dirección de paquetería pendiente)"
    lines = [f"Recibe: {address.get('nombre_recibe', '—')} · Tel. {address.get('telefono_recibe', '—')}",
             f"{address.get('calle_numero', '')}, Col. {address.get('colonia', '')}",
             f"CP {address.get('codigo_postal', '')}, {address.get('municipio', '')}, {address.get('estado', '')}"]
    if address.get("referencias"):
        lines.append(f"Referencias: {address['referencias']}")
    return "\n".join(lines)


def zone_label(order: dict) -> str:
    state, cp = order.get("dest_state"), order.get("dest_cp")
    return " · ".join(x for x in (state, f"CP {cp}" if cp else None) if x)


def redirect_text(requested: str, opts: list) -> str:
    names = ", ".join(f"{o['nombre']} (${o['precio']})" for o in only_allowed(opts))
    return (f"OK: el cliente pidió '{requested}', pero en envíos FORÁNEOS solo trabajamos con FedEx y Estafeta, directo "
            f"a quien recibe (no hay Uber, Metro, recoger en CEDIS ni otras paqueterías). Explícaselo con amabilidad y "
            f"ofrécele estas opciones: {names or 'FedEx o Estafeta'}. NO avises al equipo, NO des datos bancarios ni "
            f"total hasta que elija una de ellas.")
