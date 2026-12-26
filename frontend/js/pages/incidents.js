/**
 * pages/incidents.js — Incident Management page.
 * Live data from /api/incidents. Read-only inspection; no execution controls.
 */

const PAGE_INCIDENTS = (() => {
  let container = null;
  let chartSev = null;
  let chartState = null;
  let incidents = [];

  function destroyCharts() {
    ITOPS_CHARTS.destroy(chartSev); chartSev = null;
    ITOPS_CHARTS.destroy(chartState); chartState = null;
  }

  function render(arg1, arg2) {
    if (arg1 && arg1.nodeType === 1) container = arg1;
    if (!container) return;

    ITOPS_API.getWithCache('/api/incidents').then((result) => {
      if (!result.ok) {
        if (!container.children.length) {
          container.innerHTML = AppUtils.errorStateHtml(result.error || 'Unable to load incident data.');
          AppUtils.refreshIcons();
        }
        return;
      }
      const data = result.data || {};
      incidents = data.incidents || [];
      const summary = data.summary || {};
      const sla = data.sla || {};

      let html = '';
      html += `<div class="page-meta">Snapshot (UTC): ${AppUtils.escapeHtml(AppUtils.fmtTs(data.generated_at))}</div>`;

      // KPIs
      html += `<div class="kpi-grid">`;
      html += AppUtils.renderKpiCard('Total Incidents', AppUtils.nInt(summary.total_incidents));
      html += AppUtils.renderKpiCard('Open', AppUtils.nInt(summary.open));
      html += AppUtils.renderKpiCard('Investigating', AppUtils.nInt(summary.investigating));
      html += AppUtils.renderKpiCard('In Progress', AppUtils.nInt(summary.in_progress));
      html += AppUtils.renderKpiCard('Resolved', AppUtils.nInt(summary.resolved));
      html += AppUtils.renderKpiCard('Failed', AppUtils.nInt(summary.failed));
      html += AppUtils.renderKpiCard('Escalated', AppUtils.nInt(summary.escalated));
      html += AppUtils.renderKpiCard('Blocked', AppUtils.nInt(summary.blocked));
      html += AppUtils.renderKpiCard('MTTR', AppUtils.n(sla.mean_time_to_resolve_seconds, 2, ' s'), 'mean time to resolve');
      html += AppUtils.renderKpiCard('SLA Target', AppUtils.n(sla.sla_target_seconds, 2, ' s'));
      html += AppUtils.renderKpiCard('SLA Adherence', AppUtils.nPct(sla.sla_adherence_percent));
      html += AppUtils.renderKpiCard('Resolved Samples', AppUtils.nInt(sla.resolved_sample_size));
      html += AppUtils.renderKpiCard('Within SLA', AppUtils.nInt(sla.resolved_within_sla));
      html += `</div>`;

      const severities = [...new Set(incidents.map((i) => i.severity || 'unknown'))].sort();
      const states = [...new Set(incidents.map((i) => i.lifecycle_state || 'unknown'))].sort();

      // Filters
      html += `<div class="controls-bar">`;
      html += `<div class="control-group"><label for="inc-sev-filter">Severity</label><select id="inc-sev-filter" multiple>${severities.map((s) => `<option value="${AppUtils.escapeHtml(s)}">${AppUtils.escapeHtml(s)}</option>`).join('')}</select></div>`;
      html += `<div class="control-group"><label for="inc-state-filter">Lifecycle State</label><select id="inc-state-filter" multiple>${states.map((s) => `<option value="${AppUtils.escapeHtml(s)}">${AppUtils.escapeHtml(s)}</option>`).join('')}</select></div>`;
      html += `<div class="control-group" style="flex:1;"><label for="inc-search">Search resource, title, category</label><input type="search" id="inc-search" placeholder="e.g. network_congestion, failover" /></div>`;
      html += `</div>`;

      // Charts
      html += `<div class="grid-2">`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="alert-triangle" class="card-icon"></i>Incidents by Severity</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="inc-chart-sev"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="git-branch" class="card-icon"></i>Incidents by State</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="inc-chart-state"></div></div></div>`;
      html += `</div>`;

      // Table
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="list" class="card-icon"></i>Incidents</h3><div class="card-actions"><span class="section-note" id="inc-count" style="margin:0;"></span></div></div><div class="card-body"><div id="inc-table-wrap"></div></div></div>`;

      // Inspector
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="search" class="card-icon"></i>Incident Inspector</h3><div class="card-actions"><select id="inc-select" aria-label="Select incident to inspect"></select></div></div><div class="card-body" id="inc-inspector">Select an incident to view details, root-cause hypothesis, timeline and remediation history.</div></div>`;

      container.innerHTML = html;

      // Populate select
      const select = document.getElementById('inc-select');
      if (select) {
        if (incidents.length) {
          select.innerHTML = incidents.map((i) => `<option value="${AppUtils.escapeHtml(i.id)}">${AppUtils.escapeHtml(AppUtils.shortId(i.id))} · ${AppUtils.escapeHtml(AppUtils.toTitleCase(i.severity || 'unknown'))} · ${AppUtils.escapeHtml(AppUtils.toTitleCase(i.lifecycle_state || 'unknown'))} · ${AppUtils.escapeHtml(i.title || '')}</option>`).join('');
          select.addEventListener('change', () => renderInspector(select.value));
        } else {
          select.innerHTML = '<option value="">No incidents</option>';
          select.disabled = true;
        }
      }

      const sevSel = document.getElementById('inc-sev-filter');
      const stateSel = document.getElementById('inc-state-filter');
      const searchIn = document.getElementById('inc-search');
      const apply = () => {
        const f = filtered();
        renderTable();
        renderCharts(f.summarySev, f.summaryState);
      };
      if (sevSel) {
        sevSel.querySelectorAll('option').forEach((o) => { o.selected = true; });
        sevSel.addEventListener('change', apply);
      }
      if (stateSel) {
        stateSel.querySelectorAll('option').forEach((o) => { o.selected = true; });
        stateSel.addEventListener('change', apply);
      }
      if (searchIn) searchIn.addEventListener('input', apply);

      const f = filtered();
      renderCharts(f.summarySev, f.summaryState);
      renderTable();
      if (incidents.length) renderInspector(incidents[0].id);
      AppUtils.refreshIcons();
    }).catch((e) => console.error('[incidents] error', e));
  }

  function filtered() {
    const sevSel = document.getElementById('inc-sev-filter');
    const stateSel = document.getElementById('inc-state-filter');
    const searchIn = document.getElementById('inc-search');
    const selSev = sevSel ? Array.from(sevSel.selectedOptions).map((o) => o.value) : [];
    const selState = stateSel ? Array.from(stateSel.selectedOptions).map((o) => o.value) : [];
    const search = (searchIn ? searchIn.value : '').trim().toLowerCase();

    const list = incidents.filter((i) => {
      if (selSev.length && !selSev.includes(i.severity || 'unknown')) return false;
      if (selState.length && !selState.includes(i.lifecycle_state || 'unknown')) return false;
      if (search) {
        const hay = `${i.resource_id || ''} ${i.title || ''} ${i.failure_category || ''} ${i.description || ''}`.toLowerCase();
        if (!hay.includes(search)) return false;
      }
      return true;
    });
    const summarySev = {};
    const summaryState = {};
    list.forEach((i) => {
      const s = i.severity || 'unknown';
      const st = i.lifecycle_state || 'unknown';
      summarySev[s] = (summarySev[s] || 0) + 1;
      summaryState[st] = (summaryState[st] || 0) + 1;
    });
    return { list, summarySev, summaryState };
  }

  function renderCharts(sevCounts, stateCounts) {
    ITOPS_CHARTS.destroy(chartSev); chartSev = null;
    ITOPS_CHARTS.destroy(chartState); chartState = null;

    if (!Object.keys(sevCounts).length) {
      ITOPS_CHARTS.showEmpty('inc-chart-sev', 'No severity data.');
    } else {
      const sevKeys = Object.keys(sevCounts);
      chartSev = ITOPS_CHARTS.mount('inc-chart-sev', (ctx) => ITOPS_CHARTS.register(ctx, 'doughnut', {
        labels: sevKeys,
        datasets: [{
          data: sevKeys.map((k) => sevCounts[k]),
          backgroundColor: ['#EF4444', '#F59E0B', '#F59E0B', '#06B6D4', '#3B82F6'],
          borderWidth: 0,
          hoverOffset: 10,
        }],
      }, { cutout: '68%', plugins: { legend: { position: 'bottom' } } }));
    }

    if (!Object.keys(stateCounts).length) {
      ITOPS_CHARTS.showEmpty('inc-chart-state', 'No state data.');
    } else {
      chartState = ITOPS_CHARTS.mount('inc-chart-state', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels: Object.keys(stateCounts).map((k) => AppUtils.toTitleCase(k)),
        datasets: [{ label: 'Incidents', data: Object.values(stateCounts), backgroundColor: '#3B82F6', borderRadius: 6, maxBarThickness: 46 }],
      }, { plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } }));
    }
  }

  function renderTable() {
    const { list } = filtered();
    const countEl = document.getElementById('inc-count');
    if (countEl) countEl.textContent = `${list.length} of ${incidents.length} incidents`;

    const rows = list.map((i) => ({
      'ID': AppUtils.escapeHtml(AppUtils.shortId(i.id)),
      'Severity': AppUtils.chipHtml(i.severity, 'severity'),
      'State': AppUtils.chipHtml(i.lifecycle_state, 'status'),
      'Resource': AppUtils.escapeHtml(i.resource_id || 'N/A'),
      'Failure Category': AppUtils.escapeHtml(i.failure_category || 'N/A'),
      'Title': AppUtils.escapeHtml(i.title || 'N/A'),
      'Action': AppUtils.escapeHtml(i.remediation_action || '—'),
      'Escalation': AppUtils.nInt(i.escalation_level),
      'Approval Required': i.requires_approval ? 'Yes' : 'No',
      'Created (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(i.created_at || i.timestamp)),
      'Resolved (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(i.resolved_at)),
      'MTTR (s)': AppUtils.n(i.mttr_seconds, 2),
    }));

    AppUtils.buildTable('inc-table-wrap', rows, 'No incidents match the current filters.', {
      onRowClick: (_row, idx) => {
        const inc = list[idx];
        if (!inc) return;
        const sel = document.getElementById('inc-select');
        if (sel) sel.value = inc.id;
        renderInspector(inc.id);
      },
    });
  }

  function renderInspector(incidentId) {
    const inc = incidents.find((i) => i.id === incidentId) || incidents[0];
    if (!inc) return;
    const wrap = document.getElementById('inc-inspector');
    if (!wrap) return;

    const rca = inc.root_cause;
    let rcaHtml = '';
    if (rca) {
      rcaHtml = `
        <div style="margin-bottom:14px;">
          <div class="section-title">Root-Cause Hypothesis</div>
          <div style="background:var(--bg-elevated);border:1px solid var(--border);border-radius:8px;padding:10px 14px;">
            <div style="font-weight:700;color:var(--text-primary);margin-bottom:4px;">${AppUtils.escapeHtml(rca.hypothesis || 'N/A')}</div>
            <div style="font-size:0.8rem;color:var(--text-secondary);margin-bottom:4px;">Confidence: ${AppUtils.n(rca.confidence, 2)} &bull; ${rca.is_confirmed ? 'Confirmed' : 'Unconfirmed hypothesis'}</div>
            ${rca.supporting_evidence && rca.supporting_evidence.length ? `<div style="font-size:0.8rem;color:var(--text-secondary);margin-top:6px;"><strong>Evidence:</strong> ${rca.supporting_evidence.map((e) => AppUtils.escapeHtml(e)).join(', ')}</div>` : ''}
          </div>
        </div>`;
    }

    const timeline = (inc.timeline || []).map((ev) => {
      const cls = (ev.state || '').toLowerCase();
      return `<div class="timeline-item ${AppUtils.escapeHtml(cls)}">
        <span class="timeline-time">${AppUtils.escapeHtml(AppUtils.fmtTs(ev.timestamp))}</span>
        <span class="timeline-text">${AppUtils.escapeHtml(ev.description || '')}</span>
        ${ev.actor ? `<span class="timeline-actor">${AppUtils.escapeHtml(ev.actor)}</span>` : ''}
      </div>`;
    }).join('') || '<div style="color:var(--text-muted);font-size:0.8rem;">No timeline events recorded.</div>';

    wrap.innerHTML = `
      <div class="inspector-head">
        ${AppUtils.chipHtml(inc.severity, 'severity')} ${AppUtils.chipHtml(inc.lifecycle_state, 'status')}
        <span class="inspector-id">ID: ${AppUtils.escapeHtml(inc.id)}</span>
      </div>
      <div class="detail-grid">
        <div class="detail-item"><div class="detail-label">Resource</div><div class="detail-value">${AppUtils.escapeHtml(inc.resource_id || 'N/A')}</div></div>
        <div class="detail-item"><div class="detail-label">Resource Type</div><div class="detail-value">${AppUtils.escapeHtml(inc.resource_type || 'N/A')}</div></div>
        <div class="detail-item"><div class="detail-label">Failure Category</div><div class="detail-value">${AppUtils.escapeHtml(inc.failure_category || 'N/A')}</div></div>
        <div class="detail-item"><div class="detail-label">Remediation Action</div><div class="detail-value">${AppUtils.escapeHtml(inc.remediation_action || '—')}</div></div>
        <div class="detail-item"><div class="detail-label">Escalation Level</div><div class="detail-value">${AppUtils.nInt(inc.escalation_level)} / ${AppUtils.nInt(inc.max_escalation_level)}</div></div>
        <div class="detail-item"><div class="detail-label">MTTR (s)</div><div class="detail-value">${AppUtils.n(inc.mttr_seconds, 2)}</div></div>
        <div class="detail-item"><div class="detail-label">Correlation ID</div><div class="detail-value n-a">${AppUtils.escapeHtml(inc.correlation_id || 'N/A')}</div></div>
        <div class="detail-item"><div class="detail-label">Prediction ID</div><div class="detail-value n-a">${AppUtils.escapeHtml(inc.prediction_id || 'N/A')}</div></div>
      </div>
      <div style="margin-top:12px;"><div style="font-weight:700;color:var(--text-primary);margin-bottom:4px;">Title</div><div style="color:var(--text-secondary);font-size:0.9rem;">${AppUtils.escapeHtml(inc.title || 'N/A')}</div></div>
      <div style="margin-top:8px;"><div style="font-weight:700;color:var(--text-primary);margin-bottom:4px;">Description</div><div style="color:var(--text-secondary);font-size:0.9rem;">${AppUtils.escapeHtml(inc.description || 'N/A')}</div></div>
      <div style="margin-top:10px;color:var(--text-muted);font-size:0.8rem;">Created: ${AppUtils.escapeHtml(AppUtils.fmtTs(inc.created_at || inc.timestamp))} &bull; Resolved: ${AppUtils.escapeHtml(AppUtils.fmtTs(inc.resolved_at))} &bull; Requires approval: ${inc.requires_approval ? 'Yes' : 'No'}</div>
      ${inc.blocked_reason ? `<div class="alert alert-warning" style="margin-top:10px;"><i data-lucide="alert-triangle" style="width:14px;height:14px;"></i><span>Blocked reason: ${AppUtils.escapeHtml(inc.blocked_reason)}</span></div>` : ''}
      ${rcaHtml}
      <div style="margin-top:14px;">
        <div class="section-title">Timeline</div>
        <div class="timeline-wrap">${timeline}</div>
      </div>
      <div style="margin-top:14px;">
        <div class="section-title">Tags &amp; Identifiers</div>
        <pre>${AppUtils.escapeHtml(JSON.stringify({ id: inc.id, correlation_id: inc.correlation_id, prediction_id: inc.prediction_id, tags: inc.tags || {} }, null, 2))}</pre>
      </div>
    `;
    AppUtils.refreshIcons();
  }

  return { render, destroy: destroyCharts };
})();
