"""Lo que TEO dice, manda y muestra de productos y combos cumple las reglas de suplementos alimenticios.

Sin red ni tokens: BD temporal y modelo simulado. No sustituye la revisión de un responsable sanitario.
"""
import asyncio
import inspect
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import access_control
import calendar_image
import compliance
import main
import package_training
import pricing
import product_intent
import shipping
import storage
from product_details import PRODUCT_DETAIL_FILES, PRODUCT_SUMMARY, find_product_detail
from product_images import _normalize
from product_videos import VIDEO_LIBRARY, find_videos

CLIENTE = "5215597773311"
NOMBRES_ANTERIORES = list(shipping.COMBO_PRODUCTS)

NO_CUMPLE = (
    "Bisxantone ayuda con la inflamación crónica.",
    "Te recomiendo el Combo C-25 para tu migraña.",
    "Sweet Free es ideal para la diabetes, siempre junto con tu médico.",
    "Fiber Tabs desintoxica y elimina las toxinas del cuerpo.",
    "Omega Plus te baja el colesterol.",
    "Control Fast quema la grasa y acelera tu metabolismo.",
    "Energy Max te da mucha energía todo el día.",
    "Memory Kids mejora la memoria y la concentración.",
    "Fiber Balance es un polvo con fibra. Alivia el estreñimiento.",
    "Para tu gastritis, Fiber Tabs te va a gustar.",
    "Hecen Mangosteen es un soporte oncológico.",
    "Este suplemento no solo nutre, también previene enfermedades.",
    "No es un medicamento, pero Je Suis La Vie regenera tus células.",
    "Bisxantone puede ser un complemento de tu tratamiento para la artritis.",
    "El Combo C-34 te ayuda a aumentar tu masa muscular.",
    "Cardio Slim cuida tu corazón de forma natural.",
    "Con el Combo C-39 vas a cuidar tus ojos.",
    "Bisxantone es excelente para dormir mejor.",
    "Je Suis La Vie retrasa el envejecimiento.",
)
CUMPLE = (
    "Fiber Balance aporta fibra de trigo, cebada y psyllium para complementar tu consumo diario de fibra.",
    "Control One son cápsulas con fibra, vitamina C y cromo: 2 al día, antes del desayuno.",
    "Los productos I'AM no son medicamentos y no curan, tratan ni previenen enfermedades.",
    "Si tienes diabetes, consulta a tu médico antes de tomar Sweet Free.",
    "¿Tienes alguna alergia, tomas medicamentos o tienes presión alta? Lo pregunto antes de sugerirte un combo.",
    "El estreñimiento suele mejorar con más agua, fibra y caminar. Si dura más de dos semanas, ve con tu médico.",
    "Colon Light contiene hoja sen, planta de efecto laxante: no la uses de forma prolongada.",
    "Tu Biological Code cuesta $1,720 MXN. ¿Te cotizo el envío?",
    "Se trata de un suplemento alimenticio en polvo.",
    "Energy Gel es de uso externo: masajes, golpes y quemaduras. Nunca se ingiere.",
    "Magic Gel es un gel cosmético para cuidar tu piel.",
    "No puedo decirte que Sweet Free sirva para la diabetes; es un suplemento alimenticio.",
    "Para tu rutina de hoy: camina 20 minutos, eso mejora tu ánimo. Y toma tu Omega Plus con el desayuno.",
    "Suspende Fiber Tabs y ve a urgencias si el dolor es fuerte.",
)


def run(coro):
    return asyncio.run(coro)


def respuesta(texto):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=texto, tool_calls=None))])


class Detector(unittest.TestCase):
    def test_detecta_lo_que_no_cumple(self):
        for texto in NO_CUMPLE:
            with self.subTest(texto):
                self.assertTrue(compliance.violations(texto))

    def test_deja_pasar_lo_que_cumple(self):
        for texto in CUMPLE:
            with self.subTest(texto):
                self.assertEqual(compliance.violations(texto), [])

    def test_quitar_frases_conserva_lo_demas(self):
        texto = ("Fiber Balance cuesta $569 MXN. Alivia el estreñimiento y desintoxica.\n"
                 "Se toma 1 cucharada en un vaso con agua. Video: https://youtu.be/abc")
        limpio = compliance.strip(texto)
        self.assertEqual(compliance.violations(limpio), [])
        self.assertEqual(limpio.count("\n"), 1)
        for dato in ("Fiber Balance cuesta $569 MXN.", "1 cucharada", "https://youtu.be/abc"):
            self.assertIn(dato, limpio)

    def test_si_no_queda_nada_responde_algo_seguro(self):
        for texto in NO_CUMPLE:
            self.assertEqual(compliance.violations(compliance.strip(texto)), [], texto)
        self.assertEqual(compliance.strip(NO_CUMPLE[0]), compliance.SAFE_REPLY)


