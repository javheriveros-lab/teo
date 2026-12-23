"""Explicación de funciones para el equipo interno.

La primera vez que alguien del equipo le escribe a TEO (o si ya le había escrito pero nunca se le explicaron
sus funciones), TEO le manda una guía breve de lo que puede hacer según su rol y lo marca como explicado
(`staff_onboarding.funciones_explicadas`). Después solo se repite si lo pide ("mis funciones", "¿qué hago
aquí?"). Si el primer mensaje trae además una orden concreta, la guía va primero y la orden se atiende
enseguida con normalidad. No usa el modelo (0 tokens).
"""
import re
import unicodedata

import storage

_members = {}   # últimos 10 dígitos -> (nombre, rol)

COMMON_FOOTER = (
    "⏰ *Horario:* escribe *modo comida* para pausar tus avisos 90 min, *ya regresé* para recibir lo pendiente y "
    "*pendientes* para ver qué tienes en espera.\n"
    "💬 *mi plan*: platicas conmigo como distribuidor (tus dudas personales, sin límite); *modo staff* para volver.\n"
    "❓ Escribe *mis funciones* cuando quieras ver esto otra vez."
)

ROLE_GUIDES = {
    "ventas": ("Ventas", [
        "🤝 *Socio comercial:* platica conmigo de ventas cuando quieras; lun–vie a las 9:00 te llega tu cápsula y "
        "te ayudo con planes, objeciones y seguimiento.",
        "🪪 *IDs de distribuidor:* te consulto cada ID nuevo; respóndeme si está activo, su % y si aplica a todo. "
        "EJEMPLO: \"IAM-123 activo, 25%, todo\".",
        "🆕 *Altas de socios:* aprueba con su ID de empresario y %, pide nuevas fotos o rechaza; avísame cuando "
        "una inscripción quede lista.",
        "💸 *Comisiones:* fija el % de cada líder. EJEMPLO: \"comisión de Laura 10%\".",
        "🧮 *Consultas de comisiones:* las comisiones las calcula el equipo interno (yo nunca doy cifras). Cuando un "
        "distribuidor pregunte por las suyas te aviso; respóndeme con el dato correcto y se lo envío tal cual. "
        "EJEMPLO: \"comisiones: $1,250 del corte del 14\" (si hay varias: \"comisiones de Marta: $1,250\").",
        "📄 *Remisiones:* mándame la foto de la remisión con el nombre del cliente en el pie y se la reenvío al "
        "cliente y a Araceli. EJEMPLO de pie: \"remisión de Marta López\".",
        "🔢 *Puntos de distribuidores:* cuando un distribuidor pregunte por sus puntos te aviso; respóndeme con sus "
        "puntos y se los envío. EJEMPLO: \"puntos: 1,250\" (si hay varios pendientes: \"puntos de Marta: 1,250\").",
        "🚚 Las cotizaciones de envío ahora las atiende solo Armando.",
        "👀 *Conversaciones:* pide la lista, abre una por su número en la lista o por nombre, corrige el último "
        "mensaje de TEO y revisa las ediciones. EJEMPLO: \"conversaciones recientes\", \"ver conversación 2\", "
        "\"corrige el último mensaje a Marta: <texto nuevo>\", \"ver ediciones\".",
    ]),
    "logistica": ("Logística", [
        "📍 *Cotizaciones de envío y pedidos fuera de rango* (solo te llegan a ti, con el nombre del cliente y su "
        "número de pedido): apruébala con el número de pedido del aviso, con precio final si lo ajustas, o recházala "
        "con el motivo. EJEMPLO: \"aprobado #12\" o \"aprobado #12, precio final $350\".",
        "🚕 *Métodos no cotizados* (Uber, CEDIS, otra estación): dime si se puede, con precio y tiempo, o si no se "
        "puede. EJEMPLO: \"opción #12, Uber, $120, hoy mismo\" o \"no se puede el Uber de #12\".",
        "📦 *Despacho:* te aviso cada pago autorizado con producto, ubicación y comprobante.",
        "📏 *Paquetes:* mándame medidas, peso y costo. EJEMPLO: \"30x20x15, 3.2 kg, $180\". Escribe \"referencias "
        "de paquetes\" para ver lo aprendido.",
        "💲 *Precios de envío:* dime los precios regulares y consulta lo aprendido de una zona o cliente. "
        "EJEMPLO: \"el Uber a Pantitlán sale en $120\" o \"aprendizaje de envíos de Marta\".",
        "🏷️ *Inventario:* dime el producto y cuántas piezas hay. EJEMPLO: \"Power Milk 40 piezas\".",
    ]),
    "control_comisiones": ("Control y comisiones", [
        "✅ *Pagos:* te llegan los comprobantes con el nombre del cliente y su número de pedido; autoriza o rechaza "
        "con ese número. EJEMPLO: \"confirmado #12\" o \"rechazado #12, el monto no coincide\". "
        "Fuera de horario primero se confirman los productos y luego el envío.",
        "📊 *Comisiones* (cortes 14 y 29 a las 11:00): te llega el Excel; \"correcto\" para validarlo, \"hay un error: …\" "
        "si algo no cuadra, o mándame el Excel corregido.",
        "🧾 *Comprobantes a líderes:* mándame la foto de cada pago y se la entrego al líder con su reporte; "
        "\"ver reporte\" para ver cómo va.",
    ]),
    "control": ("Control de pagos", [
        "✅ *Pagos:* te llegan los comprobantes con el nombre del cliente y su número de pedido; autoriza o rechaza "
        "con ese número. EJEMPLO: \"confirmado #12\" o \"rechazado #12, el monto no coincide\". "
        "Fuera de horario primero se confirman los productos y luego el envío.",
    ]),
    "cedis": ("CEDIS", [
        "🆕 *Altas de socios:* te llega el paquete con INE y selfie; aprueba con su ID de empresario y %, pide nuevas "
        "fotos o rechaza con el motivo.",
        "📝 *Inscripciones:* avísame cuando una quede lista, con el nombre del socio y en cuánto se refleja. "
        "EJEMPLO: \"ya quedó Marta López, se refleja en 24 horas\".",
        "🏷️ *Inventario:* dime el producto y cuántas piezas hay. EJEMPLO: \"Power Milk 40 piezas\".",
    ]),
    "marketing": ("Marketing y Producción", [
        "🏭 *Producción:* reporta cada lote (producto, cantidad y banda de garantía).",
        "🌱 *Hábitos diarios:* registra, lista o desactiva los hábitos que mando a los clientes a las 9:00.",
        "📣 *Seguimiento:* registra promociones y videos de negocio para los prospectos.",
        "👀 *Conversaciones:* pide la lista, abre una por su número en la lista o por nombre, corrige el último "
        "mensaje de TEO y revisa las ediciones. EJEMPLO: \"conversaciones recientes\", \"ver conversación 2\", "
        "\"corrige el último mensaje a Marta: <texto nuevo>\", \"ver ediciones\".",
    ]),
    "direccion": ("Dirección", [
        "🩺 *Casos clínicos:* te escalo los casos delicados; respóndeme con el nombre del cliente y tu "
        "recomendación técnica y se la transmito con cuidado.",
        "📦 *Productos:* pregúntame para qué sirve o cómo funciona cualquier producto (EJEMPLO: \"¿para qué "
        "sirve Control One?\") y te lo explico directo con su ficha.",
        "📈 Recibes los avisos de inventario.",
    ]),
    "capacitacion": ("Capacitación", [
        "📚 Platica conmigo sin límite: dudas de productos, protocolos y cómo explicarlos al equipo.",
    ]),
}
_GENERIC = ("Equipo I'AM", ["Platica conmigo sin límite sobre productos, protocolos y clientes."])

