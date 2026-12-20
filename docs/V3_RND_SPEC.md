# Bourbon.IA V3 — Spécification R&D : Active Learning & Distillation CamemBERT (Art. 40 / Art. 45)

> **Statut :** Cadrage R&D (zéro impact sur la V2.1.1 en production)  
> **Base de référence :** `main` @ `01c198c` (`v2.1.1`)  
> **Périmètre :** Pré-détection explicable des risques d'irrecevabilité financière (**Art. 40 Const.**) et de cavaliers législatifs / règle de l'entonnoir (**Art. 45 Const.**), entraînée hors-ligne sur serveur GPU école.

---

## 1. Architecture découplée V3 (Entraînement GPU isolé vs Inférence légère)

La V2.1.1 repose sur un socle Python volontairement minimal (`requirements.txt` : 9 paquets purs, sans `torch` ni `transformers`) afin de garantir la compatibilité **Vercel Serverless** (limite de bundle ~250 Mo) et **Docker Air-Gap**. La V3 sanctuarise cette contrainte par un découplage strict en deux plans :

```mermaid
flowchart LR
    subgraph GPU["Plan Entraînement — Serveur GPU École (dossier ml/)"]
        D["Dumps Open Data AN\n16e & 17e législatures"] --> P["Pipeline Dataset\nDédup + GroupSplit dossierRef"]
        AL_EXP["Export JSONL\nAnnotations Active Learning"] --> P
        P --> T["LLM Professeur\n(vLLM / serveur GPU)"]
        T --> S["CamemBERT Élève\nFine-tuning + Calibration"]
        S --> O["Export ONNX int8\n+ Métadonnées versionnées"]
    end

    subgraph APP["Plan Inférence — Bourbon.IA V2/V3 (api/ & src/)"]
        O -. "Option A : Service HTTP\n(endpoint GPU/Docker, allowlist VPN)" .-> INF["Connecteur pré-filtrage V3\n(httpx, zéro torch dans requirements.txt)"]
        O -. "Option B : Runtime ONNX local\n(optionnel Docker/On-Prem uniquement)" .-> INF
        INF --> UI["UX Pré-filtrage explicable\n+ Captcha des amendements"]
        UI --> DB[("SQLite WAL\nal_tasks / al_annotations")]
        DB --> AL_EXP
    end
```

### Règles d'isolation impératives
- **Dossier `ml/` dédié** : scripts d'ingestion Open Data AN, évaluation, distillation, fine-tuning, calibration et quantification ONNX.
- **Dépendances isolées** : `ml/requirements-ml.txt` (`torch`, `transformers`, `datasets`, `scikit-learn`, `onnxruntime`, `optimum`, etc.) — **aucune dépendance ML lourde dans `requirements.txt`** ni dans `package.json`.
- **Deux modes d'inférence côté `api/`** :
  1. **Vercel Serverless (prioritaire pour la démo publique)** : appel HTTP optionnel vers un endpoint d'inférence léger (même mécanisme `validate_endpoint_url` + allowlist VPN/Bearer que `api/config.py` / `api/llm_semantic_engine.py`), avec repli gracieux vers les heuristiques V2 si l'endpoint est absent.
  2. **Docker On-Prem / Air-Gap** : service conteneurisé dédié (`onnxruntime` CPU + modèle ONNX int8 monté en volume lecture seule), sans impact sur l'image légère de l'API principale.

---

## 2. Pipeline Dataset Open Data AN & Anti-Leakage

### 2.1 Constats factuels de l'audit `v2.1.1`
L'audit du dépôt (`src/data/sampleAmendments.json`, `api/data/`, `api/schemas.py`, `api/services/amendment_mapper.py`, `api/deterministic_engine.py`, `api/commissions_resolver.py`) établit les faits suivants :

