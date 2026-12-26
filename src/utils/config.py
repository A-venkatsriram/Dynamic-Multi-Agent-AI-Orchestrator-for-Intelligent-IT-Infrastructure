"""Configuration loader for the Dynamic IT Operations Orchestrator."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "settings.yaml"


@dataclass
class AgentSettings:
    name: str
    interval_seconds: float = 5.0
    enabled: bool = True


@dataclass
class MlSettings:
    failure_threshold: float = 0.75
    anomaly_threshold: float = 0.80
    retrain_interval_minutes: int = 60


@dataclass
class CloudSettings:
    regions: list[str] = field(default_factory=lambda: ["us-east-1", "eu-west-1", "ap-southeast-1"])
    providers: list[str] = field(default_factory=lambda: ["aws", "azure", "gcp"])


@dataclass
class Settings:
    app_name: str = "dynamic-it-ops-orchestrator"
    environment: str = "development"
    event_bus: str = "in-memory"
    log_level: str = "INFO"
    agents: dict[str, AgentSettings] = field(default_factory=dict)
    ml: MlSettings = field(default_factory=MlSettings)
    cloud: CloudSettings = field(default_factory=CloudSettings)
    simulation: bool = True

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Settings":
        config_path = Path(path) if path else DEFAULT_CONFIG_PATH
        data: dict[str, Any] = {}
        if config_path.exists():
            with open(config_path, "r", encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or {}

        agents_raw = data.get("agents", {})
        agents = {
            name: AgentSettings(name=name, **cfg)
            for name, cfg in agents_raw.items()
        }

        return cls(
            app_name=data.get("app_name", "dynamic-it-ops-orchestrator"),
            environment=data.get("environment", "development"),
            event_bus=data.get("event_bus", "in-memory"),
            log_level=data.get("log_level", "INFO"),
            agents=agents,
            ml=MlSettings(**data.get("ml", {})),
            cloud=CloudSettings(**data.get("cloud", {})),
            simulation=data.get("simulation", True),
        )


def get_settings() -> Settings:
    return Settings.load()
