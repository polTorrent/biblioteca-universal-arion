"""Tests del verificador de completesa (omissions silencioses).

Cobreix el forat que `detectar_truncament` no veu: una traducció que acaba amb
punt però ha perdut un passatge sencer de l'original (cas de germania: els caps.
VIII, XIV i XLVI). Aquí no es crida cap LLM: es substitueix `process` per una
resposta de prova.
"""

import sys
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve()
_SISTEMA = _TESTS.parents[1]
_ROOT = _TESTS.parents[2]
sys.path.insert(0, str(_SISTEMA))
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_SISTEMA / "traduccio"))

from agents.base_agent import AgentResponse  # noqa: E402
from agents.v2.pipeline_v2 import ConfiguracioPipelineV2, PipelineV2  # noqa: E402
from agents.v2.verificador_completesa import (  # noqa: E402
    MIN_PARAULES_FRAGMENT,
    Omisio,
    ResultatCompletesa,
    VerificadorCompletesa,
)


# ── 1. EL VEREDICTE ─────────────────────────────────────────────────────────

def test_resultat_buit_es_pot_publicar():
    r = ResultatCompletesa()
    assert r.complet is True
    assert r.pot_publicar is True


def test_fragment_curt_no_bloqueja():
    """Una paraula solta pot ser soroll del model: no ha de bloquejar res."""
    r = ResultatCompletesa(complet=False, omissions=[Omisio(fragment_original="arma")])
    assert r.omissions_confirmades == []
    assert r.pot_publicar is True


def test_fragment_amb_cos_bloqueja():
    r = ResultatCompletesa(
        complet=False,
        omissions=[Omisio(fragment_original="electi equi, magna arma, phalerae")],
    )
    assert len(r.omissions_confirmades) == 1
    assert r.pot_publicar is False
    assert "omissió" in r.resum()


def test_error_mai_bloqueja():
    """Si la verificació no s'ha pogut fer, no es pot bloquejar la publicació."""
    r = ResultatCompletesa(
        complet=False,
        omissions=[Omisio(fragment_original="un passatge llarg que suposadament falta")],
        error="crida fallida",
    )
    assert r.pot_publicar is True
    assert "NO verificada" in r.resum()


# ── 2. PARSING DE LA RESPOSTA ───────────────────────────────────────────────

def _verificador_amb_resposta(contingut: str) -> VerificadorCompletesa:
    v = VerificadorCompletesa.__new__(VerificadorCompletesa)
    v.process = lambda prompt, **kw: AgentResponse(  # type: ignore[method-assign]
        content=contingut, model="test", usage={}
    )
    return v


ORIGINAL = "Electi equi, magna arma, phalerae torquesque; iam et pecuniam accipere docuimus."
TRADUCCIO = "S'escullen els cavalls, les armes grans, els faleres i els collarets."


def test_resposta_completa():
    v = _verificador_amb_resposta('{"complet": true, "omissions": [], "confianca": 0.9}')
    r = v.verificar(ORIGINAL, TRADUCCIO)
    assert r.error is None
    assert r.pot_publicar is True


def test_resposta_amb_omissio():
    resposta = (
        '{"complet": false, "omissions": ['
        '{"fragment_original": "iam et pecuniam accipere docuimus", '
        '"explicacio": "no hi és"}], "confianca": 0.9}'
    )
    r = _verificador_amb_resposta(resposta).verificar(ORIGINAL, TRADUCCIO)
    assert r.pot_publicar is False
    assert "pecuniam" in r.resum()


def test_incoherencia_complet_true_amb_omissions():
    """Si diu «complet» però cita una omissió amb cos, mana la llista."""
    resposta = (
        '{"complet": true, "omissions": ['
        '{"fragment_original": "iam et pecuniam accipere docuimus"}], "confianca": 0.5}'
    )
    r = _verificador_amb_resposta(resposta).verificar(ORIGINAL, TRADUCCIO)
    assert r.complet is False
    assert r.pot_publicar is False


def test_resposta_no_json_no_bloqueja():
    r = _verificador_amb_resposta("Doncs jo diria que està bé.").verificar(ORIGINAL, TRADUCCIO)
    assert r.error is not None
    assert r.pot_publicar is True


