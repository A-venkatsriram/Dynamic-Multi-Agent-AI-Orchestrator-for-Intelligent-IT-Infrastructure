/**
 * utils.js — shared formatting, DOM helpers, and data-safe utilities.
 * No dummy data is ever fabricated here.
 */

const AppUtils = (() => {
  const STATUS_COLORS = {
    healthy: 'success',
    warning: 'warning',
    unhealthy: 'critical',
    failed: 'critical',
    critical: 'critical',
    high: 'critical',
    running: 'success',
    degraded: 'warning',
    medium: 'warning',
    low: 'healthy',
    info: 'info',
    blocked: 'critical',
    escalated: 'warning',
    open: 'open',
    investigating: 'warning',
    in_progress: 'warning',
    resolved: 'success',
    stopped: 'critical',
    unknown: 'unknown',
  };

  const SEVERITY_CHIPS = {
    P1: 'severity-P1',
    P2: 'severity-P2',
    P3: 'severity-P3',
    P4: 'severity-P4',
    critical: 'severity-P1',
    high: 'severity-P2',
    medium: 'severity-P3',
    low: 'severity-P4',
    unknown: 'status-unknown',
  };

  function n(val, digits = 1, suffix = '') {
    if (val === null || val === undefined || typeof val === 'boolean') return 'N/A';
    const num = Number(val);
    if (!Number.isFinite(num)) return 'N/A';
    return num.toFixed(digits) + suffix;
  }

  function nInt(val) {
    if (val === null || val === undefined || typeof val === 'boolean') return 'N/A';
    const num = Number(val);
    if (!Number.isFinite(num)) return 'N/A';
    return num.toLocaleString('en-US');
  }

  function nPct(val, digits = 1) {
    if (val === null || val === undefined || typeof val === 'boolean') return 'N/A';
    const num = Number(val);
    if (!Number.isFinite(num)) return 'N/A';
    return num.toFixed(digits) + '%';
  }

  function shortId(id, len = 8) {
    if (id === null || id === undefined || id === '') return 'N/A';
    const s = String(id);
    return s.length > len ? s.slice(0, len) : s;
  }

  function fmtTs(ts) {
    if (ts === null || ts === undefined || ts === '') return 'N/A';
    try {
      const d = new Date(ts);
      if (!Number.isFinite(d.getTime())) return 'N/A';
      return d.toISOString().replace('T', ' ').slice(0, 16) + ' UTC';
    } catch (e) {
      return 'N/A';
    }
  }

  function statusChipClass(status) {
    const s = String(status || 'unknown').toLowerCase();
    return 'status-' + (STATUS_COLORS[s] || 'unknown');
  }

  function severityChipClass(sev) {
    if (SEVERITY_CHIPS[sev]) return SEVERITY_CHIPS[sev];
    const s = String(sev || 'unknown');
    if (/^p[1-4]$/i.test(s)) return 'severity-' + s.toUpperCase();
    return SEVERITY_CHIPS[s.toLowerCase()] || 'status-unknown';
  }

  function escapeHtml(text) {
    if (text === null || text === undefined) return '';
    return String(text).replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function chipHtml(status, type = 'status') {
    const cls = type === 'severity' ? severityChipClass(status) : statusChipClass(status);
    const label = (status === null || status === undefined || status === '')
      ? 'N/A'
      : String(status).replace(/_/g, ' ').toUpperCase();
    return `<span class="status-chip ${cls}">${escapeHtml(label)}</span>`;
  }

  function toTitleCase(str) {
    if (str === null || str === undefined || str === '') return 'N/A';
    return String(str)
      .split(/[_\s-]+/)
      .filter(Boolean)
      .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase())
      .join(' ');
  }

  function latestPoint(resource, metricName) {
    if (!resource || !resource.latest) return null;
    const p = resource.latest[metricName];
    return p && typeof p === 'object' ? p : null;
  }

  function latestValue(resource, metricName) {
    const p = latestPoint(resource, metricName);
    return p ? p.value : null;
  }

  function latestTs(resource, metricName) {
    const p = latestPoint(resource, metricName);
    return p ? p.timestamp : null;
  }

  function seriesPoints(resource, metricName) {
    if (!resource || !resource.series) return [];
    return resource.series[metricName] || [];
  }

  /**
   * Build a table inside `containerId`.
   * Cell strings are treated as trusted HTML: callers MUST pass escaped text
   * (AppUtils.escapeHtml) or generated markup (AppUtils.chipHtml).
   */
  function buildTable(containerId, rows, emptyMessage, opts) {
    const container = document.getElementById(containerId);
    if (!container) return;
    container.innerHTML = '';
    if (!rows || rows.length === 0) {
      container.innerHTML = `<div class="table-empty">${escapeHtml(emptyMessage || 'No data available.')}</div>`;
      return;
    }
    const keys = Object.keys(rows[0]);
    const wrap = document.createElement('div');
    wrap.className = 'table-wrap';
    const table = document.createElement('table');
    const thead = document.createElement('thead');
    const trHead = document.createElement('tr');
    keys.forEach((k) => {
      const th = document.createElement('th');
      th.scope = 'col';
      th.textContent = k;
      trHead.appendChild(th);
    });
    thead.appendChild(trHead);
    table.appendChild(thead);
    const tbody = document.createElement('tbody');
    rows.forEach((row, idx) => {
      const tr = document.createElement('tr');
      const rowClick = opts && typeof opts.onRowClick === 'function' ? opts.onRowClick : null;
      if (rowClick) {
        tr.style.cursor = 'pointer';
        tr.addEventListener('click', () => rowClick(row, idx));
      }
      keys.forEach((k) => {
        const td = document.createElement('td');
        const v = row[k];
        if (v === null || v === undefined) td.textContent = 'N/A';
        else if (typeof v === 'number' || typeof v === 'boolean') td.textContent = String(v);
        else if (typeof v === 'object') td.textContent = JSON.stringify(v);
        else td.innerHTML = String(v);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    container.appendChild(wrap);
  }

  function errorStateHtml(message) {
    return `<div class="alert alert-error"><i data-lucide="wifi-off" style="width:16px;height:16px;"></i><span>${escapeHtml(message || 'Unable to load live data from the backend.')} The backend may be unreachable. Use the retry button above or wait for the next auto-refresh.</span></div>`;
  }

  function createAlert(type, message, actionsHtml = '') {
    const div = document.createElement('div');
    div.className = `alert alert-${type}`;
    div.innerHTML = `<i data-lucide="${type === 'error' ? 'circle-alert' : type === 'success' ? 'check-circle' : 'info'}" class="alert-icon" style="width:16px;height:16px;"></i><span>${escapeHtml(message)}</span>` + (actionsHtml ? `<div class="alert-actions">${actionsHtml}</div>` : '');
    return div;
  }

  function renderKpiCard(label, value, sub = '') {
    return `
      <div class="kpi-card">
        <div class="kpi-header"><span class="kpi-label">${escapeHtml(label)}</span></div>
        <div class="kpi-value">${escapeHtml(value)}</div>
        ${sub ? `<div class="kpi-sub">${escapeHtml(sub)}</div>` : ''}
      </div>
    `;
  }

  function refreshIcons() {
    try {
      if (window.lucide && typeof window.lucide.createIcons === 'function') window.lucide.createIcons();
    } catch (e) { /* icon rendering is non-critical */ }
  }

  return {
    n, nInt, nPct, shortId, fmtTs, statusChipClass, severityChipClass,
    chipHtml, escapeHtml, toTitleCase, latestPoint, latestValue, latestTs,
    seriesPoints, buildTable, errorStateHtml, createAlert, renderKpiCard, refreshIcons,
  };
})();

window.AppUtils = AppUtils;
