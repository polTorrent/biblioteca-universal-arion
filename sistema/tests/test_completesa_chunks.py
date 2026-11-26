"""Tests de la guarda de completesa dels chunks (talls silenciosos).

Context del bug (2026-10-15, germania): `_refinar_simple` enviava a l'agent
només els primers 1500 caràcters de l'original i de la traducció, i després
substituïa la traducció SENCERA per la resposta del model. Tot el que passava
dels ~1500 caràcters es perdia en silenci: 7 dels 26 chunks de germania van
quedar tallats a mitja frase, sense cap `[ERROR:]`, i la fusió els va publicar.

Aquests tests fixen les tres guardes:
1. `detectar_truncament` (senyal mesurat sobre 390 chunks reals del catàleg).
2. `_guardar_traduccio_chunk` / `_carregar_traduccio_chunk` (no desar ni
   reutilitzar un chunk tallat).
3. `_refinament_incomplet` (un refinament no pot perdre text).
"""

import json
import sys
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve()
_SISTEMA = _TESTS.parents[1]
_ROOT = _TESTS.parents[2]
sys.path.insert(0, str(_SISTEMA))
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_SISTEMA / "traduccio"))

from agents.v2.pipeline_v2 import LLINDAR_COMPLETESA_REFINAMENT, PipelineV2  # noqa: E402
from agents.v2.sanititzacio import (  # noqa: E402
    acaba_amb_terminador,
    detectar_truncament,
)


# ── 1. DETECTOR DE TALLS ────────────────────────────────────────────────────

def test_terminador_detecta_puntuacio_final():
    assert acaba_amb_terminador("Una frase sencera.") is True
    assert acaba_amb_terminador("I ara què?") is True
    assert acaba_amb_terminador("«cita tancada»") is True
    assert acaba_amb_terminador("nota al peu[12]") is True
    assert acaba_amb_terminador("acaba a mitja frase") is False
    assert acaba_amb_terminador("tallat a mitja paraula, i llavors el") is False


def test_detecta_tall_quan_loriginal_tanca_i_la_traduccio_no():
    original = (
        "Eliguntur in isdem conciliis et principes, qui iura per pagos "
        "vicosque reddunt; centeni singulis ex plebe comites adsunt."
    )
    # Tall real de germania (chunk_7, cap. XII)
    truncada = "Aquests consells també trien els prínceps que administren la justícia per les aldees i els llogarets; s'elegeixen e"
    motiu = detectar_truncament(original, truncada)
    assert motiu is not None and "tallat" in motiu


def test_no_detecta_tall_quan_loriginal_no_tanca():
    """En vers, l'original pot acabar sense puntuació: no és cap senyal."""
    original = "Quando su l'aspro lito\nSenza baci moriste e senza pianto"
    traduccio = "quan sobre el litoral aspre\nsense besos morires i sense plor"
    assert detectar_truncament(original, traduccio) is None


def test_no_detecta_tall_en_traduccio_completa():
    original = "Nemo enim illic vitia ridet, nec corrumpere et corrumpi saeculum vocatur."
    traduccio = "Allà ningú no es riu dels vicis, ni anomenen segle el corrompre i el deixar-se corrompre."
    assert detectar_truncament(original, traduccio) is None


def test_detector_tolerant_a_entrades_buides():
    assert detectar_truncament("", "text") is None
    assert detectar_truncament("text.", "") is None
    assert detectar_truncament("   ", "   ") is None


def test_no_detecta_tall_quan_loriginal_tanca_en_abreviatura():
    """El punt d'una abreviatura no tanca la frase: el chunker hi pot tallar.

    Cas real de vierfache-wurzel (chunk 120): l'original acaba «…vom Grunde
    selbst, d.h.» i el chunk següent continua la mateixa frase («der
    Zusammenhang, den er…»). La traducció també queda penjada i és correcta.
    """
    original = (
        "Denn der Satz vom Grunde ist das Princip aller Erklärung: eine Sache "
        "erklären heißt ihren gegebenen Bestand zurückführen auf irgend eine "
        "Gestaltung des Satzes vom Grunde. Diesem gemäß ist der Satz vom Grunde "
        "selbst, d.h."
    )
    traduccio = (
        "Car el principi de raó és el principi de tota explicació: explicar una "
        "cosa vol dir reduir el seu estat donat a alguna forma del principi de "
        "raó. D'acord amb això, el principi de raó mateix, és a dir,"
    )
    assert detectar_truncament(original, traduccio) is None


