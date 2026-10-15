"""Traductor Enriquit v2.

Traductor que utilitza el context enriquit de l'AnalitzadorPreTraduccio
per produir traduccions menys literals i més literàries, preservant
la veu de l'autor.

Diferències amb el traductor v1:
- Rep context d'anàlisi prèvia (to, recursos, reptes...)
- Incorpora exemples few-shot de traduccions similars
- Instruccions explícites anti-literalitat
- Genera traducció + justificació de decisions
"""

import json
import re
from typing import TYPE_CHECKING, ClassVar

from pydantic import BaseModel, Field, ValidationError

from agents.base_agent import AgentConfig, BaseAgent, extract_json_from_text
from agents.v2.models import (
    AnalisiPreTraduccio,
    ContextTraduccioEnriquit,
)
from core import MemoriaContextual

if TYPE_CHECKING:
    from utils.logger import AgentLogger


class ResultatTraduccio(BaseModel):
    """Resultat d'una traducció enriquida."""

    traduccio: str = Field(..., description="Text traduït")
    decisions_clau: list[str] = Field(
        default_factory=list,
        description="Decisions importants preses durant la traducció"
    )
    termes_preservats: dict[str, str] = Field(
        default_factory=dict,
        description="Termes clau i com s'han traduït"
    )
    recursos_adaptats: list[str] = Field(
        default_factory=list,
        description="Com s'han adaptat els recursos literaris"
    )
    notes_traductor: list[str] = Field(
        default_factory=list,
        description="Notes [N.T.] generades"
    )
    confianca: float = Field(
        ge=0, le=1, default=0.8,
        description="Nivell de confiança en la traducció"
    )
    avisos: list[str] = Field(
        default_factory=list,
        description="Aspectes que poden requerir revisió humana"
    )


