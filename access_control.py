"""Control de acceso de TEO, tope de orientación previo a la compra y desbloqueo del plan post-compra.

Todo se decide ANTES de llamar a OpenRouter y sin el modelo (0 tokens):
- distribuidor: tiene ficha verificada (socio/distribuidor validado) o ID de empresario registrado → acceso
  normal. Si escribe un ID que aún no se valida, pasa como distribuidor no verificado (con el tope de
  campaña hasta que Ventas lo valide).
- campana: llegó desde un anuncio de Meta (`referral` del webhook) o con una frase/enlace disparador
  (variable CAMPAIGN_TRIGGERS). Atención con tope de MAX_MENSAJES_ORIENTACION hasta que compre.
- organico: cualquier otro → mensaje fijo de acceso exclusivo.
Quien ya compró o está en proceso (pedido o alta) conserva su atención. El staff nunca pasa por aquí.

El plan completo (suplementación, alimentación y entrenamiento) solo existe con `plan_desbloqueado`, que se
activa cuando Control confirma el pago de productos o de un combo.
"""
import logging
import os
import re
import unicodedata

import storage
from channel_config import mask_phone

logger = logging.getLogger("teo.acceso")

MAX_MENSAJES_ORIENTACION = int(os.environ.get("MAX_MENSAJES_ORIENTACION", "6"))
DEFAULT_CAMPAIGN_TRIGGERS = (
    "vi su anuncio", "vi el anuncio", "vi tu anuncio", "vengo del anuncio", "vengo de la campana",
    "vi la campana", "vi su publicidad", "vengo de facebook", "vengo de instagram", "vengo de tiktok",
)
# Palabras de dudas operativas de compra: no cuentan para el tope y siempre pasan.
OPERATIONAL_WORDS = (
    "precio", "cuanto cuesta", "cuanto es", "cuanto sale", "costo", "pagar", "pago", "transferencia", "deposito",
    "numero de cuenta", "datos bancarios", "clabe", "comprobante", "captura", "envio", "enviar", "paqueteria",
    "ubicacion", "direccion", "pedido", "comprar", "compro", "lo quiero", "la quiero", "me lo llevo", "ordenar",
    "turno", "factura", "empresario", "distribuidor", "socio", "inscrib", "mi id", "ya pague", "ya transferi",
)
ID_PATTERN = re.compile(r"\b(?:iam|i\.a\.m)[\s\-#]*\d{2,}\b|\bmi\s+id\b[^\d]{0,15}\w*\d{3,}", re.IGNORECASE)

ORGANIC_BLOCK_TEXT = (
    "¡Hola! 👋 Soy TEO, el asistente de I'AM. Mi atención es *exclusiva* para socios y distribuidores de I'AM y "
    "para personas que llegan desde nuestras *campañas oficiales* o con *invitación*.\n\n"
    "• Si ya eres socio o distribuidor, compárteme tu *ID de empresario I'AM*.\n"
    "• Si viste una de nuestras campañas, escríbeme desde el enlace del anuncio.\n"
    "• Si alguien te invitó, pídele su ID o su enlace y compártemelo aquí.\n\n"
    "En cuanto lo tenga, con gusto te atiendo. 🙌"
)
CAP_TEXT = (
    "Ya te compartí la orientación inicial 🙌 Tu *plan completo de suplementación, alimentación y entrenamiento* "
    "se habilita en cuanto realices tu compra (producto individual o combo).\n\n"
    "¿Avanzamos con tu pedido? Dime qué producto o combo eliges y te paso tu total con los datos de pago. Si ya "
    "pagaste, mándame la captura de tu comprobante y te doy seguimiento."
)
CALIBRATION_TEXT = (
    "🎉 ¡Tu compra está confirmada y tu *Plan de Suplementación, Alimentación y Entrenamiento* ya está "
    "desbloqueado!\n\nPara personalizarlo, cuéntame (en tus palabras, sin formato):\n"
    "1) Tu objetivo principal\n2) Tu peso y estatura aproximados\n3) A qué hora desayunas, comes y cenas\n"
    "4) A qué hora puedes entrenar, tu nivel (principiante, intermedio o avanzado) y si prefieres casa, gimnasio, "
    "calistenia, yoga o tai chi\n5) Alguna restricción, alergia o lesión que deba considerar"
)

