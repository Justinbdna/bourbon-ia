import { describe, it, expect, vi, afterEach } from 'vitest'
import {
  SESSION_DB_NAME,
  SESSION_STORE_NAME,
  SESSION_STORAGE_KEY,
  saveEncryptedSession,
  loadEncryptedSession,
  clearEncryptedSession,
} from '../utils/sessionStorage'

function createMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial))
  return {
    _map: map,
    getItem(k) {
      return map.has(k) ? map.get(k) : null
    },
    setItem(k, v) {
      map.set(k, String(v))
    },
    removeItem(k) {
      map.delete(k)
    },
  }
}

function createMemoryIdb() {
  const stores = new Map()
  const openedDbs = []

  return {
    _stores: stores,
    _openedDbs: openedDbs,
    open(name) {
      const req = {
        result: null,
        error: null,
        onupgradeneeded: null,
        onsuccess: null,
        onerror: null,
        onblocked: null,
      }

      queueMicrotask(() => {
        const dbStores = stores.get(name) || new Map()
        stores.set(name, dbStores)

        const db = {
          name,
          objectStoreNames: {
            contains: (storeName) => dbStores.has(storeName),
          },
          createObjectStore: (storeName) => {
            if (!dbStores.has(storeName)) {
              dbStores.set(storeName, new Map())
            }
          },
          close: vi.fn(),
          transaction: (storeName) => {
            const storeMap = dbStores.get(storeName)
            if (!storeMap) {
              throw new Error(`Store introuvable: ${storeName}`)
            }
            const tx = {
              error: null,
              oncomplete: null,
              onerror: null,
              onabort: null,
              objectStore: () => ({
                get: (key) => {
                  const r = { result: undefined, error: null, onsuccess: null, onerror: null }
                  queueMicrotask(() => {
                    r.result = storeMap.get(key)
                    r.onsuccess?.()
                    tx.oncomplete?.()
                  })
                  return r
                },
                put: (value, key) => {
                  const r = { result: key, error: null, onsuccess: null, onerror: null }
                  queueMicrotask(() => {
                    storeMap.set(key, value)
                    r.onsuccess?.()
                    tx.oncomplete?.()
                  })
                  return r
                },
                delete: (key) => {
                  const r = { result: undefined, error: null, onsuccess: null, onerror: null }
                  queueMicrotask(() => {
                    storeMap.delete(key)
                    r.onsuccess?.()
                    tx.oncomplete?.()
                  })
                  return r
                },
              }),
            }
            return tx
          },
        }

        openedDbs.push(db)
        req.result = db
        req.onupgradeneeded?.()
        req.onsuccess?.()
      })

      return req
    },
  }
}

function createFailingIdb() {
  return {
    open() {
      const req = {
        result: null,
        error: new Error('IDB indisponible'),
        onupgradeneeded: null,
        onsuccess: null,
        onerror: null,
      }
      queueMicrotask(() => {
        req.onerror?.()
      })
      return req
    },
  }
}

describe('sessionStorage.js — Persistance chiffrée IndexedDB & repli localStorage', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('sauvegarde, lit et supprime dans IndexedDB (bourbon_ia_db / sessions)', async () => {
    const idb = createMemoryIdb()
    const storage = createMemoryStorage()

    const ok = await saveEncryptedSession(SESSION_STORAGE_KEY, 'cipher-25k', { idb, storage })
    expect(ok).toBe(true)
    expect(idb._stores.get(SESSION_DB_NAME)?.get(SESSION_STORE_NAME)?.get(SESSION_STORAGE_KEY)).toBe('cipher-25k')
    expect(storage.getItem(SESSION_STORAGE_KEY)).toBeNull()

    const loaded = await loadEncryptedSession(SESSION_STORAGE_KEY, { idb, storage })
    expect(loaded).toBe('cipher-25k')

    await clearEncryptedSession(SESSION_STORAGE_KEY, { idb, storage })
    const afterClear = await loadEncryptedSession(SESSION_STORAGE_KEY, { idb, storage })
    expect(afterClear).toBeNull()
  })

  it('se replie automatiquement vers localStorage si IndexedDB est absent ou en erreur', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})

    // Cas 1 : IndexedDB absent
    const storageNoIdb = createMemoryStorage()
    const ok1 = await saveEncryptedSession(SESSION_STORAGE_KEY, 'fallback-1', { idb: null, storage: storageNoIdb })
    expect(ok1).toBe(true)
    expect(storageNoIdb.getItem(SESSION_STORAGE_KEY)).toBe('fallback-1')
    expect(await loadEncryptedSession(SESSION_STORAGE_KEY, { idb: null, storage: storageNoIdb })).toBe('fallback-1')

    // Cas 2 : IndexedDB en erreur
    const failingIdb = createFailingIdb()
    const storageErrIdb = createMemoryStorage()
    const ok2 = await saveEncryptedSession(SESSION_STORAGE_KEY, 'fallback-2', { idb: failingIdb, storage: storageErrIdb })
    expect(ok2).toBe(true)
    expect(storageErrIdb.getItem(SESSION_STORAGE_KEY)).toBe('fallback-2')
    expect(await loadEncryptedSession(SESSION_STORAGE_KEY, { idb: failingIdb, storage: storageErrIdb })).toBe('fallback-2')
  })

  it('capture proprement QuotaExceededError sans lever d’exception', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    const quotaStorage = {
      getItem: () => null,
      setItem: () => {
        const err = new Error('Quota exceeded')
        err.name = 'QuotaExceededError'
        throw err
      },
      removeItem: () => {},
    }

    const ok = await saveEncryptedSession(SESSION_STORAGE_KEY, 'huge-cipher', {
      idb: createFailingIdb(),
      storage: quotaStorage,
    })
    expect(ok).toBe(false)
  })

  it('migre à la lecture une ancienne entrée localStorage et nettoie les deux stores à la suppression', async () => {
    const idb = createMemoryIdb()
    const storage = createMemoryStorage({ [SESSION_STORAGE_KEY]: 'legacy-cipher' })

    // Absent d'IndexedDB -> lit l'ancienne entrée localStorage
    const migrated = await loadEncryptedSession(SESSION_STORAGE_KEY, { idb, storage })
    expect(migrated).toBe('legacy-cipher')

    // Une nouvelle sauvegarde écrit dans IndexedDB et purge l'ancienne entrée localStorage
    await saveEncryptedSession(SESSION_STORAGE_KEY, 'new-idb-cipher', { idb, storage })
    expect(storage.getItem(SESSION_STORAGE_KEY)).toBeNull()
    expect(await loadEncryptedSession(SESSION_STORAGE_KEY, { idb, storage })).toBe('new-idb-cipher')

    // Si les deux stores contiennent une entrée, clearEncryptedSession nettoie les deux
    storage.setItem(SESSION_STORAGE_KEY, 'stale-copy')
    await clearEncryptedSession(SESSION_STORAGE_KEY, { idb, storage })
    expect(storage.getItem(SESSION_STORAGE_KEY)).toBeNull()
    expect(await loadEncryptedSession(SESSION_STORAGE_KEY, { idb, storage })).toBeNull()
  })
})
