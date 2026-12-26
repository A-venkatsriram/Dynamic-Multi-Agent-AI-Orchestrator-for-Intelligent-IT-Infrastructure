/**
 * pages/overview.js — Overview / command centre page.
 * Live data from /api/overview (health, dashboard, agents, event_bus, recent incidents/events).
 */

const PAGE_OVERVIEW = (() => {
  let chartInstances = [];
  let container = null;

  function kpi(label, value, sub) {
    return `
      <div class="kpi-card">
        <div class="kpi-header"><span class="kpi-label">${AppUtils.escapeHtml(label)}</span></div>
        <div class="kpi-value">${AppUtils.escapeHtml(value)}</div>
        ${sub ? `<div class="kpi-sub">${AppUtils.escapeHtml(sub)}</div>` : ''}
      </div>`;
  }

  function destroyCharts() {
    chartInstances.forEach((c) => ITOPS_CHARTS.destroy(c));
    chartInstances = [];
  }

  function initCharts(dash) {
    destroyCharts();

    // 1. Infrastructure health donut
    const infra = dash.infrastructure || {};
    const total = Number(infra.total_resources || 0);
    const healthy = Number(infra.healthy_resources || 0);
    const warning = Number(infra.warning_resources || 0);
    const unhealthy = Number(infra.unhealthy_resources || 0);
    const unknown = Math.max(0, total - (healthy + warning + unhealthy));
    if (total > 0 && (healthy + warning + unhealthy + unknown) > 0) {
      const c1 = ITOPS_CHARTS.mount('overview-chart-infra', (ctx) => ITOPS_CHARTS.register(ctx, 'doughnut', {
        labels: ['Healthy', 'Warning', 'Unhealthy', 'Other / Unknown'],
        datasets: [{
          data: [healthy, warning, unhealthy, unknown],
          backgroundColor: ['#22C55E', '#F59E0B', '#EF4444', '#64748B'],
          borderWidth: 0,
          hoverOffset: 10,
        }],
      }, {
        cutout: '68%',
        plugins: {
          legend: { position: 'bottom' },
          tooltip: {
            callbacks: {
              label: (c) => `${c.label}: ${c.parsed}`,
            },
          },
        },
      }));
      if (c1) chartInstances.push(c1);
    } else {
      ITOPS_CHARTS.showEmpty('overview-chart-infra', 'No infrastructure health data available.');
    }

    // 2. Incidents by lifecycle state
    const incidents = dash.incidents || {};
    const byState = incidents.by_state || {};
    if (Object.keys(byState).length) {
      const c2 = ITOPS_CHARTS.mount('overview-chart-incidents', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels: Object.keys(byState).map((k) => AppUtils.toTitleCase(k)),
        datasets: [{
          label: 'Incidents',
          data: Object.values(byState).map((v) => Number(v) || 0),
          backgroundColor: ['#3B82F6', '#06B6D4', '#22C55E', '#F59E0B', '#EF4444', '#8B5CF6'],
          borderRadius: 6,
          maxBarThickness: 46,
        }],
      }, {
        plugins: { legend: { display: false } },
        scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
      }));
      if (c2) chartInstances.push(c2);
    } else {
      ITOPS_CHARTS.showEmpty('overview-chart-incidents', 'No incidents recorded yet.');
    }

    // 3. Anomalies by severity
    const anomalies = dash.anomalies || {};
    const bySev = anomalies.by_severity || {};
    if (Object.keys(bySev).length) {
      const c3 = ITOPS_CHARTS.mount('overview-chart-anomalies', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels: Object.keys(bySev).map((k) => AppUtils.toTitleCase(k)),
        datasets: [{
          label: 'Anomalies',
          data: Object.values(bySev).map((v) => Number(v) || 0),
          backgroundColor: ['#06B6D4', '#F59E0B', '#EF4444', '#22C55E'],
          borderRadius: 6,
          maxBarThickness: 46,
        }],
      }, {
        plugins: { legend: { display: false } },
        scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
      }));
      if (c3) chartInstances.push(c3);
    } else {
      ITOPS_CHARTS.showEmpty('overview-chart-anomalies', 'No anomalies detected yet.');
    }
  }

  function renderAgents(agents) {
    const rows = (agents || []).map((a) => ({
      'Agent': AppUtils.escapeHtml(a.name || 'N/A'),
      'Status': AppUtils.chipHtml(a.status || 'unknown', 'status'),
      'Healthy': a.healthy ? 'Yes' : 'No',
      'Running': a.running ? 'Yes' : 'No',
      'Circuit': AppUtils.escapeHtml(a.circuit_state || 'N/A'),
      'Restarts': AppUtils.nInt(a.restart_count),
      'Events Pub.': AppUtils.nInt(a.events_published),
      'Events Rec.': AppUtils.nInt(a.events_received),
      'Last Success (s)': AppUtils.n(a.seconds_since_last_success, 2),
    }));
    AppUtils.buildTable('overview-table-agents', rows, 'No agent data available.');
  }

  function renderRecentIncidents(incidents) {
    const rows = (incidents || []).slice(0, 10).map((i) => ({
      'ID': AppUtils.escapeHtml(AppUtils.shortId(i.id)),
      'Severity': AppUtils.chipHtml(i.severity, 'severity'),
      'State': AppUtils.chipHtml(i.lifecycle_state, 'status'),
      'Resource': AppUtils.escapeHtml(i.resource_id || 'N/A'),
      'Title': AppUtils.escapeHtml(i.title || 'N/A'),
      'Created (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(i.created_at || i.timestamp)),
    }));
    AppUtils.buildTable('overview-table-recent-incidents', rows, 'No incidents recorded yet.');
  }

  function renderRecentEvents(events) {
    const rows = (events || []).slice(0, 10).map((e) => ({
      'Timestamp (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(e.timestamp)),
      'Type': AppUtils.escapeHtml(e.type || 'N/A'),
      'Source': AppUtils.escapeHtml(e.source || 'N/A'),
      'Summary': AppUtils.escapeHtml(e.summary || ''),
    }));
    AppUtils.buildTable('overview-table-events', rows, 'No recent events.');
  }

  function render(arg1, arg2) {
    let full = false;
    if (arg1 && arg1.nodeType === 1) { container = arg1; full = arg2 === true; }
    else { full = arg1 === true; }
    if (!container) return;

    ITOPS_API.getWithCache('/api/overview').then((result) => {
      if (!result.ok) {
        if (!container.children.length) {
          container.innerHTML = AppUtils.errorStateHtml(result.error || 'Unable to load overview data.');
          AppUtils.refreshIcons();
        }
        return;
      }
      const data = result.data || {};
      const health = data.health || {};
      const dash = data.dashboard || {};
      const agents = data.agents || [];
      const infra = dash.infrastructure || {};
      const incidents = dash.incidents || {};
      const anomalies = dash.anomalies || {};
      const predictions = dash.failure_predictions || {};
      const remediation = dash.remediation || {};
      const opt = dash.resource_optimization || {};
      const sla = dash.sla || {};
      const eventBus = data.event_bus || {};
      const policy = health.policy || {};
      const telemetry = health.telemetry || {};

      const supervisorOk = Boolean(health.supervisor_running);
      const trackerOk = Boolean(health.tracker_attached);
      const orchStatus = health.orchestrator || 'stopped';

      let html = '';

      // Status strip
      html += `
        <div class="controls-bar">
          <div class="control-group" style="min-width:0; flex:1;">
            <div style="display:flex; flex-wrap:wrap; align-items:center; gap:8px 12px; font-size:0.78rem; font-weight:700; color:var(--text-muted);">
              ${AppUtils.chipHtml(orchStatus === 'running' ? 'healthy' : 'stopped', 'status')} Orchestrator: ${AppUtils.escapeHtml(AppUtils.toTitleCase(orchStatus))}
              ${AppUtils.chipHtml(supervisorOk ? 'running' : 'stopped', 'status')} Supervisor: ${supervisorOk ? 'Running' : 'Stopped'}
              ${AppUtils.chipHtml(trackerOk ? 'running' : 'stopped', 'status')} Tracker: ${trackerOk ? 'Attached' : 'Detached'}
            </div>
            <div class="page-meta" style="margin-top:2px;">
              Snapshot: ${AppUtils.escapeHtml(AppUtils.fmtTs(data.generated_at))} &bull; Event bus: ${AppUtils.nInt(eventBus.history_size)} events
            </div>
          </div>
        </div>`;

      // KPI cards
      html += `<div class="kpi-grid">`;
      html += kpi('Total Resources', AppUtils.nInt(infra.total_resources));
      html += kpi('Healthy', AppUtils.nInt(infra.healthy_resources));
      html += kpi('Warning', AppUtils.nInt(infra.warning_resources));
      html += kpi('Unhealthy', AppUtils.nInt(infra.unhealthy_resources));
      html += kpi('Telemetry Series', AppUtils.nInt(telemetry.series_count));
      html += kpi('Telemetry Samples', AppUtils.nInt(telemetry.sample_count));
      html += kpi('Total Incidents', AppUtils.nInt(incidents.total));
      html += kpi('Open', AppUtils.nInt(incidents.open));
      html += kpi('Resolved', AppUtils.nInt(incidents.resolved));
      html += kpi('Failed', AppUtils.nInt(incidents.failed));
      html += kpi('Escalated', AppUtils.nInt(incidents.escalated));
      html += kpi('Blocked', AppUtils.nInt(incidents.blocked));
      html += kpi('Anomalies', AppUtils.nInt(anomalies.total_detected));
      html += kpi('Predictions', AppUtils.nInt(predictions.total));
      html += kpi('Mean Prob.', AppUtils.n(predictions.probability_mean, 3), 'calibrated failure probability');
      html += kpi('Remediation Success', AppUtils.nPct(remediation.success_rate_percent), 'of executed actions');
      html += kpi('MTTR', AppUtils.n(sla.mean_time_to_resolve_seconds, 2, ' s'));
      html += kpi('SLA Adherence', AppUtils.nPct(sla.sla_adherence_percent));
      html += kpi('Optimization Recs', AppUtils.nInt(opt.total_recommendations));
      html += kpi('Measured Savings', AppUtils.nPct(opt.measured_savings_percent), 'unverified until measured');
      html += kpi('Verified Policy Success', AppUtils.n(policy.verified_success_rate, 2));
      html += kpi('Event History', AppUtils.nInt(eventBus.history_size));
      html += `</div>`;

      // Charts row
      html += `<div class="grid-3">`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="activity" class="card-icon"></i>Infrastructure Health</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="overview-chart-infra"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="bar-chart-3" class="card-icon"></i>Incidents by State</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="overview-chart-incidents"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="alert-circle" class="card-icon"></i>Anomalies by Severity</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="overview-chart-anomalies"></div></div></div>`;
      html += `</div>`;

      // Agent fleet table (full width)
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="cpu" class="card-icon"></i>Agent Fleet</h3></div><div class="card-body"><div id="overview-table-agents"></div></div></div>`;

      // Recent activity tables
      html += `<div class="grid-2">`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="clock" class="card-icon"></i>Recent Incidents</h3></div><div class="card-body"><div id="overview-table-recent-incidents"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="refresh-cw" class="card-icon"></i>Recent Event Bus Activity</h3></div><div class="card-body"><div id="overview-table-events"></div></div></div>`;
      html += `</div>`;

      // Data provenance
      const ds = dash.data_sources || {};
      const store = ds.telemetry_store || {};
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="database" class="card-icon"></i>Data Provenance &amp; Integrity</h3></div><div class="card-body">`;
      html += `<div class="detail-grid">`;
      html += `<div class="detail-item"><div class="detail-label">Telemetry Store</div><div class="detail-value">${ds.telemetry_store ? 'Attached' : 'N/A'}</div></div>`;
      html += `<div class="detail-item"><div class="detail-label">Resources w/ Metrics</div><div class="detail-value">${AppUtils.nInt(store.resources_with_metrics)}</div></div>`;
      html += `<div class="detail-item"><div class="detail-label">Optimizer Attached</div><div class="detail-value">${ds.optimizer_attached ? 'Yes' : 'No'}</div></div>`;
      html += `<div class="detail-item"><div class="detail-label">Incident Manager</div><div class="detail-value">${ds.incident_manager_attached ? 'Yes' : 'No'}</div></div>`;
      html += `<div class="detail-item"><div class="detail-label">Ground Truth</div><div class="detail-value n-a">${ds.ground_truth_available ? 'Available' : 'N/A'}</div></div>`;
      html += `</div>`;
      html += `<div class="data-source-note">${AppUtils.escapeHtml(ds.ground_truth_note || 'Prediction accuracy against verified failures is unavailable in live operation; see the offline Research & Analytics report.')}</div>`;
      html += `</div></div>`;

      container.innerHTML = html;

      initCharts(dash);
      renderAgents(agents);
      renderRecentIncidents(data.recent_incidents || []);
      renderRecentEvents(data.recent_events || []);
      AppUtils.refreshIcons();

      ITOPS_APP.setStatusBadges(orchStatus, supervisorOk, trackerOk);
    }).catch((e) => {
      console.error('[overview] error', e);
    });
  }

  return { render, destroy: destroyCharts };
})();