_staff_check = None   # (phone) -> bool; main lo configura


def configure(is_staff) -> None:
    global _staff_check
    _staff_check = is_staff


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def campaign_triggers() -> list:
    extra = [t.strip() for t in re.split(r"[|\n;]", os.environ.get("CAMPAIGN_TRIGGERS", "")) if t.strip()]
    return [_norm(t) for t in (*DEFAULT_CAMPAIGN_TRIGGERS, *extra)]


def is_campaign_text(text: str):
    norm = _norm(text)
    return next((t for t in campaign_triggers() if t and t in norm), None)


def is_operational(text: str) -> bool:
    norm = _norm(text)
    return any(word in norm for word in OPERATIONAL_WORDS)


def looks_like_id(text: str) -> bool:
    return bool(ID_PATTERN.search(text or ""))


def _is_distributor(phone: str) -> bool:
    if storage.get_verified_profile(phone):
        return True
    customer = storage.get_customer(phone) or {}
    return bool(customer.get("empresario_id") or customer.get("member_since"))


def _describe_updates(updates: dict) -> str:
    """Para logs: solo las claves que cambiaron. De campana_ref (texto del mensaje o anuncio) solo su largo."""
    parts = []
    for key in sorted(updates):
        if key == "campana_ref":
            parts.append(f"campana_ref({len(str(updates[key] or ''))} car.)")
        else:
            parts.append(key)
    return ", ".join(parts)


def refresh(phone: str, text: str = "", referral: dict = None) -> dict:
    """Actualiza origen, verificación y estatus de compra del contacto y devuelve su estado."""
    state = storage.get_access_state(phone)
    updates = {}
    verified = _is_distributor(phone)
    if verified:
        if state["origen"] != "distribuidor" or not state.get("es_distribuidor_verificado"):
            updates.update(origen="distribuidor", es_distribuidor_verificado=True)
    elif state["origen"] != "distribuidor":
        trigger = "anuncio de Meta" if referral else is_campaign_text(text)
        if trigger and state["origen"] != "campana":
            ref = (referral or {}).get("source_url") or (referral or {}).get("headline") or trigger
            updates.update(origen="campana", campana_ref=str(ref)[:200])
        elif looks_like_id(text):
            updates.update(origen="distribuidor", es_distribuidor_verificado=False)
    if storage.has_paid_order(phone) and state.get("estatus_compra") != "pagado":
        # Clientes que ya compraron antes de este cambio: su plan queda desbloqueado.
        updates.update(estatus_compra="pagado", plan_desbloqueado=True)
    if updates:
        storage.update_access(phone, **updates)
        logger.info("Acceso de %s actualizado: %s", mask_phone(phone), _describe_updates(updates))
        state = storage.get_access_state(phone)
    return state


