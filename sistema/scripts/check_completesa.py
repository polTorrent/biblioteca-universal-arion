#!/usr/bin/env python3
"""Auditoria de completesa d'una obra: cap passatge perdut en silenci.

Per què existeix
----------------
El pipeline té dues guardes per als chunks: `detectar_truncament` (un chunk que
acaba a mitja frase) i `VerificadorCompletesa` (una traducció que acaba bé però
ha perdut un passatge a dins). Aquest script serveix per a les obres **ja
publicades** i per a les cachés fetes abans que existissin les guardes.

Fa dues passades:
1. **Determinista** (sense LLM): compara el recompte de paraules de cada capítol
   de l'original amb el del capítol corresponent de la traducció, i assenyala els
   capítols que s'allunyen de la mediana de l'obra. Els canvis de llengua i els
   versos fan que el ratio absolut no serveixi, però dins d'una mateixa obra els
   capítols s'assemblen: un capítol que baixa molt és sospitós.
2. **Amb LLM** (subscripció, cost 0 €): passa el `VerificadorCompletesa` sobre els
   capítols sospitosos (o sobre tots, amb `--tots`) i reporta les omissions
   concretes amb el fragment original que falta.

Ús:
    python3 sistema/scripts/check_completesa.py obres/assaig/tacit/germania
    python3 sistema/scripts/check_completesa.py <obra> --no-llm
    python3 sistema/scripts/check_completesa.py <obra> --tots --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("CLAUDECODE", "1")

_THIS = Path(__file__).resolve()
_SISTEMA = _THIS.parents[1]
_ROOT = _THIS.parents[2]
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_SISTEMA))
sys.path.insert(0, str(_SISTEMA / "traduccio"))

from agents.v2.sanititzacio import detectar_truncament  # noqa: E402
from agents.v2.verificador_completesa import VerificadorCompletesa  # noqa: E402

# Un capítol amb un ratio per sota d'aquesta fracció de la mediana és sospitós.
LLINDAR_RATIO_RELATIU = 0.7


def _dividir_capitols(text: str) -> list[tuple[str, str]]:
    """Divideix un text markdown en (títol, cos) per capçaleres `##`."""
    linies = text.splitlines()
    capitols: list[tuple[str, list[str]]] = []
    actual: tuple[str, list[str]] | None = None
    for linia in linies:
        if re.match(r"^##\s+\S", linia):
            if actual:
                capitols.append(actual)
            actual = (linia.strip(), [])
        elif actual is not None:
            actual[1].append(linia)
    if actual:
        capitols.append(actual)

    # Si no hi ha capçaleres, tot el text és un sol bloc
    if not capitols:
        return [("(sense capçaleres)", text)]
    return [(titol, "\n".join(cos).strip()) for titol, cos in capitols]


def _netejar_traduccio(text: str) -> str:
    """Treu la capçalera i el peu que afegeix `traduir_pipeline.py`."""
    inici = re.search(r"^##\s+\S", text, re.MULTILINE)
    if inici:
        text = text[inici.start():]
    for peu in ("\n---\n\n*Traducció de domini públic", "\n---\n\n*Traducció al català"):
        if peu in text:
            text = text.split(peu)[0]
    return text.strip()


def _paraules(text: str) -> int:
    return len(text.split())


def _etiqueta(titol: str) -> str:
    """Etiqueta d'un capítol: «## XII» → «XII», «## Capítol 3» → «CAPÍTOL3»."""
    text = re.sub(r"^#+\s*", "", titol).strip()
    text = re.sub(r"[^\w\s]", "", text).strip().upper()
    return re.sub(r"\s+", "", text)


