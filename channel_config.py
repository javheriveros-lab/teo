"""Configuración y diagnóstico del canal de WhatsApp de TEO (sin dependencias, sin red).

Lo usan:
- main.py al arrancar: un solo resumen claro en logs (qué falta, qué está mal escrito) sin imprimir secretos.
- tools/teo_whatsapp.py: diagnóstico local y contra Meta, envíos de prueba y webhooks simulados.

No toca lógica de negocio: solo lee variables de entorno y da formato a los logs.
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

# (nombre, para qué sirve). Requeridas: sin ellas TEO no puede recibir o responder mensajes.
REQUIRED = (
    ("OPENROUTER_API_KEY", "motor de IA de TEO"),
    ("WHATSAPP_TOKEN", "token de la Cloud API para enviar mensajes"),
    ("PHONE_NUMBER_ID", "ID del número de WhatsApp Business"),
    ("WEBHOOK_VERIFY_TOKEN", "handshake GET del webhook con Meta"),
)
# Recomendadas: TEO arranca sin ellas, pero se pierde seguridad o una función.
RECOMMENDED = (
    ("WHATSAPP_APP_SECRET", "verificación HMAC-SHA256 de cada POST al webhook"),
    ("WHATSAPP_BUSINESS_ACCOUNT_ID", "revisar plantillas y suscripción del webhook (tools/teo_whatsapp.py meta)"),
    ("GEMINI_API_KEY", "visión: comprobantes de pago y videos de ejercicio"),
    ("DB_DIR", "carpeta persistente de teo.db (en Railway, un volumen; si falta se pierde al redeploy)"),
)
# Números del equipo interno: si faltan, main.py usa los valores por defecto del código.
STAFF_PHONES = ("ARMANDO_PHONE", "ARACELI_PHONE", "BENJAMIN_PHONE", "BELEN_PHONE", "JACOB_PHONE", "JAHVE_PHONE")
INT_VARS = ("MAX_MENSAJES_ORIENTACION", "SALES_COACH_HOUR", "SALES_COACH_MINUTE", "QUOTE_STALE_HOURS",
            "QUOTE_REMINDER_MINUTES", "QUOTE_MAX_REMINDERS", "MAX_CHARS_CORRECCION")
FLOAT_VARS = ("QUOTE_STALE_HOURS", "QUOTE_REMINDER_MINUTES")  # main.py las lee con float()

_PHONE_IN_TEXT = re.compile(r"(?<![\w…])\+?(?:521|52|1)?\d{10}(?!\w)")  # 521+10 (WhatsApp MX), 52+10, 10
_TEMPLATE_CONST = re.compile(r"""^TEMPLATE_[A-Z_]+\s*=\s*["']([a-z0-9_]+)["']""", re.MULTILINE)


def mask_secret(value: str | None) -> str:
    """'••••c3d9 (52 car.)': permite saber cuál token está cargado sin revelarlo."""
    if not value:
        return "(vacía)"
    return f"••••{value[-4:]} ({len(value)} car.)" if len(value) > 8 else f"•••• ({len(value)} car.)"


def mask_phone(phone: str | None) -> str:
    digits = re.sub(r"\D", "", str(phone or ""))
    return f"…{digits[-4:]}" if digits else "(sin número)"


def mask_phones_in_text(text: str) -> str:
    """Reemplaza números telefónicos (10 dígitos, con o sin 52/1) por …1234. IDs de Meta largos no cambian."""
    return _PHONE_IN_TEXT.sub(lambda m: mask_phone(m.group(0)), text)


class PhoneMaskFilter(logging.Filter):
    """Filtro de logging: ningún log de TEO imprime el teléfono completo de un cliente o del equipo."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # un log mal formado no debe tumbar el proceso; se deja pasar tal cual
            return True
        masked = mask_phones_in_text(message)
        if masked != message:
            record.msg, record.args = masked, ()
        return True


def install_phone_masking(env=None) -> bool:
    """Instala el filtro en los handlers raíz. Se desactiva con LOG_MASK_PHONES=false (solo para depurar)."""
    env = os.environ if env is None else env
    if str(env.get("LOG_MASK_PHONES", "true")).strip().lower() in ("0", "false", "no"):
        return False
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, PhoneMaskFilter) for f in handler.filters):
            handler.addFilter(PhoneMaskFilter())
    return True


def check_env(env=None) -> list[tuple[str, str, str]]:
    """Devuelve [(nivel, variable, mensaje)] con nivel 'error' | 'aviso' | 'ok'. Nunca incluye valores secretos."""
    env = os.environ if env is None else env
    out: list[tuple[str, str, str]] = []

    def val(name):
        return (env.get(name) or "").strip()

    for name, why in REQUIRED:
        out.append(("ok", name, why) if val(name) else ("error", name, f"falta — {why}"))
    for name, why in RECOMMENDED:
        out.append(("ok", name, why) if val(name) else ("aviso", name, f"falta — {why}"))

    token = val("WHATSAPP_TOKEN")
    if token and (token.lower().startswith("bearer ") or " " in token or token != (env.get("WHATSAPP_TOKEN") or "")):
        out.append(("error", "WHATSAPP_TOKEN", "tiene espacios o el prefijo 'Bearer': pega solo el token"))
    for name in ("PHONE_NUMBER_ID", "WHATSAPP_BUSINESS_ACCOUNT_ID"):
        if val(name) and not val(name).isdigit():
            out.append(("error", name, "debe ser solo dígitos (es un ID de Meta, no el teléfono con +52)"))
    if val("PHONE_NUMBER_ID") and val("PHONE_NUMBER_ID") == re.sub(r"\D", "", val("BELEN_PHONE")):
        out.append(("error", "PHONE_NUMBER_ID", "parece un teléfono, no el ID del número de Meta"))
    version = val("META_GRAPH_API_VERSION")
    if version and not re.fullmatch(r"v\d{2}\.\d", version):
        out.append(("error", "META_GRAPH_API_VERSION", "formato esperado: v21.0"))

    for name in STAFF_PHONES:
        digits = re.sub(r"\D", "", val(name))
        if val(name) and not re.fullmatch(r"(52|1)\d{10}|521\d{10}", digits):
            out.append(("error", name, "número con lada de país, p. ej. 52 + 10 dígitos"))
        elif not val(name) and name != "JAHVE_PHONE":
            out.append(("aviso", name, "no definida: se usa el número por defecto del código"))
    for name in INT_VARS:
        if name in env and not val(name):
            out.append(("error", name, "está definida pero vacía: TEO no arrancaría (int('')); bórrala o pon un número"))
        elif val(name) and not re.fullmatch(r"\d+(\.\d+)?" if name in FLOAT_VARS else r"\d+", val(name)):
            out.append(("error", name, "debe ser un número" + ("" if name in FLOAT_VARS else " entero")))
    for item in filter(None, (x.strip() for x in val("TEO_TEST_NUMBERS").split(","))):
        if not re.fullmatch(r"(52|1)\d{10}|521\d{10}", re.sub(r"\D", "", item)):
            out.append(("error", "TEO_TEST_NUMBERS", "lista de números separados por coma (52 + 10 dígitos)"))
            break
    return out


def test_numbers(env=None) -> set[str]:
    """Números a los que tools/teo_whatsapp.py puede mandar pruebas sin confirmación extra:
    TEO_TEST_NUMBERS + números del equipo definidos en el entorno. Se comparan por los últimos 10 dígitos."""
    env = os.environ if env is None else env
    defaults = staff_default_phones()
    raw = [*(env.get("TEO_TEST_NUMBERS") or "").split(","),
           *((env.get(n) or defaults.get(n, "")) for n in STAFF_PHONES)]
    return {re.sub(r"\D", "", x)[-10:] for x in raw if len(re.sub(r"\D", "", x)) >= 10}


def staff_default_phones(root: Path | None = None) -> dict[str, str]:
    """Números por defecto del equipo tal como están en main.py (os.environ.get("X_PHONE", "")) or "52…").
    Lectura estática para no importar main.py (que carga IA, BD y loops)."""
    main_py = (root or Path(__file__).resolve().parent) / "main.py"
    if not main_py.exists():
        return {}
    text = main_py.read_text(encoding="utf-8", errors="ignore")
    return dict(re.findall(r"""os\.environ\.get\("([A-Z]+_PHONE)",\s*""\)\)\s*or\s*"(\d{10,13})\"""", text))


