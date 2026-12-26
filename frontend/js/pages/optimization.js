/**
 * pages/optimization.js — Resource Optimization page.
 * Live data from /api/optimization. Distinguishes estimated (unverified) savings
 * from verified measured savings. Read-only; no unsafe execution controls.
 */

const PAGE_OPTIMIZATION = (() => {
  let container = null;
  let chartDecision = null;
  let recommendations = [];
  let selectedDecisions = null; // null = all

  function destroyCharts() {
    ITOPS_CHARTS.destroy(chartDecision); chartDecision = null;
  }

  function render(arg1, arg2) {
    if (arg1 && arg1.nodeType === 1) container = arg1;
    if (!container) return;

    ITOPS_API.getWithCache('/api/optimization').then((result) => {
      if (!result.ok) {
        if (!container.children.length) {
          container.innerHTML = AppUtils.errorStateHtml(result.error || 'Unable to load optimization data.');
          AppUtils.refreshIcons();
        }
        return;
      }
      const data = result.data || {};
      const summary = data.summary || {};
      const telemetry = data.telemetry || {};
      recommendations = data.recommendations || [];

      const measuredCount = recommendations.filter((r) => r.savings_measured).length;
      const byDecision = summary.by_decision || {};

      let html = '';
      html += `<div class="page-meta">Snapshot (UTC): ${AppUtils.escapeHtml(AppUtils.fmtTs(data.generated_at))}</div>`;
      if (data.savings_note) html += `<div class="alert alert-warning"><i data-lucide="alert-triangle" style="width:14px;height:14px;"></i><span>${AppUtils.escapeHtml(data.savings_note)}</span></div>`;

      // KPIs
      html += `<div class="kpi-grid">`;
      html += AppUtils.renderKpiCard('Recommendations', AppUtils.nInt(summary.total_recommendations));
      html += AppUtils.renderKpiCard('Tracked Resources', AppUtils.nInt(summary.tracked_resources));
      html += AppUtils.renderKpiCard('Telemetry Samples', AppUtils.nInt(telemetry.sample_count));
      html += AppUtils.renderKpiCard('Measured Recommendations', AppUtils.nInt(measuredCount), 'with verified post-measurement');
      html += AppUtils.renderKpiCard('Measured Savings', AppUtils.nPct(summary.measured_savings_percent), 'verified after post-measurement');
      html += AppUtils.renderKpiCard('Estimated Unverified Savings', AppUtils.nPct(summary.estimated_unverified_savings_percent), 'not measured savings');
      html += `</div>`;

      // Chart
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="bar-chart-3" class="card-icon"></i>Recommendations by Decision</h3></div><div class="card-body"><div class="chart-box chart-box-lg" id="opt-chart-decision"></div></div></div>`;

      if (!recommendations.length) {
        html += `<div class="card"><div class="card-header"><h3><i data-lucide="list" class="card-icon"></i>Optimization Recommendations</h3></div><div class="card-body"><div class="table-empty">No optimization recommendations have been generated yet.</div></div></div>`;
      } else {
        const decisions = [...new Set(recommendations.map((r) => r.decision || 'unknown'))].sort();
        html += `<div class="card"><div class="card-header"><h3><i data-lucide="list" class="card-icon"></i>Optimization Recommendations</h3><div class="card-actions"><span class="section-note" id="opt-count" style="margin:0;"></span></div></div>`;
        html += `<div class="card-body" style="padding-bottom:0;"><div class="controls-bar" style="margin-bottom:14px;"><div class="control-group"><label for="opt-decision-filter">Filter by decision</label><select id="opt-decision-filter" multiple>${decisions.map((d) => `<option value="${AppUtils.escapeHtml(d)}">${AppUtils.escapeHtml(AppUtils.toTitleCase(d))}</option>`).join('')}</select></div></div></div>`;
        html += `<div class="card-body"><div id="opt-table-wrap"></div></div></div>`;

        // Inspector
        html += `<div class="card"><div class="card-header"><h3><i data-lucide="search" class="card-icon"></i>Recommendation Inspector</h3><div class="card-actions"><select id="opt-select" aria-label="Select recommendation to inspect"></select></div></div><div class="card-body" id="opt-inspector">Select a recommendation to view full details.</div></div>`;
      }

      container.innerHTML = html;

      renderChartDecision(byDecision);

      if (recommendations.length) {
        const filterSel = document.getElementById('opt-decision-filter');
        if (filterSel) {
          filterSel.querySelectorAll('option').forEach((o) => { o.selected = true; });
          filterSel.addEventListener('change', () => {
            const vals = Array.from(filterSel.selectedOptions).map((o) => o.value);
            selectedDecisions = vals.length ? vals : null;
            const filtered = filteredRecommendations();
            renderRecommendationsTable(filtered);
            const sel = document.getElementById('opt-select');
            if (sel && filtered.length) {
              const current = sel.value;
              populateSelect(filtered, filtered.some((r) => r.id === current) ? current : filtered[0].id);
              renderInspector(sel.value);
            }
          });
        }

        const select = document.getElementById('opt-select');
        if (select) {
          select.addEventListener('change', () => renderInspector(select.value));
        }

        const list = filteredRecommendations();
        renderRecommendationsTable(list);
        if (list.length) {
          populateSelect(list, list[0].id);
          renderInspector(list[0].id);
        }
      }

      AppUtils.refreshIcons();
    }).catch((e) => console.error('[optimization] error', e));
  }

  function filteredRecommendations() {
    if (!selectedDecisions) return recommendations;
    return recommendations.filter((r) => selectedDecisions.includes(r.decision || 'unknown'));
  }

  function populateSelect(list, selectedId) {
    const sel = document.getElementById('opt-select');
    if (!sel) return;
    if (!list.length) {
      sel.innerHTML = '<option value="">No recommendations</option>';
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    sel.innerHTML = list.map((r) => `<option value="${AppUtils.escapeHtml(r.id || '')}" ${r.id === selectedId ? 'selected' : ''}>${AppUtils.escapeHtml(r.resource_id || 'N/A')} · ${AppUtils.escapeHtml(AppUtils.toTitleCase(r.decision || 'unknown'))} · ${AppUtils.escapeHtml(AppUtils.shortId(r.id || ''))}</option>`).join('');
  }

  function renderChartDecision(byDecision) {
    ITOPS_CHARTS.destroy(chartDecision); chartDecision = null;
    if (!Object.keys(byDecision).length) {
      ITOPS_CHARTS.showEmpty('opt-chart-decision', 'No decision data.');
      return;
    }
    chartDecision = ITOPS_CHARTS.mount('opt-chart-decision', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
      labels: Object.keys(byDecision).map((k) => AppUtils.toTitleCase(k)),
      datasets: [{ label: 'Recommendations', data: Object.values(byDecision), backgroundColor: '#06B6D4', borderRadius: 6, maxBarThickness: 46 }],
    }, {
      plugins: { legend: { display: false } },
      scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
    }));
  }

  function renderRecommendationsTable(recs) {
    const countEl = document.getElementById('opt-count');
    if (countEl) countEl.textContent = `${recs.length} of ${recommendations.length} recommendations`;

    const rows = recs.map((r) => ({
      'Resource': AppUtils.escapeHtml(r.resource_id || 'N/A'),
      'Decision': AppUtils.chipHtml(r.decision || 'unknown', 'status'),
      'Current CPU %': AppUtils.n(r.current_cpu, 1),
      'Current Memory %': AppUtils.n(r.current_memory, 1),
      'Current Disk %': AppUtils.n(r.current_disk, 1),
      'Confidence (0-1)': AppUtils.n(r.confidence, 3),
      'Estimated Savings %': AppUtils.escapeHtml(AppUtils.nPct(r.estimated_savings_percent, 1) + (r.savings_measured ? '' : (r.estimated_savings_percent == null ? '' : ' (unverified)'))),
      'Savings Measured': r.savings_measured ? 'Yes' : 'No',
      'Reason': AppUtils.escapeHtml(r.reason || 'N/A'),
      'Expected Benefit': AppUtils.escapeHtml(r.expected_benefit || 'N/A'),
      'Timestamp (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(r.timestamp)),
      'Recommendation ID': AppUtils.escapeHtml(AppUtils.shortId(r.id)),
    }));

    AppUtils.buildTable('opt-table-wrap', rows, 'No recommendations match the selected decisions.', {
      onRowClick: (_row, idx) => {
        const rec = recs[idx];
        if (!rec) return;
        const sel = document.getElementById('opt-select');
        if (sel) sel.value = rec.id || '';
        renderInspector(rec.id || '');
      },
    });
  }

  function renderInspector(recId) {
    const wrap = document.getElementById('opt-inspector');
    if (!wrap) return;
    const rec = recommendations.find((r) => (r.id || '') === recId);
    if (!rec) {
      wrap.innerHTML = '<div class="table-empty">Select a recommendation to view full details.</div>';
      return;
    }
    const measured = Boolean(rec.savings_measured);
    const estSavings = AppUtils.n(rec.estimated_savings_percent, 1);

    wrap.innerHTML = `
      <div class="inspector-head">
        <span style="font-weight:800;color:var(--text-primary);">${AppUtils.escapeHtml(rec.resource_id || 'N/A')}</span>
        ${AppUtils.chipHtml(rec.decision || 'unknown', 'status')}
        <span class="inspector-id">ID: ${AppUtils.escapeHtml(rec.id || 'N/A')}</span>
      </div>
      <div class="detail-grid">
        <div class="detail-item"><div class="detail-label">Decision</div><div class="detail-value">${AppUtils.escapeHtml(AppUtils.toTitleCase(rec.decision || 'unknown'))}</div></div>
        <div class="detail-item"><div class="detail-label">Confidence (0-1)</div><div class="detail-value">${AppUtils.n(rec.confidence, 3)}</div></div>
        <div class="detail-item"><div class="detail-label">Estimated Savings %</div><div class="detail-value ${measured ? '' : 'n-a'}">${estSavings}${measured ? '' : ' (unverified estimate)'}</div></div>
        <div class="detail-item"><div class="detail-label">Measured Savings %</div><div class="detail-value">${measured ? AppUtils.nPct(rec.measured_savings_percent !== undefined ? rec.measured_savings_percent : rec.estimated_savings_percent, 1) + ' (verified)' : 'N/A (not measured)'}</div></div>
        <div class="detail-item"><div class="detail-label">Savings Measured</div><div class="detail-value">${measured ? 'Yes' : 'No'}</div></div>
        <div class="detail-item"><div class="detail-label">Current CPU %</div><div class="detail-value">${AppUtils.n(rec.current_cpu, 1)}</div></div>
        <div class="detail-item"><div class="detail-label">Current Memory %</div><div class="detail-value">${AppUtils.n(rec.current_memory, 1)}</div></div>
        <div class="detail-item"><div class="detail-label">Current Disk %</div><div class="detail-value">${AppUtils.n(rec.current_disk, 1)}</div></div>
      </div>
      <div style="margin-top:12px;"><div style="font-weight:700;color:var(--text-primary);margin-bottom:4px;">Reason</div><div style="color:var(--text-secondary);font-size:0.9rem;">${AppUtils.escapeHtml(rec.reason || 'N/A')}</div></div>
      <div style="margin-top:8px;"><div style="font-weight:700;color:var(--text-primary);margin-bottom:4px;">Expected Benefit</div><div style="color:var(--text-secondary);font-size:0.9rem;">${AppUtils.escapeHtml(rec.expected_benefit || 'N/A')}</div></div>
      <div style="margin-top:10px;color:var(--text-muted);font-size:0.8rem;">Timestamp: ${AppUtils.escapeHtml(AppUtils.fmtTs(rec.timestamp))}</div>
      <div class="alert alert-info" style="margin-top:10px;margin-bottom:0;"><i data-lucide="info" style="width:14px;height:14px;"></i><span>Estimated savings are unverified until post-optimization measurement confirms them. Actual cloud billing impact is unavailable (N/A). Recommendations are shown for review and are not executed from this dashboard.</span></div>
      <div style="margin-top:12px;"><details><summary style="font-size:0.75rem;color:var(--cyan);cursor:pointer;">Recommendation Tags</summary><pre style="margin-top:6px;">${AppUtils.escapeHtml(JSON.stringify(rec.tags || {}, null, 2))}</pre></details></div>
    `;
    AppUtils.refreshIcons();
  }

  return { render, destroy: destroyCharts };
})();
