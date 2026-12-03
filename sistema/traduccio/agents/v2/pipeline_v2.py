"""Pipeline de Traducció v2.

Orquestra el flux complet de traducció utilitzant:
- Agents V2: Anàlisi, Traducció, Avaluació, Refinament
- Agents V1: Glossari, Chunker, Portades, EPUB (reutilitzats)
- Investigador: Context històric i cultural
- Dashboard: Monitorització en temps real al navegador
- Core: Persistència d'estat, memòria contextual, validació

Flux:
0. Investigació - Recollir context sobre autor i obra
1. Glossari (v1) - Crear terminologia consistent
2. Chunking (v1) - Dividir text en fragments manejables
3. Per cada chunk:
   a. Anàlisi Pre-Traducció (v2)
   b. Traducció Enriquida (v2)
   c. Avaluació Dimensional (v2)
   d. Refinament Iteratiu (v2) si cal
4. Fusió de chunks
5. Validació final (core)
6. Post-processament (portades, EPUB, etc.)
"""

import json
import os
import re
import sys
import time
import unicodedata
import hashlib
from pathlib import Path
from enum import Enum
from typing import TYPE_CHECKING, Callable, Literal

from pydantic import BaseModel, Field

from agents.base_agent import AgentConfig, ContentFilterError, model_subscripcio_per_genere

# Importar resolució canònica d'autors
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))), 'config'))
from author_resolver import resolve_author as _resolve_author_canonical

# Validadors
from utils.validators import validar_text_entrada, netejar_text, SeverityLevel

# Core (persistència i validació)
from core import EstatPipeline, MemoriaContextual, ValidadorFinal

# Agents V2 (nous)
from agents.v2.analitzador_pre import AnalitzadorPreTraduccio, SelectorExemplesFewShot
from agents.v2.traductor_enriquit import TraductorEnriquit
from agents.v2.avaluador_dimensional import AvaluadorDimensional, AvaluadorSimple
from agents.v2.refinador_iteratiu import RefinadorIteratiu
from agents.v2.verificador_completesa import ResultatCompletesa, VerificadorCompletesa
from agents.v2.sanititzacio import (
    acaba_amb_terminador,
    detectar_truncament,
    netejar_i_validar,
    netejar_metadades,
    te_bloc_metadades,
)
from agents.v2.models import (
    AnalisiPreTraduccio,
    ContextTraduccioEnriquit,
    ContextAvaluacio,
    FeedbackFusionat,
    LlindarsAvaluacio,
    LLINDARS_DEFAULT,
)

# Agents V1 (reutilitzats)
from agents.glossarista import GlossaristaAgent, GlossaryRequest
from agents.chunker_agent import ChunkerAgent, ChunkingRequest, ChunkingStrategy
from agents.investigador import InvestigadorAgent
from agents.anotador_critic import AnotadorCriticAgent, AnotacioRequest
from agents.corrector_normatiu import (
    CorrectorNormatiuAgent,
    ConfiguracioCorrector,
    ResultatCorreccioNormativa,
)

# Dashboard (opcional)
try:
    from dashboard.server import TranslationDashboard, dashboard as global_dashboard
    DASHBOARD_AVAILABLE = True
except ImportError:
    DASHBOARD_AVAILABLE = False
    global_dashboard = None

if TYPE_CHECKING:
    from utils.logger import AgentLogger


# =============================================================================
# CONSTANTS DE COMPLETESA
# =============================================================================

# Un refinament que escurça la traducció per sota d'aquest llindar es descarta
# (es manté la traducció prèvia): evita perdre text en silenci.
LLINDAR_COMPLETESA_REFINAMENT = 0.85

# El «text_anotat» de l'anotador només substitueix la traducció si en conserva
# almenys aquesta proporció; si torna una mostra condensada es descarta.
LLINDAR_ANOTAT_COMPLET = 0.85


# =============================================================================
# MODELS
# =============================================================================

class FasePipeline(str, Enum):
    """Fases del pipeline (per al resultat)."""
    PENDENT = "pendent"
    GLOSSARI = "creant_glossari"
    CHUNKING = "dividint"
    ANALITZANT = "analitzant"
    TRADUINT = "traduint"
    AVALUANT = "avaluant"
    REFINANT = "refinant"
    CORREGINT = "corregint"
    FUSIONANT = "fusionant"
    ANOTANT = "anotant"
    VALIDANT = "validant"
    COMPLETAT = "completat"
    ERROR = "error"


class ConfiguracioPipelineV2(BaseModel):
    """Configuració del pipeline v2."""

    # Investigació
    fer_investigacio: bool = Field(default=True, description="Investigar autor i obra abans de traduir")

    # Anàlisi
    fer_analisi_previa: bool = Field(default=True, description="Analitzar text abans de traduir")
    usar_exemples_fewshot: bool = Field(default=True, description="Usar exemples de traduccions similars")
    max_exemples_fewshot: int = Field(default=5, ge=0, le=10)

    # Glossari
    crear_glossari: bool = Field(default=True, description="Crear glossari terminològic")

    # Chunking
    fer_chunking: bool = Field(default=True, description="Dividir text en fragments")
    max_chars_chunk: int = Field(default=800, description="Mida màxima de cada chunk (era 3000, ara 800)")
    max_paraules_sense_chunk: int = Field(
        default=20000,
        description="Si el text supera aquest nombre de paraules (~120k chars), forçar chunking independentment de fer_chunking"
    )
    chunk_strategy: str = Field(default="paragraph", description="Estratègia de chunking")

    # Límits de truncat per evitar excés de tokens
    max_chars_text: int = Field(default=150000, description="Límit de caràcters del text d'entrada (per defecte 150KB)")
    max_chars_analisi: int = Field(default=10000, description="Límit de caràcters per anàlisi prèvia")
    max_chars_avaluacio: int = Field(default=8000, description="Límit de caràcters per avaluació")
    max_chars_context_memoria: int = Field(default=1500, description="Límit de caràcters per context de memòria")

    # Avaluació i refinament
    fer_avaluacio: bool = Field(default=True, description="Avaluar traduccions")
    fer_refinament: bool = Field(default=True, description="Refinar si no aprovat")
    llindars: LlindarsAvaluacio = Field(default_factory=lambda: LLINDARS_DEFAULT)
    usar_avaluador_simple: bool = Field(default=True, description="Usar avaluador simplificat (1 criteri) en lloc de 3")
    llindar_qualitat: float = Field(default=8.0, description="Llindar mínim per aprovar amb avaluador simple")

    # Completessa (cap passatge oms en silenci)
    verificar_completesa: bool = Field(
        default=True,
        description="Comprovar amb un agent que cada chunk no omet cap passatge de l'original",
    )
    max_reparacions_completesa: int = Field(
        default=1, ge=0, le=3,
        description="Intents de reparar un chunk amb omissions abans de rebutjar-lo",
    )

    # Anotació crítica
    generar_anotacions: bool = Field(default=True, description="Generar notes crítiques automàticament")
    densitat_notes: Literal["minima", "normal", "exhaustiva"] = Field(
        default="normal",
        description="Densitat de notes: minima (2-3/pàg), normal (4-6/pàg), exhaustiva (8-12/pàg)"
    )

    # Correcció normativa (LanguageTool)
    fer_correccio_normativa: bool = Field(default=True, description="Aplicar correcció normativa amb LanguageTool")
    config_corrector: ConfiguracioCorrector = Field(
        default_factory=ConfiguracioCorrector,
        description="Configuració del corrector normatiu"
    )

    # Sortida
    incloure_analisi: bool = Field(default=False, description="Incloure anàlisi a la sortida")
    incloure_historial: bool = Field(default=False, description="Incloure historial de refinament")

    # Dashboard
    mostrar_dashboard: bool = Field(default=True, description="Obrir dashboard al navegador")
    dashboard_port: int = Field(default=5050, description="Port del servidor dashboard")

    # Persistència (core)
    habilitar_persistencia: bool = Field(default=True, description="Guardar estat per poder reprendre")
    directori_obra: Path | None = Field(default=None, description="Directori de l'obra (si None, es dedueix)")

    # Validació final (core)
    habilitar_validacio_final: bool = Field(default=True, description="Validar obra abans de publicar")
    bloquejar_si_invalid: bool = Field(default=True, description="No marcar com completat si no passa validació")


class ResultatChunk(BaseModel):
    """Resultat de la traducció d'un chunk."""

    chunk_id: int
    text_original: str
    traduccio_final: str

    # Detalls opcionals
    analisi: AnalisiPreTraduccio | None = None
    avaluacio_final: FeedbackFusionat | None = None
    iteracions_refinament: int = 0
    aprovat: bool = True

    # Correcció normativa
    correccio_normativa: ResultatCorreccioNormativa | None = None

    temps_processament: float = 0.0


class ResultatPipelineV2(BaseModel):
    """Resultat complet del pipeline v2."""

    # Texts
    text_original: str
    traduccio_final: str

    # Metadades
    llengua_origen: str
    autor: str | None = None
    obra: str | None = None
    genere: str | None = None

    # Glossari
    glossari: dict[str, str] = Field(default_factory=dict)

    # Notes crítiques
    notes: list[dict] = Field(default_factory=list, description="Llista de notes crítiques generades")
    text_anotat: str | None = Field(default=None, description="Traducció amb marques [^n] inserides")

    # Chunks
    num_chunks: int = 0
    chunks_aprovats: int = 0
    chunks_refinats: int = 0
    resultats_chunks: list[ResultatChunk] = Field(default_factory=list)

    # Qualitat
    puntuacio_mitjana: float = 0.0
    requereix_revisio_humana: bool = False

    # Temps
    temps_total: float = 0.0
    temps_per_fase: dict[str, float] = Field(default_factory=dict)

    # Estat
    fase: FasePipeline = FasePipeline.COMPLETAT
    errors: list[str] = Field(default_factory=list)
    avisos: list[str] = Field(default_factory=list)

    def resum(self) -> str:
        """Retorna un resum llegible del resultat."""
        linies = [
            "═══════════════════════════════════════════════════════════════",
            "                    RESULTAT PIPELINE V2",
            "═══════════════════════════════════════════════════════════════",
            f"Obra: {self.obra or 'N/A'} ({self.autor or 'Anònim'})",
            f"Llengua: {self.llengua_origen} → català",
            f"Fase: {self.fase.value}",
            "",
            f"Chunks: {self.chunks_aprovats}/{self.num_chunks} aprovats",
            f"Refinats: {self.chunks_refinats}",
            f"Puntuació mitjana: {self.puntuacio_mitjana:.1f}/10",
            "",
            f"Temps total: {self.temps_total:.1f}s",
        ]

        if self.notes:
            linies.append(f"\nNotes crítiques: {len(self.notes)} generades")

        if self.temps_per_fase:
            linies.append("\nTemps per fase:")
            for fase, temps in self.temps_per_fase.items():
                linies.append(f"  • {fase}: {temps:.1f}s")

        if self.requereix_revisio_humana:
            linies.append("\n⚠ REQUEREIX REVISIÓ HUMANA")

        if self.avisos:
            linies.append("\nAvisos:")
            for a in self.avisos[:5]:
                linies.append(f"  • {a}")

        if self.errors:
            linies.append("\nErrors:")
            for e in self.errors[:5]:
                linies.append(f"  ✗ {e}")

        linies.append("═══════════════════════════════════════════════════════════════")

        return "\n".join(linies)


