/**
 * charts.js — Chart.js dark-theme helpers.
 * All charts use real backend data; missing data renders empty/placeholder states.
 * Every chart container must use the `.chart-box` class (fixed height, position relative).
 */

const ITOPS_CHARTS = (() => {
  const instances = new Set();

  const COLOR_BLUE = '#3B82F6';
  const COLOR_CYAN = '#06B6D4';
  const COLOR_GREEN = '#22C55E';
  const COLOR_AMBER = '#F59E0B';
  const COLOR_RED = '#EF4444';
  const COLOR_MUTED = '#8FA6C6';
  const COLOR_TEXT = '#C7D2E2';
  const COLOR_GRID = 'rgba(38, 52, 73, 0.85)';

  const hasChart = typeof Chart !== 'undefined';

  if (hasChart) {
    const d = Chart.defaults;
    d.color = COLOR_TEXT;
    if (d.font) {
      d.font.family = '"Inter", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
      d.font.size = 11;
    }
    if (d.plugins && d.plugins.legend && d.plugins.legend.labels) {
      d.plugins.legend.labels.color = COLOR_TEXT;
      if (d.plugins.legend.labels.font) d.plugins.legend.labels.font.size = 11;
    }
    if (d.plugins && d.plugins.tooltip) {
      if (d.plugins.tooltip.titleFont) d.plugins.tooltip.titleFont.size = 12;
      if (d.plugins.tooltip.bodyFont) d.plugins.tooltip.bodyFont.size = 11;
    }
    if (d.scale) {
      if (d.scale.grid) {
        d.scale.grid.color = COLOR_GRID;
        d.scale.grid.borderColor = COLOR_GRID;
      }
      if (d.scale.ticks) {
        d.scale.ticks.color = COLOR_TEXT;
        if (d.scale.ticks.font) d.scale.ticks.font.size = 10;
      }
    }
  }

  function destroy(chart) {
    if (!chart) return;
    try { chart.destroy(); } catch (e) { /* ignore */ }
    instances.delete(chart);
  }

  function destroyAll() {
    instances.forEach((c) => { try { c.destroy(); } catch (e) { /* ignore */ } });
    instances.clear();
  }

  function styleScales(scales) {
    if (!scales) return scales;
    const out = {};
    Object.entries(scales).forEach(([key, cfg]) => {
      const s = cfg || {};
      out[key] = {
        ...s,
        grid: { color: COLOR_GRID, ...(s.grid || {}) },
        border: { color: COLOR_GRID, ...(s.border || {}) },
        ticks: { color: COLOR_TEXT, font: { size: 10 }, ...(s.ticks || {}) },
      };
    });
    return out;
  }

  /**
   * Register a Chart.js instance. Animations are disabled so charts paint
   * immediately and deterministically (even in throttled/background tabs).
   */
  function register(ctx, type, data, options = {}) {
    if (!ctx || !hasChart) return null;

    const userPlugins = options.plugins || {};
    const plugins = { ...userPlugins };
    plugins.legend = {
      labels: {
        color: COLOR_TEXT,
        usePointStyle: true,
        boxWidth: 8,
        boxHeight: 8,
        padding: 14,
        font: { size: 11 },
      },
      ...(userPlugins.legend || {}),
    };
    if (plugins.legend.labels && !plugins.legend.labels.color) {
      plugins.legend.labels.color = COLOR_TEXT;
    }
    plugins.tooltip = {
      backgroundColor: 'rgba(11, 18, 32, 0.96)',
      borderColor: '#33465F',
      borderWidth: 1,
      titleColor: '#F0F7FF',
      bodyColor: '#C7D2E2',
      padding: 10,
      cornerRadius: 6,
      displayColors: true,
      ...(userPlugins.tooltip || {}),
    };

    const merged = {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: 'nearest', intersect: false },
      ...options,
      plugins,
    };
    if (options.scales) merged.scales = styleScales(options.scales);

    const chart = new Chart(ctx, { type, data, options: merged });
    instances.add(chart);
    return chart;
  }

  /**
   * Mount a chart inside a sized container (`.chart-box`).
   * builderFn receives the 2D context and must return the created chart.
   */
  function mount(containerId, builderFn) {
    const container = typeof containerId === 'string' ? document.getElementById(containerId) : containerId;
    if (!container) return null;
    container.innerHTML = '';
    container.classList.add('chart-box');
    if (!hasChart) {
      container.innerHTML = '<div class="chart-fallback">Chart library failed to load. Check /vendor/chart.umd.min.js.</div>';
      return null;
    }
    const canvas = document.createElement('canvas');
    canvas.setAttribute('role', 'img');
    canvas.setAttribute('aria-label', 'Data visualisation');
    container.appendChild(canvas);
    try {
      const chart = builderFn(canvas.getContext('2d'));
      if (chart) instances.add(chart);
      return chart || null;
    } catch (e) {
      console.error('[charts] failed to render chart:', e);
      container.innerHTML = '<div class="chart-fallback">Chart could not be rendered.</div>';
      return null;
    }
  }

  function showEmpty(containerId, message) {
    const container = typeof containerId === 'string' ? document.getElementById(containerId) : containerId;
    if (!container) return;
    container.innerHTML = `<div class="table-empty">${String(message || 'No data available.').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))}</div>`;
  }

  return {
    instances, destroy, destroyAll, register, mount, showEmpty,
    COLOR_BLUE, COLOR_CYAN, COLOR_GREEN, COLOR_AMBER, COLOR_RED, COLOR_MUTED, COLOR_TEXT, COLOR_GRID,
  };
})();

window.ITOPS_CHARTS = ITOPS_CHARTS;
