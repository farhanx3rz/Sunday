import { localizeError, localizeUnexpectedResponse, t } from './i18n.js';

const CLIENT_ID_KEY = 'sundaystream.clientId';
const CLIENT_ID_RE = /^[a-zA-Z0-9_-]{8,64}$/;
let cachedClientId = '';

const IS_SUNDAY_EMBED = typeof window !== 'undefined'
  && new URLSearchParams(window.location.search).get('sunday') === '1';
let sundayCfg = null;
let resolveSundayCfg = null;
const sundayCfgPromise = IS_SUNDAY_EMBED
  ? new Promise((resolve) => { resolveSundayCfg = resolve; })
  : Promise.resolve(null);

if (IS_SUNDAY_EMBED) {
  window.addEventListener('message', (event) => {
    const msg = event?.data;
    if (msg && msg.type === 'sunday.stream.config' && msg.apiBase && msg.token) {
      sundayCfg = { apiBase: String(msg.apiBase).replace(/\/+$/, ''), token: String(msg.token) };
      if (resolveSundayCfg) {
        const fn = resolveSundayCfg;
        resolveSundayCfg = null;
        fn(sundayCfg);
      }
    }
  });
  try {
    window.parent?.postMessage({ type: 'sunday.stream.ready' }, '*');
  } catch {}
}

export async function getSundayFetchConfig() {
  if (!IS_SUNDAY_EMBED) return null;
  if (sundayCfg) return sundayCfg;
  return await Promise.race([
    sundayCfgPromise,
    new Promise((_, reject) => setTimeout(() => reject(new Error('Sunday stream config timeout')), 5000)),
  ]);
}

export function resolveSundayApiUrl(path, cfg) {
  if (!cfg) return path;
  const normalized = path.startsWith('/') ? path : `/${path}`;
  return `${cfg.apiBase}${normalized}`;
}

function resolveStorage(kind) {
  if (kind === 'localStorage') return localStorage;
  if (kind === 'sessionStorage') return sessionStorage;
  return null;
}

export function readStorage(kind, key) {
  try {
    return resolveStorage(kind)?.getItem(key) ?? null;
  } catch {
    return null;
  }
}

export function writeStorage(kind, key, value) {
  try {
    resolveStorage(kind)?.setItem(key, value);
  } catch {}
}

export function removeStorage(kind, key) {
  try {
    resolveStorage(kind)?.removeItem(key);
  } catch {}
}

function generateClientId() {
  const c = globalThis.crypto;
  if (c?.randomUUID) return c.randomUUID();
  if (c?.getRandomValues) {
    const bytes = new Uint8Array(16);
    c.getRandomValues(bytes);
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  }
  return `${Date.now().toString(16)}-${Math.random().toString(16).slice(2, 14)}`;
}

export function getClientId(storage) {
  let store = null;
  try {
    store = storage ?? (typeof localStorage !== 'undefined' ? localStorage : null);
  } catch {}
  if (store) {
    try {
      const existing = store.getItem(CLIENT_ID_KEY)?.trim() || '';
      if (CLIENT_ID_RE.test(existing)) {
        if (!storage) cachedClientId = existing;
        return existing;
      }
    } catch {}
  }
  if (!storage && cachedClientId) return cachedClientId;
  const id = generateClientId();
  if (!storage) cachedClientId = id;
  if (store) {
    try {
      store.setItem(CLIENT_ID_KEY, id);
    } catch {}
  }
  return id;
}

export async function api(path, method = 'GET', body, { signal } = {}) {
  if (method === 'GET' && path === '/api/status' && body === undefined && window.__trInitialStatus) {
    const initial = window.__trInitialStatus;
    window.__trInitialStatus = null;
    return initial;
  }
  const sCfg = await getSundayFetchConfig();
  const targetUrl = resolveSundayApiUrl(path, sCfg);
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (sCfg?.token) headers['Authorization'] = `Bearer ${sCfg.token}`;

  let response;
  let text;
  try {
    if (!sCfg && method === 'GET' && path === '/api/status' && body === undefined && window.__trStatusFetch) {
      const prefetched = window.__trStatusFetch;
      window.__trStatusFetch = null;
      response = await prefetched;
    } else {
      response = await fetch(targetUrl, {
        method,
        cache: 'no-store',
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      });
    }
    text = await response.text();
  } catch (err) {
    if (err instanceof TypeError) {
      const error = new Error(t('conn.lost'));
      error.detail = err.message || String(err);
      error.cause = err;
      throw error;
    }
    throw err;
  }
  let data;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    const error = new Error(localizeUnexpectedResponse(response.status));
    error.status = response.status;
    error.detail = `Unexpected response (HTTP ${response.status})`;
    throw error;
  }
  if (!response.ok) {
    const rawError = typeof data.error === 'string' ? data.error.trim() : '';
    const error = new Error(localizeError(rawError, data.code, response.status));
    error.status = response.status;
    error.code = data.code;
    error.authRequired = Boolean(data.authRequired);
    error.detail = rawError || `HTTP ${response.status}`;
    throw error;
  }
  return data;
}
