#!/usr/bin/env python3
"""Avaluació dimensional per trams de 'Menschliches, Allzumenschliches' (vol. I).

Divideix original.md i traduccio.md per les mateixes fites de secció i avalua
cada parell amb AvaluadorDimensional (opus, subscripció Claude, cost €0).
Desa el resultat incrementalment per poder reprendre l'execució.

Ús:
  PATH="$HOME/.nvm/versions/node/v24.13.0/bin:$PATH" \
  /usr/bin/python3 sistema/scripts/avalua_obra_trams_nietzsche.py
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TRAD = ROOT / "sistema" / "traduccio"
SIST = ROOT / "sistema"
for _p in (str(TRAD), str(SIST), str(ROOT), str(SIST / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

os.environ.setdefault("CLAUDECODE", "1")

import yaml  # noqa: E402

from agents.base_agent import AgentConfig  # noqa: E402
from agents.v2.avaluador_dimensional import AvaluadorDimensional  # noqa: E402
from agents.v2.models import ContextAvaluacio  # noqa: E402
from avalua_obra_sencera import _llengua_font  # noqa: E402

OBRA = Path(
    sys.argv[1]
    if len(sys.argv) > 1
    else "/home/jo/biblioteca-universal-arion/obres/filosofia/nietzsche/menschliches-allzumenschliches"
).resolve()
OUT = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/nietzsche-trams-resultat.json")
LOG = Path("/tmp/nietzsche-trams-avaluacio.log")

FITES = [
    ("proleg", "An Stelle einer Vorrede.", "En lloc d'un pròleg."),
    ("I", "Von den ersten und letzten Dingen.", "De les coses primeres i últimes."),
    ("II", "Zur Geschichte der moralischen Empfindungen.", "Contribució a la història dels sentiments morals."),
    ("III", "Das religiöse Leben.", "La vida religiosa."),
    ("IV", "Aus der Seele der Künstler und Schriftsteller.", "De l'ànima dels artistes i dels escriptors."),
    ("V", "Anzeichen höherer und niederer Cultur.", "Indicis de cultura superior i inferior."),
    ("VI", "Der Mensch im Verkehr.", "L'home en el tracte amb els altres"),
    ("VII", "Weib und Kind.", "Dona i infant"),
    ("VIII", "Ein Blick auf den Staat.", "Una mirada a l'Estat."),
    ("IX", "Der Mensch mit sich allein.", "L'home a soles amb si mateix."),
    ("nachspiel", "Ein Nachspiel.", "Un epíleg."),
]


def log(msg: str) -> None:
    print(msg, flush=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(msg + "\n")


def indexos(text: str, fites: list[str]) -> list[int]:
    """Posicions de cada fita (coincidència de línia exacta, en ordre)."""
    linies = text.splitlines(keepends=True)
    offsets: list[int] = []
    acc = 0
    for ln in linies:
        offsets.append(acc)
        acc += len(ln)
    pos_per_linia = {i: offsets[i] for i in range(len(linies))}

    idx: list[int] = []
    cerca_des = 0
    for fita in fites:
        trobat = -1
        for i, ln in enumerate(linies):
            if pos_per_linia[i] < cerca_des:
                continue
            net = ln.strip()
            # Els títols poden portar prefix («Capítol cinquè. ») o numeració;
            # exigim línia curta per no empescar-nos prosa del cos del text.
            if len(net) <= 120 and fita.strip() in net:
                trobat = pos_per_linia[i]
                break
        if trobat < 0:
            raise SystemExit(f"No trobo la fita {fita!r} a partir de {cerca_des}")
        idx.append(trobat)
        cerca_des = trobat + 1
    return idx


def trams(text: str, idx: list[int]) -> list[str]:
    return [text[idx[i]: idx[i + 1]] for i in range(len(idx) - 1)] + [text[idx[-1]:]]


def main() -> int:
    original = (OBRA / "original.md").read_text(encoding="utf-8")
    traduccio = (OBRA / "traduccio.md").read_text(encoding="utf-8")

    idx_o = indexos(original, [f[1] for f in FITES])
    idx_t = indexos(traduccio, [f[2] for f in FITES])
    trams_o = trams(original, idx_o)
    trams_t = trams(traduccio, idx_t)

    log("=== TRAMS ===")
    for (nom, _, _), o, t in zip(FITES, trams_o, trams_t):
        log(f"{nom:10s} orig={len(o):7d} car  trad={len(t):7d} car  ratio={len(t)/max(len(o),1):.2f}")

    meta = yaml.safe_load((OBRA / "metadata.yml").read_text(encoding="utf-8")) or {}
    obra_meta = meta.get("obra") if isinstance(meta.get("obra"), dict) else meta
    obra_meta = obra_meta or {}
    llengua = _llengua_font(meta)
    autor = obra_meta.get("autor") or "Friedrich Nietzsche"
    titol = obra_meta.get("titol") or "Humà, massa humà"
    genere = obra_meta.get("genere") or "filosofia"

    resultats: dict = {}
    if OUT.exists():
        resultats = json.loads(OUT.read_text(encoding="utf-8"))
        log(f"[reprès] {len(resultats)} trams ja avaluats")

    avaluador = AvaluadorDimensional(AgentConfig(model="opus"), None, None)

    for (nom, _, _), o, t in zip(FITES, trams_o, trams_t):
        if nom in resultats:
            continue
        max_chars = max(len(o), len(t)) + 1000
        ctx = ContextAvaluacio(
            text_original=o,
            text_traduit=t,
            llengua_origen=llengua,
            autor=autor,
            obra=f"{titol} — tram {nom}",
            genere=genere,
            max_chars=max_chars,
        )
        t0 = time.time()
        log(f"[{nom}] avaluant {len(o)}/{len(t)} car (max_chars={max_chars})…")
        try:
            res = avaluador.avaluar(ctx, iteracio=1)
        except Exception as exc:  # noqa: BLE001
            log(f"[{nom}] ERROR: {exc}")
            return 1
        detall = {}
        for camp in ("avaluacio_fidelitat", "avaluacio_veu_autor", "avaluacio_fluidesa"):
            d = getattr(res, camp, None)
            if d is not None:
                detall[camp] = d.model_dump(mode="json")
        resultats[nom] = {
            "car_original": len(o),
            "car_traduit": len(t),
            "global": res.puntuacio_global,
            "fidelitat": res.puntuacio_fidelitat,
            "veu": res.puntuacio_veu_autor,
            "fluidesa": res.puntuacio_fluidesa,
            "prioritats": [res.prioritat_1, res.prioritat_2, res.prioritat_3],
            "instruccions": res.instruccions_refinament,
            "detall": detall,
            "segons": round(time.time() - t0, 1),
        }
        OUT.write_text(json.dumps(resultats, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        log(
            f"[{nom}] global={res.puntuacio_global:.2f} fid={res.puntuacio_fidelitat:.2f} "
            f"veu={res.puntuacio_veu_autor:.2f} flu={res.puntuacio_fluidesa:.2f} ({time.time()-t0:.0f}s)"
        )

    pes = sum(r["car_traduit"] for r in resultats.values())
    agg = {
        "global": sum(r["global"] * r["car_traduit"] for r in resultats.values()) / pes,
        "fidelitat": sum(r["fidelitat"] * r["car_traduit"] for r in resultats.values()) / pes,
        "veu": sum(r["veu"] * r["car_traduit"] for r in resultats.values()) / pes,
        "fluidesa": sum(r["fluidesa"] * r["car_traduit"] for r in resultats.values()) / pes,
    }
    log("=== AGREGAT (ponderat per caràcters traduïts) ===")
    log(json.dumps({k: round(v, 2) for k, v in agg.items()}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
