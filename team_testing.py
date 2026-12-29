"""Ciclo de pruebas del equipo interno (paso a paso) y sugerencias para Jahvé.

1. Cuando TODOS los integrantes del equipo de pruebas (`EQUIPO_PRUEBAS`, por defecto Armando, Belén, Jacob, Araceli,
   Benjamín, Yeni y Rubén) ya hablaron con TEO (ya se les dio su guía de funciones), a cada uno se le activa una
   guía de pruebas ESTRICTAMENTE SECUENCIAL de su rol: TEO manda solo el Paso 1 y espera
   (`esperando_confirmacion_paso`). Cuando el integrante escribe "listo", "hecho", "siguiente", "ya quedó" o
   "paso N" (el siguiente), TEO manda únicamente el paso siguiente (`paso_prueba_actual`), hasta terminar.
   A quien escribió en las últimas 24 h el Paso 1 le llega en ese momento; a los demás, con su siguiente mensaje
   (WhatsApp no deja mandar texto libre fuera de esa ventana).
2. Si en medio de un paso hace una pregunta o una prueba real, se atiende normal y TEO le recuerda en qué paso va
   (como mucho cada 30 min, para no estorbar).
3. En cualquier momento puede anotar ideas con "anota para Jahvé: …" (se guardan con autor, fecha y el paso en que
   iba; estado `pendiente_revision_jahve`) sin mover el paso. Jahvé NO tiene número: pasa en persona a preguntar
   por ellas, así que cualquier integrante puede mostrárselas ("sugerencias pendientes", todas con su autor, o
   "sugerencias en excel") y marcarlas con "revisada <número>" al platicarlas. "mis sugerencias" muestra las propias.
   `JAHVE_PHONE` es opcional por si algún día tiene número.
4. Reinicio desde cero: "reiniciar mis pruebas" (un integrante) o "reiniciar pruebas del equipo" /
   "reiniciar pruebas de <nombre>" (cualquier integrante, para todos o para alguien) vuelven al paso 0 y, si ya
   habló todo el equipo, arrancan otra vez en el Paso 1.
Regla de oro: nunca se manda más de UN paso por turno, y cada paso va en mensajes cortos. Nada de esto usa el modelo.
"""
import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone

import storage

logger = logging.getLogger("teo.pruebas")

DEFAULT_ROSTER = ("Armando", "Belén", "Jacob", "Ara", "Benjamín", "Yeni", "Rubén")
WINDOW_HOURS = 24
REMINDER_EVERY = timedelta(minutes=30)

_members = {}      # últimos 10 dígitos -> (nombre, rol)
_phones = {}       # últimos 10 dígitos -> teléfono configurado (para escribirle)
_jahve_last10 = ""
_send_document = None  # async (http, to, data, filename, caption) -> bool
_last_reminder = {}  # últimos 10 dígitos -> datetime del último recordatorio de paso

JAHVE_TIP = ("💡 Si se te ocurre una mejora o función nueva, escribe *anota para Jahvé:* y tu idea (no cambia tu "
             "paso). EJEMPLO: \"anota para Jahvé: que la cotización muestre el peso\".")