def _aparellar(orig_caps: list[tuple[str, str]], trad_caps: list[tuple[str, str]]) -> list[tuple[int, int]]:
    """Aparella capítols per etiqueta (i, si no quadra, per ordre).

    Aparellar per ordre falla quan la traducció no té totes les capçaleres: a
    germania la traducció en té 32 i l'original 36, i aleshores des del capítol
    que falta tot el recompte se'n va d'un. Per això primer s'intenta per
    etiqueta (el número de capítol) i només si no quadra es fa per ordre.
    """
    index_trad: dict[str, int] = {}
    for j, (titol, _) in enumerate(trad_caps):
        index_trad.setdefault(_etiqueta(titol), j)

    etiquetes_orig = [_etiqueta(t) for t, _ in orig_caps]
    amb_match = [e for e in etiquetes_orig if e in index_trad]
    if orig_caps and len(amb_match) >= max(1, len(orig_caps) // 2):
        return [(i, index_trad.get(e, -1)) for i, e in enumerate(etiquetes_orig)]

    # Fallback: per ordre
    return [(i, i) for i in range(len(orig_caps))]


def analisi_determinista(original: str, traduccio: str) -> list[dict]:
    """Compara el recompte de paraules per capítol i marca els sospitosos."""
    orig_caps = _dividir_capitols(original)
    trad_caps = _dividir_capitols(_netejar_traduccio(traduccio))
    parelles = _aparellar(orig_caps, trad_caps)

    files: list[dict] = []
    for i, j in parelles:
        titol, cos_orig = orig_caps[i]
        cos_trad = trad_caps[j][1] if 0 <= j < len(trad_caps) else ""
        po, pt = _paraules(cos_orig), _paraules(cos_trad)
        files.append({
            "index": i + 1,
            "index_traduccio": j,
            "titol": re.sub(r"^##\s+", "", titol),
            "titol_traduccio": re.sub(r"^##\s+", "", trad_caps[j][0]) if 0 <= j < len(trad_caps) else None,
            "paraules_original": po,
            "paraules_traduccio": pt,
            "ratio": round(pt / po, 3) if po else None,
        })

    ratios = sorted(f["ratio"] for f in files if f["ratio"])
    mediana = ratios[len(ratios) // 2] if ratios else None
    for f in files:
        f["mediana_obra"] = mediana
        sospitos = (
            f["ratio"] is not None
            and mediana is not None
            and f["ratio"] < mediana * LLINDAR_RATIO_RELATIU
        )
        f["sospitos"] = bool(sospitos or not f["paraules_traduccio"])
        f["desaparegut"] = f["paraules_traduccio"] == 0
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description="Auditoria de completesa d'una obra.")
    parser.add_argument("obra", help="Ruta de l'obra (relativa a l'arrel del repo o absoluta)")
    parser.add_argument("--no-llm", action="store_true", help="Només la passada determinista")
    parser.add_argument("--tots", action="store_true", help="Passar l'LLM per tots els capítols")
    parser.add_argument("--max-capitols", type=int, default=12, help="Límit de capítols amb LLM")
    parser.add_argument("--json", action="store_true", help="Sortida en JSON")
    args = parser.parse_args()

    obra_dir = Path(args.obra)
    if not obra_dir.is_absolute():
        obra_dir = (_ROOT / obra_dir).resolve()
    original_path = obra_dir / "original.md"
    traduccio_path = obra_dir / "traduccio.md"
    if not original_path.exists() or not traduccio_path.exists():
        print(f"❌ Falta original.md o traduccio.md a {obra_dir}")
        return 1

    original = original_path.read_text(encoding="utf-8")
    traduccio = traduccio_path.read_text(encoding="utf-8")

    files = analisi_determinista(original, traduccio)
    orig_caps = _dividir_capitols(original)
    trad_caps = _dividir_capitols(_netejar_traduccio(traduccio))

    report: dict = {
        "obra": str(obra_dir.relative_to(_ROOT)) if _ROOT in obra_dir.parents else str(obra_dir),
        "capitols": files,
        "mediana_obra": files[0]["mediana_obra"] if files else None,
        "sospitosos": [f["index"] for f in files if f["sospitos"]],
        "verificacio_llm": [],
        "omissions_confirmades": [],
    }

    if not args.no_llm:
        verificador = VerificadorCompletesa()
        a_revisar = [f for f in files if args.tots or f["sospitos"]]
        if len(a_revisar) > args.max_capitols:
            a_revisar = sorted(a_revisar, key=lambda f: f["ratio"] or 0)[: args.max_capitols]

        for f in a_revisar:
            i = f["index"] - 1
            j = f.get("index_traduccio", i)
            cos_orig = orig_caps[i][1]
            cos_trad = trad_caps[j][1] if 0 <= j < len(trad_caps) else ""

            # Guarda estructural primer (gratis)
            tall = detectar_truncament(cos_orig, cos_trad)
            if tall:
                report["verificacio_llm"].append({
                    "index": f["index"], "titol": f["titol"], "error": None,
                    "complet": False, "resum": tall,
                })
                report["omissions_confirmades"].append({
                    "index": f["index"], "titol": f["titol"], "fragment": tall,
                })
                continue

            resultat = verificador.verificar(cos_orig, cos_trad)
            report["verificacio_llm"].append({
                "index": f["index"], "titol": f["titol"], "error": resultat.error,
                "complet": resultat.complet, "resum": resultat.resum(),
                "omissions": [o.fragment_original for o in resultat.omissions_confirmades],
            })
            if not resultat.pot_publicar:
                for o in resultat.omissions_confirmades:
                    report["omissions_confirmades"].append({
                        "index": f["index"], "titol": f["titol"], "fragment": o.fragment_original,
                    })

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2 if report["omissions_confirmades"] else 0

    # ── Informe llegible ───────────────────────────────────────────────────
    print("═" * 72)
    print(f"  COMPLETESA: {report['obra']}  ({len(files)} capítols)")
    print("═" * 72)
    print(f"  Mediana de ratio paraules(trad)/paraules(orig): {report['mediana_obra']}")
    print()
    for f in files:
        marca = "⚠️" if f["sospitos"] else "  "
        if f["desaparegut"]:
            marca = "❌"
        print(f"  {marca} {f['titol'][:28]:<28} {f['paraules_original']:>5} → {f['paraules_traduccio']:<5} "
              f"r={f['ratio'] if f['ratio'] is not None else '-'}")

    if report["sospitosos"]:
        titols = [f["titol"] for f in files if f["sospitos"]]
        print(f"\n  Capítols sospitosos (ratio < {LLINDAR_RATIO_RELATIU} × mediana): "
              f"{', '.join(titols)}")
    else:
        print("\n  Cap capítol amb desviació sospitosa.")

    if report["verificacio_llm"]:
        print("\n" + "─" * 72)
        print("  VERIFICACIÓ AMB LLM")
        print("─" * 72)
        for v in report["verificacio_llm"]:
            estat = "✅" if v["complet"] and not v["error"] else ("⚠️" if v["error"] else "❌")
            print(f"  {estat} cap. {v['index']} {v['titol'][:28]}: {v['resum']}")

    if report["omissions_confirmades"]:
        print("\n" + "═" * 72)
        print(f"  ❌ {len(report['omissions_confirmades'])} OMISSIÓ(S) DE CONTINGUT")
        print("═" * 72)
        for o in report["omissions_confirmades"]:
            print(f"  cap. {o['index']} ({o['titol']}): «{o['fragment'][:160]}»")
        return 2

    print("\n  ✅ Sense omissions confirmades.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