def test_crida_que_peta_no_bloqueja():
    v = VerificadorCompletesa.__new__(VerificadorCompletesa)

    def _peta(prompt, **kw):
        raise RuntimeError("You've hit your session limit")

    v.process = _peta  # type: ignore[method-assign]
    r = v.verificar(ORIGINAL, TRADUCCIO)
    assert r.error is not None and "session limit" in r.error
    assert r.pot_publicar is True


def test_entrada_buida_no_crida_el_model():
    v = VerificadorCompletesa.__new__(VerificadorCompletesa)
    v.process = lambda prompt, **kw: pytest.fail("no s'havia de cridar el model")  # type: ignore[method-assign]
    assert v.verificar("", TRADUCCIO).error is not None
    assert v.verificar(ORIGINAL, "   ").error is not None


def test_llindar_de_fragment_coherent():
    assert MIN_PARAULES_FRAGMENT >= 2
    assert Omisio(fragment_original="dues paraules").es_confirmada is False
    assert Omisio(fragment_original="tres paraules seguides").es_confirmada is True


# ── 3. INTEGRACIÓ AL PIPELINE ───────────────────────────────────────────────

class _VerificadorFals:
    """Verificador de prova: retorna el veredicte que li passem, en ordre."""

    def __init__(self, veredictes: list[ResultatCompletesa]) -> None:
        self.veredictes = list(veredictes)
        self.crides = 0

    def verificar(self, original: str, traduccio: str, llengua_origen: str = "llatí"):
        self.crides += 1
        return self.veredictes.pop(0) if self.veredictes else ResultatCompletesa()


@pytest.fixture()
def pipeline_fals():
    p = PipelineV2.__new__(PipelineV2)
    p.logger = None
    p.config = ConfiguracioPipelineV2(max_reparacions_completesa=1)
    return p


def test_sense_verificador_no_fa_res(pipeline_fals):
    pipeline_fals.verificador_completesa = None
    assert pipeline_fals._verificar_i_reparar_completesa("orig", "trad") == ("trad", None)


def test_completesa_correcta_no_toca_la_traduccio(pipeline_fals):
    pipeline_fals.verificador_completesa = _VerificadorFals([ResultatCompletesa()])
    traduccio, veredicte = pipeline_fals._verificar_i_reparar_completesa("orig", "trad")
    assert traduccio == "trad"
    assert veredicte is not None and veredicte.pot_publicar


def test_omissio_es_repara(pipeline_fals):
    """Amb una omissió confirmada, es refina el chunk i es torna a verificar."""
    omissio = Omisio(fragment_original="iam et pecuniam accipere docuimus")
    verificador = _VerificadorFals([
        ResultatCompletesa(complet=False, omissions=[omissio]),
        ResultatCompletesa(),  # després de reparar, tot hi és
    ])
    pipeline_fals.verificador_completesa = verificador
    pipeline_fals._refinar_simple = lambda **kw: "traducció reparada amb el passatge"

    traduccio, veredicte = pipeline_fals._verificar_i_reparar_completesa("orig", "trad")
    assert traduccio == "traducció reparada amb el passatge"
    assert verificador.crides == 2
    assert veredicte is not None and veredicte.pot_publicar


def test_omissio_que_no_es_pot_reparar(pipeline_fals):
    omissio = Omisio(fragment_original="iam et pecuniam accipere docuimus")
    pipeline_fals.verificador_completesa = _VerificadorFals([
        ResultatCompletesa(complet=False, omissions=[omissio]),
        ResultatCompletesa(complet=False, omissions=[omissio]),
    ])
    pipeline_fals._refinar_simple = lambda **kw: "traducció reparada"

    traduccio, veredicte = pipeline_fals._verificar_i_reparar_completesa("orig", "trad")
    assert veredicte is not None and veredicte.pot_publicar is False
    assert traduccio == "traducció reparada"


def test_reparacio_que_no_canvia_res_no_insisteix(pipeline_fals):
    omissio = Omisio(fragment_original="iam et pecuniam accipere docuimus")
    verificador = _VerificadorFals([ResultatCompletesa(complet=False, omissions=[omissio])])
    pipeline_fals.verificador_completesa = verificador
    pipeline_fals._refinar_simple = lambda **kw: kw["traduccio"]  # no canvia res

    traduccio, veredicte = pipeline_fals._verificar_i_reparar_completesa("orig", "trad")
    assert traduccio == "trad"
    assert verificador.crides == 1  # no s'ha tornat a verificar
    assert veredicte is not None and veredicte.pot_publicar is False
