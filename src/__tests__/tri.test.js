import { describe, it, expect, vi, afterEach } from 'vitest'
import { trierEntrees } from '../utils/tri'

const entrees = (liste) => liste.map((a, idx) => ({ a, idx }))
const ids = (resultat) => resultat.map(({ a }) => a.id)

describe('tri.js — ordre du tableau des amendements', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('par défaut, du plus récent au plus ancien selon la date de dépôt', () => {
    const liste = entrees([
      { id: 'A', dateDepot: '2025-12-01T00:00:00.000Z' },
      { id: 'B', dateDepot: '2025-12-09T00:00:00.000Z' },
      { id: 'C', dateDepot: '2025-12-05T00:00:00.000Z' },
    ])

    expect(ids(trierEntrees(liste, 'recent'))).toEqual(['B', 'C', 'A'])
    expect(ids(trierEntrees(liste, 'ancien'))).toEqual(['A', 'C', 'B'])
  })

  it('sans date, le numéro d’ordre de dépôt (fin de l’uid) fait foi', () => {
    const liste = entrees([
      { id: 'AMANR5L17PO419604B1641P0D1N000018' },
      { id: 'AMANR5L17PO419604B1641P0D1N000137' },
      { id: 'AMANR5L17PO419604B1641P0D1N000065' },
    ])

    expect(ids(trierEntrees(liste, 'recent')).map((u) => u.slice(-3))).toEqual(['137', '065', '018'])
  })

  it('« ordre du texte » conserve l’ordre de la liasse', () => {
    const liste = entrees([{ id: 'X', dateDepot: '2025-01-01' }, { id: 'Y', dateDepot: '2026-01-01' }])

    expect(ids(trierEntrees(liste, 'texte'))).toEqual(['X', 'Y'])
  })

  it('pré-calcule les clés en O(N) (Date.parse appelé N fois) et trie 25 000 entrées rapidement', () => {
    const N = 25000
    const liste = Array.from({ length: N }, (_, idx) => ({
      a: {
        id: `AM-${idx}`,
        uid: `AMANR5L17PO419604B1641P0D1N${String((idx * 7919) % N).padStart(6, '0')}`,
        dateDepot: `2025-12-${String((idx % 28) + 1).padStart(2, '0')}T00:00:00.000Z`,
      },
      idx,
    }))

    const spy = vi.spyOn(Date, 'parse')
    const t0 = performance.now()
    const res = trierEntrees(liste, 'recent')
    const elapsedMs = performance.now() - t0

    expect(res).toHaveLength(N)
    expect(spy).toHaveBeenCalledTimes(N)
    // Vérifie que le premier élément est bien le 28 décembre
    expect(res[0].a.dateDepot).toBe('2025-12-28T00:00:00.000Z')
    expect(elapsedMs).toBeLessThan(2000)
  })
})
