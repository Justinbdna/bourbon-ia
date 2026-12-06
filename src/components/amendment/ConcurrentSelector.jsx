import { useState, useMemo } from 'react'

const MAX_FILTERED_OPTIONS = 98

function normaliser(texte) {
  return String(texte ?? '')
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .toLowerCase()
    .trim()
}

function getAuteursTexte(c) {
  const parts = []
  if (c.auteur_prenom) parts.push(c.auteur_prenom)
  if (c.auteur_nom) parts.push(c.auteur_nom)
  if (Array.isArray(c.auteurs)) parts.push(c.auteurs.join(' '))
  else if (c.auteurs) parts.push(c.auteurs)
  return parts.join(' ')
}

function matchesConcurrent(c, queryNorm) {
  const numero = normaliser(c.numero ?? c.id ?? '')
  if (numero.includes(queryNorm)) return true

  const article = normaliser(c.article ?? '')
  if (article.includes(queryNorm)) return true

  const auteur = normaliser(getAuteursTexte(c))
  if (auteur.includes(queryNorm)) return true

  const groupe = normaliser(c.groupe_politique ?? c.groupe ?? c.groupRef ?? c.groupe_politique_ref ?? '')
  if (groupe.includes(queryNorm)) return true

  return false
}

/**
 * Sélecteur de concurrent avec champ de recherche (numéro, article, auteur, groupe)
 * et <select> plafonné à ≤ 100 <option> dans le DOM pour rester fluide à 25k amendements.
 */
export default function ConcurrentSelector({
  concurrents = [],
  value = '',
  onChange,
  emptyLabel = 'Aucun',
  getOptionValue,
  formatOptionLabel,
  testId,
  selectClassName = 'min-h-[44px] touch-manipulation rounded border border-slate-300 dark:border-slate-600 bg-white dark:bg-[#12131A] px-2.5 py-2 text-xs text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-1 focus:ring-[#D91227]',
  placeholder = 'Filtrer (n°, art., auteur, groupe)…',
  ariaLabel = 'Filtrer les concurrents',
}) {
  const [query, setQuery] = useState('')

  const { visibleOptions, totalMatches, truncated } = useMemo(() => {
    const q = normaliser(query)
    const matches = []
    let count = 0

    if (!q) {
      count = concurrents.length
      for (let i = 0; i < concurrents.length && i < MAX_FILTERED_OPTIONS; i++) {
        matches.push(concurrents[i])
      }
    } else {
      for (let i = 0; i < concurrents.length; i++) {
        const c = concurrents[i]
        if (matchesConcurrent(c, q)) {
          count++
          if (matches.length < MAX_FILTERED_OPTIONS) {
            matches.push(c)
          }
        }
      }
    }

    // Conserver l'option actuellement sélectionnée dans le DOM même si elle est hors top 98.
    const valStr = value ? String(value) : ''
    if (valStr && !matches.some((c) => String(getOptionValue(c)) === valStr)) {
      const selectedItem = concurrents.find((c) => String(getOptionValue(c)) === valStr)
      if (selectedItem) {
        matches.push(selectedItem)
      }
    }

    return {
      visibleOptions: matches,
      totalMatches: count,
      truncated: count > MAX_FILTERED_OPTIONS,
    }
  }, [concurrents, query, value, getOptionValue])

  return (
    <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto min-w-0 max-w-full">
      <input
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={placeholder}
        aria-label={ariaLabel}
        className="min-h-[44px] touch-manipulation w-full sm:w-52 max-w-full rounded border border-slate-300 dark:border-slate-600 bg-white dark:bg-[#12131A] px-2.5 py-2 text-xs text-slate-800 dark:text-slate-200 placeholder:text-slate-400 focus:outline-none focus:ring-1 focus:ring-[#D91227]"
      />
      <select
        data-testid={testId}
        value={value || ''}
        onChange={(e) => onChange?.(e.target.value)}
        className={`${selectClassName} min-h-[44px] touch-manipulation w-full sm:w-auto max-w-full`}
      >
        <option value="">{emptyLabel}</option>
        {visibleOptions.map((c) => {
          const optVal = String(getOptionValue(c))
          return (
            <option key={c.id ?? c.uid ?? optVal} value={optVal}>
              {formatOptionLabel(c)}
            </option>
          )
        })}
      </select>
      {truncated && (
        <span className="text-[10px] text-slate-500 dark:text-slate-400 whitespace-nowrap">
          ({MAX_FILTERED_OPTIONS}/{totalMatches} affichés — affinez la recherche)
        </span>
      )}
    </div>
  )
}