- **Échantillon embarqué (`src/data/sampleAmendments.json`)** : 344 amendements appartenant tous à un **unique texte** (`PRJLANR5L17B1641`, commission `PO419604`), avec seulement 2 types d'auteurs (`Député`: 244, `Rapporteur`: 100, aucun `Gouvernement`).
  - Champs présents : `uid`, `identification.numeroLong`, `pointeurFragmentTexte.division` (`titre`, `articleDesignationCourte`, `articleDesignation`, `type`, `avantAApres`, `articleAdditionnel`, `chapitreAdditionnel`, `urlDivisionTexteVise`), `pointeurFragmentTexte.alinea` (232/344), `signataires` (`auteur.*`, `cosignatairesRefs` 284/344, `libelle`, `suffixe`), `corps.contenuAuteur.{dispositif,exposeSommaire}`, `texteLegislatifRef`, `discussionIdentique` (52/344), `triAmendement`.
  - **Limites bloquantes pour le ML** : **0/344** ne contiennent `cycleDeVie`, `etat`, `sousEtat`, `sort`, `dossierRef`, `examenRef`, `amendementParentRef` ou `corps.cartoucheInformatif` ; **45/344 (13,1 %)** ont un `dispositif` et un `exposeSommaire` vides ; `exposeSommaire` est **tronqué à 1 200 caractères** HTML.
- **Référentiels locaux (`api/data/`)** : uniquement des tables de jointure (`commissions.json` : 10 organes, `deputes_active.json` : 573 députés, `deputes_historique.json` : 2 128 acteurs, et 1 seul texte partiel `PIONANR5L17B0149.json`). **Aucun label ground-truth d'irrecevabilité Art. 40 / Art. 45 n'est présent dans le dépôt.**
- **Heuristiques V2 existantes (baseline de comparaison)** :
  - **Art. 40** : `auditer_recevabilite_art40()` (`api/legal_chapeau_parser.py`) combine 8 regex de risque fiscal + 4 gages sacramentels + clause crédit d'impôt ; `detect_gage_financier()` et `qualify_irrecevabilite()` (`api/deterministic_engine.py`) lisent `cycleDeVie.soumisArticle40`, `cartoucheInformatif`, `etatChronologique`, `sort`.
  - **Art. 45** : `ACTIVER_DETECTION_HORS_CHAMP = False` dans `api/commissions_resolver.py` suite à un taux de **37 % de faux positifs (127/341 sur `PRJLANR5L17B1641`)** par mots-clés — preuve empirique de la nécessité d'un modèle sémantique V3.
