/**
 * api.js — centralized API client for the FastAPI backend.
 * Handles HTTP errors, connection failures, invalid JSON, timeouts,
 * in-flight de-duplication, last-success tracking and last-good-data caching.
 */

const ITOPS_API = (() => {
  const queryBase = (() => {
    try {
      const params = new URLSearchParams(window.location.search);
      if (params.get('apiUrl')) return params.get('apiUrl').replace(/\/$/, '');
    } catch (e) { /* ignore */ }
    return window.location.origin;
  })();

  let baseUrl = queryBase;
  let listeners = [];
  const inflight = new Map();   // path -> Promise
  const lastData = new Map();   // path -> { data, ts }
  let connected = false;
  let lastSuccessAt = null;

  function setBase(url) {
    baseUrl = (url || '').replace(/\/$/, '');
    notify();
  }
  function getBase() { return baseUrl; }
  function isConnected() { return connected; }
  function getLastSuccessAt() { return lastSuccessAt; }

  function onStateChange(fn) {
    listeners.push(fn);
    return () => { listeners = listeners.filter((f) => f !== fn); };
  }
  function notify() {
    listeners.forEach((fn) => {
      try { fn({ baseUrl, connected, lastSuccessAt }); } catch (e) { /* ignore */ }
    });
  }
  function setConnected(c) {
    const next = Boolean(c);
    if (connected !== next) connected = next;
    notify();
  }

  function abs(path) { return baseUrl + path; }

  /**
   * Perform one JSON request with a hard timeout.
   * Returns { ok, status, data, error } — never throws.
   */
  async function fetchJson(path, { signal, timeoutMs = 8000 } = {}) {
    const ctrl = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; ctrl.abort(); }, timeoutMs);
    const onExternalAbort = () => ctrl.abort();
    if (signal) {
      if (signal.aborted) ctrl.abort();
      else signal.addEventListener('abort', onExternalAbort, { once: true });
    }

    try {
      let res;
      try {
        res = await fetch(abs(path), {
          signal: ctrl.signal,
          headers: { Accept: 'application/json' },
          cache: 'no-store',
        });
      } catch (e) {
        if (timedOut) {
          setConnected(false);
          return { ok: false, status: 0, data: null, error: 'Request timed out' };
        }
        if (e && e.name === 'AbortError') {
          return { ok: false, status: 0, data: null, error: 'Request aborted' };
        }
        setConnected(false);
        return { ok: false, status: 0, data: null, error: (e && e.message) || 'Connection failed' };
      }

      // Any HTTP response means the backend process is reachable.
      if (!res.ok) {
        setConnected(true);
        return { ok: false, status: res.status, data: null, error: `HTTP ${res.status} ${res.statusText || ''}`.trim() };
      }

      let data;
      try {
        data = await res.json();
      } catch (e) {
        setConnected(true);
        return { ok: false, status: res.status, data: null, error: 'Invalid JSON response' };
      }

      lastSuccessAt = Date.now();
      lastData.set(path, { data, ts: lastSuccessAt });
      connected = true;
      notify();
      return { ok: true, status: res.status, data, error: null };
    } finally {
      clearTimeout(timer);
      if (signal) signal.removeEventListener('abort', onExternalAbort);
    }
  }

  // De-duplicated GET: concurrent calls for the same path share one request.
  async function get(path, opts = {}) {
    if (inflight.has(path)) return inflight.get(path);
    const p = fetchJson(path, opts);
    inflight.set(path, p);
    try {
      return await p;
    } finally {
      inflight.delete(path);
    }
  }

  // Resolve once all in-flight GET requests have settled (or timeout).
  async function waitForIdle(timeoutMs = 5000) {
    const start = Date.now();
    while (inflight.size > 0 && Date.now() - start < timeoutMs) {
      await new Promise((r) => setTimeout(r, 25));
    }
  }

  // GET with last-good-data fallback. Stale results are flagged with stale: true.
  async function getWithCache(path, opts = {}) {
    const result = await get(path, opts);
    if (result.ok) return result;
    const cached = lastData.get(path);
    if (cached) {
      return { ok: true, data: cached.data, error: result.error, stale: true, cachedTs: cached.ts };
    }
    return result;
  }

  function clearCache() { lastData.clear(); }

  // ---------- Endpoint wrappers (existing FastAPI routes) ----------
  const health = () => get('/health');
  const agents = () => get('/agents');
  const dashboard = () => get('/dashboard');
  const overview = () => get('/api/overview');
  const infrastructure = () => get('/api/infrastructure');
  const incidents = () => get('/api/incidents');
  const predictions = () => get('/api/predictions');
  const remediation = () => get('/api/remediation');
  const optimization = () => get('/api/optimization');
  const analytics = () => get('/api/analytics');
  const evaluation = () => get('/api/evaluation');
  const simulate = (duration) => get(`/simulate/${duration}`);

  return {
    setBase, getBase, isConnected, setConnected, getLastSuccessAt, onStateChange, notify,
    get, getWithCache, clearCache, waitForIdle,
    health, agents, dashboard, overview, infrastructure, incidents,
    predictions, remediation, optimization, analytics, evaluation, simulate,
  };
})();

window.ITOPS_API = ITOPS_API;
