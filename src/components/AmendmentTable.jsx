import { useState, useMemo, useEffect } from 'react'
import ImpactBadge from './ImpactBadge'
import GroupeBadge from './GroupeBadge'
import CommissionKeywords from './amendment/CommissionKeywords'
import PoliticalGroupTag from './amendment/PoliticalGroupTag'
import AmendmentSearchBar from './amendment/AmendmentSearchBar'
import BilanClassement from './amendment/BilanClassement'
import { calculerBilan, categorieAmendement, estDoublon, estEcarte, estSeancePleniere } from '../utils/bilan'
import { TRIS, trierEntrees } from '../utils/tri'
import { downloadRtf } from '../utils/exportRtf'
import { downloadEloiJson } from '../utils/exportEloi'
import { stripHtmlForDisplay } from '../utils/sanitize'

const PAGE_SIZE = 25

// Extrait du dispositif : 250 caractères au plus (coupés sur un mot), avec
// « Voir plus » pour déplier le texte complet dans la cellule.
const EXTRAIT_MAX = 250

function cleanText(text) {
  return stripHtmlForDisplay(String(text ?? '')).replace(/\s+/g, ' ').trim()
}

function ExtraitDispositif({ text }) {
  const [deplie, setDeplie] = useState(false)
  const clean = cleanText(text)
  if (!clean) return '—'
  if (clean.length <= EXTRAIT_MAX) return clean

  let court = clean.slice(0, EXTRAIT_MAX)
  const dernierEspace = court.lastIndexOf(' ')
  if (dernierEspace > EXTRAIT_MAX * 0.8) court = court.slice(0, dernierEspace)

  return (
    <>
      {deplie ? clean : `${court.trimEnd()}…`}{' '}
      <button
        type="button"
        aria-expanded={deplie}
        // La ligne est cliquable (sélection) et déplaçable : on isole le clic.
        onClick={(e) => { e.stopPropagation(); setDeplie((v) => !v) }}
        className="inline-flex items-center min-h-[44px] px-1.5 -my-2 whitespace-nowrap text-xs font-medium text-[#D91227] hover:underline touch-manipulation"
      >
        {deplie ? 'Voir moins' : 'Voir plus'}
      </button>
    </>
  )
}


