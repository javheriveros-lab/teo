"""Cumplimiento sanitario de lo que TEO le dice al cliente sobre productos y combos.

Reglas de referencia (textos vigentes consultados el 2026-12-28):
- Ley General de Salud, art. 215 fr. V: un suplemento incrementa, complementa o suple componentes de la dieta.
- Reglamento de Control Sanitario de Productos y Servicios, arts. 171, 173 y 174: sin propiedades preventivas,
  terapéuticas ni rehabilitatorias, y sin denominaciones o declaraciones sobre enfermedades, síntomas, síndromes, datos
  anatómicos o fenómenos fisiológicos.
- Reglamento de la LGS en Materia de Publicidad, arts. 6, 9, 21 y 22: no son estimulantes ni modifican el estado físico o
  mental, ni son útiles para prevenir, aliviar, tratar o curar.

El prompt es la primera barrera; este módulo es la segunda, sin red ni modelo. Reduce el riesgo, no sustituye la revisión
de un responsable sanitario.
"""
import re

from pricing import PUBLIC_PRICES
from product_images import PRODUCT_IMAGE_FILES, _normalize
from shipping import (
    COMBO_ALIASES,
    COMBO_CODES,
    COMBO_NAMES,
    COMBO_PRODUCTS,
    combo_code,
    product_label,
    resolve_combo,
)

LEGEND = ("Los productos I'AM no son medicamentos. Su consumo es responsabilidad de quien los recomienda y de quien los "
          "usa.")
SAFE_REPLY = ("Los productos I'AM complementan tu alimentación y no están pensados para atender enfermedades ni síntomas; "
              "para eso, lo mejor es que te revise un médico. Si quieres, te cuento qué contiene cada producto, cómo se "
              "usa y cuánto cuesta.")

# --- Nombres de combos -------------------------------------------------------
# Al cliente se le muestra el nombre comercial de shipping.COMBO_NAMES. Las claves internas y los códigos se reconocen, pero
# no se muestran. "combo detox" es la clave interna de Biological Code, que además es el regalo de la membresía.
_ACCENTS = {"a": "[aá]", "e": "[eé]", "i": "[ií]", "o": "[oó]", "u": "[uúü]", "n": "[nñ]", " ": r"\s+", "-": r"[-\s]"}


def client_name(key: str) -> str:
    return f"Combo {COMBO_NAMES[combo_code(key)]}"


def combo_contents(key: str) -> str:
    return ", ".join("Energy Gel (uso externo)" if p == "energy gel" else product_label(p) for p in COMBO_PRODUCTS[key])


def display_name(product: str) -> str:
    """Nombre para el cliente: el del combo si `product` lo es; si no, el mismo texto."""
    key = resolve_combo(product)
    return client_name(key) if key else product


def _loose(key: str) -> str:
    plain = "".join(c if c == "-" else _normalize(c) or " " for c in key)
    return "".join(_ACCENTS.get(c, re.escape(c)) for c in plain)


def _names_pattern(keys) -> re.Pattern:
    return re.compile(r"\b(" + "|".join(_loose(k) for k in sorted(keys, key=len, reverse=True)) + r")\b", re.IGNORECASE)


# Nombre interno o código. Lo que ya va dentro del desglose para el equipo ("· Migraña: ...") no se vuelve a cambiar.
_OLD_NAMES = re.compile(r"(?<!· )(?:" + _names_pattern(COMBO_PRODUCTS).pattern + r"|\bCombo C-\d{2}\b)", re.IGNORECASE)
_NEW_NAME = re.compile(r"\bCombo (" + "|".join(_loose(n) for n in sorted(COMBO_NAMES.values(), key=len, reverse=True))
                       + r")\b(?!\s*[(:])", re.IGNORECASE)


def for_client(text: str) -> str:
    """Cambia los nombres anteriores y los códigos de los combos por su nombre comercial."""
    def change(m):
        key = resolve_combo(m.group(0))
        return client_name(key) if key else m.group(0)

    return _OLD_NAMES.sub(change, text) if text else text


def for_staff(text: str) -> str:
    """Igual que for_client, y agrega (una vez por combo) el código, el nombre interno y el contenido para empacar."""
    seen = set()

    def expand(m):
        code = combo_code(resolve_combo(m.group(0)))
        if code in seen or COMBO_NAMES[code] == "Biological Code":
            return m.group(0)
        seen.add(code)
        keys = COMBO_CODES[code]
        internal = " / ".join(re.sub(r"^(combo|protocolo) ", "", k).title() for k in keys)
        return f"{m.group(0)} ({code} · {internal}: {combo_contents(keys[0])})"

    return _NEW_NAME.sub(expand, for_client(text)) if text else text


