import React, { useState } from 'react';

/**
 * AmendmentSearchBar — Recherche multicritère dans le tableau des amendements.
 *
 * Quatre critères combinables (ET logique) :
 *   • article : article ciblé (ex. 1er, 3 BIS, 5...) ;
 *   • groupe  : groupe parlementaire (ex. EPR, LFI-NFP, RN, GOUVERNEMENT...) ;
 *   • thème   : mot-clé de la colonne « Commission / Thèmes » ;
 *   • auteur  : texte libre avec suggestions.
 */
export default function AmendmentSearchBar({
  motsCles = [],
  auteurs = [],
  articles = [],
  groupes = [],
  filtre,
  onRechercher,
  nbResultats,
  nbTotal
}) {
  const [article, setArticle] = useState(filtre?.article ?? '');
  const [groupe, setGroupe] = useState(filtre?.groupe ?? '');
  const [motCle, setMotCle] = useState(filtre?.motCle ?? '');
  const [auteur, setAuteur] = useState(filtre?.auteur ?? '');
  const [filtresOuverts, setFiltresOuverts] = useState(false);

  const filtreActif = Boolean(filtre?.article || filtre?.groupe || filtre?.motCle || filtre?.auteur);
  const nbFiltresActifs = [filtre?.article, filtre?.groupe, filtre?.motCle, filtre?.auteur].filter(Boolean).length;

  function soumettre(e) {
    e.preventDefault();
    onRechercher({
      article: article.trim(),
      groupe: groupe.trim(),
      motCle,
      auteur: auteur.trim()
    });
  }

  function reinitialiser() {
    setArticle('');
    setGroupe('');
    setMotCle('');
    setAuteur('');
    onRechercher({ article: '', groupe: '', motCle: '', auteur: '' });
  }

  return (
    <form
      onSubmit={soumettre}
      role="search"
      aria-label="Rechercher des amendements"
      className="w-full min-w-0 border-b border-ink-200 dark:border-ink-700 bg-white dark:bg-surface px-4 py-3"
    >
      {/* En mobile (375–639px), barre de filtres repliable proprement pour préserver la hauteur d'écran */}
      <div className="flex sm:hidden items-center justify-between gap-2">
        <button
          type="button"
          data-testid="toggle-mobile-filters"
          onClick={() => setFiltresOuverts((v) => !v)}
          aria-expanded={filtresOuverts}
          aria-controls="amendment-search-filters"
          className="w-full min-h-[44px] touch-manipulation inline-flex items-center justify-between gap-2 rounded-md border border-slate-300 dark:border-slate-600 bg-slate-50 dark:bg-[#12131A] px-3 py-2 text-sm font-medium text-slate-800 dark:text-slate-200"
        >
          <span className="inline-flex items-center gap-2 min-w-0">
            <span>🔍 Filtres &amp; recherche</span>
            {nbFiltresActifs > 0 && (
              <span className="inline-flex items-center rounded-full bg-[#D91227] px-2 py-0.5 text-xs font-semibold text-white">
                {nbFiltresActifs}
              </span>
            )}
          </span>
          <span className={`shrink-0 transition-transform ${filtresOuverts ? 'rotate-180' : ''}`} aria-hidden="true">
            ▾
          </span>
        </button>
      </div>

      <div
        id="amendment-search-filters"
        className={`${filtresOuverts ? 'grid mt-3' : 'hidden'} sm:grid sm:mt-0 grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3 items-end`}
      >
        {/* 1. Article */}
        <label className="flex flex-col gap-1 min-w-0">
          <span className="text-xs font-medium text-slate-600 dark:text-slate-300">Article</span>
          <select
            data-testid="filter-select-article"
            value={article}
            onChange={(e) => {
              const val = e.target.value;
              setArticle(val);
              if (onRechercher) {
                onRechercher({ article: val, groupe: groupe.trim(), motCle, auteur: auteur.trim() });
              }
            }}
            className="w-full min-w-0 max-w-full min-h-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-[#12131A] px-2.5 py-2 text-sm text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-[#D91227]/40"
          >
            <option value="">Tous les articles</option>
            {articles.map(({ article: artNom, nb }) => (
              <option key={artNom} value={artNom}>
                Art. {artNom} ({nb})
              </option>
            ))}
          </select>
        </label>

        {/* 2. Groupe politique */}
        <label className="flex flex-col gap-1 min-w-0">
          <span className="text-xs font-medium text-slate-600 dark:text-slate-300">Groupe</span>
          <select
            data-testid="filter-select-groupe"
            value={groupe}
            onChange={(e) => {
              const val = e.target.value;
              setGroupe(val);
              if (onRechercher) {
                onRechercher({ article: article.trim(), groupe: val, motCle, auteur: auteur.trim() });
              }
            }}
            className="w-full min-w-0 max-w-full min-h-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-[#12131A] px-2.5 py-2 text-sm text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-[#D91227]/40"
          >
            <option value="">Tous les groupes</option>
            {groupes.map(({ groupe: grpNom, nb }) => (
              <option key={grpNom} value={grpNom}>
                {grpNom} ({nb})
              </option>
            ))}
          </select>
        </label>

        {/* 3. Thème */}
        <label className="flex flex-col gap-1 min-w-0">
          <span className="text-xs font-medium text-slate-600 dark:text-slate-300">Thème (Commission)</span>
          <select
            value={motCle}
            onChange={(e) => setMotCle(e.target.value)}
            className="w-full min-w-0 max-w-full min-h-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-[#12131A] px-2.5 py-2 text-sm text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-[#D91227]/40"
          >
            <option value="">Tous les thèmes</option>
            {motsCles.map(({ mot, nb }) => (
              <option key={mot} value={mot}>
                {mot} ({nb})
              </option>
            ))}
          </select>
        </label>

        {/* 4. Auteur */}
        <label className="flex flex-col gap-1 min-w-0">
          <span className="text-xs font-medium text-slate-600 dark:text-slate-300">Auteur</span>
          <input
            type="search"
            value={auteur}
            onChange={(e) => setAuteur(e.target.value)}
            placeholder="Nom de l'auteur…"
            list="amendment-search-auteurs"
            autoComplete="off"
            className="w-full min-w-0 max-w-full min-h-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-[#12131A] px-2.5 py-2 text-base sm:text-sm text-slate-800 dark:text-slate-200 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-[#D91227]/40"
          />
          <datalist id="amendment-search-auteurs">
            {auteurs.map((nom) => (
              <option key={nom} value={nom} />
            ))}
          </datalist>
        </label>

        {/* 5. Boutons d'action */}
        <div className="flex flex-wrap sm:flex-nowrap items-center gap-2 sm:col-span-2 lg:col-span-1">
          <button
            type="submit"
            className="flex-1 sm:flex-none min-h-[44px] touch-manipulation rounded-md bg-[#D91227] px-4 py-2 text-sm font-medium text-white hover:bg-[#b80f21] transition-colors shadow-xs"
          >
            Filtrer
          </button>
          <button
            type="button"
            onClick={reinitialiser}
            disabled={!filtreActif && !article && !groupe && !motCle && !auteur}
            className="flex-1 sm:flex-none min-h-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 px-3 py-2 text-sm font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
          >
            Réinitialiser
          </button>
        </div>
      </div>

      {filtreActif && (
        <p className="mt-2 text-xs text-slate-600 dark:text-slate-400" aria-live="polite">
          {nbResultats} amendement{nbResultats > 1 ? 's' : ''} sur {nbTotal}
          {filtre.article && <> · article « <strong>{filtre.article}</strong> »</>}
          {filtre.groupe && <> · groupe « <strong>{filtre.groupe}</strong> »</>}
          {filtre.motCle && <> · thème « <strong>{filtre.motCle}</strong> »</>}
          {filtre.auteur && <> · auteur « <strong>{filtre.auteur}</strong> »</>}
        </p>
      )}
    </form>
  );
}
