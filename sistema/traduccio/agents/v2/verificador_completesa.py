"""Verificador de completesa v2.

Per què existeix
----------------
Els chunks es poden trencar de **dues** maneres:

1. **Tall**: la traducció s'atura a mitja frase. Ho detecta
   `sanititzacio.detectar_truncament` (senyal estructural, sense LLM).
2. **Omissió silenciosa**: la traducció acaba amb punt, però dins seu hi falta
   un passatge sencer de l'original. `detectar_truncament` NO ho veu. Va passar a
   germania (2026-10-15): el duel del captiu (cap. VIII), la frase final del cap.
   XIV i la clàusula final del cap. XLVI.

Aquest agent tanca el forat 2. Rep l'original i la traducció **sencers** (mai
tallats: si es talla l'entrada, el model no pot veure què falta) i retorna les
omissions concretes amb el fragment original que no hi és.

Regla de disseny: el verificador **només mira si hi falta contingut**. No jutja
estil, ni qualitat, ni si la traducció és literal. Qualsevol dubte de l'estil és
feina de l'avaluador, no d'aquí.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from pydantic import BaseModel, Field

from agents.base_agent import AgentConfig, BaseAgent, extract_json_from_text

if TYPE_CHECKING:
    from utils.logger import AgentLogger


# Una omissió només es considera confirmada si el fragment que falta té prou cos
# (una paraula solta pot ser soroll del model).
MIN_PARAULES_FRAGMENT = 3


class Omisio(BaseModel):
    """Un passatge de l'original que no apareix a la traducció."""

    fragment_original: str = Field(
        ..., description="Fragment de l'original que falta (citat literalment)"
    )
    explicacio: str = Field(default="", description="Per què es considera una omissió")

    @property
    def es_confirmada(self) -> bool:
        """True si el fragment citat té prou cos per prendre'l seriosament."""
        return len(self.fragment_original.split()) >= MIN_PARAULES_FRAGMENT


class ResultatCompletesa(BaseModel):
    """Veredicte de completesa d'un chunk."""

    complet: bool = Field(default=True, description="Si la traducció cobreix tot l'original")
    omissions: list[Omisio] = Field(default_factory=list)
    confianca: float = Field(default=0.8, ge=0, le=1)
    # Si la crida o el parsing han fallat: no es pot opinar (no bloqueja mai).
    error: str | None = None

    @property
    def omissions_confirmades(self) -> list[Omisio]:
        """Omissions amb prou cos per bloquejar la publicació."""
        if self.error:
            return []
        return [o for o in self.omissions if o.es_confirmada]

    @property
    def pot_publicar(self) -> bool:
        """True si no hi ha cap omissió confirmada (o si no s'ha pogut verificar)."""
        return not self.omissions_confirmades

    def resum(self) -> str:
        if self.error:
            return f"completesa NO verificada ({self.error})"
        if not self.omissions_confirmades:
            return "completesa correcta"
        trossos = [o.fragment_original[:80] for o in self.omissions_confirmades]
        return f"{len(self.omissions_confirmades)} omissió(s): " + " | ".join(trossos)


class VerificadorCompletesa(BaseAgent):
    """Comprova que la traducció d'un chunk no omet cap passatge de l'original."""

    agent_name: ClassVar[str] = "VerificadorCompletesa"

    def __init__(
        self,
        config: AgentConfig | None = None,
        logger: "AgentLogger | None" = None,
    ) -> None:
        super().__init__(config, logger)

    @property
    def system_prompt(self) -> str:
        return """Ets un revisor de COMPLETESA de traduccions literàries al català.

La teva única feina: comparar l'ORIGINAL i la TRADUCCIÓ i dir si a la traducció
hi FALTA contingut de l'original.

QUÈ ÉS UNA OMISSIÓ (i què no):
- SÍ: una frase, una clàusula o un passatge sencer de l'original que no apareix
  enlloc de la traducció.
- SÍ: un nom propi, una xifra o una dada que l'original té i la traducció no.
- NO: reformulacions, canvis d'ordre, frases fusionades o dividides.
- NO: llicències de traducció literària (afegir o treure un connector).
- NO: judicis d'estil, fluïdesa, literalitat o qualitat. No és la teva feina.

COM TREBALLAR:
1. Llegeix l'ORIGINAL sencer i la TRADUCCIÓ sencera.
2. Recorre l'original de principi a final i comprova que cada unitat de sentit hi
   sigui a la traducció, sobretot el PRINCIPI i el FINAL del text.
3. Sigues estricte amb el que compta com a omissió: només si el contingut no hi
   és de cap manera. En cas de dubte, NO la marquis.

FORMAT RESPOSTA (JSON):
{
    "complet": <true si no falta res>,
    "omissions": [
        {"fragment_original": "<fragment literal de l'original que falta>",
         "explicacio": "<per què es considera omès>"}
    ],
    "confianca": <0.0-1.0>
}

Si tot hi és, retorna {"complet": true, "omissions": [], "confianca": <0.0-1.0>}."""

    def verificar(
        self,
        text_original: str,
        traduccio: str,
        llengua_origen: str = "llatí",
    ) -> ResultatCompletesa:
        """Comprova la completesa d'un chunk traduït.

        Args:
            text_original: Text original del chunk, SENCER.
            traduccio: Traducció del chunk, SENCERA.
            llengua_origen: Llengua del text original.

        Returns:
            ResultatCompletesa. Si la crida o el parsing fallen, el resultat porta
            `error` i mai no bloqueja la publicació.
        """
        if not text_original.strip() or not traduccio.strip():
            return ResultatCompletesa(error="entrada buida")

        prompt = f"""Comprova si a la traducció del {llengua_origen} al català hi falta contingut.

ORIGINAL ({llengua_origen}):
{text_original}

TRADUCCIÓ (català):
{traduccio}

Quin contingut de l'original NO apareix a la traducció? Retorna només el JSON."""

        try:
            response = self.process(prompt)
        except Exception as e:  # xarxa, límit de subscripció, CLI…
            return ResultatCompletesa(error=f"crida fallida: {type(e).__name__}: {e}")

        data = extract_json_from_text(response.content)
        if not data:
            return ResultatCompletesa(error="resposta no parsejable")

        omissions: list[Omisio] = []
        for crua in data.get("omissions") or []:
            if isinstance(crua, dict):
                fragment = str(crua.get("fragment_original") or "").strip()
                if fragment:
                    omissions.append(
                        Omisio(
                            fragment_original=fragment,
                            explicacio=str(crua.get("explicacio") or ""),
                        )
                    )
            elif isinstance(crua, str) and crua.strip():
                omissions.append(Omisio(fragment_original=crua.strip()))

        complet = bool(data.get("complet", not omissions))
        # Coherència: si diu «complet» però ha citat omissions amb cos, mana la llista.
        if complet and any(o.es_confirmada for o in omissions):
            complet = False

        try:
            confianca = float(data.get("confianca", 0.8))
        except (TypeError, ValueError):
            confianca = 0.8

        return ResultatCompletesa(
            complet=complet,
            omissions=omissions,
            confianca=max(0.0, min(1.0, confianca)),
        )
