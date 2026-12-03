// ─────────────────────────────────────────────────────────────
// sessionStorage.js — Persistance asynchrone chiffrée de la session
// Stockage principal dans IndexedDB (supporte > 50 Mo pour 25k amendements)
// avec repli transparent vers localStorage et migration à la lecture.
// ─────────────────────────────────────────────────────────────

export const SESSION_DB_NAME = 'bourbon_ia_db'
export const SESSION_STORE_NAME = 'sessions'
export const SESSION_STORAGE_KEY = 'bourbon_session_amendments'
const DB_VERSION = 1

function resolveBackends(opts = {}) {
  const idb = opts.idb !== undefined
    ? opts.idb
    : (typeof globalThis !== 'undefined' ? globalThis.indexedDB : undefined)
  const storage = opts.storage !== undefined
    ? opts.storage
    : (typeof globalThis !== 'undefined' ? globalThis.localStorage : undefined)
  return { idb, storage }
}

function openSessionDb(idb) {
  return new Promise((resolve, reject) => {
    let req
    try {
      req = idb.open(SESSION_DB_NAME, DB_VERSION)
    } catch (err) {
      reject(err)
      return
    }

    req.onupgradeneeded = () => {
      const db = req.result
      if (db && !db.objectStoreNames.contains(SESSION_STORE_NAME)) {
        db.createObjectStore(SESSION_STORE_NAME)
      }
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error || new Error('Échec d’ouverture IndexedDB'))
    req.onblocked = () => reject(new Error('Ouverture IndexedDB bloquée'))
  })
}

async function runIdbOperation(idb, mode, executeRequest) {
  const db = await openSessionDb(idb)
  return new Promise((resolve, reject) => {
    let settled = false
    const finish = (fn, arg) => {
      if (settled) return
      settled = true
      try {
        db.close?.()
      } catch {
        // ignore close error
      }
      fn(arg)
    }

    try {
      const tx = db.transaction(SESSION_STORE_NAME, mode)
      const store = tx.objectStore(SESSION_STORE_NAME)
      const req = executeRequest(store)
      let reqResult

      if (req) {
        req.onsuccess = () => {
          reqResult = req.result
        }
        req.onerror = () => finish(reject, req.error || new Error('Erreur requête IndexedDB'))
      }

      tx.oncomplete = () => finish(resolve, reqResult)
      tx.onerror = () => finish(reject, tx.error || new Error('Erreur transaction IndexedDB'))
      tx.onabort = () => finish(reject, tx.error || new Error('Transaction IndexedDB annulée'))
    } catch (err) {
      finish(reject, err)
    }
  })
}

function tryRemoveLocalStorage(storage, key) {
  if (!storage || typeof storage.removeItem !== 'function') return
  try {
    storage.removeItem(key)
  } catch {
    // ignore storage errors
  }
}

/**
 * Sauvegarde une session chiffrée dans IndexedDB, avec repli localStorage si
 * IndexedDB est absent ou en erreur. Capture proprement QuotaExceededError.
 */
export async function saveEncryptedSession(key = SESSION_STORAGE_KEY, value, opts = {}) {
  const { idb, storage } = resolveBackends(opts)

  if (idb && typeof idb.open === 'function') {
    try {
      await runIdbOperation(idb, 'readwrite', (store) => store.put(value, key))
      // Nettoyer l'éventuelle ancienne copie localStorage pour éviter les doublons / quotas
      tryRemoveLocalStorage(storage, key)
      return true
    } catch (err) {
      console.warn('IndexedDB indisponible pour la sauvegarde, repli vers localStorage.', err)
    }
  }

  if (storage && typeof storage.setItem === 'function') {
    try {
      storage.setItem(key, value)
      return true
    } catch (err) {
      if (err?.name === 'QuotaExceededError' || err?.code === 22 || err?.code === 1014) {
        console.warn('Quota localStorage dépassé lors de la sauvegarde de session.', err)
      } else {
        console.warn('Échec de la sauvegarde localStorage.', err)
      }
    }
  }

  return false
}

/**
 * Charge la session chiffrée depuis IndexedDB, avec migration transparente
 * depuis localStorage si elle est absente d'IndexedDB.
 */
export async function loadEncryptedSession(key = SESSION_STORAGE_KEY, opts = {}) {
  const { idb, storage } = resolveBackends(opts)

  if (idb && typeof idb.open === 'function') {
    try {
      const value = await runIdbOperation(idb, 'readonly', (store) => store.get(key))
      if (value !== undefined && value !== null) {
        return value
      }
    } catch (err) {
      console.warn('Lecture IndexedDB impossible, vérification localStorage.', err)
    }
  }

  if (storage && typeof storage.getItem === 'function') {
    try {
      return storage.getItem(key) ?? null
    } catch (err) {
      console.warn('Lecture localStorage impossible.', err)
    }
  }

  return null
}

/**
 * Supprime la session chiffrée dans IndexedDB ET localStorage.
 */
export async function clearEncryptedSession(key = SESSION_STORAGE_KEY, opts = {}) {
  const { idb, storage } = resolveBackends(opts)

  if (idb && typeof idb.open === 'function') {
    try {
      await runIdbOperation(idb, 'readwrite', (store) => store.delete(key))
    } catch (err) {
      console.warn('Nettoyage IndexedDB impossible.', err)
    }
  }

  tryRemoveLocalStorage(storage, key)
}
