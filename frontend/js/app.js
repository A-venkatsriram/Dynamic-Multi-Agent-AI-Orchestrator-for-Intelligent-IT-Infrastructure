/**
 * app.js — application orchestrator.
 * Wires backend connection state, auto-refresh polling of the active page and
 * manual refresh. Pages are rendered by ITOPS_ROUTER.
 */

const ITOPS_APP = (() => {
  let refreshInterval = null;
  let intervalSeconds = 5;
  let autoRefresh = true;
  let lastUpdateEl = null;
  let refreshBadgeEl = null;
  let refreshSelectEl = null;
  let connBanner = null;
  let connText = null;
  let connIcon = null;

  let lastConnected = null;
  let hideBannerTimer = null;

  function initElements() {
    lastUpdateEl = document.getElementById('last-updated');
    refreshBadgeEl = document.getElementById('refresh-badge');
    refreshSelectEl = document.getElementById('refresh-interval-select');
    connBanner = document.getElementById('conn-banner');
    connText = document.getElementById('conn-text');
    connIcon = document.getElementById('conn-icon');
  }

  function clampInterval(s) {
    const n = Math.round(Number(s));
    if (!Number.isFinite(n)) return 5;
    return Math.max(2, Math.min(3600, n));
  }

  function persistRefreshConfig() {
    try {
      localStorage.setItem('itops.refreshInterval', autoRefresh ? String(intervalSeconds) : 'off');
    } catch (e) { /* ignore storage failures */ }
  }

  function syncRefreshControl() {
    if (!refreshSelectEl) return;
    const target = autoRefresh ? String(intervalSeconds) : 'off';
    if (autoRefresh && !Array.from(refreshSelectEl.options).some((o) => o.value === target)) {
      const opt = document.createElement('option');
      opt.value = target;
      opt.textContent = `Every ${intervalSeconds} seconds`;
      refreshSelectEl.appendChild(opt);
    }
    if (refreshSelectEl.value !== target) refreshSelectEl.value = target;
  }

  function applyRefreshConfig(seconds, enabled) {
    intervalSeconds = clampInterval(seconds);
    autoRefresh = Boolean(enabled);
    restartPolling();
    updateRefreshBadge();
    syncRefreshControl();
    persistRefreshConfig();
  }

  function setIntervalSeconds(s) {
    applyRefreshConfig(s, autoRefresh);
  }

  function setAutoRefresh(on) {
    applyRefreshConfig(intervalSeconds, on);
  }

  function getRefreshConfig() {
    return { intervalSeconds, autoRefresh };
  }

  function updateRefreshBadge() {
    if (refreshBadgeEl) {
      refreshBadgeEl.textContent = autoRefresh ? `Auto-refresh: ON (${intervalSeconds}s)` : 'Auto-refresh: OFF';
    }
  }

  function isAutoRefresh() { return autoRefresh; }

  function restartPolling() {
    if (refreshInterval) { clearInterval(refreshInterval); refreshInterval = null; }
    if (autoRefresh) {
      refreshInterval = setInterval(pollAll, intervalSeconds * 1000);
    }
  }

  function currentKey() {
    return (ITOPS_ROUTER && ITOPS_ROUTER.current) || 'overview';
  }

  /** Auto-refresh: re-render the active page with fresh live data. */
  async function pollAll() {
    try {
      if (ITOPS_ROUTER && ITOPS_ROUTER.rerender) ITOPS_ROUTER.rerender(false);
    } catch (e) {
      console.error('[app] auto-refresh failed:', e);
    }
  }

  /** Manual refresh: force a full re-render of the active page and re-check health. */
  async function refresh() {
    try {
      if (ITOPS_ROUTER && ITOPS_ROUTER.rerender) ITOPS_ROUTER.rerender(true);
      // Wait for the re-render's data requests so the spinner reflects real completion.
      await ITOPS_API.waitForIdle(5000);
      const health = await ITOPS_API.get('/health', { timeoutMs: 5000 });
      if (health.ok && health.data) {
        setStatusBadges(health.data.orchestrator, health.data.supervisor_running, health.data.tracker_attached);
        updateConnectionUI(true);
      } else {
        updateConnectionUI(ITOPS_API.isConnected());
      }
    } catch (e) {
      console.error('[app] refresh failed:', e);
      updateConnectionUI(false);
    }
  }

  function touchLastUpdated() {
    if (!lastUpdateEl) return;
    const ts = ITOPS_API.getLastSuccessAt();
    if (!ts) {
      lastUpdateEl.textContent = 'Last updated: N/A';
      return;
    }
    lastUpdateEl.textContent = `Last updated: ${AppUtils.fmtTs(new Date(ts).toISOString())}`;
  }

  function updateConnectionUI(connected) {
    touchLastUpdated();
    if (connected === lastConnected) return;
    lastConnected = connected;

    const badges = [
      document.getElementById('api-badge'),
      document.getElementById('sidebar-api-badge'),
    ];
    badges.forEach((el) => {
      if (!el) return;
      el.className = `badge ${connected ? 'badge-ok' : 'badge-bad'}`;
      el.innerHTML = `<span class="badge-dot"></span> <span class="badge-long">${connected ? 'Backend connected' : 'Backend unreachable'}</span><span class="badge-short">${connected ? 'Online' : 'Offline'}</span>`;
    });

    if (connBanner) {
      connBanner.className = `connection-banner ${connected ? 'connected' : 'disconnected'}`;
      if (connText) connText.textContent = connected ? 'Backend connected — live data is flowing.' : 'Backend unreachable — showing last known data if available. Check that the FastAPI backend is running.';
      if (connIcon) {
        connIcon.setAttribute('data-lucide', connected ? 'wifi' : 'wifi-off');
      }
      AppUtils.refreshIcons();
    }

    if (hideBannerTimer) { clearTimeout(hideBannerTimer); hideBannerTimer = null; }
    if (connected) {
      hideBannerTimer = setTimeout(() => {
        if (connBanner && lastConnected === true) connBanner.classList.add('hidden');
      }, 3500);
    }
  }

  function setStatusBadges(orchestratorStatus, supervisorRunning, trackerAttached) {
    const el = document.getElementById('orchestrator-badge');
    if (!el) return;
    const ok = orchestratorStatus === 'running';
    const label = `Orchestrator: ${ok ? 'Running' : 'Stopped'}`;
    el.className = `badge ${ok ? 'badge-ok' : 'badge-bad'}`;
    el.innerHTML = `<span class="badge-dot"></span> <span class="badge-long">${label}</span><span class="badge-short">${ok ? 'Running' : 'Stopped'}</span>`;
  }

  function init() {
    initElements();

    // Restore the user's saved auto-refresh interval (defaults to every 5s).
    try {
      const saved = localStorage.getItem('itops.refreshInterval');
      if (saved === 'off') {
        autoRefresh = false;
      } else if (saved !== null && saved !== '') {
        const parsed = Math.round(Number(saved));
        if (Number.isFinite(parsed)) {
          intervalSeconds = clampInterval(parsed);
          autoRefresh = true;
        }
      }
    } catch (e) { /* ignore storage failures */ }

    if (refreshSelectEl) {
      refreshSelectEl.addEventListener('change', () => {
        const val = refreshSelectEl.value;
        if (val === 'off') applyRefreshConfig(intervalSeconds, false);
        else applyRefreshConfig(val, true);
      });
    }

    updateRefreshBadge();
    syncRefreshControl();

    // Any API request that succeeds or fails updates the connection UI.
    ITOPS_API.onStateChange(({ connected }) => updateConnectionUI(connected));

    // Initial health check
    (async () => {
      try {
        const r = await ITOPS_API.get('/health', { timeoutMs: 5000 });
        if (r.ok && r.data) {
          setStatusBadges(r.data.orchestrator, r.data.supervisor_running, r.data.tracker_attached);
        }
      } catch (e) { /* connection state handled by client */ }
      updateConnectionUI(ITOPS_API.isConnected());
    })();

    restartPolling();
    touchLastUpdated();

    const retryBtn = document.getElementById('conn-retry');
    if (retryBtn) {
      retryBtn.addEventListener('click', async () => {
        retryBtn.disabled = true;
        try {
          const r = await ITOPS_API.get('/health', { timeoutMs: 5000 });
          if (r.ok && r.data) {
            setStatusBadges(r.data.orchestrator, r.data.supervisor_running, r.data.tracker_attached);
          }
        } catch (e) { /* handled via connection state */ }
        await refresh();
        retryBtn.disabled = false;
      });
    }
  }

  return {
    init, setIntervalSeconds, setAutoRefresh, isAutoRefresh, getRefreshConfig,
    pollAll, refresh, updateConnectionUI, setStatusBadges, touchLastUpdated,
  };
})();

window.ITOPS_APP = ITOPS_APP;