_INTERNAL_NAMES = _names_pattern(COMBO_PRODUCTS)
_KIND = re.compile(r"\b(combo|paquete|protocolo|kit)\b", re.IGNORECASE)


def renamed_combos(user_text: str) -> list:
    """Claves de los combos que la persona pidió con su nombre anterior ("Combo Detox", "paquete migraña")."""
    keys = []
    for word in ("combo", "protocolo"):
        for m in _INTERNAL_NAMES.finditer(_KIND.sub(word, user_text or "")):
            key = resolve_combo(m.group(0))
            if client_name(key) not in map(client_name, keys):
                keys.append(key)
    return keys


def with_new_name(reply: str, user_text: str) -> str:
    """Si pidió un combo con su nombre anterior, la respuesta le avisa cómo se llama ahora. No repite el nombre anterior:
    muchos nombran una enfermedad."""
    names = [client_name(k) for k in renamed_combos(user_text)]
    missing = [n for n in names if not re.search(r"ahora (se llaman?|es|son)\b[^.\n]*" + _loose(n), reply, re.IGNORECASE)]
    if not missing:
        return reply
    notice = (f"Ese combo ahora se llama *{missing[0]}*." if len(missing) == 1 else
              "Esos combos ahora se llaman " + ", ".join(f"*{n}*" for n in missing[:-1]) + f" y *{missing[-1]}*.")
    return f"{notice}\n\n{reply}"


def combo_note(user_text: str) -> str:
    """Nota de sistema cuando la persona nombra un combo, con su nombre actual, el anterior o su código."""
    renamed = renamed_combos(user_text)
    if renamed:
        return ("COMBO CON NOMBRE NUEVO: " + " ".join(
            f"Pide {client_name(k)}, que contiene {combo_contents(k)}." for k in renamed)
            + " Lo pidió con el nombre anterior: dile primero, en una frase corta, \"ese combo ahora se llama\" y el nombre "
            "nuevo, y atiéndelo igual (precio, cotización o información). No repitas el nombre anterior ni lo relaciones con "
            "una enfermedad, un síntoma, un órgano o un efecto. Descríbelo por lo que contiene.")
    key = resolve_combo(user_text) or ("combo detox" if re.search(r"\b(el|un|del) detox\b", _normalize(user_text or "")) else None)
    if not key:
        return ""
    # "Full crew", "all access"... también se dicen en una plática normal.
    named = re.search(r"\b(combos?|protocolos?|biological code)\b", _normalize(user_text))
    refers = "se refiere a" if named else "si habla de un producto y no usa la expresión en general, se refiere a"
    return (f"COMBO MENCIONADO: {refers} {client_name(key)}, que contiene {combo_contents(key)}. Llámalo así; no "
            "repitas otro nombre ni lo relaciones con una enfermedad, un síntoma, un órgano o un efecto. Descríbelo por "
            "lo que contiene.")


# --- Lenguaje ----------------------------------------------------------------
_NAMES = sorted({_normalize(n) for n in (*PUBLIC_PRICES, *PRODUCT_IMAGE_FILES)}, key=len, reverse=True)
_NAMED = re.compile(r"\b(" + "|".join(map(re.escape, _NAMES)) + r"|combo (c \d{2}|detox)|"
                    + "|".join(COMBO_ALIASES) + r")\b")
_GENERIC = re.compile(r"\b(suplementos?|combos?|protocolos?|productos? (de )?i am|(este|estos|nuestros?) productos?)\b")

_CONDITION = re.compile(
    r"\b(enfermedad\w*|padecimiento\w*|malestar\w*|dolor(es)?|dolencia\w*|inflamacion\w*|inflamad\w*|infeccion\w*|"
    r"cancer|tumor\w*|quistes?|miomas?|diabet\w*|resistencia a la insulina|hipertension|presion alta|colesterol|"
    r"trigliceridos|higado graso|anemia|asma|bronquitis|gripe|resfriado|migranas?|jaquecas?|colitis|gastritis|reflujo|"
    r"acidez|estrenimiento|diarrea|cistitis|hemorroides|varices|ulceras?|artritis|artrosis|osteoporosis|fibrosis|"
    r"diverticul\w*|psoriasis|acne|dermatitis|rinitis|obesidad|sobrepeso|alzheimer|parkinson|prostat\w*|menopausia|"
    r"depresion|ansiedad|insomnio|estres|fatiga|cansancio|agotamiento|impotencia|frigidez|calambres|"
    r"retencion de liquidos|hiperactividad|caida del? cabello|tiroides)\b")
