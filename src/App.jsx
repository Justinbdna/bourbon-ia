import { useState, useRef, useEffect, useMemo } from 'react'
import ImportPanel from './components/ImportPanel'
import AmendmentTable from './components/AmendmentTable'
import AmendmentDetail from './components/AmendmentDetail'
import LawParticipants from './components/LawParticipants'
import ClassifyButton from './components/ClassifyButton'
import { classifyAmendmentsV2, normalizeAmendments, trierSansIA, doitPasserParIA } from './api/classify'
import ThemeToggle from './components/ThemeToggle'
import AISettingsModal from './components/AISettingsModal'
import ConsentModal from './components/ConsentModal'
import DemoGuidee from './components/DemoGuidee'
import { encrypt, decrypt } from './utils/crypto'
import {
  SESSION_STORAGE_KEY,
  saveEncryptedSession,
  loadEncryptedSession,
  clearEncryptedSession,
} from './utils/sessionStorage'

const STORAGE_KEY = SESSION_STORAGE_KEY

// Fournisseur d'IA au premier lancement (avant tout choix dans ⚙️ Réglages IA) :
//  • poste local, réseau privé / intranet AN / serveur école → IA locale, mode souverain ;
//  • démo publique en ligne (*.vercel.app) → « Groq (Démo) » : le serveur Vercel
//    n'a pas de LLM local.
// VITE_AI_PROVIDER_DEFAUT force le choix si défini.
function fournisseurIAParDefaut() {
  const force = import.meta.env.VITE_AI_PROVIDER_DEFAUT
  if (['local', 'groq', 'groq_auto'].includes(force)) return force
  return 'local'
}

