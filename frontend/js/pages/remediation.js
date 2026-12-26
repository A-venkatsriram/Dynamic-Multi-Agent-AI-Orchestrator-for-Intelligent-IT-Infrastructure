/**
 * pages/remediation.js — Remediation Centre page.
 * Live data from /api/remediation. Read-only: no unsafe direct execution controls are exposed.
 */

const PAGE_REMEDIATION = (() => {
  let container = null;
  let chartAction = null;
  let chartOutcome = null;

  function destroyCharts() {
    ITOPS_CHARTS.destroy(chartAction); chartAction = null;
    ITOPS_CHARTS.destroy(chartOutcome); chartOutcome = null;
  }

  function render(arg1, arg2) {
    if (arg1 && arg1.nodeType === 1) container = arg1;
    if (!container) return;

    ITOPS_API.getWithCache('/api/remediation').then((result) => {
      if (!result.ok) {
        if (!container.children.length) {
          container.innerHTML = AppUtils.errorStateHtml(result.error || 'Unable to load remediation data.');
          AppUtils.refreshIcons();
        }
        return;
      }
      const data = result.data || {};
      const summary = data.summary || {};
      const health = data.health || {};
      const policy = data.policy || {};

      let html = '';
      html += `<div class="page-meta">Snapshot (UTC): ${AppUtils.escapeHtml(AppUtils.fmtTs(data.generated_at))} &bull; PostgreSQL: ${data.postgres_connected ? 'Connected' : 'N/A'}</div>`;
      if (data.note) html += `<div class="alert alert-info"><i data-lucide="info" style="width:14px;height:14px;"></i><span>${AppUtils.escapeHtml(data.note)}</span></div>`;

      // KPIs row 1
      html += `<div class="kpi-grid">`;
      html += AppUtils.renderKpiCard('Remediations', AppUtils.nInt(summary.total));
      html += AppUtils.renderKpiCard('Executed', AppUtils.nInt(summary.executed));
      html += AppUtils.renderKpiCard('Successes', AppUtils.nInt(summary.successes));
      html += AppUtils.renderKpiCard('Failures', AppUtils.nInt(summary.failures));
      html += AppUtils.renderKpiCard('Blocked', AppUtils.nInt(summary.blocked));
      html += AppUtils.renderKpiCard('Verified', AppUtils.nInt(summary.verified));
      html += AppUtils.renderKpiCard('Success Rate', AppUtils.nPct(summary.success_rate_percent));
      html += AppUtils.renderKpiCard('Rollback Events', AppUtils.nInt(summary.rollbacks));
      html += AppUtils.renderKpiCard('Rollback Successes', AppUtils.nInt(summary.rollback_successes));
      html += AppUtils.renderKpiCard('Escalations', AppUtils.nInt(health.escalations));
      html += AppUtils.renderKpiCard('Active Remediations', AppUtils.nInt(health.active_remediations));
      html += AppUtils.renderKpiCard('Verified Success Rate', AppUtils.n(health.verified_success_rate, 2));
      html += `</div>`;

      // KPIs row 2 (adaptive policy)
      html += `<div class="kpi-grid">`;
      html += AppUtils.renderKpiCard('Execution Attempts', AppUtils.nInt(health.execution_attempts));
      html += AppUtils.renderKpiCard('Execution Successes', AppUtils.nInt(health.execution_successes));
      html += AppUtils.renderKpiCard('Verifications Performed', AppUtils.nInt(health.verifications_performed));
      html += AppUtils.renderKpiCard('Verification Passed', AppUtils.nInt(health.verification_passed));
      html += AppUtils.renderKpiCard('Verified Outcomes (policy)', AppUtils.nInt(policy.verified_outcomes));
      html += AppUtils.renderKpiCard('Unverified Outcomes', AppUtils.nInt(policy.unverified_outcomes));
      html += AppUtils.renderKpiCard('Total Outcomes', AppUtils.nInt(policy.total_outcomes));
      html += AppUtils.renderKpiCard('Tracked Combinations', AppUtils.nInt(policy.tracked_combinations));
      html += AppUtils.renderKpiCard('Overall Success Rate', AppUtils.n(policy.overall_success_rate, 2));
      html += `</div>`;

      // Approval & safety gates
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="shield" class="card-icon"></i>Approval &amp; Safety Gates</h3></div><div class="card-body">`;
      html += `<div class="grid-2">`;
      html += `<div><div class="section-title" style="margin-top:0;">Allowlisted Actions</div><div style="font-size:0.85rem;color:var(--text-secondary);">${(data.allowlisted_actions || []).map((a) => `<code>${AppUtils.escapeHtml(a)}</code>`).join(' ') || '<span class="n-a">N/A</span>'}</div></div>`;
      html += `<div><div class="section-title" style="margin-top:0;">High-Impact Actions Requiring Approval on Critical Resources</div><div style="font-size:0.85rem;color:var(--text-secondary);">${(data.high_impact_actions || []).map((a) => `<code>${AppUtils.escapeHtml(a)}</code>`).join(' ') || '<span class="n-a">N/A</span>'}</div></div>`;
      html += `</div>`;
      html += `<div class="alert alert-warning" style="margin-top:12px;margin-bottom:0;"><i data-lucide="alert-triangle" style="width:14px;height:14px;"></i><span>High-impact remediation actions on critical resources require approval and are not exposed as direct execution controls. Blocked actions are logged but never affect policy weights.</span></div>`;
      html += `</div></div>`;

      // Adaptive decision policy
      const policySections = [];
      const byAction = policy.by_action || {};
      if (Object.keys(byAction).length) {
        const rows = Object.entries(byAction).map(([action, details]) => {
          const d = details || {};
          return {
            'Action': AppUtils.escapeHtml(action),
            'Verified Success Rate': AppUtils.n(d.verified_success_rate, 2),
            'Overall Success Rate': AppUtils.n(d.success_rate, 2),
          };
        });
        policySections.push('<div id="rem-policy-by-action"></div>');
        policySections.push({ rows });
      }
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="sliders-horizontal" class="card-icon"></i>Adaptive Decision Policy</h3></div><div class="card-body">`;
      html += `<div class="kpi-grid" style="margin-bottom:12px;">`;
      html += AppUtils.renderKpiCard('Verified Outcomes', AppUtils.nInt(policy.verified_outcomes));
      html += AppUtils.renderKpiCard('Unverified Outcomes', AppUtils.nInt(policy.unverified_outcomes));
      html += AppUtils.renderKpiCard('Total Outcomes', AppUtils.nInt(policy.total_outcomes));
      html += AppUtils.renderKpiCard('Verified Success Rate', AppUtils.n(policy.verified_success_rate, 2));
      html += AppUtils.renderKpiCard('Overall Success Rate', AppUtils.n(policy.overall_success_rate, 2));
      html += AppUtils.renderKpiCard('Tracked Combinations', AppUtils.nInt(policy.tracked_combinations));
      html += `</div>`;
      html += `<div style="font-size:0.75rem;color:var(--text-muted);margin-bottom:10px;">Only verified post-remediation outcomes shift policy weights. Blocked actions are logged as unverified and never affect weights. Weights shift success &times;1.2 / failure &times;0.7.</div>`;
      html += policySections.length ? policySections[0] : '';
      const blocked = policy.blocked_actions || {};
      html += `<details style="margin-top:10px;"><summary style="font-size:0.75rem;color:var(--cyan);cursor:pointer;">Blocked Action Contexts</summary><pre style="margin-top:8px;">${Object.keys(blocked).length ? AppUtils.escapeHtml(JSON.stringify(blocked, null, 2)) : 'No actions currently blocked.'}</pre></details>`;
      html += `</div></div>`;

      // Charts
      html += `<div class="grid-2">`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="bar-chart-3" class="card-icon"></i>Remediations by Action</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="rem-chart-action"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="pie-chart" class="card-icon"></i>Remediation Outcomes</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="rem-chart-outcome"></div></div></div>`;
      html += `</div>`;

      // Tables
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="list" class="card-icon"></i>Recent Remediations</h3></div><div class="card-body"><div id="rem-table-wrap"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="rotate-ccw" class="card-icon"></i>Rollback Events</h3></div><div class="card-body"><div id="rem-table-rollback"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="refresh-cw" class="card-icon"></i>Recent Remediation Event Stream</h3></div><div class="card-body"><div id="rem-table-events"></div></div></div>`;

      container.innerHTML = html;

      if (policySections.length > 1 && policySections[1] && policySections[1].rows) {
        AppUtils.buildTable('rem-policy-by-action', policySections[1].rows, 'No per-action policy data.');
      }

      renderCharts(summary);
      renderRemediationsTable(data.recent_remediations || []);
      renderRollbacks(data.rollback_events || []);
      renderEvents(data.recent_events || []);
      AppUtils.refreshIcons();
    }).catch((e) => console.error('[remediation] error', e));
  }

  function renderCharts(summary) {
    ITOPS_CHARTS.destroy(chartAction); chartAction = null;
    ITOPS_CHARTS.destroy(chartOutcome); chartOutcome = null;

    const byAction = summary.by_action || {};
    if (!Object.keys(byAction).length) {
      ITOPS_CHARTS.showEmpty('rem-chart-action', 'No action data.');
    } else {
      chartAction = ITOPS_CHARTS.mount('rem-chart-action', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels: Object.keys(byAction).map((k) => AppUtils.toTitleCase(k)),
        datasets: [{ label: 'Remediations', data: Object.values(byAction), backgroundColor: '#3B82F6', borderRadius: 6, maxBarThickness: 46 }],
      }, { plugins: { legend: { display: false } }, scales: { y: { beginAtZero: true, ticks: { precision: 0 } } } }));
    }

    const labels = ['Successes', 'Failures', 'Blocked', 'Verified'];
    const values = [Number(summary.successes) || 0, Number(summary.failures) || 0, Number(summary.blocked) || 0, Number(summary.verified) || 0];
    if (!values.some((v) => v > 0)) {
      ITOPS_CHARTS.showEmpty('rem-chart-outcome', 'No outcome data.');
    } else {
      chartOutcome = ITOPS_CHARTS.mount('rem-chart-outcome', (ctx) => ITOPS_CHARTS.register(ctx, 'doughnut', {
        labels,
        datasets: [{ data: values, backgroundColor: ['#22C55E', '#EF4444', '#F59E0B', '#06B6D4'], borderWidth: 0, hoverOffset: 10 }],
      }, { cutout: '68%', plugins: { legend: { position: 'bottom' } } }));
    }
  }

  function renderRemediationsTable(remediations) {
    const rows = remediations.map((r) => {
      const ver = r.verification || {};
      return {
        'Timestamp (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(r.timestamp)),
        'Incident': AppUtils.escapeHtml(AppUtils.shortId(r.incident_id)),
        'Resource': AppUtils.escapeHtml(r.resource_id || 'N/A'),
        'Action': AppUtils.escapeHtml(r.action || 'N/A'),
        'Success': r.success ? 'Yes' : 'No',
        'Blocked': r.blocked ? 'Yes' : 'No',
        'Execution OK': r.execution_ok ? 'Yes' : 'No',
        'Verified': ver.verified ? 'Yes' : 'No',
        'Improved': ver.improved ? 'Yes' : 'No',
        'Verification Reason': AppUtils.escapeHtml(ver.reason || '—'),
        'Duration (s)': AppUtils.n(r.duration_seconds, 2),
        'Failure Type': AppUtils.escapeHtml(r.failure_type || 'N/A'),
        'Message': AppUtils.escapeHtml(r.message || '—'),
      };
    });
    AppUtils.buildTable('rem-table-wrap', rows, 'No remediations have been attempted yet.');
  }

  function renderRollbacks(rollbacks) {
    const rows = rollbacks.map((r) => ({
      'Timestamp (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(r.timestamp)),
      'Incident': AppUtils.escapeHtml(AppUtils.shortId(r.incident_id)),
      'Resource': AppUtils.escapeHtml(r.resource_id || 'N/A'),
      'Action': AppUtils.escapeHtml(r.action || 'N/A'),
      'Rollback Action': AppUtils.escapeHtml(r.rollback_action || '—'),
      'Success': r.success ? 'Yes' : 'No',
      'Message': AppUtils.escapeHtml(r.message || '—'),
    }));
    AppUtils.buildTable('rem-table-rollback', rows, 'No rollback events recorded.');
  }

  function renderEvents(events) {
    const rows = events.slice(0, 50).map((e) => {
      const payloadStr = JSON.stringify(e.payload || {});
      return {
        'Timestamp (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(e.timestamp)),
        'Type': AppUtils.escapeHtml(e.type || 'N/A'),
        'Source': AppUtils.escapeHtml(e.source || 'N/A'),
        'Payload': AppUtils.escapeHtml(payloadStr.length > 120 ? payloadStr.slice(0, 120) + '…' : payloadStr),
      };
    });
    AppUtils.buildTable('rem-table-events', rows, 'No remediation events recorded.');
  }

  return { render, destroy: destroyCharts };
})();