_CLAIM = re.compile(
    r"\b(cur(a|an|ar|ativ\w+|acion)|sanar?|sanacion|previen\w+|prevenir|prevencion|(?<!se )trata(n|r)? (el|la|los|las|tu|tus|"
    r"su|sus)|tratamiento (natural|para|contra|de)|alivi\w+|combat\w+|desinflam\w+|antiinflamatori\w+|desintoxic\w+|"
    r"detoxific\w+|depurativ\w+|regener\w+|rejuvenec\w+|adelgaz\w+|termogenic\w+|terapeutic\w+|medicinal(es)?|"
    r"medicamento natural|elimin\w+ ([a-z]+ ){0,3}(toxinas|grasa|metales|parasitos|bacterias|virus)|"
    r"quem(a|an|ar) ([a-z]+ ){0,2}grasa|(baja|bajan|bajar|reduce|reducen|reducir|regula|regulan|regular|controla|controlan|"
    r"controlar|estabiliza\w*) ([a-z]+ ){0,3}(peso|colesterol|glucosa|azucar en|presion|hormon\w+|trigliceridos|apetito)|"
    r"(resultados?|efectos?) (garantizad\w+|inmediat\w+)|(cientifica|clinica)mente (comprobad|probad)\w+|"
    r"soporte (integrativo|oncologico|inmune|hormonal)|de raiz)\b")
_BENEFIT = re.compile(
    r"\b((ayuda\w*|apoy\w+|mejor(a|an|ar)|aument\w+|fortalec\w+|refuerz\w+|reforzar|favorec\w+|optimiz\w+|activ(a|an|ar)|"
    r"estimul\w+|proteg\w+|restaur\w+|potenci\w+|acelera\w*|equilibr\w+|cuid\w+|retras\w+|limpi\w+|nutr\w+|da|dan|dar|tener|sentir\w*) ([a-z]+ ){0,4}"
    r"(digestion|digestiv\w+|sistema (inmun\w*|nervioso)|defensas|inmunidad|circulacion|corazon|cardiovascular|higado|"
    r"hepatic\w+|colon|intestin\w+|cerebr\w+|memoria|concentracion|enfoque|claridad mental|sueno|animo|energia|vitalidad|"
    r"metabolismo|articulaciones|huesos|musculos?|masa muscular|vision|piel|cabello|hormonas|hormonal|celul\w+|"
    r"envejecimiento|libido|rendimiento|ojos|vista|rinones|pulmones|garganta|flora|microbiota)|nivel celular|"
    r"(sirv\w+|servir\w*|ideal|buen[oa]s?|excelentes?|perfect[oa]s?|funciona\w*) ([a-z]+ ){0,3}para ([a-z]+ ){0,2}"
    r"(dormir|descansar|bajar|adelgazar|digerir|concentrar\w*|digestion|memoria|energia|piel|cabello|huesos|articulaciones|"
    r"corazon|higado|colon|defensas))\b")
_GEL = re.compile(r"\b(energy|magic|redu) gel\b")
_HABIT = re.compile(r"\b(dormir|duerm\w+|caminar|camin(a|es)|ejercicio|entren\w+|hidrat\w+|agua|respir\w+|descans\w+|"
                    r"fruta|frutas|verduras?|legumbres|comer|medic\w+|doctor\w*|especialista|urgencias|911)\b")
_NEGATED = re.compile(r"\b(no|ni|nunca|jamas|tampoco|sin)\b(?! solo\b)(?:(?!\b(pero|sino|aunque)\b).)*$")
_CARE = re.compile(r"\b(medic(o|a|os)|doctora?|profesional|especialista|pediatra|urgencias|911)\b")
_PUSH = re.compile(r"\b(ayud\w+|apoy\w+|sirv\w+|ideal|benefici\w+|recomiend\w+|sugier\w+|perfect\w+|mejora\w*|"
                   r"complement\w+ (tu|el) (tratamiento|manejo))\b")
