/**
 * pages/infrastructure.js — Infrastructure Monitoring page.
 * Live data from /api/infrastructure.
 */

const PAGE_INFRASTRUCTURE = (() => {
  let container = null;
  let chartTs = null;
  let chartUtil = null;
  let resources = [];
  let thresholds = {};
  let filters = { statuses: null, types: null, search: '', metric: null, resource: null };

  function latestTimestamp(resource) {
    let max = -Infinity;
    Object.values((resource && resource.latest) || {}).forEach((p) => {
      if (!p || !p.timestamp) return;
      const t = new Date(p.timestamp).getTime();
      if (Number.isFinite(t) && t > max) max = t;
    });
    return Number.isFinite(max) ? new Date(max).toISOString() : null;
  }

  function destroyCharts() {
    ITOPS_CHARTS.destroy(chartTs); chartTs = null;
    ITOPS_CHARTS.destroy(chartUtil); chartUtil = null;
  }

  // Compact but distinguishable axis labels: keep the provider/region prefix
  // and the resource suffix so instances of the same family do not collide.
  function compactLabel(id) {
    const s = String(id || 'N/A');
    if (s.length <= 18) return s;
    return `${s.slice(0, 8)}…${s.slice(-7)}`;
  }

  function utilValue(resource, key) {
    const raw = AppUtils.latestValue(resource, key);
    if (raw === null || raw === undefined) return null;
    const num = Number(raw);
    return Number.isFinite(num) ? num : null;
  }

  function render(arg1, arg2) {
    if (arg1 && arg1.nodeType === 1) container = arg1;
    if (!container) return;

    ITOPS_API.getWithCache('/api/infrastructure').then((result) => {
      if (!result.ok) {
        if (!container.children.length) {
          container.innerHTML = AppUtils.errorStateHtml(result.error || 'Unable to load infrastructure data.');
          AppUtils.refreshIcons();
        }
        return;
      }
      const data = result.data || {};
      const summary = data.summary || {};
      resources = data.resources || [];
      thresholds = data.thresholds || {};
      const telemetry = data.telemetry || {};

      const statuses = [...new Set(resources.map((r) => r.status || 'unknown'))].sort();
      const types = [...new Set(resources.map((r) => r.resource_type || 'unknown'))].sort();
      const metricOptions = [...new Set(resources.flatMap((r) => Object.keys(r.series || {})))].sort();

      // Reconcile saved filter state with the latest data.
      if (filters.statuses) {
        const valid = filters.statuses.filter((s) => statuses.includes(s));
        filters.statuses = valid.length ? valid : null;
      }
      if (filters.types) {
        const valid = filters.types.filter((t) => types.includes(t));
        filters.types = valid.length ? valid : null;
      }
      if (!metricOptions.includes(filters.metric)) filters.metric = metricOptions[0] || null;

      const cap = (v) => AppUtils.nInt(v);

      let html = '';
      html += `<div class="page-meta">Snapshot (UTC): ${AppUtils.escapeHtml(AppUtils.fmtTs(data.generated_at))}</div>`;

      // KPI row
      html += `<div class="kpi-grid">`;
      html += AppUtils.renderKpiCard('Total Resources', cap(summary.total_resources));
      html += AppUtils.renderKpiCard('Healthy', cap(summary.healthy_resources));
      html += AppUtils.renderKpiCard('Warning', cap(summary.warning_resources));
      html += AppUtils.renderKpiCard('Unhealthy', cap(summary.unhealthy_resources));
      html += AppUtils.renderKpiCard('Tracked Resources', cap(telemetry.resources_with_metrics));
      html += AppUtils.renderKpiCard('Telemetry Samples', cap(telemetry.sample_count));
      html += `</div>`;

      // Utilization comparison chart (shown before the long inventory table)
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="bar-chart-3" class="card-icon"></i>Utilization Comparison (Latest)</h3><div class="card-actions"><span class="section-note" id="infra-util-note" style="margin:0;"></span></div></div><div class="card-body"><div class="chart-box chart-box-lg" id="infra-chart-util"></div></div></div>`;

      // Time-series chart
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="activity" class="card-icon"></i>Metric Time Series</h3><div class="card-actions"><span class="section-note" id="infra-ts-note" style="margin:0;"></span></div></div><div class="card-body">`;
      html += `<div class="controls-bar" style="margin-bottom:14px; background:transparent; padding:0; border:none;">`;
      html += `<div class="control-group"><label for="infra-metric">Metric</label><select id="infra-metric">${metricOptions.map((m) => `<option value="${AppUtils.escapeHtml(m)}">${AppUtils.escapeHtml(m)}</option>`).join('')}</select></div>`;
      html += `<div class="control-group" style="flex:1;"><label for="infra-resource">Resource</label><select id="infra-resource"></select></div>`;
      html += `</div>`;
      html += `<div class="chart-box chart-box-lg" id="infra-chart-ts"></div>`;
      html += `</div></div>`;

      // Filters
      html += `<div class="controls-bar">`;
      html += `<div class="control-group"><label for="infra-status-filter">Status</label><select id="infra-status-filter" multiple>${statuses.map((s) => `<option value="${AppUtils.escapeHtml(s)}">${AppUtils.escapeHtml(s)}</option>`).join('')}</select></div>`;
      html += `<div class="control-group"><label for="infra-type-filter">Resource Type</label><select id="infra-type-filter" multiple>${types.map((t) => `<option value="${AppUtils.escapeHtml(t)}">${AppUtils.escapeHtml(t)}</option>`).join('')}</select></div>`;
      html += `<div class="control-group" style="flex:1;"><label for="infra-search">Search ID / Region / Owner / Provider</label><input type="search" id="infra-search" value="${AppUtils.escapeHtml(filters.search)}" placeholder="e.g. aws, onprem, tier-1" /></div>`;
      html += `</div>`;

      // Resource table
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="server" class="card-icon"></i>Resource Inventory &amp; Latest Telemetry</h3><div class="card-actions"><span class="section-note" id="infra-count" style="margin:0;"></span></div></div><div class="card-body"><div id="infra-table-wrap"></div></div></div>`;

      // Thresholds
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="shield-alert" class="card-icon"></i>Alert Thresholds</h3></div><div class="card-body"><div id="infra-thresholds-table"></div></div></div>`;

      container.innerHTML = html;

      // Thresholds table
      const thresholdRows = Object.entries(thresholds).map(([metric, val]) => ({
        'Metric': AppUtils.escapeHtml(metric),
        'Warning': AppUtils.n(val && val.warning),
        'Critical': AppUtils.n(val && val.critical),
      }));
      AppUtils.buildTable('infra-thresholds-table', thresholdRows, 'No alert thresholds configured.');

      // Apply select selections
      const statusSel = document.getElementById('infra-status-filter');
      const typeSel = document.getElementById('infra-type-filter');
      const searchIn = document.getElementById('infra-search');
      const metricSel = document.getElementById('infra-metric');
      const resourceSel = document.getElementById('infra-resource');

      if (statusSel) {
        statusSel.querySelectorAll('option').forEach((o) => { o.selected = !filters.statuses || filters.statuses.includes(o.value); });
      }
      if (typeSel) {
        typeSel.querySelectorAll('option').forEach((o) => { o.selected = !filters.types || filters.types.includes(o.value); });
      }
      if (metricSel && filters.metric) metricSel.value = filters.metric;

      const applyFilters = () => {
        renderTable();
        renderUtilization();
      };

      if (statusSel) {
        statusSel.addEventListener('change', () => {
          const vals = Array.from(statusSel.selectedOptions).map((o) => o.value);
          filters.statuses = vals.length ? vals : null;
          applyFilters();
        });
      }
      if (typeSel) {
        typeSel.addEventListener('change', () => {
          const vals = Array.from(typeSel.selectedOptions).map((o) => o.value);
          filters.types = vals.length ? vals : null;
          applyFilters();
        });
      }
      if (searchIn) {
        searchIn.addEventListener('input', () => {
          filters.search = searchIn.value;
          applyFilters();
        });
      }
      if (metricSel) {
        metricSel.addEventListener('change', () => {
          filters.metric = metricSel.value;
          populateResourceSelect();
          renderTimeSeries();
        });
      }
      if (resourceSel) {
        resourceSel.addEventListener('change', () => {
          filters.resource = resourceSel.value || null;
          renderTimeSeries();
        });
      }

      populateResourceSelect();
      renderTable();
      renderUtilization();
      renderTimeSeries();
      AppUtils.refreshIcons();
    }).catch((e) => console.error('[infrastructure] error', e));
  }

  function filteredResources() {
    const search = (filters.search || '').trim().toLowerCase();
    return resources.filter((r) => {
      if (filters.statuses && filters.statuses.length && !filters.statuses.includes(r.status || 'unknown')) return false;
      if (filters.types && filters.types.length && !filters.types.includes(r.resource_type || 'unknown')) return false;
      if (search) {
        const hay = `${r.resource_id || ''} ${r.region || ''} ${r.owner || ''} ${r.provider || ''}`.toLowerCase();
        if (!hay.includes(search)) return false;
      }
      return true;
    });
  }

  function renderTable() {
    const filtered = filteredResources();
    const countEl = document.getElementById('infra-count');
    if (countEl) countEl.textContent = `${filtered.length} of ${resources.length} resources`;

    const rows = filtered.map((r) => ({
      'Resource ID': AppUtils.escapeHtml(r.resource_id || 'N/A'),
      'Type': AppUtils.escapeHtml(r.resource_type || 'N/A'),
      'Provider': AppUtils.escapeHtml(r.provider || 'N/A'),
      'Region': AppUtils.escapeHtml(r.region || 'N/A'),
      'Owner': AppUtils.escapeHtml(r.owner || 'N/A'),
      'Criticality': AppUtils.escapeHtml(r.criticality || 'N/A'),
      'Status': AppUtils.chipHtml(r.status || 'unknown', 'status'),
      'CPU %': AppUtils.n(AppUtils.latestValue(r, 'cpu_utilization'), 1),
      'Memory %': AppUtils.n(AppUtils.latestValue(r, 'memory_utilization'), 1),
      'Disk %': AppUtils.n(AppUtils.latestValue(r, 'disk_utilization'), 1),
      'Net In (B)': AppUtils.nInt(AppUtils.latestValue(r, 'network_in_bytes')),
      'Net Out (B)': AppUtils.nInt(AppUtils.latestValue(r, 'network_out_bytes')),
      'Updated (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(latestTimestamp(r))),
    }));

    AppUtils.buildTable('infra-table-wrap', rows, 'No resources match the current filters.');
  }

  function populateResourceSelect() {
    const sel = document.getElementById('infra-resource');
    if (!sel) return;
    const metric = filters.metric;
    const cands = resources.filter((r) => metric && r.series && (r.series[metric] || []).length > 0);
    if (!cands.some((r) => r.resource_id === filters.resource)) {
      filters.resource = cands.length ? cands[0].resource_id : null;
    }
    sel.innerHTML = '';
    if (!cands.length) {
      const o = document.createElement('option');
      o.value = '';
      o.textContent = 'No resources with this metric';
      o.disabled = true;
      o.selected = true;
      sel.appendChild(o);
      return;
    }
    cands.forEach((r) => {
      const o = document.createElement('option');
      o.value = r.resource_id;
      o.textContent = r.resource_id;
      if (r.resource_id === filters.resource) o.selected = true;
      sel.appendChild(o);
    });
  }

  function renderTimeSeries() {
    ITOPS_CHARTS.destroy(chartTs);
    chartTs = null;

    const metric = filters.metric;
    const rid = filters.resource;
    const resource = resources.find((r) => r.resource_id === rid);
    const points = ((resource && resource.series && resource.series[metric]) || [])
      .filter((p) => p && Number.isFinite(new Date(p.timestamp).getTime()) && Number.isFinite(Number(p.value)))
      .sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime());

    const noteEl = document.getElementById('infra-ts-note');
    if (!metric || !rid || !points.length) {
      if (noteEl) noteEl.textContent = 'No samples yet';
      ITOPS_CHARTS.showEmpty('infra-chart-ts', 'No time-series data available for this resource/metric yet. Samples accumulate as telemetry is collected.');
      return;
    }

    const labels = points.map((p) => {
      const d = new Date(p.timestamp);
      return d.toISOString().slice(11, 19);
    });
    const values = points.map((p) => Number(p.value));
    const latestPoint = resource && resource.latest ? resource.latest[metric] : null;
    const unit = (latestPoint && latestPoint.unit) || '';
    const unitSuffix = unit === 'percent' || metric.includes('utilization') || metric === 'error_rate' ? '%' : (unit ? ` ${unit}` : '');
    if (noteEl) {
      noteEl.textContent = `${points.length} sample${points.length === 1 ? '' : 's'} · latest ${AppUtils.n(values[values.length - 1], 2)}${unitSuffix}`;
    }

    chartTs = ITOPS_CHARTS.mount('infra-chart-ts', (ctx) => ITOPS_CHARTS.register(ctx, 'line', {
      labels,
      datasets: [{
        label: metric,
        data: values,
        borderColor: '#06B6D4',
        backgroundColor: 'rgba(6, 182, 212, 0.14)',
        fill: true,
        tension: 0.3,
        spanGaps: true,
        // Make a single/first sample clearly visible with a larger point marker.
        pointRadius: points.length <= 2 ? 4.5 : 2.5,
        pointHoverRadius: 6,
        pointBackgroundColor: '#06B6D4',
        pointBorderColor: '#0B1220',
        pointBorderWidth: 1.5,
        borderWidth: 2,
      }],
    }, {
      plugins: {
        legend: { display: false },
        title: {
          display: true,
          text: `${metric} — ${rid}`,
          color: '#C7D2E2',
          font: { size: 12, weight: '600' },
        },
        tooltip: {
          callbacks: {
            title: (items) => (items.length ? AppUtils.fmtTs(points[items[0].dataIndex].timestamp) : ''),
          },
        },
      },
      scales: {
        x: { ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 10 } },
        y: { beginAtZero: true },
      },
    }));
  }

  function renderUtilization() {
    ITOPS_CHARTS.destroy(chartUtil);
    chartUtil = null;

    const filtered = filteredResources();
    const utilNote = document.getElementById('infra-util-note');
    const candidates = filtered
      .filter((r) => ['cpu_utilization', 'memory_utilization', 'disk_utilization'].some((k) => utilValue(r, k) !== null))
      .sort((a, b) => {
        const av = utilValue(a, 'cpu_utilization');
        const bv = utilValue(b, 'cpu_utilization');
        return (bv === null ? -1 : bv) - (av === null ? -1 : av);
      });
    if (!candidates.length) {
      if (utilNote) utilNote.textContent = 'No utilization samples yet';
      ITOPS_CHARTS.showEmpty('infra-chart-util', 'No utilization telemetry (CPU / memory / disk) matches the current filters yet.');
      return;
    }

    const top = candidates.slice(0, 12);
    if (utilNote) utilNote.textContent = `${top.length} of ${candidates.length} resources with utilization data`;
    const labels = top.map((r) => compactLabel(r.resource_id));
    // Missing metric values are null so Chart.js leaves a gap rather than a fake 0%.
    const vals = (key) => top.map((r) => utilValue(r, key));

    chartUtil = ITOPS_CHARTS.mount('infra-chart-util', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
      labels,
      datasets: [
        { label: 'CPU %', data: vals('cpu_utilization'), backgroundColor: '#3B82F6', borderRadius: 4 },
        { label: 'Memory %', data: vals('memory_utilization'), backgroundColor: '#06B6D4', borderRadius: 4 },
        { label: 'Disk %', data: vals('disk_utilization'), backgroundColor: '#F59E0B', borderRadius: 4 },
      ],
    }, {
      plugins: {
        legend: { position: 'top', align: 'end' },
        tooltip: {
          callbacks: {
            title: (items) => (items.length ? top[items[0].dataIndex].resource_id : ''),
            label: (item) => `${item.dataset.label}: ${item.parsed.y === null || item.parsed.y === undefined ? 'N/A' : item.parsed.y.toFixed(1) + '%'}`,
          },
        },
      },
      scales: {
        x: { ticks: { maxRotation: 45, minRotation: 45, autoSkip: false, maxTicksLimit: 12 } },
        y: { beginAtZero: true, max: 100, title: { display: true, text: 'Utilization (%)' } },
      },
    }));
  }

  return { render, destroy: destroyCharts };
})();