# (título, instrucciones) por paso, en orden.
TEST_STEPS = {
    "logistica": [
        ("Cotización de envío solo para ti",
         "Que un número de prueba pida un producto y mande su ubicación en CDMX. Verifica que la cotización te llegue "
         "SOLO a ti, con el nombre del cliente y su número de pedido (sin su teléfono). Apruébala con el número de pedido del aviso (EJEMPLO: "
         "\"aprobado #12\" o \"aprobado #12, precio final $350\") y manda la aprobación otra vez: la segunda debe decirte que ya no está "
         "pendiente (vale la primera respuesta)."),
        ("Envío foráneo con FedEx y Estafeta",
         "Repite con una dirección de otro estado: TEO pide la dirección completa de quien recibe, la cotización te "
         "llega marcada como FORÁNEA con solo FedEx/Estafeta; apruébala y verifica que al elegir paquetería el "
         "cliente vea el total producto + envío y a ti te llegue el aviso con ese total."),
        ("Precios históricos de envío",
         "Registra un precio (EJEMPLO: \"el Uber a Pantitlán sale en $120\" o \"Estafeta Express a Nuevo León sale en $260\"), "
         "consúltalo con el nombre del cliente o su número de pedido (EJEMPLO: \"aprendizaje de envíos de Marta\") y revisa que la siguiente cotización de esa zona muestre la "
         "referencia histórica."),
    ],
    "ventas": [
        ("Foto de remisión",
         "Mándame la foto de una remisión con el nombre del cliente en el pie (EJEMPLO: \"remisión de Marta\"; un cliente de prueba con pago confirmado) y "
         "verifica que le llegue al cliente y a Araceli. Prueba también sin pie y elige el cliente de la lista."),
        ("Consulta de puntos de un distribuidor",
         "Desde un número de distribuidor de prueba pregunta \"¿cuántos puntos tengo?\": debe quedar en espera y a ti "
         "llegarte la consulta. Responde con sus puntos (EJEMPLO: \"puntos: 1,250\") y verifica que le llegue tal cual al distribuidor."),
        ("Ver conversaciones y editar mensajes",
         "Pide la lista, abre una y corrige el último mensaje de TEO (EJEMPLO: \"conversaciones recientes\", \"ver conversación 1\", \"corrige el último mensaje a Marta: <texto>\"); "
         "prueba una corrección corta y una larga (más de 1,500 caracteres) para ver que llegue completa en partes. "
         "Cierra con \"ver ediciones\"."),
    ],
    "marketing": [
        ("Ver conversaciones con imágenes y automáticos",
         "Abre la conversación de un cliente que haya mandado fotos o comprobante (EJEMPLO: \"conversaciones recientes\" y luego \"ver conversación 1\"): "
         "deben salir imágenes, ubicaciones y mensajes automáticos (opciones de envío, turnos)."),
        ("Editar un mensaje (corto y largo)",
         "Corrige el último mensaje de TEO (EJEMPLO: \"corrige el último mensaje a Marta: <texto>\") con un texto corto y luego uno de más de 1,500 caracteres: debe "
         "llegar completo en partes ordenadas. Revisa con \"ver ediciones\"."),
        ("Consultas sin límite",
         "Escribe *mi plan* y hazme más de 10 preguntas seguidas: no debe haber tope ni mensajes de cierre. Vuelve con "
         "*modo staff*."),
    ],
    "control_comisiones": [
        ("Autorizar y rechazar pagos",
         "Con comprobantes de prueba, autoriza uno con el número de pedido del aviso y rechaza "
         "otro con motivo (EJEMPLO: \"confirmado #12\" y \"rechazado #13, monto incorrecto\")."),
        ("Recepción de remisiones",
         "Pídele a Belén que mande una remisión: debe llegarte la foto con el cliente y el producto."),
        ("Consultas sin límite",
         "Escribe *mi plan* y hazme varias preguntas libres (no hay límite); vuelve con *modo staff*. En el corte del 14 "
         "revisarás el Excel de comisiones como siempre."),
    ],
    "control": [
        ("Modo mi plan y compra de cliente con envío",
         "• Escribe *mi plan* para hablar conmigo como cliente.\n"
         "• Pide un producto (EJEMPLO: \"quiero el Combo Biological Code\") y mándame tu ubicación con el clip 📎 (o una dirección de "
         "otro estado para probar un envío foráneo).\n"
         "• Avísale a Armando que es una prueba para que apruebe la cotización; elige tu paquetería y revisa el total "
         "(producto + envío) y los datos de pago.\n"
         "• Manda una captura de prueba como comprobante (después la rechazas desde *modo staff* con su número de pedido; EJEMPLO: \"rechazado #12, "
         "prueba\")."),
        ("Registrarte y operar como distribuidor",
         "• Sigue en *mi plan* y escribe tu ID y el producto (EJEMPLO: \"ya soy distribuidor, mi ID es IAM-PRUEBA-1 y quiero el Combo Biological Code\").\n"
         "• Avísale a Belén que es prueba para que lo valide con su %; te debe llegar tu precio con descuento.\n"
         "• Ya validado, pregunta por otro producto (EJEMPLO: \"¿cuánto me queda el Protocolo Sobrepeso?\"): el descuento debe aplicarse solo, sin "
         "pedirte el ID otra vez.\n"
         "• Para cerrar, desde *modo staff* rechaza ese pedido de prueba (EJEMPLO: \"rechazado #12, prueba\"): TEO no deja abrir "
         "una inscripción con un pedido en curso, para no mezclar pagos."),
        ("Registrar a un nuevo distribuidor",
         "• En *mi plan* pide inscribir a un socio con tu ID (EJEMPLO: \"quiero inscribir a un nuevo socio, mi ID es IAM-PRUEBA-1\").\n"
         "• Revisa que te llegue en mensajes cortos y en este orden: 1) beneficios (Combo Biological Code gratis y el descuento), "
         "2) precio, 3) datos de pago y 4) la petición de la captura de pantalla.\n"
         "• Dame el nombre y WhatsApp de un invitado de prueba (que no sea del equipo)."),
        ("Cierre de tu circuito",
         "• Escribe *modo staff* para volver a tu modo normal.\n"
         "• Piensa qué se sintió raro, lento o confuso en los 3 pasos y anótalo para Jahvé."),
    ],
    "cedis": [
        ("Altas de socios",
         "Con un aspirante de prueba, aprueba con su ID de empresario y %, y en otro pide nuevas fotos."),
        ("Inventario",
         "Reporta un inventario (EJEMPLO: \"Power Milk 40 piezas\") y revisa que llegue el aviso."),
        ("Consultas sin límite",
         "Escribe *mi plan* y hazme varias preguntas libres; vuelve con *modo staff*."),
    ],
    "capacitacion": [
        ("Consultas sin límite",
         "Hazme más de 10 preguntas seguidas sobre productos y protocolos: no debe haber tope ni mensajes de cierre."),
        ("Explicación para capacitar",
         "Pídeme cómo explicarle un protocolo a un distribuidor nuevo y dime si el tono sirve para capacitar."),
    ],
    "direccion": [
        ("Casos clínicos",
         "Cuando te llegue un caso, responde con el nombre del cliente y tu recomendación técnica."),
        ("Consultas sin límite",
         "Escribe *mi plan* y hazme preguntas libres; vuelve con *modo staff*."),
    ],
}
_GENERIC_STEPS = [("Consultas sin límite", "Hazme preguntas libres sobre productos y clientes; no hay límite.")]

