# Contribuer à Bourbon.IA

## 1. Workflow `staging` obligatoire
- **Ne jamais coder, commiter ni pousser directement sur `main`** (branche de production Vercel).
- Toujours partir de `staging` à jour : `git checkout staging && git pull`.
- Créer une branche dédiée (`fix/...`, `audit/...`, `docs/...`, `feat/...`).
- Ouvrir une Pull Request ciblant **`staging`** et vérifier que toute la CI (`pytest`, `vitest`, `oxlint`, build Vite) est au vert avant tout merge vers `main`.

## 2. Souveraineté & Air-Gap
- Ne jamais ajouter de dépendance ML lourde (`torch`, `transformers`, etc.) ni de dépendance cloud obligatoire dans `requirements.txt` ou `docker/`.
- Le socle applicatif doit rester 100 % compatible **Vercel Serverless** et **Docker Air-Gap**.
- L'expérimentation et l'entraînement ML V3 restent isolés dans `ml/` (`ml/requirements-ml.txt`).

## 3. Périmètre avant le Bureau ouvert du 7 janvier
- **Priorité :** audits, recette et correctifs sur `v2.1.1` (`api/`, `src/`, `docs/`).
- Le dossier `ml/` (R&D V3) est ouvert aux retours et audits en lecture, sans refactoring prioritaire avant le 7 janvier.

## 4. Validation locale avant PR
```bash
pytest -W error::DeprecationWarning
npm run lint
npm test -- --run
npm run build
```