// Recherche insensible à la casse et aux accents (« Élisa » = « elisa »).
function normaliser(texte) {
  return String(texte ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim()
}

function auteursEnListe(a) {
  if (Array.isArray(a.auteurs)) return a.auteurs.filter(Boolean)
  return a.auteurs ? [String(a.auteurs)] : []
}

export function formaterArticle(art) {
  if (!art) return '—'
  const texte = String(art).trim()
  if (/^article\s+premier$/i.test(texte) || /^premier$/i.test(texte)) return '1er'
  return texte.replace(/^article\s+/i, '')
}

export function filtrerAmendements(amendments = [], filtre = {}) {
  const auteurCherche = normaliser(filtre.auteur)
  const articleCherche = normaliser(filtre.article)
  const groupeCherche = normaliser(filtre.groupe)

  return amendments.filter((a) => {
    if (filtre.motCle && !(a.commission_mots_cles || []).includes(filtre.motCle)) return false
    if (auteurCherche && !normaliser(auteursEnListe(a).join(', ')).includes(auteurCherche)) return false
    if (articleCherche) {
      const artNorm = normaliser(a.article)
      const artFormate = normaliser(formaterArticle(a.article))
      const chercheSansPrefixe = articleCherche.replace(/^article\s+/i, '').trim()
      const chercheUnifie = chercheSansPrefixe === 'premier' ? '1er' : chercheSansPrefixe
      if (
        artNorm !== articleCherche &&
        artFormate !== articleCherche &&
        artFormate !== chercheUnifie &&
        !artNorm.includes(chercheSansPrefixe)
      ) {
        return false
      }
    }
    if (groupeCherche) {
      const grpAmd = normaliser(a.groupe_politique || a.groupe || a.groupRef || '')
      if (grpAmd !== groupeCherche && !grpAmd.includes(groupeCherche)) return false
    }
    return true
  })
}

export default function AmendmentTable({
  amendments,
  source,
  selectedId,
  onSelect,
  onReorder,
  onDelete,
  onDeleteDoublons,
  onArbitrage,
  isClassifying,
  onExportJson,
  onVisibleIdsChange,
  onJumpToDetail,
}) {
  const [currentPage, setCurrentPage] = useState(0)
  const [pageInput, setPageInput] = useState('1')
  const [filtre, setFiltre] = useState({ article: '', groupe: '', motCle: '', auteur: '' })
  const [masquerEcartes, setMasquerEcartes] = useState(false)
  // Catégorie choisie dans le bandeau de bilan ('' = toutes).
  const [categorieFiltre, setCategorieFiltre] = useState('')
  const [tri, setTri] = useState('recent')
  const [openReasoningId, setOpenReasoningId] = useState(null)

  // Options de la recherche : mots-clés, auteurs, articles et groupes distincts.
  const optionsRecherche = useMemo(() => {
    const parMot = new Map()
    const parArticle = new Map()
    const parGroupe = new Map()
    const auteurs = new Set()

    for (const a of amendments) {
      for (const mot of new Set(a.commission_mots_cles || [])) {
        parMot.set(mot, (parMot.get(mot) || 0) + 1)
      }
      for (const nom of auteursEnListe(a)) {
        auteurs.add(nom)
      }
      const art = formaterArticle(a.article)
      if (art && art !== '—') {
        parArticle.set(art, (parArticle.get(art) || 0) + 1)
      }
      const grp = a.groupe_politique || a.groupe || a.groupRef || ''
      if (grp) {
        parGroupe.set(grp, (parGroupe.get(grp) || 0) + 1)
      }
    }

    // Tri naturel des articles (ex. 1er, 2, 3...)
    const articles = [...parArticle].map(([art, nb]) => ({ article: art, nb })).sort((x, y) => {
      const numX = parseInt(x.article.replace(/\D/g, ''), 10) || 0
      const numY = parseInt(y.article.replace(/\D/g, ''), 10) || 0
      if (numX !== numY) return numX - numY
      return x.article.localeCompare(y.article, 'fr')
    })

    const groupes = [...parGroupe].map(([grp, nb]) => ({ groupe: grp, nb })).sort((x, y) => x.groupe.localeCompare(y.groupe, 'fr'))

    return {
      motsCles: [...parMot].map(([mot, nb]) => ({ mot, nb })).sort((x, y) => x.mot.localeCompare(y.mot, 'fr')),
      auteurs: [...auteurs].sort((x, y) => x.localeCompare(y, 'fr')),
      articles,
      groupes,
    }
  }, [amendments])

  // On garde l'index d'origine de chaque amendement : le glisser-déposer
  // (onReorder) travaille sur la liste complète, pas sur la liste filtrée.
  const filtres = useMemo(() => {
    const auteurCherche = normaliser(filtre.auteur)
    const articleCherche = normaliser(filtre.article)
    const groupeCherche = normaliser(filtre.groupe)

    const liste = amendments
      .map((a, idx) => ({ a, idx }))
      .filter(({ a }) => {
        if (masquerEcartes && (estDoublon(a) || estEcarte(a))) return false
        if (categorieFiltre === 'seance') {
          if (!estSeancePleniere(a)) return false
        } else if (categorieFiltre && categorieAmendement(a) !== categorieFiltre) return false
        if (filtre.motCle && !(a.commission_mots_cles || []).includes(filtre.motCle)) return false
        if (auteurCherche && !normaliser(auteursEnListe(a).join(', ')).includes(auteurCherche)) return false
        if (articleCherche) {
          const artNorm = normaliser(a.article)
          const artFormate = normaliser(formaterArticle(a.article))
          if (artNorm !== articleCherche && artFormate !== articleCherche && !artNorm.includes(articleCherche)) {
            return false
          }
        }
        if (groupeCherche) {
          const grpAmd = normaliser(a.groupe_politique || a.groupe || a.groupRef || '')
          if (grpAmd !== groupeCherche && !grpAmd.includes(groupeCherche)) return false
        }
        return true
      })
    return trierEntrees(liste, tri)
  }, [amendments, filtre, masquerEcartes, categorieFiltre, tri])

  function handleRechercher(nouveauFiltre) {
    setFiltre(nouveauFiltre)
    setCurrentPage(0)
  }

  // Les écartés et doublons seraient invisibles avec « Masquer les écartés » :
  // filtrer sur ces catégories réaffiche donc les écartés.
  function handleFiltrerCategorie(categorie) {
    setCategorieFiltre(categorie)
    if (categorie === 'ecarte' || categorie === 'doublon') setMasquerEcartes(false)
    setCurrentPage(0)
  }

  // Calculés AVANT le return conditionnel (règle des hooks, erreur React #310).
  const bilan = useMemo(() => calculerBilan(amendments), [amendments])
  const idsDoublons = useMemo(() => amendments.filter(estDoublon).map((a) => a.id), [amendments])
  const visibleIds = useMemo(() => filtres.map(({ a }) => a.id), [filtres])

  useEffect(() => {
    if (onVisibleIdsChange) onVisibleIdsChange(visibleIds)
  }, [visibleIds, onVisibleIdsChange])

  const totalPages = Math.max(1, Math.ceil(filtres.length / PAGE_SIZE))
  const safePage = Math.min(currentPage, totalPages - 1)

  useEffect(() => {
    setPageInput(String(safePage + 1))
  }, [safePage])

  if (amendments.length === 0) {
    return (
      <div className="rounded-lg border border-dashed border-ink-300 bg-white dark:bg-surface dark:border-ink-700 p-10 text-center">
        <p className="text-slate-500 dark:text-slate-300 text-sm">
          Aucun amendement chargé pour l'instant. Importe un fichier JSON ci-dessus pour commencer.
        </p>
      </div>
    )
  }

  const startIdx = safePage * PAGE_SIZE
  const pageItems = filtres.slice(startIdx, startIdx + PAGE_SIZE)

  function handlePageJump(e) {
    if (e) e.preventDefault()
    const parsed = parseInt(pageInput, 10)
    if (Number.isNaN(parsed)) {
      setPageInput(String(safePage + 1))
      return
    }
    const clamped = Math.max(0, Math.min(totalPages - 1, parsed - 1))
    setCurrentPage(clamped)
    setPageInput(String(clamped + 1))
  }

  // Les index transmis sont ceux de la liste complète (cf. `filtres`).
  function handleDragStart(e, index) {
    e.dataTransfer.setData('text/plain', String(index))
    e.dataTransfer.effectAllowed = 'move'
  }

  function handleDrop(e, targetIndex) {
    e.preventDefault()
    const fromIndex = Number(e.dataTransfer.getData('text/plain'))
    if (Number.isNaN(fromIndex) || fromIndex === targetIndex) return
    onReorder(fromIndex, targetIndex)
  }

  function handleExportRtf() {
    const fileName = window.prompt("Comment souhaitez-vous nommer ce fichier d'export ?", "amendements_export")
    if (fileName === null) return
    const finalName = fileName.trim() || "amendements_export"
    downloadRtf(amendments, `${finalName}.rtf`)
  }

  function handleExportEloi() {
    const fileName = window.prompt("Comment souhaitez-vous nommer ce fichier d'export Éloi ?", "amendements_eloi")
    if (fileName === null) return
    const finalName = fileName.trim() || "amendements_eloi"
    downloadEloiJson(amendments, `${finalName}.json`)
  }

  return (
    <div className="w-full min-w-0 rounded-lg border border-ink-300 bg-white dark:bg-surface dark:border-ink-700 overflow-hidden">
      <div className="bg-slate-100/80 dark:bg-slate-900/50 border-b border-ink-200 dark:border-ink-700 px-4 py-2.5 flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-sm font-medium text-slate-900 dark:text-plume">
            {bilan.classes > 0 ? `${bilan.classes} amendements classés` : `${amendments.length} amendements chargés`}
          </p>
          {/* Origine de la liasse (dossier législatif et étape, fichier, exemple) */}
          {source && (
            <p className="mt-0.5 text-xs text-slate-600 dark:text-slate-400 break-words" title={source}>
              📁 {source}
            </p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2 w-full sm:w-auto">
          <label className="inline-flex items-center gap-1.5 text-xs font-medium text-slate-700 dark:text-slate-300">
            Trier :
            <select
              value={tri}
              onChange={(e) => { setTri(e.target.value); setCurrentPage(0) }}
              className="min-h-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-[#12131A] px-2.5 py-2 text-xs text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-[#D91227]/40"
            >
              {TRIS.map((t) => <option key={t.cle} value={t.cle}>{t.libelle}</option>)}
            </select>
          </label>
          {idsDoublons.length > 0 && onDeleteDoublons && (
            <button
              type="button"
              onClick={() => onDeleteDoublons(idsDoublons)}
              title="Retire les copies redéposées par le même auteur devant la même commission ; l'amendement d'origine est conservé."
              className="shrink-0 min-h-[44px] touch-manipulation rounded-md border border-rose-300 bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-800 hover:bg-rose-100 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300 dark:hover:bg-rose-900/50 transition-colors whitespace-nowrap"
            >
              Supprimer les doublons ({idsDoublons.length})
            </button>
          )}
          <button
            type="button"
            onClick={() => {
              if (!masquerEcartes && (categorieFiltre === 'ecarte' || categorieFiltre === 'doublon')) setCategorieFiltre('')
              setMasquerEcartes(v => !v)
              setCurrentPage(0)
            }}
            className={`inline-flex items-center gap-1.5 min-h-[44px] touch-manipulation px-3 py-2 text-xs font-semibold rounded-md border transition-colors text-left ${
              masquerEcartes
                ? 'bg-amber-100 text-amber-900 border-amber-300 dark:bg-amber-950/60 dark:text-amber-200 dark:border-amber-700 shadow-sm'
                : 'bg-white text-slate-700 border-slate-300 dark:bg-[#12131A] dark:text-slate-300 dark:border-slate-600 hover:bg-slate-50'
            }`}
            title="Masquer les amendements écartés (irrecevables, retirés ou doublons) pour afficher uniquement la séance"
          >
            <span>{masquerEcartes ? '⚖️ Séance seule (écartés masqués)' : '👁️ Masquer les amendements écartés'}</span>
          </button>
          {selectedId != null && onJumpToDetail && (
            <button
              type="button"
              onClick={onJumpToDetail}
              className="lg:hidden inline-flex items-center gap-1.5 min-h-[44px] touch-manipulation px-3 py-2 text-xs font-semibold rounded-md border border-[#D91227]/40 bg-[#D91227]/10 text-[#D91227] dark:bg-[#D91227]/20 dark:text-red-300 transition-colors"
            >
              Voir la fiche ↓
            </button>
          )}
        </div>
      </div>
      <BilanClassement bilan={bilan} categorieActive={categorieFiltre} onFiltrer={handleFiltrerCategorie} />
      <AmendmentSearchBar
        motsCles={optionsRecherche.motsCles}
        auteurs={optionsRecherche.auteurs}
        articles={optionsRecherche.articles}
        groupes={optionsRecherche.groupes}
        filtre={filtre}
        onRechercher={handleRechercher}
        nbResultats={filtres.length}
        nbTotal={amendments.length}
      />
      <div className="flex items-center justify-between gap-2 px-4 py-1.5 bg-slate-50 dark:bg-[#12131A] border-b border-ink-200 dark:border-ink-700 text-xs text-slate-600 dark:text-slate-400 xl:hidden">
        <span>↔️ Faites défiler le tableau horizontalement pour voir toutes les colonnes</span>
      </div>
      <div data-demo="tableau" className="w-full min-w-0 block overflow-x-auto scroll-thin">
        <table className="w-full border-collapse divide-y divide-gray-200 dark:divide-gray-800 text-left">
          <thead className="bg-gray-100 dark:bg-[#1A1B22] border-b border-gray-200 dark:border-gray-800">
            <tr>
              <th data-demo="col-art-num" className="px-2 py-3.5 text-center text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-14 whitespace-nowrap">Art.</th>
              <th data-demo="col-art-num" className="px-2 py-3.5 text-left text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-16 whitespace-nowrap">N°</th>
              <th data-demo="col-auteur-groupe" className="px-2.5 py-3.5 text-left text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-36 max-w-[150px]">Auteur(s)</th>
              <th data-demo="col-auteur-groupe" className="px-2.5 py-3.5 text-left text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-24 whitespace-nowrap">Groupe</th>
              <th data-demo="col-impact" className="px-2.5 py-3.5 text-left text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-40">Point d'impact</th>
              <th data-demo="col-commission" className="px-2.5 py-3.5 text-left text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-48 max-w-[210px]">Commission / Thèmes</th>
              <th data-demo="col-extrait" className="px-3 py-3.5 text-left text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-auto min-w-[220px]">Extrait du dispositif</th>
              <th data-demo="col-statut" className="px-2.5 py-3.5 text-left text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-40 whitespace-nowrap">Statut</th>
              <th data-demo="col-actions" className="px-2.5 py-3.5 text-center text-xs font-bold text-slate-900 dark:text-white uppercase tracking-wider w-20 whitespace-nowrap">Actions</th>
            </tr>
          </thead>
          <tbody className="bg-white dark:bg-[#0B0C10] divide-y divide-gray-200 dark:divide-gray-800">
            {pageItems.length === 0 && (
              <tr>
                <td colSpan={9} className="px-4 py-10 text-center text-sm text-slate-500 dark:text-slate-400">
                  Aucun amendement ne correspond à cette recherche.
                </td>
              </tr>
            )}
            {pageItems.map(({ a, idx }) => {
              const statut = a.statut || a.resultat_ia?.statut
              const groupe = a.groupe_politique || a.groupe || a.resultat_ia?.groupe_politique || a.resultat_ia?.groupe
              const isSelected = a.id === selectedId
              
              const isPending = isClassifying && !a.resultat_ia && !a.statut;
              const statutToDisplay = isPending ? "En cours..." : statut;
              
              let auteursText = a.auteurs
              if (Array.isArray(auteursText)) {
                auteursText = auteursText.join(', ')
              }
              auteursText = auteursText || '—'

              const estRapporteur = a.est_rapporteur || a.rapporteur || a.role === 'Rapporteur' || a.typeAuteur === 'Rapporteur'
              const estGouvernement = a.est_gouvernement || a.role === 'Gouvernement' || groupe === 'GOUVERNEMENT' || a.typeAuteur === 'Gouvernement'

              return (
                <tr 
                  key={a.id ?? `fallback-${idx}`}
                  draggable={tri === 'texte'}
                  title={tri === 'texte' ? undefined : 'Pour réordonner par glisser-déposer, triez par « Ordre du texte ».'}
                  onDragStart={(e) => handleDragStart(e, idx)}
                  onDragOver={(e) => e.preventDefault()}
                  onDrop={(e) => handleDrop(e, idx)}
                  onClick={() => onSelect && onSelect(a.id)}
                  className={`cursor-pointer touch-manipulation transition-colors ${isSelected ? 'bg-slate-100 dark:bg-[#1A1B22] border-l-4 border-l-[#D91227]' : 'dark:bg-[#0B0C10] hover:bg-slate-50 dark:hover:bg-gray-900/50'}`}
                >
                  <td className="px-2 py-3 w-14 text-xs font-semibold text-slate-800 dark:text-slate-200 text-center align-top whitespace-nowrap" title={a.article}>
                    {formaterArticle(a.article)}
                  </td>
                  <td className="px-2 py-3 w-16 text-xs font-semibold text-slate-900 dark:text-white align-top whitespace-nowrap" title={a.numero}>
                    {a.numero}
                  </td>
                  <td className="px-2.5 py-3 text-xs text-slate-800 dark:text-slate-200 w-36 max-w-[150px] align-top">
                    <div className="flex flex-col items-start gap-1">
                      <span className="break-words leading-snug" title={auteursText}>{auteursText}</span>
                      {estRapporteur && (
                        <span
                          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-50 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300 border border-amber-300 dark:border-amber-700 shadow-xs"
                          title="Amendement déposé en qualité de Rapporteur au nom de la commission"
                        >
                          <span aria-hidden="true">📋</span> Rapporteur
                        </span>
                      )}
                      {estGouvernement && (
                        <span
                          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold bg-slate-100 text-slate-800 dark:bg-slate-800 dark:text-slate-200 border border-slate-300 dark:border-slate-700 shadow-xs"
                          title="Amendement d'initiative gouvernementale (Exécutif)"
                        >
                          <span aria-hidden="true">🏛️</span> Exécutif
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="px-2.5 py-3 text-xs text-slate-800 dark:text-slate-200 w-24 whitespace-nowrap align-top">
                    {(groupe || a.groupe_politique_ref || a.groupRef) ? (
                      <div className="flex items-start">
                        <PoliticalGroupTag
                          group={groupe}
                          groupRef={a.groupe_politique_ref || a.groupRef}
                        />
                      </div>
                    ) : (
                      <span className="text-xs text-slate-400">—</span>
                    )}
                  </td>
                  <td className="px-2.5 py-3 text-xs text-slate-800 dark:text-slate-200 w-40 align-top">
                    <div className="flex flex-col gap-1 items-start">
                      <ImpactBadge
                        type={
                          typeof a.point_impact === 'string'
                            ? a.point_impact
                            : (a.point_impact?.type || '')
                        }
                      />
                      {(a.alerte_tombant || (Array.isArray(a.tombe_si_adoption_de) && a.tombe_si_adoption_de.length > 0)) && (
                        <span
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-50 text-rose-800 dark:bg-rose-950/60 dark:text-rose-300 border border-rose-300 dark:border-rose-800 shadow-xs"
                          title={`Cet amendement devient sans objet (tombe) si l'amendement ${Array.isArray(a.tombe_si_adoption_de) && a.tombe_si_adoption_de.length > 0 ? a.tombe_si_adoption_de.join(', ') : (a.parent_suppression_numero || 'de suppression')} est adopté.`}
                        >
                          <span aria-hidden="true">⚠️</span> {a.alerte_tombant || `Tombe si adoption de ${(a.tombe_si_adoption_de || []).join(', ')}`}
                        </span>
                      )}
                      {a.est_cavalier_art45 && (
                        <span
                          className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-50 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300 border border-amber-300 dark:border-amber-700 shadow-xs"
                          title="Signal faible de cavalier législatif (Article 45 de la Constitution) : absence de lien direct ou indirect constaté avec le texte."
                        >
                          <span aria-hidden="true">⚖️</span> Risque Art. 45
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="px-2.5 py-3 text-xs w-48 max-w-[210px] align-top">
                    <CommissionKeywords
                      commission={a.commission}
                      commissionLibelle={a.commission_libelle}
                      motsCles={a.commission_mots_cles}
                      horsChamp={a.commission_hors_champ}
                    />
                  </td>
                  <td className="px-3 py-3 text-xs text-slate-800 dark:text-slate-200 w-auto min-w-[220px] align-top whitespace-normal break-words leading-relaxed">
                    <ExtraitDispositif text={a.dispositif} />
                  </td>
                  <td className="px-2.5 py-3 text-xs whitespace-nowrap align-top w-40">
                    <div className="flex flex-col gap-1 items-start">
                      <div className="flex items-center gap-1.5">
                        {isPending ? (
                          <GroupeBadge statut={statutToDisplay} groupe={groupe} isPending={isPending} />
                        ) : (
                          <div className="relative group/arbitrage inline-flex items-center">
                            <select
                              value={
                                (statutToDisplay || '').includes('commune')
                                  ? 'Discussion commune'
                                  : ((statutToDisplay || '').includes('identique')
                                      ? 'Identique'
                                      : ((statutToDisplay || '').includes('doublon')
                                          ? 'Doublon'
                                          : ((statutToDisplay || '').includes('écarte') || (statutToDisplay || '').includes('écarté')
                                              ? 'Écarté'
                                              : 'Isolé')))
                              }
                              onChange={(e) => {
                                e.stopPropagation()
                                if (onArbitrage) onArbitrage(a.id, e.target.value)
                              }}
                              onClick={(e) => e.stopPropagation()}
                              className={`cursor-pointer min-h-[44px] touch-manipulation text-xs font-semibold rounded-full pl-3 pr-6 py-2 border appearance-none transition-all focus:outline-none focus:ring-2 focus:ring-[#D91227]/40 ${
                                (statutToDisplay || '').includes('commune')
                                  ? 'bg-purple-100 text-purple-900 border-purple-300 dark:bg-purple-950/60 dark:text-purple-200 dark:border-purple-800'
                                  : ((statutToDisplay || '').includes('identique')
                                      ? 'bg-blue-100 text-blue-900 border-blue-300 dark:bg-blue-950/60 dark:text-blue-200 dark:border-blue-800'
                                      : ((statutToDisplay || '').includes('doublon') || (statutToDisplay || '').includes('écarte') || (statutToDisplay || '').includes('écarté')
                                          ? 'bg-rose-100 text-rose-900 border-rose-300 dark:bg-rose-950/60 dark:text-rose-200 dark:border-rose-800'
                                          : 'bg-slate-100 text-slate-800 border-slate-300 dark:bg-slate-800 dark:text-slate-200 dark:border-slate-700'))
                              }`}
                              title="Requalification manuelle en 1 clic (Human-in-the-Loop)"
                            >
                              <option value="Discussion commune">Discussion commune</option>
                              <option value="Identique">Identique</option>
                              <option value="Isolé">Isolé</option>
                              <option value="Écarté">Écarté</option>
                              <option value="Doublon">Doublon</option>
                            </select>
                            <span className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-[8px] text-slate-500">
                              ▼
                            </span>
                          </div>
                        )}

                        {/* 💡 Raisonnement IA (cliquable pour tactile + info-bulle au survol desktop) */}
                        {a.resultat_ia?.analyse_intention && (
                          <div className="group relative inline-flex">
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation()
                                setOpenReasoningId((prev) => (prev === a.id ? null : a.id))
                              }}
                              aria-expanded={openReasoningId === a.id}
                              aria-label="Afficher le raisonnement de l'IA"
                              title={a.resultat_ia.analyse_intention}
                              className={`inline-flex items-center justify-center min-h-[44px] min-w-[44px] rounded-md border text-sm transition-colors touch-manipulation ${
                                openReasoningId === a.id
                                  ? 'border-amber-400 bg-amber-50 dark:border-amber-600 dark:bg-amber-950/50'
                                  : 'border-slate-200 dark:border-slate-700 bg-white dark:bg-[#12131A] hover:bg-slate-100 dark:hover:bg-slate-800'
                              }`}
                            >
                              💡
                            </button>
                            {openReasoningId !== a.id && (
                              <div className="pointer-events-none hidden [@media(hover:hover)]:block absolute z-50 opacity-0 group-hover:opacity-100 transition-opacity duration-200 bottom-full right-0 mb-2 w-64 bg-slate-900 text-white text-xs rounded-lg shadow-xl p-2.5 leading-relaxed whitespace-normal">
                                <p className="font-semibold text-amber-300 mb-1">
                                  {(statutToDisplay === 'Identique' || a.resultat_ia.analyse_intention?.startsWith('Détecté mécaniquement')) ? '⚙️ Tri Mécanique' : '🧠 Raisonnement IA'}
                                </p>
                                <p>{a.resultat_ia.analyse_intention}</p>
                                {a.resultat_ia.niveau_confiance != null && (
                                  <p className="text-slate-400 mt-1">Confiance : {(a.resultat_ia.niveau_confiance * 100).toFixed(0)}%</p>
                                )}
                                <div className="absolute top-full right-4 -mt-[1px] border-4 border-transparent border-t-slate-900" />
                              </div>
                            )}
                          </div>
                        )}
                      </div>

                      {openReasoningId === a.id && a.resultat_ia?.analyse_intention && (
                        <div
                          onClick={(e) => e.stopPropagation()}
                          className="w-64 max-w-full whitespace-normal rounded-lg bg-slate-900 text-white text-xs p-2.5 leading-relaxed shadow-md"
                        >
                          <p className="font-semibold text-amber-300 mb-1">
                            {(statutToDisplay === 'Identique' || a.resultat_ia.analyse_intention?.startsWith('Détecté mécaniquement')) ? '⚙️ Tri Mécanique' : '🧠 Raisonnement IA'}
                          </p>
                          <p>{a.resultat_ia.analyse_intention}</p>
                          {a.resultat_ia.niveau_confiance != null && (
                            <p className="text-slate-400 mt-1">Confiance : {(a.resultat_ia.niveau_confiance * 100).toFixed(0)}%</p>
                          )}
                        </div>
                      )}

                      {/* Pastille Arbitré manuellement */}
                      {(a.arbitrage_manuel || a.arbitre_manuellement) && (
                        <span
                          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-50 text-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-300 border border-emerald-300 dark:border-emerald-700 shadow-xs"
                          title="Statut arbitré manuellement par l'administrateur"
                        >
                          <span>✍️</span> Arbitré manuellement
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="px-2.5 py-3 whitespace-nowrap text-center text-xs font-medium w-20 align-top">
                    <button
                      type="button"
                      onClick={(e) => { e.stopPropagation(); if (onDelete) onDelete(a.id); }}
                      className="inline-flex items-center justify-center min-h-[44px] min-w-[44px] touch-manipulation rounded-md border border-slate-200 dark:border-slate-700 px-3 py-2 text-xs font-medium text-slate-600 dark:text-slate-300 hover:text-rose-600 hover:border-rose-300 hover:bg-rose-50 dark:hover:bg-rose-950/40 transition-colors"
                      title="Retirer cet amendement de la liste de travail"
                    >
                      Retirer
                    </button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {/* ── PAGINATION ── */}
      {totalPages > 1 && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-ink-200 dark:border-ink-700 bg-slate-50 dark:bg-[#12131A] px-4 py-3">
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Page {safePage + 1} / {totalPages} — Amendements {startIdx + 1}–{Math.min(startIdx + PAGE_SIZE, filtres.length)} sur {filtres.length}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <form onSubmit={handlePageJump} className="inline-flex items-center gap-1.5">
              <label htmlFor="page-jump-input" className="text-xs text-slate-500 dark:text-slate-400">
                Page
              </label>
              <input
                id="page-jump-input"
                type="number"
                min={1}
                max={totalPages}
                value={pageInput}
                onChange={(e) => setPageInput(e.target.value)}
                onBlur={handlePageJump}
                aria-label="Aller à la page"
                className="w-16 min-h-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 bg-white dark:bg-[#0B0C10] px-2.5 py-2 text-xs text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-[#D91227]/40"
              />
              <button
                type="submit"
                className="min-h-[44px] min-w-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 px-3 py-2 text-xs font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 transition-colors"
              >
                Aller
              </button>
            </form>
            <button
              type="button"
              disabled={safePage === 0}
              onClick={() => setCurrentPage(p => Math.max(0, p - 1))}
              className="min-h-[44px] min-w-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 px-3 py-2 text-xs font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              ← Précédent
            </button>
            <button
              type="button"
              disabled={safePage >= totalPages - 1}
              onClick={() => setCurrentPage(p => Math.min(totalPages - 1, p + 1))}
              className="min-h-[44px] min-w-[44px] touch-manipulation rounded-md border border-slate-300 dark:border-slate-600 px-3 py-2 text-xs font-medium text-slate-700 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-slate-800 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              Suivant →
            </button>
          </div>
        </div>
      )}

      <div className="flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 border-t border-ink-100 dark:border-ink-700 bg-ink-50/50 dark:bg-obsidienne/50 px-4 py-3">
        <div className="flex flex-col gap-1">
          <span className="text-sm font-medium text-slate-800 dark:text-slate-200">
            {amendments.length} amendement{amendments.length > 1 ? 's' : ''} chargé{amendments.length > 1 ? 's' : ''}
          </span>
          <span className="text-xs text-ink-500 dark:text-ink-300">
            Export au format du préjaune de l'Assemblée (RTF) ou en JSON (sauvegarde complète).
          </span>
        </div>
        <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 w-full sm:w-auto">
          {onExportJson && (
            <button
              type="button"
              disabled={amendments.length === 0}
              onClick={onExportJson}
              className="w-full sm:w-auto min-h-[44px] touch-manipulation rounded-md bg-slate-800 text-white dark:bg-slate-200 dark:text-slate-900 px-3.5 py-2 text-xs sm:text-sm font-medium hover:bg-slate-700 dark:hover:bg-slate-300 disabled:opacity-50 disabled:cursor-not-allowed transition-colors whitespace-nowrap text-center"
            >
              Exporter en JSON
            </button>
          )}
          <button
            type="button"
            disabled={amendments.length === 0}
            onClick={handleExportEloi}
            className="w-full sm:w-auto min-h-[44px] touch-manipulation rounded-md bg-[#D91227] text-white px-3.5 py-2 text-xs sm:text-sm font-semibold hover:bg-[#b00f20] disabled:opacity-50 disabled:cursor-not-allowed transition-colors whitespace-nowrap text-center shadow-xs"
            title="Export au format standardisé AN Éloi / LexImpact"
          >
            📋 Export Éloi (AN)
          </button>
          <button
            type="button"
            disabled={amendments.length === 0}
            onClick={handleExportRtf}
            className="w-full sm:w-auto min-h-[44px] touch-manipulation rounded-md border border-slate-700 dark:border-slate-300 px-3.5 py-2 text-xs sm:text-sm font-medium text-slate-900 dark:text-plume hover:bg-slate-100 dark:hover:bg-slate-800 disabled:border-ink-300 disabled:text-ink-400 disabled:cursor-not-allowed transition-colors whitespace-nowrap text-center"
          >
            Exporter en préjaune (.rtf)
          </button>
        </div>
      </div>
    </div>
  )
}
