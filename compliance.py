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
from product_details import PRODUCT_RECOMMENDED, PRODUCT_ROUTINE, PRODUCT_SUMMARY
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


# Cómo se complementan los ingredientes de dos productos de un combo (grupo A, grupo B, texto). Datos de composición, no
# efectos: solubilidad, tipos de fibra, pigmentos y proteínas.
_FRUITS = {"Bisxantone", "Je Suis La Vie", "Hecen Mangosteen"}
_GREEN = {"Sheyck Clorofila", "Sheyck Clorofila Max"}
_FIBER = {"Fiber Balance", "Fiber Tabs"}
_SYNERGIES = (
    ({"Omega Plus"}, _FRUITS, ("el licopeno y el betacaroteno de {b} se disuelven en grasa, y {a} pone justamente grasas (omega 3, 6 "
                              "y 9)")),
    ({"Omega Plus"}, {"Memory Kids"}, "las vitaminas A y D de {b} se disuelven en grasa, y {a} pone omega 3, 6 y 9"),
    ({"Star Bone"}, {"Memory Kids", "Super Leche"}, ("{a} pone calcio y {b}, vitamina D, dos nutrientes que suelen ir juntos en "
                                                    "las leches fortificadas")),
    (_FIBER, {"Bisxantone", "Je Suis La Vie"}, "{a} pone fibra de cereales y plantas, y {b}, fibra soluble de acacia y achicoria"),
    (_GREEN, _FRUITS, "{a} pone clorofila, y {b}, licopeno y betacaroteno: tres pigmentos vegetales distintos"),
    ({"Cardio Slim"}, _FRUITS, "{a} pone las antocianinas de la jamaica, y {b}, xantonas y catequinas"),
    ({"Power Milk", "Rica Leche"}, {"Memory Kids"}, "{a} pone proteína y {b}, vitaminas y minerales"),
    ({"Power Milk"}, {"Super Leche"}, "{a} pone proteína y {b}, fibra de cereales con vitaminas y minerales"),
    ({"Power Milk"}, _FRUITS, "{a} pone proteína y {b}, vitamina C, xantonas y catequinas"),
    ({"Breathe Strong"}, _GREEN, "{a} pone la miel y {b}, la menta y la yerbabuena"),
    ({"Memory Kids"}, _FRUITS, "{a} pone vitaminas del complejo B y minerales, y {b}, xantonas y catequinas"),
    ({"Colon Light"}, _FRUITS, "{a} pone senósidos y picolinato de cromo, y {b}, xantonas y catequinas"),
    (_GREEN, {"Memory Kids"}, "{a} pone clorofila y {b}, vitaminas y minerales"),
    ({"Colon Light"}, _FIBER, "{a} pone senósidos y picolinato de cromo, y {b}, fibra"),
)


def _join(items: list) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} y {items[-1]}"


def _combo_names(key: str) -> list:
    """[(nombre canónico, nombre para el cliente)] de cada producto del combo."""
    return [(max((n for n in PRODUCT_SUMMARY if _normalize(n) in _normalize(p)), key=len), product_label(p))
            for p in COMBO_PRODUCTS[key]]


def combo_ingredients(key: str) -> str:
    """Qué ingredientes pone cada producto del combo."""
    return "; ".join(f"{label} aporta {PRODUCT_SUMMARY[name]}" for name, label in _combo_names(key) if name != "Energy Gel") + "."


def combo_synergy(key: str) -> str:
    """Cómo se complementan los ingredientes de un combo (máximo tres puntos)."""
    names, points, used = _combo_names(key), [], set()
    for first, second, text in _SYNERGIES:
        a, b = ([label for name, label in names if name in group] for group in (first, second))
        if a and b and len(points) < 3 and not (set(a) | set(b)) <= used:
            points.append(text.format(a=a[0], b=b[0]))
            used |= {a[0], b[0]}
    text = "; ".join(points)
    rest = [f"{label}, con {PRODUCT_SUMMARY[name]}" for name, label in names if label not in used and name != "Energy Gel"]
    if rest:
        text += f". {'Completa' if len(rest) == 1 else 'Completan'} la mezcla {'; '.join(rest)}"
    gel = " Energy Gel va aparte: es de uso externo y no se ingiere." if "energy gel" in COMBO_PRODUCTS[key] else ""
    return f"{text[0].upper()}{text[1:]}.{gel}"


