"""Detecta cuando alguien pregunta qué es, para qué sirve o cómo funciona un producto del catálogo de I'AM.

Explicar un producto NO es recomendarlo: TEO debe contestar directo desde el primer turno, sin abrir el historial
clínico ni pedir síntomas o casos que la persona no trajo. `note(text)` devuelve la nota de sistema que se agrega al
turno (o "" si no aplica). Sin red ni modelo; no registra el texto del mensaje.
"""
import re

from product_details import PRODUCT_DETAIL_FILES
from product_images import _normalize

# "¿para qué sirve…?", "¿cómo sirve…?", "¿cómo funciona…?", "¿qué es…?", "¿qué hace…?", "¿cómo se toma…?",
# "¿qué beneficios…?", "explícame…", "háblame de…", "información de…".
_ASKS_ABOUT = re.compile(
    r"\b(para\s+que\s+(sirve|es|funciona)|como\s+(sirve|funciona|actua|trabaja|se\s+toma|se\s+usa)|"
    r"que\s+(es|hace|contiene|beneficios?|ingredientes?)|"
    r"(explicame|explicas|hablame|cuentame|platicame)\b|informacion\s+(de|del|sobre)|"
    r"(sirve|funciona)\s+(para|el|la)|beneficios?\s+(de|del)|ingredientes?\s+(de|del))"
)
# Pide algo personalizado o trae un síntoma/condición: ahí sí puede hacer falta contexto (después de contestar).
_PERSONAL = re.compile(
    r"\b(diagnostic\w*|protocolo\s+(personalizado|para\s+mi)|me\s+(duele|arde|sale|da|dio|siento)|"
    r"tengo\s+(dolor|diabetes|cancer|presion|hipertension|gastritis|colitis|asma|artritis|alergia)|"
    r"estoy\s+embarazada|tomo\s+(medicamento|pastillas)|que\s+me\s+recomiendas\s+para\s+mi)"
)
_PRODUCTS = sorted(((_normalize(name), name) for name in PRODUCT_DETAIL_FILES), key=lambda p: -len(p[0]))


def _plain(text: str) -> str:
    return " " + re.sub(r"\s+", " ", _normalize(text or "")) + " "


def product_asked(text: str):
    """Nombre canónico del producto si el mensaje pregunta qué es / para qué sirve / cómo funciona; si no, None."""
    plain = _plain(text)
    if not _ASKS_ABOUT.search(plain):
        return None
    for key, name in _PRODUCTS:
        if f" {key} " in plain:
            return name
    return None


def note(text: str) -> str:
    """Nota de sistema para este turno, o "" si el mensaje no es una consulta de producto."""
    product = product_asked(text)
    if not product:
        return ""
    personal = bool(_PERSONAL.search(_plain(text)))
    after = ("Como además mencionó algo personal (síntoma, condición o algo para su caso), DESPUÉS de explicar "
             "el producto dile con empatía que un suplemento no está pensado para eso y que lo consulte con su médico "
             "antes de tomarlo. No lo relaciones con lo que contó."
             if personal else
             "No pidas síntomas, edad, alergias, medicamentos ni casos clínicos: no los trajo y no hacen falta para "
             "explicar un producto. Si quiere algo para su caso, ya lo pedirá.")
    return (f"CONSULTA DE PRODUCTO ({product}): la persona pregunta qué es, para qué sirve o cómo funciona "
            f"{product}. Explicar un producto NO es recomendarlo. Responde PRIMERO y directo con una explicación "
            f"clara y útil: qué es, qué contiene, qué aporta a la alimentación y cómo se toma, sin atribuirle efectos "
            f"sobre la salud ni relacionarlo con enfermedades, síntomas u órganos. Consulta `obtener_detalle_producto` con \"{product}\" para la ficha real y no "
            f"inventes ingredientes ni efectos. Si aplica, una aclaración breve de uso responsable va AL FINAL, "
            f"sin bloquear la respuesta. {after}")