_SAFETY_QUESTION = re.compile(r"\b(tienes|tomas|padeces|estas|usas|vives con)\b")


def _split(text: str) -> list:
    """Frases con su separador final, para poder quitar una sin tocar las demás."""
    return [p for p in re.split(r"(?<=[.!?…])(?=\s)|(?<=\n)", text) if p]


def _hits(pattern, plain: str) -> list:
    return [m.group(0) for m in pattern.finditer(plain) if not _NEGATED.search(plain[:m.start()])]


def _flagged(text: str) -> list:
    """[(índice de frase, expresión)] que atribuyen a un producto un efecto o lo ligan a una enfermedad o síntoma."""
    parts = _split(text)
    plain = [_normalize(p) for p in parts]
    named = [bool(_NAMED.search(p)) for p in plain]
    found = []
    for i, p in enumerate(plain):
        # Los nombres propios no cuentan como afirmación ("Colon Light", "Energy Max").
        body = _NAMED.sub(" PROD ", p)
        here = named[i] or bool(_GENERIC.search(p))
        before = next((named[j] for j in range(i - 1, -1, -1) if plain[j]), False)
        after = next((named[j] for j in range(i + 1, len(plain)) if plain[j]), False)
        habit = bool(_HABIT.search(body)) and not here
        if here or (before and not habit):
            hits = _hits(_CLAIM, body) + _hits(_BENEFIT, body)
            if _GEL.search(p):      # los geles son cosméticos de uso externo: pueden hablar de la piel
                hits = [h for h in hits if not h.endswith("piel")]
            found += [(i, hit) for hit in hits]
        if here or before or after:
            safe = not _PUSH.search(body) and (
                _CARE.search(body) or ("?" in parts[i] and _SAFETY_QUESTION.search(body)))
            if not safe:
                found += [(i, hit) for hit in _hits(_CONDITION, body)]
    return found


def violations(text: str) -> list:
    """Expresiones no permitidas en una respuesta sobre productos ([] si cumple)."""
    return list(dict.fromkeys(hit for _, hit in _flagged(text or "")))


def strip(text: str) -> str:
    """Quita las frases que no cumplen; si no queda algo útil, responde con un texto seguro."""
    if not violations(text):
        return text
    for _ in range(4):
        bad = {i for i, _hit in _flagged(text)}
        if not bad:
            break
        text = "".join(p if i not in bad else "\n" if p.endswith("\n") else "" for i, p in enumerate(_split(text)))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if has_bank_data(text):
        return text
    return SAFE_REPLY if len(_normalize(text)) < 40 or violations(text) else text


def rewrite_prompt(found: list) -> str:
    return (
        "REVISIÓN DE CUMPLIMIENTO (interna, no la menciones): tu respuesta atribuye a los productos efectos o usos que no "
        f"se permiten en suplementos alimenticios. Expresiones: {'; '.join(found[:8])}. Reescribe la respuesta completa: "
        "describe los productos solo por lo que contienen, su presentación y su modo de uso, como complemento de la "
        "alimentación; no los relaciones con enfermedades, síntomas, órganos ni efectos en el cuerpo, ni siquiera como "
        "\"apoyo\". Si la persona contó un problema de salud, responde con empatía, sugiérele ver a un médico y no le "
        "ofrezcas un producto para eso. Conserva EXACTOS precios, cantidades, enlaces y datos. Devuelve solo el mensaje.")


_FACTS = re.compile(r"https?://\S+|\d[\d,.]*\d|\d")


def same_facts(original: str, rewritten: str) -> bool:
    """La reescritura no puede traer cifras ni enlaces que no estuvieran en el mensaje original."""
    return set(_FACTS.findall(rewritten)) <= set(_FACTS.findall(original))


def has_bank_data(text: str) -> bool:
    return bool(re.search(r"\d{10,}", re.sub(r"(?<=\d)[ \-](?=\d)", "", text or "")))


def with_legend(reply: str, recent: list) -> str:
    """Agrega la leyenda si la respuesta habla de un producto y no aparece en ella ni en los mensajes recientes."""
    if not reply or has_bank_data(reply) or not _NAMED.search(_normalize(reply)):
        return reply
    if any(re.search(r"\bno (es un|son) medicamentos?\b", _normalize(t or "")) for t in (reply, *recent)):
        return reply
    return f"{reply}\n\n_{LEGEND}_"
