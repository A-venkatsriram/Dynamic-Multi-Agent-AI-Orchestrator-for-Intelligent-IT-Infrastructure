/**
 * pages/analytics.js — Research & Analytics page.
 * Reads the controlled evaluation report from /api/evaluation (no hardcoded metrics)
 * and live operational analytics from /api/analytics.
 * Displays N/A whenever a metric is unavailable.
 */

const PAGE_ANALYTICS = (() => {
  let container = null;
  let chartEvent = null;

  function fmtEval(value, unit) {
    if (value === null || value === undefined || typeof value === 'boolean') return 'N/A';
    const n = Number(value);
    if (!Number.isFinite(n)) return 'N/A';
    const u = String(unit || '');
    if (u.startsWith('percent')) return n.toFixed(2) + '%';
    if (u === 'seconds') return n.toFixed(3) + 's';
    return n.toFixed(3);
  }

  function fmtCI(ci, unit) {
    if (!Array.isArray(ci) || ci.length !== 2) return 'N/A';
    if (ci[0] == null || ci[1] == null) return 'N/A';
    return `[${fmtEval(ci[0], unit)}, ${fmtEval(ci[1], unit)}]`;
  }

  function destroyCharts() {
    ITOPS_CHARTS.destroy(chartEvent); chartEvent = null;
  }

  function render(arg1, arg2) {
    if (arg1 && arg1.nodeType === 1) container = arg1;
    if (!container) return;

    Promise.all([
      ITOPS_API.getWithCache('/api/evaluation'),
      ITOPS_API.getWithCache('/api/analytics'),
    ]).then(([evalResult, analyticsResult]) => {
      renderAll(evalResult, analyticsResult);
    }).catch((e) => console.error('[analytics] error', e));
  }

  function sectionLabel(text) {
    return `<div class="section-title">${AppUtils.escapeHtml(text)}</div>`;
  }

  function renderAll(evalResult, analyticsResult) {
    const report = (evalResult.ok && evalResult.data && evalResult.data.report) || null;
    const reportAvailable = Boolean(report && evalResult.data && evalResult.data.available);
    const analytics = (analyticsResult.ok && analyticsResult.data) || {};
    const operational = analytics.operational || {};
    const eventBus = analytics.event_bus || {};

    // Pre-compute table rows before inserting HTML
    let compRows = null;
    let varRows = null;
    let trialRows = null;
    let baRows = null;
    let scRows = null;
    const hasScKeys = (() => {
      if (!reportAvailable) return false;
      const sc = (report.comparison || {}).sample_counts || {};
      const base = sc.baseline || {};
      const orch = sc.orchestrator || {};
      return [...new Set([...Object.keys(base), ...Object.keys(orch)])].length > 0;
    })();

    const decisions = (() => {
      if (!reportAvailable) return {};
      const optOrch = ((report.comparison || {}).optimization_before_after || {}).orchestrator || {};
      return { rows: optOrch.before_after || [] };
    })();

    if (reportAvailable) {
      const comparison = report.comparison || {};
      const metrics = comparison.metrics || {};
      const arms = report.arms || {};

      compRows = Object.entries(metrics).map(([key, m]) => {
        const unit = m.unit || '';
        return {
          'Metric': AppUtils.escapeHtml(m.label || key),
          'Unit': AppUtils.escapeHtml(unit),
          'Direction': AppUtils.escapeHtml(m.direction || '—'),
          'Baseline': fmtEval(m.baseline, unit),
          'Orchestrator': fmtEval(m.orchestrator, unit),
          'Delta': fmtEval(m.delta, unit),
          'Delta %': m.delta_percent == null ? 'N/A' : AppUtils.nPct(m.delta_percent, 2),
          'Better Arm': AppUtils.escapeHtml(m.better_arm || 'N/A'),
          'Baseline 95% CI': fmtCI(m.baseline_ci95, unit),
          'Orchestrator 95% CI': fmtCI(m.orchestrator_ci95, unit),
          'Baseline n': AppUtils.nInt(m.baseline_n),
          'Orchestrator n': AppUtils.nInt(m.orchestrator_n),
          'Available': m.available ? 'Yes' : 'No',
        };
      });

      const unitByKey = {};
      Object.entries(metrics).forEach(([k, m]) => { unitByKey[k] = m.unit; });

      varRows = [];
      Object.entries(arms).forEach(([armKey, arm]) => {
        const aggregate = (arm && arm.aggregate) || {};
        const armMetrics = aggregate.metrics || {};
        Object.entries(armMetrics).forEach(([mk, stats]) => {
          const s = stats || {};
          const u = unitByKey[mk];
          varRows.push({
            'Arm': AppUtils.escapeHtml(AppUtils.toTitleCase(armKey)),
            'Metric': AppUtils.escapeHtml(mk),
            'Unit': AppUtils.escapeHtml(u || 'N/A'),
            'n': AppUtils.nInt(s.n),
            'Mean': fmtEval(s.mean, u),
            'Std': fmtEval(s.std, u),
            '95% CI Low': fmtEval(s.ci95_low, u),
            '95% CI High': fmtEval(s.ci95_high, u),
            'Min': fmtEval(s.min, u),
            'Max': fmtEval(s.max, u),
          });
        });
      });

      trialRows = [];
      Object.entries(arms).forEach(([armKey, arm]) => {
        const details = ((arm && arm.aggregate) || {}).trials_detail || [];
        details.forEach((t) => {
          const cls = t.classification || {};
          trialRows.push({
            'Arm': AppUtils.escapeHtml(AppUtils.toTitleCase(armKey)),
            'Trial': AppUtils.nInt(t.trial),
            'Seed': AppUtils.nInt(t.seed),
            'Observations': AppUtils.nInt(cls.sample_count),
            'Precision (ratio)': AppUtils.n(cls.precision, 3),
            'Recall (ratio)': AppUtils.n(cls.recall, 3),
            'F1 (ratio)': AppUtils.n(cls.f1_score, 3),
            'Accuracy (ratio)': AppUtils.n(cls.accuracy, 3),
            'MTTR': fmtEval(t.mttr_seconds, 'seconds'),
            'SLA Adherence': AppUtils.nPct(t.sla_adherence_percent, 2),
            'Remediation Success': AppUtils.nPct(t.remediation_success_rate, 2),
            'Detection Latency': fmtEval(t.detection_latency_seconds, 'seconds'),
            'Wall Duration': fmtEval(t.wall_duration_seconds, 'seconds'),
          });
        });
      });

      const sc = comparison.sample_counts || {};
      const base = sc.baseline || {};
      const orch = sc.orchestrator || {};
      if (hasScKeys) {
        scRows = [...new Set([...Object.keys(base), ...Object.keys(orch)])].map((k) => ({
          'Count': AppUtils.escapeHtml(AppUtils.toTitleCase(k)),
          'Baseline': AppUtils.nInt(base[k]),
          'Orchestrator': AppUtils.nInt(orch[k]),
        }));
      }

      if (decisions.rows.length) {
        baRows = decisions.rows.map((item) => {
          const before = item.before || {};
          const after = item.after || {};
          return {
            'Resource': AppUtils.escapeHtml(item.resource_id || 'N/A'),
            'Decision': AppUtils.escapeHtml(AppUtils.toTitleCase(item.decision || 'unknown')),
            'Capacity Before': AppUtils.n(item.capacity_before_units, 1),
            'Capacity After': AppUtils.n(item.capacity_after_units, 1),
            'CPU Before %': AppUtils.n(before.cpu_percent, 1),
            'CPU After %': AppUtils.n(after.cpu_percent, 1),
            'Memory Before %': AppUtils.n(before.memory_percent, 1),
            'Memory After %': AppUtils.n(after.memory_percent, 1),
            'Measured Savings %': AppUtils.nPct(item.measured_savings_percent, 1),
            'Post Measurement Verified': item.post_measurement_verified ? 'Yes' : 'No',
          };
        });
      }
    }

    let html = '';
    html += `<div class="page-meta">Snapshot (UTC): ${AppUtils.escapeHtml(AppUtils.fmtTs(analytics.generated_at || (evalResult.data && evalResult.data.generated_at) || new Date().toISOString()))}${analyticsResult.stale || evalResult.stale ? ' &bull; <span style="color:var(--warning);">Showing last cached data</span>' : ''}</div>`;

    // ---- Controlled Evaluation Report ----
    html += `<div class="card"><div class="card-header"><h3><i data-lucide="flask-conical" class="card-icon"></i>Controlled Evaluation Report</h3></div><div class="card-body">`;

    if (!reportAvailable) {
      const path = evalResult.data ? evalResult.data.path : 'N/A';
      const err = evalResult.ok ? (evalResult.data ? (evalResult.data.error || 'report unavailable') : 'empty response') : (evalResult.error || 'request failed');
      html += `<div class="alert alert-warning"><i data-lucide="alert-triangle" style="width:14px;height:14px;"></i><span>No evaluation report is available. Path: ${AppUtils.escapeHtml(String(path || 'N/A'))} &bull; Detail: ${AppUtils.escapeHtml(String(err || 'unknown'))}. Generate one with <code>python main.py --evaluate</code>.</span></div>`;
    } else {
      const config = report.config || {};
      const comparison = report.comparison || {};
      const arms = report.arms || {};
      const metrics = comparison.metrics || {};

      html += `<div class="kpi-grid" style="margin-bottom:14px;">`;
      html += AppUtils.renderKpiCard('Schema Version', AppUtils.escapeHtml(report.schema_version || 'N/A'));
      html += AppUtils.renderKpiCard('Trials', AppUtils.nInt(config.trials));
      html += AppUtils.renderKpiCard('SLA Target', AppUtils.n(config.sla_target_seconds, 2, ' s'));
      html += AppUtils.renderKpiCard('Observations / Trial', AppUtils.nInt(config.scenario_observations_per_trial));
      html += AppUtils.renderKpiCard('Fault Obs / Trial', AppUtils.nInt(config.fault_observations_per_trial));
      html += AppUtils.renderKpiCard('Non-Fault Obs / Trial', AppUtils.nInt(config.non_fault_observations_per_trial));
      html += `</div>`;
      html += `<div style="font-size:0.75rem;color:var(--text-muted);margin-bottom:8px;">Experiment timestamp (UTC): ${AppUtils.escapeHtml(AppUtils.fmtTs(report.experiment_timestamp))} &bull; Generated by <code>python main.py --evaluate</code></div>`;

      // Comparison table
      html += sectionLabel('Baseline vs Orchestrator');
      html += `<div id="analytics-comp-table"></div>`;

      // Confusion matrices
      html += `<div style="margin-top:16px;">`;
      html += sectionLabel('Classification Quality & Confusion Matrices');
      html += `<div class="grid-2">`;
      const cm = comparison.confusion_matrices || {};
      ['baseline', 'orchestrator'].forEach((armKey) => {
        const armLabel = armKey.charAt(0).toUpperCase() + armKey.slice(1);
        const matrix = cm[armKey] || {};
        const pooled = ((arms[armKey] || {}).aggregate || {}).pooled_classification || {};
        html += `<div class="card" style="margin-bottom:0;"><div class="card-body">`;
        html += `<div style="font-weight:700;color:var(--text-primary);margin-bottom:6px;">${armLabel}</div>`;
        html += `<div class="table-wrap" style="margin-bottom:8px;"><table><thead><tr><th>Actual \\ Predicted</th><th>Normal (0)</th><th>Fault (1)</th></tr></thead><tbody>`;
        html += `<tr><td><strong>Fault (1)</strong></td><td>${AppUtils.nInt(matrix.fn)}</td><td>${AppUtils.nInt(matrix.tp)}</td></tr>`;
        html += `<tr><td><strong>Normal (0)</strong></td><td>${AppUtils.nInt(matrix.tn)}</td><td>${AppUtils.nInt(matrix.fp)}</td></tr>`;
        html += `</tbody></table></div>`;
        if (Object.keys(pooled).length) {
          html += `<div class="table-wrap"><table><tbody>`;
          [['Precision', pooled.precision], ['Recall', pooled.recall], ['F1 Score', pooled.f1_score], ['Accuracy', pooled.accuracy]].forEach(([label, val]) => {
            html += `<tr><td>${label}</td><td>${AppUtils.n(val, 3)}</td><td style="color:var(--text-muted);">${AppUtils.nPct(val, 2)}</td></tr>`;
          });
          html += `</tbody></table></div>`;
        }
        html += `</div></div>`;
      });
      html += `</div></div>`;

      // Sample counts
      if (hasScKeys) {
        html += `<div style="margin-top:14px;">`;
        html += sectionLabel('Sample Counts (Pooled Across Trials)');
        html += `<div id="analytics-sample-table"></div></div>`;
      }

      // Repeated-run variability
      html += `<div style="margin-top:14px;">`;
      html += sectionLabel('Repeated-Run Variability');
      html += `<div id="analytics-variability-table"></div></div>`;

      // Per-trial detail
      html += `<div style="margin-top:14px;">`;
      html += sectionLabel('Per-Trial Detail');
      if (trialRows.length) html += `<div id="analytics-trials-table"></div>`;
      else html += `<div class="table-empty" style="padding:16px;">No per-trial detail available.</div>`;
      html += `</div>`;

      // Optimization before/after
      const opt = comparison.optimization_before_after || {};
      const optOrch = opt.orchestrator || {};
      html += `<div style="margin-top:14px;">`;
      html += sectionLabel('Resource Optimization: Before vs After');
      html += `<div class="alert alert-info"><i data-lucide="info" style="width:14px;height:14px;"></i><span>${AppUtils.escapeHtml(opt.note || 'Savings are unverified estimates until measured.')}</span></div>`;
      html += `<div style="font-size:0.75rem;color:var(--text-muted);margin-bottom:6px;">Baseline: ${AppUtils.escapeHtml(String(opt.baseline_status || 'N/A'))}</div>`;
      html += `<div class="kpi-grid" style="margin-bottom:10px;">`;
      html += AppUtils.renderKpiCard('Recommendations Total', AppUtils.nInt(optOrch.recommendations_total));
      html += AppUtils.renderKpiCard('Applied Count', AppUtils.nInt(optOrch.applied_count));
      html += AppUtils.renderKpiCard('Mean Measured Savings', AppUtils.nPct(optOrch.mean_measured_savings_percent, 2));
      html += AppUtils.renderKpiCard('Estimated Unverified Savings', AppUtils.nPct(optOrch.estimated_unverified_savings_percent, 2));
      html += `</div>`;
      if (baRows && baRows.length) html += `<div id="analytics-opt-table"></div>`;
      else html += `<div class="table-empty" style="padding:16px;">No optimization before/after measurements available.</div>`;
      html += `</div>`;

      // Conclusion
      html += `<div style="margin-top:14px;">`;
      html += sectionLabel('Measured Conclusion');
      html += `<div class="alert alert-info" style="margin-bottom:0;"><span style="line-height:1.6;">${AppUtils.escapeHtml(report.conclusion || 'N/A')}</span></div></div>`;

      // Assumptions & limitations
      html += `<div class="grid-2" style="margin-top:14px;">`;
      html += `<div class="card" style="margin-bottom:0;"><div class="card-header"><h4><i data-lucide="check-circle" class="card-icon"></i>Assumptions</h4></div><div class="card-body"><ul style="font-size:0.8rem;color:var(--text-secondary);margin-left:16px;display:grid;gap:4px;">${(report.assumptions || ['N/A']).map((a) => `<li>${AppUtils.escapeHtml(a)}</li>`).join('')}</ul></div></div>`;
      html += `<div class="card" style="margin-bottom:0;"><div class="card-header"><h4><i data-lucide="alert-circle" class="card-icon"></i>Limitations</h4></div><div class="card-body"><ul style="font-size:0.8rem;color:var(--text-secondary);margin-left:16px;display:grid;gap:4px;">${(report.limitations || ['N/A']).map((l) => `<li>${AppUtils.escapeHtml(l)}</li>`).join('')}</ul></div></div>`;
      html += `</div>`;
    }
    html += `</div></div>`;

    // ---- Live Operational Analytics ----
    html += `<div class="card"><div class="card-header"><h3><i data-lucide="bar-chart-3" class="card-icon"></i>Live Operational Analytics</h3></div><div class="card-body">`;
    if (!analyticsResult.ok) {
      html += `<div class="alert alert-error"><i data-lucide="wifi-off" style="width:14px;height:14px;"></i><span>Unable to load live operational analytics: ${AppUtils.escapeHtml(analyticsResult.error || 'request failed')}</span></div>`;
    } else {
      html += `<div style="font-size:0.75rem;color:var(--text-muted);margin-bottom:10px;">Live operational counts come from the running simulation state and are separate from the controlled baseline-vs-orchestrator evaluation above.</div>`;
      html += `<div class="kpi-grid" style="margin-bottom:14px;">`;
      html += AppUtils.renderKpiCard('Event Bus History', AppUtils.nInt(eventBus.history_size));
      html += AppUtils.renderKpiCard('Bus Subscribers', AppUtils.nInt(eventBus.subscriber_count));
      html += AppUtils.renderKpiCard('Pending Tasks', AppUtils.nInt(eventBus.pending_tasks));
      html += AppUtils.renderKpiCard('Anomalies', AppUtils.nInt((operational.anomalies || {}).total_detected));
      html += AppUtils.renderKpiCard('Predictions', AppUtils.nInt((operational.failure_predictions || {}).total));
      html += AppUtils.renderKpiCard('Incidents', AppUtils.nInt((operational.incidents || {}).total));
      html += AppUtils.renderKpiCard('Remediations', AppUtils.nInt((operational.remediation || {}).total));
      html += AppUtils.renderKpiCard('Optimization Recs', AppUtils.nInt((operational.resource_optimization || {}).total_recommendations));
      html += `</div>`;
      html += sectionLabel('Event Bus Volume by Event Type');
      html += `<div class="chart-box chart-box-lg" id="analytics-event-chart"></div>`;
    }
    html += `</div></div>`;

    container.innerHTML = html;

    // Now that placeholders exist in the DOM, build the tables.
    if (compRows) AppUtils.buildTable('analytics-comp-table', compRows, 'No comparison metrics in the evaluation report.');
    if (scRows) AppUtils.buildTable('analytics-sample-table', scRows, 'No sample counts available.');
    if (varRows) AppUtils.buildTable('analytics-variability-table', varRows, 'No repeated-run metrics available.');
    if (trialRows && trialRows.length) AppUtils.buildTable('analytics-trials-table', trialRows, 'No per-trial detail available.');
    if (baRows && baRows.length) AppUtils.buildTable('analytics-opt-table', baRows, 'No optimization before/after measurements available.');

    // Live event bus chart
    destroyCharts();
    const ec = eventBus.event_counts || {};
    if (analyticsResult.ok && Object.keys(ec).length) {
      const ordered = Object.entries(ec).sort((a, b) => Number(a[1]) - Number(b[1]));
      chartEvent = ITOPS_CHARTS.mount('analytics-event-chart', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels: ordered.map(([k]) => AppUtils.toTitleCase(k)),
        datasets: [{ label: 'Events', data: ordered.map(([, v]) => v), backgroundColor: '#3B82F6', borderRadius: 5 }],
      }, {
        indexAxis: 'y',
        plugins: { legend: { display: false } },
        scales: { x: { beginAtZero: true, ticks: { precision: 0 } }, y: { ticks: { autoSkip: false } } },
      }));
    } else if (analyticsResult.ok) {
      ITOPS_CHARTS.showEmpty('analytics-event-chart', 'No event bus history is available yet.');
    }

    AppUtils.refreshIcons();
  }

  return { render, destroy: destroyCharts };
})();
