# Dynamic IT Operations Orchestrator

A multi-agent AI system for intelligent IT infrastructure operations across multi-cloud environments. Agents autonomously monitor servers, cloud instances, network, and application health; coordinate fixes; predict failures; and optimize resource allocation.

## Problem

Enterprises struggle to manage complex IT infrastructure across multi-cloud environments in real time. Traditional monitoring tools fail to coordinate auto-remediation and predictive maintenance. A single AI cannot simultaneously manage multi-domain monitoring, incident triage, and automated remediation — so agents communicate (A2A) to act autonomously.

## Architecture

```
┌─────────────┐      ┌──────────────┐      ┌─────────────────┐
│  Monitoring │────▶│   Predictive │────▶│ Remediation &   │
│   Agent     │      │  Failure     │      │ Deployment      │
│             │      │   Agent      │      │      Agent      │
└──────┬──────┘      └──────┬───────┘      └────────┬────────┘
       │ event bus (A2A)   │ event bus (A2A)        │ event bus (A2A)
       ▼                   ▼                        ▼
┌─────────────────────────────────────────────────────────────┐
│                  Reporting Agent (SLA, dashboards)          │
└─────────────────────────────────────────────────────────────┘
```

### Data Sources
- Cloud monitoring logs (AWS/Azure/GCP simulators)
- Application telemetry
- Incident logs
- Configuration Management Database (CMDB)

### Agents
1. **Monitoring Agent** — collects metrics, detects anomalies
2. **Predictive Failure Agent** — ML-based failure probability scoring
3. **Remediation & Deployment Agent** — executes auto-remediation (adaptive policy)
4. **Reporting Agent** — aggregates events, SLA adherence, dashboards

## Tech Stack
- Python 3.10+
- `asyncio` event bus for event-driven A2A communication
- `pydantic` data models
- `scikit-learn` predictive failure model
- `fastapi` optional REST API
- `rich` structured console logging
- Docker / docker-compose for multi-cloud-style deployment simulation

## Quick Start

```bash
# Create virtual environment
python -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Run the orchestration simulation (default)
python main.py

# Run the REST API
python main.py --api

# Run the REST API + custom HTML5 dashboard at http://localhost:8000
python main.py --web

# Run the legacy Streamlit dashboard (in a second terminal; API must be running)
python main.py --dashboard

# Run the controlled baseline-vs-orchestrator research evaluation
python main.py --evaluate

# Run the fault-tolerance scenarios (auto-restart, circuit breaker, isolation,
# unsuccessful remediation escalation, supervisor recovery)
python main.py --fault-tolerance

# Run tests
pytest
```

`python main.py --web` serves a custom HTML5/CSS3/Vanilla JS single-page dashboard
(`frontend/`) backed by the FastAPI routes. Chart.js and Lucide are vendored locally
under `frontend/vendor/` (no CDN required at runtime), and the CSS is split into
`frontend/css/{style,sidebar,components,dashboard,responsive}.css`. The dashboard
exposes eight hash-routed pages from live FastAPI data (`/api/*` + legacy
`/health`, `/agents`, `/dashboard`): Overview, Infrastructure Monitoring,
Agent Control Centre, Incident Management, Predictive Intelligence,
Remediation Centre, Resource Optimization, and Research & Analytics. Every page
refreshes automatically (default 5 s; adjust it from the sidebar Auto-refresh
interval selector, including Off for manual-only refresh) and via the manual
refresh button; when the backend is unreachable it shows last cached data with a
disconnect banner, or an error state with retry when no cached data exists. The legacy Streamlit dashboard
(`src/dashboard/app.py`, `--dashboard`) remains available and reads the same API
(use `ITOPS_API_URL` to point it at a non-default API address). The evaluation
report is written to `research_evaluation_report.json` and is rendered by the
Research & Analytics page.

## Configuration

Edit `config/settings.yaml` to adjust agent intervals, cloud regions, and ML thresholds.

## Project Layout

```
src/
  orchestrator.py        # Multi-agent orchestrator & lifecycle
  agents/
    base_agent.py        # Base agent with A2A pub/sub
    monitoring_agent.py  # Metrics collection & anomaly detection
    predictive_agent.py  # ML failure prediction
    remediation_agent.py # Adaptive auto-remediation
    reporting_agent.py   # Reporting & SLA adherence
  events/
    event_bus.py         # Async event-driven message bus
  data/
    cmdb.py              # Configuration management database
    telemetry.py         # Application telemetry simulator
    cloud_logs.py        # Cloud monitoring log simulator
  policies/
    decision_policy.py   # Adaptive learning decision policy
  utils/
    config.py            # Settings loader
    logging.py           # Structured logging
frontend/
  index.html             # App shell, hash-routed page containers, script/style links
  css/                   # style, sidebar, components, dashboard, responsive
  js/                    # api client, charts, router, app orchestrator, page modules
  vendor/                # Local Chart.js 4.4.7 + Lucide 0.469.0 bundles
  assets/logo.svg
tests/
  test_*.py
main.py                  # Entry point (simulation, API, or web dashboard)
```