def summary_line(report) -> str:
    required_ok = sum(1 for lvl, name, _ in report if lvl == "ok" and name in dict(REQUIRED))
    errors = sum(1 for lvl, *_ in report if lvl == "error")
    warnings = sum(1 for lvl, *_ in report if lvl == "aviso")
    signature = "activa" if any(n == "WHATSAPP_APP_SECRET" and lvl == "ok" for lvl, n, _ in report) else "INACTIVA"
    state = "LISTO" if errors == 0 else "CON ERRORES"
    return (f"Canal WhatsApp {state}: requeridas {required_ok}/{len(REQUIRED)}, errores {errors}, "
            f"avisos {warnings}, firma de Meta {signature}.")


def log_startup_report(logger: logging.Logger, env=None) -> list:
    """Un resumen al arrancar + una línea por problema. Mismo efecto que los avisos previos, más claro."""
    report = check_env(env)
    has_errors = any(lvl == "error" for lvl, *_ in report)
    logger.log(logging.WARNING if has_errors else logging.INFO, summary_line(report))
    for lvl, name, msg in report:
        if lvl == "error":
            logger.warning("Config %s: %s", name, msg)
        elif lvl == "aviso" and name not in STAFF_PHONES:
            logger.info("Config %s: %s", name, msg)
    return report


