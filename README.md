# Bourbon.IA — Assistant Législatif Souverain (100 % Local)

Bourbon.IA est un assistant légistique hors-ligne (Air-Gap) qui permet aux administrateurs parlementaires de trier, classer et auditer des liasses massives d'amendements **avant leur publication officielle**, sans envoyer de textes confidentiels vers des services Cloud.  
Conçu lors du **Hackathon 2026 de l'Assemblée nationale** (Table S6, Hôtel de Lassay — projet finaliste), il répond au mur des **20 400 amendements en 48 heures** observé lors de la réforme des retraites de 2023.

**[Démo en ligne](https://bourbon-ia.vercel.app/)** · **[Page officielle du Défi (Hackathon AN 2026)](https://hackathon2026.assemblee-nationale.fr/defis/de85f219-55ec-4ec4-94e0-ea61a4794dda)** · **[Présentation PDF](hackathon-an-2026/docs/bourbon.ia.pdf)** · **[Vidéo de démonstration](https://drive.google.com/file/d/1qQ96TeCVFPa59oXvuGqRI4gyOHlKo6OB/view?usp=sharing)**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB)](https://www.python.org/) [![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688)](https://fastapi.tiangolo.com/) [![React 19](https://img.shields.io/badge/React-19-61DAFB)](https://react.dev/) [![MCP](https://img.shields.io/badge/MCP-7%20outils-111827)](api/mcp_server.py) [![Docker Air-Gap](https://img.shields.io/badge/Docker-Air--Gap-2496ED)](docker/Dockerfile) [![Pytest](https://img.shields.io/badge/Pytest-211%20tests-22C55E)](tests) [![Vitest](https://img.shields.io/badge/Vitest-55%20tests-22C55E)](src/__tests__)

![Bourbon.IA — Assistant Législatif 100 % Local](hackathon-an-2026/images/cover.png)

---

## Pourquoi Bourbon.IA ?

Parti initialement de l'idée d'une IA destinée aux parlementaires, le projet a pivoté sur place grâce à **Julien Bricault** (administrateur de l'Assemblée nationale, membre de l'équipe) vers le véritable goulot d'étranglement de l'institution :

- **Le chiffre choc :** **20 400 amendements** traités par un seul administrateur lors de la réforme des retraites de 2023 — un volume à absorber en **48 heures** (là où il faudrait 26 fois plus de temps et de capacité) pour produire le préjaune et alimenter *Éloi*.
- **La contrainte de confidentialité :** tant que les amendements ne sont pas rendus publics en séance, il est strictement interdit d'utiliser une IA Cloud externe. Bourbon.IA fonctionne donc **100 % en local**, sans accès Internet.

## Aperçu de l'interface

| Accueil | Interface de travail (Mode Clair) | Résultats du classement |
| :---: | :---: | :---: |
| ![Accueil Bourbon.IA](hackathon-an-2026/images/01-accueil.png) | ![Interface Mode Clair](hackathon-an-2026/images/03-interface-claire.png) | ![Résultats du classement](hackathon-an-2026/images/05-resultats-classement.png) |

## Ce que fait l'outil concrètement

- **Classement mécanique instantané :** détection reproductible des identiques (`[Id.]`), doublons (même texte, même auteur, même commission), discussions communes (`[Dc.]`), amendements tombants par ricochet et ordre d'appel réglementaire.
- **100 % local et Air-Gap :** aucune donnée législative ne quitte le poste ou le serveur interne en mode souverain. *(La démo publique en ligne utilise un repli Groq uniquement sur des textes déjà publiés, précédé d'une alerte bloquante.)*
- **Contrôle approfondi en un clic :** repérage des irrecevabilités financières et cavaliers (Art. 40 / 45 C., Art. 98 RAN), croisement avec les déclarations d'intérêts HATVP et mise en regard chronologique avec les scrutins passés.
- **Comparateur visuel et arbitrage :** affichage mot-à-mot des écarts entre l'article de loi initial et l'amendement (ou entre concurrents), avec requalification manuelle prioritaire en un clic.
- **Exports parlementaires :** génération directe du **Préjaune RTF** à crochets (`╓ ║ ╙`) et export JSON compatible **Éloi**.

*Issu du prototype présenté en finale du Hackathon 2026 de l'Assemblée nationale, le dépôt est aujourd'hui consolidé en **v2.1.0** (architecture modulaire FastAPI, RAG hybride multi-formats SQLite FTS5+RRF, connecteur GPU Air-Gap, serveur MCP et conteneurisation Docker).*

## Équipe & Remerciements

- **Porteur du projet :** Justin Bandiola
- **Expertise métier (Administrateur de l'Assemblée nationale) :** Julien Bricault
- **Équipe projet (front-end, back-end, intégration LLM) :** Yassine Yamani, Ralph Ferghali, Basile Nordmann, Sahel Salimi, Anwar Labib, Claudia Trujillo, Nicaise Choungmo Fofack
- **Remerciements :** Cynthia Boutant, Marie-Caroline Serrado, Yann Skonieczny, ainsi que les organisateurs et équipes du Hackathon de l'Assemblée nationale pour leur accueil, leur soutien et les échanges à l'Hôtel de Lassay.

---

# Documentation Technique (v2.1.0)

## Architecture hybride & souveraineté (`BOURBON_TEXTES_DISTANTS=0`)

Confier directement une liasse à un LLM entraîne latence, résultats non reproductibles et risque d'hallucination sur la hiérarchie de l'article 98 du Règlement. Bourbon.IA v2.1.0 sépare la mécanique légistique déterministe de l'assistance IA à la demande :

| Dimension | Approche tout-LLM cloud | Bourbon.IA v2.1.0 (hybride & local) |
| :--- | :--- | :--- |
| **Temps de traitement (341 amendements)** | Dizaines de secondes à quelques minutes | **~150 ms** en Python déterministe (mesuré 147–162 ms, seuil CI < 300 ms) |
| **Règles de séance (`[Id.]`, `[Dc.]`, Art. 98 RAN)** | Probabiliste | **100 % déterministe** (120 `[Id.]`, 122 `[Dc.]`, 99 Isolés sur le témoin JOP 2030) |
| **Confidentialité** | Envoi des textes vers des tiers | **Air-Gap par défaut (`BOURBON_TEXTES_DISTANTS=0`)**, exécution locale |
| **Usage du LLM (Ollama / LM Studio)** | Systématique sur toute la liasse | **À la demande** : résumés neutres, cas ambigus, surtransposition UE |
| **Fiabilité des sources** | Risque d'hallucination | **Grounding strict** : retourne `"Information non disponible dans les sources"` sous le seuil |

## Capacités techniques v2.1.0

- **Moteur légistique déterministe & exports :** [`api/services/deterministic_classifier.py`](api/services/deterministic_classifier.py), [`api/deterministic_engine.py`](api/deterministic_engine.py), [`api/legal_chapeau_parser.py`](api/legal_chapeau_parser.py) et [`api/legal_typography.py`](api/legal_typography.py) analysent les chapeaux AN/Sénat, calculent l'ordre d'appel (Art. 98 RAN) et alimentent [`api/export_rtf.py`](api/export_rtf.py) (Préjaune RTF) et [`src/utils/exportEloi.js`](src/utils/exportEloi.js) (Éloi JSON).
- **Contrôle Approfondi (SQLite) :** [`api/services/rules_engine.py`](api/services/rules_engine.py) (Art. 40, Art. 45, Art. 98, Art. 6 DDHC), [`api/services/hatvp_graph.py`](api/services/hatvp_graph.py) (déclarations Open Data HATVP) et [`api/services/chrono_debunker.py`](api/services/chrono_debunker.py) (historique des scrutins et interventions).
- **RAG hybride multi-formats & vérificateur de citations :** [`api/services/document_parsers.py`](api/services/document_parsers.py) (`.pdf` via `pypdf`, `.docx`, `.xlsx`, `.xml`, `.json`, `.csv`, `.md`, `.txt` avec détection `needs_ocr`), [`api/services/rag_store.py`](api/services/rag_store.py) (SQLite WAL + FTS5/BM25 + cosinus vectoriel + fusion **RRF k=60** + reranker optionnel, seuil strict `min_score = 0.45`, repli `/tmp` sous Vercel) et [`api/services/citation_verifier.py`](api/services/citation_verifier.py) (`POST /api/v2/rag/verify-citations`).
- **Connecteur GPU Air-Gap & sonde `/api/health/llm` :** [`api/config.py`](api/config.py) et [`api/routers/health.py`](api/routers/health.py) exposent `GET /api/health/llm` (et `/api/v2/health/llm`) pour sonder le serveur GPU (`BOURBON_GPU_ENDPOINT`, vLLM / LiteLLM / Ollama / LM Studio), les services auxiliaires TEI/Reranker, l'allowlist VPN/Docker (`BOURBON_LLM_ALLOWLIST`) et la concurrence (`BOURBON_LLM_CONCURRENCY`).
- **Serveur MCP Python :** [`api/mcp_server.py`](api/mcp_server.py) expose **7 outils** sur stdio (`classer_liasse_mecanique`, `inspecter_amendement`, `rechercher_sources_rag`, `generer_prejaune_rtf`, `evaluer_regles_irrecevabilite`, `verifier_influence_hatvp`, `debunker_historique_acteur`).
- **File batch GPU & transport compressé :** [`api/services/batch_job_queue.py`](api/services/batch_job_queue.py) traite des lots jusqu'à `BOURBON_MAX_AMENDEMENTS` (`25 000` par défaut) via `POST /api/v2/jobs/submit` et `GET /api/v2/jobs/{job_id}` ; [`api/transport.py`](api/transport.py) gère la décompression gzip bornée (50 Mo) et Private Network Access.
- **Conteneurisation Air-Gap :** [`docker/Dockerfile`](docker/Dockerfile) et [`docker/docker-compose.yml`](docker/docker-compose.yml) orchestrent Bourbon.IA (frontend `dist/` + backend FastAPI + `scripts/`) et Ollama avec volume persistant `/app/data`, `BOURBON_LLM_ALLOWLIST=ollama` et `BOURBON_TEXTES_DISTANTS=0`.

## Arborescence du dépôt

```text
bourbon-ia/
├── hackathon-an-2026/                    # Vitrine officielle synchronisée avec le portail Hackathon AN
│   ├── DEFI.md                           # Fiche structurée officielle du défi
│   ├── docs/                             # Diaporama PDF (bourbon.ia.pdf) & vidéo de démo (.mp4)
│   └── images/                           # Captures d'écran (cover.png, 01 à 05)
├── api/                                  # Backend FastAPI modulaire, moteurs légistiques & serveur MCP
│   ├── index.py                          # Assemblage FastAPI, middlewares & service conditionnel dist/
│   ├── config.py                         # Configuration centralisée (GPU, allowlist, concurrency, CORS)
│   ├── routers/                          # Routeurs spécialisés
│   │   ├── health.py                     # /api/health & /api/health/llm (sonde GPU/TEI/Reranker)
│   │   ├── dossiers.py                   # /api/participants & /api/v2/dossiers/*
│   │   ├── classification.py             # /api/normalize & /api/v2/(mecanique|analyser|resumer)
│   │   ├── compliance.py                 # /api/v2/(surtransposition|rag/*|rules/*|hatvp/*|debunker/*)
│   │   └── jobs.py                       # /api/v2/jobs/* (file batch GPU persistante)
│   ├── mcp_server.py                     # Serveur MCP Python (7 outils souverains)
│   ├── schemas.py                        # Modèles Pydantic et plafonds (BOURBON_MAX_AMENDEMENTS)
│   ├── deterministic_engine.py           # Moteur déterministe, sous-amendements, Art. 40/45/98
│   ├── legal_chapeau_parser.py           # Parseur syntaxique des chapeaux AN/Sénat & dérouleur
│   ├── legal_typography.py               # Normalisation typographique DILA
│   ├── export_rtf.py                     # Export Préjaune RTF natif (crochets ╓ ║ ╙)
│   ├── llm_semantic_engine.py            # Client LLM local, anti-SSRF et masquage des clés
│   ├── transport.py                      # Décompression gzip bornée (50 Mo) & Private Network Access
│   ├── data/                             # Référentiels Open Data embarqués (JSON)
│   └── services/
│       ├── amendment_mapper.py           # Normalisation & enrichissement des liasses d'amendements
│       ├── deterministic_classifier.py   # Classifieur rapide O(N) ([Id.], [Dc.], Isolés)
│       ├── document_parsers.py           # Parseurs multi-formats (.pdf, .docx, .xlsx, .xml, etc.)
│       ├── citation_verifier.py          # Vérificateur déterministe de citations (< 5 ms)
│       ├── golden_reference.py           # Jurisprudence témoin JOP 2030
│       ├── rag_store.py                  # Store SQLite hybride (FTS5 + RRF k=60 + repli /tmp)
│       ├── rules_engine.py               # Moteur de règles d'irrecevabilité
│       ├── hatvp_graph.py                # Graphe local des déclarations HATVP
│       ├── chrono_debunker.py            # Debunker chronologique des scrutins/interventions
│       ├── batch_job_queue.py            # File de jobs batch asynchrone (/api/v2/jobs/*)
│       ├── analysis/                     # Détection de surtransposition UE
│       └── legal_ingestion/              # Clients EUR-Lex / Légifrance et indexeur local
├── src/                                  # Frontend React 19 + Vite 8 + Tailwind CSS
│   ├── App.jsx                           # Shell principal (max-w-[1440px]), modales et état
│   ├── api/                              # Clients HTTP compressés & détection serveur local
│   ├── components/                       # Tableau, fiche détaillée, comparateur, démo guidée
│   ├── utils/                            # Exports RTF/Éloi, crypto AES-GCM, tri, sanitization
│   ├── data/                             # Jeu d'exemple JOP 2030 & fixtures UE
│   └── __tests__/                        # 55 tests Vitest
├── scripts/                              # Scripts CLI (indexés dans scripts/README.md)
│   ├── ingest_corpus.py                  # Ingestion SQLite hors-ligne & inspection (--status)
│   ├── construire_deputes_historique.py  # Reconstruction AMO30 (1997+)
│   ├── generate_demo_audio.py            # Génération des 15 MP3 de la démo guidée
│   └── README.md                         # Documentation détaillée des scripts
├── docs/                                 # ARCHITECTURE.md & DATA_MAPPING_TRICOTEUSES.md
├── docker/                               # Dockerfile multi-stage & docker-compose.yml (Air-Gap)
├── reports/                              # temoin_classification_golden.json (JOP 2030)
├── tests/                                # 211 tests Pytest backend et intégration
├── .env.example                          # Configuration par défaut (Air-Gap)
├── SECURITY.md                           # Modèle de menace, Air-Gap et anti-SSRF
└── vercel.json                           # Configuration Vercel et en-têtes de sécurité
```

## Démarrage rapide, CLI & Tests

### Installation locale (Python 3.11+ et Node.js 20+)

```bash
git clone https://github.com/Justinbdna/bourbon-ia.git
cd bourbon-ia
cp .env.example .env

# Backend FastAPI (port 8000)
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn api.index:app --reload --port 8000

# Frontend React / Vite (port 5173)
npm install
npm run dev
```

Pour activer l'IA locale à la demande, lancez [Ollama](https://ollama.com/) (`ollama pull mistral` et `ollama pull bge-m3`) ou [LM Studio](https://lmstudio.ai/) sur `127.0.0.1`, puis vérifiez le mode **IA Locale** dans les réglages.

### Docker (mode Air-Gap)

```bash
docker compose -f docker/docker-compose.yml up --build
```

### CLI d'ingestion (`scripts/ingest_corpus.py`) & Serveur MCP

```bash
python3 scripts/ingest_corpus.py --status
python3 scripts/ingest_corpus.py --rules data/regles.json --hatvp data/hatvp.csv --history data/scrutins.json --docs data/corpus/
python3 api/mcp_server.py
```

### Suite de tests et qualité

```bash
# Backend (211 tests Pytest)
pytest -W error::DeprecationWarning

# Frontend (55 tests Vitest), linter et build
npm test -- --run
npm run lint
npm run build
```

Références complémentaires : [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/DATA_MAPPING_TRICOTEUSES.md](docs/DATA_MAPPING_TRICOTEUSES.md) et [SECURITY.md](SECURITY.md).
