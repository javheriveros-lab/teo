"""Enfermedades fuertes: atención personal con Belén, con textos fijos (no los redacta el modelo).

1. La persona cuenta una enfermedad fuerte: TEO no recomienda nada, le da el número de Belén y le pregunta si quiere que le avise.
2. Solo si acepta, Belén recibe su nombre, su número y un resumen corto. Son datos de salud: sin un sí claro no se manda nada.
3. Desde entonces no se le mandan fichas ni se le recomiendan productos; si pregunta por uno, se le vuelve a ofrecer a Belén.

Las urgencias no pasan por aquí: van al 911 (compliance.urgent_note).
"""
import logging
import re

import client_ref
import compliance
import product_intent
import storage
from channel_config import mask_phone
from product_images import _normalize

logger = logging.getLogger("teo.serious")

NOTICE_TITLE = "🤍 Atención especial"
ASKED, OPEN, NOTIFIED = "preguntado", "abierto", "avisado"
_cfg = {"say_to_client": None, "notify": None, "belen_phone": None}

_OTHER = re.compile(r"\b(mi|un|una|su) (mama|papa|madre|padre|hij[oa]|espos[oa]|marido|mujer|pareja|novi[oa]|herman[oa]|abuel[oa]|"
                    r"ti[oa]|prim[oa]|sobrin[oa]|suegr[oa]|amig[oa]|vecin[oa]|cliente|clienta|familiar|conocid[oa]|bebe|nin[oa])\b")
_FILLER = (r"(si|sip|simon|claro|ok|okay|okey|vale|va|dale|sale|por favor|porfa|porfavor|gracias|muchas|adelante|esta bien|de acuerdo|"
           r"perfecto|me parece|bien|que si|quiero|teo)")
_YES = re.compile(rf"^{_FILLER}( {_FILLER})*$")
_TELL = re.compile(r"\b(avisale|avisales|avisa|dile|que me (escriba|contacte|llame|hable|marque|busque)|pasale mis? (datos|numero))\b")
_NO = re.compile(r"^(no|nel|nop|no gracias|no por ahora|ahorita no|por ahora no|todavia no|mejor no|no quiero|asi esta bien|"
                 r"no hace falta|no es necesario|yo le escribo|no yo le escribo)( (gracias|teo|por favor|yo le escribo))*$")
_NOT_TELL = re.compile(r"\b(no|ni) (le |la |les )?(avis\w+|dig\w+|pas\w+|quiero que|hace falta)\b")


def configure(**kwargs) -> None:
    _cfg.update(kwargs)


def _number() -> str:
    d = re.sub(r"\D", "", _cfg["belen_phone"] or "")[-10:]
    return f"{d[:2]} {d[2:6]} {d[6:]}"


# --- Textos fijos ----------------------------------------------------------------
def first_message(other: bool = False) -> str:
    deserve, doctor = (("Merecen", "Que siga su tratamiento y consulte a su médico") if other
                       else ("Mereces", "Sigue tu tratamiento y consulta a tu médico"))
    return (f"Gracias por confiarme esto. {deserve} una atención especial, por eso quiero que te atienda *Belén*, especialista en "
            f"productos I'AM con años de experiencia.\n\n{doctor} antes de tomar cualquier suplemento.\n\n"
            "¿Quieres que le avise a Belén para que ella te escriba? Le pasaría tu nombre, tu número y lo que me contaste. O escríbele "
            f"tú: *{_number()}*.")


def accepted_message() -> str:
    return "Listo, le paso tu aviso. Belén te va a escribir por WhatsApp en su horario de atención."


def declined_message() -> str:
    return f"Está bien, no le paso nada. Si cambias de idea, su número es *{_number()}*."


def failed_message() -> str:
    return f"No pude pasarle el aviso. Escríbele tú al *{_number()}*, o en un rato dime \"avísale a Belén\" y lo intento otra vez."


def product_message(notified: bool = False) -> str:
    end = ("Ella ya tiene tu aviso." if notified
           else "¿Le aviso para que te escriba? Le pasaría tu nombre, tu número y lo que me contaste.")
    return f"Eso mejor velo con Belén, según tu caso, y consúltalo con el médico antes de tomarlo. {end}"


