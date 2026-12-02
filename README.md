# 🇫🇷 Bourbon.IA — Assistant Législatif Souverain (100 % Local)

[![Démo en ligne](https://img.shields.io/badge/D%C3%A9mo%20en%20ligne-bourbon--ia.vercel.app-D91227?style=for-the-badge)](https://bourbon-ia.vercel.app)
[![Hackathon AN 2026](https://img.shields.io/badge/Hackathon%20AN%202026-Page%20du%20D%C3%A9fi-1D4ED8?style=for-the-badge)](https://hackathon2026.assemblee-nationale.fr/defis/de85f219-55ec-4ec4-94e0-ea61a4794dda)
[![Présentation PDF](https://img.shields.io/badge/Pr%C3%A9sentation-PDF-475569?style=for-the-badge)](hackathon-an-2026/docs/bourbon.ia.pdf)
[![Vidéo Démo](https://img.shields.io/badge/Vid%C3%A9o-D%C3%A9monstration-059669?style=for-the-badge)](https://drive.google.com/file/d/1qQ96TeCVFPa59oXvuGqRI4gyOHlKo6OB/view?usp=sharing)

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 19](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![Vite 8](https://img.shields.io/badge/Vite-8-646CFF?logo=vite&logoColor=white)](https://vitejs.dev/)
[![MCP](https://img.shields.io/badge/MCP-7%20outils-111827)](api/mcp_server.py)
[![Docker Air-Gap](https://img.shields.io/badge/Docker-Air--Gap-2496ED?logo=docker&logoColor=white)](docker/Dockerfile)
[![Pytest](https://img.shields.io/badge/Pytest-165%20tests-22C55E)](tests)
[![Vitest](https://img.shields.io/badge/Vitest-44%20tests-22C55E)](src/__tests__)

> **Démonstration en ligne :** [https://bourbon-ia.vercel.app](https://bourbon-ia.vercel.app) · **Défi officiel Assemblée nationale :** [hackathon2026.assemblee-nationale.fr](https://hackathon2026.assemblee-nationale.fr/defis/de85f219-55ec-4ec4-94e0-ea61a4794dda) · **Fiche Hackathon :** [hackathon-an-2026/DEFI.md](hackathon-an-2026/DEFI.md)

![Bourbon.IA — Assistant Législatif 100 % Local](hackathon-an-2026/images/cover.png)

**Bourbon.IA** est un assistant légistique **hors-ligne (Air-Gap)** conçu pour trier, classer et auditer des liasses massives d'amendements parlementaires **avant leur publication officielle**, sans jamais envoyer de textes confidentiels vers des services cloud tiers.

---

## 🎯 Genèse : du Hackathon de l'Assemblée nationale à la v2.0

Le projet est né les 3 et 4 juillet 2026 à l'**Hôtel de Lassay**, lors du [Hackathon 2026 de l'Assemblée nationale](https://hackathon2026.assemblee-nationale.fr/defis/de85f219-55ec-4ec4-94e0-ea61a4794dda) (*« Le parcours de la loi : vers une IA de confiance »*, **Table S6**, avec l'appui des ressources open data parlementaires et de la cellule LexImpact).

En échangeant sur place avec un administrateur de l'Assemblée nationale membre de l'équipe, un blocage terrain critique est apparu :

1. **La fenêtre des 48 heures.** Lorsqu'une liasse massive arrive — comme les plus de **20 400 amendements** déposés sur la réforme des retraites en 2023 — une équipe réduite d'administrateurs transpartisans doit dédoublonner, ordonner et regrouper les amendements en moins de 48 heures pour préparer le **préjaune** (document RTF à crochets `╓ ║ ╙`) puis alimenter **Éloi** et le **dérouleur** officiel de la séance.
2. **La confidentialité avant séance publique.** Tant que les amendements ne sont pas rendus publics, les administrateurs ont l'interdiction stricte d'utiliser des IA cloud externes (y compris institutionnelles distantes). Au moment exact où le volume devient ingérable, les assistants IA classiques sont inutilisables.

Pendant le hackathon, nous avons livré un premier prototype fonctionnel validant l'idée (avec une démo publique encadrée par une alerte de consentement sur amendements déjà publiés). Depuis, **Bourbon.IA v2.0** a été entièrement consolidé pour devenir une plateforme souveraine opérationnelle sans accès Internet : moteur déterministe en Python pur (~150 ms), base SQLite locale pour les règles d'irrecevabilité, graphe HATVP, debunker chronologique, RAG hybride, serveur MCP à 7 outils et conteneurisation Docker Air-Gap.

---

## 🎬 Démonstration Vidéo & Galerie d'Interfaces

[![▶️ Voir la Démonstration Vidéo Bourbon.IA](hackathon-an-2026/images/01-accueil.png)](https://drive.google.com/file/d/1qQ96TeCVFPa59oXvuGqRI4gyOHlKo6OB/view?usp=sharing)

*Cliquez sur l'image ci-dessus pour lire la vidéo de démonstration complète (hébergée sur Google Drive) ou téléchargez le support de présentation : [Diapositives Bourbon.IA (PDF)](hackathon-an-2026/docs/bourbon.ia.pdf).*

<details open>
<summary><strong>📸 Aperçu complet des interfaces (Mode Sombre, Mode Clair, Réglages IA locale, Résultats)</strong></summary>

| Accueil & Entrée souveraine | Interface de travail — Mode Sombre |
| :---: | :---: |
| ![Page d'accueil Bourbon.IA](hackathon-an-2026/images/01-accueil.png) | ![Interface de travail - Mode Sombre](hackathon-an-2026/images/02-interface-sombre.png) |

| Interface de travail — Mode Clair | Modale de configuration IA locale |
| :---: | :---: |
| ![Interface de travail - Mode Clair](hackathon-an-2026/images/03-interface-claire.png) | ![Modale de configuration IA locale](hackathon-an-2026/images/04-reglages-ia.png) |

**Résultats du classement automatique et regroupement légistique :**

![Résultats du classement automatique](hackathon-an-2026/images/05-resultats-classement.png)

</details>

---

## ⚙️ Architecture Hybride & Souveraineté (`BOURBON_TEXTES_DISTANTS=0`)

Confier directement une liasse de plusieurs centaines ou milliers d'amendements à un LLM pose trois problèmes : la latence, la non-reproductibilité d'un tirage à l'autre, et le risque d'hallucination sur la hiérarchie juridique de l'**article 98 du Règlement**.

Bourbon.IA v2.0 sépare strictement la mécanique légistique et l'assistance IA :

| Dimension | Approche tout-LLM cloud | Bourbon.IA v2.0 (hybride & Air-Gap) |
| :--- | :--- | :--- |
| **Temps de traitement (341 amendements)** | Plusieurs dizaines de secondes à quelques minutes | **~150 ms** en Python déterministe (mesuré 147–162 ms, seuil CI < 300 ms) |
| **Règles de séance (`[Id.]`, `[Dc.]`, Art. 98 RAN)** | Probabiliste, variable d'une exécution à l'autre | **100 % déterministe** (120 `[Id.]`, 122 `[Dc.]`, 99 Isolés sur le témoin JOP 2030) |
| **Confidentialité avant publication** | Envoi des textes vers des serveurs tiers | **Air-Gap par défaut (`BOURBON_TEXTES_DISTANTS=0`)**, exécution 100 % locale |
| **Usage du LLM (Mistral / Qwen / Ollama / LM Studio)** | Systématique sur toute la liasse | **À la demande uniquement** : résumés neutres, cas sémantiques ambigus, surtransposition UE |
| **Fiabilité des sources** | Risque d'hallucination de références | **Grounding strict** : retourne `"Information non disponible dans les sources"` sous le seuil |
| **Contrôle administrateur** | Décision opaque | **Arbitrage manuel** en 1 clic prioritaire et répercuté dans les exports |

> **🔒 Où vont réellement vos données ?**
> - **Mode Local / Air-Gap (par défaut)** : les amendements restent sur votre poste ou votre serveur interne (`uvicorn` + Ollama / LM Studio + `data/bourbon_rag.db`). Avec `BOURBON_TEXTES_DISTANTS=0`, aucun appel réseau sortant n'est émis.
> - **Démo publique en ligne (`bourbon-ia.vercel.app`)** : uniquement destinée au test sur des amendements **déjà publics**. Une modale bloquante avertit explicitement l'utilisateur avant tout envoi vers Groq (`openai/gpt-oss-20b`), et les clés personnelles saisies côté navigateur sont chiffrées en AES-GCM et masquées dans les logs serveur.
> - **Compression transport** : les envois volumineux sont compressés en gzip côté client (`api/transport.py`, plafond décompressé 50 Mo) et l'option **« Serveur Bourbon.IA sur cet ordinateur »** permet d'utiliser l'interface web directement avec un backend local.

---

## 🧩 Fonctionnalités Clés v2.0

### 1. Moteur légistique déterministe & Exports parlementaires
Les moteurs ([`api/services/deterministic_classifier.py`](api/services/deterministic_classifier.py), [`api/deterministic_engine.py`](api/deterministic_engine.py), [`api/legal_chapeau_parser.py`](api/legal_chapeau_parser.py) et [`api/legal_typography.py`](api/legal_typography.py)) analysent les chapeaux AN/Sénat, normalisent la typographie DILA et classent instantanément une liasse :
- détection en `O(N)` des **Identiques (`[Id.]`)** et **Doublons** (même texte, même auteur, même commission) avec similarité de Levenshtein (`> 0,98`) ;
- arbres de décision pour les **Discussions communes (`[Dc.]`)** incluant le chevauchement de plages d'alinéas ;
- liaison des **amendements tombants** (`tombe_si_adoption_de`) en cas de suppression totale d'article ;
- calcul de la priorité d'appel en séance selon l'**article 98 du Règlement AN** (de 1 pour la suppression d'article à 5 pour l'adjonction) ;
- génération native du **Préjaune RTF** à crochets `╓ ║ ╙` ([`api/export_rtf.py`](api/export_rtf.py), [`src/utils/exportRtf.js`](src/utils/exportRtf.js)) et export JSON compatible **Éloi** ([`src/utils/exportEloi.js`](src/utils/exportEloi.js)).

### 2. Contrôle Approfondi en un clic (Art. 40/45/98 + HATVP + Debunker)
Depuis la fiche détaillée d'un amendement ([`src/components/AmendmentDetail.jsx`](src/components/AmendmentDetail.jsx)), le bouton *Lancer l'audit approfondi* interroge trois moteurs locaux adossés à SQLite :
- **Catalogue de règles d'irrecevabilité** ([`api/services/rules_engine.py`](api/services/rules_engine.py)) : repérage des charges non gagées et gages constitutionnels (**Art. 40 C.**), proximité lexicale pour détecter les **cavaliers législatifs** (**Art. 45 C.**), priorité **Art. 98 RAN** et alerte sur les dispositions non normatives (**Art. 6 DDHC**).
- **Graphe d'influence HATVP** ([`api/services/hatvp_graph.py`](api/services/hatvp_graph.py)) : croisement hors-ligne entre l'amendement, la commission saisie et les déclarations Open Data des représentants d'intérêts.
- **Debunker chronologique** ([`api/services/chrono_debunker.py`](api/services/chrono_debunker.py)) : mise en regard datée de l'amendement avec les scrutins et interventions passés de l'auteur ou de son groupe, avec repli explicite sur `"Information non disponible dans les sources"`.

### 3. RAG SQLite (`bourbon_rag.db`) & Conformité européenne
- [`api/services/rag_store.py`](api/services/rag_store.py) stocke les chunks documentaires et vecteurs d'embeddings locaux (`/v1/embeddings` via Ollama `bge-m3` ou LM Studio), avec repli automatique sur un scoring lexical hybride BM25/TF-IDF. Sous `VERCEL=1` ou sur système en lecture seule, SQLite bascule vers `/tmp/bourbon_rag.db` (ou le répertoire temporaire OS sous Windows). Sous `min_score = 0.45`, aucune source n'est inventée (`no_source`).
- [`api/services/analysis/surtransposition_checker.py`](api/services/analysis/surtransposition_checker.py) détecte les risques de surtransposition vis-à-vis des directives UE.

### 4. Interface de travail (`max-w-[1440px]`), Serveur MCP & Batch GPU
- **Interface React 19** ([`src/App.jsx`](src/App.jsx), [`src/components/AmendmentTable.jsx`](src/components/AmendmentTable.jsx)) : tableau pleine largeur avec tuiles de bilan cliquables, tri parlementaire/chronologique, filtres combinables par article, groupe politique, thème de commission et auteur, comparateur mot-à-mot **Loi initiale vs Amendement**, arbitrage manuel en 1 clic et chiffrement AES-GCM côté navigateur ([`src/utils/crypto.js`](src/utils/crypto.js)).
- **Serveur MCP Python** ([`api/mcp_server.py`](api/mcp_server.py)) : expose **7 outils souverains** sur stdio (`classer_liasse_mecanique`, `inspecter_amendement`, `rechercher_sources_rag`, `generer_prejaune_rtf`, `evaluer_regles_irrecevabilite`, `verifier_influence_hatvp`, `debunker_historique_acteur`).
- **File batch GPU** ([`api/services/batch_job_queue.py`](api/services/batch_job_queue.py)) : traitement asynchrone jusqu'à `BOURBON_MAX_AMENDEMENTS` (`25 000` par défaut) via `POST /api/v2/jobs/submit` et `GET /api/v2/jobs/{job_id}`.

---

## 📁 Arborescence du dépôt

```text
bourbon-ia/
├── hackathon-an-2026/                    # Vitrine officielle synchronisée avec le portail Hackathon AN
│   ├── DEFI.md                           # Fiche structurée officielle du défi
│   ├── docs/                             # Diaporama PDF (bourbon.ia.pdf) & vidéo de démo (.mp4)
│   └── images/                           # Visuels et captures d'écran (cover.png, 01 à 05)
├── api/                                  # Backend FastAPI, moteurs légistiques & serveur MCP
│   ├── index.py                          # Point d'entrée FastAPI et routes /api/* & /api/v2/*
│   ├── mcp_server.py                     # Serveur MCP Python (7 outils souverains)
│   ├── schemas.py                        # Modèles Pydantic et plafonds (BOURBON_MAX_AMENDEMENTS)
│   ├── deterministic_engine.py           # Moteur déterministe, sous-amendements, Art. 40/45/98
│   ├── legal_chapeau_parser.py           # Parseur syntaxique des chapeaux AN/Sénat & dérouleur
│   ├── legal_typography.py               # Normalisation typographique DILA
│   ├── export_rtf.py                     # Export Préjaune RTF natif (crochets ╓ ║ ╙)
│   ├── llm_semantic_engine.py            # Client LLM local, anti-SSRF et masquage des clés
│   ├── cache_manager.py                  # Cache RAM TTL
│   ├── transport.py                      # Décompression gzip bornée (50 Mo) & Private Network Access
│   ├── tricoteuses_client.py             # Normalisation des JSON Assemblée nationale
│   ├── import_dossier.py                 # Import des liasses d'un dossier législatif
│   ├── commissions_resolver.py           # Résolution des commissions et mots-clés
│   ├── deputes_resolver.py               # Résolveur députés (actifs et historique depuis 1997)
│   ├── participants_resolver.py          # Participants d'un dossier par groupe et rôle
│   ├── textes_resolver.py                # Résolveur local des articles de référence
│   ├── data/                             # Référentiels Open Data embarqués (JSON)
│   └── services/
│       ├── deterministic_classifier.py   # Classifieur rapide O(N) ([Id.], [Dc.], Isolés)
│       ├── golden_reference.py           # Jurisprudence témoin JOP 2030
│       ├── rag_store.py                  # Store SQLite persistant (RAG + repli /tmp)
│       ├── rules_engine.py               # Moteur de règles d'irrecevabilité (Art. 40, 45, 98, DDHC 6)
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
│   └── __tests__/                        # 44 tests Vitest
├── scripts/                              # Scripts CLI (indexés dans scripts/README.md)
│   ├── ingest_corpus.py                  # Ingestion SQLite hors-ligne & inspection (--status)
│   ├── construire_deputes_historique.py  # Reconstruction AMO30 (1997+)
│   ├── generate_demo_audio.py            # Génération des 15 MP3 de la démo guidée
│   └── README.md                         # Documentation détaillée des scripts
├── docs/                                 # Documentation technique
│   ├── ARCHITECTURE.md                   # Schémas d'architecture v2.0
│   └── DATA_MAPPING_TRICOTEUSES.md       # Cartographie JSON Assemblée nationale / Tricoteuses
├── docker/                               # Déploiement conteneurisé isolé
│   ├── Dockerfile                        # Image multi-stage (build Vite + Python 3.12)
│   └── docker-compose.yml                # Stack Bourbon.IA + Ollama avec volume persistant
├── reports/
│   └── temoin_classification_golden.json # Jeu témoin de non-régression JOP 2030
├── tests/                                # 165 tests Pytest backend et intégration
├── .env.example                          # Modèle de configuration (Air-Gap par défaut)
├── SECURITY.md                           # Politique de sécurité, Air-Gap et protections anti-SSRF
└── vercel.json                           # Configuration Vercel et en-têtes HTTP de sécurité
```

---

## 🚀 Installation & Démarrage

### En local (Python 3.11+ et Node.js 20+)

```bash
git clone https://github.com/Justinbdna/bourbon-ia.git
cd bourbon-ia
cp .env.example .env

# 1. Backend FastAPI (port 8000)
python3 -m venv .venv
source .venv/bin/activate        # Windows PowerShell : .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn api.index:app --reload --port 8000

# 2. Frontend React / Vite (port 5173) dans un second terminal
npm install
npm run dev
```

Pour activer l'IA locale à la demande, démarrez [Ollama](https://ollama.com/) (`ollama pull mistral` et `ollama pull bge-m3`) ou [LM Studio](https://lmstudio.ai/) sur `127.0.0.1`, puis sélectionnez **IA Locale** dans ⚙️ **Réglages IA**.

### Avec Docker (mode Air-Gap)

```bash
docker compose -f docker/docker-compose.yml up --build
```

Le conteneur démarre avec `BOURBON_TEXTES_DISTANTS=0`, `BOURBON_MAX_AMENDEMENTS=25000` et un volume persistant `/app/data` partagé avec le service `ollama`.

### CLI d'ingestion hors-ligne (`scripts/ingest_corpus.py`) & Serveur MCP

```bash
# Inspecter le contenu actuel de bourbon_rag.db
python3 scripts/ingest_corpus.py --status

# Ingérer règles d'irrecevabilité, déclarations HATVP, scrutins et corpus documentaire
python3 scripts/ingest_corpus.py \
  --rules data/regles.json \
  --hatvp data/hatvp.csv \
  --history data/scrutins.json \
  --docs data/corpus/

# Démarrer le serveur MCP sur stdio (7 outils)
python3 api/mcp_server.py
```

---

## 🧪 Tests et qualité

```bash
# Backend (165 tests Pytest)
pytest -W error::DeprecationWarning

# Frontend (44 tests Vitest), linter (oxlint) et build de production
npm test -- --run
npm run lint
npm run build
```

Pour les détails sur le modèle de menace, la configuration `BOURBON_TEXTES_DISTANTS=0` et la protection anti-SSRF, consultez [SECURITY.md](SECURITY.md), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) et [docs/DATA_MAPPING_TRICOTEUSES.md](docs/DATA_MAPPING_TRICOTEUSES.md).

---

## 👥 L'Équipe

| Rôle | Nom |
| :--- | :--- |
| **Porteur de projet** | Justin Bandiola |
| **Expertise métier** | Un administrateur de l'Assemblée nationale |
| **Contributeurs** | Yassine Yamani, Ralph Ferghali, Basile Nordmann, Sahel Salimi, Anwar Labib, Claudia Trujillo, Nicaise CHOUNGMO FOFACK |

---

*Hackathon Assemblée nationale 2026 (Table S6, Hôtel de Lassay) — Équipe Bourbon.IA*