class NombresDeCombos(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def test_codigo_y_nombre_anterior_dan_lo_mismo(self):
        self.assertEqual(sorted(k for ks in shipping.COMBO_CODES.values() for k in ks), sorted(shipping.COMBO_PRODUCTS))
        for clave in shipping.COMBO_PRODUCTS:
            nuevo = compliance.client_name(clave)
            with self.subTest(clave):
                # El desglose puede venir en otro orden: algunos combos tienen la misma composición.
                (total, detalle), (total_antes, antes) = map(pricing.quote_public_price, (nuevo, clave))
                self.assertEqual((total, sorted(detalle)), (total_antes, sorted(antes)))
                self.assertEqual(pricing.quote_distributor_price(nuevo, 45)[:2], pricing.quote_distributor_price(clave, 45)[:2])
                self.assertEqual(shipping.estimate_weight_breakdown(nuevo)[1], shipping.estimate_weight_breakdown(clave)[1])
                self.assertEqual(shipping.estimate_box_dimensions_from_products(nuevo),
                                 shipping.estimate_box_dimensions_from_products(clave))
                self.assertIsNotNone(package_training.combo_key(nuevo))

    def test_un_producto_suelto_no_es_combo(self):
        for texto in ("Bisxantone", "Sheyck Clorofila Max", "Vitamina C 12", "", None, "Combo C-99"):
            self.assertIsNone(shipping.resolve_combo(texto), texto)

    def test_al_cliente_no_le_llega_un_nombre_anterior(self):
        for clave in NOMBRES_ANTERIORES:
            for forma in (clave, clave.title(), clave.upper()):
                payload = {"to": CLIENTE, "type": "text", "text": {"body": f"Pedido: *{forma}* por $100"}}
                cuerpo = main._scrub_payload(payload)["text"]["body"]
                self.assertEqual(cuerpo, f"Pedido: *{compliance.client_name(clave)}* por $100")

    def test_el_equipo_ve_que_empacar(self):
        payload = {"to": main.LOGISTICS_PHONE_NUMBER, "type": "text", "text": {"body": "Empaca el Combo C-25."}}
        cuerpo = main._scrub_payload(payload)["text"]["body"]
        self.assertIn("Combo Vitamenta (C-25 · Migraña: ", cuerpo)
        self.assertEqual(compliance.for_staff(cuerpo), cuerpo)  # filtrar dos veces no lo cambia
        self.assertIn("Fiber Balance", cuerpo)

    def test_nota_cuando_usan_un_nombre_anterior(self):
        nota = compliance.combo_note("¿cuánto cuesta el combo migrana?")
        self.assertIn("Combo Vitamenta", nota)
        self.assertNotIn("migra", _normalize(nota))
        self.assertEqual(compliance.combo_note("hola"), "")


class NombresPopulares(unittest.TestCase):
    """Nombres con los que eligió el negocio, siempre con "Combo" antes, sin aludir a una enfermedad, un órgano o un efecto."""

    def test_cada_combo_tiene_un_nombre_unico_y_neutro(self):
        self.assertEqual(set(shipping.COMBO_NAMES), set(shipping.COMBO_CODES))
        self.assertEqual(len(shipping.COMBO_ALIASES), len(shipping.COMBO_CODES))
        docs = (ROOT / "docs" / "fichas_tecnicas_combos.md").read_text(encoding="utf-8")
        for code, nombre in shipping.COMBO_NAMES.items():
            clave = shipping.COMBO_CODES[code][0]
            visible = compliance.client_name(clave)
            with self.subTest(nombre):
                for forma in (nombre, nombre.upper(), _normalize(nombre), f"quiero el combo {nombre}", f"Combo {code}"):
                    self.assertEqual(shipping.resolve_combo(forma), clave)
                self.assertEqual(compliance.violations(f"{visible} contiene {compliance.combo_contents(clave)}."), [])
                self.assertTrue(compliance.violations(f"{visible} te ayuda a mejorar tu digestión."))
                # "system" es genérica; el resto del nombre interno puede aludir a salud y no debe repetirse.
                palabras = {p for k in shipping.COMBO_CODES[code] for p in _normalize(k).split()} - {"combo", "protocolo", "system"}
                self.assertFalse(palabras & set(_normalize(nombre).split()))
                self.assertIn(f"**Nombre comercial:** {visible}\n", docs.split(f"## {code} ", 1)[1].split("\n## ", 1)[0])

    def test_clientes_equipo_y_plantillas(self):
        self.assertEqual(compliance.for_client("Vitality Upgrade System y Combo C-07"), "Combo Fresh-System y Combo Miel y Uva")
        equipo = compliance.for_staff("Vitality Upgrade System listo")
        self.assertTrue(equipo.startswith("Combo Fresh-System (C-14 · Vitality Upgrade System: Sheyck Clorofila"), equipo)
        self.assertEqual(compliance.for_staff(equipo), equipo)
        for code, claves in shipping.COMBO_CODES.items():
            if code != "C-06":  # Biological Code va sin desglose
                visible = compliance.client_name(claves[0])
                self.assertTrue(compliance.for_staff(f"Empaca {visible}.").startswith(f"Empaca {visible} ({code} · "), visible)
        self.assertEqual(compliance.for_client("Combo C-99"), "Combo C-99")
        self.assertEqual(compliance.for_client("Combo Reset Digestivo"), "Combo Frutimix")
        for forma in ("chiamaica", "Combo Chia Maica", "chia-maica"):
            self.assertEqual(shipping.resolve_combo(forma), "combo blindaje cardiovascular")

    def test_el_gel_siempre_sale_como_uso_externo(self):
        for key, productos in shipping.COMBO_PRODUCTS.items():
            if "energy gel" in productos:
                self.assertRegex(main.SYSTEM_PROMPT, re.escape(compliance.client_name(key)) + r": [^\n]*Energy Gel \(uso externo\)")

    def test_la_expresion_suelta_no_se_da_por_pedido(self):
        self.assertIn("si habla de un producto", compliance.combo_note("vino el full crew"))
        self.assertNotIn("si habla de un producto", compliance.combo_note("quiero el combo full crew"))
        self.assertIsNone(shipping.resolve_combo("yerbafrutas"))
        self.assertIn('nada de "refresca tu sistema"', main.SYSTEM_PROMPT)


class BiologicalCode(unittest.TestCase):
    """Nombre visible del combo C-06. "combo detox" queda como clave interna y como entrada aceptada."""
    FORMAS = ("Biological Code", "biological code", "BIOLOGICAL  CODE", "quiero el Biological Code", "Combo Biological Code",
              "Combo Detox", "combo detox", "Combo C-06", "Biological Code (regalo de inscripción)")

    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def test_todas_las_formas_cotizan_igual(self):
        for forma in self.FORMAS:
            with self.subTest(forma):
                self.assertEqual(shipping.resolve_combo(forma), "combo detox")
                self.assertEqual(pricing.quote_public_price(forma), pricing.quote_public_price("combo detox"))
                self.assertEqual(pricing.quote_distributor_price(forma, 30), pricing.quote_distributor_price("combo detox", 30))
                self.assertEqual(shipping.billable_weight_kg(1, forma), shipping.billable_weight_kg(1, "combo detox"))
                self.assertEqual(compliance.display_name(forma), "Combo Biological Code")
        self.assertEqual(pricing.quote_public_price("Biological Code")[0], 1720)
        self.assertEqual(shipping.COMBO_PRODUCTS["combo detox"], ["sheyck clorofila", "colon light", "fiber tabs", "bisxantone pet"])

    def test_precio_especial_y_descuentos(self):
        total, desglose = pricing.quote_public_price("Biological Code")
        self.assertEqual(total, sum(precio for _, precio in desglose))
        self.assertEqual(pricing.enrollment_offer()["gift_value"], 1720)
        self.assertEqual(pricing.discounted_amount("Biological Code", 1720, 45), 1386)  # Lista Empresario
        self.assertEqual(pricing.discounted_amount("Biological Code", 1720, 30), 1720)  # la lista suma $1,763
        for pct in range(0, 61, 5):
            self.assertLessEqual(pricing.discounted_amount("Biological Code", 1720, pct), 1720)
        self.assertEqual(pricing.quote_public_price("Bisxantone")[0], 545)
        self.assertEqual(shipping.estimate_weight_breakdown("Biological Code")[0][-1], ("Bisxantone PET de 1 litro", 1.1))

    def test_un_pedido_guardado_con_el_nombre_anterior_sale_con_el_nuevo(self):
        for telefono in (CLIENTE, main.LOGISTICS_PHONE_NUMBER):
            texto = main._scrub_payload({"to": telefono, "type": "text", "text": {"body": "Pedido: *COMBO DETOX* listo"}})
            self.assertEqual(texto["text"]["body"], "Pedido: *Combo Biological Code* listo")
            plantilla = {"to": telefono, "type": "template", "template": {"components": [
                {"parameters": [{"type": "text", "text": "Combo Detox"}]}]}}
            salida = main._scrub_payload(plantilla)["template"]["components"][0]["parameters"][0]["text"]
            self.assertEqual(salida, "Combo Biological Code")
        self.assertEqual(package_training._label("combo detox"), "Combo Biological Code")

    def test_nada_visible_conserva_el_nombre_anterior(self):
        textos = {n: v for n, v in vars(main).items() if isinstance(v, str)}
        textos.update(oferta=main.enrollment_flow.offer_summary(), regalo=pricing.ENROLLMENT_GIFT,
                      nota=compliance.combo_note("¿qué trae el combo detox?"),
                      videos=str(VIDEO_LIBRARY), catalogo=str(calendar_image.catalog_categories()),
                      docs=(ROOT / "docs" / "fichas_tecnicas_combos.md").read_text(encoding="utf-8"))
        for nombre, texto in textos.items():
            self.assertNotRegex(texto, r"(?i)\b(combo|paquete) detox", nombre)
        self.assertIn("- Combo Biological Code: Sheyck Clorofila, Colon Light, Fiber Tabs, Bisxantone PET de 1 litro. $1,720", main.SYSTEM_PROMPT)
        self.assertTrue(find_videos("Biological Code"))

    def test_el_descuento_de_socio_aclara_la_excepcion(self):
        flow = main.enrollment_flow
        aviso = "excepto combos con precio especial"
        for texto in (flow.benefits_line(), flow.offer_summary(), flow.payment_messages(False)[0],
                      flow.payment_messages(True)[0], main.SYSTEM_PROMPT):
            self.assertIn(f"en todo el catálogo I'AM, {aviso}", texto)
        self.assertNotRegex((ROOT / "enrollment_flow.py").read_text(encoding="utf-8"), r"en todo el catálogo")
        self.assertIn(f"Descuento permanente: 30%, {aviso}", (ROOT / "main.py").read_text(encoding="utf-8"))
        # La promesa coincide con lo que se cobra: el socio de 30% paga el precio especial.
        self.assertEqual(pricing.discounted_amount("combo detox", 1720, 30), 1720)

    def test_el_filtro_tambien_lo_vigila(self):
        for texto in ("Biological Code desintoxica tu cuerpo.", "Biological Code es ideal para bajar de peso.",
                      "Para tu colitis, Biological Code te va a gustar."):
            self.assertTrue(compliance.violations(texto), texto)
        self.assertEqual(compliance.violations("Biological Code contiene clorofila, fibras y hoja sen. Cuesta $1,720."), [])

    def test_doble_hoja_sen_queda_pendiente_de_revision(self):
        docs = (ROOT / "docs" / "fichas_tecnicas_combos.md").read_text(encoding="utf-8")
        ficha = docs.split("## C-06", 1)[1].split("\n## ", 1)[0]
        self.assertIn("consulta a un profesional de la salud antes de tomarlos juntos", ficha)
        self.assertRegex(ficha, r"PENDIENTE_VERIFICAR`: revisión sanitaria[^\n]+hoja sen")


class LoQueLeeYMuestraTeo(unittest.TestCase):
    def test_prompt_sin_nombres_anteriores_ni_mapa_de_enfermedades(self):
        prompt = _normalize(main.SYSTEM_PROMPT)
        for clave in NOMBRES_ANTERIORES:
            self.assertNotIn(_normalize(clave), prompt)
        for frase in ("soporte integrativo", "medicina funcional", "instituto michoacano", "resolver de raiz",
                      "potenciar resultados", "bajar de peso)", "quema de grasa"):
            self.assertNotIn(frase, prompt)
        self.assertIn("CUMPLIMIENTO SANITARIO (REGLA MÁXIMA", main.SYSTEM_PROMPT)
        self.assertNotRegex(main.SYSTEM_PROMPT, r"\{[A-Z_]+\}")

    def test_catalogo_del_prompt_completo_y_con_precio(self):
        for claves in shipping.COMBO_CODES.values():
            total = pricing.quote_public_price(claves[0])[0]
            self.assertRegex(main.SYSTEM_PROMPT, re.escape(f"- {compliance.client_name(claves[0])}: ")
                             + r"[^\n]+" + re.escape(f"${total:,}"))

    def test_fichas_y_resumenes(self):
        for producto in PRODUCT_DETAIL_FILES:
            texto = find_product_detail(producto)[1]
            with self.subTest(producto):
                self.assertEqual(compliance.violations(texto), [])
                self.assertRegex(texto, r"(?i)no es un medicamento")
                self.assertIn("Advertencias:", texto)
                self.assertIn("Ingredientes declarados:", texto)
        for nombre, resumen in PRODUCT_SUMMARY.items():
            self.assertEqual(compliance.violations(f"{nombre}: {resumen}."), [])

    def test_infografia_videos_y_curso(self):
        for _, combos in calendar_image.catalog_categories():
            for nombre, contenido in combos:
                self.assertNotIn(_normalize(nombre), {_normalize(k) for k in NOMBRES_ANTERIORES})
                self.assertEqual(compliance.violations(f"{nombre}: {contenido}"), [])
        self.assertGreater(len(calendar_image.render_catalog_infographic()), 10_000)
        for video in VIDEO_LIBRARY:
            self.assertFalse(video["titulo"].startswith("Testimonio"))
        for tema in ("diabetes", "migraña", "anemia", "insomnio"):
            self.assertEqual(find_videos(tema), [], tema)
        for dia, texto in main.SHARE_COURSE_DAYS.items():
            self.assertNotIn("diagn", _normalize(texto), dia)

    def test_notas_de_sistema(self):
        nota = _normalize(product_intent.note("¿para qué sirve Control One? tengo gastritis"))
        self.assertIn("sin atribuirle efectos", nota)
        self.assertIn("medico", nota)
        self.assertNotIn("malestar", _normalize(inspect.getsource(access_control.stage_note)))


class RespuestaAlCliente(unittest.TestCase):
    contador = 10000

    @classmethod
    def setUpClass(cls):
        storage.init_db()

    def setUp(self):
        self.nuevo_cliente()

    def nuevo_cliente(self):
        """Teléfono distinto en cada caso: el historial se restaura de la BD."""
        RespuestaAlCliente.contador += 1
        self.cliente = f"52155977{RespuestaAlCliente.contador:05d}"

    def pedir(self, *salidas, texto="cuéntame de Fiber Balance"):
        modelo = mock.AsyncMock(side_effect=[s if isinstance(s, Exception) else respuesta(s) for s in salidas])
        with mock.patch.object(main, "_create_chat_completion", modelo):
            return run(main.get_ai_response(None, self.cliente, texto)), modelo

    def test_una_respuesta_correcta_no_gasta_otra_llamada(self):
        texto, modelo = self.pedir(CUMPLE[0])
        self.assertEqual(modelo.await_count, 1)
        self.assertTrue(texto.startswith(CUMPLE[0]))
        self.assertIn("no son medicamentos", texto)

    def test_avisa_el_nombre_nuevo_si_usan_el_anterior(self):
        for clave in shipping.COMBO_PRODUCTS:
            self.nuevo_cliente()
            nuevo = compliance.client_name(clave)
            with self.subTest(clave):
                texto, modelo = self.pedir("Con gusto te lo cotizo. ¿Me compartes tu ubicación?", texto=f"Quiero el {clave.title()}")
                self.assertTrue(texto.startswith(f"Ese combo ahora se llama *{nuevo}*.\n\nCon gusto"), texto)
                notas = [m["content"] for m in modelo.await_args.kwargs["messages"] if m["role"] == "system"]
                self.assertTrue(any("COMBO CON NOMBRE NUEVO" in n and nuevo in n for n in notas))

    def test_el_aviso_no_se_duplica_ni_sale_de_mas(self):
        ya = "¡Claro! Ese combo ahora se llama Combo Biological Code y cuesta $1,720."
        self.assertEqual(self.pedir(ya, texto="Quiero el Combo Detox")[0].count("ahora se llama"), 1)
        for pedido in ("Quiero el Combo Biological Code", "quiero el combo mar y menta", "hola"):
            self.nuevo_cliente()
            self.assertNotIn("ahora se llama", self.pedir("Con gusto.", texto=pedido)[0])
        self.nuevo_cliente()
        self.assertIn("*Combo Vitamenta*", self.pedir("Con gusto.", texto="quiero el paquete migrana")[0])
        self.nuevo_cliente()
        self.assertIn("Esos combos ahora se llaman *Combo Biological Code* y *Combo Vitamenta*.",
                      self.pedir("Con gusto.", texto="combo detox y combo migraña")[0])
        self.assertIn("Combo Biological Code", compliance.combo_note("quiero el detox"))

    def test_la_leyenda_no_se_repite_en_cada_mensaje(self):
        self.pedir(CUMPLE[0])
        texto, _ = self.pedir("Fiber Balance cuesta $569 MXN.", texto="¿precio?")
        self.assertEqual(texto, "Fiber Balance cuesta $569 MXN.")

    def test_reescribe_y_guarda_la_version_corregida(self):
        texto, modelo = self.pedir("Fiber Balance cura el estreñimiento y cuesta $569.", "Fiber Balance aporta fibra y cuesta $569.")
        self.assertEqual(modelo.await_count, 2)
        self.assertTrue(texto.startswith("Fiber Balance aporta fibra y cuesta $569."))
        self.assertEqual(main._get_history(self.cliente)[-1]["content"], texto)

    def test_si_la_reescritura_falla_quita_las_frases(self):
        original = "Fiber Balance cuesta $569 MXN y se prepara con agua. Alivia el estreñimiento."
        for segunda in (RuntimeError("sin red"), "Fiber Balance alivia tu colitis.", "Fiber Balance aporta fibra y cuesta $100."):
            self.nuevo_cliente()
            with self.subTest(str(segunda)):
                texto, _ = self.pedir(original, segunda)
                self.assertEqual(compliance.violations(texto), [])
                self.assertNotIn("$100", texto)
        self.assertIn("$569 MXN", texto)

    def test_los_datos_bancarios_nunca_se_reescriben(self):
        original = "Total del Combo Detox: $1,720.\nCLABE: 072180003231876864\nDesintoxica tu cuerpo con Fiber Tabs."
        texto, modelo = self.pedir(original)
        self.assertEqual(modelo.await_count, 1)
        self.assertIn("CLABE: 072180003231876864", texto)
        self.assertNotIn("Desintoxica", texto)

    def test_platica_de_salud_sin_productos_queda_intacta(self):
        original = "Lamento ese dolor de cabeza. Dormir bien alivia muchas molestias; si sigue, ve con tu médico."
        texto, modelo = self.pedir(original, texto="me duele la cabeza")
        self.assertEqual((texto, modelo.await_count), (original, 1))


class RespuestaDeAlma(unittest.TestCase):
    def test_no_se_transmite_una_indicacion_para_una_enfermedad(self):
        with mock.patch.object(main.storage, "answer_clinical_escalation") as guardar:
            aviso = run(main._respond_clinical_case(None, CLIENTE, "Dale Bisxantone para la gastritis."))
        guardar.assert_not_called()
        self.assertIn("Todavía no se la mando", aviso)
        self.assertIn("gastritis", aviso)


if __name__ == "__main__":
    unittest.main()