# =============================================================================
# PIPELINE V2
# =============================================================================

class PipelineV2:
    """Pipeline de traducció v2 amb avaluació dimensional i refinament iteratiu.

    Combina agents v2 (traducció, avaluació, refinament) amb agents v1
    (glossari, chunking) per oferir traduccions de qualitat professional.
    """

    def __init__(
        self,
        config: ConfiguracioPipelineV2 | None = None,
        agent_config: AgentConfig | None = None,
        corpus_path: str | None = None,
        logger: "AgentLogger | None" = None,
        on_progress: Callable[[str, float], None] | None = None,
        genere: str | None = None,
    ) -> None:
        """Inicialitza el pipeline.

        Args:
            config: Configuració del pipeline.
            agent_config: Configuració pels agents.
            corpus_path: Ruta al corpus d'exemples few-shot.
            logger: Logger per al seguiment.
            on_progress: Callback per reportar progrés (fase, percentatge).
            genere: Gènere literari. Si no es passa `agent_config`, tria el
                model de subscripció segons `subscription:<genere>` (models.conf).
        """
        if agent_config is None and genere:
            agent_config = AgentConfig(model=model_subscripcio_per_genere(genere))
        self.config = config or ConfiguracioPipelineV2()
        self.agent_config = agent_config
        self.logger = logger
        self.on_progress = on_progress

        # Agents V2
        self.analitzador = AnalitzadorPreTraduccio(agent_config, logger)
        self.traductor = TraductorEnriquit(agent_config, logger)
        self.avaluador = AvaluadorDimensional(agent_config, self.config.llindars, logger)
        self.refinador = RefinadorIteratiu(agent_config, self.config.llindars, logger)
        self.verificador_completesa = (
            VerificadorCompletesa(agent_config, logger)
            if self.config.verificar_completesa
            else None
        )

        # Selector d'exemples
        self.selector_exemples = SelectorExemplesFewShot(corpus_path)

        # Agents V1 (reutilitzats)
        self.glossarista = GlossaristaAgent(agent_config, logger)
        self.chunker = ChunkerAgent(agent_config, logger)
        self.anotador = AnotadorCriticAgent(agent_config, logger)

        # Corrector normatiu (LanguageTool)
        self.corrector_normatiu: CorrectorNormatiuAgent | None = None
        if self.config.fer_correccio_normativa:
            self.corrector_normatiu = CorrectorNormatiuAgent(
                config=agent_config,
                configuracio=self.config.config_corrector,
                logger=logger,
            )

        # Dashboard
        self.dashboard: "TranslationDashboard | None" = None
        if DASHBOARD_AVAILABLE and self.config.mostrar_dashboard:
            self.dashboard = global_dashboard

        # Core: Persistència i memòria contextual
        self.estat: EstatPipeline | None = None
        self.memoria: MemoriaContextual = MemoriaContextual()

    # =========================================================================
    # MÈTODES AUXILIARS CORE
    # =========================================================================

    @staticmethod
    def _crear_slug(text: str) -> str:
        """Converteix text a slug per noms de carpeta."""
        text = unicodedata.normalize("NFKD", text.lower())
        text = re.sub(r"[^\w\s-]", "", text)
        text = re.sub(r"[-\s]+", "-", text).strip("-")
        return text[:50]  # Limitar longitud

    def _inicialitzar_estat(self, autor: str, titol: str, llengua: str) -> bool:
        """Inicialitza o carrega estat existent.

        Args:
            autor: Nom de l'autor.
            titol: Títol de l'obra.
            llengua: Llengua original.

        Returns:
            True si és una represa de sessió anterior, False si és nova.
        """
        if not self.config.habilitar_persistencia:
            return False

        # Determinar directori obra
        if self.config.directori_obra:
            obra_dir = Path(self.config.directori_obra)
        else:
            # Crear slug via author_resolver per evitar duplicats
            slug_autor = _resolve_author_canonical(autor or "desconegut")
            slug_titol = self._crear_slug(titol or "sense-titol")
            obra_dir = Path("obres") / slug_autor / slug_titol

        obra_dir.mkdir(parents=True, exist_ok=True)

        self.estat = EstatPipeline(obra_dir, autor or "Desconegut", titol or "Sense títol", llengua)

        # Intentar carregar estat existent
        if self.estat.existeix():
            if self.estat.carregar():
                print(f"[Pipeline] Reprenent sessió: {self.estat.sessio_id}")
                print(f"[Pipeline] Fases completades: {self.estat.fases_completades}")
                return True

        return False

    def _guardar_estat_amb_memoria(self) -> None:
        """Guarda l'estat incloent la memòria contextual."""
        if self.estat:
            # La memòria es guarda per separat al fitxer .memoria_contextual.json
            memoria_path = self.estat.obra_dir / ".memoria_contextual.json"
            memoria_path.write_text(
                json.dumps(self.memoria.exportar(), indent=2, ensure_ascii=False),
                encoding="utf-8"
            )
            self.estat.guardar()

    def _netejar_json_traduccio(self, text: str) -> str:
        """Neteja qualsevol JSON residual d'una traducció.

        Aquesta funció és crítica per evitar que JSON malformat
        acabi a les traduccions finals.

        Args:
            text: Text que pot contenir JSON residual.

        Returns:
            Text net sense JSON.
        """
        if not text or not isinstance(text, str):
            return text or ""

        # 0. Blocs de metadades amb qualsevol tipus de tanca (```json, '`'json…):
        #    els patrons de sota només reconeixen les tanques ben formades.
        text_net = netejar_metadades(text)

        # 1. Si el text sencer és JSON vàlid amb camp "traduccio", extreure'l
        try:
            data = json.loads(text_net.strip())
            if isinstance(data, dict) and "traduccio" in data:
                traduccio = data["traduccio"]
                # Desescapar si cal
                if isinstance(traduccio, str):
                    text_net = traduccio.replace("\\n", "\n").replace('\\"', '"')
        except (json.JSONDecodeError, TypeError):
            pass

        # 2. Eliminar blocs JSON incrustats (patró: { "traduccio": "...", ... })
        # Patró per trobar JSON amb camp "traduccio"
        json_patterns = [
            # Bloc de codi ```json { ... "traduccio": ... } ```
            r"```(?:json|JSON)?\s*\{[^}]*\"traduccio\"[^}]*(?:\{[^}]*\}[^}]*)*\}\s*```",
            # Bloc de codi ```json … ``` (p. ex. l'array de «canvis aplicats»
            # que el refinador pot retornar en lloc del text traduït)
            r"```json\s*[\s\S]*?```",
            # Tanca anònima ``` amb contingut JSON (comença per [ o {)
            r"```\s*[\[\{][\s\S]*?```",
            # { "traduccio": "...", "decisions_clau": [...], ... }
            r'\{\s*"traduccio":\s*"(?:[^"\\]|\\.)*"[^}]*(?:"decisions_clau"[^}]*)?(?:"termes_preservats"[^}]*)?(?:"confianca"[^}]*)?(?:"avisos"[^}]*)*\}\.?',
            # Camp "traduccio" sol (sense claus envolvents) - IMPORTANT per casos parcials
            r'^\s*"traduccio":\s*"(?:[^"\\]|\\.)*"\s*,?\s*$',
            # Blocs JSON parcials amb decisions_clau, termes_preservats, etc.
            r'^\s*"decisions_clau":\s*\[[^\]]*\]\s*,?\s*$',
            r'^\s*"termes_preservats":\s*\{[^}]*\}\s*,?\s*$',
            r'^\s*"confianca":\s*[\d.]+\s*,?\s*$',
            r'^\s*"avisos":\s*\[[^\]]*\]\s*,?\s*$',
            r'^\s*"recursos_adaptats":\s*\[[^\]]*\]\s*,?\s*$',
            r'^\s*"notes_traductor":\s*\[[^\]]*\]\s*,?\s*$',
            # Versions inline (sense ^ i $)
            r'\s*"decisions_clau":\s*\[[^\]]*\]\s*,?',
            r'\s*"termes_preservats":\s*\{[^}]*\}\s*,?',
            r'\s*"confianca":\s*[\d.]+\s*,?',
            r'\s*"avisos":\s*\[[^\]]*\]\s*,?',
            r'\s*"recursos_adaptats":\s*\[[^\]]*\]\s*,?',
            r'\s*"notes_traductor":\s*\[[^\]]*\]\s*,?',
            # Objectes buits i claus soltes
            r'\{\s*\}',
            r'^\s*[\{\}]\.?\s*$',
        ]

        for pattern in json_patterns:
            try:
                matches = list(re.finditer(pattern, text_net, re.DOTALL | re.MULTILINE))
                for match in reversed(matches):  # Reversed per no afectar índexs
                    # Intentar extreure la traducció del match si és JSON complet
                    match_text = match.group()
                    try:
                        # Netejar la tanca de codi del match, si n'hi ha (```json … ```)
                        clean_match = re.sub(r'^\s*```(?:json|JSON)?\s*', '', match_text)
                        clean_match = re.sub(r'\s*```\s*$', '', clean_match).strip()
                        if clean_match.endswith("."):
                            clean_match = clean_match[:-1]
                        if clean_match.startswith("{") and clean_match.endswith("}"):
                            match_data = json.loads(clean_match)
                            if isinstance(match_data, dict) and "traduccio" in match_data:
                                # Substituir pel contingut de traduccio
                                traduccio_extraida = match_data["traduccio"]
                                if isinstance(traduccio_extraida, str):
                                    traduccio_extraida = traduccio_extraida.replace("\\n", "\n")
                                    text_net = text_net[:match.start()] + traduccio_extraida + text_net[match.end():]
                                    continue
                    except (json.JSONDecodeError, TypeError):
                        pass
                    # Si no podem extreure, simplement eliminar
                    text_net = text_net[:match.start()] + text_net[match.end():]
            except re.error:
                continue

        # 3. Netejar línies que només contenen caràcters JSON o camps JSON
        lines = text_net.split('\n')
        cleaned_lines = []
        json_field_pattern = re.compile(
            r'^\s*"(traduccio|decisions_clau|termes_preservats|confianca|avisos|'
            r'recursos_adaptats|notes_traductor)":\s*'
        )
        for line in lines:
            stripped = line.strip()
            # Saltar línies buides o amb només puntuació JSON
            if stripped in ['', '{', '}', '[', ']', ',', '}.', '{}.', '}.']:
                continue
            if re.match(r'^[\s\{\}\[\],:"\.]+$', stripped):
                continue
            # Saltar línies que són camps JSON (comencen amb "camp":)
            if json_field_pattern.match(stripped):
                continue
            # Saltar línies que comencen amb claus JSON i acaben amb ,
            if stripped.startswith('"') and ':' in stripped and (stripped.endswith(',') or stripped.endswith(']') or stripped.endswith('}')):
                continue
            # Saltar línies que són només arrays o objectes tancats
            if re.match(r'^\s*[\[\]{}]+\.?\s*$', stripped):
                continue
            cleaned_lines.append(line)

        text_net = '\n'.join(cleaned_lines)

        # 4. Netejar múltiples línies buides
        text_net = re.sub(r'\n{3,}', '\n\n', text_net)

        return text_net.strip()

    def _guardar_traduccio_chunk(
        self, chunk_id: str, traduccio: str, original: str | None = None
    ) -> bool:
        """Guarda la traducció d'un chunk per poder reprendre sessions.

        IMPORTANT: Neteja qualsevol metadada residual abans de guardar i **no
        guarda mai** contingut buit, que sigui només metadades (JSON intern del
        refinador) o que estigui **tallat** (vegeu `detectar_truncament`): si el
        contingut no serveix, s'esborra la clau perquè el chunk es torni a
        traduir en una execució posterior.

        Args:
            chunk_id: Identificador del chunk (``chunk_3``…).
            traduccio: Traducció obtinguda.
            original: Text original del chunk (per comprovar que no estigui tallat).

        Returns:
            True si s'ha desat una traducció utilitzable; False altrament.
        """
        if not self.estat:
            return False

        text_a_guardar, motiu = netejar_i_validar(traduccio)

        if motiu is None and original is not None:
            motiu = detectar_truncament(original, text_a_guardar)

        chunks_path = self.estat.obra_dir / ".chunks_traduïts.json"
        chunks_data: dict = {}
        if chunks_path.exists():
            try:
                chunks_data = json.loads(chunks_path.read_text(encoding="utf-8"))
            except Exception:
                pass

        if motiu is not None or not text_a_guardar.strip():
            if chunk_id in chunks_data:
                del chunks_data[chunk_id]
                chunks_path.write_text(
                    json.dumps(chunks_data, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            if self.logger:
                self.logger.log_warning(
                    "Pipeline", f"Chunk {chunk_id} NO s'ha desat: {motiu or 'contingut buit'}"
                )
            print(f"[Pipeline] Chunk {chunk_id} no s'ha desat: {motiu or 'contingut buit'}")
            return False

        chunks_data[chunk_id] = text_a_guardar
        chunks_path.write_text(
            json.dumps(chunks_data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return True

    def _carregar_traduccio_chunk(
        self, chunk_id: str, original: str | None = None
    ) -> str | None:
        """Carrega la traducció d'un chunk guardat prèviament.

        Neteja el contingut i el descarta si no és text de traducció (metadades
        internes, marques d'error, buit) o si està **tallat** respecte de
        l'original: en aquest darrer cas el chunk es tornarà a traduir.

        Args:
            chunk_id: Identificador del chunk.
            original: Text original del chunk, si es coneix.
        """
        if not self.estat:
            return None
        chunks_path = self.estat.obra_dir / ".chunks_traduïts.json"
        if not chunks_path.exists():
            return None
        try:
            chunks_data = json.loads(chunks_path.read_text(encoding="utf-8"))
            traduccio = chunks_data.get(chunk_id)
            if not isinstance(traduccio, str):
                return None
            neta, motiu = netejar_i_validar(traduccio)
            if motiu is None and original is not None:
                motiu = detectar_truncament(original, neta)
            if motiu is not None or not neta.strip():
                if self.logger:
                    self.logger.log_warning(
                        "Pipeline",
                        f"Chunk {chunk_id} descartat de la represa: {motiu or 'contingut buit'}",
                    )
                print(f"[Pipeline] Chunk {chunk_id} descartat de la represa: {motiu or 'contingut buit'}")
                return None
            if neta != traduccio and self.logger:
                self.logger.log_warning(
                    "Pipeline",
                    f"Chunk {chunk_id}: tretes metadades filtrades de la traducció desada",
                )
            return neta
        except Exception:
            return None

    def _carregar_memoria(self) -> None:
        """Carrega la memòria contextual si existeix."""
        if not self.estat:
            return

        memoria_path = self.estat.obra_dir / ".memoria_contextual.json"
        if memoria_path.exists():
            try:
                dades = json.loads(memoria_path.read_text(encoding="utf-8"))
                self.memoria.importar(dades)
                print(f"[Pipeline] Memòria contextual carregada: {self.memoria.num_traduccions} traduccions")
            except Exception as e:
                print(f"[Pipeline] Error carregant memòria: {e}")

    def _validar_final(self) -> bool:
        """Executa validació final.

        Returns:
            True si pot publicar, False altrament.
        """
        if not self.config.habilitar_validacio_final:
            return True

        if not self.estat or not self.estat.obra_dir:
            print("[Pipeline] No es pot validar sense directori d'obra")
            return True  # No bloquejar si no hi ha persistència

        print("[Pipeline] Executant validació final...")
        validador = ValidadorFinal(self.estat.obra_dir)
        resultat = validador.validar(self.memoria)

        # Mostrar informe breu
        print(f"[Pipeline] Validació: {resultat.puntuacio:.1f}% - ", end="")
        if resultat.pot_publicar:
            print("✓ Pot publicar")
        else:
            print(f"✗ {resultat.errors_critics} errors crítics")
            if self.config.bloquejar_si_invalid:
                print("[Pipeline] ⚠️ Publicació bloquejada - corregeix els errors primer")
                print(validador.generar_informe(resultat))

        return resultat.pot_publicar

    @classmethod
    def reprendre(cls, obra_dir: Path, config: ConfiguracioPipelineV2 | None = None) -> "PipelineV2":
        """Crea un pipeline i prepara per carregar l'estat existent.

        Args:
            obra_dir: Directori de l'obra a reprendre.
            config: Configuració opcional.

        Returns:
            Instància de PipelineV2 preparada per reprendre.
        """
        config = config or ConfiguracioPipelineV2()
        config.directori_obra = obra_dir
        config.habilitar_persistencia = True

        pipeline = cls(config)
        return pipeline

    def _reportar_progres(self, fase: str, percentatge: float) -> None:
        """Reporta el progrés si hi ha callback."""
        if self.on_progress:
            self.on_progress(fase, percentatge)

    def traduir(
        self,
        text: str,
        llengua_origen: str = "llatí",
        autor: str | None = None,
        obra: str | None = None,
        genere: str | None = None,
        glossari_existent: dict[str, str] | None = None,
    ) -> ResultatPipelineV2:
        """Executa el pipeline complet de traducció.

        Args:
            text: Text original a traduir.
            llengua_origen: Llengua del text original.
            autor: Autor de l'obra (opcional).
            obra: Títol de l'obra (opcional).
            genere: Gènere literari (opcional, es detectarà).
            glossari_existent: Glossari previ a reutilitzar (opcional).

        Returns:
            ResultatPipelineV2 amb la traducció i metadades.
        """
        temps_inici = time.time()
        temps_fases: dict[str, float] = {}
        errors: list[str] = []
        avisos: list[str] = []

        # ═══════════════════════════════════════════════════════════════
        # VALIDACIÓ PRE-TRADUCCIÓ
        # ═══════════════════════════════════════════════════════════════
        validacio = validar_text_entrada(text, llengua_origen, max_chars=self.config.max_chars_text)

        # Processar missatges de validació
        for severity, msg in validacio.messages:
            if severity == SeverityLevel.ERROR:
                errors.append(msg)
            elif severity == SeverityLevel.WARNING:
                avisos.append(msg)

        # Si hi ha errors crítics, retornar immediatament
        if validacio.has_errors():
            return ResultatPipelineV2(
                text_original=text,
                traduccio_final="",
                llengua_origen=llengua_origen,
                autor=autor,
                obra=obra,
                genere=genere,
                temps_total=round(time.time() - temps_inici, 2),
                fase=FasePipeline.ERROR,
                errors=errors,
                avisos=avisos,
            )

        # Netejar text si hi ha warnings de caràcters problemàtics
        if validacio.has_warnings():
            text = netejar_text(text)

        # ═══════════════════════════════════════════════════════════════
        # CHUNKING FORÇAT PER OBRES LLARGUES
        # ═══════════════════════════════════════════════════════════════
        paraules_text = len(text.split())
        if paraules_text > self.config.max_paraules_sense_chunk and not self.config.fer_chunking:
            print(f"[CHUNKING FORÇAT] Obra de {paraules_text} paraules > llindar de {self.config.max_paraules_sense_chunk}")
            self.config.fer_chunking = True

        # ═══════════════════════════════════════════════════════════════
        # INICIALITZAR ESTAT PERSISTENT (CORE)
        # ═══════════════════════════════════════════════════════════════
        es_represa = self._inicialitzar_estat(
            autor=autor or "Desconegut",
            titol=obra or "Sense títol",
            llengua=llengua_origen
        )

        if es_represa:
            self._carregar_memoria()
            avisos.append(f"Reprenent sessió anterior: {self.estat.sessio_id}")

        # ═══════════════════════════════════════════════════════════════
        # INICIAR DASHBOARD
        # ═══════════════════════════════════════════════════════════════
        if self.dashboard and self.config.mostrar_dashboard:
            self.dashboard.port = self.config.dashboard_port
            self.dashboard.start(
                obra=obra or "Sense títol",
                autor=autor or "Desconegut",
                llengua=llengua_origen,
                open_browser=True
            )
            self.dashboard.log_info("Pipeline", f"Iniciant traducció de '{obra or 'text'}'...")

        try:
            # ═══════════════════════════════════════════════════════════════
            # FASE 0: INVESTIGACIÓ
            # ═══════════════════════════════════════════════════════════════
            fase_investigacio_completada = (
                self.estat and "investigacio" in self.estat.fases_completades
            )

            if fase_investigacio_completada:
                print("[Pipeline] Fase investigació ja completada, saltant...")
                if self.dashboard:
                    self.dashboard.log_info("Pipeline", "Investigació ja completada (represa)")
            elif self.config.fer_investigacio:
                self._reportar_progres("Investigació", 0.0)
                if self.dashboard:
                    self.dashboard.set_stage("investigant")
                    self.dashboard.log_info("Investigador", "Investigant autor i obra...")

                if self.estat:
                    self.estat.iniciar_fase("investigacio")

                temps_fase = time.time()
                try:
                    investigador = InvestigadorAgent(self.agent_config, self.logger)
                    informe = investigador.investigar(
                        autor=autor or "Desconegut",
                        obra=obra or "Sense títol",
                        llengua_origen=llengua_origen,
                        text_mostra=text[:500],  # Primers 500 chars com a mostra
                        memoria=self.memoria,
                    )
                    temps_fases["investigacio"] = time.time() - temps_fase

                    if self.dashboard:
                        self.dashboard.log_success(
                            "Investigador",
                            f"Investigació completada - Fiabilitat: {informe.fiabilitat}/10"
                        )

                except Exception as e:
                    avisos.append(f"Error en investigació: {e}")
                    temps_fases["investigacio"] = time.time() - temps_fase
                    if self.dashboard:
                        self.dashboard.log_warning("Investigador", f"Error: {e}")
                    if self.estat:
                        self.estat.registrar_warning(f"Error investigació: {e}")

                # Marcar fase completada
                if self.estat:
                    self.estat.completar_fase("investigacio")
                    self._guardar_estat_amb_memoria()

            self._reportar_progres("Investigació", 1.0)

            # ═══════════════════════════════════════════════════════════════
            # FASE 1: GLOSSARI
            # ═══════════════════════════════════════════════════════════════
            glossari = glossari_existent or {}

            # Comprovar si ja està completada (represa)
            fase_glossari_completada = (
                self.estat and "glossari" in self.estat.fases_completades
            )

            if fase_glossari_completada:
                print("[Pipeline] Fase glossari ja completada, saltant...")
                if self.dashboard:
                    self.dashboard.log_info("Pipeline", "Glossari ja completat (represa)")
            else:
                self._reportar_progres("Glossari", 0.0)
                if self.dashboard:
                    self.dashboard.set_stage("glossari")
                    self.dashboard.log_info("Glossarista", "Creant glossari terminològic...")

                if self.estat:
                    self.estat.iniciar_fase("glossari")

                if self.config.crear_glossari and not glossari_existent:
                    temps_fase = time.time()
                    try:
                        glossari = self._crear_glossari(text, llengua_origen, genere)
                        temps_fases["glossari"] = time.time() - temps_fase
                        if self.dashboard:
                            self.dashboard.log_success("Glossarista", f"Glossari creat amb {len(glossari)} termes")

                        # Registrar termes a la memòria contextual
                        for terme, traduccio in glossari.items():
                            self.memoria.registrar_traduccio(
                                original=terme,
                                traduccio=traduccio,
                                justificacio="Glossari inicial",
                                chunk_id="glossari"
                            )

                    except Exception as e:
                        avisos.append(f"Error creant glossari: {e}")
                        temps_fases["glossari"] = time.time() - temps_fase
                        if self.dashboard:
                            self.dashboard.log_warning("Glossarista", f"Error creant glossari: {e}")
                        if self.estat:
                            self.estat.registrar_warning(f"Error glossari: {e}")

                # Marcar fase completada i guardar
                if self.estat:
                    self.estat.completar_fase("glossari")
                    self._guardar_estat_amb_memoria()

            self._reportar_progres("Glossari", 1.0)

            # ═══════════════════════════════════════════════════════════════
            # FASE 2: CHUNKING
            # ═══════════════════════════════════════════════════════════════
            fase_chunking_completada = (
                self.estat and "chunking" in self.estat.fases_completades
            )

            if fase_chunking_completada:
                print("[Pipeline] Fase chunking ja completada, saltant...")
                # Recalcular chunks per tenir-los disponibles
                if self.config.fer_chunking and len(text) > self.config.max_chars_chunk:
                    chunks = self._dividir_en_chunks(text, llengua_origen)
                else:
                    chunks = [text]
                if self.dashboard:
                    self.dashboard.log_info("Pipeline", "Chunking ja completat (represa)")
            else:
                self._reportar_progres("Chunking", 0.0)
                if self.dashboard:
                    self.dashboard.set_stage("chunking")
                    self.dashboard.log_info("Chunker", "Dividint text en fragments...")

                if self.estat:
                    self.estat.iniciar_fase("chunking")

                temps_fase = time.time()

                if self.config.fer_chunking and len(text) > self.config.max_chars_chunk:
                    chunks = self._dividir_en_chunks(text, llengua_origen)
                else:
                    chunks = [text]

                temps_fases["chunking"] = time.time() - temps_fase

                # Registrar chunks a l'estat
                if self.estat:
                    chunk_ids = [f"chunk_{i+1}" for i in range(len(chunks))]
                    self.estat.registrar_chunks(chunk_ids)
                    self.estat.completar_fase("chunking")
                    self._guardar_estat_amb_memoria()

            self._reportar_progres("Chunking", 1.0)

            if self.dashboard:
                self.dashboard.log_success("Chunker", f"Text dividit en {len(chunks)} chunks")
                self.dashboard.set_chunks(len(chunks))

            # ═══════════════════════════════════════════════════════════════
            # GUARDA: la fragmentació ha de coincidir amb la de la represa
            # ═══════════════════════════════════════════════════════════════
            # El chunker és un agent LLM: dues execucions poden fragmentar el
            # mateix text de maneres diferents. Si els chunks no coincideixen,
            # reutilitzar les traduccions desades per índex barreja fragments
            # (text duplicat i desordenat). En aquest cas es descarta la caché.
            empremtes_chunks = [
                hashlib.sha1(c.encode("utf-8")).hexdigest()[:12] for c in chunks
            ]
            if self.estat:
                ids_chunks = [f"chunk_{k + 1}" for k in range(len(chunks))]
                if self.estat.chunks_completats > 0:
                    empremtes_desades = self.estat.empremtes_chunks()
                    if empremtes_desades != empremtes_chunks:
                        avis = (
                            "La fragmentació d'aquesta execució no coincideix amb la de "
                            f"la sessió desada ({len(empremtes_desades)} → "
                            f"{len(empremtes_chunks)} chunks): es descarta la caché de "
                            "traduccions per índex per evitar barrejar fragments."
                        )
                        print(f"[Pipeline] {avis}")
                        avisos.append(avis)
                        self.estat.registrar_warning(avis)
                        self.estat.reiniciar_chunks(ids_chunks, empremtes_chunks)
                        chunks_pendents = set()
                else:
                    # Fragmentació nova: deixar-ne constància per a futures represes.
                    self.estat.registrar_chunks(ids_chunks, empremtes_chunks)

            # ═══════════════════════════════════════════════════════════════
            # FASE 3: TRADUCCIÓ DE CHUNKS
            # ═══════════════════════════════════════════════════════════════
            if self.estat:
                self.estat.iniciar_fase("traduccio")

            resultats_chunks: list[ResultatChunk] = []
            puntuacions: list[float] = []
            chunks_truncats: list[int] = []
            chunks_incomplets: list[int] = []

            # Obtenir chunks pendents (per represes)
            chunks_pendents = set()
            if self.estat:
                chunks_pendents = set(self.estat.obtenir_chunks_pendents())

            for i, chunk in enumerate(chunks):
                chunk_id = f"chunk_{i+1}"

                # Saltar chunks ja completats (represa)
                if self.estat and chunk_id not in chunks_pendents and self.estat.chunks_completats > 0:
                    # Intentar carregar la traducció guardada
                    traduccio_guardada = self._carregar_traduccio_chunk(chunk_id, chunk)
                    if traduccio_guardada:
                        print(f"[Pipeline] Chunk {i+1} recuperat de sessió anterior")
                        resultats_chunks.append(ResultatChunk(
                            chunk_id=i + 1,
                            text_original=chunk,
                            traduccio_final=traduccio_guardada,
                            aprovat=True,
                        ))
                        continue
                    else:
                        # No es pot recuperar la traducció, re-traduir
                        print(f"[Pipeline] Chunk {i+1} marcat com completat però sense traducció guardada, re-traduint...")

                progres_chunk = i / len(chunks)
                self._reportar_progres(f"Traduint chunk {i+1}/{len(chunks)}", progres_chunk)

                # Marcar chunk en curs
                if self.estat:
                    self.estat.iniciar_chunk(chunk_id)

                temps_chunk = time.time()

                try:
                    # Dashboard: chunk en processament
                    if self.dashboard:
                        self.dashboard.update_chunk(i, "analitzant")
                        self.dashboard.log_info("Pipeline", f"Processant chunk {i+1}/{len(chunks)}...")

                    resultat_chunk = self._processar_chunk(
                        chunk_id=i + 1,
                        text_chunk=chunk,
                        llengua_origen=llengua_origen,
                        autor=autor,
                        obra=obra,
                        genere=genere,
                        glossari=glossari,
                        chunk_index=i,  # Per actualitzar dashboard
                    )
                    resultat_chunk.temps_processament = time.time() - temps_chunk

                    # Control del contingut: mai donar per bona una traducció buida,
                    # amb metadades internes (JSON del refinador) filtrades o tallada.
                    traduccio_neta, motiu = netejar_i_validar(resultat_chunk.traduccio_final)
                    resultat_chunk.traduccio_final = traduccio_neta
                    # Guarda estructural: un chunk que acaba a mitja frase no es
                    # pot publicar ni desar (es retraduirà).
                    if motiu is None:
                        motiu = detectar_truncament(chunk, traduccio_neta)
                        if motiu is not None:
                            chunks_truncats.append(i + 1)
                            if os.environ.get("ARION_DEBUG_CHUNK"):
                                print(
                                    f"[DEBUG] chunk {i+1} ORIGINAL_TAIL={chunk[-300:]!r}\n"
                                    f"[DEBUG] chunk {i+1} TRAD_TAIL={traduccio_neta[-400:]!r}"
                                )

                    # Completessa: `detectar_truncament` no veu una traducció que
                    # acaba amb punt però ha perdut un passatge sencer a dins
                    # (cas de germania: caps. VIII, XIV i XLVI). Això ho mira un
                    # agent, i si hi ha omissions amb cos intenta reparar-les.
                    if motiu is None and self.verificador_completesa:
                        traduccio_neta, veredicte = self._verificar_i_reparar_completesa(
                            chunk, traduccio_neta, chunk_index=i
                        )
                        resultat_chunk.traduccio_final = traduccio_neta
                        if veredicte is not None and not veredicte.pot_publicar:
                            chunks_incomplets.append(i + 1)
                            motiu = f"hi falta contingut de l'original — {veredicte.resum()}"

                    if motiu is not None:
                        resultat_chunk.aprovat = False
                        error_msg = f"Chunk {i+1} amb contingut no utilitzable: {motiu}"
                        errors.append(error_msg)
                        if self.logger:
                            self.logger.log_warning("Pipeline", error_msg)
                        if self.dashboard:
                            self.dashboard.log_error("Pipeline", error_msg)

                    resultats_chunks.append(resultat_chunk)

                    # Guardar traducció del chunk per poder reprendre sessions
                    # (retorna False si el contingut no és utilitzable o està
                    # tallat: aleshores el chunk NO es marca com a completat i
                    # es repetirà).
                    desat = self._guardar_traduccio_chunk(
                        chunk_id, resultat_chunk.traduccio_final, chunk
                    )

                    if resultat_chunk.avaluacio_final:
                        puntuacio = resultat_chunk.avaluacio_final.puntuacio_global
                        puntuacions.append(puntuacio)
                        # Dashboard: chunk completat amb qualitat
                        if self.dashboard:
                            self.dashboard.update_chunk(
                                i, "completat",
                                quality=puntuacio,
                                iterations=resultat_chunk.iteracions_refinament
                            )
                            self.dashboard.log_success(
                                "Pipeline",
                                f"Chunk {i+1} completat - Qualitat: {puntuacio:.1f}/10"
                            )

                        # Guardar estat després de cada chunk
                        if self.estat and desat:
                            self.estat.completar_chunk(chunk_id, qualitat=puntuacio)
                            self._guardar_estat_amb_memoria()

                    else:
                        # Chunk sense avaluació
                        if self.dashboard:
                            self.dashboard.update_chunk(i, "completat", quality=7.5, iterations=0)
                            self.dashboard.log_success("Pipeline", f"Chunk {i+1} completat")

                        # Guardar estat sense puntuació
                        if self.estat and desat:
                            self.estat.completar_chunk(chunk_id, qualitat=7.5)
                            self._guardar_estat_amb_memoria()

                except ContentFilterError:
                    # Error de filtratge de contingut: suggerir chunks més petits
                    error_msg = (
                        f"Chunk {i+1} bloquejat per filtratge de contingut. "
                        f"Prova amb max_chars_chunk més petit (actual: {self.config.max_chars_chunk})"
                    )
                    errors.append(error_msg)
                    avisos.append(
                        "El text conté contingut que activa filtres de seguretat. "
                        "Considereu dividir-lo en fragments més petits o revisar el text."
                    )
                    if self.dashboard:
                        self.dashboard.update_chunk(i, "completat", quality=0, iterations=0)
                        self.dashboard.log_error("Pipeline", error_msg)
                    resultats_chunks.append(ResultatChunk(
                        chunk_id=i + 1,
                        text_original=chunk,
                        traduccio_final="[FILTRE DE CONTINGUT: Fragment massa sensible]",
                        aprovat=False,
                    ))

                    # Registrar error a l'estat
                    if self.estat:
                        self.estat.registrar_error(error_msg)
                        self.estat.completar_chunk(chunk_id, qualitat=0.0)
                        self._guardar_estat_amb_memoria()

                except Exception as e:
                    errors.append(f"Error en chunk {i+1}: {e}")
                    if self.dashboard:
                        self.dashboard.update_chunk(i, "completat", quality=0, iterations=0)
                        self.dashboard.log_error("Pipeline", f"Error en chunk {i+1}: {e}")
                    # Crear resultat amb traducció buida per mantenir ordre
                    resultats_chunks.append(ResultatChunk(
                        chunk_id=i + 1,
                        text_original=chunk,
                        traduccio_final=f"[ERROR: {e}]",
                        aprovat=False,
                    ))

                    # Registrar error a l'estat, però NO donar el chunk per
                    # completat: si la crida ha fallat (429 de la subscripció,
                    # timeout…) no s'ha desat cap traducció i el chunk s'ha de
                    # reprendre. Marcar-lo com a completat feia que una represa
                    # el saltés i publicava l'obra amb forats silenciosos
                    # (cas de «Humà, massa humà», 2026-10-22).
                    if self.estat:
                        self.estat.registrar_error(f"Error chunk {i+1}: {e}")
                        self._guardar_estat_amb_memoria()

            # Marcar fase traducció completada
            if self.estat:
                self.estat.completar_fase("traduccio")
                self._guardar_estat_amb_memoria()

            temps_fases["traduccio"] = sum(r.temps_processament for r in resultats_chunks)

            # ═══════════════════════════════════════════════════════════════
            # GUARDA: cap chunk tallat o incomplet pot arribar a la fusió
            # ═══════════════════════════════════════════════════════════════
            # Un chunk tallat (la traducció s'atura a mitja frase) o amb omissions
            # de contingut no s'ha desat a la caché i es tornarà a traduir a la
            # propera execució. Publicar-lo faria perdre contingut de l'original en
            # silenci (cas de germania, 2026-10-15), així que aquí s'atura el
            # pipeline SENSE escriure res.
            if chunks_truncats or chunks_incomplets:
                trossos = []
                if chunks_truncats:
                    trossos.append(
                        "chunks tallats (la traducció s'atura a mitja frase): "
                        + ", ".join(f"chunk_{c}" for c in chunks_truncats)
                    )
                if chunks_incomplets:
                    trossos.append(
                        "chunks amb omissions de contingut: "
                        + ", ".join(f"chunk_{c}" for c in chunks_incomplets)
                    )
                missatge = "No es publica res — " + "; ".join(trossos)
                errors.append(missatge)
                print(f"[Pipeline] {missatge}")
                if self.estat:
                    self.estat.registrar_error(missatge)
                    self._guardar_estat_amb_memoria()
                return ResultatPipelineV2(
                    text_original=text,
                    traduccio_final="",
                    llengua_origen=llengua_origen,
                    autor=autor,
                    obra=obra,
                    genere=genere,
                    num_chunks=len(chunks),
                    chunks_aprovats=sum(1 for r in resultats_chunks if r.aprovat),
                    temps_total=round(time.time() - temps_inici, 2),
                    fase=FasePipeline.ERROR,
                    errors=errors,
                    avisos=avisos,
                )

            # ═══════════════════════════════════════════════════════════════
            # FASE 4: FUSIÓ
            # ═══════════════════════════════════════════════════════════════
            self._reportar_progres("Fusionant", 0.5)
            if self.dashboard:
                self.dashboard.set_stage("fusionant")
                self.dashboard.log_info("Pipeline", "Fusionant traduccions...")

            temps_fase = time.time()

            traduccio_final = self._fusionar_chunks(resultats_chunks)

            temps_fases["fusio"] = time.time() - temps_fase
            self._reportar_progres("Fusionant", 1.0)

            # ═══════════════════════════════════════════════════════════════
            # FASE 5: ANOTACIÓ CRÍTICA
            # ═══════════════════════════════════════════════════════════════
            notes_generades: list[dict] = []
            text_anotat: str | None = None

            fase_anotacio_completada = (
                self.estat and "anotacio" in self.estat.fases_completades
            )

            if fase_anotacio_completada:
                print("[Pipeline] Fase anotació ja completada, saltant...")
                if self.dashboard:
                    self.dashboard.log_info("Pipeline", "Anotació ja completada (represa)")
            elif self.config.generar_anotacions:
                self._reportar_progres("Anotant", 0.0)
                if self.dashboard:
                    self.dashboard.set_stage("anotant")
                    self.dashboard.log_info("Anotador", "Generant notes crítiques...")

                if self.estat:
                    self.estat.iniciar_fase("anotacio")

                temps_fase = time.time()
                anotacio_ok = False
                try:
                    notes_generades, text_anotat = self._generar_anotacions(
                        traduccio=traduccio_final,
                        text_original=text,
                        llengua_origen=llengua_origen,
                        genere=genere,
                    )
                    anotacio_ok = True
                    temps_fases["anotacio"] = time.time() - temps_fase

                    if self.dashboard:
                        self.dashboard.log_success(
                            "Anotador",
                            f"Generades {len(notes_generades)} notes crítiques"
                        )

                    # Guardar notes.md si hi ha persistència
                    if self.estat and notes_generades:
                        self._guardar_notes_md(notes_generades)

                except Exception as e:
                    avisos.append(f"Error generant anotacions: {e}")
                    temps_fases["anotacio"] = time.time() - temps_fase
                    if self.dashboard:
                        self.dashboard.log_warning("Anotador", f"Error: {e}")
                    if self.estat:
                        self.estat.registrar_warning(f"Error anotació: {e}")

                # Marcar fase completada només si l'anotació ha anat bé; si ha petat
                # (p. ex. 429), la fase queda pendent i una represa la reintenta.
                if self.estat:
                    if anotacio_ok:
                        self.estat.completar_fase("anotacio")
                        self._guardar_estat_amb_memoria()
                    else:
                        avisos.append(
                            "Fase anotació NO marcada com a completada (error): es reintentarà"
                        )

                self._reportar_progres("Anotant", 1.0)

            # Actualitzar traducció final amb marques si s'han generat notes.
            # L'anotador rep la traducció SENCERA en un sol prompt; en obres molt
            # llargues sovint torna només una mostra condensada («text_anotat» amb
            # elisions «[…]»). Si la resposta és molt més curta que la traducció,
            # no la substituïm: es queden les notes soles i el text complet.
            if text_anotat:
                ratio_anotat = len(text_anotat) / max(len(traduccio_final), 1)
                if ratio_anotat >= LLINDAR_ANOTAT_COMPLET:
                    traduccio_final = text_anotat
                else:
                    msg = (
                        f"text_anotat descartat: només {ratio_anotat:.0%} de la "
                        f"traducció ({len(text_anotat)} vs {len(traduccio_final)} caràcters); "
                        "es conserva el text complet sense marques"
                    )
                    print(f"[Anotador] AVÍS: {msg}")
                    avisos.append(msg)
                    if self.dashboard:
                        self.dashboard.log_warning("Anotador", msg)

            # ═══════════════════════════════════════════════════════════════
            # RESULTAT FINAL
            # ═══════════════════════════════════════════════════════════════
            chunks_aprovats = sum(1 for r in resultats_chunks if r.aprovat)
            chunks_refinats = sum(1 for r in resultats_chunks if r.iteracions_refinament > 0)
            puntuacio_mitjana = sum(puntuacions) / len(puntuacions) if puntuacions else 0.0

            # Detectar si cal revisió humana
            requereix_revisio = (
                len(errors) > 0
                or puntuacio_mitjana < self.config.llindars.llindar_revisio_humana
                or chunks_aprovats < len(chunks)
            )

            if requereix_revisio:
                avisos.append("Es recomana revisió humana")

            # ═══════════════════════════════════════════════════════════════
            # VALIDACIÓ FINAL (CORE)
            # ═══════════════════════════════════════════════════════════════
            pot_publicar = True
            if self.config.habilitar_validacio_final and self.estat:
                if self.dashboard:
                    self.dashboard.set_stage("validant")
                    self.dashboard.log_info("Pipeline", "Executant validació final...")

                pot_publicar = self._validar_final()

                if not pot_publicar:
                    avisos.append("Validació final no superada - revisar errors")

            # ═══════════════════════════════════════════════════════════════
            # ACTUALITZAR ESTAT FINAL
            # ═══════════════════════════════════════════════════════════════
            if self.estat:
                self.estat.completar_fase("fusio")
                self.estat.actualitzar_temps((time.time() - temps_inici) / 60.0)
                self._guardar_estat_amb_memoria()
                print(f"[Pipeline] Estat final guardat: {self.estat.resum()}")

            # ═══════════════════════════════════════════════════════════════
            # DASHBOARD: COMPLETAT
            # ═══════════════════════════════════════════════════════════════
            if self.dashboard:
                temps_total = time.time() - temps_inici
                puntuacio_final = sum(puntuacions) / len(puntuacions) if puntuacions else 0.0
                self.dashboard.set_stage("completat")
                self.dashboard.update_elapsed(temps_total)
                self.dashboard.log_success("Pipeline", "═" * 40)
                self.dashboard.log_success(
                    "Pipeline",
                    f"TRADUCCIÓ COMPLETADA - Qualitat mitjana: {puntuacio_final:.1f}/10"
                )
                self.dashboard.log_success(
                    "Pipeline",
                    f"Chunks: {chunks_aprovats}/{len(chunks)} aprovats | Temps: {temps_total:.1f}s"
                )
                if not pot_publicar:
                    self.dashboard.log_warning("Pipeline", "⚠️ Validació no superada - revisar errors")
                self.dashboard.log_success("Pipeline", "═" * 40)

            return ResultatPipelineV2(
                text_original=text,
                traduccio_final=traduccio_final,
                llengua_origen=llengua_origen,
                autor=autor,
                obra=obra,
                genere=genere,
                glossari=glossari,
                notes=notes_generades,
                text_anotat=text_anotat,
                num_chunks=len(chunks),
                chunks_aprovats=chunks_aprovats,
                chunks_refinats=chunks_refinats,
                resultats_chunks=resultats_chunks if self.config.incloure_historial else [],
                puntuacio_mitjana=round(puntuacio_mitjana, 2),
                requereix_revisio_humana=requereix_revisio,
                temps_total=round(time.time() - temps_inici, 2),
                temps_per_fase=temps_fases,
                fase=FasePipeline.COMPLETAT,
                errors=errors,
                avisos=avisos,
            )

        except Exception as e:
            # Dashboard: error
            if self.dashboard:
                self.dashboard.set_stage("error")
                self.dashboard.log_error("Pipeline", f"Error fatal: {e}")

            # Guardar estat amb error
            if self.estat:
                self.estat.registrar_error(f"Error fatal: {e}")
                self._guardar_estat_amb_memoria()
                print(f"[Pipeline] Estat guardat amb error - es pot reprendre")

            return ResultatPipelineV2(
                text_original=text,
                traduccio_final="",
                llengua_origen=llengua_origen,
                autor=autor,
                obra=obra,
                genere=genere,
                temps_total=round(time.time() - temps_inici, 2),
                fase=FasePipeline.ERROR,
                errors=[str(e)],
            )

    def _crear_glossari(
        self,
        text: str,
        llengua_origen: str,
        genere: str | None,
    ) -> dict[str, str]:
        """Crea glossari utilitzant l'agent v1."""
        request = GlossaryRequest(
            text=text[:5000],  # Limitar per eficiència
            llengua_original=llengua_origen,
            genre=genere,
        )
        response = self.glossarista.create_glossary(request)

        # Parsejar resposta per extreure glossari
        try:
            content = response.content

            # Buscar JSON a la resposta
            json_match = re.search(r'\{[\s\S]*\}', content)
            if json_match:
                data = json.loads(json_match.group())
                # Extreure termes del glossari
                glossari = {}
                for entry in data.get("glossari", data.get("entries", [])):
                    if isinstance(entry, dict):
                        terme = entry.get("terme_original", entry.get("terme", ""))
                        traduccio = entry.get("traduccio_catalana", entry.get("traduccio", ""))
                        if terme and traduccio:
                            glossari[terme] = traduccio
                return glossari
        except Exception as e:
            print(f"[Pipeline] Error parsejant glossari JSON: {e}")

        return {}

    def _dividir_en_chunks(
        self,
        text: str,
        llengua_origen: str,
    ) -> list[str]:
        """Divideix el text en chunks utilitzant l'agent v1."""
        try:
            # Convertir caràcters a tokens (aprox 3.5 chars per token)
            max_tokens = int(self.config.max_chars_chunk / 3.5)
            min_tokens = max(100, int(max_tokens * 0.3))  # Mínim 30% del màxim

            request = ChunkingRequest(
                text=text,
                source_language=llengua_origen,
                max_tokens=max_tokens,
                min_tokens=min_tokens,
                strategy=ChunkingStrategy.PARAGRAPH,
            )
            result = self.chunker.chunk(request)
            return [chunk.text for chunk in result.chunks]
        except Exception as e:
            # Fallback: divisió simple per paràgrafs
            print(f"[Pipeline] Error en chunking agent, usant fallback: {e}")
            paragraphs = text.split("\n\n")
            chunks = []
            current_chunk = ""

            for p in paragraphs:
                if len(current_chunk) + len(p) < self.config.max_chars_chunk:
                    current_chunk += p + "\n\n"
                else:
                    if current_chunk:
                        chunks.append(current_chunk.strip())
                    current_chunk = p + "\n\n"

            if current_chunk:
                chunks.append(current_chunk.strip())

            return chunks if chunks else [text]

    def _processar_chunk(
        self,
        chunk_id: int,
        text_chunk: str,
        llengua_origen: str,
        autor: str | None,
        obra: str | None,
        genere: str | None,
        glossari: dict[str, str],
        chunk_index: int = 0,
    ) -> ResultatChunk:
        """Processa un chunk individual: anàlisi → traducció → avaluació → refinament."""

        analisi: AnalisiPreTraduccio | None = None
        iteracions = 0

        # ─────────────────────────────────────────────────────────────
        # ANÀLISI PRE-TRADUCCIÓ
        # ─────────────────────────────────────────────────────────────
        if self.config.fer_analisi_previa:
            if self.dashboard:
                self.dashboard.update_chunk(chunk_index, "analitzant")
                self.dashboard.log_info("Analitzador", f"Analitzant chunk {chunk_id}...")
            analisi = self.analitzador.analitzar(
                text=text_chunk,
                llengua_origen=llengua_origen,
                autor=autor,
                obra=obra,
                genere=genere,
                max_chars=self.config.max_chars_analisi,
            )
            # Usar gènere detectat si no s'ha especificat
            if genere is None and analisi:
                genere = analisi.genere_detectat

        # ─────────────────────────────────────────────────────────────
        # EXEMPLES FEW-SHOT
        # ─────────────────────────────────────────────────────────────
        exemples_fewshot = []
        if self.config.usar_exemples_fewshot:
            exemples_fewshot = self.selector_exemples.seleccionar(
                llengua_origen=llengua_origen,
                genere=genere or "narrativa",
                autor=autor,
                max_exemples=self.config.max_exemples_fewshot,
            )

        # ─────────────────────────────────────────────────────────────
        # TRADUCCIÓ
        # ─────────────────────────────────────────────────────────────
        if self.dashboard:
            self.dashboard.update_chunk(chunk_index, "traduint")
            self.dashboard.log_info("Traductor", f"Traduint chunk {chunk_id}...")

        context = ContextTraduccioEnriquit(
            text_original=text_chunk,
            llengua_origen=llengua_origen,
            autor=autor,
            obra=obra,
            genere=genere or "narrativa",
            analisi=analisi,
            exemples_fewshot=exemples_fewshot,
            glossari=glossari,
        )

        resultat_traduccio = self.traductor.traduir(
            context,
            self.memoria,
            max_chars_context_memoria=self.config.max_chars_context_memoria,
        )
        traduccio_actual = resultat_traduccio.traduccio

        # ─────────────────────────────────────────────────────────────
        # AVALUACIÓ (SIMPLIFICADA o DIMENSIONAL)
        # ─────────────────────────────────────────────────────────────
        aprovat = True
        avaluacio: FeedbackFusionat | None = None
        avaluacio_simple = None

        if self.config.fer_avaluacio:
            if self.dashboard:
                self.dashboard.update_chunk(chunk_index, "avaluant")
                self.dashboard.log_info("Avaluador", f"Avaluant qualitat chunk {chunk_id}...")

            if self.config.usar_avaluador_simple:
                # AVALUACIÓ SIMPLIFICADA (1 criteri: "sona a traducció?")
                avaluador_simple = AvaluadorSimple(self.agent_config, self.logger)
                avaluacio_simple = avaluador_simple.avaluar(
                    text_original=text_chunk,
                    traduccio=traduccio_actual,
                    llengua_origen=llengua_origen,
                    llindar=self.config.llindar_qualitat,
                )
                avaluacio = avaluacio_simple.to_feedback_fusionat()
                aprovat = avaluacio_simple.es_acceptable
            else:
                # AVALUACIÓ DIMENSIONAL ORIGINAL (3 avaluadors - compatibilitat)
                context_avaluacio = ContextAvaluacio(
                    text_original=text_chunk,
                    text_traduit=traduccio_actual,
                    llengua_origen=llengua_origen,
                    autor=autor,
                    genere=genere or "narrativa",
                    descripcio_estil_autor=analisi.to_autor if analisi else None,
                    glossari=glossari,
                    max_chars=self.config.max_chars_avaluacio,
                )
                avaluacio = self.avaluador.avaluar(context_avaluacio)
                aprovat = avaluacio.aprovat

            # ─────────────────────────────────────────────────────────
            # REFINAMENT SIMPLIFICAT (màxim 1 iteració)
            # ─────────────────────────────────────────────────────────
            if not aprovat and self.config.fer_refinament:
                if self.dashboard:
                    self.dashboard.update_chunk(chunk_index, "refinant")
                    puntuacio_actual = avaluacio.puntuacio_global if avaluacio else 0.0
                    self.dashboard.log_warning(
                        "Refinador",
                        f"Qualitat {puntuacio_actual:.1f} < llindar, refinant chunk {chunk_id}..."
                    )

                # Refinament simple amb problemes/suggeriments
                problemes = avaluacio_simple.problemes if avaluacio_simple else []
                suggeriments = avaluacio_simple.suggeriments if avaluacio_simple else []

                traduccio_refinada = self._refinar_simple(
                    text_original=text_chunk,
                    traduccio=traduccio_actual,
                    problemes=problemes,
                    suggeriments=suggeriments,
                )

                if traduccio_refinada and traduccio_refinada != traduccio_actual:
                    traduccio_actual = traduccio_refinada
                    iteracions = 1

                    # Re-avaluar després del refinament
                    if self.config.usar_avaluador_simple and avaluacio_simple:
                        avaluacio_simple = avaluador_simple.avaluar(
                            text_original=text_chunk,
                            traduccio=traduccio_actual,
                            llengua_origen=llengua_origen,
                            llindar=self.config.llindar_qualitat,
                        )
                        avaluacio = avaluacio_simple.to_feedback_fusionat()
                        aprovat = avaluacio_simple.es_acceptable

        # ─────────────────────────────────────────────────────────────
        # VERIFICACIÓ ANTI-AL·LUCINACIÓ
        # ─────────────────────────────────────────────────────────────
        integritat = self._verificar_integritat_chunk(text_chunk, traduccio_actual)
        if not integritat["ok"]:
            for error in integritat["errors"]:
                if self.dashboard:
                    self.dashboard.log_warning("Integritat", error)
            if any("INVENTADES" in e for e in integritat["errors"]):
                if self.dashboard:
                    self.dashboard.log_warning("Integritat", "Re-traduint chunk per al·lucinació...")
                # Re-traduir amb context simplificat (sense few-shot per evitar confusió)
                context_reforcat = ContextTraduccioEnriquit(
                    text_original=text_chunk,
                    llengua_origen=llengua_origen,
                    autor=autor,
                    obra=obra,
                    genere=genere or "narrativa",
                    analisi=analisi,
                    exemples_fewshot=[],
                    glossari=glossari,
                )
                resultat_retraduccio = self.traductor.traduir(
                    context_reforcat,
                    self.memoria,
                    max_chars_context_memoria=self.config.max_chars_context_memoria,
                )
                traduccio_actual = resultat_retraduccio.traduccio

        # ─────────────────────────────────────────────────────────────
        # CORRECCIÓ NORMATIVA (LanguageTool)
        # ─────────────────────────────────────────────────────────────
        resultat_correccio: ResultatCorreccioNormativa | None = None

        if self.corrector_normatiu and self.config.fer_correccio_normativa:
            if self.dashboard:
                self.dashboard.update_chunk(chunk_index, "corregint")
                self.dashboard.log_info("Corrector", f"Aplicant correcció normativa chunk {chunk_id}...")

            resultat_correccio = self.corrector_normatiu.corregir(traduccio_actual)

            if resultat_correccio.correccions_aplicades > 0:
                traduccio_actual = resultat_correccio.text_corregit

                if self.dashboard:
                    self.dashboard.log_success(
                        "Corrector",
                        f"Aplicades {resultat_correccio.correccions_aplicades} correccions "
                        f"(puntuació: {resultat_correccio.puntuacio_inicial:.1f} → "
                        f"{resultat_correccio.puntuacio_final:.1f})"
                    )

            # Registrar avisos per revisió humana
            if resultat_correccio.avisos and self.dashboard:
                self.dashboard.log_warning(
                    "Corrector",
                    f"{len(resultat_correccio.avisos)} avisos de gramàtica/estil pendents de revisió"
                )

        return ResultatChunk(
            chunk_id=chunk_id,
            text_original=text_chunk,
            traduccio_final=traduccio_actual,
            analisi=analisi if self.config.incloure_analisi else None,
            avaluacio_final=avaluacio,
            iteracions_refinament=iteracions,
            aprovat=aprovat,
            correccio_normativa=resultat_correccio,
        )

    def _verificar_integritat_chunk(self, original: str, traduccio: str) -> dict:
        """Verifica que la traducció d'un chunk no conté al·lucinacions.

        Retorna dict amb 'ok', 'errors', 'avisos'.
        """
        resultat: dict = {"ok": True, "errors": [], "avisos": []}

        # Patrons per detectar unitats numerades
        patrons = [
            r'(?:^|\n)### (\d+)',
            r'(?:^|\n)\*\*(\d+)\.\*\*',
            r'(?:^|\n)(\d+)\.\s',
            r'(?:^|\n)§\s*(\d+)',
            r'(?:^|\n)## Capítol\s+(\w+)',
            r'(?:^|\n)## Escena\s+(\w+)',
        ]

        nums_orig: set[str] = set()
        nums_trad: set[str] = set()

        for patro in patrons:
            for m in re.findall(patro, original):
                nums_orig.add(m)
            for m in re.findall(patro, traduccio):
                nums_trad.add(m)

        if not nums_orig:
            # Text sense numeració → verificar per longitud i paràgrafs
            ratio = len(traduccio) / len(original) if original else 0
            if ratio > 2.5 or ratio < 0.3:
                resultat["ok"] = False
                resultat["avisos"].append(
                    f"Ratio longitud sospitós: {ratio:.1f}x "
                    f"(orig={len(original)}, trad={len(traduccio)})"
                )

            par_orig = len([p for p in original.split('\n\n') if len(p.strip()) > 20])
            par_trad = len([p for p in traduccio.split('\n\n') if len(p.strip()) > 20])

            if par_orig > 0 and abs(par_orig - par_trad) > max(2, par_orig * 0.3):
                resultat["ok"] = False
                resultat["avisos"].append(
                    f"Diferència de paràgrafs: orig={par_orig}, trad={par_trad}"
                )

            return resultat

        # Verificar amb unitats numerades
        inventats = nums_trad - nums_orig
        falten = nums_orig - nums_trad

        if inventats:
            resultat["ok"] = False
            resultat["errors"].append(
                f"🚨 UNITATS INVENTADES: {sorted(inventats)}"
            )

        if falten:
            resultat["ok"] = False
            resultat["errors"].append(
                f"⚠️ Unitats que falten: {sorted(falten)}"
            )

        # Verificar ratio de longitud per seguretat
        ratio = len(traduccio) / len(original) if original else 0
        if ratio > 2.5 or ratio < 0.3:
            resultat["avisos"].append(f"Ratio longitud: {ratio:.1f}x")

        return resultat

    def _refinar_simple(
        self,
        text_original: str,
        traduccio: str,
        problemes: list[str],
        suggeriments: list[str],
    ) -> str:
        """Refinament simple en una sola passada.

        ⚠️ Mai s'ha de tallar el text que s'envia a l'agent: la resposta
        SUBSTITUEIX la traducció sencera, de manera que si l'agent només en veu
        una part, la resta es perd en silenci (era la causa dels chunks tallats
        de germania, 2026-10-15). Tampoc no s'accepta una resposta que escurci
        el text de manera significativa (guarda de completesa).

        Args:
            text_original: Text original del chunk (sencer).
            traduccio: Traducció actual del chunk (sencera).
            problemes: Problemes detectats.
            suggeriments: Suggeriments de millora.

        Returns:
            Traducció refinada, o la mateixa que entrava si el refinament no és
            de fiar.
        """
        prompt = f"""Millora aquesta traducció.

PROBLEMES: {', '.join(problemes) if problemes else 'Cap detectat'}
SUGGERIMENTS: {', '.join(suggeriments) if suggeriments else 'Cap'}

ORIGINAL:
{text_original}

TRADUCCIÓ:
{traduccio}

Retorna NOMÉS la traducció millorada i SENCERA: ha de començar al primer mot i
acabar a l'últim de la traducció que et dono, amb tots els paràgrafs. No
resumeixis, no escurcis i no ometis res. Ha de sonar natural en català."""

        try:
            response = self.traductor.process(prompt)
            traduccio_refinada = response.content.strip()

            # Netejar possibles prefixos de la resposta
            if traduccio_refinada.startswith("TRADUCCIÓ:"):
                traduccio_refinada = traduccio_refinada[10:].strip()
            if traduccio_refinada.startswith("Traducció millorada:"):
                traduccio_refinada = traduccio_refinada[20:].strip()

            # Mai acceptar metadades (JSON intern) com a traducció refinada
            neta, motiu = netejar_i_validar(traduccio_refinada)
            if motiu is not None or not neta.strip():
                if self.logger:
                    self.logger.log_warning(
                        "Pipeline",
                        f"Refinament simple descartat ({motiu or 'contingut buit'}); "
                        "es manté la traducció prèvia.",
                    )
                return traduccio

            # Guarda de completesa: un refinament no pot perdre text.
            motiu_incomplet = self._refinament_incomplet(traduccio, neta)
            if motiu_incomplet:
                if self.logger:
                    self.logger.log_warning(
                        "Pipeline",
                        f"Refinament simple descartat ({motiu_incomplet}); "
                        "es manté la traducció prèvia.",
                    )
                print(f"[Pipeline] Refinament descartat: {motiu_incomplet}")
                return traduccio

            return neta
        except Exception as e:
            if self.logger:
                self.logger.log_warning("Pipeline", f"Error en refinament simple: {e}")
            return traduccio

    def _verificar_i_reparar_completesa(
        self, text_original: str, traduccio: str, chunk_index: int = 0
    ) -> tuple[str, "ResultatCompletesa | None"]:
        """Comprova la completesa d'un chunk i intenta reparar les omissions.

        La guarda estructural (`detectar_truncament`) només veu els talls a mitja
        frase. Una traducció pot acabar amb punt i, tot i així, haver perdut un
        passatge sencer de l'original (cas de germania, 2026-10-15). Aquí es
        pregunta a un agent i, si confirma omissions amb cos, es refina el chunk
        dient-li exactament què falta (màxim `max_reparacions_completesa`).

        Args:
            text_original: Text original del chunk, sencer.
            traduccio: Traducció actual del chunk.
            chunk_index: Índex (0-based) per als logs.

        Returns:
            ``(traducció, veredicte)``. El veredicte és ``None`` si el pipeline no
            té verificador. Si la verificació no s'ha pogut fer, el veredicte porta
            `error` i no bloqueja res.
        """
        if self.verificador_completesa is None:
            return traduccio, None

        veredicte = self.verificador_completesa.verificar(text_original, traduccio)
        if veredicte.error:
            if self.logger:
                self.logger.log_warning(
                    "Completesa",
                    f"Chunk {chunk_index + 1}: completesa no verificada ({veredicte.error})",
                )
            return traduccio, veredicte

        intents = 0
        while veredicte.omissions_confirmades and intents < self.config.max_reparacions_completesa:
            intents += 1
            problemes = [
                f"falta aquest passatge de l'original: «{o.fragment_original[:300]}»"
                for o in veredicte.omissions_confirmades
            ]
            if self.logger:
                self.logger.log_warning(
                    "Completesa",
                    f"Chunk {chunk_index + 1}: {veredicte.resum()} — intent {intents} de reparació",
                )
            print(f"[Pipeline] Chunk {chunk_index + 1}: {veredicte.resum()} — reparant...")

            nova = self._refinar_simple(
                text_original=text_original,
                traduccio=traduccio,
                problemes=problemes,
                suggeriments=["recupera el passatge que falta sense tocar la resta del text"],
            )
            if nova == traduccio:
                break  # el refinament no ha canviat res: no insistim
            traduccio = nova
            veredicte = self.verificador_completesa.verificar(text_original, traduccio)

        return traduccio, veredicte

    @staticmethod
    def _refinament_incomplet(traduccio: str, refinada: str) -> str | None:
        """Diu si un refinament ha perdut text respecte de l'entrada.

        Returns:
            ``None`` si el refinament és acceptable; altrament el motiu.
        """
        entrada, sortida = traduccio.strip(), refinada.strip()
        if not entrada or not sortida:
            return None
        if len(sortida) < len(entrada) * LLINDAR_COMPLETESA_REFINAMENT:
            return (
                f"la resposta és un {100 * len(sortida) / len(entrada):.0f}% de la "
                f"traducció d'entrada ({len(sortida)}/{len(entrada)} caràcters)"
            )
        if acaba_amb_terminador(entrada, fort=True) and not acaba_amb_terminador(sortida):
            return "la resposta no tanca la darrera frase que sí que tancava l'entrada"
        return None

    def _fusionar_chunks(self, resultats: list[ResultatChunk]) -> str:
        """Fusiona les traduccions dels chunks.

        IMPORTANT: Aplica neteja de metadades a cada chunk i descarta els que no
        són text de traducció (JSON intern, marques d'error o buit).
        """
        traduccions_netes = []
        for r in resultats:
            traduccio_neta, motiu = netejar_i_validar(r.traduccio_final)
            if motiu is not None or not traduccio_neta.strip():
                if self.logger:
                    self.logger.log_warning(
                        "Pipeline",
                        f"Chunk {r.chunk_id} descartat de la fusió: {motiu or 'contingut buit'}",
                    )
                continue
            traduccions_netes.append(traduccio_neta)

        return "\n\n".join(traduccions_netes)

    def _generar_anotacions(
        self,
        traduccio: str,
        text_original: str,
        llengua_origen: str,
        genere: str | None,
    ) -> tuple[list[dict], str | None]:
        """Genera notes crítiques per a la traducció.

        Args:
            traduccio: Text traduït.
            text_original: Text original.
            llengua_origen: Llengua d'origen.
            genere: Gènere literari.

        Returns:
            Tupla (llista de notes, text amb marques [^n]).
        """
        # Obtenir context històric com a string
        context_historic_str: str | None = None
        if self.memoria:
            ctx_inv = self.memoria.obtenir_context_investigacio()
            if ctx_inv:
                parts = []
                if ctx_inv.context_historic:
                    parts.append(ctx_inv.context_historic)
                if ctx_inv.context_obra:
                    parts.append(ctx_inv.context_obra)
                if ctx_inv.autor_bio:
                    parts.append(ctx_inv.autor_bio)
                context_historic_str = "\n\n".join(parts) if parts else None

        request = AnotacioRequest(
            text=traduccio,
            text_original=text_original,
            llengua_origen=llengua_origen,
            genere=genere or "narrativa",
            context_historic=context_historic_str,
            densitat_notes=self.config.densitat_notes,
        )

        response = self.anotador.annotate(request, self.memoria)

        # Parsejar resposta JSON
        notes: list[dict] = []
        text_anotat: str | None = None

        try:
            content = response.content

            # Buscar JSON a la resposta
            json_match = re.search(r'\{[\s\S]*\}', content)
            if json_match:
                data = json.loads(json_match.group())

                # Extreure text anotat
                text_anotat = data.get("text_anotat")

                # Extreure notes
                for nota in data.get("notes", []):
                    if isinstance(nota, dict):
                        notes.append({
                            "numero": nota.get("numero", len(notes) + 1),
                            "tipus": nota.get("tipus", "cultural"),
                            "text_referit": nota.get("text_referit", ""),
                            "nota": nota.get("nota", ""),
                        })

                # Log estadístiques
                stats = data.get("estadistiques", {})
                if stats:
                    print(f"[Anotador] Estadístiques: {stats.get('total_notes', len(notes))} notes")
                    per_tipus = stats.get("per_tipus", {})
                    for tipus, count in per_tipus.items():
                        if count > 0:
                            print(f"  • {tipus}: {count}")

        except json.JSONDecodeError as e:
            print(f"[Anotador] Error parsejant JSON: {e}")
            # Intentar extreure notes manualment si falla el JSON
            pass

        return notes, text_anotat

    def _guardar_notes_md(self, notes: list[dict]) -> None:
        """Guarda les notes al fitxer notes.md.

        Args:
            notes: Llista de notes a guardar.
        """
        if not self.estat or not self.estat.obra_dir:
            return

        notes_path = self.estat.obra_dir / "notes.md"

        # Generar contingut markdown
        linies = [
            "# Notes crítiques",
            "",
            "*Notes generades automàticament per l'Agent Anotador Crític.*",
            "",
            "---",
            "",
        ]

        tipus_noms = {
            "historic": "Context Històric",
            "prosopografic": "Personatges",
            "cultural": "Context Cultural",
            "terminologic": "Terminologia",
            "intertextual": "Intertextualitat",
            "geographic": "Geografia",
            "textual": "Variants Textuals",
        }

        for nota in sorted(notes, key=lambda n: n.get("numero", 0)):
            numero = nota.get("numero", "?")
            tipus = nota.get("tipus", "cultural")
            text_referit = nota.get("text_referit", "")
            contingut = nota.get("nota", "")

            tipus_tag = tipus_noms.get(tipus, tipus.capitalize())

            linies.append(f"## [{numero}] {text_referit[:50]}{'...' if len(text_referit) > 50 else ''}")
            linies.append("")
            linies.append(f"**Tipus:** {tipus_tag}")
            linies.append("")
            if text_referit:
                linies.append(f"> «{text_referit}»")
                linies.append("")
            linies.append(contingut)
            linies.append("")

        # Guardar fitxer
        notes_path.write_text("\n".join(linies), encoding="utf-8")
        print(f"[Pipeline] Notes guardades a: {notes_path}")

    # =========================================================================
    # MÈTODES DE CONVENIÈNCIA
    # =========================================================================

    def traduir_simple(
        self,
        text: str,
        llengua_origen: str = "llatí",
        autor: str | None = None,
        genere: str = "narrativa",
    ) -> str:
        """Traducció simple que retorna només el text.

        Args:
            text: Text a traduir.
            llengua_origen: Llengua del text.
            autor: Autor (opcional).
            genere: Gènere literari.

        Returns:
            Text traduït.
        """
        resultat = self.traduir(
            text=text,
            llengua_origen=llengua_origen,
            autor=autor,
            genere=genere,
        )
        return resultat.traduccio_final

    def traduir_amb_qualitat(
        self,
        text: str,
        llengua_origen: str = "llatí",
        autor: str | None = None,
        genere: str = "narrativa",
        llindar_minim: float = 8.0,
    ) -> tuple[str, float, bool]:
        """Traducció amb garantia de qualitat mínima.

        Args:
            text: Text a traduir.
            llengua_origen: Llengua del text.
            autor: Autor (opcional).
            genere: Gènere literari.
            llindar_minim: Puntuació mínima requerida.

        Returns:
            Tupla (traducció, puntuació, assolit_llindar).
        """
        # Configurar llindars més estrictes
        config_estricte = ConfiguracioPipelineV2(
            llindars=LlindarsAvaluacio(
                global_minim=llindar_minim,
                veu_autor_minim=llindar_minim - 0.5,
                max_iteracions=5,  # Més iteracions
            )
        )

        pipeline = PipelineV2(config=config_estricte, agent_config=self.agent_config)
        resultat = pipeline.traduir(
            text=text,
            llengua_origen=llengua_origen,
            autor=autor,
            genere=genere,
        )

        assolit = resultat.puntuacio_mitjana >= llindar_minim

        return resultat.traduccio_final, resultat.puntuacio_mitjana, assolit
