#!/usr/bin/env python3
"""Regressió del detector de calcs: ni falsos positius sobre català normatiu, ni
puntuació independent de la longitud del text.

Tres defectes detectats el 2026-10-28 auditant les obres bloquejades per `.needs_fix`
(«Sala núm. 6» 3,9 de fluïdesa, Horaci 3,7, Lucreci 3,8, Andria 3,2):

1. El patró general de «negació doble» (`no … ni`) i el del plugin de rus
   (`ningú|res|mai|cap|enlloc … no`) marcaven com a calc del llatí/grec/rus la
   concordança negativa, que en català és OBLIGATÒRIA («Ningú no ha vingut»).
2. La llista de «connectors llatinitzants» incloïa «Així doncs», «Certament», «En
   veritat», «Per consegüent» i «No obstant això», tots normatius — i el propi
   `ALTERNATIVES_NATURALS` del detector proposa «així doncs» com a alternativa natural.
3. El detector de diminutius del rus (`\\w+(et|eta|ó|ona|í|ina|ell|ella)` + 80
   caràcters + el mateix final) no detectava diminutius: marcava parelles de paraules
   normals («pavelló … hospital»). A «Sala núm. 6» produïa 131 marques.

A més, els caps de puntuació eren per NOMBRE ABSOLUT de calcs («≥10 → 4,5»), de manera
que qualsevol obra sencera quedava clavada a 4,5 amb independència de la densitat
(0,05 calcs per 100 paraules rebien la mateixa nota que un text farcit). Mateix defecte
que tenia la puntuació de LanguageTool, corregit el mateix dia.
"""
import os
import sys
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE)

from utils.detector_calcs import TipusCalc, detectar_calcs  # noqa: E402


def tipus(text: str, llengua: str) -> list[str]:
    return [c.tipus.value for c in detectar_calcs(text, llengua).calcs]


class TestNoMarcaCatalaNormatiu(unittest.TestCase):
    def test_concordanca_negativa_es_la_norma(self):
        # «no … ni» i «ningú no» són correctes i obligatoris en català.
        for text, llengua in [
            ("No vull ni aigua ni pa.", "llatí"),
            ("No vull ni aigua ni pa.", "rus"),
            ("Ningú no ha vingut aquest matí.", "rus"),
            ("Res no és veritat en aquest món.", "llatí"),
            ("No ho ha dit mai a ningú.", "grec"),
        ]:
            with self.subTest(text=text, llengua=llengua):
                self.assertNotIn("negacio_doble", tipus(text, llengua))

    def test_connectors_catalans_normatius(self):
        for text in [
            "Així doncs, tot va anar bé.",
            "Certament, no era la primera vegada.",
            "En veritat, ningú no ho sabia.",
            "No obstant això, el poble va resistir.",
            "Per consegüent, calgué tornar a començar.",
        ]:
            with self.subTest(text=text):
                self.assertNotIn("connector_llati", tipus(text, "llatí"))

    def test_relatiu_llatinitzant_encara_es_marca(self):
        # Aquest sí que és un calc real: no s'ha de perdre.
        self.assertIn("connector_llati", tipus("Ho va fer tard, el qual cosa sobra.", "llatí"))

    def test_prosa_russa_amb_paraules_en_o_et_no_es_calc(self):
        # El vell patró de diminutius marcava això mateix (131 vegades a «Sala núm. 6»).
        text = (
            "El pavelló mira cap a l'hospital; per darrere dona a un jardí "
            "estret que mena al pavelló. El pavelló mateix, tenen aquell aspecte "
            "tan peculiar, de desolació; el sostre és vermell i és baixet."
        )
        marcats = tipus(text, "rus")
        self.assertNotIn("calc_sintactic", marcats)


class TestPuntuacioEscaladaPerLongitud(unittest.TestCase):
    @staticmethod
    def _text(paraules: int, calcs: int) -> str:
        """Prosa catalana neutra amb EXACTAMENT `paraules` paraules i `calcs` calcs reals.

        «Ho féu així, el qual cosa sobra» = 6 paraules i un calc (`el qual cosa`).
        """
        calc = "Ho féu així, el qual cosa sobra."
        paraules_calc = len(calc.split())
        assert paraules >= calcs * paraules_calc, "no hi caben tants calcs"
        farciment = ["El", "riu", "baixa", "tranquil", "pel", "congost", "i", "els", "oms", "fan", "ombra."]
        paraules_restants = paraules - calcs * paraules_calc
        trossos = []
        for i in range(calcs):
            trossos.append(calc)
            # Reparteix el farciment entre els calcs perquè la densitat sigui uniforme.
            n = paraules_restants // calcs + (1 if i < paraules_restants % calcs else 0)
            farcit = (farciment * (n // len(farciment) + 1))[:n]
            trossos.append(" ".join(farcit))
        return " ".join(trossos)

    def test_text_curt_amb_molts_calcs_es_penalitza(self):
        # 200 paraules amb 10 calcs: la calibració antiga (nivell de chunk) es conserva.
        text = self._text(200, 10)
        self.assertEqual(len(text.split()), 200)
        res = detectar_calcs(text, "llatí")
        self.assertLessEqual(res.puntuacio_fluidesa, 4.5)

    def test_mateixa_densitat_en_text_llarg_dona_el_mateix_senyal(self):
        # Abans: qualsevol obra >10 calcs quedava a 4,5 encara que la densitat fos ínfima.
        curt = detectar_calcs(self._text(200, 10), "llatí")
        llarg = detectar_calcs(self._text(20000, 10), "llatí")
        self.assertGreater(llarg.puntuacio_fluidesa, curt.puntuacio_fluidesa)
        self.assertGreaterEqual(llarg.puntuacio_fluidesa, 8.0)

    def test_text_ple_de_calcs_segueix_suspes(self):
        # La densitat sí que mana: 1 calc cada ~10 paraules ha de suspendre.
        res = detectar_calcs(self._text(2000, 200), "llatí")
        self.assertLess(res.puntuacio_fluidesa, 5.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