export default function App() {
  const [hasEntered, setHasEntered] = useState(false)
  const [amendments, setAmendments] = useState([])
  const [sourceLabel, setSourceLabel] = useState(null)
  const [selectedId, setSelectedId] = useState(null)
  const [visibleIds, setVisibleIds] = useState([])
  const [isClassifying, setIsClassifying] = useState(false)
  const [currentAnalyzing, setCurrentAnalyzing] = useState(null)
  const [classifyError, setClassifyError] = useState(null)
  const [warnings, setWarnings] = useState([])
  const [isSettingsOpen, setIsSettingsOpen] = useState(false)
  const [isReasoningMode, setIsReasoningMode] = useState(false)
  const [progressInfo, setProgressInfo] = useState(null)
  const [showCloudWarning, setShowCloudWarning] = useState(false)
  const [demoActive, setDemoActive] = useState(false)
  // Tri par règles préalable à l'alerte cloud (cf. handleClassify).
  const [triEnCours, setTriEnCours] = useState(false)
  // Dernière liste connue, lue par les actions de la démo guidée (closures stables).
  const amendmentsRef = useRef(amendments)
  amendmentsRef.current = amendments

  // Consentement RGPD (sessionStorage = volatile)
  const [consentAsked, setConsentAsked] = useState(() => sessionStorage.getItem('bourbon_consent') !== null)
  const [consentGiven, setConsentGiven] = useState(() => sessionStorage.getItem('bourbon_consent') === 'true')
  const [showConsentModal, setShowConsentModal] = useState(false)

  const abortRef = useRef(false)
  const abortControllerRef = useRef(null)
  const tableSectionRef = useRef(null)
  const detailSectionRef = useRef(null)

  const [aiSettings, setAiSettings] = useState({ provider: fournisseurIAParDefaut(), apiKey: '', localUrl: 'http://localhost:1234/v1' })

  // ─── Restauration des paramètres IA chiffrés ───
  useEffect(() => {
    async function restoreSettings() {
      // 1. Nettoyage de sécurité : supprimer toute ancienne version en clair si elle existe
      const plainSaved = localStorage.getItem('bourbon_ai_settings')
      if (plainSaved) {
        try {
          const parsed = JSON.parse(plainSaved)
          if (parsed && typeof parsed === 'object') {
            setAiSettings(parsed)
          }
        } catch {
          // ignore parsing error
        }
        localStorage.removeItem('bourbon_ai_settings')
      }

      // 2. Déchiffrement sécurisé des paramètres stockés
      const cipher = localStorage.getItem('bourbon_ai_settings_encrypted')
      if (cipher) {
        try {
          const json = await decrypt(cipher)
          const parsed = JSON.parse(json)
          if (parsed && typeof parsed === 'object') {
            setAiSettings(parsed)
          }
        } catch (e) {
          console.warn('Impossible de déchiffrer les paramètres IA stockés.', e)
        }
      }
    }
    restoreSettings()
  }, [])

  // ─── Restauration de session chiffrée ───
  useEffect(() => {
    if (!consentGiven) return
    let cancelled = false
    async function restore() {
      const stored = await loadEncryptedSession(STORAGE_KEY)
      if (!stored || cancelled) return
      try {
        const json = await decrypt(stored)
        const parsed = JSON.parse(json)
        if (!cancelled && Array.isArray(parsed) && parsed.length > 0) {
          setAmendments(parsed)
        }
      } catch (e) {
        console.warn('Impossible de restaurer la session chiffrée (clé expirée ou données corrompues).', e)
        await clearEncryptedSession(STORAGE_KEY)
      }
    }
    restore()
    return () => { cancelled = true }
  }, [consentGiven])

  // ─── Auto-save chiffré (debounce 3s pour éviter la saturation CPU pendant la classification) ───
  useEffect(() => {
    if (!consentGiven || amendments.length === 0) return
    let cancelled = false
    const debounceTimer = setTimeout(async () => {
      try {
        const cipher = await encrypt(JSON.stringify(amendments))
        if (!cancelled) {
          await saveEncryptedSession(STORAGE_KEY, cipher)
        }
      } catch (e) {
        console.warn("Échec de l'auto-save chiffré.", e)
      }
    }, 3000)
    return () => { cancelled = true; clearTimeout(debounceTimer) }
  }, [amendments, consentGiven])

  // ─── Nettoyage au démontage (anti memory leak) ───
  useEffect(() => {
    return () => {
      abortRef.current = true
      if (abortControllerRef.current) abortControllerRef.current.abort()
    }
  }, [])

  // ─── Séquence d'apparition RGPD (cooldown de 3s après l'entrée dans l'application) ───
  useEffect(() => {
    let timer = null
    // Pas pendant la démo guidée : la question est posée une fois la démo terminée.
    if (hasEntered && !consentAsked && !demoActive) {
      timer = setTimeout(() => {
        setShowConsentModal(true)
      }, 3000)
    }
    return () => {
      if (timer) clearTimeout(timer)
    }
  }, [hasEntered, consentAsked, demoActive])

  function handleConsentAccept() {
    sessionStorage.setItem('bourbon_consent', 'true')
    setConsentGiven(true)
    setConsentAsked(true)
    setShowConsentModal(false)
  }

  function handleConsentRefuse() {
    sessionStorage.setItem('bourbon_consent', 'false')
    setConsentGiven(false)
    setConsentAsked(true)
    setShowConsentModal(false)
    clearEncryptedSession(STORAGE_KEY)
  }

  async function handleSaveSettings(newSettings) {
    setAiSettings(newSettings)
    localStorage.removeItem('bourbon_ai_settings') // Sécurité : pas de stockage en clair
    try {
      const cipher = await encrypt(JSON.stringify(newSettings))
      localStorage.setItem('bourbon_ai_settings_encrypted', cipher)
    } catch (e) {
      console.warn('Échec du chiffrement des paramètres IA.', e)
    }
  }

  const amendmentsById = useMemo(
    () => new Map(amendments.map((a) => [a.id, a])),
    [amendments]
  )
  const selected = selectedId != null ? (amendmentsById.get(selectedId) ?? null) : null

  const navigationIds = useMemo(
    () => (visibleIds.length > 0 ? visibleIds : amendments.map((a) => a.id)),
    [visibleIds, amendments]
  )
  const currentNavIndex = selectedId != null ? navigationIds.indexOf(selectedId) : -1
  const hasPreviousAmendment = currentNavIndex > 0
  const hasNextAmendment = currentNavIndex >= 0 && currentNavIndex < navigationIds.length - 1

  function scrollToDetailOnStacked() {
    if (typeof window !== 'undefined' && window.innerWidth < 1024) {
      requestAnimationFrame(() => {
        detailSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      })
    }
  }

  function handleSelectAmendment(id) {
    setSelectedId(id)
    if (id != null) scrollToDetailOnStacked()
  }

  function handleBackToTable() {
    tableSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  function handleNavigateAmendment(delta) {
    if (currentNavIndex < 0) return
    const nextIdx = currentNavIndex + delta
    if (nextIdx >= 0 && nextIdx < navigationIds.length) {
      setSelectedId(navigationIds[nextIdx])
    }
  }

  // Parcours unique avec sortie anticipée pour extraire les métadonnées de lot.
  const { firstDossierRef, premierUidAmendement, firstTitle } = useMemo(() => {
    let dossierRef = null
    let uid = null
    let title = undefined
    for (let i = 0; i < amendments.length; i++) {
      const a = amendments[i]
      if (!dossierRef && a.dossier_ref) {
        dossierRef = a.dossier_ref
      }
      if (!uid) {
        const candidate = a.uid || a.id || ''
        if (String(candidate).startsWith('AM')) {
          uid = a.uid || a.id
        }
      }
      if (title === undefined && a.title) {
        title = a.title
      }
      if (dossierRef && uid && title !== undefined) break
    }
    return { firstDossierRef: dossierRef, premierUidAmendement: uid, firstTitle: title }
  }, [amendments])

  // Dossier législatif du lot courant : l'amendement sélectionné prime s'il en porte une.
  const dossierRefCourant = selected?.dossier_ref || firstDossierRef || null

  async function handleImport(list, label) {
    try {
      const cleanList = await normalizeAmendments(list)
      // Données de test des badges de conformité UE — DÉVELOPPEMENT UNIQUEMENT.
      // `import.meta.env.DEV` vaut false au build : rien n'est servi en production.
      if (import.meta.env.DEV && new URLSearchParams(window.location.search).has('demoUE')) {
        const { appliquerFixturesUE } = await import('./data/euComplianceFixtures.js')
        appliquerFixturesUE(cleanList)
      }
      setAmendments(cleanList)
      setSourceLabel(label)
      setSelectedId(cleanList[0]?.id ?? null)
      setClassifyError(null)
      setWarnings([])
    } catch (err) {
      setClassifyError(err.message)
    }
  }

  async function handleLoadSample() {
    // Import dynamique : le jeu d'exemple (341 amendements réels, ~900 Ko)
    // devient un chunk séparé, téléchargé uniquement si l'utilisateur le
    // demande. Sans cela il alourdissait le bundle initial de tous les
    // visiteurs, y compris ceux qui importent leur propre fichier.
    const { default: sampleAmendments } = await import('./data/sampleAmendments.json')
    await handleImport(sampleAmendments, "Jeu de données d'exemple")
  }

  // ─── Démo guidée : actions exécutées par le bot (cf. DemoGuidee) ───
  // Aucune n'appelle l'IA ni ne supprime de données.
  const actionsDemo = {
    chargerExemple: handleLoadSample,
    async trierSansIA() {
      setAmendments(await trierSansIA(amendmentsRef.current))
    },
  }

  function lancerDemo() {
    if (isClassifying) return
    if (amendments.length > 0 && !window.confirm("La démo guidée remplace les amendements chargés par le jeu d'exemple. Continuer ?")) return
    setDemoActive(true)
  }

  function handleStopClassify() {
    abortRef.current = true
    if (abortControllerRef.current) abortControllerRef.current.abort()
  }

  async function handleClassify() {
    // ── MODALE CLOUD BLOQUANTE ──
    // Le tri par règles (sans IA) se fait d'abord sur le serveur Bourbon.IA :
    // l'alerte n'apparaît que s'il reste des amendements à envoyer à l'IA cloud.
    if (aiSettings.provider !== 'local') {
      setTriEnCours(true)
      setClassifyError(null)
      try {
        const mecaniques = await trierSansIA(amendments)
        setAmendments(mecaniques)
        if (!mecaniques.some(doitPasserParIA)) return
      } catch (err) {
        setClassifyError(err.message || 'Erreur inconnue lors du classement.')
        return
      } finally {
        setTriEnCours(false)
      }
      setShowCloudWarning(true)
      return
    }
    executeClassify()
  }

  function handleCloudConfirm() {
    setShowCloudWarning(false)
    executeClassify()
  }

  async function executeClassify() {
    setIsClassifying(true)
    setClassifyError(null)
    setWarnings([])
    abortRef.current = false

    // Nettoyer les anciens résultats avant de démarrer (sauf amendements arbitrés manuellement)
    setAmendments(prev => prev.map(a => {
      if (a.arbitrage_manuel || a.arbitre_manuellement) return a
      const copy = { ...a }
      delete copy.resultat_ia
      return copy
    }))

    const controller = new AbortController()
    abortControllerRef.current = controller

    setProgressInfo({ current: 0, total: amendments.length })

    try {
      setCurrentAnalyzing({ uid: '', numero: '...', index: 0, total: amendments.length })
      const v2Results = await classifyAmendmentsV2(amendments, {
        aiSettings,
        isReasoningMode,
        signal: controller.signal,
        onMechanical: (mecResults) => {
          // Met à jour l'état avec le tri mécanique pur immédiatement
          setAmendments(mecResults)
        },
        onProgress: (partialResult, idx, total) => {
          if (partialResult) {
            setCurrentAnalyzing({ 
              uid: partialResult.id, 
              numero: partialResult.id?.split('-').pop() || '?',
              index: idx, 
              total 
            })
          }
          setProgressInfo(prev => prev ? { ...prev, current: idx, total } : null)
        },
      })

      // Le V2 retourne les amendements COMPLETS (pas juste resultat_ia)
      setAmendments(v2Results)
      setCurrentAnalyzing(null)

    } catch (err) {
      if (err.name === 'AbortError') {
        setWarnings(prev => [...prev, "Classement annulé par l'utilisateur."])
      } else {
        console.error('Erreur classement V2:', err)
        setClassifyError(err.message || 'Erreur inconnue lors du classement.')
      }
    } finally {
      abortControllerRef.current = null
      setIsClassifying(false)
      setProgressInfo(null)
      setCurrentAnalyzing(null)
    }
  }

  function handleReorder(fromIndex, toIndex) {
    setAmendments((prev) => {
      const updated = [...prev]
      const [moved] = updated.splice(fromIndex, 1)
      updated.splice(toIndex, 0, moved)
      return updated
    })
  }

  function handleDelete(id) {
    const confirmed = window.confirm(
      "Retirer définitivement cet amendement de la liste de travail ?"
    )
    if (!confirmed) return
    setAmendments((prev) => prev.filter((a) => a.id !== id))
    if (selectedId === id) setSelectedId(null)
  }

  function handleDeleteDoublons(ids) {
    const nb = ids.length
    const confirmed = window.confirm(
      `Retirer ${nb} doublon${nb > 1 ? 's' : ''} (même texte, même auteur, même commission) de la liste de travail ?\n` +
      "L'amendement d'origine de chaque auteur est conservé."
    )
    if (!confirmed) return
    const aRetirer = new Set(ids)
    setAmendments((prev) => prev.filter((a) => !aRetirer.has(a.id)))
    if (aRetirer.has(selectedId)) setSelectedId(null)
  }

  function handleArbitrage(id, nouveauStatut, cibleNumero = null) {
    setAmendments((prev) =>
      prev.map((a) => {
        if (a.id === id || a.uid === id) {
          const resIa = a.resultat_ia ? { ...a.resultat_ia } : {}
          const cible = cibleNumero !== null ? cibleNumero : (a.cible_numero || resIa.cible_numero || null)
          let groupeObj = null
          if (nouveauStatut === 'Identique') {
            groupeObj = { type: 'identiques', groupe_id: `id_manuel_${cible || a.numero || a.id}` }
          } else if (nouveauStatut === 'Discussion commune') {
            groupeObj = { type: 'discussion_commune', groupe_id: `dc_manuel_${cible || a.article || a.id}` }
          }
          resIa.statut = nouveauStatut
          resIa.groupe = groupeObj
          resIa.cible_numero = nouveauStatut === 'Isolé' ? null : cible
          resIa.id_discussion_cible = nouveauStatut === 'Isolé' ? null : cible
          resIa.arbitrage_manuel = true
          resIa.analyse_intention = `✍️ Statut requalifié manuellement en « ${nouveauStatut} »${cible && nouveauStatut !== 'Isolé' ? ` (cible : ${cible})` : ''} par l'administrateur.`
          resIa.justification = resIa.analyse_intention
          return {
            ...a,
            statut: nouveauStatut,
            statut_mecanique: nouveauStatut,
            cible_numero: nouveauStatut === 'Isolé' ? null : cible,
            arbitrage_manuel: true,
            arbitre_manuellement: true,
            date_arbitrage: new Date().toISOString(),
            resultat_ia: resIa,
          }
        }
        return a
      })
    )
  }

  function handleExport() {
    const fileName = window.prompt("Comment souhaitez-vous nommer ce fichier d'export ?", "amendements_export")
    if (fileName === null) return
    const finalName = fileName.trim() || "amendements_export"

    const payload = { amendements: amendments }
    const blob = new Blob([JSON.stringify(payload, null, 2)], {
      type: 'application/json',
    })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `${finalName}.json`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
  }

  function handleResetSession() {
    if (window.confirm("Voulez-vous vraiment réinitialiser la session ? Toutes les données non exportées seront perdues.")) {
      setAmendments([])
      setSelectedId(null)
      clearEncryptedSession(STORAGE_KEY)
      setSourceLabel(null)
    }
  }

  // ─── Badge de souveraineté (SANS EMOJI, texte brut) ───
  let sovereigntyBadge = null
  if (aiSettings.provider === 'local') {
    sovereigntyBadge = (
      <span className="bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-500/30 text-emerald-700 dark:text-emerald-400 px-3 sm:px-4 py-2 rounded-lg text-xs sm:text-sm font-medium flex items-center gap-2 transition-colors max-w-full">
        <span className="w-2.5 h-2.5 rounded-full bg-emerald-500 animate-pulse shrink-0"></span>
        <span>IA Locale (Souveraine)</span>
      </span>
    )
  } else if (aiSettings.provider === 'groq') {
    sovereigntyBadge = (
      <span className="bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-500/30 text-amber-700 dark:text-amber-400 px-3 sm:px-4 py-2 rounded-lg text-xs sm:text-sm font-medium flex items-center gap-2 transition-colors max-w-full">
        <span className="w-2.5 h-2.5 rounded-full bg-amber-500 animate-pulse shrink-0"></span>
        <span>Clé API (Personnalisée)</span>
      </span>
    )
  } else {
    sovereigntyBadge = (
      <span className="bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-500/30 text-rose-700 dark:text-rose-400 px-3 sm:px-4 py-2 rounded-lg text-xs sm:text-sm font-medium flex items-center gap-2 transition-colors max-w-full">
        <span className="w-2.5 h-2.5 rounded-full bg-rose-500 animate-pulse shrink-0"></span>
        <span>Groq (Démo non-souveraine)</span>
      </span>
    )
  }

  if (hasEntered) {
    const tabletSplitActive = Boolean(selected && !demoActive)
    return (
      <div className="min-h-screen bg-white dark:bg-[#0B0C10] overflow-x-clip">
      <header className="bg-[#F8F9FA] dark:bg-[#1A1B22] text-slate-800 dark:text-white border-b border-neutral-200/80 dark:border-gray-800 transition-colors">
        <div className="w-full max-w-[1440px] mx-auto px-4 sm:px-6 py-4 sm:py-6 flex flex-col sm:flex-row items-center justify-between gap-4">
          {/* Logo seul à gauche (double source light/dark) */}
          <img src="/bourbon-logo-black.svg" alt="Bourbon.IA Logo" className="h-14 sm:h-24 w-auto max-w-full object-contain shrink-0 dark:hidden block" />
          <img src="/bourbon-logo-white.svg" alt="Bourbon.IA Logo" className="h-14 sm:h-24 w-auto max-w-full object-contain shrink-0 hidden dark:block" />

          {/* Tout le bloc d'actions et le badge à droite avec ml-auto */}
          <div className="w-full sm:w-auto flex flex-col sm:flex-row items-center justify-center sm:justify-end gap-2 sm:gap-4 flex-wrap">
            {sovereigntyBadge}
            
            <div className="flex items-center gap-2 flex-wrap justify-center w-full sm:w-auto">
              {amendments.length > 0 && (
                <button
                  type="button"
                  onClick={handleResetSession}
                  className="bg-white dark:bg-neutral-800/50 hover:bg-rose-50 dark:hover:bg-rose-950/50 border border-neutral-200 dark:border-neutral-700/50 hover:border-rose-200 dark:hover:border-rose-500/50 text-slate-700 dark:text-neutral-300 hover:text-rose-600 dark:hover:text-rose-400 min-h-[44px] px-3 sm:px-4 py-2 rounded-lg text-xs sm:text-sm font-medium transition-all flex items-center gap-1.5 touch-manipulation"
                  title="Efface l'ensemble des amendements et réinitialise le classement."
                >
                  🗑️ Réinitialiser
                </button>
              )}

              <button
                type="button"
                onClick={lancerDemo}
                disabled={isClassifying || demoActive}
                className="bg-white dark:bg-neutral-800/50 hover:bg-neutral-100 dark:hover:bg-neutral-700/50 border border-neutral-200 dark:border-neutral-700/50 text-slate-700 dark:text-neutral-300 hover:text-slate-900 dark:hover:text-white min-h-[44px] px-3 sm:px-4 py-2 rounded-lg text-xs sm:text-sm font-medium transition-all flex items-center gap-1.5 shrink-0 disabled:opacity-50 touch-manipulation"
                title="Un bot présente l'outil étape par étape, puis vous rend la main."
              >
                ▶ Démo guidée
              </button>

              <button
                type="button"
                onClick={() => setIsSettingsOpen(true)}
                className="bg-white dark:bg-neutral-800/50 hover:bg-neutral-100 dark:hover:bg-neutral-700/50 border border-neutral-200 dark:border-neutral-700/50 text-slate-700 dark:text-neutral-300 hover:text-slate-900 dark:hover:text-white min-h-[44px] px-3 sm:px-4 py-2 rounded-lg text-xs sm:text-sm font-medium transition-all flex items-center gap-1.5 shrink-0 touch-manipulation"
                title="Configure l'endpoint local (LM Studio) ou la clé API Cloud."
              >
                ⚙️ Réglages IA
              </button>
              <ThemeToggle />
            </div>
          </div>
        </div>
      </header>

      <main className="w-full max-w-[1440px] mx-auto px-4 sm:px-6 py-4 sm:py-8 space-y-6">
        <ImportPanel onImport={handleImport} />

        {amendments.length === 0 && (
          <div className="text-center">
            <button
              type="button"
              onClick={handleLoadSample}
              className="inline-flex items-center justify-center min-h-[44px] px-3 py-2 text-sm text-slate-700 dark:text-slate-300 underline underline-offset-2 hover:text-slate-900 dark:hover:text-slate-100 touch-manipulation"
            >
              Pas de fichier sous la main ? Charger le jeu de données d'exemple
            </button>
          </div>
        )}

        <div data-demo="classer">
          <ClassifyButton
            disabled={amendments.length === 0}
            loading={isClassifying || triEnCours}
            error={classifyError}
            warnings={warnings}
            onClick={handleClassify}
            onStop={handleStopClassify}
            isReasoningMode={isReasoningMode}
            onToggleReasoning={setIsReasoningMode}
            progressInfo={progressInfo}
          />
        </div>

        {/* ── État d'analyse en cours (V2) ── */}
        {isClassifying && (
          <div className="flex items-center gap-3 bg-blue-50 dark:bg-blue-950/30 border border-blue-200 dark:border-blue-800 rounded-lg px-4 py-3 animate-pulse">
            <span className="text-lg">🧠</span>
            <p className="text-sm text-blue-800 dark:text-blue-300 font-medium">
              Analyse IA en cours{sourceLabel ? ` (${sourceLabel})` : ''}
              {currentAnalyzing && currentAnalyzing.total > 0
                ? ` — ${currentAnalyzing.index}/${currentAnalyzing.total} (${currentAnalyzing.numero})`
                : '...'}
            </p>
          </div>
        )}

        {/* Enchaînement fluide : empilé avec saut auto sur mobile/tablette portrait, côte-à-côte en tablette paysage (lg:), pleine largeur empilée sur desktop (xl:) */}
        <div
          className={`w-full min-w-0 ${
            tabletSplitActive
              ? 'grid grid-cols-1 gap-6 lg:grid-cols-12 lg:gap-5 lg:items-start xl:block xl:space-y-6'
              : 'block space-y-6'
          }`}
        >
          <div
            ref={tableSectionRef}
            className={`w-full min-w-0 ${tabletSplitActive ? 'lg:col-span-7 xl:w-full' : 'block'}`}
          >
            <AmendmentTable
              amendments={amendments}
              source={sourceLabel}
              selectedId={selectedId}
              onSelect={handleSelectAmendment}
              onReorder={handleReorder}
              onDelete={handleDelete}
              onDeleteDoublons={handleDeleteDoublons}
              onArbitrage={handleArbitrage}
              isClassifying={isClassifying}
              onExportJson={handleExport}
              onVisibleIdsChange={setVisibleIds}
              onJumpToDetail={scrollToDetailOnStacked}
            />
          </div>
          <div
            ref={detailSectionRef}
            className={`w-full min-w-0 ${
              tabletSplitActive
                ? 'lg:col-span-5 lg:sticky lg:top-4 lg:max-h-[calc(100vh-2rem)] lg:overflow-y-auto scroll-thin xl:static xl:max-h-none xl:overflow-visible xl:w-full'
                : 'block'
            }`}
          >
            <AmendmentDetail
              amendment={selected}
              allAmendments={amendments}
              onClose={() => setSelectedId(null)}
              isLoading={isClassifying && selected && !selected.resultat_ia}
              aiSettings={aiSettings}
              onArbitrage={handleArbitrage}
              onBackToTable={handleBackToTable}
              onNavigatePrevious={() => handleNavigateAmendment(-1)}
              onNavigateNext={() => handleNavigateAmendment(1)}
              hasPrevious={hasPreviousAmendment}
              hasNext={hasNextAmendment}
            />
          </div>

          {/* Participants du texte de loi : nom, prénom, groupe politique.
              Granularité au dossier (200+ personnes) → panneau dédié et non
              une colonne du tableau d'amendements. */}
          {(dossierRefCourant || premierUidAmendement) && (
            <div className={`w-full min-w-0 ${tabletSplitActive ? 'lg:col-span-12 xl:w-full' : 'block'}`}>
              <LawParticipants
                dossierRef={dossierRefCourant}
                amendementUid={premierUidAmendement}
                titre={firstTitle}
              />
            </div>
          )}
        </div>

        <AISettingsModal
          isOpen={isSettingsOpen}
          onClose={() => setIsSettingsOpen(false)}
          onSave={handleSaveSettings}
          currentSettings={aiSettings}
        />
      </main>

      <footer className="w-full max-w-[1440px] mx-auto px-4 sm:px-6 pb-8 text-center">
        <p className="text-sm text-neutre dark:text-ink-400 max-w-5xl mx-auto leading-relaxed">
          💡 Note technique : L'application s'exécute par défaut en mode 100 % souverain et local (Ollama / LM Studio / Serveur Intranet). Sur la démo publique Vercel uniquement, un repli Cloud (GPT-OSS-20B via Groq) est activé à titre de démonstration.
        </p>
      </footer>

      {/* ── MODALE D'ALERTE CLOUD BLOQUANTE (100% natif, zéro Radix) ── */}
      {showCloudWarning && (
        <div
          className="fixed inset-0 z-[9999] flex items-center justify-center bg-black/60 backdrop-blur-sm p-3 sm:p-4 overflow-y-auto"
          role="dialog"
          aria-modal="true"
          aria-labelledby="cloud-warning-title"
        >
          <div className="bg-white dark:bg-[#1A1B22] rounded-xl shadow-2xl border border-red-300 dark:border-red-800 max-w-lg w-full max-h-[92vh] overflow-y-auto p-5 sm:p-6">
            <div className="flex items-center gap-3 mb-4">
              <h2 id="cloud-warning-title" className="text-base sm:text-lg font-bold text-red-700 dark:text-red-400">
                Alerte Souveraineté — Envoi Cloud
              </h2>
            </div>
            <div className="bg-red-50 dark:bg-red-900/20 border border-red-200 dark:border-red-800 rounded-lg p-4 mb-5">
              <p className="text-sm text-red-800 dark:text-red-200 leading-relaxed">
                <strong>Attention :</strong> Vos données d'amendements vont quitter votre poste pour être envoyées à un serveur extérieur (<strong>Groq / États-Unis</strong>), hors de l'Union européenne.
              </p>
              <p className="text-sm text-red-800 dark:text-red-200 mt-2">
                Cette action est <strong>incompatible avec le mode souverain</strong> et la confidentialité des textes non publiés.
              </p>
            </div>
            <p className="text-xs text-slate-500 dark:text-slate-400 mb-5">
              Pour un usage confidentiel, ouvrez les ⚙️ Réglages IA et sélectionnez "IA Locale".
            </p>
            <div className="flex flex-col-reverse sm:flex-row items-stretch sm:items-center justify-end gap-3">
              <button
                type="button"
                onClick={() => setShowCloudWarning(false)}
                className="w-full sm:w-auto min-h-[44px] touch-manipulation rounded-md border border-gray-300 dark:border-gray-600 px-4 py-2 text-sm font-medium text-slate-700 dark:text-slate-300 hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
              >
                Annuler
              </button>
              <button
                type="button"
                onClick={handleCloudConfirm}
                className="w-full sm:w-auto min-h-[44px] touch-manipulation rounded-md bg-red-600 px-4 py-2 text-sm font-semibold text-white hover:bg-red-700 transition-colors"
              >
                Je confirme l'envoi vers le Cloud
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── MODALE CONSENTEMENT RGPD ── */}
      <ConsentModal
        isOpen={showConsentModal}
        onAccept={handleConsentAccept}
        onRefuse={handleConsentRefuse}
      />

      {demoActive && <DemoGuidee actions={actionsDemo} onTerminer={() => setDemoActive(false)} />}
    </div>
    )
  }

  return (
    <div className="min-h-screen bg-[#0B0C10] text-plume flex flex-col items-center justify-between p-4 sm:p-6 overflow-x-hidden">
      <div className="hidden sm:block" aria-hidden="true" />

      <div className="my-auto flex flex-col items-center w-full max-w-md py-6 text-center">
        <img src="/bourbon-logo-white.svg" alt="Bourbon.IA Logo" className="h-32 sm:h-48 w-auto max-w-full object-contain animate-pulse mb-8 sm:mb-10" />
        
        <button
          type="button"
          onClick={() => setHasEntered(true)}
          className="w-full max-w-xs sm:w-auto sm:max-w-none min-h-[44px] touch-manipulation px-6 sm:px-10 py-4 bg-bourbon text-white text-base sm:text-lg font-bold rounded-lg shadow-[0_0_25px_rgba(217,18,39,0.5)] hover:bg-red-600 hover:scale-105 transition-all duration-300"
        >
          Entrer dans Bourbon.IA
        </button>

        <button
          type="button"
          onClick={() => { setHasEntered(true); lancerDemo() }}
          className="mt-4 sm:mt-5 w-full max-w-xs sm:w-auto sm:max-w-none min-h-[44px] touch-manipulation px-6 py-2.5 border border-white/30 text-plume text-sm font-semibold rounded-lg hover:bg-white/10 transition-colors"
        >
          ▶ Voir la démo guidée
        </button>
        <p className="mt-2.5 text-xs text-slate-400 px-2">Un bot vous présente l'outil en deux minutes, puis vous rend la main.</p>
      </div>

      <div className="w-full text-center text-xs text-slate-500 px-2 sm:px-6 max-w-2xl mx-auto pt-4 pb-2">
        <p className="leading-relaxed">
          💡 Note technique : L'application s'exécute par défaut en mode 100 % souverain et local (Ollama / LM Studio / Serveur Intranet). Sur la démo publique Vercel uniquement, un repli Cloud (GPT-OSS-20B via Groq) est activé à titre de démonstration.
        </p>
      </div>

      <AISettingsModal
        isOpen={isSettingsOpen}
        onClose={() => setIsSettingsOpen(false)}
        onSave={handleSaveSettings}
        currentSettings={aiSettings}
      />
    </div>
  )
}