def notice(phone: str, case: dict) -> str:
    who = client_ref.name_of(phone) or "Una persona (no me ha dado su nombre)"
    told = "que un familiar o conocido tiene" if case["about_other"] else "que tiene"
    asked = f" y preguntó por {case['product']}" if case.get("product") else ""
    return (f"{NOTICE_TITLE}\n{who} pidió que le escribas y me dio permiso de pasarte sus datos.\n"
            f"Escríbele aquí: https://wa.me/{re.sub(r'[^0-9]', '', phone)}\n"
            f"Me contó {told}: {case['illness']}{asked}.\n"
            "Ya le dije que siga el tratamiento y consulte al médico antes de tomar cualquier suplemento. No compartas estos datos.")


# --- Flujo ----------------------------------------------------------------------
def says_yes(text: str, asked: bool) -> bool:
    """Un sí claro. Uno suelto solo cuenta si responde a la pregunta; "sí tengo médico" no es permiso."""
    plain = " ".join(re.sub(r"[^\w\s]", " ", _normalize(text or "")).split())
    if _NOT_TELL.search(plain):
        return False
    if re.search(r"\bbelen\b", plain) and re.search(r"\bavis(ale|a)\b", plain):
        return True
    return asked and bool(_YES.match(plain) or _TELL.search(plain))


def says_no(text: str) -> bool:
    plain = " ".join(re.sub(r"[^\w\s]", " ", _normalize(text or "")).split())
    return bool(_NO.match(plain) or _NOT_TELL.search(plain))


def has_case(phone: str) -> bool:
    return bool(storage.get_serious_case(phone))


def note(phone: str) -> str:
    """Nota de sistema para quien ya contó una enfermedad fuerte."""
    case = storage.get_serious_case(phone)
    if not case:
        return ""
    return ("ATENCIÓN ESPECIAL: esta persona ya contó una enfermedad fuerte (propia o de alguien cercano) y ya tiene el número de Belén, "
            f"{_number()}. Acompáñala con calidez y anímala a ver a su médico. No le recomiendes productos ni combos ni le ofrezcas fichas. "
            "Belén es especialista en productos I'AM, no personal de salud, y no hay un protocolo para su enfermedad. "
            + ("Belén ya tiene su aviso." if case["status"] == NOTIFIED else
               "Belén NO tiene su aviso: no digas que ya le avisaste. Si quiere que le avises, pídele que te escriba \"avísale a Belén\"."))


async def handle(http_client, phone: str, text: str) -> bool:
    """Atiende el mensaje con un texto fijo si toca. True si quedó atendido (ya no pasa por el modelo)."""
    if compliance.urgent_note(text):
        return False
    case = storage.get_serious_case(phone)
    illness = compliance.serious_illness(text)
    product = product_intent.product_asked(text) or (
        compliance.client_name(compliance.resolve_combo(text)) if compliance.resolve_combo(text or "") else None)
    if not case:
        if not illness:
            return False
        other = bool(_OTHER.search(_normalize(text)))
        storage.save_serious_case(phone, status=ASKED, illness=illness, about_other=int(other), product=product)
        return await _say(http_client, phone, text, first_message(other))

    asked = case["status"] == ASKED
    if case["status"] != NOTIFIED and says_yes(text, asked):
        if await _cfg["notify"](http_client, _cfg["belen_phone"], notice(phone, case)):
            storage.save_serious_case(phone, status=NOTIFIED)
            logger.info("Atención especial: aviso a Belén de %s, con permiso.", mask_phone(phone))
            return await _say(http_client, phone, text, accepted_message())
        storage.save_serious_case(phone, status=OPEN)
        return await _say(http_client, phone, text, failed_message())
    if asked:                                    # la pregunta solo vale para la respuesta inmediata
        storage.save_serious_case(phone, status=OPEN)
        if says_no(text):
            return await _say(http_client, phone, text, declined_message())
    if product_intent.asks_about(text) and product:
        notified = case["status"] == NOTIFIED
        storage.save_serious_case(phone, status=NOTIFIED if notified else ASKED, product=product)
        return await _say(http_client, phone, text, product_message(notified))
    return False


async def _say(http_client, phone: str, user_text: str, reply: str) -> bool:
    await _cfg["say_to_client"](http_client, phone, user_text, reply)
    return True