_OUTBOUND: dict[str, str] = {}   # wamid -> resumen del mensaje enviado (para explicar fallos de entrega)
_OUTBOUND_MAX = 500


def describe_outbound(payload: dict) -> str:
    """'plantilla teo_x' o 'texto "⏰ Recordatorio (1/3): la cotiz…"' — sin teléfonos."""
    kind = payload.get("type") or "?"
    if kind == "template":
        return f"plantilla {(payload.get('template') or {}).get('name')}"
    body = ((payload.get("text") or {}).get("body") or "").replace("\n", " ")
    preview = mask_phones_in_text(body[:60]) + ("…" if len(body) > 60 else "")
    return f'texto "{preview}"' if kind == "text" else kind


def remember_outbound(wamid: str | None, payload: dict) -> None:
    if not wamid:
        return
    if len(_OUTBOUND) >= _OUTBOUND_MAX:
        _OUTBOUND.pop(next(iter(_OUTBOUND)))
    _OUTBOUND[wamid] = describe_outbound(payload)


def summarize_statuses(statuses: list) -> tuple[str, list[str]]:
    """Resume callbacks de estado para logs sin teléfonos: ('sent:1 delivered:2', [errores legibles])."""
    counts: dict[str, int] = {}
    errors = []
    for st in statuses or []:
        kind = st.get("status") or "?"
        counts[kind] = counts.get(kind, 0) + 1
        for err in st.get("errors") or []:
            origin = _OUTBOUND.get(st.get("id") or "")
            hint = " → fuera de la ventana de 24 h: requiere plantilla" if err.get("code") == 131047 else ""
            errors.append(f"{err.get('code')} {err.get('title') or err.get('message') or ''} "
                          f"(a {mask_phone(st.get('recipient_id'))})".strip()
                          + (f" · mensaje: {origin}" if origin else "") + hint)
    return " ".join(f"{k}:{v}" for k, v in sorted(counts.items())) or "sin estados", errors


def discover_templates(root: Path | None = None) -> dict[str, str]:
    """Plantillas que usa el código: {nombre_plantilla: archivo}. Lectura estática, sin importar módulos."""
    root = root or Path(__file__).resolve().parent
    found: dict[str, str] = {}
    for path in sorted(root.glob("*.py")):
        for name in _TEMPLATE_CONST.findall(path.read_text(encoding="utf-8", errors="ignore")):
            found.setdefault(name, path.name)
    return found
