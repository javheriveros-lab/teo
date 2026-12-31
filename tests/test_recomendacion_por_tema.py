"""TEO puede elegir un combo según lo que la persona cuenta, siempre por el hábito y nunca como remedio."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("DB_DIR", tempfile.mkdtemp(prefix="teo_test_"))
for _k in ("OPENROUTER_API_KEY", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "WEBHOOK_VERIFY_TOKEN"):
    os.environ.setdefault(_k, "test")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import compliance  # noqa: E402
import main  # noqa: E402
from product_details import (  # noqa: E402
    PRODUCT_DETAIL_FILES,
    PRODUCT_RECOMMENDED,
    ingredients_explained,
    recommended_for,
)
from shipping import COMBO_PRODUCTS  # noqa: E402

CASOS = {
    "Ando muy cansada, ¿qué me das?": "Combo Fresh-System", "quiero bajar de peso": "Combo Top-Club",
    "tengo mala digestión": "Combo Verde-Plus", "me duelen las rodillas": "Combo Calci-Vita",
    "tengo diabetes, ¿qué me recomiendas?": "Combo Maltimenta", "no puedo dormir": "Combo Gojimenta",
}


class PorTema(unittest.TestCase):
    def test_cada_tema_lleva_a_su_combo(self):
        for text, combo in CASOS.items():
            with self.subTest(text):
                note = compliance.goal_note(text)
                self.assertIn(combo, note)
                self.assertIn("Se recomienda para quienes", note)
                self.assertIn("medicamentos", note)

    def test_casos_delicados_no_reciben_combo(self):
        for text in ("tengo cáncer y estoy cansada", "estoy embarazada y no puedo dormir", "mi hijo tiene colitis"):
            with self.subTest(text):
                note = compliance.goal_note(text)
                self.assertIn("CASO DELICADO", note)
                self.assertNotIn("Combo ", note)

    def test_sin_tema_no_hay_nota(self):
        for text in ("hola", "¿cuánto cuesta el envío?", "quiero el Combo Vitafruta", "no tengo diabetes"):
            self.assertEqual(compliance.goal_note(text), "", text)

    def test_el_prompt_lo_permite(self):
        self.assertIn("COMBOS POR TEMA", main.SYSTEM_PROMPT)
        self.assertNotIn("{COMBOS_POR_TEMA}", main.SYSTEM_PROMPT)
        self.assertNotIn("NUNCA recomiendes, sugieras ni elijas", main.SYSTEM_PROMPT)
        for combo in CASOS.values():
            self.assertIn(combo, main.SYSTEM_PROMPT)


class SeRecomiendaPara(unittest.TestCase):
    def test_productos_y_combos_hablan_de_habitos(self):
        self.assertEqual(set(PRODUCT_RECOMMENDED), set(PRODUCT_DETAIL_FILES))
        for name in PRODUCT_RECOMMENDED:
            self.assertIn(recommended_for(name), ingredients_explained(name))
            self.assertEqual(compliance.violations(f"{name}: {recommended_for(name)}"), [], name)
        for key in COMBO_PRODUCTS:
            text = compliance.combo_recommended(key)
            self.assertEqual(compliance.violations(f"{compliance.client_name(key)}: {text}"), [], key)

    def test_filtro(self):
        bien = ("Qué pesado es dormir mal, Ana. Sé que el insomnio cansa.\nTe recomiendo el Combo Gojimenta: se recomienda para "
                "quienes quieren formar una rutina de noche tranquila.")
        self.assertEqual(compliance.violations(bien), [])
        for mal in ("El Combo Gojimenta sirve para dormir mejor.", "El Combo Gojimenta sirve para el insomnio.",
                    "Te recomiendo el Combo Maltimenta para la diabetes.", "Toma Biotic. Es para la gastritis.",
                    "El Combo Gojimenta te quita el estrés.", "Fiber Tabs sirve para acompañar tus comidas.",
                    "Toma Cardio Slim. Te ayuda con las varices."):
            self.assertTrue(compliance.violations(mal), mal)


if __name__ == "__main__":
    unittest.main()
