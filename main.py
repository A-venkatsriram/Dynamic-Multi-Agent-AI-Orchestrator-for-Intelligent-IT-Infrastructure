"""Entry point for the Dynamic IT Operations Orchestrator.

Modes:
  python main.py                      - run orchestration (Ctrl-C to stop)
  python main.py --sim 30             - run simulation for N seconds
  python main.py --sim 30 --json-out  - write health snapshot to a file
  python main.py --api                - start FastAPI REST API (API only)
  python main.py --web                - start FastAPI REST API + serve custom frontend
  python main.py --dashboard          - start Streamlit real-time dashboard
  python main.py --evaluate           - run research-grade performance evaluation
  python main.py --fault-tolerance    - run agent reliability/fault tolerance tests
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

# Ensure the `src` package is importable when run from the project root
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from orchestrator import Orchestrator, run_simulation
from agents.reporting_agent import ReportingAgent
from utils.serialization import to_jsonable

try:
    from fastapi import FastAPI
    from fastapi.responses import FileResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles

    _HAS_FASTAPI = True
except ImportError:  # pragma: no cover
    _HAS_FASTAPI = False


def _print_health(health: dict[str, Any]) -> None:
    print(json.dumps(to_jsonable(health), indent=2, default=str))


async def _api_app(serve_frontend: bool = False) -> Any:
    if not _HAS_FASTAPI:
        print("FastAPI is not installed. `pip install fastapi uvicorn`", file=sys.stderr)
        sys.exit(1)

    from fastapi import FastAPI
    from fastapi.responses import FileResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles

    app = FastAPI(title="Dynamic IT Operations Orchestrator")
    orch = Orchestrator()

    # ------------------------------------------------------------------ #
    # Optional custom frontend serving (--web mode)
    # ------------------------------------------------------------------ #
    if serve_frontend:
        FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"
        app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIR / "assets")), name="assets")
        app.mount("/css", StaticFiles(directory=str(FRONTEND_DIR / "css")), name="css")
        app.mount("/js", StaticFiles(directory=str(FRONTEND_DIR / "js")), name="js")
        app.mount("/vendor", StaticFiles(directory=str(FRONTEND_DIR / "vendor")), name="vendor")

        @app.middleware("http")
        async def _frontend_cache_headers(request: Any, call_next: Any) -> Any:
            response = await call_next(request)
            path = request.url.path
            if path == "/" or path.startswith(("/js/", "/css/", "/vendor/", "/assets/")):
                # Always revalidate local frontend assets so edits show up immediately.
                response.headers["Cache-Control"] = "no-cache"
            return response

    @app.on_event("startup")
    async def _startup() -> None:
        await orch.start()

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        await orch.stop()

    def _json(payload: Any) -> JSONResponse:
        return JSONResponse(content=to_jsonable(payload))

    # ------------------------------------------------------------------ #
    # Backward-compatible endpoints
    # ------------------------------------------------------------------ #
    @app.get("/health")
    async def health() -> Any:
        return _json(orch.health())

    @app.get("/agents")
    async def agents() -> Any:
        return _json([a.health() for a in orch._agents])

    @app.get("/dashboard")
    async def dashboard() -> Any:
        reporting = [a for a in orch._agents if isinstance(a, ReportingAgent)]
        if reporting:
            return _json(reporting[0].dashboard())
        return _json({})

    @app.post("/simulate/{duration}")
    async def simulate(duration: float) -> Any:
        return _json(await run_simulation(duration_seconds=duration))

    # ------------------------------------------------------------------ #
    # Dashboard API (8 pages) — all values come from real system state
    # ------------------------------------------------------------------ #
    @app.get("/api/overview")
    async def api_overview() -> Any:
        return _json(orch.overview_snapshot())

    @app.get("/api/infrastructure")
    async def api_infrastructure() -> Any:
        return _json(orch.infrastructure_snapshot())

    @app.get("/api/agents")
    async def api_agents() -> Any:
        return _json(orch.agents_snapshot())

    @app.get("/api/incidents")
    async def api_incidents() -> Any:
        return _json(orch.incidents_snapshot())

    @app.get("/api/predictions")
    async def api_predictions() -> Any:
        return _json(orch.predictions_snapshot())

    @app.get("/api/remediation")
    async def api_remediation() -> Any:
        return _json(orch.remediation_snapshot())

    @app.get("/api/optimization")
    async def api_optimization() -> Any:
        return _json(orch.optimization_snapshot())

    @app.get("/api/analytics")
    async def api_analytics() -> Any:
        return _json(orch.analytics_snapshot())

    @app.get("/api/evaluation")
    async def api_evaluation() -> Any:
        snapshot = orch.analytics_snapshot()
        return _json({
            "available": snapshot.get("evaluation_report_available"),
            "path": snapshot.get("evaluation_report_path"),
            "error": snapshot.get("evaluation_report_error"),
            "report": snapshot.get("evaluation_report"),
        })

    # ------------------------------------------------------------------ #
    # Custom frontend serving (--web mode)
    # ------------------------------------------------------------------ #
    if serve_frontend:
        FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"

        @app.get("/")
        async def frontend_root() -> Any:
            return FileResponse(str(FRONTEND_DIR / "index.html"))

        @app.get("/{path:path}")
        async def spa_fallback(path: str) -> Any:
            # Serve index.html for client-side routes; API routes are handled above.
            return FileResponse(str(FRONTEND_DIR / "index.html"))

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Dynamic IT Operations Orchestrator")
    parser.add_argument("--sim", type=float, metavar="SECONDS",
                        help="Run simulation for N seconds then exit")
    parser.add_argument("--api", action="store_true", help="Start REST API server")
    parser.add_argument("--dashboard", action="store_true",
                        help="Start Streamlit real-time dashboard (requires API running)")
    parser.add_argument("--web", action="store_true",
                        help="Start FastAPI REST API and serve the custom frontend (http://localhost:8000)")
    parser.add_argument("--evaluate", action="store_true",
                        help="Run research-grade performance evaluation")
    parser.add_argument("--fault-tolerance", action="store_true",
                        help="Run agent reliability & fault tolerance tests")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--json-out", metavar="PATH",
                        help="Write the --sim health snapshot to a JSON file")
    args = parser.parse_args()

    if args.api:
        import uvicorn
        display_host = "localhost" if args.host in ("0.0.0.0", "::") else args.host
        print(f"\nAPI server running at http://{display_host}:{args.port}  (docs: http://{display_host}:{args.port}/docs)\n", flush=True)
        app = asyncio.run(_api_app())
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
        return

    if args.web:
        import uvicorn
        display_host = "localhost" if args.host in ("0.0.0.0", "::") else args.host
        url = f"http://{display_host}:{args.port}"
        print("\n" + "=" * 62, flush=True)
        print("  ITOps Command Centre is starting...", flush=True)
        print(f"  Open this link in your browser:  {url}", flush=True)
        print(f"  API docs:                         {url}/docs", flush=True)
        print("  Press Ctrl+C to stop the server.", flush=True)
        print("=" * 62 + "\n", flush=True)
        app = asyncio.run(_api_app(serve_frontend=True))
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
        return

    if args.dashboard:
        import subprocess
        dashboard_path = Path(__file__).resolve().parent / "src" / "dashboard" / "app.py"
        subprocess.run(["streamlit", "run", str(dashboard_path)])
        return

    if args.evaluate:
        from evaluation.research_evaluation import main as eval_main
        asyncio.run(eval_main())
        return

    if args.fault_tolerance:
        from evaluation.fault_tolerance_test import main as ft_main
        asyncio.run(ft_main())
        return

    duration = args.sim
    if duration is not None:
        health = to_jsonable(asyncio.run(run_simulation(duration_seconds=duration)))
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(health, indent=2), encoding="utf-8")
        _print_health(health)
        return

    Orchestrator().run_forever()


if __name__ == "__main__":
    main()