_ADD = re.compile(r"^\s*(?:anota(?:me)?|apunta|sugerencia|sugiero|idea|nota|tengo una (?:sugerencia|idea))"
                  r"(?:\s+(?:una\s+)?(?:sugerencia|idea|nota))?\s+(?:para|a)\s+(?:jahve|jahvee|jave|jahe|javhe)"
                  r"\b\s*[:,\-–]?\s*(?P<text>.*)$", re.S)
_ADVANCE = re.compile(r"^(?:ok[\s,]*|va[\s,]*)?(?:listo|lista|hecho|siguiente(?: paso)?|ya quedo|ya esta|ya lo probe|"
                      r"ya probe|probado|termine(?: el paso)?|paso (?P<n>\d+))[\s!.👍✅🙌]*$")
_REPEAT = re.compile(r"^(?:repite|repetir|otra vez)(?: el)? paso|^(?:en que paso voy|paso actual|mi paso)[\s?¿!.]*$")


def configure(members: dict, jahve_phone: str = None, send_document=None) -> None:
    """members: {teléfono: (nombre, rol)} (los mismos que la guía de funciones)."""
    global _members, _phones, _jahve_last10, _send_document
    _send_document = send_document
    _members = {re.sub(r"\D", "", p)[-10:]: v for p, v in members.items() if p}
    _phones = {re.sub(r"\D", "", p)[-10:]: re.sub(r"\D", "", p) for p in members if p}
    _jahve_last10 = re.sub(r"\D", "", jahve_phone or "")[-10:]


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def _last10(phone) -> str:
    return re.sub(r"\D", "", phone or "")[-10:]


