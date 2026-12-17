"""Settings for the operator UI service (stockanalysis-ui)."""
from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path

from services.common.version import BUILD_LABEL, GIT_COMMIT

REPO_ROOT = Path(__file__).resolve().parents[2]

# Registry entries expected to be beating during a live session. Missing ones
# are reported explicitly by /overview instead of silently disappearing.
CORE_REGISTRY_SERVICES = (
    "auth-service",
    "notification-service",
    "orchestrator",
    "data-gateway",
    "market-data",
    "analysis-engine",
    "volatility-engine",
    "signal-intelligence",
    "resource-monitor",
    "paper-trading",
    "pinn-trainer",
    "ui",
)

# Units whose logs may be tailed through the UI (allowlist; never arbitrary).
ALLOWED_LOG_UNITS = (
    "stockanalysis",
    "stockanalysis-auth",
    "stockanalysis-notification",
    "stockanalysis-data-gateway",
    "stockanalysis-market-data",
    "stockanalysis-analysis-engine",
    "stockanalysis-volatility-engine",
    "stockanalysis-signal-intelligence",
    "stockanalysis-resource-monitor",
    "stockanalysis-paper-trading",
    "stockanalysis-pinn-trainer",
    "stockanalysis-ui",
)


@dataclass(frozen=True)
class Settings:
    redis_url: str = "redis://localhost:6379"
    app_dir: Path = REPO_ROOT
    data_dir: Path = REPO_ROOT / "data"
    static_dir: Path = Path(__file__).resolve().parent / "static"
    password_hash: str = ""
    session_secret: str = ""
    session_ttl_s: int = 12 * 3600
    cookie_name: str = "sa_ui_session"
    cookie_secure: bool = True
    host: str = "127.0.0.1"
    port: int = 8787
    commit: str = GIT_COMMIT
    version: str = BUILD_LABEL
    sse_interval_s: float = 1.5

    @classmethod
    def from_env(cls, **overrides) -> "Settings":
        env = os.environ
        base = cls(
            redis_url=env.get("REDIS_URL", "redis://localhost:6379"),
            data_dir=Path(env.get("UI_DATA_DIR", str(REPO_ROOT / "data"))),
            password_hash=env.get("UI_PASSWORD_HASH", ""),
            session_secret=env.get("UI_SESSION_SECRET", ""),
            session_ttl_s=int(env.get("UI_SESSION_TTL_S", "43200")),
            cookie_secure=env.get("UI_COOKIE_SECURE", "1").strip().lower() not in ("0", "false", "no"),
            host=env.get("UI_HOST", "127.0.0.1"),
            port=int(env.get("UI_PORT", "8787")),
            commit=env.get("GIT_COMMIT") or GIT_COMMIT,
            version=BUILD_LABEL,
            sse_interval_s=float(env.get("UI_SSE_INTERVAL_S", "1.5")),
        )
        return replace(base, **overrides) if overrides else base