def test_abreviatura_no_amaga_un_tall_de_debo():
    """Amb abreviatura final, una traducció que s'atura molt abans sí que es veu... sempre que no acabi en terminador: la guarda específica viu al VerificadorCompletesa."""
    original = "Siehe oben, §7, z. B."
    traduccio = "Vegeu més amunt, §7, per exemple,"
    assert detectar_truncament(original, traduccio) is None
    # I si l'original tanca de debò, el detector continua vigilant:
    assert detectar_truncament("Siehe oben, §7.", "Vegeu més amunt, §7,") is not None


def test_no_detecta_tall_quan_loriginal_tanca_en_etiqueta_de_personatge():
    """Les etiquetes de personatge escurçades (teatre, edicions OCR) duen punt
    propi i no tanquen rèplica: el chunker hi sol tallar just després.

    Cas real de la-mandragola (chunk 17): l'original acaba «… Uh! nofiro
    Signore. F. Tim.» i el chunk següent reprèn l'escena («Se voi vi volessi
    confessare…»). La traducció acaba en l'etiqueta, sense punt, i és correcta.
    """
    original = (
        "Io mi difcofiava quanto io pOteva; ma egli era si importu-\n"
        "no. Uh! nofiro Signore. F. Tim."
    )
    traduccio = "Jo me n'allunyava com podia; però era tan insistent... Ai, Senyor meu!\n\nFRA TIMOTEO"
    assert detectar_truncament(original, traduccio) is None
    # Una paraula curta corrent en minúscules tampoc no és cap etiqueta:
    assert detectar_truncament("Vés a Roma.", "Ves a") is not None


# ── 2. GUARDES DE DESAR / CARREGAR ──────────────────────────────────────────

class _EstatFals:
    def __init__(self, obra_dir: Path) -> None:
        self.obra_dir = obra_dir


@pytest.fixture()
def pipeline_fals(tmp_path):
    p = PipelineV2.__new__(PipelineV2)
    p.logger = None
    p.estat = _EstatFals(tmp_path)
    return p


ORIGINAL = "Haec omnia sane prima facie mirabilia videntur, sed re vera ita sunt."
TRADUCCIO_COMPLETA = "Tot això, a primera vista, sembla estrany, però de debò que és així."
TRADUCCIO_TALLADA = "Tot això, a primera vista, sembla estrany, però de debò"


def test_no_desa_un_chunk_tallat(pipeline_fals):
    assert pipeline_fals._guardar_traduccio_chunk(
        "chunk_1", TRADUCCIO_TALLADA, ORIGINAL
    ) is False
    assert pipeline_fals._carregar_traduccio_chunk("chunk_1", ORIGINAL) is None


def test_desa_un_chunk_complet(pipeline_fals):
    assert pipeline_fals._guardar_traduccio_chunk(
        "chunk_2", TRADUCCIO_COMPLETA, ORIGINAL
    ) is True
    assert pipeline_fals._carregar_traduccio_chunk("chunk_2", ORIGINAL) == TRADUCCIO_COMPLETA


