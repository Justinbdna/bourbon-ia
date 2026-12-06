import { describe, it, expect, vi, afterEach } from 'vitest'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import App from '../App'
import AmendmentTable from '../components/AmendmentTable'
import AmendmentDetail from '../components/AmendmentDetail'
import AmendmentSearchBar from '../components/amendment/AmendmentSearchBar'
import LegislativeContext from '../components/amendment/LegislativeContext'
import ConcurrentSelector from '../components/amendment/ConcurrentSelector'
import ImportPanel from '../components/ImportPanel'
import AISettingsModal from '../components/AISettingsModal'
import ConsentModal from '../components/ConsentModal'
import ClassifyButton from '../components/ClassifyButton'

const sampleAmendment = {
  id: 'AM-1',
  uid: 'AM-1',
  numero: '1',
  article: 'Article 1er',
  auteur_nom: 'Martin',
  auteur_prenom: 'Claire',
  groupe_politique: 'EPR',
  dispositif: 'Alinéa 2 : remplacer le mot « cinq » par le mot « dix ».',
  expose_sommaire: 'Exposé sommaire de test.',
  title: 'Projet de loi relatif à la modernisation des débats parlementaires',
  dossier_ref: 'DLR5L17N99999',
  resultat_ia: {
    rang: 1,
    statut: 'Discussion commune',
    justification: 'Même alinéa visé.',
    analyse_intention: 'Raisonnement détaillé accessible sur tactile.',
    niveau_confiance: 0.92,
  },
}

const sampleDoublon = {
  ...sampleAmendment,
  id: 'AM-2',
  uid: 'AM-2',
  numero: '2',
  statut: 'Doublon',
  resultat_ia: {
    rang: 2,
    statut: 'Doublon',
    justification: 'Doublon exact.',
    analyse_intention: 'Détecté mécaniquement comme doublon.',
  },
}

