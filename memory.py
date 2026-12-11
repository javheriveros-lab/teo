"""Memoria unificada de TEO (equipo interno, clientes y distribuidores).

Cómo está organizada
--------------------
* Retención persistente: TODO turno queda en la tabla `conversations` (SQLite). Es la fuente de verdad: sobrevive
  reinicios/deploys y es lo que ven Belén y Jacob en "ver conversación".
* Ventana reciente (lo que entra al prompt): un caché en proceso por contacto, acotado por cantidad de mensajes y
  por horas de silencio. Si el caché está vacío (reinicio) se restaura desde la base de datos dentro de la misma
  ventana de tiempo, así un deploy ya no "reinicia" ninguna conversación.
* Aislamiento: cada memoria tiene su propia llave y nunca se mezclan.
    - Cliente / distribuidor / integrante en *mi plan* (o sin asistente de rol, p. ej. Rubén): llave = últimos 10
      dígitos de su teléfono (filas solo-dígitos de `conversations`; 521… y 52… son la misma persona).
    - Integrante del equipo en su rol: llave `staff:<últimos 10 dígitos>` (no aparece en las vistas de conversaciones).
    - Belén (coaching de ventas): llave `coach:<últimos 10 dígitos>` (la maneja sales_coach).
* Contexto operativo: notas del sistema (no son historial) que se arman en cada turno desde la base de datos —
  pruebas/paso y sugerencias del integrante, pendientes de su rol, y para clientes/distribuidores sus pedidos,
  envíos y perfil verificado — para que nadie tenga que repetir datos ya entregados.

Límites configurables por variable de entorno:
    MEMORIA_CLIENTE_MENSAJES (24)  MEMORIA_CLIENTE_HORAS (24)
    MEMORIA_EQUIPO_MENSAJES (16)   MEMORIA_EQUIPO_HORAS (8)
"""
import logging
import os
import re
import time
from collections import deque

import client_ref
import storage

logger = logging.getLogger("teo.memoria")


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, default))
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


CLIENT_LIMIT = _env_int("MEMORIA_CLIENTE_MENSAJES", 24)
CLIENT_TTL_HOURS = _env_int("MEMORIA_CLIENTE_HORAS", 24)
STAFF_LIMIT = _env_int("MEMORIA_EQUIPO_MENSAJES", 16)
STAFF_TTL_HOURS = _env_int("MEMORIA_EQUIPO_HORAS", 8)
STAFF_ENTRY_CHARS = 1800        # un aviso largo (cotización, reporte) no infla el prompt del equipo
CLIENT_ENTRY_CHARS = 4000


def last10(phone) -> str:
    return re.sub(r"\D", "", str(phone or ""))[-10:]


def mask(key) -> str:
    """Para logs: no imprime el número completo (…0066 / staff:…0066)."""
    text = str(key or "")
    prefix = text.split(":", 1)[0] + ":" if ":" in text else ""
    return f"{prefix}…{last10(text)[-4:]}"


def staff_key(phone) -> str:
    return f"staff:{last10(phone)}"