class TraductorEnriquit(BaseAgent):
    """Traductor que utilitza context enriquit per a traduccions literàries.

    A diferència del traductor bàsic, aquest agent:
    1. Rep anàlisi prèvia del text (to, recursos, reptes)
    2. Incorpora exemples few-shot de traduccions similars
    3. Segueix instruccions explícites per evitar literalitat
    4. Documenta les decisions preses
    """

    agent_name: ClassVar[str] = "TraductorEnriquit"

    def __init__(
        self,
        config: AgentConfig | None = None,
        logger: "AgentLogger | None" = None,
    ) -> None:
        super().__init__(config, logger)

    @property
    def system_prompt(self) -> str:
        return """Ets un traductor literari expert. Tradueix al català.

REGLA D'OR: Si el resultat "sona a traducció", has fallat.
El lector no ha de notar que era en una altra llengua.

⚠️ PROTOCOL ANTI-AL·LUCINACIÓ — OBLIGATORI:
- MAI inventis contingut que no existeixi al text original
- Tradueix UNITAT per UNITAT (aforisme, paràgraf, estrofa, escena...)
- Les CITES entre cometes/guillemets dins una unitat són contingut normal
  a traduir, NO un senyal de final de la unitat
- Després de cada cita/diàleg, CONTINUA amb el text que segueix a l'original
- COMPTA les unitats: original i traducció han de coincidir
- Si no tens clar què diu l'original, PARA — no inventis

PRIORITATS:
1. Integritat - NO inventar contingut (prioritat ABSOLUTA)
2. Naturalitat - Ha de fluir en català
3. Veu de l'autor - Preserva to, ritme, estil
4. Sentit - Fidelitat al significat, no a les paraules

PROHIBIT:
- Inventar text que no existeix a l'original
- Frases de més de 40 paraules sense punt
- Calcs sintàctics (ordre de paraules estrany)
- "El fet que", "havent estat", passives innecessàries
- Traduccions literals que no es dirien mai

FORMAT RESPOSTA (JSON):
{
    "traduccio": "<text traduït>",
    "decisions_clau": ["decisió 1", "decisió 2"],
    "termes_preservats": {"original": "traducció"},
    "confianca": <0.0-1.0>,
    "avisos": ["si hi ha dubtes"]
}"""

    def traduir(
        self,
        context: ContextTraduccioEnriquit,
        memoria: MemoriaContextual | None = None,
        max_chars_context_memoria: int = 1500,
    ) -> ResultatTraduccio:
        """Tradueix un text utilitzant el context enriquit.

        Args:
            context: Context complet amb anàlisi, exemples i glossari.
            memoria: Memòria contextual per coherència (opcional).
            max_chars_context_memoria: Límit de caràcters per al context de memòria.

        Returns:
            ResultatTraduccio amb la traducció i metadades.
        """
        prompt = self._construir_prompt(context, memoria, max_chars_context_memoria)
        response = self.process(prompt)

        # Parsejar resposta (robust)
        data = extract_json_from_text(response.content)
        if data and data.get("traduccio"):
            try:
                return ResultatTraduccio(
                    traduccio=data.get("traduccio", ""),
                    decisions_clau=data.get("decisions_clau", []),
                    termes_preservats=data.get("termes_preservats", {}),
                    recursos_adaptats=data.get("recursos_adaptats", []),
                    notes_traductor=data.get("notes_traductor", []),
                    confianca=data.get("confianca", 0.8),
                    avisos=data.get("avisos", []),
                )
            except ValidationError as e:
                self.log_warning(f"JSON parsejat però validació fallida: {e}")

        # Si falla el parsing, intentar extreure la traducció del text
        self.log_warning("No s'ha pogut parsejar JSON, extraient traducció del text")
        return ResultatTraduccio(
            traduccio=self._extreure_traduccio(response.content),
            confianca=0.7,
            avisos=["Resposta no estructurada"],
        )

    def _construir_prompt(
        self,
        context: ContextTraduccioEnriquit,
        memoria: MemoriaContextual | None = None,
        max_chars_context_memoria: int = 1500,
    ) -> str:
        """Construeix el prompt complet per a la traducció."""
        seccions = []

        # Capçalera
        seccions.append(f"TRADUEIX el següent text en {context.llengua_origen} al català literari.")

        if context.autor:
            seccions.append(f"\nAutor: {context.autor}")
        if context.obra:
            seccions.append(f"Obra: {context.obra}")
        if context.genere:
            seccions.append(f"Gènere: {context.genere}")

        # ═══════════════════════════════════════════════════════════════════
        # CONTEXT DE LA MEMÒRIA (investigació, traduccions prèvies, etc.)
        # ═══════════════════════════════════════════════════════════════════
        if memoria:
            context_memoria = memoria.generar_context_per_traductor()
            if context_memoria and context_memoria.strip():
                # Limitar per no saturar el prompt
                if len(context_memoria) > max_chars_context_memoria:
                    context_memoria = context_memoria[:max_chars_context_memoria] + "\n[...context truncat...]"
                seccions.append("\n" + "="*60)
                seccions.append("CONTEXT DE MEMÒRIA (NOMÉS per coherència: NO el tornis a traduir ni en repeteixis cap fragment)")
                seccions.append("="*60)
                seccions.append(context_memoria)

        # Context enriquit (anàlisi + exemples + glossari)
        prompt_context = context.to_prompt_context()
        if prompt_context.strip():
            seccions.append("\n" + "="*60)
            seccions.append("CONTEXT ENRIQUIT (llegeix atentament abans de traduir)")
            seccions.append("="*60)
            seccions.append(prompt_context)

        # Instruccions específiques si hi ha anàlisi
        if context.analisi:
            seccions.append("\n" + "="*60)
            seccions.append("INSTRUCCIONS ESPECÍFIQUES PER AQUEST TEXT")
            seccions.append("="*60)

            if context.analisi.prioritats:
                seccions.append("\nPRIORITATS (en ordre d'importància):")
                for i, p in enumerate(context.analisi.prioritats, 1):
                    seccions.append(f"  {i}. {p}")

            if context.analisi.que_evitar:
                seccions.append("\nEVITA ESPECIALMENT:")
                for e in context.analisi.que_evitar:
                    seccions.append(f"  ✗ {e}")

            if context.analisi.recomanacions_generals:
                seccions.append(f"\nRECOMANACIÓ GENERAL:\n{context.analisi.recomanacions_generals}")

        # Text a traduir
        seccions.append("\n" + "="*60)
        seccions.append(f"TEXT ORIGINAL ({context.llengua_origen.upper()})")
        seccions.append("="*60)
        seccions.append(context.text_original)

        # Instrucció final
        seccions.append("\n" + "="*60)
        seccions.append(
            "Tradueix ara NOMÉS el TEXT ORIGINAL de dalt, sencer i sense repetir "
            "res del context. Recorda: SENTIT i VEU per sobre de literalitat."
        )
        seccions.append("="*60)

        return "\n".join(seccions)

    def _extreure_traduccio(self, text: str) -> str:
        """Intenta extreure la traducció d'una resposta no estructurada.

        Aquesta funció és el fallback quan el parsing JSON falla.
        Ha de ser molt robusta per evitar que JSON acabi a la traducció.
        """
        if not text:
            return ""

        # 1. Intentar parsejar JSON i extreure camp "traduccio"
        try:
            # Buscar JSON al text
            json_match = re.search(r'\{[\s\S]*"traduccio"[\s\S]*\}', text)
            if json_match:
                try:
                    data = json.loads(json_match.group())
                    if "traduccio" in data:
                        traduccio = data["traduccio"]
                        # Desescapar
                        return traduccio.replace("\\n", "\n").replace('\\"', '"').strip()
                except json.JSONDecodeError:
                    pass
        except Exception:
            pass

        # 2. Buscar patró "traduccio": "contingut" amb regex
        patterns = [
            # JSON amb escapes
            r'"traduccio":\s*"((?:[^"\\]|\\.)*)"',
            # Blocs de text explícits
            r'TRADUCCIÓ:?\s*\n(.+?)(?:\n\n|\n"|\Z)',
            r'Text traduït:?\s*\n(.+?)(?:\n\n|\n"|\Z)',
        ]

        for pattern in patterns:
            match = re.search(pattern, text, re.DOTALL | re.IGNORECASE)
            if match:
                traduccio = match.group(1).strip()
                # Desescapar si cal
                traduccio = traduccio.replace("\\n", "\n").replace('\\"', '"')
                return traduccio

        # 3. Si el text conté JSON, eliminar-lo i retornar la resta
        # Eliminar blocs JSON
        cleaned = text
        json_patterns = [
            r'\{[^}]*"traduccio"[^}]*\}',
            r'"decisions_clau":\s*\[[^\]]*\]',
            r'"termes_preservats":\s*\{[^}]*\}',
            r'"confianca":\s*[\d.]+',
            r'"avisos":\s*\[[^\]]*\]',
        ]
        for pattern in json_patterns:
            cleaned = re.sub(pattern, '', cleaned, flags=re.DOTALL)

        cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()

        # Si queda contingut substancial, retornar-lo
        if len(cleaned) > 50:
            return cleaned

        # 4. Últim recurs: retornar el text original però amb warning
        self.log_warning("No s'ha pogut netejar el text de JSON residual")
        return text.strip()

    def traduir_simple(
        self,
        text: str,
        llengua_origen: str = "llatí",
        autor: str | None = None,
        obra: str | None = None,
        genere: str = "narrativa",
        glossari: dict[str, str] | None = None,
        memoria: MemoriaContextual | None = None,
    ) -> ResultatTraduccio:
        """Mètode de conveniència per traduccions sense anàlisi prèvia.

        Crea un context mínim i tradueix. Per a traduccions de més qualitat,
        usar `traduir()` amb un `ContextTraduccioEnriquit` complet.

        Args:
            text: Text a traduir.
            llengua_origen: Llengua del text original.
            autor: Autor (opcional).
            obra: Obra (opcional).
            genere: Gènere literari.
            glossari: Glossari de termes (opcional).
            memoria: Memòria contextual per coherència (opcional).

        Returns:
            ResultatTraduccio amb la traducció.
        """
        context = ContextTraduccioEnriquit(
            text_original=text,
            llengua_origen=llengua_origen,
            autor=autor,
            obra=obra,
            genere=genere,
            glossari=glossari,
        )
        return self.traduir(context, memoria)