def test_descarta_de_la_represa_un_chunk_tallat(pipeline_fals, tmp_path):
    """Una caché antiga amb un chunk tallat no s'ha de reutilitzar."""
    (tmp_path / ".chunks_traduïts.json").write_text(
        json.dumps({"chunk_1": TRADUCCIO_TALLADA, "chunk_2": TRADUCCIO_COMPLETA},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    assert pipeline_fals._carregar_traduccio_chunk("chunk_1", ORIGINAL) is None
    assert pipeline_fals._carregar_traduccio_chunk("chunk_2", ORIGINAL) == TRADUCCIO_COMPLETA
    # Sense original no es pot comprovar: es manté el comportament anterior.
    assert pipeline_fals._carregar_traduccio_chunk("chunk_1") == TRADUCCIO_TALLADA


# ── 3. GUARDA DEL REFINAMENT ────────────────────────────────────────────────

def test_refinament_que_escurça_es_descarta():
    entrada = "a" * 1000
    resposta_curta = "a" * 600
    assert PipelineV2._refinament_incomplet(entrada, resposta_curta) is not None


def test_refinament_que_mante_la_longitud_s_accepta():
    entrada = "a" * 1000
    assert PipelineV2._refinament_incomplet(entrada, "a" * 980) is None
    # El llindar és el configurat (85%): just per sobre passa, just per sota no.
    just = "a" * int(1000 * LLINDAR_COMPLETESA_REFINAMENT) 
    assert PipelineV2._refinament_incomplet(entrada, just) is None
    assert PipelineV2._refinament_incomplet(entrada, "a" * (len(just) - 1)) is not None


def test_refinament_que_perd_el_punt_final_es_descarta():
    entrada = "Frase ben tancada, amb el seu punt final. " + "x" * 400 + "."
    resposta = "Frase ben tancada, amb el seu punt final. " + "x" * 400
    assert PipelineV2._refinament_incomplet(entrada, resposta) is not None


def test_refinament_de_text_lliure_s_accepta():
    assert PipelineV2._refinament_incomplet("", "") is None
    assert PipelineV2._refinament_incomplet("Text.", "Text millorat.") is None


# ── 4. AUDITORIA SOBRE EL CATÀLEG REAL ──────────────────────────────────────

def _chunks_reconstruïts(obra_dir: Path, max_chars: int) -> list[str]:
    """Reconstrueix la fragmentació amb el chunker determinista del pipeline."""
    import re

    from agents.chunker_agent import ChunkerAgent, ChunkingRequest, ChunkingStrategy

    text = (obra_dir / "original.md").read_text(encoding="utf-8")
    m = re.search(r'^(##\s+|[一二三四五六七八九十]+\s*$|[IVXLCDM]+\s*$)', text, re.MULTILINE)
    if m:
        text = text[m.start():]
    for footer in ["*Text de domini públic", "*Traducció de domini públic"]:
        if footer in text:
            text = text.split(footer)[0].strip()
    pos = text.rfind("---\n\n*")
    if pos > 0 and (len(text) - pos) < 200:
        text = text[:pos].strip()

    agent = ChunkerAgent()
    mt = int(max_chars / 3.5)
    req = ChunkingRequest(
        text=text, source_language="llatí", max_tokens=mt,
        min_tokens=max(100, int(mt * 0.3)), strategy=ChunkingStrategy.PARAGRAPH,
    )
    return [c.text for c in agent.chunk(req).chunks]


def test_medea_no_te_cap_fals_positiu():
    """Obra amb fragmentació verificada (51/51 empremtes): cap chunk marcat."""
    obra = _ROOT / "obres/teatre/euripides/medea"
    cache_path = obra / ".chunks_traduïts.json"
    if not cache_path.exists():
        pytest.skip("sense caché de chunks")
    cache = json.loads(cache_path.read_text(encoding="utf-8"))
    chunks = _chunks_reconstruïts(obra, 3500)
    assert len(chunks) == max(int(k.split("_")[1]) for k in cache), "fragmentació desalineada"
    marcats = [
        i for i, orig in enumerate(chunks, start=1)
        if cache.get(f"chunk_{i}") and detectar_truncament(orig, cache[f"chunk_{i}"])
    ]
    assert marcats == [], f"fals positiu del detector a medea: {marcats}"


def test_detecta_els_talls_coneguts_de_la_caché():
    """Els chunks tallats coneguts del catàleg han de sortir marcats."""
    casos = [
        (_ROOT / "obres/assaig/cicero/laelius-de-amicitia", 3500),
        (_ROOT / "obres/narrativa/voltaire/micromegas", 3500),
        (_ROOT / "obres/poesia/giacomo-leopardi/canti-seleccio-20-poemes", 3500),
    ]
    trobats = 0
    for obra, max_chars in casos:
        cache_path = obra / ".chunks_traduïts.json"
        if not cache_path.exists():
            continue
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
        chunks = _chunks_reconstruïts(obra, max_chars)
        if len(chunks) != max(int(k.split("_")[1]) for k in cache):
            continue
        for i, orig in enumerate(chunks, start=1):
            trad = cache.get(f"chunk_{i}")
            if trad and detectar_truncament(orig, trad):
                trobats += 1
    assert trobats > 0, "el detector no veu cap tall on n'hi ha"
