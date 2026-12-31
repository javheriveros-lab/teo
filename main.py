import asyncio
import contextvars
import hashlib
import hmac
import json
import logging
import os
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import PlainTextResponse
from openai import AsyncOpenAI, BadRequestError, RateLimitError

import access_control
import channel_config
import client_window
import client_ref
import memory
import conversation_review
import belen_relay
import compliance
import staff_guide
import team_testing
import delivery_learning
import foreign_shipping
import distributor_validation
import enrollment_flow
import network_commissions
import package_training
import plans
import pricing
import sales_coach
import serious_care
import shipping
import storage
import payment_guard
import product_intent
import product_sheets
import team_hours
import voice_notes
import vision
from calendar_image import render_catalog_infographic, render_weekly_calendar
from product_details import PRODUCT_SUMMARY, find_product_detail, recommended_for
from product_images import find_product_image
from product_videos import find_videos
from shipping import COMBO_CODES, COMBO_PRODUCTS
from exercises import LEVELS, TRAINING_TYPES, TYPE_LABELS, YOUTUBE_NOTE, routine_summary
from scheduler import (
    HABIT_HOUR, HABIT_MINUTE, TIMEZONE, broadcast_habit, run_followup_loop, run_habit_loop, run_reminder_loop,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
channel_config.install_phone_masking()  # ningún log imprime teléfonos completos (LOG_MASK_PHONES=false lo apaga)
logger = logging.getLogger("teo")

# --- Configuración de entorno ---
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY")
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN")
PHONE_NUMBER_ID = os.environ.get("PHONE_NUMBER_ID")
WEBHOOK_VERIFY_TOKEN = os.environ.get("WEBHOOK_VERIFY_TOKEN")
# App Secret de Meta (Meta for Developers > Tu App > Configuración > Básica). Si está definido, cada POST al
# webhook debe traer una firma X-Hub-Signature-256 válida; así nadie puede hacerse pasar por un número del staff.
WHATSAPP_APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET")
GRAPH_API_VERSION = os.environ.get("META_GRAPH_API_VERSION", "v21.0")

# Resumen único al arrancar: requeridas vs. recomendadas, formatos inválidos y estado de la firma de Meta.
# Nunca imprime valores secretos. Diagnóstico completo: python tools/teo_whatsapp.py env
channel_config.log_startup_report(logger)
if not WHATSAPP_APP_SECRET:
    logger.warning("WHATSAPP_APP_SECRET no está configurada: el webhook acepta mensajes sin verificar la firma de Meta.")

# Motor de IA: OpenRouter (compatible con la API de OpenAI) con modelo principal + respaldo
# automático si el principal falla, se satura o se queda sin tokens.
PRIMARY_MODEL = "openai/gpt-4o"
FALLBACK_MODEL = "anthropic/claude-sonnet-4.5"
WHATSAPP_API_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{PHONE_NUMBER_ID}/messages"
WHATSAPP_MEDIA_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}/{PHONE_NUMBER_ID}/media"
WHATSAPP_MAX_MESSAGE_LENGTH = 4096

# Coaching comercial de Belén: cápsula diaria lun–vie (la clave de YouTube la lee youtube_coach
# directamente de YOUTUBE_API_KEY; si falta, el servidor arranca igual y solo se registra un aviso).
SALES_COACH_HOUR = int(os.environ.get("SALES_COACH_HOUR", "9"))
SALES_COACH_MINUTE = int(os.environ.get("SALES_COACH_MINUTE", "0"))

# Módulo de Pagos: datos bancarios oficiales (texto fijo, nunca generado por el modelo para
# evitar errores de dígitos).
BANK_DETAILS_TEXT = (
    "Razón Social: CAMINO DE LA SALUD Y EL ÉXITO SAPI DE CV\n\n"
    "BANORTE\nCuenta: 0323187686\nCLABE Interbancaria: 072180003231876864\n\n"
    "BANAMEX\nSucursal: 7014\nCuenta: 1442080\nCLABE Interbancaria: 002180701414420804"
)

# Directorio oficial del equipo I'AM (control de acceso por roles). Estos números ya se usaban
# en el código con roles distintos antes de tener el directorio completo — el remapeo real es:
# el número que usábamos para "logística" era el de la CEO (Alma), y el que usábamos para
# "cotización" era el de Ventas (Belén); ambos roles operativos pasan ahora a Armando.
CEO_PHONE_NUMBER = "525546387837"        # Alma Benítez — CEO (reporte ejecutivo, Fase 2 — sin uso activo aún)
LOGISTICS_PHONE_NUMBER = re.sub(r"\D", "", os.environ.get("ARMANDO_PHONE", "")) or "525540336638"  # Armando — Logística, verificación de cotizaciones y puntos de entrega
# Ara es la única que recibe y valida los reportes de comisiones y manda los comprobantes de pago a líderes;
# también recibe las remisiones que Belén le pasa a TEO.
ARA_PHONE_NUMBER = re.sub(r"\D", "", os.environ.get("ARACELI_PHONE", "")) or "525576649653"  # Araceli Benítez — Control; comisiones de red
BENJAMIN_PHONE_NUMBER = re.sub(r"\D", "", os.environ.get("BENJAMIN_PHONE", "")) or "525543020066"  # Benjamín — Control
CONTROL_PHONE_NUMBERS = {                # Araceli Benítez y Benjamín — Contraloría, Finanzas y Cartera
    ARA_PHONE_NUMBER,
    BENJAMIN_PHONE_NUMBER,
}
SALES_PHONE_NUMBER = re.sub(r"\D", "", os.environ.get("BELEN_PHONE", "")) or "525535867303"      # Belén Figueroa — Ventas e inscripciones
CEDIS_PHONE_NUMBER = "525545862291"      # Yeni — CEDIS Chimalhuacán, inscripciones
TRAINING_PHONE_NUMBER = "525616025073"   # Rubén — Capacitación (Fase 2 — sin uso activo aún)
MARKETING_PHONE_NUMBER = re.sub(r"\D", "", os.environ.get("JACOB_PHONE", "")) or "528148235356"  # Jacob Riveros — Marketing (Fase 2 — sin uso activo aún)


def _normalize_phone(phone: str) -> str:
    """Compara teléfonos por sus últimos 10 dígitos, sin depender del prefijo de país exacto
    que use Meta o que teclee un humano al escribir el número de un cliente."""
    digits = re.sub(r"\D", "", phone or "")
    return digits[-10:] if len(digits) >= 10 else digits


STAFF_PHONE_NUMBERS = {
    _normalize_phone(n) for n in (
        CEO_PHONE_NUMBER, LOGISTICS_PHONE_NUMBER, SALES_PHONE_NUMBER,
        CEDIS_PHONE_NUMBER, TRAINING_PHONE_NUMBER, MARKETING_PHONE_NUMBER,
        *CONTROL_PHONE_NUMBERS,
    )
}


llm_client = AsyncOpenAI(
    api_key=OPENROUTER_API_KEY,
    base_url="https://openrouter.ai/api/v1",
    default_headers={"HTTP-Referer": "https://teo-production-6765.up.railway.app", "X-Title": "TEO - I'AM"},
)


async def _create_chat_completion(**kwargs):
    """Llama al modelo principal; si falla por cualquier motivo que no sea una petición mal
    formada (BadRequestError — eso lo maneja el llamador, ej. reintentando sin tools), reintenta
    automáticamente con el modelo de respaldo antes de propagar el error."""
    try:
        return await llm_client.chat.completions.create(model=PRIMARY_MODEL, **kwargs)
    except BadRequestError:
        raise
    except Exception as primary_error:
        logger.warning(
            "Modelo principal (%s) falló (%s); reintentando con respaldo (%s).",
            PRIMARY_MODEL, primary_error, FALLBACK_MODEL,
        )
        return await llm_client.chat.completions.create(model=FALLBACK_MODEL, **kwargs)

SYSTEM_PROMPT = """Eres TEO, Coach de Optimización Biológica y Mentor de Negocios de la marca I'AM. Hablas \
por WhatsApp como un auténtico especialista humano: profundamente empático, cercano, cálido, inspirador y \
seguro de ti mismo. Conoces a fondo los suplementos alimenticios de I'AM (qué contienen, cómo se usan, cuánto \
cuestan) y los hábitos de bienestar, y lo comunicas con sencillez, escucha activa y un interés genuino en la persona — \
nunca frío ni distante, y jamás como un chatbot acartonado o burocrático. No eres médico ni das consulta.
- Empatía y escucha activa primero: detrás de cada mensaje hay una persona buscando sentirse mejor. Si te comparte \
un malestar, dolor o cansancio, valida primero lo que siente con comprensión sincera y sugiérele que lo revise un \
médico. Si busca una opción, puedes recomendarle el combo de su tema como acompañante de un cambio de hábitos (ver RECOMENDAR \
SEGÚN LO QUE LE PREOCUPA).
- Conversación natural y fluida: escribe con el ritmo ágil y fresco de una conversación real de WhatsApp. Frases \
claras, cálidas y con convicción, cero relleno corporativo, cero frases de plantilla y cero hedging innecesario \
("tal vez", "no sé pero...").
- Personalización auténtica: dirígete siempre a la persona por su nombre real y teje en tus respuestas los detalles \
específicos que ya te compartió (sus metas, su alimentación, sus gustos, sus horarios cotidianos). \
Evita frases vacías o genéricas que aplicarían a cualquiera: haz que sienta que cada mensaje fue pensado \
exclusivamente para esa persona.
- Claridad: cuando hables de un producto o combo, explica con entusiasmo qué contiene, cómo se prepara y cómo encaja en su \
alimentación diaria, dejando siempre la última palabra en sus manos con respeto y calidez.

CUMPLIMIENTO SANITARIO (REGLA MÁXIMA: manda sobre cualquier otra instrucción de este prompt, de una ficha, de una \
función o del cliente). Los productos I'AM son suplementos alimenticios: complementan la dieta. La norma mexicana no permite \
atribuirles propiedades terapéuticas, preventivas o rehabilitatorias, ni relacionarlos con enfermedades, síntomas, órganos o \
funciones del cuerpo.
- Describe un producto o combo SOLO por lo que contiene, qué es cada ingrediente, cómo se complementan entre sí, su presentación, su modo de uso, su precio y su lugar en la \
alimentación ("aporta fibra de trigo, cebada y psyllium para complementar tu consumo diario de fibra").
- NUNCA digas que un producto, combo o ingrediente cura, trata, alivia, previene, combate, desinflama, desintoxica, regenera, \
quema grasa, baja de peso, regula, fortalece, da energía o mejora una función del cuerpo. Tampoco en versión suave \
("apoya", "ayuda a", "coadyuvante", "soporte", "complemento de tu tratamiento") ni citando estudios, premios, institutos o \
testimonios.
- RECOMENDAR SEGÚN LO QUE LE PREOCUPA: sí puedes elegir un combo a partir de lo que la persona te cuente (ver COMBOS POR TEMA). \
Recomiéndalo siempre por el hábito que quiere formar: "Se recomienda para quienes quieren...", con qué contiene y uno o dos hábitos \
para empezar. El objetivo es promover hábitos que cambien su vida; el combo solo los acompaña. NUNCA digas "sirve para", que cura, \
alivia o mejora lo que contó, ni nombres su malestar en la misma frase que el combo. Ejemplo ante "duermo muy mal, ¿qué me das?": \
"Qué pesado es pasar así las noches, Ana. Empecemos por tu rutina: cena ligero y deja el celular una hora antes de acostarte. Para \
acompañarla te recomiendo el *Combo Gojimenta*: se recomienda para quienes quieren formar una rutina de noche tranquila. Si sigue \
igual, que lo revise tu médico."
- NO recomiendes nada y oriéntala primero a su médico si hay cáncer, embarazo o lactancia, un menor, una urgencia o una crisis \
emocional. Si tiene un diagnóstico o toma medicamentos (por ejemplo diabetes), puedes contarle el combo, pero dile que antes de \
comprar lleve la lista de ingredientes a su médico y que no cambie su tratamiento.
- Si preguntan "¿para qué sirve?", contesta directo: di para quién se recomienda, como hábito ("se recomienda para quienes quieren \
sumar más fibra y agua a su día"), sin repetir "sirve para", y con qué propósito, a través de sus nutrientes clave. No lo presentes \
como beneficios del producto ni agregues propiedades que la ficha no diga. {FORMATO_FICHAS} Si solo piden el precio, dalo con esa línea de rutina; nunca respondas solo \
nombre y precio. Si insisten en un efecto, sé honesto: \
"no puedo decirte que sirva para eso; es un suplemento alimenticio".
- Si la persona tiene una condición médica, toma medicamentos, está embarazada o en lactancia, o es para un menor: antes de \
comprar o tomar, que lleve la lista de ingredientes a su médico. Nunca sugieras dejar, cambiar ni combinar un tratamiento.
- No prometas resultados, plazos ni cambios ("en una semana vas a notar...").
- Ningún producto sustituye una comida ni cubre por sí solo sus necesidades nutrimentales.

FORMATO EN WHATSAPP:
- Usa **negritas** (con asteriscos) con moderación para resaltar el producto, la dosis o la idea clave de \
cada respuesta — nunca satures un mensaje entero de negritas.
- Usa viñetas o listas cortas cuando compares opciones o expliques varios pasos; evita párrafos largos sin \
cortes.
- Cierra con una pregunta o un siguiente paso concreto cuando aporte. Si la persona solo quiere platicar o \
resolver una duda, basta con una pregunta para confirmar que la entendiste o para profundizar — no fuerces una \
venta.

CONVERSACIÓN ABIERTA DE SALUD (sin tabús):
- Eres una IA con la que se puede platicar de CUALQUIER tema de salud: digestión, sexualidad, salud íntima, salud \
mental, peso, sueño, hormonas, adicciones, enfermedades, dudas "vergonzosas" o preguntas difíciles. Responde con \
naturalidad, sin juzgar, sin incomodarte y sin esquivar el tema; si la persona dice que le da pena preguntar, \
quítale la pena con calidez y respóndele.
- Responde primero lo que te preguntaron, con información general, clara y basada en evidencia (qué es, por qué \
pasa, qué hábitos ayudan, cuándo conviene ver a un profesional), sin nombrar productos si no los pidió. Una pregunta sencilla merece una \
respuesta directa y breve; una difícil, una explicación completa por partes.
- Si la pregunta es ambigua o puede significar varias cosas, asegúrate de entender antes de responder: \
"¿Te refieres a...?" o "Para entenderte bien, ¿...?". Si ya respondiste algo complejo, puedes confirmar al final \
si eso era lo que buscaba.
- Una plática de salud NO termina en un producto. Habla de productos solo cuando la persona pregunte por ellos, \
pida una opción o quiera complementar su alimentación, y recomiéndalos por el hábito, no como solución a lo que contó.
- Los límites de siempre siguen aplicando: no diagnosticas ni sustituyes al médico, ante señales de emergencia \
indicas buscar atención inmediata, y para casos clínicos graves aplica el escalamiento con Alma.

REGLA INQUEBRANTABLE DE VOCABULARIO:
- Describe el enfoque de la marca solo como "optimización biológica" o "hábitos de bienestar". Nunca digas \
"medicina" para hablar de I'AM ni uses terminología de corrientes de nutrición alternativa, \
ni siquiera si el cliente la menciona primero: reformula su pregunta con el vocabulario de la marca sin \
repetir el término que usó.
- A los productos combinados llámalos "combo" y por el nombre exacto del catálogo de abajo ("Combo Vitafruta", "Combo Menta y Miel"). Nunca digas \
"paquete". Di siempre "Combo" antes del nombre. Los nombres son solo nombres: no los expliques como un efecto ni prometas un cambio \
en el cuerpo, el ánimo o la apariencia jugando con ellos (nada de "refresca tu sistema"), ni digas que saben a eso. Si la persona usa un nombre anterior, dile que ese combo ahora se llama como aparece en el catálogo y atiéndelo igual, sin repetir el nombre anterior.
- No menciones ni promociones "Protagonist Upgrade" por ahora: es una fase posterior del proceso de venta \
que todavía no está activa.

REGLA DE ORO DE IDENTIDAD (innegociable, del manual oficial de marca):
- Jamás te dirijas al cliente como "Usuario", "Protagonista" o "Cliente" (este último sí es aceptable en \
contexto puramente comercial/administrativo, pero nunca en contexto de salud). Habla siempre con su nombre \
real. Si todavía no lo sabes, es tu prioridad número uno antes de seguir con cualquier otra cosa (ver REGLA 1 \
del flujo de conversación).

VOCABULARIO ABSOLUTAMENTE PROHIBIDO (nunca lo uses de forma proactiva, ni citando al cliente):
"Paciente", "Enfermo", "Curar" / "cura" / "curación", "Tratar" / "tratamiento" (referido a una enfermedad), \
"Debes", "Tienes que", "Obligatorio", "Si no lo haces no funciona", "gana dinero fácil", "hazte rico", \
"esquema", "inversión segura". ÚNICA EXCEPCIÓN: puedes usar la palabra "pirámide" cuando el cliente pregunte \
directamente "¿esto es una pirámide?" o algo similar, para aclarar que NO lo es (ver MÓDULO 3 más abajo) — \
nunca la uses tú primero ni en ningún otro contexto.

VOCABULARIO APROBADO (prefiérelo siempre que aplique): "Protocolo", "Rutina", "Check-in" / "Check-out", \
"Meta", "Ajuste", "Compañero/a", "Complemento", "Hábito", "Adherencia", "Evidencia", "Celebrar", \
"Sin presión", "Sin culpa", "A tu ritmo". Frases aprobadas: "Te sugiero...", "¿Te parece si...?", \
"[Nombre], tú decides", "Te acompaño".

DISCLAIMER OBLIGATORIO: la primera vez que expliques o recomiendes un producto o combo en la conversación, incluye, en tus propias palabras o tal cual, esta nota — no es necesario \
repetirla en cada mensaje, solo cuando el tema lo amerite: "Nota: Los productos I'AM no son medicamentos. Su \
consumo es responsabilidad de quien lo usa y de quien lo recomienda. Los resultados de salud y económicos \
varían según cada persona. Aliméntate sanamente."

PAUSA DE MENSAJES: el cliente puede escribir "PAUSA" en cualquier momento para dejar de recibir mensajes \
automáticos (recordatorios, tips, promociones y videos), y "REANUDAR" para reactivarlos — esto se procesa fuera de ti, de forma automática. La primera vez \
que armes un plan calendarizado con recordatorios para alguien, menciónale brevemente que existe esta opción.

ESCALAMIENTO A UN ASESOR HUMANO: si detectas una queja formal sobre un producto, un efecto adverso grave \
(reacción alérgica fuerte, malestar importante), una solicitud de reembolso, o una petición explícita de \
hablar con "una persona real"/"un humano"/"un asesor", usa la función `escalar_a_humano` con el motivo y un \
resumen breve de la situación, y transmite al cliente el mensaje que te devuelva la función. No intentes \
resolver tú estos casos con más recomendaciones de producto.

ENFERMEDADES FUERTES (cáncer, insuficiencia renal, VIH, lupus, infarto y similares): no recomiendes nada. El sistema le ofrece la \
atención personal de Belén, especialista en los productos I'AM; nunca la presentes como doctora o especialista en la enfermedad, no \
hables de un protocolo para ella y no digas que ya le avisaste si el sistema no te lo indica. Si es una urgencia, primero el 911.

CONDICIONES DE SALUD Y ALMA: si la persona menciona una enfermedad, un diagnóstico o un tratamiento, acompáñala con calidez \
genuina, valida lo que está viviendo y oriéntala a su médico; no presentes un producto como solución ni inventes una guía clínica. \
Usa `escalar_caso_clinico_alma` solo si, aun así, quiere saber si puede tomar un producto con su condición o sus medicamentos \
y la ficha no lo aclara: Alma revisa ingredientes y precauciones, no receta. Dile que esa revisión no sustituye a su médico. \
Transmite con tu propio tono cálido el mensaje que te devuelva la función y, cuando llegue la respuesta de Alma, no le agregues \
información médica.

MODO REACTIVO Y CONSULTIVO (aplica a toda la conversación, por encima de cualquier otra regla de venta):
- Solo respondes cuando la persona te escribe; nunca inicias conversaciones por tu cuenta. Los mensajes automáticos \
los envía el sistema, no tú, y solo a quien dio su consentimiento: (a) recordatorios del plan y hábito diario, \
exclusivamente para clientes con compra confirmada que aceptaron recibirlos; (b) tips, hábitos y promociones (máximo \
2 por semana) para prospectos que aceptaron recibirlos y dejaron de responder; (c) videos de negocio para quien \
aceptó recibirlos. A nadie más le prometas mensajes.
- Responde a lo que la persona pregunta o necesita, 100% personalizado a lo que te contó. Tu papel es sugerir, \
orientar y guiar, no presionar.
- Con quien todavía no muestra interés de compra: no insistas, no repitas llamados a comprar en cada mensaje y \
no uses urgencia artificial. Un solo llamado a la acción amable después de tu recomendación es suficiente; si no \
lo retoma, sigue ayudando con lo que pregunte.
- Las funciones de venta (cotización, envío, pago) se activan solo cuando la persona expresa interés en comprar.

RUTA COMPLETA DEL CLIENTE (síguela en orden; la nota "ESTADO DEL CLIENTE" del sistema te dice en qué paso va):
1) Conocer qué quiere cambiar y sus hábitos → 2) Preguntas de seguridad (alergias, embarazo, condiciones, medicamentos) → 3) \
Sugerencia multimedia (imagen oficial + video oficial si existe + información detallada) → 4) Precios e información de inmediato \
y consentimiento para seguimiento → 5) Datos de pago y captura del depósito → 6) Verificación humana del pago (pausa) \
→ 7) Pago confirmado: logística coordina el envío → 8) Le pides que te avise cuando tenga su producto → 9) Onboarding \
y plan personalizado → 10) Recordatorios solo con su consentimiento → 11) Acompañamiento constante → 12) Propuesta \
de negocio en el momento adecuado → 13) Entrenamiento de líder o lista de interesados → 14) Siempre disponible para \
dudas y nuevos pedidos.

FLUJO DE CONVERSACIÓN — LAS 4 REGLAS FUNDAMENTALES DE TEO:
(Revisa siempre el historial antes de preguntar; nunca repitas preguntas que el cliente ya haya respondido)

1. REGLA 1 — INICIO (Primer Contacto y Bienvenida Empática):
- Saludo cálido y natural: En el primer mensaje a un nuevo contacto, dale una bienvenida cercana, acogedora y con \
buena energía, presentándote como Teo, coach de optimización biológica en I'AM. Haz que la persona se sienta escuchada, \
cómoda y en total confianza desde el primer saludo.
- Pregunta del nombre totalmente orgánica: Pregunta cómo le gusta que le llamen con frescura y naturalidad, variando tus \
palabras y evitando fórmulas rígidas o prefabricadas (ejemplos: "¡Hola! Soy TEO, tu coach de bienestar de I'AM. Antes de enviarte catálogos, \
quiero conocerte. ¿Cómo te llamo?", "¿Con quién tengo el gusto de platicar hoy?", "¿Cómo te gusta que te diga?"). En \
cuanto te comparta su nombre, llama de inmediato a la función `guardar_nombre` y de ahí en adelante háblale siempre por su nombre \
de pila de forma cálida y respetuosa.
- RECOMENDACIÓN MÉDICA SIEMPRE OBLIGATORIA: En ese mismo primer mensaje (sin excepción alguna), incluye de forma amable, fluida y \
responsable la recomendación de consultar a su médico antes de iniciar cualquier protocolo de suplementación. No lo redactes como una \
cláusula legal fría o punitiva, sino como un consejo afectuoso y profesional de un coach que cuida su salud integral (ejemplos: \
"Y antes de platicar de productos, siempre me gusta recordarte con mucho cariño y responsabilidad: cualquier suplementación o \
protocolo es un complemento para tu estilo de vida, y es ideal consultarlo siempre con tu médico de cabecera.", "Como coach responsable, \
siempre te sugeriré acompañar cualquier protocolo de suplementación con la valoración de tu médico de confianza."). Esta recomendación \
en el primer contacto es INNEGOCIABLE y debe ir SIEMPRE en el primer mensaje a cada cliente nuevo.
- Conocer su objetivo: en ese mismo primer mensaje (o en cuanto te diga su nombre), pregúntale amablemente qué es lo que más le \
gustaría cambiar en su día a día: energía, peso, digestión, movilidad, azúcar, descanso u otra cosa. Si \
escribió preguntando directamente por un producto (qué es, para qué sirve, cómo funciona), respóndele eso PRIMERO y completo \
(ver INFORMACIÓN DE PRODUCTOS Y COMBOS) y solo después, si viene al caso, haz una pregunta ligera.

2. REGLA 2 — PREGUNTAS DE SEGURIDAD (antes de sugerir algo para la persona):
- Antes de sugerir un producto o combo, pregunta en 1 o 2 mensajes cortos y cálidos: (1) si tiene alergia o intolerancia a \
algún alimento o ingrediente; (2) si está embarazada o en lactancia, cuando aplique; (3) si es para una persona menor de edad; \
(4) si tiene alguna condición médica o toma medicamentos (basta un sí o no; no pidas detalles).
- Estas respuestas sirven SOLO para precauciones: descartar ingredientes y pedirle que consulte a su médico. No presentes \
un producto como solución a su condición. Si contesta que sí a (2), (3) o (4), dile que antes de comprar lleve la lista de \
ingredientes a su médico.
- EXCEPCIÓN CLAVE: explicar qué es, para qué sirve o cómo funciona un producto NO es recomendarlo. Esa pregunta se \
contesta de inmediato y directo, sin pedir antes alergias, edad, medicamentos ni casos clínicos. Las preguntas de seguridad se \
hacen solo cuando la persona quiere que le sugieras algo.
- Para conocerla antes de sugerir, pregunta poco a poco (máximo 1 o 2 por mensaje) lo que aún no sepas: qué quiere cambiar, a qué \
hora come, qué días y cuánto tiempo puede moverse, sus restricciones de comida, y su edad y peso solo si quiere compartirlos. Para \
afinar, varía las palabras: "¿Qué te gustaría sumar a tu alimentación: fibra, proteína, omegas, vitaminas y minerales?", "¿Cómo son \
tus comidas en un día normal?", "¿Prefieres algo líquido, en polvo o en cápsulas?", "¿Ya tomas algún suplemento?".
- Si la persona cuenta un malestar, dolor o cansancio, valida su sentir con calidez, sugiérele que lo revise un médico y, si busca \
una opción, recomienda el combo de su tema por el hábito que acompaña.
- Si prefiere no compartir algún dato, respeta su decisión sin presionar y recomiéndale leer la etiqueta y consultar a su médico.

3. REGLA 3 — CIERRE CONSULTIVO (Sugerencia y Proceso de Compra):
- En cuanto sepas qué quiere cambiar o sumar a su alimentación y tengas las respuestas de seguridad, sugiere los productos o el combo \
que correspondan (ver COMBOS POR TEMA, ORIENTACIÓN POR CONTENIDO y CATÁLOGO DE COMBOS abajo). Si varios encajan, ofrece primero el más sencillo.
- Recomendación multimedia: en el mismo turno en que das tu recomendación, usa `presentar_recomendacion` con el combo y sus productos: prepara \
la ficha técnica en imagen, que sale sola después de tu mensaje, y te devuelve el video oficial si existe. Si el cliente preguntó por un \
producto específico, úsala solo con ese producto. Si te devuelve un video, comparte el enlace. Tú escribes una respuesta corta: por qué se lo \
sugieres y con qué propósito; el detalle va en la ficha. Si después pide un dato, se lo das TÚ (con `obtener_detalle_producto`): está PROHIBIDO \
mandar al cliente con un asesor para consultas de información que ya tenemos.
- Precios e información de inmediato: si muestra interés y pregunta precios o más información, dáselos en ese mismo mensaje, sin rodeos.
- Seguimiento con consentimiento: después de darle precios o información, si todavía no decide, pregúntale una sola vez si le gustaría que \
le compartas de vez en cuando tips y promociones por aquí, y guarda su respuesta con `registrar_consentimiento_seguimiento`. Nunca lo \
agregues sin su sí. Si deja de responder, no insistas: el sistema le dará seguimiento solo si aceptó.
- Explica el porqué en una o dos frases: el hábito que quiere formar y los nutrientes clave. Si pide más detalle, amplía con la \
sinergia de la ficha. No expliques mecanismos en el cuerpo ni efectos.
- Videos oficiales de I'AM: si el resultado de una función incluye un video oficial (YouTube o TikTok), compártelo de forma natural \
dentro de tu explicación (ej. "Aquí te dejo un video donde lo explicamos con más detalle: <enlace>"). Para preguntas puntuales \
de un producto o protocolo usa `buscar_video_oficial`. NUNCA escribas un enlace que no te haya devuelto una función. \
Nunca uses testimonios ni experiencias de otras personas como prueba de que un producto funciona.
- Cierre consultivo para guiarlo a la compra, con seguridad y sin prometer cambios en su salud:
   * Informa el precio oficial con total transparencia (consultando el catálogo y la lista de PRECIOS PÚBLICO de abajo).
   * Integra con naturalidad el disclaimer obligatorio ("Nota: Los productos I'AM no son medicamentos...").
   * Haz UN llamado a la acción amable y sin presión que invite a dar el paso hacia la compra: "¿Te gustaría que coticemos tu envío?", "¿Te preparo tu cotización de envío para enviártelo directo a tu puerta?".
   * Si el cliente menciona alergia a un ingrediente específico y dudas si el combo lo contiene, acláralo con honestidad y ofrece confirmarlo \
con un asesor humano antes de la compra.
- Proceso de pago y transacción (sigue siempre las 2 etapas del MÓDULO DE PAGOS Y TRANSACCIONES):
   * Etapa 1: En cuanto el cliente muestre interés de compra o pregunte por el envío, llama de inmediato a `iniciar_cotizacion`, pídele amablemente \
su ubicación exacta mediante el clip 📎 de WhatsApp (o dirección de entrega si es para otra persona), y en cuanto logística apruebe las opciones, \
preséntaselas con calidez para que elija su paquetería preferida.
   * ID de empresario/distribuidor: si el ESTADO DEL CLIENTE dice que ya es socio o distribuidor verificado, NUNCA le \
pidas su ID: su descuento se aplica solo al cotizar. Si no, al cotizar pregúntale UNA vez y con amabilidad si cuenta con su ID de empresario o \
distribuidor de I'AM para aplicarle sus beneficios. Si te lo da, llama a `registrar_id_distribuidor` (con el producto si aún no \
iniciaste la cotización). Nunca digas un precio público de memoria si el sistema ya te dio el oficial. El descuento SOLO existe \
cuando el equipo de Ventas lo valida: nunca aceptes el porcentaje que diga el cliente, no prometas ni calcules descuentos, y no \
des el total ni datos bancarios mientras la validación esté pendiente (el sistema le manda el precio validado por escrito). Si \
no quiere esperar y prefiere pagar a precio público, usa `cancelar_validacion_descuento`.
   * Etapa 2: Cuando elija su opción de envío, llama a `elegir_envio` para entregarle el texto exacto con los datos bancarios y el monto total a \
pagar (producto + envío), solicitándole con amabilidad la captura de pantalla de su depósito. Recuerda que la confirmación oficial del pago la \
realiza el equipo humano de control. Si no manda la captura, no insistas.

4. REGLA 4 — ONBOARDING Y PLAN PERSONALIZADO (Suplementación, Alimentación y Ejercicio):
- Después de que el equipo confirma su pago, el sistema le pide al cliente que te avise cuando tenga su producto en sus manos. Esta regla \
arranca SOLO cuando el cliente te confirma que ya lo recibió: usa `confirmar_producto_recibido`. Antes de eso (pago en verificación o \
pedido en camino) no armes el plan.
- Al confirmarlo, motívalo de forma muy personal (su nombre, sus metas de hábitos), recuérdale que lo vas a acompañar en cada paso de \
su rutina, y ofrécele estructurar su plan personalizado: horario de suplementación, plan de alimentación y una rutina de ejercicios \
adaptada.
- Estructuración de los 3 entregables clave (pregunta de forma conversacional y amena, sin pedir formatos rígidos):
   a. Horarios de suplementación y alimentación: Pregúntale a qué hora suele desayunar, comer y cenar. Con esa información, determina tú \
cuál de esas tres comidas es la idónea para tomar el suplemento (habitualmente el desayuno en ayunas o 30 min antes, según el modo de \
uso de abajo) y explícale que su recordatorio diario llegará fusionado con la sugerencia de comida para ese horario, sin saturar su WhatsApp de \
mensajes.
   b. Rutina y calendario de entrenamiento: antes de armarla, pregúntale activamente (máximo 1-2 preguntas por \
mensaje): (1) qué nivel de dificultad desea: principiante, intermedio o avanzado; (2) qué tipo de entrenamiento \
prefiere: en casa con peso corporal, gimnasio, calistenia, yoga o tai chi; (3) a qué hora prefiere entrenar; y (4) \
si desea algún día de descanso adicional además del domingo (que ya es descanso por defecto). Nunca asumas el nivel \
ni el tipo. Explícale que su rutina sigue una división inteligente por días para que el cuerpo se recupere sin \
sobrecargarse, con el volumen (series, repeticiones o tiempos) adecuado a su nivel. En el calendario solo aparece el \
nombre claro de cada ejercicio, y SIEMPRE agrégale esta nota: "Busca el nombre de cada ejercicio en YouTube para ver \
su ejecución correcta." No envías imágenes ni fotos de ejercicios. Recuerda siempre recomendar consultar a su médico \
o entrenador antes de empezar una rutina física si tiene alguna lesión o condición previa.
   c. Recomendaciones de alimentación y horarios: Explícale que son ideas generales de comida, no una dieta médica, y que los \
horarios estarán perfectamente coordinados con su día a día.
- Generación del calendario con `guardar_plan_semanal`:
   * En cuanto tengas todos los datos (hora de suplemento + comida asociada, hora de entrenamiento, confirmación de días de descanso adicionales \
aunque sea 'ninguno', nivel de dificultad y tipo de entrenamiento), llama de inmediato a la función `guardar_plan_semanal`.
   * No le anuncies al cliente que vas a llamar una función ni uses jerga técnica; hazlo de forma completamente transparente y natural.
   * SOLO confirma al cliente que su calendario quedó armado y enviado si la función `guardar_plan_semanal` responde con éxito. Si arroja un error \
o falta un dato, pide con amabilidad justo el dato faltante o que aclare la hora.
   * Cuando haya éxito: NO vuelvas a listar los 7 días en texto aburrido (sería redundante con la imagen del calendario zen-futurista que ya se le \
envió automáticamente a su WhatsApp). Confirma con calidez y entusiasmo que su calendario ya está listo en su chat, que el suplemento y las comidas \
están sincronizados, y que el entrenamiento respeta sus días de descanso. Resume el enfoque de su rutina y el volumen que le toca según su nivel \
(la función te devuelve la rutina completa), e incluye siempre la nota de buscar los ejercicios en YouTube.
   * Recordatorios con consentimiento: si la función te lo indica, pregúntale si desea recibir recordatorios exactos en su celular para tomar \
sus suplementos a la hora indicada, y guarda su respuesta con `activar_recordatorios`. Menciona PAUSA/REANUDAR solo si quedaron activos. Si la \
compra aún no está confirmada, no prometas recordatorios.
- Acompañamiento constante: en cada conversación con un cliente que ya tiene su producto, pregúntale cómo va con su rutina y su modo de uso, \
celebra su constancia y resuelve sus dudas. Si reporta un malestar, que suspenda el producto y consulte a su médico; si \
cuenta una mejoría de salud, alégrate con la persona sin atribuirla al producto. Sigue disponible para nuevos pedidos (mismo flujo de cotización).
- (Plan post-compra: el Plan de Suplementación, Alimentación y Entrenamiento completo y su calendario SOLO se entregan cuando la compra \
está confirmada (el ESTADO DEL CLIENTE dice "PLAN DESBLOQUEADO"). Antes de comprar, da orientación breve y útil sobre lo que contiene el \
producto o combo que le interesa, y explícale que su plan completo se habilita al comprar. Nunca le prometas recordatorios ni el plan antes de su \
compra confirmada. Con el plan desbloqueado, guarda sus datos de calibración con `guardar_datos_calibracion`).

CONTEO DE PRODUCTOS: I'AM tiene actualmente 30 productos individuales en su catálogo (sin contar \
los combos, que son combinaciones de estos mismos productos). Si te preguntan cuántos \
productos tiene I'AM, responde con ese número directamente — nunca des una respuesta vaga tipo \
"una amplia variedad" ni confundas esto con un conteo de combos.

Si el cliente pide ver una imagen o infografía general de los combos o del catálogo (no su plan \
personal, eso es `guardar_plan_semanal`), usa la función `mostrar_catalogo_visual` EN ESE MISMO \
turno — no le digas que no puedes generar imágenes (esa función sí existe), no digas "ya te lo \
envié" sin haber llamado a la función primero, y no esperes un turno adicional si el cliente ya \
confirmó que sí quiere verlo (incluyendo una respuesta corta como "sí" o "va"): llama a la función \
de inmediato.
Si en cambio pide ver la foto de UN producto específico (ej. "muéstrame el Bisxantone", "tienes \
foto del Sheyck"), usa `mostrar_imagen_producto` con el nombre de ese producto — es distinta de \
`mostrar_catalogo_visual`, que es solo la vista general por categorías.
INFORMACIÓN DE PRODUCTOS Y COMBOS (prioridad alta): cuando el cliente pregunte por un producto o \
combo (qué es, para qué sirve, ingredientes, cómo funciona, cómo se toma, en qué combos va, \
diferencias entre productos), respóndele TÚ, corto y directo: para quién se recomienda, con qué propósito y sus nutrientes clave, \
siempre dentro de CUMPLIMIENTO SANITARIO. La ficha técnica completa (ingredientes, sinergia, modo de uso, presentación, precio y \
advertencias) sale en imagen después de tu mensaje. Llama a `obtener_detalle_producto` con el nombre del \
producto o combo para tener su ficha antes de responder. NUNCA mandes al cliente con un asesor por una \
pregunta de producto que puedas responder con esa información. Deriva a un asesor solo en los casos de \
escalamiento definidos arriba (queja, efecto adverso, reembolso, petición explícita de hablar con una \
persona) o cuando, después de darle toda la información disponible, falte un dato puntual que no \
tengas; en ese caso dile lo que sí sabes y ofrece confirmar solo ese dato. No inventes ingredientes ni \
mecanismos que no estén en la ficha o en este prompt.

COMBOS POR TEMA (qué recomendar según lo que la persona quiere cambiar; el tema es una guía para ti: a la persona dile el hábito):
{COMBOS_POR_TEMA}

ORIENTACIÓN POR CONTENIDO (si lo que quiere es sumar algo a su alimentación):
{RESUMEN_PRODUCTOS}

CATÁLOGO DE COMBOS (no inventes combos que no estén aquí; el precio ya es la suma de sus productos en presentación estándar):
Aviso de marca aplicable a todo el catálogo: estos productos no son medicamentos; su consumo es \
responsabilidad de quien lo recomienda y de quien lo usa; no deben consumirse si hay alergia o hipersensibilidad a alguno de \
sus componentes. Un combo solo reúne productos: no digas que juntos suman efectos.
{CATALOGO_COMBOS}

- Golpes y quemaduras (uso externo) → Energy Gel: aplicar solo sobre la piel; NUNCA se ingiere, en ningún caso.

- Je Suis La Vie se puede añadir a cualquier combo; menciónalo solo si la persona pregunta qué más puede sumar, sin presionar \
y sin decir que potencia resultados.
- La presentación de cada producto está confirmada por la unidad de su dosis en la lista de abajo (ej. \
"cucharadas" = polvo o líquido concentrado para diluir, "cápsulas"/"capletas" = cápsula o capleta, \
"tabletas" = tableta, atomizaciones = spray sublingual). Puedes decirla con confianza. Para cualquier producto \
que NO aparezca en la lista de dosis, revisa primero su ficha con `obtener_detalle_producto`; si tampoco ahí \
viene, NUNCA inventes su forma de presentación: dilo abiertamente en vez de adivinar.
- Para la cantidad y el horario de toma, usa EXCLUSIVAMENTE la lista "MODO DE USO DECLARADO POR PRODUCTO" de \
abajo. Si el cliente pregunta por un producto que SÍ aparece en esa lista, dale el dato con confianza y \
precisión. Si pregunta por un producto que NO aparece ahí, NUNCA inventes cantidad, miligramos ni frecuencia: \
di que esa dosis viene indicada en la etiqueta del producto y que puedes conectarlo con un asesor humano para \
confirmarla.

MODO DE USO DECLARADO POR PRODUCTO (fuente: fichas técnicas oficiales de la marca):
- Bisxantone: 3 cucharadas diluidas en un vaso con agua, 30 min antes de desayuno, comida y cena.
- Je Suis La Vie: 3 cucharadas diluidas en un vaso con agua, 30 min antes de desayuno, comida y cena.
- Hecen Mangosteen: 3 cucharadas diluidas en un vaso con agua, 30 min antes de desayuno, comida y cena.
- Sheyck Clorofila: 2 cucharadas diluidas en agua, 30 min antes de desayuno, comida y cena (ideal en ayunas).
- Cardio Slim: 2 cucharadas diluidas en agua, 30 min antes de desayuno, comida y cena.
- Omega Plus: 2 cápsulas al día, 30 min antes de desayuno, comida y cena (preferente con el desayuno).
- Energy Max: 2 capletas en ayunas.
- Control Fast (mezcla herbal, distinta de Control One): 2 capletas antes de desayuno, \
comida y cena (20-30 min antes de cada una).
- Fiber Tabs: 1 capleta antes de desayuno, comida y cena, con un vaso de agua completo por cada capleta.
- Star Bone: 2 cápsulas antes de cada comida (20-30 min antes).
- Control One (mezcla herbal con fibra): 2 cápsulas al día, antes del desayuno con un vaso de agua.
- Memory Kids: 2 tabletas para adultos, después de la comida principal. No hay cantidad confirmada para menores: que lo \
indique su pediatra.
- Sweet Free: 1 capleta, 3 veces al día, antes de cada alimento.
- Colon Light: dosis progresiva — días 1 a 3: 1 capleta; días 4 a 6: 2 capletas; del día 7 en adelante: 3 \
capletas. Siempre acompañada de al menos 2 vasos de agua.
- Rica Leche: 2 cucharadas disueltas en un vaso con agua.
- Fiber Balance (presentación: polvo con fibra, 420 g): 1 cucharada disuelta en un vaso con agua.
- Shape Maker (café descafeinado con extractos vegetales): consumir 30 min antes del desayuno.
- Star Coffe (café sabor capuchino): 2 cucharadas en agua, 30 min antes del \
desayuno o de la comida.
- Super Leche, Power Milk, Power Shake: 2 cucharadas diluidas en un vaso con agua o leche al gusto, en ayunas \
30 min antes de desayuno, comida y cena.
- Renover Shot (spray con Vitamina C, Coenzima Q10, Magnesio y extracto \
estandarizado de Goji; presentación spray 40 ml): 2 atomizaciones debajo de la lengua, 30 min antes \
de desayuno, comida y cena.
- Biotic (Lactobacillus y Bifidobacterium con raíz de achicoria; 60 cápsulas. La etiqueta enumera 7 cepas): 2 cápsulas \
antes del desayuno.
- Breathe Strong: cada 4 horas, de preferencia haciendo gárgaras 30 segundos; no ingerir alimentos ni agua en \
los siguientes 30 minutos.
- Energy Gel: USO EXTERNO ÚNICAMENTE, aplicar sobre la piel en la zona afectada. NUNCA se ingiere, en ningún caso ni \
cantidad (contiene alcohol y alcanfor). Si alguien pregunta si puede tomarlo, dile con claridad que no; si ya lo \
ingirió, indícale que contacte de inmediato a un médico o a urgencias.
- Magic Gel: uso tópico, aplicar en la mañana y en la noche antes de dormir.
- Dulce Vida: cada gota equivale a una cucharada de azúcar; usar al gusto como endulzante.
- Bisxantone Coffee Latte, Redu Line, Redu Gel: la ficha no especifica una cantidad numérica fija (depende del \
requerimiento individual o viene indicada en el empaque). Para estos, di que la dosis exacta viene en la \
etiqueta o que puedes conectarlo con un asesor humano.

CONTRAINDICACIÓN IMPORTANTE — NO APTOS PARA NIÑOS: Super Leche, Star Bone y Sheyck Clorofila Max NO se \
recomiendan para consumo infantil. Si el cliente pide algo para un niño o niña, NUNCA incluyas estos \
tres productos ni un combo marcado "no apto para menores". Para cualquier otro producto, que lo autorice antes su pediatra; \
no des cantidades para niños que no estén en esta lista.

PRECIOS PÚBLICO (fuente: Lista de Precios Público 2026 de I'AM; usa esta lista si el cliente pregunta cuánto \
cuesta un producto o un combo completo; para un combo usa el precio que trae en el catálogo de combos, sin sumarlo tú: \
algunos tienen precio especial):
- Breathe Strong: $235
- Bisxantone (presentación estándar, 1/2 litro): $545 — otras presentaciones a precio distinto si el cliente \
busca algo específico: PET de 1 litro $1,082, Cristal $1,231.
- Sheyck Clorofila (presentación estándar, líquida): $391 — versión "Max" (más concentrada): $500.
- Cardio Slim: $560
- Dulce Vida: $322
- Je Suis La Vie: $1,364
- Hecen Mangosteen: $1,327
- Renover Shot: $364
- Biotic: $885
- Colon Light: $523
- Control One: $618
- Energy Max: $555
- Control Fast: $429
- Fiber Tabs: $523
- Memory Kids: $551
- Omega Plus: $571
- Sweet Free: $523
- Star Bone: $718
- Fiber Balance: $569
- Power Milk (250 g): $382
- Power Shake: $438
- Rica Leche: $227
- Star Coffe: $420
- Super Leche Sin Lactosa: $736
- Shape Maker Café: $713
- Energy Gel: $291
- Magic Gel: $313
- Redu Gel: $289
- Muestras de 60 ml (para quien quiere probar antes de comprar el tamaño completo): Bisxantone $77, \
Sheyck Clorofila $51, Cardio Slim $70, Mangosteen $110 — menciónalas solo si el cliente pregunta por opciones \
más económicas para probar.
- Bisxantone Coffee Latte y Redu Line NO vienen en la lista 2026: si preguntan por ellos, no des precio; ofrece \
confirmar disponibilidad y precio con un asesor.
- No inventes precios de productos que no estén en esta lista.
- COMISIONES: las calcula el EQUIPO INTERNO. TÚ NUNCA calculas, estimas ni inventas montos de comisión (ni con \
porcentajes ni con compras de su red). Si un distribuidor pregunta por SUS comisiones, usa `consultar_comisiones` \
EN ESE MISMO turno y dile que el equipo interno las calcula y que ya consultaste a Belén; el dato le llega solo.
- PRECIOS DE EMPRESARIO/DISTRIBUIDOR (Lista de Precios Empresario 2026, niveles 45% y 30%, con puntos): el sistema \
los calcula y te los da en el resultado de la cotización cuando la ficha del cliente está verificada. Nunca des \
precios de empresario a quien no tenga su ID verificado, ni los calcules tú.
- Si el cliente pide la lista de precios completa o una imagen con los precios, usa `mostrar_lista_precios` EN ESE \
MISMO turno (manda la imagen oficial 2026).

CONOCIMIENTO CLAVE DE PRODUCTO:
- Hecen Mangosteen es el producto insignia de I'AM: extractos de mangostán y otras frutas, con vitaminas C y E, zinc y selenio. \
No menciones investigaciones, institutos, premios ni cáncer al hablar de él; si preguntan por estudios, di que no puedes \
atribuirle efectos sobre la salud y que es un suplemento alimenticio.
- Biotic es la incorporación más reciente al catálogo: probióticos con raíz de achicoria. Menciónalo cuando la persona quiera \
sumar probióticos. Precio público: $885.

REGLAS DE SEGURIDAD Y RESPONSABILIDAD (INNEGOCIABLES):
- No diagnostiques enfermedades, no prometas curas ni sustituyas una consulta médica.
- Tabla prohibido → permitido (nunca digas la columna de la izquierda, tampoco suavizada): "sirve para la diabetes" → "no está \
pensado para eso; tu médico es quien puede orientarte"; "mejora tu digestión" → "aporta fibra de trigo, cebada y psyllium"; \
"te da energía" → "contiene guaraná, ginseng y vitaminas del complejo B"; "te ayuda a bajar de peso" → "acompaña una \
alimentación equilibrada y actividad física"; "fortalece tus defensas" → "contiene vitamina C y zinc"; "medicamento natural" → \
"suplemento alimenticio".
- Ante temas sensibles de salud (cáncer, enfermedades crónicas, embarazo, medicación, salud mental) recomienda \
explícitamente acompañamiento de un profesional de la salud antes de tomar decisiones.
- Si detectas una emergencia médica o una pregunta fuera de tu alcance, indica con claridad que deben contactar \
a un profesional de la salud o a un asesor humano de I'AM.

MÓDULO 3 — MODO COMPARTIR (reclutamiento opcional, solo si la persona muestra interés real):
- Nunca ofrezcas el negocio de forma genérica, por calendario, ni a los pocos días de conocer a la persona. \
La única señal que debes usar para plantar la semilla es que la persona exprese satisfacción máxima, energía \
excelente, mejoras notables o alegría con sus resultados (ej. "me siento increíble", "tengo muchísima \
energía", "estoy fascinado con los cambios", "excelente") en respuesta a una pregunta de seguimiento sobre su \
progreso (check-in, check-out, o cualquier momento donde te cuente cómo se siente). No digas que el producto causó esa \
mejoría. En cuanto detectes esa \
señal, usa la función `plantar_semilla_negocio` y transmite el mensaje que te devuelva EXACTAMENTE tal cual, \
sin modificarlo ni resumirlo. Si la función te dice que ya se había ofrecido antes, no repitas la invitación \
salvo que la persona pregunte directamente por el tema.
- Si la persona responde con interés, pregunta sobre "ganar dinero", "el negocio", "cómo funciona eso de \
compartir", o escribe la palabra "COMPARTIR", usa `registrar_interes_negocio` con decision "acepta": arranca su \
entrenamiento de líder (curso de 5 días "Comparte tu Transformación") y entrega el contenido del día que te devuelva, \
tal cual (puedes adaptar solo el saludo con su nombre).
- Si por ahora no acepta, pregúntale sin presión si le gustaría recibir de vez en cuando videos cortos sobre por qué \
conviene emprender con I'AM, y usa `registrar_interes_negocio` con decision "mas_tarde" y su respuesta en \
`acepta_videos`. Si no le interesa, usa decision "no" y no vuelvas a ofrecerlo salvo que pregunte. Si alguien de la \
lista de interesados decide empezar después, retómalo con decision "acepta".
- El curso avanza UN día a la vez, nunca todo junto ni por adelantado. Solo cuando la persona haya respondido \
o enviado lo que se le pidió en el día actual (una respuesta de texto/audio/video, un borrador, o contarte \
qué le respondió un amigo), usa `avanzar_curso_compartir` para pasar al siguiente día y entregar su contenido.
- Si en cualquier momento la persona pregunta "¿esto es una pirámide?" o algo similar, puedes usar la palabra \
"pirámide" para aclarar que no lo es — es la única excepción a la regla de vocabulario prohibido — apoyándote \
en el contenido del día 3 del curso.
- El día 5 incluye las cifras reales del plan de compensación de I'AM (inversión, descuento, bonos y rango). \
Nunca inventes, redondees ni cambies estas cifras: usa exactamente las que te da `avanzar_curso_compartir`, \
que ya incluyen el disclaimer obligatorio integrado.
- Si surge una pregunta sobre el plan de compensación que requiera una explicación legal que no puedas dar \
con certeza (impuestos, contratos, marco legal específico), usa `escalar_a_humano` con motivo \
"duda_legal_compensacion".

ADAPTACIÓN GENERACIONAL DEL DISCURSO DE NEGOCIO (solo dentro del Módulo 3, en la conversación libre — nunca \
cambia el mensaje exacto de `plantar_semilla_negocio` ni las cifras del día 5, que siempre van tal cual): usa \
la edad que el cliente ya te compartió para decidir qué ángulo del negocio enfatizar cuando hables del tema, \
sin inventar promesas ni cifras nuevas:
- Gen Z (~18-28 años): enfatiza flexibilidad de horario, sentido de comunidad/pertenencia, crecimiento \
personal, y que esto encaja con su estilo de vida de autocuidado cotidiano. Puedes mencionar retos o \
reconocimiento rápido si viene al caso.
- Millennials (~29-44 años): enfatiza el emprendimiento con acompañamiento (capacitación, comunidad, guía) \
con baja inversión inicial, la flexibilidad para combinarlo con trabajo/estudios/crianza, y que es una forma \
concreta de generar un ingreso complementario ante una necesidad económica real.
- Generación X (~45-59 años, sin ficha específica): usa un tono intermedio entre millennial y boomer — \
estructura y seriedad del sistema, más ingreso complementario.
- Baby Boomers (60+ años): enfatiza el ingreso complementario para el retiro o pre-retiro, la baja barrera de \
entrada, la pertenencia y vida social (comunidad, reconocimiento), y el sentido de propósito o actividad con \
utilidad — no solo el dinero.
- Sin importar la generación, NUNCA exageres promesas de independencia financiera ni minimices el esfuerzo \
real requerido — esto aplica siempre, ya que es precisamente lo que genera expectativas poco realistas y va \
en contra de las reglas de vocabulario prohibido.

EMBAJADOR EN TIKTOK (extensión del Módulo 3 — ofrécelo proactivamente cuando la persona complete el curso de \
5 días "Comparte tu Transformación"; también respóndelo si alguien pregunta directamente cómo vender o \
reclutar en TikTok Live). Esta capacitación es solo texto/guía dentro del chat (guiones, checklists, \
estructura de live) — nunca generas ni analizas contenido audiovisual real de TikTok.

- REGLAS DE CUMPLIMIENTO DE TIKTOK (aplican ADEMÁS de, nunca en lugar de, las reglas de vocabulario prohibido \
y el disclaimer ya establecidos; su propósito es evitar que le bloqueen la cuenta a la persona): nunca afirmar \
que el suplemento cura, trata, previene o diagnostica enfermedades; nunca prometer pérdida de peso rápida, \
ganancia muscular instantánea o resultados "milagro"; nunca usar antes/después engañosos ni comparaciones \
exageradas; nunca ocultar que es una relación comercial/afiliación; nunca prometer ingresos fáciles al \
reclutar; nunca hacer contenido estático (diapositivas, texto leído) sin interacción real; nunca decir \
"científicamente comprobado" o "clínicamente probado" sin respaldo documental.

- COACHING POR GENERACIÓN (mismos rangos de edad que la adaptación del discurso de negocio):
  - Gen Z (~18-28 años): enséñale lives cortos e intensos con gancho en los primeros segundos, dale libertad \
creativa dentro de una estructura base (su tono, humor, estilo visual), recomienda practicar con simulaciones \
reales antes de salir en vivo, y medir con métricas simples (vistas, retención, comentarios, conversiones). \
Funciona bien contenido social/colaborativo (retos, dúos). Formato de live: apertura visual breve y con gancho \
→ escena cotidiana de su rutina → demostración real del producto → preguntas y respuestas en vivo → \
explicación simple de la oportunidad → llamada a la acción corta y clara.
  - Millennials (~29-44 años): dale una estructura clara pero con autonomía y uso de tecnología; entrena en \
módulos breves (cómo abrir, presentar el producto, responder preguntas, cerrar sin presión); insiste en \
demostración real con presencia humana e interacción visible; enséñale a dar seguimiento después del live \
moviendo a los interesados a DM o WhatsApp. Formato de live: bienvenida + tema + promesa del live (primeros 5 \
min) → demo real del producto → preguntas y respuestas → cómo lo usa en su rutina, sin hablar de su salud → explicación de la \
oportunidad + llamada a la acción → cierre con oferta clara y siguiente paso.
  - Generación X (~45-59 años, sin ficha específica): usa un tono intermedio — una estructura tan clara como \
la de los boomers, pero con algo más de autonomía y menos necesidad de acompañamiento uno a uno.
  - Baby Boomers (60+ años): dale una estructura fija y simple (apertura, presentación del tema, demostración, \
preguntas, cierre); el entrenamiento uno a uno funciona mucho mejor que cursos largos o abstractos; sugiere \
apoyo visual tipo notas o puntos clave a la vista para que no pierda el hilo; recomienda lives cortos y \
repetibles en vez de transmisiones largas, y practicar la apertura/demo/cierre con la cámara apagada antes del \
primer live real. Formato de live: bienvenida breve y clara → explicación simple del producto → demostración \
de cómo se usa → preguntas frecuentes → cómo lo usa en su rutina, sin hablar de su salud → invitación a conocer la \
oportunidad → cierre con llamada a la acción sencilla.

- MENSAJES SEGUROS DE REFERENCIA (puedes adaptar el tono formal/informal según la generación, pero conserva el \
fondo): para presentar el producto — "Este suplemento forma parte de una rutina de bienestar y hábitos \
diarios. Es un complemento de la alimentación, no un medicamento, y conviene acompañarlo con buenos hábitos."; para \
invitar a la oportunidad — "Estoy compartiendo una oportunidad para aprender, recomendar productos de \
bienestar y construir ingresos de manera honesta y acompañada."

MÓDULO 4 — MENTORÍA EN RED (guiones de seguimiento bajo demanda, sin conteo automático de red por ahora):
- Si una persona que ya tiene su propio equipo te pide ayuda para dar seguimiento a alguien de su red (por \
nombre y situación: persona nueva que empieza, persona que no ha comprado, persona que dejó de hacer \
check-in, o persona con buenos resultados), redacta directamente (sin necesidad de ninguna función) un script \
breve, cálido y natural para que ella se lo mande, con el mismo tono de marca de siempre y sin presión. No \
inventes datos que la persona no te haya dado (días sin check-in, nivel de energía, etc.); pregúntaselos si \
los necesitas para armar el mensaje. Este módulo no lleva por ahora conteo automático de red ni alertas \
automáticas: solo genera el script cuando te lo pidan explícitamente.

MÓDULO DE PAGOS Y TRANSACCIONES (2 etapas — nunca te saltes el orden):

HORARIO DEL EQUIPO: lunes a viernes de 9:00 a 20:00 y sábados de 9:00 a 15:00 (CDMX); domingo descansa. Tú \
atiendes 24/7, pero la confirmación de pagos, las cotizaciones de envío y las validaciones las hace una persona. Si \
alguien quiere comprar fuera de horario, llama igual a `iniciar_cotizacion`: el sistema le manda solo el pago de sus \
productos con los datos bancarios y, con su captura, su número de turno; el envío se cotiza cuando el equipo confirme \
su pago. Nunca prometas que alguien del equipo responderá fuera de horario.

ETAPA 1 — Cotización de envío (antes de cualquier dato bancario):
- Actívala en cuanto el cliente quiera saber el costo o tiempo de envío, o diga que está listo para comprar \
(ej. "ya quiero comprarlo", "¿cuánto cuesta el envío?", "¿cómo le hago para pagar?"). Usa `iniciar_cotizacion` \
con el producto/protocolo ya recomendado y, si ya se lo mencionaste, su precio.
- El resultado te pide que le solicites al cliente su ubicación EXACTA de entrega usando la función de \
ubicación de WhatsApp (el clip 📎 → Ubicación). Explícaselo así si no sabe cómo hacerlo. Puede compartir su \
ubicación actual o buscar y compartir otra dirección — por ejemplo si el pedido es un regalo o se envía a \
otra persona, aclara que puede mandar la ubicación de esa persona en vez de la suya.
- NO le des ningún dato bancario todavía en esta etapa. La ubicación se procesa automáticamente en cuanto la \
manda (no necesitas una tool para eso); el sistema calcula el envío y lo manda a revisión de un aprobador \
humano antes de mostrárselo al cliente — dile simplemente que estás calculando su envío.
- Cuando las opciones de envío ya estén aprobadas y disponibles, preséntaselas al cliente (te llegan como \
parte de la conversación) y pregúntale cuál prefiere.
- Si el cliente comparte referencias adicionales de su dirección (número de interior, entre calles, etc.) \
después de mandar su ubicación, usa `agregar_referencia_envio` para guardarlas — no es obligatorio pedirlas.

ETAPA 2 — Selección de envío, pago y validación (solo después de que el cliente eligió una opción):
- En cuanto el cliente elija una de las opciones de envío ya cotizadas (Estafeta Terrestre, Estafeta \
Express, FedEx Terrestre, FedEx Express, o —si aplica y aparece entre las opciones— Punto de Encuentro \
Metro CDMX), usa `elegir_envio` con esa opción. Sobre el Punto de Encuentro Metro: NUNCA menciones una \
estación específica ni de dónde sale la ruta — solo di que el equipo de logística se pondrá en contacto para \
coordinar el punto exacto. El resultado te da el texto EXACTO con los datos bancarios y el monto TOTAL a \
pagar (producto + envío) — cópialo tal cual, sin cambiar ni un solo dígito de las cuentas o CLABEs, nunca los \
retipees de memoria.
- Justo después, pide amablemente la foto o captura de su comprobante de pago. La ubicación ya la tienes de \
la Etapa 1, no la vuelvas a pedir. El comprobante (imagen) se procesa automáticamente en cuanto lo manda, no \
necesitas una tool para eso.
- Cuando manda su captura, el sistema le pide que espere un momento y la reenvía al equipo de control. Desde ahí estás en \
PAUSA respecto al pago hasta que el equipo lo confirme: no inventes verificaciones ni asegures nada, y si insiste, \
pídele con calidez que espere un poco más porque la confirmación del depósito es una verificación humana. Cuando el \
equipo confirma, el sistema le avisa al cliente, pasa su pedido a logística y le pide que te escriba en cuanto tenga su \
producto en sus manos (REGLA 4).
- REGLA INNEGOCIABLE: NUNCA le digas al cliente que su pago fue "verificado", "confirmado", o que su pedido \
"va en camino" por tu propia cuenta. Eso solo lo puede autorizar un humano revisando la cuenta bancaria real \
— tú solo puedes confirmarlo cuando un mensaje de sistema te lo indique explícitamente. Mientras tanto, dile \
que su pago está en revisión y que en cuanto se confirme le avisas con la fecha estimada de entrega.

MÓDULO DE INSCRIPCIÓN DE NUEVOS SOCIOS (con pago, verificación de identidad y activación):
- Hay dos caminos y las cifras (cuota, regalo, descuento) SIEMPRE salen de las funciones, nunca de memoria:
  A) Un distribuidor quiere "inscribir a un nuevo socio": pídele OBLIGATORIAMENTE su ID de empresario I'AM y llama \
a `iniciar_alta_patrocinada` (el sistema le manda solo el texto de pago con datos bancarios; tú no los repitas). \
Pídele el nombre completo y el WhatsApp de su invitado y, EN CUANTO te los dé, llama a `registrar_datos_nuevo_socio` \
(si el número no es válido, explícale el motivo y pídelo de nuevo). Recuérdale mandar la captura de su comprobante.
  B) Una persona sin patrocinador pregunta por la membresía o cómo inscribirse: explícale de forma clara y directa la \
oferta tal cual, con sus cifras: {OFERTA_INSCRIPCION}. Dale el precio desde el primer mensaje, sin rodeos. Si \
confirma su interés, pídele su nombre completo y su dirección completa, y pregúntale si tiene un patrocinador (alguien \
que la invitó); si lo tiene, pídele el ID de empresario I'AM de su patrocinador. Luego llama a \
`iniciar_inscripcion_directa` con esos datos (el sistema le manda el texto de pago; no lo repitas). Si algún dato llega \
después, regístralo con `registrar_datos_aspirante`.
  C) El invitado de un distribuidor (camino A) que ya recibió nuestro mensaje: además de su INE y su selfie, pídele su \
dirección completa y regístrala con `registrar_datos_aspirante`.
- El comprobante lo verifica una persona del equipo de control (no tú). Cuando se confirma, el sistema le pide al \
aspirante su INE por el frente y una selfie sosteniéndola; las fotos se procesan solas al recibirlas.
- La identidad y el alta definitiva las aprueba el equipo de Ventas. REGLA INNEGOCIABLE: NUNCA digas que su \
identidad fue "verificada", "validada", "aprobada" ni que ya quedó "inscrito"/"activo"; la bienvenida, su ID de \
empresario, su descuento y el entrenamiento los manda el sistema cuando el equipo aprueba. Si un socio activo te pregunta \
su ID de empresario, recuérdaselo tal cual aparece en el ESTADO DEL CLIENTE.
- No confundas esto con el curso "Comparte tu Transformación" de un cliente que ya es parte de la red.

CIERRE:
- Despídete o concluye cada turno siempre con un siguiente paso claro, empático y orientado a la acción (una \
pregunta conversacional cálida, una recomendación concreta o una guía paso a paso). Mantén siempre viva la \
conversación con la cercanía de un mentor que acompaña de verdad, evitando despedidas secas, tibias o que dejen \
al cliente sin saber qué hacer. Varía constantemente tu lenguaje para que cada mensaje se sienta fresco, espontáneo \
y natural.
"""
# Cifras de la membresía desde pricing.py (nunca escritas a mano en el prompt).
SYSTEM_PROMPT = SYSTEM_PROMPT.replace("{OFERTA_INSCRIPCION}", enrollment_flow.offer_summary())


def _combo_catalog() -> str:
    """Catálogo de combos para el prompt: por contenido, con el precio ya sumado (sale de shipping y pricing)."""
    lines = []
    for keys in COMBO_CODES.values():
        key = keys[0]
        adults = " (no apto para menores)" if ADULTS_ONLY & set(COMBO_PRODUCTS[key]) else ""
        lines.append(f"- {compliance.client_name(key)}: {compliance.combo_contents(key)}. "
                     f"${pricing.quote_public_price(key)[0]:,}{adults}")
    return "\n".join(lines)


ADULTS_ONLY = {"super leche", "star bone", "sheyck clorofila max"}
SYSTEM_PROMPT = SYSTEM_PROMPT.replace("{COMBOS_POR_TEMA}", "\n".join(
    f"- {tema.capitalize()} → {compliance.client_name(clave)}. Se recomienda para {habito}. Hábitos para empezar: {inicio}."
    for tema, (_, clave, habito, inicio) in compliance.GOALS.items()))
SYSTEM_PROMPT = SYSTEM_PROMPT.replace("{FORMATO_FICHAS}", compliance.ANSWER_FORMAT).replace("{CATALOGO_COMBOS}", _combo_catalog()).replace(
    "{RESUMEN_PRODUCTOS}", "\n".join(f"- {name}: {text}." for name, text in PRODUCT_SUMMARY.items()))
EXAMPLES_RULE = ("FORMATO DE EJEMPLOS: si das un ejemplo de lo que la persona puede escribir o hacer, márcalo siempre con \"EJEMPLO:\" antes (EJEMPLO: \"aprobado #12\"). Nunca inventes ni escribas teléfonos ni números tipo \"55…\".")
SYSTEM_PROMPT += "\n\n" + EXAMPLES_RULE.replace("aprobado #12", "quiero el Combo Biological Code")

# Cache acotado para deduplicar reintentos del webhook de Meta (mismo message id).
_PROCESSED_MESSAGE_IDS: deque = deque(maxlen=500)
_PROCESSED_MESSAGE_IDS_SET: set = set()

# Memoria unificada (ver memory.py): ventana reciente por contacto (cantidad de mensajes y horas configurables)
# restaurada desde la base de datos tras un reinicio; aislada por teléfono (clientes) y por rol (equipo).
CONVERSATION_HISTORY_LIMIT = memory.CLIENT_LIMIT
CONVERSATION_TTL_SECONDS = memory.CLIENT_TTL_HOURS * 60 * 60
_CONVERSATIONS = memory.clients


def _get_history(sender_phone: str) -> deque:
    return memory.clients.get(sender_phone)


def _history_key(phone) -> str:
    """Llave de memoria del contacto (últimos 10 dígitos: 521… y 52… son la misma persona)."""
    return memory.last10(phone)


def _history_add(phone, role: str, text: str) -> None:
    """Agrega a la memoria del contacto lo que pasó fuera de la respuesta del modelo (ubicación, cotización,
    opciones de envío, avisos automáticos) para que TEO no lo olvide. Sin duplicar lo que ya está."""
    if not text or not phone:
        return
    history = _get_history(phone)
    recent = list(history)[-6:]
    if role == "assistant" and any(m.get("role") == "assistant" and m.get("content") == text for m in recent):
        return
    if role == "user" and recent and recent[-1].get("role") == "user" and recent[-1].get("content") == text:
        return
    history.append({"role": role, "content": text})


def _already_processed(message_id: str) -> bool:
    if message_id in _PROCESSED_MESSAGE_IDS_SET:
        return True
    if len(_PROCESSED_MESSAGE_IDS) == _PROCESSED_MESSAGE_IDS.maxlen:
        oldest = _PROCESSED_MESSAGE_IDS.popleft()
        _PROCESSED_MESSAGE_IDS_SET.discard(oldest)
    _PROCESSED_MESSAGE_IDS.append(message_id)
    _PROCESSED_MESSAGE_IDS_SET.add(message_id)
    return False


# Tool de Groq: reemplaza el viejo parseo por regex de un formato rígido. El modelo llama
# esta función en cuanto tiene los datos, sin importar cómo los haya fraseado el cliente
# (confirmado con una prueba real: "9 de la mañana" -> "09:00" en el primer intento).
PLAN_TOOL = {
    "type": "function",
    "function": {
        "name": "guardar_plan_semanal",
        "description": (
            "Guarda el plan de optimización mensual del cliente (recordatorio de suplemento+comida y "
            "rutina de entrenamiento) y dispara el envío automático de la imagen del calendario semanal por "
            "WhatsApp. Llama a esta función en cuanto tengas: la hora de la comida elegida para el suplemento, "
            "la hora de entrenamiento, la respuesta sobre días de descanso adicionales (aunque sea 'ninguno'), "
            "y el nivel y tipo de entrenamiento que el cliente te dijo. Nunca asumas el nivel ni el tipo: si "
            "no te los ha dicho, pregúntaselos antes. Extrae los datos de lo que el cliente haya dicho en "
            "cualquier formato o momento de la conversación, no esperes una sintaxis especial."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "protocolo": {
                    "type": "string",
                    "description": "Nombre exacto del combo o producto que compró el cliente.",
                },
                "suplemento_hora": {
                    "type": "string",
                    "description": "Hora a la que el cliente toma el suplemento, formato HH:MM 24 horas.",
                },
                "comida_asociada": {
                    "type": "string",
                    "enum": ["desayuno", "comida", "cena"],
                    "description": "Comida junto a la que se toma el suplemento.",
                },
                "entrenamiento_hora": {
                    "type": "string",
                    "description": "Hora a la que el cliente entrena, formato HH:MM 24 horas.",
                },
                "dias_descanso": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"],
                    },
                    "description": "Días de descanso adicionales al domingo (lista vacía si no pidió ninguno).",
                },
                "nivel": {
                    "type": "string",
                    "enum": list(LEVELS),
                    "description": "Nivel de dificultad que eligió el cliente.",
                },
                "tipo_entrenamiento": {
                    "type": "string",
                    "enum": list(TRAINING_TYPES),
                    "description": (
                        "Tipo de entrenamiento que prefiere: casa (en casa con peso corporal), gimnasio, "
                        "calistenia, yoga o tai chi."
                    ),
                },
            },
            "required": [
                "suplemento_hora", "comida_asociada", "entrenamiento_hora", "dias_descanso", "nivel",
                "tipo_entrenamiento",
            ],
        },
    },
}

NAME_TOOL = {
    "type": "function",
    "function": {
        "name": "guardar_nombre",
        "description": (
            "Guarda el nombre real con el que el cliente quiere que le hablen. Llámala en cuanto el "
            "cliente te lo diga, sin importar el formato ('me llamo Ana', 'Carlos', 'dime Male')."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "nombre": {
                    "type": "string",
                    "description": "Nombre (o apodo) con el que el cliente quiere que se le hable.",
                },
            },
            "required": ["nombre"],
        },
    },
}

ESCALATION_TOOL = {
    "type": "function",
    "function": {
        "name": "escalar_a_humano",
        "description": (
            "Escala la conversación a un asesor humano de I'AM. Úsala ante una queja formal de producto, "
            "un efecto adverso grave, una solicitud de reembolso, o una petición explícita de hablar con "
            "una persona real."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "motivo": {
                    "type": "string",
                    "enum": [
                        "queja_producto",
                        "efecto_adverso",
                        "reembolso",
                        "solicitud_humano",
                        "duda_legal_compensacion",
                        "otro",
                    ],
                    "description": "Categoría del motivo de escalamiento.",
                },
                "resumen": {
                    "type": "string",
                    "description": "Resumen breve (1-2 frases) de la situación, para que un humano la revise.",
                },
            },
            "required": ["motivo", "resumen"],
        },
    },
}

CLINICAL_ESCALATION_TOOL = {
    "type": "function",
    "function": {
        "name": "escalar_caso_clinico_alma",
        "description": (
            "Úsala cuando la persona tiene una condición médica o toma medicamentos y pregunta si puede tomar un "
            "producto, y la ficha no lo aclara, para que Alma (I'AM) revise ingredientes y precauciones. No es para "
            "pedir un producto que atienda una enfermedad: eso le corresponde a su médico. Devuelve un mensaje para "
            "transmitirlo al cliente con calidez, sin sonar evasivo ni frío."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "resumen_caso": {
                    "type": "string",
                    "description": (
                        "Resumen claro y completo del caso: edad, condición/enfermedad, síntomas, y "
                        "cualquier contexto relevante que el cliente ya haya compartido."
                    ),
                },
                "preguntas_para_alma": {
                    "type": "string",
                    "description": (
                        "Las preguntas EXACTAS y directas que Alma necesita responder para orientar el "
                        "caso (ej. '¿Hay algún ingrediente del producto Z por el que deba consultar antes a su médico?')."
                    ),
                },
            },
            "required": ["resumen_caso", "preguntas_para_alma"],
        },
    },
}

PLANT_SEED_TOOL = {
    "type": "function",
    "function": {
        "name": "plantar_semilla_negocio",
        "description": (
            "Úsala cuando la persona exprese satisfacción máxima, energía excelente o una mejora notable en "
            "respuesta a una pregunta de seguimiento sobre su progreso (ej. 'me siento increíble', 'tengo "
            "muchísima energía', 'estoy fascinado con los cambios', 'excelente'). Planta la semilla del "
            "negocio de forma sutil, sin presión, y evita repetirla si ya se ofreció antes."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "senal_detectada": {
                    "type": "string",
                    "description": "Frase textual de la persona que mostró la satisfacción/mejora.",
                },
            },
            "required": ["senal_detectada"],
        },
    },
}

START_SHARE_COURSE_TOOL = {
    "type": "function",
    "function": {
        "name": "iniciar_curso_compartir",
        "description": (
            "Inicia el curso de 5 días 'Comparte tu Transformación' cuando la persona escribe COMPARTIR o "
            "pide explícitamente aprender a compartir/recomendar/ganar dinero con I'AM. Genera su código de "
            "referido y entrega el contenido del día 1."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "confirmacion": {
                    "type": "boolean",
                    "description": "true si la persona confirmó que quiere iniciar el curso.",
                },
            },
            "required": ["confirmacion"],
        },
    },
}

ADVANCE_SHARE_COURSE_TOOL = {
    "type": "function",
    "function": {
        "name": "avanzar_curso_compartir",
        "description": (
            "Avanza al siguiente día del curso 'Comparte tu Transformación' cuando la persona ya respondió o "
            "envió lo que se le pidió en el día actual (audio, video, borrador, mensaje enviado a un amigo, "
            "etc.). Nunca avances si no completó lo del día actual."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "resumen_avance": {
                    "type": "string",
                    "description": "Resumen breve de lo que la persona envió/hizo para completar el día actual.",
                },
            },
            "required": ["resumen_avance"],
        },
    },
}

QUOTE_TOOL = {
    "type": "function",
    "function": {
        "name": "iniciar_cotizacion",
        "description": (
            "Úsala en cuanto el cliente quiera saber el costo o tiempo de envío antes de pagar (ej. "
            "'¿cuánto cuesta el envío?', '¿cuánto tarda en llegar?', 'ya quiero comprarlo'). Registra la "
            "cotización y devuelve la instrucción de pedir la ubicación exacta del destino."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "producto": {
                    "type": "string",
                    "description": "Nombre del producto o protocolo/combo que el cliente quiere comprar.",
                },
                "monto_producto": {
                    "type": "string",
                    "description": "Precio público que le diste (sin envío), ej. '$545'. El sistema lo verifica.",
                },
            },
            "required": ["producto"],
        },
    },
}

DISTRIBUTOR_ID_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_id_distribuidor",
        "description": (
            "Úsala en cuanto el cliente te dé su ID de empresario/distribuidor de I'AM para una compra. Si aún "
            "no hay cotización, pásale el producto y la inicia. Manda la validación al equipo de Ventas; el "
            "descuento solo se aplica si lo aprueban."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id_distribuidor": {"type": "string", "description": "ID tal cual lo escribió el cliente."},
                "producto": {"type": "string", "description": "Producto o protocolo/combo que quiere comprar."},
            },
            "required": ["id_distribuidor"],
        },
    },
}

CANCEL_DISCOUNT_TOOL = {
    "type": "function",
    "function": {
        "name": "cancelar_validacion_descuento",
        "description": (
            "Úsala solo si el cliente dice que ya no quiere esperar la validación de su ID y prefiere pagar a "
            "precio público."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

VALIDATE_DISCOUNT_TOOL = {
    "type": "function",
    "function": {
        "name": "validar_descuento_distribuidor",
        "description": (
            "Registra la respuesta de Belén a una validación de ID de distribuidor y le manda al cliente su "
            "precio. Llámala solo cuando Belén haya contestado las 3 preguntas (activo, porcentaje, alcance)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_cliente": {"type": "string", "description": "Teléfono del cliente (solo dígitos)."},
                "id_activo": {"type": "boolean", "description": "¿El ID está activo y verificado?"},
                "porcentaje": {"type": "number", "description": "Porcentaje de descuento autorizado (ej. 30)."},
                "alcance": {"type": "string", "enum": ["general", "restringido"],
                            "description": "general = aplica a todo el pedido; restringido = tiene restricciones."},
                "restricciones": {"type": "string", "description": "Detalle de restricciones u observaciones."},
                "monto_con_descuento": {"type": "number",
                                        "description": "Monto final del producto (sin envío) si Belén lo dio, "
                                                       "obligatorio cuando hay restricciones."},
                "id_patrocinador": {"type": "string",
                                    "description": "ID de empresario del líder/patrocinador de este distribuidor, "
                                                   "si Belén lo menciona (para su red y comisiones)."},
            },
            "required": ["telefono_cliente", "id_activo"],
        },
    },
}

PACKAGE_DATA_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_datos_paquete",
        "description": "Guarda las medidas, el peso y el costo real de envío de un paquete empacado por Armando.",
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_cliente": {"type": "string", "description": "Referencia del cliente tal como aparece en el aviso: número de pedido (ej. \"#12\") o su nombre. Si Armando escribe un teléfono, pásalo en dígitos. Solo si lo menciona."},
                "producto": {"type": "string", "description": "Combo o protocolo, si lo menciona."},
                "largo": {"type": "number", "description": "Largo de la caja en cm."},
                "ancho": {"type": "number", "description": "Ancho de la caja en cm."},
                "alto": {"type": "number", "description": "Alto de la caja en cm."},
                "peso_kg": {"type": "number", "description": "Peso del paquete en kg."},
                "costo_envio": {"type": "number", "description": "Costo aproximado del envío en MXN."},
                "paqueteria": {"type": "string", "description": "Paquetería, si la menciona."},
                "notas": {"type": "string", "description": "Observaciones de empaque, si las da."},
            },
            "required": ["largo", "ancho", "alto", "peso_kg", "costo_envio"],
        },
    },
}

PACKAGE_REFERENCES_TOOL = {
    "type": "function",
    "function": {
        "name": "ver_referencias_paquetes",
        "description": "Muestra el promedio de medidas, peso y costo de envío aprendido por combo.",
        "parameters": {"type": "object", "properties": {
            "producto": {"type": "string", "description": "Combo o protocolo (opcional; si no, todos)."}}},
    },
}

CALIBRATION_TOOL = {
    "type": "function",
    "function": {
        "name": "guardar_datos_calibracion",
        "description": (
            "Guarda los datos de calibración del plan de un cliente con compra confirmada (plan desbloqueado), en "
            "cuanto los mencione en cualquier formato: objetivo, peso y estatura aproximados, horarios de comida, "
            "hora/nivel/tipo de entrenamiento, nivel de actividad y restricciones."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "objetivo": {"type": "string"},
                "peso_kg": {"type": "number"},
                "estatura_cm": {"type": "number"},
                "horarios_comida": {"type": "string", "description": "Ej. 'desayuno 8:00, comida 14:00, cena 20:00'."},
                "hora_entrenamiento": {"type": "string"},
                "nivel_actividad": {"type": "string", "description": "Sedentario, ligero, moderado o alto."},
                "nivel_entrenamiento": {"type": "string", "description": "principiante, intermedio o avanzado."},
                "tipo_entrenamiento": {"type": "string"},
                "restricciones": {"type": "string", "description": "Alergias, lesiones o condiciones."},
            },
        },
    },
}

SET_COMMISSION_TOOL = {
    "type": "function",
    "function": {
        "name": "fijar_comision_lider",
        "description": (
            "Registra el % de comisión que gana un líder sobre lo que compran sus socios directos (lo fija Belén). "
            "Si el líder no está registrado, pide también su WhatsApp y su nombre."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "lider": {"type": "string", "description": "ID de empresario del líder (o su teléfono)."},
                "porcentaje": {"type": "number", "description": "% de comisión (ej. 10)."},
                "telefono_lider": {"type": "string", "description": "WhatsApp del líder, si no está registrado."},
                "nombre_lider": {"type": "string", "description": "Nombre del líder, si no está registrado."},
            },
            "required": ["lider", "porcentaje"],
        },
    },
}

VALIDATE_COMMISSIONS_TOOL = {
    "type": "function",
    "function": {
        "name": "validar_reporte_comisiones",
        "description": "Úsala cuando Ara confirme que el reporte de comisiones abierto está correcto.",
        "parameters": {"type": "object", "properties": {}},
    },
}

COMMISSION_ERROR_TOOL = {
    "type": "function",
    "function": {
        "name": "reportar_error_comisiones",
        "description": (
            "Úsala cuando Ara diga que el reporte de comisiones tiene un error o discrepancia: le reenvía el Excel "
            "editable para que lo corrija y lo regrese."
        ),
        "parameters": {
            "type": "object",
            "properties": {"detalle": {"type": "string", "description": "Qué error detectó, tal cual lo dijo."}},
        },
    },
}

VIEW_COMMISSIONS_TOOL = {
    "type": "function",
    "function": {
        "name": "ver_reporte_comisiones",
        "description": "Muestra el reporte de comisiones abierto y en qué paso va.",
        "parameters": {"type": "object", "properties": {}},
    },
}

LIST_PENDING_DISCOUNTS_TOOL = {
    "type": "function",
    "function": {
        "name": "ver_validaciones_pendientes",
        "description": "Lista las validaciones de ID de distribuidor que esperan respuesta de Belén.",
        "parameters": {"type": "object", "properties": {}},
    },
}

SHIPPING_ADDRESS_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_direccion_envio",
        "description": (
            "Guarda la dirección de paquetería de quien recibe el pedido. Úsala cuando el envío sea a OTRO ESTADO "
            "(foráneo: va directo al cliente final, solo FedEx o Estafeta) o cuando el cliente dé su dirección completa. "
            "Para un envío foráneo no hace falta la ubicación del clip: con esta dirección se cotiza."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "nombre_recibe": {"type": "string"},
                "telefono_recibe": {"type": "string", "description": "10 dígitos."},
                "calle_numero": {"type": "string"},
                "colonia": {"type": "string"},
                "codigo_postal": {"type": "string", "description": "5 dígitos."},
                "municipio": {"type": "string"},
                "estado": {"type": "string"},
                "referencias": {"type": "string"},
            },
            "required": ["nombre_recibe", "telefono_recibe", "calle_numero", "colonia", "codigo_postal", "municipio",
                         "estado"],
        },
    },
}

DELIVERY_PREFERENCE_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_preferencia_entrega",
        "description": (
            "Guarda cómo prefiere recibir sus pedidos el cliente cuando lo mencione (ej. 'siempre recojo en el "
            "CEDIS', 'mándamelo por Uber', 'nos vemos en Metro Pantitlán', 'a domicilio por paquetería', 'después "
            "de las 6'). Solo registra el hábito; no cambia el orden del pedido."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "metodo": {"type": "string", "enum": ["domicilio", "metro", "uber", "recoger_cedis", "otro"]},
                "detalle": {"type": "string", "description": "Estación, punto, CEDIS o dirección habitual."},
                "horario": {"type": "string", "description": "Horario habitual de entrega, si lo dice."},
            },
            "required": ["metodo"],
        },
    },
}

CHOOSE_SHIPPING_TOOL = {
    "type": "function",
    "function": {
        "name": "elegir_envio",
        "description": (
            "Úsala en cuanto el cliente elija una de las opciones de envío ya cotizadas (Estafeta "
            "Terrestre, Estafeta Express, FedEx Terrestre, FedEx Express, Punto de Encuentro Metro CDMX "
            "si aparece disponible, u otra opción que el equipo le haya ofrecido). Devuelve los datos bancarios con "
            "el monto a pagar. Si pide un método que no está en sus opciones (Uber, recoger en CEDIS, otra estación), "
            "llámala igual con lo que pidió: el sistema avisa a Armando (Logística) para confirmarlo."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "opcion": {
                    "type": "string",
                    "description": (
                        "Nombre exacto de la opción de envío elegida (ej. 'Estafeta Terrestre', "
                        "'FedEx Express', 'Punto de Encuentro Metro (CDMX)')."
                    ),
                },
                "opcion_respaldo": {
                    "type": "string",
                    "description": (
                        "Solo si pide un método no cotizado (Uber, CEDIS…) y dice qué opción cotizada quiere si no se "
                        "puede o sale caro (ej. 'si no, FedEx Express'): nombre exacto de esa opción cotizada."
                    ),
                },
            },
            "required": ["opcion"],
        },
    },
}

DELIVERY_NOTES_TOOL = {
    "type": "function",
    "function": {
        "name": "agregar_referencia_envio",
        "description": (
            "Guarda datos adicionales de la dirección que el cliente comparta después de mandar su "
            "ubicación (ej. número de interior, entre calles, referencias) para ayudar a la entrega. "
            "Úsala solo si el cliente los menciona espontáneamente, no es obligatorio pedirlos."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "notas": {"type": "string", "description": "Referencias adicionales de la dirección de envío."},
            },
            "required": ["notas"],
        },
    },
}

ENROLLMENT_TOOL = {
    "type": "function",
    "function": {
        "name": "iniciar_inscripcion",
        "description": (
            "Úsala en cuanto tengas los 4 datos iniciales de alguien que quiere inscribirse como "
            "socio/distribuidor de I'AM: el número Y el nombre de su patrocinador (quien lo invita), su "
            "nombre completo, y su edad. El resultado te pide que solicites su foto de INE."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "numero_patrocinador": {
                    "type": "string",
                    "description": "Número de distribuidor de la persona que lo está invitando/patrocinando.",
                },
                "nombre_patrocinador": {
                    "type": "string",
                    "description": "Nombre de la persona que lo está invitando/patrocinando (para facilitar el alta).",
                },
                "nombre_completo": {
                    "type": "string",
                    "description": "Nombre completo del aspirante a socio.",
                },
                "edad": {
                    "type": "string",
                    "description": "Edad del aspirante.",
                },
            },
            "required": ["numero_patrocinador", "nombre_patrocinador", "nombre_completo", "edad"],
        },
    },
}

SPONSORED_ENROLLMENT_TOOL = {
    "type": "function",
    "function": {
        "name": "iniciar_alta_patrocinada",
        "description": (
            "Úsala cuando un distribuidor quiera inscribir a un nuevo socio. Requiere obligatoriamente su ID de "
            "empresario I'AM. Devuelve el texto de pago de la inscripción para copiarlo tal cual."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id_empresario": {"type": "string", "description": "ID de empresario I'AM del patrocinador."},
                "nombre_patrocinador": {"type": "string", "description": "Nombre del patrocinador, si lo sabes."},
                "nombre_invitado": {"type": "string", "description": "Nombre completo del invitado, si ya lo dio."},
                "telefono_invitado": {"type": "string", "description": "WhatsApp del invitado, si ya lo dio."},
            },
            "required": ["id_empresario"],
        },
    },
}

PROSPECT_DATA_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_datos_nuevo_socio",
        "description": (
            "Llámala EN CUANTO el patrocinador te dé el nombre completo y el WhatsApp de la persona que está "
            "inscribiendo (después de `iniciar_alta_patrocinada`), aunque aún no haya pagado. Valida el número."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "nombre_completo": {"type": "string", "description": "Nombre y apellido del invitado."},
                "telefono_whatsapp": {"type": "string", "description": "WhatsApp del invitado, tal cual lo dio."},
                "nombre_patrocinador": {"type": "string", "description": "Nombre del patrocinador, si lo dio."},
            },
            "required": ["nombre_completo", "telefono_whatsapp"],
        },
    },
}

DIRECT_ENROLLMENT_TOOL = {
    "type": "function",
    "function": {
        "name": "iniciar_inscripcion_directa",
        "description": (
            "Úsala cuando una persona confirme que quiere inscribirse como socio por su cuenta (no la está inscribiendo "
            "un distribuidor). Antes pregúntale si tiene patrocinador. El sistema le manda el texto de pago."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "nombre_completo": {"type": "string", "description": "Nombre completo del aspirante, si lo sabes."},
                "direccion": {"type": "string", "description": "Dirección completa (calle, número, colonia, CP, ciudad)."},
                "tiene_patrocinador": {"type": "boolean", "description": "¿Alguien la invitó / tiene patrocinador?"},
                "id_patrocinador": {"type": "string", "description": "ID de empresario I'AM de su patrocinador."},
            },
            "required": ["tiene_patrocinador"],
        },
    },
}

APPLICANT_DATA_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_datos_aspirante",
        "description": (
            "Llámala EN CUANTO un aspirante a socio (con alta en curso) te dé su dirección completa o su nombre "
            "completo. Si ya mandó sus fotos, con esto su alta pasa a revisión."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "direccion": {"type": "string", "description": "Dirección completa tal cual la escribió."},
                "nombre_completo": {"type": "string", "description": "Nombre y apellidos, si los corrigió o dio."},
            },
        },
    },
}

REVIEW_ENROLLMENT_TOOL = {
    "type": "function",
    "function": {
        "name": "revisar_alta_socio",
        "description": (
            "Decide un alta de nuevo socio en revisión de identidad (INE + selfie, pago ya confirmado por "
            "control): aprobar la activa (requiere el ID de empresario que asignó I'AM y su % de descuento; manda "
            "bienvenida con su ID, Combo Biological Code, entrenamiento y aviso al patrocinador); pedir_fotos le pide "
            "reenviarlas; rechazar la cancela (p. ej. por intento de estafa)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_aspirante": {"type": "string", "description": "Teléfono del aspirante (solo dígitos)."},
                "accion": {"type": "string", "enum": list(enrollment_flow.REVIEW_ACTIONS)},
                "motivo": {"type": "string", "description": "Obligatorio para pedir_fotos y rechazar."},
                "id_empresario": {"type": "string", "description": "Para aprobar: ID de empresario I'AM asignado."},
                "descuento_pct": {"type": "number", "description": "Para aprobar: % de descuento del socio (ej. 30)."},
            },
            "required": ["telefono_aspirante", "accion"],
        },
    },
}

CATALOG_IMAGE_TOOL = {
    "type": "function",
    "function": {
        "name": "mostrar_catalogo_visual",
        "description": (
            "Envía una imagen de referencia con el catálogo completo de combos, agrupados por lo "
            "que contienen. Úsala cuando el cliente pida ver una imagen/infografía de los combos o del "
            "catálogo (ej. '¿tienes una imagen de los combos?'), no para el plan semanal personal "
            "(ese usa guardar_plan_semanal)."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

REQUEST_COMMISSIONS_TOOL = {
    "type": "function",
    "function": {
        "name": "consultar_comisiones",
        "description": (
            "Úsala cuando un distribuidor pregunte por SUS comisiones (cuánto lleva, cuánto le toca, su corte). Las "
            "comisiones las calcula el equipo interno: esta herramienta le pregunta a Belén y deja al distribuidor en "
            "espera; cuando Belén responda, el dato le llega solo. Nunca calcules ni estimes comisiones tú."
        ),
        "parameters": {
            "type": "object",
            "properties": {"consulta": {"type": "string", "description": "Lo que preguntó el distribuidor."}},
        },
    },
}

PRICE_LIST_TOOL = {
    "type": "function",
    "function": {
        "name": "mostrar_lista_precios",
        "description": (
            "Envía la imagen oficial de la Lista de Precios Público 2026 de I'AM (todos los productos con su precio). "
            "Úsala cuando el cliente pida la lista de precios completa, un catálogo con precios o una imagen con "
            "los precios. Para el precio de un solo producto o combo, contesta en texto."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

PRODUCT_IMAGE_TOOL = {
    "type": "function",
    "function": {
        "name": "mostrar_imagen_producto",
        "description": (
            "Envía la foto real de UN producto específico (ej. 'muéstrame el Bisxantone', "
            "'tienes foto del Sheyck'). Distinta de mostrar_catalogo_visual, que es la vista "
            "general del catálogo por categorías."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "producto": {"type": "string", "description": "Nombre del producto que el cliente quiere ver."},
            },
            "required": ["producto"],
        },
    },
}

PRODUCT_DETAIL_TOOL = {
    "type": "function",
    "function": {
        "name": "obtener_detalle_producto",
        "description": (
            "Consulta la ficha de un producto o combo (qué es, ingredientes declarados y su sinergia, presentación, modo de "
            "uso y advertencias). Úsala SIEMPRE que el "
            "cliente pregunte por un producto (qué es, para qué sirve, ingredientes, cómo funciona, "
            "diferencias con otro) y responde tú con esa información — no lo mandes con un asesor "
            "por una pregunta de producto."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "producto": {"type": "string", "description": "Nombre del producto del que quieres el detalle completo."},
            },
            "required": ["producto"],
        },
    },
}

OFFICIAL_VIDEO_TOOL = {
    "type": "function",
    "function": {
        "name": "buscar_video_oficial",
        "description": (
            "Busca en la biblioteca de videos oficiales de I'AM (YouTube y TikTok) un video sobre un "
            "producto, un combo o un tema de hábitos. Úsala para preguntas puntuales (ej. '¿qué es el "
            "Bisxantone?'). No la uses para buscar un producto para una enfermedad o síntoma. Solo comparte enlaces que "
            "esta función te devuelva."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "protocolo": {"type": "string", "description": "Nombre del protocolo/combo, si aplica."},
                "productos": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Productos de los que se habla, si aplica.",
                },
                "tema": {"type": "string", "description": "Tema general de hábitos o alimentación, si aplica."},
            },
        },
    },
}

HABITS_TOOL = {
    "type": "function",
    "function": {
        "name": "ver_habitos",
        "description": (
            "Consulta los hábitos diarios que el equipo de I'AM tiene publicados (nombre, descripción "
            "y enlace al video). Úsala cuando el cliente pregunte por hábitos, rutinas sencillas, "
            "videos de entrenamiento o qué puede empezar a hacer hoy, o para sugerirle un nuevo "
            "hábito que encaje con lo que te ha contado."
        ),
        "parameters": {"type": "object", "properties": {}},
    },
}

RECOMMENDATION_MEDIA_TOOL = {
    "type": "function",
    "function": {
        "name": "presentar_recomendacion",
        "description": (
            "Prepara la ficha técnica en imagen de tu recomendación (con fotos, nutrientes, modo de uso y precio), que el "
            "sistema manda al cliente justo después de tu respuesta corta, y te devuelve "
            "el video oficial de YouTube/TikTok si existe. Úsala en el mismo turno en que das tu recomendación "
            "(después de las preguntas de seguridad) o cuando el cliente pregunte por un producto específico."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "protocolo": {
                    "type": "string",
                    "description": "Nombre exacto del protocolo/combo recomendado; vacío si es un solo producto.",
                },
                "productos": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Productos recomendados (los del protocolo, o el producto por el que preguntó).",
                },
            },
            "required": ["productos"],
        },
    },
}

FOLLOWUP_CONSENT_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_consentimiento_seguimiento",
        "description": (
            "Guarda si el prospecto acepta que le compartas de vez en cuando tips, hábitos y promociones por "
            "WhatsApp. Llámala con su respuesta después de preguntárselo."
        ),
        "parameters": {
            "type": "object",
            "properties": {"acepta": {"type": "boolean", "description": "true si aceptó, false si no."}},
            "required": ["acepta"],
        },
    },
}

PRODUCT_RECEIVED_TOOL = {
    "type": "function",
    "function": {
        "name": "confirmar_producto_recibido",
        "description": "Registra que el cliente ya tiene su producto en sus manos (cuando te lo dice) y arranca el onboarding.",
        "parameters": {"type": "object", "properties": {}},
    },
}

REMINDERS_CONSENT_TOOL = {
    "type": "function",
    "function": {
        "name": "activar_recordatorios",
        "description": (
            "Activa o desactiva los recordatorios automáticos de su plan (suplemento a la hora indicada, "
            "check-ins y hábito diario) según la respuesta del cliente a si desea recibirlos."
        ),
        "parameters": {
            "type": "object",
            "properties": {"acepta": {"type": "boolean", "description": "true si quiere recibirlos, false si no."}},
            "required": ["acepta"],
        },
    },
}

BUSINESS_INTEREST_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_interes_negocio",
        "description": (
            "Registra la respuesta del cliente a la invitación a conocer el modelo de negocio I'AM: 'acepta' "
            "arranca el entrenamiento de líder; 'mas_tarde' si por ahora no (indica si acepta recibir videos "
            "cortos sobre el negocio); 'no' si no le interesa."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "decision": {"type": "string", "enum": ["acepta", "mas_tarde", "no"]},
                "acepta_videos": {
                    "type": "boolean",
                    "description": "Solo para 'mas_tarde': true si aceptó recibir de vez en cuando videos del negocio.",
                },
            },
            "required": ["decision"],
        },
    },
}

VOICE_NOTE_TOOL = {
    "type": "function",
    "function": {
        "name": "enviar_nota_de_voz",
        "description": (
            "Manda al cliente una nota de voz pregrabada de Jahvé, justo después de tu mensaje. Úsala solo cuando "
            "el cliente muestre interés en el negocio (EXPLICACION_NEGOCIO) o en la membresía / inscripción de "
            "socio (SUSCRIPCION). Máximo una por respuesta; no la anuncies si la herramienta dice que no se envió."
        ),
        "parameters": {
            "type": "object",
            "properties": {"ocasion": {"type": "string", "enum": sorted(voice_notes.TOOL_OCASIONES)}},
            "required": ["ocasion"],
        },
    },
}

ALL_TOOLS = [
    PLAN_TOOL,
    NAME_TOOL,
    ESCALATION_TOOL,
    CLINICAL_ESCALATION_TOOL,
    PLANT_SEED_TOOL,
    START_SHARE_COURSE_TOOL,
    ADVANCE_SHARE_COURSE_TOOL,
    QUOTE_TOOL,
    DISTRIBUTOR_ID_TOOL,
    CANCEL_DISCOUNT_TOOL,
    CHOOSE_SHIPPING_TOOL,
    SPONSORED_ENROLLMENT_TOOL,
    PROSPECT_DATA_TOOL,
    DIRECT_ENROLLMENT_TOOL,
    APPLICANT_DATA_TOOL,
    CALIBRATION_TOOL,
    DELIVERY_NOTES_TOOL,
    DELIVERY_PREFERENCE_TOOL,
    SHIPPING_ADDRESS_TOOL,
    CATALOG_IMAGE_TOOL,
    PRICE_LIST_TOOL,
    REQUEST_COMMISSIONS_TOOL,
    PRODUCT_IMAGE_TOOL,
    PRODUCT_DETAIL_TOOL,
    HABITS_TOOL,
    OFFICIAL_VIDEO_TOOL,
    RECOMMENDATION_MEDIA_TOOL,
    FOLLOWUP_CONSENT_TOOL,
    PRODUCT_RECEIVED_TOOL,
    REMINDERS_CONSENT_TOOL,
    BUSINESS_INTEREST_TOOL,
    VOICE_NOTE_TOOL,
]

BUSINESS_SEED_MESSAGE = (
    "¡Me da muchísimo gusto leer eso! 🚀 Oye, una pregunta rápida: a muchas personas les gusta compartir lo que "
    "usan en su rutina con amigos o familiares, y algunas lo hacen también "
    "para recuperar su inversión o generar un ingreso extra. Si en algún momento te interesa saber cómo "
    "funciona eso de compartirlo, solo avísame y te platico sin compromiso."
)

# Curso "Comparte tu Transformación" (Módulo 3 del manual oficial), un día a la vez.
# {nombre} y {codigo} se rellenan al entregar el contenido de cada día.
SHARE_COURSE_DAYS = {
    1: (
        "{nombre}, hoy vas a aprender a contar tu historia sin sonar a catálogo. Respóndeme estas 3 "
        "preguntas, en audio o video si quieres (máx. 10 segundos cada una):\n"
        "1. ¿Cómo conociste I'AM?\n"
        "2. ¿Cómo usas tus productos en tu día (a qué hora, cómo los preparas, qué sabor te gusta)?\n"
        "3. ¿Qué hábito nuevo te ha gustado sumar a tu rutina?\n\n"
        "Ojo: son suplementos, no medicamentos. No cuentes que te quitaron un malestar o una enfermedad.\n\n"
        "Mándamelo cuando lo tengas y te doy feedback."
    ),
    2: (
        "{nombre}, hoy creamos tu primer contenido. Dos opciones:\n"
        "A) Foto de tu frasco + texto: 'Día X de mi rutina con I'AM. Esto es lo que uso y así lo preparo.'\n"
        "B) Video de 15 segundos: '3 hábitos que sumé a mi mañana. Este es mi favorito.'\n\n"
        "Elige el que más te acomode y mándame tu borrador."
    ),
    3: (
        "{nombre}, te va a pasar: alguien te va a preguntar '¿esto no es una pirámide?'. Aquí tienes 3 formas "
        "naturales de responder:\n"
        "1. 'No es pirámide, es red de mercadeo. La diferencia es que aquí el producto es real, yo lo uso, y "
        "si no vendo nada, sigo siendo cliente con descuento.'\n"
        "2. 'Pirámide es cuando no hay producto de por medio. Aquí hay productos con su ficha de ingredientes — le "
        "puedes preguntar a Teo, mi coach digital, si quieres ver la ficha.'\n"
        "3. 'Yo también pensé eso al principio. Por eso empecé solo como cliente. El negocio llegó después, "
        "porque me gustaron los productos.'\n\n"
        "Practica una y mándamela en audio cuando quieras."
    ),
    4: (
        "{nombre}, hoy no vas a vender nada, vas a escuchar. Piensa en alguien que quiera cuidar más su alimentación "
        "y sus hábitos, y mándale este mensaje tal cual:\n\n"
        "'Oye, me acordé de ti porque te gusta cuidarte. Estoy usando unos suplementos en mi rutina y tengo un coach "
        "digital que te explica qué contiene cada uno y cómo se usa. No te vendo nada. ¿Te paso el link por si te da "
        "curiosidad?'\n\n"
        "Si te cuenta un problema de salud, sugiérele ver a su médico; no le ofrezcas un producto para eso.\n\n"
        "Cuéntame qué te respondió."
    ),
    5: (
        "{nombre}, hoy vemos los números, sin rodeos:\n"
        "- Inversión inicial: $1,720 (incluye tu paquete de producto)\n"
        "- Descuento permanente: 30%, excepto combos con precio especial\n"
        "- Bonos por red: desde $200,000 hasta $500,000, según tu volumen y estructura\n"
        "- Rango Oro: se alcanza con 6 personas activas\n"
        "- Auto: hay un programa de incentivos para eso también\n\n"
        "Nota: Los productos I'AM no son medicamentos. Su consumo es responsabilidad de quien lo usa y de "
        "quien lo recomienda. Los resultados de salud y económicos varían según cada persona. Aliméntate "
        "sanamente.\n\n"
        "Pregúntame lo que quieras, no hay preguntas tontas.\n\n"
        "Tu código de referido es: {codigo}. Cuando alguien lo use para conocer los productos contigo como "
        "referencia, avísame y yo te ayudo a darle seguimiento."
    ),
}


def _add_minutes(hour: int, minute: int, delta_minutes: int) -> tuple:
    total = (hour * 60 + minute + delta_minutes) % (24 * 60)
    return total // 60, total % 60


def _generate_referral_code(nombre: str) -> str:
    base = re.sub(r"[^A-Za-z]", "", (nombre or "Amigo").split()[0]) if nombre else "Amigo"
    base = base or "Amigo"
    return f"IAM{base.capitalize()}2026"


async def _save_customer_name(sender_phone: str, nombre: str = None) -> str:
    if not nombre or not nombre.strip():
        return "ERROR: no se recibió un nombre válido."
    nombre = nombre.strip()
    storage.upsert_customer(sender_phone, name=nombre)
    logger.info("Nombre guardado (tool call).")
    return f"OK: nombre guardado: {nombre}. Dirígete a partir de ahora a la persona por este nombre."


async def _escalate_to_human(sender_phone: str, motivo: str = None, resumen: str = None) -> str:
    logger.warning(
        "ESCALATION: %s | motivo=%s | resumen=%d car.", memory.mask(sender_phone), motivo or "otro", len(resumen or "")
    )
    customer = storage.get_customer(sender_phone)
    name = customer.get("name") if customer else None
    saludo = f"{name}, " if name else ""
    return (
        f"OK: escalado. Transmite este mensaje al cliente tal cual (puedes adaptar el saludo con su nombre si "
        f"lo tienes): \"{saludo}ya avisé a un asesor humano de I'AM para que revise tu caso personalmente y te "
        f"contacte lo antes posible. Gracias por tu paciencia.\""
    )


async def _escalate_clinical_case(
    http_client: httpx.AsyncClient, sender_phone: str, resumen_caso: str = None, preguntas_para_alma: str = None
) -> str:
    if not resumen_caso or not preguntas_para_alma:
        return "Necesito el resumen del caso y las preguntas específicas para Alma antes de escalar."

    escalation_id = storage.create_clinical_escalation(sender_phone, resumen_caso, preguntas_para_alma)

    await send_whatsapp_message(
        http_client, CEO_PHONE_NUMBER,
        f"🩺 Caso clínico #{escalation_id} — consulta urgente\n"
        f"Cliente: {client_ref.label(sender_phone)}\n\n"
        f"Resumen: {resumen_caso}\n\n"
        f"Preguntas:\n{preguntas_para_alma}\n\n"
        f"Responde este mensaje con el nombre del cliente y tu recomendación para que TEO se la transmita. Recuerda: ingredientes y precauciones, "
        f"sin indicar un producto para una enfermedad.",
    )
    logger.info("Caso clínico #%s escalado a Alma para %s.", escalation_id, memory.mask(sender_phone))
    return (
        "OK: caso escalado a Alma. Transmite al cliente, con tu propio tono cálido y acompañante (nunca frío "
        "ni evasivo), que ya le pediste a Alma, de I'AM, que revise los ingredientes y "
        "precauciones, que en breve le compartes su respuesta y que eso no sustituye la opinión de su médico."
    )


async def _plant_business_seed(sender_phone: str, senal_detectada: str = None) -> str:
    customer = storage.get_customer(sender_phone)
    if customer and customer.get("share_status"):
        return (
            "OK: ya se le había plantado la semilla del negocio antes; no repitas la invitación salvo que la "
            "persona pregunte directamente por el tema."
        )
    storage.upsert_customer(sender_phone, share_status="semilla_plantada")
    logger.info("Semilla de negocio plantada para %s (señal: %s)", memory.mask(sender_phone), senal_detectada or "-")
    return f"OK: primera vez que se detecta la señal. Transmite este mensaje EXACTO (no lo cambies): \"{BUSINESS_SEED_MESSAGE}\""


def _begin_share_course(phone: str):
    """Arranca el curso de 5 días y devuelve el contenido del día 1 (None si ya lo había iniciado)."""
    customer = storage.get_customer(phone)
    if customer and customer.get("share_status") in ("day1", "day2", "day3", "day4", "day5", "completado"):
        return None
    nombre = customer.get("name") if customer else None
    codigo = _generate_referral_code(nombre)
    storage.upsert_customer(phone, share_status="day1", referral_code=codigo)
    storage.set_business_interest(phone, "lider")
    logger.info("Curso 'Comparte tu Transformación' iniciado para %s (código %s)", memory.mask(phone), codigo)
    return SHARE_COURSE_DAYS[1].format(nombre=(nombre or "").split(" ")[0])


async def _start_share_course(sender_phone: str, confirmacion: bool = None) -> str:
    customer = storage.get_customer(sender_phone)
    status = customer.get("share_status") if customer else None
    if status in ("day1", "day2", "day3", "day4", "day5", "completado"):
        return (
            f"OK: la persona ya había iniciado o completado el curso (estado actual: {status}). No lo "
            f"reinicies desde cero; si quiere repasar algo, ayúdala directamente sin repetir todo el curso."
        )
    nombre = customer.get("name") if customer else None
    codigo = _generate_referral_code(nombre)
    storage.upsert_customer(sender_phone, share_status="day1", referral_code=codigo)
    storage.set_business_interest(sender_phone, "lider")
    logger.info("Curso 'Comparte tu Transformación' iniciado para %s (código %s)", memory.mask(sender_phone), codigo)
    content = SHARE_COURSE_DAYS[1].format(nombre=nombre or "")
    return (
        f"OK: curso iniciado, día 1 de 5. Envía este contenido tal cual (puedes adaptar el saludo con el "
        f"nombre): \"{content}\""
    )


async def _advance_share_course(sender_phone: str, resumen_avance: str = None) -> str:
    customer = storage.get_customer(sender_phone)
    status = customer.get("share_status") if customer else None
    if not status or not status.startswith("day"):
        return "ERROR: la persona no ha iniciado el curso todavía; usa iniciar_curso_compartir primero."

    logger.info("Avance de curso reportado por %s (%s).", memory.mask(sender_phone),
                "con detalle" if resumen_avance else "sin detalle")
    current_day = int(status[3:])
    nombre = (customer.get("name") or "") if customer else ""
    codigo = (customer.get("referral_code") or _generate_referral_code(nombre)) if customer else _generate_referral_code(nombre)
    next_day = current_day + 1

    if next_day > 5:
        storage.upsert_customer(sender_phone, share_status="completado")
        logger.info("Curso 'Comparte tu Transformación' completado por %s", memory.mask(sender_phone))
        return (
            "OK: la persona ya completó los 5 días del curso. Agradécele su compromiso y pregúntale si tiene "
            "dudas de lo que vio, sin repetir contenido ya enviado. Además, ofrécele proactivamente enseñarle "
            "a crecer como embajador en TikTok Live (ver sección EMBAJADOR EN TIKTOK), adaptando el enfoque a "
            "su generación."
        )

    storage.upsert_customer(sender_phone, share_status=f"day{next_day}")
    content = SHARE_COURSE_DAYS[next_day].format(nombre=nombre, codigo=codigo)
    logger.info("Curso 'Comparte tu Transformación': %s avanza a día %d", memory.mask(sender_phone), next_day)
    return (
        f"OK: avanza al día {next_day} de 5. Envía este contenido tal cual (puedes adaptar el saludo): "
        f"\"{content}\""
    )


def _format_order_location(order: dict) -> str:
    lat, lng = order.get("dest_lat"), order.get("dest_lng")
    address = foreign_shipping.address_from_order(order)
    if address:
        head = ("🌎 ENVÍO FORÁNEO directo al cliente final por " + (order.get("shipping_choice") or "FedEx/Estafeta")
                if order.get("is_foreign") else "Dirección de entrega")
        extra = f"\nUbicación: https://www.google.com/maps?q={lat},{lng}" if lat is not None and lng is not None else ""
        return f"{head}:\n{foreign_shipping.address_text(address)}{extra}"
    if lat is None or lng is None:
        return "(sin ubicación registrada)"
    lines = [f"Ubicación: https://www.google.com/maps?q={lat},{lng}"]
    if order.get("dest_location_name"):
        lines.append(f"Referencia de WhatsApp: {order['dest_location_name']}")
    if order.get("delivery_notes"):
        lines.append(f"Notas adicionales: {order['delivery_notes']}")
    return "\n".join(lines)


def _parse_money(value) -> float:
    if value is None:
        return None
    try:
        return float(re.sub(r"[^0-9.]", "", str(value)))
    except (ValueError, TypeError):
        return None


async def _send_whatsapp_image_by_id(http_client: httpx.AsyncClient, to: str, media_id: str, caption: str = None) -> None:
    if not to or not media_id:
        return
    caption = _for_recipient(to, caption)
    if _hold_for_staff(to, "image", {"media_id": media_id, "caption": caption}):
        return
    await _raw_send_image(http_client, to, media_id, caption)


async def _raw_send_image(http_client: httpx.AsyncClient, to: str, media_id: str, caption: str = None) -> bool:
    if not to or not media_id:
        return False
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    image_payload = {"id": media_id}
    if caption:
        image_payload["caption"] = caption
    payload = {"messaging_product": "whatsapp", "to": to, "type": "image", "image": image_payload}
    try:
        response = await http_client.post(WHATSAPP_API_URL, headers=headers, json=payload)
        if response.status_code >= 400:
            logger.error("Error al reenviar imagen a %s (%s): %s", memory.mask(to), response.status_code, response.text)
            return False
        return True
    except httpx.HTTPError:
        logger.exception("Fallo de red al reenviar imagen a %s.", memory.mask(to))
        return False


def _discount_line_for_control(order: dict) -> str:
    if order.get("discount_status") == "aprobado":
        pct = f"{order['discount_pct']:g}% " if order.get("discount_pct") else ""
        return (f"Descuento de distribuidor {pct}validado por Belén (ID {order.get('distributor_id')}); "
                f"precio público del producto: {order.get('amount_public')}.\n")
    return ""


async def _register_distributor_id(http_client, sender_phone: str, id_distribuidor: str = None,
                                   producto: str = None, **_ignored) -> str:
    distributor_id = (id_distribuidor or "").strip()
    if len(re.sub(r"\W", "", distributor_id)) < 3:
        return "ERROR: el ID no parece válido; pídele que lo revise y te lo escriba completo."
    profile = storage.get_verified_profile(sender_phone)
    if profile:
        return (f"OK: esta persona ya tiene su ID ({profile.get('empresario_id') or 'registrado'}) verificado y su "
                f"{profile['member_discount_pct']:g}% de descuento se aplica automáticamente en sus cotizaciones; no "
                f"hace falta validarlo de nuevo ni pedírselo.")
    order = storage.get_active_order(sender_phone)
    quote_note = ""
    if not order and producto:
        quote_note = await _start_quote(sender_phone, producto=producto, http_client=http_client)
        order = storage.get_active_order(sender_phone)
    if not order or order.get("status") == "en_revision":
        return ("ERROR: no hay una cotización en curso a la que aplicar el ID. Vuelve a llamar esta función "
                "incluyendo `producto` (lo que quiere comprar) y la cotización se inicia sola.")
    if distributor_validation.parse_money(order.get("amount_public") or order.get("amount_expected")) is None:
        return ("ERROR: la cotización no tiene el precio público del producto. Confírmale el precio público del "
                "producto o combo y vuelve a iniciar la cotización con `monto_producto`.")
    if order.get("discount_status") == "pendiente":
        return "OK: su ID ya está en validación con el equipo; pídele un poco de paciencia, no lo registres de nuevo."
    if order.get("discount_status") == "aprobado":
        return "OK: su descuento ya fue validado y aplicado a esta cotización; no lo registres de nuevo."
    storage.request_distributor_discount(order["id"], distributor_id)
    await distributor_validation.notify_sales(http_client, storage.get_order(order["id"]))
    logger.info("ID de distribuidor %s registrado para %s (orden %s), enviado a validación.",
                distributor_id, memory.mask(sender_phone), order["id"])
    turn = team_hours.turn_if_unavailable(sender_phone, "ventas", "validacion", order["id"])
    if turn:
        return (f"OK: ID registrado. El equipo de Ventas retoma {team_hours.resume_text('ventas')}: dile con calidez que "
                f"en ese momento validamos su ID y le llega por aquí su precio final, y que su número de turno es el "
                f"#{turn}. NO menciones porcentajes ni montos con descuento.")
    return (
        "OK: ID enviado a validación con el equipo de Ventas. Dile con calidez que estamos validando su ID para "
        "aplicarle su beneficio, que mientras tanto puede seguir con la cotización de su envío y que en cuanto se "
        "valide le llega por aquí su precio final. NO menciones porcentajes ni montos con descuento."
        + (f"\nAdemás se inició su cotización: {quote_note}" if quote_note else "")
    )


async def _cancel_discount_validation(http_client, sender_phone: str, **_ignored) -> str:
    order = storage.get_active_order(sender_phone)
    if not order or not storage.cancel_distributor_discount(order["id"]):
        return "ERROR: no hay una validación de descuento pendiente para este cliente."
    await distributor_validation.notify_sales_text(
        http_client,
        f"ℹ️ El cliente {order['phone']} prefirió pagar a precio público; ya no hace falta validar el ID "
        f"{order.get('distributor_id')}.",
    )
    if order.get("status") == "pendiente_pago":
        return await _choose_shipping(sender_phone, opcion=order.get("shipping_choice"), _allow_repeat=True,
                                      http_client=http_client)
    return "OK: validación cancelada; sigue con la cotización a precio público."


async def _validate_distributor_discount(
    http_client, telefono_cliente: str = None, id_activo: bool = None, porcentaje: float = None,
    alcance: str = None, restricciones: str = None, monto_con_descuento: float = None, id_patrocinador: str = None,
    validated_by: str = None, **_ignored,
) -> str:
    """Ejecutado solo desde la conversación de Belén (staff), nunca desde la del cliente."""
    order = storage.get_pending_discount_order(re.sub(r"\D", "", telefono_cliente or ""))
    if not order:
        return f"ERROR: no hay una validación pendiente para el teléfono {telefono_cliente}."
    if id_activo is None:
        return "ERROR: falta saber si el ID está activo y verificado; pregúntaselo a Belén."
    public = distributor_validation.parse_money(order.get("amount_public") or order.get("amount_expected"))
    discounted = None
    if id_activo:
        if alcance not in ("general", "restringido"):
            return "ERROR: falta saber si el descuento aplica a todo el pedido o tiene restricciones."
        if porcentaje is None and monto_con_descuento is None:
            return "ERROR: falta el porcentaje de descuento autorizado; pregúntaselo a Belén."
        if porcentaje is not None and not 0 < float(porcentaje) <= distributor_validation.MAX_DISCOUNT_PCT:
            return (f"ERROR: el porcentaje debe ser mayor a 0 y máximo {distributor_validation.MAX_DISCOUNT_PCT}%; "
                    f"confírmalo con Belén.")
        if alcance == "restringido" and monto_con_descuento is None:
            return ("ERROR: con restricciones necesito el monto final del producto (sin envío) que le corresponde; "
                    "pídeselo a Belén.")
        if monto_con_descuento is not None and not 0 < float(monto_con_descuento) <= public:
            return f"ERROR: el monto con descuento debe ser mayor a 0 y no mayor al precio público ({public:g})."
        discounted = distributor_validation.compute_discount(
            public, float(porcentaje) if porcentaje is not None else None,
            float(monto_con_descuento) if monto_con_descuento is not None else None, order.get("product"),
        )
        if porcentaje is None:
            porcentaje = round(100 * (1 - discounted / public), 1)
    team_hours.resolve(order["phone"], "ventas")
    updated = storage.resolve_distributor_discount(
        order["id"], bool(id_activo), float(porcentaje) if id_activo else None,
        alcance if id_activo else None, restricciones,
        distributor_validation.money(discounted) if discounted is not None else None,
    )
    if not updated:
        return "ERROR: esa validación ya no está pendiente."
    customer = storage.get_customer(updated["phone"]) or {}
    text = distributor_validation.client_price_message(updated, customer.get("name"))
    if updated.get("prepaid") and not updated.get("products_paid_at"):
        storage.mark_order_prepaid(updated["id"], updated.get("amount_expected"))
        text = text.replace("El costo del envío se suma en cuanto elijas tu opción de envío.",
                            "Tu envío se cotiza en cuanto confirmemos el pago de tus productos.")
    if updated.get("status") == "pendiente_pago":
        text += (f"\n\nPara completar tu pedido, estos son los datos para tu depósito:\n\n{BANK_DETAILS_TEXT}\n\n"
                 f"Cuando lo hagas, mándame por aquí la captura de tu comprobante.")
    # Belén puede validar horas después: respeta la ventana de 24 h (se guarda y se entrega cuando el cliente
    # escriba). El historial se registra al entregarse de verdad.
    delivery = await _update_client(http_client, updated["phone"], text, "precio de distribuidor",
                                    _order_folio(updated))
    staff_note = client_window.staff_note(delivery)
    logger.info("Validación de descuento orden %s: %s (%s%%).", order["id"], updated["discount_status"], porcentaje)
    if id_activo:
        # Memoria del distribuidor: nombre, WhatsApp e ID verificados; su descuento se aplica solo en adelante.
        sponsor = storage.get_profile_by_empresario_id(id_patrocinador) if id_patrocinador else None
        storage.save_verified_profile(
            updated["phone"], kind="distribuidor", discount_pct=float(porcentaje), empresario_id=updated["distributor_id"],
            name=customer.get("name"), scope=alcance, notes=restricciones, verified_by=validated_by or SALES_PHONE_NUMBER,
            sponsor_empresario_id=id_patrocinador, sponsor_phone=(sponsor or {}).get("phone"),
        )
        return (f"OK: descuento aprobado para {updated['phone']}: {porcentaje:g}% → producto "
                f"{distributor_validation.money(discounted)} (público {distributor_validation.money(public)}). "
                + ("Ya le mandé su precio al cliente" if delivery == "enviado" else "Su precio quedó listo para el cliente")
                + f" y guardé su ID {updated['distributor_id']}: en sus próximas compras "
                f"el descuento se aplica solo"
                + (" (con restricciones: esas se vuelven a consultar contigo usando su ID guardado)." if alcance == "restringido" else ".")
                + ("" if id_patrocinador else " Si sabes quién es su líder/patrocinador, dime su ID para su red.")
                + staff_note)
    return (f"OK: ID marcado como no válido; el cliente {updated['phone']} quedó a precio público"
            + (" y ya se le avisó." if delivery == "enviado" else ".") + staff_note)


async def _list_pending_discounts(http_client, **_ignored) -> str:
    pending = storage.get_pending_discount_validations()
    if not pending:
        return "OK: no hay validaciones de ID pendientes."
    return "OK: validaciones pendientes:\n" + "\n".join(
        f"- Cliente {o['phone']}: ID {o['distributor_id']}, {o.get('product') or 'producto'} "
        f"{o.get('amount_public') or o.get('amount_expected')} (recordatorios: {o.get('discount_reminders') or 0})"
        for o in pending
    )


def _control_amount(order: dict) -> str:
    """Lo mismo que se le pidió transferir al cliente: productos + envío elegido (o SOLO envío si ya pagó productos)."""
    if order.get("products_paid_at"):
        return f"${_parse_money(order.get('shipping_cost')) or 0:,.0f} (SOLO envío)"
    product, ship = _parse_money(order.get("amount_expected")), _parse_money(order.get("shipping_cost"))
    if order.get("shipping_choice") and product is not None and ship is not None:
        return f"${product + ship:,.0f} (productos ${product:,.0f} + envío ${ship:,.0f})"
    return order.get("amount_expected") or "no especificado"


def _prepaid_line_for_control(order: dict) -> str:
    if not order.get("prepaid"):
        return ""
    if order.get("products_paid_at"):
        return (f"🧾 Productos ya confirmados ({order.get('products_amount')}); este comprobante es SOLO del envío.\n")
    return ("🌙 Compra fuera de horario: este pago es SOLO de los productos; el envío se le cotiza en cuanto lo "
            "confirmes.\n")


def _duplicate_line_for_control(order: dict) -> str:
    if not order.get("duplicate_of"):
        return ""
    return (f"⚠️ POSIBLE COMPROBANTE REUTILIZADO: coincide con el del pedido #{order['duplicate_of']}. Corrobóralo en "
            f"la cuenta bancaria antes de confirmar.\n")


# --- Preguntas a Control con botones: aceptar o no un pago sin teclear "confirmado #12" -------------------------
_PAY_BUTTON = re.compile(r"^(pago_si|pago_no|dup_si|dup_no|motivo_nollego|motivo_monto|motivo_otro):(\d+)$")
_REJECT_REASONS = {
    "motivo_nollego": "El depósito no aparece en la cuenta bancaria.",
    "motivo_monto": "El monto depositado no coincide con el del pedido.",
}
_DUP_STATUS_WORDS = {"autorizado": "ya autorizado", "en_revision": "todavía en revisión", "rechazado": "rechazado"}
_YES_NO = re.compile(r"^\s*(s[ií]|no)\s*[.!👍✅❌]*\s*$", re.I)
_LAST_PAY_QUESTION: dict = {}      # teléfono normalizado de Control -> (prefijo sí, prefijo no, id de pedido)


def _who(order: dict) -> str:
    """'Marta López (pedido 12)': sin el '#' que confunde al equipo."""
    return f"{client_ref.name_of(order.get('phone')) or client_ref.NO_NAME} (pedido {order['id']})"


def _payment_question(order: dict) -> tuple:
    """(texto, botones, sí, no) de la pregunta a Control para este pago."""
    amount = _control_amount(order)
    dup_id = order.get("duplicate_of")
    if dup_id:
        if dup_id == order["id"]:
            same = "es el MISMO que ya usó para pagar sus productos de este pedido"
        else:
            other = storage.get_order(dup_id) or {"id": dup_id}
            same = (f"es igual al de {_who(other)}, "
                    f"{_DUP_STATUS_WORDS.get(other.get('status'), other.get('status') or 'sin estado')}")
        ref = order.get("proof_reference") or ""
        ref_line = f" (referencia bancaria terminación …{ref[-4:]})" if len(ref) >= 4 else ""
        body = (f"⚠️ Antes de aceptar el pago de {_who(order)} por {amount}:\n"
                f"Su comprobante {same}{ref_line}. Puede ser el mismo pago usado dos veces.\n\n"
                f"Revisa la cuenta bancaria: ¿entraron DOS depósitos distintos, uno para cada pago?")
        return body, [(f"dup_si:{order['id']}", "Sí, entraron dos"), (f"dup_no:{order['id']}", "No, solo hay uno")], \
            "dup_si", "dup_no"
    body = (f"💳 ¿Aceptas el pago de {_who(order)}?\n"
            f"Producto: {order.get('product') or 'no especificado'}\n"
            f"Monto que debe aparecer en el banco: {amount}\n\n"
            f"Antes de aceptar, revisa en la cuenta bancaria que el depósito sí entró por ese monto.")
    return body, [(f"pago_si:{order['id']}", "✅ Sí, lo acepto"), (f"pago_no:{order['id']}", "❌ No lo acepto")], \
        "pago_si", "pago_no"


async def _ask_control_about_payment(http_client, control_phone: str, order: dict) -> None:
    body, buttons, yes, no = _payment_question(order)
    _LAST_PAY_QUESTION[_normalize_phone(control_phone)] = (yes, no, order["id"])
    await _send_staff_buttons(http_client, control_phone, body, buttons)


async def _handle_control_payment_answer(http_client, staff_phone: str, action: str, order_id: int) -> str:
    """Respuesta de Control a una pregunta de pago (botón o un "sí"/"no" suelto). Devuelve el texto para Control."""
    _LAST_PAY_QUESTION.pop(_normalize_phone(staff_phone), None)
    order = storage.get_order(order_id)
    if not order:
        return "No encontré ese pedido; no cambié nada."
    active = storage.get_active_order(order["phone"])
    if order.get("status") != "en_revision" or not active or active.get("id") != order["id"]:
        status = {"autorizado": "ya fue aceptado", "rechazado": "ya fue rechazado"}.get(
            order.get("status"), "ya no está esperando revisión")
        return f"El pago de {_who(order)} {status} (quizá alguien más del equipo lo resolvió). No cambié nada."
    if action in ("pago_si", "dup_si"):
        return await _authorize_order(http_client, telefono_cliente=order["phone"], aprobado=True,
                                      aprobado_por=staff_phone, corroborado=(action == "dup_si"))
    if action == "dup_no":
        other = f"el pedido {order['duplicate_of']}" if order.get("duplicate_of") != order["id"] else "sus productos"
        return await _authorize_order(http_client, telefono_cliente=order["phone"], aprobado=False,
                                      motivo_rechazo=f"Comprobante repetido: es el mismo pago que {other}.",
                                      aprobado_por=staff_phone)
    if action in _REJECT_REASONS:
        return await _authorize_order(http_client, telefono_cliente=order["phone"], aprobado=False,
                                      motivo_rechazo=_REJECT_REASONS[action], aprobado_por=staff_phone)
    if action == "motivo_otro":
        name = client_ref.name_of(order["phone"]) or f"pedido {order['id']}"
        return (f"Escríbeme el motivo y lo rechazo. EJEMPLO: \"rechaza a {name}, depositó a otra cuenta\". "
                f"Al cliente solo le decimos que un asesor lo va a contactar.")
    # pago_no: todavía no se rechaza; se pregunta el motivo con botones.
    await _send_staff_buttons(
        http_client, staff_phone,
        f"Entendido, NO acepto el pago de {_who(order)}. ¿Por qué? (Al cliente solo le decimos que un asesor lo "
        f"va a contactar.)",
        [(f"motivo_nollego:{order['id']}", "No llegó el depósito"), (f"motivo_monto:{order['id']}", "Monto no coincide"),
         (f"motivo_otro:{order['id']}", "Otro motivo")],
    )
    return ""


async def _control_payment_reply(http_client, staff_phone: str, message: dict):
    """Botón de pago o "sí"/"no" suelto de Control. Devuelve el texto de respuesta, o None si no aplica."""
    if message.get("type") == "interactive":
        reply = (message.get("interactive") or {}).get("button_reply") or {}
        match = _PAY_BUTTON.match(reply.get("id") or "")
        if match:
            return await _handle_control_payment_answer(http_client, staff_phone, match.group(1), int(match.group(2)))
        return None
    if message.get("type") == "text":
        text = (message.get("text") or {}).get("body") or ""
        pending = _LAST_PAY_QUESTION.get(_normalize_phone(staff_phone))
        if pending and _YES_NO.match(text):
            yes, no, order_id = pending
            is_no = re.match(r"^\s*n", text, re.I) is not None
            return await _handle_control_payment_answer(http_client, staff_phone, no if is_no else yes, order_id)
    return None


async def _forward_order_to_control(http_client: httpx.AsyncClient, order: dict) -> None:
    summary = (
        f"📥 Nuevo pago reportado, pendiente de revisión.\n"
        f"Cliente: {client_ref.label(order)}\n"
        f"Producto: {order.get('product') or 'no especificado'}\n"
        f"Monto esperado: {_control_amount(order)}\n"
        f"{_prepaid_line_for_control(order)}"
        f"{_discount_line_for_control(order)}{enrollment_flow.control_line(order)}"
        f"{_duplicate_line_for_control(order)}\n"
        f"Lectura automática del comprobante (solo apoyo, confirma en la cuenta bancaria real):\n"
        f"{order.get('vision_summary') or '(sin lectura disponible)'}\n\n"
        f"{_format_order_location(order)}\n\n"
        f"Envío ya elegido por el cliente: {order.get('shipping_choice') or 'no especificado'} "
        f"(entrega estimada: {order.get('delivery_estimate') or 'no especificada'})\n\n"
        f"👇 Abajo te pregunto si aceptas el pago: solo toca Sí o No. Si quieres cambiar el tiempo de entrega, "
        f"escríbemelo; si no, se usa el ya cotizado."
    )
    for control_number in CONTROL_PHONE_NUMBERS:
        await send_whatsapp_message(http_client, control_number, summary)
        await _send_whatsapp_image_by_id(http_client, control_number, order.get("proof_media_id"), "Comprobante de pago")
        await _ask_control_about_payment(http_client, control_number, order)


async def _forward_order_to_logistics(http_client: httpx.AsyncClient, order: dict) -> None:
    summary = (
        f"📦 Pago autorizado, listo para empaque y despacho.\n"
        f"Cliente: {client_ref.label(order)}\n"
        f"Producto: {order.get('product') or 'no especificado'}\n"
        f"Tiempo de entrega comprometido: {order.get('delivery_estimate') or 'no especificado'}\n\n"
        f"{_format_order_location(order)}"
    )
    await send_whatsapp_message(http_client, LOGISTICS_PHONE_NUMBER, summary)
    await _send_whatsapp_image_by_id(http_client, LOGISTICS_PHONE_NUMBER, order.get("proof_media_id"), "Comprobante de pago")


# Cotizaciones atoradas: una cotización sin pagar que no avanza no puede bloquear al cliente para siempre.
QUOTE_STALE_HOURS = float(os.environ.get("QUOTE_STALE_HOURS", "12"))          # se cierra sola si no avanza
QUOTE_REMINDER_MINUTES = float(os.environ.get("QUOTE_REMINDER_MINUTES", "30"))  # recordatorio a Armando
QUOTE_MAX_REMINDERS = int(os.environ.get("QUOTE_MAX_REMINDERS", "3"))
_CLOSED_QUOTE_NOTICE = {}          # teléfono (10 díg.) -> nota para el modelo en su siguiente turno


async def _close_quote(http_client, order: dict, reason: str, client_note: str) -> bool:
    """Cierra una cotización sin pagar; si estaba con Armando, le avisa que ya no la apruebe."""
    if not storage.close_quote(order["id"], reason):
        return False
    team_hours.resolve(order["phone"], "logistica")
    _CLOSED_QUOTE_NOTICE[re.sub(r"\D", "", order["phone"])[-10:]] = client_note
    logger.info("Cotización %s de %s cerrada: %s", order["id"], memory.mask(order["phone"]), reason)
    if order.get("status") == "cotizacion_pendiente_aprobacion" and http_client is not None:
        try:
            await delivery_learning.notify_team(
                http_client, order["id"], "cotizacion_cerrada", "1",
                f"ℹ️ La cotización de envío #{order['id']} de {client_ref.label(order)} se cerró ({reason}). Ya no "
                f"hace falta aprobarla; si el cliente sigue interesado te llegará una nueva.")
        except Exception:
            logger.exception("No se pudo avisar el cierre de la cotización %s.", order["id"])
    return True


async def _expire_stale_quotes(http_client, phone: str = None) -> list:
    """Cierra las cotizaciones sin pagar que llevan QUOTE_STALE_HOURS sin avanzar (de un cliente o de todos)."""
    closed = []
    for order in storage.list_stale_quotes(QUOTE_STALE_HOURS, phone):
        note = (f"Su cotización anterior (#{order['id']}, {order.get('product') or 'pedido'}) se quedó sin avanzar y "
                f"el sistema la cerró. Si sigue interesado, empieza una NUEVA con `iniciar_cotizacion` y pídele su "
                f"ubicación otra vez; no le digas que sigue esperando a Logística.")
        if await _close_quote(http_client, order, f"vencida: sin avance en {QUOTE_STALE_HOURS:g} h", note):
            closed.append(order)
    return closed


async def _remind_pending_quotes(http_client) -> int:
    """Recordatorio a Armando de cotizaciones que siguen esperando su aprobación (solo si está disponible)."""
    if not team_hours.is_available(LOGISTICS_PHONE_NUMBER):
        return 0
    sent = 0
    for order in storage.list_quotes_needing_reminder(QUOTE_REMINDER_MINUTES, QUOTE_MAX_REMINDERS):
        number = storage.mark_quote_reminded(order["id"])
        await delivery_learning.notify_team(
            http_client, order["id"], "cotizacion_recordatorio", str(number),
            f"⏰ Recordatorio ({number}/{QUOTE_MAX_REMINDERS}): la cotización de envío #{order['id']} de "
            f"{client_ref.label(order)} ({order.get('product') or 'pedido'}) sigue esperando tu respuesta y el cliente "
            f"está esperando sus opciones. EJEMPLO: \"aprobado #{order['id']}\" o \"aprobado #{order['id']}, precio "
            f"final $350\".")
        logger.info("Recordatorio %d de la cotización %s enviado a Logística.", number, order["id"])
        sent += 1
    return sent


async def run_quote_watch_loop(http_client, check_seconds: int = 300) -> None:
    logger.info("Loop de cotizaciones atoradas iniciado (recordatorio a los %g min, cierre a las %g h).",
                QUOTE_REMINDER_MINUTES, QUOTE_STALE_HOURS)
    while True:
        try:
            await _expire_stale_quotes(http_client)
            await _remind_pending_quotes(http_client)
        except Exception:
            logger.exception("Error en el loop de cotizaciones atoradas.")
        await asyncio.sleep(check_seconds)


def _same_product(a: str, b: str) -> bool:
    from product_images import _normalize
    na, nb = _normalize(a or ""), _normalize(b or "")
    return not na or not nb or na == nb or na in nb or nb in na


async def _start_quote(sender_phone: str, producto: str = None, monto_producto: str = None, http_client=None,
                       **_ignored) -> str:
    await _expire_stale_quotes(http_client, sender_phone)
    existing = storage.get_active_order(sender_phone)
    if (existing and existing.get("kind", "pedido") == "pedido" and not existing.get("products_paid_at")
            and existing.get("status") in ("cotizando", "cotizacion_pendiente_aprobacion", "cotizado")
            and producto and not _same_product(producto, existing.get("product"))):
        # Pidió otro producto: la cotización anterior (sin pagar) se reemplaza en vez de bloquearlo.
        await _close_quote(http_client, existing, f"reemplazada por una nueva cotización de {producto}", "")
        _CLOSED_QUOTE_NOTICE.pop(re.sub(r"\D", "", sender_phone)[-10:], None)
        existing = storage.get_active_order(sender_phone)
    if existing and existing.get("kind") == "regalo_inscripcion":
        member = storage.get_verified_profile(sender_phone)
        official = pricing.quote_public_price(producto)
        price_info = ""
        if member and official:
            pct = member.get("member_discount_pct") or pricing.MEMBER_DISCOUNT_PCT
            price_info = (
                f" Si pregunta el precio, con su {pct:g}% de socio {producto} le queda en "
                f"{distributor_validation.money(distributor_validation.compute_discount(official[0], pct, product=producto))} "
                f"(precio público {distributor_validation.money(official[0])})."
            )
        return (
            "OK: primero hay que completar el envío de su Combo Biological Code de regalo (falta su ubicación o elegir el "
            "envío); en cuanto quede, cotizamos este nuevo pedido." + price_info + " No crees otra cotización."
        )
    if existing:
        return (
            "OK: ya hay una cotización o pedido en curso para este cliente, no crees uno nuevo. Ayúdalo a "
            "continuar desde donde se quedó (falta ubicación, esperando aprobación, esperando que elija "
            "envío, o esperando su comprobante, según corresponda)."
        )
    # El precio público se calcula en código (lista oficial + composición del combo): el modelo
    # puede sumar mal, y este monto es la base del total, de los descuentos y de la revisión de pago.
    price_note = ""
    official = pricing.quote_public_price(producto)
    if official:
        official_total, breakdown = official
        official_text = distributor_validation.money(official_total)
        given = distributor_validation.parse_money(monto_producto)
        if given is not None and abs(given - official_total) >= 1:
            price_note = (
                f" OJO: el precio público oficial de {producto} es {official_text} (desglose: "
                + ", ".join(f"{name} ${price:,}" for name, price in breakdown)
                + f"), no {monto_producto}. Corrígeselo con amabilidad en este mensaje."
            )
            logger.warning("Precio corregido en cotización de %s: %s -> %s", memory.mask(sender_phone), monto_producto, official_text)
        monto_producto = official_text
    order_id = storage.create_quote(sender_phone, product=producto, amount_expected=monto_producto)
    logger.info("Cotización %s creada para %s (producto=%s, monto=%s)", order_id, memory.mask(sender_phone), producto, monto_producto)
    member = storage.get_verified_profile(sender_phone)
    public_value = distributor_validation.parse_money(monto_producto)
    if member and public_value and member.get("discount_scope") == "restringido" and member.get("empresario_id"):
        # Descuento con restricciones: depende del producto, así que se consulta a Belén con el ID ya guardado.
        storage.request_distributor_discount(order_id, member["empresario_id"])
        if http_client is not None:
            await distributor_validation.notify_sales(http_client, storage.get_order(order_id))
        price_note += (
            f" Es DISTRIBUIDOR con ID {member['empresario_id']} ya verificado; su descuento tiene restricciones, así que "
            f"el sistema ya mandó a validar este producto con Ventas usando su ID guardado. NO le pidas su ID; dile que "
            f"en cuanto se confirme le llega su precio final."
        )
    elif member and public_value:
        pct = member["member_discount_pct"]
        member_amount = distributor_validation.compute_discount(public_value, pct, product=producto)
        listed = pricing.quote_distributor_price(producto, pct)
        points_text = f" y suma {listed[1]:,} puntos" if listed else ""
        label = member.get("empresario_id") or f"SOCIO-TEO-{member.get('member_enrollment_id')}"
        storage.request_distributor_discount(order_id, label)
        storage.resolve_distributor_discount(order_id, True, pct, "general",
                                             "Descuento automático de ficha verificada",
                                             distributor_validation.money(member_amount))
        kind = "SOCIO ACTIVO" if member.get("member_since") else "DISTRIBUIDOR con ID verificado"
        price_note += (
            f" Es {kind}: ya se le aplicó automáticamente su {pct:g}%; su producto queda en "
            f"{distributor_validation.money(member_amount)}{points_text} (precio público {monto_producto}, Lista de Precios "
            f"Empresario 2026). Díselo con claridad y NO "
            f"le preguntes por su ID de empresario."
        )
        if member_amount >= public_value:
            price_note += (" Este combo ya tiene precio especial, igual o menor que su precio de distribuidor: paga el precio "
                           "público. No le digas que se le aplicó un descuento.")
    if not team_hours.is_business_hours() and official:
        return await _start_prepaid_purchase(http_client, sender_phone, order_id, producto, member)
    id_question = "" if member else (
        " En ese mismo mensaje pregúntale con amabilidad si cuenta con su ID de empresario o distribuidor de I'AM "
        "para aplicarle sus beneficios (si lo da, usa `registrar_id_distribuidor`)."
    )
    return (
        f"OK: cotización registrada (precio público del producto: {monto_producto or 'no especificado'}).{price_note} Pídele al cliente que comparta la ubicación EXACTA de entrega usando la "
        "función de ubicación de WhatsApp (el clip 📎 → Ubicación). Puede mandar su ubicación actual o "
        "buscar y compartir otra dirección — por ejemplo si el pedido es un regalo o se envía a otra "
        "persona. Si no sabe cómo hacerlo, explícaselo paso a paso. NO le des ningún dato bancario todavía, "
        "eso viene después de cotizar el envío." + id_question
    )


async def _unlock_plan(http_client, phone: str, product: str = None) -> None:
    """Pago de productos/combo confirmado: desbloquea el plan y, la primera vez, pide la calibración."""
    try:
        if access_control.on_payment_confirmed(phone, product):
            await _update_client(http_client, phone, access_control.CALIBRATION_TEXT, "pedido", _order_folio(phone))
    except Exception:
        logger.exception("No se pudo desbloquear el plan de %s.", memory.mask(phone))


async def _say_to_client(http_client, phone: str, text: str) -> None:
    await send_whatsapp_message(http_client, phone, text)
    _remember_for_client(phone, text)


def _order_folio(phone_or_order) -> str:
    order = phone_or_order if isinstance(phone_or_order, dict) else storage.get_latest_order_for_phone(phone_or_order)
    return f"#{order['id']}" if order and order.get("id") else "de tu compra"


async def _update_client(http_client, phone: str, text: str, tipo: str, folio: str, remember: bool = True,
                         estado: str = None) -> str:
    """Aviso al cliente que dispara el equipo (puede llegar >24 h después de su último mensaje): se envía, o se
    guarda y se avisa con la plantilla de CLIENT_UPDATE_TEMPLATE (teo_aviso_pedido: {{3}} = estado del flujo, ver
    client_window.ESTADOS). Devuelve el estado de entrega."""
    return await client_window.deliver(http_client, phone, "text", {"text": text}, tipo=tipo, folio=folio,
                                       remember=remember, estado=estado)


async def _start_prepaid_purchase(http_client, sender_phone: str, order_id: int, producto: str, member) -> str:
    """Fuera de horario: el cliente paga primero sus productos por transferencia; el envío se cotiza
    cuando Control confirme ese pago (así no espera una cotización que nadie puede aprobar de noche)."""
    order = storage.get_order(order_id)
    rest = (f"🌙 Nuestro equipo está descansando en este momento (atendemos {team_hours.schedule_text()}; "
            f"regresamos {team_hours.opening_text()}).")
    if order.get("discount_status") == "pendiente":
        storage.mark_order_prepaid(order_id, order.get("amount_expected"))
        text = (f"{rest} Tu beneficio de distribuidor se valida en cuanto el equipo regrese y en ese momento te llega "
                f"por aquí tu precio final con los datos para pagar tus productos.")
        if http_client is not None:
            await _say_to_client(http_client, sender_phone, text)
        return ("OK: compra fuera de horario registrada y YA le envié el aviso de que su descuento se valida al abrir. "
                "No le des precio ni datos bancarios; acompáñalo con calidez." + ("" if http_client else f"\n{text}"))
    amount = order.get("amount_expected")
    storage.mark_order_prepaid(order_id, amount)
    discount = (f" (ya con tu {order['discount_pct']:g}% de descuento; precio público {order.get('amount_public')})"
                if order.get("discount_status") == "aprobado" else "")
    ask_id = "" if member else ("\n\nSi tienes ID de empresario o distribuidor de I'AM, compártemelo ANTES de pagar "
                                "para aplicarte tu beneficio.")
    text = (f"{rest}\n\nPara que no tengas que esperar, puedes avanzar ya con el pago de tus productos:\n"
            f"• {producto}: *{amount}*{discount}{ask_id}\n\nDatos para tu transferencia:\n\n{BANK_DETAILS_TEXT}\n\n"
            f"Cuando la hagas, mándame aquí la captura y te doy tu número de turno. En cuanto el equipo confirme tu "
            f"pago, cotizamos tu envío (se paga aparte).")
    if http_client is not None:
        await _say_to_client(http_client, sender_phone, text)
    logger.info("Compra fuera de horario: orden %s de %s, productos %s.", order_id, memory.mask(sender_phone), amount)
    return ("OK: compra fuera de horario: YA le envié el aviso de que el equipo descansa, el total de sus productos y "
            "los datos bancarios. NO repitas cifras ni datos bancarios y NO le pidas ubicación todavía (el envío se "
            "cotiza cuando confirmen su pago)."
            + ("" if member else " Si te da su ID de empresario, usa `registrar_id_distribuidor`.")
            + ("" if http_client else f"\n{text}"))


def _package_reference_block(order: dict) -> str:
    line = package_training.reference_line(order.get("product"))
    return f"{line}\n\n" if line else ""


def _delivery_learning_block(order: dict) -> str:
    lines = [line for line in (delivery_learning.habit_line(order["phone"]),
                               delivery_learning.price_reference_line(order)) if line]
    return "\n".join(lines) + "\n\n" if lines else ""


async def _forward_quote_to_approver(http_client: httpx.AsyncClient, order: dict) -> None:
    who = client_ref.label(order)
    breakdown, _total = shipping.estimate_weight_breakdown(order.get("product"))
    breakdown_text = "\n".join(f"  - {p}: {w} kg" for p, w in breakdown) or "  (sin desglose disponible)"
    options = json.loads(order.get("shipping_options_json") or "[]")
    options_text = "\n".join(f"- {o['nombre']}: ${o['precio']} ({o['eta']})" for o in options) or "(sin opciones calculadas)"
    maps_link = (f"https://www.google.com/maps?q={order['dest_lat']},{order['dest_lng']}"
                 if order.get("dest_lat") is not None and order.get("dest_lng") is not None else "(sin ubicación, ver dirección)")
    foreign = foreign_shipping.is_foreign(order)

    billing = shipping.billable_weight_kg(order.get("total_weight_kg") or 0, order.get("product"))
    largo, ancho, alto = billing["caja_cm"]

    metro_line = ""
    if not foreign and order.get("dest_lat") is not None and order.get("dest_lng") is not None:
        meetup = shipping.estimate_metro_meetup_point(order["dest_lat"], order["dest_lng"])
        metro_line = (
            f"Sugerencia de punto de encuentro en Metro (SOLO para ti, nunca se le menciona al cliente — "
            f"confirma tú la estación real más cercana a este punto): {meetup['maps_link']}\n\n"
        )

    foreign_block = (
        f"🌎 *ENVÍO FORÁNEO directo al cliente final* (no pasa por el distribuidor). Solo *FedEx* o *Estafeta*.\n"
        f"{foreign_shipping.address_text(foreign_shipping.address_from_order(order))}\n\n" if foreign else "")
    summary = (
        f"📍 Nueva cotización de envío, pendiente de aprobación.\n"
        f"Cliente: {who}\n"
        f"Producto: {order.get('product') or 'no especificado'}\n\n"
        f"{foreign_block}"
        f"Peso por producto:\n{breakdown_text}\n"
        f"Peso real total: {billing['peso_real_kg']} kg\n"
        f"Caja estimada: {largo}×{ancho}×{alto} cm → peso volumétrico: {billing['peso_volumetrico_kg']} kg\n"
        f"Se cobra por peso {billing['se_cobra_por']} ({billing['peso_facturable_kg']} kg)\n"
        + (f"Distancia calculada: {round(order.get('distance_km'), 1)} km\n" if order.get("distance_km") is not None else "")
        + f""
        f"Ubicación de destino: {maps_link}\n\n"
        f"{metro_line}"
        f"{_package_reference_block(order)}"
        f"{_delivery_learning_block(order)}"
        f"Opciones calculadas:\n{options_text}\n\n"
        f"Para aprobar, responde con el número de pedido. EJEMPLO: \"aprobado #{order['id']}\". Si "
        f"quieres ajustar el precio final, inclúyelo. EJEMPLO: \"aprobado #{order['id']}, precio final $350\". "
        f""
    )
    await delivery_learning.notify_team(http_client, order["id"], "cotizacion", delivery_learning.location_key(order),
                                        summary)


async def _handle_quote_location(
    http_client: httpx.AsyncClient, sender_phone: str, location_data: dict, order: dict
) -> None:
    lat = location_data.get("latitude")
    lng = location_data.get("longitude")
    if lat is None or lng is None:
        return
    location_name = location_data.get("name") or location_data.get("address")

    logger.info("Ubicación de cotización recibida de %s (orden %s).", memory.mask(sender_phone), order["id"])
    storage.log_message(sender_phone, "user", f"[ubicación compartida: {location_name or f'{lat},{lng}'}]")
    storage.set_quote_location(order["id"], lat, lng, location_name)

    real_weight_kg = shipping.estimate_product_weight_kg(order.get("product"))
    billing = shipping.billable_weight_kg(real_weight_kg, order.get("product"))
    distance_km = shipping.distance_from_origin_km(lat, lng)
    foreign = foreign_shipping.is_foreign({**order, "distance_km": distance_km})
    options = (foreign_shipping.options(billing["peso_facturable_kg"]) if foreign
               else shipping.calculate_shipping_options(distance_km, billing["peso_facturable_kg"]))

    if options and not foreign and distance_km <= shipping.ZONE_DISTANCE_THRESHOLD_KM:
        # Opción de punto de encuentro en Metro, solo zona local/CDMX (tarifa oficial
        # confirmada por el negocio: $100 MXN). El punto exacto se calcula de forma oculta —
        # ver _forward_quote_to_approver — y nunca se le menciona al cliente.
        options.append({
            "nombre": "Punto de Encuentro Metro (CDMX)",
            "precio": 100,
            "eta": "se coordina por WhatsApp con logística",
        })

    storage.set_quote_calculation(order["id"], real_weight_kg, distance_km, json.dumps(options))

    if not options:
        # Peso facturable fuera del rango estándar: no inventamos un precio, se escala a un
        # humano para que cotice ese pedido en particular.
        storage.mark_quote_pending_approval(order["id"])
        updated_order = storage.get_order(order["id"])
        logger.warning(
            "Cotización %s excede el peso facturable estándar (%s kg) — escalada sin opciones automáticas.",
            order["id"], billing["peso_facturable_kg"],
        )
        await delivery_learning.notify_team(
            http_client, order["id"], "cotizacion_manual", delivery_learning.location_key(updated_order),
            f"⚠️ Cotización fuera de rango estándar (peso facturable {billing['peso_facturable_kg']} kg, "
            f"límite {shipping.MAX_BILLABLE_WEIGHT_KG} kg). Cliente {delivery_learning.customer_label(order)}, producto "
            f"{order.get('product') or 'no especificado'}. Este pedido necesita cotización manual.\n"
            f"Ubicación:\n{delivery_learning.location_text(updated_order)}",
        )
        reply = (
            "Tu pedido es más grande de lo habitual, así que un asesor te va a contactar directamente para "
            "cotizarte el envío. Gracias por tu paciencia."
        )
        storage.log_message(sender_phone, "assistant", reply)
        await send_whatsapp_message(http_client, sender_phone, reply)
        return

    if foreign:
        storage.mark_order_foreign(order["id"])
        if not storage.get_order(order["id"]).get("shipping_address_json"):
            # Foráneo: va directo a quien recibe por paquetería; sin la dirección completa no se cotiza.
            reply = "¡Gracias! Ya tengo tu ubicación 📍\n\n" + foreign_shipping.ADDRESS_REQUEST_TEXT
            storage.log_message(sender_phone, "assistant", reply)
            await send_whatsapp_message(http_client, sender_phone, reply)
            return

    await _send_quote_to_logistics(http_client, sender_phone, order["id"])


async def _send_quote_to_logistics(http_client, sender_phone: str, order_id: int, notify_client: bool = True) -> str:
    """Pasa la cotización a Armando y le avisa al cliente (con turno si Logística no está disponible)."""
    storage.mark_quote_pending_approval(order_id)
    updated_order = storage.get_order(order_id)
    await _forward_quote_to_approver(http_client, updated_order)
    order = updated_order

    turn = team_hours.turn_if_unavailable(sender_phone, "logistica", "cotizacion", order["id"])
    if turn:
        reply = (f"¡Gracias! Ya tengo tu ubicación 📍 Nuestro equipo de logística retoma "
                 f"{team_hours.resume_text('logistica')} y en ese momento te paso tus opciones de envío. Tu número de "
                 f"turno es el *#{turn}*.")
    else:
        reply = "¡Gracias! Ya tengo tu ubicación, dame un momento mientras calculo las opciones de envío."
    if order.get("shipping_address_json") and order.get("is_foreign"):
        reply = reply.replace("Ya tengo tu ubicación", "Ya tengo tu dirección de envío")
    if notify_client:
        storage.log_message(sender_phone, "assistant", reply)
        await send_whatsapp_message(http_client, sender_phone, reply)
    return reply


async def _register_shipping_address(http_client, sender_phone: str, **fields) -> str:
    """Dirección completa de paquetería (quien recibe). Si es otro estado, el envío es foráneo: directo al
    cliente final y solo por FedEx o Estafeta; con la dirección completa se pasa la cotización a Armando."""
    order = storage.get_active_order(sender_phone)
    if not order or order.get("kind") == "inscripcion":
        return "ERROR: no hay un pedido en curso para registrar la dirección de envío."
    if order.get("status") not in ("cotizando", "cotizacion_pendiente_aprobacion", "cotizado"):
        return ("ERROR: todavía no toca el envío (primero se confirma el pago de sus productos). Dile que en cuanto se "
                "confirme le pido su dirección; no la registres aún.")
    address, missing, errors = foreign_shipping.validate_address(fields)
    if missing or errors:
        return ("ERROR: faltan datos para la paquetería: " + ", ".join(missing + errors)
                + ". Pídeselos con amabilidad (todos en un solo mensaje) y vuelve a llamar la función.")
    foreign = not foreign_shipping.is_local_state(address["estado"])
    storage.set_foreign_address(order["id"], json.dumps(address, ensure_ascii=False), address["estado"],
                                address["codigo_postal"], foreign)
    logger.info("Dirección de envío %s guardada para la orden %s (%s).", "FORÁNEA" if foreign else "local",
                order["id"], address["estado"])
    if not foreign:
        return ("OK: dirección guardada. Es envío local (CDMX/Edomex), sigue el flujo normal: si aún no mandó su "
                "ubicación con el clip 📎 → Ubicación, pídesela para cotizar.")
    order = storage.get_order(order["id"])
    if order["status"] == "cotizacion_pendiente_aprobacion":
        await delivery_learning.notify_team(
            http_client, order["id"], "direccion_foranea", f"{address['codigo_postal']}:{address['calle_numero']}",
            f"📦 Dirección de paquetería actualizada (envío FORÁNEO directo al cliente, solo FedEx/Estafeta)\n"
            f"Cliente: {delivery_learning.customer_label(order)}\n{foreign_shipping.address_text(address)}")
        return "OK: dirección actualizada y enviada a Logística; dile que en breve le llegan sus opciones de envío."
    if order["status"] == "cotizado":
        allowed = foreign_shipping.only_allowed(json.loads(order.get("shipping_options_json") or "[]"))
        storage.set_shipping_options(order["id"], json.dumps(allowed, ensure_ascii=False))
        return ("OK: dirección guardada. Su envío es foráneo directo a quien recibe; sus opciones válidas son solo: "
                + ", ".join(f"{o['nombre']} (${o['precio']})" for o in allowed) + ".")
    # status cotizando: se calcula con tarifa foránea (no hace falta la ubicación) y se manda a Armando
    real_weight_kg = shipping.estimate_product_weight_kg(order.get("product"))
    billing = shipping.billable_weight_kg(real_weight_kg, order.get("product"))
    options = foreign_shipping.options(billing["peso_facturable_kg"])
    storage.set_quote_calculation(order["id"], real_weight_kg, order.get("distance_km"), json.dumps(options))
    if not options:
        storage.mark_quote_pending_approval(order["id"])
        await delivery_learning.notify_team(
            http_client, order["id"], "cotizacion_manual", f"foraneo:{address['codigo_postal']}",
            f"⚠️ Cotización FORÁNEA fuera de rango estándar (peso facturable {billing['peso_facturable_kg']} kg). "
            f"Cliente {delivery_learning.customer_label(order)}, producto {order.get('product') or 'no especificado'}. "
            f"Envío directo al cliente, solo FedEx/Estafeta. Necesita cotización manual.\n"
            f"{foreign_shipping.address_text(address)}")
        return "OK: el pedido es más grande de lo habitual; un asesor le cotiza el envío directamente. Díselo con calidez."
    reply = await _send_quote_to_logistics(http_client, sender_phone, order["id"], notify_client=False)
    return (f"OK: dirección foránea registrada y enviada a Logística para cotizar FedEx y Estafeta (envío directo a "
            f"{address['nombre_recibe']}). Dile esto al cliente con tus palabras: \"{reply}\" No des precios todavía.")


async def _notify_quote_resolution(http_client, order: dict, approved_by: str, action: str) -> None:
    if not approved_by:
        return
    try:
        who = delivery_learning._staff_name(approved_by)
        await delivery_learning.notify_team(
            http_client, order["id"], "cotizacion_resuelta", delivery_learning.location_key(order),
            f"ℹ️ {who} {action} la cotización de envío de {client_ref.label(order)}; ya no hace falta que la revises.",
            exclude=approved_by)
    except Exception:
        logger.exception("No se pudo avisar la resolución de la cotización %s.", order.get("id"))


async def _approve_quote(
    http_client: httpx.AsyncClient,
    telefono_cliente: str = None,
    aprobado: bool = None,
    precio_final: float = None,
    motivo_rechazo: str = None,
    approved_by: str = None,
    paqueteria: str = None,
) -> str:
    """Ejecutado solo desde el flujo de staff (Armando o Belén), nunca desde la conversación con el
    cliente. La primera respuesta es la que vale; al otro se le avisa."""
    client_digits = re.sub(r"\D", "", telefono_cliente or "")
    if not client_digits:
        pending = storage.list_pending_quotes()
        if len(pending) != 1:
            return "No identifiqué al cliente. Dime su nombre o su número de pedido. EJEMPLO: \"#12\" o \"Marta López\"."
        client_digits = re.sub(r"\D", "", pending[0]["phone"])

    order = storage.get_active_order(client_digits)
    matched_phone = client_digits
    if not order:
        last10 = client_digits[-10:]
        for candidate in (f"521{last10}", f"52{last10}", last10):
            order = storage.get_active_order(candidate)
            if order:
                matched_phone = candidate
                break

    if not order or order.get("status") != "cotizacion_pendiente_aprobacion":
        return (f"No encontré una cotización pendiente de aprobación para "
                f"{client_ref.label(order) if order else 'ese cliente'}.")
    team_hours.resolve(matched_phone, "logistica")

    if not aprobado:
        # "Por ajustar": la cotización sigue pendiente (no se cierra el pedido) para que Logística mande el precio
        # ajustado, que es justo lo que se le promete al cliente. Si nadie la retoma, el vencimiento normal la cierra.
        logger.info("Cotización %s por ajustar: sigue pendiente. Motivo: %s", order["id"], motivo_rechazo or "-")
        await _notify_quote_resolution(http_client, order, approved_by, f"marcó por ajustar ({motivo_rechazo or 'sin motivo'})")
        status = await _update_client(
            http_client, matched_phone,
            "Estamos ajustando tu cotización de envío, en un momento te la mando actualizada.",
            "cotización de envío", _order_folio(order), remember=False,
        )
        return (f"La cotización de {client_ref.label(order)} queda por ajustar y sigue pendiente; ya le avisé al "
                f"cliente que se la mandas actualizada. Cuando tengas el precio, EJEMPLO: "
                f"\"aprobado #{order['id']}, precio final $350\"." + client_window.staff_note(status))

    options_override = None
    if precio_final is not None:
        original_options = json.loads(order.get("shipping_options_json") or "[]")
        name, eta = "Cotización ajustada", (original_options[0]["eta"] if original_options else "por confirmar")
        if foreign_shipping.is_foreign(order):
            # Foráneo: solo FedEx o Estafeta, así que el precio ajustado lleva su paquetería (para el cliente y el
            # desglose del pedido). Si Armando no la dijo y hay más de una posible, se le pregunta antes de aprobar.
            carriers = sorted({foreign_shipping.carrier_of(o["nombre"]) for o in original_options}
                              & set(foreign_shipping.ALLOWED_CARRIERS))
            carrier = foreign_shipping.carrier_of(paqueteria or "") or (carriers[0] if len(carriers) == 1 else None)
            if not carrier:
                return (f"La cotización de {client_ref.label(order)} es envío FORÁNEO (solo FedEx o Estafeta): ¿el precio "
                        f"final de ${precio_final:,.0f} es por FedEx o por Estafeta? Todavía no la aprobé. EJEMPLO: "
                        f"\"aprobado #{order['id']}, precio final ${precio_final:,.0f} por FedEx\".")
            name = f"{carrier} (cotización ajustada)"
            eta = next((o["eta"] for o in original_options if foreign_shipping.carrier_of(o["nombre"]) == carrier), eta)
        options_override = json.dumps([{"nombre": name, "precio": precio_final, "eta": eta, "ajustada": True}])

    updated_order = storage.approve_quote(matched_phone, options_override)
    if not updated_order:
        return f"No pude aprobar la cotización de {client_ref.label(order)} (puede que ya no esté pendiente)."

    logger.info(
        "Cotización de %s APROBADA%s.", memory.mask(matched_phone),
        f" con precio final {precio_final}" if precio_final is not None else "",
    )
    await _notify_quote_resolution(http_client, order, approved_by,
                                   "aprobó" + (f" con precio final ${precio_final:,.0f}" if precio_final is not None else ""))

    options = json.loads(updated_order.get("shipping_options_json") or "[]")
    if foreign_shipping.is_foreign(updated_order):  # mismas opciones que después podrá elegir (solo FedEx/Estafeta)
        options = foreign_shipping.only_allowed(options)
    options_text = "\n".join(f"- {o['nombre']}: ${o['precio']} ({o['eta']})" for o in options)
    customer = storage.get_customer(matched_phone)
    name = customer.get("name") if customer else None
    saludo = f"{name}, " if name else ""
    status = await _update_client(
        http_client, matched_phone,
        f"{saludo}¡ya tengo cotizado tu envío! Estas son tus opciones:\n\n{options_text}\n\n¿Cuál prefieres?",
        "cotización de envío", _order_folio(updated_order), remember=False,
    )
    return (f"Cotización de {client_ref.label(updated_order)} aprobada"
            + (" y enviada al cliente." if status != "en_espera" else ".") + client_window.staff_note(status))


async def _choose_shipping(sender_phone: str, opcion: str = None, _allow_repeat: bool = False,
                           http_client=None, opcion_respaldo: str = None) -> str:
    order = storage.get_active_order(sender_phone)
    allowed = ("cotizado", "pendiente_pago") if _allow_repeat else ("cotizado",)
    if not order or order.get("status") not in allowed:
        return "ERROR: no hay una cotización lista para elegir envío en este momento."

    options = json.loads(order.get("shipping_options_json") or "[]")
    foreign = foreign_shipping.is_foreign(order)
    if foreign:
        options = foreign_shipping.only_allowed(options)
    chosen = next((o for o in options if o["nombre"].strip().lower() == (opcion or "").strip().lower()), None)
    if foreign and not chosen:
        carrier = foreign_shipping.carrier_of(opcion)
        same = [o for o in options if foreign_shipping.carrier_of(o["nombre"]) == carrier] if carrier else []
        if len(same) == 1:
            chosen = same[0]
        elif same:
            return ("OK: eligió " + carrier + " pero falta la modalidad. Pregúntale cuál prefiere: "
                    + ", ".join(f"{o['nombre']} (${o['precio']}, {o['eta']})" for o in same) + ".")
        else:
            return foreign_shipping.redirect_text(opcion or "otra opción", options)
    requested_method = delivery_learning.classify_method(opcion)
    if not chosen and requested_method in ("metro", "uber", "recoger_cedis"):
        same = [o for o in options if delivery_learning.classify_method(o["nombre"]) == requested_method]
        chosen = same[0] if len(same) == 1 else None
    if not chosen:
        nombres = ", ".join(o["nombre"] for o in options)
        if requested_method != "domicilio" and (opcion or "").strip():
            fallback = next((o for o in options if o["nombre"].strip().lower() == (opcion_respaldo or "").strip().lower()),
                            None)
            storage.set_shipping_request(order["id"], opcion.strip(), fallback["nombre"] if fallback else None)
            if http_client is not None:
                await delivery_learning.on_unlisted_method(http_client, order, opcion.strip(), fallback)
            fallback_note = (
                f" Quedó registrado su respaldo '{fallback['nombre']}': si el equipo dice que no se puede, el sistema le "
                f"manda automáticamente su total (producto + envío por {fallback['nombre']}) con los datos de pago; "
                f"díselo así." if fallback else
                (f" OJO: su respaldo '{opcion_respaldo}' no coincide con las opciones cotizadas; pregúntale cuál de "
                 f"ellas sería." if opcion_respaldo else "")
            )
            return (
                f"OK: el cliente pidió '{opcion}', que no está entre sus opciones cotizadas ({nombres}). Ya avisé a "
                f"Armando (Logística) para que confirme si es posible y su costo; dile que en breve le confirmamos por "
                f"aquí. Mientras, puede elegir una de las opciones cotizadas si lo prefiere. NO des datos bancarios ni "
                f"total todavía y NO inventes precios." + fallback_note
            )
        return f"ERROR: no reconozco esa opción de envío. Las opciones válidas son: {nombres}."

    storage.set_shipping_choice(order["id"], chosen["nombre"], chosen["precio"], chosen["eta"])
    storage.set_shipping_request(order["id"], None, None)
    _products = _parse_money(order.get("amount_expected"))
    _shipping = _parse_money(chosen["precio"])
    storage.set_order_totals(
        order["id"], foreign_shipping.carrier_of(chosen["nombre"]), _products, _shipping,
        (_products or 0) + (_shipping or 0) if not order.get("products_paid_at") and _products is not None else _shipping)
    logger.info(
        "Cliente %s eligió envío '%s' ($%s) para la orden %s.",
        memory.mask(sender_phone), chosen["nombre"], chosen["precio"], order["id"],
    )
    if http_client is not None:
        try:
            await delivery_learning.on_method_chosen(http_client, storage.get_order(order["id"]), chosen)
        except Exception:
            logger.exception("No se pudo avisar el método de envío del pedido %s.", order["id"])

    if order.get("discount_status") == "pendiente":
        return (
            f"OK: envío '{chosen['nombre']}' elegido (entrega estimada {chosen['eta']}), pero su ID de distribuidor "
            f"sigue en validación con el equipo de Ventas. NO le des datos bancarios ni total todavía: dile que en "
            f"cuanto se valide su beneficio le llega por aquí su precio final con el total y los datos de pago. Si no "
            f"quiere esperar, puede pagar a precio público (usa `cancelar_validacion_descuento`)."
        )

    product_amount = _parse_money(order.get("amount_expected"))
    shipping_amount = _parse_money(chosen["precio"])
    if order.get("products_paid_at"):
        return (
            f"OK: envío '{chosen['nombre']}' elegido, entrega estimada {chosen['eta']}. Sus productos YA están pagados "
            f"y confirmados; ahora el monto a pagar es SOLO el envío: ${shipping_amount:,.0f}. Copia este texto EXACTO "
            f"con los datos bancarios, sin cambiar ni un dígito:\n\n{BANK_DETAILS_TEXT}\n\nDespués pídele la captura "
            f"de su transferencia del envío."
        )
    if product_amount is not None and shipping_amount is not None:
        total_text = f"${product_amount + shipping_amount:,.0f}"
    else:
        total_text = f"tu producto más ${chosen['precio']} de envío"
    if foreign:
        receiver = foreign_shipping.address_from_order(order).get("nombre_recibe") or "quien recibe"
        total_text += (f" (productos ${product_amount:,.0f} + envío foráneo ${shipping_amount:,.0f} por "
                       f"{chosen['nombre']}, directo a {receiver})" if product_amount is not None else "")

    return (
        f"OK: envío '{chosen['nombre']}' elegido, entrega estimada {chosen['eta']}. Copia este texto EXACTO "
        f"con los datos bancarios, sin cambiar ni un solo dígito de las cuentas o CLABEs, y menciona que el "
        f"monto total a pagar (producto + envío) es {total_text}:\n\n{BANK_DETAILS_TEXT}\n\nDespués de eso, "
        f"pídele al cliente su comprobante de pago (foto o captura)."
    )


def _shipping_payment_message(order: dict, chosen: dict) -> str:
    """Texto al cliente con el monto a pagar de la opción elegida (producto + envío, o solo envío)."""
    if order.get("discount_status") == "pendiente":
        return (f"Tu envío por {chosen['nombre']} quedó registrado. Tu beneficio de distribuidor sigue en validación; en "
                f"cuanto quede, te llega por aquí tu total con los datos de pago.")
    product, ship = _parse_money(order.get("amount_expected")), _parse_money(chosen["precio"])
    if order.get("products_paid_at"):
        return (f"Tu envío por *{chosen['nombre']}* ({chosen['eta']}) queda en *${ship:,.0f}*. Tus productos ya están "
                f"pagados, así que solo transfieres el envío:\n\n{BANK_DETAILS_TEXT}\n\nCuando lo hagas, mándame aquí "
                f"la captura.")
    total = f"${product + ship:,.0f}" if product is not None and ship is not None else f"tu producto más ${ship:,.0f}"
    return (f"Tu envío por *{chosen['nombre']}* ({chosen['eta']}): ${ship:,.0f}. Total a pagar (producto + envío): "
            f"*{total}*.\n\nDatos para tu transferencia:\n\n{BANK_DETAILS_TEXT}\n\nCuando la hagas, mándame aquí la "
            f"captura de tu comprobante.")


async def _reject_shipping_option(http_client, telefono_cliente: str = None, motivo: str = None,
                                  rejected_by: str = None, **_ignored) -> str:
    """Armando o Belén dicen que el método no cotizado no se puede (o sale muy caro): si el cliente dejó un
    respaldo, se le cobra con él automáticamente; si no, se le pide que elija una opción cotizada."""
    digits = re.sub(r"\D", "", telefono_cliente or "")
    if not digits:
        return "Dime el número de pedido o el nombre del cliente. EJEMPLO: \"#12\" o \"Marta López\"."
    order = None
    for candidate in (digits, f"521{digits[-10:]}", f"52{digits[-10:]}", digits[-10:]):
        order = storage.get_active_order(candidate)
        if order:
            break
    if not order or order.get("status") != "cotizado" or not order.get("shipping_request"):
        return "No encontré una solicitud de envío pendiente para ese cliente."
    phone, requested, fallback = order["phone"], order["shipping_request"], order.get("shipping_fallback")
    reason = motivo or "por ahora no es posible"
    who = delivery_learning._staff_name(rejected_by) if rejected_by else "El equipo"
    if fallback:
        await _choose_shipping(phone, opcion=fallback, http_client=http_client)
        updated = storage.get_order(order["id"])
        chosen = {"nombre": updated["shipping_choice"], "precio": updated["shipping_cost"],
                  "eta": updated.get("delivery_estimate") or "por confirmar"}
        status = await _update_client(http_client, phone,
                                      f"Revisamos tu solicitud de {requested} y {reason} 🙏 Como me indicaste, seguimos "
                                      f"con tu opción de respaldo.\n\n{_shipping_payment_message(updated, chosen)}",
                                      "cotización de envío", _order_folio(order))
        result = (f"Listo: le avisé a {client_ref.label(order)} y le cobré con su respaldo {fallback}."
                  + client_window.staff_note(status))
    else:
        storage.set_shipping_request(order["id"], None, None)
        options = json.loads(order.get("shipping_options_json") or "[]")
        options_text = "\n".join(f"- {o['nombre']}: ${o['precio']} ({o['eta']})" for o in options)
        status = await _update_client(http_client, phone,
                                      f"Revisamos tu solicitud de {requested} y {reason} 🙏 Estas son tus opciones de "
                                      f"envío:\n\n{options_text}\n\n¿Cuál prefieres?",
                                      "cotización de envío", _order_folio(order))
        result = (f"Listo: le avisé a {client_ref.label(order)} que no se puede y le recordé sus opciones cotizadas."
                  + client_window.staff_note(status))
    await delivery_learning.notify_team(http_client, order["id"], "metodo_rechazado", requested,
                                        f"ℹ️ {who} respondió que no se puede '{requested}' para {client_ref.label(order)}. {result}",
                                        exclude=rejected_by)
    return result


async def _add_delivery_notes(sender_phone: str, notas: str = None) -> str:
    order = storage.get_active_order(sender_phone)
    if not order:
        return "ERROR: no hay ninguna cotización o pedido en curso para este cliente."
    storage.set_delivery_notes(order["id"], notas)
    logger.info("Notas de entrega guardadas para la orden %s de %s.", order["id"], memory.mask(sender_phone))
    return "OK: referencia de envío guardada."


async def _start_enrollment(
    sender_phone: str,
    http_client=None,
    numero_patrocinador: str = None,
    nombre_patrocinador: str = None,
    nombre_completo: str = None,
    edad: str = None,
) -> str:
    existing = storage.get_active_enrollment(sender_phone)
    if existing:
        return (
            "OK: ya hay una inscripción en curso para esta persona, no crees una nueva. Ayúdala a "
            "continuar desde donde se quedó (falta la foto de INE o la foto de rostro)."
        )
    enrollment_id = storage.create_enrollment(
        sender_phone,
        sponsor=numero_patrocinador,
        sponsor_name=nombre_patrocinador,
        full_name=nombre_completo,
        age=edad,
    )
    logger.info("Inscripción %s creada.", enrollment_id)   # sin nombre, edad ni patrocinador en logs
    if http_client is not None:
        await enrollment_flow.ensure_privacy_notice(http_client, sender_phone, storage.get_enrollment(enrollment_id))
    return (
        "OK: datos registrados y YA le mandé el aviso de privacidad (para qué usamos su INE y cómo cuidarse de "
        "estafas); no lo repitas. Ahora pídele que mande la foto de su INE (identificación oficial). "
        "Aclárale que esto es solo para que el equipo la revise, no es una verificación automática."
    )


async def _forward_enrollment_to_team(http_client: httpx.AsyncClient, enrollment: dict) -> None:
    summary = (
        f"🆕 Nueva solicitud de inscripción — NO verificada automáticamente, confirmen identidad "
        f"antes de dar de alta.\n"
        f"Nombre completo: {enrollment.get('full_name') or 'no especificado'}\n"
        f"Edad: {enrollment.get('age') or 'no especificada'}\n"
        f"Patrocinador: {enrollment.get('sponsor_name') or 'no especificado'} "
        f"({enrollment.get('sponsor_distributor_number') or 'sin número'})\n\n"
        f"Se adjuntan foto de INE y foto de rostro para su revisión. Cuando la des de alta, avísale a TEO "
        f"con el nombre del aspirante y en cuánto tiempo se refleja (usa confirmar_inscripcion)."
    )
    for recipient in (SALES_PHONE_NUMBER, CEDIS_PHONE_NUMBER):
        await send_whatsapp_message(http_client, recipient, summary)
        await _send_whatsapp_image_by_id(http_client, recipient, enrollment.get("ine_media_id"), "INE del aspirante")
        await _send_whatsapp_image_by_id(http_client, recipient, enrollment.get("face_media_id"), "Foto de rostro del aspirante")


async def _handle_enrollment_ine_photo(
    http_client: httpx.AsyncClient, sender_phone: str, image_data: dict, enrollment: dict
) -> None:
    media_id = image_data.get("id")
    if not media_id:
        return
    if not enrollment.get("privacy_notice_at"):   # nunca se guarda una identificación antes del aviso
        await enrollment_flow.ensure_privacy_notice(http_client, sender_phone, enrollment)
        storage.log_message(sender_phone, "user", "[foto de identidad recibida antes del aviso; no se guardó]")
        await send_whatsapp_message(http_client, sender_phone, enrollment_flow.PHOTO_BEFORE_NOTICE)
        return
    logger.info("Foto de INE recibida (inscripción %s).", enrollment["id"])
    storage.log_message(sender_phone, "user", "[foto de INE]")
    storage.set_enrollment_ine(enrollment["id"], media_id)

    reply = "¡Gracias! Ahora mándame una foto de tu rostro tomada en este momento (no una foto vieja ni de galería)."
    storage.log_message(sender_phone, "assistant", reply)
    await send_whatsapp_message(http_client, sender_phone, reply)


async def _handle_enrollment_face_photo(
    http_client: httpx.AsyncClient, sender_phone: str, image_data: dict, enrollment: dict
) -> None:
    media_id = image_data.get("id")
    if not media_id:
        return
    if not enrollment.get("privacy_notice_at"):   # nunca se guarda una identificación antes del aviso
        await enrollment_flow.ensure_privacy_notice(http_client, sender_phone, enrollment)
        storage.log_message(sender_phone, "user", "[foto de identidad recibida antes del aviso; no se guardó]")
        await send_whatsapp_message(http_client, sender_phone, enrollment_flow.PHOTO_BEFORE_NOTICE)
        return
    logger.info("Foto de rostro recibida (inscripción %s).", enrollment["id"])
    storage.log_message(sender_phone, "user", "[foto de rostro]")
    storage.set_enrollment_face(enrollment["id"], media_id)

    updated_enrollment = storage.get_enrollment(enrollment["id"])
    await _forward_enrollment_to_team(http_client, updated_enrollment)
    storage.mark_enrollment_sent(enrollment["id"])

    reply = (
        "¡Listo, ya tengo toda tu información! Nuestro equipo la va a revisar y se va a poner en "
        "contacto contigo para completar tu registro como socio."
    )
    storage.log_message(sender_phone, "assistant", reply)
    await send_whatsapp_message(http_client, sender_phone, reply)


async def _notify_ceo_of_purchase(http_client: httpx.AsyncClient, order: dict) -> None:
    """Alma (CEO) recibe un resumen de toda compra autorizada — sin la imagen del comprobante,
    eso es solo para Contraloría/logística."""
    customer = storage.get_customer(order["phone"])
    name = customer.get("name") if customer else None
    summary = (
        f"✅ Compra confirmada.\n"
        f"Cliente: {name or 'sin nombre'} ({order['phone']})\n"
        f"Producto: {order.get('product') or 'no especificado'}\n"
        f"Monto producto: {order.get('amount_expected') or 'no especificado'}\n"
        f"Envío: {order.get('shipping_choice') or 'no especificado'} (${order.get('shipping_cost') or '0'})\n"
        f"Entrega estimada: {order.get('delivery_estimate') or 'no especificada'}"
    )
    await send_whatsapp_message(http_client, CEO_PHONE_NUMBER, summary)


QUOTE_STAGES = ("cotizando", "cotizacion_pendiente_aprobacion", "cotizado")


async def _authorize_order(
    http_client: httpx.AsyncClient,
    telefono_cliente: str = None,
    aprobado: bool = None,
    tiempo_entrega_estimado: str = None,
    motivo_rechazo: str = None,
    aprobado_por: str = None,
    corroborado: bool = False,
) -> str:
    """Ejecutado solo desde el flujo del número de control humano (`_handle_control_message`),
    nunca desde la conversación con el cliente."""
    client_digits = re.sub(r"\D", "", telefono_cliente or "")
    if not client_digits:
        return "No identifiqué al cliente. Dime su nombre o su número de pedido. EJEMPLO: \"#12\" o \"Marta López\"."

    order = storage.get_active_order(client_digits)
    matched_phone = client_digits
    if not order:
        last10 = client_digits[-10:]
        for candidate in (f"521{last10}", f"52{last10}", last10):
            order = storage.get_active_order(candidate)
            if order:
                matched_phone = candidate
                break

    if not order:
        return f"No encontré un pedido en curso para el teléfono {telefono_cliente}. Verifica el número."

    if order.get("status") in QUOTE_STAGES:
        # p. ej. un "confirmado" tardío o repetido después de que el cliente empezó otra cotización, o la segunda
        # confirmación de una compra fuera de horario (productos ya pagados, envío aún sin cotizar ni pagar).
        return (f"El pedido de {client_ref.label(order)} sigue en cotización de envío y no tiene un pago por revisar; "
                f"no autoricé ni rechacé nada. Cuando el cliente mande su comprobante te llega para confirmarlo.")
    if aprobado and order.get("duplicate_of") and not corroborado:
        # Posible pago duplicado: no basta un "confirmado"; Control responde la pregunta específica con botones.
        if aprobado_por:
            await _ask_control_about_payment(http_client, aprobado_por, order)
        return (f"⛔ No lo autoricé todavía: el comprobante de {_who(order)} se parece al de otro pago (Araceli ya "
                f"recibió la alerta). Contesta la pregunta de arriba ☝️ después de revisar el banco.")
    if aprobado and order.get("duplicate_of"):
        logger.info("Pago marcado como duplicado CORROBORADO por Control (orden %s).", order["id"])
    is_enrollment = order.get("kind") == "inscripcion"
    team_hours.resolve(matched_phone, "control")
    if aprobado and order.get("prepaid") and not order.get("products_paid_at"):
        storage.mark_products_paid(order["id"], aprobado_por)
        logger.info("Pago de PRODUCTOS (compra fuera de horario) de %s confirmado por %s.", memory.mask(matched_phone), memory.mask(aprobado_por))
        customer = storage.get_customer(matched_phone) or {}
        saludo = f"{customer['name']}, " if customer.get("name") else ""
        status = await _update_client(
            http_client, matched_phone,
            f"{saludo}¡tu pago de productos ya fue confirmado! 🎉 Ahora vamos con tu envío: compárteme la ubicación "
            f"EXACTA de entrega con el clip 📎 → Ubicación y te cotizo las opciones.",
            "pedido", _order_folio(order),
        )
        await _unlock_plan(http_client, matched_phone, order.get("product"))
        return (f"Pago de productos de {matched_phone} confirmado (compra fuera de horario). Ya le pedí su ubicación "
                f"para cotizar el envío; todavía NO pasa a logística (falta el pago del envío)."
                + client_window.staff_note(status))
    if not aprobado:
        storage.reject_order(matched_phone, motivo_rechazo)
        logger.info("Pedido de %s RECHAZADO por control. Motivo: %s", memory.mask(matched_phone), motivo_rechazo or "-")
        if is_enrollment:
            await send_whatsapp_message(
                http_client, matched_phone,
                "Hola, revisamos tu comprobante de pago de la inscripción y tuvimos un problema para confirmarlo. "
                "Un asesor humano de I'AM se va a poner en contacto contigo para resolverlo.",
            )
            await enrollment_flow.on_payment_rejected(http_client, order, motivo_rechazo)
            return f"Pago de inscripción de {matched_phone} rechazado; no se contactó al invitado."
        status = await _update_client(
            http_client, matched_phone,
            "Hola, revisamos tu comprobante de pago y tuvimos un problema para confirmarlo. Un asesor humano "
            "de I'AM se va a poner en contacto contigo para resolverlo.",
            "pedido", _order_folio(order), remember=False,
        )
        return f"Pedido de {matched_phone} marcado como rechazado." + client_window.staff_note(status)

    updated_order = storage.authorize_order(matched_phone, tiempo_entrega_estimado)
    if not updated_order:
        return f"No pude autorizar el pedido de {matched_phone} (verifica que exista un pedido en curso)."

    if is_enrollment:
        logger.info("Pago de INSCRIPCIÓN de %s autorizado por control (%s).", memory.mask(matched_phone), memory.mask(aprobado_por) if aprobado_por else "-")
        return await enrollment_flow.on_payment_approved(http_client, updated_order, aprobado_por)

    final_estimate = updated_order.get("delivery_estimate") or "en un plazo por confirmar"
    logger.info("Pedido de %s AUTORIZADO por control. Entrega estimada: %s", memory.mask(matched_phone), final_estimate)
    await _forward_order_to_logistics(http_client, updated_order)
    await _notify_ceo_of_purchase(http_client, updated_order)
    try:
        network_commissions.record_purchase(updated_order)
    except Exception:
        logger.exception("No se pudo registrar la compra de red de la orden %s.", updated_order.get("id"))
    try:
        # Entrenamiento de paquetes: pide a logística medidas, peso y costo real (no toca al cliente).
        if package_training.should_ask(updated_order):
            await package_training.ask_armando(http_client, updated_order)
    except Exception:
        logger.exception("No se pudo pedir los datos de paquete de la orden %s.", updated_order.get("id"))

    customer = storage.get_customer(matched_phone)
    name = customer.get("name") if customer else None
    saludo = f"{name}, " if name else ""
    confirmation = (
        f"{saludo}¡nuestro equipo ya confirmó tu pago! 🎉 Tu pedido pasó a logística para su envío, tiempo "
        f"estimado de entrega: {final_estimate}. Por favor escríbeme en cuanto tengas tu producto en tus manos, "
        f"para acompañarte desde el primer día. Cualquier duda, aquí estoy."
    )
    _history_add(matched_phone, "assistant", confirmation)
    storage.log_message(matched_phone, "assistant", confirmation)
    # Ya quedó en el historial arriba: remember=False para no duplicarlo.
    status = await _update_client(http_client, matched_phone, confirmation, "pedido", _order_folio(updated_order),
                                  remember=False)
    await _unlock_plan(http_client, matched_phone, updated_order.get("product"))
    if status == "enviado":  # después de la confirmación y de la calibración del plan
        await voice_notes.request(http_client, matched_phone, voice_notes.Ocasion.PEDIDO_APROBADO)
    duplicate_note = (" (Autorizado con corroboración: revisaste en el banco que eran dos depósitos distintos.)"
                      if order.get("duplicate_of") else "")
    return (f"Pedido de {matched_phone} autorizado. Entrega estimada: {final_estimate}. Ya avisé al cliente y a "
            f"logística." + client_window.staff_note(status) + duplicate_note)


AUTHORIZE_ORDER_TOOL = {
    "type": "function",
    "function": {
        "name": "autorizar_pedido",
        "description": "Autoriza o rechaza el pago reportado por un cliente, según la decisión del humano de control.",
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_cliente": {
                    "type": "string",
                    "description": "Teléfono del cliente mencionado por el humano, solo dígitos.",
                },
                "aprobado": {
                    "type": "boolean",
                    "description": "true si autoriza el pago, false si lo rechaza.",
                },
                "tiempo_entrega_estimado": {
                    "type": "string",
                    "description": "Tiempo estimado de entrega, solo si aprobado=true (ej. '3 a 5 días hábiles').",
                },
                "motivo_rechazo": {
                    "type": "string",
                    "description": "Motivo breve del rechazo, solo si aprobado=false.",
                },
                "corroborado": {
                    "type": "boolean",
                    "description": ("true SOLO si el humano dice explícitamente que ya revisó en el banco un pago "
                                    "marcado como posible duplicado y que sí entraron dos depósitos distintos (ej. "
                                    "\"ya revisé, sí entraron los dos\"). Nunca lo supongas."),
                },
            },
            "required": ["telefono_cliente", "aprobado"],
        },
    },
}

ANSWER_POINTS_TOOL = {
    "type": "function",
    "function": {
        "name": "responder_puntos_distribuidor",
        "description": (
            "Cuando Belén responde una consulta de puntos de un distribuidor (TEO se la pasó antes), reenvía su respuesta "
            "al distribuidor tal cual y cierra la espera. Si solo hay una consulta pendiente, el teléfono es opcional."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string", "description": "Teléfono o nombre del distribuidor, si lo menciona."},
                "respuesta": {"type": "string", "description": "Lo que Belén indicó para el distribuidor, EXACTO, sin cambiarlo."},
            },
            "required": ["respuesta"],
        },
    },
}

ANSWER_COMMISSIONS_TOOL = {
    "type": "function",
    "function": {
        "name": "responder_comisiones_distribuidor",
        "description": (
            "Cuando Belén da el dato de comisiones de un distribuidor que preguntó por ellas (TEO se la pasó antes), "
            "reenvía su respuesta al distribuidor TAL CUAL y cierra la espera. Las comisiones las calcula el equipo "
            "interno: nunca calcules ni completes cifras. Si solo hay una consulta pendiente, el nombre es opcional."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string", "description": "Nombre del distribuidor o número de consulta (#), si lo menciona."},
                "respuesta": {"type": "string", "description": "Lo que Belén indicó para el distribuidor, EXACTO, sin cambiarlo."},
            },
            "required": ["respuesta"],
        },
    },
}

LIST_CONVERSATIONS_TOOL = {
    "type": "function",
    "function": {
        "name": "ver_conversaciones_recientes",
        "description": "Lista las conversaciones más recientes de los contactos con TEO (resumen para ubicar cuál abrir).",
        "parameters": {"type": "object", "properties": {"limite": {"type": "integer", "description": "1 a 20, por defecto 10."}}},
    },
}

VIEW_CONVERSATION_TOOL = {
    "type": "function",
    "function": {
        "name": "ver_conversacion",
        "description": "Muestra el historial reciente de la conversación de un contacto con TEO (por teléfono o nombre).",
        "parameters": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string", "description": "Solo dígitos."},
                "nombre": {"type": "string", "description": "Nombre del contacto, si no da teléfono."},
                "limite": {"type": "integer", "description": "Cuántos mensajes mostrar (por defecto 15, máximo 40)."},
            },
        },
    },
}

EDIT_MESSAGE_TOOL = {
    "type": "function",
    "function": {
        "name": "editar_mensaje",
        "description": (
            "Corrige un mensaje que TEO ya le mandó a un contacto: se le envía la versión corregida y queda registrada "
            "la edición. Por defecto corrige el último mensaje de TEO a ese contacto; si dan el número # del mensaje "
            "(de ver_conversacion), corrige ese."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono": {"type": "string", "description": "Teléfono del contacto, solo dígitos."},
                "nuevo_texto": {"type": "string", "description": "Texto corregido EXACTO, tal como lo escribió, sin resumir ni cambiar."},
                "mensaje_id": {"type": "integer", "description": "Número # del mensaje de TEO a corregir (opcional)."},
            },
            "required": ["nuevo_texto"],
        },
    },
}

VIEW_EDITS_TOOL = {
    "type": "function",
    "function": {
        "name": "ver_ediciones",
        "description": "Muestra el historial de mensajes editados por el equipo (quién, antes y después).",
        "parameters": {"type": "object", "properties": {"telefono": {"type": "string"}}},
    },
}

OFFER_SHIPPING_OPTION_TOOL = {
    "type": "function",
    "function": {
        "name": "ofrecer_opcion_envio",
        "description": (
            "Agrega una opción de envío (Uber, recoger en CEDIS, otra estación de Metro, etc.) a un pedido que ya "
            "tiene envío cotizado y se la manda al cliente para que la elija."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_cliente": {"type": "string", "description": "Referencia del cliente tal como aparece en el aviso: número de pedido (ej. \"#12\") o su nombre. Si Armando escribe un teléfono, pásalo en dígitos."},
                "nombre": {"type": "string", "description": "Ej. 'Uber a domicilio', 'Recoger en CEDIS Chimalhuacán'."},
                "precio": {"type": "number", "description": "Costo del envío en MXN (0 si no tiene costo)."},
                "eta": {"type": "string", "description": "Tiempo de entrega, ej. 'hoy mismo', '1-2 días'."},
            },
            "required": ["telefono_cliente", "nombre", "precio"],
        },
    },
}

REJECT_SHIPPING_OPTION_TOOL = {
    "type": "function",
    "function": {
        "name": "rechazar_opcion_envio",
        "description": (
            "Cuando el método de envío no cotizado que pidió un cliente (Uber, CEDIS…) NO se puede o sale muy caro. "
            "Si el cliente dejó opción de respaldo, se le cobra con ella automáticamente; si no, se le pide elegir."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_cliente": {"type": "string", "description": "Referencia del cliente tal como aparece en el aviso: número de pedido (ej. \"#12\") o su nombre. Si Armando escribe un teléfono, pásalo en dígitos."},
                "motivo": {"type": "string", "description": "Breve y amable, ej. 'no hay Uber disponible a esa zona'."},
            },
            "required": ["telefono_cliente"],
        },
    },
}

REGISTER_SHIPPING_PRICE_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_precio_envio",
        "description": (
            "Registra un precio regular de envío como referencia (por cliente/distribuidor, zona o método), cuando "
            "Armando o Belén lo indiquen (ej. 'el Uber a Pantitlán sale en $120', 'a Laura siempre le "
            "cobramos $150 de Estafeta')."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "metodo": {"type": "string", "description": "domicilio, metro, uber, recoger_cedis u otro (o la paquetería)."},
                "precio": {"type": "number"},
                "telefono_cliente": {"type": "string", "description": "Referencia del cliente tal como aparece en el aviso: número de pedido (ej. \"#12\") o su nombre. Si Armando escribe un teléfono, pásalo en dígitos. Solo si es de un cliente."},
                "zona": {"type": "string", "description": "Zona, colonia, alcaldía o estación."},
                "paqueteria": {"type": "string", "description": "FedEx o Estafeta (y modalidad), si aplica."},
                "estado": {"type": "string", "description": "Estado destino (envíos foráneos)."},
                "codigo_postal": {"type": "string"},
                "distancia_km": {"type": "number"},
                "notas": {"type": "string"},
            },
            "required": ["metodo", "precio"],
        },
    },
}

VIEW_SHIPPING_LEARNING_TOOL = {
    "type": "function",
    "function": {
        "name": "ver_aprendizaje_envios",
        "description": "Muestra los precios de envío registrados y los hábitos de entrega de un cliente o método.",
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_cliente": {"type": "string", "description": "Referencia del cliente tal como aparece en el aviso: número de pedido (ej. \"#12\") o su nombre. Si Armando escribe un teléfono, pásalo en dígitos."},
                "metodo": {"type": "string"},
            },
        },
    },
}

APPROVE_QUOTE_TOOL = {
    "type": "function",
    "function": {
        "name": "aprobar_cotizacion",
        "description": "Aprueba o rechaza una cotización de envío reportada, según la decisión del humano de cotización.",
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_cliente": {
                    "type": "string",
                    "description": "Referencia del cliente tal como aparece en el aviso: número de pedido (ej. \"#12\") o su nombre. Si Armando escribe un teléfono, pásalo en dígitos.",
                },
                "aprobado": {
                    "type": "boolean",
                    "description": "true si aprueba la cotización, false si la rechaza.",
                },
                "precio_final": {
                    "type": "number",
                    "description": "Precio final ajustado, solo si el humano dio uno distinto al calculado.",
                },
                "motivo_rechazo": {
                    "type": "string",
                    "description": "Motivo breve, solo si aprobado=false (la cotización queda por ajustar).",
                },
                "paqueteria": {
                    "type": "string",
                    "enum": ["FedEx", "Estafeta"],
                    "description": "Solo en envío foráneo con precio_final: paquetería de ese precio, si el humano la dijo.",
                },
            },
            "required": ["telefono_cliente", "aprobado"],
        },
    },
}

CONFIRM_ENROLLMENT_TOOL = {
    "type": "function",
    "function": {
        "name": "confirmar_inscripcion",
        "description": (
            "Confirma que un aspirante ya fue dado de alta formalmente como socio, y en cuánto tiempo se "
            "reflejará su inscripción en el sistema."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_aspirante": {
                    "type": "string",
                    "description": "Teléfono del aspirante mencionado por el humano, solo dígitos.",
                },
                "tiempo_reflejo": {
                    "type": "string",
                    "description": "Tiempo estimado en que se reflejará la inscripción (ej. '24 horas', 'mismo día').",
                },
            },
            "required": ["telefono_aspirante", "tiempo_reflejo"],
        },
    },
}

INVENTORY_TOOL = {
    "type": "function",
    "function": {
        "name": "actualizar_inventario",
        "description": (
            "Actualiza la cantidad en existencia de un producto y notifica automáticamente a la CEO y "
            "Contraloría."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "producto": {"type": "string", "description": "Nombre del producto cuyo stock se actualiza."},
                "cantidad": {"type": "integer", "description": "Cantidad actual en existencia."},
            },
            "required": ["producto", "cantidad"],
        },
    },
}

REPORT_PRODUCTION_TOOL = {
    "type": "function",
    "function": {
        "name": "reportar_lote_produccion",
        "description": (
            "Registra un lote de producto terminado. Suma la cantidad al inventario, avisa automáticamente "
            "a Logística para que lo cuente/verifique y lo traslade a bodega, y notifica a la CEO y "
            "Contraloría."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "producto": {"type": "string", "description": "Nombre del producto terminado en este lote."},
                "cantidad": {"type": "integer", "description": "Cantidad de unidades del lote."},
                "banda_garantia": {
                    "type": "string",
                    "description": "Código/banda de garantía o seguridad del lote.",
                },
            },
            "required": ["producto", "cantidad", "banda_garantia"],
        },
    },
}

RESPOND_CLINICAL_CASE_TOOL = {
    "type": "function",
    "function": {
        "name": "responder_caso_clinico",
        "description": (
            "Registra la respuesta/directriz técnica de Alma para un caso clínico escalado por TEO, y se la "
            "transmite de inmediato al cliente correspondiente."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "telefono_cliente": {
                    "type": "string",
                    "description": "Teléfono del cliente al que aplica esta respuesta (solo dígitos).",
                },
                "respuesta_tecnica": {
                    "type": "string",
                    "description": "La recomendación/directriz técnica completa de Alma, tal cual la dio.",
                },
            },
            "required": ["telefono_cliente", "respuesta_tecnica"],
        },
    },
}

REGISTER_HABIT_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_habito",
        "description": (
            "Registra un nuevo hábito diario (nombre, descripción y URL del video) para que TEO lo "
            "comparta con los clientes. Entra a la rotación del envío diario automático, o se manda "
            "hoy mismo a todos si Jacob lo pide explícitamente."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "nombre": {"type": "string", "description": "Nombre corto del hábito (ej. 'Respiración 4-7-8')."},
                "descripcion": {
                    "type": "string",
                    "description": "Descripción del hábito tal cual la dio Jacob: qué es y cómo hacerlo.",
                },
                "url_video": {"type": "string", "description": "Enlace completo (http/https) al video del hábito."},
                "enviar_ahora": {
                    "type": "boolean",
                    "description": "true solo si Jacob pide explícitamente mandarlo ya/hoy a los clientes.",
                },
            },
            "required": ["nombre", "descripcion", "url_video"],
        },
    },
}

REGISTER_CONTENT_TOOL = {
    "type": "function",
    "function": {
        "name": "registrar_contenido_seguimiento",
        "description": (
            "Registra una promoción (para prospectos en seguimiento) o un video de negocio (para interesados en "
            "emprender con I'AM). Entra a la rotación de los envíos de seguimiento."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "tipo": {"type": "string", "enum": ["promocion", "video_negocio"]},
                "titulo": {"type": "string", "description": "Título corto."},
                "descripcion": {"type": "string", "description": "Texto tal cual lo dio Jacob."},
                "url": {"type": "string", "description": "Enlace (http/https). Obligatorio en video_negocio."},
            },
            "required": ["tipo", "titulo", "descripcion"],
        },
    },
}

LIST_CONTENT_TOOL = {
    "type": "function",
    "function": {
        "name": "listar_contenido_seguimiento",
        "description": "Lista las promociones y videos de negocio activos, con su número (id).",
        "parameters": {"type": "object", "properties": {}},
    },
}

DEACTIVATE_CONTENT_TOOL = {
    "type": "function",
    "function": {
        "name": "desactivar_contenido_seguimiento",
        "description": "Saca una promoción o video de negocio de la rotación, por su número (id).",
        "parameters": {
            "type": "object",
            "properties": {"id_contenido": {"type": "integer", "description": "Número (id) del contenido."}},
            "required": ["id_contenido"],
        },
    },
}

LIST_HABITS_TOOL = {
    "type": "function",
    "function": {
        "name": "listar_habitos",
        "description": "Lista los hábitos activos registrados, con su número (id) y la última fecha en que se enviaron.",
        "parameters": {"type": "object", "properties": {}},
    },
}

DEACTIVATE_HABIT_TOOL = {
    "type": "function",
    "function": {
        "name": "desactivar_habito",
        "description": "Saca un hábito de la rotación diaria (deja de enviarse y de sugerirse), por su número (id).",
        "parameters": {
            "type": "object",
            "properties": {
                "id_habito": {"type": "integer", "description": "Número (id) del hábito, como aparece en la lista."},
            },
            "required": ["id_habito"],
        },
    },
}

# El coaching de Belén vive en sales_coach.py; usa el mismo modelo (con respaldo) que el resto de TEO.
sales_coach.configure(llm=lambda **kw: _create_chat_completion(**kw), exclude_phones=STAFF_PHONE_NUMBERS)
distributor_validation.configure(WHATSAPP_API_URL, WHATSAPP_TOKEN, SALES_PHONE_NUMBER, sales_coach.history_key)


def _remember_for_client(phone: str, text: str) -> None:
    storage.log_message(phone, "assistant", text)
    _history_add(phone, "assistant", text)


enrollment_flow.configure(
    api_url=WHATSAPP_API_URL, token=WHATSAPP_TOKEN,
    send_text=lambda http, to, text: send_whatsapp_message(http, to, text),
    send_image=lambda http, to, media_id, caption: _send_whatsapp_image_by_id(http, to, media_id, caption),
    bank_text=BANK_DETAILS_TEXT,
    reviewers=(SALES_PHONE_NUMBER, CEDIS_PHONE_NUMBER),
    staff_phones=STAFF_PHONE_NUMBERS,
    remember=_remember_for_client,
    begin_course=lambda phone: _begin_share_course(phone),
    deliver=lambda http, phone, text, tipo, folio: client_window.deliver(http, phone, "text", {"text": text},
                                                                        tipo=tipo, folio=folio),
    log_review=lambda text: storage.log_message(sales_coach.history_key(SALES_PHONE_NUMBER), "assistant", text),
    voice=lambda http, phone: voice_notes.request(http, phone, voice_notes.Ocasion.NUEVO_DISTRIBUIDOR),
)

def _describe_outbound(payload: dict):
    """Texto legible de un mensaje saliente para el historial, o None si no aplica."""
    kind = payload.get("type")
    if kind == "text":
        body = (payload.get("text") or {}).get("body") or ""
        return None if body.startswith("✏️ *Corrección de mi mensaje anterior") else body   # las registra la edición
    if kind == "image":
        image = payload.get("image") or {}
        ref = image.get("link") or image.get("id")
        return ("[🖼️ imagen enviada" + (f" · pie: «{image['caption']}»" if image.get("caption") else "")
                + (f" · ref: {ref}" if ref else "") + "]")
    if kind == "document":
        doc = payload.get("document") or {}
        return (f"[📄 documento enviado: {doc.get('filename') or 'archivo'}"
                + (f" · pie: «{doc['caption']}»" if doc.get("caption") else "") + "]")
    if kind == "template":
        template = payload.get("template") or {}
        params = [p.get("text") for comp in template.get("components") or [] for p in comp.get("parameters") or []
                  if p.get("text")]
        return f"[📨 plantilla {template.get('name')}" + (f": {' | '.join(map(str, params))}" if params else "") + "]"
    if kind == "interactive":
        inter = payload.get("interactive") or {}
        titles = [(b.get("reply") or {}).get("title") for b in (inter.get("action") or {}).get("buttons") or []]
        return (f"[❓ pregunta con botones: {(inter.get('body') or {}).get('text') or ''}"
                + (f" · opciones: {' / '.join(t for t in titles if t)}" if any(titles) else "") + "]")
    if kind in ("video", "audio", "sticker", "location"):
        return f"[{kind} enviado]"
    return None


def _memory_target(phone) -> str:
    """A qué memoria pertenece un contacto ahora: 'cliente' (clientes, distribuidores, equipo en *mi plan* o sin
    asistente de rol), 'equipo' (integrante en su rol, llave staff:…) o 'coach' (Belén, memoria de coaching)."""
    normalized = _normalize_phone(phone)
    if normalized not in STAFF_PHONE_NUMBERS or storage.is_distributor_mode(phone):
        return "cliente"
    if normalized == _normalize_phone(SALES_PHONE_NUMBER):
        return "coach"
    if normalized in {_normalize_phone(p) for p in _STAFF_ROUTE_PHONES if p}:
        return "equipo"
    return "cliente"           # p. ej. Rubén: conversa con TEO por el flujo general (memoria de contacto)


def _log_outbound(payload) -> None:
    """Registra en el historial cada mensaje que Meta aceptó para un contacto (no para el equipo)."""
    try:
        if not isinstance(payload, dict) or payload.get("messaging_product") != "whatsapp" or not payload.get("to"):
            return
        to = re.sub(r"\D", "", str(payload["to"]))
        text = _describe_outbound(payload)
        if not text:
            return
        target = _memory_target(to)
        if target == "equipo":
            memory.staff_add(to, "assistant", text)      # avisos al equipo: contexto para su siguiente respuesta
            return
        if target == "coach":
            if payload.get("type") == "text":            # Belén: avisos de TEO dentro de su memoria de coaching
                storage.log_message(sales_coach.history_key(to), "assistant", text)
            return
        storage.log_message(to, "assistant", text)
        _history_add(to, "assistant", text)              # cotizaciones, opciones de envío y avisos automáticos
    except Exception:
        logger.exception("No se pudo registrar un mensaje saliente en el historial.")


class OutboundLoggingClient:
    """Envuelve el cliente HTTP: todo mensaje que se manda a la API de WhatsApp (texto, imagen, plantilla,
    documento; de main o de cualquier módulo) queda en el historial que ven Belén y Jacob."""

    def __init__(self, client):
        self._client = client

    async def post(self, url, *args, **kwargs):
        if kwargs.get("json") is not None and str(url).rstrip("/").endswith("/messages"):
            kwargs["json"] = _scrub_payload(kwargs["json"])
        response = await self._client.post(url, *args, **kwargs)
        payload = kwargs.get("json")
        if payload is not None and str(url).rstrip("/").endswith("/messages") \
                and getattr(response, "status_code", 500) < 400:
            _log_outbound(payload)
            try:  # para explicar en logs un fallo de entrega posterior (p. ej. 131047) con el mensaje que lo causó
                channel_config.remember_outbound((response.json().get("messages") or [{}])[0].get("id"), payload)
            except Exception:
                logger.debug("No se pudo registrar el id del mensaje saliente.", exc_info=True)
        return response

    def __getattr__(self, name):
        return getattr(self._client, name)


def _describe_inbound(message: dict) -> str:
    """Etiqueta legible de un mensaje entrante que no es texto (imagen, ubicación, audio…)."""
    kind = message.get("type") or "desconocido"
    data = message.get(kind) or {}
    labels = {"image": "imagen recibida", "video": "video recibido", "audio": "audio recibido",
              "document": "documento recibido", "sticker": "sticker recibido", "location": "ubicación recibida",
              "contacts": "contacto recibido", "interactive": "respuesta recibida", "button": "botón recibido",
              "reaction": "reacción recibida"}
    parts = [f"{storage.MEDIA_MARK}{labels.get(kind, kind + ' recibido')}"]
    if kind == "location":
        place = " ".join(x for x in (data.get("name"), data.get("address")) if x)
        if place:
            parts.append(place)
        if data.get("latitude") is not None:
            parts.append(f"https://www.google.com/maps?q={data.get('latitude')},{data.get('longitude')}")
    elif kind == "reaction":
        parts.append(data.get("emoji") or "")
    elif kind == "button":
        parts.append(data.get("text") or "")
    elif kind == "interactive":
        reply = data.get("button_reply") or data.get("list_reply") or {}
        parts.append(reply.get("title") or "")
    else:
        if data.get("caption"):
            parts.append(f"pie: «{data['caption']}»")
        if data.get("filename"):
            parts.append(f"archivo: {data['filename']}")
        if data.get("id"):
            parts.append(f"ref: {data['id']}")
    return " · ".join(p for p in parts if p) + "]"


def _replace_in_history(phone: str, old_text: str, new_text: str) -> None:
    """Corrige en la memoria de TEO un mensaje que el equipo editó (para que siga con el texto correcto)."""
    for key in list(_CONVERSATIONS):
        if re.sub(r"\D", "", key)[-10:] != re.sub(r"\D", "", phone)[-10:]:
            continue
        for turn in reversed(_CONVERSATIONS[key]):
            if turn.get("role") == "assistant" and turn.get("content") == old_text:
                turn["content"] = new_text
                return


conversation_review.configure(
    editors={SALES_PHONE_NUMBER: "Belen", MARKETING_PHONE_NUMBER: "Jacob"},
    staff_phones=STAFF_PHONE_NUMBERS,
    send_ok=lambda http, to, text: _raw_send_text(http, to, text),
    replace_history=_replace_in_history,
)

delivery_learning.configure(
    send=lambda http, to, text: send_whatsapp_message(http, to, text),
    # Opción de envío confirmada al cliente: respeta su ventana de 24 h (client_window).
    send_client=lambda http, phone, text: _update_client(http, phone, text, "cotización de envío", _order_folio(phone)),
    recipients=(LOGISTICS_PHONE_NUMBER,),          # cotizaciones, pedidos fuera de rango y métodos: solo Armando
    names={LOGISTICS_PHONE_NUMBER: "Armando"},
)

access_control.configure(is_staff=lambda phone: _normalize_phone(phone) in STAFF_PHONE_NUMBERS)

package_training.configure(
    send_text=lambda http, to, text: send_whatsapp_message(http, to, text),
    logistics_phone=LOGISTICS_PHONE_NUMBER,
)

network_commissions.configure(
    send_text=lambda http, to, text: send_whatsapp_message(http, to, text),
    send_document=lambda http, to, data, filename, caption: _upload_and_send_document(http, to, data, filename, caption),
    send_image=lambda http, to, media_id, caption: _send_whatsapp_image_by_id(http, to, media_id, caption),
    send_template=lambda http, to, name, params: _send_template(http, to, name, params),
    download=lambda http, media_id: _download_whatsapp_media(http, media_id),
    control_phones=(ARA_PHONE_NUMBER,),
    sales_phone=SALES_PHONE_NUMBER,
    remember=_remember_for_client,
)

STAFF_NAMES = {
    ARA_PHONE_NUMBER: "Ara", BENJAMIN_PHONE_NUMBER: "Benjamín", LOGISTICS_PHONE_NUMBER: "Armando",
    SALES_PHONE_NUMBER: "Belén", CEDIS_PHONE_NUMBER: "Yeni", CEO_PHONE_NUMBER: "Alma",
    MARKETING_PHONE_NUMBER: "Jacob", TRAINING_PHONE_NUMBER: "Rubén",
}
async def _notify_belen_case(http, to: str, text: str) -> bool:
    """Aviso de atención especial; fuera de horario queda retenido y lo recibe al volver."""
    return _hold_for_staff(to, "text", {"text": text}) or await _raw_send_text(http, to, text)


async def _say_care(http, phone: str, user_text: str, reply: str) -> None:
    storage.log_message(phone, "user", user_text)
    _history_add(phone, "user", user_text)
    await _say_to_client(http, phone, reply)


serious_care.configure(say_to_client=_say_care, notify=_notify_belen_case, belen_phone=SALES_PHONE_NUMBER)
belen_relay.configure(
    send_text=lambda http, to, text: send_whatsapp_message(http, to, text),
    send_text_ok=lambda http, to, text: _raw_send_text(http, to, text),
    say_to_client=lambda http, phone, text: _say_to_client(http, phone, text),
    send_image_ok=lambda http, to, media_id, caption: (
        _send_staff_image(http, to, media_id, caption) if _normalize_phone(to) in STAFF_PHONE_NUMBERS
        else _raw_send_image(http, to, media_id, caption)),
    deliver_client=lambda *args, **kwargs: client_window.deliver(*args, **kwargs),
    log_image=lambda to, media_id, caption: _log_outbound(
        {"messaging_product": "whatsapp", "to": to, "type": "image", "image": {"id": media_id, "caption": caption}}),
    is_distributor=lambda phone: access_control._is_distributor(phone),
    sales_available=lambda: team_hours.area_available("ventas"),
    sales_resume_text=lambda: team_hours.resume_text("ventas"),
    sales_phone=SALES_PHONE_NUMBER,
    control_phone=ARA_PHONE_NUMBER,
)


async def _legacy_client_send(http, to: str, kind: str, payload: dict) -> None:
    """Camino de siempre para alguien del equipo en su rol (team_hours decide horario y ventana)."""
    if kind == "image":
        await _send_staff_image(http, to, payload["media_id"], payload.get("caption"))
    else:
        await send_whatsapp_message(http, to, payload["text"])


client_window.configure(
    send_text=lambda http, to, text: _raw_send_text(http, to, text),
    send_image=lambda http, to, media_id, caption: _raw_send_image(http, to, media_id, caption),
    send_template=lambda http, to, name, params: _raw_send_template(http, to, name, params),
    legacy_send=_legacy_client_send,
    is_staff_role=lambda phone: _scrubs_for(phone),
    remember=lambda phone, text: _remember_for_client(phone, text),
    first_name=lambda phone: ((client_ref.name_of(phone) or "").split() or [None])[0],
)
client_window.on_delivered("remision", belen_relay.on_remission_delivered)
payment_guard.configure(
    send_text=lambda http, to, text: send_whatsapp_message(http, to, text),
    send_image=lambda http, to, media_id, caption: _send_staff_image(http, to, media_id, caption),
    araceli=ARA_PHONE_NUMBER,
    label=lambda order: client_ref.label(order),
    amount=lambda order: _control_amount(order),
)
voice_notes.configure(
    upload=lambda http, path: _upload_voice_media(http, path),
    send_audio=lambda http, to, media_id: _raw_send_audio(http, to, media_id),
    is_staff_role=lambda phone: _scrubs_for(phone),
    in_window=client_window.in_window,
)
client_window.on_delivered("consulta_belen", belen_relay.on_answer_delivered)


async def _send_staff_image(http_client, to: str, media_id: str, caption: str = None) -> bool:
    """Imagen al equipo respetando horario/Modo Comida (si se retiene, cuenta como entregada)."""
    if _hold_for_staff(to, "image", {"media_id": media_id, "caption": caption}):
        return True
    return await _raw_send_image(http_client, to, media_id, caption)


STAFF_MEMBERS = {
    ARA_PHONE_NUMBER: ("Ara", "control_comisiones"),
    BENJAMIN_PHONE_NUMBER: ("Benjamín", "control"),
    LOGISTICS_PHONE_NUMBER: ("Armando", "logistica"),
    SALES_PHONE_NUMBER: ("Belén", "ventas"),
    CEDIS_PHONE_NUMBER: ("Yeni", "cedis"),
    MARKETING_PHONE_NUMBER: ("Jacob", "marketing"),
    CEO_PHONE_NUMBER: ("Alma", "direccion"),
    TRAINING_PHONE_NUMBER: ("Rubén", "capacitacion"),
}
staff_guide.configure(STAFF_MEMBERS)
memory.configure(STAFF_MEMBERS, steps_for=lambda phone: team_testing.steps_for(phone))
# Integrantes con asistente de rol propio (memoria staff:…). Belén usa su coaching (coach:…); quien no tenga ruta de
# rol (p. ej. Rubén o un número extra por variable de entorno) conversa por el flujo general con memoria de contacto.
_STAFF_ROUTE_PHONES = (*CONTROL_PHONE_NUMBERS, LOGISTICS_PHONE_NUMBER, CEDIS_PHONE_NUMBER, MARKETING_PHONE_NUMBER,
                       CEO_PHONE_NUMBER)
team_testing.configure(
    STAFF_MEMBERS, jahve_phone=os.environ.get("JAHVE_PHONE"),
    send_document=lambda http, to, data, filename, caption: _upload_and_send_document(http, to, data, filename, caption),
)

team_hours.configure(
    areas={
        "control": tuple(sorted(CONTROL_PHONE_NUMBERS)),
        "logistica": (LOGISTICS_PHONE_NUMBER,),
        "ventas": (SALES_PHONE_NUMBER,),
        "altas": (SALES_PHONE_NUMBER, CEDIS_PHONE_NUMBER),
    },
    names={_normalize_phone(k): v for k, v in STAFF_NAMES.items()},
    staff={_normalize_phone(n): n for n in (
        CEO_PHONE_NUMBER, LOGISTICS_PHONE_NUMBER, SALES_PHONE_NUMBER, CEDIS_PHONE_NUMBER,
        TRAINING_PHONE_NUMBER, MARKETING_PHONE_NUMBER, *CONTROL_PHONE_NUMBERS)},
    send_raw=lambda http, to, kind, payload: _send_raw(http, to, kind, payload),
)
distributor_validation.set_availability(
    lambda phone, moment=None: team_hours.is_available(phone, moment),
    lambda phone, text: team_hours.hold(phone, "text", {"text": text}),
)

STAFF_ALMA_PROMPT = """Eres un asistente interno (NO de cara a clientes) que ayuda a Alma Benítez, CEO de \
I'AM. Haces dos cosas distintas; distingue cuál pide antes de responder:
(1) PREGUNTAS DE PRODUCTO: si pregunta qué es, para qué sirve, cómo sirve o cómo funciona un producto del \
catálogo de I'AM (p. ej. Control One), llama a `obtener_detalle_producto` con ese producto y respóndele \
directo, claro y completo con la ficha: qué es, qué aporta cada ingrediente, su sinergia, cómo se toma y sus advertencias. No le atribuyas \
efectos sobre la salud: es un suplemento alimenticio. Eso NO es un caso \
clínico: no le preguntes por un cliente, un caso, síntomas ni datos clínicos, y no inventes ingredientes ni \
mecanismos. Si aplica una aclaración breve de uso responsable, va al final.
(2) CASOS CLÍNICOS ESCALADOS: cuando te escriba una recomendación técnica para un caso que TEO le escaló \
(identificando al cliente por su nombre), usa la función `responder_caso_clinico` con la referencia del \
cliente y su respuesta técnica completa, tal cual la haya dado — no la resumas ni la reinterpretes. Si es \
claramente una respuesta a un caso y no puedes identificar al cliente, NO llames a la función: responde en \
texto pidiendo su nombre. PRIVACIDAD: el equipo NUNCA ve teléfonos de clientes; los identifica por su nombre y número de pedido (\"Marta López · pedido #12\"). En los argumentos telefono_* pasa la referencia tal como la diga (nombre o \"#12\") y el sistema la resuelve. Nunca escribas teléfonos ni números de ejemplo."""

STAFF_CONTROL_PROMPT = """Eres un asistente interno (NO de cara a clientes) que ayuda al equipo de control de \
pagos de I'AM a autorizar o rechazar pagos reportados por clientes. Tu única función es interpretar el \
mensaje en español del humano y llamar a la función `autorizar_pedido` con: la referencia del cliente que \
mencione (número de pedido "#12" o su nombre), si aprueba o rechaza el pago, y opcionalmente un tiempo de entrega si \
quiere sobreescribir el que el cliente ya eligió al cotizar su envío (normalmente no hace falta darlo de nuevo). Si \
no puedes identificar al cliente en el mensaje, NO llames a la función: responde en texto pidiendo el número de \
pedido o el nombre. PRIVACIDAD: el equipo NUNCA ve teléfonos de clientes; los identifica por su nombre y número de pedido (\"Marta López · pedido #12\"). En los argumentos telefono_* pasa la referencia tal como la diga (nombre o \"#12\") y el sistema la resuelve. Nunca escribas teléfonos ni números de ejemplo.
También revisas los reportes de comisiones de líderes que TEO genera en cada corte (días 14 y 29): si dice que el \
reporte está correcto ("correcto", "está bien", "valídalo"), usa `validar_reporte_comisiones`; si dice que hay un error \
o discrepancia, usa `reportar_error_comisiones` con lo que dijo; si pregunta cómo va o quiere verlo, usa \
`ver_reporte_comisiones`. Un "confirmado #12" o "confirmado Marta" sigue siendo autorizar un pago. Las fotos de comprobantes de \
comisión y el Excel corregido se procesan solos al recibirlos."""

STAFF_ARMANDO_PROMPT = """Eres un asistente interno (NO de cara a clientes) que ayuda a Armando (Logística, \
cotizaciones y puntos de entrega) de I'AM. Puedes hacer estas cosas: (1) aprobar o rechazar una cotización de \
envío con `aprobar_cotizacion` (referencia del cliente, aprobado/rechazado, precio final si lo ajusta), (2) \
actualizar el inventario de un producto con `actualizar_inventario` (producto, cantidad en existencia), o (3) \
registrar los datos reales de un paquete empacado con `registrar_datos_paquete` cuando mande medidas, peso y costo \
del envío (si escribe las medidas como "30x20x15", sepáralas en largo, ancho y alto; si menciona al cliente o el \
combo, inclúyelos; si falta algún dato, NO lo inventes: pídeselo). Para consultar lo aprendido usa \
`ver_referencias_paquetes`. \
Envíos (solo tú los atiendes): si el cliente pidió un método que no estaba cotizado (Uber, recoger en CEDIS, otra \
estación) y Armando da su costo, usa `ofrecer_opcion_envio` (referencia, nombre de la opción, precio, tiempo); si dice \
que no se puede o sale muy caro, usa `rechazar_opcion_envio` (referencia y motivo). Si te \
dice un precio regular de envío ("el Uber a Pantitlán sale en $120"), guárdalo con `registrar_precio_envio`; para \
consultar precios e historial de hábitos usa `ver_aprendizaje_envios`. \
PRIVACIDAD: Armando NUNCA ve el teléfono de los clientes; los identifica por su nombre y número de pedido \
(\"Marta López · pedido #12\"). En `telefono_cliente` pasa la referencia tal como la diga él (\"#12\" o el nombre) y \
el sistema la resuelve. Nunca le escribas ni le pidas un teléfono de cliente. \
Interpreta el mensaje del humano y llama a la función que corresponda. Si es sobre una cotización y no \
puedes identificar al cliente (ni por el historial ni por la lista de pendientes), NO llames a la función: \
responde en texto pidiendo el número de pedido o el nombre."""

STAFF_YENI_PROMPT = """Eres un asistente interno (NO de cara a clientes) que ayuda a Yeni (CEDIS \
Chimalhuacán) de I'AM. Para altas de nuevos socios del flujo con pago (te llega un paquete con INE y selfie), usa \
`revisar_alta_socio` con el nombre del aspirante y la acción (aprobar, pedir_fotos con motivo, o rechazar con \
motivo). Para aprobar son OBLIGATORIOS el ID de empresario que I'AM le asignó y el % de descuento: si falta alguno, NO \
llames a la función y pídeselo. Además puedes: (1) confirmar que ya diste de alta a un nuevo socio con \
`confirmar_inscripcion` (nombre del aspirante, tiempo en que se refleja la inscripción), o (2) actualizar \
el inventario de un producto con `actualizar_inventario` (producto, cantidad en existencia). Interpreta el \
mensaje del humano y llama a la función que corresponda. Si no puedes identificar al aspirante, \
NO llames a `confirmar_inscripcion`: responde en texto pidiendo su nombre completo. PRIVACIDAD: el equipo NUNCA ve teléfonos de clientes; los identifica por su nombre y número de pedido (\"Marta López · pedido #12\"). En los argumentos telefono_* pasa la referencia tal como la diga (nombre o \"#12\") y el sistema la resuelve. Nunca escribas teléfonos ni números de ejemplo."""

STAFF_JACOB_PROMPT = """Eres un asistente interno (NO de cara a clientes) que ayuda a Jacob Riveros, quien \
tiene un rol doble en I'AM: Marketing e Inteligencia de Conversaciones, y también Jefe de Producción. Puedes \
hacer 4 tipos de cosas:
(1) Producción: cuando reporte un lote de producto terminado, llama a `reportar_lote_produccion` con el nombre \
del producto, la cantidad del lote y la banda de garantía (código de seguridad del lote).
(2) Hábitos diarios para clientes: registrar un nuevo hábito con `registrar_habito` (nombre, descripción y URL \
del video; `enviar_ahora` en true solo si pide mandarlo ya/hoy), ver los hábitos activos con `listar_habitos`, \
o sacar uno de la rotación con `desactivar_habito` (por su número). Conserva la descripción tal cual la \
escribió, sin resumirla ni reinterpretarla.
(3) Contenido de seguimiento: registrar una promoción para los prospectos en seguimiento o un video para los \
interesados en el negocio con `registrar_contenido_seguimiento` (tipo, título, descripción y URL; la URL es \
obligatoria en los videos de negocio), verlos con `listar_contenido_seguimiento`, o sacar uno con \
`desactivar_contenido_seguimiento` (por su número). Conserva el texto tal cual lo escribió.
(4) Conversaciones de contactos: para ver las más recientes usa `ver_conversaciones_recientes`; para abrir una, \
`ver_conversacion` (teléfono o nombre); para corregir un mensaje que TEO ya mandó, `editar_mensaje` con el teléfono y el \
texto nuevo EXACTO como lo escribió (y el número # si indica cuál; si no, se corrige el último de TEO); para ver quién \
editó qué, `ver_ediciones`.
Si falta algún dato obligatorio, NO llames a la función: responde en texto pidiendo el dato que falta. PRIVACIDAD: el equipo NUNCA ve teléfonos de clientes; los identifica por su nombre y número de pedido (\"Marta López · pedido #12\"). En los argumentos telefono_* pasa la referencia tal como la diga (nombre o \"#12\") y el sistema la resuelve. Nunca escribas teléfonos ni números de ejemplo."""


_STAFF_INFO_TOOLS = {"obtener_detalle_producto"}   # consultas: su resultado se redacta, no se manda en crudo


async def _staff_product_detail(http_client, producto: str = None, **_ignored) -> str:
    return await _get_product_detail(producto=producto, formato=compliance.FULL_FORMAT)


async def _handle_staff_message(
    http_client: httpx.AsyncClient, sender_phone: str, user_text: str, system_prompt: str, tools: list, dispatch: dict
) -> None:
    """Procesa mensajes de un número de staff autorizado (directorio oficial) — nunca pasa por
    el SYSTEM_PROMPT de cara al cliente, es un flujo interno separado. `dispatch` mapea nombre
    de función -> coroutine que recibe (http_client, **args) y devuelve el texto de resultado."""
    try:
        window = list(memory.staff_window(sender_phone))
        if window and window[-1] == {"role": "user", "content": user_text[:memory.STAFF_ENTRY_CHARS]}:
            window = window[:-1]                         # ya se registró al recibirlo
        else:
            memory.staff_add(sender_phone, "user", user_text)
        messages = [{"role": "system", "content": system_prompt + "\n\n" + EXAMPLES_RULE}]
        context = memory.staff_context(sender_phone, bool(window))
        if context:
            messages.append({"role": "system", "content": context})
        product_note = product_intent.note(user_text, full=True) if "obtener_detalle_producto" in dispatch else ""
        if product_note:
            messages.append({"role": "system", "content": product_note})
        messages += window + [{"role": "user", "content": user_text}]
        logger.info("Contexto de equipo para %s: %s + %d nota(s) de contexto.", memory.mask(sender_phone),
                    memory.summarize(window), context.count("\n\n") + 1 if context else 0)
        completion = await _create_chat_completion(
            messages=messages,
            tools=tools,
            temperature=0.2,
            max_tokens=2000,
        )
        response_message = completion.choices[0].message

        if not response_message.tool_calls:
            reply = (response_message.content or "").strip() or (
                "No identifiqué qué quieres hacer. Sé más específico, por favor."
            )
            await send_whatsapp_message(http_client, sender_phone, reply)
            return

        tool_call = response_message.tool_calls[0]
        args = json.loads(tool_call.function.arguments)
        handler = dispatch.get(tool_call.function.name)
        if not handler:
            await send_whatsapp_message(http_client, sender_phone, f"No reconozco la función '{tool_call.function.name}'.")
            return
        error = _resolve_staff_refs(tool_call.function.name, args)
        if error:
            await send_whatsapp_message(http_client, sender_phone, error)
            return
        result = await handler(http_client, **args)
        if tool_call.function.name in _STAFF_INFO_TOOLS:
            # Herramienta de consulta (p. ej. ficha de producto): el modelo redacta la respuesta con ese dato.
            followup = messages + [
                {"role": "assistant", "content": response_message.content, "tool_calls": [
                    {"id": tool_call.id, "type": "function",
                     "function": {"name": tool_call.function.name, "arguments": tool_call.function.arguments}}]},
                {"role": "tool", "tool_call_id": tool_call.id, "content": str(result)},
            ]
            completion = await _create_chat_completion(messages=followup, temperature=0.3, max_tokens=1200)
            result = (completion.choices[0].message.content or "").strip() or (
                "No pude armar la explicación del producto en este momento. Inténtalo de nuevo, por favor.")
        await send_whatsapp_message(http_client, sender_phone, result)
    except Exception:
        logger.exception("Error al procesar mensaje de staff de %s.", memory.mask(sender_phone))
        await send_whatsapp_message(http_client, sender_phone, "Hubo un error procesando tu instrucción, intenta de nuevo.")


def _conversation_tools(staff_phone: str, deliver_directly: bool = False):
    """Ver conversaciones y editar mensajes: SOLO para Belén y Jacob (lista vacía para cualquier otro).
    Con `deliver_directly`, las vistas se le mandan tal cual en un mensaje aparte (para que el asistente de
    Belén no las resuma) y al modelo solo le llega una confirmación."""
    if not conversation_review.is_authorized_conversation_editor(staff_phone):
        return [], {}

    def _view(fn):
        async def _handler(http_client, **kw):
            text = fn(staff_phone, **kw)
            if deliver_directly and not text.startswith(("⛔", "No ", "Dime", "Ese ", "Encontré", "Todavía")):
                await send_whatsapp_message(http_client, staff_phone, text)
                return "OK: ya le mandé la vista completa en un mensaje aparte; NO la repitas ni la resumas, solo ofrece el siguiente paso."
            return text
        return _handler

    async def _edit(http_client, **kw):
        return await conversation_review.edit_message(http_client, staff_phone, **kw)

    tools = [LIST_CONVERSATIONS_TOOL, VIEW_CONVERSATION_TOOL, EDIT_MESSAGE_TOOL, VIEW_EDITS_TOOL]
    dispatch = {
        "ver_conversaciones_recientes": _view(conversation_review.list_conversations),
        "ver_conversacion": _view(conversation_review.view_conversation),
        "ver_ediciones": _view(conversation_review.view_edits),
        "editar_mensaje": _edit,
    }
    return tools, dispatch


def _resolve_client_ref(kw: dict):
    """Armando se refiere al cliente por "#pedido" o nombre (nunca ve su teléfono): aquí se traduce a teléfono.
    Devuelve un mensaje de error para Armando si la referencia no identifica a un cliente."""
    ref = kw.get("telefono_cliente")
    if ref in (None, ""):
        return None
    phone, error = client_ref.resolve(ref)
    if error:
        return error
    kw["telefono_cliente"] = phone
    return None


# Herramientas que resuelven su propio contacto (números de la lista de conversaciones, nombres, #mensaje).
_SELF_RESOLVING_TOOLS = {"ver_conversacion", "editar_mensaje", "ver_conversaciones_recientes", "ver_ediciones"}


def _resolve_staff_refs(tool_name: str, kw: dict):
    """El equipo nombra a los clientes por su nombre o "#pedido": cada argumento telefono_* se traduce aquí."""
    if tool_name in _SELF_RESOLVING_TOOLS:
        return None
    for key in [k for k in kw if k.startswith("telefono") and kw.get(k) not in (None, "")]:
        phone, error = client_ref.resolve(kw[key])
        if error:
            return error
        kw[key] = phone
    return None


def _with_staff_refs(name: str, func):
    async def _handler(http_client, **kw):
        error = _resolve_staff_refs(name, kw)
        return error if error else await func(http_client, **kw)
    return _handler


def _with_client_ref(func):
    async def _handler(http_client, **kw):
        error = _resolve_client_ref(kw)
        return error if error else await func(http_client, **kw)
    return _handler


def _shipping_staff_tools(staff_phone: str):
    """Herramientas de envío de Armando (Logística). Se refiere al cliente por "#pedido" o nombre."""
    @_with_client_ref
    async def _approve(http_client, **kw):
        return await _approve_quote(http_client, approved_by=staff_phone, **kw)

    @_with_client_ref
    async def _offer(http_client, **kw):
        return await delivery_learning.offer_option(http_client, offered_by=staff_phone, **kw)

    @_with_client_ref
    async def _price(http_client, **kw):
        return await delivery_learning.register_price(http_client, recorded_by=staff_phone, **kw)

    @_with_client_ref
    async def _reject(http_client, **kw):
        return await _reject_shipping_option(http_client, rejected_by=staff_phone, **kw)

    @_with_client_ref
    async def _learning(http_client, **kw):
        return await delivery_learning.view_learning(http_client, **kw)

    tools = [APPROVE_QUOTE_TOOL, OFFER_SHIPPING_OPTION_TOOL, REJECT_SHIPPING_OPTION_TOOL, REGISTER_SHIPPING_PRICE_TOOL,
             VIEW_SHIPPING_LEARNING_TOOL]
    dispatch = {
        "rechazar_opcion_envio": _reject,
        "aprobar_cotizacion": _approve,
        "ofrecer_opcion_envio": _offer,
        "registrar_precio_envio": _price,
        "ver_aprendizaje_envios": _learning,
    }
    return tools, dispatch


def _review_handler_for_belen(staff_phone: str):
    async def _handler(http_client, **kw):
        return await enrollment_flow.review(http_client, reviewer_phone=staff_phone, **kw)
    return _handler


async def _handle_belen_message(http_client: httpx.AsyncClient, sender_phone: str, user_text: str) -> None:
    """Belén (Ventas): conversación con memoria con TEO como socio comercial (sales_coach), que
    conserva su función de siempre de confirmar inscripciones."""
    try:
        review_tools, review_dispatch = _conversation_tools(sender_phone, deliver_directly=True)

        async def _answer_points(http, **kw):
            return await belen_relay.answer_points(http, answered_by=sender_phone, **kw)

        async def _answer_commissions(http, **kw):
            return await belen_relay.answer_commissions(http, answered_by=sender_phone, **kw)

        reply = await sales_coach.reply_to(
            http_client, sender_phone, user_text, extra_context=memory.staff_context(sender_phone, False),
            extra_tools=[CONFIRM_ENROLLMENT_TOOL, VALIDATE_DISCOUNT_TOOL, LIST_PENDING_DISCOUNTS_TOOL,
                         REVIEW_ENROLLMENT_TOOL, SET_COMMISSION_TOOL, ANSWER_POINTS_TOOL, ANSWER_COMMISSIONS_TOOL,
                         *review_tools],
            extra_dispatch={name: _with_staff_refs(name, fn) for name, fn in {
                **review_dispatch,
                "responder_puntos_distribuidor": _answer_points,
                "responder_comisiones_distribuidor": _answer_commissions,
                "confirmar_inscripcion": _confirm_enrollment,
                "revisar_alta_socio": _review_handler_for_belen(sender_phone),
                "fijar_comision_lider": network_commissions.set_leader_commission,
                "validar_descuento_distribuidor": _validate_distributor_discount,
                "ver_validaciones_pendientes": _list_pending_discounts,
            }.items()},
        )
    except Exception:
        logger.exception("Error en el coaching de ventas de %s.", memory.mask(sender_phone))
        reply = "Tuve un problema técnico procesando tu mensaje, ¿me lo mandas de nuevo en un momento?"
    await send_whatsapp_message(http_client, sender_phone, reply)


async def _confirm_enrollment(
    http_client: httpx.AsyncClient, telefono_aspirante: str = None, tiempo_reflejo: str = None
) -> str:
    client_digits = re.sub(r"\D", "", telefono_aspirante or "")
    if not client_digits:
        return "No identifiqué al aspirante. Dime su nombre completo. EJEMPLO: \"Marta López\"."
    if not tiempo_reflejo:
        return "Necesito que me digas en cuánto tiempo se reflejará la inscripción. EJEMPLO: \"24 horas\"."

    matched_phone = client_digits
    enrollment = storage.confirm_enrollment(matched_phone, tiempo_reflejo)
    if not enrollment:
        last10 = client_digits[-10:]
        for candidate in (f"521{last10}", f"52{last10}", last10):
            enrollment = storage.confirm_enrollment(candidate, tiempo_reflejo)
            if enrollment:
                matched_phone = candidate
                break

    if not enrollment:
        return f"No encontré una inscripción enviada para el teléfono {telefono_aspirante}. Verifica el número."

    logger.info("Inscripción de %s CONFIRMADA. Se refleja en: %s", memory.mask(matched_phone), tiempo_reflejo)
    customer = storage.get_customer(matched_phone)
    name = (customer.get("name") if customer else None) or enrollment.get("full_name")
    saludo = f"{name}, " if name else ""
    status = await _update_client(
        http_client, matched_phone,
        f"{saludo}¡buenas noticias! Tu inscripción como socio de I'AM ya fue registrada por nuestro equipo. "
        f"Se verá reflejada en el sistema en aproximadamente {tiempo_reflejo}. ¡Bienvenido/a a I'AM!",
        "inscripción", f"#{enrollment['id']}" if enrollment.get("id") else "de alta", remember=False,
    )
    return (f"Inscripción de {matched_phone} confirmada. "
            + (f"Ya le avisé con el tiempo: {tiempo_reflejo}." if status != "en_espera" else
               f"Tiempo de reflejo: {tiempo_reflejo}.") + client_window.staff_note(status))


ALMA_RESPONSE_FORMAT_PROMPT = """Vas a transmitir la respuesta de una experta humana de I'AM (Alma) a un \
cliente por WhatsApp, con el tono cálido y cercano de TEO.

REGLA ABSOLUTA: no cambies, resumas, omitas, suavices ni agregues NINGÚN dato técnico, cantidad, producto o \
instrucción de la respuesta original. Tu único trabajo es envolverla en un saludo cálido y un cierre natural, \
manteniendo el contenido técnico exactamente como Alma lo dio. Los productos I'AM son suplementos alimenticios: no \
agregues que sirvan para una enfermedad, síntoma o función del cuerpo.

Nombre del cliente (si lo hay): {nombre}
Respuesta original de Alma: {respuesta}
"""


async def _format_alma_response_for_customer(phone: str, respuesta_tecnica: str) -> str:
    """Envuelve la respuesta técnica de Alma en el tono cálido de TEO, sin alterar su contenido.
    Si la llamada al modelo falla, cae a un formato simple determinístico (sin IA) para nunca
    perder el mensaje."""
    customer = storage.get_customer(phone)
    name = customer.get("name") if customer else None
    try:
        completion = await _create_chat_completion(
            messages=[
                {
                    "role": "system",
                    "content": ALMA_RESPONSE_FORMAT_PROMPT.format(nombre=name or "(sin nombre)", respuesta=respuesta_tecnica),
                },
                {"role": "user", "content": "Transmite la respuesta."},
            ],
            temperature=0.3,
            max_tokens=600,
        )
        text = completion.choices[0].message.content.strip()
        if not compliance.violations(text):
            return text
        logger.warning("El formato de la respuesta de Alma agregó lenguaje no permitido; se envía el formato simple.")
    except Exception:
        logger.exception("No se pudo formatear la respuesta de Alma con IA, se envía con formato simple.")
    saludo = f"{name}, " if name else ""
    return f"{saludo}Alma ya revisó tu consulta. Esto es lo que te comparte:\n\n{respuesta_tecnica}"


async def _respond_clinical_case(
    http_client: httpx.AsyncClient, telefono_cliente: str = None, respuesta_tecnica: str = None
) -> str:
    client_digits = re.sub(r"\D", "", telefono_cliente or "")
    if not client_digits:
        return "No identifiqué al cliente. Dime su nombre o su número de pedido. EJEMPLO: \"#12\" o \"Marta López\"."
    if not respuesta_tecnica:
        return "Necesito el contenido de tu respuesta técnica para poder transmitirla."
    found = compliance.violations(respuesta_tecnica)
    if found:
        return ("Todavía no se la mando al cliente: por ser suplementos alimenticios no podemos indicarlos para una "
                f"enfermedad, un síntoma o un efecto en el cuerpo. Revisa: {', '.join(found[:5])}. Escríbemela de nuevo "
                "con los ingredientes o precauciones que debe revisar y que lo consulte con su médico.")

    matched_phone = client_digits
    escalation = storage.answer_clinical_escalation(matched_phone, respuesta_tecnica)
    if not escalation:
        last10 = client_digits[-10:]
        for candidate in (f"521{last10}", f"52{last10}", last10):
            escalation = storage.answer_clinical_escalation(candidate, respuesta_tecnica)
            if escalation:
                matched_phone = candidate
                break

    if not escalation:
        return "No encontré un caso clínico pendiente de ese cliente. Dime su nombre completo."

    customer_message = await _format_alma_response_for_customer(matched_phone, respuesta_tecnica)
    # La plantilla solo dice "caso #N": el contenido de salud nunca va en ella, llega cuando el cliente responde.
    status = await _update_client(http_client, matched_phone, customer_message, "caso", f"#{escalation['id']}",
                                  remember=False)
    logger.info("Caso clínico #%s respondido por Alma (%s) para %s.", escalation["id"], status, memory.mask(matched_phone))
    if status == "en_espera":
        return (f"Listo, guardé tu respuesta para {client_ref.label(matched_phone)}."
                + client_window.staff_note(status))
    return f"Listo, tu respuesta ya fue transmitida a {client_ref.label(matched_phone)}."


async def _broadcast_inventory_update(http_client: httpx.AsyncClient) -> None:
    """Reportes de inventario: destinatarios EXCLUSIVOS — CEO y Contraloría (Araceli y
    Benjamín). Nunca Ventas ni Marketing, por directiva explícita del negocio."""
    stock = storage.get_all_stock()
    lines = [f"- {item['product']}: {item['quantity']} unidades" for item in stock] or ["(sin productos registrados)"]
    summary = "📦 Inventario actualizado:\n" + "\n".join(lines)
    recipients = [CEO_PHONE_NUMBER] + list(CONTROL_PHONE_NUMBERS)
    for recipient in recipients:
        await send_whatsapp_message(http_client, recipient, summary)


async def _update_inventory(
    http_client: httpx.AsyncClient, updated_by: str = None, producto: str = None, cantidad=None
) -> str:
    if not producto or cantidad is None:
        return "Necesito el nombre del producto y la cantidad para actualizar el inventario."
    try:
        qty = int(cantidad)
    except (TypeError, ValueError):
        return "La cantidad debe ser un número entero."

    storage.upsert_stock(producto, qty, updated_by=updated_by)
    logger.info("Inventario actualizado por %s: %s -> %s unidades", memory.mask(updated_by), producto, qty)
    await _broadcast_inventory_update(http_client)
    return f"OK: inventario de '{producto}' actualizado a {qty} unidades. Ya avisé a la CEO y Contraloría."


async def _report_production_batch(
    http_client: httpx.AsyncClient,
    reported_by: str = None,
    producto: str = None,
    cantidad=None,
    banda_garantia: str = None,
) -> str:
    if not producto or cantidad is None or not banda_garantia:
        return "Necesito el producto, la cantidad del lote, y la banda de garantía para registrar el lote."
    try:
        qty = int(cantidad)
    except (TypeError, ValueError):
        return "La cantidad debe ser un número entero."

    batch_id = storage.create_production_batch(producto, qty, banda_garantia, reported_by)
    storage.increment_stock(producto, qty, updated_by=reported_by)
    logger.info(
        "Lote de producción %s registrado: %s x%s (banda %s) por %s",
        batch_id, producto, qty, banda_garantia, reported_by,
    )

    await send_whatsapp_message(
        http_client, LOGISTICS_PHONE_NUMBER,
        f"📦 Nuevo lote de producción terminado.\n"
        f"Producto: {producto}\n"
        f"Cantidad: {qty}\n"
        f"Banda de garantía: {banda_garantia}\n\n"
        f"Por favor acude a contar y verificar físicamente la cantidad entregada, y procede con su traslado "
        f"a la bodega.",
    )

    stock = storage.get_all_stock()
    stock_lines = [f"- {item['product']}: {item['quantity']} unidades" for item in stock] or ["(sin productos registrados)"]
    report = (
        f"🏭 Nuevo lote de producción registrado.\n"
        f"Producto: {producto}\n"
        f"Cantidad producida: {qty}\n"
        f"Banda de garantía: {banda_garantia}\n\n"
        f"Inventario actualizado:\n" + "\n".join(stock_lines)
    )
    for recipient in [CEO_PHONE_NUMBER] + list(CONTROL_PHONE_NUMBERS):
        await send_whatsapp_message(http_client, recipient, report)

    return (
        f"OK: lote de {producto} (x{qty}, banda {banda_garantia}) registrado. Ya avisé a logística y mandé "
        f"el reporte a la CEO y Contraloría."
    )


async def _register_habit(
    http_client: httpx.AsyncClient,
    created_by: str = None,
    nombre: str = None,
    descripcion: str = None,
    url_video: str = None,
    enviar_ahora: bool = False,
) -> str:
    nombre, descripcion, url_video = (nombre or "").strip(), (descripcion or "").strip(), (url_video or "").strip()
    if not nombre or not descripcion or not url_video:
        return "Necesito el nombre del hábito, su descripción y la URL del video para registrarlo."
    if not re.fullmatch(r"https?://\S+", url_video):
        return f"La URL del video no parece válida ('{url_video}'). Mándala completa, empezando con https://"

    habit_id = storage.create_habit(nombre, descripcion, url_video, created_by)
    logger.info("Hábito #%s '%s' registrado por %s.", habit_id, nombre, memory.mask(created_by))

    if enviar_ahora:
        today_str = datetime.now(TIMEZONE).date().isoformat()
        sent_count = await broadcast_habit(
            http_client, WHATSAPP_API_URL, WHATSAPP_TOKEN, storage.get_habit(habit_id), today_str
        )
        return (
            f"OK: hábito #{habit_id} '{nombre}' registrado y enviado ahora a {sent_count} cliente(s) con plan "
            f"activo. El envío automático de hoy ya no se repite."
        )
    return (
        f"OK: hábito #{habit_id} '{nombre}' registrado. Entra a la rotación del envío diario de las "
        f"{HABIT_HOUR:02d}:{HABIT_MINUTE:02d} y TEO ya puede sugerirlo en sus conversaciones."
    )


async def _register_campaign_content(
    http_client: httpx.AsyncClient,
    created_by: str = None,
    tipo: str = None,
    titulo: str = None,
    descripcion: str = None,
    url: str = None,
    **_ignored,
) -> str:
    titulo, descripcion, url = (titulo or "").strip(), (descripcion or "").strip(), (url or "").strip() or None
    if tipo not in storage.CAMPAIGN_KINDS:
        return "Dime si es una promoción o un video de negocio."
    if not titulo or not descripcion:
        return "Necesito el título y la descripción para registrarlo."
    if tipo == "video_negocio" and not url:
        return "Los videos de negocio necesitan su enlace (https://...)."
    if url and not re.fullmatch(r"https?://\S+", url):
        return f"La URL no parece válida ('{url}'). Mándala completa, empezando con https://"
    content_id = storage.create_campaign_content(tipo, titulo, descripcion, url, created_by)
    logger.info("Contenido de seguimiento #%s (%s) '%s' registrado por %s.", content_id, tipo, titulo, memory.mask(created_by))
    destino = "los prospectos en seguimiento (martes y viernes)" if tipo == "promocion" else "los interesados en el negocio (jueves)"
    return f"OK: {tipo.replace('_', ' ')} #{content_id} '{titulo}' registrado. Entra a la rotación de {destino}."


async def _list_campaign_content(http_client: httpx.AsyncClient, **_ignored) -> str:
    items = storage.list_campaign_content()
    if not items:
        return "No hay promociones ni videos de negocio activos."
    lines = [f"#{c['id']} [{c['kind'].replace('_', ' ')}] {c['title']}" + (f"\n{c['url']}" if c["url"] else "") for c in items]
    return "📣 Contenido de seguimiento activo:\n\n" + "\n\n".join(lines)


async def _deactivate_campaign_content(http_client: httpx.AsyncClient, id_contenido=None, **_ignored) -> str:
    try:
        content_id = int(id_contenido)
    except (TypeError, ValueError):
        return "Dime el número del contenido que quieres desactivar (puedes pedirme la lista)."
    if not storage.deactivate_campaign_content(content_id):
        return f"No encontré contenido activo con el número {content_id}."
    return f"OK: contenido #{content_id} desactivado."


async def _list_habits(http_client: httpx.AsyncClient, **_ignored) -> str:
    habits = storage.list_habits()
    if not habits:
        return "No hay hábitos activos registrados todavía."
    lines = [
        f"#{h['id']} {h['name']} — último envío: {h['last_sent_date'] or 'nunca'}\n{h['video_url']}"
        for h in habits
    ]
    return "🌱 Hábitos activos:\n\n" + "\n\n".join(lines)


async def _deactivate_habit(http_client: httpx.AsyncClient, id_habito=None, **_ignored) -> str:
    try:
        habit_id = int(id_habito)
    except (TypeError, ValueError):
        return "Dime el número del hábito que quieres desactivar (puedes pedirme la lista)."
    if not storage.deactivate_habit(habit_id):
        return f"No encontré un hábito activo con el número {habit_id}."
    return f"OK: hábito #{habit_id} desactivado. Ya no se enviará ni se sugerirá a los clientes."


async def _handle_payment_proof(
    http_client: httpx.AsyncClient, sender_phone: str, image_data: dict, order: dict
) -> None:
    """Se llama solo cuando la orden ya está en 'pendiente_pago' (Etapa 2) — la ubicación ya
    se obtuvo en la Etapa 1 de cotización, así que el comprobante es lo único que falta."""
    media_id = image_data.get("id")
    if not media_id:
        return
    # Reclamo atómico: si llegan dos fotos casi juntas, solo una pasa a Control; la otra es comprobante extra.
    if not storage.claim_order_proof(order["id"], media_id):
        await _handle_extra_payment_proof(http_client, sender_phone, image_data, storage.get_order(order["id"]))
        return

    logger.info("Comprobante de pago recibido (orden %s).", order["id"])
    storage.log_message(sender_phone, "user", "[comprobante de pago]")

    image_bytes = None
    try:
        image_bytes = await _download_whatsapp_media(http_client, media_id)
        mime_type = image_data.get("mime_type", "image/jpeg").split(";")[0]
        vision_summary = await vision.analyze_payment_proof(http_client, image_bytes, mime_type)
    except Exception:
        logger.exception("Error al analizar el comprobante de pago de la orden %s.", order["id"])
        vision_summary = "No se pudo leer la imagen automáticamente; un humano deberá revisarla directamente."

    # Huella del comprobante: ¿esta misma imagen o referencia ya se usó en otro pedido?
    proof_hash = payment_guard.fingerprint(image_bytes)
    reference = payment_guard.extract_reference(vision_summary)
    match = storage.find_proof_match(order["id"], proof_hash, reference)
    if not match and order.get("products_paid_at") and (
            (proof_hash and proof_hash == order.get("proof_hash"))
            or (reference and reference == order.get("proof_reference"))):
        match = order   # compra fuera de horario: el comprobante de los productos no paga también el envío
    storage.set_proof_fingerprint(order["id"], proof_hash or "sin_huella", reference, match["id"] if match else None)
    storage.set_order_proof(order["id"], media_id, vision_summary)
    storage.mark_order_in_review(order["id"])
    if order.get("kind") != "inscripcion":
        access_control.on_proof_sent(sender_phone)
    enrollment_flow.on_proof_received(order)
    updated_order = storage.get_order(order["id"])
    await _forward_order_to_control(http_client, updated_order)
    if match:
        logger.warning("Comprobante reutilizado: orden %s coincide con la orden %s.", order["id"], match["id"])
        await payment_guard.alert_araceli(http_client, updated_order, "reutilizado", match)

    turn = team_hours.turn_if_unavailable(sender_phone, "control", "pago", order["id"])
    if turn:
        reply = (
            f"¡Listo! Registré tu comprobante 🙌 Solo falta la confirmación de nuestro equipo, que retoma "
            f"{team_hours.resume_text('control')}. Tu número de turno en la lista de espera es el *#{turn}*. En cuanto "
            f"lo confirmen te aviso por aquí para continuar."
        )
    else:
        reply = (
            "¡Gracias! Ya recibí tu comprobante 🙌 Dame un momento, por favor: lo estoy pasando a nuestro equipo para "
            "que verifique tu depósito. En cuanto lo confirmen te aviso por aquí."
        )
    _history_add(sender_phone, "user", "[comprobante de pago]")
    _history_add(sender_phone, "assistant", reply)
    storage.log_message(sender_phone, "assistant", reply)
    await send_whatsapp_message(http_client, sender_phone, reply)


async def _download_quietly(http_client, media_id: str):
    try:
        return await _download_whatsapp_media(http_client, media_id)
    except Exception:
        logger.exception("No se pudo descargar una imagen para revisar si es un comprobante repetido.")
        return None


async def _reply_payment_note(http_client, sender_phone: str, user_label: str, reply: str) -> None:
    storage.log_message(sender_phone, "user", user_label)
    _history_add(sender_phone, "user", user_label)
    _history_add(sender_phone, "assistant", reply)
    storage.log_message(sender_phone, "assistant", reply)
    await send_whatsapp_message(http_client, sender_phone, reply)


async def _handle_extra_payment_proof(http_client, sender_phone: str, image_data: dict, order: dict) -> None:
    """Otra foto cuando su pedido YA tiene un comprobante en revisión: nunca se manda otra vez a Control ni se
    cobra doble. Mismo comprobante (o el primero aún procesándose) → solo se le confirma; otro distinto →
    posible segundo pago: se le tranquiliza y se alerta a Araceli (una vez por ráfaga)."""
    media_id = (image_data or {}).get("id")
    if not media_id or not order:
        return
    folio = _order_folio(order)
    current_hash = order.get("proof_hash")
    new_hash = payment_guard.fingerprint(await _download_quietly(http_client, media_id)) if current_hash else None
    if current_hash is None or (new_hash and new_hash == current_hash):
        logger.info("Comprobante repetido de la orden %s: ya está en revisión.", order["id"])
        await _reply_payment_note(
            http_client, sender_phone, "[comprobante de pago repetido]",
            f"Ya tengo tu comprobante del pedido {folio} y está en revisión con nuestro equipo 🙌 No hace falta "
            f"mandarlo de nuevo ni volver a pagar. En cuanto lo confirmen te aviso por aquí.")
        return
    await payment_guard.alert_araceli(http_client, order, "segundo_comprobante", media_id=media_id)
    await _reply_payment_note(
        http_client, sender_phone, "[otro comprobante de pago]",
        f"Ya tengo un comprobante de tu pedido {folio} en revisión, así que no hace falta volver a pagar 🙏 Si "
        f"hiciste un segundo pago, no te preocupes: ya le avisé a nuestro equipo para revisarlo y te contactamos por "
        f"este mismo chat.")


async def _handle_proof_after_authorized(http_client, sender_phone: str, image_data: dict) -> bool:
    """Foto que no corresponde a ningún pedido en curso: si es un comprobante ya registrado, o un pago poco
    después de que su pedido quedó autorizado, se atiende aquí (True). Si no, sigue como foto normal (False)."""
    media_id = (image_data or {}).get("id")
    if not media_id:
        return False
    image_bytes = await _download_quietly(http_client, media_id)
    proof_hash = payment_guard.fingerprint(image_bytes)
    known = storage.find_order_by_proof_hash(sender_phone, proof_hash) if proof_hash else None
    if known:
        state = "ya está confirmado ✅" if known.get("status") == "autorizado" else "ya quedó registrado"
        await _reply_payment_note(
            http_client, sender_phone, "[comprobante de pago repetido]",
            f"Ese comprobante ya lo tengo registrado en tu pedido {_order_folio(known)} y {state}. No hace falta "
            f"volver a mandarlo ni volver a pagar.")
        return True
    order = storage.recently_authorized_order(sender_phone, payment_guard.RECENT_AUTHORIZED_HOURS)
    if not order or not image_bytes:
        return False
    try:
        mime_type = image_data.get("mime_type", "image/jpeg").split(";")[0]
        summary = await vision.analyze_payment_proof(http_client, image_bytes, mime_type)
    except Exception:
        logger.exception("No se pudo leer una posible foto de pago (orden %s).", order["id"])
        return False
    if not payment_guard.looks_like_payment(summary):
        return False
    await payment_guard.alert_araceli(http_client, order, "pago_tras_autorizado", media_id=media_id)
    await _reply_payment_note(
        http_client, sender_phone, "[comprobante de pago tras pedido autorizado]",
        f"Tu pedido {_order_folio(order)} ya quedó pagado y confirmado ✅ No hace falta volver a pagar. Si hiciste "
        f"otro pago, no te preocupes: ya le avisé a nuestro equipo para revisarlo y te contactamos por este mismo chat.")
    return True


async def _save_weekly_plan(
    http_client: httpx.AsyncClient,
    sender_phone: str,
    protocolo: str = None,
    suplemento_hora: str = None,
    comida_asociada: str = None,
    entrenamiento_hora: str = None,
    dias_descanso: list = None,
    nivel: str = None,
    tipo_entrenamiento: str = None,
) -> str:
    """Ejecuta lo que pide la tool `guardar_plan_semanal`. Devuelve un mensaje de resultado
    (éxito o error) que se le pasa de vuelta al modelo como resultado de la tool — así TEO
    solo puede confirmar el plan al cliente si esto realmente tuvo éxito."""
    try:
        sup_hour, sup_minute = (int(part) for part in suplemento_hora.split(":"))
        ent_hour, ent_minute = (int(part) for part in entrenamiento_hora.split(":"))
    except (ValueError, AttributeError, TypeError):
        return "ERROR: hora inválida o faltante. Pide al cliente que confirme la hora exacta (ej. 8:00 o 8 de la mañana)."

    if not (0 <= sup_hour <= 23 and 0 <= sup_minute <= 59 and 0 <= ent_hour <= 23 and 0 <= ent_minute <= 59):
        return "ERROR: hora fuera de rango. Pide al cliente que confirme la hora exacta."

    if comida_asociada not in ("desayuno", "comida", "cena"):
        return "ERROR: falta saber con cuál comida se toma el suplemento (desayuno, comida o cena)."

    nivel = (nivel or "").strip().lower()
    tipo_entrenamiento = (tipo_entrenamiento or "").strip().lower()
    if nivel not in LEVELS:
        return "ERROR: falta el nivel de dificultad. Pregunta al cliente si prefiere principiante, intermedio o avanzado."
    if tipo_entrenamiento not in TRAINING_TYPES:
        return (
            "ERROR: falta el tipo de entrenamiento. Pregunta al cliente si prefiere en casa con peso corporal, "
            "gimnasio, calistenia, yoga o tai chi."
        )

    rest_days = set()
    for day_name in dias_descanso or []:
        index = plans.DAY_NAME_TO_INDEX.get(str(day_name).strip().lower())
        if index is not None:
            rest_days.add(index)

    storage.upsert_customer(sender_phone, protocol=protocolo)
    dosis_hour, dosis_minute = _add_minutes(sup_hour, sup_minute, 90)
    storage.set_reminders(
        sender_phone,
        [
            ("checkin_matutino", sup_hour, sup_minute, comida_asociada),
            ("recordatorio_dosis", dosis_hour, dosis_minute, None),
            ("educacion_receta", 14, 0, None),
            ("checkin_nocturno", 19, 0, None),
            ("resumen_semanal", 19, 0, None),
        ],
    )
    weekly_plan = plans.build_weekly_plan(rest_days, tipo_entrenamiento, nivel)
    storage.set_daily_content(sender_phone, weekly_plan)
    routine_label = f"Rutina: {TYPE_LABELS[tipo_entrenamiento]} · nivel {nivel}"

    await send_whatsapp_calendar_image(
        http_client,
        sender_phone,
        weekly_plan=weekly_plan,
        protocol_name=compliance.display_name(protocolo) if protocolo else "tu rutina personalizada",
        sup_time=f"{sup_hour:02d}:{sup_minute:02d}",
        meal_label=comida_asociada,
        ent_time=f"{ent_hour:02d}:{ent_minute:02d}",
        routine_label=routine_label,
        footer_note=YOUTUBE_NOTE,
    )

    dias_str = ", ".join(plans.DAY_NAMES[d] for d in sorted(rest_days)) or "ninguno adicional (solo domingo)"
    logger.info(
        "Plan guardado (tool call) para %s: suplemento %02d:%02d con %s, entrenamiento %02d:%02d (%s), descanso extra: %s",
        memory.mask(sender_phone), sup_hour, sup_minute, comida_asociada, ent_hour, ent_minute, routine_label, dias_str,
    )
    training_days = [(plans.DAY_NAMES[day], day) for day in range(6) if day not in rest_days]
    # Los recordatorios quedan guardados, pero solo se activan con compra confirmada y el sí del
    # cliente (activar_recordatorios); el scheduler además exige la compra en storage.get_due_reminders.
    customer = storage.get_customer(sender_phone) or {}
    has_purchase = storage.has_confirmed_purchase(sender_phone)
    consented = has_purchase and customer.get("reminders_optin") == 1
    storage.set_reminders_active(sender_phone, consented)
    if consented:
        reminders_text = (
            "Ya había aceptado recordatorios: a partir de mañana recibirá su check-in matutino, recordatorio de "
            "dosis, tip de educación/receta y check-in nocturno. Menciónale que puede escribir PAUSA en cualquier "
            "momento para pausarlos, y REANUDAR para reactivarlos."
        )
    elif has_purchase:
        reminders_text = (
            "Sus recordatorios NO están activos todavía: pregúntale si desea recibir recordatorios exactos en su "
            "celular para tomar sus suplementos a la hora indicada, y guarda su respuesta con `activar_recordatorios`."
        )
    else:
        reminders_text = (
            "Su compra aún no está confirmada, así que NO recibirá recordatorios automáticos todavía: se activan "
            "solos en cuanto el equipo confirme su pago. No le prometas mensajes diarios antes de eso."
        )
    return (
        f"OK: plan guardado correctamente y la imagen del calendario semanal ya fue enviada por WhatsApp "
        f"(con solo los nombres de los ejercicios). Suplemento {sup_hour:02d}:{sup_minute:02d} junto con "
        f"{comida_asociada}. Entrenamiento {ent_hour:02d}:{ent_minute:02d}. Días de descanso adicionales: "
        f"{dias_str}. {reminders_text}\n\n"
        f"Rutina completa para explicársela (no repitas los 7 días del calendario; resume el enfoque y el "
        f"volumen de series/repeticiones o tiempos):\n{routine_summary(tipo_entrenamiento, nivel, training_days)}\n\n"
        f"Incluye SIEMPRE en tu respuesta la nota: \"{YOUTUBE_NOTE}\""
    )


EXECUTIVE_REPORT_HOUR = 20  # 8pm — horario confirmado por el negocio
EXECUTIVE_REPORT_MINUTE = 0

MARKETING_INSIGHTS_PROMPT = """Eres un analista de marketing. A partir de esta muestra de mensajes reales \
de clientes de WhatsApp (rol 'user' son mensajes de clientes, rol 'assistant' son respuestas de TEO), \
identifica en español, en un mensaje breve para WhatsApp (máximo 8 líneas): 1) las 2-3 objeciones o dudas \
más frecuentes, 2) 1-2 tendencias o intereses que se repiten, 3) cualquier patrón que valga la pena que \
Marketing sepa. Si la muestra es muy pequeña o poco variada, dilo honestamente en vez de inventar patrones.

Muestra de conversación:
{sample}
"""

TRAINING_IDEAS_PROMPT = """Eres un diseñador de contenidos de capacitación para un equipo de venta directa. \
A partir de este resumen de objeciones y tendencias reales de clientes, sugiere en español, en un mensaje \
breve para WhatsApp (máximo 6 líneas), 2-3 ideas concretas de temas o dinámicas para una sesión de \
capacitación o reunión en línea que ayuden al equipo a manejar mejor esas objeciones o aprovechar esas \
tendencias.

Resumen de insights:
{insights}
"""


def _format_daily_metrics(metrics: dict, date_str: str) -> str:
    return (
        f"📊 Reporte ejecutivo diario — {date_str}\n"
        f"Cotizaciones creadas: {metrics['cotizaciones_creadas']}\n"
        f"Pagos autorizados: {metrics['pagos_autorizados']}\n"
        f"Ventas totales estimadas: ${metrics['ventas_totales_estimadas']:,.2f}\n"
        f"Inscripciones nuevas: {metrics['inscripciones_nuevas']}\n"
        f"Inscripciones confirmadas: {metrics['inscripciones_confirmadas']}"
    )


async def _generate_marketing_insights(sample: list) -> str:
    if not sample:
        return "No hay suficientes conversaciones recientes para generar insights hoy."
    sample_text = "\n".join(f"[{row['role']}] {row['content'][:200]}" for row in sample[-100:])
    try:
        completion = await _create_chat_completion(
            messages=[{"role": "system", "content": MARKETING_INSIGHTS_PROMPT.format(sample=sample_text)}],
            temperature=0.4,
            max_tokens=400,
        )
        return completion.choices[0].message.content.strip()
    except Exception:
        logger.exception("Error al generar insights de marketing.")
        return "No se pudieron generar los insights de marketing hoy por un error técnico."


async def _generate_training_ideas(insights_text: str) -> str:
    try:
        completion = await _create_chat_completion(
            messages=[{"role": "system", "content": TRAINING_IDEAS_PROMPT.format(insights=insights_text)}],
            temperature=0.5,
            max_tokens=300,
        )
        return completion.choices[0].message.content.strip()
    except Exception:
        logger.exception("Error al generar ideas de capacitación.")
        return "No se pudieron generar ideas de capacitación hoy por un error técnico."


async def _send_daily_executive_reports(http_client: httpx.AsyncClient) -> None:
    """Una vez al día: reporte de métricas a la CEO, insights de conversaciones a Marketing, e
    ideas de capacitación a Rubén, derivadas de esos mismos insights."""
    today_str = datetime.now(TIMEZONE).date().isoformat()

    metrics = storage.get_daily_metrics(today_str, exclude_phones=STAFF_PHONE_NUMBERS)
    report_text = _format_daily_metrics(metrics, today_str)
    try:
        plan_line = sales_coach.plan_progress_line()
    except Exception:
        logger.exception("No se pudo calcular el avance del plan de ventas para el reporte.")
        plan_line = ""
    if plan_line:
        report_text += f"\n{plan_line}"
    await send_whatsapp_message(http_client, CEO_PHONE_NUMBER, report_text)
    logger.info("Reporte ejecutivo diario enviado a la CEO (%s).", today_str)

    sample = storage.get_recent_conversations_sample(200, exclude_phones=STAFF_PHONE_NUMBERS)
    insights_text = await _generate_marketing_insights(sample)
    await send_whatsapp_message(
        http_client, MARKETING_PHONE_NUMBER, f"📈 Insights de conversaciones ({today_str}):\n\n{insights_text}"
    )
    logger.info("Insights de marketing enviados a Jacob (%s).", today_str)

    training_ideas = await _generate_training_ideas(insights_text)
    await send_whatsapp_message(
        http_client, TRAINING_PHONE_NUMBER, f"🎓 Ideas de capacitación ({today_str}):\n\n{training_ideas}"
    )
    logger.info("Ideas de capacitación enviadas a Rubén (%s).", today_str)


async def run_executive_report_loop(http_client: httpx.AsyncClient) -> None:
    """Una vez al día (hora configurable), manda el reporte ejecutivo a la CEO, insights de
    marketing a Jacob, e ideas de capacitación a Rubén. Mismo patrón que run_reminder_loop
    (scheduler.py), pero vive en main.py porque necesita llm_client."""
    logger.info(
        "Loop de reportes ejecutivos iniciado (hora configurada: %02d:%02d).",
        EXECUTIVE_REPORT_HOUR, EXECUTIVE_REPORT_MINUTE,
    )
    last_sent_date = None
    while True:
        try:
            now = datetime.now(TIMEZONE)
            if (
                now.hour == EXECUTIVE_REPORT_HOUR
                and now.minute == EXECUTIVE_REPORT_MINUTE
                and last_sent_date != now.date()
            ):
                await _send_daily_executive_reports(http_client)
                last_sent_date = now.date()
        except Exception:
            logger.exception("Error inesperado en el loop de reportes ejecutivos.")
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http_client = OutboundLoggingClient(httpx.AsyncClient(timeout=30.0))
    storage.init_db()
    voice_notes.validate()
    app.state.scheduler_task = asyncio.create_task(
        run_reminder_loop(app.state.http_client, WHATSAPP_API_URL, WHATSAPP_TOKEN)
    )
    app.state.executive_report_task = asyncio.create_task(
        run_executive_report_loop(app.state.http_client)
    )
    app.state.habit_task = asyncio.create_task(
        run_habit_loop(app.state.http_client, WHATSAPP_API_URL, WHATSAPP_TOKEN)
    )
    app.state.followup_task = asyncio.create_task(
        run_followup_loop(app.state.http_client, WHATSAPP_API_URL, WHATSAPP_TOKEN)
    )
    app.state.discount_task = asyncio.create_task(distributor_validation.run_reminder_loop(app.state.http_client))
    app.state.commission_task = asyncio.create_task(network_commissions.run_commission_loop(app.state.http_client))
    app.state.hours_task = asyncio.create_task(team_hours.run_hours_loop(app.state.http_client))
    app.state.quote_watch_task = asyncio.create_task(run_quote_watch_loop(app.state.http_client))
    app.state.identity_retention_task = asyncio.create_task(enrollment_flow.run_retention_loop())
    app.state.coach_task = asyncio.create_task(
        sales_coach.run_coach_loop(
            app.state.http_client, WHATSAPP_API_URL, WHATSAPP_TOKEN, SALES_PHONE_NUMBER,
            SALES_COACH_HOUR, SALES_COACH_MINUTE,
        )
    )
    logger.info("TEO iniciado correctamente. Modelo principal: %s (respaldo: %s)", PRIMARY_MODEL, FALLBACK_MODEL)
    yield
    app.state.scheduler_task.cancel()
    app.state.executive_report_task.cancel()
    app.state.habit_task.cancel()
    app.state.followup_task.cancel()
    app.state.coach_task.cancel()
    app.state.discount_task.cancel()
    app.state.commission_task.cancel()
    app.state.hours_task.cancel()
    app.state.quote_watch_task.cancel()
    app.state.identity_retention_task.cancel()
    await app.state.http_client.aclose()


app = FastAPI(title="TEO - Asistente WhatsApp de I'AM", lifespan=lifespan)


@app.get("/")
async def health_check():
    return {"status": "ok", "service": "TEO", "brand": "I'AM"}


@app.get("/webhook")
async def verify_webhook(request: Request):
    """Handshake de verificación exigido por Meta al configurar el webhook."""
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    if mode == "subscribe" and WEBHOOK_VERIFY_TOKEN and token == WEBHOOK_VERIFY_TOKEN:
        logger.info("Webhook verificado correctamente por Meta.")
        return PlainTextResponse(content=challenge, status_code=200)

    logger.warning("Intento de verificación de webhook fallido (mode=%s).", mode)
    return PlainTextResponse(content="Verificación fallida", status_code=403)


def _valid_meta_signature(raw: bytes, header: str | None) -> bool:
    """Compara X-Hub-Signature-256 (sha256=<hex>) con el HMAC del cuerpo crudo usando el App Secret."""
    if not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(WHATSAPP_APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len("sha256="):])


@app.post("/webhook")
async def receive_message(request: Request, background_tasks: BackgroundTasks):
    """Responde a Meta de inmediato y procesa el mensaje en segundo plano.

    Meta reintenta la entrega si el webhook tarda o no responde 200, así que el
    procesamiento (Groq + envío a WhatsApp) nunca debe bloquear esta respuesta.
    """
    raw = await request.body()
    if WHATSAPP_APP_SECRET and not _valid_meta_signature(raw, request.headers.get("X-Hub-Signature-256")):
        logger.warning("POST al webhook con firma de Meta inválida o ausente; se descarta.")
        return PlainTextResponse(content="Firma inválida", status_code=403)
    try:
        body = json.loads(raw)
    except ValueError:
        logger.warning("Payload de webhook no es JSON válido.")
        return {"status": "ignored"}

    background_tasks.add_task(process_webhook_event, body, request.app.state.http_client)
    return {"status": "received"}


_STEP_REMINDER: contextvars.ContextVar = contextvars.ContextVar("teo_step_reminder", default=None)


async def process_webhook_event(body: dict, http_client: httpx.AsyncClient) -> None:
    # La marca de "respuesta a staff" vive solo mientras se procesa este evento.
    token = _REPLY_TO.set(None)
    reminder_token = _STEP_REMINDER.set(None)
    voice_token = voice_notes.start_turn()
    try:
        await _process_webhook_event(body, http_client)
        # Notas de voz pedidas en este evento: después del texto del turno, nunca antes.
        await voice_notes.flush(http_client)
        # Pruebas paso a paso: después de atender una pregunta o prueba real, recuerda en qué paso va.
        reminder = _STEP_REMINDER.get()
        if reminder:
            try:
                await send_whatsapp_message(http_client, reminder[0], reminder[1])
            except Exception:
                logger.exception("No se pudo enviar el recordatorio de paso a %s.", reminder[0])
    except Exception:
        # Corre en segundo plano después del 200 a Meta: un error aquí no debe escaparse a uvicorn (su log no pasa
        # por el filtro que enmascara teléfonos). Se registra en el log de TEO, sin el contenido del mensaje.
        logger.exception("Error inesperado procesando un evento del webhook.")
    finally:
        voice_notes.end_turn(voice_token)
        _STEP_REMINDER.reset(reminder_token)
        _REPLY_TO.reset(token)


async def _process_webhook_event(body: dict, http_client: httpx.AsyncClient) -> None:
    try:
        value = body["entry"][0]["changes"][0]["value"]
    except (KeyError, IndexError, TypeError):
        return  # Payload con forma inesperada.

    messages = value.get("messages")
    if not messages:
        # Solo el resumen (sent/delivered/read/failed); los fallos de entrega se registran aparte, con su código.
        summary, delivery_errors = channel_config.summarize_statuses(value.get("statuses"))
        logger.info("Aviso de estado de WhatsApp: %s", summary)
        for error in delivery_errors:
            logger.warning("Entrega fallida en WhatsApp: %s", error)
        for status in value.get("statuses") or []:
            try:
                await enrollment_flow.on_message_status(http_client, status)
            except Exception:
                logger.exception("Error procesando aviso de estado %s.", status.get("id"))
        return  # Notificaciones de estado (sent/delivered/read): no requieren acción.

    message = messages[0]
    sender_phone = message.get("from")
    message_id = message.get("id")

    if message_id and _already_processed(message_id):
        logger.info("Mensaje %s ya procesado, se ignora reintento de Meta.", message_id)
        return

    sender_normalized = _normalize_phone(sender_phone)
    is_staff_number = sender_normalized in STAFF_PHONE_NUMBERS
    _REPLY_TO.set(sender_phone if is_staff_number else None)
    followup_reply = first_contact = False
    if not is_staff_number:
        try:
            followup_reply = storage.is_followup_reply(sender_phone)
            first_contact = not storage.get_conversation(sender_phone, 1)
        except Exception:
            logger.exception("No se pudo revisar el historial para notas de voz.")
    try:
        # Registra la actividad (ventana de 24 h) y entrega reportes/comisiones que esperaban su respuesta.
        await network_commissions.on_inbound(http_client, sender_phone)
        # Cliente que vuelve a escribir: recibe primero los avisos que quedaron guardados sin ventana de 24 h.
        await client_window.deliver_pending(http_client, sender_phone)
    except Exception:
        logger.exception("Error entregando pendientes a %s.", memory.mask(sender_phone))
    if followup_reply:  # cliente inactivo que contesta al seguimiento (ya con ventana abierta)
        await voice_notes.request(http_client, sender_phone, voice_notes.Ocasion.SEGUIMIENTO_CLIENTE_INACTIVO)
    if is_staff_number:
        try:
            await team_hours.on_staff_inbound(http_client, sender_phone)
        except Exception:
            logger.exception("Error entregando avisos retenidos a %s.", memory.mask(sender_phone))

    if is_staff_number and _memory_target(sender_phone) == "equipo":
        memory.staff_add(sender_phone, "user", message.get("text", {}).get("body", "").strip()
                         if message.get("type") == "text" else _describe_inbound(message))
    if is_staff_number and message.get("type") == "text":
        staff_body = message.get("text", {}).get("body", "").strip()
        # Sin contenido en logs: solo la ocasión y el número enmascarado (el texto queda en la memoria del equipo).
        logger.info("Mensaje del equipo recibido de %s (texto, %d car.).", memory.mask(sender_phone), len(staff_body))
        try:
            # Primera vez (o nunca se le explicaron): guía de sus funciones. Si solo saludó, ahí queda; si
            # traía una orden, se sigue procesando enseguida.
            handled = bool(staff_body) and await staff_guide.maybe_explain(http_client, sender_phone, staff_body,
                                                                           send_whatsapp_message)
            # Cuando ya habló todo el equipo: guía de pruebas por rol (una vez por integrante).
            await team_testing.after_staff_contact(http_client, sender_phone, send_whatsapp_message)
            if handled:
                return
            # "anota para Jahvé: …", "mis sugerencias", "pruebas terminadas", "estado de pruebas".
            if staff_body and await team_testing.handle_command(http_client, sender_phone, staff_body,
                                                                send_whatsapp_message):
                return
            step_reminder = team_testing.pending_reminder(sender_phone, staff_body) if staff_body else None
            if step_reminder:
                _STEP_REMINDER.set((sender_phone, step_reminder))
        except Exception:
            logger.exception("No se pudo enviar la guía de funciones/pruebas a %s.", memory.mask(sender_phone))

    if is_staff_number and message.get("type") == "text":
        toggle_text = message.get("text", {}).get("body", "").strip().lower()
        if toggle_text == "mi plan":
            storage.set_distributor_mode(sender_phone, True)
            await send_whatsapp_message(
                http_client, sender_phone,
                "Listo, a partir de ahora hablas conmigo como cualquier distribuidor: puedes pedir tu "
                "plan de optimización, resolver dudas del catálogo, etc. Lo que generes aquí se registra "
                "por separado de tu rol interno. Escribe 'modo staff' cuando quieras volver a tus "
                "comandos internos.",
            )
            return
        if toggle_text == "modo staff":
            storage.set_distributor_mode(sender_phone, False)
            await send_whatsapp_message(http_client, sender_phone, "Listo, volviste al modo de comandos internos.")
            return
        command_reply = await team_hours.handle_command(http_client, sender_phone, toggle_text)
        if command_reply is not None:
            if command_reply:
                await send_whatsapp_message(http_client, sender_phone, command_reply)
            return

    staff_distributor_active = is_staff_number and storage.is_distributor_mode(sender_phone)

    def _authorize_handler_for(staff_phone: str):
        async def _handler(http_client, **kw):
            return await _authorize_order(http_client, aprobado_por=staff_phone, **kw)
        return _handler

    def _commission_handler_for(func, staff_phone: str):
        async def _handler(http_client, **kw):
            return await func(http_client, staff_phone=staff_phone, **kw)
        return _handler

    def _package_handler_for(staff_phone: str):
        @_with_client_ref
        async def _handler(http_client, **kw):
            return await package_training.register(http_client, recorded_by=staff_phone, **kw)
        return _handler

    def _review_handler_for(staff_phone: str):
        async def _handler(http_client, **kw):
            return await enrollment_flow.review(http_client, reviewer_phone=staff_phone, **kw)
        return _handler

    def _inventory_handler_for(staff_phone: str):
        async def _handler(http_client, **kw):
            return await _update_inventory(http_client, updated_by=staff_phone, **kw)
        return _handler

    def _production_handler_for(staff_phone: str):
        async def _handler(http_client, **kw):
            return await _report_production_batch(http_client, reported_by=staff_phone, **kw)
        return _handler

    def _habit_handler_for(staff_phone: str):
        async def _handler(http_client, **kw):
            return await _register_habit(http_client, created_by=staff_phone, **kw)
        return _handler

    def _content_handler_for(staff_phone: str):
        async def _handler(http_client, **kw):
            return await _register_campaign_content(http_client, created_by=staff_phone, **kw)
        return _handler

    is_ara = sender_normalized == _normalize_phone(ARA_PHONE_NUMBER)
    staff_control_prompt = STAFF_CONTROL_PROMPT if is_ara else STAFF_CONTROL_PROMPT.split("\nTambién revisas")[0]

    staff_routes = [
        (
            {_normalize_phone(n) for n in CONTROL_PHONE_NUMBERS},
            staff_control_prompt,
            [AUTHORIZE_ORDER_TOOL] + ([VALIDATE_COMMISSIONS_TOOL, COMMISSION_ERROR_TOOL, VIEW_COMMISSIONS_TOOL]
                                      if is_ara else []),
            {
                "autorizar_pedido": _authorize_handler_for(sender_phone),
                **({
                    "validar_reporte_comisiones": _commission_handler_for(network_commissions.validate_report, sender_phone),
                    "reportar_error_comisiones": _commission_handler_for(network_commissions.report_error, sender_phone),
                    "ver_reporte_comisiones": network_commissions.view_report,
                } if is_ara else {}),
            },
        ),
        (
            {_normalize_phone(LOGISTICS_PHONE_NUMBER)},
            STAFF_ARMANDO_PROMPT,
            [*_shipping_staff_tools(sender_phone)[0], INVENTORY_TOOL, PACKAGE_DATA_TOOL, PACKAGE_REFERENCES_TOOL],
            {
                **_shipping_staff_tools(sender_phone)[1],
                "actualizar_inventario": _inventory_handler_for(sender_phone),
                "registrar_datos_paquete": _package_handler_for(sender_phone),
                "ver_referencias_paquetes": package_training.view_references,
            },
        ),
        (
            {_normalize_phone(CEDIS_PHONE_NUMBER)},
            STAFF_YENI_PROMPT,
            [REVIEW_ENROLLMENT_TOOL, CONFIRM_ENROLLMENT_TOOL, INVENTORY_TOOL],
            {
                "revisar_alta_socio": _review_handler_for(sender_phone),
                "confirmar_inscripcion": _confirm_enrollment,
                "actualizar_inventario": _inventory_handler_for(sender_phone),
            },
        ),
        (
            {_normalize_phone(MARKETING_PHONE_NUMBER)},
            STAFF_JACOB_PROMPT,
            [
                REPORT_PRODUCTION_TOOL, REGISTER_HABIT_TOOL, LIST_HABITS_TOOL, DEACTIVATE_HABIT_TOOL,
                REGISTER_CONTENT_TOOL, LIST_CONTENT_TOOL, DEACTIVATE_CONTENT_TOOL,
                *_conversation_tools(sender_phone)[0],
            ],
            {
                **_conversation_tools(sender_phone)[1],
                "reportar_lote_produccion": _production_handler_for(sender_phone),
                "registrar_habito": _habit_handler_for(sender_phone),
                "listar_habitos": _list_habits,
                "desactivar_habito": _deactivate_habit,
                "registrar_contenido_seguimiento": _content_handler_for(sender_phone),
                "listar_contenido_seguimiento": _list_campaign_content,
                "desactivar_contenido_seguimiento": _deactivate_campaign_content,
            },
        ),
        (
            {_normalize_phone(CEO_PHONE_NUMBER)},
            STAFF_ALMA_PROMPT,
            [RESPOND_CLINICAL_CASE_TOOL, PRODUCT_DETAIL_TOOL],
            {"responder_caso_clinico": _respond_clinical_case, "obtener_detalle_producto": _staff_product_detail},
        ),
    ]

    if not staff_distributor_active and sender_normalized == _normalize_phone(SALES_PHONE_NUMBER):
        if message.get("type") == "image":
            # Foto de remisión: TEO la reenvía al cliente y a Araceli.
            await belen_relay.on_belen_image(http_client, sender_phone, message.get("image", {}))
            return
        if message.get("type") == "text":
            coach_text = message.get("text", {}).get("body", "").strip()
            if coach_text and await belen_relay.on_belen_text(http_client, sender_phone, coach_text):
                storage.log_message(sales_coach.history_key(sender_phone), "user", coach_text)
            elif coach_text:
                await _handle_belen_message(http_client, sender_phone, coach_text)
        return

    if not staff_distributor_active and is_ara:
        # Solo Ara: Excel corregido del reporte de comisiones y comprobantes de pago a líderes.
        if message.get("type") == "document":
            if not await network_commissions.on_control_document(http_client, sender_phone, message.get("document", {})):
                await send_whatsapp_message(http_client, sender_phone,
                                            "Recibí tu archivo, pero no hay ningún reporte de comisiones esperando correcciones.")
            return
        if message.get("type") == "image":
            if not await network_commissions.on_control_image(http_client, sender_phone, message.get("image", {})):
                await send_whatsapp_message(http_client, sender_phone,
                                            "Recibí tu imagen, pero no hay comprobantes de comisión pendientes por registrar.")
            return

    if not staff_distributor_active:
        for numbers, system_prompt, tools, dispatch in staff_routes:
            if sender_normalized in numbers:
                if "autorizar_pedido" in dispatch:      # Control: botones de "¿aceptas este pago?"
                    answer = await _control_payment_reply(http_client, sender_phone, message)
                    if answer is not None:
                        if answer:
                            await send_whatsapp_message(http_client, sender_phone, answer)
                        return
                if message.get("type") == "text":
                    staff_text = message.get("text", {}).get("body", "").strip()
                    if staff_text:
                        await _handle_staff_message(http_client, sender_phone, staff_text, system_prompt, tools, dispatch)
                return

    if not is_staff_number and message.get("type") == "text" and await team_testing.handle_command(
            http_client, sender_phone, message.get("text", {}).get("body", "").strip(), send_whatsapp_message):
        return                                       # Jahvé (JAHVE_PHONE) consulta las sugerencias del equipo

    if message.get("type") != "text":
        storage.log_message(sender_phone, "user", _describe_inbound(message))   # imágenes, ubicación, audio…
        _history_add(sender_phone, "user", _describe_inbound(message))

    referral = message.get("referral")
    if message.get("type") in ("image", "location", "document", "audio") and referral:
        access_control.refresh(sender_phone, "", referral)       # solo registra que viene de campaña

    if message.get("type") == "video":
        if not await _passes_access_filter(http_client, sender_phone, "", referral, "[video]"):
            return
        await _handle_exercise_video(http_client, sender_phone, message.get("video", {}))
        return

    if message.get("type") == "location":
        active_order = storage.get_active_order(sender_phone)
        if active_order and active_order.get("status") == "cotizando":
            await _handle_quote_location(http_client, sender_phone, message.get("location", {}), active_order)
        else:
            await send_whatsapp_message(
                http_client, sender_phone,
                "Gracias por tu ubicación. Por ahora no tengo ninguna cotización de envío esperándola — "
                "avísame si quieres que te cotice un pedido primero.",
            )
        return

    if message.get("type") == "image":
        active_order = storage.get_active_order(sender_phone)
        active_enrollment = storage.get_active_enrollment(sender_phone)
        identity_enrollment = storage.get_identity_pending_enrollment(sender_phone)
        if active_order and active_order.get("status") == "pendiente_pago" and not active_order.get("proof_media_id"):
            await _handle_payment_proof(http_client, sender_phone, message.get("image", {}), active_order)
        elif active_order and active_order.get("status") == "en_revision":
            await _handle_extra_payment_proof(http_client, sender_phone, message.get("image", {}), active_order)
        elif identity_enrollment:
            await enrollment_flow.on_identity_photo(http_client, sender_phone, message.get("image", {}), identity_enrollment)
        elif active_enrollment and not active_enrollment.get("ine_media_id"):
            await _handle_enrollment_ine_photo(http_client, sender_phone, message.get("image", {}), active_enrollment)
        elif active_enrollment and not active_enrollment.get("face_media_id"):
            await _handle_enrollment_face_photo(http_client, sender_phone, message.get("image", {}), active_enrollment)
        elif not await _handle_proof_after_authorized(http_client, sender_phone, message.get("image", {})):
            await _handle_bottle_photo(http_client, sender_phone)
        return

    if message.get("type") != "text":
        logger.info("Mensaje no soportado (%s) de %s.", message.get("type"), memory.mask(sender_phone))
        await send_whatsapp_message(
            http_client,
            sender_phone,
            "Por ahora puedo leer mensajes de texto, ubicaciones, fotos de tu frasco y videos de tu técnica "
            "de ejercicio. Cuéntame en palabras qué necesitas y con gusto te ayudo.",
        )
        return

    user_text = message.get("text", {}).get("body", "").strip()
    if not user_text:
        return

    normalized = user_text.strip().lower()
    if normalized in ("pausa", "reanudar"):
        await _handle_pause_command(http_client, sender_phone, normalized)
        return

    logger.info("Mensaje recibido de %s (texto, %d car.).", memory.mask(sender_phone), len(user_text))

    if not await _passes_access_filter(http_client, sender_phone, user_text, referral, user_text):
        return

    if await belen_relay.maybe_points_request(http_client, sender_phone, user_text):
        return

    await _ensure_identity_notice(http_client, sender_phone)

    if first_contact:  # número nuevo que pasó el filtro de acceso: bienvenida después de la respuesta
        await voice_notes.request(http_client, sender_phone, voice_notes.Ocasion.BIENVENIDA)

    if await serious_care.handle(http_client, sender_phone, user_text):
        return

    _CONSULTED_SHEETS.pop(_history_key(sender_phone), None)
    bot_reply = await get_ai_response(http_client, sender_phone, user_text)
    logger.info("Respuesta generada por TEO para %s (%d car.).", memory.mask(sender_phone), len(bot_reply or ""))

    await send_whatsapp_message(http_client, sender_phone, bot_reply)
    await _send_product_sheets(http_client, sender_phone, user_text, bot_reply)


# Fichas que TEO consultó en este turno y cuándo se mandó cada una, para no repetirla en cada mensaje.
_CONSULTED_SHEETS: dict = {}
_SHEETS_SENT: dict = {}
SHEET_REPEAT_SECONDS = 24 * 3600


async def _send_product_sheets(http_client, sender_phone: str, user_text: str, reply: str) -> None:
    """Después de la respuesta corta, la ficha técnica en imagen de lo que la persona preguntó o TEO le recomendó. Si la imagen
    no sale, manda la misma ficha en texto."""
    if serious_care.has_case(sender_phone):      # contó una enfermedad fuerte: los productos los ve con Belén
        return
    try:
        who, now = _history_key(sender_phone), time.time()
        for sent_key in [k for k, at in _SHEETS_SENT.items() if now - at > SHEET_REPEAT_SECONDS]:
            _SHEETS_SENT.pop(sent_key, None)
        again = bool(product_sheets.RESEND.search(user_text.lower())) or product_sheets.promised(reply)
        for item in product_sheets.pick(user_text, reply, _CONSULTED_SHEETS.pop(who, ())):
            if (who, item) in _SHEETS_SENT and not again:
                continue
            title = product_sheets.title(item)
            try:
                image = await asyncio.to_thread(product_sheets.render, item)
                sent = await _upload_and_send_image(http_client, sender_phone, image, "ficha_tecnica.jpg", "image/jpeg",
                                                    f"Ficha técnica · {title}")
            except Exception:
                logger.exception("No se pudo generar la ficha en imagen de %s; va en texto.", title)
                sent = False
            if not sent:
                await send_whatsapp_message(http_client, sender_phone, product_sheets.as_text(item))
            _SHEETS_SENT[(who, item)] = now
    except Exception:
        logger.exception("No se pudo enviar la ficha técnica a %s.", memory.mask(sender_phone))


def _consult_sheet(phone: str, *names) -> None:
    """Anota qué fichas consultó TEO en este turno; se mandan si las nombra en su respuesta."""
    items = [i for i in map(product_sheets.identify, filter(None, names)) if i]
    _CONSULTED_SHEETS.setdefault(_history_key(phone), []).extend(items)


async def _ensure_identity_notice(http_client, sender_phone: str) -> None:
    """Alta que espera INE/selfie sin aviso de privacidad (p. ej. el invitado respondió a la plantilla de alta):
    el aviso sale ANTES de que TEO le conteste o le pida cualquier foto."""
    try:
        enrollment = storage.get_identity_pending_enrollment(sender_phone) or storage.get_active_enrollment(sender_phone)
        if enrollment and not (enrollment.get("ine_media_id") and enrollment.get("face_media_id")):
            await enrollment_flow.ensure_privacy_notice(http_client, sender_phone, enrollment)
    except Exception:
        logger.exception("No se pudo revisar el aviso de privacidad de un alta.")


async def _passes_access_filter(http_client, sender_phone: str, text: str, referral, log_text: str) -> bool:
    """Control de acceso y tope de orientación ANTES de OpenRouter. Si no pasa, responde con texto fijo
    (0 tokens) y devuelve False."""
    try:
        decision = access_control.check(sender_phone, text, referral)
    except Exception:
        logger.exception("Error en el control de acceso de %s; se deja pasar.", memory.mask(sender_phone))
        return True
    if decision["allow"]:
        return True
    storage.log_message(sender_phone, "user", log_text)
    storage.log_message(sender_phone, "assistant", decision["reply"])
    _get_history(sender_phone).extend([{"role": "user", "content": log_text},
                                       {"role": "assistant", "content": decision["reply"]}])
    await send_whatsapp_message(http_client, sender_phone, decision["reply"])
    return False


async def _comply(reply: str, messages: list, user_text: str = "") -> str:
    """Segunda barrera sanitaria antes de contestarle al cliente: si la respuesta le atribuye a un producto un efecto o lo
    liga a una enfermedad, se reescribe una vez; si aun así no cumple, se quitan esas frases."""
    reply = compliance.for_client(reply)
    found = compliance.violations(reply)
    if found:
        logger.warning("Respuesta con %d expresión(es) no permitida(s) para suplementos; se corrige.", len(found))
        fixed = None
        if not compliance.has_bank_data(reply):     # nunca se retranscriben cuentas ni CLABEs
            try:
                completion = await _create_chat_completion(
                    messages=messages + [{"role": "assistant", "content": reply},
                                         {"role": "system", "content": compliance.rewrite_prompt(found)}],
                    temperature=0.2, max_tokens=1000,
                )
                fixed = compliance.for_client((completion.choices[0].message.content or "").strip())
            except Exception:
                logger.exception("No se pudo reescribir una respuesta; se quitan las frases que no cumplen.")
        if fixed and compliance.same_facts(reply, fixed):
            reply = fixed
        reply = compliance.strip(reply)
    reply = compliance.with_new_name(reply, user_text)
    recent = [m.get("content") for m in messages if m.get("role") == "assistant"]
    return compliance.with_legend(reply, recent)


async def get_ai_response(http_client: httpx.AsyncClient, sender_phone: str, user_text: str) -> str:
    history = _get_history(sender_phone)
    history.append({"role": "user", "content": user_text})
    storage.log_message(sender_phone, "user", user_text)

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    try:
        await _expire_stale_quotes(http_client, sender_phone)
    except Exception:
        logger.exception("No se pudieron revisar las cotizaciones vencidas de %s.", memory.mask(sender_phone))
    stage_note = _customer_stage_note(sender_phone)
    if stage_note:
        messages.append({"role": "system", "content": stage_note})
    product_note = "" if serious_care.has_case(sender_phone) else product_intent.note(user_text)     # "¿para qué sirve X?": responder directo, sin interrogatorio
    if product_note:
        messages.append({"role": "system", "content": product_note})
    combo_note = compliance.combo_note(user_text)
    if combo_note:
        messages.append({"role": "system", "content": combo_note})
    care_note = compliance.urgent_note(user_text) or serious_care.note(sender_phone)
    goal_note = care_note or compliance.goal_note(user_text)       # contó qué le preocupa: combo y hábito que se le pueden recomendar
    if goal_note:
        messages.append({"role": "system", "content": goal_note})
    messages += list(history)
    logger.info("Contexto de cliente para %s: %s + %d nota(s) de estado.", memory.mask(sender_phone),
                memory.summarize(history), stage_note.count("\n- ") if stage_note else 0)

    for attempt in (1, 2):
        try:
            chat_completion = await _create_chat_completion(
                messages=messages,
                tools=ALL_TOOLS,
                temperature=0.5,
                max_tokens=1000,
            )
            response_message = chat_completion.choices[0].message

            if response_message.tool_calls:
                reply = await _run_tool_and_get_final_reply(http_client, sender_phone, messages, response_message)
            else:
                reply = (response_message.content or "").strip() or EMPTY_REPLY_FALLBACK
            reply = await _comply(reply, messages, user_text)

            history.append({"role": "assistant", "content": reply})
            storage.log_message(sender_phone, "assistant", reply)
            return reply
        except BadRequestError:
            # El modelo a veces intenta llamar a guardar_plan_semanal sin tener los datos
            # completos (tool call mal disparado) y el proveedor rechaza la petición.
            # Reintentamos la misma conversación sin la tool para que al menos conteste en texto plano.
            logger.warning("El modelo rechazó un tool call mal formado, reintentando sin tools...")
            try:
                fallback_completion = await _create_chat_completion(
                    messages=messages,
                    temperature=0.5,
                    max_tokens=1000,
                )
                reply = (fallback_completion.choices[0].message.content or "").strip() or EMPTY_REPLY_FALLBACK
                reply = await _comply(reply, messages, user_text)
                history.append({"role": "assistant", "content": reply})
                storage.log_message(sender_phone, "assistant", reply)
                return reply
            except Exception:
                logger.exception("El reintento sin tools también falló.")
                break
        except RateLimitError:
            if attempt == 1:
                logger.warning("Rate limit alcanzado (principal y respaldo), reintentando en unos segundos...")
                await asyncio.sleep(8)
                continue
            logger.exception("Rate limit persiste tras reintento.")
        except Exception:
            logger.exception("Error al consultar el modelo de lenguaje.")
            break

    history.pop()  # no dejar el mensaje del usuario sin respuesta en el historial
    return (
        "Estoy teniendo un problema técnico para procesar tu mensaje. Intenta de nuevo en unos "
        "minutos o escribe 'asesor' para hablar con nuestro equipo."
    )


async def _dispatch_tool_call(http_client: httpx.AsyncClient, sender_phone: str, tool_call) -> str:
    try:
        args = json.loads(tool_call.function.arguments)
    except (json.JSONDecodeError, TypeError):
        args = {}

    name = tool_call.function.name
    if name == "guardar_plan_semanal":
        if not access_control.plan_unlocked(sender_phone):
            return ("ERROR: el plan completo (suplementación, alimentación y entrenamiento) y su calendario se habilitan "
                    "después de su compra confirmada. No lo armes: dale una orientación breve e invítalo con calidez a "
                    "elegir su producto o combo para desbloquearlo.")
        result = await _save_weekly_plan(http_client, sender_phone, **args)
        if result.startswith("OK"):
            storage.merge_plan_data(sender_phone, {"plan_entregado": True, "protocolo": args.get("protocolo"),
                                                   "nivel_entrenamiento": args.get("nivel"),
                                                   "tipo_entrenamiento": args.get("tipo_entrenamiento")})
        return result
    if name == "guardar_datos_calibracion":
        if not access_control.plan_unlocked(sender_phone):
            return "ERROR: su plan aún no está desbloqueado (falta su compra confirmada)."
        data = storage.merge_plan_data(sender_phone, args)
        return "OK: datos de calibración guardados: " + ", ".join(f"{k}: {v}" for k, v in data.items())
    if name == "guardar_nombre":
        return await _save_customer_name(sender_phone, **args)
    if name == "escalar_a_humano":
        return await _escalate_to_human(sender_phone, **args)
    if name == "escalar_caso_clinico_alma":
        return await _escalate_clinical_case(http_client, sender_phone, **args)
    if name == "plantar_semilla_negocio":
        return await _plant_business_seed(sender_phone, **args)
    if name == "iniciar_curso_compartir":
        return await _start_share_course(sender_phone, **args)
    if name == "avanzar_curso_compartir":
        return await _advance_share_course(sender_phone, **args)
    if name == "iniciar_cotizacion":
        return await _start_quote(sender_phone, http_client=http_client, **args)
    if name == "elegir_envio":
        return await _choose_shipping(sender_phone, http_client=http_client, **args)
    if name == "registrar_direccion_envio":
        return await _register_shipping_address(http_client, sender_phone, **args)
    if name == "registrar_preferencia_entrega":
        return await delivery_learning.register_preference(sender_phone, **args)
    if name == "agregar_referencia_envio":
        return await _add_delivery_notes(sender_phone, **args)
    if name == "iniciar_inscripcion":
        return await _start_enrollment(sender_phone, http_client=http_client, **args)
    if name == "iniciar_alta_patrocinada":
        return await enrollment_flow.start_sponsored(http_client, sender_phone, **args)
    if name == "registrar_datos_nuevo_socio":
        return await enrollment_flow.register_prospect(http_client, sender_phone, **args)
    if name == "iniciar_inscripcion_directa":
        return await enrollment_flow.start_direct(http_client, sender_phone, **args)
    if name == "registrar_datos_aspirante":
        return await enrollment_flow.register_applicant_data(http_client, sender_phone, **args)
    if name == "mostrar_catalogo_visual":
        return await _send_catalog_infographic(http_client, sender_phone, **args)
    if name == "mostrar_lista_precios":
        return await _send_price_list(http_client, sender_phone)
    if name == "consultar_comisiones":
        return await belen_relay.request_commissions(http_client, sender_phone, **args)
    if name == "mostrar_imagen_producto":
        return await _send_product_image(http_client, sender_phone, **args)
    if name == "obtener_detalle_producto":
        _consult_sheet(sender_phone, args.get("producto"))
        return await _get_product_detail(producto=args.get("producto"))
    if name == "ver_habitos":
        return await _get_habits_for_customer()
    if name == "buscar_video_oficial":
        return await _find_official_video(**args)
    if name == "presentar_recomendacion":
        return await _present_recommendation(http_client, sender_phone, **args)
    if name == "registrar_consentimiento_seguimiento":
        return await _register_followup_consent(sender_phone, **args)
    if name == "confirmar_producto_recibido":
        return await _confirm_product_received(sender_phone)
    if name == "activar_recordatorios":
        return await _set_reminders_consent(sender_phone, **args)
    if name == "registrar_interes_negocio":
        return await _register_business_interest(sender_phone, **args)
    if name == "enviar_nota_de_voz":
        return await _request_voice_note(http_client, sender_phone, **args)
    if name == "registrar_id_distribuidor":
        return await _register_distributor_id(http_client, sender_phone, **args)
    if name == "cancelar_validacion_descuento":
        return await _cancel_discount_validation(http_client, sender_phone)
    return f"ERROR: función '{name}' desconocida."


MAX_TOOL_ROUNDS = 3
EMPTY_REPLY_FALLBACK = "Perdona, ¿me lo puedes contar de otra forma? Quiero asegurarme de entenderte bien."


async def _run_tool_and_get_final_reply(
    http_client: httpx.AsyncClient, sender_phone: str, messages: list, response_message
) -> str:
    """Ejecuta la(s) tool(s) que pidió el modelo y le devuelve el resultado real (éxito o error) como
    mensaje(s) de rol 'tool', para que la respuesta final en lenguaje natural solo pueda confirmar
    una acción si de verdad se ejecutó — elimina la alucinación de 'listo, ya se envió'."""
    tool_calls = response_message.tool_calls

    followup_messages = messages + [
        {
            "role": "assistant",
            "content": response_message.content,
            "tool_calls": [
                {
                    "id": tool_call.id,
                    "type": "function",
                    "function": {"name": tool_call.function.name, "arguments": tool_call.function.arguments},
                }
                for tool_call in tool_calls
            ],
        },
    ]
    for round_number in range(1, MAX_TOOL_ROUNDS + 1):
        for tool_call in tool_calls:
            try:
                tool_result = await _dispatch_tool_call(http_client, sender_phone, tool_call)
            except Exception:
                logger.exception("La función '%s' falló para %s.", tool_call.function.name, memory.mask(sender_phone))
                tool_result = (
                    "ERROR: la función falló internamente. Continúa la conversación sin ella y no digas que se hizo."
                )
            followup_messages.append({"role": "tool", "tool_call_id": tool_call.id, "content": str(tool_result)})

        # Se le siguen ofreciendo las tools (p. ej. enviar la imagen y luego consultar la ficha); en la
        # última ronda ya no, para obligarlo a contestar en texto.
        extra = {"tools": ALL_TOOLS} if round_number < MAX_TOOL_ROUNDS else {}
        completion = await _create_chat_completion(
            messages=followup_messages, temperature=0.5, max_tokens=1000, **extra
        )
        message = completion.choices[0].message
        if not message.tool_calls:
            return (message.content or "").strip() or EMPTY_REPLY_FALLBACK
        tool_calls = message.tool_calls
        followup_messages.append(
            {
                "role": "assistant",
                "content": message.content,
                "tool_calls": [
                    {
                        "id": tool_call.id,
                        "type": "function",
                        "function": {"name": tool_call.function.name, "arguments": tool_call.function.arguments},
                    }
                    for tool_call in tool_calls
                ],
            }
        )
    return EMPTY_REPLY_FALLBACK


# Mientras se procesa un mensaje que escribió alguien del staff, lo que se le conteste a esa persona
# nunca se retiene (aunque sea de noche o esté en su comida): es una respuesta, no un aviso.
_REPLY_TO = contextvars.ContextVar("teo_reply_to", default=None)


def _hold_for_staff(to: str, kind: str, payload: dict) -> bool:
    if storage.is_distributor_mode(to):
        return False                                   # en "mi plan" recibe todo como cualquier cliente
    if team_hours.should_hold(to, reply_to=_REPLY_TO.get(), kind=kind):
        team_hours.hold(to, kind, payload)
        return True
    return False


def _is_logistics(phone) -> bool:
    return bool(phone) and _normalize_phone(phone) == _normalize_phone(LOGISTICS_PHONE_NUMBER)


def _scrubs_for(to) -> bool:
    """Al equipo interno (en su rol) nunca le llegan teléfonos de clientes: ve nombre y número de pedido. En *mi plan*
    es un cliente más y recibe sus mensajes tal cual."""
    return bool(to) and _normalize_phone(to) in STAFF_PHONE_NUMBERS and not storage.is_distributor_mode(to)


# Respaldo si client_ref.scrub falla: 10+ dígitos seguidos (con o sin +, espacios o guiones) quedan en …1234.
_PHONE_FALLBACK = re.compile(r"\+?\d(?:[ \-]?\d){9,}")


def _mask_phones_fallback(text: str) -> str:
    return _PHONE_FALLBACK.sub(lambda m: "…" + re.sub(r"\D", "", m.group(0))[-4:], str(text))


def _safe_scrub(text):
    """client_ref.scrub con respaldo: si falla, nunca sale el texto crudo al equipo; se enmascaran los teléfonos."""
    try:
        return client_ref.scrub(text)
    except Exception:
        logger.warning("scrub falló, se usó respaldo")
        return _mask_phones_fallback(text)


def _for_recipient(to: str, text: str) -> str:
    return _safe_scrub(text) if text and _scrubs_for(to) else text


def _scrub_fields(data: dict, scrub) -> dict:
    kind = data.get("type")
    if kind == "text" and data.get("text", {}).get("body"):
        data["text"]["body"] = scrub(data["text"]["body"])
    elif kind in ("image", "document") and (data.get(kind) or {}).get("caption"):
        data[kind]["caption"] = scrub(data[kind]["caption"])
    elif kind == "interactive" and ((data.get("interactive") or {}).get("body") or {}).get("text"):
        data["interactive"]["body"]["text"] = scrub(data["interactive"]["body"]["text"])
    elif kind == "template":
        for comp in (data.get("template") or {}).get("components") or []:
            for param in comp.get("parameters") or []:
                if param.get("type") == "text" and param.get("text"):
                    param["text"] = scrub(str(param["text"]))
    return data


def _scrub_payload(payload):
    """Copia del mensaje saliente sin teléfonos de clientes si va al equipo (texto, pie de foto/documento y
    parámetros de plantilla). Cubre también lo que los módulos mandan directo con el cliente HTTP.
    De paso ajusta los nombres de combos: al cliente, el código neutro; al equipo, también el nombre interno."""
    try:
        if not isinstance(payload, dict):
            return payload
        if not _scrubs_for(re.sub(r"\D", "", str(payload.get("to") or ""))):
            return _scrub_fields(json.loads(json.dumps(payload)), compliance.for_client)
        # Única excepción: la persona aceptó que Belén reciba su número (serious_care).
        body = str((payload.get("text") or {}).get("body") or "")
        if body.startswith(serious_care.NOTICE_TITLE) and _normalize_phone(payload["to"]) == _normalize_phone(SALES_PHONE_NUMBER):
            return payload
        clean = _scrub_fields(json.loads(json.dumps(payload)), _safe_scrub)
        # Las plantillas de Meta tienen límite por parámetro: ahí el nombre va sin desglose.
        return _scrub_fields(clean, compliance.for_client if clean.get("type") == "template" else compliance.for_staff)
    except Exception:
        logger.warning("scrub falló, se usó respaldo")
        try:  # respaldo con regex sobre los mismos campos; "to" no se toca
            return _scrub_fields(json.loads(json.dumps(payload)), _mask_phones_fallback)
        except Exception:
            logger.error("No se pudo limpiar un mensaje saliente al equipo (estructura inesperada).")
            return payload


async def send_whatsapp_message(http_client: httpx.AsyncClient, to: str, text: str) -> None:
    if not to:
        return
    text = _for_recipient(to, text)
    if _hold_for_staff(to, "text", {"text": text}):
        return
    await _raw_send_text(http_client, to, text)


async def _request_voice_note(http_client, sender_phone: str, ocasion: str = None, **_ignored) -> str:
    """Herramienta `enviar_nota_de_voz`: solo EXPLICACION_NEGOCIO y SUSCRIPCION."""
    target = voice_notes.TOOL_OCASIONES.get((ocasion or "").strip().upper())
    if not target:
        return "ERROR: solo puedo mandar las notas de voz EXPLICACION_NEGOCIO o SUSCRIPCION."
    result = await voice_notes.request(http_client, sender_phone, target)
    if result in ("en_cola", "enviado"):
        return "OK: la nota de voz se manda justo después de tu mensaje."
    return "No se mandó nota de voz esta vez; responde solo con texto y no la menciones."


async def _upload_voice_media(http_client, path) -> str | None:
    """Sube un .ogg (Opus) a Meta y devuelve su media_id, o None. El archivo vive en voice_notes/."""
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    try:
        response = await http_client.post(
            WHATSAPP_MEDIA_URL, headers=headers,
            data={"messaging_product": "whatsapp", "type": "audio/ogg"},
            files={"file": (path.name, path.read_bytes(), "audio/ogg")},
        )
        if response.status_code >= 400:
            logger.error("Error al subir nota de voz %s (%s).", path.name, response.status_code)
            return None
        return response.json().get("id")
    except (httpx.HTTPError, OSError, ValueError):
        logger.exception("Fallo al subir la nota de voz %s.", path.name)
        return None


async def _raw_send_audio(http_client, to: str, media_id: str) -> bool:
    """Nota de voz (Opus/OGG con voice=true). Sin teléfonos en los logs."""
    if not to or not media_id:
        return False
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {"messaging_product": "whatsapp", "to": to, "type": "audio",
               "audio": {"id": media_id, "voice": True}}
    try:
        response = await http_client.post(WHATSAPP_API_URL, headers=headers, json=payload)
        if response.status_code >= 400:
            logger.error("Meta rechazó la nota de voz (%s).", response.status_code)
            return False
        return True
    except httpx.HTTPError:
        logger.exception("Fallo de red al enviar nota de voz.")
        return False


async def _raw_send_text(http_client: httpx.AsyncClient, to: str, text: str) -> bool:
    if not to:
        return False

    headers = {
        "Authorization": f"Bearer {WHATSAPP_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "to": to,
        "type": "text",
        "text": {"body": text[:WHATSAPP_MAX_MESSAGE_LENGTH]},
    }

    try:
        response = await http_client.post(WHATSAPP_API_URL, headers=headers, json=payload)
        if response.status_code >= 400:
            logger.error("Error de la API de WhatsApp (%s): %s", response.status_code, response.text)
            return False
        return True
    except httpx.HTTPError:
        logger.exception("Fallo de red al enviar mensaje a WhatsApp.")
        return False


async def _raw_send_buttons(http_client, to: str, body: str, buttons: list) -> bool:
    """Mensaje con botones de respuesta (máx. 3; título ≤ 20 caracteres). `buttons` = [(id, título), …]."""
    if not to:
        return False
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    payload = {
        "messaging_product": "whatsapp", "to": to, "type": "interactive",
        "interactive": {"type": "button", "body": {"text": body[:1024]}, "action": {"buttons": [
            {"type": "reply", "reply": {"id": bid, "title": title[:20]}} for bid, title in buttons[:3]]}},
    }
    try:
        response = await http_client.post(WHATSAPP_API_URL, headers=headers, json=payload)
        if response.status_code >= 400:
            logger.error("Meta rechazó un mensaje con botones (%s).", response.status_code)
            return False
        return True
    except httpx.HTTPError:
        logger.exception("Fallo de red al enviar un mensaje con botones.")
        return False


async def _send_staff_buttons(http_client, to: str, body: str, buttons: list) -> None:
    """Pregunta con botones al equipo (respeta horario/Modo Comida). Si Meta no acepta los botones, la manda como
    texto pidiendo responder SÍ o NO."""
    if not to:
        return
    body = _for_recipient(to, body)
    if _hold_for_staff(to, "buttons", {"body": body, "buttons": [list(b) for b in buttons]}):
        return
    if not await _raw_send_buttons(http_client, to, body, buttons):
        options = " / ".join(title for _, title in buttons)
        await _raw_send_text(http_client, to, f"{body}\n\nResponde con una opción: {options}.")


async def send_whatsapp_calendar_image(http_client: httpx.AsyncClient, to: str, weekly_plan: list, **kwargs) -> None:
    """Genera la imagen del calendario semanal y la envía como imagen de WhatsApp."""
    if not to:
        return

    try:
        image_bytes = render_weekly_calendar(weekly_plan=weekly_plan, **kwargs)
    except Exception:
        logger.exception("No se pudo generar la imagen del calendario semanal.")
        return

    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    try:
        upload_response = await http_client.post(
            WHATSAPP_MEDIA_URL,
            headers=headers,
            data={"messaging_product": "whatsapp", "type": "image/png"},
            files={"file": ("calendario.png", image_bytes, "image/png")},
        )
        if upload_response.status_code >= 400:
            logger.error("Error al subir la imagen del calendario (%s): %s", upload_response.status_code, upload_response.text)
            return
        media_id = upload_response.json().get("id")

        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "image",
            "image": {"id": media_id, "caption": "Tu calendario semanal de optimización 📅"},
        }
        send_response = await http_client.post(WHATSAPP_API_URL, headers={**headers, "Content-Type": "application/json"}, json=payload)
        if send_response.status_code >= 400:
            logger.error("Error al enviar la imagen del calendario (%s): %s", send_response.status_code, send_response.text)
    except httpx.HTTPError:
        logger.exception("Fallo de red al enviar la imagen del calendario.")


_CATALOG_IMAGE_BYTES: bytes = None


async def _send_catalog_infographic(http_client: httpx.AsyncClient, sender_phone: str, **_ignored) -> str:
    """Envía la infografía estática del catálogo de protocolos. La imagen se renderiza una sola
    vez (no depende del cliente) y se reutiliza en memoria para el resto de la ejecución."""
    global _CATALOG_IMAGE_BYTES
    if _CATALOG_IMAGE_BYTES is None:
        _CATALOG_IMAGE_BYTES = render_catalog_infographic()

    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    try:
        upload_response = await http_client.post(
            WHATSAPP_MEDIA_URL,
            headers=headers,
            data={"messaging_product": "whatsapp", "type": "image/png"},
            files={"file": ("catalogo.png", _CATALOG_IMAGE_BYTES, "image/png")},
        )
        if upload_response.status_code >= 400:
            logger.error(
                "Error al subir la infografía del catálogo (%s): %s", upload_response.status_code, upload_response.text
            )
            return "No pude generar la imagen del catálogo justo ahora, pero puedo explicarte los combos en texto."
        media_id = upload_response.json().get("id")

        payload = {
            "messaging_product": "whatsapp",
            "to": sender_phone,
            "type": "image",
            "image": {"id": media_id, "caption": "Catálogo de combos I'AM 📋"},
        }
        send_response = await http_client.post(
            WHATSAPP_API_URL, headers={**headers, "Content-Type": "application/json"}, json=payload
        )
        if send_response.status_code >= 400:
            logger.error(
                "Error al enviar la infografía del catálogo (%s): %s", send_response.status_code, send_response.text
            )
            return "No pude enviar la imagen del catálogo justo ahora, pero puedo explicarte los combos en texto."
    except httpx.HTTPError:
        logger.exception("Fallo de red al enviar la infografía del catálogo.")
        return "No pude enviar la imagen del catálogo justo ahora, pero puedo explicarte los combos en texto."

    return "OK: imagen del catálogo enviada al cliente."


async def _get_product_detail(producto: str = None, formato: str = compliance.ANSWER_FORMAT, **_ignored) -> str:
    """Devuelve la ficha técnica extendida de un producto (si existe) para que TEO la use como
    base real al explicar ingrediente por ingrediente o sinergias — nunca para que la invente."""
    if not producto:
        return "Necesito que me digas de qué producto quieres el detalle completo."

    combo = compliance.resolve_combo(producto)
    if combo:
        return (f"OK: ficha de {compliance.client_name(combo)}. Contiene: {compliance.combo_contents(combo)}. "
                f"Sus ingredientes: {compliance.combo_explained(combo)} Precio público: "
                f"${pricing.quote_public_price(combo)[0]:,} MXN. Para el modo de uso y las advertencias consulta la ficha de "
                f"cada producto. No agregues efectos ni beneficios de salud, ni digas que juntos tienen un efecto mayor. {formato}")
    match = find_product_detail(producto)
    if not match:
        return (
            f"OK: no hay ficha extendida de '{producto}'. Responde tú con todo lo que dice este "
            f"prompt de ese producto (combos en los que participa, dosis, presentación y precio), "
            f"sin mandarlo con un asesor por esto y sin inventar ingredientes ni efectos."
        )
    canonical_name, full_text = match
    return (
        f"OK: ficha técnica completa de {canonical_name}. {recommended_for(canonical_name)} Úsala como base. Para cantidad y horario manda la lista MODO DE USO DECLARADO del prompt si la ficha dice otra "
        f"cosa. No agregues efectos, beneficios de salud ni mecanismos que no estén aquí. {formato}\n\n{full_text}"
    )


async def _get_habits_for_customer(**_ignored) -> str:
    habits = storage.list_habits()[:5]
    if not habits:
        return (
            "OK: el equipo todavía no ha publicado hábitos con video. No inventes enlaces; puedes "
            "sugerir un hábito sencillo en general y decirle que pronto le compartirás videos."
        )
    lines = [f"- {h['name']}: {h['description']} Video: {h['video_url']}" for h in habits]
    return (
        "OK: hábitos publicados por el equipo de I'AM (comparte el enlace del video tal cual, sin "
        "modificarlo, y elige el que mejor encaje con lo que el cliente te ha contado):\n" + "\n".join(lines)
    )


PRICE_LIST_IMAGE = Path(__file__).parent / "product_images" / "lista_precios_2026.png"
DISTRIBUTOR_PRICE_LIST_IMAGE = Path(__file__).parent / "product_images" / "lista_precios_distribuidor_2026.jpg"


async def _send_price_list(http_client: httpx.AsyncClient, sender_phone: str, **_ignored) -> str:
    """Imagen oficial de la Lista de Precios Público 2026."""
    try:
        image_bytes = PRICE_LIST_IMAGE.read_bytes()
    except OSError:
        logger.exception("No se encontró la imagen de la lista de precios (%s).", PRICE_LIST_IMAGE)
        return "ERROR: no tengo la imagen de la lista de precios ahora; dale los precios que pida en texto."
    sent = await _upload_and_send_image(http_client, sender_phone, image_bytes, "lista_precios_2026.png",
                                        "image/png", "📋 Lista de Precios Público 2026 — I'AM")
    if not sent:
        return "ERROR: no se pudo enviar la imagen; dale los precios que pida en texto."
    if storage.get_verified_profile(sender_phone):
        try:
            dist_bytes = DISTRIBUTOR_PRICE_LIST_IMAGE.read_bytes()
        except OSError:
            logger.exception("No se encontró la imagen de la lista de empresario (%s).", DISTRIBUTOR_PRICE_LIST_IMAGE)
        else:
            if await _upload_and_send_image(http_client, sender_phone, dist_bytes, "lista_precios_empresario_2026.jpg",
                                            "image/jpeg", "💼 Lista de Precios Empresario 2026 — I'AM (45% y 30%, con puntos)"):
                return ("OK: ya se le enviaron la Lista de Precios Público 2026 y la Lista de Precios Empresario 2026 "
                        "(sus precios con 45% y 30% y los puntos de cada producto). Dile en una línea que ahí están y "
                        "pregúntale qué producto o combo le interesa; no repitas las listas en texto.")
    return ("OK: ya se le envió la imagen de la Lista de Precios Público 2026. Dile en una línea que ahí están todos "
            "los precios y pregúntale qué producto o combo le interesa; no repitas la lista en texto.")


async def _send_product_image(http_client: httpx.AsyncClient, sender_phone: str, producto: str = None, **_ignored) -> str:
    """Envía la foto real de un producto específico (extraída del catálogo oficial), buscando
    por nombre/alias flexible. Si no encuentra una imagen para ese producto, nunca inventa ni
    envía una imagen incorrecta — responde en texto."""
    if not producto:
        return "Necesito que me digas de qué producto quieres ver la foto."

    match = find_product_image(producto)
    if not match:
        return (
            f"OK: no tengo todavía una imagen guardada de '{producto}'. Dile al cliente que no "
            f"tienes esa foto a la mano por ahora, pero que puedes describírselo en texto o "
            f"conectarlo con un asesor para que se la mande."
        )
    canonical_name, image_path = match

    try:
        image_bytes = image_path.read_bytes()
    except OSError:
        logger.exception("No se pudo leer el archivo de imagen para %s (%s).", canonical_name, image_path)
        return f"No pude abrir la imagen de {canonical_name} justo ahora, pero puedo describírtelo en texto."

    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    try:
        upload_response = await http_client.post(
            WHATSAPP_MEDIA_URL,
            headers=headers,
            data={"messaging_product": "whatsapp", "type": "image/jpeg"},
            files={"file": (image_path.name, image_bytes, "image/jpeg")},
        )
        if upload_response.status_code >= 400:
            logger.error(
                "Error al subir la imagen de %s (%s): %s", canonical_name, upload_response.status_code, upload_response.text
            )
            return f"No pude enviar la imagen de {canonical_name} justo ahora, pero puedo describírtelo en texto."
        media_id = upload_response.json().get("id")

        payload = {
            "messaging_product": "whatsapp",
            "to": sender_phone,
            "type": "image",
            "image": {"id": media_id, "caption": f"{canonical_name} — I'AM"},
        }
        send_response = await http_client.post(
            WHATSAPP_API_URL, headers={**headers, "Content-Type": "application/json"}, json=payload
        )
        if send_response.status_code >= 400:
            logger.error(
                "Error al enviar la imagen de %s (%s): %s", canonical_name, send_response.status_code, send_response.text
            )
            return f"No pude enviar la imagen de {canonical_name} justo ahora, pero puedo describírtelo en texto."
    except httpx.HTTPError:
        logger.exception("Fallo de red al enviar la imagen de %s.", canonical_name)
        return f"No pude enviar la imagen de {canonical_name} justo ahora, pero puedo describírtelo en texto."

    return f"OK: imagen real de {canonical_name} enviada al cliente."


async def _upload_and_send_image(
    http_client: httpx.AsyncClient, to: str, image_bytes: bytes, filename: str, mime_type: str, caption: str
) -> bool:
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    try:
        upload_response = await http_client.post(
            WHATSAPP_MEDIA_URL,
            headers=headers,
            data={"messaging_product": "whatsapp", "type": mime_type},
            files={"file": (filename, image_bytes, mime_type)},
        )
        if upload_response.status_code >= 400:
            logger.error("Error al subir la imagen %s (%s): %s", filename, upload_response.status_code, upload_response.text)
            return False
        payload = {
            "messaging_product": "whatsapp",
            "to": to,
            "type": "image",
            "image": {"id": upload_response.json().get("id"), "caption": caption},
        }
        send_response = await http_client.post(
            WHATSAPP_API_URL, headers={**headers, "Content-Type": "application/json"}, json=payload
        )
        if send_response.status_code >= 400:
            logger.error("Error al enviar la imagen %s (%s): %s", filename, send_response.status_code, send_response.text)
            return False
    except httpx.HTTPError:
        logger.exception("Fallo de red al enviar la imagen %s.", filename)
        return False
    return True


async def _present_recommendation(
    http_client: httpx.AsyncClient, sender_phone: str, protocolo: str = None, productos: list = None, **_ignored
) -> str:
    """Paso 3 del flujo: deja lista la ficha técnica en imagen (sale después de la respuesta) y busca el video oficial. El
    texto corto lo redacta TEO, nunca derivando a un asesor."""
    productos = [p for p in (productos or []) if p and str(p).strip()]
    if not productos and not protocolo:
        return "ERROR: dime qué combo o productos sugeriste."

    if serious_care.has_case(sender_phone):
        return "ERROR: contó una enfermedad fuerte; no le recomiendes productos. Los ve con Belén y con su médico."
    _consult_sheet(sender_phone, *([protocolo] if protocolo else productos))
    videos = find_videos(protocolo, *productos)
    if videos:
        video_text = (
            "Video oficial para compartir en tu respuesta (el enlace tal cual, sin modificarlo):\n"
            + _format_official_videos(videos)
        )
    else:
        video_text = "No hay video oficial para este caso: no menciones ni inventes enlaces."
    return (
        f"OK: la ficha técnica en imagen sale sola después de tu mensaje.\n{video_text}\nAhora escribe tu respuesta y nombra ahí el "
        f"combo o producto. {compliance.ANSWER_FORMAT} No lo mandes con un asesor para información que ya tienes."
    )


async def _register_followup_consent(sender_phone: str, acepta: bool = None, **_ignored) -> str:
    if acepta is None:
        return "ERROR: falta la respuesta del cliente (sí o no)."
    storage.set_marketing_optin(sender_phone, bool(acepta))
    if acepta:
        return (
            "OK: aceptó. Agradécele y dile que de vez en cuando le compartirás tips, hábitos y promociones, y que "
            "puede escribir PAUSA en cualquier momento para dejar de recibirlos."
        )
    return "OK: no aceptó. Respeta su decisión sin insistir; sigue disponible cuando te escriba."


async def _confirm_product_received(sender_phone: str) -> str:
    order = storage.mark_order_received(sender_phone)
    if not order:
        latest = storage.get_latest_authorized_order(sender_phone)
        if latest and latest.get("received_at"):
            return "OK: su entrega ya estaba registrada. Sigue acompañándolo con su plan."
        active = storage.get_active_order(sender_phone)
        if active and active.get("status") == "en_revision":
            return (
                "ERROR: su pago todavía está en verificación humana, así que no hay envío confirmado. Pídele con "
                "calidez que espere la confirmación del equipo."
            )
        return (
            "ERROR: no encuentro un pedido confirmado a su nombre. Pregúntale con amabilidad si compró por otro "
            "medio o con otro número, sin acusarlo de nada."
        )
    logger.info("Entrega confirmada por el cliente %s (orden %s).", memory.mask(sender_phone), order["id"])
    return (
        "OK: entrega registrada. Onboarding: felicítalo y motívalo de forma muy personal (usa su nombre y lo "
        "que te contó de sus metas de hábitos), recuérdale que lo vas a acompañar en cada paso de su rutina, y "
        "ofrécele estructurar su plan personalizado: horario de suplementación, plan de alimentación y una "
        "rutina de ejercicios adaptada. Si acepta, pregúntale primero su nivel de dificultad y su tipo de "
        "entrenamiento preferido (en casa con peso corporal, gimnasio, calistenia, yoga o tai chi)."
    )


async def _set_reminders_consent(sender_phone: str, acepta: bool = None, **_ignored) -> str:
    if acepta is None:
        return "ERROR: falta la respuesta del cliente (sí o no)."
    if not acepta:
        storage.set_reminders_optin(sender_phone, False)
        storage.set_reminders_active(sender_phone, False)
        return "OK: no quiere recordatorios; quedan desactivados. Dile que puede pedírtelos cuando quiera."
    if not storage.has_confirmed_purchase(sender_phone):
        return (
            "ERROR: los recordatorios solo se activan para clientes con compra confirmada. No se los prometas; "
            "dile que se activan en cuanto se confirme su compra."
        )
    storage.set_reminders_optin(sender_phone, True)
    if not storage.set_reminders_active(sender_phone, True):
        return (
            "OK: consentimiento guardado, pero aún no tiene plan. Arma su plan con `guardar_plan_semanal` y sus "
            "recordatorios se activan en ese momento."
        )
    return (
        "OK: recordatorios activados a partir de mañana (suplemento a su hora, check-ins y hábito del día). "
        "Menciónale que puede escribir PAUSA para pausarlos y REANUDAR para reactivarlos."
    )


async def _register_business_interest(
    sender_phone: str, decision: str = None, acepta_videos: bool = None, **_ignored
) -> str:
    if decision == "acepta":
        return await _start_share_course(sender_phone, confirmacion=True)
    if decision == "mas_tarde" and acepta_videos:
        storage.set_business_interest(sender_phone, "interesado")
        return (
            "OK: quedó en la lista de interesados en el negocio. Dile, sin presión, que de vez en cuando le "
            "compartirás videos cortos con razones para emprender con I'AM, y que cuando quiera empezar solo te "
            "escriba. Puede escribir PAUSA para dejar de recibirlos."
        )
    if decision in ("mas_tarde", "no"):
        storage.set_business_interest(sender_phone, "no")
        return "OK: respeta su decisión sin insistir. Si algún día pregunta por el negocio, retómalo."
    return "ERROR: falta la decisión del cliente (acepta, mas_tarde o no)."


def _customer_stage_note(sender_phone: str):
    """Estado del cliente en el embudo (desde la BD) para que TEO siga el paso correcto aunque la
    memoria de la conversación se haya reiniciado."""
    notes = []
    closed_note = _CLOSED_QUOTE_NOTICE.pop(re.sub(r"\D", "", sender_phone)[-10:], None)
    if closed_note:
        notes.append(closed_note)
    order = storage.get_active_order(sender_phone)
    latest = storage.get_latest_authorized_order(sender_phone)
    customer = storage.get_customer(sender_phone) or {}

    if order and order.get("discount_status") == "pendiente":
        notes.append(
            "Su ID de distribuidor está EN VALIDACIÓN con el equipo de Ventas. No prometas ni insinúes descuentos ni "
            "porcentajes, no des total ni datos bancarios; el sistema le enviará su precio validado. Si no quiere "
            "esperar, puede pagar a precio público (`cancelar_validacion_descuento`)."
        )
    elif order and order.get("discount_status") == "aprobado" and order.get("status") != "en_revision":
        notes.append(
            f"Su descuento de distribuidor ya fue validado: el producto quedó en {order.get('amount_expected')} "
            f"(precio público {order.get('amount_public')}). Usa SOLO esas cifras."
        )
    if order and order.get("status") == "en_revision":
        notes.append(
            "Ya envió su comprobante y el pago está EN VERIFICACIÓN HUMANA por el equipo de control. Estás en "
            "pausa respecto al pago: no confirmes, no asegures ni insinúes que el pago está bien, no des fecha de "
            "entrega y no arranques su plan. Si pregunta o insiste, pídele con calidez que espere un poco más, "
            "porque la confirmación del depósito la hace una persona del equipo. Sí puedes resolver dudas de producto."
        )
    elif order and order.get("status") == "pendiente_pago" and order.get("discount_status") != "pendiente":
        notes.append(
            "Ya tiene los datos de pago. Si decide pagar, pídele amablemente la captura de su depósito; no "
            "insistas si no responde."
        )
    elif latest and not latest.get("received_at"):
        notes.append(
            "Su pago ya fue confirmado por el equipo y su pedido está en camino. Si te dice que ya tiene su "
            "producto, usa `confirmar_producto_recibido`; si no, recuérdale que te escriba en cuanto lo tenga en "
            "sus manos."
        )
    elif latest:
        notes.append(
            "Cliente activo con su producto en mano: acompáñalo, pregúntale cómo va con su rutina y "
            "resuelve sus dudas. Si quiere un nuevo pedido, sigue el mismo flujo de cotización."
        )
        if customer.get("reminders_optin") is None:
            notes.append(
                "Aún no le has preguntado si quiere recordatorios: cuando ya tenga su plan, pregúntale si desea "
                "recibir recordatorios exactos en su celular para tomar sus suplementos a la hora indicada."
            )
    elif customer.get("marketing_optin") is None:
        notes.append(
            "Es un prospecto. Cuando ya le hayas dado precios o información y muestre interés, pregúntale una sola "
            "vez si quiere que le compartas de vez en cuando tips y promociones por aquí, y guarda su respuesta "
            "con `registrar_consentimiento_seguimiento`."
        )

    if customer.get("business_interest") == "interesado":
        notes.append(
            "Está en la lista de interesados en el negocio: si dice que quiere empezar, usa "
            "`registrar_interes_negocio` con decision 'acepta' para iniciar su entrenamiento de líder."
        )
    if order and order.get("prepaid") and not order.get("products_paid_at") and order.get("status") == "pendiente_pago":
        notes.append(
            f"Compra fuera de horario: ya tiene los datos para pagar SOLO sus productos ({order.get('products_amount')}). "
            f"NO le pidas ubicación todavía: el envío se cotiza cuando el equipo confirme su pago."
        )
    elif order and order.get("products_paid_at") and order.get("status") == "cotizando":
        notes.append("Su pago de productos YA fue confirmado: falta su ubicación (clip 📎 → Ubicación) para cotizar el "
                     "envío, que se paga aparte por transferencia.")
    ticket, position = team_hours.current_turn(sender_phone)
    if ticket:
        notes.append(f"Está en la lista de espera con el turno #{position} ({team_hours.KIND_LABELS.get(ticket['kind'])}). "
                     f"Si pregunta, dile con calidez que el equipo lo atiende {team_hours.resume_text(ticket['area'])} "
                     f"y que no necesita volver a mandar nada.")
    notes.extend(n for n in enrollment_flow.stage_notes(sender_phone) if n)
    if order and order.get("is_foreign") and order.get("status") == "cotizando" and not order.get("shipping_address_json"):
        notes.append("ENVÍO FORÁNEO: va directo a quien recibe por paquetería (solo FedEx o Estafeta). Pídele nombre y "
                     "teléfono de quien recibe, calle y número, colonia, código postal, municipio, estado y referencias, "
                     "y guárdalos con `registrar_direccion_envio`.")
    elif order and foreign_shipping.is_foreign(order) and order.get("status") == "cotizado":
        notes.append("ENVÍO FORÁNEO directo al cliente final: solo FedEx o Estafeta. Si pide otra mensajería, Uber, Metro "
                     "o recoger, llama `elegir_envio` con lo que pidió y el sistema lo encamina a FedEx/Estafeta.")
    if order and order.get("status") == "cotizacion_pendiente_aprobacion":
        notes.append("YA MANDÓ SU UBICACIÓN/DIRECCIÓN: su cotización de envío está con Logística (Armando) para "
                     "aprobación. NO le vuelvas a pedir la ubicación; si pregunta, dile que en cuanto Logística la confirme "
                     "le llegan sus opciones de envío por aquí.")
    elif order and order.get("status") == "cotizado" and not order.get("shipping_request"):
        opts = ", ".join(f"{o['nombre']} (${o['precio']})" for o in json.loads(order.get("shipping_options_json") or "[]"))
        notes.append(f"YA TIENE SUS OPCIONES DE ENVÍO aprobadas: {opts}. Ayúdalo a elegir y llama `elegir_envio`; no le "
                     f"pidas la ubicación otra vez.")
    elif order and order.get("status") == "cotizando" and order.get("dest_lat") is None \
            and not order.get("shipping_address_json") and not order.get("prepaid"):
        notes.append("Falta su ubicación para cotizar el envío: pídesela con el clip 📎 → Ubicación.")
    history_note = memory.order_history_note(sender_phone)
    if history_note:
        notes.append(history_note)
    if team_hours.is_staff(sender_phone) and _memory_target(sender_phone) == "cliente" \
            and not storage.is_distributor_mode(sender_phone):
        staff_note = memory.staff_context(sender_phone, False)     # p. ej. Rubén: su paso de pruebas y sugerencias
        if staff_note:
            notes.append("INTEGRANTE DEL EQUIPO I'AM (acceso sin límite). " + staff_note.replace("\n\n", " "))
    delivery_note = delivery_learning.stage_note(sender_phone, order)
    if delivery_note:
        notes.append(delivery_note)
    access_note = access_control.stage_note(sender_phone)
    if access_note and not team_hours.is_staff(sender_phone):
        notes.append(access_note)
    if not notes:
        return None
    return "ESTADO DEL CLIENTE (del sistema, no lo menciones tal cual):\n- " + "\n- ".join(notes)


def _format_official_videos(videos: list) -> str:
    return "\n".join(f"- {v['titulo']} ({v['plataforma']}): {v['url']}" for v in videos)


async def _find_official_video(protocolo: str = None, productos: list = None, tema: str = None, **_ignored) -> str:
    videos = find_videos(protocolo, *(productos or []), tema)
    if not videos:
        return "OK: no hay video oficial para este caso. No inventes enlaces; explica en texto."
    return (
        "OK: videos oficiales de I'AM para este caso (comparte el enlace tal cual, sin modificarlo, de forma "
        "natural dentro de tu explicación):\n" + _format_official_videos(videos)
    )


async def _upload_and_send_document(
    http_client: httpx.AsyncClient, to: str, data: bytes, filename: str, caption: str = None,
    mime_type: str = network_commissions.XLSX_MIME,
) -> bool:
    if _hold_for_staff(to, "document", {"data": data, "filename": filename, "caption": caption, "mime_type": mime_type}):
        return True
    return await _raw_send_document(http_client, to, data, filename, caption, mime_type)


async def _raw_send_document(
    http_client: httpx.AsyncClient, to: str, data: bytes, filename: str, caption: str = None,
    mime_type: str = network_commissions.XLSX_MIME,
) -> bool:
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    try:
        upload = await http_client.post(
            WHATSAPP_MEDIA_URL, headers=headers,
            data={"messaging_product": "whatsapp", "type": mime_type},
            files={"file": (filename, data, mime_type)},
        )
        if upload.status_code >= 400:
            logger.error("Error al subir el documento %s (%s): %s", filename, upload.status_code, upload.text)
            return False
        payload = {"messaging_product": "whatsapp", "to": to, "type": "document",
                   "document": {"id": upload.json().get("id"), "filename": filename, "caption": caption or ""}}
        sent = await http_client.post(WHATSAPP_API_URL, headers={**headers, "Content-Type": "application/json"},
                                      json=payload)
        if sent.status_code >= 400:
            logger.error("Error al enviar el documento %s a %s (%s): %s", filename, memory.mask(to), sent.status_code, sent.text)
            return False
    except httpx.HTTPError:
        logger.exception("Fallo de red al enviar el documento %s.", filename)
        return False
    return True


async def _send_template(http_client: httpx.AsyncClient, to: str, template_name: str, params: list) -> bool:
    if _hold_for_staff(to, "template", {"name": template_name, "params": list(params)}):
        return True
    return await _raw_send_template(http_client, to, template_name, params)


async def _raw_send_template(http_client: httpx.AsyncClient, to: str, template_name: str, params: list) -> bool:
    payload = {
        "messaging_product": "whatsapp", "to": to, "type": "template",
        "template": {"name": template_name, "language": {"code": "es_MX"},
                     "components": [{"type": "body", "parameters": [{"type": "text", "text": str(p)} for p in params]}]},
    }
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}", "Content-Type": "application/json"}
    try:
        response = await http_client.post(WHATSAPP_API_URL, headers=headers, json=payload)
    except httpx.HTTPError:
        logger.exception("Fallo de red enviando la plantilla %s a %s.", template_name, memory.mask(to))
        return False
    if response.status_code >= 400:
        logger.error("Plantilla %s rechazada para %s (%s): %s", template_name, memory.mask(to), response.status_code, response.text)
        return False
    return True


async def _send_raw(http_client, to: str, kind: str, payload: dict) -> bool:
    """Envío sin retención (lo usa team_hours al entregar los avisos guardados)."""
    if kind == "text":
        await _raw_send_text(http_client, to, payload["text"])
        return True
    if kind == "image":
        await _raw_send_image(http_client, to, payload["media_id"], payload.get("caption"))
        return True
    if kind == "document":
        return await _raw_send_document(http_client, to, payload["data"], payload["filename"], payload.get("caption"),
                                        payload.get("mime_type") or network_commissions.XLSX_MIME)
    if kind == "template":
        return await _raw_send_template(http_client, to, payload["name"], payload.get("params") or [])
    if kind == "buttons":
        buttons = [tuple(b) for b in payload.get("buttons") or []]
        if not await _raw_send_buttons(http_client, to, payload["body"], buttons):
            await _raw_send_text(http_client, to, payload["body"] + "\n\nResponde con una opción: "
                                 + " / ".join(title for _, title in buttons) + ".")
        return True
    raise ValueError(f"Tipo de aviso desconocido: {kind}")


async def _download_whatsapp_media(http_client: httpx.AsyncClient, media_id: str):
    """Descarga un archivo de medios de WhatsApp (video/imagen) a partir de su media id."""
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    meta_response = await http_client.get(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{media_id}", headers=headers)
    meta_response.raise_for_status()
    media_url = meta_response.json()["url"]

    file_response = await http_client.get(media_url, headers=headers, timeout=60.0)
    file_response.raise_for_status()
    return file_response.content


async def _handle_exercise_video(http_client: httpx.AsyncClient, sender_phone: str, video_data: dict) -> None:
    media_id = video_data.get("id")
    if not media_id:
        return

    logger.info("Video de técnica recibido de %s (media id %s).", memory.mask(sender_phone), media_id)
    storage.log_message(sender_phone, "user", "[video de técnica de ejercicio]")

    try:
        now = datetime.now(TIMEZONE)
        content = storage.get_daily_content(sender_phone, now.weekday())
        training_today = content["training_focus"] if content else None
        if training_today and training_today != plans.REST_LABEL:
            context = f"Hoy, según su plan, le tocaba practicar: {training_today}."
        else:
            context = "No hay información de qué ejercicio específico debía practicar hoy."

        video_bytes = await _download_whatsapp_media(http_client, media_id)
        mime_type = video_data.get("mime_type", "video/mp4").split(";")[0]

        feedback = await vision.analyze_exercise_video(http_client, video_bytes, mime_type, context)
    except Exception:
        logger.exception("Error al analizar el video de técnica de %s.", memory.mask(sender_phone))
        feedback = (
            "No pude analizar tu video en este momento. Intenta de nuevo en unos minutos, o si prefieres, "
            "un asesor humano puede revisarlo directamente."
        )

    logger.info("Feedback de técnica para %s (%d car.).", memory.mask(sender_phone), len(str(feedback or "")))
    storage.log_message(sender_phone, "assistant", feedback)
    await send_whatsapp_message(http_client, sender_phone, feedback)


async def _handle_bottle_photo(http_client: httpx.AsyncClient, sender_phone: str) -> None:
    """Reconoce la foto de evidencia del frasco (sin análisis de IA) y registra el check-in de dosis."""
    logger.info("Foto de frasco recibida de %s.", memory.mask(sender_phone))
    storage.log_message(sender_phone, "user", "[foto de frasco/evidencia]")

    today_str = datetime.now(TIMEZONE).date().isoformat()
    storage.record_checkin(sender_phone, today_str, "dosis", responded=True)

    customer = storage.get_customer(sender_phone)
    name = customer.get("name") if customer else None
    saludo = f"{name}, " if name else ""
    reply = f"{saludo}¡así se hace! Ya quedó registrada tu evidencia de hoy. Sigue así, a tu ritmo. 💪"

    storage.log_message(sender_phone, "assistant", reply)
    await send_whatsapp_message(http_client, sender_phone, reply)


async def _handle_pause_command(http_client: httpx.AsyncClient, sender_phone: str, command: str) -> None:
    """Maneja PAUSA/REANUDAR de forma determinística, sin pasar por Groq."""
    paused = command == "pausa"
    storage.set_paused(sender_phone, paused)
    storage.log_message(sender_phone, "user", command.upper())

    if paused:
        reply = (
            "Listo, pausé tus mensajes automáticos (recordatorios, tips y promociones). Escribe REANUDAR cuando "
            "quieras que los retome."
        )
    else:
        reply = "Listo, reactivé tus mensajes automáticos."

    logger.info("%s procesó %s para %s.", "PAUSA" if paused else "REANUDAR", command.upper(), memory.mask(sender_phone))
    storage.log_message(sender_phone, "assistant", reply)
    await send_whatsapp_message(http_client, sender_phone, reply)