def combo_routine(key: str) -> str:
    """En qué momento del día va cada producto del combo, según su modo de uso declarado."""
    moments = {}
    for name, label in _combo_names(key):
        if name != "Energy Gel":
            moments.setdefault(PRODUCT_ROUTINE[name][1], []).append(label)
    return "; ".join(f"{_join(labels)}, {moment}" for moment, labels in moments.items()) + "."


# Lo que la persona cuenta que quiere cambiar -> combo que se le puede recomendar y el hábito que acompaña (decisión de la
# marca, revisada con su abogado). Orienta la elección; al cliente se le habla del hábito, nunca de que el combo atienda el dolor.
# tema: (cómo lo dice la persona, clave del combo, "se recomienda para...", hábitos para empezar)
GOALS = {
    "energía": (r"cansad\w*|cansancio|agotad\w*|agotamiento|fatiga\w*|(sin|no tengo( nada de)?) energia|(poca|falta de|baja de) energia|sin pilas|desganad\w*",
                "vitality upgrade system",
                "quienes quieren una rutina de mañana constante: levantarse a la misma hora, desayunar completo y moverse",
                "acostarse y levantarse a la misma hora, desayunar con proteína y caminar 10 minutos"),
    "peso": (r"sobrepeso|obesidad|(bajar|perder|subid\w+|subi|control\w*) (de |el |mi )?peso|kilos de mas|adelgazar|metabolismo",
             "protocolo sobrepeso", "quienes quieren cambiar su forma de comer y moverse más todos los días",
             "servir medio plato de verdura, comer a sus horas y caminar después de comer"),
    "digestión": (r"digestion|digestiv\w+|estren\w+|inflamad\w* (del?|el) (estomago|vientre|panza)|pesadez|gases|agruras|colitis|gastritis",
                  "protocolo fluidez digestiva", "quienes quieren sumar más fibra y más agua a su día y comer sin prisa",
                  "sumar verdura en dos comidas, tomar agua durante el día y masticar despacio"),
    "articulaciones": (r"articulaci\w+|rodillas?|artritis|artrosis|dolor\w* (de|en) (huesos|manos|cadera|espalda)",
                       "protocolo reconstrucción articular",
                       "quienes quieren moverse todos los días, a su ritmo, y llevar una alimentación más completa",
                       "caminar a su ritmo, estirarse 5 minutos por la mañana y sumar proteína en cada comida"),
    "azúcar": (r"diabet\w*|glucosa|azucar (alta|en la sangre|elevada)|(dejar|bajarle a|bajar) (el |la |al )?azucar",
               "protocolo control glucémico", "quienes quieren bajarle al azúcar y al refresco y comer a sus horas",
               "cambiar el refresco por agua, no saltarse comidas y caminar después de comer"),
    "descanso": (r"insomnio|no (puedo|logro) dormir|duermo (mal|poco)|dormir (mal|mejor)|desvel\w+|estres\w*|ansiedad|nervios\w*",
                 "protocolo estabilización neuro-emocional",
                 "quienes quieren formar una rutina de noche tranquila y darse pausas durante el día",
                 "cenar ligero, dejar las pantallas una hora antes de acostarse y respirar profundo 5 minutos"),
}
_GOALS = {name: re.compile(rf"\b({goal[0]})\b") for name, goal in GOALS.items()}
# Aquí no se sugiere nada sin que antes lo vea un médico.
_DELICATE = re.compile(
    r"\b(cancer|tumor\w*|quimio\w*|radioterapia|embaraz\w+|lactan\w+|amamant\w+|infarto|embolia|dialisis|insuficiencia|"
    r"convuls\w+|epilep\w+|suicid\w+|matarme|quitarme la vida|morirme|desmay\w+|dolor (en el|de) pecho|no puedo respirar|"
    r"sangr(e|ado) (en|al)|mi (hij[oa]|bebe|nin[oa]))\b")


def combo_recommended(key: str) -> str:
    """Para quién se recomienda el combo, como hábito."""
    for _, combo, habit, _tips in GOALS.values():
        if combo_code(combo) == combo_code(key):
            return f"Se recomienda para {habit}."
    habits = list(dict.fromkeys(PRODUCT_RECOMMENDED[name] for name, _ in _combo_names(key) if name != "Energy Gel"))
    return f"Se recomienda para {'; y para '.join(habits[:2])}."