def _display(name: str) -> str:
    return {"Ara": "Araceli"}.get(name, name)


def _phone_for(digits: str) -> str:
    return _phones.get(digits) or f"52{digits}"


def roster() -> dict:
    """Integrantes del ciclo de pruebas: {últimos 10 dígitos: (nombre, rol)}."""
    raw = os.environ.get("EQUIPO_PRUEBAS", "")
    names = [n.strip() for n in re.split(r"[,|;]", raw) if n.strip()] or list(DEFAULT_ROSTER)
    wanted = {_norm(n) for n in names}
    return {d: v for d, v in _members.items() if _norm(v[0]) in wanted or _norm(v[1]) in wanted}


def steps_for(phone: str) -> list:
    return TEST_STEPS.get(_members.get(_last10(phone), (None, None))[1], _GENERIC_STEPS)


def team_status() -> dict:
    """Estado global: quién ya habló con TEO, en qué paso va cada quien y quién terminó."""
    members = roster()
    contacted, missing, progress = [], [], {}
    rows = {}
    for digits, (name, _role) in members.items():
        row = storage.get_staff_onboarding(digits)
        rows[name] = row
        (contacted if row.get("funciones_explicadas") else missing).append(name)
        if row.get("equipo_pruebas_activo"):
            total = len(steps_for(digits))
            progress[name] = ("terminó" if row.get("equipo_pruebas_completadas")
                              else f"paso {row.get('paso_prueba_actual') or 0} de {total}")
    return {
        "todos_contactaron": bool(members) and not missing,
        "contactaron": contacted, "faltan": missing, "avance": progress,
        "guia_enviada": [n for n, r in rows.items() if r.get("equipo_pruebas_guia_enviada")],
        "terminaron": [n for n, r in rows.items() if r.get("equipo_pruebas_completadas")],
    }


def all_team_contacted() -> bool:
    return team_status()["todos_contactaron"]


def step_messages(phone: str, step: int, intro: bool = False) -> list:
    """UN solo paso, repartido en mensajes cortos: (presentación), el paso y cómo avanzar."""
    steps = steps_for(phone)
    title, body = steps[step - 1]
    name = _members.get(_last10(phone), ("", ""))[0]
    messages = []
    if intro:
        messages.append(f"🧪 ¡{name or 'Hola'}, ya todo el equipo habló conmigo! Antes de dar por blindada la operación "
                        f"vamos a probar tu parte *paso a paso*: son {len(steps)} pasos y te mando uno a la vez.")
    messages.append(f"*Paso {step} de {len(steps)} — {title}*\n{body}")
    nxt = (f"Cuando lo hayas probado escribe *listo* y te mando el Paso {step + 1}." if step < len(steps)
           else "Es el último: cuando lo hayas probado escribe *listo* para cerrar tus pruebas.")
    messages.append(f"{nxt}\n{JAHVE_TIP}")
    return messages


def step_text(phone: str, step: int, intro: bool = False) -> str:
    return "\n\n".join(step_messages(phone, step, intro))


async def _send_all(http_client, phone: str, messages: list, send) -> None:
    for text in messages:
        await send(http_client, phone, text)


