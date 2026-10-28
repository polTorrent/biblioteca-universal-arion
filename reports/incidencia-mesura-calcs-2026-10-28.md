# Mesura de la fluïdesa: per què cap obra no arriba a 7 (2026-10-28)

Diagnòstic acumulat per les execucions de millora contínua del 2026-10-28. **No s'ha
tocat codi de mesura**: són decisions de calibració de producte que ha de prendre en Pol.
Aquí hi ha l'evidència i les opcions, amb l'efecte previst.

## El símptoma

Set obres tenen `.needs_fix` i totes fallen pel mateix: la **fluïdesa** queda clavada
entre 3,7 i 6,1 mentre la fidelitat i la veu ja passen de 7. Com que el topall és de
mesura, cap passada de text les mou — s'hi han aplicat ja desenes d'esmenes dirigides
(Andria 778 rèpliques revisades, Txékhov 46 esmenes, Horaci 21, Longí 24, Teofrast 24+30).

| Obra | Fidelitat | Veu | Fluïdesa | Global |
|---|---|---|---|---|
| Teofrast, *Els caràcters* (validada avui) | 8,0 | 8,0 | 6,1 | **7,33** |
| Tàcit, *Germania* (validada 2026-10-28) | 8,0 | 7,0 | 6,0 | 7,23 |
| Txékhov, *Sala número 6* | 9,0 | 7,0 | 3,9 | 6,42 |
| Horaci, *Odes* (20) | 9,0 | 7,0 | 3,7 | 6,35 |
| Pseudolongí, *Del sublim* | 6,0 | 6,0 | 4,3 | 5,40 |
| Terenci, *Andria* | 6,0 | 6,0 | 3,2 | 5,02 |
| Lucreci, *Llibre I* | 8,0 | 5,0 | 3,8 | 4,53 |

## Bug 1 — el regex de «diminutius» del rus casa qualsevol paraula catalana

`utils/calcs_plugins/plugin_rus.py:51-57`:

```python
r'\b\w+(et|eta|ó|ona|í|ina|ell|ella)\b'
r'.{1,80}'
r'\b\w+(et|eta|ó|ona|í|ina|ell|ella)\b'
```

El comentari diu «sufixos catalans», però el patró és un **sufix de paraula sencer**: casa
`pavelló`, `tret`, `hospital`… i sobretot **`dona`** (acaba en `-ona`), `matí`, `feina`,
`petita`. Qualsevol text català de més de dos mots el dispara.

- `txekhov/sala-numero-6`: **131 marques** de `calc_sintactic`, totes per aquest patró.
  Mostra literal: `«pavelló mira cap a l'hospital; per darrere dona»`, `«pavelló mateix,
  tenen aquell aspecte…»`, `«estret que mena al pavelló»`, `«dona la impressió»`.
- Efecte: entra al topall «≥8 calcs → base ≤5,0» i la fluïdesa no pot passar de ~4.

Per a una obra traduïda del rus, la detecció de diminutius hauria de comptar
**diminutius reals** (`-et`, `-eta`, `-ó` només en noms amb ocurrència repetida al text),
no qualsevol paraula amb aquesta terminació. Un diminutiu de debò apareix diverses vegades
(«pometa», «gatet»); un fals positiu com «pavelló» apareix perquè és el mot normal.

## Bug 2 — regles de `utils/detector_calcs.py` que només poden donar falsos positius

A `Els caràcters` (8.707 paraules), detector directe: **35 marques**, 33 de falses:

- `connector_llati`: **16** per «certament» (`abecedari` 192: `"certament": ["és clar", …]`).
  «Certament» és adverbi correcte segons el DIEC; a més, en aquesta obra tradueix sovint
  el grec ἀμέλει, que vol dir «és clar, de fet».
- `participi_pesat`: **13** per gerundis perfectes normals («havent comprat pomes i peres»,
  «havent sorgit el tema de»). És la construcció que el català culte fa servir per al
  participi conjunt llatí/grec; marcar-la empeny a empitjorar el text.
- `negacio_doble`: **4** per «no … ni», que en català és **concordança negativa
  obligatòria**. A `sala-numero-6` n'hi ha **52**, i a les *Odes* d'Horaci **28**.
- `ablatiu_absolut`: **2** per «fet la suma», «acabat el seu», també correctes.

## Bug 3 — topalls per nombre absolut en lloc de densitat

`utils/detector_calcs.py` (`_calcular_puntuacio`): ≥10 calcs → ≤4,5; ≥8 → ≤5,5. I
`sistema/traduccio/agents/v2/avaluador_dimensional.py:599-602`: ≥8 calcs combinats →
`puntuacio_calculada = min(…, 5.0)`. Són comptes absoluts: una obra de 20.000 paraules
té el mateix topall que una de 2.000. La densitat real de `Els caràcters` és 0,4 marques
per 100 paraules.

## Bug 4 (greu, afecta la validesa) — els avaluadors tornen un 7,0 de neutre quan no poden parsejar

`utils/.../agents/utils/json_parser.py:16`: `DEFAULT_PUNTUACIO = 7.0  # Puntuació neutra`.

Quan la resposta del model es **trunca** (s'ha observat a ~10.400-11.200 tokens de sortida
per a una obra de 47k caràcters), el JSON no es pot parsejar i l'avaluador retorna 7,0
**com si fos una mesura**. Passat avui tres cops amb `Els caràcters`:

| Execució | Fidelitat | Veu | Fluïdesa | Global | Dimensions amb 7,0 per defecte |
|---|---|---|---|---|---|
| 22:01 | 7,0 | 8,0 | 6,1 | 7,08 | fidelitat |
| 22:08 | 8,0 | 7,0 | 6,1 | 6,94 | veu |
| 22:40 | 8,0 | 8,0 | 6,1 | **7,33** | cap |

Conseqüència pràctica: **una obra pot «aprovar» amb una nota fabricada**. Abans de validar
cal comprovar al log que no hi ha cap línia `No s'ha pogut parsejar JSON` (el log no ho
destaca: surt com a WARNING entre línies INFO). Proposta: que la puntuació per defecte
sigui `None` i que l'avaluació sencera es marqui com a no concloent, en lloc de retornar
un neutre que sembla una mesura.

## Opcions per a en Pol (calibració de producte)

1. **Mínim, sense tocar el codi del pipeline**: treure `connector_llati` («certament»),
   `participi_pesat` i `ablatiu_absolut` del detector, i fer que `negacio_doble` només
   miri «no … no» (mai «no … ni»). Efecte previst: `Els caràcters` 35 → ~2 marques;
   `sala-numero-6` 189 → ~8; `Horaci` 40 → 7.
2. **El que de debò cal**: arreglar el regex de diminutius del plugin rus (bug 1) i passar
   els topalls a densitat (bug 3, p. ex. ≥3 calcs per 100 paraules), que és el que el
   propi mòdul diu que fa.
3. **Independents i sense risc de calibració**: el bug 4 (valor per defecte en lloc de
   «no concloent») i el truncament de sortida dels avaluadors. Aquests dos són errors, no
   decisions de producte.

Mentre no s'apliqui (1) o (2), cap de les sis obres restants pot arribar honestament a 7
per molt que se'n retoqui el text, i cada hora de quota que s'hi dediqui no mou la nota.