# Enfermedades fuertes: TEO no recomienda nada y ofrece atención personal con Belén (serious_care.py).
_SERIOUS = re.compile(
    r"\b(cancer|tumor(es)?|leucemia|linfoma|metastasis|quimio\w*|radioterapia|dialisis|hemodialisis|cirrosis|vih|sida|lupus|"
    r"insuficiencia (renal|cardiaca|hepatica|respiratoria)|esclerosis|parkinson|alzheimer|epilepsia|infarto|embolia|"
    r"derrame cerebral|trasplante|transplante)\b")
_URGENT = re.compile(
    r"\b(suicid\w+|matarme|quitarme la vida|quiero morirme|dolor (en el|de) pecho|no (puedo|puede) respirar|"
    r"(me|le) esta dando|esta convulsionando|se desmayo|me desmaye|sangr(o|a|ando) mucho)\b")


_ZODIAC = re.compile(r"\b(signo|horoscopo|zodiac\w*|(soy|es) cancer)\b")
_ILLNESS_NAMES = {"cancer": "cáncer", "metastasis": "metástasis", "dialisis": "diálisis", "hemodialisis": "hemodiálisis", "vih": "VIH",
            "sida": "sida", "insuficiencia cardiaca": "insuficiencia cardíaca", "insuficiencia hepatica": "insuficiencia hepática"}


def serious_illness(text: str) -> str:
    """Enfermedad fuerte que menciona el mensaje, como se le nombra a Belén, o ""."""
    plain = _normalize(text or "")
    hits = [] if _ZODIAC.search(plain) else _hits(_SERIOUS, plain)
    return ", ".join(dict.fromkeys(_ILLNESS_NAMES.get(h, h) for h in hits))


def urgent_note(user_text: str) -> str:
    """Nota de sistema ante una posible urgencia (911), o ""."""
    if not _hits(_URGENT, _normalize(user_text or "")):
        return ""
    return ("POSIBLE URGENCIA: si le está pasando ahora, dile en pocas palabras que llame al 911 o vaya a urgencias ya y que no se quede "
            "sola la persona. Si habla de quitarse la vida, escúchala con calidez y dale también la Línea de la Vida, 800 911 2000. No "
            "la mandes con Belén ni menciones productos.")


def goal_note(user_text: str) -> str:
    """Nota de sistema cuando la persona cuenta qué le preocupa: qué combo se le puede recomendar y con qué hábito."""
    plain = _normalize(user_text or "")
    found = [name for name, pattern in _GOALS.items() if _hits(pattern, plain)]
    if not found:
        return ""
    if _DELICATE.search(plain):
        return ("CASO DELICADO: por lo que contó, no recomiendes productos ni combos. Escúchala, oriéntala a su médico (o a urgencias "
                "si es grave) y aplica el escalamiento que corresponda.")
    options = " ".join(
        f"Tema {name}: {client_name(GOALS[name][1])}, con {combo_contents(GOALS[name][1])}. Se recomienda para {GOALS[name][2]}. "
        f"Hábitos para empezar: {GOALS[name][3]}." for name in found[:2])
    return (f"LO QUE LE PREOCUPA: {options} Primero valida lo que siente en una frase y contesta lo que preguntó. Si busca una opción, "
            "haz antes las preguntas de seguridad que falten y recomiéndale ese combo diciendo \"se recomienda para\" con ese "
            "hábito, qué contiene y uno o dos hábitos para empezar hoy. Si solo quiere platicar, no ofrezcas nada. El combo acompaña "
            "el cambio de hábitos: no digas que sirve para lo que contó, que lo alivia ni que lo mejora, y no nombres su malestar en "
            "la misma frase que el combo. Si tiene un diagnóstico o toma medicamentos, dile que consulte a su médico con la lista de "
            "ingredientes antes de comprar, y que no cambie su tratamiento.")


def combo_explained(key: str) -> str:
    return (f"{combo_recommended(key)} Ingredientes: {combo_ingredients(key)} Sinergia: {combo_synergy(key)} Momentos del día: {combo_routine(key)}")


