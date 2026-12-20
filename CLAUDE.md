# Consignes agents IA (`CLAUDE.md`)

Ces règles s'appliquent impérativement à tout assistant IA (Claude, Mistral, agents de code) travaillant sur `Justinbdna/bourbon-ia` :

1. **INTERDICTION absolue de commiter ou pousser directement sur `main`** (production Vercel), même si Git l'autorise techniquement.
2. **Toujours partir de `staging`** (`git checkout staging && git pull`), travailler sur une branche dédiée (`fix/...`, `audit/...`, `docs/...`) et ouvrir les PRs vers **`staging`**.
3. **Valider d'abord sur `staging`** avant de proposer un merge vers `main` : les suites `pytest -W error::DeprecationWarning`, `npm run lint` (`oxlint`), `npm test -- --run` (`vitest`) et `npm run build` (`vite build`) doivent être 100 % vertes.
4. **Souveraineté & sécurité :**
   - Ne jamais exposer de secret, token ou clé API dans le code, les logs ou les commits.
   - Ne jamais casser le mode **Air-Gap** ni la compatibilité **Vercel Serverless** : garder `requirements.txt` léger (aucune dépendance ML lourde ni dépendance cloud obligatoire).
5. **Périmètre prioritaire avant le 7 janvier :** `v2.1.1` (`api/`, `src/`, `docs/`). Laisser `ml/` (R&D V3) en lecture/audit sans refactoring prioritaire.

Voir [`CONTRIBUTING.md`](./CONTRIBUTING.md) pour le détail complet du workflow équipe.