_GREETING = re.compile(
    r"^[\s¡!¿]*(hola+|holi|buen[oa]s?( dias| tardes| noches)?|que tal|q tal|hey|saludos|buen dia|que onda)"
    r"( teo)?[\s!¡.,?¿:)👋🙌😊]*$")
_ASK = re.compile(
    r"(mis funciones|cuales son mis funciones|que hago aqui|recuerdame que hago|que puedo hacer (aqui|contigo)|"
    r"para que me sirves|que puedes hacer por mi|como te uso)")


def configure(members: dict) -> None:
    """members: {teléfono: (nombre, rol)}"""
    global _members
    _members = {re.sub(r"\D", "", p)[-10:]: v for p, v in members.items() if p}


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower().strip())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def is_greeting(text: str) -> bool:
    return bool(_GREETING.match(_norm(text)))


def asks_for_functions(text: str) -> bool:
    return bool(_ASK.search(_norm(text)))


def guide_text(phone: str) -> str:
    name, role = _members.get(re.sub(r"\D", "", phone or "")[-10:], (None, None))
    role_label, items = ROLE_GUIDES.get(role, _GENERIC)
    footer = COMMON_FOOTER if role != "capacitacion" else COMMON_FOOTER.split("\n💬")[0] + \
        "\n❓ Escribe *mis funciones* cuando quieras ver esto otra vez."
    return (f"👋 ¡Hola{', ' + name if name else ''}! Soy TEO. Tus funciones conmigo ({role_label}):\n\n"
            + "\n".join(f"• {item}" for item in items)
            + "\n\nEscríbeme en tus palabras; no necesitas formato exacto. Tus consultas no tienen límite.\n\n" + footer)


async def maybe_explain(http_client, phone: str, text: str, send) -> bool:
    """Manda la guía si toca. Devuelve True si el mensaje ya quedó atendido (saludo solo o petición de
    funciones); False si hay que seguir procesándolo (traía una orden o ya se había explicado)."""
    if asks_for_functions(text):
        await send(http_client, phone, guide_text(phone))
        storage.mark_staff_functions_explained(phone)
        return True
    if storage.staff_functions_explained(phone):
        return False
    await send(http_client, phone, guide_text(phone))
    storage.mark_staff_functions_explained(phone)
    return is_greeting(text)
