/**
 * router.js — client-side hash router. Swaps page content based on data-page
 * attributes and keeps the URL hash in sync (#overview, #infrastructure, ...).
 */

const ITOPS_ROUTER = (() => {
  const pages = {};
  let current = null;
  const contentEl = document.getElementById('page-content');
  const navLinks = document.querySelectorAll('.nav-link');
  const pageTitleEl = document.getElementById('page-title');
  const pageSubtitleEl = document.getElementById('page-subtitle');
  const sidebar = document.getElementById('sidebar');

  function register(key, { render, title, subtitle, destroy }) {
    pages[key] = { render, title, subtitle, destroy };
  }

  function setActiveNav(key) {
    navLinks.forEach((a) => {
      const isActive = a.dataset.page === key;
      a.classList.toggle('active', isActive);
      a.setAttribute('aria-current', isActive ? 'page' : 'false');
    });
  }

  function go(key) {
    if (!pages[key]) {
      console.warn(`[router] unknown page: ${key}`);
      key = 'overview';
    }
    if (current && pages[current] && pages[current].destroy) {
      try { pages[current].destroy(); } catch (e) { /* ignore */ }
    }
    current = key;
    setActiveNav(key);

    if (window.location.hash !== `#${key}`) {
      history.replaceState(null, '', `#${key}`);
    }

    if (pageTitleEl) pageTitleEl.textContent = pages[key].title || key;
    if (pageSubtitleEl) pageSubtitleEl.textContent = pages[key].subtitle || '';

    if (contentEl) {
      contentEl.innerHTML = '';
      const pageEl = document.createElement('div');
      pageEl.className = 'page page-' + key;
      contentEl.appendChild(pageEl);
      if (pages[key].render) pages[key].render(pageEl);
    }

    if (sidebar) sidebar.classList.remove('open');
    AppUtils.refreshIcons();
  }

  /** Re-render the current page in place (used by auto-refresh and manual refresh). */
  function rerender(full = false) {
    if (!current || !contentEl) return;
    const pageEl = contentEl.firstElementChild;
    if (!pageEl || !pages[current] || !pages[current].render) return;
    pages[current].render(pageEl, full === true);
  }

  function init() {
    navLinks.forEach((a) => {
      a.addEventListener('click', (e) => {
        e.preventDefault();
        go(a.dataset.page);
      });
    });

    const btnRefresh = document.getElementById('btn-manual-refresh');
    if (btnRefresh) {
      btnRefresh.addEventListener('click', async () => {
        if (btnRefresh.classList.contains('loading-state')) return;
        btnRefresh.classList.add('loading-state');
        btnRefresh.classList.remove('refresh-done');
        btnRefresh.setAttribute('aria-busy', 'true');
        const lastUpdatedEl = document.getElementById('last-updated');
        const prevUpdated = lastUpdatedEl ? lastUpdatedEl.textContent : '';
        if (lastUpdatedEl) lastUpdatedEl.textContent = 'Refreshing…';
        const started = Date.now();
        try {
          await ITOPS_APP.refresh();
        } catch (e) {
          console.error('[router] manual refresh failed:', e);
        } finally {
          // Keep the spinner visible briefly so the click has clear feedback.
          const remaining = Math.max(0, 650 - (Date.now() - started));
          if (remaining) await new Promise((r) => setTimeout(r, remaining));
          if (lastUpdatedEl && lastUpdatedEl.textContent === 'Refreshing…') {
            if (ITOPS_APP.touchLastUpdated) ITOPS_APP.touchLastUpdated();
            else lastUpdatedEl.textContent = prevUpdated;
          }
          btnRefresh.classList.remove('loading-state');
          btnRefresh.removeAttribute('aria-busy');
          btnRefresh.classList.add('refresh-done');
          setTimeout(() => btnRefresh.classList.remove('refresh-done'), 1400);
        }
      });
    }

    const appShell = document.querySelector('.app-shell');
    const btnToggle = document.getElementById('btn-collapse-sidebar');
    const isMobileNav = () => window.innerWidth <= 680;
    const syncNavToggle = () => {
      if (!btnToggle || !sidebar || !appShell) return;
      const expanded = isMobileNav()
        ? sidebar.classList.contains('open')
        : !appShell.classList.contains('sidebar-collapsed');
      btnToggle.setAttribute('aria-expanded', String(expanded));
      btnToggle.setAttribute('title', isMobileNav()
        ? (expanded ? 'Close navigation menu' : 'Open navigation menu')
        : (expanded ? 'Collapse navigation sidebar' : 'Expand navigation sidebar'));
    };
    if (btnToggle && sidebar && appShell) {
      try {
        if (localStorage.getItem('itops.sidebarCollapsed') === '1' && !isMobileNav()) {
          appShell.classList.add('sidebar-collapsed');
        }
      } catch (e) { /* ignore storage failures */ }
      btnToggle.addEventListener('click', () => {
        if (isMobileNav()) {
          sidebar.classList.toggle('open');
        } else {
          const collapsed = appShell.classList.toggle('sidebar-collapsed');
          try { localStorage.setItem('itops.sidebarCollapsed', collapsed ? '1' : '0'); } catch (e) { /* ignore */ }
        }
        syncNavToggle();
      });
      window.addEventListener('resize', () => {
        if (!isMobileNav()) sidebar.classList.remove('open');
        syncNavToggle();
      });
      document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && sidebar.classList.contains('open')) {
          sidebar.classList.remove('open');
          syncNavToggle();
        }
      });
      syncNavToggle();
    }

    // Initial route from hash
    const initial = window.location.hash.replace('#', '') || 'overview';
    go(initial);

    window.addEventListener('hashchange', () => {
      const k = window.location.hash.replace('#', '') || 'overview';
      if (k !== current) go(k);
    });
  }

  const api = { register, go, init, rerender, pages };
  Object.defineProperty(api, 'current', { get: () => current, enumerable: true });
  return api;
})();

window.ITOPS_ROUTER = ITOPS_ROUTER;