async def after_staff_contact(http_client, phone: str, send) -> None:
    """Después de cada mensaje del equipo: si ya hablaron todos, activa la guía secuencial (Paso 1) de quien
    escribe y de quien esté dentro de la ventana de 24 h. Nunca manda más de un paso."""
    members = roster()
    if _last10(phone) not in members or not all_team_contacted():
        return
    for digits in members:
        if storage.get_staff_onboarding(digits).get("equipo_pruebas_activo"):
            continue
        hours = storage.hours_since_inbound(digits)
        if digits != _last10(phone) and (hours is None or hours >= WINDOW_HOURS):
            continue                                     # le llega con su siguiente mensaje
        target = phone if digits == _last10(phone) else _phone_for(digits)
        await _start(http_client, digits, target, send)


async def _start(http_client, digits: str, target: str, send) -> None:
    await _send_all(http_client, target, step_messages(digits, 1, intro=True), send)
    storage.start_team_tests(digits)
    _last_reminder[digits] = datetime.now(timezone.utc)
    logger.info("Pruebas paso a paso activadas para %s (Paso 1).", _members.get(digits, ("?",))[0])


async def reset_tests(http_client, send, digits: str = None) -> list:
    """Vuelve al paso 0 a un integrante (o a todo el equipo) y, si ya habló todo el equipo, arranca el Paso 1 a quien
    esté dentro de la ventana de 24 h (los demás lo reciben con su siguiente mensaje). Devuelve a quién se reinició."""
    members = roster()
    targets = [digits] if digits else list(members)
    for d in targets:
        storage.reset_team_tests(d)
        _last_reminder.pop(d, None)
    if all_team_contacted():
        for d in targets:
            hours = storage.hours_since_inbound(d)
            if hours is not None and hours < WINDOW_HOURS:
                await _start(http_client, d, _phone_for(d), send)
    return [members[d][0] for d in targets if d in members]


def pending_reminder(phone: str, text: str):
    """Recordatorio del paso en curso para después de atender una pregunta o prueba real (máx. cada 30 min)."""
    digits = _last10(phone)
    if digits not in roster():
        return None
    row = storage.get_staff_onboarding(digits)
    if not row.get("equipo_pruebas_activo") or row.get("equipo_pruebas_completadas") \
            or not row.get("esperando_confirmacion_paso"):
        return None
    norm = _norm(text).strip()
    if _ADVANCE.match(norm) or _ADD.match(norm) or _REPEAT.search(norm):
        return None
    now = datetime.now(timezone.utc)
    if now - _last_reminder.get(digits, datetime.min.replace(tzinfo=timezone.utc)) < REMINDER_EVERY:
        return None
    _last_reminder[digits] = now
    step, total = row.get("paso_prueba_actual") or 1, len(steps_for(digits))
    title = steps_for(digits)[step - 1][0]
    action = f"te mando el Paso {step + 1}" if step < total else "cerramos tus pruebas"
    return f"📍 Sigues en el *Paso {step} de {total} — {title}*. Cuando termines de probarlo escribe *listo* y {action}."


async def _advance(http_client, phone: str, digits: str, row: dict, norm: str, send) -> bool:
    steps = steps_for(digits)
    current = row.get("paso_prueba_actual") or 1
    match = _ADVANCE.match(norm)
    requested = int(match.group("n")) if match and match.group("n") else None
    if requested is not None and requested != current + 1:
        if requested == current:
            await _send_all(http_client, phone, step_messages(digits, current), send)
        else:
            await send(http_client, phone, f"Vamos en orden 🙂 Vas en el *Paso {current} de {len(steps)}*. Cuando lo "
                                           f"termines escribe *listo* y te mando el Paso {current + 1}.")
        return True
    if current >= len(steps):
        storage.complete_team_tests(digits)
        own = storage.list_jahve_suggestions(phone=phone)
        await send(http_client, phone, f"🙌 ¡Listo, terminaste tus {len(steps)} pasos de prueba! Quedan registradas"
                                       f"{f' junto con tus {len(own)} sugerencia(s) para Jahvé' if own else ''}. "
                                       f"Si se te ocurre algo más, sigue escribiendo *anota para Jahvé: …*.")
        return True
    storage.set_team_test_step(digits, current + 1)
    _last_reminder[digits] = datetime.now(timezone.utc)
    await _send_all(http_client, phone, step_messages(digits, current + 1), send)
    return True


