"""Strict configuration for the Binance USD-M Futures Demo environment."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

DEMO_BASE_URL = "https://demo-fapi.binance.com"


@dataclass(frozen=True, slots=True)
class Settings:
    api_key: str
    api_secret: str
    timeout_seconds: float = 10.0
    recv_window_ms: int = 5_000
    demo_order_execution_enabled: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise ValueError("Binance Demo API key must not be empty.")
        if not isinstance(self.api_secret, str) or not self.api_secret.strip():
            raise ValueError("Binance Demo API secret must not be empty.")
        if not 0 < self.timeout_seconds <= 60:
            raise ValueError("timeout_seconds must be greater than 0 and at most 60.")
        if not 1 <= self.recv_window_ms <= 60_000:
            raise ValueError("recv_window_ms must be between 1 and 60000.")
        if not isinstance(self.demo_order_execution_enabled, bool):
            raise TypeError("demo_order_execution_enabled must be a boolean.")

    @property
    def base_url(self) -> str:
        """Return the fixed Demo endpoint; production URLs cannot be configured."""
        return DEMO_BASE_URL

    @classmethod
    def from_env(cls) -> Settings:
        env_file = os.getenv("EABINANCE_ENV_FILE")
        if env_file:
            load_dotenv(dotenv_path=env_file)
        else:
            load_dotenv()
        api_key = os.getenv("BINANCE_DEMO_API_KEY", "").strip()
        api_secret = os.getenv("BINANCE_DEMO_API_SECRET", "").strip()
        execution_raw = os.getenv("DEMO_ORDER_EXECUTION_ENABLED", "false").strip().lower()
        if execution_raw not in {"true", "false"}:
            raise ValueError("DEMO_ORDER_EXECUTION_ENABLED must be true or false.")
        if not api_key or not api_secret:
            raise ValueError(
                "Missing BINANCE_DEMO_API_KEY or BINANCE_DEMO_API_SECRET. "
                "Set them in your local .env file; never paste them into chat."
            )
        return cls(
            api_key=api_key,
            api_secret=api_secret,
            demo_order_execution_enabled=execution_raw == "true",
        )
