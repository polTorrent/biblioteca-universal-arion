from __future__ import annotations

import re
from .base import DetectorPlugin, CalcDetectat


class DetectorRus(DetectorPlugin):
    @property
    def llengua(self) -> str:
        return "rus"

    def detectar(self, text: str) -> list[CalcDetectat]:
        if not text:
            return []

        calcs: list[CalcDetectat] = []

        # Article absent (el rus no té articles; els traductors sovint els ometen)
        sense_article = re.finditer(
            r'\b(Home|Dona|Nen|Nena|Noia|Noi|Gat|Gos|Llibre|Taula|Cadira|Cotxe|Casa)'
            r'\s+(va|és|té|fa|estava|anava|tenia|feia|vol|pot|ha)\b',
            text,
        )
        for match in sense_article:
            calcs.append(CalcDetectat(
                tipus="article_absent",
                text_original=match.group(),
                posicio=(match.start(), match.end()),
                explicacio="Possible falta d'article (calc del rus)",
                suggeriment="Afegir article definit o indefinit",
                severitat=5.0,
                llengua_origen=self.llengua,
            ))

        # Nota (2026-10-28): s'han retirat dos detectors d'aquest plugin.
        #
        # 1) «Doble negació» (`(ningú|res|mai|cap|enlloc) no`): la concordança negativa
        #    és obligatòria en català («Ningú no ha vingut», «Res no és veritat»). Marcava
        #    com a calc del rus la norma catalana.
        #
        # 2) «Diminutius excessius»: el patró `\w+(et|eta|ó|ona|í|ina|ell|ella)` seguit
        #    d'una altra paraula amb el mateix final en un marge de 80 caràcters no
        #    detectava diminutius, detectava qualsevol parella de paraules catalanes
        #    acabades en aquestes lletres («pavelló … hospital»). A «Sala núm. 6» hi
        #    produïa 131 marques sobre prosa perfectament normal, que amb els caps de
        #    puntuació deixaven la fluïdesa clavada a 4,5. Un detector de diminutius per
        #    sufix no es pot fer fiable sense lèxic; val més no tenir-ne que tenir-ne un
        #    que assenyala text legítim.

        return calcs
