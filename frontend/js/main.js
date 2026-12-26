/**
 * main.js — bootstrap: register all pages with the router and start the app.
 * Runs after all page modules have loaded.
 */

document.addEventListener('DOMContentLoaded', () => {
  // Register pages with the router
  ITOPS_ROUTER.register('overview', {
    render: PAGE_OVERVIEW.render,
    title: 'Overview',
    subtitle: 'System operational status and key performance indicators.',
    destroy: PAGE_OVERVIEW.destroy,
  });
  ITOPS_ROUTER.register('infrastructure', {
    render: PAGE_INFRASTRUCTURE.render,
    title: 'Infrastructure Monitoring',
    subtitle: 'CPU, memory, disk, network and latency metrics across the infrastructure fleet.',
    destroy: PAGE_INFRASTRUCTURE.destroy,
  });
  ITOPS_ROUTER.register('agents', {
    render: PAGE_AGENTS.render,
    title: 'Agent Control Centre',
    subtitle: 'Multi-agent fleet health, circuit breakers, event volume and communication overview.',
    destroy: PAGE_AGENTS.destroy,
  });
  ITOPS_ROUTER.register('incidents', {
    render: PAGE_INCIDENTS.render,
    title: 'Incident Management',
    subtitle: 'Incident lifecycle, severity, MTTR, SLA adherence and root-cause inspection.',
    destroy: PAGE_INCIDENTS.destroy,
  });
  ITOPS_ROUTER.register('predictions', {
    render: PAGE_PREDICTIONS.render,
    title: 'Predictive Intelligence',
    subtitle: 'Failure predictions, anomaly scores, calibrated probabilities and model evaluation.',
    destroy: PAGE_PREDICTIONS.destroy,
  });
  ITOPS_ROUTER.register('remediation', {
    render: PAGE_REMEDIATION.render,
    title: 'Remediation Centre',
    subtitle: 'Verified auto-remediation, approval gates, rollbacks and adaptive policy performance.',
    destroy: PAGE_REMEDIATION.destroy,
  });
  ITOPS_ROUTER.register('optimization', {
    render: PAGE_OPTIMIZATION.render,
    title: 'Resource Optimization',
    subtitle: 'Optimization recommendations, decisions, estimated vs measured savings.',
    destroy: PAGE_OPTIMIZATION.destroy,
  });
  ITOPS_ROUTER.register('analytics', {
    render: PAGE_ANALYTICS.render,
    title: 'Research & Analytics',
    subtitle: 'Controlled baseline-vs-orchestrator evaluation and live operational analytics.',
    destroy: PAGE_ANALYTICS.destroy,
  });

  // Start the application
  ITOPS_APP.init();
  ITOPS_ROUTER.init();
});
