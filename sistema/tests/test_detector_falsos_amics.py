#!/usr/bin/env python3
"""Tests del detector de calcs: els falsos amics han de ser de la llengua d'origen.

Regressió: `_detectar_falsos_amics` recorria TOTES les llengües («per si de cas»)
i marcava paraules catalanes correctes com a calcs en obres traduïdes d'una altra
llengua (p. ex. «demanar», fals amic del francès, en una obra grega).
"""
import os
import sys
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE)

from utils.detector_calcs import TipusCalc, detectar_calcs  # noqa: E402


def falsos_amics(text: str, llengua: str) -> list[str]:
    res = detectar_calcs(text, llengua)
    return [c.text_original for c in res.calcs if c.tipus == TipusCalc.FALS_AMIC]


class TestFalsosAmicsPerLlengua(unittest.TestCase):
    def test_grec_no_hereta_el_diccionari_frances(self):
        # «demanar» és un fals amic del francès; en una obra grega no és cap calc.
        self.assertEqual(falsos_amics("Va demanar consell a l'oracle.", "grec"), [])

    def test_frances_si_que_marca_el_seu_fals_amic(self):
        self.assertEqual(
            falsos_amics("Va demanar consell al seu mestre.", "francès"),
            ["demanar"],
        )

    def test_rus_conserva_els_seus_falsos_amics(self):
        self.assertIn("conductor", falsos_amics("El conductor del tren.", "rus"))

    def test_llengua_sense_diccionari_no_marca_res(self):
        self.assertEqual(falsos_amics("El conductor del tren i el magazín.", "grec"), [])

    def test_normalitzacio_d_accents_i_majuscules(self):
        # «Frances» i «francès» han de donar el mateix resultat.
        self.assertEqual(
            falsos_amics("Va demanar consell.", "Frances"),
            falsos_amics("Va demanar consell.", "francès"),
        )

    def test_el_nom_de_la_llengua_arriba_a_l_explicacio(self):
        res = detectar_calcs("Va demanar consell.", "francès")
        calc = next(c for c in res.calcs if c.tipus == TipusCalc.FALS_AMIC)
        self.assertIn("francès", calc.explicacio)


if __name__ == "__main__":
    unittest.main(verbosity=2)