describe('Ergonomie tactile iPad (768–1180px) et vitrine mobile (375–430px)', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('rend l’écran d’accueil sans débordement horizontal et avec cibles tactiles >= 44px', () => {
    const store = new Map()
    vi.stubGlobal('sessionStorage', {
      getItem: (k) => store.get(k) ?? null,
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    })
    vi.stubGlobal('localStorage', {
      getItem: () => null,
      setItem: () => {},
      removeItem: () => {},
    })

    const html = renderToStaticMarkup(<App />)
    expect(html).toContain('Entrer dans Bourbon.IA')
    expect(html).toContain('overflow-x-hidden')
    expect(html).toContain('min-h-[44px]')
    expect(html).toContain('touch-manipulation')
    expect(html).not.toContain('absolute bottom-4')
  })

  it('rend AmendmentTable avec zones tactiles 44px, indicateur de scroll horizontal et raisonnement cliquable sans dépendance hover', () => {
    const many = Array.from({ length: 30 }, (_, i) => ({
      ...sampleAmendment,
      id: `AM-${i + 1}`,
      uid: `AM-${i + 1}`,
      numero: String(i + 1),
    }))
    many[1] = sampleDoublon

    const html = renderToStaticMarkup(
      <AmendmentTable
        amendments={many}
        source="Liasse test"
        selectedId="AM-1"
        onSelect={() => {}}
        onReorder={() => {}}
        onDelete={() => {}}
        onDeleteDoublons={() => {}}
        onArbitrage={() => {}}
        onExportJson={() => {}}
        onJumpToDetail={() => {}}
      />
    )

    // Indication claire de défilement horizontal sur mobile/tablette
    expect(html).toContain('Faites défiler le tableau horizontalement')
    expect(html).toContain('overflow-x-auto')

    // Bouton d'accès direct à la fiche sélectionnée en vue empilée
    expect(html).toContain('Voir la fiche ↓')

    // Cibles tactiles 44px + touch-manipulation sur boutons icônes, actions, pagination et exports
    expect(html).toContain('min-h-[44px]')
    expect(html).toContain('min-w-[44px]')
    expect(html).toContain('touch-manipulation')
    expect(html).toContain('aria-label="Afficher le raisonnement de l&#x27;IA"')

    // Aucune info-bulle bloquée exclusivement sur :hover pour appareils tactiles
    expect(html).not.toMatch(/\bpointer-events-none absolute z-50 opacity-0 group-hover:opacity-100\b/)
  })

  it('rend AmendmentSearchBar repliable sur mobile et avec contrôles tactiles >= 44px', () => {
    const html = renderToStaticMarkup(
      <AmendmentSearchBar
        motsCles={[{ mot: 'Budget', nb: 2 }]}
        auteurs={['Claire Martin']}
        articles={[{ article: '1er', nb: 2 }]}
        groupes={[{ groupe: 'EPR', nb: 2 }]}
        filtre={{ article: '1er', groupe: '', motCle: '', auteur: '' }}
        onRechercher={() => {}}
        nbResultats={2}
        nbTotal={2}
      />
    )

    expect(html).toContain('data-testid="toggle-mobile-filters"')
    expect(html).toContain('aria-controls="amendment-search-filters"')
    expect(html).toContain('hidden sm:grid')
    expect(html).toContain('min-h-[44px]')
    expect(html).toContain('touch-manipulation')
  })

  it('rend AmendmentDetail, LegislativeContext et ConcurrentSelector adaptés au tactile et à la tablette', () => {
    const html = renderToStaticMarkup(
      <AmendmentDetail
        amendment={sampleAmendment}
        allAmendments={[sampleAmendment, sampleDoublon]}
        onClose={() => {}}
        onArbitrage={() => {}}
        onBackToTable={() => {}}
        onNavigatePrevious={() => {}}
        onNavigateNext={() => {}}
        hasPrevious={true}
        hasNext={true}
      />
    )

    // Boutons d'enchaînement Tableau <-> Détail
    expect(html).toContain('↑ Tableau')
    expect(html).toContain('← Préc.')
    expect(html).toContain('Suiv. →')
    expect(html).toContain('Fermer ✕')

    // Cibles tactiles sur boutons icônes et actions
    expect(html).toContain('min-h-[44px]')
    expect(html).toContain('min-w-[44px]')
    expect(html).toContain('touch-manipulation')
    expect(html).toContain('aria-label="Afficher le raisonnement de l&#x27;IA"')

    // LegislativeContext rendu sous forme de bouton interactif
    const ctxHtml = renderToStaticMarkup(
      <LegislativeContext title="Projet de loi très long" dossierRef="DLR5L17N12345" />
    )
    expect(ctxHtml).toContain('<button')
    expect(ctxHtml).toContain('min-h-[44px]')
    expect(ctxHtml).toContain('touch-manipulation')

    // ConcurrentSelector responsive (w-full sur mobile, min-h-[44px])
    const concHtml = renderToStaticMarkup(
      <ConcurrentSelector
        concurrents={[sampleDoublon]}
        value=""
        onChange={() => {}}
        getOptionValue={(c) => c.id}
        formatOptionLabel={(c) => `N° ${c.numero}`}
      />
    )
    expect(concHtml).toContain('w-full sm:w-52')
    expect(concHtml).toContain('min-h-[44px]')
    expect(concHtml).toContain('touch-manipulation')
  })

  it('rend ImportPanel, ClassifyButton et les modales AISettingsModal / ConsentModal accessibles sur mobile et tactile', () => {
    const importHtml = renderToStaticMarkup(<ImportPanel onImport={() => {}} />)
    expect(importHtml).toContain('min-h-[44px]')
    expect(importHtml).toContain('touch-manipulation')

    const classifyHtml = renderToStaticMarkup(
      <ClassifyButton
        disabled={false}
        loading={false}
        onClick={() => {}}
        onStop={() => {}}
        isReasoningMode={false}
        onToggleReasoning={() => {}}
      />
    )
    expect(classifyHtml).toContain('min-h-[44px]')
    expect(classifyHtml).toContain('touch-manipulation')

    const settingsHtml = renderToStaticMarkup(
      <AISettingsModal
        isOpen={true}
        onClose={() => {}}
        onSave={() => {}}
        currentSettings={{ provider: 'local', apiKey: '', localUrl: 'http://localhost:1234/v1' }}
      />
    )
    expect(settingsHtml).toContain('max-h-[92vh]')
    expect(settingsHtml).toContain('min-h-[44px]')
    expect(settingsHtml).toContain('min-w-[44px]')
    expect(settingsHtml).toContain('touch-manipulation')

    const consentHtml = renderToStaticMarkup(
      <ConsentModal isOpen={true} onAccept={() => {}} onRefuse={() => {}} />
    )
    expect(consentHtml).toContain('max-h-[92vh]')
    expect(consentHtml).toContain('overflow-y-auto')
    expect(consentHtml).toContain('min-h-[44px]')
    expect(consentHtml).toContain('touch-manipulation')
  })
})
