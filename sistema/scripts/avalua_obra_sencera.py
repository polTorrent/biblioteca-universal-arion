#!/usr/bin/env python3
"""Avaluació dimensional d'una obra SENCERA (subscripció Claude, cost €0).

Per què existeix: el pipeline V2 avalua per chunks i, quan s'ha de validar una obra
acabada, cal la nota global del text complet. Fer-ho amb `ContextAvaluacio` sense
cura dona falsos positius, perquè `AvaluadorDimensional` retalla l'original amb
`text_original[:max_chars]` (avaluador_dimensional.py:169 i :320). Si la llengua
original fa servir més caràcters que el català (anglès, rus transliterat…), el final
de l'original desapareix i l'avaluador el llegeix com a text afegit o al·lucinat
(pot donar fidelitat 0,0 sobre una traducció íntegra).

Aquesta eina:
  - fixa `max_chars` a `max(len(original), len(traducció)) + 1000`, de manera que cap
    dels dos textos no es retalla;
  - tria la llengua de la font de `metadata.yml` (`llengua_intermedia` si l'obra es va
    traduir des d'una traducció intermediària en domini públic, sinó
    `llengua_original`).

Ús:
    PATH="$HOME/.nvm/versions/node/v24.13.0/bin:$PATH" \\
    /usr/bin/python3 sistema/scripts/avalua_obra_sencera.py /ABS/OBRA [model]

Cal `/usr/bin/python3` (3.12, on viu `anthropic`) i el CLI `claude` al PATH.
Imprimeix un JSON amb la puntuació global, les tres dimensions, els problemes
detectats i les instruccions de refinament.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TRAD = ROOT / "sistema" / "traduccio"
SIST = ROOT / "sistema"
for _p in (str(TRAD), str(SIST), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("CLAUDECODE", "1")

import yaml  # noqa: E402

from agents.base_agent import AgentConfig  # noqa: E402
from agents.v2.avaluador_dimensional import AvaluadorDimensional  # noqa: E402
from agents.v2.models import ContextAvaluacio  # noqa: E402


def _llengua_font(meta: dict) -> str:
    obra = meta.get("obra") if isinstance(meta.get("obra"), dict) else meta
    return (
        obra.get("llengua_intermedia")
        or obra.get("llengua_original")
        or obra.get("llengua")
        or "llatí"
    )


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2

    obra = Path(argv[1]).resolve()
    model = argv[2] if len(argv) > 2 else "opus"

    original_path = obra / "original.md"
    traduccio_path = obra / "traduccio.md"
    if not original_path.exists() or not traduccio_path.exists():
        print(f"Falten original.md o traduccio.md a {obra}")
        return 2

    original = original_path.read_text(encoding="utf-8")
    traduccio = traduccio_path.read_text(encoding="utf-8")

    meta: dict = {}
    meta_path = obra / "metadata.yml"
    if meta_path.exists():
        meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
    obra_meta = meta.get("obra") if isinstance(meta.get("obra"), dict) else meta
    obra_meta = obra_meta or {}

    llengua = _llengua_font(meta)
    autor = obra_meta.get("autor") or obra_meta.get("author")
    titol = obra_meta.get("titol") or obra_meta.get("title")
    genere = obra_meta.get("genere") or meta.get("genere") or "narrativa"

    max_chars = max(len(original), len(traduccio)) + 1000
    print(f"[avaluacio] obra={obra.name} autor={autor} genere={genere} llengua={llengua}")
    print(f"[avaluacio] original={len(original)} car / traduccio={len(traduccio)} car")
    print(f"[avaluacio] max_chars={max_chars} (cap text no es retalla)")
    print(f"[avaluacio] model subscripcio: {model}", flush=True)

    ctx = ContextAvaluacio(
        text_original=original,
        text_traduit=traduccio,
        llengua_origen=llengua,
        autor=autor,
        obra=titol,
        genere=genere,
        max_chars=max_chars,
    )

    avaluador = AvaluadorDimensional(AgentConfig(model=model), None, None)
    res = avaluador.avaluar(ctx, iteracio=1)

    sortida = {
        "obra": str(obra),
        "puntuacio_global": res.puntuacio_global,
        "aprovat": res.aprovat,
        "puntuacions": {
            "fidelitat": res.puntuacio_fidelitat,
            "veu_autor": res.puntuacio_veu_autor,
            "fluidesa": res.puntuacio_fluidesa,
        },
        "prioritats": [res.prioritat_1, res.prioritat_2, res.prioritat_3],
        "instruccions_refinament": res.instruccions_refinament,
        "detall": {},
    }
    for nom in ("avaluacio_fidelitat", "avaluacio_veu_autor", "avaluacio_fluidesa"):
        detall = getattr(res, nom, None)
        if detall is not None:
            sortida["detall"][nom] = detall.model_dump(mode="json")

    print("\n=== RESULTAT ===")
    print(sortida["puntuacions"], flush=True)
    print(json.dumps(sortida, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