- **Piège critique `dossierRef` vs `texteLegislatifRef`** : dans `api/schemas.py` (ligne 85) et `api/services/amendment_mapper.py` (lignes 340–341, 523), `dossier_ref` se replie actuellement sur `texteLegislatifRef` (identifiant d'une *lecture/texte*, ex. `PRJLANR5L17B1641`) et non sur l'identifiant du **dossier législatif parent** (`DLR5L...`).

### 2.2 Champs à extraire des dumps complets Open Data AN (16e & 17e législatures)
| Catégorie | Champs Open Data AN requis | Rôle ML / Juridique |
| :--- | :--- | :--- |
| **Identité & Groupement** | `uid`, `texteLegislatifRef`, **`dossierRef` (`DLR5L...`)** résolu via `Dossiers_Legislatifs` (`actesLegislatifs[].texteAssocieRef`) | Clé stricte de groupement anti-leakage |
| **Labels & Statuts** | `cycleDeVie.etatDesTraitements.etat.{code,libelle}`, `cycleDeVie.etatDesTraitements.sousEtat.{code,libelle}`, `cycleDeVie.sort.{code,libelle}`, `cycleDeVie.soumisArticle40`, `corps.cartoucheInformatif` | Construction des labels Art. 40 / Art. 45 et filtrage des retraits non qualifiés |
| **Textes complets** | `corps.contenuAuteur.{dispositif,exposeSommaire}` (non tronqués), `pointeurFragmentTexte.division.*`, titre + articles du texte de loi visé | Entrées textuelles du modèle (contexte texte de loi indispensable pour Art. 45) |
| **Contexte procédural** | `signataires.auteur.typeAuteur` (exclure/marquer `Gouvernement` pour Art. 40), `examenRef`, étape de lecture (1re lecture vs nouvelle lecture/CMP pour l'entonnoir Art. 45), `amendementParentRef`, `cycleDeVie.dateDepot` | Features structurelles & séparation des régimes juridiques |

> **Attention au biais de censure AN :** certains amendements déclarés irrecevables avant distribution (notamment Art. 40 en commission/séance) ont un `dispositif` vide dans l'Open Data AN et seule une mention dans `cartoucheInformatif`. Ils doivent être **comptabilisés dans l'audit de couverture** et **exclus de l'entraînement textuel** (jamais imputés comme classe négative).

### 2.3 Déduplication, Split Anti-Leakage & Métriques
1. **Déduplication textuelle stricte** : normalisation HTML/Unicode + empreinte (`SHA-256` sur `dispositif_clean + expose_sommaire_clean` et regroupement `discussionIdentique.idDiscussion`) afin d'éliminer les amendements identiques et les quasi-doublons (MinHash / SimHash ≥ 0,90) avant le split.
2. **Split `train / val / test` strictement groupé par `dossierRef` (`DLR5L...`)** :
   - Utilisation de `StratifiedGroupKFold` (scikit-learn) avec `groups = dossierRef` (jamais `texteLegislatifRef`, pour éviter qu'un amendement redéposé de la commission vers la séance ou en 2e lecture n'apparaisse à la fois en `train` et en `test`).
   - Hold-out temporel complémentaire recommandé (ex. entraînement 16e + début 17e, test sur dossiers récents 17e) pour mesurer la robustesse à la dérive thématique.
3. **Gestion du fort déséquilibre de classes** :
   - **Interdiction d'évaluer par l'accuracy seule.**
   - Métriques obligatoires par tâche (Art. 40 et Art. 45 séparément) : **PR-AUC (Average Precision)** comme métrique principale, **F1 classe minoritaire**, **Rappel à précision fixée** (ex. Rappel @ Précision ≥ 0,70 et Précision @ Rappel ≥ 0,80), **ECE (Expected Calibration Error)** et **Brier Score** après calibration (Temperature Scaling / Platt Scaling).
   - Comparaison systématique contre la **baseline déterministe V2** (`auditer_recevabilite_art40`, `commissions_resolver`).

---

## 3. Protocole « Captcha des amendements » (Active Learning)

### 3.1 Point d'ancrage SQLite WAL (zéro impact V2)
L'audit de `api/services/rag_store.py`, `api/services/batch_job_queue.py`, `rules_engine.py`, `hatvp_graph.py` et `chrono_debunker.py` montre une convention unifiée : résolution de chemin via `resolve_sqlite_db_path()` et activation WAL via `enable_sqlite_wal()` (`PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`).

Pour ne jamais impacter `rag_chunks`, `rag_chunks_fts` ni `batch_jobs` (ni subir de contention `SQLITE_BUSY` lors d'un job batch de 25 000 amendements) :
- **Service isolé V3** : `api/services/active_learning_store.py`.
- **Base dédiée par défaut** : variable `BOURBON_AL_DB_PATH` (défaut `data/bourbon_al.db`, repli `/tmp/bourbon_al.db` sur Vercel), réutilisant `enable_sqlite_wal()`. Aucune clé étrangère ni trigger sur les tables V2.

### 3.2 Schéma SQLite (`al_tasks` et `al_annotations`)
```sql
CREATE TABLE IF NOT EXISTS al_tasks (
    task_id TEXT PRIMARY KEY,                 -- UUID ou hash(amendement_uid, task_type, model_version)
    amendement_uid TEXT NOT NULL,
    dossier_ref TEXT NOT NULL DEFAULT '',     -- DLR5L... (indispensable pour split anti-leakage)
    texte_legislatif_ref TEXT NOT NULL DEFAULT '',
    task_type TEXT NOT NULL,                  -- 'art40' | 'art45'
    sampling_strategy TEXT NOT NULL,          -- 'uncertainty_entropy' | 'uncertainty_margin' | 'llm_camembert_disagreement' | 'random_audit'
    priority_score REAL NOT NULL DEFAULT 0.0, -- Score de priorité d'annotation (décroissant)
    student_prob REAL,                        -- Probabilité calibrée CamemBERT [0, 1]
    student_entropy REAL,                     -- Entropie prédictive
    teacher_label TEXT,                       -- Pseudo-label LLM ('risque' | 'ras' | 'incertain')
    teacher_rationale TEXT DEFAULT '',        -- Justification sourcée du LLM professeur
    dispositif_snapshot TEXT NOT NULL,        -- Texte exact présenté à l'annotateur (immuable)
    expose_snapshot TEXT NOT NULL DEFAULT '',
    contexte_texte_loi TEXT NOT NULL DEFAULT '',
    model_version TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',   -- 'pending' | 'in_review' | 'done' | 'skipped'
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_al_tasks_queue
    ON al_tasks(task_type, status, priority_score DESC);
CREATE INDEX IF NOT EXISTS idx_al_tasks_dossier
    ON al_tasks(dossier_ref, amendement_uid);

CREATE TABLE IF NOT EXISTS al_annotations (
    annotation_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES al_tasks(task_id),
    amendement_uid TEXT NOT NULL,
    task_type TEXT NOT NULL,                  -- 'art40' | 'art45'
    human_label TEXT NOT NULL,                -- 'risque_eleve' | 'risque_modere' | 'ras' | 'hors_perimetre_ou_ambigu'
    sous_motif TEXT NOT NULL DEFAULT '',      -- ex: 'charge_publique', 'perte_recettes_sans_gage', 'cavalier', 'entonnoir'
    spans_declencheurs_json TEXT NOT NULL DEFAULT '[]', -- Passages surlignés par l'annotateur
    commentaire TEXT NOT NULL DEFAULT '',
    annotator_id TEXT NOT NULL,               -- Identifiant pseudonyme/rôle (ex: 'admin_an_01', 'juriste_02')
    annotator_role TEXT NOT NULL DEFAULT 'relecteur',
    duration_ms INTEGER NOT NULL DEFAULT 0,   -- Temps de décision (contrôle qualité anti-clic rapide)
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_al_annotations_task ON al_annotations(task_id);
CREATE INDEX IF NOT EXISTS idx_al_annotations_uid ON al_annotations(amendement_uid, task_type);
```

### 3.3 Stratégies d'échantillonnage, Traçabilité & Export JSONL
- **Mix d'échantillonnage (lot de 50 à 200 tâches par itération)** :
  - **45 % Incertitude** : entropie maximale $H(p)$ ou marge minimale $|p_1 - p_2|$ sur les prédictions CamemBERT.
  - **45 % Désaccord (Query-by-Committee)** : divergence entre le LLM professeur, le CamemBERT élève et/ou l'heuristique V2 (`auditer_recevabilite_art40`).
  - **10 % Échantillon aléatoire stratifié (`random_audit`)** : garde-fou contre le biais de sélection, permettant d'estimer la précision réelle hors zone d'incertitude.
- **Double annotation & accord inter-annotateurs** : 10 % des tâches soumises à 2 annotateurs distincts pour mesurer le $\kappa$ de Cohen ($\kappa \ge 0{,}70$ cible avant intégration en gold set).
- **Export JSONL versionné** : 1 ligne JSON par annotation validée contenant `amendement_uid`, `dossier_ref`, `task_type`, `human_label`, `sous_motif`, `spans_declencheurs`, `annotator_id`, `model_version`, `created_at` et `sha256` des textes — directement consommable par `ml/` pour ré-entraînement incrémental.

---

## 4. Distillation LLM → CamemBERT (ONNX int8)

### 4.1 Pipeline Professeur → Élève
1. **Modèle Professeur (serveur GPU école, vLLM)** :
   - LLM open-weights francophone/multilingue performant (ex. Qwen2.5-32B/72B-Instruct ou Mistral-Small/Large selon VRAM disponible), contraint en sortie JSON structurée + grounding sur les fiches constitutionnelles (`CONST-1958` Art. 40/45, `RAN-2026` Art. 98, texte de loi visé).
   - Génère pour le corpus non annoté : `prob_risque` (ou distribution soft-labels), `label`, `sous_motif`, `passages_declencheurs` (citations exactes vérifiées dans le texte source) et `justification_sourcee`.
   - Filtrage qualité : rejet des pseudo-labels incohérents, des sorties JSON invalides ou des citations non retrouvées dans le dispositif/exposé (réutilisation du principe de `api/services/citation_verifier.py`).
2. **Modèle Élève (`camembert-base` ou `almanach/camembert-v2-base`)** :
   - **Entrée Art. 40** : `[TYPE_AUTEUR] + [GAGE_HEURISTIQUE] + dispositif + exposé sommaire` (troncature intelligente privilégiant le dispositif complet et les paragraphes finaux de gage).
   - **Entrée Art. 45** : paire `(titre + résumé/article visé du texte de loi, dispositif + exposé sommaire)` + balise d'étape (`1ERE_LECTURE` vs `NOUVELLE_LECTURE`).
   - **Fonction de perte hybride** : combinaison pondérée de la perte de distillation (KL-divergence avec température $T$ sur les soft-labels du professeur) et de la Cross-Entropy / Focal Loss sur les labels humains validés (`al_annotations`, sur-pondérés) et labels Open Data AN propres.
   - **Calibration post-entraînement** : Temperature Scaling ajusté sur le jeu `val` (groupé par `dossierRef`) pour produire des probabilités fiables.
3. **Export ONNX int8 & Contrôle de régression** :
   - Export via `optimum` + quantification dynamique `int8` (`onnxruntime`).
   - Critères de validation de l'artefact exporté : chute de PR-AUC $\le 0{,}01$ par rapport au checkpoint FP16/FP32, latence CPU p95 < 40 ms par amendement (batch 1), taille artefact < 130 Mo, empreinte SHA-256 et manifeste `model_card.json` (version dataset, split hash, métriques).

---

## 5. Garde-fous juridiques & UX (Pré-filtrage explicable uniquement)

> **Principe non négociable :** la recevabilité au titre des articles 40 et 45 de la Constitution relève exclusivement des autorités parlementaires compétentes (Présidence de la commission des finances, Présidence de l'Assemblée nationale, Bureau/Commission). **Bourbon.IA ne prononce jamais de verdict automatique d'irrecevabilité.**

### Exigences UX & Contrat de sortie
- **Vocabulaire strict** : afficher *« Signal de risque à vérifier (Art. 40 / Art. 45) »*, jamais *« Irrecevable »* ni *« Rejeté »* (sauf lorsque l'Open Data AN fournit un statut officiel déjà prononcé).
- **Sortie explicable obligatoire** pour chaque signal V3 :
  1. **Score calibré** (`0–100 %`) + bande de confiance (`Risque faible` / `À vérifier` / `Signal fort`).
  2. **Niveau d'incertitude** (`Faible` / `Modérée` / `Élevée` — si incertitude élevée, proposition de bascule vers le *Captcha des amendements*).
  3. **Passages déclencheurs surlignés** (attribution par tokens/phrases ou extraits alignés, jamais une boîte noire).
  4. **Mention de statut procédural** (ex. rappel automatique qu'un amendement du `Gouvernement` n'est pas soumis à l'Art. 40).
- **Absence de blocage de workflow** : le pré-filtrage agit uniquement comme aide au tri/priorisation ; l'administrateur peut toujours classer, exporter et ignorer un signal (avec remontée optionnelle en contre-exemple Active Learning).

---

## 6. Fiche prérequis — Serveur GPU École (Checklist à remplir)

À compléter avant le démarrage de l'entraînement (`Issue #1` du Milestone V3) :

- [ ] **Matériel GPU** : modèle exact (ex. RTX 4090 / A40 / A100 / L40S), nombre de GPU, VRAM par GPU (`___ Go`), version CUDA / driver (`nvidia-smi`).
- [ ] **CPU & RAM** : nombre de cœurs (`___`), RAM système (`___ Go` — min. 32 Go recommandé pour ingestion dumps AN).
- [ ] **Mode d'accès & ordonnancement** : SSH direct / bastion / VPN école, présence de Slurm (`sbatch`/`srun`) ou JupyterHub / conteneurs Docker/Apptainer.
- [ ] **Stockage persistant** : chemin du volume persistant (`$WORK` / `$SCRATCH`), quota disque (`___ Go` — prévoir ≥ 50 Go pour dumps AN + caches modèles + checkpoints), politique de purge.
- [ ] **Accès réseau sortant** :
  - [ ] Accès à `data.assemblee-nationale.fr` / `parlement.tricoteuses.fr` (ou transfert offline par archive).
  - [ ] Accès à `huggingface.co` pour télécharger `camembert-base` / `camembert-v2` et le LLM professeur (ou miroir/cache local).
  - [ ] Exposition éventuelle d'un endpoint d'inférence interne (URL + VPN/IP pour `BOURBON_LLM_ALLOWLIST` + authentification Bearer).
- [ ] **Politique d'usage & confidentialité** : durée max des jobs, partage de ressources, absence de données personnelles sensibles (corpus 100 % Open Data AN public).
