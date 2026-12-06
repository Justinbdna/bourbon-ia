/**
 * BilanClassement — Bandeau chiffré en tête du tableau, après classement.
 *
 * Une tuile par catégorie (discussions communes, identiques, doublons,
 * écartés, isolés ; « en attente d'IA » et « erreurs IA » seulement s'il y en
 * a), plus « Séance plénière », filtre transversal : ces amendements sont aussi
 * comptés dans leur catégorie (en discussion commune, par règle de l'équipe).
 * Cliquer une tuile filtre le tableau ; la recliquer retire le filtre. Une
 * ligne indique la part triée sans IA.
 */

const TUILES = [
  {
    cle: 'commune',
    libelle: 'Discussions communes',
    aide: 'Amendements concurrents sur le même passage, à discuter ensemble — dont tous ceux de séance plénière.',
    style: 'border-purple-200 bg-purple-50 text-purple-900 dark:border-purple-800 dark:bg-purple-950/40 dark:text-purple-200',
    actif: 'ring-purple-500',
  },
  {
    cle: 'identique',
    libelle: 'Identiques',
    aide: "Même texte déposé par des auteurs différents (ou marqués identiques par l'AN).",
    style: 'border-blue-200 bg-blue-50 text-blue-900 dark:border-blue-800 dark:bg-blue-950/40 dark:text-blue-200',
    actif: 'ring-blue-500',
  },
  {
    cle: 'doublon',
    libelle: 'Doublons',
    aide: 'Même texte redéposé par le même auteur devant la même commission : copie à retirer.',
    style: 'border-rose-200 bg-rose-50 text-rose-900 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-200',
    actif: 'ring-rose-500',
  },
  {
    cle: 'ecarte',
    libelle: 'Écartés',
    aide: 'Irrecevables (Art. 40 / 45), retirés ou sans dispositif.',
    style: 'border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-200',
    actif: 'ring-amber-500',
  },
  {
    cle: 'isole',
    libelle: 'Isolés',
    aide: 'Seuls sur leur passage du texte : appelés un par un.',
    style: 'border-slate-200 bg-slate-50 text-slate-800 dark:border-slate-700 dark:bg-slate-900/50 dark:text-slate-200',
    actif: 'ring-slate-500',
  },
  {
    cle: 'seance',
    libelle: 'Séance plénière',
    aide: "Amendements examinés en séance plénière (dans l'hémicycle), classés en discussion commune.",
    style: 'border-indigo-200 bg-indigo-50 text-indigo-900 dark:border-indigo-800 dark:bg-indigo-950/40 dark:text-indigo-200',
    actif: 'ring-indigo-500',
    compte: (bilan) => bilan.seance,
  },
  {
    cle: 'attente',
    libelle: "En attente d'IA",
    aide: "Cas ambigus pas encore analysés par l'IA : lancez le classement.",
    style: 'border-sky-200 bg-sky-50 text-sky-900 dark:border-sky-800 dark:bg-sky-950/40 dark:text-sky-200',
    actif: 'ring-sky-500',
    siPresent: true,
  },
  {
    cle: 'erreur',
    libelle: 'Erreurs IA',
    aide: "L'IA n'a pas pu analyser ces amendements : relancez le classement.",
    style: 'border-red-200 bg-red-50 text-red-900 dark:border-red-800 dark:bg-red-950/40 dark:text-red-200',
    actif: 'ring-red-500',
    siPresent: true,
  },
]

export default function BilanClassement({ bilan, categorieActive, onFiltrer }) {
  if (!bilan || bilan.classes === 0) return null

  const compter = (t) => (t.compte ? t.compte(bilan) : bilan.parCategorie[t.cle])
  const tuiles = TUILES.filter((t) => !t.siPresent || compter(t) > 0)
  const partSansIA = Math.round((bilan.sansIA / bilan.classes) * 100)

  return (
    <section
      data-demo="bilan"
      aria-label="Bilan du classement"
      className="border-b border-ink-200 dark:border-ink-700 bg-white dark:bg-surface px-4 py-3"
    >
      <div className="flex flex-wrap gap-2">
        {tuiles.map((t) => {
          const nb = compter(t)
          const actif = categorieActive === t.cle
          return (
            <button
              key={t.cle}
              type="button"
              aria-pressed={actif}
              onClick={() => onFiltrer(actif ? '' : t.cle)}
              title={`${t.aide} Cliquer pour ${actif ? 'retirer le filtre' : 'filtrer le tableau'}.`}
              className={`flex-1 min-w-[130px] min-h-[44px] touch-manipulation rounded-lg border px-3 py-2 text-left transition-shadow hover:shadow-md ${t.style} ${actif ? `ring-2 ring-offset-1 dark:ring-offset-[#0B0C10] ${t.actif}` : ''}`}
            >
              <span className="block text-2xl font-bold leading-tight tabular-nums">{nb}</span>
              <span className="block text-xs font-medium">{t.libelle}</span>
            </button>
          )
        })}
      </div>

      <p className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-600 dark:text-slate-400">
        <span>
          ⚙️ <strong className="text-slate-800 dark:text-slate-200">{bilan.sansIA}</strong> sur {bilan.classes} triés sans IA ({partSansIA} %), par règles déterministes
        </span>
        {bilan.parIA > 0 && (
          <span>
            · 🧠 <strong className="text-slate-800 dark:text-slate-200">{bilan.parIA}</strong> cas ambigus analysés par l'IA
          </span>
        )}
        {categorieActive && (
          <button
            type="button"
            onClick={() => onFiltrer('')}
            className="inline-flex items-center min-h-[44px] px-2 font-medium text-[#D91227] hover:underline touch-manipulation"
          >
            ✕ Tout afficher
          </button>
        )}
      </p>

      <p className="mt-2 rounded-md border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-900/40 px-3 py-2 text-xs leading-relaxed text-slate-600 dark:text-slate-400">
        ℹ️ <strong className="text-slate-800 dark:text-slate-200">Sans IA</strong> : l'amendement est classé selon les
        mécanismes de filtrage appliqués aux informations fournies par l'Assemblée nationale (identiques signalés,
        irrecevabilités, retraits, textes strictement identiques) ; les amendements de séance plénière sont
        regroupés en discussion commune.{' '}
        <strong className="text-slate-800 dark:text-slate-200">Avec IA</strong> : lorsque les données de l'Assemblée
        nationale ne fournissent pas l'information — par exemple, savoir si deux amendements rédigés différemment portent
        sur le même point —, l'IA intervient pour analyser et classer l'amendement.
      </p>
    </section>
  )
}