class MemoryWindow:
    """Caché acotado por contacto con restauración desde la base de datos. Se usa como un dict de deques."""

    def __init__(self, label: str, limit: int, ttl_hours: int, loader, normalize=None):
        self.label, self.limit, self.ttl_seconds, self._loader = label, limit, ttl_hours * 3600, loader
        self._normalize = normalize or (lambda key: key)
        self._data, self._seen = {}, {}

    def get(self, key) -> deque:
        key = self._normalize(key)
        now = time.monotonic()
        last_seen = self._seen.get(key)
        if last_seen is not None and now - last_seen > self.ttl_seconds:
            self._data.pop(key, None)
            logger.info("🧠 Memoria %s de %s expirada por inactividad (> %s h).", self.label, mask(key),
                        self.ttl_seconds // 3600)
        if key not in self._data:
            try:
                turns = self._loader(key)
            except Exception:
                logger.exception("No se pudo restaurar la memoria %s de %s.", self.label, mask(key))
                turns = []
            self._data[key] = deque(turns, maxlen=self.limit)
            if turns:
                logger.info("🧠 Memoria %s restaurada para %s: %d mensaje(s).", self.label, mask(key), len(turns))
        self._seen[key] = now
        return self._data[key]

    # Interfaz tipo dict (compatibilidad con el código y las pruebas existentes)
    __getitem__ = get

    def __contains__(self, key) -> bool:
        return self._normalize(key) in self._data

    def __iter__(self):
        return iter(list(self._data))

    def __len__(self) -> int:
        return len(self._data)

    def pop(self, key, default=None):
        key = self._normalize(key)
        self._seen.pop(key, None)
        return self._data.pop(key, default)

    def clear(self) -> None:
        self._data.clear()
        self._seen.clear()


def _load_client(key) -> list:
    rows = storage.get_recent_turns(key, CLIENT_LIMIT, CLIENT_TTL_HOURS, by_last10=True)
    return [{"role": r["role"], "content": (r["content"] or "")[:CLIENT_ENTRY_CHARS]} for r in rows]


def _load_staff(key) -> list:
    rows = storage.get_recent_turns(key, STAFF_LIMIT, STAFF_TTL_HOURS)
    return [{"role": r["role"], "content": (r["content"] or "")[:STAFF_ENTRY_CHARS]} for r in rows]


clients = MemoryWindow("cliente", CLIENT_LIMIT, CLIENT_TTL_HOURS, _load_client, normalize=last10)
staff = MemoryWindow("equipo", STAFF_LIMIT, STAFF_TTL_HOURS, _load_staff)


def staff_window(phone) -> deque:
    return staff.get(staff_key(phone))


def staff_add(phone, role: str, text: str) -> None:
    """Turno del equipo en su rol: queda en la ventana y en la base de datos (llave staff:…)."""
    if not text or not phone:
        return
    text = text[:STAFF_ENTRY_CHARS]
    window = staff_window(phone)
    if window and window[-1].get("role") == role and window[-1].get("content") == text:
        return
    window.append({"role": role, "content": text})
    storage.log_message(staff_key(phone), role, text)


# ---------------------------------------------------------------------------
# Contexto operativo del equipo interno
# ---------------------------------------------------------------------------

_roles = {}            # últimos 10 dígitos -> (nombre, rol)
_steps_for = None      # team_testing.steps_for


def configure(members: dict, steps_for=None) -> None:
    global _roles, _steps_for
    _roles = {last10(p): v for p, v in members.items() if p}
    _steps_for = steps_for


def staff_name(phone):
    name = _roles.get(last10(phone), (None, None))[0]
    return {"Ara": "Araceli"}.get(name, name)


def role_of(phone):
    return _roles.get(last10(phone), (None, None))[1]


def _testing_line(phone):
    row = storage.get_staff_onboarding(last10(phone))
    if not row.get("equipo_pruebas_activo"):
        return None
    if row.get("equipo_pruebas_completadas"):
        return "PRUEBAS DEL EQUIPO: ya terminó sus pasos de prueba."
    steps = _steps_for(phone) if _steps_for else []
    step = row.get("paso_prueba_actual") or 1
    title = steps[step - 1][0] if 0 < step <= len(steps) else ""
    return (f"PRUEBAS DEL EQUIPO: va en el Paso {step} de {len(steps) or '?'}" + (f" — {title}" if title else "")
            + ". Si su mensaje es parte de esa prueba, atiéndelo normalmente (es una prueba real del sistema).")


def _suggestions_line(phone):
    own = storage.list_jahve_suggestions(phone=phone, status="pendiente_revision_jahve")
    if not own:
        return None
    last = own[-1]["texto"] if own else ""
    return f"SUGERENCIAS PARA JAHVÉ: lleva {len(own)} pendiente(s); la más reciente: «{last[:160]}»."


def _who(row) -> str:
    return row.get("customer_name") or row.get("phone") or "cliente"


def _role_lines(phone) -> list:
    role = role_of(phone)
    lines = []
    if role == "logistica":
        pending = storage.list_pending_quotes()
        if pending:
            lines.append("Cotizaciones de envío PENDIENTES de aprobación ahora mismo:\n" + "\n".join(
                f"- #{o['id']} · {client_ref.name_of(o['phone']) or client_ref.NO_NAME} · "
                f"{o.get('product') or 'producto sin especificar'}" for o in pending)
                + "\nSi aprueba, rechaza o da un precio sin decir a quién y solo hay UNA pendiente, usa su número de "
                  "pedido (\"#id\"). Si hay varias y no queda claro cuál, pregúntale cuál (dale la lista con nombre y "
                  "número de pedido, nunca teléfonos).")
        else:
            lines.append("No hay cotizaciones de envío pendientes de aprobación en este momento.")
        requests = storage.list_open_shipping_requests()
        if requests:
            lines.append("Métodos de envío pedidos por clientes que esperan su confirmación: " + "; ".join(
                f"{client_ref.label(o)} pidió '{o['shipping_request']}'" for o in requests))
    elif role in ("control", "control_comisiones"):
        review = storage.list_orders_in_review()
        lines.append(("Pagos EN REVISIÓN esperando tu autorización: " + "; ".join(
            f"{o['phone']} · {o.get('product') or 'pedido'} · {o.get('amount_expected') or ''}".strip(" ·")
            for o in review)) if review else "No hay pagos en revisión pendientes.")
    elif role == "cedis":
        pending = storage.list_enrollments_for_review()
        if pending:
            lines.append("Altas de socios esperando tu revisión: " + "; ".join(
                f"{e.get('phone') or 'sin teléfono'} · {e.get('full_name') or 'sin nombre'}" for e in pending))
    elif role == "marketing":
        edits = storage.list_message_edits(limit=3)
        if edits:
            lines.append("Últimas ediciones de mensajes: " + "; ".join(
                f"#{e['id']} {e.get('editor_name') or ''} → {e.get('phone')}" for e in edits))
    elif role == "direccion":
        cases = storage.list_pending_clinical_cases()
        if cases:
            lines.append("Casos clínicos esperando tu respuesta: " + "; ".join(
                f"{c['phone']} · {c['case_summary'][:120]}" for c in cases))
    elif role == "ventas":
        remission = storage.get_pending_remission()
        if remission:
            lines.append(f"Hay una foto de remisión #{remission['id']} esperando que diga de qué cliente es.")
        points = storage.list_waiting_points_requests()
        if points:
            lines.append("Consultas de puntos esperando tu respuesta: " + "; ".join(
                f"#{p['id']} {client_ref.label(p['phone'])}" for p in points))
        commissions = storage.list_waiting_commission_requests()
        if commissions:
            lines.append("Consultas de comisiones esperando tu dato (las calcula el equipo; TEO no da cifras): " + "; ".join(
                f"#{c['id']} {client_ref.label(c['phone'])}" for c in commissions))
    return lines


def staff_context(phone, has_history: bool) -> str:
    """Nota del sistema para cualquier integrante del equipo en su rol (no es historial)."""
    notes = []
    if has_history:
        notes.append("Arriba va el historial reciente con esta persona (avisos que le mandaste y lo que respondió). Úsalo "
                     "SOLO para entender a qué se refiere su ÚLTIMO mensaje (p. ej. \"aprobado\" o \"sí\" justo después de "
                     "una cotización o un aviso, o un teléfono suelto que completa lo que pidió antes). Nunca repitas una "
                     "acción que ya quedó hecha en el historial.")
    for builder in (_testing_line, _suggestions_line):
        try:
            line = builder(phone)
        except Exception:
            logger.exception("Contexto de equipo (%s) falló para %s.", builder.__name__, mask(phone))
            line = None
        if line:
            notes.append(line)
    try:
        notes.extend(_role_lines(phone))
    except Exception:
        logger.exception("Contexto operativo del rol falló para %s.", mask(phone))
    return "\n\n".join(notes)


# ---------------------------------------------------------------------------
# Contexto de clientes y distribuidores
# ---------------------------------------------------------------------------

_STATUS_LABELS = {
    "cotizando": "esperando ubicación para cotizar envío", "cotizacion_pendiente_aprobacion": "envío en cotización con Logística",
    "cotizado": "opciones de envío enviadas", "pendiente_pago": "esperando su pago", "en_revision": "pago en verificación",
    "autorizado": "pagado y enviado", "rechazado": "cerrado/rechazado",
}


def order_history_note(phone):
    """Pedidos recientes (abiertos y cerrados) con producto, estado y envío elegido, para no volver a pedir datos."""
    orders = storage.list_recent_orders(phone, limit=3)
    if not orders:
        return None
    parts = []
    for o in orders:
        bits = [f"#{o['id']} {o.get('product') or 'pedido'}", _STATUS_LABELS.get(o.get("status"), o.get("status") or "")]
        if o.get("shipping_choice"):
            bits.append(f"envío {o['shipping_choice']}" + (f" ${o['shipping_cost']}" if o.get("shipping_cost") else ""))
        if o.get("dest_location_name") or o.get("dest_lat") is not None:
            bits.append("ubicación ya recibida")
        if o.get("discount_pct"):
            bits.append(f"descuento {o['discount_pct']:g}%")
        if o.get("created_at"):
            bits.append(str(o["created_at"])[:10])
        parts.append(" · ".join(b for b in bits if b))
    return "PEDIDOS RECIENTES (del sistema; no le vuelvas a pedir lo que ya entregó): " + " | ".join(parts)


def summarize(history) -> str:
    """Para logs de depuración: tamaño y composición de una memoria, sin su contenido."""
    roles = [m.get("role") for m in history]
    return f"{len(roles)} msg ({roles.count('user')} usuario / {roles.count('assistant')} TEO)"


__all__ = ["clients", "staff", "staff_add", "staff_window", "staff_context", "order_history_note",
           "configure", "mask", "staff_key", "last10"]