async def handle_command(http_client, phone: str, text: str, send) -> bool:
    """Avance de pasos, sugerencias para Jahvé y consultas. Devuelve True si el mensaje quedó atendido."""
    digits = _last10(phone)
    is_member = digits in _members
    is_jahve = bool(_jahve_last10) and digits == _jahve_last10
    if not (is_member or is_jahve):
        return False
    norm = _norm(text).strip()
    row = storage.get_staff_onboarding(digits) if is_member else {}
    testing = bool(row.get("equipo_pruebas_activo")) and not row.get("equipo_pruebas_completadas")

    match = _ADD.match(norm)
    if match and is_member:
        original = text.strip()
        idea = original[len(original) - len(match.group("text")):].strip() if match.group("text") else ""
        if len(idea) < 3:
            await send(http_client, phone, "¿Qué quieres que le anote a Jahvé? Escríbelo después de los dos puntos, "
                                           "EJEMPLO: \"anota para Jahvé: que las remisiones lleguen también por correo\".")
            return True
        name = _display(_members[digits][0])
        step = row.get("paso_prueba_actual") if testing else None
        note_id = storage.add_jahve_suggestion(name, phone, idea, step)
        where = (f"\n\n📍 Sigues en el Paso {step} de {len(steps_for(digits))}; escribe *listo* cuando lo termines."
                 if testing else "\n\nEscribe *mis sugerencias* para ver todo lo que llevas.")
        await send(http_client, phone, f"📝 Anotado (#{note_id}) para que lo platiques en persona con Jahvé:\n«{idea}»{where}")
        return True
    if testing and row.get("esperando_confirmacion_paso") and (_ADVANCE.match(norm) or norm in
                                                                ("pruebas terminadas", "termine mis pruebas")):
        if norm in ("pruebas terminadas", "termine mis pruebas") and \
                (row.get("paso_prueba_actual") or 1) < len(steps_for(digits)):
            left = len(steps_for(digits)) - (row.get("paso_prueba_actual") or 1)
            await send(http_client, phone, f"Te {'falta' if left == 1 else 'faltan'} {left} paso(s). Termina el Paso "
                                           f"{row.get('paso_prueba_actual') or 1} y escribe *listo* para seguir.")
            return True
        return await _advance(http_client, phone, digits, row, norm, send)
    if testing and _REPEAT.search(norm):
        await _send_all(http_client, phone, step_messages(digits, row.get("paso_prueba_actual") or 1), send)
        return True
    if norm in ("reiniciar mis pruebas", "empezar mis pruebas desde cero", "reinicia mis pruebas") and is_member:
        await send(http_client, phone, "🔄 Listo, tus pruebas quedaron en cero.")
        await reset_tests(http_client, send, digits)
        if not all_team_contacted():
            await send(http_client, phone, "Empiezas en el Paso 1 en cuanto todo el equipo haya hablado conmigo.")
        elif not storage.get_staff_onboarding(digits).get("equipo_pruebas_activo"):
            await _start(http_client, digits, phone, send)
        return True
    team_reset = re.fullmatch(r"reinicia(?:r)? (?:las )?pruebas (?:del equipo|de todos|de (?P<who>[a-z ]+))", norm)
    if team_reset and (is_member or is_jahve):
        who = (team_reset.group("who") or "").strip()
        if who:
            match_d = next((d for d, (n, _r) in roster().items() if _norm(n) == who or _norm(_display(n)) == who), None)
            if not match_d:
                await send(http_client, phone, f"No encontré a '{who}' en el equipo de pruebas.")
                return True
            names = await reset_tests(http_client, send, match_d)
        else:
            names = await reset_tests(http_client, send)
        await send(http_client, phone, f"🔄 Pruebas reiniciadas desde cero para: {', '.join(map(_display, names))}. "
                                       f"Cada quien arranca en el Paso 1 (uno a la vez).")
        return True
    if norm in ("mis sugerencias", "mis notas", "mis ideas") and is_member:
        await send(http_client, phone, _format(storage.list_jahve_suggestions(phone=phone), "Tus sugerencias para Jahvé",
                                               own=True))
        return True
    if norm in ("sugerencias pendientes", "ver sugerencias", "sugerencias para jahve", "todas las sugerencias",
                "sugerencias del equipo"):
        # Jahvé no tiene número: pasa en persona y cualquiera del equipo le muestra la lista completa.
        await send(http_client, phone, _format(storage.list_jahve_suggestions(status="pendiente_revision_jahve"),
                                               "Sugerencias pendientes del equipo para Jahvé"))
        return True
    if norm in ("sugerencias en excel", "exportar sugerencias", "excel de sugerencias"):
        notes = storage.list_jahve_suggestions(limit=500)
        if not notes:
            await send(http_client, phone, "Todavía no hay sugerencias anotadas para Jahvé.")
        elif _send_document is None or not await _send_document(http_client, phone, suggestions_xlsx(notes),
                                                                 "sugerencias_para_jahve.xlsx",
                                                                 f"📝 {len(notes)} sugerencia(s) para Jahvé"):
            await send(http_client, phone, "No pude generar el Excel ahora; te dejo la lista:\n\n"
                       + _format(notes, "Sugerencias para Jahvé"))
        return True
    reviewed = re.fullmatch(r"(?:revisada|revisado|vista|platicada)\s*#?\s*(\d+)", norm)
    if reviewed and (is_jahve or is_member):
        ok = storage.mark_jahve_suggestion_reviewed(int(reviewed.group(1)))
        await send(http_client, phone, f"✅ Sugerencia #{reviewed.group(1)} marcada como revisada." if ok
                   else f"No encontré la sugerencia #{reviewed.group(1)}.")
        return True
    if norm in ("estado de pruebas", "estado del equipo") and (is_jahve or is_member):
        st = team_status()
        progress = "\n".join(f"• {_display(n)}: {p}" for n, p in st["avance"].items()) or "• (aún no inicia)"
        await send(http_client, phone,
                   f"🧪 *Pruebas del equipo*\nYa hablaron con TEO: {', '.join(map(_display, st['contactaron'])) or '—'}\n"
                   f"Faltan: {', '.join(map(_display, st['faltan'])) or 'nadie'}\nAvance:\n{progress}")
        return True
    return False


def suggestions_xlsx(notes: list) -> bytes:
    """Excel con todas las sugerencias (para imprimirlas o revisarlas con Jahvé en persona)."""
    from io import BytesIO
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Sugerencias"
    ws.append(["#", "Miembro", "Paso de prueba", "Sugerencia", "Fecha", "Estado"])
    for n in notes:
        ws.append([n["id"], n["miembro"], n.get("paso_prueba"), n["texto"], n["creado_en"],
                   "pendiente" if n["estado"] == "pendiente_revision_jahve" else "revisada"])
    ws.column_dimensions["D"].width = 80
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _format(notes: list, title: str, own: bool = False) -> str:
    if not notes:
        return f"{title}: todavía no hay ninguna." + ("" if not own else " Escribe *anota para Jahvé: <tu idea>*.")
    lines = [f"📝 *{title}* ({len(notes)})"]
    for n in notes:
        status = "pendiente" if n["estado"] == "pendiente_revision_jahve" else "revisada"
        who = "" if own else f"{n['miembro']}: "
        step = f", paso {n['paso_prueba']}" if n.get("paso_prueba") else ""
        lines.append(f"#{n['id']} {who}{n['texto']} _({n['creado_en'][:10]}{step}, {status})_")
    return "\n".join(lines)
