/**
 * pages/predictions.js — Predictive Intelligence page.
 * Live data from /api/predictions.
 * Distinguishes calibrated failure probability, anomaly score, and model confidence.
 */

const PAGE_PREDICTIONS = (() => {
  let container = null;
  let chartSev = null;
  let chartMetric = null;
  let chartFail = null;
  let chartFeat = null;

  function destroyCharts() {
    [chartSev, chartMetric, chartFail, chartFeat].forEach((c) => ITOPS_CHARTS.destroy(c));
    chartSev = null; chartMetric = null; chartFail = null; chartFeat = null;
  }

  function render(arg1, arg2) {
    if (arg1 && arg1.nodeType === 1) container = arg1;
    if (!container) return;

    ITOPS_API.getWithCache('/api/predictions').then((result) => {
      if (!result.ok) {
        if (!container.children.length) {
          container.innerHTML = AppUtils.errorStateHtml(result.error || 'Unable to load prediction data.');
          AppUtils.refreshIcons();
        }
        return;
      }
      const data = result.data || {};
      const anomalies = data.anomalies || {};
      const predictions = data.predictions || {};
      const model = data.model || {};

      let html = '';
      html += `<div class="page-meta">Snapshot (UTC): ${AppUtils.escapeHtml(AppUtils.fmtTs(data.generated_at))}</div>`;

      // KPIs
      html += `<div class="kpi-grid">`;
      html += AppUtils.renderKpiCard('Anomalies Detected', AppUtils.nInt(anomalies.total_detected));
      html += AppUtils.renderKpiCard('Anomalies (24h)', AppUtils.nInt(anomalies.recent_24h));
      html += AppUtils.renderKpiCard('Predictions', AppUtils.nInt(predictions.total));
      html += AppUtils.renderKpiCard('Predictions (24h)', AppUtils.nInt(predictions.recent_24h));
      html += AppUtils.renderKpiCard('Mean Probability', AppUtils.n(predictions.probability_mean, 3), 'calibrated failure probability');
      html += AppUtils.renderKpiCard('Matched w/ Remediation', AppUtils.nInt(predictions.matched_with_remediation));
      html += AppUtils.renderKpiCard('Successful After Prediction', AppUtils.nInt(predictions.successful_remediations_after_prediction));
      html += AppUtils.renderKpiCard('Accuracy (ground truth)', AppUtils.n(predictions.accuracy_when_ground_truth_available, 3), 'unavailable in live operation');
      html += `</div>`;

      // Charts row
      html += `<div class="grid-3">`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="alert-triangle" class="card-icon"></i>Anomalies by Severity</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="pred-chart-sev"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="bar-chart-3" class="card-icon"></i>Anomalies by Metric</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="pred-chart-metric"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="activity" class="card-icon"></i>Predictions by Failure Type</h3></div><div class="card-body"><div class="chart-box chart-box-sm" id="pred-chart-fail"></div></div></div>`;
      html += `</div>`;

      // Model status
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="cpu" class="card-icon"></i>Model Status</h3></div><div class="card-body">`;
      if (!model || Object.keys(model).length === 0) {
        html += `<div class="table-empty">Predictive model telemetry is unavailable.</div>`;
      } else {
        html += `<div class="kpi-grid" style="margin-bottom:14px;">`;
        html += AppUtils.renderKpiCard('Agent Status', AppUtils.toTitleCase(model.status || 'N/A'));
        html += AppUtils.renderKpiCard('Predictions Made', AppUtils.nInt(model.predictions_made));
        html += AppUtils.renderKpiCard('Predictions Suppressed', AppUtils.nInt(model.predictions_suppressed));
        html += AppUtils.renderKpiCard('Training Samples', AppUtils.nInt(model.samples));
        html += AppUtils.renderKpiCard('Classifier Trained', model.clf_trained ? 'Yes' : 'No');
        html += AppUtils.renderKpiCard('Isolation Forest Trained', model.iso_forest_trained ? 'Yes' : 'No');
        html += `</div>`;
        html += `<div class="kpi-grid" style="margin-bottom:14px;">`;
        html += AppUtils.renderKpiCard('Failure Threshold', AppUtils.n(model.failure_threshold, 2));
        html += AppUtils.renderKpiCard('Cooldown (s)', AppUtils.n(model.prediction_cooldown_seconds, 1));
        html += AppUtils.renderKpiCard('Trained On', AppUtils.nInt(model.trained_on));
        html += `</div>`;
        if (model.note) html += `<div class="alert alert-info"><i data-lucide="info" style="width:14px;height:14px;"></i><span>${AppUtils.escapeHtml(model.note)}</span></div>`;

        // Evaluation
        const eval_ = model.evaluation || {};
        html += `<div class="section-title">Model Evaluation (Temporal Hold-Out)</div>`;
        if (!Object.keys(eval_).length) {
          html += `<div class="table-empty" style="padding:16px;">No out-of-sample evaluation yet. It becomes available after enough samples are collected and the model retrains.</div>`;
        } else {
          html += `<div class="kpi-grid" style="margin-bottom:10px;">`;
          html += AppUtils.renderKpiCard('Accuracy (0-1)', AppUtils.n(eval_.accuracy, 3));
          html += AppUtils.renderKpiCard('Precision (0-1)', AppUtils.n(eval_.precision, 3));
          html += AppUtils.renderKpiCard('Recall (0-1)', AppUtils.n(eval_.recall, 3));
          html += AppUtils.renderKpiCard('F1 Score (0-1)', AppUtils.n(eval_.f1_score, 3));
          html += AppUtils.renderKpiCard('ROC-AUC', AppUtils.n(eval_.roc_auc, 3));
          html += AppUtils.renderKpiCard('Test Samples', AppUtils.nInt(eval_.test_samples));
          html += `</div>`;
          const cm = eval_.confusion_matrix || {};
          html += `<div class="table-wrap" style="margin-bottom:8px;"><table><thead><tr><th>Actual \ Predicted</th><th>Normal (0)</th><th>Fault (1)</th></tr></thead><tbody>`;
          html += `<tr><td><strong>Fault (1)</strong></td><td>${AppUtils.nInt(cm.fn)}</td><td>${AppUtils.nInt(cm.tp)}</td></tr>`;
          html += `<tr><td><strong>Normal (0)</strong></td><td>${AppUtils.nInt(cm.tn)}</td><td>${AppUtils.nInt(cm.fp)}</td></tr>`;
          html += `</tbody></table></div>`;
          html += `<div style="font-size:0.75rem;color:var(--text-muted);">Samples: ${AppUtils.nInt(eval_.sample_count)} total &bull; ${AppUtils.nInt(eval_.train_samples)} train &bull; ${AppUtils.nInt(eval_.test_samples)} test &bull; Label source: ${AppUtils.escapeHtml(eval_.label_source || 'N/A')}</div>`;
          html += `<div class="alert alert-info" style="margin-top:8px;"><i data-lucide="info" style="width:14px;height:14px;"></i><span>Live prediction accuracy against verified incident ground truth is unavailable (N/A). These model metrics use rule-derived weak labels on a time-ordered hold-out split and are not incident outcomes.</span></div>`;
        }

        // Feature importance
        const fi = model.feature_importance;
        if (fi && Object.keys(fi).length) {
          html += `<div class="section-title">Feature Importance (normalized |coefficient|)</div><div class="chart-box chart-box-lg" id="pred-chart-feat"></div>`;
        }
      }
      html += `</div></div>`;

      // Recent anomalies & predictions
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="alert-circle" class="card-icon"></i>Recent Anomalies</h3></div><div class="card-body"><div id="pred-table-anomalies"></div></div></div>`;
      html += `<div class="card"><div class="card-header"><h3><i data-lucide="activity" class="card-icon"></i>Recent Failure Predictions</h3><div class="card-actions"><span class="section-note" style="margin:0;">Probability = calibrated failure probability &bull; Confidence = evidence agreement &bull; Anomaly Score = unsupervised score (0 normal – 1 anomalous)</span></div></div><div class="card-body"><div id="pred-table-predictions"></div></div></div>`;

      container.innerHTML = html;

      renderCharts(anomalies, predictions);
      if (model && model.feature_importance && Object.keys(model.feature_importance).length) {
        renderFeatureImportance(model.feature_importance);
      }
      renderAnomaliesTable(data.recent_anomalies || []);
      renderPredictionsTable(data.recent_predictions || []);
      AppUtils.refreshIcons();
    }).catch((e) => console.error('[predictions] error', e));
  }

  function renderCharts(anomalies, predictions) {
    ITOPS_CHARTS.destroy(chartSev); chartSev = null;
    ITOPS_CHARTS.destroy(chartMetric); chartMetric = null;
    ITOPS_CHARTS.destroy(chartFail); chartFail = null;

    const bySev = anomalies.by_severity || {};
    if (!Object.keys(bySev).length) {
      ITOPS_CHARTS.showEmpty('pred-chart-sev', 'No severity data.');
    } else {
      const keys = Object.keys(bySev);
      chartSev = ITOPS_CHARTS.mount('pred-chart-sev', (ctx) => ITOPS_CHARTS.register(ctx, 'doughnut', {
        labels: keys.map((k) => AppUtils.toTitleCase(k)),
        datasets: [{ data: keys.map((k) => bySev[k]), backgroundColor: ['#EF4444', '#F59E0B', '#06B6D4', '#3B82F6'], borderWidth: 0, hoverOffset: 10 }],
      }, { cutout: '68%', plugins: { legend: { position: 'bottom' } } }));
    }

    const byMetric = anomalies.by_metric || {};
    if (!Object.keys(byMetric).length) {
      ITOPS_CHARTS.showEmpty('pred-chart-metric', 'No metric data.');
    } else {
      const ordered = Object.entries(byMetric).sort((a, b) => Number(b[1]) - Number(a[1]));
      chartMetric = ITOPS_CHARTS.mount('pred-chart-metric', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels: ordered.map(([k]) => k),
        datasets: [{ label: 'Anomalies', data: ordered.map(([, v]) => v), backgroundColor: '#06B6D4', borderRadius: 5, maxBarThickness: 40 }],
      }, {
        indexAxis: 'y',
        plugins: { legend: { display: false } },
        scales: { x: { beginAtZero: true, ticks: { precision: 0 } }, y: { ticks: { autoSkip: false } } },
      }));
    }

    const byFail = predictions.by_failure_type || {};
    if (!Object.keys(byFail).length) {
      ITOPS_CHARTS.showEmpty('pred-chart-fail', 'No failure-type data.');
    } else {
      const ordered = Object.entries(byFail).sort((a, b) => Number(b[1]) - Number(a[1]));
      chartFail = ITOPS_CHARTS.mount('pred-chart-fail', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
        labels: ordered.map(([k]) => AppUtils.toTitleCase(k)),
        datasets: [{ label: 'Predictions', data: ordered.map(([, v]) => v), backgroundColor: '#3B82F6', borderRadius: 5, maxBarThickness: 40 }],
      }, {
        indexAxis: 'y',
        plugins: { legend: { display: false } },
        scales: { x: { beginAtZero: true, ticks: { precision: 0 } }, y: { ticks: { autoSkip: false } } },
      }));
    }
  }

  function renderFeatureImportance(fi) {
    ITOPS_CHARTS.destroy(chartFeat); chartFeat = null;
    const ordered = Object.entries(fi).sort((a, b) => (Number(b[1]) || 0) - (Number(a[1]) || 0)).slice(0, 12).reverse();
    chartFeat = ITOPS_CHARTS.mount('pred-chart-feat', (ctx) => ITOPS_CHARTS.register(ctx, 'bar', {
      labels: ordered.map(([k]) => k),
      datasets: [{ label: 'Importance', data: ordered.map(([, v]) => Number(v) || 0), backgroundColor: '#06B6D4', borderRadius: 5, maxBarThickness: 22 }],
    }, {
      indexAxis: 'y',
      plugins: { legend: { display: false } },
      scales: { x: { beginAtZero: true }, y: { ticks: { autoSkip: false } } },
    }));
  }

  function renderAnomaliesTable(anomalies) {
    const rows = anomalies.map((a) => ({
      'Timestamp (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(a.timestamp)),
      'Resource': AppUtils.escapeHtml(a.resource_id || 'N/A'),
      'Metric': AppUtils.escapeHtml(a.metric_name || a.name || 'N/A'),
      'Value': AppUtils.n(a.value, 2),
      'Expected': AppUtils.n(a.expected_value, 2),
      'Severity': AppUtils.chipHtml(a.severity || 'unknown', 'status'),
      'Description': AppUtils.escapeHtml(a.description || 'N/A'),
    }));
    AppUtils.buildTable('pred-table-anomalies', rows, 'No anomalies recorded yet.');
  }

  function renderPredictionsTable(preds) {
    const rows = preds.map((p) => {
      const tags = (p.tags && typeof p.tags === 'object') ? p.tags : {};
      return {
        'Timestamp (UTC)': AppUtils.escapeHtml(AppUtils.fmtTs(p.timestamp || tags.timestamp)),
        'Resource': AppUtils.escapeHtml(p.resource_id || 'N/A'),
        'Failure Type': AppUtils.escapeHtml(AppUtils.toTitleCase(p.failure_type || 'N/A')),
        'Probability (calibrated)': AppUtils.n(p.probability !== undefined ? p.probability : tags.calibrated_probability, 3),
        'Confidence': AppUtils.n(p.confidence !== undefined ? p.confidence : tags.confidence, 3),
        'Anomaly Score': AppUtils.escapeHtml(tags.anomaly_score !== undefined ? tags.anomaly_score : 'N/A'),
        'Probability Source': AppUtils.escapeHtml(tags.probability_source || 'N/A'),
        'Severity': AppUtils.chipHtml(tags.severity || 'unknown', 'status'),
        'Horizon (min)': AppUtils.nInt(p.horizon_minutes),
        'Contributing Metrics': AppUtils.escapeHtml((p.contributing_metrics || []).join(', ') || 'N/A'),
      };
    });
    AppUtils.buildTable('pred-table-predictions', rows, 'No failure predictions recorded yet.');
  }

  return { render, destroy: destroyCharts };
})();