# Al cliente: respuesta corta. El detalle va en la ficha técnica en imagen que el sistema manda después (product_sheets.py).
ANSWER_FORMAT = ("RESPUESTA MUY CORTA (tres o cuatro frases breves, unas 45 palabras en total, sin listas ni rodeos): 1) por qué se lo sugieres, enlazado con lo que te contó o preguntó, con "
                 "\"se recomienda para\" y el hábito de su ficha; 2) el propósito: qué busca acompañar en su día y sus dos o tres "
                 "nutrientes clave por su nombre, sin decir que le va a ayudar, que sirve para algo ni prometer resultados; 3) avisa que "
                 "enseguida le llega su ficha técnica (no lo repitas si ya se la mandaste en esta plática y no la vuelve a pedir); 4) una pregunta corta. NO escribas la lista de ingredientes, la sinergia, el modo de "
                 "uso ni las advertencias: van en la ficha técnica en imagen que el sistema manda sola justo después de tu mensaje. Si pide "
                 "un dato puntual (precio, cómo se toma, alergias), contéstalo. Nombra a los nutrientes por su nombre, nunca con palabras "
                 "comunes (\"xantonas\", no \"frutas\"). No uses la palabra \"beneficios\".")
# Al equipo (Alma) no le llega la imagen: la explicación va completa en el texto.
FULL_FORMAT = ("Estructura: 1) una línea que empiece con \"Se recomienda para\" y el hábito que la persona quiere formar (el de la "
                 "ficha), nunca \"sirve para\", y cómo encaja en su día; 2) sus ingredientes clave, qué papel cumple cada uno "
                 "y su sinergia (en un combo, primero la lógica de cada producto y después por qué se juntan: ingredientes y "
                 "momentos del día que se complementan, nunca un efecto superior); 3) una aclaración breve: no sustituye tu "
                 "alimentación ni la consulta médica; 4) una pregunta corta y útil sobre lo que busca. No uses la palabra "
                 "\"beneficios\" ni prometas resultados. Si un dato no está en la ficha, dilo y remite a la etiqueta oficial.")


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
            f"Pide {client_name(k)}, que contiene {combo_contents(k)}. {combo_explained(k)}" for k in renamed)
            + " Lo pidió con el nombre anterior: dile primero, en una frase corta, \"ese combo ahora se llama\" y el nombre "
            "nuevo, y atiéndelo igual (precio, cotización o información). No repitas el nombre anterior ni lo relaciones con "
            "una enfermedad, un síntoma, un órgano o un efecto. Si pregunta para qué "
            "sirve, explícalo por sus ingredientes y su sinergia. " + ANSWER_FORMAT)
    key = resolve_combo(user_text) or ("combo detox" if re.search(r"\b(el|un|del) detox\b", _normalize(user_text or "")) else None)
    if not key:
        return ""
    # "Full crew", "all access"... también se dicen en una plática normal.
    named = re.search(r"\b(combos?|protocolos?|biological code)\b", _normalize(user_text))
    refers = "se refiere a" if named else "si habla de un producto y no usa la expresión en general, se refiere a"
    return (f"COMBO MENCIONADO: {refers} {client_name(key)}, que contiene {combo_contents(key)}. {combo_explained(key)} Llámalo así; no "
            "repitas otro nombre ni lo relaciones con una enfermedad, un síntoma, un órgano o un efecto. Si pregunta para "
            "qué sirve, explícalo por sus ingredientes y su sinergia, no por beneficios del combo. " + ANSWER_FORMAT)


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
    r"sirv\w+ para|soporte (integrativo|oncologico|inmune|hormonal)|de raiz)\b")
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
_AIMED = re.compile(r"\b(para|contra|es bueno|son buenos|quita|calma)\b")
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
            # Validar lo que la persona contó, en su propia frase, no es atribuirle un uso al producto.
            if not here and not _PUSH.search(body) and not _AIMED.search(body):
                continue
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
        "describe los productos solo por lo que contienen, qué es cada ingrediente, cómo se complementan entre sí, su presentación y su modo de uso, como complemento de la "
        "alimentación, y para quién se recomiendan (\"se recomienda para quienes quieren...\" y un hábito, nunca \"sirve para\"); no los relaciones con enfermedades, síntomas, órganos ni efectos en el cuerpo, ni siquiera como "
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
