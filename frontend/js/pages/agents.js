/**
 * pages/agents.js — Agent Control Centre page.
 * Live data from /api/agents.
 */

const PAGE_AGENTS = (() => {
  let container = null;
  let chartComm = null;
  let chartVolume = null;

  function destroyCharts() {
    ITOPS_CHARTS.destroy(chartComm); chartComm = null;
    ITOPS_CHARTS.destroy(chartVolume); chartVolume = null;
  }

  function render(arg1, arg2) {
    if (arg1 && arg1.nodeType === 1) container = arg1;
    if (!container) return;

    ITOPS_API.getWithCache('/api/agents').then((result) => {
      if (!result.ok) {
        if (!container.children.length) {
          container.innerHTML = AppUtils.errorStateHtml(result.error || 'Unable to load agent data.');
          AppUtils.refreshIcons();
        }
        return;
      }
      const data = result.data || {};
      const agents = data.agents || [];
      const counts = data.status_counts || {};
      const eventBus = data.event_bus || {};
      const orchestrator = data.orchestrator || 'stopped';
      const supervisorRunning = Boolean(data.supervisor_running);

      let html = '';
      html += `<div class="page-meta">Snapshot (UTC): ${AppUtils.escapeHtml(AppUtils.fmtTs(data.generated_at))} &bull; Orchestrator: ${AppUtils.escapeHtml(AppUtils.toTitleCase(orchestrator))} &bull; Supervisor: ${supervisorRunning ? 'Running' : 'Stopped'}</div>`;

      // KPIs
      html += `<div class="kpi-grid">`;
      html += AppUtils.renderKpiCard('Agents', AppUtils.nInt(agents.length));
      html += AppUtils.renderKpiCard('Healthy', AppUtils.nInt(counts.healthy ?? 0));
      html += AppUtils.renderKpiCard('Degraded', AppUtils.nInt(counts.degraded ?? 0));
      html += AppUtils.renderKpiCard('Unhealthy', AppUtils.nInt(counts.unhealthy ?? 0));
      html += AppUtils.renderKpiCard('Stopped', AppUtils.nInt(counts.stopped ?? 0));
      html += AppUtils.renderKpiCard('Restarting', AppUtils.nInt(counts.restarting ?? 0));
      html += AppUtils.renderKpiCard('Supervisor', supervisorRunning ? 'Running' : 'Stopped', supervisorRunning ? 'Auto-recovery active' : 'No auto-recovery');
      html += AppUtils.renderKpiCard('Event History', AppUtils.nInt(eventBus.history_size));
      html += AppUtils.renderKpiCard('Bus Subscribers', AppUtils.nInt(eventBus.subscriber_count));
      html += AppUtils.renderKpiCard('Pending Tasks', AppUtils.nInt(eventBus.pending_tasks));
      html += `</div>`;

      // Agent fleet table
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="cpu" class="card-icon"></i>Agent Fleet Status</h3></div><div class="card-body"><div id="agents-table-wrap"></div></div></div>`;

      // Charts
      html += `<div class="grid-2">`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="share-2" class="card-icon"></i>Event Bus Throughput by Type</h3></div><div class="card-body"><div class="chart-box chart-box-lg" id="agents-chart-comm"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="activity" class="card-icon"></i>Agent Event Volume</h3></div><div class="card-body"><div class="chart-box chart-box-lg" id="agents-chart-volume"></div></div></div>`;
      html += `</div>`;

      // Agent detail
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="settings" class="card-icon"></i>Agent Detail</h3></div><div class="card-body"><div id="agents-detail"></div></div></div>`;

      container.innerHTML = html;

      renderTable(agents);
      renderCharts(eventBus, agents);
      renderDetails(agents);
      AppUtils.refreshIcons();
    }).catch((e) => console.error('[agents] error', e));
  }

  function renderTable(agents) {
    const rows = agents.map((a) => ({
      'Name': AppUtils.escapeHtml(a.name || 'N/A'),
      'Agent ID': AppUtils.escapeHtml(AppUtils.shortId(a.agent_id)),
      'Status': AppUtils.chipHtml(a.status || 'unknown', 'status'),
      'Healthy': a.healthy ? 'Yes' : 'No',
      'Running': a.running ? 'Yes' : 'No',
      'Circuit': AppUtils.escapeHtml(a.circuit_state || 'N/A'),
      'Circuit Failures': AppUtils.nInt(a.circuit_failures),
      'Consecutive Failures': AppUtils.nInt(a.consecutive_failures),
      'Restarts': AppUtils.nInt(a.restart_count),
      'Restart In Progress': a.restart_in_progress ? 'Yes' : 'No',
      'Events Published': AppUtils.nInt(a.events_published),
      'Events Received': AppUtils.nInt(a.events_received),
      'Secs Since Last Success': AppUtils.n(a.seconds_since_last_success, 2),
      'Last Successful Tick (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(a.last_successful_tick)),
      'Subscriptions': AppUtils.nInt(a.subscriptions),
      'Last Error': AppUtils.escapeHtml(a.last_error || '—'),
    }));
    AppUtils.buildTable('agents-table-wrap', rows, 'No agents reported.');
  }

  function renderCharts(eventBus, agents) {
    ITOPS_CHARTS.destroy(chartComm); chartComm = null;
    ITOPS_CHARTS.destroy(chartVolume); chartVolume = null;

    // Event bus throughput by event type
    const counts = eventBus.event_counts || {};
    if (Object.keys(counts).length) {
      const ordered = Object.entries(counts).sort((a, b) => Number(b[1]) - Number(a[1]));
      const labels = ordered.map(([k]) => AppUtils.toTitleCase(k));
      const values = ordered.map(([, v]) => Number(v) || 0);
      const palette = ['#3B82F6', '#06B6D4', '#22C55E', '#F59E0B', '#EF4444', '#8B5CF6', '#EC4899', '#14B8A6', '#EAB308', '#6366F1'];
      chartComm = ITOPS_CHARTS.mount('agents-chart-comm', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels,
        datasets: [{
          label: 'Events',
          data: values,
          backgroundColor: labels.map((_, i) => palette[i % palette.length]),
          borderRadius: 5,
        }],
      }, {
        indexAxis: 'y',
        plugins: { legend: { display: false } },
        scales: {
          x: { beginAtZero: true, ticks: { precision: 0 } },
          y: { ticks: { autoSkip: false } },
        },
      }));
      if (!chartComm) ITOPS_CHARTS.showEmpty('agents-chart-comm', 'Event bus chart unavailable.');
    } else {
      ITOPS_CHARTS.showEmpty('agents-chart-comm', 'No events have been published yet.');
    }

    // Agent event volume
    if (agents.length) {
      const names = agents.map((a) => a.name || AppUtils.shortId(a.agent_id));
      const published = agents.map((a) => Number(a.events_published) || 0);
      const received = agents.map((a) => Number(a.events_received) || 0);
      chartVolume = ITOPS_CHARTS.mount('agents-chart-volume', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels: names,
        datasets: [
          { label: 'Published', data: published, backgroundColor: '#06B6D4', borderRadius: 5, maxBarThickness: 42 },
          { label: 'Received', data: received, backgroundColor: '#3B82F6', borderRadius: 5, maxBarThickness: 42 },
        ],
      }, {
        plugins: { legend: { position: 'top', align: 'end' } },
        scales: {
          x: { ticks: { maxRotation: 20, minRotation: 0, autoSkip: true } },
          y: { beginAtZero: true, ticks: { precision: 0 } },
        },
      }));
      if (!chartVolume) ITOPS_CHARTS.showEmpty('agents-chart-volume', 'Agent event volume chart unavailable.');
    } else {
      ITOPS_CHARTS.showEmpty('agents-chart-volume', 'No agents reported.');
    }
  }

  function renderDetails(agents) {
    const wrap = document.getElementById('agents-detail');
    if (!wrap) return;
    wrap.innerHTML = '';
    if (!agents.length) {
      wrap.innerHTML = '<div class="table-empty">No agent detail available.</div>';
      return;
    }

    agents.forEach((agent) => {
      const remaining = {};
      const baseKeys = new Set(['agent_id', 'name', 'status', 'healthy', 'running', 'circuit_state', 'circuit_failures', 'consecutive_failures', 'restart_count', 'restart_in_progress', 'events_published', 'events_received', 'seconds_since_last_success', 'last_successful_tick', 'started_at', 'last_error', 'subscriptions', 'health_history']);
      Object.keys(agent).forEach((k) => {
        if (baseKeys.has(k)) return;
        const v = agent[k];
        if (v === null || v === undefined || v === '') return;
        if (Array.isArray(v) && v.length === 0) return;
        if (typeof v === 'object' && !Array.isArray(v) && Object.keys(v).length === 0) return;
        remaining[k] = v;
      });

      const hist = agent.health_history || [];
      let histHtml = '';
      if (hist.length) {
        histHtml = `<div style="margin-top:10px;"><div class="section-title" style="margin:0 0 4px 0;">Recent Health Transitions</div><table class="mini-table"><thead><tr><th>Timestamp (UTC)</th><th>Status</th><th>Reason</th></tr></thead><tbody>`;
        hist.slice(-5).forEach((h) => {
          histHtml += `<tr><td>${AppUtils.escapeHtml(AppUtils.fmtTs(h.timestamp))}</td><td>${AppUtils.chipHtml(h.status || 'unknown', 'status')}</td><td>${AppUtils.escapeHtml(h.reason || '')}</td></tr>`;
        });
        histHtml += `</tbody></table></div>`;
      } else {
        histHtml = `<div style="margin-top:10px;color:var(--text-muted);font-size:0.8rem;">No health transitions recorded.</div>`;
      }

      const el = document.createElement('div');
      el.className = 'agent-detail-card';
      el.innerHTML = `
        <div class="agent-detail-head">
          ${AppUtils.chipHtml(agent.status || 'unknown', 'status')}
          <span class="agent-detail-name">${AppUtils.escapeHtml(agent.name || 'N/A')}</span>
          <span class="agent-detail-id">${AppUtils.escapeHtml(agent.agent_id || 'N/A')}</span>
        </div>
        <div class="agent-detail-fields">
          <div><div class="field-label">Status</div><div class="field-value">${AppUtils.escapeHtml(AppUtils.toTitleCase(agent.status || 'unknown'))}</div></div>
          <div><div class="field-label">Healthy</div><div class="field-value">${agent.healthy ? 'Yes' : 'No'}</div></div>
          <div><div class="field-label">Running</div><div class="field-value">${agent.running ? 'Yes' : 'No'}</div></div>
          <div><div class="field-label">Circuit</div><div class="field-value">${AppUtils.escapeHtml(agent.circuit_state || 'N/A')}</div></div>
          <div><div class="field-label">Circuit Failures</div><div class="field-value">${AppUtils.nInt(agent.circuit_failures)}</div></div>
          <div><div class="field-label">Consecutive Failures</div><div class="field-value">${AppUtils.nInt(agent.consecutive_failures)}</div></div>
          <div><div class="field-label">Restarts</div><div class="field-value">${AppUtils.nInt(agent.restart_count)}</div></div>
          <div><div class="field-label">Events Published</div><div class="field-value">${AppUtils.nInt(agent.events_published)}</div></div>
          <div><div class="field-label">Events Received</div><div class="field-value">${AppUtils.nInt(agent.events_received)}</div></div>
          <div><div class="field-label">Secs Since Last Success</div><div class="field-value">${AppUtils.n(agent.seconds_since_last_success, 2)}</div></div>
          <div><div class="field-label">Last Success (UTC)</div><div class="field-value">${AppUtils.escapeHtml(AppUtils.fmtTs(agent.last_successful_tick))}</div></div>
          <div><div class="field-label">Subscriptions</div><div class="field-value">${AppUtils.nInt(agent.subscriptions)}</div></div>
        </div>
        ${agent.last_error ? `<div style="margin-top:8px;padding:8px 10px;background:rgba(239,68,68,0.10);border:1px solid rgba(239,68,68,0.30);border-radius:6px;font-size:0.8rem;color:var(--text-primary);"><strong style="color:var(--critical);">Last error:</strong> ${AppUtils.escapeHtml(agent.last_error)}</div>` : ''}
        ${Object.keys(remaining).length ? `<details style="margin-top:8px;font-size:0.8rem;"><summary style="color:var(--cyan);cursor:pointer;">Agent-specific fields</summary><pre style="margin-top:6px;">${AppUtils.escapeHtml(JSON.stringify(remaining, null, 2))}</pre></details>` : ''}
        ${histHtml}
      `;
      wrap.appendChild(el);
    });
  }

  return { render, destroy: destroyCharts };
})();