class TraductorAmbAnalisi:
    """Combina AnalitzadorPreTraduccio i TraductorEnriquit en un sol flux.

    Aquesta classe orquestra el flux complet:
    1. Analitza el text original
    2. Selecciona exemples few-shot
    3. Tradueix amb context enriquit
    """

    def __init__(
        self,
        config: AgentConfig | None = None,
        logger: "AgentLogger | None" = None,
        corpus_path: str | None = None,
    ) -> None:
        """Inicialitza el traductor amb anàlisi.

        Args:
            config: Configuració pels agents.
            logger: Logger per al seguiment.
            corpus_path: Ruta al corpus d'exemples few-shot.
        """
        from agents.v2.analitzador_pre import (
            AnalitzadorPreTraduccio,
            SelectorExemplesFewShot,
        )

        self.analitzador = AnalitzadorPreTraduccio(config, logger)
        self.traductor = TraductorEnriquit(config, logger)
        self.selector = SelectorExemplesFewShot(corpus_path)

    def traduir(
        self,
        text: str,
        llengua_origen: str = "llatí",
        autor: str | None = None,
        obra: str | None = None,
        genere: str | None = None,
        glossari: dict[str, str] | None = None,
        max_exemples_fewshot: int = 5,
        saltar_analisi: bool = False,
        memoria: MemoriaContextual | None = None,
    ) -> tuple[ResultatTraduccio, AnalisiPreTraduccio | None]:
        """Tradueix un text amb anàlisi prèvia i exemples few-shot.

        Args:
            text: Text a traduir.
            llengua_origen: Llengua del text original.
            autor: Autor (opcional).
            obra: Obra (opcional).
            genere: Gènere literari (si no s'especifica, es detecta).
            glossari: Glossari de termes (opcional).
            max_exemples_fewshot: Màxim d'exemples a usar.
            saltar_analisi: Si True, no fa anàlisi prèvia (més ràpid).
            memoria: Memòria contextual per coherència (opcional).

        Returns:
            Tupla amb (ResultatTraduccio, AnalisiPreTraduccio o None).
        """
        analisi = None

        # Fase 1: Anàlisi (si no es salta)
        if not saltar_analisi:
            analisi = self.analitzador.analitzar(
                text=text,
                llengua_origen=llengua_origen,
                autor=autor,
                obra=obra,
                genere=genere,
            )
            # Usar gènere detectat si no s'ha especificat
            if genere is None:
                genere = analisi.genere_detectat

        genere = genere or "narrativa"

        # Fase 2: Seleccionar exemples few-shot
        exemples = self.selector.seleccionar(
            llengua_origen=llengua_origen,
            genere=genere,
            autor=autor,
            max_exemples=max_exemples_fewshot,
        )

        # Fase 3: Crear context enriquit
        context = ContextTraduccioEnriquit(
            text_original=text,
            llengua_origen=llengua_origen,
            autor=autor,
            obra=obra,
            genere=genere,
            analisi=analisi,
            exemples_fewshot=exemples,
            glossari=glossari,
        )

        # Fase 4: Traduir (amb memòria si disponible)
        resultat = self.traductor.traduir(context, memoria)

        return resultat, analisi

    def traduir_rapid(
        self,
        text: str,
        llengua_origen: str = "llatí",
        genere: str = "narrativa",
    ) -> str:
        """Traducció ràpida sense anàlisi ni exemples.

        Per a traduccions ràpides on la qualitat màxima no és crítica.

        Args:
            text: Text a traduir.
            llengua_origen: Llengua del text.
            genere: Gènere literari.

        Returns:
            Text traduït (només el text, sense metadades).
        """
        resultat = self.traductor.traduir_simple(
            text=text,
            llengua_origen=llengua_origen,
            genere=genere,
        )
        return resultat.traduccio