def check(phone: str, text: str, referral: dict = None) -> dict:
    """Decide antes del modelo. Devuelve {"allow": bool, "reply": str|None, "reason": str}."""
    if _staff_check and _staff_check(phone):
        return {"allow": True, "reply": None, "reason": "staff"}
    state = refresh(phone, text, referral)
    if state.get("es_distribuidor_verificado"):
        return {"allow": True, "reply": None, "reason": "distribuidor"}
    if state.get("estatus_compra") == "pagado":
        return {"allow": True, "reply": None, "reason": "pagado"}
    in_process = storage.has_purchase_relationship(phone)
    if state["origen"] == "organico" and not in_process:
        logger.info("Contacto orgánico sin acceso: %s (respuesta fija, 0 tokens).", mask_phone(phone))
        return {"allow": False, "reply": ORGANIC_BLOCK_TEXT, "reason": "organico"}
    # Campaña, distribuidor sin validar o cliente en proceso de compra: tope de orientación.
    if storage.get_active_order(phone):
        if not state.get("tope_alcanzado"):
            storage.update_access(phone, tope_alcanzado=True)       # ya pasó a fase de cierre
        return {"allow": True, "reply": None, "reason": "pedido_en_curso"}
    if is_operational(text):
        return {"allow": True, "reply": None, "reason": "operativo"}
    if state.get("tope_alcanzado") or state.get("mensajes_orientacion", 0) >= MAX_MENSAJES_ORIENTACION:
        if not state.get("tope_alcanzado"):
            storage.update_access(phone, tope_alcanzado=True)
        logger.info("Tope de orientación alcanzado por %s (respuesta fija, 0 tokens).", mask_phone(phone))
        return {"allow": False, "reply": CAP_TEXT, "reason": "tope"}
    count = storage.increment_orientation(phone)
    if count >= MAX_MENSAJES_ORIENTACION:
        storage.update_access(phone, tope_alcanzado=True)
    return {"allow": True, "reply": None, "reason": f"orientacion {count}/{MAX_MENSAJES_ORIENTACION}"}


# ---------------------------------------------------------------------------
# Compra y plan
# ---------------------------------------------------------------------------

def on_proof_sent(phone: str) -> None:
    if storage.get_access_state(phone).get("estatus_compra") != "pagado":
        storage.update_access(phone, estatus_compra="comprobante_enviado")


def on_payment_confirmed(phone: str, product: str = None) -> bool:
    """Pago de productos/combo confirmado. Devuelve True si el plan se desbloqueó por primera vez."""
    state = storage.get_access_state(phone)
    first_time = not state.get("plan_desbloqueado")
    storage.update_access(phone, estatus_compra="pagado", plan_desbloqueado=True, tope_alcanzado=False)
    if product:
        storage.merge_plan_data(phone, {"combo_adquirido": product})
    logger.info("Plan desbloqueado para %s (%s).", mask_phone(phone), product or "producto")
    return first_time


def plan_unlocked(phone: str) -> bool:
    if _staff_check and _staff_check(phone):
        return True
    return bool(refresh(phone).get("plan_desbloqueado"))


def stage_note(phone: str):
    """Nota para el modelo según la fase del contacto (no se le menciona al cliente)."""
    state = storage.get_access_state(phone)
    data = state.get("datos_plan") or {}
    if state.get("plan_desbloqueado"):
        if data.get("plan_entregado"):
            return None
        known = ", ".join(f"{k}: {v}" for k, v in data.items() if k != "plan_entregado") or "ninguno aún"
        return ("PLAN DESBLOQUEADO (compra confirmada): toca entregarle su Plan de Suplementación, Alimentación y "
                "Entrenamiento. Si aún faltan datos de calibración (objetivo, peso/estatura aproximados, horarios de "
                "comida, hora/nivel/tipo de entrenamiento, restricciones), pídeselos de forma conversacional y "
                f"guárdalos con `guardar_datos_calibracion`. Datos ya guardados: {known}. Con los datos completos, arma "
                "su plan con `guardar_plan_semanal`. Explica lo que contiene cada producto y su horario, sin "
                "atribuirle efectos sobre la salud ni hacer diagnósticos.")
    if state.get("es_distribuidor_verificado"):
        return None
    if state.get("tope_alcanzado"):
        return ("YA RECIBIÓ SU ORIENTACIÓN INICIAL (tope alcanzado): no des más asesoría abierta, rutinas, dietas ni "
                "planes. Resuelve solo dudas de compra (precios, pago, comprobante, envío, turno) y llévalo a elegir "
                "su producto o combo. Su plan completo se habilita después de su compra confirmada.")
    used = state.get("mensajes_orientacion", 0)
    return (f"PROSPECTO SIN COMPRA ({used}/{MAX_MENSAJES_ORIENTACION} mensajes de orientación): da orientación breve y "
            "valiosa sobre lo que contiene el producto o combo que le interesa, pero NO armes su plan completo ni su "
            "calendario (se habilitan después de comprar). Invítalo con calidez a avanzar con su pedido.")
